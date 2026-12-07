"""bugdrill adapter for pytest: speaks the bugdrill protocol (JSON-RPC 2.0 over stdio)."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from . import __version__, mutators, weakening

PROTOCOL_VERSION = "0.1"
PLUGIN_DIR = str(Path(__file__).parent / "_plugin")


class AdapterError(Exception):
    code = -32000


class PytestAdapter:
    def __init__(self) -> None:
        self.root = Path.cwd()
        self.python = sys.executable
        self.extra_args: list[str] = []
        self.allow_hosts: list[str] = []

    # ------------------------------------------------------------ helpers

    def _abs(self, rel: str) -> Path:
        path = (self.root / rel).resolve()
        if self.root.resolve() not in path.parents and path != self.root.resolve():
            raise AdapterError(f"path escapes the workspace: {rel}")
        return path

    def _env(self, extra: dict[str, str]) -> dict[str, str]:
        env = dict(os.environ)
        paths = [PLUGIN_DIR, str(self.root)]
        if (self.root / "src").is_dir():
            paths.append(str(self.root / "src"))
        if env.get("PYTHONPATH"):
            paths.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(paths)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("BUGDRILL_TRACE_FILES", None)
        env.update(extra)
        return env

    def _pytest(
        self,
        args: list[str],
        timeout_s: float,
        block_network: bool,
        allow_hosts: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="bugdrill-") as tmp:
            results_path = os.path.join(tmp, "results.json")
            env = {"BUGDRILL_RESULTS": results_path}
            if block_network:
                env["BUGDRILL_BLOCK_NETWORK"] = "1"
                env["BUGDRILL_ALLOW_HOSTS"] = ",".join((allow_hosts or []) + self.allow_hosts)
            env.update(extra_env or {})
            cmd = [
                self.python, "-m", "pytest", "-p", "bugdrill_pytest_plugin",
                "-q", "--no-header", "-p", "no:cacheprovider", "-p", "no:randomly",
                *self.extra_args, *args,
            ]
            started = time.monotonic()
            proc = subprocess.Popen(
                cmd, cwd=self.root, env=self._env(env), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                text=True,
            )
            try:
                output, _ = proc.communicate(timeout=timeout_s)
                timed_out = False
            except subprocess.TimeoutExpired:
                _kill_group(proc)
                output, _ = proc.communicate()
                timed_out = True
            duration = time.monotonic() - started
            results: dict[str, str] = {}
            if os.path.exists(results_path):
                with open(results_path, encoding="utf-8") as fh:
                    results = json.load(fh)
        failed = sorted(k for k, v in results.items() if v == "failed")
        if timed_out:
            status = "timeout"
        elif proc.returncode == 0:
            status = "passed"
        elif proc.returncode == 1:
            status = "failed"
        else:
            status = "error"  # 2 interrupted/collection error, 3 internal, 4 usage, 5 no tests
        return {
            "status": status,
            "failed": failed,
            "results": results,
            "duration_s": round(duration, 3),
            "returncode": proc.returncode,
            "output_tail": (output or "")[-4000:],
        }

    # ------------------------------------------------------------ methods

    def initialize(self, params: dict) -> dict:
        major = str(params.get("protocol_version", PROTOCOL_VERSION)).split(".")[0]
        if major != PROTOCOL_VERSION.split(".")[0]:
            raise AdapterError(f"unsupported protocol version {params.get('protocol_version')}")
        self.root = Path(params["root"])
        options = params.get("options") or {}
        self.python = options.get("python") or _default_python(self.root)
        self.extra_args = list(options.get("pytest_args") or [])
        self.allow_hosts = list(options.get("allow_hosts") or [])
        return {
            "name": "bugdrill-pytest",
            "version": __version__,
            "protocol_version": PROTOCOL_VERSION,
            "framework": "pytest",
            "language": "python",
            "file_patterns": ["*.py"],
            "capabilities": {
                "coverage_per_test": True,
                "rule_mutants": True,
                "syntax_check": True,
                "weakening_rules": True,
                "write_test": True,
            },
        }

    def is_test_file(self, params: dict) -> dict:
        return {"is_test": is_test_path(params["path"])}

    def coverage(self, params: dict) -> dict:
        files: dict[str, list[int]] = params.get("files") or {}
        abs_files = {str(self._abs(f)): f for f in files}
        with tempfile.TemporaryDirectory(prefix="bugdrill-trace-") as tmp:
            trace_out = os.path.join(tmp, "trace.json")
            run = self._pytest(
                [],
                timeout_s=float(params.get("timeout_s", 900)),
                block_network=bool(params.get("block_network", True)),
                allow_hosts=params.get("allow_hosts"),
                extra_env={
                    "BUGDRILL_TRACE_FILES": json.dumps(list(abs_files)),
                    "BUGDRILL_TRACE_OUT": trace_out,
                },
            )
            if "No module named pytest" in run["output_tail"]:
                raise AdapterError(
                    f"pytest isn't installed in the project's Python ({self.python}). Install your test "
                    "dependencies there, or point bugdrill at the right interpreter with "
                    "[adapters.pytest] options = { python = \"/path/to/python\" } in .bugdrill.toml."
                )
            trace: dict[str, dict[str, list[str]]] = {}
            if os.path.exists(trace_out):
                with open(trace_out, encoding="utf-8") as fh:
                    trace = json.load(fh)
        real_root = os.path.realpath(self.root)
        traced: dict[str, dict[int, set[str]]] = {}
        for traced_file, per_line in trace.items():
            rel = abs_files.get(traced_file)
            if rel is None:
                rel = os.path.relpath(os.path.realpath(traced_file), real_root).replace(os.sep, "/")
            if rel not in files:
                continue
            bucket = traced.setdefault(rel, {})
            for line, ids in per_line.items():
                bucket.setdefault(int(line), set()).update(ids)
        # Report only executable changed lines (statements inside functions). A changed line
        # counts as reached when any line of its statement ran during a test.
        lines: dict[str, dict[str, list[str]]] = {}
        for rel, wanted in files.items():
            spans = _statement_spans(self._abs(rel))
            per_file: dict[str, list[str]] = {}
            hits = traced.get(rel, {})
            for line in wanted:
                span = _innermost(spans, line)
                if span is None:
                    continue
                ids: set[str] = set()
                for ln in range(span[0], span[1] + 1):
                    ids |= hits.get(ln, set())
                per_file[str(line)] = sorted(ids)
            lines[rel] = per_file
        return {
            "status": run["status"],
            "duration_s": run["duration_s"],
            "lines": lines,
            "tests_run": len(run["results"]),
            "output_tail": run["output_tail"] if run["status"] != "passed" else "",
        }

    def rule_mutants(self, params: dict) -> dict:
        out = []
        for rel, lines in (params.get("targets") or {}).items():
            path = self._abs(rel)
            if path.suffix != ".py" or not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            out.extend(m.to_dict() for m in mutators.generate(rel, text, lines))
        return {"mutants": out}

    def check_syntax(self, params: dict) -> dict:
        path = self._abs(params["file"])
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as exc:
            return {"ok": False, "error": f"{exc.msg} (line {exc.lineno})"}
        return {"ok": True, "error": None}

    def run_tests(self, params: dict) -> dict:
        tests = params.get("tests")
        args = list(tests) if tests else []
        if params.get("fail_fast", True):
            args.insert(0, "-x")
        run = self._pytest(
            args,
            timeout_s=float(params.get("timeout_s", 300)),
            block_network=bool(params.get("block_network", True)),
            allow_hosts=params.get("allow_hosts"),
        )
        run.pop("results", None)
        run.pop("returncode", None)
        return run

    def write_test(self, params: dict) -> dict:
        code: str = params["code"]
        name = re.sub(r"[^a-zA-Z0-9_]", "_", params.get("name") or "bugdrill_probe")
        near = Path(params.get("near_file") or ".")
        if (self.root / "tests").is_dir():
            folder = Path("tests")
        else:
            folder = near.parent
        rel = (folder / f"test_{name}.py").as_posix()
        self._abs(rel).parent.mkdir(parents=True, exist_ok=True)
        self._abs(rel).write_text(code, encoding="utf-8")
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return {"path": rel, "tests": [], "error": f"{exc.msg} (line {exc.lineno})"}
        ids = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                ids.append(f"{rel}::{node.name}")
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name.startswith("test"):
                        ids.append(f"{rel}::{node.name}::{sub.name}")
        return {"path": rel, "tests": ids, "error": None}

    def weakening(self, params: dict) -> dict:
        findings: list[dict] = []
        for item in params.get("files") or []:
            findings.extend(weakening.compare(item["path"], item.get("old"), item.get("new")))
        return {"findings": findings}

    def shutdown(self, params: dict) -> dict:
        return {}


def _statement_spans(path: Path) -> list[tuple[int, int]]:
    """(start, end) line spans of statements inside function bodies.

    A compound statement (if/for/while/with/try) contributes only its header lines, so a
    changed line maps to the smallest statement that really contains it.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, OSError, UnicodeDecodeError):
        return []
    spans: list[tuple[int, int]] = []

    def visit_body(body: list[ast.stmt]) -> None:
        for i, stmt in enumerate(body):
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue  # nested definitions are handled by the outer walk
            if (
                i == 0
                and isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            ):
                continue  # docstring
            children = [
                getattr(stmt, name) for name in ("body", "orelse", "finalbody", "handlers", "cases")
                if isinstance(getattr(stmt, name, None), list) and getattr(stmt, name)
            ]
            if children:
                first_child = min(
                    (c[0].lineno for c in children if hasattr(c[0], "lineno")), default=stmt.lineno + 1
                )
                spans.append((stmt.lineno, max(stmt.lineno, first_child - 1)))
                for block in children:
                    if block and isinstance(block[0], ast.excepthandler):
                        for handler in block:
                            spans.append((handler.lineno, handler.lineno))
                            visit_body(handler.body)
                    elif block and isinstance(block[0], ast.match_case):
                        for case in block:
                            visit_body(case.body)
                    else:
                        visit_body(block)
            else:
                spans.append((stmt.lineno, stmt.end_lineno or stmt.lineno))

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visit_body(node.body)
    return spans


