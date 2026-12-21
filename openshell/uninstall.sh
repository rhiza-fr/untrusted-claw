#!/bin/sh
# Remove what install.sh installed. Keeps /var/lib/openshell (state, keys) unless --purge.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo $0)" >&2; exit 1; }
systemctl disable --now openshell-gateway claw-interceptor 2>/dev/null || true
rm -f /etc/systemd/system/openshell-gateway.service /etc/systemd/system/claw-interceptor.service /usr/local/bin/openshell /usr/local/bin/openshell-gateway
rm -rf /etc/openshell /usr/local/libexec/openshell /etc/claw-interceptor /usr/local/lib/claw-interceptor
userdel claw-interceptor 2>/dev/null || true
systemctl daemon-reload
if [ "${1:-}" = --purge ]; then
  rm -rf /var/lib/openshell
  userdel openshell 2>/dev/null || true
fi
