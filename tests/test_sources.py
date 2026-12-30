import httpx
import pytest

from jobagents import sources
from jobagents.config import Search
from jobagents.models import Job


def client(payload):
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))


def test_greenhouse():
    j, = sources.greenhouse(client({"jobs": [{
        "id": 5, "title": "Data Analyst", "location": {"name": "Remote - India"},
        "absolute_url": "https://boards.greenhouse.io/acme/jobs/5",
        "content": "&lt;p&gt;Use &lt;b&gt;SQL&lt;/b&gt; &amp;amp; Python&lt;/p&gt;"}]}), "acme")
    assert j.remote and j.external_id == "acme/5"
    assert "SQL" in j.description and "& Python" in j.description and "<" not in j.description


def test_lever_ignores_monthly_pay_and_keeps_requirements():
    base = {"id": "a", "text": "Analyst", "categories": {"location": "Pune"}, "hostedUrl": "https://h",
            "applyUrl": "https://h/apply", "descriptionPlain": "Hi", "workplaceType": "hybrid",
            "lists": [{"text": "Needs", "content": "<li>SQL</li>"}]}
    j, = sources.lever(client([{**base, "salaryRange": {"min": 5, "max": 9, "currency": "INR",
                                                        "interval": "per-month-salary"}}]), "acme")
    assert j.salary_max is None and "- SQL" in j.description and j.apply_url.endswith("/apply")


def test_ashby_skips_unlisted():
    row = {"title": "Analyst", "jobUrl": "https://j", "applyUrl": "https://j/a", "isRemote": True,
           "location": "India", "descriptionPlain": "x"}
    got = sources.ashby(client({"jobs": [{**row, "id": "1"}, {**row, "id": "2", "isListed": False}]}), "acme")
    assert [j.external_id for j in got] == ["acme/1"]


def test_adzuna_drops_guessed_salary(monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "i")
    monkeypatch.setenv("ADZUNA_APP_KEY", "k")
    row = {"id": 1, "title": "<strong>Data</strong> Analyst", "redirect_url": "https://r", "description": "d",
           "company": {"display_name": "Acme"}, "location": {"display_name": "Pune"},
           "salary_min": 5, "salary_max": 9, "salary_is_predicted": "1"}
    j, = sources.adzuna(client({"results": [row]}), "in", Search(titles=["Data Analyst"], locations=["Pune"]))
    assert j.salary_max is None and j.salary_currency == "INR" and j.title.split() == ["Data", "Analyst"]


S = Search(titles=["Data Analyst", "Backend Engineer"], locations=["Bengaluru"], exclude_words=["intern"],
           min_salary=1_000_000)


@pytest.mark.parametrize("ok,kw", [
    (True, dict(title="Senior Data Analyst", location="Bangalore, India")),
    (True, dict(title="Software Engineer, Backend", location="Anywhere", remote=True)),
    (False, dict(title="Data Engineer", location="Bengaluru")),
    (False, dict(title="Data Analyst Intern", location="Bengaluru")),
    (True, dict(title="International Data Analyst", location="Bengaluru")),
    (False, dict(title="Data Analyst", location="Berlin")),
    (False, dict(title="Data Analyst", location="Bengaluru", salary_max=5e5, salary_currency="INR")),
    (True, dict(title="Data Analyst", location="Bengaluru", salary_max=5e4, salary_currency="USD")),
])
def test_filter(ok, kw):
    assert sources.passes(Job(source="s", external_id="1", company="c", url="u", apply_url="u", **kw), S) is ok
