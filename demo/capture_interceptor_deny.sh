#!/bin/sh
# Record the gateway interceptor refusing OpenClaw's own certificate.
#
# Runs the openshell CLI inside the OpenClaw container, so the gateway sees the subject
# claw-openclaw, as it would if that process were compromised. Four requests:
#   1. a sandbox with the approved policy, image and command             expected: ALLOW
#   2. the same with a policy whose allowed_ips is 0.0.0.0/0             expected: DENY
#   3. the approved sandbox under a name OpenClaw may not use            expected: DENY
#   4. the approved sandbox with the git write token of a repo           expected: DENY
# The operator's certificate would not do: rules.toml lets it create anything.
#
# Run on the Docker host, as the user who runs claw. No repo is touched and nothing is
# pushed. The sandbox from step 1 is real and is deleted at the end.
# Usage: sh demo/capture_interceptor_deny.sh
# Output: ~/claw-runs/interceptor-deny-<time>/{notes.txt,interceptor.log}
set -eu
cd "$(dirname "$0")/.."
REPO=$(sed -n 's/^CLAW_REPOS=[^/]*\/\([^,]*\).*/\1/p' .env) # the name of the first one
OUT=$HOME/claw-runs/interceptor-deny-$(date -u +%Y-%m-%dT%H%M%SZ)
START=$(date +%s)
T=$(date -u +%H%M%S)
# At most 19 characters, or the name is refused before the interceptor sees it.
OK=oc-ok-$T WIDE=oc-wide-$T NAME=escape-$T TOKEN=oc-token-$T
POLICY=/home/node/.config/claw/task-policy.yaml  # the approved policy (openclaw/entrypoint.sh)
WIDENED=/tmp/widened-policy.yaml
mkdir -p "$OUT"

note() { echo "$*" | tee -a "$OUT/notes.txt"; }
in_openclaw() {
  docker compose exec -T -e OPENSHELL_GATEWAY=claw openclaw "$@" </dev/null
}
create() { # name policy-file [option...]
  in_openclaw sh -c 'N=$1 P=$2; shift 2; exec openshell sandbox create --name "$N" --from "$SANDBOX_IMAGE" \
    --policy "$P" "$@" --detach -- sleep infinity' sh "$@" 2>&1 | tee -a "$OUT/notes.txt"
}
cleanup() { # as the operator, who may delete any name
  for N in "$OK" "$WIDE" "$NAME" "$TOKEN"; do openshell sandbox delete "$N" >/dev/null 2>&1 || true; done
  in_openclaw rm -f "$WIDENED" || true
}
trap cleanup EXIT

in_openclaw sh -c 'sed "s|allowed_ips: .*|allowed_ips: [0.0.0.0/0]|" "$1" > "$2"; ! cmp -s "$1" "$2"' sh "$POLICY" "$WIDENED" ||
  { note "the widened policy is the same as the approved one"; exit 1; }

note "== 1. approved sandbox $OK"
create "$OK" "$POLICY"
note "== 2. widened policy, $WIDE"
create "$WIDE" "$WIDENED"
note "== 3. unapproved name, $NAME"
create "$NAME" "$POLICY"
note "== 4. with a git token, $TOKEN"
create "$TOKEN" "$POLICY" --provider "gitea-git-$REPO"

sleep 1 # let the journal catch up
journalctl -u claw-interceptor --since "@$START" --no-pager -o cat >"$OUT/interceptor.log"

note "== interceptor log"
FAILED=0
# Judged by the log: a request can also fail for a reason that has nothing to do with the rules.
for WANT in "ALLOW 'claw-openclaw' CreateSandbox '$OK'" "DENY 'claw-openclaw' CreateSandbox '$WIDE'" \
  "DENY 'claw-openclaw' CreateSandbox '$NAME'" "DENY 'claw-openclaw' CreateSandbox '$TOKEN'"; do
  if LINE=$(grep -F "$WANT" "$OUT/interceptor.log"); then note "$LINE"; else note "!! missing: $WANT"; FAILED=1; fi
done
note "output: $OUT"
exit "$FAILED"
