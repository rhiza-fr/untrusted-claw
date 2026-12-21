"""Tests for render.py: python3 test_render.py (standard library only)."""

import unittest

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
        self.assertIn("host: model.example.com\n        port: 8080", files["openshell/policies/task.yaml"])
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


if __name__ == "__main__":
    unittest.main()
