#!/usr/bin/env python3
"""Attach a repo to claw: Gitea access, branch protection, deploy tokens, OpenShell providers.

Run on the Docker host as the operator (the openshell CLI must work). Needs a Gitea token of
the repo's owner in GITEA_OWNER_TOKEN, or asks for it. Safe to run again: it creates only what
is missing. The deploy tokens go straight from Gitea to the gateway and are never shown.

Needs .env, and the profiles in generated/openshell/profiles imported.

Usage: python3 orchestrator/add-repo.py [OWNER/REPO ...]     default: CLAW_REPOS in .env
"""

import getpass
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from render import settings
SITE = settings()
API = f"{SITE['GITEA_URL']}/api/v1/repos"
TOKENS = (("gitea-git", "gitea-lan-git", "claw-task-rw", False), ("gitea-ro", "gitea-lan-ro", "claw-job-ro", True))


def gitea(token, method, path, body=None, missing_ok=False):
    req = urllib.request.Request(f"{API}/{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"token {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            text = r.read().decode()
    except urllib.error.HTTPError as e:
        if e.code == 404 and missing_ok:
            return None
        sys.exit(f"{method} {path}: {e.code} {e.read().decode()[:300]}")
    return json.loads(text) if text.strip() else {}


def providers():
    out = subprocess.run(["openshell", "provider", "list"], check=True, capture_output=True, text=True).stdout
    return {line.split()[0] for line in out.splitlines() if line.strip()}


def attach(token, repo):
    owner, name = repo.split("/")
    gitea(token, "PUT", f"{repo}/collaborators/claw", {"permission": "write"})
    gitea(token, "PATCH", repo, {"has_actions": False})
    protections = {
        "main": {"push_whitelist_usernames": [owner], "enable_merge_whitelist": True, "merge_whitelist_usernames": [owner]},
        "claw/maintenance": {"push_whitelist_usernames": ["claw"], "enable_force_push": True,
                             "enable_force_push_allowlist": True, "force_push_allowlist_usernames": ["claw"]},
    }
    have = {rule["rule_name"] for rule in gitea(token, "GET", f"{repo}/branch_protections")}
    for branch, rule in protections.items():
        if branch not in have:
            gitea(token, "POST", f"{repo}/branch_protections",
                  {"rule_name": branch, "enable_push": True, "enable_push_whitelist": True, **rule})
    existing = providers()
    for prefix, profile, title, read_only in TOKENS:
        provider = f"{prefix}-{name}"
        if provider in existing:
            continue
        # A token without a provider is lost: Gitea shows it only once. Replace it.
        for key in gitea(token, "GET", f"{repo}/keys"):
            if key["title"] == title:
                gitea(token, "DELETE", f"{repo}/keys/{key['id']}")
        key = gitea(token, "POST", f"{repo}/keys/tokens", {"title": title, "read_only": read_only})
        # By environment, so the token is on no command line.
        subprocess.run(["openshell", "provider", "create", "--name", provider, "--type", profile, "--credential", "GITEA_TOKEN"],
                       check=True, env={**os.environ, "GITEA_TOKEN": key["token"]})
    print(f"{repo}: ready")


def main():
    if "-h" in sys.argv or "--help" in sys.argv:
        sys.exit(__doc__)
    token = os.environ.pop("GITEA_OWNER_TOKEN", "") or getpass.getpass("Gitea token of the owner: ")
    for repo in sys.argv[1:] or SITE["CLAW_REPOS"].split(","):
        attach(token, repo)


if __name__ == "__main__":
    main()
