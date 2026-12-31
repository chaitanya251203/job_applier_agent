"""The order of work and the approval gate, with the browser part faked."""
from pathlib import Path

import pytest

from jobagents import coordinator as co
from jobagents.forms import FormChanged, NeedsUser, Uncertain
from jobagents.llm import LLMError
from jobagents.models import Draft, Field, Review
from jobagents.practice import PretendModel, jobs


class FakePage:
    url = "https://jobs.example/1/apply"
    def close(self): pass


class FakeBrowser:
    def new_page(self): return FakePage()


class FakeForm:
    """Stands in for forms.Form. `trouble` maps a step to the error it raises."""
    fields = [Field(key="text|n|Full name", label="Full name", kind="text", required=True),
              Field(key="file|r|Resume", label="Resume", kind="file", required=True),
              Field(key="text|s|Expected salary", label="Expected salary", kind="text", required=True)]
    trouble, sent, filled = {}, [], []

    def __init__(self, page): self.page, self.pressed = page, False
    def _do(self, step):
        if step in self.trouble:
            raise self.trouble[step]
    def open(self, url): self._do("open"); return self
    def check_same(self, approved): self._do("check_same")
    def fill(self, answers, files): self._do("fill"); FakeForm.filled.append({a.key: a.value for a in answers})
    def screenshot(self, path): pass
    def submit(self):
        self.pressed = True
        FakeForm.sent.append(1)
        self._do("submit")
        return "thank you for applying"


@pytest.fixture
def c(cfg, db, monkeypatch):
    def render(browser, profile, letter, folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "r.pdf").write_text(letter)
        return {"resume": str(folder / "r.pdf"), "cover_letter": str(folder / "r.pdf")}
    monkeypatch.setattr(co, "render", render)
    monkeypatch.setattr(co, "Form", FakeForm)
    FakeForm.trouble, FakeForm.sent, FakeForm.filled = {}, [], []
    return co.Coordinator(cfg, db, PretendModel(), FakeBrowser, fetch=lambda cfg, err: jobs("https://jobs.example"))


def ready(c, db):
    """One application waiting for approval with every question answered."""
    c.search()
    row = db.by_status("prepare_requested")[0]
    c.prepare(row["id"])
    co.save_answers(db, row["id"], {"a0": "Asha Rao", "a2": "12 LPA"})
    return row["id"]


def test_search_scores_shortlists_and_prepares_the_best(c, db, cfg):
    new, good = c.search()
    assert (new, good) == (6, 5)  # only "Principal" scores too low
    assert len(db.by_status("prepare_requested")) == cfg.limits.auto_prepare_per_run
    assert [r["title"] for r in db.by_status("low_match")] == ["Principal Data Analyst"]
    assert c.search()[0] == 0  # nothing twice


def test_nothing_is_sent_without_approval(c, db):
    i = ready(c, db)
    while c.step():
        pass
    assert db.get(i)["status"] == "awaiting_approval" and FakeForm.sent == [] and FakeForm.filled == []


def test_approved_application_is_sent_once_as_approved(c, db):
    i = ready(c, db)
    co.approve(db, i, co.digest(db.get(i)))
    while c.step():
        pass
    row = db.get(i)
    assert row["status"] == "submitted" and row["submitted_at"] and len(FakeForm.sent) == 1
    assert FakeForm.filled[0]["text|s|Expected salary"] == "12 LPA"
    c.submit(i)
    assert len(FakeForm.sent) == 1


def test_required_question_without_an_answer_blocks_approval(c, db):
    c.search()
    i = db.by_status("prepare_requested")[0]["id"]
    c.prepare(i)
    with pytest.raises(co.NotAllowed, match="Expected salary"):
        co.approve(db, i, co.digest(db.get(i)))


def test_approval_only_counts_for_what_was_on_the_screen(c, db):
    i = ready(c, db)
    seen = co.digest(db.get(i))
    co.save_answers(db, i, {"a2": "20 LPA"})
    with pytest.raises(co.NotAllowed, match="changed"):
        co.approve(db, i, seen)


