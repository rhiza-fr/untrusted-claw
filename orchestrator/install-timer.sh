#!/bin/sh
# Install the host timer that starts the nightly maintenance run (compose.yaml, service
# orchestrator) as the sudo user, from this checkout. Safe to run again.
# Usage: sudo orchestrator/install-timer.sh
# By hand: python3 observe/record_run.py (no sudo); output: journalctl -u claw-maint and ~/claw-runs
set -eu
U=${SUDO_USER:-}
[ "$(id -u)" -eq 0 ] && [ -n "$U" ] && [ "$U" != root ] || { echo "run with sudo as the user who runs claw" >&2; exit 1; }
REPO=$(cd "$(dirname "$0")/.." && pwd)

cat > /etc/systemd/system/claw-maint.service <<EOF
[Unit]
Description=claw maintenance run
After=docker.service openshell-gateway.service

[Service]
Type=oneshot
User=$U
WorkingDirectory=$REPO
ExecStart=/usr/bin/python3 $REPO/observe/record_run.py
TimeoutStartSec=6h
EOF
cat > /etc/systemd/system/claw-maint.timer <<EOF
[Unit]
Description=Nightly claw maintenance run

[Timer]
OnCalendar=*-*-* 03:00:00 UTC

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable -q --now claw-maint.timer
systemctl list-timers --no-pager claw-maint.timer
