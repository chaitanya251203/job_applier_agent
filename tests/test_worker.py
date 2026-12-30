from datetime import datetime

import pytest

from jobagents.worker import Worker, search_due

TZ = "Asia/Kolkata"


def at(s): return datetime.fromisoformat(f"2026-12-30T{s}:00+05:30")


@pytest.mark.parametrize("last,now,due", [
    ("2026-12-30T07:00:00+05:30", "08:09", False),
    ("2026-12-30T07:00:00+05:30", "08:10", True),
    ("2026-12-30T08:10:05+05:30", "12:00", False),
    ("2026-12-29T08:10:00+05:30", "20:00", True),   # the laptop was closed at 08:10
    ("2026-12-28T09:00:00+05:30", "06:00", True),   # yesterday's was missed too
    ("2026-12-30T02:40:00+00:00", "08:11", False),  # stored in UTC, same moment as 08:10 here
    (None, "09:00", False)])
def test_when_a_search_is_due(last, now, due):
    assert search_due(["08:10"], TZ, last, at(now)) is due


def test_no_times_means_never():
    assert not search_due([], TZ, "2020-01-01T00:00:00+00:00", at("09:00"))


class Counting:
    searches = 0
    def search(self): self.searches += 1
    def step(self): return False


def test_search_button_searches_once(cfg, db):
    w, c = Worker(cfg, db, None), Counting()
    assert not w.tick(c)
    db.set_kv("search_requested", "1")
    assert w.tick(c) and not w.tick(c)
    assert c.searches == 1


def test_a_failed_search_is_not_repeated_in_a_loop(cfg, db):
    w, c = Worker(cfg, db, None), Counting()
    c.search = lambda: 1 / 0
    db.set_kv("search_requested", "1")
    with pytest.raises(ZeroDivisionError):
        w.tick(c)
    assert db.get_kv("searching") == "0" and not w.tick(c)
