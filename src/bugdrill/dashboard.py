"""Build a single-file HTML dashboard from saved bugdrill reports.

Reports are the JSON files `bugdrill run --json-output` writes. In CI the action keeps them on a
`bugdrill-history` branch of your own repository; nothing is sent anywhere else. The page needs no
server and loads nothing from the internet: the data is embedded in it.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from pydantic import ValidationError

from . import __version__
from .models import Report

HISTORY_BRANCH = "bugdrill-history"


# --------------------------------------------------------------------------- loading


def load_dir(path: Path) -> list[Report]:
    reports = []
    for f in sorted(path.glob("*.json")):
        try:
            reports.append(Report.model_validate_json(f.read_text(encoding="utf-8")))
        except (ValidationError, ValueError, OSError):
            continue  # a broken file never breaks the board
    return reports


def load_branch(repo: Path, branch: str = HISTORY_BRANCH) -> list[Report]:
    """Read reports straight from the history branch, without checking it out."""
    for ref in (f"origin/{branch}", branch):
        listing = subprocess.run(["git", "ls-tree", "-r", "--name-only", ref, "reports/"], cwd=repo,
                                 capture_output=True, text=True)
        if listing.returncode == 0:
            break
    else:
        return []
    reports = []
    for name in listing.stdout.split():
        if not name.endswith(".json"):
            continue
        blob = subprocess.run(["git", "show", f"{ref}:{name}"], cwd=repo, capture_output=True, text=True)
        try:
            reports.append(Report.model_validate_json(blob.stdout))
        except (ValidationError, ValueError):
            continue
    return reports


def add_to_history(report_file: Path, history: Path) -> Path | None:
    """Copy a report into the history folder under a sortable, unique name. Runs with no
    changes to check aren't kept."""
    try:
        report = Report.model_validate_json(report_file.read_text(encoding="utf-8"))
    except (ValidationError, ValueError, OSError):
        return None
    if report.status == "no-changes":
        return None
    m = report.meta
    stamp = re.sub(r"[^0-9]", "", m.created_at)[:14] or "00000000000000"
    who = f"pr{m.pr_number}" if m.pr_number else re.sub(r"[^A-Za-z0-9._-]+", "-", m.branch or "local")[:40]
    history.mkdir(parents=True, exist_ok=True)
    target = history / f"{stamp}-{who}-{(m.sha or 'nosha')[:7]}.json"
    shutil.copyfile(report_file, target)
    return target


# --------------------------------------------------------------------------- numbers


def _key(r: Report) -> str:
    m = r.meta
    if m.pr_number:
        return f"pr-{m.pr_number}"
    return f"branch-{m.branch or m.sha[:7] or 'local'}"


