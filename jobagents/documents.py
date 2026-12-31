"""Turns a tailored resume and cover letter into clean, ATS-readable PDFs."""
from __future__ import annotations

import re
from html import escape as e
from pathlib import Path

from .models import Profile

CSS = """
@page { size: A4; margin: 18mm 18mm }
body { font: 10.5pt/1.42 "Helvetica Neue", Arial, "Liberation Sans", sans-serif; color: #1a1a1a; margin: 0 }
h1 { font-size: 20pt; margin: 0 0 2pt } .contact { color: #444; margin-bottom: 10pt }
h2 { font-size: 11.5pt; border-bottom: 1px solid #999; margin: 13pt 0 5pt; padding-bottom: 2pt; break-after: avoid }
.row { display: flex; justify-content: space-between; gap: 12pt; font-weight: bold; margin-top: 7pt; break-after: avoid }
.row span:last-child { font-weight: normal; color: #444; white-space: nowrap }
ul { margin: 3pt 0 0; padding-left: 15pt } li { margin-bottom: 2pt; break-inside: avoid } p { margin: 0 0 9pt }
.letter { font-size: 11pt; line-height: 1.5 }
"""


def _page(body: str) -> str:
    return f"<!doctype html><meta charset=utf-8><style>{CSS}</style>{body}"


def _head(p: Profile) -> str:
    bits = [x for x in (p.email, p.phone, p.location, p.linkedin, p.github, p.website) if x]
    return f"<h1>{e(p.full_name)}</h1><div class=contact>{' &nbsp;|&nbsp; '.join(map(e, bits))}</div>"


def _bullets(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{e(b)}</li>" for b in items) + "</ul>" if items else ""


def _row(left: str, right: str) -> str:
    return f"<div class=row><span>{e(left)}</span><span>{e(right)}</span></div>"


def resume_html(p: Profile) -> str:
    b = _head(p)
    if p.summary:
        b += f"<h2>Summary</h2><p>{e(p.summary)}</p>"
    if p.skills:
        b += f"<h2>Skills</h2><p>{e(', '.join(p.skills))}</p>"
    if p.experience:
        b += "<h2>Experience</h2>" + "".join(
            _row(f"{x.title}, {x.company}", " - ".join(filter(None, (x.start, x.end)))) + _bullets(x.bullets)
            for x in p.experience)
    if p.projects:
        b += "<h2>Projects</h2>" + "".join(_row(x.name, "") + _bullets(x.bullets) for x in p.projects)
    if p.education:
        b += "<h2>Education</h2>" + "".join(
            _row(", ".join(filter(None, (x.degree, x.institution))), x.year) for x in p.education)
    if p.certifications:
        b += "<h2>Certifications</h2>" + _bullets(p.certifications)
    return _page(b)


def letter_html(p: Profile, text: str) -> str:
    paras = "".join(f"<p>{e(x.strip()).replace(chr(10), '<br>')}</p>" for x in re.split(r"\n\s*\n", text) if x.strip())
    return _page(_head(p) + f"<div class=letter>{paras}</div>")


def render(browser, p: Profile, letter: str, folder: Path) -> dict[str, str]:
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9]+", "_", p.full_name).strip("_") or "Candidate"
    out = {}
    page = browser.new_page()
    try:
        for kind, doc in (("resume", resume_html(p)), ("cover_letter", letter_html(p, letter))):
            path = folder / f"{name}_{kind}.pdf"
            page.set_content(doc)
            page.pdf(path=str(path), prefer_css_page_size=True)
            out[kind] = str(path)
    finally:
        page.close()
    return out
