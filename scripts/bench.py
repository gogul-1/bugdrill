"""Seeded benchmark: run bugdrill on projects with known weak spots and publish the numbers.

    uv run python scripts/bench.py                 # rule-based bugs + saved AI responses
    uv run python scripts/bench.py --live          # call the AI provider and save responses
    uv run python scripts/bench.py --repeat 3      # consistency across repeated runs

Each case in conformance/pytest/<case>/ has base/ and pr/ folders (or reuses the demo project)
and an expected.toml listing code that the PR's tests do NOT really check (`weak`), code they
DO check (`strong`), and the weakened-test rules that should fire.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from bugdrill import __version__, config, engine  # noqa: E402
from bugdrill.ai import make_brain  # noqa: E402
from bugdrill.cli import load_dotenv  # noqa: E402
from bugdrill.demo import HERE as DEMO_DIR  # noqa: E402
from bugdrill.demo import INTENT as DEMO_INTENT  # noqa: E402

CASES = ROOT / "conformance" / "pytest"
CASSETTE = CASES / "cassette.json"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=bench", "-c", "user.email=bench@bugdrill.invalid",
                    "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True, capture_output=True)


def build(case: Path, tmp: Path) -> Path:
    src = DEMO_DIR if case.name == "shop" else case
    repo = tmp / case.name
    shutil.copytree(src / "base", repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    shutil.copytree(src / "pr", repo, dirs_exist_ok=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "pr")
    return repo


def line_of(repo: Path, snippet: str) -> tuple[str, int] | None:
    for f in sorted(repo.rglob("*.py")):
        if "tests" in f.parts:
            continue
        for i, line in enumerate(f.read_text().splitlines(), 1):
            if snippet in line:
                return f.relative_to(repo).as_posix(), i
    return None


def flagged(report, path: str, line: int, outcomes: tuple[str, ...], uncovered: bool = True) -> bool:
    for r in report.results:
        m = r.mutant
        if r.outcome in outcomes and m.file == path and m.start_line <= line <= m.end_line:
            return True
    return uncovered and any(u.file == path and u.start_line <= line <= u.end_line for u in report.uncovered)


def run_case(case: Path, mode: str, budget: int) -> dict:
    expected = tomllib.loads((case / "expected.toml").read_text())
    tmp = Path(tempfile.mkdtemp())
    try:
        repo = build(case, tmp)
        cfg = config.Config(base="main", budget=budget, workers=4)
        cfg.ai.provider = config.pick_provider()
        # Offline evaluation: be gentle with free-tier keys and wait out their limits.
        cfg.ai.concurrency, cfg.ai.quota_wait_s = 2, 1200
        brain = None
        if mode != "rules":
            cfg.ai.replay = str(CASSETTE) if mode == "replay" else None
            cfg.ai.record = str(CASSETTE) if mode == "live" else None
            brain = make_brain(cfg.ai, log=lambda m: print(m, file=sys.stderr))
        intent = DEMO_INTENT if case.name == "shop" else expected["description"]
        started = time.monotonic()
        report = asyncio.run(engine.run(repo, cfg, brain=brain, intent=intent))
        elapsed = time.monotonic() - started
        weak = [line_of(repo, s) for s in expected["weak"]]
        strong = [line_of(repo, s) for s in expected["strong"]]
        gaps_any = sum(1 for w in weak if w and flagged(report, *w, ("missed", "unconfirmed")))
        gaps_proven = sum(1 for w in weak if w and flagged(report, *w, ("missed",), uncovered=False))
        false_alarms = sum(1 for s in strong if s and flagged(report, *s, ("missed",), uncovered=False))
        noise = sum(1 for s in strong if s and flagged(report, *s, ("unconfirmed",)))
        rules = sorted({f.rule for f in report.findings if f.severity == "warning"})
        tests = [r.suggested_test for r in report.results if r.suggested_test]
        return {
            "case": case.name,
            "description": expected["description"],
            "mode": mode,
            "weak_spots": len(weak),
            "gaps_flagged": gaps_any,
            "gaps_proven": gaps_proven,
            "strong_spots": len(strong),
            "false_alarms": false_alarms,
            "unconfirmed_on_strong": noise,
            "weakening_expected": sorted(expected["weakening"]),
            "weakening_found": rules,
            "planted": report.stats.planted,
            "caught": report.stats.caught,
            "missed": report.stats.missed,
            "unconfirmed": report.stats.unconfirmed,
            "valid_suggested_tests": sum(1 for t in tests if t.fails_on_bug and t.passes_on_real_code),
            "seconds": round(elapsed, 1),
            "ai_cost_usd": report.stats.ai_cost_usd,
            "ai_calls": report.stats.ai_calls,
            "ai_tokens": report.stats.ai_tokens,
            "outcomes": sorted((r.mutant.file, r.mutant.start_line, r.mutant.pattern, r.outcome)
                               for r in report.results if r.outcome != "invalid"),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def render(rows: list[dict], consistency: dict[str, bool]) -> str:
    out = [
        "# bugdrill evals",
        "",
        f"bugdrill {__version__}. Generated by `scripts/bench.py`. Failures are listed, not hidden.",
        "",
        "Each case is a small project with a pull request whose weak spots are known in advance "
        "(`conformance/pytest/<case>/expected.toml`). A weak spot counts as **flagged** if bugdrill reports a "
        "missed or unconfirmed bug on it, or says no test runs it; **proven** means a verified test exists that "
        "fails on the planted bug and passes on the real code. A **false alarm** is a proven miss on code the "
        "tests really do check.",
        "",
    ]
    for mode in dict.fromkeys(r["mode"] for r in rows):
        label = {"rules": "Rule-based bugs only (no AI)", "replay": "With AI (saved responses)",
                 "live": "With AI (live)"}[mode]
        part = [r for r in rows if r["mode"] == mode]
        out += [f"## {label}", "",
                "| Case | Weak spots flagged | Proven with a verified test | False alarms | Weakened-test rules | Bugs planted / caught | Time | AI calls / tokens |",
                "|---|---|---|---|---|---|---|---|"]
        for r in part:
            exp, got = set(r["weakening_expected"]), set(r["weakening_found"])
            rules = "–" if not exp and not got else f"{len(exp & got)}/{len(exp)} found" + (
                f", {len(got - exp)} extra" if got - exp else "")
            weak = "–" if not r["weak_spots"] else f"{r['gaps_flagged']}/{r['weak_spots']}"
            proven = "–" if not r["weak_spots"] else f"{r['gaps_proven']}/{r['weak_spots']}"
            fa = f"{r['false_alarms']}/{r['strong_spots']}" if r["strong_spots"] else "–"
            out.append(f"| `{r['case']}` | {weak} | {proven} | {fa} | {rules} | {r['planted']} / {r['caught']} | "
                       f"{r['seconds']}s | {r.get('ai_calls', 0)} / {r.get('ai_tokens', 0):,} |")
        totals = {k: sum(r[k] for r in part) for k in ("weak_spots", "gaps_flagged", "gaps_proven", "false_alarms", "strong_spots")}
        out += ["", f"**Total:** {totals['gaps_flagged']}/{totals['weak_spots']} weak spots flagged, "
                f"{totals['gaps_proven']}/{totals['weak_spots']} proven, "
                f"{totals['false_alarms']} false alarms on {totals['strong_spots']} well-tested spots.", ""]
        misses = [(r["case"], w) for r in part for w in range(r["weak_spots"] - r["gaps_flagged"])]
        if misses:
            out += [f"Not flagged: {', '.join(sorted({c for c, _ in misses}))}. See `docs/evals.json` for per-bug outcomes.", ""]
    if consistency:
        same = sum(consistency.values())
        out += ["## Consistency", "",
                f"Same outcomes on every repeated run for {same}/{len(consistency)} case-mode pairs.", ""]
    out += ["## Not measured yet (on the roadmap)", "",
            "- Real historical bugs (BugsInPy) instead of seeded projects.",
            "- Comparisons with classic mutation tools (mutmut), a top model with the same tools in a simple loop, "
            "and an AI reviewer asked whether the tests are good enough.", ""]
    return "\n".join(out)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true", help="call the AI provider and record responses")
    p.add_argument("--rules-only", action="store_true")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--budget", type=int, default=15)
    args = p.parse_args()
    load_dotenv(ROOT / ".env")
    modes = ["rules"]
    if not args.rules_only:
        if args.live:
            modes.append("live")
        elif CASSETTE.exists():
            modes.append("replay")
    cases = sorted(c for c in CASES.iterdir() if (c / "expected.toml").exists())
    rows, consistency = [], {}
    for mode in modes:
        for case in cases:
            runs = [run_case(case, mode, args.budget) for _ in range(args.repeat)]
            rows.append(runs[0])
            if args.repeat > 1:
                consistency[f"{case.name}/{mode}"] = all(r["outcomes"] == runs[0]["outcomes"] for r in runs)
            print(f"{mode:7} {case.name:10} flagged {runs[0]['gaps_flagged']}/{runs[0]['weak_spots']} "
                  f"proven {runs[0]['gaps_proven']} false-alarms {runs[0]['false_alarms']} "
                  f"rules {runs[0]['weakening_found']} {runs[0]['seconds']}s", file=sys.stderr)
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "evals.json").write_text(json.dumps({"version": __version__, "rows": rows,
                                                          "consistency": consistency}, indent=1))
    (ROOT / "docs" / "EVALS.md").write_text(render(rows, consistency))
    print((ROOT / "docs" / "EVALS.md").read_text())


if __name__ == "__main__":
    main()
