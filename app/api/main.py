"""HTTP API. Start with: uvicorn app.api.main:app"""
from __future__ import annotations

import logging
import secrets
import threading
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles

from app.api.schemas import AskRequest, AskResponse, DocumentOut, SyncResponse, SyncStatus
from app.config import Settings
from app.connectors.base import Connector, ConnectorError
from app.embedding.embedder import Embedder, create_embedder
from app.llm.client import LLMClient
from app.search.index import Filters, IndexManager, is_in_folder
from app.search.store import Store
from app.services.ask import AskService, NothingIndexed
from app.services.sync import SyncInProgress, SyncReport, SyncService, pipeline_id

log = logging.getLogger(__name__)
HIDDEN = "[restricted file]"
WEB_DIR = Path(__file__).parent.parent / "web"


class WebFiles(StaticFiles):
    """The web page. It may only load its own files and call this server."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-cache"  # check for a newer version on every load
        return response


def create_connector(settings: Settings) -> Connector:
    if settings.drive_source == "local":
        from app.connectors.local_folder import LocalFolderConnector

        return LocalFolderConnector(settings.local_folder)
    from app.connectors.google_drive import GoogleDriveConnector

    return GoogleDriveConnector.from_settings(settings)


def create_app(
    settings: Settings | None = None, embedder: Embedder | None = None, connector_factory=None
) -> FastAPI:
    settings = settings or Settings.from_env()
    embedder = embedder or create_embedder(settings)
    store = Store(settings.data_dir)
    indexes = IndexManager(store, pipeline_id(settings, embedder), settings)
    syncer = SyncService(settings, store, embedder, connector_factory or (lambda: create_connector(settings)))
    asker = AskService(settings, indexes, embedder, LLMClient(settings) if settings.llm_enabled else None)
    # Report and error of the last sync; the "report" here is unredacted.
    status: dict = {"state": "never_run"}

    app = FastAPI(
        title="Drive RAG",
        version="1.0.0",
        description="Ask questions about the documents in a Google Drive folder.",
    )
    header = APIKeyHeader(name="X-API-Key", auto_error=False)

    def is_admin(key: str | None = Depends(header)) -> bool:
        if not key:
            return False
        if settings.admin_api_key and secrets.compare_digest(key.encode(), settings.admin_api_key.encode()):
            return True
        raise HTTPException(401, "Invalid API key")

    def may_sync(admin: bool = Depends(is_admin)) -> bool:
        if settings.admin_api_key and settings.sync_needs_key and not admin:
            raise HTTPException(401, "Syncing needs the admin key in the X-API-Key header")
        return admin

    def redact(report: SyncReport, admin: bool) -> SyncResponse:
        """Hide the names of restricted files from callers without the admin key."""

        def safe(path: str) -> str:
            folders = {f.strip().casefold() for f in report.paths.get(path, ())}
            return path if admin or not folders & set(settings.restricted_folders) else HIDDEN

        data = {f: getattr(report, f) for f in SyncResponse.model_fields}
        for name in ("added", "updated", "renamed_or_moved", "deleted"):
            data[name] = [safe(p) for p in data[name]]
        for name in ("skipped", "failed", "warnings"):
            data[name] = [{**item, "file": safe(item["file"])} for item in data[name]]
        return SyncResponse(**data)

    def run_sync(force: bool) -> SyncReport:
        """Run a sync that has already claimed the slot, and record how it went."""
        status.clear()
        status.update(state="running", started_at=_now())
        try:
            report = syncer.run_claimed(force)
        except Exception as exc:
            message = str(exc) if isinstance(exc, ConnectorError) else f"Sync stopped: {type(exc).__name__}"
            log.exception("Sync failed")
            status.update(state="error", finished_at=_now(), error=message)
            raise
        status.update(state="completed", finished_at=_now(), report=report)
        return report

    def run_in_background(force: bool) -> None:
        try:
            run_sync(force)
        except Exception:
            pass  # already logged and kept in the status

    @app.post("/sync-drive", response_model=SyncResponse | SyncStatus, tags=["sync"])
    def sync_drive(
        response: Response,
        background: bool = Query(False, description="Return at once; follow with GET /sync-drive/status"),
        force: bool = Query(False, description="Process every file again, even if unchanged"),
        admin: bool = Depends(may_sync),
    ):
        """Bring the index up to date with the Drive folder. Only changed files are processed."""
        try:
            syncer.start()
        except SyncInProgress as exc:
            raise HTTPException(409, str(exc)) from exc
        if background:
            threading.Thread(target=run_in_background, args=(force,), daemon=True).start()
            response.status_code = 202
            return SyncStatus(state="running", started_at=_now())
        try:
            return redact(run_sync(force), admin)
        except ConnectorError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.get("/sync-drive/status", response_model=SyncStatus, tags=["sync"])
    def sync_status(admin: bool = Depends(may_sync)):
        """The state and report of the most recent sync since the server started."""
        data = dict(status)
        if data.get("report"):
            data["report"] = redact(data["report"], admin)
        return SyncStatus(**data)

    @app.post("/ask", response_model=AskResponse, tags=["ask"])
    def ask(body: AskRequest, admin: bool = Depends(is_admin)):
        """Answer a question from the indexed documents. Restricted folders need the admin key."""
        filters = Filters(
            tuple(body.filters.file_names),
            tuple(body.filters.folders),
            tuple(body.filters.doc_ids),
            body.filters.include_superseded,
        )
        try:
            return AskResponse(**vars(asker.ask(body.query, admin, filters, body.top_k)))
        except NothingIndexed as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/documents", response_model=list[DocumentOut], tags=["documents"])
    def documents(admin: bool = Depends(is_admin)):
        """List every synced file, including those that were skipped and why."""
        index = indexes.current()
        old = index.superseded(index.visible(admin), date.today())
        return [
            DocumentOut(
                **{f: getattr(d, f) for f in DocumentOut.model_fields if f != "superseded"},
                superseded=d.doc_id in old,
            )
            for d in sorted(index.all_docs.values(), key=lambda d: d.path)
            if admin or not is_in_folder(d, settings.restricted_folders)
        ]

    @app.get("/health", tags=["health"])
    def health():
        index = indexes.current()
        return {
            "status": "ok",
            "ready": bool(index.docs),
            "needs_resync": bool(index.stale),
            "embedding_model": embedder.name,
            "answers": "llm" if settings.llm_enabled else "quote",
        }

    app.mount("/", WebFiles(directory=WEB_DIR, html=True), name="web")  # last, so the API routes win
    return app


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def __getattr__(name: str):
    """Build the app only when a server asks for it, so importing this module has no side effects."""
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
