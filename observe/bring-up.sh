#!/bin/sh
# Bring the claw up from this checkout and log every step, with UTC times, to
# ~/claw-runs/bring-up-<time>.log: versions, image build, containers, gateway, interceptor.
# Run on the Docker host as the user who runs claw; it asks for sudo once, for the
# interceptor's rules. Safe to run again, but not during a run: it recreates the containers,
# because they read the files in generated/ only when they start.
# Usage: observe/bring-up.sh [--build-only]
set -eu
MODE=${1:-}
cd "$(dirname "$0")/.."
[ -f .env ] || { echo "no .env: copy .env.example to .env and fill it in (AGENTS.md)" >&2; exit 1; }
mkdir -p ~/claw-runs
LOG=~/claw-runs/bring-up-$(date -u +%Y-%m-%dT%H%M%SZ).log
STATUS=$(mktemp)
START=$(date +%s)

step() { echo "== $*"; "$@" 2>&1 || { echo "!! exit $?: $*"; return 1; }; }
compose() { docker compose --progress plain "$@"; }
setting() { sed -n "s/^$1=//p" .env; }
state() {
  step git log -1 --format='commit %H %cI'
  step git status --short
  step openshell --version
  step docker version --format 'docker {{.Server.Version}}'
  step systemctl is-active openshell-gateway claw-interceptor claw-maint.timer || true
  step docker ps -a --filter label=com.docker.compose.project=claw --format '{{.Names}}  {{.Image}}  {{.Status}}'
  step openshell sandbox list
}
ready() {  # OpenClaw answers on its port inside the container
  for _ in $(seq 60); do
    compose exec -T openclaw node -e \
      "require('net').connect(18789,'127.0.0.1').on('connect',()=>process.exit(0)).on('error',()=>process.exit(1))" \
      </dev/null >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}
smoke() {  # what the jobs need, as the sandbox identity
  docker run --rm --network none --user 1000:1000 -e HOME=/sandbox --entrypoint sh claw-sandbox:local -ec '
    CQ=/root/.local/share/uv/tools/python-code-quality/bin
    python3 --version; python3.13 --version; uv --version; git --version; curl --version | head -1
    ruff --version; pip-audit --version; ! command -v uvx; "$CQ/cq" --help >/dev/null; for t in ty pytest coverage radon interrogate; do test -x "$CQ/$t"; done
    "$CQ/python" -c "import importlib.metadata as m; print(\"cq\", m.version(\"python-code-quality\"))"
    touch /sandbox/x; echo smoke ok'
}

main() {
  state
  step sh sandbox/build.sh || return 1
  step smoke || return 1
  TAG=claw-sandbox:$(docker image inspect --format '{{.Id}}' claw-sandbox:local | cut -c8-19)
  [ "$MODE" = --build-only ] && return 0
  if [ "$(setting SANDBOX_IMAGE)" != "$TAG" ]; then
    echo "!! set SANDBOX_IMAGE=$TAG in .env, then run this again"
    return 1
  fi
  step python3 render.py || return 1
  # The interceptor first: OpenClaw may only create sandboxes from the image it knows.
  step sudo openshell/install-interceptor.sh || return 1
  step compose build || return 1
  step compose --profile maint build orchestrator || return 1
  step compose up -d --force-recreate || return 1
  step ready || return 1
  state
  step compose logs --no-color --since "$START" openclaw proxy
  step journalctl -u openshell-gateway -u claw-interceptor --since "@$START" --no-pager -o short-iso
  echo "== up"
}

{ main && echo 0 >"$STATUS" || echo 1 >"$STATUS"; } | while IFS= read -r line; do
  printf '%s %s\n' "$(date -u +%H:%M:%S)" "$line"
done | tee "$LOG"
echo "log: $LOG"
CODE=$(cat "$STATUS"); rm -f "$STATUS"
exit "$CODE"
