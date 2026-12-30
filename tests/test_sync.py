import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.conftest import ADMIN, SAMPLE


def reasons(report, key="skipped"):
    return {i["file"]: i["reason"] for i in report[key]}


def test_first_sync(nimbus):
    report = nimbus.first_report
    assert len(report["added"]) == 12 and not report["failed"]
    skipped = reasons(report)
    assert "password" in skipped["Edge_Cases/Board_Minutes_Locked.pdf"]
    assert "corrupt" in skipped["Edge_Cases/Corrupt_Report.pdf"]
    assert "empty" in skipped["Edge_Cases/Empty_Notes.txt"]
    assert "unsupported" in skipped["Edge_Cases/Office_Photo.png"]


def test_second_sync_downloads_nothing(nimbus, drive):
    before = drive.downloads()
    report = nimbus.sync()
    assert report["unchanged"] == 12 and len(report["skipped"]) == 4
    assert drive.downloads() == before and report["chunks_embedded"] == 0


def test_instructions_edit_rename_delete(nimbus, drive):
    """The steps in sync_changes/INSTRUCTIONS.txt."""
    nimbus.ask("What is our refund policy?")  # now cached
    drive.replace(nimbus.ids["Policies/Refund_Policy.pdf"], (SAMPLE / "sync_changes/Refund_Policy.pdf").read_bytes())
    drive.items[nimbus.ids["SOPs/IT_Security_SOP.txt"]]["name"] = "SOP-SEC-014.txt"
    drive.items[nimbus.ids["HR/Leave_Policy.docx"]]["trashed"] = True
    before = drive.downloads()

    report = nimbus.sync()
    assert report["updated"] == ["Policies/Refund_Policy.pdf"]
    assert report["renamed_or_moved"] == ["SOPs/IT_Security_SOP.txt -> SOPs/SOP-SEC-014.txt"]
    assert report["deleted"] == ["HR/Leave_Policy"]
    assert drive.downloads() == before + 1  # only the edited file

    assert "within 10 days" in nimbus.ask("What is our refund policy?")["answer"]
    assert nimbus.ask("What should I do if I lose my laptop?")["sources"] == ["SOP-SEC-014.txt"]
    assert not nimbus.ask("How many earned leaves does an intern get?")["found"]


def test_edited_google_doc(app, drive):
    from tests.docs import docx

    from app.connectors.base import GOOGLE_DOC

    doc = drive.add("Perks", docx("Perks", "Gym allowance is INR 900."), mime=GOOGLE_DOC)
    app.sync()
    drive.replace(doc, docx("Perks", "Gym allowance is INR 1,500."))
    assert app.sync()["updated"] == ["Perks"]
    assert "1,500" in app.ask("gym allowance")["answer"]


def test_unchanged_chunks_are_not_embedded_again(app, drive):
    sections = [f"# Topic {n}\n" + f"Rule {n} is about subject {n}. " * 20 for n in range(6)]
    doc = drive.add("rules.txt", "\n\n".join(sections).encode())
    app.sync()
    sections[3] = "# Topic 3\nCompletely new text here. " * 10
    drive.replace(doc, "\n\n".join(sections).encode())
    report = app.sync()
    assert report["chunks_reused"] >= 5 and 0 < report["chunks_embedded"] <= 2


# ---- failures ----


def test_listing_error_changes_nothing(nimbus, drive):
    """A half-read folder must not look like deleted files."""
    drive.errors[("list", drive.folders["Policies"])] = [(500, "backendError")] * 10
    assert "500" in nimbus.sync(expect=502)["detail"]
    assert nimbus.ask("What is our refund policy?")["found"]


@pytest.mark.parametrize("change", [{"trashed": True}, None])
def test_lost_root_folder_changes_nothing(nimbus, drive, change):
    if change:
        drive.items["root"].update(change)
    else:
        del drive.items["root"]
    nimbus.sync(expect=502)
    assert nimbus.ask("What is our refund policy?")["found"]


def test_sign_in_failure_is_explained(nimbus, drive):
    from google.auth.exceptions import TransportError

    drive.errors[("get", "root")] = [TransportError("no network")]
    assert "Could not sign in" in nimbus.sync(expect=502)["detail"]


def test_temporary_errors_are_retried(app, drive):
    fid = drive.add("a.txt", b"The parking code is 4417.")
    drive.errors[("list", "root")] = [(429, "rateLimitExceeded"), (503, "backendError")]
    drive.errors[("download", fid)] = [(500, "backendError"), (403, "userRateLimitExceeded")]
    assert app.sync()["added"] == ["a.txt"]


