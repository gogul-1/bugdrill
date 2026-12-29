"""Release checks: every place that states a version must agree, or pip can't install bugdrill."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import bugdrill
import bugdrill_pytest

ROOT = Path(__file__).resolve().parent.parent


def _project(path: str) -> dict:
    return tomllib.loads((ROOT / path).read_text())["project"]


def test_core_and_adapter_versions_match():
    core, adapter = _project("pyproject.toml"), _project("adapters/pytest/pyproject.toml")
    pins = [d for d in core["dependencies"] if d.startswith("bugdrill-pytest")]

    assert adapter["version"] == core["version"]
    assert pins == [f"bugdrill-pytest=={core['version']}"]
    assert bugdrill.__version__ == core["version"]
    assert bugdrill_pytest.__version__ == core["version"]


def test_docs_point_at_this_version():
    version = _project("pyproject.toml")["version"]
    for name in ("README.md", "docs/SETUP.md"):
        refs = re.findall(r"gogul-1/bugdrill@v([\d.]+\d)", (ROOT / name).read_text())
        assert refs, f"{name} no longer shows a pinned version"
        assert set(refs) == {version}, f"{name} points at {sorted(set(refs))}, not {version}"
    assert f"## v{version} " in (ROOT / "CHANGELOG.md").read_text()
