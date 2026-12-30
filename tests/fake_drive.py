"""A stand-in for the Drive v3 HTTP API. The real Google client library talks to it."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httplib2

from app.connectors.base import DOCX, GOOGLE_DOC

FOLDER = "application/vnd.google-apps.folder"
MIME = {".pdf": "application/pdf", ".txt": "text/plain", ".docx": DOCX, ".png": "image/png"}


class FakeDrive:
    def __init__(self, page_size: int = 2):
        self.page_size = page_size  # small, so listing has to follow page tokens
        self.items: dict[str, dict] = {"root": {"id": "root", "name": "Root", "mimeType": FOLDER, "parent": None}}
        self.content: dict[str, bytes] = {}
        self.errors: dict[tuple[str, str], list] = {}  # (action, id) -> [(status, reason) | Exception]
        self.calls: list[tuple[str, str]] = []
        self.clock = 0

    # ---- what a person would do in Drive ----

    def _touch(self) -> str:
        self.clock += 1
        return f"2026-12-01T00:{self.clock // 60:02}:{self.clock % 60:02}.000Z"

    def folder(self, name: str, parent: str = "root") -> str:
        fid = f"folder-{len(self.items)}"
        self.items[fid] = {"id": fid, "name": name, "mimeType": FOLDER, "parent": parent}
        return fid

    def add(self, name: str, data: bytes, parent: str = "root", mime: str | None = None) -> str:
        fid = f"file-{len(self.items)}"
        self.items[fid] = {
            "id": fid, "name": name, "parent": parent, "mimeType": mime or MIME.get(Path(name).suffix, "application/octet-stream"),
        }
        self.replace(fid, data)
        return fid

    def replace(self, fid: str, data: bytes) -> None:
        self.content[fid] = data
        self.items[fid]["modifiedTime"] = self._touch()
        if not self.items[fid]["mimeType"].startswith("application/vnd.google-apps."):
            self.items[fid].update(md5Checksum=hashlib.md5(data).hexdigest(), size=str(len(data)))

    def upload_folder(self, root: Path, as_google_docs: tuple[str, ...] = ()) -> dict[str, str]:
        ids, folders = {}, {(): "root"}
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if path.is_dir():
                folders[rel.parts] = self.folder(path.name, folders[rel.parts[:-1]])
            elif path.name in as_google_docs:
                ids[rel.as_posix()] = self.add(path.stem, path.read_bytes(), folders[rel.parts[:-1]], GOOGLE_DOC)
            else:
                ids[rel.as_posix()] = self.add(path.name, path.read_bytes(), folders[rel.parts[:-1]])
        self.folders = {"/".join(k): v for k, v in folders.items()}
        return ids

    def downloads(self) -> int:
        return sum(action in ("download", "export") for action, _ in self.calls)

    # ---- HTTP ----

    def request(self, uri, method="GET", body=None, headers=None, **_):
        assert method == "GET", "the connector must be read-only"
        url = urlparse(uri)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        match = re.search(r"/files(?:/([^/]+))?(/export)?$", url.path)
        fid = match.group(1)
        if fid is None:
            action, fid = "list", re.match(r"'([^']+)' in parents", query["q"]).group(1)
        elif match.group(2):
            action = "export"
        else:
            action = "download" if query.get("alt") == "media" else "get"
        self.calls.append((action, fid))

        queued = self.errors.get((action, fid))
        if queued:
            error = queued.pop(0)
            if isinstance(error, Exception):
                raise error
            return self._error(*error)
        if fid not in self.items:
            return self._error(404, "notFound")
        if action == "get":
            return self._json(self.items[fid])
        if action == "list":
            return self._list(fid, query)
        if action == "export":
            assert query["mimeType"] == DOCX
        return self._respond(200, self.content[fid])

    def _list(self, folder: str, query: dict):
        assert "trashed = false" in query["q"]
        assert query["supportsAllDrives"] == query["includeItemsFromAllDrives"] == "true"
        found = [i for i in self.items.values() if i.get("parent") == folder and not i.get("trashed")]
        start = int(query.get("pageToken", 0))
        page = {"files": found[start : start + self.page_size]}
        if start + self.page_size < len(found):
            page["nextPageToken"] = str(start + self.page_size)
        return self._json(page)

    def _json(self, data):
        return self._respond(200, json.dumps(data).encode())

    def _error(self, status, reason):
        payload = {"error": {"code": status, "message": reason, "errors": [{"reason": reason}]}}
        return self._respond(status, json.dumps(payload).encode())

    @staticmethod
    def _respond(status, content):
        return httplib2.Response({"status": status, "content-length": str(len(content))}), content
