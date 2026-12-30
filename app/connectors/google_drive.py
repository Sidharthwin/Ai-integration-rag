"""Google Drive connector: read-only, recursive, works with My Drive and shared drives."""
from __future__ import annotations

import io
import json
import logging
import os
from pathlib import Path

import httplib2
from google.auth.exceptions import GoogleAuthError, RefreshError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from app.config import Settings
from app.connectors.base import (
    DOCX,
    GOOGLE_DOC,
    ConnectorError,
    FileGone,
    FileUnavailable,
    TemporaryFileError,
)
from app.models import SourceFile

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
FIELDS = "id,name,mimeType,md5Checksum,modifiedTime,size"
NETWORK_ERRORS = (httplib2.HttpLib2Error, OSError)

# 403 reasons that a retry will not fix.
PERMANENT_REASONS = {
    "cannotDownloadFile": "the owner has disabled downloading for this file",
    "exportSizeLimitExceeded": "the Google Doc is over Drive's export size limit",
    "cannotDownloadAbusiveFile": "Drive has flagged this file as malware or spam",
    "fileNotDownloadable": "Drive can't provide this file as a download",
    "insufficientFilePermissions": "the connected account can't download this file",
}


def load_credentials(settings: Settings):
    if settings.google_auth_mode == "service_account":
        from google.oauth2.service_account import Credentials

        path = Path(settings.service_account_file)
        if not path.is_file():
            raise ConnectorError(
                f"Service account key not found at '{path}'. See 'Connect Google Drive' in the README."
            )
        try:
            return Credentials.from_service_account_file(str(path), scopes=SCOPES)
        except (ValueError, KeyError) as exc:
            raise ConnectorError(f"'{path}' is not a valid service account key: {exc}") from exc

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    path = Path(settings.oauth_token_file)
    if not path.is_file():
        raise ConnectorError("Not signed in to Google. Run: python -m scripts.authorize_drive")
    try:
        creds = Credentials.from_authorized_user_file(str(path), SCOPES)
        if not creds.valid:
            creds.refresh(Request())
            try:
                write_private(path, creds.to_json())
            except OSError:
                log.warning("Could not save the refreshed Google token (read-only folder?)")
        return creds
    except (GoogleAuthError, ValueError) as exc:
        raise ConnectorError(
            "The saved Google sign-in has expired or was revoked. "
            "Run: python -m scripts.authorize_drive"
        ) from exc


