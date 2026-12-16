"""Command line: `bugdrill run`, `bugdrill demo`, `bugdrill version`."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__, config, engine, report


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def load_dotenv(path: Path) -> None:
    """Read KEY=value lines from a local .env file. Never overrides variables already set."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _make_brain(cfg: config.Config, offline: bool):
    if offline or cfg.ai.provider == "none":
        return None
    from .ai import make_brain  # imported lazily so the core works without AI packages

    return make_brain(cfg.ai, log=_log, dry_run=cfg.dry_run)


def cmd_run(args: argparse.Namespace) -> int:
    from .sandbox import protect_own_memory

    protect_own_memory()  # the tests we start can't read our environment (AI key) via /proc
    if not args.ci_safe:
        return _run(args)
    # GitHub Action mode: never fail the job, always leave a report and step outputs behind.
    try:
        code = _run(args)
    except Exception as exc:  # noqa: BLE001
        _log(f"::warning::bugdrill could not complete ({type(exc).__name__}: {exc}). This never blocks your PR.")
        if args.output:
            Path(args.output).write_text("<!-- bugdrill-report -->\n## 🧪 bugdrill\n"
                                         "Skipped: bugdrill hit an internal error. See the job log.\n", encoding="utf-8")
        if args.json_output:
            Path(args.json_output).write_text('{"stats": {"caught": 0, "missed": 0}}', encoding="utf-8")
        code = 0
    out = os.environ.get("GITHUB_OUTPUT")
    if out and args.json_output and Path(args.json_output).exists():
        try:
            stats = json.loads(Path(args.json_output).read_text(encoding="utf-8")).get("stats", {})
        except ValueError:
            stats = {}
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"caught={stats.get('caught', 0)}\nmissed={stats.get('missed', 0)}\n")
    return code


