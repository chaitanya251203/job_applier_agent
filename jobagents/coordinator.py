"""The coordinator: runs the agents in order and stops wherever the user has to decide.

    found -> shortlisted -> prepare_requested -> awaiting_approval -> approved -> submitted

Preparing only reads the employer's form. Nothing is typed into it or uploaded until the user has
approved that exact application, and what gets sent is checked against what was approved.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from .agents import answer_form, build_profile, fit, match, read_resume, review, tailored, write
from .config import Config
from .db import DB, now
from .documents import render
from .forms import Form, FormChanged, NeedsUser, Uncertain
from .llm import LLM, LLMError
from .models import Draft, Field, FieldAnswer, Job, Profile
from .sources import fetch_all, passes

ROUNDS = 3  # drafts the reviewer may send back before the user is asked


class NotAllowed(Exception):
    """The dashboard asked for something that isn't possible right now."""


# ---------------------------------------------------------------- what the user approves
def _file_hash(path: str) -> str:
    p = Path(path)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else "gone"


def digest(row: dict) -> str:
    """A fingerprint of everything that would be sent. If it differs from the approved one, nothing goes out."""
    form = row["form"] or {}
    what = {"to": [row["job"]["apply_url"], form.get("url")], "fields": form.get("fields"),
            "answers": form.get("answers"), "files": {k: _file_hash(v) for k, v in (form.get("files") or {}).items()}}
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()


def unanswered(row: dict) -> list[str]:
    """Required questions that still have no answer."""
    form = row["form"] or {}
    have = {a["key"] for a in form.get("answers", []) if a["value"] and not (a["value"] == "no" and
            a["key"].startswith("checkbox|"))}
    return [f["label"] or "a box with no name" for f in form.get("fields", [])
            if f["required"] and f["key"] not in have
            and not (f.get("default") and f["kind"] != "checkbox")]


def approve(db: DB, job_id: int, seen: str) -> None:
    """`seen` is the fingerprint of the page the user was looking at when they pressed approve."""
    row = db.get(job_id)
    if not row or row["status"] != "awaiting_approval":
        raise NotAllowed("This one isn't waiting for approval any more.")
    if seen != digest(row):
        raise NotAllowed("This application changed while the page was open. Look it over again.")
    if missing := unanswered(row):
        raise NotAllowed("Still needs your answer: " + "; ".join(missing))
    db.update(job_id, form={**row["form"], "approved": {"digest": seen, "at": now()}})
    if db.move(job_id, ("awaiting_approval",), "approved"):
        db.log(job_id, "you", "Approved")


def save_answers(db: DB, job_id: int, values: dict[str, str]) -> None:
    """The user's own answers, typed on the dashboard. Keyed by the field's place in the list."""
    row = db.get(job_id)
    if not row or row["status"] != "awaiting_approval":
        raise NotAllowed("This one can't be changed any more.")
    fields = [Field(**f) for f in row["form"]["fields"]]
    answers = [FieldAnswer(**a) for a in row["form"]["answers"]]
    for i, (f, a) in enumerate(zip(fields, answers)):
        if f.kind in ("file", "password"):
            continue
        value = values.get(f"a{i}")
        if value is None:
            if f.kind != "checkbox":
                continue
            value = "no" if a.value else ""  # an empty tick box isn't sent by the browser at all
        value = value.replace("\r\n", "\n").strip()
        if value and fit(f, value) is None:
            raise NotAllowed(f"'{value}' isn't a choice for '{f.label}'.")
        value = fit(f, value) if value else ""
        if value != a.value:
            a.value, a.source = value, "you"
    form = {k: v for k, v in row["form"].items() if k != "approved"}
    db.update(job_id, form={**form, "answers": [a.model_dump() for a in answers]})


def ask_again(db: DB, job_id: int, note: str = "") -> None:
    """Prepare (again), optionally with a change the user wants."""
    row = db.get(job_id)
    if not row:
        raise NotAllowed("No such job.")
    wishes = [note.strip()] if note.strip() else []
    if wishes and row["draft"]:
        db.update(job_id, review={"approved": False, "problems": wishes, "from_you": True})
    if not db.move(job_id, ("shortlisted", "low_match", "awaiting_approval", "needs_you"), "prepare_requested"):
        raise NotAllowed("This one is already being worked on or was already sent.")
    db.log(job_id, "you", f"Asked for changes: {note.strip()}" if wishes else "Asked to prepare this one")


