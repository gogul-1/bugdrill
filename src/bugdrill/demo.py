"""`bugdrill demo`: run on a bundled sample project, with saved AI responses (no key needed)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import config, engine, report

HERE = Path(__file__).parent / "demo_project"
CASSETTE = HERE / "cassette.json"
INTENT = (
    "Add discounts and refunds. apply_discount: admins only, capped at 30%. "
    "refund: can't exceed what was paid, must be written to the audit log."
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=bugdrill-demo", "-c", "user.email=demo@bugdrill.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=cwd, check=True, capture_output=True,
    )


def build_sample(target: Path) -> Path:
    """A git repo whose `main` is the base project and whose `feature` branch is the PR."""
    repo = target / "shop"
    shutil.copytree(HERE / "base", repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Order service")
    _git(repo, "checkout", "-q", "-b", "feature/discounts")
    shutil.copytree(HERE / "pr", repo, dirs_exist_ok=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Add discounts and refunds (AI-written, with its own tests)")
    return repo


def run_demo(keep: bool = False, verbose: bool = False, live: bool = False) -> int:
    log = lambda m: print(m, file=sys.stderr, flush=True)
    tmp = Path(tempfile.mkdtemp(prefix="bugdrill-demo-"))
    try:
        repo = build_sample(tmp)
        log(f"Sample project: {repo}")
        log("The PR adds `apply_discount` and `refund` to a small order service, written by an AI agent")
        log("together with its own tests. All tests pass. Let's see whether they'd catch real bugs.\n")
        cfg = config.Config(base="main", budget=15, workers=4)
        # The sample's tests need only pytest, which is installed next to bugdrill. The `python` on
        # PATH may be a different one without it.
        cfg.adapters["pytest"] = config.AdapterConfig(options={"python": sys.executable})
        cfg.ai.provider = config.pick_provider()
        brain = None
        if live:
            from .ai import make_brain

            cfg.ai.record = str(CASSETTE)
            brain = make_brain(cfg.ai, log=log)
            if brain is None:
                log("No AI key found; running the live demo without AI.")
        elif CASSETTE.exists():
            from .ai import make_brain

            cfg.ai.replay = str(CASSETTE)
            brain = make_brain(cfg.ai, log=log)
        result = asyncio.run(engine.run(repo, cfg, brain=brain, intent=INTENT, log=log, verbose=verbose))
        print(report.to_text(result))
        md = tmp / "bugdrill-report.md"
        md.write_text(report.to_markdown(result), encoding="utf-8")
        log(f"\nThe PR comment bugdrill would post is in {md}" + ("" if keep else " (deleted on exit; use --keep)"))
        # The sample always has bugs to find, so a run that planted nothing is a failure.
        return 0 if result.status == "ok" and result.results else 1
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)
