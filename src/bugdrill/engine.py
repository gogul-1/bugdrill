"""The core run: read the diff, plant bugs in throwaway copies, run the tests, report.

Core rule: the AI suggests, running the tests decides. Nothing reaches the report as a
"missed bug" unless a real test run backs it up.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import __version__, gitdiff, risk
from .adapters import AdapterClient, AdapterFailure, AdapterSpec, owns, resolve
from .config import Config
from .models import Finding, Mutant, MutantResult, Report, SuggestedTest, Uncovered
from .workspace import Workspace, WorkspacePool

Log = Callable[[str], None]


class Brain(Protocol):
    """The AI side. It only ever *suggests*; the engine verifies everything by running tests."""

    async def suggest_mutants(self, framework: str, files: dict[str, str], targets: dict[str, list[int]],
                              intent: str, count: int) -> list[Mutant]: ...

    async def suggest_test(self, framework: str, mutant: Mutant, original: str, file_text: str,
                           test_examples: dict[str, str]) -> str | None: ...

    @property
    def calls(self) -> int: ...

    @property
    def cost_usd(self) -> float: ...


@dataclass
class Group:
    """The changed files owned by one adapter."""

    spec: AdapterSpec
    sources: dict[str, list[int]] = field(default_factory=dict)
    tests: list[str] = field(default_factory=list)
    silenced: dict[str, set[int]] = field(default_factory=dict)  # lines marked `bugdrill: ignore`


async def run(repo: Path, cfg: Config, brain: Brain | None = None, intent: str = "",
              log: Log = lambda _m: None, verbose: bool = False) -> Report:
    started = time.monotonic()
    report = Report(version=__version__, ai_enabled=brain is not None)
    repo = gitdiff.repo_root(repo)
    base = cfg.base or gitdiff.default_base(repo)
    changes = gitdiff.collect(repo, base)
    report.base, report.head = base, changes.head[:12]
    report.changed_files = len(changes.files)
    if not changes.files:
        report.status, report.reason = "no-changes", f"No changes compared with {base}."
        return report

    specs, unsupported = resolve(repo, cfg)
    report.unsupported = unsupported
    if not specs:
        report.status = "skipped"
        report.reason = (
            "No supported test framework found"
            + (f" (detected without an adapter yet: {', '.join(unsupported)})" if unsupported else "")
            + "."
        )
        return report

    pool = WorkspacePool(repo)
    try:
        for spec in specs:
            await _run_framework(repo, cfg, spec, changes, pool, report, brain, intent, log, verbose)
    finally:
        pool.cleanup()

    s = report.stats
    s.planted = sum(1 for r in report.results if r.outcome != "invalid")
    s.caught = sum(1 for r in report.results if r.outcome == "caught")
    s.missed = sum(1 for r in report.results if r.outcome == "missed")
    s.unconfirmed = sum(1 for r in report.results if r.outcome == "unconfirmed")
    s.invalid = sum(1 for r in report.results if r.outcome == "invalid")
    s.duration_s = round(time.monotonic() - started, 1)
    if brain is not None:
        s.ai_calls, s.ai_cost_usd, s.ai_tokens = brain.calls, round(brain.cost_usd, 4), brain.tokens
        if getattr(brain, "stopped", None):
            report.warnings.append(f"AI was turned off partway through: {brain.stopped}. "
                                   "Results use rule-based bugs; survivors without a proof stay unconfirmed.")
    if not report.frameworks and report.status == "ok":
        report.status, report.reason = "skipped", "No changed files belong to a supported test framework."
    return report


async def _run_framework(repo: Path, cfg: Config, spec: AdapterSpec, changes: gitdiff.Changes,
                         pool: WorkspacePool, report: Report, brain: Brain | None, intent: str,
                         log: Log, verbose: bool) -> None:
    main_ws = pool.create()
    client = AdapterClient(spec, main_ws.root, verbose)
    clients: list[tuple[Workspace, AdapterClient]] = []
    try:
        await client.start()
        group = Group(spec)
        for path, lines in changes.added.items():
            if not owns(spec, client.patterns, path):
                continue
            if (await client.request("is_test_file", {"path": path}))["is_test"]:
                group.tests.append(path)
            elif not any(fnmatch.fnmatch(path, pat) for pat in cfg.exclude):
                text = (repo / path).read_text(encoding="utf-8").splitlines()
                keep = sorted(l for l in set(lines) if not _marked_ignore(text, l))
                group.silenced[path] = {l for l in range(1, len(text) + 1) if _marked_ignore(text, l)}
                if keep:
                    group.sources[path] = keep
        deleted_tests = [
            p for p in changes.deleted_files
            if owns(spec, client.patterns, p) and (await client.request("is_test_file", {"path": p}))["is_test"]
        ]
        if not group.sources and not group.tests and not deleted_tests:
            return
        report.frameworks.append(spec.name)
        log(f"[{spec.name}] {len(group.sources)} changed source file(s), {len(group.tests) + len(deleted_tests)} changed test file(s)")

        # 1. Weakened tests: fixed rules on the test diff (layer 1).
        if client.capabilities.get("weakening_rules") and (group.tests or deleted_tests):
            files = [
                {"path": p, "old": gitdiff.show(repo, changes.merge_base, p),
                 "new": (repo / p).read_text(encoding="utf-8") if (repo / p).exists() else None}
                for p in group.tests + deleted_tests
            ]
            found = await client.request("weakening", {"files": files})
            new_text = {f["path"]: (f["new"] or "").splitlines() for f in files}
            for f in found["findings"]:
                if _marked_ignore(new_text.get(f["path"], []), int(f["line"])):
                    report.stats.ignored += 1
                else:
                    report.findings.append(Finding(**f))

        if not group.sources:
            return

        # AI bug ideas take the longest, so ask now (for all changed lines) while the baseline runs;
        # ideas on lines no test reaches are dropped afterwards.
        ai_task: asyncio.Task | None = None
        if brain is not None:
            files_text = {f: (repo / f).read_text(encoding="utf-8") for f in group.sources}
            ai_task = asyncio.create_task(
                brain.suggest_mutants(spec.name, files_text, group.sources, intent, cfg.ai.bug_ideas))

        # 2. Baseline: run the suite once on the real code, recording which tests reach which lines.
        log(f"[{spec.name}] running the test suite once on your real code…")
        cov = await client.request("coverage", {
            "files": group.sources, "block_network": cfg.block_network, "allow_hosts": cfg.allow_hosts,
        })
        if cov["status"] != "passed":
            report.status = "skipped"
            report.reason = (
                f"The {spec.name} tests don't pass on the unmodified code (status: {cov['status']}), "
                "so bugdrill can't tell whether they catch planted bugs. Fix the failing tests first."
            )
            if client.withheld:
                report.warnings.append(
                    "bugdrill hides secret-looking environment variables from your tests "
                    f"({', '.join(client.withheld[:8])}{' …' if len(client.withheld) > 8 else ''}). "
                    "If a test needs one, list it in `pass_env` in .bugdrill.toml (AI keys and GitHub "
                    "tokens are never passed).")
            if cov.get("output_tail"):
                report.warnings.append(cov["output_tail"][-1500:])
            if ai_task is not None:
                ai_task.cancel()
            return
        baseline_s = float(cov.get("duration_s") or 10.0)
        timeout_s = cfg.timeout_s or max(30.0, baseline_s * 2 + 10)
        reached: dict[str, dict[int, list[str]]] = {
            f: {int(line): ids for line, ids in per.items()} for f, per in cov["lines"].items()
        }
        if cfg.flaky_check:
            flaky = await _flaky_tests(client, reached, cfg, baseline_s)
            if flaky:
                report.stats.flaky_tests.extend(flaky)
                report.warnings.append(
                    f"[{spec.name}] Left out {len(flaky)} flaky test(s) that failed on a second run of your "
                    f"unchanged code: {', '.join(f'`{t}`' for t in flaky[:5])}"
                    + (" …" if len(flaky) > 5 else "") + ". Their results can't be trusted either way.")
                drop = set(flaky)
                reached = {f: {l: [t for t in ids if t not in drop] for l, ids in per.items()}
                           for f, per in reached.items()}
        total_exec = sum(len(v) for v in reached.values())
        if total_exec and not any(ids for per in reached.values() for ids in per.values()) and cov.get("tests_run", 0):
            report.warnings.append(
                f"[{spec.name}] Tests ran but never executed the changed lines in the working copy. "
                "If your package is installed from another path (e.g. an editable install elsewhere), "
                "bugdrill's copy may be shadowed."
            )
        for f, per in reached.items():
            report.uncovered.extend(_uncovered_ranges(main_ws, f, per))
        targets = {f: sorted(l for l, ids in per.items() if ids) for f, per in reached.items()}
        targets = {f: ls for f, ls in targets.items() if ls}
        if not targets:
            if ai_task is not None:
                ai_task.cancel()
            return

        # 3. Candidate bugs: fixed rules from the adapter, plus AI ideas tailored to the change.
        candidates: list[Mutant] = []
        if client.capabilities.get("rule_mutants"):
            found = await client.request("rule_mutants", {"targets": targets})
            candidates += [Mutant(**m, source="rule") for m in found["mutants"]]
        if ai_task is not None:
            try:
                ai_mutants = await ai_task
                candidates += [_clip(m, targets) for m in ai_mutants if _clip(m, targets) is not None]  # type: ignore[misc]
            except Exception as exc:  # noqa: BLE001 - AI trouble must never break the run
                report.warnings.append(f"AI bug suggestions skipped: {exc}")
        for m in candidates:
            original = "".join(main_ws.read(m.file).splitlines(keepends=True)[m.start_line - 1 : m.end_line])
            m.risk = risk.score(m, original)
            m.id = hashlib.sha1(f"{m.file}:{m.start_line}:{m.end_line}:{m.replacement}".encode()).hexdigest()[:8]
            m.fingerprint = fingerprint(m.file, original, m.replacement)
        candidates = _dedupe(candidates)
        candidates = [m for m in candidates
                      if not group.silenced.get(m.file, set()) & set(range(m.start_line, m.end_line + 1))]
        if cfg.ignore:
            silenced = {f.strip().lower() for f in cfg.ignore}
            report.stats.ignored += sum(m.fingerprint in silenced for m in candidates)
            candidates = [m for m in candidates if m.fingerprint not in silenced]
        chosen = risk.select(candidates, cfg.budget)
        log(f"[{spec.name}] planting {len(chosen)} of {len(candidates)} candidate bugs "
            f"({sum(m.source == 'ai' for m in chosen)} from AI) across {cfg.workers} worker(s)…")

        # 4. Plant each bug in a throwaway copy and run only the tests that reach it.
        workers = max(1, min(cfg.workers, len(chosen)))
        clients.append((main_ws, client))
        for _ in range(workers - 1):
            ws = pool.create()
            c = AdapterClient(spec, ws.root, verbose)
            await c.start()
            clients.append((ws, c))
        # Copies are only held while tests run. Waiting for the AI holds nothing, so the AI
        # requests for all survivors run at the same time (bounded by ai.concurrency).
        free: asyncio.Queue[tuple[Workspace, AdapterClient]] = asyncio.Queue()
        for pair in clients:
            free.put_nowait(pair)
        results: list[MutantResult] = []

        async def check(m: Mutant) -> None:
            ws, c = await free.get()
            try:
                res = await _try_mutant(ws, c, spec.name, m, reached, cfg, timeout_s)
            finally:
                free.put_nowait((ws, c))
            if res.outcome == "unconfirmed" and brain is not None and client.capabilities.get("write_test"):
                await _prove(repo, free, spec.name, m, res, reached, brain, cfg, timeout_s)
            results.append(res)
            log(f"  {_icon(res.outcome)} {m.file}:{m.start_line} {m.pattern}: {res.outcome}")

        await asyncio.gather(*(check(m) for m in chosen))
        results.sort(key=lambda r: (r.mutant.file, r.mutant.start_line, r.mutant.id))
        report.results.extend(results)
    except AdapterFailure as exc:
        report.status = "skipped"
        report.reason = str(exc).split(": ", 1)[-1]
    finally:
        if not clients:
            clients.append((main_ws, client))
        await asyncio.gather(*(c.close() for _, c in clients), return_exceptions=True)


async def _try_mutant(ws: Workspace, c: AdapterClient, framework: str, m: Mutant,
                      reached: dict[str, dict[int, list[str]]], cfg: Config, timeout_s: float) -> MutantResult:
    original_text = ws.read(m.file)
    original_lines = "".join(original_text.splitlines(keepends=True)[m.start_line - 1 : m.end_line])
    res = MutantResult(mutant=m, framework=framework, outcome="invalid", original=original_lines)
    per_line = reached.get(m.file, {})
    tests = sorted({t for line in range(m.start_line, m.end_line + 1) for t in per_line.get(line, [])})
    if not tests:
        res.note = "no test reaches these lines"
        return res
    try:
        ws.apply(m.file, m.start_line, m.end_line, m.replacement)
        if c.capabilities.get("syntax_check"):
            syntax = await c.request("check_syntax", {"file": m.file})
            if not syntax["ok"]:
                res.note = f"planted bug doesn't compile: {syntax['error']}"
                return res
        run = await c.request("run_tests", {
            "tests": tests, "timeout_s": timeout_s, "block_network": cfg.block_network,
            "allow_hosts": cfg.allow_hosts, "fail_fast": True,
        }, timeout=timeout_s + 60)
        res.tests_run = len(tests)
        res.tests_reached = tests
        res.duration_s = float(run.get("duration_s") or 0)
        if run["status"] == "passed":
            res.outcome = "unconfirmed"
            res.note = "all reaching tests still pass"
        elif run["status"] in ("failed", "error", "timeout"):
            res.outcome = "caught"
            res.caught_by = run.get("failed", [])[:3]
            if run["status"] != "failed":
                res.note = f"tests ended with status {run['status']}"
        return res
    finally:
        ws.write(m.file, original_text)


async def _prove(repo: Path, free: asyncio.Queue, framework: str, m: Mutant, res: MutantResult,
                 reached: dict[str, dict[int, list[str]]], brain: Brain, cfg: Config, timeout_s: float) -> None:
    """Turn an unconfirmed survivor into a proven miss: an AI-written test must FAIL on the
    bugged copy and PASS on the real code. Otherwise it stays unconfirmed."""
    tests = sorted({t for line in range(m.start_line, m.end_line + 1) for t in reached.get(m.file, {}).get(line, [])})
    examples: dict[str, str] = {}
    for t in tests[:2]:
        path = t.split("::", 1)[0]
        if path not in examples and (repo / path).exists():
            examples[path] = (repo / path).read_text(encoding="utf-8")
    original_text = (repo / m.file).read_text(encoding="utf-8")
    try:
        code = await brain.suggest_test(framework, m, res.original, original_text, examples)
    except Exception as exc:  # noqa: BLE001
        res.note = f"could not ask the AI for a proof test: {exc}"
        return
    if code is None:  # AI off, over budget or no answer: stays unconfirmed
        return
    if not code.strip():
        res.note = ("no realistic input tells the real code from the bugged one, "
                    "so the change may not alter behaviour")
        return
    unrealistic = unrealistic_proof(code, original_text)
    if unrealistic:
        res.note = f"not proven: the AI's test relied on {unrealistic}, which your code doesn't handle on purpose"
        return
    ws, c = await free.get()
    try:
        await _verify(ws, c, m, res, code, timeout_s, cfg)
    finally:
        free.put_nowait((ws, c))


async def _verify(ws: Workspace, c: AdapterClient, m: Mutant, res: MutantResult, code: str,
                  timeout_s: float, cfg: Config) -> None:
    original_text = ws.read(m.file)
    written = await c.request("write_test", {"code": code, "near_file": m.file, "name": f"bugdrill_probe_{m.id}"})
    test_path = written["path"]
    try:
        if not written.get("tests"):
            res.note = "AI test had no runnable test function"
            return
        run_args = {"tests": written["tests"], "timeout_s": timeout_s, "block_network": cfg.block_network,
                    "allow_hosts": cfg.allow_hosts, "fail_fast": False}
        on_real = await c.request("run_tests", run_args, timeout=timeout_s + 60)
        ws.apply(m.file, m.start_line, m.end_line, m.replacement)
        try:
            on_bug = await c.request("run_tests", run_args, timeout=timeout_s + 60)
        finally:
            ws.write(m.file, original_text)
        passes_real = on_real["status"] == "passed"
        fails_bug = on_bug["status"] == "failed"
        if passes_real and fails_bug:
            # A proof must be stable: run it on the real code once more.
            again = await c.request("run_tests", run_args, timeout=timeout_s + 60)
            if again["status"] != "passed":
                res.note = "not proven: the AI's test is flaky (it failed on a second run of the real code)"
                return
            res.outcome = "missed"
            res.note = "proven: a test exists that tells the real code from the bugged one, and your tests don't have it"
            res.suggested_test = SuggestedTest(code=code, path=test_path, fails_on_bug=True, passes_on_real_code=True)
        else:
            res.note = (
                "not proven: the AI's test "
                + ("didn't pass on the real code" if not passes_real else "didn't fail on the bugged copy")
            )
    finally:
        p = ws.path(test_path)
        if p.exists():
            p.unlink()


_IGNORE = re.compile(r"bugdrill:\s*ignore", re.I)


def _marked_ignore(lines: list[str], line: int) -> bool:
    """A `bugdrill: ignore` comment on a line, or alone on the line above it, silences that line."""
    if 1 <= line <= len(lines) and _IGNORE.search(lines[line - 1]):
        return True
    if 2 <= line <= len(lines) + 1:
        above = lines[line - 2].strip()
        return bool(_IGNORE.search(above)) and above.startswith(("#", "//", "/*", "--", "*"))
    return False


def fingerprint(file: str, original: str, replacement: str) -> str:
    """Identifies a planted bug by what it changes, not where, so it survives edits above it."""
    norm = lambda s: "\n".join(l.strip() for l in s.strip().splitlines())  # noqa: E731
    return hashlib.sha1(f"{file}\n{norm(original)}\n=>\n{norm(replacement)}".encode()).hexdigest()[:10]


_NON_FINITE = re.compile(
    r"""float\(\s*['"][+-]?(inf|infinity|nan)['"]\s*\)"""
    r"|\bmath\.(inf|nan)\b|\b(np|numpy)\.(inf|nan|NaN|NAN|Inf|PINF|NINF)\b"
    r"""|Decimal\(\s*['"][+-]?(inf|infinity|nan|snan)['"]"""
    r"|sys\.float_info\.max|\b\d(\.\d+)?e\+?(3\d\d|[4-9]\d\d)\b",
    re.I,
)
_HANDLES_NON_FINITE = re.compile(r"\b(inf|infinity|nan|isnan|isinf|isfinite|float_info)\b", re.I)


def unrealistic_proof(test_code: str, source_text: str) -> str | None:
    """A proof that only works with infinity, NaN or overflow-sized numbers usually means the
    planted change doesn't matter for real inputs. Accept it only when the code itself deals
    with such values."""
    if _NON_FINITE.search(test_code) and not _HANDLES_NON_FINITE.search(source_text):
        return "infinity, NaN or an overflow-sized number"
    return None


async def _flaky_tests(client: AdapterClient, reached: dict[str, dict[int, list[str]]], cfg: Config,
                       baseline_s: float) -> list[str]:
    """Run the tests that reach the changed lines once more on the real code. Any that fail now
    passed a moment ago, so a failure from them would say nothing about a planted bug."""
    tests = sorted({t for per in reached.values() for ids in per.values() for t in ids})
    if not tests:
        return []
    timeout_s = cfg.timeout_s or max(30.0, baseline_s * 2 + 10)
    run = await client.request("run_tests", {
        "tests": tests, "timeout_s": timeout_s, "block_network": cfg.block_network,
        "allow_hosts": cfg.allow_hosts, "fail_fast": False,
    }, timeout=timeout_s + 60)
    if run["status"] == "passed":
        return []
    return sorted(set(run.get("failed", [])) & set(tests))


def _clip(m: Mutant, targets: dict[str, list[int]]) -> Mutant | None:
    """AI bugs must stay inside changed lines that tests reach."""
    lines = set(targets.get(m.file, []))
    if not lines or not any(l in lines for l in range(m.start_line, m.end_line + 1)):
        return None
    if m.end_line - m.start_line > 15:
        return None
    return m


def _dedupe(mutants: list[Mutant]) -> list[Mutant]:
    """Drop identical bugs. When a rule and the AI found the same bug, keep the AI's version:
    its description is written around the PR's intent."""
    kept: dict[tuple[str, int, int, str], Mutant] = {}
    for m in mutants:
        key = (m.file, m.start_line, m.end_line, m.replacement.strip())
        if key not in kept or (m.source == "ai" and kept[key].source != "ai"):
            if key in kept:
                m.risk = max(m.risk, kept[key].risk)
            kept[key] = m
    return list(kept.values())


def _uncovered_ranges(ws: Workspace, f: str, per: dict[int, list[str]]) -> list[Uncovered]:
    lines = sorted(l for l, ids in per.items() if not ids)
    if not lines:
        return []
    text = ws.read(f).splitlines()
    out: list[Uncovered] = []
    start = prev = lines[0]
    for l in lines[1:] + [None]:  # type: ignore[list-item]
        if l is not None and l == prev + 1:
            prev = l
            continue
        snippet = "\n".join(text[start - 1 : prev])
        out.append(Uncovered(file=f, start_line=start, end_line=prev, snippet=snippet[:400]))
        if l is not None:
            start = prev = l
    return out


def _icon(outcome: str) -> str:
    return {"caught": "✅", "missed": "❌", "unconfirmed": "❔", "invalid": "·", "error": "⚠️"}.get(outcome, "?")
