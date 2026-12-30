"""The whole thing in a real browser: dashboard, coordinator, form filling and sending, against the
pretend employer in practice.py. Skipped when Chromium isn't installed (playwright install chromium)."""
import re
import socket
import threading
import time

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
        pytest.skip(str(e))
    yield b
    b.close()


@pytest.fixture(scope="module")
def employer():
    app = practice.site()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    app.state.base = f"http://127.0.0.1:{port}"
    yield app.state
    server.should_exit = True
    thread.join(5)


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
    assert {"filled", "sent"} <= {k for k in ("filled", "sent") if world.web.get(f"/jobs/{i}/files/{k}").status_code == 200}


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
