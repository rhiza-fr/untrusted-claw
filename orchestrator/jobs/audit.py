"""Audit job: known vulnerabilities in a repo's locked dependencies.

Reads uv.lock only (uv export --frozen); never installs or runs the repo.
Prints CLAW_RESULT {"vulns": {pkg: {version, ids, target, unfixable}}}, where
target is the lowest version that fixes every advisory with a fix.
"""

import json
import subprocess
import sys


def vkey(v):
    return tuple(int(p) if p.isdigit() else 0 for p in v.replace("-", ".").split("."))


def main(repo):
    subprocess.run(["uv", "export", "--frozen", "--format", "requirements-txt", "--no-hashes",
                    "--no-emit-project", "-q", "-o", "/tmp/req.txt"], cwd=repo, check=True)
    found = {}
    for service in ("pypi", "osv"):
        r = subprocess.run(["uvx", "pip-audit", "-s", service, "--no-deps", "--disable-pip",
                            "-f", "json", "-r", "/tmp/req.txt"],
                           check=False, capture_output=True, text=True)
        try:
            data = json.loads(r.stdout)
        except ValueError:
            sys.exit(f"pip-audit -s {service} failed: {(r.stdout + r.stderr)[-800:]}")
        for dep in data.get("dependencies", []):
            for v in dep.get("vulns", []):
                e = found.setdefault(dep["name"].lower(), {"version": dep["version"], "vulns": {}})
                e["vulns"].setdefault(v["id"], set()).update(v.get("fix_versions", []))
    out = {}
    for pkg, e in found.items():
        fixes = [min(f, key=vkey) for f in e["vulns"].values() if f]
        out[pkg] = {"version": e["version"], "ids": sorted(e["vulns"]),
                    "target": max(fixes, key=vkey) if fixes else None,
                    "unfixable": sorted(i for i, f in e["vulns"].items() if not f)}
    print("CLAW_RESULT " + json.dumps({"vulns": out}))


if __name__ == "__main__":
    main(sys.argv[1])
