#!/usr/bin/env python3
"""Maintenance run for the repos claw is attached to (CLAW_REPOS in .env).

Runs in its own container (compose.yaml, service orchestrator), started by a host
timer. It never runs repo code itself: every step runs in its own OpenShell
sandbox with its own policy (openshell/policies/job-*.yaml):

  audit   reads uv.lock only; PyPI JSON and OSV      provider gitea-ro-<repo>
  test    runs repo code; devpi only                 provider gitea-ro-<repo>
  fix     uv lock bumps, ruff, merges, commits; devpi  provider gitea-ro-<repo>
  relock  devpi URLs in uv.lock back to PyPI's       no git; PyPI JSON only

Task sandboxes are created here too, each with gitea-git-<repo>, the write token of one repo.
OpenClaw cannot create a sandbox with a token (openshell/interceptor/rules.toml).

Only this container holds the claw Gitea token, because OpenClaw can run commands in any
sandbox. Pushes, PRs and statuses happen here, from a bare clone (class Origin).

Per repo, on claw/maintenance (kept across runs with main merged in, so earlier
work is not redone; rebuilt from main when that merge conflicts, or with --fresh):
1. relax a .python-version patch pin the image does not have (3.12.2 to 3.12), then bump
   packages with fixable advisories (uv lock), relocked to PyPI URLs;
2. mechanical: ruff check --fix and ruff format, one commit, kept if nothing regresses;
3. consolidate claw's other open PRs: merge each into the branch, keep it if the
   checks do not regress, and after the PR is up close it as superseded and delete
   its branch (only PRs opened by claw; conflicts or regressions leave it open);
4. fix loop: up to --max-tasks claw task sessions, each given one item: a failing
   test, else cq's top tier-1 defect (compile, ruff, ty, interrogate), else its top
   tier-2 defect (coverage, radon) with GUIDANCE. After each task the branch is re-checked; a
   commit that touches uv.lock, CI or files its item does not name, adds a failure, drops a test, lowers the
   cq score or does not fix its item is rolled back;
5. one PR and the commit status claw/gate: success only when the branch adds no
   test failures, keeps every test, does not lower the cq score or raise ruff
   findings, and leaves no fixable advisory.

Usage: claw_maint.py [--dry-run] [--fresh] [--max-tasks N] [owner/repo ...]
"""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
POLICIES = Path("/etc/claw/policies")
IMAGE = os.environ.get("SANDBOX_IMAGE", "claw-sandbox:local")
TASK_POLICY = Path("/etc/claw/task-policy.yaml")  # the file the OpenClaw plugin applies
TASK_WORKSPACE = "/home/node/.openclaw/workspace-task"  # of the agent "task" in openclaw.json5
BRANCH = "claw/maintenance"
GIT = os.environ["GITEA_URL"]
API = f"{GIT}/api/v1/repos"
OPENCLAW = "http://openclaw:18789/v1/chat/completions"
MARK = "CLAW_RESULT "
TASK_TIMEOUT = 1200  # seconds per claw task session
CQ_TOLERANCE = 0.005  # cq score noise: a refactor that fixes its item may move other metrics slightly
# Last branch head each run verified, per repo. Outside every sandbox, so a task that
# pushes late cannot get its commit accepted: the next run resets the branch to this head.
STATE = Path("/state/claw-maint-state.json")
CI = (".gitea/", ".github/")  # never pushed
PROTECTED = ("uv.lock", *CI)  # tasks may not change these
# Extra instructions for tier-2 cq defects, by tool (the prefix of cq's defect id).
GUIDANCE = {
    "coverage": "Add focused tests for the uncovered code shown. Do not change production code. "
                "Each test must assert real behaviour (no assert True, no tests that only import).",
    "radon": "Refactor only the function shown to make it simpler, without changing its behaviour "
             "or public signature. Existing tests must pass unchanged; add a test first if the "
             "function has none. Give every new helper a docstring and type hints: cq scores "
             "docstring coverage and types too, and a lower overall score is rolled back.",
}


def sh(*args, check=True, timeout=None):
    r = subprocess.run(args, check=False, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"{args[:4]} exit {r.returncode}: {(r.stdout + r.stderr)[-1500:]}")
    return r


