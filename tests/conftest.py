from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from googleapiclient.discovery import build

from app.api.main import create_app
from app.config import Settings
from app.connectors.google_drive import GoogleDriveConnector
from app.embedding.embedder import WordLlamaEmbedder
from tests.fake_drive import FakeDrive

SAMPLE = Path(__file__).parent.parent / "sample_data"
ADMIN = {"X-API-Key": "test-admin-key"}


@pytest.fixture(scope="session")
def embedder():
    return WordLlamaEmbedder()


@pytest.fixture
def drive(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)  # no real waiting between retries
    return FakeDrive()


@pytest.fixture
def make_app(tmp_path, drive, embedder):
    def factory(**overrides):
        settings = Settings(data_dir=str(tmp_path / "data"), admin_api_key=ADMIN["X-API-Key"], **overrides)
        connector = lambda: GoogleDriveConnector(  # noqa: E731
            build("drive", "v3", http=drive), "root", max_bytes=settings.max_file_mb * 1024 * 1024
        )
        client = TestClient(create_app(settings, embedder, connector))

        def sync(expect=200, **params):
            response = client.post("/sync-drive", headers=ADMIN, params=params)
            assert response.status_code == expect, response.text
            return response.json()

        def ask(query, admin=False, **body):
            response = client.post("/ask", json={"query": query, **body}, headers=ADMIN if admin else {})
            assert response.status_code == 200, response.text
            return response.json()

        return SimpleNamespace(client=client, sync=sync, ask=ask)

    return factory


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def nimbus(app, drive):
    """The sample company, uploaded as its README says and synced once."""
    app.ids = drive.upload_folder(
        SAMPLE / "drive_upload", as_google_docs=("Compliance_Policy.docx", "Leave_Policy.docx")
    )
    app.first_report = app.sync()
    return app


@pytest.fixture
def llm():
    """A local OpenAI-compatible server. Set .replies; read .requests."""
    state = SimpleNamespace(replies=[], requests=[])

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            state.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            reply = state.replies.pop(0) if len(state.replies) > 1 else state.replies[0]
            status, text = reply if isinstance(reply, tuple) else (200, reply)
            body = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.settings = {"llm_base_url": f"http://127.0.0.1:{server.server_port}/v1", "llm_model": "fake"}
    yield state
    server.shutdown()
