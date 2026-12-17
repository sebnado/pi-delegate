"""Offline checks for existing user configuration and client selection."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import setup_local


class Registration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.exe = self.root / "python"
        self.pi = self.root / "Pi Agent"
        self.claude = self.root / "Claude Code"
        for root in (self.pi, self.claude):
            root.mkdir()
        self.env = dict(PI_CODING_AGENT_DIR=str(self.pi),
                        CLAUDE_CONFIG_DIR=str(self.claude),
                        CODEX_HOME=str(self.root / "codex"))
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch.object(setup_local, "DEST", self.root))
        self.enterContext(patch("shutil.which", side_effect=lambda name: name))
        self.enterContext(patch("setup_local.shared_runtime", return_value=(self.root, "node", "shared-cli")))
        self.run_cli = self.enterContext(patch("setup_local.sp.run"))

    def test_existing_registration_and_skill(self):
        entry = dict(command=str(self.exe), args=[str(self.root / "client.py")])
        content = json.dumps(dict(mcpServers=dict(pi_delegate=entry, other={})))
        configs = [self.pi / "mcp.json", self.claude / ".claude.json"]
        for config in configs:
            config.write_text(content)
        for _ in range(2):
            setup_local.register_clients(self.exe, ["pi", "claude"])
        self.run_cli.assert_not_called()
        for config in configs:
            self.assertEqual(config.read_text(), content)
            self.assertTrue((config.parent / "skills/pi-delegate/SKILL.md").exists())
        self.assertFalse((self.root / "codex").exists())

    def test_local_notification_edits_preserved(self):
        ext = self.pi / "extensions/pi-delegate-notify.ts"
        ext.parent.mkdir()
        ext.write_text("local customization")
        with self.assertRaisesRegex(SystemExit, "Existing file differs"):
            setup_local.register_clients(self.exe, ["pi"])
        self.assertEqual(ext.read_text(), "local customization")
        self.run_cli.assert_not_called()

    def test_conflict(self):
        config = self.pi / "mcp.json"
        config.write_text('{"mcpServers":{"pi_delegate":{"command":"other"}}}')
        with self.assertRaisesRegex(SystemExit, "Different pi_delegate"):
            setup_local.register_clients(self.exe, ["pi"])
        self.run_cli.assert_not_called()

    def test_user_scope(self):
        setup_local.register_clients(self.exe, ["claude"])
        self.assertEqual(self.run_cli.call_args.args[0], [
            "claude", "mcp", "add", "--scope", "user", "pi_delegate",
            "--", str(self.exe), str(self.root / "client.py")])
        self.assertFalse((self.pi / "skills").exists())

    def test_missing_claude_does_not_block_pi(self):
        def add_pi(*args, **kwargs):
            self.assertEqual(args[0][:2], ["node", "shared-cli"])
            entry = dict(command=str(self.exe), args=[str(self.root / "client.py")])
            (self.pi / "mcp.json").write_text(json.dumps(dict(mcpServers=dict(pi_delegate=entry))))

        self.run_cli.side_effect = add_pi
        with patch("shutil.which", return_value=None):
            with self.assertRaisesRegex(SystemExit, "Install Claude Code"):
                setup_local.register_clients(self.exe, ["claude", "pi"])
        self.assertTrue((self.pi / "skills/pi-delegate/SKILL.md").exists())

    def test_missing_pi_entry_is_reported(self):
        with self.assertRaisesRegex(SystemExit, "Pi did not save"):
            setup_local.register_clients(self.exe, ["pi"])
