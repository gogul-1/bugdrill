# Security

## What leaves your machine or CI

Only when an AI provider is configured, and only to that provider:

| Sent | When |
|---|---|
| Full text of each changed source file that tests reach, with changed lines marked | once per run, to suggest bugs |
| The PR title and description | once per run |
| One planted bug, its source file, and up to two test files that reach it | once per surviving bug, to draft a proof test |

Before sending, bugdrill masks common secrets: private keys, Anthropic/OpenAI-style keys, GitHub tokens, AWS and Google keys, Slack tokens, JWTs, and quoted values assigned to names like `api_key`, `token`, `password`. Masking is best-effort pattern matching. Don't rely on it to protect secrets committed in source.

Nothing is sent to the bugdrill authors. There is no telemetry.

To check exactly what would be sent: `bugdrill run --dry-run`. To send nothing: `provider = "none"` or `--no-ai`. To keep code in-house, point `ai.base_url` at a self-hosted OpenAI-compatible model.

## Running the project's code

bugdrill runs your test suite, planted bugs and AI-written proof tests. In CI these may come from
a pull request written by anyone, so they are treated as untrusted:

- **No secrets in the tests' environment.** The processes that run tests never get AI keys,
  `GITHUB_TOKEN`/`GH_TOKEN`, the runner's `ACTIONS_*` tokens, or any variable whose name contains a
  word like `KEY`, `TOKEN`, `SECRET` or `PASSWORD`, or whose value looks like a known key format.
  If your tests need one (a test database password, say), list it in `pass_env`. AI keys and GitHub
  tokens can't be passed that way.
- **bugdrill's own memory is protected on Linux.** It marks its process non-dumpable, so a test
  can't read bugdrill's environment (holding the AI key) through `/proc`. In the GitHub Action,
  bugdrill replaces the step's shell (`exec`), so no shell holding the key stays behind either.
- **No GitHub token in the step that runs tests.** The Action looks up the pull request in an
  earlier step and posts the comment in a later one. Use `persist-credentials: false` on
  `actions/checkout` (as in the setup guide), so the token isn't left in `.git/config` either.
  The Action authenticates git only for its own fetch and push commands.
- **A pull request can't loosen its own run.** In GitHub Actions, `pass_env`, `allow_hosts`,
  `block_network`, `ai.base_url` and `ai.api_key_env` are read from the base branch's settings.
  A change to them on the PR branch is ignored and reported, so a PR can't send the AI key to its
  own server or hand secrets to its tests.
- Bugs are applied only to temporary copies of the repository (`$TMPDIR/bugdrill-*`), deleted after
  the run. Your working tree is never modified, and nothing is committed or pushed.
- Each test run has a time limit derived from the baseline run, and its whole process group is
  killed on timeout.

**Known limits.** There is no container yet:
- Outbound network is refused only inside the Python test process (a pytest plugin), which
  determined code can get around.
- Tests run as the same user as the rest of the job, so they can read files the job can read, and
  use its CPU and memory.
- Container isolation (no network, read-only source, resource limits) is planned.

Until then, for pull requests from people you don't trust, run bugdrill without AI keys, or only
after a maintainer has looked at the change. GitHub already withholds secrets from workflows
triggered by forks.

## Reporting a vulnerability

Please open a private security advisory on the repository (Security → Report a vulnerability) rather than a public issue.