def _innermost(spans: list[tuple[int, int]], line: int) -> tuple[int, int] | None:
    best: tuple[int, int] | None = None
    for start, end in spans:
        if start <= line <= end and (best is None or end - start < best[1] - best[0]):
            best = (start, end)
    return best


def is_test_path(rel: str) -> bool:
    p = Path(rel)
    if p.suffix != ".py":
        return False
    name = p.name
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or any(part in ("tests", "test") for part in p.parts[:-1])
    )


def _default_python(root: Path) -> str:
    for candidate in (root / ".venv" / "bin" / "python", root / "venv" / "bin" / "python",
                      root / ".venv" / "Scripts" / "python.exe"):
        if candidate.exists():
            return str(candidate)
    return shutil.which("python") or shutil.which("python3") or sys.executable


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, AttributeError):
        proc.kill()


def serve(stdin=sys.stdin, stdout=sys.stdout) -> None:
    adapter = PytestAdapter()
    for raw in stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            _send(stdout, {"jsonrpc": "2.0", "id": None,
                           "error": {"code": -32700, "message": f"parse error: {exc}"}})
            continue
        req_id = msg.get("id")
        method = msg.get("method", "")
        handler = getattr(adapter, method, None) if not method.startswith("_") else None
        if handler is None:
            _send(stdout, {"jsonrpc": "2.0", "id": req_id,
                           "error": {"code": -32601, "message": f"unknown method {method!r}"}})
            continue
        try:
            result = handler(msg.get("params") or {})
            _send(stdout, {"jsonrpc": "2.0", "id": req_id, "result": result})
        except AdapterError as exc:
            _send(stdout, {"jsonrpc": "2.0", "id": req_id,
                           "error": {"code": exc.code, "message": str(exc)}})
        except Exception as exc:  # noqa: BLE001 - report every failure to the core
            _send(stdout, {"jsonrpc": "2.0", "id": req_id,
                           "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}})
        if method == "shutdown":
            break


def _send(stdout, payload: dict) -> None:
    stdout.write(json.dumps(payload) + "\n")
    stdout.flush()
