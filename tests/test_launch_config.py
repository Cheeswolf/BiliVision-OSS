import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.launch_config import configure, LOCAL


class LaunchConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    @patch.dict(os.environ, BILIVISION_ACCESS_TOKEN="test", BILIVISION_ALLOW_ANONYMOUS="1")
    def test_local(self):
        env = configure(self.folder)
        self.assertEqual(env["BILIVISION_HOST"], "127.0.0.1")
        self.assertEqual(env["BILIVISION_PUBLIC_URL"], LOCAL)
        self.assertNotIn("BILIVISION_ALLOW_ANONYMOUS", env)
        self.assertNotIn("BILIVISION_ACCESS_TOKEN", env)
        key = "BILIVISION_OAUTH_PASSWORD"
        self.assertTrue(env[key])
        self.assertTrue(env[key] == configure(self.folder)[key])

    def test_remote(self):
        env = configure(self.folder, "MCP.example.com", container=True)
        self.assertEqual(env["BILIVISION_ALLOWED_HOSTS"], "mcp.example.com")
        self.assertEqual(env["BILIVISION_PUBLIC_URL"], "https://mcp.example.com")

    def test_invalid_hosts(self):
        for host in ("*.example.com", "a.com,b.com", "http://a.com", "a.com/path", "a..com"):
            with self.assertRaises(ValueError):
                configure(self.folder, host)

    def test_empty_password(self):
        (self.folder / "oauth_password.txt").touch()
        with self.assertRaises(ValueError):
            configure(self.folder)
