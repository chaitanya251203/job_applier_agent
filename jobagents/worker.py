"""Runs in the background next to the dashboard: searches on time, prepares, and sends what was approved."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from .config import Config
from .coordinator import Coordinator
from .db import DB, now
from .forms import NeedsUser

log = logging.getLogger("jobagents")


def last_slot(times: list[str], tz: str, at: datetime) -> datetime | None:
    """The latest planned search at or before `at`."""
    here = at.astimezone(ZoneInfo(tz))
    slots = [datetime.combine(here.date() - timedelta(days=d), time.fromisoformat(t), ZoneInfo(tz))
             for t in times for d in (0, 1)]
    return max((s for s in slots if s <= here), default=None)


def search_due(times: list[str], tz: str, last: str | None, at: datetime) -> bool:
    """True when a planned time passed since the last search, also while the laptop was closed."""
    slot = last_slot(times, tz, at)
    return bool(slot and last and datetime.fromisoformat(last) < slot)


class Browser:
    """Starts Chromium when it's first needed. Playwright wants all of it on one thread."""

    def __init__(self, headless: bool = True):
        self.headless, self._pw, self._browser = headless, None, None

    def __call__(self):
        if self._browser and self._browser.is_connected():
            return self._browser
        from playwright.sync_api import Error, sync_playwright
        self._pw = self._pw or sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(headless=self.headless)
        except Error as e:
            if "Executable doesn't exist" in str(e):
                raise NeedsUser("The browser isn't installed yet. Run: playwright install chromium") from None
            if "missing dependencies" in str(e):
                raise NeedsUser("The browser needs a few system parts. Run: playwright install-deps chromium") from None
            raise
        return self._browser

    def close(self) -> None:
        for thing, stop in ((self._browser, "close"), (self._pw, "stop")):
            try:
                if thing:
                    getattr(thing, stop)()
            except Exception:
                pass
        self._browser = self._pw = None


class Worker(threading.Thread):
    def __init__(self, cfg: Config, db: DB, make: Callable[[Browser], Coordinator]):
        super().__init__(name="worker", daemon=True)
        self.cfg, self.db, self.make = cfg, db, make
        self.wake, self.stopping = threading.Event(), threading.Event()

    def run(self) -> None:
        browser = Browser()
        try:
            self.db.recover()
            self.db.set_kv("searching", "0")
            if not self.db.get_kv("last_search"):  # a first start waits for the next planned time or the button
                self.db.set_kv("last_search", now())
            coordinator = self.make(browser)
            while not self.stopping.is_set():
                try:
                    busy = self.tick(coordinator)
                except Exception as e:  # one bad job must not end the whole thing
                    log.exception("worker")
                    self.db.log(None, "coordinator", f"{type(e).__name__}: {e}")
                    busy = False
                if not busy:
                    self.wake.wait(20)
                    self.wake.clear()
        finally:
            browser.close()

    def tick(self, coordinator: Coordinator) -> bool:
        asked = self.db.get_kv("search_requested") == "1"
        if asked or search_due(self.cfg.search_times, self.cfg.timezone, self.db.get_kv("last_search"),
                               datetime.now(timezone.utc)):
            self.db.set_kv("search_requested", "0")
            self.db.set_kv("last_search", now())
            self.db.set_kv("searching", "1")
            try:
                coordinator.search()
            finally:
                self.db.set_kv("searching", "0")
            return True
        return coordinator.step()

    def stop(self) -> None:
        self.stopping.set()
        self.wake.set()
        self.join(timeout=30)
