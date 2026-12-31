"""Finder agent: reads official public job feeds. No scraping and no logins."""
from __future__ import annotations

import html
import os
import re
from typing import Callable

import httpx

from .config import Config, Search
from .models import Job

ALIASES = [{"bengaluru", "bangalore"}, {"gurugram", "gurgaon"}, {"mumbai", "bombay"},
           {"chennai", "madras"}, {"kolkata", "calcutta"}, {"delhi", "new delhi", "delhi ncr"}]


def strip_html(s: str) -> str:
    s = html.unescape(s or "")
    s = re.sub(r"<(script|style)\b.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<li[^>]*>", "\n- ", s, flags=re.I)
    s = re.sub(r"<(br|/p|/div|/h\d|/ul|/ol)[^>]*>", "\n", s, flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t\xa0]+", " ", s)).strip()


def _json(http: httpx.Client, url: str, **params) -> dict | list:
    r = http.get(url, params=params)
    r.raise_for_status()
    return r.json()


def greenhouse(http: httpx.Client, board: str) -> list[Job]:
    d = _json(http, f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", content="true")
    out = []
    for j in d["jobs"]:
        loc = (j.get("location") or {}).get("name") or ""
        out.append(Job(source="greenhouse", external_id=f"{board}/{j['id']}", title=j["title"],
                       company=j.get("company_name") or board, location=loc, remote="remote" in loc.lower(),
                       url=j["absolute_url"], apply_url=j["absolute_url"],
                       description=strip_html(j.get("content") or "")))
    return out


def lever(http: httpx.Client, site: str) -> list[Job]:
    out = []
    for j in _json(http, f"https://api.lever.co/v0/postings/{site}", mode="json"):
        cat, pay = j.get("categories") or {}, j.get("salaryRange") or {}
        yearly = "year" in (pay.get("interval") or "")
        loc = ", ".join(cat.get("allLocations") or []) or cat.get("location") or ""
        lists = "\n".join(f"{x.get('text', '')}\n{strip_html(x.get('content', ''))}" for x in j.get("lists") or [])
        out.append(Job(source="lever", external_id=f"{site}/{j['id']}", title=j["text"], company=site,
                       location=loc, remote=j.get("workplaceType") == "remote" or "remote" in loc.lower(),
                       url=j["hostedUrl"], apply_url=j.get("applyUrl") or j["hostedUrl"],
                       description=f"{j.get('descriptionPlain') or ''}\n{lists}".strip(),
                       salary_min=pay.get("min") if yearly else None,
                       salary_max=pay.get("max") if yearly else None,
                       salary_currency=pay.get("currency") if yearly else None))
    return out


def ashby(http: httpx.Client, board: str) -> list[Job]:
    d = _json(http, f"https://api.ashbyhq.com/posting-api/job-board/{board}", includeCompensation="true")
    out = []
    for j in d["jobs"]:
        if j.get("isListed") is False:
            continue
        pay = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        desc = j.get("descriptionPlain") or strip_html(j.get("descriptionHtml") or "")
        out.append(Job(source="ashby", external_id=f"{board}/{j.get('id') or j['jobUrl']}", title=j["title"],
                       company=board, location=j.get("location") or "", remote=bool(j.get("isRemote")),
                       url=j["jobUrl"], apply_url=j.get("applyUrl") or j["jobUrl"],
                       description=f"{desc}\n{'Pay: ' + pay if pay else ''}".strip()))
    return out


CURRENCY = {"in": "INR", "gb": "GBP", "us": "USD", "ca": "CAD", "au": "AUD", "sg": "SGD",
            "de": "EUR", "fr": "EUR", "nl": "EUR", "it": "EUR", "es": "EUR"}


def adzuna(http: httpx.Client, country: str, s: Search) -> list[Job]:
    creds = {"app_id": os.environ["ADZUNA_APP_ID"], "app_key": os.environ["ADZUNA_APP_KEY"]}
    out = []
    for title in s.titles:
        for where in s.locations or [""]:
            if where.lower() == "remote":
                title_q, where = f"{title} remote", ""
            else:
                title_q = title
            d = _json(http, f"https://api.adzuna.com/v1/api/jobs/{country}/search/1", **creds,
                      results_per_page=50, what=title_q, max_days_old=7, **({"where": where} if where else {}))
            for j in d.get("results", []):
                loc = (j.get("location") or {}).get("display_name") or ""
                text = strip_html(j.get("description") or "")
                real_pay = str(j.get("salary_is_predicted", "0")) == "0"
                out.append(Job(source="adzuna", external_id=str(j["id"]), title=strip_html(j["title"]),
                               company=(j.get("company") or {}).get("display_name") or "Unknown", location=loc,
                               remote="remote" in f"{j['title']} {loc} {text}".lower(),
                               url=j["redirect_url"], apply_url=j["redirect_url"], description=text,
                               salary_min=j.get("salary_min") if real_pay else None,
                               salary_max=j.get("salary_max") if real_pay else None,
                               salary_currency=CURRENCY.get(country)))
    return out


def fetch_all(cfg: Config, on_error: Callable[[str], None]) -> list[Job]:
    jobs: list[Job] = []
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "job-agents/0.1"}) as http:
        todo = [(f"{fn.__name__}/{b}", lambda fn=fn, b=b: fn(http, b))
                for fn, boards in ((greenhouse, cfg.sources.greenhouse), (lever, cfg.sources.lever),
                                   (ashby, cfg.sources.ashby)) for b in boards]
        if cfg.sources.adzuna_country:
            todo.append(("adzuna", lambda: adzuna(http, cfg.sources.adzuna_country, cfg.search)))
        for name, call in todo:
            try:
                jobs += call()
            except httpx.HTTPStatusError as e:
                on_error(f"{name}: the site answered {e.response.status_code}")
            except KeyError as e:
                on_error(f"{name}: missing {e}")
            except Exception as e:  # one broken feed must not stop the others
                on_error(f"{name}: {type(e).__name__}")
    return jobs


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9+#.]+", s.lower().replace("/", " ")))


def passes(job: Job, s: Search) -> bool:
    """Cheap filter that runs before any paid model call."""
    title = _words(job.title)
    if not any(_words(t) <= title for t in s.titles):
        return False
    if any(re.search(rf"\b{re.escape(w.lower())}\b", job.title.lower()) for w in s.exclude_words):
        return False
    wanted = {l.lower() for l in s.locations} - {"remote"}
    for group in ALIASES:
        if wanted & group:
            wanted |= group
    loc = job.location.lower()
    if (wanted or not s.remote_ok) and not (
            any(re.search(rf"\b{re.escape(w)}\b", loc) for w in wanted) or (job.remote and s.remote_ok)):
        return False
    if s.min_salary and job.salary_max and job.salary_currency == s.salary_currency:
        return job.salary_max >= s.min_salary
    return True
