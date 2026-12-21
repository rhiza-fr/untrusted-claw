#!/bin/sh
# Replace the gateway CA and every certificate it signed: gateway, the operator's CLI and
# the claw services. Every earlier client certificate stops working, which is the only way
# to revoke one. Run with sudo as the user who runs claw. Restarts the gateway.
#
# The supervisor JWT keys are kept: they never leave the gateway. The old files stay in
# /var/lib/openshell/tls.old; if the gateway does not start with the new ones, the script
# puts them back.
set -eu
U=${SUDO_USER:-}
[ "$(id -u)" -eq 0 ] && [ -n "$U" ] && [ "$U" != root ] || { echo "run with sudo as the user who runs claw" >&2; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
H=$(getent passwd "$U" | cut -d: -f6)
TLS=/var/lib/openshell/tls
log() { echo "rotate-certs: $*"; }

restart() {
  systemctl restart openshell-gateway || return 1
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    curl -fsS http://127.0.0.1:17671/healthz >/dev/null 2>&1 && return 0
    sleep 1
  done
  return 1
}

# Running sandboxes trust the old CA and would lose the gateway.
LIST=$(runuser -u "$U" -- openshell sandbox list 2>&1) || { echo "$LIST" >&2; exit 1; }
case "$LIST" in *"No sandboxes found"*) ;; *) echo "delete these sandboxes first:" >&2; echo "$LIST" >&2; exit 1 ;; esac

log "generating a new CA"
rm -rf "$TLS.new"
runuser -u openshell -- /usr/local/bin/openshell-gateway generate-certs --output-dir "$TLS.new" >/dev/null
rm -rf "$TLS.new/jwt"
cp -a "$TLS/jwt" "$TLS.new/jwt"
openssl verify -CAfile "$TLS.new/ca.crt" "$TLS.new/server/tls.crt" "$TLS.new/client/tls.crt" >/dev/null

log "restarting the gateway with it"
rm -rf "$TLS.old"
mv "$TLS" "$TLS.old"
mv "$TLS.new" "$TLS"
if ! restart; then
  log "gateway did not start; putting the old certificates back"
  mv "$TLS" "$TLS.failed"
  mv "$TLS.old" "$TLS"
  restart && log "gateway runs with the old certificates" || log "gateway is still down"
  log "see: journalctl -u openshell-gateway -n 50"
  exit 1
fi

log "new CLI certificate for $U"
# The second path is where `openshell gateway add` copied the first one to.
for D in "$H/.local/state/openshell/tls" "$H/.config/openshell/gateways/claw/mtls"; do
  case "$D" in */mtls) C=$D ;; *) C=$D/client ;; esac
  install -o "$U" -g "$U" -m 0644 "$TLS/ca.crt" "$D/ca.crt"
  install -o "$U" -g "$U" -m 0644 "$TLS/client/tls.crt" "$C/tls.crt"
  install -o "$U" -g "$U" -m 0600 "$TLS/client/tls.key" "$C/tls.key"
done
"$HERE/issue-client-certs.sh" # reissues: the old ones do not verify against the new CA

runuser -u "$U" -- openshell sandbox list >/dev/null
log "CLI works with the new certificate"
if curl -sS -o /dev/null --max-time 5 --http2 --cacert "$TLS/ca.crt" --cert "$TLS.old/client/tls.crt" --key "$TLS.old/client/tls.key" \
  https://localhost:17670/ 2>/dev/null; then
  log "WARNING: the old CLI certificate is still accepted"
  exit 1
fi
log "the old CLI certificate is refused"
