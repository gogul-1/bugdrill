"""Mask secrets before any code leaves the machine for an AI provider."""

from __future__ import annotations

import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL), "<masked private key>"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}"), "<masked anthropic key>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "<masked api key>"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "<masked github token>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "<masked github token>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<masked aws key>"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "<masked google key>"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "<masked slack token>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "<masked jwt>"),
]
_ASSIGNMENT = re.compile(
    r"""(?ix)
    ((?:api[_-]?key|secret|token|passw(?:or)?d|pwd|auth|credential|private[_-]?key|access[_-]?key)
     [A-Za-z0-9_]*\s*[:=]\s*)
    (["'])([^"'\n]{8,})\2
    """
)


def mask(text: str) -> tuple[str, int]:
    """Return (masked text, number of secrets masked)."""
    count = 0
    for rx, label in _PATTERNS:
        text, n = rx.subn(label, text)
        count += n

    def _assign(m: re.Match[str]) -> str:
        nonlocal count
        value = m.group(3)
        if value.startswith("<masked") or value.lower() in ("changeme", "password", "example"):
            return m.group(0)
        count += 1
        return f"{m.group(1)}{m.group(2)}<masked>{m.group(2)}"

    text = _ASSIGNMENT.sub(_assign, text)
    return text, count
