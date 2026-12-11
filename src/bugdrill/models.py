"""Data shapes shared by the engine, the AI layer and the reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Outcome = Literal["caught", "missed", "unconfirmed", "invalid", "error"]


class Mutant(BaseModel):
    """One planted bug: replace lines start..end of `file` with `replacement`."""

    file: str
    start_line: int
    end_line: int
    replacement: str
    pattern: str
    description: str
    source: Literal["rule", "ai"] = "rule"
    risk: float = 0.0
    id: str = ""
    fingerprint: str = ""  # stable across pushes (no line numbers): used to silence a finding


class SuggestedTest(BaseModel):
    code: str
    path: str
    fails_on_bug: bool
    passes_on_real_code: bool


class MutantResult(BaseModel):
    mutant: Mutant
    framework: str
    outcome: Outcome
    tests_run: int = 0
    tests_reached: list[str] = Field(default_factory=list)  # tests that execute the planted lines
    caught_by: list[str] = Field(default_factory=list)
    duration_s: float = 0.0
    note: str = ""
    original: str = ""  # the original lines, for the report
    suggested_test: SuggestedTest | None = None


class Uncovered(BaseModel):
    file: str
    start_line: int
    end_line: int
    snippet: str


class Finding(BaseModel):
    path: str
    line: int
    rule: str
    severity: Literal["warning", "info"]
    message: str
    proof: str = ""


class Stats(BaseModel):
    planted: int = 0
    caught: int = 0
    missed: int = 0
    unconfirmed: int = 0
    invalid: int = 0
    duration_s: float = 0.0
    ai_calls: int = 0
    ai_cost_usd: float = 0.0
    ai_tokens: int = 0
    ignored: int = 0  # candidate bugs skipped because they were marked "not useful"
    flaky_tests: list[str] = Field(default_factory=list)  # left out: they flip on the real code


class RunMeta(BaseModel):
    """Where and when a run happened. Filled from GitHub Actions or local git; used by the dashboard."""

    repo: str = ""
    pr_number: int | None = None
    pr_title: str = ""
    pr_url: str = ""
    author: str = ""
    branch: str = ""
    sha: str = ""
    run_url: str = ""
    dashboard_url: str = ""
    created_at: str = ""  # ISO 8601, UTC


class Report(BaseModel):
    version: str
    meta: RunMeta = Field(default_factory=RunMeta)
    status: Literal["ok", "skipped", "no-changes"] = "ok"
    reason: str = ""
    base: str = ""
    head: str = ""
    frameworks: list[str] = Field(default_factory=list)
    unsupported: list[str] = Field(default_factory=list)
    changed_files: int = 0
    results: list[MutantResult] = Field(default_factory=list)
    uncovered: list[Uncovered] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    stats: Stats = Field(default_factory=Stats)
    ai_enabled: bool = False
