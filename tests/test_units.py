import ast

from bugdrill import risk
from bugdrill.models import Mutant
from bugdrill.secrets import mask
from bugdrill_pytest import mutators, weakening
from bugdrill_pytest.server import _innermost, _statement_spans, is_test_path

SOURCE = '''\
def apply(user, order, percent):
    if not user.is_admin:
        raise PermissionError("no")
    if percent > 30:
        raise ValueError("too much")
    order.total = order.total * (1 - percent / 100)
    order.save()
    return order.total
'''


def _apply(text: str, m: mutators.Mutant) -> str:
    lines = text.splitlines(keepends=True)
    lines[m.start_line - 1 : m.end_line] = [m.replacement]
    return "".join(lines)


def test_every_rule_mutant_is_valid_python_and_changes_the_code():
    found = mutators.generate("shop.py", SOURCE, list(range(1, 9)))
    patterns = {m.pattern for m in found}
    assert {"remove-guard", "off-by-one", "wrong-arithmetic", "missing-side-effect", "wrong-return",
            "inverted-condition"} <= patterns
    for m in found:
        new = _apply(SOURCE, m)
        assert new != SOURCE
        ast.parse(new)


def test_mutants_stay_on_target_lines():
    found = mutators.generate("shop.py", SOURCE, [7])
    assert found and all(m.start_line <= 7 <= m.end_line for m in found)
    assert {m.pattern for m in found} == {"missing-side-effect"}


def test_remove_guard_keeps_indentation():
    m = next(m for m in mutators.generate("s.py", SOURCE, [2]) if m.pattern == "remove-guard")
    assert (m.start_line, m.end_line, m.replacement) == (2, 3, "    pass\n")


def test_statement_spans_ignore_definitions_and_docstrings(tmp_path):
    f = tmp_path / "m.py"
    f.write_text('def f(x):\n    """doc"""\n    if x:\n        return 1\n    return 2\n')
    spans = _statement_spans(f)
    assert _innermost(spans, 1) is None  # def line
    assert _innermost(spans, 2) is None  # docstring
    assert _innermost(spans, 3) == (3, 3)
    assert _innermost(spans, 4) == (4, 4)


def test_weakening_rules():
    old = '''
import pytest
def test_a():
    assert f() == 3
    assert g() == 4
def test_b():
    assert h() == 1
def test_c():
    assert 1
def test_gone():
    assert 1
'''
    new = '''
import pytest
def test_a():
    assert f() == 3
@pytest.mark.skip(reason="flaky")
def test_b():
    assert h()
@pytest.mark.skip(reason="see #42")
def test_c():
    assert 1
'''
    rules = {(f["rule"], f["severity"]) for f in weakening.compare("t.py", old, new)}
    assert rules == {
        ("test-deleted", "warning"),
        ("assertion-removed", "warning"),
        ("test-skipped", "warning"),
        ("assertion-loosened", "warning"),
        ("skip-with-issue", "info"),
    }


def test_new_test_file_is_not_flagged():
    assert weakening.compare("t.py", None, "def test_x():\n    assert 1 == 1\n") == []


def test_is_test_path():
    assert is_test_path("tests/test_a.py") and is_test_path("pkg/a_test.py") and is_test_path("conftest.py")
    assert not is_test_path("shop/orders.py")


def test_secrets_are_masked():
    text = 'API_KEY = "abcd1234efgh5678"\ntoken = "ghp_' + "a" * 30 + '"\nname = "harmless value"\n'
    masked, n = mask(text)
    assert n == 2 and "abcd1234" not in masked and "ghp_" not in masked and "harmless value" in masked


def test_risk_prefers_permission_checks_and_spreads_budget():
    guard = Mutant(file="a.py", start_line=1, end_line=2, replacement="", pattern="remove-guard", description="")
    const = Mutant(file="a.py", start_line=5, end_line=5, replacement="", pattern="wrong-constant", description="")
    assert risk.score(guard, "if not user.is_admin:") > risk.score(const, "x = 3")
    same_line = [
        Mutant(file="a.py", start_line=1, end_line=1, replacement=str(i), pattern="p", description="", risk=10 - i)
        for i in range(4)
    ]
    other = Mutant(file="a.py", start_line=9, end_line=9, replacement="o", pattern="p", description="", risk=1)
    chosen = risk.select(same_line + [other], budget=3)
    assert other in chosen
