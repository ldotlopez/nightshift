FROM node:22-bookworm-slim

LABEL org.opencontainers.image.source="https://github.com/ldotlopez/nightshift" \
      org.opencontainers.image.description="Night Shift: overnight multi-agent run with Claude Code" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

# Base tools + GitHub CLI (official apt repo)
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 git curl ca-certificates \
 && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
      -o /usr/share/keyrings/githubcli-archive-keyring.gpg \
 && echo "deb [signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list \
 && apt-get update && apt-get install -y --no-install-recommends gh \
 && rm -rf /var/lib/apt/lists/*

ARG CLAUDE_CODE_VERSION=latest
RUN npm install -g @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} && npm cache clean --force

# Readable by any UID (works with `user:` in compose)
COPY --chmod=755 entrypoint.sh /app/entrypoint.sh
COPY --chmod=644 nightshift.py /app/nightshift.py

# Default unprivileged user: the base image's `node` user (UID 1000), renamed.
# Claude Code refuses --dangerously-skip-permissions as root.
RUN usermod -l claudio -d /home/claudio -m node && groupmod -n claudio node
USER 1000:1000
WORKDIR /tmp

ENTRYPOINT ["/app/entrypoint.sh"]
