"""python -m jobagents [serve | search | check | demo]"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn
from pydantic import ValidationError

from .app import create_app
from .config import Config, Search, load_config
from .coordinator import Coordinator
from .db import DB
from .worker import Browser, Worker


def serve(cfg: Config, llm, fetch=None) -> None:
    db = DB(cfg.data / "jobs.db")
    extra = {"fetch": fetch} if fetch else {}
    worker = Worker(cfg, db, lambda browser: Coordinator(cfg, db, llm, browser, **extra))
    app = create_app(cfg, db, worker.wake.set, os.environ.get("DASHBOARD_PASSWORD", ""))
    worker.start()
    print(f"\n  Dashboard: http://localhost:{cfg.dashboard.port}\n  Stop with Ctrl+C\n", flush=True)
    try:
        uvicorn.run(app, host=cfg.dashboard.host, port=cfg.dashboard.port, log_level="warning")
    finally:
        worker.stop()


def search(cfg: Config, llm) -> None:
    """One search and scoring round, then exit. Preparing and sending only happen in serve."""
    db = DB(cfg.data / "jobs.db")
    new, good = Coordinator(cfg, db, llm).search()
    for e in reversed(db.events(limit=15)):
        print(f"  {e['agent']}: {e['message']}")
    print(f"{new} new, {good} shortlisted. Open the dashboard with: python -m jobagents")


def check(cfg: Config) -> bool:
    """Everything a first run needs, without spending anything."""
    from .agents import read_resume
    ok = True

    def line(name: str, problem: str = "") -> None:
        nonlocal ok
        ok = ok and not problem
        print(f"  {'ok     ' if not problem else 'missing'}  {name}{': ' + problem if problem else ''}")

    line("config.yaml")
    try:
        read_resume(cfg.resume)
        line("resume")
    except (OSError, ValueError) as e:
        line("resume", str(e))
    line("Claude API key", "" if os.environ.get("ANTHROPIC_API_KEY") else "put ANTHROPIC_API_KEY in .env")
    s = cfg.sources
    line("job sources", "" if s.greenhouse or s.lever or s.ashby or s.adzuna_country
         else "add at least one company under sources in config.yaml")
    if s.adzuna_country:
        line("Adzuna keys", "" if os.environ.get("ADZUNA_APP_ID") and os.environ.get("ADZUNA_APP_KEY")
             else "put ADZUNA_APP_ID and ADZUNA_APP_KEY in .env")
    browser = Browser()
    try:
        browser()
        line("browser")
    except Exception as e:
        line("browser", str(e).splitlines()[0])
    finally:
        browser.close()
    return ok


def demo(port: int) -> None:
    """The real thing with a made-up person, a pretend model and a pretend employer on this computer."""
    from . import practice
    folder = Path("demo-data")
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    (folder / "resume.txt").write_text(practice.RESUME, encoding="utf-8")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        employer = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(practice.site(), host="127.0.0.1", port=employer, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    cfg = Config(resume=str(folder / "resume.txt"), data_dir=str(folder), search_times=[],
                 search=Search(titles=["Data Analyst"], locations=["Pune"]), dashboard={"port": port},
                 answers={"visa sponsorship": "No"})
    print("\n  Demo: a made-up person applying to a pretend employer. Press Search now to begin.")
    serve(cfg, practice.PretendModel(), fetch=lambda cfg, on_error: practice.jobs(f"http://127.0.0.1:{employer}"))


def main() -> None:
    ap = argparse.ArgumentParser(prog="jobagents", description="Finds jobs, prepares applications, sends what you approve.")
    ap.add_argument("command", nargs="?", default="serve", choices=["serve", "search", "check", "demo"],
                    help="serve: dashboard and background work (default). search: look for jobs once. "
                         "check: is everything set up? demo: try it with pretend data")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--port", type=int, default=8000, help="only for the demo")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    if args.command == "demo":
        return demo(args.port)
    try:
        cfg = load_config(args.config)
    except FileNotFoundError:
        sys.exit(f"{args.config} not found. Copy config.example.yaml to config.yaml and fill it in.")
    except (ValidationError, ValueError) as e:
        sys.exit(f"There's a mistake in {args.config}:\n{e}")
    if args.command == "check":
        sys.exit(0 if check(cfg) else 1)
    from .llm import Claude
    llm = Claude(cfg.models.fast, cfg.models.strong)
    search(cfg, llm) if args.command == "search" else serve(cfg, llm)


if __name__ == "__main__":
    main()
