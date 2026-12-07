# Contributing

## Development

```bash
uv sync
uv run pytest -q
uv run ruff check .
uv run bugdrill demo
uv run python scripts/bench.py --rules-only
```

## Writing an adapter for another test framework

An adapter is any program that speaks the protocol in [docs/PROTOCOL.md](docs/PROTOCOL.md) over stdin/stdout. Write it in the framework's own language.

1. Implement `initialize`, `is_test_file`, `run_tests` and `shutdown`. That's enough for bugdrill to work (slowly: every planted bug runs the whole suite).
2. Add `coverage` (which tests reach which line) to make it fast, `rule_mutants` and `check_syntax` for rule-based bugs, `write_test` for proof tests, and `weakening` for weakened-test rules. Declare each in `capabilities`.
3. Add a case for your framework under `conformance/<framework>/` and make it pass.
4. Users enable it through `.bugdrill.toml`:

```toml
[adapters.vitest]
command = ["npx", "bugdrill-vitest"]
```

Python adapters can also register under the `bugdrill.adapters` entry-point group to be found automatically.
