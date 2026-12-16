"""GitHub Actions glue: find the pull request a run belongs to, and post or update the bugdrill
comment on it. Nothing here ever fails the build."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from pathlib import Path

import httpx

from .models import RunMeta
from .report import MARKER


def _event() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not Path(path).exists():
        return {}
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _open_pr_for_branch(repo: str, branch: str) -> dict | None:
    """For runs started by a push: the open pull request whose head is this branch, if any."""
    token = os.environ.get("GITHUB_TOKEN")
    if not (token and repo and branch):
        return None
    owner = repo.split("/", 1)[0]
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    try:
        resp = httpx.get(f"{api}/repos/{repo}/pulls", headers=_headers(token), timeout=20,
                         params={"head": f"{owner}:{branch}", "state": "open", "per_page": 1})
        resp.raise_for_status()
        items = resp.json()
        return items[0] if items else None
    except (httpx.HTTPError, ValueError, IndexError):
        return None


def _pr() -> dict:
    """The pull request this run is about: from a pull_request event, or, for a run on a branch
    (a push, or a manual "Run workflow"), the open pull request for that branch."""
    event = _event()
    if event.get("pull_request"):
        return event["pull_request"]
    # The GitHub Action looks the pull request up in an earlier step and leaves it in a file, so
    # the step that runs the tests needs no GitHub token.
    pr_file = os.environ.get("BUGDRILL_PR_FILE")
    if pr_file and Path(pr_file).is_file():
        try:
            pr = json.loads(Path(pr_file).read_text(encoding="utf-8") or "{}")
            if isinstance(pr, dict) and pr.get("number"):
                return pr
        except ValueError:
            pass
    if os.environ.get("GITHUB_REF_TYPE", "branch") == "branch" and os.environ.get("GITHUB_EVENT_NAME") in (
            "push", "workflow_dispatch"):
        branch = os.environ.get("GITHUB_REF_NAME", "")
        return _open_pr_for_branch(os.environ.get("GITHUB_REPOSITORY", ""), branch) or {}
    return {}


def _pr_number() -> int | None:
    pr = _pr()
    return pr.get("number") or _event().get("number")


def _git(repo: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def run_meta(repo: Path) -> tuple[RunMeta, str]:
    """Run metadata for the report, plus the PR's title and body as intent (empty if none)."""
    now = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    meta = RunMeta(created_at=now, dashboard_url=os.environ.get("BUGDRILL_DASHBOARD_URL", "").strip())
    intent = ""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        meta.repo = os.environ.get("GITHUB_REPOSITORY", "")
        meta.sha = os.environ.get("GITHUB_SHA", "")
        meta.branch = os.environ.get("GITHUB_HEAD_REF") or os.environ.get("GITHUB_REF_NAME", "")
        if os.environ.get("GITHUB_RUN_ID"):
            meta.run_url = f"{server}/{meta.repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
        pr = _pr()
        if pr:
            meta.pr_number = pr.get("number")
            meta.pr_title = pr.get("title") or ""
            meta.pr_url = pr.get("html_url") or ""
            meta.author = (pr.get("user") or {}).get("login", "")
            meta.sha = (pr.get("head") or {}).get("sha") or meta.sha
            intent = f"{meta.pr_title}\n\n{pr.get('body') or ''}".strip()
        meta.author = meta.author or os.environ.get("GITHUB_ACTOR", "")
    else:
        meta.branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        meta.sha = _git(repo, "rev-parse", "HEAD")
        meta.author = _git(repo, "log", "-1", "--format=%an")
        url = _git(repo, "remote", "get-url", "origin")
        if "github.com" in url:
            meta.repo = url.split("github.com", 1)[1].lstrip(":/").removesuffix(".git")
    return meta, intent


def write_step_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")


def post_comment(markdown: str, log=print) -> bool:
    """Create or update the single bugdrill comment on the current PR. Returns success."""
    write_step_summary(markdown)
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    number = _pr_number()
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    if not (token and repo and number):
        log("No pull request for this run (or no GITHUB_TOKEN): report written to the job summary only.")
        return False
    headers = _headers(token)
    body = markdown if len(markdown) < 65000 else markdown[:64000] + "\n\n…(truncated)"
    try:
        with httpx.Client(base_url=api, headers=headers, timeout=30) as client:
            existing = None
            page = 1
            while existing is None:
                resp = client.get(f"/repos/{repo}/issues/{number}/comments", params={"per_page": 100, "page": page})
                resp.raise_for_status()
                items = resp.json()
                existing = next((c for c in items if MARKER in (c.get("body") or "")), None)
                if len(items) < 100:
                    break
                page += 1
            if existing:
                resp = client.patch(f"/repos/{repo}/issues/comments/{existing['id']}", json={"body": body})
            else:
                resp = client.post(f"/repos/{repo}/issues/{number}/comments", json={"body": body})
            resp.raise_for_status()
            log(f"bugdrill comment {'updated' if existing else 'posted'} on PR #{number}.")
            return True
    except httpx.HTTPError as exc:
        log(f"Could not post the PR comment ({exc}). For pull requests from forks the token is "
            "read-only; the report is in the job summary instead.")
        return False
