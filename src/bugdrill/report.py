"""Render a run as terminal text, a Markdown PR comment, or JSON."""

from __future__ import annotations

from .models import MutantResult, Report

MARKER = "<!-- bugdrill-report -->"


def _lang(path: str) -> str:
    return {"py": "python", "ts": "ts", "js": "js", "tsx": "tsx"}.get(path.rsplit(".", 1)[-1], "")


def headline(r: Report) -> str:
    s = r.stats
    if r.status == "no-changes":
        return "No changes to check."
    if r.status == "skipped":
        return f"Skipped: {r.reason}"
    proven = s.caught + s.missed
    parts = []
    if proven or s.unconfirmed:
        parts.append(f"Your tests caught **{s.caught} of {proven}** proven bugs" if proven else "No bugs proven yet")
    if s.missed:
        parts.append(f"**{s.missed} slipped through**")
    if s.unconfirmed:
        parts.append(f"{s.unconfirmed} unconfirmed")
    if r.uncovered:
        parts.append(f"{len(r.uncovered)} changed block(s) no test runs")
    warnings = sum(1 for f in r.findings if f.severity == "warning")
    if warnings:
        parts.append(f"{warnings} weakened-test warning(s)")
    return " · ".join(parts) or "Nothing to plant: no changed lines are reached by tests."


def to_markdown(r: Report) -> str:
    out = [MARKER, "## 🧪 bugdrill: would your tests catch a real bug?", ""]
    out.append(headline(r))
    out.append("")
    if r.status != "ok":
        return "\n".join(out + _footer(r))

    missed = [x for x in r.results if x.outcome == "missed"]
    caught = [x for x in r.results if x.outcome == "caught"]
    unconfirmed = [x for x in r.results if x.outcome == "unconfirmed"]

    if missed:
        out += ["### ❌ Bugs your tests would not notice", ""]
        for i, res in enumerate(missed, 1):
            out += _mutant_block(i, res)
    if r.uncovered:
        out += ["### 🕳️ Changed code that no test runs", ""]
        for u in r.uncovered[:10]:
            rng = f"{u.start_line}" if u.start_line == u.end_line else f"{u.start_line}-{u.end_line}"
            out += [f"- `{u.file}:{rng}`", "", f"  ```{_lang(u.file)}", *("  " + l for l in u.snippet.splitlines()), "  ```", ""]
    weak = [f for f in r.findings if f.severity == "warning"]
    info = [f for f in r.findings if f.severity == "info"]
    if weak or info:
        out += ["### ⚠️ Test changes in this PR", ""]
        for f in weak + info:
            icon = "⚠️" if f.severity == "warning" else "ℹ️"
            out.append(f"- {icon} `{f.path}:{f.line}` **{f.rule}**: {f.message}")
        out.append("")
    if caught:
        out += ["<details><summary>✅ Bugs your tests caught (" + str(len(caught)) + ")</summary>", ""]
        out.append("| Where | Planted bug | Caught by |")
        out.append("|---|---|---|")
        for res in caught:
            m = res.mutant
            by = ", ".join(f"`{t.split('::')[-1]}`" for t in res.caught_by[:2]) or res.note
            out.append(f"| `{m.file}:{m.start_line}` | {m.description} | {by} |")
        out += ["", "</details>", ""]
    if unconfirmed:
        out += ["<details><summary>❔ Unconfirmed, not counted (" + str(len(unconfirmed)) + ")</summary>", ""]
        out.append(
            "Your tests didn't notice these planted bugs, but bugdrill couldn't *prove* the change "
            "matters (it may behave the same). They are not counted as misses."
            + ("" if r.ai_enabled else " Add an AI key to let bugdrill try to prove them.")
        )
        out.append("")
        for res in unconfirmed:
            m = res.mutant
            out.append(f"- `{m.file}:{m.start_line}` {m.description}")
        out += ["", "</details>", ""]
    return "\n".join(out + _footer(r))


def _mutant_block(i: int, res: MutantResult) -> list[str]:
    m = res.mutant
    lang = _lang(m.file)
    lines = [
        f"**{i}. `{m.file}:{m.start_line}`: {m.description}** ({m.pattern}{', AI idea' if m.source == 'ai' else ''})",
        "",
        "```diff",
        *("- " + l for l in res.original.rstrip("\n").splitlines()),
        *("+ " + l for l in m.replacement.rstrip("\n").splitlines()),
        "```",
        f"{res.tests_run} test(s) ran against this change and all still passed.",
        "",
    ]
    if res.suggested_test:
        lines += [
            "<details><summary>Suggested test (verified: fails on the bug, passes on your code)</summary>",
            "",
            f"```{lang}",
            res.suggested_test.code.rstrip(),
            "```",
            "",
            "</details>",
            "",
        ]
    if m.fingerprint:
        lines += ["<sub>Not useful? Add `\"" + m.fingerprint + "\"` to `ignore` in `.bugdrill.toml`, "
                  "or put a `bugdrill: ignore` comment on the line.</sub>", ""]
    return lines


def _footer(r: Report) -> list[str]:
    s = r.stats
    fw = ", ".join(r.frameworks) or "none"
    bits = [f"{s.planted} bug(s) planted", f"{s.duration_s:.0f}s", f"frameworks: {fw}"]
    if s.ignored:
        bits.append(f"{s.ignored} silenced")
    if r.ai_enabled:
        bits.append(f"AI: {s.ai_calls} call(s), ~${s.ai_cost_usd:.3f}")
    else:
        bits.append("AI: off")
    lines = ["---", f"<sub>bugdrill {r.version} · " + " · ".join(bits)
             + " · compared with `" + r.base + "` · bugs are planted in a throwaway copy, never in your code</sub>"]
    if r.meta.dashboard_url:
        lines.append(f"<sub>📊 [Dashboard: all pull requests, weakest tests, proposed fixes]({r.meta.dashboard_url})</sub>")
    if r.unsupported:
        lines.append(f"<sub>Detected without an adapter yet: {', '.join(r.unsupported)}.</sub>")
    for w in r.warnings[:3]:
        lines.append(f"<sub>⚠️ {w.splitlines()[0][:200] if w else ''}</sub>")
    return lines


def to_text(r: Report) -> str:
    out = ["", "bugdrill " + r.version, headline(r).replace("**", ""), ""]
    for res in r.results:
        m = res.mutant
        icon = {"caught": "✅", "missed": "❌", "unconfirmed": "❔", "invalid": "· "}.get(res.outcome, "?")
        if res.outcome == "invalid":
            continue
        out.append(f"{icon} {res.outcome:<11} {m.file}:{m.start_line:<4} {m.description}")
        if res.suggested_test:
            out.append(f"   suggested test (verified) → would go in {res.suggested_test.path}")
    for u in r.uncovered:
        out.append(f"🕳️ no test runs {u.file}:{u.start_line}-{u.end_line}")
    for f in r.findings:
        out.append(f"{'⚠️' if f.severity == 'warning' else 'ℹ️'}  {f.rule:<18} {f.path}:{f.line} {f.message}")
    for w in r.warnings:
        out.append("warning: " + w.splitlines()[0] if w else "")
    s = r.stats
    out.append("")
    out.append(f"{s.planted} planted · {s.caught} caught · {s.missed} missed · {s.unconfirmed} unconfirmed · "
               f"{s.duration_s:.1f}s" + (f" · AI ~${s.ai_cost_usd:.3f}" if r.ai_enabled else " · AI off"))
    return "\n".join(out)
