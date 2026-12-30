"""Incremental sync: only new or changed files are downloaded and embedded."""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Callable

import numpy as np

from app.config import Settings
from app.connectors.base import (
    Connector,
    FileGone,
    FileUnavailable,
    TemporaryFileError,
    file_kind,
)
from app.embedding.embedder import Embedder
from app.models import Chunk, DocumentRow, SourceFile
from app.processing.chunker import chunk_document
from app.processing.metadata import extract_metadata
from app.processing.parser import OcrOptions, OcrUnavailable, ParseError, parse
from app.search.store import Store, embedding_key

log = logging.getLogger(__name__)

# Raise this when parsing or chunking changes, so every file is processed again.
PIPELINE_VERSION = 1


class SyncInProgress(RuntimeError):
    pass


def pipeline_id(settings: Settings, embedder: Embedder) -> str:
    return f"v{PIPELINE_VERSION}|{embedder.name}|{settings.chunk_chars}"


@dataclass
class SyncReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    renamed_or_moved: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    unchanged: int = 0
    skipped: list[dict] = field(default_factory=list)  # can't be used as they are
    failed: list[dict] = field(default_factory=list)  # will be retried on the next sync
    warnings: list[dict] = field(default_factory=list)
    chunks_embedded: int = 0
    chunks_reused: int = 0
    seconds: float = 0.0
    paths: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)  # for redaction


