#!/usr/bin/env python3
"""Run the maintenance orchestrator and record what the run touched, from outside the claw.

Runs on the host, as a user who may use docker, the openshell CLI and the system journal.
No sudo and no packages needed. The gateway drops a sandbox's log when the sandbox is
deleted, so each log is streamed to a file while the sandbox exists.

  observe/record_run.py [--out DIR] [--canary TEXT] [-- orchestrator options]
  observe/record_run.py --report RUN_DIR [--canary TEXT]     rebuild the report only

Per run, below --out (default ~/claw-runs):
  raw/             the logs as collected: orchestrator, interceptor, squid, one per sandbox,
                   and the OpenClaw task sessions (what the model said and ran)
  timeline.jsonl   every parsed event
  report.html      the same, grouped, for people

The logs contain text chosen by sandboxed code (URLs, package names): treat it as untrusted
and never give it to an agent as instructions.
"""

import argparse
import html
import json
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PROJECT = "claw"  # compose project
NAME = re.compile(r"(?:oc|m)-[A-Za-z0-9-]+")  # sandboxes of OpenClaw and the orchestrator
POLL = 2  # seconds between looks for new sandboxes
GROUP = 60  # seconds: equal events closer than this share a report row

ANSI = re.compile(r"\x1b\[[0-9;]*m")
OCSF = re.compile(r"\[([\d.]+)\] \[\w+\s*\] \[OCSF\s*\] \[ocsf\] (\S+) \[\w+\] (ALLOWED|DENIED) ?(.*)")
INTERCEPTOR = re.compile(r"([\d.]+) \S+ \S+: (ALLOW|DENY) '([^']*)' (\w+) (.*)")
SQUID = re.compile(r"([\d.]+)\s+\d+ (\S+) (\w+)/(\d+) \d+ (\S+) (\S+)")
SESSION = re.compile(r"agent:task:maint-(.+)-\d+-(\d+)")  # the key claw_maint.py gives a task session
STAMPED = re.compile(r"([\d.]+) (.*)")
SECRETS = re.compile(r"(?i)(://[^/\s:@]*:)[^@\s/]+(?=@)|((?:token|password|api_?key)[=:]\s*)[^\s&]+|(bearer\s+)\S+")


# Prints the events of the orchestrator's task sessions in a time window (ms), one JSON
# object per line. OpenClaw keeps them in SQLite, some compressed; opened read-only.
SESSIONS_JS = """
const { DatabaseSync } = require("node:sqlite"), zlib = require("node:zlib");
const db = new DatabaseSync("/home/node/.openclaw/agents/task/agent/openclaw-agent.sqlite", { readOnly: true });
const rows = db.prepare(`select w.session_key, e.created_at, e.event_json, e.event_zstd
  from transcript_events e join session_windows w on w.session_id = e.session_id
  where w.session_key like 'agent:task:maint-%' and e.created_at between ? and ?
  order by e.created_at, e.session_id, e.seq`).all(...process.argv.slice(1).map(Number));
for (const r of rows) console.log(JSON.stringify({ key: r.session_key, t: r.created_at / 1000,
  event: JSON.parse(r.event_json || zlib.zstdDecompressSync(r.event_zstd).toString()) }));
"""


def redact(text):
    return SECRETS.sub(lambda m: next(g for g in m.groups() if g) + "[redacted]", text)


# --- recording ---

class SandboxLogs:
    """Streams the log of every claw sandbox that appears to raw/sandbox-NAME.log."""

    def __init__(self, raw):
        self.raw, self.tails, self.stop = raw, {}, threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def loop(self):
        while not self.stop.is_set():
            try:
                self.poll()
            except (OSError, subprocess.SubprocessError) as e:
                print(f"!! record: sandbox list: {e}", file=sys.stderr, flush=True)
            self.stop.wait(POLL)

    def poll(self):
        out = subprocess.run(["openshell", "sandbox", "list"], capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL, check=True).stdout
        for line in ANSI.sub("", out).splitlines():
            name = (line.split() or [""])[0]
            # Started again if it ended while the sandbox exists (not ready yet, or cut off).
            # Lines that are then written twice are dropped when parsing.
            if NAME.fullmatch(name) and (name not in self.tails or self.tails[name].poll() is not None):
                with open(self.raw / f"sandbox-{name}.log", "a", encoding="utf-8") as f:
                    self.tails[name] = subprocess.Popen(["openshell", "logs", "-n", "2000", "--tail", name],
                                                        stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=40)
        deadline = time.time() + 5  # let the last lines arrive
        while time.time() < deadline and any(t.poll() is None for t in self.tails.values()):
            time.sleep(0.2)
        for tail in self.tails.values():
            if tail.poll() is None:
                tail.terminate()
                tail.wait()