def test_file_swapped_after_approval_is_not_sent(c, db):
    i = ready(c, db)
    co.approve(db, i, co.digest(db.get(i)))
    Path(db.get(i)["form"]["files"]["resume"]).write_text("something else")
    c.step()
    assert db.get(i)["status"] == "awaiting_approval" and FakeForm.sent == []


@pytest.mark.parametrize("step,error,status,counted", [
    ("open", NeedsUser("captcha"), "needs_you", False),
    ("check_same", FormChanged("changed"), "needs_you", False),
    ("fill", KeyError("x"), "needs_you", False),
    ("submit", Uncertain("no word"), "check_submission", True),
    ("submit", RuntimeError("crash"), "check_submission", True)])
def test_trouble_goes_to_the_user_and_is_never_retried(c, db, step, error, status, counted):
    i = ready(c, db)
    co.approve(db, i, co.digest(db.get(i)))
    FakeForm.trouble = {step: error}
    while c.step():
        pass
    row = db.get(i)
    assert row["status"] == status and bool(row["submitted_at"]) is counted
    assert len(FakeForm.sent) == (1 if step == "submit" else 0)


def test_daily_limit_holds_back_the_rest(c, db, cfg):
    cfg.limits.max_submissions_per_day = 0
    i = ready(c, db)
    co.approve(db, i, co.digest(db.get(i)))
    for _ in range(5):
        c.step()
    assert db.get(i)["status"] == "approved" and FakeForm.sent == []


def test_reviewer_can_stop_an_application(c, db):
    class Strict(PretendModel):
        drafts = 0
        def ask(self, system, prompt, out, strong=False):
            Strict.drafts += out is Draft
            return Review(approved=False, problems=["Says 'led a team'"]) if out is Review else super().ask(system, prompt, out)
    c.llm = Strict()
    c.search()
    i = db.by_status("prepare_requested")[0]["id"]
    c.prepare(i)
    row = db.get(i)
    assert row["status"] == "needs_you" and row["review"]["problems"] == ["Says 'led a team'"]
    assert Strict.drafts == co.ROUNDS and row["form"] is None


def test_hands_off_site_still_leaves_the_documents(c, db):
    FakeForm.trouble = {"open": NeedsUser("This site doesn't allow automated applications.")}
    c.search()
    i = db.by_status("prepare_requested")[0]["id"]
    c.prepare(i)
    row = db.get(i)
    assert row["status"] == "needs_you" and "doesn't allow" in row["note"] and row["form"]["files"]["resume"]


def test_change_request_reaches_the_writer(c, db):
    i, prompts = ready(c, db), []
    ask = c.llm.ask
    c.llm.ask = lambda system, prompt, out, strong=False: (prompts.append(prompt), ask(system, prompt, out))[1]
    co.ask_again(db, i, "mention the bus project")
    c.prepare(i)
    assert "mention the bus project" in prompts[0] and "<previous_draft>" in prompts[0]


def test_trying_again_keeps_a_letter_that_was_already_checked(c, db):
    i = ready(c, db)
    co.ask_again(db, i)
    c.llm.ask = lambda system, prompt, out, strong=False: pytest.fail("no new draft needed") if out is Draft \
        else PretendModel().ask(system, prompt, out)
    c.prepare(i)
    assert db.get(i)["status"] == "awaiting_approval"


def test_no_api_key_leaves_jobs_in_the_queue(c, db):
    def ask(*a, **k): raise LLMError("There's no Claude API key yet.")
    c.llm.ask = ask
    assert c.search()[1] == 0
    assert len(db.by_status("found")) == 6
    assert any("no Claude API key" in e["message"] for e in db.events())


def test_consent_box_has_to_be_ticked_by_the_user(c, db, monkeypatch):
    box = Field(key="checkbox|t|I agree", label="I agree to the terms", kind="checkbox", required=True)
    monkeypatch.setattr(FakeForm, "fields", [box])
    c.search()
    i = db.by_status("prepare_requested")[0]["id"]
    c.prepare(i)
    assert co.unanswered(db.get(i)) == ["I agree to the terms"]
    co.save_answers(db, i, {"a0": "yes"})
    assert co.unanswered(db.get(i)) == []
    co.save_answers(db, i, {})  # unticked again
    assert co.unanswered(db.get(i)) == ["I agree to the terms"]
