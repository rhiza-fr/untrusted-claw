#!/bin/sh
# The OpenShell plugin only accepts a task policy that is a private file owned by
# the operator. Copy the mounted (host-mode) policy to one before starting.
set -eu
mkdir -p "$HOME/.config/claw"
install -m 0600 /etc/claw/task-policy.src.yaml "$HOME/.config/claw/task-policy.yaml"
# skipBootstrap keeps task workspaces bare, so seed main's persona and first-run
# files here, once: SOUL.md is never deleted, BOOTSTRAP.md is after the first run.
WS="$HOME/.openclaw/workspace"
if [ ! -e "$WS/SOUL.md" ]; then
  for f in /etc/claw/seed/*.md; do install -m 0600 "$f" "$WS/"; done
fi
exec node /app/docker-entrypoint.mjs "$@"
