import re


def test_page_and_its_files_are_served(app):
    page = app.client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in page.headers["content-security-policy"]
    linked = re.findall(r'(?:src|href)="(/[^"]+\.(?:js|css))"', page.text)
    assert len(linked) == 2
    for path in linked:
        assert app.client.get(path).status_code == 200


def test_page_does_not_hide_the_api(app):
    assert app.client.get("/health").json()["status"] == "ok"
    assert app.client.get("/docs").status_code == 200
    assert app.client.get("/nothing-here").status_code == 404


def test_citations_contain_the_passage_behind_the_answer(nimbus):
    checked = 0
    for grade in range(1, 13):
        for tier in (1, 2, 3):
            reply = nimbus.ask(f"What is the hotel limit for grade G{grade} in a Tier {tier} city?")
            if reply["found"]:
                checked += 1
                assert reply["answer"] in reply["citations"][0]["snippet"]
    assert checked


def test_sync_without_a_key_when_allowed(make_app, drive):
    drive.add("Payroll.txt", b"Secret pay table.", drive.folder("Restricted"))
    app = make_app(sync_needs_key=False)
    assert app.client.post("/sync-drive").json()["added"] == ["[restricted file]"]
    assert app.client.get("/sync-drive/status").json()["state"] == "completed"
    # Only syncing is opened up. Restricted files stay locked and wrong keys are still refused.
    assert app.client.get("/documents").json() == []
    assert not app.ask("secret pay table")["found"]
    assert app.client.post("/sync-drive", headers={"X-API-Key": "nope"}).status_code == 401
