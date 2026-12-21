#!/bin/sh
# Install the pinned OpenShell gateway and CLI on the host from checksummed release
# binaries, as a systemd system service. No snap, no apt, no upstream installer.
# Re-run to upgrade or to apply config changes from this repo. Needs root.
#
# Installs:  /usr/local/bin/openshell, /usr/local/bin/openshell-gateway,
#            /usr/local/libexec/openshell/openshell-driver-docker
#            /etc/openshell/ (copied from this repo), /etc/systemd/system/openshell-gateway.service
#            system user "openshell" (in group docker), state in /var/lib/openshell
#            client certificates for the claw services (issue-client-certs.sh)
#            the gateway interceptor (install-interceptor.sh)
# Remove:    openshell/uninstall.sh
set -eu

# renovate: datasource=github-releases depName=ai-openshell/openshell
# v0.1.12: last release with the Docker compute driver binary. From v0.1.13 the
# drivers moved to ai-openshell/packages, which has no versioned releases yet.
OPENSHELL_VERSION=v0.1.12
# Update the sums with the version (openshell-*-checksums-sha256.txt in the release).
CLI_SHA256=c7a405a031cd2900d04a6489980a01653b6adac003b821dba0d5cc0e46240b5d
GATEWAY_SHA256=7bc66d05fce1f374f5d1b3a03b85ffb3feeb89a90c3caec60fed597b7577b6b5
DRIVER_DOCKER_SHA256=ac78851c1913aebde0fa952266f8cdd77515b67941ed3abaa165e81fd4733efc

log() { echo "openshell-install: $*"; }
log "installing OpenShell $OPENSHELL_VERSION"
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo $0)" >&2; exit 1; }
[ "$(uname -m)" = x86_64 ] || { echo "only x86_64 is pinned here" >&2; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
python3 -B "$HERE/../render.py" --check # before changing anything: the interceptor needs it
URL=https://github.com/ai-openshell/openshell/releases/download/$OPENSHELL_VERSION
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

fetch() { # file sha256
  log "downloading and verifying $1"
  curl -fsSL --retry 3 -o "$TMP/$1" "$URL/$1"
  echo "$2  $TMP/$1" | sha256sum -c --quiet -
  tar -xzf "$TMP/$1" -C "$TMP"
}
fetch openshell-x86_64-unknown-linux-musl.tar.gz "$CLI_SHA256"
fetch openshell-gateway-x86_64-unknown-linux-gnu.tar.gz "$GATEWAY_SHA256"
fetch openshell-driver-docker-x86_64-unknown-linux-gnu.tar.gz "$DRIVER_DOCKER_SHA256"

log "installing binaries"
install -m 0755 "$TMP/openshell" "$TMP/openshell-gateway" /usr/local/bin/
install -d -m 0755 /usr/local/libexec/openshell
install -m 0755 "$TMP/openshell-driver-docker" /usr/local/libexec/openshell/

log "user openshell, config /etc/openshell"
id openshell >/dev/null 2>&1 || useradd --system --home-dir /var/lib/openshell --shell /usr/sbin/nologin openshell
usermod -aG docker openshell
install -d -o openshell -g openshell -m 0750 /var/lib/openshell

# Config from this repo
install -d -m 0755 /etc/openshell /etc/openshell/gateway.d
install -m 0644 "$HERE/gateway.toml" /etc/openshell/gateway.toml
find /etc/openshell/gateway.d -name '*.toml' -delete
for f in "$HERE"/gateway.d/*.toml; do [ -e "$f" ] && install -m 0644 "$f" /etc/openshell/gateway.d/; done

# Supervisor JWT keys (and TLS material), generated once, kept across upgrades
log "PKI in /var/lib/openshell/tls (generated once)"
[ -f /var/lib/openshell/tls/jwt/signing.pem ] || \
  runuser -u openshell -- /usr/local/bin/openshell-gateway generate-certs --output-dir /var/lib/openshell/tls

log "gateway interceptor"
"$HERE/install-interceptor.sh"

log "starting systemd service openshell-gateway"
install -m 0644 "$HERE/openshell-gateway.service" /etc/systemd/system/openshell-gateway.service
systemctl daemon-reload
systemctl enable openshell-gateway
systemctl restart openshell-gateway

log "waiting for gateway health"
openshell --version
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS http://127.0.0.1:17671/healthz >/dev/null 2>&1; then HEALTHY=1; break; fi
  sleep 1
done
[ "${HEALTHY:-}" = 1 ] || { log "gateway not healthy after 10s; see: journalctl -u openshell-gateway -n 50"; exit 1; }
log "gateway healthy"

# CLI access for the user who ran sudo: gateway registration "claw".
# `gateway add --local` copies the client bundle from ~/.local/state/openshell/tls
# (ca.crt, client/tls.crt, client/tls.key) into ~/.config/openshell/gateways/claw/mtls.
U=${SUDO_USER:-}
if [ -n "$U" ] && [ "$U" != root ]; then
  H=$(getent passwd "$U" | cut -d: -f6)
  S="$H/.local/state/openshell/tls"
  log "CLI access for $U (gateway claw)"
  mkdir -p "$S/client" "$H/.config/openshell"
  install -m 0644 /var/lib/openshell/tls/ca.crt "$S/ca.crt"
  install -m 0644 /var/lib/openshell/tls/client/tls.crt "$S/client/tls.crt"
  install -m 0600 /var/lib/openshell/tls/client/tls.key "$S/client/tls.key"
  chown -R "$U:$U" "$H/.local/state/openshell" "$H/.config/openshell"
  chmod 0700 "$S" "$S/client"
  runuser -u "$U" -- openshell gateway add https://127.0.0.1:17670 --local --name claw 2>&1 | grep -v 'already exists' || true
  runuser -u "$U" -- openshell gateway select claw >/dev/null 2>&1 || true
  runuser -u "$U" -- openshell status || log "CLI cannot reach the gateway yet"
  "$HERE/issue-client-certs.sh"
fi
