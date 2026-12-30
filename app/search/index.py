"""In-memory search index: FAISS for meaning, BM25 for exact words, with access control first.

The index is rebuilt from SQLite whenever the stored revision changes.
"""
from __future__ import annotations

import math
import re
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import date

import faiss
import numpy as np

from app.config import Settings
from app.models import DocumentRow
from app.processing.metadata import is_future
from app.search.store import Store, StoredChunk
from app.search.text import contains, query_terms, tokenize


_TABLE_ROW = re.compile(r"^[^:;\n]+: [^;\n]+; [^:;\n]+: ", re.M)


@dataclass(frozen=True)
class Filters:
    file_names: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()
    doc_ids: tuple[str, ...] = ()
    include_superseded: bool = False

    @property
    def narrowed(self) -> bool:
        return bool(self.file_names or self.folders or self.doc_ids)


@dataclass
class Hit:
    chunk: StoredChunk
    doc: DocumentRow
    similarity: float
    coverage: float  # share of the question's words found, weighted by how rare they are
    exact: bool  # every number or code in the question (G7, 2024, SOP-SEC-014) is in one place
    score: float
    superseded: bool = False


def is_in_folder(doc: DocumentRow, names: tuple[str, ...]) -> bool:
    return any(folder.strip().casefold() in names for folder in doc.folders)


