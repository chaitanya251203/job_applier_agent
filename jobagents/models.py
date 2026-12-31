"""Data passed between agents. The LLM-facing models double as output schemas."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class Job(BaseModel):
    source: str
    external_id: str
    title: str
    company: str
    location: str = ""
    remote: bool = False
    url: str
    apply_url: str
    description: str = ""
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None


# --- Profile agent ---
class Experience(BaseModel):
    company: str
    title: str
    start: str
    end: str
    bullets: list[str]


class Project(BaseModel):
    name: str
    bullets: list[str]


class Education(BaseModel):
    institution: str
    degree: str
    year: str


class Profile(BaseModel):
    full_name: str
    email: str
    phone: str
    location: str
    linkedin: str
    github: str
    website: str
    summary: str
    skills: list[str]
    experience: list[Experience]
    projects: list[Project]
    education: list[Education]
    certifications: list[str]


# --- Matcher agent ---
class Match(BaseModel):
    score: int
    reasons: list[str]
    gaps: list[str]
    dealbreaker: str


# --- Writer agent ---
class TailoredBullets(BaseModel):
    index: int
    bullets: list[str]


class Draft(BaseModel):
    """Only wording. Employers, titles and dates always come from the profile."""
    summary: str
    skills: list[str]
    experience: list[TailoredBullets]
    projects: list[TailoredBullets]
    cover_letter: str


# --- Reviewer agent ---
class Review(BaseModel):
    approved: bool
    problems: list[str]


# --- Form agent ---
class Field(BaseModel):
    key: str
    label: str
    kind: Literal["text", "textarea", "select", "combobox", "radio", "checkbox", "file", "password"]
    required: bool = False
    options: list[str] = []
    default: str = ""  # what the site had already filled in


class FieldAnswer(BaseModel):
    key: str
    value: str
    source: Literal["profile", "saved_answer", "written", "missing", "you"]


class FormAnswers(BaseModel):
    answers: list[FieldAnswer]
