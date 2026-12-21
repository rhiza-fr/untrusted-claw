#!/bin/sh
# Install or update the gateway interceptor (openshell/interceptor): code, rules and the
# approved policies, both from generated/ (render.py). Run it after a change to them. Called by
# install.sh. Needs root. Restarts the interceptor only; writes made meanwhile wait for it.
#
# Installs:  /usr/local/lib/claw-interceptor (code, Python venv from PyPI, hashes pinned)
#            /etc/claw-interceptor (rules.toml, policies), claw-interceptor.service
#            system user "claw-interceptor" (not in group docker)
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo $0)" >&2; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
GEN=$HERE/../generated/openshell
python3 -B "$HERE/../render.py" --check
LIB=/usr/local/lib/claw-interceptor
ETC=/etc/claw-interceptor
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

id claw-interceptor >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin claw-interceptor

install -d -m 0755 "$LIB"
if ! cmp -s "$HERE/interceptor/requirements.txt" "$LIB/requirements.txt"; then
  echo "interceptor: creating the Python venv"
  rm -rf "$LIB/venv" "$LIB/requirements.txt"
  python3 -m venv "$LIB/venv"
  "$LIB/venv/bin/pip" install -q --disable-pip-version-check --no-cache-dir \
    --require-hashes --only-binary :all: -r "$HERE/interceptor/requirements.txt"
  install -m 0644 "$HERE/interceptor/requirements.txt" "$LIB/"
fi

# Check the new rules with the new code before replacing the running ones.
mkdir "$TMP/policies"
cp "$HERE"/interceptor/*.py "$GEN/interceptor/rules.toml" "$TMP/"
cp "$GEN"/policies/*.yaml "$TMP/policies/"
"$LIB/venv/bin/python" -B "$TMP/claw_interceptor.py" --check "$TMP/rules.toml" "$TMP/policies"

rm -rf "$ETC/policies"
install -d -m 0755 "$ETC" "$ETC/policies"
install -m 0644 "$TMP"/*.py "$LIB/"
install -m 0644 "$TMP/rules.toml" "$ETC/"
install -m 0644 "$TMP"/policies/*.yaml "$ETC/policies/"
install -m 0644 "$HERE/interceptor/claw-interceptor.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q claw-interceptor
systemctl restart claw-interceptor
echo "interceptor: running"