def summarize(reports: list[Report]) -> dict:
    """Everything the page shows, computed here so it can be tested."""
    runs = sorted(reports, key=lambda r: r.meta.created_at)
    by_key: dict[str, list[Report]] = defaultdict(list)
    for r in runs:
        by_key[_key(r)].append(r)
    latest = {k: v[-1] for k, v in by_key.items()}

    prs = []
    weakest: Counter[str] = Counter()
    weakest_where: dict[str, set[str]] = defaultdict(set)
    hot_missed: Counter[str] = Counter()
    hot_untested: Counter[str] = Counter()
    misses, weakened = [], []
    for key, r in latest.items():
        m, s = r.meta, r.stats
        warn = [f for f in r.findings if f.severity == "warning"]
        label = f"#{m.pr_number}" if m.pr_number else (m.branch or "local run")
        prs.append({
            "key": key, "label": label, "number": m.pr_number, "title": m.pr_title or m.branch or "",
            "url": m.pr_url, "author": m.author, "branch": m.branch, "date": m.created_at,
            "run_url": m.run_url, "status": r.status, "reason": r.reason,
            "planted": s.planted, "caught": s.caught, "missed": s.missed, "unconfirmed": s.unconfirmed,
            "weakened": len(warn), "untested": len(r.uncovered), "runs": len(by_key[key]),
            "first_missed": by_key[key][0].stats.missed,
        })
        for res in r.results:
            if res.outcome != "missed":
                continue
            mu = res.mutant
            hot_missed[mu.file] += 1
            for t in res.tests_reached:
                weakest[t] += 1
                weakest_where[t].add(f"{mu.file}:{mu.start_line}")
            misses.append({
                "pr": label, "pr_url": m.pr_url, "file": mu.file, "line": mu.start_line,
                "description": mu.description, "pattern": mu.pattern, "source": mu.source,
                "original": res.original, "replacement": mu.replacement,
                "tests": res.tests_reached or ([] if not res.tests_run else [f"{res.tests_run} test(s)"]),
                "fix": res.suggested_test.code if res.suggested_test else "",
            })
        for u in r.uncovered:
            hot_untested[u.file] += 1
        for f in warn:
            weakened.append({"pr": label, "pr_url": m.pr_url, "path": f.path, "line": f.line,
                             "rule": f.rule, "message": f.message})

    caught = sum(p["caught"] for p in prs)
    missed = sum(p["missed"] for p in prs)
    files = sorted(set(hot_missed) | set(hot_untested), key=lambda f: (-hot_missed[f], -hot_untested[f], f))
    repos = sorted({r.meta.repo for r in runs if r.meta.repo})
    return {
        "version": __version__,
        "repo": repos[0] if len(repos) == 1 else ", ".join(repos),
        "first": runs[0].meta.created_at if runs else "",
        "last": runs[-1].meta.created_at if runs else "",
        "totals": {
            "prs": len(prs), "runs": len(runs), "planted": sum(p["planted"] for p in prs),
            "caught": caught, "missed": missed, "unconfirmed": sum(p["unconfirmed"] for p in prs),
            "catch_rate": round(100 * caught / (caught + missed)) if caught + missed else None,
            "weakened": len(weakened), "untested": sum(p["untested"] for p in prs),
            "fixes": sum(1 for x in misses if x["fix"]),
        },
        "prs": sorted(prs, key=lambda p: p["date"], reverse=True),
        "timeline": [{"label": f"#{r.meta.pr_number}" if r.meta.pr_number else (r.meta.branch or "run"),
                      "date": r.meta.created_at, "caught": r.stats.caught, "missed": r.stats.missed}
                     for r in runs[-30:]],
        "weakest_tests": [{"test": t, "misses": n, "where": sorted(weakest_where[t])}
                          for t, n in weakest.most_common(15)],
        "hotspots": [{"file": f, "missed": hot_missed[f], "untested": hot_untested[f]} for f in files[:15]],
        "misses": misses,
        "weakened": weakened,
    }


# --------------------------------------------------------------------------- page


def render(reports: list[Report], title: str = "") -> str:
    data = summarize(reports)
    # No raw <, > or & inside the <script> block, so report content can never end it or open markup.
    payload = json.dumps(data).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    name = title or (f"bugdrill · {data['repo']}" if data["repo"] else "bugdrill dashboard")
    return _PAGE.replace("__TITLE__", html.escape(name)).replace("__DATA__", payload)


def build(reports: list[Report], output: Path, title: str = "") -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render(reports, title), encoding="utf-8")
    return output


