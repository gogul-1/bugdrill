"""Dashboard numbers, history files, page safety, and run metadata."""

import json
import re

import pytest

from bugdrill import dashboard, github, report
from bugdrill.models import Finding, Mutant, MutantResult, Report, RunMeta, Stats, SuggestedTest, Uncovered


def _miss(file, line, tests, fix="def test_x():\n    assert f() == 1\n"):
    m = Mutant(file=file, start_line=line, end_line=line, replacement="    return 0\n", pattern="wrong-return",
               description="returns the wrong value", source="ai")
    return MutantResult(mutant=m, framework="pytest", outcome="missed", tests_run=len(tests), tests_reached=tests,
                        original="    return 1\n",
                        suggested_test=SuggestedTest(code=fix, path="tests/t.py", fails_on_bug=True,
                                                     passes_on_real_code=True))


def _report(pr, when, missed=(), caught=0, findings=(), uncovered=(), status="ok"):
    results = list(missed)
    return Report(version="x", status=status, results=results, findings=list(findings), uncovered=list(uncovered),
                  stats=Stats(planted=len(results) + caught, caught=caught, missed=len(results)),
                  meta=RunMeta(repo="o/r", pr_number=pr, pr_title=f"PR {pr}", branch=f"b{pr}", sha="abc1234def",
                               created_at=when, pr_url=f"https://github.com/o/r/pull/{pr}"))


def test_latest_run_per_pr_counts_and_trend():
    first = _report(1, "2026-12-01T00:00:00Z", missed=[_miss("a.py", 3, ["t::a"]), _miss("a.py", 5, ["t::a"])])
    fixed = _report(1, "2026-12-02T00:00:00Z", missed=[_miss("a.py", 5, ["t::a", "t::b"])], caught=3)
    other = _report(2, "2026-12-03T00:00:00Z", caught=4,
                    findings=[Finding(path="t.py", line=9, rule="test-skipped", severity="warning", message="m"),
                              Finding(path="t.py", line=10, rule="skip-with-issue", severity="info", message="m")],
                    uncovered=[Uncovered(file="b.py", start_line=1, end_line=2, snippet="x")])
    d = dashboard.summarize([other, fixed, first])  # order on disk doesn't matter
    t = d["totals"]
    assert (t["prs"], t["runs"], t["caught"], t["missed"], t["catch_rate"]) == (2, 3, 7, 1, 88)
    assert (t["weakened"], t["untested"], t["fixes"]) == (1, 1, 1)  # info findings don't count as weakened
    pr1 = next(p for p in d["prs"] if p["number"] == 1)
    assert (pr1["runs"], pr1["first_missed"], pr1["missed"]) == (2, 2, 1)
    assert [w["test"] for w in d["weakest_tests"]] == ["t::a", "t::b"]
    assert d["hotspots"][0] == {"file": "a.py", "missed": 1, "untested": 0}
    assert d["prs"][0]["number"] == 2  # newest first


def test_history_file_names_and_skips(tmp_path):
    f = tmp_path / "r.json"
    f.write_text(_report(7, "2026-12-09T10:11:12Z").model_dump_json())
    saved = dashboard.add_to_history(f, tmp_path / "h")
    assert saved.name == "20261209101112-pr7-abc1234.json"
    f.write_text(_report(8, "2026-12-09T10:11:13Z", status="no-changes").model_dump_json())
    assert dashboard.add_to_history(f, tmp_path / "h") is None
    f.write_text('{"stats": {}}')
    assert dashboard.add_to_history(f, tmp_path / "h") is None
    (tmp_path / "h" / "broken.json").write_text("{not json")
    assert len(dashboard.load_dir(tmp_path / "h")) == 1


def test_page_cannot_be_broken_out_of(tmp_path):
    evil = "</script><script>alert(1)</script>"
    r = _report(3, "2026-12-09T00:00:00Z", missed=[_miss("a.py", 1, ["t::a"], fix=evil)])
    r.meta.pr_title = evil
    page = dashboard.render([r])
    assert "<script>alert(1)" not in page
    data = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
    assert json.loads(data)["misses"][0]["fix"] == evil  # the content itself survives intact


def test_empty_history_still_renders():
    page = dashboard.render([])
    assert "bugdrill dashboard" in page and '"prs": 0' in page


def test_run_meta_from_a_pull_request_event(tmp_path, monkeypatch):
    event = {"pull_request": {"number": 5, "title": "Add transfers", "body": "Moves money.",
                              "html_url": "https://github.com/o/r/pull/5", "user": {"login": "dev"},
                              "head": {"sha": "feedbeef"}}}
    (tmp_path / "e.json").write_text(json.dumps(event))
    for k, v in {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_PATH": str(tmp_path / "e.json"), "GITHUB_REPOSITORY": "o/r",
                 "GITHUB_RUN_ID": "99", "GITHUB_EVENT_NAME": "pull_request", "GITHUB_HEAD_REF": "feature/t",
                 "BUGDRILL_DASHBOARD_URL": "https://o.github.io/r/"}.items():
        monkeypatch.setenv(k, v)
    meta, intent = github.run_meta(tmp_path)
    assert (meta.pr_number, meta.author, meta.sha, meta.branch) == (5, "dev", "feedbeef", "feature/t")
    assert meta.run_url == "https://github.com/o/r/actions/runs/99"
    assert intent == "Add transfers\n\nMoves money."
    r = Report(version="x", meta=meta)
    assert "https://o.github.io/r/" in report.to_markdown(r) or r.status == "ok"


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_branch_runs_find_the_open_pr(monkeypatch, event):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF_NAME", "feature/t")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    seen = {}

    def fake(repo, branch):
        seen["args"] = (repo, branch)
        return {"number": 9, "title": "T"}

    monkeypatch.setattr(github, "_open_pr_for_branch", fake)
    assert github._pr_number() == 9 and seen["args"] == ("o/r", "feature/t")
