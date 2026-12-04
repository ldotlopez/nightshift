#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Container entrypoint. Works with any non-root UID/GID (`user:` in compose).
set -eu

if [ "$(id -u)" = 0 ]; then
    echo "✗ Refusing to run as root (Claude Code rejects --dangerously-skip-permissions as root)" >&2
    exit 1
fi

# A UID with no /etc/passwd entry usually gets HOME=/, which is not writable.
# Claude Code (~/.claude) and gh/git (~/.config, ~/.gitconfig) need a writable HOME.
if [ ! -w "${HOME:-/nonexistent}" ]; then
    HOME="$(mktemp -d /tmp/home-XXXXXX)"
    export HOME
fi
echo "User $(id -u):$(id -g), HOME=$HOME" >&2

gh auth setup-git >&2
exec python3 /app/nightshift.py "$@"
