# Changelog

## v0.2.1 (2026-12-10)

- A manual run ("Run workflow" on a branch, `workflow_dispatch`) finds the branch's open pull request,
  compares with its base and comments on it, the same as a push.

## v0.2.0 (2026-12-10)

- **Dashboard.** `bugdrill dashboard` builds one self-contained HTML page from saved reports: pull
  requests checked, catch rate over time, the weakest tests (they run the changed code yet let a
  proven bug through), files to look at, every missed bug with its diff and verified proposed test,
  and weakened tests. With `history: true` the GitHub Action keeps reports on a `bugdrill-history`
  branch of your repository and rebuilds the page there, ready for GitHub Pages.
- **Runs on pushes too.** With `on: push`, bugdrill finds the open pull request for the branch,
  compares with its base and comments on it.
- Reports now record the pull request, author, commit and CI run, and the names of the tests that
  ran each planted bug.
- New action inputs: `history`, `dashboard-url` (linked from every PR comment).

## v0.1.1 (2026-12-09)

- Fix: a clean install (`uvx --from git+https://github.com/gogul-1/bugdrill bugdrill demo`) planted no
  bugs because pytest wasn't installed alongside the pytest adapter. The adapter now depends on pytest.
- The Anthropic and Gemini SDKs are installed by default, so every provider works without extras.
- New setup guide: [docs/SETUP.md](docs/SETUP.md).

## v0.1.0 (2026-12-09)

First preview: pytest adapter, AI-suggested and rule-based bugs with test-verified proofs,
weakened-test checks, any AI provider, GitHub Action. Use v0.1.1 instead.
