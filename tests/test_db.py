from jobagents.db import DB
from jobagents.models import Job


def job(**kw):
    d = dict(source="x", external_id="1", title="Data Analyst", company="Acme", location="Pune",
             url="http://a", apply_url="http://a")
    return Job(**{**d, **kw})


def test_same_job_from_two_feeds_is_added_once(tmp_path):
    db = DB(tmp_path / "t.db")
    assert db.add_job(job())
    assert db.add_job(job()) is None
    assert db.add_job(job(source="y", external_id="9", title="data analyst ")) is None
    assert db.add_job(job(external_id="2", location="Delhi"))


def test_status_change_only_happens_once(tmp_path):
    db = DB(tmp_path / "t.db")
    i = db.add_job(job())
    assert db.move(i, ("found",), "shortlisted")
    assert not db.move(i, ("found",), "dismissed")
    assert db.get(i)["status"] == "shortlisted"


def test_restart_never_resends(tmp_path):
    db = DB(tmp_path / "t.db")
    a, b = db.add_job(job()), db.add_job(job(external_id="2", title="Other"))
    db.move(a, ("found",), "submitting")
    db.move(b, ("found",), "preparing")
    db.recover()
    assert db.get(a)["status"] == "check_submission"
    assert db.get(b)["status"] == "prepare_requested"
