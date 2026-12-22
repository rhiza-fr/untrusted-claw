"""Tests for render.py: python3 test_render.py (standard library only)."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from string import Template

import render

SITE = {"GITEA_URL": "http://gitea.example.com", "GITEA_IP": "192.0.2.10",
        "MODEL_BASE_URL": "http://model.example.com:8080/v1", "MODEL_IP": "192.0.2.20", "MODEL_NAME": "m",
        "CLAW_REPOS": "a/one,b/two", "SANDBOX_IMAGE": "claw-sandbox:0123456789ab"}


class Render(unittest.TestCase):
    def test_http_site(self):
        files = render.render(SITE)
        self.assertIn("acl gitea_port port 80\nhttp_access allow orchestrator gitea gitea_port !CONNECT", files["proxy/squid.conf"])
        self.assertIn("acl allowed_ip dst 192.0.2.20/32", files["proxy/squid.conf"])
        self.assertIn('repos = ["one", "two"]', files["openshell/interceptor/rules.toml"])
        self.assertNotIn("model.example.com", files["openshell/policies/task.yaml"])  # the sandbox never calls the model
        for name in ("openshell/policies/job-test.yaml", "openshell/policies/job-audit.yaml"):
            self.assertIn("host: gitea.example.com\n        port: 80\n", files[name])
            self.assertIn("allowed_ips: [192.0.2.10/32]", files[name])

    def test_https_site(self):
        files = render.render({**SITE, "GITEA_URL": "https://gitea.example.com"})
        self.assertIn("acl gitea_port port 443\nhttp_access allow orchestrator gitea gitea_port CONNECT", files["proxy/squid.conf"])
        self.assertIn("port: 443", files["openshell/profiles/gitea-lan-git.yaml"])

    def test_nothing_is_left_to_fill_in(self):
        for name, text in render.render(SITE).items():
            self.assertNotIn("${", text, name)

    def test_bad_settings_are_refused(self):
        for key, value in (("GITEA_URL", ""), ("GITEA_URL", "gitea.example.com"), ("GITEA_URL", "https://example.com/gitea"),
                           ("GITEA_URL", "https://gitea.example.com/"), ("GITEA_IP", "gitea.example.com"),
                           ("MODEL_IP", "0.0.0.0/0"), ("CLAW_REPOS", "a/one, b/two"), ("CLAW_REPOS", "a/one,b/one"),
                           ("SANDBOX_IMAGE", "")):
            with self.subTest(key=key, value=value), self.assertRaises(SystemExit):
                render.render({**SITE, key: value})



# (policy, provider profile attached to its sandboxes, boundary)
CONTAINED = (("job-test", "gitea-lan-ro", "offline"), ("job-fix", "gitea-lan-ro", "offline"),
             ("job-audit", "gitea-lan-ro", "metadata"), ("job-relock", None, "metadata"),
             ("task", "gitea-lan-git", "task"))


def with_profile(policy, profile):
    """The policy as a sandbox gets it: the profile's endpoints become one more network rule."""
    if profile is None:
        return policy
    lines = profile.splitlines()
    start = lines.index("endpoints:")
    end = next(i for i, line in enumerate(lines) if line.startswith("binaries:"))
    binaries = lines[end].partition("[")[2].rstrip("]").split(", ")
    return (policy.rstrip("\n") + "\n  _provider:\n" + "".join(f"    {line}\n" for line in lines[start:end])
            + "    binaries:\n" + "".join(f"      - path: {b}\n" for b in binaries))


@unittest.skipUnless(shutil.which("openshell-prover"), "openshell-prover is not installed")
class Boundaries(unittest.TestCase):
    """Every policy, with its provider profile, stays within its boundary in openshell/boundaries."""

    def prove(self, candidate, boundary):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "c.yaml").write_text(candidate, encoding="utf-8")
            Path(tmp, "b.yaml").write_text(boundary, encoding="utf-8")
            return subprocess.run(["openshell-prover", "check", "--timeout", "60s", "--boundary", os.path.join(tmp, "b.yaml"),
                                   os.path.join(tmp, "c.yaml")], capture_output=True, text=True)

    def setUp(self):
        self.files = render.render(SITE)
        known = render.values(SITE)
        self.boundaries = {path.stem: Template(path.read_text(encoding="utf-8")).substitute(known)
                           for path in (render.ROOT / "openshell/boundaries").glob("*.yaml")}

    def candidate(self, policy, profile):
        return with_profile(self.files[f"openshell/policies/{policy}.yaml"],
                            profile and self.files[f"openshell/profiles/{profile}.yaml"])

    def test_within_boundary(self):
        for policy, profile, boundary in CONTAINED:
            with self.subTest(policy=policy):
                result = self.prove(self.candidate(policy, profile), self.boundaries[boundary])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_wider_policy_is_caught(self):
        # A test job given the profile that can push.
        result = self.prove(self.candidate("job-test", "gitea-lan-git"), self.boundaries["offline"])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
