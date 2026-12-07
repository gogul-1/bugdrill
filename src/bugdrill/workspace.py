"""Throwaway copies of the repository. Planted bugs only ever touch these copies."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

_IGNORE = shutil.ignore_patterns(
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".nox", "dist", "build", "*.pyc", ".bugdrill",
)


class Workspace:
    def __init__(self, source: Path, parent: Path) -> None:
        self.source = source
        self.root = Path(tempfile.mkdtemp(prefix="ws-", dir=parent))
        shutil.copytree(source, self.root, ignore=_IGNORE, symlinks=True, dirs_exist_ok=True)
        # Keep virtual environments reachable at the same relative path (symlink, not copy).
        for name in (".venv", "venv", "node_modules"):
            src = source / name
            if src.exists() and not (self.root / name).exists():
                (self.root / name).symlink_to(src, target_is_directory=True)

    def path(self, rel: str) -> Path:
        return self.root / rel

    def read(self, rel: str) -> str:
        return self.path(rel).read_text(encoding="utf-8")

    def write(self, rel: str, text: str) -> None:
        self.path(rel).write_text(text, encoding="utf-8")

    def apply(self, rel: str, start_line: int, end_line: int, replacement: str) -> str:
        """Replace lines start..end (1-based, inclusive). Returns the original file text."""
        original = self.read(rel)
        lines = original.splitlines(keepends=True)
        if start_line < 1 or end_line > len(lines) or start_line > end_line:
            raise ValueError(f"line range {start_line}-{end_line} is outside {rel}")
        if replacement and not replacement.endswith("\n"):
            replacement += "\n"
        lines[start_line - 1 : end_line] = [replacement]
        self.write(rel, "".join(lines))
        return original


class WorkspacePool:
    def __init__(self, source: Path) -> None:
        self.source = source
        self.parent = Path(tempfile.mkdtemp(prefix="bugdrill-"))

    def create(self) -> Workspace:
        return Workspace(self.source, self.parent)

    def cleanup(self) -> None:
        shutil.rmtree(self.parent, ignore_errors=True)