class SyncService:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        embedder: Embedder,
        connector_factory: Callable[[], Connector],
    ):
        self.settings = settings
        self.store = store
        self.embedder = embedder
        self.connector_factory = connector_factory
        self.pipeline = pipeline_id(settings, embedder)
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def start(self) -> None:
        """Claim the sync slot, so two syncs can never run at once."""
        if not self._lock.acquire(blocking=False):
            raise SyncInProgress("A sync is already running")

    def run(self, force: bool = False) -> SyncReport:
        self.start()
        return self.run_claimed(force)

    def run_claimed(self, force: bool = False) -> SyncReport:
        """Run after start(). Always releases the slot."""
        try:
            return self._run(force)
        finally:
            self._lock.release()

    def _run(self, force: bool) -> SyncReport:
        began = time.monotonic()
        report = SyncReport()
        connector = self.connector_factory()
        files = connector.list_files()  # raises before anything is changed
        known = self.store.documents()
        present: set[str] = set()

        for file in files:
            report.paths[file.path] = file.folders
            try:
                self._sync_file(connector, file, known.get(file.id), force, report)
                present.add(file.id)
            except FileGone:
                continue  # deleted while we were syncing; handled with the deletions below
            except TemporaryFileError as exc:
                present.add(file.id)
                self._fail(file, known.get(file.id), f"download failed: {exc}", report, keep_chunks=True)
            except Exception as exc:  # one bad file must not stop the rest
                log.exception("Unexpected error while processing file %s", file.id)
                present.add(file.id)
                self._fail(file, known.get(file.id), f"unexpected {type(exc).__name__}", report, keep_chunks=False)

        for doc_id, doc in known.items():
            if doc_id not in present:
                self.store.delete(doc_id)
                report.deleted.append(doc.path)
                report.paths[doc.path] = doc.folders

        report.seconds = round(time.monotonic() - began, 2)
        return report

    def _sync_file(
        self, connector: Connector, file: SourceFile, old: DocumentRow | None, force: bool, report: SyncReport
    ) -> None:
        kind = file_kind(file.name, file.mime_type)
        unchanged = (
            old is not None
            and not force
            and old.status != "failed"
            and old.fingerprint == file.fingerprint
            and old.pipeline == self.pipeline
            and old.kind == (kind or "")
        )
        if unchanged:
            if old.status == "skipped":
                report.skipped.append({"file": file.path, "reason": old.reason})
            if (old.file_name, old.folders) != (file.name, file.folders):
                self.store.update_document(
                    replace(old, file_name=file.name, folders=file.folders, modified=file.modified)
                )
                report.renamed_or_moved.append(f"{old.path} -> {file.path}")
                report.paths[report.renamed_or_moved[-1]] = (*old.folders, *file.folders)
            elif old.status == "indexed":
                report.unchanged += 1
            return

        doc = self._new_row(file, kind)
        if kind is None:
            return self._skip(doc, f"unsupported file type ({file.mime_type})", report)
        if file.size and file.size > self.settings.max_file_mb * 1024 * 1024:
            return self._skip(doc, f"larger than MAX_FILE_MB ({self.settings.max_file_mb} MB)", report)
        try:
            data = connector.download(file)
            parsed = parse(
                data,
                kind,
                OcrOptions(self.settings.ocr_languages, self.settings.ocr_max_pages, self.settings.tesseract_cmd),
            )
        except (FileUnavailable, ParseError) as exc:
            return self._skip(doc, str(exc), report)
        except OcrUnavailable as exc:
            return self._fail(file, old, str(exc), report, keep_chunks=False)

        chunks = chunk_document(parsed, self.settings.chunk_chars)
        body = "\n".join(c.text for c in chunks)
        doc.title = parsed.title
        doc.warnings = parsed.warnings
        doc.content_hash = hashlib.sha256(" ".join(body.casefold().split()).encode()).hexdigest()
        for name, value in extract_metadata(parsed.title, body).items():
            setattr(doc, name, value)

        keys, vectors = self._embed(parsed.title, chunks, report)
        self.store.save(doc, chunks, keys, vectors)
        (report.updated if old and old.status == "indexed" else report.added).append(file.path)
        report.warnings += [{"file": file.path, "warning": w} for w in parsed.warnings]

    def _embed(self, title: str, chunks: list[Chunk], report: SyncReport) -> tuple[list[str], np.ndarray]:
        # The title gives short sections context. The file name is left out so that a
        # rename doesn't cost any embedding work.
        texts = [f"{title}\n{c.text}" if title and title not in c.text else c.text for c in chunks]
        keys = [embedding_key(self.embedder.name, t) for t in texts]
        cache = self.store.cached_embeddings(keys)
        missing = {k: t for k, t in zip(keys, texts) if k not in cache}
        if missing:
            cache.update(zip(missing, self.embedder.embed(list(missing.values()))))
        report.chunks_embedded += len(missing)
        report.chunks_reused += len(keys) - len(missing)
        return keys, np.stack([cache[k] for k in keys])

    # ---- helpers -------------------------------------------------------

    def _new_row(self, file: SourceFile, kind: str | None) -> DocumentRow:
        return DocumentRow(
            doc_id=file.id,
            file_name=file.name,
            folders=file.folders,
            mime_type=file.mime_type,
            source=file.source,
            fingerprint=file.fingerprint,
            pipeline=self.pipeline,
            kind=kind or "",
            status="indexed",
            modified=file.modified,
            synced_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )

    def _skip(self, doc: DocumentRow, reason: str, report: SyncReport) -> None:
        # Also clears any older version: its content no longer matches what is in Drive.
        doc.status, doc.reason = "skipped", reason
        self.store.save(doc, [], [], np.empty((0, 0)))
        report.skipped.append({"file": doc.path, "reason": reason})

    def _fail(
        self, file: SourceFile, old: DocumentRow | None, reason: str, report: SyncReport, keep_chunks: bool
    ) -> None:
        report.failed.append({"file": file.path, "reason": reason})
        if old and old.status == "indexed" and keep_chunks:
            # Keep answering from the last good version. Its old fingerprint forces a retry.
            # Name and folder still update, so moving a file into a restricted folder takes effect.
            self.store.update_document(
                replace(old, file_name=file.name, folders=file.folders, reason=f"showing previous version; {reason}")
            )
            return
        doc = self._new_row(file, file_kind(file.name, file.mime_type))
        doc.status, doc.reason = "failed", reason
        self.store.save(doc, [], [], np.empty((0, 0)))
