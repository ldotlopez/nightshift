# Night Shift

Proof of concept of an overnight multi-agent shift with Claude Code over the open issues of a GitHub repo.

## Layout

- `nightshift.py` — orchestrator. One `claude -p` subprocess per agent (Reader, Coordinator, Architect, Implementer, Reviewer). Stdlib only.
- `entrypoint.sh` — container entrypoint: refuses root, creates a writable HOME if the UID has none, sets `gh` as git credential helper.
- `Dockerfile`, `compose.yaml`, `.env.example` — ephemeral container run (`docker compose run --rm`).

## Decisions

- Logging via stdlib `logging` to stderr (`[YYYY-MM-DD HH:MM:SS] msg`, INFO; `-v` for DEBUG). stdout carries only the final PR URL. No log files: compose uses the `journald` driver.
- Fixed strings live in `Prompts`, `PRText` and `Messages` at the top of `nightshift.py`.
- Deliberately simple: one project per run, no config file. The repo and its GitHub token travel together on the command line (`owner/repo --gh-token-file FILE`, fallback `$GH_TOKEN_FILE` then `$GH_TOKEN`), so one install and one `.env` (Claude token, PUID/PGID) serve many repos. `load_gh_token()` exports `GH_TOKEN` and sets git's credential helper via `GIT_CONFIG_*` env vars (no `~/.gitconfig` writes); the token value is never logged.
- Docs, comments and logs are in English. Agent prompts and PR text are in Spanish on purpose (the human reviewer's language), and so are the JSON keys the agents return (`aprobado`, `informe`, `comentarios`, `titulo`, `cuerpo`).
- At most 2 Reviewer → Implementer fix rounds. If still not approved, the PR is opened as a draft.
- The Reviewer returns `comentarios` anchored to diff lines; the last round's are posted as a COMMENT review (fallback: plain comment if the API returns 422). They are also passed to the Implementer on each fix round.
- The Implementer and the Coordinator keep their session with `--resume`; the Reviewer always starts fresh.
- PRs are never merged: shared `RULES` via `--append-system-prompt`, the PR is created by the script, and at the end it verifies the PR is open with auto-merge off and the base branch is unchanged.
- Never runs as root (Claude Code rejects `--dangerously-skip-permissions` as root). The image reuses the base image's `node` user (UID 1000), renamed to `claudio`.
- `preflight()` runs every non-AI check (claude CLI, repo/issues readable, clone, `git push --dry-run`) before the first agent; `--check` runs only that. On failure the temp dir is kept for recovery.
- `preflight()` runs every non-AI check (claude CLI, repo/issues readable, clone, `git push --dry-run`) before the first agent; `--check` runs only that. On failure the temp dir is kept for recovery.
- Python ≥ 3.11 (the image is Debian bookworm). Do not use 3.12+ only APIs such as `TemporaryDirectory(delete=...)`; CI runs the script inside the image to catch it.

## Checks

There are no tests. Same as CI:

```bash
pre-commit run --all-files   # ruff check --fix + ruff format (ruff.toml)
python3 -m py_compile nightshift.py
sh -n entrypoint.sh
cp .env.example .env && docker compose config --quiet
docker build -t nightshift:dev .
```

## Workflow

- Work on a branch, open a PR against `main`; CI (`test` job) must pass. Use Conventional Commits.
- Releases: pushing a `v*` tag publishes the image to `ghcr.io/ldotlopez/nightshift` (version and `latest`) and creates the GitHub release. Every push to `main` publishes `sha-<short sha>` and `edge`.

## Language

- Use english
