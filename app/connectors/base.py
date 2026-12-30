from __future__ import annotations

from typing import Protocol

from app.models import SourceFile

GOOGLE_DOC = "application/vnd.google-apps.document"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class ConnectorError(RuntimeError):
    """The source as a whole can't be read. The sync stops and changes nothing."""


class FileGone(Exception):
    """The file was deleted between listing and download."""


class FileUnavailable(Exception):
    """This file can never be downloaded as it is (e.g. download disabled by the owner)."""


class TemporaryFileError(Exception):
    """Download failed, but trying again on the next sync may work."""


class Connector(Protocol):
    def list_files(self) -> list[SourceFile]: ...

    def download(self, file: SourceFile) -> bytes: ...


def file_kind(name: str, mime_type: str) -> str | None:
    """Return pdf | docx | gdoc | text, or None when the type isn't supported."""
    ext = name.rsplit(".", 1)[-1].casefold() if "." in name else ""
    if mime_type == GOOGLE_DOC:
        return "gdoc"
    if mime_type.startswith("application/vnd.google-apps."):
        return None
    if mime_type == "application/pdf" or ext == "pdf":
        return "pdf"
    if mime_type == DOCX or ext == "docx":
        return "docx"
    if mime_type in ("text/plain", "text/markdown") or ext in ("txt", "md"):
        return "text"
    return None
