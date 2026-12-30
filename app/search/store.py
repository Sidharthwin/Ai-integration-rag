"""SQLite storage for documents, chunks, embeddings and the embedding cache."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import numpy as np

from app.models import Chunk, DocumentRow

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY, file_name TEXT NOT NULL, folders TEXT NOT NULL, mime_type TEXT NOT NULL,
    source TEXT NOT NULL, fingerprint TEXT NOT NULL, pipeline TEXT NOT NULL, kind TEXT NOT NULL,
    status TEXT NOT NULL, reason TEXT NOT NULL, warnings TEXT NOT NULL, title TEXT NOT NULL,
    content_hash TEXT NOT NULL, policy_code TEXT NOT NULL, version TEXT NOT NULL,
    effective_date TEXT NOT NULL, modified TEXT NOT NULL, synced_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    position INTEGER NOT NULL, text TEXT NOT NULL, heading TEXT NOT NULL, page INTEGER,
    embedding_key TEXT NOT NULL, embedding BLOB NOT NULL,
    PRIMARY KEY (doc_id, position)
);
CREATE INDEX IF NOT EXISTS chunks_key ON chunks(embedding_key);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
COLUMNS = [f.name for f in fields(DocumentRow)]


@dataclass
class StoredChunk:
    doc_id: str
    position: int
    text: str
    heading: str
    page: int | None
    embedding: np.ndarray


def embedding_key(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\0{text}".encode("utf-8", "replace")).hexdigest()


class Store:
    def __init__(self, data_dir: str):
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        self.path = str(Path(data_dir) / "rag.sqlite3")
        with self._connect() as db:
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO meta VALUES ('revision', '0')")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            with db:  # commit on success, roll back on error
                yield db
        finally:
            db.close()

    # ---- reads ---------------------------------------------------------

    def revision(self) -> int:
        """Goes up on every write, so a cached index knows when it is out of date."""
        with self._connect() as db:
            return int(db.execute("SELECT value FROM meta WHERE key='revision'").fetchone()[0])

    def documents(self) -> dict[str, DocumentRow]:
        with self._connect() as db:
            return {r["doc_id"]: self._row(r) for r in db.execute("SELECT * FROM documents")}

    def snapshot(self) -> tuple[int, dict[str, DocumentRow], list[StoredChunk]]:
        """Read everything in one transaction, so a running sync can't mix versions."""
        with self._connect() as db:
            db.execute("BEGIN")
            revision = int(db.execute("SELECT value FROM meta WHERE key='revision'").fetchone()[0])
            docs = {r["doc_id"]: self._row(r) for r in db.execute("SELECT * FROM documents")}
            chunks = [
                StoredChunk(
                    r["doc_id"], r["position"], r["text"], r["heading"], r["page"],
                    np.frombuffer(r["embedding"], dtype=np.float32),
                )
                for r in db.execute("SELECT * FROM chunks ORDER BY doc_id, position")
            ]
        return revision, docs, chunks

    def cached_embeddings(self, keys: list[str]) -> dict[str, np.ndarray]:
        found = {}
        with self._connect() as db:
            for start in range(0, len(keys), 500):
                batch = keys[start : start + 500]
                marks = ",".join("?" * len(batch))
                rows = db.execute(
                    f"SELECT embedding_key, embedding FROM chunks WHERE embedding_key IN ({marks})", batch
                )
                found.update({r[0]: np.frombuffer(r[1], dtype=np.float32) for r in rows})
        return found

    # ---- writes --------------------------------------------------------

    def save(self, doc: DocumentRow, chunks: list[Chunk], keys: list[str], vectors: np.ndarray) -> None:
        """Replace a document and all its chunks in one transaction."""
        with self._connect() as db:
            self._put_document(db, doc)
            db.execute("DELETE FROM chunks WHERE doc_id=?", (doc.doc_id,))
            db.executemany(
                "INSERT INTO chunks VALUES (?,?,?,?,?,?,?)",
                [
                    (doc.doc_id, i, c.text, c.heading, c.page, keys[i], vectors[i].astype(np.float32).tobytes())
                    for i, c in enumerate(chunks)
                ],
            )
            self._bump(db)

    def update_document(self, doc: DocumentRow) -> None:
        """Update a document's details and leave its chunks alone."""
        with self._connect() as db:
            self._put_document(db, doc)
            self._bump(db)

    def delete(self, doc_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM documents WHERE doc_id=?", (doc_id,))
            self._bump(db)

    @staticmethod
    def _bump(db) -> None:
        db.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key='revision'")

    @staticmethod
    def _put_document(db, doc: DocumentRow) -> None:
        values = asdict(doc)
        values["folders"] = json.dumps(list(doc.folders))
        values["warnings"] = json.dumps(doc.warnings)
        updates = ",".join(f"{c}=excluded.{c}" for c in COLUMNS if c != "doc_id")
        db.execute(
            f"INSERT INTO documents ({','.join(COLUMNS)}) VALUES ({','.join('?' * len(COLUMNS))}) "
            f"ON CONFLICT(doc_id) DO UPDATE SET {updates}",
            [values[c] for c in COLUMNS],
        )

    @staticmethod
    def _row(row: sqlite3.Row) -> DocumentRow:
        values = {c: row[c] for c in COLUMNS}
        values["folders"] = tuple(json.loads(values["folders"]))
        values["warnings"] = json.loads(values["warnings"])
        return DocumentRow(**values)
