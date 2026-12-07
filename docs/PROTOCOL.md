# bugdrill adapter protocol (v0.1)

bugdrill's core engine knows nothing about any test framework. Everything framework-specific lives in an **adapter**: a separate process that the core starts and talks to over **stdin/stdout**, one JSON-RPC 2.0 message per line (the same idea as the Language Server Protocol).

An adapter can be written in any language. It only has to read requests from stdin and write responses to stdout. Logs go to stderr.

## Lifecycle

1. The core starts the adapter (`python -m bugdrill_pytest`, `npx bugdrill-vitest`, ...), **one process per worker**. Requests to a single process are sequential, so adapters never have to handle concurrency.
2. The core sends `initialize`. The adapter answers with its capabilities.
3. The core sends any number of requests.
4. The core sends `shutdown`, and the adapter exits.

## Messages

Every request: `{"jsonrpc": "2.0", "id": <int>, "method": "<name>", "params": {...}}`
Every response: `{"jsonrpc": "2.0", "id": <int>, "result": {...}}` or `{"jsonrpc": "2.0", "id": <int>, "error": {"code": <int>, "message": "..."}}`

All paths are relative to `root` and use forward slashes. Line numbers start at 1.

### `initialize`
params: `{"protocol_version": "0.1", "root": "/abs/workspace", "options": {...}}`
result:
```json
{
  "name": "bugdrill-pytest",
  "version": "0.1.0",
  "protocol_version": "0.1",
  "framework": "pytest",
  "language": "python",
  "file_patterns": ["*.py"],
  "capabilities": {
    "coverage_per_test": true,
    "rule_mutants": true,
    "syntax_check": true,
    "weakening_rules": true,
    "write_test": true
  }
}
```
The core adjusts to what an adapter declares. Without `coverage_per_test`, every planted bug runs the whole suite (slow but correct). Without `rule_mutants`, only AI-suggested bugs are used.

### `is_test_file`
params: `{"path": "tests/test_x.py"}` → result: `{"is_test": true}`

### `coverage`
Runs the test suite once on the unmodified code and records which tests execute which of the given lines.
params: `{"files": {"src/shop.py": [10, 11, 12]}, "timeout_s": 600}`
result:
```json
{"status": "passed", "duration_s": 3.2,
 "lines": {"src/shop.py": {"10": ["tests/test_shop.py::test_discount"], "11": []}}}
```
`status` is `passed`, `failed`, `error` or `timeout`. The core refuses to plant bugs if the baseline isn't `passed`. You can't measure whether tests catch bugs when they already fail.

### `rule_mutants`
params: `{"targets": {"src/shop.py": [10, 11, 12]}}`
result: `{"mutants": [Mutant, ...]}`

`Mutant`:
```json
{"file": "src/shop.py", "start_line": 10, "end_line": 11,
 "replacement": "    pass\n", "pattern": "remove-guard",
 "description": "Removed the check `if not user.is_admin: raise PermissionError(...)`"}
```
`replacement` replaces lines `start_line..end_line` (inclusive) completely and includes its own trailing newline.

### `check_syntax`
params: `{"file": "src/shop.py"}` (the file as it is now in the workspace) → result: `{"ok": true, "error": null}`

### `run_tests`
params: `{"tests": ["tests/test_shop.py::test_discount"] | null, "timeout_s": 60, "block_network": true, "allow_hosts": ["localhost"], "fail_fast": true}`
result: `{"status": "failed", "failed": ["tests/test_shop.py::test_discount"], "duration_s": 0.8, "output_tail": "..."}`

### `write_test`
Places a test file in the workspace so the core can run it.
params: `{"code": "...", "near_file": "src/shop.py", "name": "bugdrill_probe"}` → result: `{"path": "tests/test_bugdrill_probe.py", "tests": ["tests/test_bugdrill_probe.py::test_x"]}`

### `weakening`
Compares the old and new versions of changed test files.
params: `{"files": [{"path": "tests/test_shop.py", "old": "<content or null>", "new": "<content or null>"}]}`
result: `{"findings": [{"path": "...", "line": 12, "rule": "assertion-removed", "severity": "warning", "message": "..."}]}`

### `shutdown`
params: `{}` → result: `{}`, then the adapter exits.

## Versioning

`protocol_version` is `MAJOR.MINOR`. The core accepts any adapter with the same MAJOR version. New optional methods and capabilities only raise MINOR.

## Conformance

Every adapter must pass the shared conformance kit (`conformance/`): small sample projects with known weak tests, where the expected caught and missed bugs are fixed in advance.
