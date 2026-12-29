# Changelog

## v0.3.1 (2026-12-29)

Security fix. **Upgrade if you run bugdrill on pull requests.**

- **Secrets no longer reach the tests.** Before this release the test processes inherited the
  whole environment, so code in a pull request could read the AI key and, in the GitHub Action,
  the job's GitHub token. Tests now run without AI keys, GitHub and runner tokens, or any
  secret-looking variable. Use `pass_env` for one your tests really need.
- On Linux, bugdrill's own process can no longer be read through `/proc` by the tests it starts.
  The Action runs bugdrill with `exec`, so no shell holding the key is left behind.
- The Action's test step has no GitHub token. The pull request is looked up in an earlier step,
  and git is authenticated only for the Action's own fetch and push.
- In GitHub Actions, `pass_env`, `allow_hosts`, `block_network`, `ai.base_url` and
  `ai.api_key_env` come from the base branch's settings, so a pull request can't redirect the AI
  key or loosen its own run.
- Setup guide: add `persist-credentials: false` to `actions/checkout`, so the token isn't stored
  in `.git/config`.
- `bugdrill demo` runs with the Python bugdrill is installed in, and exits with an error if it
  checked nothing. Before, a pip install without an activated environment printed "0 planted" and
  still reported success.
- A test and a CI job now check that the core and the pytest adapter have matching versions and
  install together with pip, the way the Action installs them.

## v0.3.0 (2026-12-11)

Fewer false alarms:

- **Realistic proofs only.** A proof test that relies on infinity, NaN or overflow-sized numbers
  no longer counts, unless the code handles such values itself. The AI is told to use inputs a real
  caller would pass, and to say so when a planted change makes no difference.
- **Stable proofs.** A proof must pass on the real code twice, not once.
- **Flaky tests are left out.** The tests that reach the change run a second time on the unchanged
  code; any that fail are named in the report and ignored.
- **Silence a finding** with a `bugdrill: ignore` comment on the line (or alone on the line above),
  or by adding the code shown under the finding to `ignore` in `.bugdrill.toml`. The footer counts
  silenced findings.
- Demo and benchmark AI answers re-recorded with the new instructions.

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
