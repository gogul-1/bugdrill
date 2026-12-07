"""Rank planted bugs so the budget goes to the riskiest changed lines first."""

from __future__ import annotations

import re
from collections import defaultdict

from .models import Mutant

_AREAS: list[tuple[float, re.Pattern[str]]] = [
    (5.0, re.compile(r"auth|admin|permission|role|owner|token|password|secret|login|access|allow|deny|forbid|is_staff|superuser", re.IGNORECASE)),
    (4.0, re.compile(r"price|total|amount|discount|balance|pay|refund|tax|fee|cost|invoice|credit|debit|currency|money|charge", re.IGNORECASE)),
    (3.0, re.compile(r"raise|except|error|throw|catch|reject|invalid", re.IGNORECASE)),
    (3.0, re.compile(r"delete|remove|save|insert|update|write|commit|send|publish|transfer", re.IGNORECASE)),
    (2.5, re.compile(r"limit|max|min|len\(|range\(|count|size|quota|threshold|<=|>=|<|>", re.IGNORECASE)),
]
_PATTERN_WEIGHT = {
    "remove-guard": 3.0,
    "swallowed-exception": 2.5,
    "missing-side-effect": 2.5,
    "off-by-one": 2.0,
    "inverted-condition": 2.0,
    "wrong-arithmetic": 2.0,
    "wrong-logic": 2.0,
    "wrong-comparison": 1.8,
    "wrong-field": 2.0,
    "wrong-return": 1.5,
    "flipped-flag": 1.0,
    "wrong-constant": 0.8,
}


def score(mutant: Mutant, original_text: str) -> float:
    area = max((w for w, rx in _AREAS if rx.search(original_text)), default=1.0)
    weight = _PATTERN_WEIGHT.get(mutant.pattern, 1.5)
    bonus = 0.5 if mutant.source == "ai" else 0.0  # AI ideas are tailored to the change's intent
    return round(area * weight + bonus, 2)


def select(mutants: list[Mutant], budget: int, per_line: int = 2) -> list[Mutant]:
    """Highest risk first, but spread across lines: at most `per_line` bugs per changed line
    in the first pass, so one busy line can't eat the whole budget."""
    ranked = sorted(mutants, key=lambda m: (-m.risk, m.file, m.start_line))
    chosen: list[Mutant] = []
    used: dict[tuple[str, int], int] = defaultdict(int)
    leftovers: list[Mutant] = []
    for m in ranked:
        key = (m.file, m.start_line)
        if used[key] < per_line:
            chosen.append(m)
            used[key] += 1
        else:
            leftovers.append(m)
        if len(chosen) >= budget:
            return chosen
    for m in leftovers:
        if len(chosen) >= budget:
            break
        chosen.append(m)
    return chosen
