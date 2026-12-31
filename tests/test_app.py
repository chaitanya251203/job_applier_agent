import re

import pytest
from fastapi.testclient import TestClient

from jobagents.app import create_app
from jobagents.coordinator import digest
from jobagents.models import Job
from tests.test_coordinator import c, ready  # noqa: F401


@pytest.fixture
def web(cfg, db):
    return TestClient(create_app(cfg, db), base_url="http://localhost", follow_redirects=True)


def token(web, page="/"):
    return re.search(r'name="token" value="([^"]+)"', web.get(page).text)[1]


def test_whole_approval_on_the_page(web, c, db):
    c.search()
    i = db.by_status("prepare_requested")[0]["id"]
    c.prepare(i)
    page = web.get(f"/jobs/{i}").text
    assert "still need" in page and "Approve and send" not in page  # salary isn't answered yet
    assert "Dear Practice Co team" in page
    page = web.post(f"/jobs/{i}/answers", data={"token": token(web), "a0": "Asha Rao", "a2": "12 LPA"}).text
    assert "Approve and send" in page and "jobs.example" in page and "typed by you" in page
    seen = re.search(r'name="seen" value="(\w+)"', page)[1]
    assert web.post(f"/jobs/{i}/approve", data={"token": token(web), "seen": seen}).status_code == 200
    assert db.get(i)["status"] == "approved"
    assert web.get(f"/jobs/{i}/files/resume").status_code == 200


def test_approving_an_old_page_is_refused(web, c, db):
    i = ready(c, db)
    seen = digest(db.get(i))
    web.post(f"/jobs/{i}/answers", data={"token": token(web), "a0": "Asha Rao", "a2": "15 LPA"})
    r = web.post(f"/jobs/{i}/approve", data={"token": token(web), "seen": seen})
    assert r.status_code == 409 and "changed while the page was open" in r.text
    assert db.get(i)["status"] == "awaiting_approval"


def test_other_websites_cant_press_buttons(web, c, db):
    i = ready(c, db)
    r = web.post(f"/jobs/{i}/approve", data={"seen": digest(db.get(i))})
    assert r.status_code == 403 and db.get(i)["status"] == "awaiting_approval"
    assert web.get("/", headers={"host": "evil.example"}).status_code == 400


def test_job_text_cant_run_on_the_page(web, db):
    i = db.add_job(Job(source="s", external_id="1", title="<script>alert(1)</script>", company="C",
                       url="javascript:alert(1)", apply_url="javascript:alert(1)", description="<img src=x onerror=a()>"))
    db.move(i, ("found",), "needs_you")
    for page in ("/", f"/jobs/{i}"):
        text = web.get(page).text
        assert "<script>" not in text and "javascript:" not in text and "<img" not in text
    assert "default-src 'none'" in web.get("/").headers["content-security-policy"]


def test_unclear_send_is_settled_by_the_user(web, c, db):
    i = ready(c, db)
    db.move(i, ("awaiting_approval",), "check_submission")
    db.update(i, submitted_at="2026-12-30T00:00:00+00:00")
    web.post(f"/jobs/{i}/not_sent", data={"token": token(web)})
    row = db.get(i)
    assert row["status"] == "awaiting_approval" and row["submitted_at"] is None  # needs a new approval


def test_only_known_files_are_served(web, c, db):
    i = ready(c, db)
    assert web.get(f"/jobs/{i}/files/../../../resume.txt").status_code == 404
    assert web.get(f"/jobs/{i}/files/profile").status_code == 404


def test_search_button_wakes_the_worker(cfg, db):
    woken = []
    web = TestClient(create_app(cfg, db, lambda: woken.append(1)), base_url="http://localhost")
    web.post("/search", data={"token": token(web)})
    assert db.get_kv("search_requested") == "1" and woken


def test_password(cfg, db):
    web = TestClient(create_app(cfg, db, password="long secret"), base_url="http://localhost")
    assert web.get("/").status_code == 401
    assert web.get("/", auth=("me", "wrong")).status_code == 401
    assert web.get("/", auth=("me", "long secret")).status_code == 200


def test_open_to_others_needs_a_password(cfg, db):
    cfg.dashboard.host = "0.0.0.0"
    with pytest.raises(SystemExit):
        create_app(cfg, db)


def test_a_link_cant_put_words_on_the_page(web, c, db):
    i = ready(c, db)
    r = web.get(f"/jobs/{i}?error=call+this+number&status=500")
    assert r.status_code == 200 and "call this number" not in r.text
