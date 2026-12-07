"""Fixed rules that spot weakened pytest tests by comparing old and new test files."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

_ISSUE_REF = re.compile(r"(#\d+|https?://|[A-Z][A-Z0-9]+-\d+)")


@dataclass
class TestInfo:
    name: str
    line: int
    asserts: int
    strict_asserts: int
    skip: str | None  # None, or the reason text ("" if none given)
    timeout: float | None
    reruns: bool


def _decorator_name(dec: ast.expr) -> str:
    target = dec.func if isinstance(dec, ast.Call) else dec
    return ast.unparse(target)


def _reason(call: ast.Call) -> str:
    for kw in call.keywords:
        if kw.arg == "reason" and isinstance(kw.value, ast.Constant):
            return str(kw.value.value)
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return ""


def _is_strict_assert(node: ast.Assert) -> bool:
    """An assert that pins a value, not just truthiness."""
    test = node.test
    if isinstance(test, ast.Compare):
        return not (
            len(test.ops) == 1
            and isinstance(test.ops[0], ast.IsNot)
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None
        )
    if isinstance(test, ast.Call):
        name = ast.unparse(test.func)
        return name.endswith(("isinstance", "approx", "array_equal", "allclose"))
    return False


def _collect(text: str | None) -> dict[str, TestInfo]:
    if not text:
        return {}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    tests: dict[str, TestInfo] = {}

    def visit(body: list[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                visit(node.body, prefix + node.name + "::")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                asserts = strict = 0
                skip: str | None = None
                reruns = False
                timeout: float | None = None
                for dec in node.decorator_list:
                    name = _decorator_name(dec)
                    if name.endswith(("mark.skip", "mark.skipif", "mark.xfail")):
                        skip = _reason(dec) if isinstance(dec, ast.Call) else ""
                    elif name.endswith(("mark.flaky", "mark.retry")) or "rerun" in name:
                        reruns = True
                    elif name.endswith("mark.timeout") and isinstance(dec, ast.Call) and dec.args:
                        arg = dec.args[0]
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float)):
                            timeout = float(arg.value)
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Assert):
                        asserts += 1
                        strict += _is_strict_assert(sub)
                    elif isinstance(sub, ast.Call):
                        fname = ast.unparse(sub.func)
                        if fname.endswith(("pytest.raises", "pytest.warns")) or fname.startswith(
                            ("self.assert", "mock_", "assert_")
                        ) or ".assert_" in fname:
                            asserts += 1
                            strict += 1
                        elif fname in ("pytest.skip", "pytest.xfail"):
                            skip = _reason(sub)
                tests[prefix + node.name] = TestInfo(
                    prefix + node.name, node.lineno, asserts, strict, skip, timeout, reruns
                )

    visit(tree.body)
    return tests


def compare(path: str, old: str | None, new: str | None) -> list[dict]:
    before, after = _collect(old), _collect(new)
    findings: list[dict] = []

    def add(line: int, rule: str, severity: str, message: str) -> None:
        findings.append(
            {"path": path, "line": line, "rule": rule, "severity": severity, "message": message}
        )

    for name, info in before.items():
        if name not in after:
            add(info.line, "test-deleted", "warning", f"Test `{name}` was deleted.")
    for name, cur in after.items():
        prev = before.get(name)
        if cur.skip is not None and (prev is None or prev.skip is None):
            if _ISSUE_REF.search(cur.skip or ""):
                add(cur.line, "skip-with-issue", "info",
                    f"Test `{name}` is now skipped, with a linked issue: {cur.skip!r}.")
            else:
                add(cur.line, "test-skipped", "warning",
                    f"Test `{name}` is now skipped without a linked issue"
                    + (f" (reason: {cur.skip!r})." if cur.skip else "."))
        if prev is None:
            continue
        if cur.asserts < prev.asserts:
            add(cur.line, "assertion-removed", "warning",
                f"Test `{name}` went from {prev.asserts} to {cur.asserts} assertions.")
        elif cur.strict_asserts < prev.strict_asserts:
            add(cur.line, "assertion-loosened", "warning",
                f"Test `{name}` now checks less strictly: {prev.strict_asserts} → "
                f"{cur.strict_asserts} assertions that pin an exact value.")
        if cur.reruns and not prev.reruns:
            add(cur.line, "retries-added", "warning",
                f"Test `{name}` now retries on failure, which can hide flaky behaviour.")
        if cur.timeout and prev.timeout and cur.timeout > prev.timeout:
            add(cur.line, "timeout-raised", "info",
                f"Test `{name}` timeout raised from {prev.timeout:g}s to {cur.timeout:g}s.")
    return findings
