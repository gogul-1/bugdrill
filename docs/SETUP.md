# Setting up bugdrill

bugdrill checks whether your tests would catch a real bug in the code a pull request changed.
This guide covers the three ways to run it, choosing an AI key, configuration, and fixes for
common problems.

- [What you need](#what-you-need)
- [1. Try the demo (no setup, no key)](#1-try-the-demo-no-setup-no-key)
- [2. Run it on your own project](#2-run-it-on-your-own-project)
- [3. Run it on every pull request (GitHub Actions)](#3-run-it-on-every-pull-request-github-actions)
- [4. The dashboard](#4-the-dashboard)
- [Choosing an AI key](#choosing-an-ai-key)
- [Configuration](#configuration)
- [Reading the report](#reading-the-report)
- [Troubleshooting](#troubleshooting)
- [Privacy and cost](#privacy-and-cost)

## What you need

- **Python 3.11 or newer** and **[uv](https://docs.astral.sh/uv/getting-started/installation/)**
  (`curl -LsSf https://astral.sh/uv/install.sh | sh`). `uvx` comes with uv and runs bugdrill
  without installing anything permanently.
- A **git** repository whose tests use **pytest** (Vitest and Playwright are on the roadmap).
- An **AI key** is optional. Without one, bugdrill still plants rule-based bugs and finds
  untested code and weakened tests, but it can't *prove* misses with a verified test.

## 1. Try the demo (no setup, no key)

```bash
uvx --from git+https://github.com/gogul-1/bugdrill bugdrill demo
```

It builds a small order service whose PR adds discounts and refunds, with tests written alongside
the code. All tests pass. bugdrill then shows the bugs those tests miss, each with a suggested test
that fails on the bug and passes on the real code. It replays saved AI answers, so it costs nothing.

- `--keep` keeps the demo project and the Markdown PR comment so you can look at them.
- `--live` uses your own AI key instead of the saved answers.

## 2. Run it on your own project

bugdrill compares your current branch with its base branch and checks the lines you changed.

```bash
cd your-project
git checkout your-feature-branch
```

Make sure the project's tests run, using the same Python environment bugdrill will use. bugdrill
picks up `.venv/` (or `venv/`) in the project automatically, and otherwise uses the `python` on
your `PATH`:

```bash
python -m pytest -q
```

Then run bugdrill:

```bash
uvx --from git+https://github.com/gogul-1/bugdrill bugdrill run
```

Common options:

| Option | What it does |
|---|---|
| `--base dev` | Compare with `dev` instead of `origin/main` / `main` |
| `--budget 20` | Plant up to 20 bugs (default 10) |
| `--format markdown --output report.md` | Save the PR-comment version of the report |
| `--format json --output report.json` | Machine-readable results |
| `--no-ai` | Rule-based bugs only; nothing is sent to any AI provider |
| `--dry-run` | Print exactly what would be sent to the AI, without sending it |
| `--provider groq --model <name>` | Choose the provider and model for this run |
| `-v` | Show each planted bug as it runs |

To pin a version, use `git+https://github.com/gogul-1/bugdrill@v0.3.1`.

**Install it permanently instead (optional):**

```bash
uv tool install git+https://github.com/gogul-1/bugdrill
```

Then just run `bugdrill run`.

## 3. Run it on every pull request (GitHub Actions)

**Step 1.** Add your AI key as a repository secret: **Settings → Secrets and variables → Actions →
New repository secret**. Name it after your provider, for example `GEMINI_API_KEY` (see
[Choosing an AI key](#choosing-an-ai-key)). You can skip this to run without AI.

**Step 2.** Add `.github/workflows/bugdrill.yml`:

```yaml
name: bugdrill
on: pull_request

permissions:
  contents: read
  pull-requests: write   # to post the report as a PR comment

jobs:
  bugdrill:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0               # bugdrill needs the base branch to find what changed
          persist-credentials: false   # keep the job token out of .git/config, away from tests

      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      # Install whatever your tests need, exactly as in your normal CI:
      - run: pip install -r requirements.txt pytest

      - uses: gogul-1/bugdrill@v0.3.1
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

**Step 3.** Open a pull request. bugdrill posts one comment and updates it on every push. The
report also appears in the job summary.

Action inputs (all optional):

| Input | Default | Meaning |
|---|---|---|
| `budget` | `10` | Bugs planted per PR |
| `workers` | `4` | Parallel copies of the repo |
| `provider` | `auto` | AI provider; `auto` uses the first key it finds |
| `model` | provider's default | Model name |
| `comment` | `true` | Post a PR comment (the job summary always gets the report) |
| `history` | `false` | Save each report and rebuild the [dashboard](#4-the-dashboard) on the `bugdrill-history` branch |
| `dashboard-url` | | Link to your dashboard, shown in every PR comment |

Outputs: `caught` and `missed` (numbers), if you want to use them in later steps.

**Running on pushes instead.** If you'd rather run bugdrill when a branch is pushed (for example
because your CI already runs on `push`), use `on: push` with `branches-ignore: [main]`. bugdrill
finds the open pull request for the branch, compares with that PR's base, and comments on it.
Use one trigger or the other, not both, or each push is checked twice. Adding `workflow_dispatch:`
also lets you run it by hand from the **Actions** tab on any branch with an open pull request.

bugdrill **never fails your build**. If it can't finish (no key, provider down, limits
hit, tests failing on the base code), the report says "skipped" and your PR carries on.

> **Pull requests from forks:** GitHub doesn't give secrets or comment permission to workflows
> triggered by forks. bugdrill then runs without AI and writes the report to the job summary only.

## 4. The dashboard

One page for the whole repository: how many pull requests were checked, how many planted bugs the
tests caught, which tests run the changed code yet let a proven bug through, which files need
attention, every missed bug with its diff, the verified test bugdrill proposes for it, and every
weakened test. It's a single HTML file with the data built in: no server, no login, nothing loaded
from the internet.

**In GitHub Actions.** Give the job write access and turn on history:

```yaml
permissions:
  contents: write        # to save reports on the bugdrill-history branch
  pull-requests: write

# ...
      - uses: gogul-1/bugdrill@v0.3.1
        with:
          history: true
          dashboard-url: https://YOUR-NAME.github.io/YOUR-REPO/   # optional: linked from every PR comment
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

Each run saves its report to `reports/` on a `bugdrill-history` branch in your own repository and
rebuilds `index.html` there. To view it in the browser, go to **Settings → Pages**, choose **Deploy
from a branch**, and pick `bugdrill-history` / `(root)`. It's then at
`https://YOUR-NAME.github.io/YOUR-REPO/`.

> GitHub Pages is free for public repositories. For a private repository on a plan without Pages,
> build the page on your own machine instead (below). The history branch is as private as the repo.

**On your machine,** from a clone of the repository:

```bash
bugdrill dashboard --open
```

This reads the `bugdrill-history` branch and writes `bugdrill-dashboard.html`. To build one from your
own runs instead, keep each report and point at the folder:

```bash
bugdrill run --json-output runs/latest.json
bugdrill dashboard --history reports --add runs/latest.json --open
```

## Choosing an AI key

Set **one** of these (in your shell, in a `.env` file in the project, or as a GitHub secret). bugdrill
uses the first one it finds, in this order:

| Key | Provider | Model used |
|---|---|---|
| `ANTHROPIC_API_KEY` | Anthropic | `claude-opus-5-5`, falls back to `claude-sonnet-5-5` |
| `GEMINI_API_KEY` or `GOOGLE_API_KEY` | Google Gemini | `gemini-4-hydrogen`, falls back to `gemini-3.8-flash`, `gemini-3.5-flash` |
| `OPENAI_API_KEY` | OpenAI | set `BUGDRILL_MODEL` |
| `OPENROUTER_API_KEY` | OpenRouter (hundreds of models) | set `BUGDRILL_MODEL` |
| `GROQ_API_KEY` | Groq | set `BUGDRILL_MODEL` |
| `DEEPSEEK_API_KEY` | DeepSeek | set `BUGDRILL_MODEL` |
| `MISTRAL_API_KEY` | Mistral | set `BUGDRILL_MODEL` |
| `XAI_API_KEY` | xAI | set `BUGDRILL_MODEL` |
| `TOGETHER_API_KEY` | Together | set `BUGDRILL_MODEL` |
| `FIREWORKS_API_KEY` | Fireworks | set `BUGDRILL_MODEL` |

If you set a key but no model for one of the services marked "set `BUGDRILL_MODEL`", bugdrill
lists the models your key can use and tells you to choose one.

**Your own or a local model** (Ollama, vLLM, LM Studio, a company gateway, anything that speaks the
OpenAI `/chat/completions` API):

```bash
export BUGDRILL_BASE_URL=http://localhost:11434/v1   # Ollama
export BUGDRILL_MODEL=your-model-name                # any model the server has
export BUGDRILL_API_KEY=...                          # only if your server needs one
```

These overrides work with every provider: `BUGDRILL_PROVIDER`, `BUGDRILL_MODEL`,
`BUGDRILL_BASE_URL`, `BUGDRILL_API_KEY`.

**Which model?** A stronger model suggests better bugs and writes better proof tests, so more gaps
get proven. A weaker model finds fewer, but it can't invent one: a miss is only reported when a test
proves it.

**Free-tier keys** work. bugdrill slows down when the provider says you're over the per-minute
limit, and if the key's limit is used up it turns AI off for that run and finishes with
rule-based bugs, rather than hanging your CI.

## Configuration

Everything is optional. Put a `.bugdrill.toml` in the repo root (or `[tool.bugdrill]` in
`pyproject.toml`):

```toml
base = "main"               # branch to compare with
budget = 10                 # bugs planted per run
workers = 4                 # parallel copies of the repo
block_network = true        # tests can't reach the internet while bugs are planted
allow_hosts = ["db"]        # except these hosts (e.g. a database service container)
exclude = ["migrations/*"]  # never plant bugs in these files
ignore = ["3f9c2a71be"]     # findings marked "not useful" (the code shown under each one)
flaky_check = true          # re-run the tests once and leave out any that flip
pass_env = ["DB_PASSWORD"]  # secret-looking env vars your tests need (AI keys and GitHub tokens never pass)

[ai]
provider = "auto"           # or anthropic, gemini, openai, openrouter, groq, ..., none
# model = "..."             # default: the provider's recommended model
# fallback_models = ["..."] # tried in order when the model is down
max_cost_usd = 0.50         # spend cap per run (models with a known price)
max_tokens = 400000         # token cap per run (every model)
concurrency = 8             # AI requests at once (lowered automatically on rate limits)
quota_wait_s = 180          # most time to wait on rate limits before turning AI off
# price_per_mtok = [1.0, 4.0]  # USD per million tokens in/out, to track cost for any model

[adapters.pytest]
options = { pytest_args = ["-p", "no:xdist"] }   # extra pytest arguments
```

## Reading the report

| Mark | Meaning | What to do |
|---|---|---|
| ❌ | A bug your tests would **not** catch, proven by a test that fails on the bug and passes on your code | Add the suggested test (or your own) |
| 🕳️ | Changed lines that **no test runs** at all | Add a test that reaches them |
| ⚠️ | A test this PR **weakened**: deleted, skipped without an issue link, assertion removed or loosened, retries added | Check it was intended; link an issue in the skip reason |
| ✅ | Bugs your tests caught | Nothing |
| ❔ | Survivors bugdrill couldn't prove matter | Not counted as misses; look if you're curious |

### How bugdrill avoids false alarms

- **A miss needs a proof.** A planted bug is reported as missed only when a test exists that
  passes on your code, fails on the bugged copy, and passes on your code again when re-run.
- **Realistic inputs only.** A proof that relies on infinity, NaN or overflow-sized numbers is
  thrown out, unless your code handles such values itself. Planted changes that make no difference
  for real inputs stay ❔ and are never counted as misses.
- **Flaky tests are left out.** Before planting anything, bugdrill runs the tests that reach your
  change a second time. Any that fail on the unchanged code are named in the report and ignored,
  so they can't "catch" or "miss" anything.

### Silencing a finding

If a finding isn't useful, silence it in either of two ways:

- **In the code:** put a `bugdrill: ignore` comment on the line, or alone on the line above it.
  bugdrill then never plants bugs there. On a test line, it hides that weakened-test warning.
  ```python
  if retries > 10:  # bugdrill: ignore  (any limit works here)
  ```
- **In the config:** every missed bug in the PR comment shows a short code. Add it to `ignore`
  in `.bugdrill.toml`. The code depends on what the change is, not its line number, so it keeps
  working when the file is edited above it.

The PR comment footer counts silenced findings, so nothing disappears without a trace.

## Troubleshooting

| Message | Cause and fix |
|---|---|
| `Skipped: The pytest tests don't pass on the unmodified code` | Fix the failing tests first. bugdrill needs a green baseline to measure anything. |
| `pytest isn't installed in the project's Python` | Install your test dependencies into `.venv/`, or activate the environment before running. |
| `No changes to check.` | Your branch has no changes compared with the base. Check `--base`, and in CI use `fetch-depth: 0`. |
| `Tests ran but never executed the changed lines` | Your package is imported from somewhere else (for example an editable install of another checkout). Run from the repo, or install it from this checkout. |
| `AI is off (no API key found)` | No key was found. Set one (see above), or ignore this to run rule-based only. |
| `AI turned off for the rest of this run: ...quota...` | Your key hit its provider's limit. Results still include rule-based bugs; upgrade the plan or try again later. |
| `choose a model for groq: set BUGDRILL_MODEL` | That service needs a model name; the message lists the ones your key can use. |
| A lot of `❔ unconfirmed` and no `❌` | Usually no AI key. With a key, bugdrill writes proof tests for these. |

## Privacy and cost

- bugdrill runs on **your** machine or **your** CI runners with **your** key. Nothing is sent to
  bugdrill's authors. No telemetry.
- Only the changed files, the planted bug, and up to two related test files go to the AI provider
  you chose. Secrets are masked first. `--dry-run` shows exactly what would be sent.
- `provider = "none"` (or `--no-ai`) sends nothing at all. A local model keeps everything in-house.
- Bugs are planted only in temporary copies. Your working tree is never modified.
- A typical PR uses 10 to 20 AI requests and a few tens of thousands of tokens. Spend is capped per
  run.

More detail: [SECURITY.md](../SECURITY.md).