class SearchIndex:
    """An immutable view of the store at one revision."""

    def __init__(self, revision: int, docs: dict[str, DocumentRow], chunks: list[StoredChunk], pipeline: str,
                 settings: Settings):
        self.revision = revision
        self.settings = settings
        self.all_docs = docs
        # Vectors from another model or chunk size can't be compared, so they wait for a sync.
        self.docs = {i: d for i, d in docs.items() if d.status == "indexed" and d.pipeline == pipeline}
        self.stale = sum(d.status == "indexed" and d.pipeline != pipeline for d in docs.values())
        self.chunks = [c for c in chunks if c.doc_id in self.docs]
        self.faiss: faiss.Index | None = None
        if self.chunks:
            matrix = np.stack([c.embedding for c in self.chunks])
            self.faiss = faiss.IndexFlatIP(matrix.shape[1])  # vectors are normalised, so this is cosine
            self.faiss.add(matrix)
        self.tokens: list[Counter] = []
        self.lines: list[list[set[str]]] = []  # per chunk: the words of each line plus its document's title
        self.is_table: list[bool] = []
        for chunk in self.chunks:
            doc = self.docs[chunk.doc_id]
            name = tokenize(f"{doc.title} {doc.file_name.rsplit('.', 1)[0]}")
            shared = {*name, *tokenize(chunk.heading)}
            self.tokens.append(Counter(name + tokenize(chunk.text)))
            self.lines.append([shared | set(tokenize(line)) for line in chunk.text.split("\n") if line])
            self.is_table.append(bool(_TABLE_ROW.search(chunk.text)))

    # ---- which documents may be used -----------------------------------

    def visible(self, admin: bool) -> dict[str, DocumentRow]:
        return {
            i: d for i, d in self.docs.items() if admin or not is_in_folder(d, self.settings.restricted_folders)
        }

    def superseded(self, docs: dict[str, DocumentRow], today: date) -> set[str]:
        """Documents replaced by a newer version with the same policy code and title."""
        groups: dict[tuple[str, str], list[DocumentRow]] = {}
        for doc in docs.values():
            if doc.policy_code and (doc.version or doc.effective_date):
                title = re.sub(r"\W+|\d+", " ", doc.title.casefold()).strip()
                groups.setdefault((doc.policy_code, title), []).append(doc)
        old: set[str] = set()
        for group in groups.values():
            # A version that isn't in force yet doesn't replace the current one.
            active = [d for d in group if not is_future(d.effective_date, today)] or group
            dated = all(d.effective_date for d in active)

            def order(d: DocumentRow):
                version = tuple(int(p) for p in d.version.split(".")) if d.version else ()
                return (d.effective_date if dated else "", version)

            newest = order(max(active, key=order))
            old |= {d.doc_id for d in group if d not in active or order(d) != newest}
        return old

    def _duplicates(self, docs: dict[str, DocumentRow]) -> set[str]:
        """All but one copy of documents with identical text. Keeps the most official-looking one."""

        def rank(d: DocumentRow):
            copy = bool(re.search(r"\bcopy\b|\(\d+\)|\bfinal\b|\bbackup\b", d.file_name, re.I))
            return (is_in_folder(d, self.settings.archive_folders), copy, len(d.path), d.doc_id)

        groups: dict[str, list[DocumentRow]] = {}
        for doc in docs.values():
            groups.setdefault(doc.content_hash, []).append(doc)
        return {d.doc_id for g in groups.values() for d in sorted(g, key=rank)[1:]}

    # ---- search --------------------------------------------------------

    def search(self, query: str, vector: np.ndarray, admin: bool, filters: Filters, k: int,
               today: date | None = None) -> list[Hit]:
        today = today or date.today()
        docs = self.visible(admin)
        old = self.superseded(docs, today)
        chosen = {i: d for i, d in docs.items() if _matches(d, filters)}
        if not filters.include_superseded and not filters.narrowed:
            # Asking about a year brings back the version from that year.
            years = set(re.findall(r"\b(?:19|20)\d\d\b", query))
            chosen = {
                i: d for i, d in chosen.items() if i not in old or (d.effective_date[:4] in years)
            }
        for doc_id in self._duplicates(chosen):
            del chosen[doc_id]

        allowed = [i for i, c in enumerate(self.chunks) if c.doc_id in chosen]
        if not allowed or self.faiss is None:
            return []

        # Filtering happens before ranking, so hidden chunks can't use up result slots.
        ids = np.asarray(allowed, dtype=np.int64)
        params = faiss.SearchParameters(sel=faiss.IDSelectorBatch(ids))
        sims, found = self.faiss.search(vector.reshape(1, -1), len(allowed), params=params)
        similarity = {int(i): float(s) for i, s in zip(found[0], sims[0]) if i >= 0}

        terms = query_terms(query)
        bm25, coverage, line_coverage = self._keyword_scores(terms, allowed)

        fused: Counter = Counter()
        for ranking in (similarity, bm25):
            top = sorted((i for i in ranking if ranking[i] > 0), key=lambda i: -ranking[i])[:30]
            for position, index in enumerate(top):
                fused[index] += 1 / (60 + position)
        best = max(fused.values(), default=1.0)

        hits = []
        for index, value in fused.items():
            chunk = self.chunks[index]
            doc = self.docs[chunk.doc_id]
            # Line coverage puts the row "G11, Tier 3" ahead of a chunk that only has
            # "G11" in one row and "Tier 3" in another.
            score = (
                0.3 * value / best
                + 0.25 * coverage[index]
                + 0.25 * line_coverage[index]
                + 0.2 * max(similarity.get(index, 0), 0)
            )
            if is_in_folder(doc, self.settings.archive_folders):
                score *= 0.85
            exact = self._has_exact_terms(terms, index)
            hits.append(Hit(chunk, doc, similarity.get(index, 0.0), coverage[index], exact, score, doc.doc_id in old))
        hits.sort(key=lambda h: (-h.score, h.doc.path, h.chunk.position))
        return hits[:k]

    def _keyword_scores(self, terms: dict[str, list[list[str]]], allowed: list[int]):
        n = len(allowed)
        average = sum(sum(self.tokens[i].values()) for i in allowed) / n
        bm25: dict[int, float] = {i: 0.0 for i in allowed}
        matched: dict[int, float] = {i: 0.0 for i in allowed}
        line_scores = {i: [0.0] * len(self.lines[i]) for i in allowed}
        total = 0.0
        for phrases in terms.values():
            matches = [i for i in allowed if contains(self.tokens[i].keys(), phrases)]
            idf = math.log(1 + (n - len(matches) + 0.5) / (len(matches) + 0.5))
            total += idf
            for i in matches:
                tokens = self.tokens[i]
                tf = max(min(tokens[t] for t in p) for p in phrases)
                length = 0.25 + 0.75 * sum(tokens.values()) / average
                bm25[i] += idf * tf * 2.5 / (tf + 1.5 * length)
                matched[i] += idf
                for number, line in enumerate(self.lines[i]):
                    if contains(line, phrases):
                        line_scores[i][number] += idf
        total = total or 1.0
        coverage = {i: matched[i] / total for i in allowed}
        line_coverage = {i: max(line_scores[i], default=0.0) / total for i in allowed}
        return bm25, coverage, line_coverage

    def _has_exact_terms(self, terms: dict[str, list[list[str]]], index: int) -> bool:
        required = [phrases for word, phrases in terms.items() if any(c.isdigit() for c in word)]
        # In a table they must share a row. In prose they may be spread over the chunk.
        places = self.lines[index] if self.is_table[index] else [self.tokens[index].keys()]
        return any(all(contains(place, p) for p in required) for place in places)


def _matches(doc: DocumentRow, filters: Filters) -> bool:
    def norm(values):
        return {v.strip().strip("/").casefold() for v in values}

    if filters.doc_ids and doc.doc_id not in filters.doc_ids:
        return False
    if filters.file_names and not {doc.file_name.casefold(), doc.path.casefold()} & norm(filters.file_names):
        return False
    if filters.folders:
        parents = {"/".join(doc.folders[: i + 1]).casefold() for i in range(len(doc.folders))}
        names = {f.casefold() for f in doc.folders}
        if not (parents | names) & norm(filters.folders):
            return False
    return True


class IndexManager:
    def __init__(self, store: Store, pipeline: str, settings: Settings):
        self.store, self.pipeline, self.settings = store, pipeline, settings
        self._lock = threading.Lock()
        self._index: SearchIndex | None = None

    def current(self) -> SearchIndex:
        with self._lock:
            if self._index is None or self._index.revision != self.store.revision():
                self._index = SearchIndex(*self.store.snapshot(), self.pipeline, self.settings)
            return self._index