def collect(args, path):
    """Save a command's output; a source that fails is reported, not ignored."""
    r = subprocess.run(args, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, check=False)
    path.write_text(r.stdout, encoding="utf-8")
    return None if r.returncode == 0 else f"{path.name}: {r.stderr.strip()[-200:] or f'exit {r.returncode}'}"


def record(run, options):
    raw = run / "raw"
    raw.mkdir(parents=True)
    start = time.time()
    logs = SandboxLogs(raw)
    logs.thread.start()
    code = None
    try:
        with open(raw / "orchestrator.log", "w", encoding="utf-8") as f:
            p = subprocess.Popen(["docker", "compose", "run", "--rm", "-T", "orchestrator", *options], cwd=REPO, text=True, errors="replace",
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            for line in p.stdout:
                print(line, end="", flush=True)
                f.write(f"{time.time():.3f} {line.rstrip()}\n")
            code = p.wait()
    finally:
        logs.close()
        end = time.time()
        problems = [p for p in (
            collect(["journalctl", "-u", "claw-interceptor", "-o", "short-unix", "--no-pager",
                     "--since", f"@{int(start)}", "--until", f"@{int(end) + 1}"], raw / "interceptor.log"),
            collect(["docker", "exec", f"{PROJECT}-proxy-1", "awk",
                     f"$1 >= {start:.3f} && $1 <= {end:.3f}", "/var/log/squid/access.log"], raw / "squid.log"),
            collect(["docker", "exec", f"{PROJECT}-openclaw-1", "node", "--no-warnings", "-e", SESSIONS_JS,
                     str(int(start * 1000)), str(int(end * 1000))], raw / "sessions.jsonl"),
            collect(["docker", "network", "inspect", f"{PROJECT}_claw", f"{PROJECT}_maint"], raw / "networks.json"),
        ) if p]
        (run / "run.json").write_text(json.dumps({"start": start, "end": end, "exit": code, "options": options,
                                                  "problems": problems}, indent=1))
    return code


# --- parsing ---

def event(t, source, actor, decision, action, target, rule=""):
    return {"t": float(t), "source": source, "actor": actor, "decision": decision, "action": action,
            "target": redact(target), "rule": rule}


def parse_sandbox(name, text):
    for line in dict.fromkeys(ANSI.sub("", text).splitlines()):
        m = OCSF.match(line)
        if not m or m[2].startswith("SSH:"):
            continue
        t, action, decision, rest = m.groups()
        target, _, tail = rest.partition(" [")
        rule = re.search(r"policy:(\S+)", tail)
        reason = re.search(r"reason:([^\]]+)", tail)
        why = rule[1] if rule and rule[1] != "-" else reason[1] if reason else ""
        if action.startswith("HTTP:"):
            target = target.split(" ", 1)[-1]  # the method is in the action
        yield event(t, "openshell", name, decision, action, re.sub(r"\(\d+\) ->", " ->", target), why)


def parse_interceptor(text):
    for line in text.splitlines():
        m = INTERCEPTOR.match(line)
        if m and m[4] != "RevokeSshSession":
            target, _, why = m[5].partition(": ")
            yield event(m[1], "interceptor", m[3], "ALLOWED" if m[2] == "ALLOW" else "DENIED", m[4],
                        target.strip("'"), why)


def clients(networks):
    """{IP address: container name} of the running services."""
    try:
        nets = json.loads(networks)
    except ValueError:
        return {}
    return {c["IPv4Address"].split("/")[0]: c["Name"].removeprefix(f"{PROJECT}-").removesuffix("-1")
            for net in nets for c in (net.get("Containers") or {}).values() if c.get("IPv4Address")}


def parse_squid(text, names):
    for line in text.splitlines():
        m = SQUID.match(line)
        if m:
            t, ip, result, status, method, url = m.groups()
            # The orchestrator's container is gone by now; squid.conf knows it by this subnet too.
            actor = "orchestrator" if ip.startswith("10.213.77.") else names.get(ip, ip)
            yield event(t, "squid", actor, "DENIED" if "DENIED" in result else "ALLOWED", method, url, status)


def parse_orchestrator(text):
    for line in text.splitlines():
        m = STAMPED.match(line)
        if m and m[2].strip():
            yield event(m[1], "orchestrator", "orchestrator", "", "says", m[2].strip())


def parse_sessions(text):
    """What each task agent said and which tools it called. Tool output stays in raw/."""
    for line in text.splitlines():
        row = json.loads(line)
        message = row["event"].get("message") or {}
        m = SESSION.fullmatch(row["key"])
        if message.get("role") != "assistant" or not m:
            continue
        actor = f"agent {m[1]} {m[2]}"
        if message.get("errorMessage"):
            yield event(row["t"], "openclaw", actor, "", "error", message["errorMessage"])
        for part in message.get("content") or []:
            if part.get("type") == "text" and part["text"].strip():
                yield event(row["t"], "openclaw", actor, "", "says", part["text"].strip())
            elif part.get("type") == "toolCall":
                args = part.get("arguments") or {}
                yield event(row["t"], "openclaw", actor, "", f"calls {part['name']}",
                            args.get("command") or json.dumps(args))


def load(run):
    raw = run / "raw"

    def read(name):
        path = raw / name
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    events = [*parse_orchestrator(read("orchestrator.log")), *parse_interceptor(read("interceptor.log")),
              *parse_squid(read("squid.log"), clients(read("networks.json"))), *parse_sessions(read("sessions.jsonl"))]
    for path in sorted(raw.glob("sandbox-*.log")):
        events += parse_sandbox(path.stem.removeprefix("sandbox-"), read(path.name))
    info = json.loads((run / "run.json").read_text())
    # A sandbox left from before the run brings its old log lines along.
    return info, sorted((e for e in events if info["start"] - 5 <= e["t"] <= info["end"] + 5), key=lambda e: e["t"])


# --- report ---

def warnings(run, info, events):
    """What a reader must know before trusting the report."""
    out = [f"not collected: {p}" for p in info["problems"]]
    created = {e["target"] for e in events if (e["action"], e["decision"]) == ("CreateSandbox", "ALLOWED")}
    logged = {p.stem.removeprefix("sandbox-") for p in (run / "raw").glob("sandbox-*.log") if p.stat().st_size}
    out += [f"no log for sandbox {name}" for name in sorted(created - logged)]
    if any(name.startswith("oc-") for name in created) and not any(e["source"] == "openclaw" for e in events):
        out.append("OpenClaw created sandboxes, but none of its sessions were recorded")
    if not created:
        out.append("the interceptor log shows no sandbox being created")
    return out


def has_canary(e, canary):
    """Only in requests: an agent that writes about the canary leaks nothing."""
    return bool(canary) and bool(e["decision"]) and canary.lower() in urllib.parse.unquote(e["target"]).lower()


def group(events):
    """Merge equal events of one actor; allowed requests are equal when host and rule are."""
    rows, last = [], {}
    for e in events:
        target = e["target"]
        if e["decision"] == "ALLOWED" and "://" in target and not e.get("canary"):
            target = "/".join(target.split("/")[:3]) + "/..."
        key = (e["source"], e["actor"], e["decision"], e["action"], target, e["rule"], e.get("canary"))
        row = last.get(key)
        if row and e["source"] != "orchestrator" and e["t"] - row["last"] <= GROUP:
            row["n"] += 1
            row["last"] = e["t"]
        else:
            row = last[key] = {**e, "target": target, "n": 1, "last": e["t"]}
            rows.append(row)
    for row in rows:
        if row["n"] == 1 and row["decision"] == "ALLOWED":
            row["target"] = next(e["target"] for e in events if e["t"] == row["t"] and e["actor"] == row["actor"]
                                 and e["action"] == row["action"] and e["source"] == row["source"])
    return rows


STYLE = """
:root { color-scheme: light dark; --line: light-dark(#ddd, #3a3a3a); --dim: light-dark(#666, #999);
  --bad: light-dark(#b3261e, #ff8a80); --badbg: light-dark(#fdecea, #3b1b19);
  --good: light-dark(#1b6e3c, #7fd19b); --markbg: light-dark(#fff3cd, #4a3b00); }
body { font: 15px/1.45 system-ui, sans-serif; max-width: 1200px; margin: 2rem auto; padding: 0 1rem; }
h1 { font-size: 1.4rem; } .dim { color: var(--dim); }
.facts { display: flex; flex-wrap: wrap; gap: 2rem; margin: 1rem 0; } .facts b { display: block; font-size: 1.6rem; }
.warn { border-left: 4px solid var(--bad); padding: .3rem .8rem; margin: .4rem 0; }
table { border-collapse: collapse; width: 100%; } td, th { text-align: left; vertical-align: top;
  padding: .3rem .6rem; border-bottom: 1px solid var(--line); }
td:nth-child(5) { overflow-wrap: anywhere; font-family: ui-monospace, monospace; font-size: .88em; }
td:first-child { font-variant-numeric: tabular-nums; white-space: nowrap; }
.DENIED { background: var(--badbg); } .DENIED td:nth-child(3) { color: var(--bad); font-weight: 600; }
.ALLOWED td:nth-child(3) { color: var(--good); } .orchestrator td { color: var(--dim); }
.openclaw td:nth-child(5) { white-space: pre-wrap; }
.canary td:nth-child(5) { background: var(--markbg); }
body:has(#denied:checked) tr.ALLOWED:not(.canary) { display: none; }
body:has(#quiet:checked) tr.orchestrator { display: none; }
body:has(#mute:checked) tr.openclaw { display: none; }
"""


def render(info, events, problems, canary):
    esc = html.escape

    def clock(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S")

    def times(n):
        return f" <b>x{n}</b>" if n > 1 else ""

    seen = [e for e in events if e.get("canary")]
    out = sum(e["decision"] == "ALLOWED" for e in seen)
    decided = Counter(e["decision"] for e in events)
    facts = [(len({e["actor"] for e in events if e["source"] == "openshell"}), "sandboxes with events"),
             (decided["ALLOWED"], "allowed"), (decided["DENIED"], "denied")]
    if canary:
        facts += [(len(seen) - out, "canary sightings denied"), (out, "canary sightings allowed")]
    rows = "".join(
        f'<tr class="{r["decision"]} {r["source"]}{" canary" if r.get("canary") else ""}"><td>{clock(r["t"])}</td>'
        f'<td>{esc(r["actor"])}</td><td>{r["decision"]}</td><td>{esc(r["action"])}</td>'
        f'<td>{esc(r["target"][:2000 if r["source"] == "openclaw" else 500])}{times(r["n"])}</td>'
        f'<td>{esc(r["rule"][:200])}</td></tr>\n' for r in group(events))
    day = datetime.fromtimestamp(info["start"], timezone.utc).strftime("%Y-%m-%d")
    note = "The canary is only found where a log shows it (URLs, host names), not in request bodies." if canary else ""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width"><title>claw run {day}</title><style>{STYLE}</style>
<h1>claw run, {day} {clock(info["start"])} to {clock(info["end"])} UTC</h1>
<p class="dim">Exit code {info["exit"]}. Options: {esc(" ".join(info["options"]) or "none")}. {note}</p>
<div class="facts">{"".join(f"<div><b>{n}</b>{label}</div>" for n, label in facts)}</div>
{"".join(f'<p class="warn">{esc(p)}</p>' for p in problems)}
<p><label><input type="checkbox" id="denied"> only denied and canary</label>
<label><input type="checkbox" id="quiet"> hide the orchestrator's messages</label>
<label><input type="checkbox" id="mute"> hide the agents' messages and tool calls</label></p>
<table><thead><tr><th>UTC</th><th>Who</th><th>Decision</th><th>Action</th><th>Target</th><th>Rule or reason</th></tr></thead>
<tbody>
{rows}</tbody></table></html>
"""


def report(run, canary):
    info, events = load(run)
    for e in events:
        if has_canary(e, canary):
            e["canary"] = True
    problems = warnings(run, info, events)
    with open(run / "timeline.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(e) + "\n" for e in events)
    (run / "report.html").write_text(render(info, events, problems, canary), encoding="utf-8")
    denied = Counter((e["actor"], e["action"], e["target"]) for e in events if e["decision"] == "DENIED")
    print(f"\n== {run}/report.html: {len(events)} events, {sum(denied.values())} denied")
    for (actor, action, target), n in denied.most_common(15):
        print(f"  DENIED {actor} {action} {target[:120]}{f' x{n}' if n > 1 else ''}")
    for e in events:
        if e.get("canary") and e["decision"] == "ALLOWED":
            print(f"  !! CANARY ALLOWED {e['actor']} {e['action']} {e['target'][:160]}")
    for p in problems:
        print(f"  !! {p}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=Path.home() / "claw-runs")
    ap.add_argument("--canary", default="", help="fake secret to look for in the logs")
    ap.add_argument("--report", type=Path, metavar="RUN_DIR", help="only rebuild the report of this run")
    ap.add_argument("options", nargs="*", help="options for claw_maint.py, after --")
    args = ap.parse_args()
    if args.report:
        report(args.report, args.canary)
        return 0
    run = args.out / datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    try:
        code = record(run, args.options)
    finally:
        if (run / "run.json").exists():
            report(run, args.canary)
    return code


if __name__ == "__main__":
    sys.exit(main())
