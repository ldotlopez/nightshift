#!/bin/sh
# Arranque del contenedor. Funciona con cualquier UID/GID (`user:` en compose).
set -eu

if [ "$(id -u)" = 0 ]; then
    echo "✗ No se ejecuta como root (Claude Code lo rechaza con --dangerously-skip-permissions)" >&2
    exit 1
fi

# Con un UID sin entrada en /etc/passwd, HOME suele ser "/" y no es escribible.
# Claude Code (~/.claude) y gh/git (~/.config, ~/.gitconfig) necesitan un HOME propio.
if [ ! -w "${HOME:-/nonexistent}" ]; then
    HOME="$(mktemp -d /tmp/home-XXXXXX)"
    export HOME
fi
echo "Usuario $(id -u):$(id -g), HOME=$HOME"

gh auth setup-git
exec python3 /app/night_shift.py "$@"
