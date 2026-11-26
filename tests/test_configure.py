import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"


class Configure(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="global config ")
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.env = {
            **os.environ,
            "DB_GUARD": "on",
            "HAS_NODE": "1",
            "IS_WINDOWS": "0",
            "HOOK_BASH": "",
            "HOOK_PYTHON": "",
            "TWENTYFIRST_API_KEY": 'example-"key',
            "GITHUB_PAT": "example-token",
        }

    def run_config(self, *args, **env):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "configure.py"), *map(str, args)],
            env=self.env | env, check=True, text=True, capture_output=True,
        ).stdout

    def test_claude_user_mcp_preserves_existing_servers_and_custom_endpoints(self):
        file = self.root / ".claude.json"
        file.write_text(json.dumps({"mcpServers": {
            "personal": {"type": "stdio", "command": "test-server"},
            "github": {"type": "http", "url": "https://example.invalid/mcp"},
            "playwright": {"type": "stdio", "command": "npx", "args": ["@playwright/mcp@latest"]},
        }, "projects": {"/test": {"hasTrustDialogAccepted": True}}}))
        output = self.run_config("claude-mcp", file)
        self.assertNotIn("example-token", output)
        before = file.read_bytes()
        config = json.loads(before)
        servers = config["mcpServers"]
        self.assertEqual(servers["21st"]["headers"], {"x-api-key": 'example-"key'})
        self.assertEqual(servers["playwright"]["args"], ["-y", "@playwright/mcp@latest"])
        self.assertEqual(servers["shadcn"]["args"], ["-y", "shadcn@latest", "mcp"])
        self.assertEqual(servers["magicui"]["type"], "stdio")
        self.assertEqual(servers["personal"]["command"], "test-server")
        self.assertNotIn("headers", servers["github"])
        self.assertTrue(config["projects"]["/test"]["hasTrustDialogAccepted"])
        self.run_config("claude-mcp", file)
        self.assertEqual(file.read_bytes(), before)

    def test_windows_mcp_runs_through_cmd(self):
        file = self.root / ".claude.json"
        self.run_config("claude-mcp", file, IS_WINDOWS="1")
        server = json.loads(file.read_text())["mcpServers"]["shadcn"]
        self.assertEqual(server["command"], "cmd")
        self.assertEqual(server["args"], ["/c", "npx", "-y", "shadcn@latest", "mcp"])

    def test_claude_settings_replaces_managed_hooks_and_preserves_custom_hooks(self):
        file = self.root / "settings.json"
        personal = {"type": "command", "command": 'test -x "~/.claude/hooks/db-guard.py"'}
        file.write_text(json.dumps({"hooks": {
            "SessionStart": [{"hooks": [
                {"type": "command", "command": "~/.claude/hooks/vault-context.sh"}, personal,
            ]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [
                {"type": "command", "command": "~/.claude/hooks/db-guard.py"}, personal,
            ]}],
            "Stop": [{"hooks": [personal]}],
        }}))
        args = ("settings", file, "--target", "claude", "--hooks-dir", self.root / "hooks")
        self.run_config(*args, DB_GUARD="off")
        hooks = json.loads(file.read_text())["hooks"]
        self.assertEqual(hooks["PreToolUse"], [{"matcher": "Bash", "hooks": [personal]}])
        self.assertEqual(hooks["Stop"], [{"hooks": [personal]}])
        self.assertEqual(hooks["SessionStart"][0], {"hooks": [personal]})
        self.assertEqual(hooks["SessionStart"][1]["hooks"][0]["command"],
                         f"'{self.root}/hooks/vault-context.sh'")
        self.assertIn("unchanged", self.run_config(*args, DB_GUARD="off"))

    def test_codex_settings_preserve_custom_entries_when_migrating_old_link(self):
        file = self.root / "hooks.json"
        rendered = self.root / "rendered.json"
        current = self.root / "old-hooks.json"
        custom = {"hooks": [{"type": "command", "command": "echo personal"}]}
        previous = {"hooks": {"Stop": [custom]}}
        current.write_text(json.dumps(previous))
        file.symlink_to(current)
        subprocess.run(
            [sys.executable, str(SCRIPTS / "render.py"), "codex", str(self.root / "build")],
            env=self.env | {"CODEX_HOME": str(self.root)}, check=True,
        )
        rendered.write_bytes((self.root / "build/hooks.json").read_bytes())
        args = ("settings", file, "--target", "codex", "--hooks-dir", self.root / "hooks", "--rendered", rendered)
        self.run_config(*args)
        updated = json.loads(file.read_text())["hooks"]
        self.assertFalse(file.is_symlink())
        self.assertEqual(json.loads(current.read_text()), previous)
        self.assertEqual(updated["Stop"], [custom])
        self.assertEqual(len(updated["PreToolUse"]), 1)
        self.assertIn("unchanged", self.run_config(*args))

    def test_shell_escape_does_not_duplicate_hooks_on_reinstall(self):
        file = self.root / "settings.json"
        args = ("settings", file, "--target", "claude", "--hooks-dir", self.root / "O'Reilly/hooks")
        self.run_config(*args)
        self.assertIn("unchanged", self.run_config(*args))

    @unittest.skipUnless(os.name == "posix", "requires POSIX installer and symlinks")
    def test_migration_keeps_relative_agent_links(self):
        repo = self.root / "repo"
        repo.mkdir()
        for name in ("scripts", "core", "targets", "vault"):
            shutil.copytree(SCRIPTS.parent / name, repo / name)
        for name in ("install.sh", ".env.example"):
            shutil.copy2(SCRIPTS.parent / name, repo / name)
        home = self.root / "home"
        claude = home / ".claude"
        claude.mkdir(parents=True)
        old_agents = self.root / "custom" / "agents"
        old_agents.mkdir(parents=True)
        external = old_agents.parent / "custom.md"
        external.write_text("custom agent")
        (old_agents / "external.md").symlink_to("../custom.md")
        (old_agents / "other.md").write_text("another agent")
        (old_agents / "internal.md").symlink_to("other.md")
        (claude / "agents").symlink_to(old_agents, target_is_directory=True)
        (repo / ".env").write_text(f'TARGETS=claude\nCLAUDE_BRAIN_DIR="{home / "vault"}"\n')
        subprocess.run(
            ["bash", str(repo / "install.sh"), "--offline"], cwd=repo,
            env=self.env | {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(claude)}, check=True, capture_output=True,
        )
        self.assertEqual((claude / "agents/external.md").resolve(), external)
        self.assertEqual((claude / "agents/internal.md").readlink(), pathlib.Path("other.md"))
        self.assertEqual((claude / "agents/internal.md").read_text(), "another agent")
