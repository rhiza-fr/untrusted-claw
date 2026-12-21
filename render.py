#!/usr/bin/env python3
"""Write the site's configuration from .env and the templates in this repo to generated/.

The policies, the credential profiles, the interceptor's rules, squid.conf and the agent
instructions hold ${NAME} placeholders. OpenShell and the interceptor compare policies
literally, so the values cannot be looked up at run time.

Usage: python3 render.py            write generated/, print the files that changed
       python3 render.py --check    write nothing, fail if generated/ is out of date
"""

import ipaddress
import re
import sys
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
TEMPLATES = ("openshell/policies/*.yaml", "openshell/profiles/*.yaml", "openshell/interceptor/rules.toml",
             "proxy/squid.conf", "openclaw/workspace/AGENTS.md")
PORTS = {"http": 80, "https": 443}


def settings(path=ROOT / ".env"):
    """The KEY=VALUE lines of .env. No quotes: the shell scripts read it too."""
    if not path.exists():
        sys.exit(f"{path} not found: copy .env.example to .env and fill it in")
    rows = (line.partition("=") for line in path.read_text(encoding="utf-8").splitlines()
            if "=" in line and not line.lstrip().startswith("#"))
    return {key.strip(): value.strip() for key, _, value in rows}


def endpoint(name, url):
    """(scheme, host, port) of a URL."""
    try:
        parts = urlsplit(url)
        port = parts.port or PORTS[parts.scheme]
    except (ValueError, KeyError):
        sys.exit(f"{name}: not an http or https URL: {url!r}")
    if parts.username or not re.fullmatch(r"[A-Za-z0-9.-]+", parts.hostname or ""):
        sys.exit(f"{name}: needs a plain host name or IPv4 address: {url!r}")
    return parts.scheme, parts.hostname, port


def cidr(name, value):
    try:
        return str(ipaddress.ip_network(ipaddress.ip_address(value)))
    except ValueError:
        sys.exit(f"{name}: not an IP address: {value!r}")


def values(env):
    """What the placeholders stand for."""
    needed = ("GITEA_URL", "GITEA_IP", "MODEL_BASE_URL", "MODEL_IP", "MODEL_NAME", "CLAW_REPOS", "SANDBOX_IMAGE")
    missing = [name for name in needed if not env.get(name)]
    if missing:
        sys.exit(f"not set in .env: {', '.join(missing)}")
    scheme, gitea_host, gitea_port = endpoint("GITEA_URL", env["GITEA_URL"])
    if urlsplit(env["GITEA_URL"]).path:
        sys.exit("GITEA_URL: no path or trailing slash; Gitea below a path is not supported")
    _, model_host, model_port = endpoint("MODEL_BASE_URL", env["MODEL_BASE_URL"])
    repos = env["CLAW_REPOS"].split(",")
    names = [repo.partition("/")[2] for repo in repos]
    if not all(re.fullmatch(r"[\w.-]+/[\w.-]+", repo) for repo in repos):
        sys.exit("CLAW_REPOS: needs owner/repo, separated by commas without spaces")
    if len(set(names)) < len(names):
        sys.exit("CLAW_REPOS: two repos with the same name are not supported")
    if not re.fullmatch(r"[\w./:@-]+", env["SANDBOX_IMAGE"]):
        sys.exit("SANDBOX_IMAGE: not an image name")
    return {
        "GITEA_URL": env["GITEA_URL"], "GITEA_HOST": gitea_host, "GITEA_PORT": gitea_port,
        "GITEA_CIDR": cidr("GITEA_IP", env["GITEA_IP"]),
        "GITEA_SQUID_METHOD": "CONNECT" if scheme == "https" else "!CONNECT",
        "MODEL_HOST": model_host, "MODEL_PORT": model_port, "MODEL_CIDR": cidr("MODEL_IP", env["MODEL_IP"]),
        "REPO_NAMES": ", ".join(f'"{name}"' for name in names), "SANDBOX_IMAGE": env["SANDBOX_IMAGE"],
    }


def render(env):
    """{path below generated/: text}"""
    known = values(env)
    return {path.relative_to(ROOT).as_posix(): Template(path.read_text(encoding="utf-8")).substitute(known)
            for pattern in TEMPLATES for path in sorted(ROOT.glob(pattern))}


def main():
    out = ROOT / "generated"
    files = render(settings())
    changed = [name for name, text in files.items()
               if not (out / name).is_file() or (out / name).read_text(encoding="utf-8") != text]
    if "--check" in sys.argv[1:]:
        sys.exit(f"out of date, run python3 render.py: {', '.join(changed)}" if changed else 0)
    for name in changed:
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        # In place, not replaced: running containers have some of these files mounted.
        (out / name).write_text(files[name], encoding="utf-8", newline="\n")
        print(f"generated/{name}")


if __name__ == "__main__":
    main()
