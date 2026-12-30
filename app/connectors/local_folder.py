"""Reads a folder on disk. For demos and tests without Google credentials."""
from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path

from app.connectors.base import ConnectorError, FileGone, TemporaryFileError
from app.models import SourceFile


class LocalFolderConnector:
    def __init__(self, root: str):
        self.root = Path(root)

    def list_files(self) -> list[SourceFile]:
        if not self.root.is_dir():
            raise ConnectorError(f"LOCAL_FOLDER '{self.root}' does not exist or is not a folder")
        try:
            return [self._describe(p) for p in sorted(self.root.rglob("*")) if self._wanted(p)]
        except OSError as exc:
            raise ConnectorError(f"Could not read '{self.root}': {exc}") from exc

    def _wanted(self, path: Path) -> bool:
        rel = path.relative_to(self.root)
        # Symlinks are skipped: they can point outside the synced folder.
        return path.is_file() and not path.is_symlink() and not any(p.startswith(".") for p in rel.parts)

    def _describe(self, path: Path) -> SourceFile:
        rel = path.relative_to(self.root)
        stat = path.stat()
        return SourceFile(
            id="local-" + hashlib.sha256(rel.as_posix().encode()).hexdigest()[:24],
            name=path.name,
            mime_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            folders=rel.parts[:-1],
            fingerprint=hashlib.md5(path.read_bytes()).hexdigest(),
            size=stat.st_size,
            modified=str(int(stat.st_mtime)),
            source="local",
        )

    def download(self, file: SourceFile) -> bytes:
        try:
            return self.root.joinpath(*file.folders, file.name).read_bytes()
        except FileNotFoundError:
            raise FileGone(file.path) from None
        except OSError as exc:
            raise TemporaryFileError(str(exc)) from exc
