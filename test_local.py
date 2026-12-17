"""Offline tests for routing and the native checkout/patch lifecycle."""

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import local_agent
import transport


class Connection:
    def __init__(self, host, *args, **kwargs):
        self.host = host
        self.sock = self
        self.closed = False

    def connect(self):
        if self.host == "offline":
            raise ConnectionRefusedError

    def getpeercert(self, binary_form):
        return self.host.encode()

    def settimeout(self, n):
        pass

    def close(self):
        self.closed = True


class TestLocal(unittest.TestCase):
    @patch("transport.http.client.HTTPSConnection", Connection)
    def test_route_order(self):
        cfg = dict(
            pin=hashlib.sha256(b"valid").hexdigest(),
            endpoints=["https://offline:1", "https://wrong:8000", "https://valid:9010"],
        )
        self.assertEqual(transport.connect(cfg)[1], cfg["endpoints"][2])
        with self.assertRaises(ConnectionError):
            transport.connect(dict(cfg, endpoints=cfg["endpoints"][:2]))
        with self.assertRaises(ValueError):
            transport.connect(dict(cfg, endpoints=["http://valid:443"]))

    def test_patch(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(local_agent, "ROOT", Path(d)),
        ):
            repo = Path(d) / "repo with spaces"
            subprocess.check_call(["git", "init", "-q", str(repo)])

            def git(*args):
                return local_agent.git(repo, *args)

            (repo / "code").write_text("base\n")
            git("add", "code")
            git(
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@localhost",
                "commit",
                "-qm",
                "init",
            )
            (repo / "code").write_text("uncommitted\n")
            cfg = dict(project="test", repo=str(repo))
            q = dict(
                action="start",
                model="iq4",
                message="work",
                base=git("rev-parse", "HEAD").decode().strip(),
            )
            with (
                patch.object(local_agent, "probe"),
                patch.object(local_agent, "send", lambda j, q: j),
            ):
                j = local_agent.dispatch(cfg, q)
            self.assertEqual((j / "work/code").read_text(), "base\n")
            (j / "work/new").write_text("hello\n")
            result = local_agent.dispatch(cfg, dict(action="patch", job=j.name))
            import base64

            diff = base64.b64decode(result["patch"])
            self.assertIn(b"+hello", diff)
            self.assertEqual((repo / "code").read_text(), "uncommitted\n")
            self.assertFalse((repo / "new").exists())
            git("worktree", "remove", "--force", str(j / "work"))


if __name__ == "__main__":
    unittest.main()
