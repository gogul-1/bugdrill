"""`bugdrill demo` is the first thing people run, so it must work from any install or say it didn't."""

import os

from bugdrill import demo, engine
from bugdrill.models import Report


def test_demo_ignores_a_python_on_path_without_pytest(tmp_path, monkeypatch, capsys):
    for name in ("python", "python3"):
        fake = tmp_path / name
        fake.write_text("#!/bin/sh\necho 'No module named pytest' >&2\nexit 1\n")
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert demo.run_demo() == 0
    assert "15 planted" in capsys.readouterr().out


def test_demo_that_checks_nothing_is_a_failure(monkeypatch):
    async def skipped(*_args, **_kwargs):
        return Report(version="test", status="skipped", reason="no pytest")

    monkeypatch.setattr(engine, "run", skipped)
    assert demo.run_demo() == 1
