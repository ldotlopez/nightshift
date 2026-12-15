# Night Shift

[![CI](https://github.com/ldotlopez/nightshift/actions/workflows/ci.yml/badge.svg)](https://github.com/ldotlopez/nightshift/actions/workflows/ci.yml)
[![Release](https://github.com/ldotlopez/nightshift/actions/workflows/release.yml/badge.svg)](https://github.com/ldotlopez/nightshift/actions/workflows/release.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

An overnight multi-agent shift with Claude Code: every night it picks an open issue from a GitHub repo, implements it, reviews it and opens a pull request for you to review in the morning.

Proof of concept: one Python script, no configuration beyond the target repo and two tokens. One installation serves many repos: each run gets a repo and the token file for it.

## How it works

| Step | Agent | Model | What it does |
|---|---|---|---|
| 1 | Reader | Haiku | Lists open issues as compact JSON Lines |
| 2 | Coordinator | Opus | Picks tonight's task (groups dependent issues) |
| 3 | Architect | Opus | Writes a concrete implementation plan |
| 4 | Implementer | Sonnet | Implements and commits; keeps its session (`--resume`) |
| 5 | Reviewer | Opus | Reviews from a fresh context; up to 2 fix rounds with the Implementer |
| 6 | Coordinator | Opus | Writes the PR; the script opens it (`Closes #n`). If not approved, as a **draft** |

Before any agent runs, a **preflight** checks everything that does not need AI, so a broken setup costs no tokens: `claude` is installed, the repo and its issues are readable, the clone works and the token can push (`git push --dry-run`, which writes nothing). Issue and PR write access cannot be tested without side effects, so make sure the token has them. Run only the preflight with `--check`.

Each agent is a `claude -p` subprocess. Everything happens in a fresh clone inside a temporary directory that is removed after a successful run. If a shift fails, the directory is kept (path in the log) so the work can be recovered; `--keep` keeps it always.

### What you get in the PR

- The Coordinator's description: what changed and why, decisions, risks and open questions, what to check or test by hand.
- Collapsible history of every Reviewer round and the Architect's plan.
- The last Reviewer's notes as inline comments on the affected lines (a *comment* review). If GitHub rejects a line, they are posted as a plain comment.
- Cost per agent.
- If the Reviewer did not approve after 2 fix rounds, the PR is opened as a **draft** with a warning on top.

### PRs are never merged automatically

Final review and merge are yours. To enforce it:

- Every agent gets, via `--append-system-prompt`, a rule forbidding merging, enabling auto-merge, approving PRs or pushing to the base branch.
- The PR is created by the script with `gh pr create`, not by an agent.
- At the end the script checks that the PR is still open with auto-merge off (it disables it if found on) and that the base branch did not change during the shift. Otherwise it exits with an error.

For a hard block, add a ruleset on the target repo's base branch requiring an approving review: the token cannot approve its own PRs.

### Writing issues for Night Shift

The Reader passes the Coordinator a compact list (number, title, labels, dependencies, short summary). Issues work best when they are small, self-contained and say what "done" means. Declare dependencies in the body (`Depends on #12`) so related issues get grouped.

## Running with Docker (recommended)

```bash
mkdir -p /opt/stacks/nightshift && cd /opt/stacks/nightshift
# copy compose.yaml and .env.example here
cp .env.example .env && chmod 600 .env   # Claude token and PUID/PGID
install -d -m 700 tokens                 # one GitHub token file per repo, see below
docker compose pull                      # or: docker compose build
docker compose run --rm nightshift owner/repo --gh-token-file /tokens/repo --check   # preflight only
docker compose run --rm nightshift owner/repo --gh-token-file /tokens/repo
```

`./tokens` is mounted read-only at `/tokens`. Each file holds one fine-grained token (see [GitHub token](#github-token)) and must be readable by `PUID`, e.g. `chown -R $PUID:$PGID tokens && chmod 600 tokens/*`. The run warns if a token file is readable by other users.

Host crontab, one line per repo, each with its own token:

```cron
0 2 * * * cd /opt/stacks/nightshift && docker compose run --rm nightshift ldotlopez/nightshift --gh-token-file /tokens/nightshift
0 3 * * * cd /opt/stacks/nightshift && docker compose run --rm nightshift ldotlopez/foghike    --gh-token-file /tokens/foghike
```

Stagger the hours: all runs share the same Claude subscription limits.

Logs go to the host journal through the `journald` logging driver (`journalctl -t nightshift`), and stdout only contains the PR URL. This requires systemd-journald on the host; without it `docker compose run` fails, so remove the `logging:` block from `compose.yaml` there.

The container only mounts `./tokens` (read-only) and runs as a non-root user (`user:` set from `PUID`/`PGID`), with all capabilities dropped, `no-new-privileges` and memory/CPU/PID limits.

### Environment (`.env`)

| Variable | Description |
|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | Subscription token printed by `claude setup-token` (or set `ANTHROPIC_API_KEY` instead). See [Claude token](#claude-token). |
| `PUID` / `PGID` | UID/GID the container runs as (never 0). Default `1000` |

#### GitHub token

One token per repo, stored in its own file and passed with `--gh-token-file` (or `GH_TOKEN_FILE`). `GH_TOKEN` in the environment still works as a fallback, but then the token is no longer tied to the repo on the same command line.

1. Open https://github.com/settings/personal-access-tokens/new (Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token).
2. **Token name**: e.g. `nightshift-<repo>`. **Expiration**: as short as practical (e.g. 90 days). When the token expires the nightly run stops at the preflight and you only see it in the logs, so set a calendar reminder to renew it.
3. **Resource owner**: the user or organization that owns the target repo. Some organizations require approval for fine-grained tokens.
4. **Repository access**: *Only select repositories* → the target repo only.
5. **Repository permissions**: Contents *Read and write*, Pull requests *Read and write*, Issues *Read-only*. Metadata *Read-only* is added automatically. Only if tasks may edit `.github/workflows/`, also add Workflows *Read and write*. Nothing else.
6. Generate the token and save the `github_pat_…` value in its own file, e.g. `tokens/<repo>`, with `chmod 600`.
7. Validate it: `docker compose run --rm nightshift owner/repo --gh-token-file /tokens/<repo> --check`. It verifies read and push access; pull request write access cannot be checked without side effects, so double-check it.

This token can never approve its own PRs, but without protection on the base branch it could merge them. If you add the base-branch ruleset that requires an approving review, it cannot merge on its own either; see [PRs are never merged automatically](#prs-are-never-merged-automatically).

#### Claude token

1. On a machine where Claude Code is installed and you can log in with a Claude subscription (Pro/Max), run `claude setup-token`.
2. Follow the browser login, then copy the printed token into `CLAUDE_CODE_OAUTH_TOKEN=`.
3. Alternative: leave it empty and set `ANTHROPIC_API_KEY` with a key from https://console.anthropic.com/settings/keys. That usage is billed per API use.

Keep `.env` and the token files at `chmod 600` and never commit them.

## Running without Docker

Requires Python ≥ 3.11, `claude`, `gh` and `git`. **Only under an isolated user**: agents run with `--dangerously-skip-permissions`.

```bash
python3 nightshift.py owner/repo --gh-token-file ~/.config/nightshift/repo --check  # preflight only
python3 nightshift.py owner/repo --gh-token-file ~/.config/nightshift/repo          # --keep, -v
```

Cron without a log file (or let cron mail the output with `MAILTO`):

```cron
0 2 * * * python3 /path/nightshift.py owner/repo --gh-token-file ~/.config/nightshift/repo 2>&1 | logger -t nightshift
```

## Logs

Logs go to stderr as `[YYYY-MM-DD HH:MM:SS] …`, at INFO level by default and DEBUG with `-v`. stdout carries only the PR URL, or nothing if there are no open issues.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md).

- `ci.yml`: on every PR and push to `main` runs ruff (lint + format check, via pre-commit), checks syntax, validates the compose file, builds the image and smoke-tests it.
- `release.yml`: pushing a `v*` tag publishes `ghcr.io/ldotlopez/nightshift:<version>` and `:latest`, then creates the GitHub release. Every push to `main` publishes `:sha-<short sha>` and `:edge` (tip of `main`, unreleased).

```bash
git tag v0.1.0 && git push origin v0.1.0
```

## License

[GPL-3.0-or-later](LICENSE)
