FROM node:22-bookworm-slim

LABEL org.opencontainers.image.source="https://github.com/ldotlopez/nightshift" \
      org.opencontainers.image.description="Night Shift: turno nocturno multiagente con Claude Code"

# Herramientas base + GitHub CLI (repo oficial)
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

# Código legible por cualquier UID (compatible con `user:` en compose)
COPY --chmod=755 entrypoint.sh /app/entrypoint.sh
COPY --chmod=644 nightshift.py /app/nightshift.py

# Usuario por defecto sin privilegios: Claude Code no acepta --dangerously-skip-permissions como root
RUN useradd -m -u 1000 -s /bin/bash claudio
USER 1000:1000
WORKDIR /tmp

ENTRYPOINT ["/app/entrypoint.sh"]
