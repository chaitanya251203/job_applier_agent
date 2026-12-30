from jobagents.documents import letter_html, resume_html
from tests.test_agents import P


def test_resume_has_the_facts_and_skips_empty_parts():
    h = resume_html(P)
    assert "Analyst, Acme" in h and "2022 - 2024" in h and "Cut report time by 30%" in h
    assert "Projects" not in h and "Certifications" not in h


def test_text_is_escaped():
    h = letter_html(P, "Dear <script>alert(1)</script> team,\n\nHello\nthere")
    assert "<script>" not in h and "Hello<br>there" in h
