# Contributing

## Issues

- **Bug**: use the *Bug report* template. Include the command you ran and the relevant log lines (`[YYYY-MM-DD HH:MM:SS] …`; run with `-v` for debug logs).
- **Feature**: use the *Feature request* template and describe what "done" looks like.
- Declare dependencies between issues in the body (`Depends on #12`). Night Shift's Reader uses them to group related work.

## Pull requests

1. Branch from `main` (`fix/…`, `feat/…`, `docs/…`).
2. Keep PRs small and focused; link the issue (`Closes #n`).
3. Use [Conventional Commits](https://www.conventionalcommits.org/) for commit messages and PR titles (`feat:`, `fix:`, `docs:`, `chore:`…).
4. Install the git hooks once (`pre-commit install`); they run ruff (lint with autofix, then format) on each commit. Config: `ruff.toml`, `.pre-commit-config.yaml`.
5. Run the checks locally before pushing:

   ```bash
   pre-commit run --all-files   # ruff lint + format
   python3 -m py_compile nightshift.py
   sh -n entrypoint.sh
   cp .env.example .env && docker compose config --quiet
   docker build -t nightshift:dev .
   ```

6. CI must be green. PRs are squash-merged and the branch is deleted.

PRs opened by Night Shift itself (`nightshift/issue-*` branches) follow the same rules and are always reviewed and merged by a human.

## Releases

Maintainers tag `main` with `vX.Y.Z`; the release workflow publishes the image to GHCR and creates the GitHub release. Each push to `main` also publishes `:sha-<short sha>` and `:edge` images.
