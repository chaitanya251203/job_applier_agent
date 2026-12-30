"""A pretend employer and a pretend model, so the whole thing can be tried and tested without
an API key and without going near a real company. Everyone and everything in here is made up."""
from __future__ import annotations

import json
import re
from html import escape

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from .models import (Draft, Education, Experience, FieldAnswer, FormAnswers, Job, Match, Profile, Project, Review,
                     TailoredBullets)

RESUME = """Asha Rao
asha.rao@example.com | +91 90000 00000 | Pune, India | https://github.com/example-asha

Data analyst with 4 years of experience in retail reporting.

Skills: SQL, Python, Tableau, Excel

Experience
Data Analyst, Lotus Retail, 2022 - Present
- Built 12 Tableau dashboards used by the store operations team
- Cut weekly report time by 30% with Python scripts
Junior Analyst, Nimbus Foods, 2020 - 2022
- Cleaned sales data for 40 stores in SQL

Projects
Bus delay tracker
- Collected and charted city bus delays with Python

Education
BSc Statistics, Example University, 2020
"""

PROFILE = Profile(
    full_name="Asha Rao", email="asha.rao@example.com", phone="+91 90000 00000", location="Pune, India",
    linkedin="", github="https://github.com/example-asha", website="",
    summary="Data analyst with 4 years of experience in retail reporting.",
    skills=["SQL", "Python", "Tableau", "Excel"],
    experience=[
        Experience(company="Lotus Retail", title="Data Analyst", start="2022", end="Present",
                   bullets=["Built 12 Tableau dashboards used by the store operations team",
                            "Cut weekly report time by 30% with Python scripts"]),
        Experience(company="Nimbus Foods", title="Junior Analyst", start="2020", end="2022",
                   bullets=["Cleaned sales data for 40 stores in SQL"])],
    projects=[Project(name="Bus delay tracker", bullets=["Collected and charted city bus delays with Python"])],
    education=[Education(institution="Example University", degree="BSc Statistics", year="2020")],
    certifications=[])


class PretendModel:
    """Answers like a model would, from the made-up resume above."""

    def ask(self, system, prompt, out, strong=False):
        if out is Profile:
            return PROFILE.model_copy(deep=True)
        if out is Match:
            if "Principal" in prompt:
                return Match(score=35, reasons=["Knows SQL"], gaps=["Asks for 12 years, has 4"], dealbreaker="")
            return Match(score=88, reasons=["4 years as a data analyst", "SQL, Python and Tableau all match"],
                         gaps=["No dbt experience"], dealbreaker="")
        if out is Draft:
            company = re.search(r"Company: (.+)", prompt)[1]
            return Draft(
                summary="Data analyst with 4 years of experience turning retail data into reports people use.",
                skills=["SQL", "Tableau", "Python", "Excel"],
                experience=[TailoredBullets(index=0, bullets=["Cut weekly report time by 30% with Python scripts",
                                                              "Built 12 Tableau dashboards for store operations"])],
                projects=[],
                cover_letter=f"Dear {company} team,\n\nI'm a data analyst with 4 years in retail reporting. At Lotus "
                             "Retail I built 12 Tableau dashboards for the store operations team and cut weekly "
                             "report time by 30% with Python scripts.\n\nI'd like to bring the same work to your "
                             "team.\n\nAsha Rao")
        if out is Review:
            return Review(approved=True, problems=[])
        if out is FormAnswers:
            fields = json.loads(re.search(r"<form>\n(.*)\n</form>", prompt, re.S)[1])
            return FormAnswers(answers=[self._answer(f) for f in fields])
        raise TypeError(out)

    @staticmethod
    def _answer(f: dict) -> FieldAnswer:
        if f["kind"] in ("select", "radio") and "3 to 5 years" in f["options"]:
            return FieldAnswer(key=f["key"], value="3 to 5 years", source="profile")
        if f["kind"] == "textarea":
            return FieldAnswer(key=f["key"], value="Your team works on the kind of retail reporting I do every day.",
                               source="written")
        return FieldAnswer(key=f["key"], value="", source="missing")


# ---------------------------------------------------------------- the employer's site
# what each opening does when you apply
OPENINGS = {
    1: ("Data Analyst", "a normal form"),
    2: ("Data Analyst, Growth", "asks for a human check"),
    3: ("Senior Data Analyst", "says nothing after you submit"),
    4: ("Data Analyst, Finance", "asks one more question depending on an answer"),
    5: ("Data Analyst, Ops", "needs an account"),
    6: ("Principal Data Analyst", "a normal form, but asks for 12 years"),
}


