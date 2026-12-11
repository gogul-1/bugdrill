"""Trust checks: no proofs from unrealistic inputs, no verdicts from flaky tests, and findings
a developer marked "not useful" stay silent."""

import asyncio
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from test_engine import PERMISSION_TEST, FakeBrain

from bugdrill import config, engine
from bugdrill.demo import INTENT, build_sample


@pytest.fixture()
def sample():
    tmp = Path(tempfile.mkdtemp())
    try:
        yield build_sample(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run(repo, brain=None, **cfg_kw):
    cfg = config.Config(base="main", budget=60, workers=3, **cfg_kw)
    return asyncio.run(engine.run(repo, cfg, brain=brain, intent=INTENT))


def _commit(repo: Path, msg: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg], cwd=repo, check=True)


def _guard(report):
    return next(r for r in report.results if r.mutant.pattern == "remove-guard" and r.mutant.source == "ai")


@pytest.mark.parametrize("code", [
    'assert f(0, float("inf")) == 0', "x = math.inf", "y = np.nan", "z = Decimal('NaN')", "big = 1e400",
])
def test_non_finite_inputs_are_not_a_proof(code):
    assert engine.unrealistic_proof(code, "def f(a, b):\n    return a * b\n")


def test_non_finite_inputs_count_when_the_code_handles_them():
    assert engine.unrealistic_proof("f(float('nan'))", "if math.isnan(x):\n    return 0\n") is None
    assert engine.unrealistic_proof("assert f(1_000, 6.0) == 5", "def f(): ...") is None
    assert engine.unrealistic_proof("assert info == 1e30", "") is None  # big, but finite and ordinary


def test_fingerprint_ignores_line_numbers_and_indentation():
    a = engine.fingerprint("a.py", "    if x <= 0:\n", "    if x < 0:\n")
    assert a == engine.fingerprint("a.py", "        if x <= 0:\n", "        if x < 0:\n")
    assert a != engine.fingerprint("b.py", "    if x <= 0:\n", "    if x < 0:\n")


def test_ignore_marker_on_the_line_or_alone_above_it():
    lines = ["a = 1  # bugdrill: ignore", "# bugdrill: ignore", "b = 2", "c = 3", "d = 'bugdrill: ignore'"]
    assert engine._marked_ignore(lines, 1) and engine._marked_ignore(lines, 3)
    assert not engine._marked_ignore(lines, 4)
    assert engine._marked_ignore(lines, 5)  # same line: any mention counts


def test_proof_built_on_infinity_stays_unconfirmed(sample):
    inf_test = PERMISSION_TEST + '\n\ndef test_edge():\n    assert float("inf") > 0\n'
    res = _guard(_run(sample, brain=FakeBrain(inf_test)))
    assert res.outcome == "unconfirmed" and "infinity" in res.note and res.suggested_test is None


def test_empty_answer_means_no_realistic_difference(sample):
    res = _guard(_run(sample, brain=FakeBrain("")))
    assert res.outcome == "unconfirmed" and "may not alter behaviour" in res.note


def test_silenced_by_fingerprint_in_config(sample):
    first = _guard(_run(sample, brain=FakeBrain(PERMISSION_TEST)))
    assert first.outcome == "missed" and first.mutant.fingerprint
    again = _run(sample, brain=FakeBrain(PERMISSION_TEST), ignore=[first.mutant.fingerprint])
    assert all(r.mutant.fingerprint != first.mutant.fingerprint for r in again.results)
    assert again.stats.ignored >= 1


def test_silenced_by_comment_in_the_code(sample):
    f = sample / "shop" / "orders.py"
    f.write_text(f.read_text().replace("    if not user.is_admin:", "    if not user.is_admin:  # bugdrill: ignore"))
    _commit(sample, "accept the risk")
    report = _run(sample, brain=FakeBrain(PERMISSION_TEST))
    line = next(i for i, l in enumerate(f.read_text().splitlines(), 1) if "bugdrill: ignore" in l)
    assert not any(r.mutant.start_line <= line <= r.mutant.end_line for r in report.results)
    assert not any(u.start_line <= line <= u.end_line for u in report.uncovered)


def test_flaky_tests_are_left_out(sample, tmp_path):
    marker = tmp_path / "ran-once"
    (sample / "tests" / "test_flips.py").write_text(f'''
import os
from shop.orders import Order, User, apply_discount


def test_flips():
    if os.path.exists({str(marker)!r}):
        raise AssertionError("fails on every run after the first")
    open({str(marker)!r}, "w").close()
    apply_discount(Order(id=1, items=[("pen", 2.5, 4)]), User("a", is_admin=True), 10)
''')
    _commit(sample, "add a flaky test")
    report = _run(sample)
    assert report.status == "ok"
    assert any("test_flips" in t for t in report.stats.flaky_tests)
    assert not any("test_flips" in t for r in report.results for t in r.caught_by + r.tests_reached)
    assert any("flaky" in w for w in report.warnings)
