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

## Running planted bugs

- Bugs are applied only to temporary copies of the repository (`$TMPDIR/bugdrill-*`), which are deleted after the run. Your working tree is never modified, and nothing is committed or pushed.
- While tests run, outbound network connections are refused except to localhost and hosts you list in `allow_hosts`. In v0.1 this is enforced inside the Python test process (pytest plugin). Child processes and native extensions are not covered. **Container isolation (network namespace, CPU and memory limits) is planned for v0.2.**
- Each test run has a time limit derived from the baseline run, and its whole process group is killed on timeout.

## GitHub token

The action uses the job's `GITHUB_TOKEN` only to read the PR's comments and to create or update one comment. Grant `contents: read` and `pull-requests: write`. For PRs from forks the token is read-only, so the report goes to the job summary instead.

## Reporting a vulnerability

Please open a private security advisory on the repository (Security → Report a vulnerability) rather than a public issue.
