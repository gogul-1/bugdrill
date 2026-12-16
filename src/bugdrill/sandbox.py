"""Keep secrets away from the code bugdrill runs: the project's tests, planted bugs and
AI-written proof tests. Any of these may come from an untrusted pull request."""

from __future__ import annotations

import os
import re
import sys

from .config import KEY_ENV
from .secrets import mask

# Never passed to the code under test, even if the repository's config asks for them.
ALWAYS_WITHHELD = {name for name, _ in KEY_ENV} | {
    "BUGDRILL_API_KEY", "GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_PAT",
}
_SECRET_WORDS = {
    "KEY", "KEYS", "APIKEY", "TOKEN", "TOKENS", "SECRET", "SECRETS", "PASSWORD", "PASSWORDS",
    "PASSWD", "CREDENTIAL", "CREDENTIALS", "PAT",
}


def _always_withheld(name: str) -> bool:
    # ACTIONS_* carries the runner's own tokens (artifact, cache, OIDC).
    return name in ALWAYS_WITHHELD or name.startswith("ACTIONS_")


def looks_secret(name: str, value: str) -> bool:
    """A variable whose name has a word like KEY, TOKEN or PASSWORD, or whose value looks like a
    known key format. Names are split on non-alphanumerics, so TOKENIZERS_PARALLELISM is kept."""
    words = set(re.split(r"[^A-Z0-9]+", name.upper()))
    return bool(words & _SECRET_WORDS) or mask(value)[1] > 0


def child_env(pass_env: list[str] | tuple[str, ...] = (), withhold: list[str] | tuple[str, ...] = ()
              ) -> tuple[dict[str, str], list[str]]:
    """The environment for processes that run project code, and the names left out.

    `pass_env` lets a team hand a secret-looking variable to its own tests (a test database
    password, say). It can't unlock the AI keys or GitHub tokens bugdrill itself uses."""
    allowed = {n.upper() for n in pass_env}
    hard = {n.upper() for n in withhold if n}
    env: dict[str, str] = {}
    dropped: list[str] = []
    for name, value in os.environ.items():
        upper = name.upper()
        if _always_withheld(upper) or upper in hard or (looks_secret(name, value) and upper not in allowed):
            dropped.append(name)
        else:
            env[name] = value
    return env, sorted(dropped)


def protect_own_memory() -> bool:
    """On Linux, stop processes of the same user (the tests we start) from reading this
    process's environment and memory through /proc. Returns True if it took effect."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        pr_set_dumpable = 4
        return libc.prctl(pr_set_dumpable, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False
