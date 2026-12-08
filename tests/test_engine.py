"""End-to-end tests on the bundled sample project: real git, real pytest, real planted bugs."""

import asyncio
import shutil
import tempfile
from pathlib import Path

import pytest

from bugdrill import config, engine
from bugdrill.demo import INTENT, build_sample
from bugdrill.models import Mutant

PERMISSION_TEST = '''
import pytest
from shop.orders import Order, PermissionDenied, User, apply_discount


def test_non_admin_cannot_give_discount():
    order = Order(id=1, items=[("pen", 2.5, 4)])
    with pytest.raises(PermissionDenied):
        apply_discount(order, User("sam"), 10)
'''

ALWAYS_PASSES = '''
def test_nothing():
    assert True
'''


class FakeBrain:
    """Stands in for a model: suggests one known bug and a fixed test. Lets us test the proof
    logic (fails on bug AND passes on real code) without any API call."""

    def __init__(self, test_code: str) -> None:
        self.test_code = test_code
        self._calls = 0
        self.tokens = 0
        self.stopped = None

    @property
    def calls(self) -> int:
        return self._calls

    @property
    def cost_usd(self) -> float:
        return 0.0

    async def suggest_mutants(self, framework, files, targets, intent, count):
        self._calls += 1
        text = files["shop/orders.py"].splitlines()
        line = next(i for i, l in enumerate(text, 1) if "if not user.is_admin" in l)
        return [
            Mutant(file="shop/orders.py", start_line=line, end_line=line + 1, replacement="    pass\n",
                   pattern="remove-guard", description="Non-admin users can now give discounts.", source="ai"),
            Mutant(file="shop/orders.py", start_line=1, end_line=1, replacement="x = 1\n",
                   pattern="wrong-field", description="outside the changed lines, must be dropped", source="ai"),
        ]

    async def suggest_test(self, framework, mutant, original, file_text, test_examples):
        self._calls += 1
        return self.test_code


@pytest.fixture()
def sample():
    tmp = Path(tempfile.mkdtemp())
    try:
        yield build_sample(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run(repo: Path, brain=None, budget: int = 40):
    cfg = config.Config(base="main", budget=budget, workers=3)
    return asyncio.run(engine.run(repo, cfg, brain=brain, intent=INTENT))


def test_rule_only_run_finds_caught_unconfirmed_and_uncovered(sample):
    report = _run(sample)
    assert report.status == "ok"
    assert report.frameworks == ["pytest"]
    outcomes = {r.outcome for r in report.results}
    assert "caught" in outcomes and "unconfirmed" in outcomes
    assert report.stats.missed == 0  # without AI nothing is *proven* missed
    assert any(u.file == "shop/orders.py" for u in report.uncovered)
    assert [f.rule for f in report.findings] == ["test-skipped"]


def test_planted_bugs_never_touch_the_real_code(sample):
    before = (sample / "shop/orders.py").read_text()
    _run(sample)
    assert (sample / "shop/orders.py").read_text() == before
    assert not list(sample.glob("**/test_bugdrill_probe*"))


def test_ai_bug_is_proven_missed_with_a_verified_test(sample):
    report = _run(sample, brain=FakeBrain(PERMISSION_TEST), budget=60)
    ai = [r for r in report.results if r.mutant.source == "ai"]
    assert len(ai) == 1, "the AI bug outside the changed lines must be dropped"
    assert ai[0].outcome == "missed"
    assert ai[0].suggested_test is not None
    assert ai[0].suggested_test.fails_on_bug and ai[0].suggested_test.passes_on_real_code


def test_a_test_that_does_not_fail_on_the_bug_proves_nothing(sample):
    report = _run(sample, brain=FakeBrain(ALWAYS_PASSES), budget=60)
    assert report.stats.missed == 0
    ai = [r for r in report.results if r.mutant.source == "ai"]
    assert ai[0].outcome == "unconfirmed"
    assert "didn't fail on the bugged copy" in ai[0].note


def test_failing_baseline_skips_instead_of_guessing(sample):
    tests = sample / "tests/test_orders.py"
    tests.write_text(tests.read_text() + "\n\ndef test_broken():\n    assert 1 == 2\n")
    report = _run(sample)
    assert report.status == "skipped"
    assert "don't pass on the unmodified code" in report.reason
    assert report.results == []


def test_no_changes(sample):
    report = asyncio.run(engine.run(sample, config.Config(base="HEAD", workers=1)))
    assert report.status == "no-changes"
