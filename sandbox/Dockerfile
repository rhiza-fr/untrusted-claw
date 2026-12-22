# Task sandbox image for OpenShell, usable by the sandbox identity (uid 1000): git, curl,
# uv, Pythons 3.12 to 3.14, cq with its linters and pip-audit. Build: sh sandbox/build.sh
# No uvx: tools are installed here, pinned, not fetched at run time.
FROM ghcr.io/astral-sh/uv@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM debian:trixie-slim@sha256:353279db7fe205451ab3aaf24621c31ce51c344b72fc8a1e9e8003dc03833747
COPY --from=uv /uv /usr/local/bin/

# gcc: some repos have dependencies without wheels.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gcc git libc6-dev ripgrep && \
    rm -rf /var/lib/apt/lists/*
# python-code-quality (cq) brings ruff, ty, pytest, coverage, radon and interrogate.
RUN uv python install 3.12 3.13 && uv python install --default 3.14 && \
    uv tool install --python 3.14 python-code-quality==0.5.1 && \
    uv tool install --python 3.14 pip-audit==2.10.1 && rm -rf /root/.cache/uv

# uv-managed Pythons and tools live under /root; let uid 1000 traverse it.
# The OpenClaw plugin works in /sandbox; as WorkingDir it is validated for and
# writable by the sandbox identity (include_workdir).
# The exec shell's PATH lacks /root/.local/bin, so expose the Pythons in /usr/local/bin
# (uv finds them there; python-downloads = never). The OpenClaw plugin's file bridge
# runs plain `python3`, so point it at the newest stable one.
RUN chmod 755 /root && install -d -o 1000 -g 1000 /sandbox && \
    for p in /root/.local/bin/python3.*; do ln -sf "$p" /usr/local/bin/; done && \
    ln -sf /usr/local/bin/python3.14 /usr/local/bin/python3 && \
    ln -sf /root/.local/share/uv/tools/python-code-quality/bin/ruff /usr/local/bin/ruff && \
    ln -sf /root/.local/share/uv/tools/pip-audit/bin/pip-audit /usr/local/bin/pip-audit
WORKDIR /sandbox

# Gitea as its user "claw"; GITEA_TOKEN is an OpenShell provider
# placeholder (profiles gitea-lan-git and gitea-lan-ro), replaced by the proxy on the way out.
ARG GITEA_URL
RUN host=${GITEA_URL#*://} && \
    git config --system user.name claw && \
    git config --system user.email "claw@${host%%:*}" && \
    git config --system "credential.$GITEA_URL.helper" \
      '!f() { test "$1" = get && printf "username=claw\npassword=%s\n" "$GITEA_TOKEN"; }; f'

# Writable cache; packages through devpi on the host (policy "packages").
# Config files, not ENV: OpenClaw's exec shell does not get the image ENV.
RUN mkdir -p /etc/uv && printf '%s\n' \
      'cache-dir = "/tmp/uv-cache"' \
      'python-downloads = "never"' \
      '[[index]]' \
      'url = "http://host.openshell.internal:3141/root/pypi/+simple/"' \
      'default = true' > /etc/uv/uv.toml && \
    printf '[global]\nindex-url = http://host.openshell.internal:3141/root/pypi/+simple/\n' > /etc/pip.conf