def jobs(base: str) -> list[Job]:
    return [Job(source="practice", external_id=str(i), title=title, company="Practice Co", location="Pune",
                url=f"{base}/jobs/{i}", apply_url=f"{base}/jobs/{i}",
                description=f"We need a {title} who knows SQL, Python and Tableau.\n\n(Practice opening: {what}.)")
            for i, (title, what) in OPENINGS.items()]


# This footer is on every page on purpose. It must never be taken for a confirmation.
PAGE = """<!doctype html><html><head><meta charset=utf-8><title>Practice Co</title>
<style>body{{font:16px/1.5 sans-serif;max-width:640px;margin:2rem auto;padding:0 1rem}}
label,legend{{display:block;margin-top:1rem}}input,select,textarea{{font:inherit}}fieldset label{{margin:0}}</style></head>
<body>{body}<footer><hr>Thank you for your interest in Practice Co.</footer></body></html>"""

FORM = """<h1>{title}</h1><button type=button onclick="document.forms[0].scrollIntoView()">Apply</button>
<form method=post enctype=multipart/form-data>
<input type=hidden name=token value=abc>
<label for=n>Full name *</label><input id=n name=name required>
<label for=e>Email *</label><input id=e name=email type=email required>
<label for=p>Phone</label><input id=p name=phone>
<label for=r>Resume/CV *</label><input id=r name=resume type=file required>
<label for=c>Cover letter</label><input id=c name=cover type=file>
<label for=y>Years of experience *</label><select id=y name=years required>
<option value="">Choose one</option><option value=a>0 to 2 years</option><option value=b>3 to 5 years</option></select>
<fieldset><legend>Do you need visa sponsorship? *</legend>
<label><input type=radio name=visa value=y required> Yes</label><label><input type=radio name=visa value=n> No</label></fieldset>
{extra}
<label for=w>Why do you want to work here?</label><textarea id=w name=why></textarea>
<label><input type=checkbox name=news checked> Send me the newsletter</label>
<label><input type=checkbox name=terms required> I agree to the privacy policy *</label>
<p><button>Submit application</button></p></form>"""

EXTRA = """<div id=more hidden><label for=m>Which country's passport do you hold? *</label><input id=m name=country></div>
<script>for (const e of document.getElementsByName('visa')) e.addEventListener('change', () => {
  const on = e.value === 'n'; document.getElementById('more').hidden = !on; document.getElementById('m').required = on; })</script>"""


def site() -> FastAPI:
    app = FastAPI()
    app.state.received = []  # what the employer got, for the tests to look at
    app.state.changed = False  # set to True and the forms ask for one more thing

    def page(body: str) -> HTMLResponse:
        return HTMLResponse(PAGE.format(body=body))

    @app.get("/jobs/{i}")
    def opening(i: int):
        title = OPENINGS[i][0]
        return page(f"<h1>{title}</h1><p>Practice opening. Nothing you send here goes to anyone.</p>"
                    f"<a href='/jobs/{i}/apply'>Apply for this job</a>")

    @app.get("/jobs/{i}/apply")
    def form(i: int):
        if i == 5:
            return page("<h1>Sign in</h1><form><label>Email <input name=email></label><label>Password "
                        "<input type=password name=pw></label><label>Code <input name=code></label><button>Next</button></form>")
        extra = EXTRA if i == 4 else ""
        if app.state.changed:
            extra += "<label for=s>Expected salary *</label><input id=s name=salary required>"
        body = FORM.format(title=OPENINGS[i][0], extra=extra)
        if i == 2:
            body += "<iframe src='/captcha' width=300 height=80></iframe>"
        return page(body)

    @app.get("/captcha")
    def captcha():
        return HTMLResponse("<label><input type=checkbox> I'm not a robot</label>")

    @app.post("/jobs/{i}/apply")
    async def apply(i: int, request: Request):
        got = {}
        async with request.form() as f:
            for k, v in f.items():
                got[k] = v if isinstance(v, str) else {"name": v.filename, "bytes": len(await v.read())}
        app.state.received.append({"job": i, **got})
        if i == 3:
            return page(f"<h1>{OPENINGS[i][0]}</h1><p>See our other openings.</p>")
        return page(f"<h1>All done</h1><p>Thank you for applying, {escape(str(got.get('name', '')))}.</p>")

    return app
