"""Read what a pull request changed, using plain git."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


class GitError(RuntimeError):
    pass


def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def repo_root(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--show-toplevel").strip())


def default_base(repo: Path) -> str:
    """Pick the comparison point: the PR base in GitHub Actions, else origin/main or main."""
    gh_base = os.environ.get("GITHUB_BASE_REF")
    candidates = []
    if gh_base:
        candidates += [f"origin/{gh_base}", gh_base]
    candidates += ["origin/main", "origin/master", "main", "master"]
    for ref in candidates:
        if git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).strip():
            return ref
    raise GitError("could not find a base branch; pass --base <ref>")


@dataclass
class Changes:
    base_ref: str
    merge_base: str
    head: str
    added: dict[str, list[int]] = field(default_factory=dict)  # path -> added/changed lines
    deleted_files: list[str] = field(default_factory=list)

    @property
    def files(self) -> list[str]:
        return sorted(set(self.added) | set(self.deleted_files))


def collect(repo: Path, base_ref: str) -> Changes:
    merge_base = git(repo, "merge-base", base_ref, "HEAD").strip()
    head = git(repo, "rev-parse", "HEAD").strip()
    # Compare the merge base with the working tree, so local uncommitted edits count too.
    diff = git(repo, "diff", "--unified=0", "--no-color", "--no-ext-diff", merge_base, "--")
    changes = Changes(base_ref=base_ref, merge_base=merge_base, head=head)
    current: str | None = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            target = line[4:]
            current = None if target == "/dev/null" else target[2:] if target.startswith("b/") else target
        elif line.startswith("--- ") and current is None:
            continue
        elif line.startswith("@@") and current is not None:
            m = _HUNK.match(line)
            if not m:
                continue
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            if count:
                changes.added.setdefault(current, []).extend(range(start, start + count))
        elif line.startswith("deleted file mode"):
            pass
    # Deleted files show up with +++ /dev/null; record them separately.
    for entry in git(repo, "diff", "--name-status", "--no-renames", merge_base, "--").splitlines():
        status, _, path = entry.partition("\t")
        if status.startswith("D"):
            changes.deleted_files.append(path)
    for path in list(changes.added):
        if not (repo / path).exists():
            changes.added.pop(path)
    return changes


def show(repo: Path, rev: str, path: str) -> str | None:
    proc = subprocess.run(
        ["git", "show", f"{rev}:{path}"], cwd=repo, capture_output=True, text=True,
        stdin=subprocess.DEVNULL,
    )
    return proc.stdout if proc.returncode == 0 else None
