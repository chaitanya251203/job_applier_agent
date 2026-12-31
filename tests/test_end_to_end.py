"""The whole thing in a real browser: dashboard, coordinator, form filling and sending, against the
pretend employer in practice.py. Skipped when Chromium isn't installed (playwright install chromium)."""
import os
import re
import shutil
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from pypdf import PdfReader

from jobagents import practice
from jobagents.app import create_app
from jobagents.coordinator import Coordinator
from jobagents.forms import NeedsUser
from jobagents.worker import Browser


@pytest.fixture(scope="module")
def browser():
    b = Browser()
    try:
        b()
    except NeedsUser as e:
        if os.environ.get("NEED_BROWSER"):
            raise
        pytest.skip(str(e))
    yield b
    b.close()


def keep(name, path):
    """Copies a picture or PDF out, when asked to, so a person can look at it."""
    if folder := os.environ.get("PICTURES"):
        Path(folder).mkdir(exist_ok=True)
        shutil.copy(path, Path(folder) / f"{name}{Path(path).suffix}")


def start(app):
    """Runs a site on a free port. Returns its address and how to stop it."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)

    def stop():
        server.should_exit = True
        thread.join(5)
    return f"http://127.0.0.1:{port}", stop


@pytest.fixture(scope="module")
def employer():
    app = practice.site()
    app.state.base, stop = start(app)
    yield app.state
    stop()


@pytest.fixture
def world(cfg, db, browser, employer):
    employer.received.clear()
    employer.changed = False
    cfg.limits.auto_prepare_per_run = 0
    c = Coordinator(cfg, db, practice.PretendModel(), browser, fetch=lambda cfg, err: practice.jobs(employer.base))
    c.search()
    web = TestClient(create_app(cfg, db), base_url="http://localhost")
    return World(c, db, web, employer)


class World:
    """The user's side: presses the dashboard's buttons, then lets the worker do its queue."""

    def __init__(self, c, db, web, employer):
        self.c, self.db, self.web, self.employer = c, db, web, employer
        self.token = re.search(r'name="token" value="([^"]+)"', web.get("/").text)[1]

    def id(self, opening):
        return next(r["id"] for r in self.db.by_status("shortlisted", "low_match", limit=99)
                    if r["job"]["external_id"] == str(opening))

    def press(self, i, action, **data):
        r = self.web.post(f"/jobs/{i}/{action}", data={"token": self.token, **data})
        assert r.status_code == 200, r.text
        while self.c.step():
            pass
        return self.db.get(i)

    def answer(self, row, **changes):
        """Sends the answers form as the page has it, with some boxes changed (matched by label)."""
        data = {}
        for n, (f, a) in enumerate(zip(row["form"]["fields"], row["form"]["answers"])):
            value = next((v for k, v in changes.items() if k in f["label"].lower()), a["value"])
            if value and f["kind"] != "file":
                data[f"a{n}"] = value
        return self.press(row["id"], "answers", **data)

    def approve(self, i):
        return self.press(i, "approve", seen=re.search(r'name="seen" value="(\w+)"', self.web.get(f"/jobs/{i}").text)[1])


def test_from_search_to_sent(world):
    i = world.id(1)
    row = world.press(i, "prepare")
    assert row["status"] == "awaiting_approval", row["note"]
    got = {f["label"]: a["value"] for f, a in zip(row["form"]["fields"], row["form"]["answers"])}
    assert got["Full name"] == "Asha Rao" and got["Years of experience"] == "3 to 5 years"
    assert got["Do you need visa sponsorship?"] == "No"  # from the saved answers, never from the model
    assert got["I agree to the privacy policy"] == ""  # only the user can tick this
    assert world.employer.received == []

    pdf = PdfReader(row["form"]["files"]["resume"])
    text = "\n".join(p.extract_text() for p in pdf.pages)
    assert "Asha Rao" in text and "Lotus Retail" in text and "30%" in text

    world.answer(row, privacy="yes")
    assert world.employer.received == []  # still nothing before approval
    row = world.approve(i)
    assert row["status"] == "submitted", row["note"]
    assert "thank you for applying" in row["note"]

    sent, = world.employer.received
    assert sent["name"] == "Asha Rao" and sent["email"] == "asha.rao@example.com"
    assert (sent["years"], sent["visa"], sent["terms"]) == ("b", "n", "on")
    assert "news" not in sent  # the site had ticked its newsletter, the user hadn't
    assert sent["resume"]["name"] == "Asha_Rao_resume.pdf" and sent["resume"]["bytes"] > 1000
    assert sent["cover"]["name"] == "Asha_Rao_cover_letter.pdf"
    for k in ("filled", "sent"):
        assert world.web.get(f"/jobs/{i}/files/{k}").status_code == 200
        keep(f"form-{k}", world.c.cfg.data / "documents" / str(i) / f"{k}.png")
    for k, path in row["form"]["files"].items():
        keep(k, path)


def test_human_check_goes_to_the_user(world):
    row = world.press(world.id(2), "prepare")
    assert row["status"] == "needs_you" and "human check" in row["note"]
    assert row["form"]["files"]["resume"] and world.employer.received == []


def test_silent_site_is_never_called_sent_or_sent_twice(world):
    row = world.press(world.id(3), "prepare")
    world.answer(row, privacy="yes")
    row = world.approve(row["id"])
    assert row["status"] == "check_submission"  # its footer says "thank you for your interest" on every page
    assert len(world.employer.received) == 1


def test_new_question_after_filling_stops_the_send(world):
    row = world.press(world.id(4), "prepare")
    world.answer(row, privacy="yes")
    row = world.approve(row["id"])
    assert row["status"] == "needs_you" and "something new" in row["note"]
    assert row["submitted_at"] is None and world.employer.received == []


def test_site_that_needs_an_account_goes_to_the_user(world):
    row = world.press(world.id(5), "prepare")
    assert row["status"] == "needs_you" and "account" in row["note"]


def test_form_that_changed_after_approval_is_not_sent(world):
    row = world.press(world.id(1), "prepare")
    world.answer(row, privacy="yes")
    world.employer.changed = True
    row = world.approve(row["id"])
    assert row["status"] == "needs_you" and "changed this form" in row["note"]
    assert world.employer.received == []
    row = world.press(row["id"], "prepare")  # "Try again" shows the new question
    assert row["status"] == "awaiting_approval"
    assert "Expected salary" in [f["label"] for f in row["form"]["fields"]]


def test_the_dashboard_itself_in_the_browser(world, browser, tmp_path):
    """Everything the user does, by clicking."""
    i = world.id(1)
    base, stop = start(create_app(world.c.cfg, world.db))
    page = browser().new_page()

    def click(words):
        page.get_by_role("button", name=words, exact=True).first.click()
        page.wait_for_load_state()

    def picture(name):
        page.screenshot(path=str(tmp_path / f"{name}.png"), full_page=True)
        keep(name, tmp_path / f"{name}.png")

    try:
        page.goto(f"{base}/jobs/{i}")
        click("Prepare application")
        world.c.step()
        page.goto(f"{base}/jobs/{i}")
        picture("dashboard-job")
        boxes = [f["label"] for f in world.db.get(i)["form"]["fields"]]
        page.locator(f"input[name=a{boxes.index('I agree to the privacy policy')}]").set_checked(True)
        page.locator(f"textarea[name=a{boxes.index('Why do you want to work here?')}]").fill("Because of the buses.")
        click("Save answers")
        click("Approve and send")
        assert world.db.get(i)["status"] == "approved"
        assert world.employer.received == []
        world.c.step()
        page.goto(base)
        picture("dashboard-home")
        assert "Submitted" in page.locator("main").inner_text()
        assert world.employer.received[0]["why"] == "Because of the buses."
    finally:
        page.close()
        stop()