def test_failed_download_keeps_the_old_version_and_retries(app, drive):
    fid = drive.add("a.txt", b"The parking code is 4417.")
    app.sync()
    drive.replace(fid, b"The parking code is 9921.")
    drive.errors[("download", fid)] = [(500, "backendError")] * 10
    assert "download failed" in reasons(app.sync(), "failed")["a.txt"]
    assert "4417" in app.ask("parking code")["answer"]
    drive.errors.clear()
    assert app.sync()["updated"] == ["a.txt"]
    assert "9921" in app.ask("parking code")["answer"]


def test_failed_download_still_applies_a_move_to_restricted(app, drive):
    fid = drive.add("a.txt", b"The parking code is 4417.")
    secret = drive.folder("Restricted")
    app.sync()
    drive.items[fid]["parent"] = secret
    drive.replace(fid, b"The parking code is 9921.")
    drive.errors[("download", fid)] = [ConnectionResetError("reset")] * 10
    app.sync()
    assert app.ask("parking code", admin=True)["found"]
    assert not app.ask("parking code")["found"]


def test_file_deleted_during_sync(app, drive):
    gone = drive.add("gone.txt", b"Temporary text.")
    drive.add("kept.txt", b"The parking code is 4417.")
    drive.errors[("download", gone)] = [(404, "notFound")]
    report = app.sync()
    assert report["added"] == ["kept.txt"] and not report["failed"]


def test_download_disabled_by_owner(app, drive):
    fid = drive.add("a.pdf", b"%PDF")
    drive.errors[("download", fid)] = [(403, "cannotDownloadFile")]
    assert "disabled" in reasons(app.sync())["a.pdf"]


def test_replacing_a_file_with_a_broken_one_removes_the_old_text(app, drive):
    fid = drive.add("a.txt", b"The parking code is 4417.")
    app.sync()
    drive.replace(fid, b"")
    assert "empty" in reasons(app.sync())["a.txt"]
    assert app.client.post("/ask", json={"query": "parking code"}).status_code == 409


def test_file_too_large(make_app, drive):
    app = make_app(max_file_mb=1)
    drive.add("big.txt", b"x " * 600_000)
    before = drive.downloads()
    assert "MAX_FILE_MB" in reasons(app.sync())["big.txt"]
    assert drive.downloads() == before


def test_other_google_types_are_skipped(app, drive):
    drive.add("Budget", b"", mime="application/vnd.google-apps.spreadsheet")
    drive.add("Link", b"", mime="application/vnd.google-apps.shortcut")
    assert len(app.sync()["skipped"]) == 2


def test_missing_tesseract_is_reported_and_retried(make_app, drive):
    drive.add("scan.pdf", (SAMPLE / "drive_upload/Edge_Cases/Vendor_Agreement_Scanned.pdf").read_bytes())
    assert "Tesseract" in reasons(make_app(tesseract_cmd="/no/such/tesseract").sync(), "failed")["scan.pdf"]
    assert make_app(tesseract_cmd="tesseract").sync()["added"] == ["scan.pdf"]


def test_one_sync_at_a_time(app, drive):
    fid = drive.add("a.txt", b"The parking code is 4417.")
    inside, release = threading.Event(), threading.Event()
    original = drive.request

    def slow(uri, *args, **kwargs):
        if fid in uri:
            inside.set()
            release.wait(10)
        return original(uri, *args, **kwargs)

    drive.request = slow
    with ThreadPoolExecutor() as pool:
        first = pool.submit(app.sync)
        assert inside.wait(10)
        app.sync(expect=409)
        assert app.client.get("/sync-drive/status", headers=ADMIN).json()["state"] == "running"
        release.set()
        assert first.result()["added"] == ["a.txt"]
    app.sync()  # the slot is free again


def test_background_sync(app, drive):
    drive.add("a.txt", b"The parking code is 4417.")
    assert app.sync(expect=202, background=True)["state"] == "running"
    for _ in range(2000):
        status = app.client.get("/sync-drive/status", headers=ADMIN).json()
        if status["state"] not in ("running", "never_run"):
            break
    assert status["state"] == "completed" and status["report"]["added"] == ["a.txt"]


def test_changed_chunk_size_reprocesses_everything(make_app, drive):
    drive.add("a.txt", b"The parking code is 4417.")
    make_app().sync()
    changed = make_app(chunk_chars=400)
    assert changed.client.get("/health").json()["needs_resync"]
    assert "Call POST /sync-drive" in changed.client.post("/ask", json={"query": "parking"}).json()["detail"]
    assert changed.sync()["updated"] == ["a.txt"]
