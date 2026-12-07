"""Command line: `bugdrill run`, `bugdrill demo`, `bugdrill version`."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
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
    repo = Path(args.repo).resolve()
    load_dotenv(repo / ".env")
    cfg = config.load(repo)
    if args.base:
        cfg.base = args.base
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
    intent = args.intent or os.environ.get("BUGDRILL_PR_INTENT", "")
    result = asyncio.run(engine.run(repo, cfg, brain=brain, intent=intent, log=_log, verbose=args.verbose))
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
    run.set_defaults(func=cmd_run)

    demo = sub.add_parser("demo", help="see bugdrill work on a bundled sample project (no setup, no API key)")
    demo.add_argument("--keep", action="store_true", help="keep the sample project folder afterwards")
    demo.add_argument("--live", action="store_true", help="call your AI provider instead of the saved responses")
    demo.add_argument("-v", "--verbose", action="store_true")
    demo.set_defaults(func=cmd_demo)

    com = sub.add_parser("comment", help="post or update the report as a PR comment (GitHub Actions)")
    com.add_argument("--file", required=True, help="markdown report to post")
    com.set_defaults(func=cmd_comment)

    ver = sub.add_parser("version", help="print the version")
    ver.set_defaults(func=lambda _a: print(__version__) or 0)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
