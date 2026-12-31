"""Settings from config.yaml, with secrets read from the environment (.env)."""
from __future__ import annotations

import os
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in config.yaml is an error, not silence


class Search(Strict):
    titles: list[str]
    locations: list[str] = []
    remote_ok: bool = True
    exclude_words: list[str] = []
    min_salary: int | None = None
    salary_currency: str = "INR"
    work_countries: list[str] = ["India"]


class Sources(Strict):
    greenhouse: list[str] = []
    lever: list[str] = []
    ashby: list[str] = []
    adzuna_country: str | None = None


class Limits(Strict):
    shortlist_score: int = 70
    max_scored_per_run: int = 40
    auto_prepare_per_run: int = 3
    max_submissions_per_day: int = 10


class Models(Strict):
    fast: str = "claude-haiku-5-5"
    strong: str = "claude-sonnet-5-6"


class Dashboard(Strict):
    host: str = "127.0.0.1"
    port: int = 8000
    allowed_hosts: list[str] = []  # the domain name, once it runs on a server


class Config(Strict):
    resume: str
    search: Search
    sources: Sources = Field(default_factory=Sources)
    limits: Limits = Field(default_factory=Limits)
    models: Models = Field(default_factory=Models)
    dashboard: Dashboard = Field(default_factory=Dashboard)
    search_times: list[str] = ["08:10"]
    timezone: str = "Asia/Kolkata"
    answers: dict[str, str] = {}
    data_dir: str = "data"

    @field_validator("search_times")
    @classmethod
    def _times(cls, v: list[str]) -> list[str]:
        for t in v:
            time.fromisoformat(t)  # raises on anything that isn't HH:MM
        return v

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception:
            raise ValueError(f"unknown timezone '{v}', use a name like Asia/Kolkata") from None
        return v

    @property
    def data(self) -> Path:
        p = Path(self.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p


def load_env(path: str = ".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def load_config(path: str = "config.yaml") -> Config:
    load_env()
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    raw["answers"] = {str(k): _plain(v) for k, v in (raw.get("answers") or {}).items()}
    return Config.model_validate(raw)


def _plain(v) -> str:
    # yaml reads a bare yes/no as true/false, forms want the words back
    return {True: "Yes", False: "No"}[v] if isinstance(v, bool) else str(v)
