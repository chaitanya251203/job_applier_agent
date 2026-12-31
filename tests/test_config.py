import pytest

from jobagents.config import load_config

BASE = "resume: r.pdf\nsearch: {titles: [Data Analyst]}\n"


def load(tmp_path, monkeypatch, text):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text(BASE + text)
    return load_config()


def test_yes_and_no_stay_words(tmp_path, monkeypatch):
    c = load(tmp_path, monkeypatch, "answers: {need sponsorship: no, notice period: 30}\n")
    assert c.answers == {"need sponsorship": "No", "notice period": "30"}


@pytest.mark.parametrize("bad", ["serch_times: []\n", "search_times: ['25:00']\n", "timezone: Asia/Nowhere\n"])
def test_mistakes_are_caught_at_startup(tmp_path, monkeypatch, bad):
    with pytest.raises(ValueError):
        load(tmp_path, monkeypatch, bad)