_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#f7f7f5;--card:#fff;--text:#1f1f1e;--muted:#6b6a66;--line:#e6e5e0;--soft:#efeee9;
--red:#a32d2d;--red-bg:#fcebeb;--amber:#854f0b;--amber-bg:#faeeda;--green:#3b6d11;--green-bg:#eaf3de;--blue:#185fa5;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#181817;--card:#20201f;--text:#ecebe8;--muted:#a3a29c;--line:#33332f;
--soft:#2a2a28;--red:#f09595;--red-bg:#3a1d1d;--amber:#ef9f27;--amber-bg:#3a2d14;--green:#97c459;--green-bg:#22301a;--blue:#85b7eb}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1180px;margin:0 auto;padding:28px 20px 60px}a{color:var(--blue);text-decoration:none}a:hover{text-decoration:underline}
h1{font-size:22px;font-weight:500;margin:0}h2{font-size:17px;font-weight:500;margin:0 0 4px}
.sub{color:var(--muted);font-size:13px}.top{display:flex;justify-content:space-between;align-items:baseline;gap:16px;flex-wrap:wrap;margin-bottom:20px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:18px}
.m{background:var(--soft);border-radius:10px;padding:12px 14px}.m b{display:block;font-size:24px;font-weight:500}.m span{font-size:12px;color:var(--muted)}
.box{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:16px}
.grid2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px}@media(max-width:820px){.grid2{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse;font-size:14px}th{text-align:left;font-weight:500;color:var(--muted);font-size:12px;padding:6px 8px;border-bottom:1px solid var(--line)}
td{padding:8px;border-bottom:1px solid var(--line);vertical-align:top}tr:last-child td{border-bottom:0}.num{text-align:right;white-space:nowrap}
.pill{font-size:12px;padding:2px 8px;border-radius:6px;white-space:nowrap}.bad{background:var(--red-bg);color:var(--red)}.warn{background:var(--amber-bg);color:var(--amber)}.ok{background:var(--green-bg);color:var(--green)}.n{background:var(--soft);color:var(--muted)}
code,pre{font-family:var(--mono);font-size:12.5px}pre{background:var(--soft);border-radius:8px;padding:10px 12px;overflow:auto;margin:8px 0 0;white-space:pre}
.del{color:var(--red)}.add{color:var(--green)}input[type=search]{width:260px;max-width:100%;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--text);font:inherit;font-size:14px}
.miss{border-top:1px solid var(--line);padding:14px 0}.miss:first-of-type{border-top:0}.row{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:baseline}
button{font:inherit;font-size:12px;padding:3px 10px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--text);cursor:pointer}
details summary{cursor:pointer;color:var(--muted);font-size:13px;margin-top:8px}.bar{display:flex;align-items:flex-end;gap:4px;height:120px;margin-top:10px}
.bar div{flex:1;max-width:44px;display:flex;flex-direction:column-reverse;min-width:6px}.bar i{display:block}.bar div i:first-child{border-radius:0 0 3px 3px}
.lbl{display:flex;gap:4px;font-size:11px;color:var(--muted)}.lbl span{flex:1;max-width:44px;min-width:6px;text-align:center;overflow:hidden;white-space:nowrap}.bar .c{background:var(--green)}.bar .x{background:var(--red)}
.legend{font-size:12px;color:var(--muted)}.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 4px 0 10px;vertical-align:-1px}
.empty{color:var(--muted);font-size:14px;padding:8px 0}footer{color:var(--muted);font-size:12px;margin-top:24px}
</style>
</head>
<body>
<main id="app"></main>
<script id="data" type="application/json">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent);
const T = D.totals;
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v; else if (k.startsWith('on')) el.addEventListener(k.slice(2), v); else el.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) el.append(k instanceof Node ? k : String(k));
  return el;
}
const day = s => s ? s.slice(0, 10) : '';
const link = (text, url) => url ? h('a', {href: url, target: '_blank', rel: 'noopener'}, text) : text;
const metric = (value, label, cls) => h('div', {class: 'm'}, h('b', {class: cls || ''}, value), h('span', {}, label));
const app = document.getElementById('app');

app.append(h('div', {class: 'top'},
  h('div', {}, h('h1', {}, 'bugdrill' + (D.repo ? ' · ' + D.repo : '')),
    h('div', {class: 'sub'}, 'Would your tests catch a real bug? ' + (D.first ? day(D.first) + ' to ' + day(D.last) : 'No runs yet'))),
  h('div', {class: 'sub'}, T.runs + ' run(s) · bugdrill ' + D.version)));

