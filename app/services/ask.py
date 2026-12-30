"""Answers a question: check the cache, search, check relevance, then write the answer."""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date

from app.config import Settings
from app.embedding.embedder import Embedder
from app.llm.answerer import NOT_FOUND, answer_by_quoting, answer_with_llm
from app.llm.client import LLMClient, LLMError
from app.search.index import Filters, Hit, IndexManager

log = logging.getLogger(__name__)

# How much of the question must appear in a chunk before it counts as relevant.
QUOTE_COVERAGE = 0.6  # strict: nothing checks a quoted answer afterwards
LLM_COVERAGE = 0.25  # loose: the LLM decides whether the text answers the question


class NothingIndexed(RuntimeError):
    pass


@dataclass
class Answer:
    answer: str
    sources: list[str] = field(default_factory=list)
    found: bool = False
    mode: str = "quote"  # llm | quote
    citations: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cached: bool = False


class AnswerCache:
    def __init__(self, size: int, ttl: int):
        self.size, self.ttl = size, ttl
        self._items: OrderedDict[tuple, tuple[float, Answer]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple) -> Answer | None:
        with self._lock:
            item = self._items.get(key)
            if item is None or time.monotonic() - item[0] > self.ttl:
                self._items.pop(key, None)
                return None
            self._items.move_to_end(key)
            return item[1]

    def put(self, key: tuple, value: Answer) -> None:
        if self.size == 0:
            return
        with self._lock:
            self._items[key] = (time.monotonic(), value)
            self._items.move_to_end(key)
            while len(self._items) > self.size:
                self._items.popitem(last=False)


class AskService:
    def __init__(self, settings: Settings, indexes: IndexManager, embedder: Embedder, llm: LLMClient | None):
        self.settings, self.indexes, self.embedder, self.llm = settings, indexes, embedder, llm
        self.cache = AnswerCache(settings.cache_size, settings.cache_ttl)

    def ask(self, question: str, admin: bool = False, filters: Filters = Filters(), top_k: int | None = None) -> Answer:
        question = " ".join(question.split())
        k = top_k or self.settings.top_k
        index = self.indexes.current()
        if not index.docs:
            raise NothingIndexed(
                "The embedding settings changed. Call POST /sync-drive to rebuild the index."
                if index.stale
                else "Nothing has been indexed yet. Call POST /sync-drive first."
            )
        # The revision drops cached answers after a sync. The role keeps admin answers away from others.
        key = (question.casefold(), admin, filters, k, index.revision, date.today())
        hit = self.cache.get(key)
        if hit:
            return replace(hit, cached=True)

        vector = self.embedder.embed([question])[0]
        hits = index.search(question, vector, admin, filters, k)
        answer, cacheable = self._answer(question, hits, index)
        if cacheable:
            self.cache.put(key, answer)
        return answer

    def _answer(self, question: str, hits: list[Hit], index) -> tuple[Answer, bool]:
        warnings: list[str] = []
        strong = self.embedder.strong_similarity
        if self.llm:
            relevant = [h for h in hits if h.coverage >= LLM_COVERAGE or h.similarity >= strong * 0.7]
            if not relevant:
                return Answer(NOT_FOUND, mode="llm"), True
            try:
                draft = answer_with_llm(self.llm, question, relevant)
                if draft is None:
                    return Answer(NOT_FOUND, mode="llm"), True
                return self._build(draft.text, draft.used, "llm", draft.warnings), True
            except LLMError as exc:
                log.warning("LLM failed: %s", exc)
                warnings.append(f"The LLM was unavailable ({exc}), so this answer is quoted from the documents.")

        relevant = [h for h in hits if h.exact and (h.coverage >= QUOTE_COVERAGE or h.similarity >= strong)]
        if not relevant:
            return Answer(NOT_FOUND, mode="quote", warnings=warnings), not warnings
        draft = answer_by_quoting(question, relevant, index)
        return self._build(draft.text, draft.used, "quote", warnings + draft.warnings), not warnings

    @staticmethod
    def _build(text: str, used: list[Hit], mode: str, warnings: list[str]) -> Answer:
        docs = {h.doc.doc_id: h.doc for h in used}
        names = [d.file_name for d in docs.values()]
        # Two different files can share a name; then the folder tells them apart.
        sources = [d.path if names.count(d.file_name) > 1 else d.file_name for d in docs.values()]
        citations = [
            {
                "file_name": h.doc.file_name,
                "path": h.doc.path,
                "doc_id": h.doc.doc_id,
                "source": h.doc.source,
                "section": h.chunk.heading,
                "page": h.chunk.page,
                "version": h.doc.version,
                "superseded": h.superseded,
                "score": round(h.score, 3),
                "snippet": h.chunk.text,  # whole, so the line behind the answer is never cut off
            }
            for h in used
        ]
        if any(h.superseded for h in used):
            warnings = [*warnings, "This answer uses a document that has been replaced by a newer version."]
        return Answer(text, list(dict.fromkeys(sources)), True, mode, citations, warnings)