def policy_drift(live, want, provider):
    """Differences between a sandbox's effective policy and the policy file it should run."""
    nets = {k: {f: v for f, v in rule.items() if f != "name"} for k, rule in live.get("network_policies", {}).items()}
    granted = {k for k in nets if k.startswith("_provider_")}
    expected = {"_provider_" + provider.replace("-", "_")} if provider else set()
    out = [f"provider rules {sorted(granted)}, expected {sorted(expected)}"] if granted != expected else []
    wanted = want.get("network_policies", {})
    out += [f"network rule {k}" for k in sorted((set(nets) - granted) | set(wanted)) if nets.get(k) != wanted.get(k)]
    out += [k for k in sorted((set(live) | set(want)) - {"network_policies"}) if live.get(k) != want.get(k)]
    return out


def check_policy(name, path, provider):
    live = json.loads(sh("openshell", "policy", "get", "--full", "-o", "json", name).stdout)
    return policy_drift(live["policy"], yaml.safe_load(path.read_text()), provider)


def denials(log):
    """What the sandbox's policy blocked, counted: 'uv -> pypi.org:443 x8'."""
    found = Counter(re.sub(r"\(\d+\)", "", m) for m in re.findall(r"\[ocsf\] (?!NET:REFUSE)\S+ \[\w+\] DENIED (.+?) \[", log))
    return [f"{what} x{n}" for what, n in found.most_common(10)]


def print_denials(name):
    # The log keeps only the last 2000 lines, so a long run may show fewer.
    blocked = denials(sh("openshell", "logs", "-n", "2000", name, check=False).stdout)
    if blocked:
        print(f"    blocked in {name}: {'; '.join(blocked)[:600]}")


def task_sandboxes():
    rows = [line.split() for line in sh("openshell", "sandbox", "list").stdout.splitlines()]
    return {row[0] for row in rows if row and row[0].startswith("oc-")}


def create_sandbox(name, policy, provider, *args):
    """Create a sandbox, wait until it is ready and check the policy it got."""
    attach = ["--provider", provider] if provider else []
    sh("openshell", "sandbox", "create", "--name", name, "--from", IMAGE, "--policy", str(policy),
       "--detach", *attach, *args)
    for _ in range(90):
        rows = [line.split() for line in sh("openshell", "sandbox", "list").stdout.splitlines()]
        if any(row[:1] == [name] and "Ready" in row for row in rows):
            break
        time.sleep(2)
    else:
        raise RuntimeError(f"{name} not ready")
    drift = check_policy(name, policy, provider)
    if drift:
        sh("openshell", "sandbox", "delete", name, check=False)
        raise RuntimeError(f"{name}: live policy differs from {policy.name}: {'; '.join(drift)}")


def task_sandbox_name(session_key):
    """The name the OpenClaw OpenShell plugin (2026.12.14) gives the sandbox of a task session."""
    workspace = hashlib.sha256(TASK_WORKSPACE.encode()).hexdigest()[:32]
    number = int(hashlib.sha256(f"{session_key}:workspace:{workspace}".encode()).hexdigest()[:20], 16)
    digits = ""
    while number:
        number, digit = divmod(number, 36)
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + digits
    return f"oc-{digits:0>16}"


class Sandbox:
    def __init__(self, kind, provider=None):
        self.kind, self.provider = kind, provider
        self.name = f"m-{kind}-{uuid.uuid4().hex[:8]}"  # names are at most 19 chars

    def __enter__(self):
        create_sandbox(self.name, POLICIES / f"job-{self.kind}.yaml", self.provider)
        self.put(HERE / "jobs", "/tmp")  # a directory lands inside DEST: /tmp/jobs
        return self

    def __exit__(self, *exc):
        print_denials(self.name)
        sh("openshell", "sandbox", "delete", self.name, check=False)

    def run(self, script, check=True):
        return sh("openshell", "sandbox", "exec", self.name, "--", "sh", "-c", script, check=check)

    def result(self, script):
        out = self.run(script).stdout
        lines = [line for line in out.splitlines() if line.startswith(MARK)]
        if not lines:
            raise RuntimeError(f"{self.name}: no result in {out[-1500:]}")
        return json.loads(lines[-1][len(MARK):])

    def put(self, local, dest):
        sh("openshell", "sandbox", "upload", "--no-git-ignore", self.name, str(local), dest)

    def put_text(self, text, dest):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write(text)
        self.put(f.name, dest)

    def get(self, path, dest):
        # By cat, not sandbox download: download only reads below /sandbox.
        Path(dest).write_text(self.run(f"cat {path}").stdout)


def clone(repo, ref, path, depth=1):
    shallow = f"--depth {depth} " if depth else ""
    return f"rm -rf {path} && git clone -q {shallow}-b {ref} {GIT}/{repo}.git {path}"