app.append(h('div', {class: 'cards'},
  metric(T.prs, 'Pull requests checked'),
  metric(T.catch_rate === null ? '–' : T.catch_rate + '%', 'Proven bugs caught by tests'),
  metric(T.missed, 'Bugs tests would miss', T.missed ? 'del' : ''),
  metric(T.fixes, 'Verified tests proposed'),
  metric(T.weakened, 'Weakened tests'),
  metric(T.untested, 'Changed blocks no test runs')));

const tl = h('div', {class: 'box'}, h('h2', {}, 'Bugs caught and missed, per run'),
  h('div', {class: 'legend'}, h('i', {style: 'background:var(--green)'}), 'caught', h('i', {style: 'background:var(--red)'}), 'missed'));
const maxv = Math.max(1, ...D.timeline.map(r => r.caught + r.missed));
const bars = h('div', {class: 'bar'});
for (const r of D.timeline) {
  const px = v => Math.round(110 * v / maxv) + 'px';
  bars.append(h('div', {title: r.label + ' · ' + day(r.date) + ' · ' + r.caught + ' caught, ' + r.missed + ' missed'},
    h('i', {class: 'c', style: 'height:' + px(r.caught)}), h('i', {class: 'x', style: 'height:' + px(r.missed)})));
}
tl.append(...(D.timeline.length ? [bars, h('div', {class: 'lbl'}, D.timeline.map(r => h('span', {title: r.label}, r.label)))] : [h('div', {class: 'empty'}, 'No runs yet.')]));
app.append(tl);

const prBox = h('div', {class: 'box'});
const search = h('input', {type: 'search', placeholder: 'Filter by title, author or branch', 'aria-label': 'Filter pull requests'});
prBox.append(h('div', {class: 'row'}, h('h2', {}, 'Pull requests'), search));
const tbody = h('tbody');
function verdict(p) {
  if (p.status !== 'ok') return h('span', {class: 'pill n', title: p.reason}, p.status === 'no-changes' ? 'no changes' : 'skipped');
  if (p.missed) return h('span', {class: 'pill bad'}, p.missed + ' missed');
  if (p.weakened) return h('span', {class: 'pill warn'}, p.weakened + ' weakened');
  if (p.untested) return h('span', {class: 'pill warn'}, p.untested + ' untested');
  return h('span', {class: 'pill ok'}, 'all caught');
}
function drawPrs() {
  const q = search.value.toLowerCase();
  tbody.replaceChildren(...D.prs.filter(p => !q || [p.title, p.author, p.branch, p.label].join(' ').toLowerCase().includes(q)).map(p =>
    h('tr', {},
      h('td', {}, link(p.label, p.url), ' ', p.title, h('div', {class: 'sub'}, [p.author, p.branch, day(p.date)].filter(Boolean).join(' · '),
        p.runs > 1 ? ' · ' + p.runs + ' runs' + (p.first_missed !== p.missed ? ' (missed ' + p.first_missed + ' → ' + p.missed + ')' : '') : '')),
      h('td', {class: 'num'}, p.planted), h('td', {class: 'num'}, p.caught), h('td', {class: 'num'}, p.missed),
      h('td', {class: 'num'}, p.unconfirmed), h('td', {}, verdict(p)), h('td', {}, p.run_url ? link('CI run', p.run_url) : ''))));
}
search.addEventListener('input', drawPrs);
prBox.append(h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Pull request'), h('th', {class: 'num'}, 'Planted'),
  h('th', {class: 'num'}, 'Caught'), h('th', {class: 'num'}, 'Missed'), h('th', {class: 'num'}, 'Unconfirmed'), h('th', {}, 'Result'), h('th', {}, ''))), tbody));
drawPrs();
if (!D.prs.length) prBox.append(h('div', {class: 'empty'}, 'No pull requests checked yet.'));
app.append(prBox);

