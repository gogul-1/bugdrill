"""pytest plugin loaded by the bugdrill pytest adapter inside the project's own Python.

It is controlled entirely by environment variables, so it does nothing unless bugdrill
starts pytest:

- BUGDRILL_RESULTS: path; write {"<nodeid>": "passed"|"failed"|"skipped"} as JSON.
- BUGDRILL_TRACE_FILES: JSON list of absolute file paths whose executed lines we record per test.
- BUGDRILL_TRACE_OUT: path; write {"<abs file>": {"<line>": ["<nodeid>", ...]}} as JSON.
- BUGDRILL_BLOCK_NETWORK: "1" to refuse outbound connections except to allowed hosts.
- BUGDRILL_ALLOW_HOSTS: comma-separated hosts allowed when the network is blocked.

Only the standard library is used, so the plugin works in any project environment.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading

_results: dict[str, str] = {}
_trace_files: set[str] = set()
_trace: dict[str, dict[int, set[str]]] = {}
_current: list[str | None] = [None]


# ---------------------------------------------------------------- network guard

_LOCAL = {"localhost", "127.0.0.1", "::1", "0.0.0.0", ""}


def _install_network_guard() -> None:
    allowed = set(_LOCAL)
    extra = os.environ.get("BUGDRILL_ALLOW_HOSTS", "")
    allowed.update(h.strip() for h in extra.split(",") if h.strip())

    def _host_of(address: object) -> str | None:
        if isinstance(address, tuple) and address:
            return str(address[0])
        return None  # unix sockets and others are local

    def _check(address: object) -> None:
        host = _host_of(address)
        if host is not None and host not in allowed:
            raise OSError(
                f"bugdrill: network access to {host!r} is blocked while planted bugs run. "
                "Allow it with `allow_hosts` in .bugdrill.toml if a test needs it."
            )

    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def connect(self: socket.socket, address: object) -> None:  # type: ignore[override]
        _check(address)
        return original_connect(self, address)  # type: ignore[arg-type]

    def connect_ex(self: socket.socket, address: object) -> int:  # type: ignore[override]
        _check(address)
        return original_connect_ex(self, address)  # type: ignore[arg-type]

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]


# ---------------------------------------------------------------- line tracing


def _tracer(frame, event, arg):  # noqa: ANN001, ANN202
    if event != "call":
        return None
    filename = frame.f_code.co_filename
    if filename not in _trace_files:
        return None
    return _local_tracer


def _local_tracer(frame, event, arg):  # noqa: ANN001, ANN202
    if event == "line":
        nodeid = _current[0]
        if nodeid is not None:
            lines = _trace.setdefault(frame.f_code.co_filename, {})
            lines.setdefault(frame.f_lineno, set()).add(nodeid)
    return _local_tracer


# ---------------------------------------------------------------- pytest hooks


def pytest_configure(config):  # noqa: ANN001, ANN201
    if os.environ.get("BUGDRILL_BLOCK_NETWORK") == "1":
        _install_network_guard()
    raw = os.environ.get("BUGDRILL_TRACE_FILES")
    if raw:
        _trace_files.update(os.path.realpath(p) for p in json.loads(raw))
        _trace_files.update(json.loads(raw))
        sys.settrace(_tracer)
        threading.settrace(_tracer)


def pytest_runtest_protocol(item, nextitem):  # noqa: ANN001, ANN201
    _current[0] = item.nodeid
    return None


def pytest_runtest_logreport(report):  # noqa: ANN001, ANN201
    previous = _results.get(report.nodeid)
    if report.failed:
        _results[report.nodeid] = "failed"
    elif report.skipped and previous is None:
        _results[report.nodeid] = "skipped"
    elif report.when == "call" and report.passed and previous != "failed":
        _results[report.nodeid] = "passed"


def pytest_collectreport(report):  # noqa: ANN001, ANN201
    if report.failed:
        _results[report.nodeid or "<collection>"] = "failed"


def pytest_unconfigure(config):  # noqa: ANN001, ANN201
    if _trace_files:
        sys.settrace(None)
        threading.settrace(None)  # type: ignore[arg-type]
    out = os.environ.get("BUGDRILL_RESULTS")
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(_results, fh)
    trace_out = os.environ.get("BUGDRILL_TRACE_OUT")
    if trace_out:
        data = {
            f: {str(line): sorted(ids) for line, ids in lines.items()}
            for f, lines in _trace.items()
        }
        with open(trace_out, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