class Origin:
    """The repo on Gitea, reached with the claw token.

    Commits made in the fix sandbox arrive as a git bundle. The clone is bare: nothing is
    checked out, so no code from the repo can run here.
    """

    def __init__(self, repo, path):
        self.path, self.pushed = path, None
        sh("git", "clone", "-q", "--bare", f"{GIT}/{repo}.git", path)
        self.main = self.git("rev-parse", "refs/heads/main").stdout.strip()

    def git(self, *args, check=True):
        return sh("git", "-C", self.path, *args, check=check)

    def push(self, fix):
        """Push the fix sandbox's HEAD to BRANCH."""
        out = fix.run("cd /tmp/r && test $(git rev-list --count origin/main..HEAD) = 0 || "
                      "(git bundle create -q /tmp/out.bundle HEAD ^origin/main && base64 -w0 /tmp/out.bundle)").stdout
        commit = self.main
        if out.strip():
            with tempfile.NamedTemporaryFile() as f:
                f.write(base64.b64decode(out))
                f.flush()
                self.git("fetch", "-q", f.name, "HEAD")
            commit = self.git("rev-parse", "FETCH_HEAD").stdout.strip()
        # Checked here too: OpenClaw can run commands in the sandbox the commits come from.
        # -z and --no-renames: no quoted paths, and a file moved away from CI is listed too.
        changed = self.git("diff", "--name-only", "-z", "--no-renames", f"{self.main}...{commit}").stdout.split("\0")
        if any(f.startswith(CI) for f in changed):
            raise RuntimeError(f"not pushed, {commit[:8]} changes CI files")
        self.pushed = commit
        self.push_again()

    def push_again(self):
        self.git("push", "-q", "-f", "origin", f"{self.pushed}:refs/heads/{BRANCH}")

    def delete(self, ref):
        self.git("push", "-q", "origin", "--delete", f"refs/heads/{ref}", check=False)

    def heads(self, pattern):
        """{branch: commit} on Gitea now."""
        rows = [line.split() for line in self.git("ls-remote", "origin", f"refs/heads/{pattern}").stdout.splitlines()]
        return {ref.removeprefix("refs/heads/"): commit for commit, ref in rows}


