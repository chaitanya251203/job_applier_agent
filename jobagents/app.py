"""The dashboard: look over jobs, documents and filled answers, and approve or turn down each one."""
from __future__ import annotations

import json
import secrets
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agents import tailored
from .config import Config
from .coordinator import NotAllowed, approve, ask_again, digest, save_answers, unanswered
from .db import DB, STATUSES, now
from .models import Draft, Profile

HERE = Path(__file__).parent
FILES = {"resume": "application/pdf", "cover_letter": "application/pdf", "filled": "image/png", "sent": "image/png"}

# button -> (from, to, what the log says)
MOVES = {
    "dismiss": (("found", "low_match", "shortlisted", "awaiting_approval", "needs_you"), "dismissed", "Dismissed"),
    "restore": (("dismissed",), "shortlisted", "Brought back"),
    "take_back": (("approved",), "awaiting_approval", "Took the approval back"),
    "sent": (("check_submission", "needs_you", "awaiting_approval"), "submitted", "Marked as sent"),
    "not_sent": (("check_submission",), "awaiting_approval", "Marked as not sent"),
    "interview": (("submitted",), "interview", "Got an interview"),
    "offer": (("submitted", "interview"), "offer", "Got an offer"),
    "rejected": (("submitted", "interview", "offer"), "rejected", "Turned down by the employer"),
}

SOURCES = {"profile": "from your resume", "saved_answer": "your saved answer", "written": "written for this job",
           "missing": "", "you": "typed by you"}


def is_local(host: str) -> bool:
    return host in ("127.0.0.1", "localhost")


def create_app(cfg: Config, db: DB, wake: Callable[[], None] = lambda: None, password: str = "") -> FastAPI:
    if not password and not is_local(cfg.dashboard.host):
        raise SystemExit("Set DASHBOARD_PASSWORD in .env before opening the dashboard to other computers.")
    login = HTTPBasic(auto_error=False)
    token = secrets.token_urlsafe(24)  # in every form, so another website can't press these buttons
    zone = ZoneInfo(cfg.timezone)

    def signed_in(who: HTTPBasicCredentials | None = Depends(login)) -> None:
        if password and not (who and secrets.compare_digest(who.password.encode(), password.encode())):
            raise HTTPException(401, "Sign in first", {"WWW-Authenticate": "Basic"})

    app = FastAPI(dependencies=[Depends(signed_in)], docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware,
                       allowed_hosts=["127.0.0.1", "localhost", *cfg.dashboard.allowed_hosts])
    pages = Jinja2Templates(HERE / "templates")

    def when(iso: str | None) -> str:
        return datetime.fromisoformat(iso).astimezone(zone).strftime("%d %b, %H:%M") if iso else ""

    pages.env.filters["when"] = when
    pages.env.filters["link"] = lambda u: u if urlparse(u or "").scheme in ("http", "https") else ""
    pages.env.filters["host"] = lambda u: urlparse(u or "").hostname or ""
    pages.env.globals.update(token=token, statuses=STATUSES, sources=SOURCES)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        r = await call_next(request)
        r.headers["Content-Security-Policy"] = ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                                                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Cache-Control"] = "no-store"
        return r

    async def posted(request: Request) -> dict[str, str]:
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        if not secrets.compare_digest(form.pop("token", "").encode(), token.encode()):
            raise HTTPException(403, "This page is out of date. Go back, reload it and try again.")
        return form

    def job_or_404(job_id: int) -> dict:
        row = db.get(job_id)
        if not row:
            raise HTTPException(404, "No such job")
        return row

    def profile() -> Profile | None:
        path = cfg.data / "profile.json"
        return Profile(**json.loads(path.read_text(encoding="utf-8"))["profile"]) if path.exists() else None

    # ------------------------------------------------------------ pages
    @app.get("/")
    def home(request: Request):
        groups: dict[str, list] = {g: [] for g in ("you", "working", "shortlist", "applied", "archive")}
        for row in db.by_status(*STATUSES):
            groups[STATUSES[row["status"]][1]].append(row)
        searching = db.get_kv("searching") == "1" or db.get_kv("search_requested") == "1"
        return pages.TemplateResponse(request, "home.html", {
            "groups": groups, "events": db.events(limit=12), "searching": searching, "cfg": cfg,
            "last_search": db.get_kv("last_search"), "refresh": searching or bool(groups["working"])})

    @app.get("/jobs/{job_id}")
    def job(request: Request, job_id: int):
        return show(request, job_id)

    def show(request: Request, job_id: int, error: str = "", status: int = 200):
        row = job_or_404(job_id)
        form, p = row["form"] or {}, profile()
        answers = {a["key"]: a for a in form.get("answers", [])}
        return pages.TemplateResponse(request, "job.html", {
            "row": row, "job": row["job"], "form": form, "error": error, "missing": unanswered(row),
            "fields": [(f, answers.get(f["key"], {"value": "", "source": "missing"})) for f in form.get("fields", [])],
            "seen": digest(row) if row["status"] == "awaiting_approval" else "",
            "resume": tailored(p, Draft(**row["draft"])) if p and row["draft"] else None,
            "files": [k for k in FILES if _file(row, k)], "events": db.events(job_id),
            "refresh": STATUSES[row["status"]][1] == "working"}, status_code=status)

    @app.get("/profile")
    def profile_page(request: Request):
        return pages.TemplateResponse(request, "profile.html", {"p": profile(), "path": str(cfg.data / "profile.json")})

    def _file(row: dict, kind: str) -> Path | None:
        if kind in ("filled", "sent"):
            path = cfg.data.resolve() / "documents" / str(row["id"]) / f"{kind}.png"
        else:
            path = Path(((row["form"] or {}).get("files") or {}).get(kind) or "nothing")
        return path if path.is_file() else None

    @app.get("/jobs/{job_id}/files/{kind}")
    def file(job_id: int, kind: str):
        path = _file(job_or_404(job_id), kind) if kind in FILES else None
        if not path:
            raise HTTPException(404, "No such file")
        return FileResponse(path, media_type=FILES[kind], filename=path.name, content_disposition_type="inline")

    # ------------------------------------------------------------ buttons
    @app.post("/search")
    def search(form: dict = Depends(posted)):
        db.set_kv("search_requested", "1")
        wake()
        return RedirectResponse("/", 303)

    @app.post("/jobs/{job_id}/{action}")
    def act(request: Request, job_id: int, action: str, form: dict = Depends(posted)):
        job_or_404(job_id)
        try:
            if action == "answers":
                save_answers(db, job_id, form)
            elif action == "approve":
                approve(db, job_id, form.get("seen", ""))
            elif action == "prepare":
                ask_again(db, job_id, form.get("note", ""))
            elif action in MOVES:
                from_, to, words = MOVES[action]
                if not db.move(job_id, from_, to):
                    raise NotAllowed("This one has moved on since the page was opened.")
                if action == "sent":
                    db.update(job_id, submitted_at=(db.get(job_id)["submitted_at"] or now()))
                elif action == "not_sent":
                    db.update(job_id, submitted_at=None)
                db.log(job_id, "you", words)
            else:
                raise HTTPException(404, "No such button")
        except NotAllowed as e:
            return show(request, job_id, error=str(e), status=409)
        wake()
        return RedirectResponse("/" if action in ("dismiss", "approve") else f"/jobs/{job_id}", 303)

    return app