def _run(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    load_dotenv(repo / ".env")
    cfg = config.load(repo)
    if args.base:
        cfg.base = args.base
    locked: list[str] = []
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # In CI the branch under test may come from anyone. Settings that decide where the AI key
        # goes and what the tests can see are read from the base branch instead.
        from . import gitdiff

        try:
            trusted = config.load_from_ref(repo, cfg.base or gitdiff.default_base(repo))
        except gitdiff.GitError:
            trusted = config.defaults()
        locked = config.restrict(cfg, trusted)
        for key in locked:
            _log(f"::warning::Ignored `{key}` from this branch's bugdrill settings: in CI it is read from the base branch.")
    if args.budget is not None:
        cfg.budget = args.budget
    if args.workers is not None:
        cfg.workers = args.workers
    if args.provider:
        cfg.ai.provider = args.provider
    if args.model:
        cfg.ai.model = args.model
        cfg.ai.fallback_models = []
    if args.replay:
        cfg.ai.replay = args.replay
    if args.record:
        cfg.ai.record = args.record
    if args.allow_network:
        cfg.block_network = False
    if args.dry_run:
        cfg.dry_run = True
    brain = _make_brain(cfg, args.no_ai)
    if brain is None and not args.no_ai and cfg.ai.provider != "none":
        _log("AI is off (no API key found). Running with rule-based bugs only; survivors stay unconfirmed.")
    from .github import run_meta

    meta, pr_intent = run_meta(repo)
    intent = args.intent or os.environ.get("BUGDRILL_PR_INTENT", "").strip() or pr_intent
    result = asyncio.run(engine.run(repo, cfg, brain=brain, intent=intent, log=_log, verbose=args.verbose))
    result.meta = meta
    result.warnings += [f"Ignored `{k}` from this branch's settings: in CI it comes from the base branch."
                        for k in locked]
    rendered = {
        "text": report.to_text,
        "markdown": report.to_markdown,
        "json": lambda r: json.dumps(r.model_dump(), indent=2),
    }[args.format](result)
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
        if args.format != "text":
            print(report.to_text(result))
    else:
        print(rendered)
    if args.json_output:
        Path(args.json_output).write_text(json.dumps(result.model_dump(), indent=2), encoding="utf-8")
    return 0  # advisory: bugdrill never fails the build in v0.1


def cmd_comment(args: argparse.Namespace) -> int:
    from .github import post_comment

    post_comment(Path(args.file).read_text(encoding="utf-8"), log=_log)
    return 0  # never fail the build because of our own reporting


def cmd_dashboard(args: argparse.Namespace) -> int:
    from . import dashboard

    repo = Path(args.repo).resolve()
    if args.add:
        if not args.history:
            _log("--add needs --history: the folder that keeps the reports.")
            return 2
        saved = dashboard.add_to_history(Path(args.add), Path(args.history))
        if not saved:
            _log(f"Not saved: {args.add} has no changes to report, or isn't a bugdrill report.")
            return 3  # nothing new: callers can skip rebuilding and committing
        _log(f"Saved {saved}")
    if args.history:
        reports = dashboard.load_dir(Path(args.history))
        source = args.history
    else:
        subprocess.run(["git", "fetch", "--quiet", "origin", dashboard.HISTORY_BRANCH], cwd=repo,
                       capture_output=True)
        reports = dashboard.load_branch(repo, args.branch)
        source = f"the {args.branch} branch"
    out = dashboard.build(reports, Path(args.output))
    _log(f"Dashboard with {len(reports)} report(s) from {source}: {out}")
    if args.open:
        import webbrowser

        webbrowser.open(out.resolve().as_uri())
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import run_demo

    load_dotenv(Path.cwd() / ".env")
    return run_demo(keep=args.keep, verbose=args.verbose, live=args.live)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bugdrill",
        description="Plant realistic bugs in the code a PR changed and prove whether your tests notice.",
    )
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="check the current branch against its base")
    run.add_argument("--repo", default=".", help="repository path (default: current folder)")
    run.add_argument("--base", help="git ref to compare with (default: PR base, origin/main or main)")
    run.add_argument("--budget", type=int, help="how many bugs to plant (default 10)")
    run.add_argument("--workers", type=int, help="parallel workers (default 4)")
    run.add_argument("--format", choices=["text", "markdown", "json"], default="text")
    run.add_argument("--output", help="write the report to this file")
    run.add_argument("--json-output", help="also write the JSON report here")
    run.add_argument("--no-ai", action="store_true", help="rule-based bugs only; never call a model")
    run.add_argument("--provider", help="anthropic, gemini, openai, openrouter, groq, deepseek, mistral, xai, "
                     "together, fireworks, ollama, openai-compatible, or none (default: the first API key found)")
    run.add_argument("--model", help="model name for the chosen provider")
    run.add_argument("--intent", help="what the PR is meant to do (PR title/description)")
    run.add_argument("--replay", help="use saved AI responses from this file (no API calls)")
    run.add_argument("--record", help="save AI responses to this file")
    run.add_argument("--dry-run", action="store_true", help="show what would be sent to the AI, send nothing")
    run.add_argument("--allow-network", action="store_true", help="don't block network while tests run")
    run.add_argument("-v", "--verbose", action="store_true")
    run.add_argument("--ci-safe", action="store_true", help=argparse.SUPPRESS)  # used by the GitHub Action
    run.set_defaults(func=cmd_run)

    demo = sub.add_parser("demo", help="see bugdrill work on a bundled sample project (no setup, no API key)")
    demo.add_argument("--keep", action="store_true", help="keep the sample project folder afterwards")
    demo.add_argument("--live", action="store_true", help="call your AI provider instead of the saved responses")
    demo.add_argument("-v", "--verbose", action="store_true")
    demo.set_defaults(func=cmd_demo)

    com = sub.add_parser("comment", help="post or update the report as a PR comment (GitHub Actions)")
    com.add_argument("--file", required=True, help="markdown report to post")
    com.set_defaults(func=cmd_comment)

    dash = sub.add_parser("dashboard", help="build an HTML dashboard from saved reports")
    dash.add_argument("--repo", default=".", help="repository path (default: current folder)")
    dash.add_argument("--branch", default="bugdrill-history",
                      help="read reports from this branch (default: bugdrill-history, as the GitHub Action saves them)")
    dash.add_argument("--history", help="read reports from this folder instead of a branch")
    dash.add_argument("--add", help="first copy this report JSON into --history")
    dash.add_argument("--output", default="bugdrill-dashboard.html", help="where to write the page")
    dash.add_argument("--open", action="store_true", help="open it in your browser")
    dash.set_defaults(func=cmd_dashboard)

    ver = sub.add_parser("version", help="print the version")
    ver.set_defaults(func=lambda _a: print(__version__) or 0)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
