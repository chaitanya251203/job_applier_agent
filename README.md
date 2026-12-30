# job applier agent

A few small AI agents that find jobs, score them against your resume, write a tailored resume and cover letter, and fill in the application form. You approve every application before it is sent.

1. **Finder** reads public job feeds (Greenhouse, Lever, Ashby, Adzuna).
2. **Matcher** scores each job against your resume and shortlists the good ones.
3. **Writer** tailors the resume and cover letter. **Reviewer** checks every claim against your real resume and sends it back if something isn't in there.
4. **Form agent** reads the employer's form and drafts the answers.
5. You look it all over on the dashboard, fix what you want, and approve or dismiss it.
6. Only then is the form filled in, checked against what you approved, and sent once.

## try it first

No API key needed. The demo uses a made-up person and a pretend employer on your own computer, so nothing goes to anyone. You need Python 3.11 or newer.

```
git clone https://github.com/chaitanya251203/job_applier_agent
cd job_applier_agent
python -m venv .venv
```

Turn the environment on, on Windows:

```
.venv\Scripts\activate
```

or on Mac and Linux:

```
source .venv/bin/activate
```

Then install, test and start the demo:

```
pip install -r requirements.txt
playwright install chromium
python -m pytest -q
python -m jobagents demo
```

Open http://localhost:8000 and press **Search now**. The openings behave differently on purpose: one asks for a human check, one says nothing after you submit, one needs an account.

## use it for real

1. Copy `.env.example` to `.env` and put your Claude API key in it.
2. Copy `config.example.yaml` to `config.yaml`. Set your job titles, places and at least one company to follow.
3. Put your resume in this folder as `resume.pdf` (or change the name in `config.yaml`).
4. See if anything is missing:

```
python -m jobagents check
```

5. Start it and open http://localhost:8000:

```
python -m jobagents
```

Press **Search now**, or wait for the times in `search_times`. It searches only while it's running, and catches up if a time was missed. After the first search, check **Your profile** once, since every resume and letter is built from it.

To only look for jobs, without the dashboard:

```
python -m jobagents search
```

The best matches are prepared by themselves, 3 per search. Set `auto_prepare_per_run: 0` to pick each one yourself.

## what it will never do

- Send anything you haven't approved, or anything that changed after you approved it.
- Type or upload anything on an employer's site before you approve.
- Guess personal answers (salary, visa, gender and so on) or tick a consent box. Those come from `answers` in `config.yaml` or from you.
- Get around a CAPTCHA or a login, or apply on sites that ban it, like LinkedIn, Indeed and Naukri. You get the documents and apply there yourself.
- Send twice. If it can't tell whether something was sent, it asks you.

Your resume, keys and applications stay in `.env`, `config.yaml` and `data/`, which are never committed.

## not there yet

- Forms with several pages are handed to you.
- It has only been tried on the pretend employer, not on real application forms. Watch the first few closely, the dashboard keeps a picture of each form from just before it was sent.

## putting it on a server

Not set up yet. This is what it needs:

- **One always-on machine with a disk that stays.** Everything is in `data/`, so back that folder up. Serverless hosting won't work, and only one copy should run at a time.
- **Room for a browser.** Plan on 2 GB of memory. On Linux, install it with `playwright install --with-deps chromium`.
- **Your files.** `.env`, `config.yaml` and the resume aren't in the repo, so copy them over yourself.
- **A private dashboard.** The easy way is to leave it on `127.0.0.1` and reach it over Tailscale or an SSH tunnel. To open it on a domain, set `DASHBOARD_PASSWORD` in `.env`, put HTTPS in front of it (Caddy or nginx), and add this to `config.yaml`:

```yaml
dashboard:
  host: 0.0.0.0
  allowed_hosts: [jobs.example.com]
```

- **Something that restarts it**, like systemd. A restart never resends anything.

Some employers show more human checks to servers than to home connections, so expect a few more to be handed to you.
