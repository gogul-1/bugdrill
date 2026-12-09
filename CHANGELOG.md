# Changelog

## v0.1.1 (2026-12-09)

- Fix: a clean install (`uvx --from git+https://github.com/gogul-1/bugdrill bugdrill demo`) planted no
  bugs because pytest wasn't installed alongside the pytest adapter. The adapter now depends on pytest.
- The Anthropic and Gemini SDKs are installed by default, so every provider works without extras.
- New setup guide: [docs/SETUP.md](docs/SETUP.md).

## v0.1.0 (2026-12-09)

First preview: pytest adapter, AI-suggested and rule-based bugs with test-verified proofs,
weakened-test checks, any AI provider, GitHub Action. Use v0.1.1 instead.
