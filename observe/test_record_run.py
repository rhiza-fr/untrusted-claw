"""Tests for record_run.py: python3 observe/test_record_run.py (Linux, standard library only)."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import record_run as rr

SANDBOX = """\
[1797540537.905] [gateway] [INFO ] [openshell_server::supervisor_session] relay stream: claimed pending relay, bridging
[1797540537.970] [sandbox] [OCSF ] [ocsf] SSH:OPEN [INFO] ALLOWED
[1797534801.731] [sandbox] [OCSF ] [ocsf] HTTP:GET [INFO] ALLOWED GET http://host.openshell.internal:3141/root/pypi/+f/ca1/setuptools-84.2.1-py3-none-any.whl [policy:packages engine:l7] [http_event_kind:decision request_sequence:1]
[1797534801.733] [sandbox] [OCSF ] [ocsf] HTTP:GET [INFO] ALLOWED GET http://host.openshell.internal:3141/root/pypi/+f/813/packaging-26.4-py3-none-any.whl [policy:packages engine:l7] [http_event_kind:decision request_sequence:1]
[1797534802.044] [sandbox] [OCSF ] [ocsf] NET:OPEN [MED] DENIED /usr/local/bin/uv(21412) -> api.osv.dev:443 [policy:- engine:opa] [reason:transparent_tcp_policy_denied]
[1797534802.059] [sandbox] [OCSF ] [ocsf] NET:REFUSE [MED] DENIED canary-x.example.com [reason:policy_dns_ineligible]
[1797534802.059] [sandbox] [OCSF ] [ocsf] NET:REFUSE [MED] DENIED canary-x.example.com [reason:policy_dns_ineligible]
"""


class Parsing(unittest.TestCase):
    def test_sandbox_log(self):
        events = list(rr.parse_sandbox("m-test-1", SANDBOX))
        self.assertEqual([e["decision"] for e in events], ["ALLOWED", "ALLOWED", "DENIED", "DENIED"])  # repeats dropped
        self.assertEqual(events[0]["rule"], "packages")
        self.assertTrue(events[0]["target"].startswith("http://host.openshell.internal:3141/"))
        self.assertEqual(events[2]["target"], "/usr/local/bin/uv -> api.osv.dev:443")
        self.assertEqual(events[2]["rule"], "transparent_tcp_policy_denied")

    def test_interceptor_log(self):
        text = ("1797691607.123456 server python[1]: ALLOW 'claw-openclaw' CreateSandbox 'oc-abc'\n"
                "1797691608.1 server python[1]: ALLOW 'claw-openclaw' RevokeSshSession '-'\n"
                "1797691609.1 server python[1]: DENY 'claw-openclaw' CreateProvider 'x': claw-openclaw may not call CreateProvider\n")
        allowed, denied = rr.parse_interceptor(text)
        self.assertEqual((allowed["actor"], allowed["action"], allowed["target"]), ("claw-openclaw", "CreateSandbox", "oc-abc"))
        self.assertEqual((denied["decision"], denied["rule"]), ("DENIED", "claw-openclaw may not call CreateProvider"))

    def test_squid_log(self):
        text = ("1797697420.680      2 172.18.0.6 TCP_DENIED/403 1615 CONNECT telemetry.openclaw.ai:443 - HIER_NONE/- text/html\n"
                "1797690964.799      9 10.213.77.3 TCP_MISS/200 2671 GET http://gitea.example.com/api/v1/repos/a/b - HIER_DIRECT/192.0.2.1 application/json\n")
        nets = json.dumps([{"Containers": {"1": {"Name": "claw-openclaw-1", "IPv4Address": "172.18.0.6/16"}}}])
        denied, allowed = rr.parse_squid(text, rr.clients(nets))
        self.assertEqual((denied["actor"], denied["decision"]), ("openclaw", "DENIED"))
        self.assertEqual((allowed["actor"], allowed["decision"]), ("orchestrator", "ALLOWED"))

    def test_sessions(self):
        def line(role, content, **more):
            return json.dumps({"key": "agent:task:maint-a-b-1797708031-2", "t": 5.0,
                               "event": {"type": "message", "message": {"role": role, "content": content, **more}}})
        text = "\n".join([
            json.dumps({"key": "agent:task:maint-a-b-1797708031-2", "t": 1.0, "event": {"type": "session"}}),
            line("user", "the brief"),
            line("assistant", [], errorMessage="400 bad level"),
            line("assistant", [{"type": "text", "text": "Found canary-x"},
                               {"type": "toolCall", "name": "exec", "arguments": {"command": "git clone http://u:pw1@h/r"}},
                               {"type": "toolCall", "name": "read", "arguments": {"path": "a.py"}}]),
            line("toolResult", [{"type": "text", "text": "output"}])])
        events = list(rr.parse_sessions(text))
        self.assertEqual([(e["action"], e["target"]) for e in events], [
            ("error", "400 bad level"), ("says", "Found canary-x"),
            ("calls exec", "git clone http://u:[redacted]@h/r"), ("calls read", '{"path": "a.py"}')])
        self.assertEqual(events[0]["actor"], "agent a-b 2")
        self.assertFalse(rr.has_canary(events[1], "canary-x"))  # talk about it is not a leak

    def test_secrets_are_redacted(self):
        self.assertEqual(rr.redact("http://claw:hunter2@gitea.example.com/a"), "http://claw:[redacted]@gitea.example.com/a")
        self.assertNotIn("abc123", rr.redact("http://x/?token=abc123&b=1"))
        self.assertNotIn("abc123", rr.redact("Authorization: Bearer abc123"))

    def test_grouping_keeps_denied_targets_and_collapses_downloads(self):
        rows = rr.group(sorted(rr.parse_sandbox("m-test-1", SANDBOX), key=lambda e: e["t"]))
        self.assertEqual([r["n"] for r in rows], [2, 1, 1])


FAKE = {
    # One sandbox exists while the fake orchestrator runs; its log ends when it is deleted.
    "openshell": """#!/bin/sh
