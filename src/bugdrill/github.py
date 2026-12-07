"""Post or update the bugdrill comment on a pull request. Never fails the build."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

from .report import MARKER


def _pr_number() -> int | None:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path or not Path(event_path).exists():
        return None
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    pr = event.get("pull_request") or {}
    return pr.get("number") or event.get("number")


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
        log("Not a pull request run (or no GITHUB_TOKEN): report written to the job summary only.")
        return False
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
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
