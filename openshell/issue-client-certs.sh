#!/bin/sh
# Issue one OpenShell gateway client certificate per claw service, signed by the gateway
# CA, so the gateway can tell the services and the operator's CLI apart. The gateway uses
# the CN as the caller's subject. Needs root (the CA key belongs to user openshell).
# Called by install.sh; safe to run alone: it does not restart the gateway, and it keeps
# certificates that still verify.
#
# Writes ~/.config/claw/openshell/<service>/{ca.crt,tls.crt,tls.key} for the sudo user.
# To replace a certificate, delete its directory and run this again. The gateway cannot
# revoke a single certificate: a leaked one stays valid until the CA is replaced.
set -eu

TLS_DIR=${TLS_DIR:-/var/lib/openshell/tls}
U=${SUDO_USER:-}
[ "$(id -u)" -eq 0 ] && [ -n "$U" ] && [ "$U" != root ] || { echo "run with sudo as the user who runs claw" >&2; exit 1; }
DEST="$(getent passwd "$U" | cut -d: -f6)/.config/claw/openshell"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

cat > "$TMP/ext.cnf" <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
EOF

for NAME in openclaw orchestrator; do
  D="$DEST/$NAME"
  if [ -f "$D/tls.key" ] && openssl verify -CAfile "$TLS_DIR/ca.crt" "$D/tls.crt" >/dev/null 2>&1; then
    echo "client-certs: $NAME: kept"
    continue
  fi
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$TMP/tls.key"
  openssl req -new -key "$TMP/tls.key" -subj "/CN=claw-$NAME/OU=openshell-user" -out "$TMP/tls.csr"
  openssl x509 -req -in "$TMP/tls.csr" -CA "$TLS_DIR/ca.crt" -CAkey "$TLS_DIR/ca.key" \
    -set_serial "0x$(openssl rand -hex 16)" -days 3650 -extfile "$TMP/ext.cnf" -out "$TMP/tls.crt" 2>/dev/null
  runuser -u "$U" -- mkdir -p "$DEST"
  install -d -o "$U" -g "$U" -m 0700 "$DEST" "$D"
  install -o "$U" -g "$U" -m 0644 "$TLS_DIR/ca.crt" "$TMP/tls.crt" "$D/"
  install -o "$U" -g "$U" -m 0600 "$TMP/tls.key" "$D/"
  echo "client-certs: $NAME: issued (CN=claw-$NAME)"
done
