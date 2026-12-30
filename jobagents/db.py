"""SQLite tracker. A job's status is also the work queue, so restarts lose nothing."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Job

# status -> (label, group on the dashboard)
STATUSES = {
    "found": ("Found, not scored yet", "working"),
    "low_match": ("Low match", "archive"),
    "shortlisted": ("Shortlisted", "shortlist"),
    "prepare_requested": ("Queued to prepare", "working"),
    "preparing": ("Preparing", "working"),
    "awaiting_approval": ("Ready for your approval", "you"),
    "needs_you": ("Needs you", "you"),
    "check_submission": ("Check if this was sent", "you"),
    "approved": ("Approved, sending soon", "working"),
    "submitting": ("Sending", "working"),
    "submitted": ("Submitted", "applied"),
    "interview": ("Interview", "applied"),
    "offer": ("Offer", "applied"),
    "rejected": ("Rejected by employer", "archive"),
    "dismissed": ("Dismissed", "archive"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, source TEXT, external_id TEXT, fingerprint TEXT UNIQUE,
  title TEXT, company TEXT, status TEXT NOT NULL, note TEXT DEFAULT '', score INTEGER,
  job TEXT NOT NULL, match TEXT, draft TEXT, review TEXT, form TEXT,
  created_at TEXT, updated_at TEXT, submitted_at TEXT,
  UNIQUE(source, external_id));
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, job_id INTEGER, at TEXT, agent TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""
JSON_COLS = {"job", "match", "draft", "review", "form"}
COLS = JSON_COLS | {"note", "score", "submitted_at"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fingerprint(job: Job) -> str:
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return "|".join(map(norm, (job.company, job.title, job.location)))


class DB:
    def __init__(self, path: str | Path):
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self.lock, self.con:
            return self.con.execute(sql, args)

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            rows = [dict(r) for r in self.con.execute(sql, args)]
        for r in rows:
            for c in JSON_COLS & r.keys():
                r[c] = json.loads(r[c]) if r[c] else None
        return rows

    def add_job(self, job: Job) -> int | None:
        """Returns the new id, or None when we already have this job."""
        cur = self._exec(
            "INSERT OR IGNORE INTO jobs(source,external_id,fingerprint,title,company,status,job,created_at,updated_at)"
            " VALUES(?,?,?,?,?,'found',?,?,?)",
            (job.source, job.external_id, fingerprint(job), job.title, job.company,
             job.model_dump_json(), now(), now()))
        return cur.lastrowid if cur.rowcount else None

    def get(self, job_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM jobs WHERE id=?", (job_id,))
        return rows[0] if rows else None

    def by_status(self, *statuses: str, limit: int = 500) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return self._rows(
            f"SELECT * FROM jobs WHERE status IN ({marks}) ORDER BY score DESC, updated_at DESC LIMIT ?",
            (*statuses, limit))

    def update(self, job_id: int, **cols: Any) -> None:
        assert set(cols) <= COLS, cols.keys()
        vals = [json.dumps(v) if k in JSON_COLS and v is not None else v for k, v in cols.items()]
        self._exec(f"UPDATE jobs SET {','.join(k + '=?' for k in cols)}, updated_at=? WHERE id=?",
                   (*vals, now(), job_id))

    def move(self, job_id: int, from_: tuple[str, ...], to: str, note: str = "") -> bool:
        """Atomic status change. False means someone else moved the job first."""
        assert to in STATUSES
        marks = ",".join("?" * len(from_))
        cur = self._exec(
            f"UPDATE jobs SET status=?, note=?, updated_at=? WHERE id=? AND status IN ({marks})",
            (to, note, now(), job_id, *from_))
        return cur.rowcount == 1

    def log(self, job_id: int | None, agent: str, message: str) -> None:
        self._exec("INSERT INTO events(job_id,at,agent,message) VALUES(?,?,?,?)",
                   (job_id, now(), agent, message[:1000]))

    def events(self, job_id: int | None = None, limit: int = 50) -> list[dict]:
        if job_id is None:
            return self._rows("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
        return self._rows("SELECT * FROM events WHERE job_id=? ORDER BY id DESC LIMIT ?", (job_id, limit))

    def get_kv(self, k: str) -> str | None:
        rows = self._rows("SELECT v FROM kv WHERE k=?", (k,))
        return rows[0]["v"] if rows else None

    def set_kv(self, k: str, v: str) -> None:
        self._exec("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def submitted_since(self, iso: str) -> int:
        return self._rows("SELECT COUNT(*) n FROM jobs WHERE submitted_at>=?", (iso,))[0]["n"]

    def recover(self) -> None:
        """After a crash: redo safe work, but never resend an application."""
        self._exec("UPDATE jobs SET status='prepare_requested' WHERE status='preparing'")
        self._exec("UPDATE jobs SET status='check_submission', note=? WHERE status='submitting'",
                   ("The app stopped while sending. Check your email or the employer's site before trying again.",))
