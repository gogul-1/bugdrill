# bugdrill-pytest

The pytest adapter for [bugdrill](https://github.com/gogul-1/bugdrill). It speaks the bugdrill adapter protocol (`docs/PROTOCOL.md`) over stdin/stdout and:

- records which tests run which changed lines, using a small standard-library pytest plugin (no `coverage` dependency)
- plants rule-based bugs in Python code with the `ast` module
- runs selected tests with outbound network blocked
- flags weakened tests: deleted tests, removed or loosened assertions, skips without an issue link, added retries

It is installed automatically with `bugdrill`.
