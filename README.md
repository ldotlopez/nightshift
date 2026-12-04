# Night Shift

[![CI](https://github.com/ldotlopez/nightshift/actions/workflows/ci.yml/badge.svg)](https://github.com/ldotlopez/nightshift/actions/workflows/ci.yml)
[![Release](https://github.com/ldotlopez/nightshift/actions/workflows/release.yml/badge.svg)](https://github.com/ldotlopez/nightshift/actions/workflows/release.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

An overnight multi-agent shift with Claude Code: every night it picks an open issue from a GitHub repo, implements it, reviews it and opens a pull request for you to review in the morning.

Proof of concept: one Python script, no configuration beyond the target repo and two tokens.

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

If a shift fails, its working directory is kept (path in the log) so the work can be recovered; it is removed only after a successful run, unless `--keep` is given.

Each agent is a `claude -p` subprocess. Everything happens in a fresh clone inside a temporary directory that is removed at the end.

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
cp .env.example .env && chmod 600 .env   # fill in tokens and PUID/PGID
docker compose pull                      # or: docker compose build
docker compose run --rm nightshift owner/repo --check   # preflight only, no tokens spent
docker compose run --rm nightshift owner/repo
```

Host crontab:

```cron
0 2 * * * cd /opt/stacks/nightshift && docker compose run --rm nightshift owner/repo >> /var/log/nightshift.log 2>&1
```

The container mounts nothing from the host and runs as a non-root user (`user:` set from `PUID`/`PGID`), with all capabilities dropped, `no-new-privileges` and memory/CPU/PID limits.

### Environment (`.env`)

| Variable | Description |
|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | Token from `claude setup-token` (or set `ANTHROPIC_API_KEY`) |
| `GH_TOKEN` | Fine-grained GitHub token for the target repo, see below |
| `PUID` / `PGID` | UID/GID the container runs as (never 0). Default `1000` |

#### GitHub token (`GH_TOKEN`)

1. Open https://github.com/settings/personal-access-tokens/new (Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token).
2. **Token name**: e.g. `nightshift-<repo>`. **Expiration**: as short as practical (e.g. 90 days) and set a reminder: when it expires, the nightly run stops at the preflight.
3. **Resource owner**: the account or organization that owns the target repo.
4. **Repository access**: *Only select repositories* → the target repo.
5. **Repository permissions**:

   | Permission | Access | Used for |
   |---|---|---|
   | Contents | Read and write | Clone and push the `nightshift/issue-*` branch |
   | Pull requests | Read and write | Open the PR, post the review with inline comments, check its state, turn auto-merge off |
   | Issues | Read-only | List open issues. `Closes #n` is applied by GitHub on merge, not by the token |
   | Metadata | Read-only | Added automatically |
   | Workflows | Read and write | **Only** if tasks may edit `.github/workflows/`; without it GitHub rejects such pushes |

   Nothing else.
6. Generate and paste the `github_pat_…` value into `GH_TOKEN=`.
7. Validate: `docker compose run --rm nightshift owner/repo --check`. It verifies read access and push access (`git push --dry-run`, writes nothing). Pull request write access cannot be checked without side effects, so double-check it.

#### Claude token (`CLAUDE_CODE_OAUTH_TOKEN`)

Run `claude setup-token` on a machine where Claude Code is logged in and paste the printed token. Alternatively, leave it empty and set `ANTHROPIC_API_KEY` with a key from https://console.anthropic.com/settings/keys (billed per use).

## Running without Docker

Requires Python ≥ 3.11, `claude`, `gh` (authenticated) and `git`. **Only under an isolated user**: agents run with `--dangerously-skip-permissions`.

```bash
python3 nightshift.py owner/repo --check  # preflight only
python3 nightshift.py owner/repo          # --keep preserves the temporary directory
```

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md).

- `ci.yml`: on every PR and push to `main` checks syntax, validates the compose file, builds the image and smoke-tests it.
- `release.yml`: pushing a `v*` tag publishes `ghcr.io/ldotlopez/nightshift:<version>` and `:latest`, then creates the GitHub release.

```bash
git tag v0.1.0 && git push origin v0.1.0
```

## License

[GPL-3.0-or-later](LICENSE)
