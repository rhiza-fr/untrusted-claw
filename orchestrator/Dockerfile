# Maintenance orchestrator: claw_maint.py is mounted, not copied (compose.yaml).
FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git openssh-client python3 python3-yaml && \
    rm -rf /var/lib/apt/lists/*

# openshell CLI (static musl binary), the same one as in openclaw/Dockerfile
ADD --checksum=sha256:c7a405a031cd2900d04a6489980a01653b6adac003b821dba0d5cc0e46240b5d \
    https://github.com/ai-openshell/openshell/releases/download/v0.1.12/openshell-x86_64-unknown-linux-musl.tar.gz \
    /tmp/openshell.tar.gz
ARG GITEA_URL
RUN tar -xzf /tmp/openshell.tar.gz -C /usr/local/bin openshell && rm /tmp/openshell.tar.gz && \
    openshell --version && \
    git config --system "credential.$GITEA_URL.helper" \
      '!f() { test "$1" = get && printf "username=claw\npassword=%s\n" "$GITEA_TOKEN"; }; f'

# uid 1000 owns the mounted certificate. The mount point's parents must be its own, or
# Docker creates them as root and the openshell CLI cannot write known_hosts.
RUN useradd -m -u 1000 claw && install -d -o claw -g claw /state
USER claw
RUN mkdir -p /home/claw/.config/openshell/gateways/claw/mtls
ENTRYPOINT ["python3", "-u", "/etc/claw/orchestrator/claw_maint.py"]