def write_private(path: Path, text: str) -> None:
    """Write a secret so that only the current user can read it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


class GoogleDriveConnector:
    def __init__(self, service, folder_id: str, retries: int = 4, max_bytes: int = 25 * 1024 * 1024):
        self.service = service
        self.folder_id = folder_id
        self.retries = retries  # exponential backoff on 429, 5xx and rate-limit 403s
        self.max_bytes = max_bytes

    @classmethod
    def from_settings(cls, settings: Settings) -> "GoogleDriveConnector":
        if not settings.drive_folder_id:
            raise ConnectorError("DRIVE_FOLDER_ID is not set. Copy it from the folder's URL into .env")
        creds = load_credentials(settings)
        service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return cls(service, settings.drive_folder_id, max_bytes=settings.max_file_mb * 1024 * 1024)

    # ---- listing -------------------------------------------------------

    def list_files(self) -> list[SourceFile]:
        """List every file under the folder.

        Any error aborts the whole listing. A partial list would make the sync
        think the missing files had been deleted.
        """
        try:
            self._check_root()
            return self._walk()
        except RefreshError as exc:
            raise ConnectorError(f"Google rejected the credentials: {exc}") from exc
        except GoogleAuthError as exc:
            raise ConnectorError(f"Could not sign in to Google: {exc}") from exc
        except HttpError as exc:
            raise ConnectorError(f"Google Drive returned an error while listing files: {_describe(exc)}") from exc
        except NETWORK_ERRORS as exc:
            raise ConnectorError(f"Could not reach Google Drive: {exc}") from exc

    def _check_root(self) -> None:
        try:
            root = (
                self.service.files()
                .get(fileId=self.folder_id, fields="id,mimeType,trashed", supportsAllDrives=True)
                .execute(num_retries=self.retries)
            )
        except HttpError as exc:
            if exc.resp.status == 404:
                raise ConnectorError(
                    "The Drive folder was not found. Check DRIVE_FOLDER_ID and that the folder "
                    "is shared with the connected account (for a service account, its client_email)."
                ) from exc
            raise
        if root.get("mimeType") != FOLDER:
            raise ConnectorError("DRIVE_FOLDER_ID points to a file, not a folder")
        if root.get("trashed"):
            raise ConnectorError("The Drive folder is in the trash. Restore it, or set another DRIVE_FOLDER_ID")

    def _walk(self) -> list[SourceFile]:
        files: dict[str, SourceFile] = {}
        queue: list[tuple[str, tuple[str, ...]]] = [(self.folder_id, ())]
        visited: set[str] = set()
        while queue:
            folder_id, folders = queue.pop()
            if folder_id in visited:
                continue
            visited.add(folder_id)
            for item in self._children(folder_id):
                if item["mimeType"] == FOLDER:
                    queue.append((item["id"], (*folders, item["name"])))
                else:
                    files[item["id"]] = self._to_source_file(item, folders)
        return sorted(files.values(), key=lambda f: (f.path, f.id))

    def _children(self, folder_id: str):
        token = None
        while True:
            page = (
                self.service.files()
                .list(
                    q=f"'{folder_id}' in parents and trashed = false",
                    fields=f"nextPageToken,incompleteSearch,files({FIELDS})",
                    pageSize=1000,
                    pageToken=token,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute(num_retries=self.retries)
            )
            if page.get("incompleteSearch"):
                raise ConnectorError("Google Drive returned an incomplete file list. Try the sync again")
            yield from page.get("files", [])
            token = page.get("nextPageToken")
            if not token:
                return

    @staticmethod
    def _to_source_file(item: dict, folders: tuple[str, ...]) -> SourceFile:
        # Google Docs have no checksum, so their modified time stands in for it.
        return SourceFile(
            id=item["id"],
            name=item["name"],
            mime_type=item["mimeType"],
            folders=folders,
            fingerprint=item.get("md5Checksum") or f"modified:{item.get('modifiedTime', '')}",
            size=int(item["size"]) if item.get("size") else None,
            modified=item.get("modifiedTime", ""),
        )

    # ---- download ------------------------------------------------------

    def download(self, file: SourceFile) -> bytes:
        files = self.service.files()
        if file.mime_type == GOOGLE_DOC:
            # DOCX keeps headings and tables, which a plain text export loses.
            request = files.export_media(fileId=file.id, mimeType=DOCX)
        else:
            request = files.get_media(fileId=file.id, supportsAllDrives=True)
        buffer = io.BytesIO()
        if file.size == 0:
            return b""  # Drive answers a ranged request for an empty file with an error
        try:
            downloader = MediaIoBaseDownload(buffer, request, chunksize=5 * 1024 * 1024)
            done = False
            while not done:
                _, done = downloader.next_chunk(num_retries=self.retries)
                if buffer.tell() > self.max_bytes:
                    raise FileUnavailable("the file is over the MAX_FILE_MB limit")
        except HttpError as exc:
            status, reason = exc.resp.status, _reason(exc)
            if status == 404:
                raise FileGone(file.path) from exc
            if reason in PERMANENT_REASONS:
                raise FileUnavailable(PERMANENT_REASONS[reason]) from exc
            raise TemporaryFileError(_describe(exc)) from exc
        except (GoogleAuthError, *NETWORK_ERRORS) as exc:
            raise TemporaryFileError(f"network or sign-in error: {exc}") from exc
        return buffer.getvalue()


def _reason(exc: HttpError) -> str:
    try:
        return json.loads(exc.content)["error"]["errors"][0]["reason"]
    except (ValueError, KeyError, IndexError, TypeError):
        return ""


def _describe(exc: HttpError) -> str:
    hint = {
        "accessNotConfigured": " (enable the Google Drive API in your Google Cloud project)",
        "SERVICE_DISABLED": " (enable the Google Drive API in your Google Cloud project)",
    }.get(_reason(exc), "")
    return f"HTTP {exc.resp.status} {_reason(exc) or exc.reason}{hint}"
