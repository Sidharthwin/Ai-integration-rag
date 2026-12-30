from tests.conftest import ADMIN

SALARY = "What is the CEO's salary?"


def test_restricted_documents_need_the_admin_key(nimbus):
    assert "1,20,00,000" in nimbus.ask(SALARY, admin=True)["answer"]
    # The admin's cached answer must not be served to anyone else.
    assert not nimbus.ask(SALARY)["found"]
    # A filter can narrow access but never widen it.
    assert not nimbus.ask(SALARY, filters={"folders": ["Restricted"]})["found"]
    assert not nimbus.ask(SALARY, filters={"file_names": ["Leadership_Compensation.txt"]})["found"]


def test_restricted_names_are_hidden(nimbus):
    assert "Leadership" not in nimbus.client.get("/documents").text
    assert "Leadership" in nimbus.client.get("/documents", headers=ADMIN).text


def test_open_sync_hides_restricted_names(tmp_path, embedder, drive):
    from fastapi.testclient import TestClient
    from googleapiclient.discovery import build

    from app.api.main import create_app
    from app.config import Settings
    from app.connectors.google_drive import GoogleDriveConnector

    fid = drive.add("Payroll.txt", b"Secret pay table.", drive.folder("Restricted"))
    client = TestClient(
        create_app(
            Settings(data_dir=str(tmp_path)), embedder, lambda: GoogleDriveConnector(build("drive", "v3", http=drive), "root")
        )
    )
    assert client.post("/sync-drive").json()["added"] == ["[restricted file]"]
    drive.items[fid]["name"] = "Payroll2.txt"
    drive.items[fid]["parent"] = "root"
    assert client.post("/sync-drive").json()["renamed_or_moved"] == ["[restricted file]"]
    # With no admin key set, nobody is an admin.
    assert client.post("/ask", json={"query": "x"}, headers={"X-API-Key": "guess"}).status_code == 401


def test_restriction_covers_subfolders_and_any_case(app, drive):
    inner = drive.folder("2026", drive.folder("RESTRICTED"))
    drive.add("a.txt", b"The parking code is 4417.", inner)
    app.sync()
    assert not app.client.get("/documents").json()
    assert app.ask("parking code", admin=True)["found"]


def test_wrong_or_missing_key(nimbus):
    wrong = {"X-API-Key": "nope"}
    assert nimbus.client.post("/ask", json={"query": "refund"}, headers=wrong).status_code == 401
    assert nimbus.client.post("/sync-drive").status_code == 401
    assert nimbus.client.get("/sync-drive/status").status_code == 401


def test_bad_requests(nimbus):
    for body in ({}, {"query": ""}, {"query": "  ?! "}, {"query": "x" * 2001}, {"query": 5}, {"query": "a", "top_k": 0},
                 {"query": "a", "filters": {"folder": "HR"}}):
        assert nimbus.client.post("/ask", json=body).status_code == 422, body


def test_ask_before_sync(app):
    response = app.client.post("/ask", json={"query": "refund policy"})
    assert response.status_code == 409 and "sync-drive" in response.json()["detail"]


def policy(version: str, effective: str, days: int) -> bytes:
    return f"Return Policy\nPolicy code POL-RET-001. Version {version}. Effective {effective}.\n\nReturns are accepted for {days} days.".encode()


def test_future_version_waits_until_it_takes_effect(app, drive):
    drive.add("now.txt", policy("1.0", "1 January 2025", 20))
    drive.add("next.txt", policy("2.0", "1 January 2090", 5))
    app.sync()
    assert "20 days" in app.ask("how many days are returns accepted")["answer"]


def test_versions_compare_as_numbers(app, drive):
    drive.add("a.txt", policy("9.0", "1 January 2025", 20))
    drive.add("b.txt", policy("10.0", "1 January 2025", 25))
    app.sync()
    assert "25 days" in app.ask("how many days are returns accepted")["answer"]


def test_same_name_in_two_folders(app, drive):
    drive.add("notes.txt", b"The Pune office parking code is 4417.", drive.folder("Pune"))
    drive.add("notes.txt", b"The Delhi office parking code is 9921.", drive.folder("Delhi"))
    app.sync()
    result = app.ask("Delhi office parking code")
    assert "9921" in result["answer"] and result["citations"][0]["path"] == "Delhi/notes.txt"


def test_restricted_copy_does_not_hide_the_public_one(app, drive):
    drive.add("a.txt", b"The parking code is 4417.", drive.folder("Restricted"))
    drive.add("a longer name.txt", b"The parking code is 4417.")
    app.sync()
    assert app.ask("parking code")["sources"] == ["a longer name.txt"]