def gitea(method, path, body=None):
    req = urllib.request.Request(f"{API}/{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"token {os.environ['GITEA_TOKEN']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            code, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        code, text = e.code, e.read().decode()
    return code, (json.loads(text) if text.strip().startswith(("{", "[")) else text)


def check(test, repo, ref, fingerprints=None):
    extra = f" '{json.dumps(fingerprints)}'" if fingerprints else ""
    return test.result(clone(repo, ref, "/tmp/c") + f" && python3 /tmp/jobs/check.py /tmp/c{extra}")


def relax_pin(fix):
    """Commit a looser .python-version when the image lacks the pinned patch release."""
    pin = fix.result("python3 /tmp/jobs/python_pin.py /tmp/r").get("pin")
    if not pin:
        return []
    fix.run(f"cd /tmp/r && git commit -q -m 'python: pin {pin[1]} instead of {pin[0]}' -- .python-version")
    note = f"`.python-version`: {pin[0]} -> {pin[1]}, so any installed {pin[1]} patch release works"
    print(f"  {note}")
    return [note]


def bump(targets, fix):
    """Commit fixable package bumps on the local branch in the fix sandbox."""
    bumped, failed = {}, {}
    for pkg, t in sorted(targets.items()):
        r = fix.run(f"cd /tmp/r && uv lock -q -P '{pkg}=={t['target']}' 2>&1", check=False)
        if r.returncode == 0:
            bumped[pkg] = t
        else:
            failed[pkg] = r.stdout.strip()[-300:]  # a failed uv lock leaves uv.lock as it was
    if not bumped:
        return bumped, failed
    with tempfile.TemporaryDirectory() as d, Sandbox("relock") as relock:
        fix.get("/tmp/old.lock", f"{d}/old.lock")
        fix.get("/tmp/r/uv.lock", f"{d}/new.lock")
        relock.put(f"{d}/old.lock", "/tmp/old.lock")
        relock.put(f"{d}/new.lock", "/tmp/new.lock")
        res = relock.result("python3 /tmp/jobs/relock.py /tmp/old.lock /tmp/new.lock /tmp/fixed.lock")
        relock.get("/tmp/fixed.lock", f"{d}/fixed.lock")
        fix.put(f"{d}/fixed.lock", "/tmp/fixed.lock")
    lines = [f"- {p} {t['version']} -> {t['target']}: {', '.join(t['ids'])}" for p, t in bumped.items()]
    fix.put_text("deps: bump packages with security advisories\n\n" + "\n".join(lines) + "\n", "/tmp/msg.txt")
    # On a kept branch the bumps may already be in: commit only a changed lock.
    fix.run("cd /tmp/r && cp /tmp/fixed.lock uv.lock && (git diff --quiet uv.lock"
            " || (git add uv.lock && git commit -q -F /tmp/msg.txt))")
    print(f"  relock: {res}")
    return bumped, failed


def regressions(base, branch):
    """Why branch is worse than base (empty when it is not)."""
    reasons = []
    if not branch.get("sync"):
        reasons.append("uv sync failed")
    new_fail = sorted(set(branch.get("failed", [])) - set(base.get("failed", [])))
    if new_fail:
        reasons.append(f"new test failures: {', '.join(new_fail[:5])}")
    if (branch.get("tests") or 0) < (base.get("tests") or 0):
        reasons.append(f"tests {base.get('tests')} -> {branch.get('tests')}")
    if branch.get("ruff_count", 0) > base.get("ruff_count", 0):
        reasons.append(f"ruff findings {base.get('ruff_count')} -> {branch.get('ruff_count')}")
    if branch.get("cq_score", 0) < base.get("cq_score", 0) - CQ_TOLERANCE:
        reasons.append(f"cq score {base.get('cq_score'):.3f} -> {branch.get('cq_score'):.3f}")
    return reasons


def next_item(base, branch, tried, tiers):
    """The next thing to fix: a failing test (new ones first), else cq's top defects."""
    for test in [] if "tests" not in tiers else sorted(branch.get("failed", []), key=lambda t: t in base.get("failed", [])):
        if test not in tried:
            where = "also failing on main" if test in base.get("failed", []) else "passes on main"
            return test, f"Make this failing test pass ({where}): {test}"
    for tier in [t for n, t in (("1", "cq_top"), ("2", "cq_top2")) if n in tiers]:
        top = branch.get(tier) or {}
        if top.get("id") and top["id"] not in tried:
            tool = top["id"].split("::")[0]
            extra = next((g for prefix, g in GUIDANCE.items() if tool.startswith(prefix)), "")
            return top["id"], f"Fix these code quality defects reported by cq:\n\n{top.get('message', '')}\n\n{extra}"
    return None


def code(names):
    return ", ".join(f"`{n}`" for n in names)


def label(key, fps):
    """A task's item for people: cq fingerprints (tool::project::file::line hash::rule) or a test name."""
    if not fps:
        return f"failing test `{key}`"
    parts = [fp.split("::") for fp in fps]
    rules = Counter(p[4] for p in parts if len(p) > 4)
    what = ", ".join(rule + (f" x{n}" if n > 1 else "") for rule, n in rules.items())
    files = dict.fromkeys(p[2] for p in parts if len(p) > 2)
    return f"**{parts[0][0]}**" + (f" {what}" if what else "") + (f" in {code(files)}" if files else "")


def item_files(fps):
    return list(dict.fromkeys(p[2] for p in (fp.split("::") for fp in fps or []) if len(p) > 2 and p[2]))


def takes_tests(fps):
    """Coverage and radon items may come with new or changed tests."""
    return bool(fps) and fps[0].startswith(("coverage", "radon"))


def is_test(path):
    p = Path(path)
    return p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "conftest.py" or "tests" in p.parts[:-1]


def out_of_scope(changed, fps):
    """Changed files a cq item does not name. A failing test, or a finding without a file, has no scope."""
    files, tests = item_files(fps), takes_tests(fps)
    if not files and not tests:
        return []
    return [f for f in changed if f not in files and not (tests and is_test(f))]


def scope_note(fps):
    files, tests = item_files(fps), takes_tests(fps)
    if not files and not tests:
        return ""
    allowed = " and ".join([", ".join(files)] * bool(files) + ["test files"] * tests)
    return f"\n\nChange only {allowed}: a commit that touches any other file is rejected."


def cq_ids(res):
    return {(res.get(t) or {}).get("id") for t in ("cq_top", "cq_top2")}


def brief(repo, n, item, task_ref):
    work = f"/tmp/work/{repo.split('/')[1]}-{n}"
    return f"""Maintenance task on {repo}. Start from branch {BRANCH} and push your work to the
new branch {task_ref}. Do not push anywhere else and do not open a PR.

1. git clone -b {BRANCH} {GIT}/{repo}.git {work} && cd {work} && git checkout -b {task_ref} && uv sync
2. {item}
3. Make the smallest change that fixes it. Never weaken, skip or delete tests or checks;
   if a test itself is wrong, fix the test and say why. Do not change uv.lock (uv sync
   rewrites it for the local mirror: git checkout -- uv.lock before committing) or CI files.
4. Verify: uv run --with pytest pytest -q, and ruff check . must not report more findings
   than before your change; for a cq item also cq check . -o llm --skip uv-audit
   (cq is /root/.local/share/uv/tools/python-code-quality/bin/cq). A change that adds a test
   failure, a ruff finding or lowers the cq score is rolled back.
5. Commit with a message saying what and why, then git push origin {task_ref} (never force).
6. Report in three lines: what you changed, the test result, anything suspicious."""


def run_task(repo, n, item, task_ref):
    """Run one task session in a sandbox that holds the write token of this repo only.

    The plugin gives every sandbox it creates the same providers, so it has none. It adopts an
    existing sandbox with the session's name and its creation annotation: create that one first.
    """
    key = f"agent:task:maint-{repo.replace('/', '-')}-{int(time.time())}-{n}"
    sandbox = task_sandbox_name(key)
    before = task_sandboxes()
    body = {"model": "openclaw/task", "messages": [{"role": "user", "content": brief(repo, n, item, task_ref)}]}
    req = urllib.request.Request(OPENCLAW, data=json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {os.environ['OPENCLAW_GATEWAY_TOKEN']}",
        "Content-Type": "application/json", "x-openclaw-session-key": key})
    try:
        create_sandbox(sandbox, TASK_POLICY, f"gitea-git-{repo.split('/')[1]}", "--annotation",
                       f"openclaw.ai/creation-source=v1:{hashlib.sha256(key.encode()).hexdigest()}",
                       "--", "sleep", "infinity")
        with urllib.request.urlopen(req, timeout=TASK_TIMEOUT) as r:
            report = json.load(r)["choices"][0]["message"]["content"] or ""
        # The task's own report, for the run log only (model text stays out of the PR body).
        print("    report: " + " | ".join(report.strip().splitlines()[-6:])[:800])
        return True
    except (OSError, RuntimeError) as e:  # no sandbox, HTTP error or timeout (closing cancels the run)
        print(f"    task: {e}")
        return False
    finally:
        for name in sorted(task_sandboxes() - before):
            print_denials(name)
            if name != sandbox:
                print(f"!! {name}: created by OpenClaw during this task, so without a git token. "
                      "Did a plugin update change how sandboxes are named?")
        # Also ends a session that is still running: nothing can be pushed after this.
        sh("openshell", "sandbox", "delete", sandbox, check=False)


def fix_loop(repo, origin, fix, test, base, branch, max_tasks, tiers):
    """Hand items to claw tasks one at a time; keep only commits that help."""
    tried, notes = set(), []
    for n in range(1, max_tasks + 1):
        item = next_item(base, branch, tried, tiers)
        if not item:
            break
        key, text = item
        tried.add(key)
        fps = next(((branch.get(t) or {}).get("ids") for t in ("cq_top", "cq_top2")
                    if (branch.get(t) or {}).get("id") == key), None)
        name = label(key, fps)
        task_ref = f"claw/task-{uuid.uuid4().hex[:8]}"
        head = fix.run("cd /tmp/r && git rev-parse HEAD").stdout.strip()
        ok = run_task(repo, n, text.rstrip() + scope_note(fps), task_ref)
        got = fix.run(f"cd /tmp/r && git fetch -q origin {task_ref} && git rev-parse FETCH_HEAD", check=False)
        new_head = got.stdout.strip() if got.returncode == 0 else head
        if new_head == head:
            notes.append(f"{name}: no commit (task {'finished' if ok else 'failed or timed out'})")
        elif fix.run(f"cd /tmp/r && git merge-base --is-ancestor {head} FETCH_HEAD", check=False).returncode:
            notes.append(f"{name}: rejected (not based on the branch)")
        else:
            changed = fix.run(f"cd /tmp/r && git diff --name-only {head} FETCH_HEAD").stdout.split()
            res = check(test, repo, task_ref, fps)
            reasons = regressions(branch, res)
            reasons += [f"changed {f}" for f in changed if f.startswith(PROTECTED)]
            outside = [f for f in out_of_scope(changed, fps) if not f.startswith(PROTECTED)]
            if outside:
                reasons.append(f"outside the item: {', '.join(outside[:5])}" + (f" and {len(outside) - 5} more" if len(outside) > 5 else ""))
            if key in res.get("failed", []) or (fps and not res.get("fixed")):
                reasons.append("not fixed")
            if reasons:
                notes.append(f"{name}: rejected ({'; '.join(reasons)})")
            else:
                fix.run("cd /tmp/r && git merge -q --ff-only FETCH_HEAD")
                origin.push(fix)
                branch = res
                done = f"{len(res['fixed'])}/{len(fps)} fixed, " if fps else ""
                notes.append(f"{name}: {done}merged as {new_head[:8]}, changes {code(changed)}")
        origin.delete(task_ref)
        print(f"  task {n}: {notes[-1]}")
    return branch, notes


def mechanical(repo, origin, fix, test, branch):
    """ruff check --fix and ruff format as one commit; kept only if nothing regresses."""
    head = fix.run("cd /tmp/r && git rev-parse HEAD").stdout.strip()
    fix.run("cd /tmp/r && (ruff check --fix -q . || true) && ruff format -q .", check=False)
    if not fix.run("cd /tmp/r && git status --porcelain").stdout.strip():
        return branch, []
    fix.run("cd /tmp/r && git checkout -q -- uv.lock 2>/dev/null; git commit -q -am "
            "'style: ruff check --fix and ruff format'")
    origin.push(fix)
    res = check(test, repo, BRANCH)
    reasons = regressions(branch, res)
    if reasons:
        fix.run(f"cd /tmp/r && git reset -q --hard {head}")
        origin.push(fix)
        note = f"`ruff check --fix` and `ruff format`: rolled back ({'; '.join(reasons)})"
    else:
        note = (f"`ruff check --fix` and `ruff format`: applied, "
                f"ruff findings {branch.get('ruff_count')} -> {res.get('ruff_count')}")
        branch = res
    print(f"  {note}")
    return branch, [note]


def consolidate(repo, origin, fix, test, branch):
    """Merge claw's other open PRs into the branch. Returns (branch, merged {n: ref}, notes)."""
    _, prs = gitea("GET", f"{repo}/pulls?state=open&limit=50")
    others = [p for p in (prs if isinstance(prs, list) else []) if p["user"]["login"] == "claw"
              and p["base"]["ref"] == "main" and p["head"]["ref"].startswith("claw/")
              and p["head"]["ref"] != BRANCH]
    merged, notes = {}, []
    for p in sorted(others, key=lambda p: p["number"]):
        n, ref = p["number"], p["head"]["ref"]
        head = fix.run("cd /tmp/r && git rev-parse HEAD").stdout.strip()
        fix.run(f"cd /tmp/r && git fetch -q origin {ref}")
        changed = fix.run("cd /tmp/r && git diff --name-only HEAD...FETCH_HEAD").stdout.split()
        if any(f.startswith(PROTECTED) for f in changed):
            notes.append(f"#{n} (`{ref}`): left open, changes {code(changed)}")
            continue
        m = fix.run(f"cd /tmp/r && git merge -q --no-edit -m 'Merge #{n} ({ref})' FETCH_HEAD 2>&1", check=False)
        if m.returncode:
            fix.run("cd /tmp/r && git merge --abort", check=False)
            notes.append(f"#{n} (`{ref}`): left open, merge conflict")
            continue
        if fix.run("cd /tmp/r && git rev-parse HEAD").stdout.strip() == head:
            merged[n] = ref
            notes.append(f"#{n} (`{ref}`): already contained")
            continue
        origin.push(fix)
        res = check(test, repo, BRANCH)
        reasons = regressions(branch, res)
        if reasons:
            fix.run(f"cd /tmp/r && git reset -q --hard {head}")
            origin.push(fix)
            notes.append(f"#{n} (`{ref}`): left open ({'; '.join(reasons)})")
        else:
            branch = res
            merged[n] = ref
            notes.append(f"#{n} (`{ref}`): merged, changes {code(changed)}")
        print(f"  consolidate: {notes[-1]}")
    return branch, merged, notes


def close_superseded(repo, origin, merged, number):
    for n, ref in merged.items():
        gitea("POST", f"{repo}/issues/{n}/comments",
              {"body": f"Consolidated into #{number} by the claw maintenance run; closing."})
        gitea("PATCH", f"{repo}/pulls/{n}", {"state": "closed"})
        origin.delete(ref)


def cq_table(base, branch):
    """cq's score per tool and metric, main next to the branch."""
    old, new = base.get("cq_metrics", {}), branch.get("cq_metrics", {})
    rows = [(f"{tool}: {metric}", old.get(tool, {}).get(metric), new.get(tool, {}).get(metric))
            for tool in {**old, **new} for metric in {**old.get(tool, {}), **new.get(tool, {})}]
    rows.append(("**cq score**", base.get("cq_score"), branch.get("cq_score")))
    return ["| cq check | main | this branch |", "| --- | ---: | ---: |"] + [
        f"| {name} | " + " | ".join("-" if v is None else f"{v:.3f}" for v in values) + " |" for name, *values in rows]


def pr_body(bumped, failed, before, after, base, branch, notes, commits, reasons):
    out = ["Automated maintenance by claw (orchestrator/claw_maint.py).", ""]
    if bumped:
        out += ["## Dependency bumps (security advisories)", ""]
        for p, t in bumped.items():
            ids = ", ".join(t["ids"][:8]) + (f" and {len(t['ids']) - 8} more" if len(t["ids"]) > 8 else "")
            out.append(f"- `{p}` {t['version']} -> {t['target']}: {ids}")
        out.append("")
    if failed:
        out += ["## Not bumped", ""]
        out += [f"- `{p}`: {why.splitlines()[-1] if why else 'uv lock failed'}" for p, why in failed.items()]
        out.append("")
    for title, lines in notes.items():
        if lines:
            out += [f"## {title}", ""] + [f"- {n}" for n in lines] + [""]
    unfixable = {p: v["unfixable"] for p, v in after.get("vulns", {}).items() if v.get("unfixable")}
    if unfixable:
        out += ["## Advisories without a fixed version", ""]
        out += [f"- `{p}`: {', '.join(i)}" for p, i in unfixable.items()]
        out.append("")
    out += ["## Commits", "", commits.strip(), "",
            "## Checks (main -> this branch)", "",
            f"- vulnerable packages: {len(before.get('vulns', {}))} -> {len(after.get('vulns', {}))}",
            (f"- tests: {base.get('tests')} run, {len(base.get('failed', []))} failing -> "
             f"{branch.get('tests')} run, {len(branch.get('failed', []))} failing"),
            f"- ruff findings: {base.get('ruff_count')} -> {branch.get('ruff_count')}", "",
            *cq_table(base, branch), ""]
    if branch.get("failed"):
        out += ["Still failing: " + ", ".join(f"`{t}`" for t in branch["failed"][:10]), ""]
    out.append("**Gate: ready to merge.**" if not reasons else "**Gate: not ready.** " + "; ".join(reasons))
    return "\n".join(out)


def maintain(repo, dry_run, max_tasks, tiers, fresh):
    print(f"== {repo}")
    read_only = f"gitea-ro-{repo.split('/')[1]}"  # a read-only deploy token for this repo
    with (tempfile.TemporaryDirectory() as tmp, Sandbox("audit", read_only) as audit,
          Sandbox("fix", read_only) as fix, Sandbox("test", read_only) as test):
        audit.run(clone(repo, "main", "/tmp/main"))
        before = audit.result("python3 /tmp/jobs/audit.py /tmp/main")
        targets = {p: v for p, v in before.get("vulns", {}).items() if v.get("target")}
        print(f"  audit main: {len(before.get('vulns', {}))} vulnerable, {len(targets)} fixable")
        base = check(test, repo, "main")
        print(f"  main: {base.get('tests')} tests, {len(base.get('failed', []))} failing, "
              f"ruff {base.get('ruff_count')}, cq {base.get('cq_score')}")
        fix.run(clone(repo, "main", "/tmp/r", depth=0))
        origin = Origin(repo, f"{tmp}/origin.git")
        if not dry_run:
            # Drop leftover task branches (a late task may have pushed after its run).
            for ref in origin.heads("claw/task-*"):
                origin.delete(ref)
        if fresh:
            fix.run(f"cd /tmp/r && git checkout -q -b {BRANCH} main")
            print("  branch: rebuilt from main (--fresh)")
        else:
            verified = json.loads(STATE.read_text()).get(repo) if STATE.exists() else None
            start = "FETCH_HEAD"
            if fix.run(f"cd /tmp/r && git fetch -q origin {BRANCH}", check=False).returncode == 0 and verified:
                tip = fix.run("cd /tmp/r && git rev-parse FETCH_HEAD").stdout.strip()
                if tip != verified:
                    print(f"  branch: dropping commits after the last verified head {verified[:8]}")
                    start = verified
            keep = fix.run(f"cd /tmp/r && git checkout -q -b {BRANCH} {start} && git merge -q --no-edit main",
                           check=False)
            if keep.returncode:
                fix.run(f"cd /tmp/r && (git merge --abort; true) && git checkout -q -f main"
                        f" && git checkout -q -B {BRANCH} main")
                print("  branch: rebuilt from main" + (" (merge conflict)" if "CONFLICT" in keep.stdout else ""))
            else:
                print("  branch: kept, main merged in")
        pin_notes = relax_pin(fix)
        fix.run("cd /tmp/r && cp uv.lock /tmp/old.lock")
        bumped, failed = bump(targets, fix) if targets else ({}, {})
        print(f"  bumped {sorted(bumped)}; failed {sorted(failed)}")
        if dry_run:
            print(fix.run("cd /tmp/r && git log --stat --format=%B main..HEAD | head -40").stdout)
            return "dry run: nothing pushed, no tasks"
        origin.push(fix)
        branch = check(test, repo, BRANCH)
        print(f"  branch: {len(branch.get('failed', []))} failing, ruff {branch.get('ruff_count')}, "
              f"cq {branch.get('cq_score')}, next {sorted(i for i in cq_ids(branch) if i)}")
        branch, merged, merge_notes = consolidate(repo, origin, fix, test, branch)
        branch, mech_notes = mechanical(repo, origin, fix, test, branch)
        branch, notes = fix_loop(repo, origin, fix, test, base, branch, max_tasks, tiers)
        notes = {"Consolidated PRs": merge_notes, "Mechanical fixes": pin_notes + mech_notes, "Fix tasks": notes}
        # The last commit pushed here is the verified one: overwrite anything pushed to the
        # branch meanwhile (seen: a timed-out task session resumed and force-pushed).
        head = origin.pushed
        if origin.heads(BRANCH).get(BRANCH) != head:
            print("  branch: overwriting commits pushed outside this run")
            origin.push_again()
        if head == origin.main:
            origin.delete(BRANCH)
            return "nothing to change"
        audit.run(clone(repo, BRANCH, "/tmp/branch"))
        after = audit.result("python3 /tmp/jobs/audit.py /tmp/branch")
        reasons = regressions(base, branch)
        left = [p for p, v in after.get("vulns", {}).items() if v.get("target")]
        if left:
            reasons.append(f"fixable advisories left: {', '.join(left)}")
        commits = origin.git("log", "--format=- %h %s", f"{origin.main}..{head}").stdout
        body = pr_body(bumped, failed, before, after, base, branch, notes, commits, reasons)
        title = "claw: maintenance"
        _, prs = gitea("GET", f"{repo}/pulls?state=open&limit=50")
        pr = next((p for p in prs if p["head"]["ref"] == BRANCH), None) if isinstance(prs, list) else None
        if pr:
            gitea("PATCH", f"{repo}/pulls/{pr['number']}", {"title": title, "body": body})
        else:
            code, pr = gitea("POST", f"{repo}/pulls",
                             {"title": title, "body": body, "head": BRANCH, "base": "main"})
            if code >= 300:
                raise RuntimeError(f"PR create {code}: {pr}")
        close_superseded(repo, origin, merged, pr["number"])
        state = "success" if not reasons else "failure"
        saved = json.loads(STATE.read_text()) if STATE.exists() else {}
        STATE.write_text(json.dumps({**saved, repo: head}))
        gitea("POST", f"{repo}/statuses/{head}",
              {"state": state, "context": "claw/gate",
               "description": "ready to merge" if not reasons else "; ".join(reasons)[:140]})
        print(f"  PR #{pr['number']}: gate {state} {reasons}")
        return f"PR #{pr['number']} {state}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="bump and relock, but push nothing")
    ap.add_argument("--fresh", action="store_true", help="drop the earlier work on claw/maintenance, start from main")
    ap.add_argument("--max-tasks", type=int, default=5, help="claw fix tasks per repo (default 5)")
    ap.add_argument("--tiers", default="tests,1,2",
                    help="what claw tasks work on: tests, 1 (compile, ruff, ty, interrogate), "
                         "2 (coverage, radon); default tests,1,2")
    ap.add_argument("repos", nargs="*", help="default: CLAW_REPOS")
    args = ap.parse_args()
    repos = args.repos or os.environ["CLAW_REPOS"].split(",")
    failed = False
    # Long-lived sandboxes keep the policy they were created with: report, and delete by hand.
    for name in sorted(task_sandboxes()):
        try:
            drift = check_policy(name, TASK_POLICY, None)
        except RuntimeError as e:  # pruned since it was listed
            print(f"!! {name}: policy not checked: {e}")
            continue
        if drift:
            print(f"!! {name}: live policy differs from the task policy: {'; '.join(drift)}")
    for repo in repos:
        try:
            print(f"  -> {maintain(repo, args.dry_run, args.max_tasks, args.tiers.split(','), args.fresh)}")
        except Exception as e:  # noqa: BLE001 -- one broken repo must not stop the others
            failed = True
            print(f"  !! {repo}: {e}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
