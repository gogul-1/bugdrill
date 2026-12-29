# bugdrill

**AI code reviewers tell you the code looks right. bugdrill proves whether your tests would catch it when it's wrong.**

bugdrill runs on a pull request. It plants small, realistic bugs into the lines the PR changed (a removed permission check, an off-by-one, a skipped audit write) in a throwaway copy of your code, runs the tests that reach those lines, and reports which bugs your tests would not notice. For each one, it also suggests a test that *verifiably* fails on the bug and passes on your real code.

```
❌ shop/orders.py:40  Non-admin users can now give discounts.
   5 tests ran against this change and all still passed.
   Suggested test (verified: fails on the bug, passes on your code) ▸
```

> Status: **v0.3 preview.** Python with pytest is supported today; TypeScript (Vitest) is next on the [roadmap](#roadmap). On seeded projects with known weak spots, it flagged **12/12**, proved **10/12** with a verified test, and raised **0 false alarms** on well-tested code ([evals](docs/EVALS.md), reproducible with no key).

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

**Full setup guide, every AI provider, configuration and troubleshooting: [docs/SETUP.md](docs/SETUP.md).**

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
          persist-credentials: false   # keep the job token out of .git/config, away from tests
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt pytest   # whatever your tests need
      - uses: gogul-1/bugdrill@v0.3.1
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}   # or any key from "AI providers" below; optional
```

bugdrill runs **in your CI, on your runners, with your API key**. Nothing is sent to us. It posts one comment per PR and updates it on every push. It **never blocks a merge**, and if bugdrill itself fails, the check says "skipped" and your PR carries on. If the AI provider is down or out of quota, it finishes with rule-based bugs only. There is no overall time limit yet, so set `timeout-minutes` on the job: a slow provider can add several minutes.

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

## Dashboard

Turn on `history: true` in the action and bugdrill keeps every report on a `bugdrill-history` branch of
your repository, with a dashboard beside them: pull requests checked, how many planted bugs the tests
caught, the **weakest tests** (they run the changed code yet let a proven bug through), files to look
at, every missed bug with its **verified proposed test**, and every weakened test. It's one static
HTML file: serve it with GitHub Pages, or run `bugdrill dashboard --open` on your machine. No server, and
nothing leaves your repository. Setup: [docs/SETUP.md](docs/SETUP.md#4-the-dashboard).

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

## AI providers: bring any key

bugdrill works with the key you already have. Set one of these and it is picked up automatically
(locally, a `.env` file in the repo works too; it is never committed):

| Key | Provider | Default model |
|---|---|---|
| `ANTHROPIC_API_KEY` | Anthropic | `claude-opus-5-5` (falls back to `claude-sonnet-5-5`) |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | Google Gemini | `gemini-4-hydrogen` (falls back to `gemini-3.8-flash`, `gemini-3.5-flash`) |
| `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `DEEPSEEK_API_KEY`, `MISTRAL_API_KEY`, `XAI_API_KEY`, `TOGETHER_API_KEY`, `FIREWORKS_API_KEY` | that service | your choice: set `BUGDRILL_MODEL` (if missing, bugdrill lists the models your key can use) |
| none, local server | Ollama, vLLM, LM Studio, any gateway | `BUGDRILL_BASE_URL=http://localhost:11434/v1` + `BUGDRILL_MODEL` |

Overrides that work with every provider: `BUGDRILL_PROVIDER`, `BUGDRILL_MODEL`, `BUGDRILL_BASE_URL`
(`BUGDRILL_API_KEY` for a custom endpoint). If a model is overloaded or retired, bugdrill retries and
then moves to the next fallback model. Spend is capped per run in dollars (known prices) and in tokens
(always). Whatever the model, a bug only counts as missed once a test *proves* it, so a weaker model
finds fewer gaps but never invents one.

## Configuration

Optional `.bugdrill.toml` (or `[tool.bugdrill]` in `pyproject.toml`):

```toml
budget = 10                 # bugs planted per run
workers = 4
block_network = true        # tests can't reach the internet while bugs are planted
allow_hosts = ["db"]        # except these hosts (e.g. a service container)
exclude = ["migrations/*"]  # never plant bugs here

[ai]
provider = "auto"           # default: the first API key found (see the table above)
# model = "..."             # default: the provider's recommended model
# fallback_models = ["..."] # tried in order when the model is down
max_cost_usd = 0.50         # hard cap per run (models with a known price)
max_tokens = 400000         # hard cap per run (every model)
# price_per_mtok = [1.0, 4.0]             # USD in/out per million tokens, to track cost for any model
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

**Works today:** Python projects tested with pytest, as a GitHub Action or on the command line.

**Next, not built yet:**

- Trials on real open-source projects and real past bugs, with the results published.
- TypeScript projects tested with Vitest.
- Container isolation for test runs.

**Later:** Playwright, Jest, JUnit and Go adapters; opt-in merge blocking.

## License

MIT
