"""Test job: install the repo through devpi and run its tests, ruff and cq.

Runs repo code, so it runs only in the job-test sandbox (no internet, read-only
git). uv sync re-resolves against devpi; the rewritten uv.lock stays in the
sandbox. Prints CLAW_RESULT {"sync", "tests", "failed", "ruff_count", "cq_score",
"cq_metrics", "cq_top", "cq_top2"}.
"""

import json
import subprocess
import sys
import xml.etree.ElementTree as ET

import python_pin

CQ = "/root/.local/share/uv/tools/python-code-quality/bin/cq"  # python-code-quality, in the image
TIER1 = "compile,ruff,ty,interrogate"  # fixable without much judgement
TIER2 = "coverage,radon-cc,radon-mi,radon-hal"  # needs the guidance in claw_maint.GUIDANCE


SEPARATOR = "\n\n---\n\n"  # between the issues of one cq message
MAX_MESSAGE = 12000  # characters of a task's item


def batch(top):
    """The ids and message of as many whole issues as fit, so a task is never judged on one it did not see."""
    ids, message = top.get("ids") or [top.get("id")], top.get("message", "")
    issues = message.split(SEPARATOR)
    if len(message) <= MAX_MESSAGE or len(issues) != len(ids):
        return ids, message[:MAX_MESSAGE]
    keep = 1
    while len(SEPARATOR.join(issues[:keep + 1])) <= MAX_MESSAGE:
        keep += 1
    return ids[:keep], SEPARATOR.join(issues[:keep])[:MAX_MESSAGE]


def run(repo, *args):
    return subprocess.run(args, check=False, cwd=repo, capture_output=True, text=True)


def main(repo, fingerprints=None):
    out = {}
    python_pin.relax(repo)
    s = run(repo, "uv", "sync", "-q")
    out["sync"] = s.returncode == 0
    if out["sync"]:
        junit = f"/tmp/junit-{abs(hash(repo))}.xml"
        p = run(repo, "uv", "run", "--with", "pytest", "pytest", "-q", "-p", "no:cacheprovider",
                f"--junitxml={junit}")
        try:
            cases = list(ET.parse(junit).iter("testcase"))
            out["tests"] = len(cases)
            out["failed"] = sorted(f"{c.get('classname')}::{c.get('name')}" for c in cases
                                   if c.find("failure") is not None or c.find("error") is not None)
        except (OSError, ET.ParseError):
            out["pytest_error"] = (p.stdout + p.stderr)[-1500:]
    else:
        out["sync_error"] = s.stderr[-1500:]
    r = run(repo, "ruff", "check", "--output-format", "json", ".")
    try:
        findings = json.loads(r.stdout)
        out["ruff_count"] = len(findings)
        out["ruff_codes"] = sorted({f["code"] for f in findings if f.get("code")})
    except ValueError:
        out["ruff_error"] = (r.stdout + r.stderr)[-500:]
    # uv-audit needs PyPI (the audit job covers it); tests are handled above.
    r = run(repo, CQ, "check", ".", "-o", "score", "--skip", "uv-audit")
    try:
        out["cq_score"] = float(r.stdout.split()[-1])
    except (ValueError, IndexError):
        out["cq_error"] = (r.stdout + r.stderr)[-500:]
    # The score per tool and metric, for the table in the PR body (cq caches the tool runs).
    r = run(repo, CQ, "check", ".", "-o", "json", "--skip", "uv-audit")
    try:
        out["cq_metrics"] = {t["tool_name"]: t["metrics"] for t in json.loads(r.stdout) if t["metrics"]}
    except ValueError:
        out["cq_metrics_error"] = (r.stdout + r.stderr)[-500:]
    # Top defect per tier (orchestrator TIERS): tier 1 for plain fixes, tier 2 with guidance.
    # --limit puts several findings in one message under the first one's id: a batch per task.
    for key, only, limit in (("cq_top", TIER1, "8"), ("cq_top2", TIER2, "1")):
        r = run(repo, CQ, "check", ".", "-o", "llm-json", "--only", only, "--limit", limit)
        try:
            top = json.loads(r.stdout)
            ids, message = batch(top) if top else (None, None)
            out[key] = {"id": top.get("id"), "ids": ids, "message": message} if top else None
        except ValueError:
            out[key] = None
            if r.stdout.strip() or r.returncode > 1:  # empty output means no findings
                out[f"{key}_error"] = (r.stdout + r.stderr)[-500:]
    # Fingerprints from -o llm-json ("ids", one per issue; their project path must match,
    # so the orchestrator always checks out to /tmp/c). cq is-fixed prints FIXED or not.
    if fingerprints:
        out["fixed"], out["unfixed"] = [], []
        for fp in json.loads(fingerprints):
            verdict = run(repo, CQ, "is-fixed", fp).stdout.strip().upper()
            fixed = verdict.endswith("FIXED") and "NOT" not in verdict
            out["fixed" if fixed else "unfixed"].append(fp)
    print("CLAW_RESULT " + json.dumps(out))


if __name__ == "__main__":
    main(*sys.argv[1:3])