# ---------------------------------------------------------------- the work
class Coordinator:
    def __init__(self, cfg: Config, db: DB, llm: LLM, browser: Callable | None = None,
                 fetch: Callable = fetch_all):
        self.cfg, self.db, self.llm, self.browser, self.fetch = cfg, db, llm, browser, fetch

    # ------------------------------------------------------------ profile
    def resume_text(self) -> str:
        return read_resume(self.cfg.resume)

    def profile(self) -> Profile:
        """Built once per resume file. Saved so the user can read it and fix it by hand."""
        mark = _file_hash(self.cfg.resume)
        path = self.cfg.data / "profile.json"
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["resume"] == mark:
                return Profile(**saved["profile"])
        p = build_profile(self.llm, self.resume_text())
        path.write_text(json.dumps({"resume": mark, "profile": p.model_dump()}, indent=2, ensure_ascii=False),
                        encoding="utf-8")
        self.db.log(None, "profile", "Read your resume")
        return p

    # ------------------------------------------------------------ search and score
    def search(self) -> tuple[int, int]:
        """Returns how many jobs are new and how many of the scored ones were shortlisted."""
        problems: list[str] = []
        new = sum(1 for j in self.fetch(self.cfg, problems.append)
                  if passes(j, self.cfg.search) and self.db.add_job(j))
        for p in problems:
            self.db.log(None, "finder", p)
        self.db.log(None, "finder", f"{new} new job{'' if new == 1 else 's'} found")
        return new, self.score()

    def score(self) -> int:
        limits, good = self.cfg.limits, []
        waiting = self.db.by_status("found", limit=limits.max_scored_per_run)
        if not waiting:
            return 0
        try:
            profile = self.profile()
            for row in waiting:
                m = match(self.llm, profile, Job(**row["job"]), self.cfg.search.work_countries)
                self.db.update(row["id"], score=m.score, match=m.model_dump())
                fits = m.score >= limits.shortlist_score
                self.db.move(row["id"], ("found",), "shortlisted" if fits else "low_match")
                self.db.log(row["id"], "matcher", f"Scored {m.score}")
                if fits:
                    good.append((m.score, row["id"]))
        except (LLMError, ValueError, OSError) as e:  # the rest stay in the queue for the next search
            self.db.log(None, "matcher", f"Stopped scoring: {e}")
        for _, i in sorted(good, reverse=True)[:limits.auto_prepare_per_run]:
            self.db.move(i, ("shortlisted",), "prepare_requested")
        return len(good)

    # ------------------------------------------------------------ the queue
    def step(self) -> bool:
        """Does one queued piece of work. False when there's nothing to do."""
        if self._sends_left() > 0:
            for row in self.db.by_status("approved", limit=1):
                self.submit(row["id"])
                return True
        for row in self.db.by_status("prepare_requested", limit=1):
            self.prepare(row["id"])
            return True
        return False

    def _sends_left(self) -> int:
        midnight = datetime.now(ZoneInfo(self.cfg.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
        since = midnight.astimezone(timezone.utc).isoformat(timespec="seconds")
        return self.cfg.limits.max_submissions_per_day - self.db.submitted_since(since)

    # ------------------------------------------------------------ prepare
    def prepare(self, job_id: int) -> None:
        if not self.db.move(job_id, ("prepare_requested",), "preparing"):
            return
        try:
            self._prepare(job_id)
            to, note = "awaiting_approval", ""
        except NeedsUser as e:
            to, note = "needs_you", str(e)
        except (LLMError, ValueError) as e:
            to, note = "needs_you", f"I couldn't prepare this one. {e}"
        except Exception as e:
            to, note = "needs_you", f"Something broke while preparing this one ({type(e).__name__}). You can try again."
            self.db.log(job_id, "coordinator", f"{type(e).__name__}: {e}")
        self.db.move(job_id, ("preparing",), to, note)
        self.db.log(job_id, "coordinator", note or "Ready for your approval")

    def _prepare(self, job_id: int) -> None:
        row = self.db.get(job_id)
        job, profile, resume = Job(**row["job"]), self.profile(), self.resume_text()
        self.db.update(job_id, form=None)
        draft = self._draft(job_id, row, job, profile, resume)
        browser = self.browser()
        files = render(browser, tailored(profile, draft), draft.cover_letter,
                       self.cfg.data.resolve() / "documents" / str(job_id))
        self.db.update(job_id, form={"files": files})
        page = browser.new_page()
        try:
            form = Form(page).open(job.apply_url)
            answers = answer_form(self.llm, form.fields, profile, draft, job, self.cfg.answers)
            self.db.update(job_id, form={"files": files, "url": page.url,
                                         "fields": [f.model_dump() for f in form.fields],
                                         "answers": [a.model_dump() for a in answers]})
        finally:
            page.close()

    def _draft(self, job_id: int, row: dict, job: Job, profile: Profile, resume: str) -> Draft:
        """Writer and reviewer go back and forth until every claim holds up."""
        last, mark = row["review"] or {}, _file_hash(self.cfg.resume)
        if row["draft"] and last.get("approved") and last.get("resume") == mark:
            return Draft(**row["draft"])  # only the form needed another look
        asked = last.get("problems", []) if last.get("from_you") else []
        draft = Draft(**row["draft"]) if asked else None
        problems = asked
        for n in range(1, ROUNDS + 1):
            draft = write(self.llm, profile, job, problems, draft)
            r = review(self.llm, profile, resume, draft, job)
            self.db.log(job_id, "reviewer", f"Draft {n}: " + ("every claim checks out" if r.approved
                        else f"{len(r.problems)} problem{'' if len(r.problems) == 1 else 's'}"))
            if r.approved:
                break
            problems = asked + r.problems
        self.db.update(job_id, draft=draft.model_dump(), review={**r.model_dump(), "resume": mark})
        if not r.approved:
            raise NeedsUser("The reviewer found claims your resume doesn't back up, so I stopped here.")
        return draft

    # ------------------------------------------------------------ submit
    def submit(self, job_id: int) -> None:
        """Sends one approved application, once. Anything unclear goes back to the user."""
        if not self.db.move(job_id, ("approved",), "submitting"):
            return
        row = self.db.get(job_id)
        if (row["form"] or {}).get("approved", {}).get("digest") != digest(row):
            self.db.move(job_id, ("submitting",), "awaiting_approval",
                         "Something changed after you approved this. Look it over again.")
            return
        self.db.update(job_id, submitted_at=now())  # counted before the click, so the daily limit can't be passed
        form, page = None, None
        shots = self.cfg.data.resolve() / "documents" / str(job_id)
        try:
            page = self.browser().new_page()
            form = Form(page)
            form.open(row["job"]["apply_url"])
            if urlparse(page.url).netloc != urlparse(row["form"]["url"]).netloc:
                raise FormChanged("The apply link now leads to a different site than the one you approved.")
            form.check_same([Field(**f) for f in row["form"]["fields"]])
            form.fill([FieldAnswer(**a) for a in row["form"]["answers"]], row["form"]["files"])
            self._shot(form, shots / "filled.png")
            to, note = "submitted", f"The site said: {form.submit()}"
            self._shot(form, shots / "sent.png")
        except Uncertain as e:
            to, note = "check_submission", str(e)
            self._shot(form, shots / "sent.png")
        except (NeedsUser, FormChanged) as e:
            to, note = "needs_you", f"Not sent. {e}"
        except Exception as e:
            self.db.log(job_id, "coordinator", f"{type(e).__name__}: {e}")
            if form and form.pressed:
                to, note = "check_submission", "Something broke right after I pressed submit. Check if it was sent."
            else:
                to, note = "needs_you", f"Not sent. Something broke while filling the form ({type(e).__name__})."
        finally:
            if page:
                page.close()
        if to == "needs_you":
            self.db.update(job_id, submitted_at=None)
        self.db.move(job_id, ("submitting",), to, note)
        self.db.log(job_id, "form", note)

    @staticmethod
    def _shot(form: Form, path: Path) -> None:
        try:
            form.screenshot(str(path))
        except Exception:
            pass  # a missing picture is no reason to stop or to doubt a send
