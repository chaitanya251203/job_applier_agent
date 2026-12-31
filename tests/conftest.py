import pytest

from jobagents import practice
from jobagents.config import Config, Search
from jobagents.db import DB


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "resume.txt").write_text(practice.RESUME)
    return Config(resume=str(tmp_path / "resume.txt"), data_dir=str(tmp_path / "data"), search_times=[],
                  search=Search(titles=["Data Analyst"], locations=["Pune"]), answers={"visa sponsorship": "No"})


@pytest.fixture
def db(cfg):
    return DB(cfg.data / "jobs.db")
