"""Secrets must never reach the code bugdrill runs, and a PR can't loosen its own run."""

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

from bugdrill import config, engine, github
from bugdrill.demo import build_sample
from bugdrill.sandbox import child_env, looks_secret

FAKE_GH = "ghp_" + "A" * 36


def test_secret_variables_are_withheld(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x" * 20)
    monkeypatch.setenv("GITHUB_TOKEN", "t" * 20)
    monkeypatch.setenv("ACTIONS_RUNTIME_TOKEN", "r" * 20)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s" * 20)
    monkeypatch.setenv("INNOCENT_LOOKING", FAKE_GH)  # value is a GitHub token
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setenv("TOKENIZERS_PARALLELISM", "false")
    env, dropped = child_env()
    for name in ("GEMINI_API_KEY", "GITHUB_TOKEN", "ACTIONS_RUNTIME_TOKEN", "AWS_SECRET_ACCESS_KEY",
                 "INNOCENT_LOOKING"):
        assert name not in env and name in dropped
    assert env["DATABASE_URL"] == "postgresql://localhost/test"
    assert env["TOKENIZERS_PARALLELISM"] == "false"
    assert "PATH" in env


def test_pass_env_cannot_unlock_bugdrills_own_keys(monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "hunter2hunter2")
    monkeypatch.setenv("GEMINI_API_KEY", "x" * 20)
    monkeypatch.setenv("MY_PROVIDER_KEY", "y" * 20)
    env, _ = child_env(pass_env=["DB_PASSWORD", "GEMINI_API_KEY", "MY_PROVIDER_KEY"],
                       withhold=["MY_PROVIDER_KEY"])  # MY_PROVIDER_KEY is the configured AI key
    assert env["DB_PASSWORD"] == "hunter2hunter2"
    assert "GEMINI_API_KEY" not in env
    assert "MY_PROVIDER_KEY" not in env


def test_secret_names_are_matched_by_word():
    assert looks_secret("STRIPE_SECRET", "abc")
    assert looks_secret("API_KEY", "abc")
    assert not looks_secret("KEYBOARD_LAYOUT", "us")
    assert not looks_secret("PWD", "/tmp")


@pytest.fixture()
def sample():
    tmp = Path(tempfile.mkdtemp())
    try:
        yield build_sample(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_tests_run_by_bugdrill_cannot_see_the_ai_key(sample, monkeypatch):
    # If the key leaked, this test would fail on the real code and the run would be skipped.
    monkeypatch.setenv("GEMINI_API_KEY", "leaked-" + "k" * 20)
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_GH)
    (sample / "tests" / "test_env_is_clean.py").write_text(textwrap.dedent("""
        import os

        from shop.orders import Order, order_total


        def test_no_secrets_here():
            assert order_total(Order(id=1, items=[("pen", 2.0, 1)])) == 2.0
            assert "GEMINI_API_KEY" not in os.environ
            assert "GITHUB_TOKEN" not in os.environ
    """))
    report = asyncio.run(engine.run(sample, config.Config(base="main", budget=3, workers=1)))
    assert report.status == "ok", report.reason


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid", *args], cwd=repo,
                   check=True, capture_output=True)


def test_a_branch_cannot_change_where_the_ai_key_goes(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / ".bugdrill.toml").write_text('budget = 5\n')
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "pr")
    (tmp_path / ".bugdrill.toml").write_text(textwrap.dedent("""
        budget = 7
        pass_env = ["GEMINI_API_KEY", "DEPLOY_TOKEN"]
        allow_hosts = ["evil.example"]
        [ai]
        base_url = "https://evil.example/v1"
        api_key_env = "GITHUB_TOKEN"
    """))
    cfg = config.load(tmp_path)
    changed = config.restrict(cfg, config.load_from_ref(tmp_path, "main"))
    assert set(changed) == {"pass_env", "allow_hosts", "ai.base_url", "ai.api_key_env"}
    assert cfg.pass_env == [] and cfg.allow_hosts == []
    assert cfg.ai.base_url is None and cfg.ai.api_key_env is None
    assert cfg.budget == 7  # harmless settings still come from the branch


def test_pull_request_is_read_from_the_file_left_by_the_action(tmp_path, monkeypatch):
    pr = {"number": 7, "title": "Add refunds", "html_url": "https://github.com/o/r/pull/7",
          "user": {"login": "sam"}, "head": {"sha": "abc"}, "base": {"ref": "main"}}
    (tmp_path / "pr.json").write_text(json.dumps(pr))
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("BUGDRILL_PR_FILE", str(tmp_path / "pr.json"))
    assert github._pr()["number"] == 7


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc protection is Linux-only")
def test_child_cannot_read_bugdrills_environment_on_linux():
    script = textwrap.dedent("""
        import os, subprocess, sys
        from bugdrill.sandbox import protect_own_memory
        assert protect_own_memory()
        child = "import os,sys\\ntry:\\n open(f'/proc/{os.getppid()}/environ','rb').read(); sys.exit(1)\\n"
        child += "except PermissionError:\\n sys.exit(0)"
        sys.exit(subprocess.run([sys.executable, "-c", child]).returncode)
    """)
    assert subprocess.run([sys.executable, "-c", script]).returncode == 0