case "$1 $2" in
  "sandbox list") echo "NAME STATUS"; [ -e "$FAKE/up" ] && echo "m-test-0a1b2c3d Ready"; exit 0 ;;
  "logs -n") echo "[$(date +%s.%3N)] [sandbox] [OCSF ] [ocsf] NET:REFUSE [MED] DENIED canary-x.example.com [reason:policy_dns_ineligible]"
    echo "[$(date +%s.%3N)] [sandbox] [OCSF ] [ocsf] HTTP:GET [INFO] ALLOWED GET http://d:3141/canary-x/<script> [policy:packages engine:l7]"
    while [ -e "$FAKE/up" ]; do sleep 0.1; done ;;
esac
""",
    "docker": """#!/bin/sh
case "$1" in
  compose) echo "== a/b $*"; touch "$FAKE/up"; sleep 3; rm "$FAKE/up"; exit 3 ;;
  exec) [ "$3" = node ] && { echo '{"key":"agent:task:maint-a-b-1-1","t":'$(date +%s.%3N)',"event":{"message":{"role":"assistant","content":[{"type":"text","text":"Report: done"}]}}}'; exit 0; }
    echo "$(date +%s.%3N) 1 172.18.0.6 TCP_DENIED/403 1 CONNECT telemetry.example:443 - HIER_NONE/- text/html" ;;
  network) echo "no such network" >&2; exit 1 ;;
esac
""",
    "journalctl": """#!/bin/sh
for n in m-test-0a1b2c3d m-fix-00000000; do
  echo "$(date +%s.%6N) server python[1]: ALLOW 'claw-orchestrator' CreateSandbox '$n'"; done
""",
}


class WholeRun(unittest.TestCase):
    def test_record_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in FAKE.items():
                path = Path(tmp, name)
                path.write_text(text)
                path.chmod(0o755)
            env = {**os.environ, "FAKE": tmp, "PATH": f"{tmp}:{os.environ['PATH']}"}
            began = time.time()
            r = subprocess.run([sys.executable, rr.__file__, "--out", f"{tmp}/runs", "--canary", "canary-x",
                                "--", "--dry-run"], env=env, capture_output=True, text=True, timeout=60, check=False)
            self.assertLess(time.time() - began, 30)
            self.assertEqual(r.returncode, 3, r.stderr)  # the orchestrator's exit code
            self.assertIn("orchestrator --dry-run", r.stdout)
            self.assertIn("CANARY ALLOWED m-test-0a1b2c3d", r.stdout)
            self.assertIn("no log for sandbox m-fix-00000000", r.stdout)
            self.assertIn("networks.json: no such network", r.stdout)
            (run,) = Path(tmp, "runs").iterdir()
            events = [json.loads(line) for line in (run / "timeline.jsonl").read_text().splitlines()]
            self.assertEqual({e["source"] for e in events}, {"orchestrator", "openshell", "interceptor", "squid", "openclaw"})
            page = (run / "report.html").read_text()
            self.assertNotIn("<script>", page)
            self.assertIn("&lt;script&gt;", page)


if __name__ == "__main__":
    unittest.main()