const weak = h('div', {class: 'box'}, h('h2', {}, 'Weakest tests'),
  h('div', {class: 'sub'}, 'They run the changed code, yet a proven bug got past them.'));
weak.append(D.weakest_tests.length ? h('table', {}, h('tbody', {}, D.weakest_tests.map(t =>
  h('tr', {}, h('td', {}, h('code', {}, t.test), h('div', {class: 'sub'}, t.where.slice(0, 3).join(', '))), h('td', {class: 'num'}, h('span', {class: 'pill bad'}, t.misses + ' missed')))))) :
  h('div', {class: 'empty'}, 'None. Every test that ran a proven bug caught it.'));
const hot = h('div', {class: 'box'}, h('h2', {}, 'Files to look at'), h('div', {class: 'sub'}, 'Proven misses and changed code no test runs.'));
hot.append(D.hotspots.length ? h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'File'), h('th', {class: 'num'}, 'Missed'), h('th', {class: 'num'}, 'Untested'))),
  h('tbody', {}, D.hotspots.map(f => h('tr', {}, h('td', {}, h('code', {}, f.file)), h('td', {class: 'num'}, f.missed), h('td', {class: 'num'}, f.untested))))) :
  h('div', {class: 'empty'}, 'Nothing stands out.'));
app.append(h('div', {class: 'grid2'}, weak, hot));

const mbox = h('div', {class: 'box'}, h('h2', {}, 'Bugs your tests would miss, and the proposed fix'),
  h('div', {class: 'sub'}, 'Each fix is a test bugdrill ran: it fails on the planted bug and passes on your real code.'));
if (!D.misses.length) mbox.append(h('div', {class: 'empty'}, 'No proven misses.'));
for (const x of D.misses) {
  const diff = h('pre', {}, ...x.original.replace(/\\n$/, '').split('\\n').map(l => h('div', {class: 'del'}, '- ' + l)),
    ...x.replacement.replace(/\\n$/, '').split('\\n').map(l => h('div', {class: 'add'}, '+ ' + l)));
  const item = h('div', {class: 'miss'},
    h('div', {class: 'row'}, h('div', {}, h('code', {}, x.file + ':' + x.line), ' ', x.description),
      h('div', {class: 'sub'}, link(x.pr, x.pr_url), ' · ', x.pattern, x.source === 'ai' ? ' · AI idea' : '')),
    diff,
    h('div', {class: 'sub', style: 'margin-top:6px'}, x.tests.length ? 'Ran and still passed: ' : '', ...x.tests.slice(0, 4).map((t, i) => [i ? ', ' : '', h('code', {}, t.split('::').pop())])));
  if (x.fix) {
    const pre = h('pre', {}, x.fix);
    const btn = h('button', {onclick: () => navigator.clipboard.writeText(x.fix).then(() => { btn.textContent = 'Copied'; })}, 'Copy test');
    item.append(h('details', {}, h('summary', {}, 'Proposed fix: a verified test to add'), h('div', {class: 'row', style: 'justify-content:flex-end;margin-top:6px'}, btn), pre));
  }
  mbox.append(item);
}
app.append(mbox);

const wbox = h('div', {class: 'box'}, h('h2', {}, 'Weakened tests'), h('div', {class: 'sub'}, 'Tests a PR deleted, skipped without an issue, or loosened.'));
wbox.append(D.weakened.length ? h('table', {}, h('tbody', {}, D.weakened.map(w => h('tr', {},
  h('td', {}, link(w.pr, w.pr_url)), h('td', {}, h('code', {}, w.path + ':' + w.line)), h('td', {}, h('span', {class: 'pill warn'}, w.rule)), h('td', {}, w.message))))) :
  h('div', {class: 'empty'}, 'None.'));
app.append(wbox);
app.append(h('footer', {}, 'Generated by bugdrill ' + D.version + ' from reports in this repository. Nothing was sent to any server.'));
</script>
</body>
</html>
"""
