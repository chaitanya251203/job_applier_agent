"""Rules for filling and sending, checked without a browser. The real browser run is in test_end_to_end.py."""
import pytest

from jobagents.forms import Form, FormChanged, NeedsUser, Uncertain, is_hands_off
from jobagents.models import Field, FieldAnswer


class Page:
    """Shows one text before the click and another after it."""

    def __init__(self, before, after, url_after=None, gone=True):
        self.before, self.after, self.gone, self.clicks = before, after, gone, 0
        self._url, self.url_after = "https://jobs.example/apply", url_after
        self.frames = [self]

    @property
    def url(self): return self.url_after if self.clicks and self.url_after else self._url
    def locator(self, _): return self
    def inner_text(self, timeout=0): return self.after if self.clicks else self.before
    def evaluate(self, js, *a): return ""
    def wait_for_timeout(self, ms): pass
    def click(self, timeout=0): self.clicks += 1


def send(page):
    f = Form(page)
    f._button = lambda name: page
    f._gone = lambda: page.gone and page.clicks > 0
    return f.submit()


FOOTER = "Thank you for your interest in Acme."


def test_words_that_were_there_before_the_click_are_no_confirmation():
    page = Page(f"Apply {FOOTER}", f"Apply {FOOTER}", gone=False)
    with pytest.raises(Uncertain):
        send(page)
    assert page.clicks == 1  # and it's never pressed twice


def test_same_footer_on_the_next_page_is_no_confirmation_either():
    with pytest.raises(Uncertain):
        send(Page(FOOTER, f"Other jobs {FOOTER}"))


def test_new_words_are_a_confirmation():
    assert send(Page(FOOTER, f"Thank you for applying! {FOOTER}")) == "thank you for applying"
    assert send(Page("Apply", FOOTER)) == "thank you for your interest"


def test_polite_words_next_to_a_form_that_is_still_open_dont_count():
    with pytest.raises(Uncertain):
        send(Page("Apply", f"Please fix the errors. {FOOTER}", gone=False))


def test_moving_to_a_confirmation_page_counts():
    assert "confirmation page" in send(Page("Apply", "All done", "https://jobs.example/confirmation"))


def test_a_click_that_errors_is_not_repeated():
    page = Page("Apply", "Apply", gone=False)
    def click(timeout=0):
        page.clicks += 1
        raise TimeoutError
    page.click = click
    with pytest.raises(Uncertain):
        send(page)
    assert page.clicks == 1


class Select:
    """A dropdown with three choices."""
    options, chosen = ["Choose one", "0 to 2 years", "3 to 5 years"], None
    def evaluate(self, js, *a): return self.options if "map" in js else self.chosen or ""
    def select_option(self, label): self.chosen = label


def with_field(kind, options, el):
    f = Form(None)
    f.raw = {f"{kind}|years|Years": {"id": "ja0", "ids": ["ja0"], "kind": kind, "name": "years", "label": "Years",
                                     "options": options, "required": True, "default": ""}}
    f._el, f._nothing_new = (lambda ja: el), (lambda: None)
    return f, f"{kind}|years|Years"


@pytest.mark.parametrize("kind", ["select", "radio"])
def test_answer_that_is_not_a_choice_goes_to_the_user(kind):
    f, key = with_field(kind, Select.options[1:], Select())
    with pytest.raises(NeedsUser, match="isn't a choice for 'Years'"):
        f.fill([FieldAnswer(key=key, value="10+ years", source="profile")], {})


def test_choice_is_picked_even_with_odd_spacing():
    el = Select()
    f, key = with_field("select", Select.options[1:], el)
    f.fill([FieldAnswer(key=key, value="3  to 5 years", source="profile")], {})
    assert el.chosen == "3 to 5 years"


def test_a_field_that_disappeared_means_the_form_changed():
    f, _ = with_field("select", [], Select())
    with pytest.raises(FormChanged):
        f.fill([FieldAnswer(key="text|old|Old", value="x", source="you")], {})


def test_changed_question_needs_a_new_approval():
    a = Field(key="text|n|Name", label="Name", kind="text")
    f = Form(None)
    f.fields = [a]
    f.check_same([a])
    for change in (dict(required=True), dict(options=["x"]), dict(default="y")):
        with pytest.raises(FormChanged):
            f.check_same([a.model_copy(update=change)])


@pytest.mark.parametrize("url,off", [
    ("https://www.linkedin.com/jobs/1", True), ("https://in.indeed.com/x", True), ("https://naukri.com", True),
    ("https://jobs.lever.co/acme/1/apply", False), ("https://notlinkedin.com/x", False)])
def test_sites_that_ban_bots_are_left_alone(url, off):
    assert is_hands_off(url) is off
    if off:
        with pytest.raises(NeedsUser):
            Form(None).open(url)


def test_only_web_addresses_are_opened():
    with pytest.raises(NeedsUser):
        Form(None).open("file:///etc/passwd")
