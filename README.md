# bugdrill

**AI code reviewers tell you the code looks right. bugdrill proves whether your tests would catch it when it's wrong.**

bugdrill runs on a pull request. It plants small, realistic bugs into the lines the PR changed (a removed permission check, an off-by-one, a skipped audit write) in a throwaway copy of your code, runs the tests that reach those lines, and reports which bugs your tests would not notice. For each one, it also suggests a test that *verifiably* fails on the bug and passes on your real code.

```
❌ shop/orders.py:40  Non-admin users can now give discounts.
   5 tests ran against this change and all still passed.
   Suggested test (verified: fails on the bug, passes on your code) ▸
```

> Status: **v0.1 preview.** pytest is supported today; Vitest and Playwright adapters are next on the [roadmap](#roadmap). Evaluated on seeded projects: see [docs/EVALS.md](docs/EVALS.md).

## Why

Code is now written faster than anyone can check it, often by an AI agent that also writes the tests. Green CI then proves very little: tests written alongside the code tend to share its blind spots, assert only that *something* came back, and get loosened or skipped when they're in the way.

A smoke detector that never beeps might mean there's no fire, or that the detector is broken. The only way to know is to make some smoke. bugdrill makes the smoke.

## The rule: the AI suggests, test runs decide

| Step | Done by | Trusted? |
|---|---|---|
| Suggest realistic bugs for this change | Fixed rules + an AI model | No, only a guess |
| Plant the bug in a throwaway copy, run the tests that reach it | Code | Yes, the bug is caught or it isn't |
| Show a bug only if it really changes behaviour | Code: a test must tell the two versions apart | Yes, unproven bugs are never reported as misses |
| Suggest a test that would catch it | AI | No, only a draft |
| Keep that test only if it **fails on the bug and passes on your code** | Code | Yes, otherwise it's thrown away |

So even when the same model wrote the code and reviewed it, bugdrill's result does not depend on any model's judgment. It depends on what happens when the tests run.

## Quick start

### See it work (1 minute, no API key)

```bash
uvx --from git+https://github.com/gogul-1/bugdrill bugdrill demo
```

This builds a small order service whose PR adds discounts and refunds, written by an AI agent together with its own tests. All tests pass. bugdrill then shows which real bugs those tests would miss, using saved AI responses so it needs no key and costs nothing.

### On your pull requests (GitHub Actions)

```yaml
# .github/workflows/bugdrill.yml
name: bugdrill
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  bugdrill:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt   # whatever your tests need
      - uses: gogul-1/bugdrill@v0.1.0
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}   # or ANTHROPIC_API_KEY; optional: without a key, rule-based bugs only
```

bugdrill runs **in your CI, on your runners, with your API key**. Nothing is sent to us. It posts one comment per PR and updates it on every push. It **never blocks a merge** in v0.1, and if bugdrill itself fails (provider down, time budget hit), the check says "skipped" and your PR carries on.

### Locally

```bash
uvx --from git+https://github.com/gogul-1/bugdrill bugdrill run            # compare with origin/main or main
uvx --from git+https://github.com/gogul-1/bugdrill bugdrill run --base dev --budget 20 --format markdown
uvx --from git+https://github.com/gogul-1/bugdrill bugdrill run --dry-run  # show what would be sent to the AI
```

Run it from your project's environment, so the adapter can use your project's Python and installed dependencies (it picks up `.venv/` automatically).

## What a report contains

- **❌ Bugs your tests would not notice:** proven misses, each with the exact change and a verified suggested test.
- **🕳️ Changed code that no test runs:** detected directly from per-test line tracing. No bug needs planting to show that.
- **⚠️ Test changes in this PR:** deleted tests, removed or loosened assertions (`== 42` → truthy), skips without a linked issue, added retries. A skip that links an issue (`reason="#123"`) is listed as info, not flagged.
- **✅ Bugs your tests caught** and **❔ unconfirmed** ones (collapsed): survivors bugdrill could not prove matter. They are never counted as misses.

## How it works

1. **Read the change.** `git diff` against the merge base gives the changed lines. The PR title and body give the intent.
2. **Baseline run.** The tests run once on the real code while a tiny standard-library pytest plugin records which test executes which changed line. If the baseline fails, bugdrill stops: you can't measure whether tests catch bugs when they already fail.
3. **Candidate bugs.** Fixed rules (from a catalog of patterns seen in real fix commits) plus AI ideas written around the PR's intent. Only lines that changed *and* that tests reach are eligible.
4. **Budget and risk.** About 10 bugs per PR by default, chosen riskiest-first (permission checks, money, limits, error handling, writes) and spread across lines. AI spend is capped per run.
5. **Plant and run.** Each worker owns a throwaway copy of the repo. A bug is applied, syntax-checked, and only the tests that reach that line are run, with outbound network blocked. The original file is restored afterwards.
6. **Prove survivors.** For a bug that no test noticed, the AI drafts a test. It is run on the real code (must pass) and on the bugged copy (must fail). Only then is the bug reported as a miss.

## Architecture: one core, many adapters

The core is framework-neutral. Each framework is an **adapter**: a separate process the core talks to over stdin/stdout with a small versioned JSON-RPC protocol, like the Language Server Protocol ([docs/PROTOCOL.md](docs/PROTOCOL.md)).

- Adapters are written in their framework's own language (the Vitest adapter will be TypeScript) and ship as their own packages.
- Adapters declare capabilities (per-test coverage, rule bugs, syntax check, weakened-test rules), and the core adjusts. A minimal adapter still works by running the whole suite per bug.
- Every adapter must pass the shared conformance kit (`conformance/`), which doubles as the public benchmark.

```
bugdrill (core, Python)
 ├─ git diff · risk ranking · budget · AI layer · proof step · reports · GitHub comment
 └─ JSON-RPC over stdio ──► bugdrill-pytest   (Python, ships today)
                        ──► bugdrill-vitest   (TypeScript, next)
                        ──► bugdrill-playwright (TypeScript, runs only the browser tests that reach a line)
```

## Configuration

Optional `.bugdrill.toml` (or `[tool.bugdrill]` in `pyproject.toml`):

```toml
budget = 10                 # bugs planted per run
workers = 4
block_network = true        # tests can't reach the internet while bugs are planted
allow_hosts = ["db"]        # except these hosts (e.g. a service container)
exclude = ["migrations/*"]  # never plant bugs here

[ai]
provider = "gemini"         # default: whichever key is set (ANTHROPIC_API_KEY, then GEMINI_API_KEY)
# model = "..."            # default: the provider's recommended model
max_cost_usd = 0.50         # hard cap per run
# base_url = "http://localhost:8000/v1"   # openai-compatible / self-hosted model

[adapters.pytest]
options = { pytest_args = ["-p", "no:xdist"] }
```

## Security

- Only the changed files' contents, the planted bug, and up to two related test files are sent to the AI provider you choose. Secrets are masked first. No telemetry.
- Use a self-hosted model through any OpenAI-compatible endpoint to keep code in-house, or `provider = "none"` to send nothing at all.
- Bugs are planted only in temporary copies. Your working tree is never modified, and nothing is committed or pushed.
- The action needs `contents: read` and `pull-requests: write` (to comment), nothing else.

Details and current limits: [SECURITY.md](SECURITY.md).

## Evals

[docs/EVALS.md](docs/EVALS.md) is generated by `scripts/bench.py` on seeded projects with known weak spots and known well-tested code. It reports weak spots flagged and proven, false alarms, weakened-test rules found, consistency across repeated runs, time and AI cost, including the cases where bugdrill falls short.

## Roadmap

- **v0.2:** Vitest adapter (TypeScript); before/after proof for weakened tests (old tests caught 8/10, new tests 5/10); opt-in merge blocking; container isolation; real-bug benchmark (BugsInPy) and comparisons with mutmut, a top model in a simple tool loop, and an AI reviewer's opinion.
- **v0.3:** Playwright adapter, which runs only the browser tests that reach a changed line; Jest; a fallback that runs any test command.
- **Later:** JUnit and Go adapters, and a hosted GitHub App with trend dashboards.

## License

MIT
