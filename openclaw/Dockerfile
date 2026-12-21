# syntax=docker/dockerfile:1.7
FROM ghcr.io/openclaw/openclaw:2026.12.14

# openshell CLI (static musl binary), pinned and checksummed
ADD --checksum=sha256:c7a405a031cd2900d04a6489980a01653b6adac003b821dba0d5cc0e46240b5d \
    https://github.com/ai-openshell/openshell/releases/download/v0.1.12/openshell-x86_64-unknown-linux-musl.tar.gz \
    /tmp/openshell.tar.gz
USER root
RUN tar -xzf /tmp/openshell.tar.gz -C /usr/local/bin openshell && rm /tmp/openshell.tar.gz \
 && openshell --version
COPY --chmod=0755 entrypoint.sh /usr/local/bin/claw-entrypoint
USER node
# Mount points under ~/.config/openshell must exist as node, or Docker creates them
# root-owned and the CLI cannot write known_hosts.
# The same holds for the workspaces the AGENTS.md mounts land in (compose.yaml).
RUN mkdir -p /home/node/.config/openshell/gateways/claw/mtls /home/node/.config/claw \
 && mkdir -p /home/node/.openclaw/workspace /home/node/.openclaw/workspace-task
ENTRYPOINT ["tini", "-s", "--", "/usr/local/bin/claw-entrypoint"]
CMD ["node", "openclaw.mjs", "gateway"]

# Pinned: orchestrator/claw_maint.py depends on how this version names and adopts sandboxes.
# It lands in ~/.openclaw, which the volume openclaw-home covers.
RUN openclaw plugins install @openclaw/openshell-sandbox@2026.12.14
