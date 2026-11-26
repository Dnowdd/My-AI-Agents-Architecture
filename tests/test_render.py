import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
RENDER = REPO / "scripts" / "render.py"
AGENTS = sorted((REPO / "core" / "agents").glob("*.md"))
TIERS = {"deep", "balanced", "fast"}
ACCESS = {"full", "read-only", "no-edit", "vault"}


def core_meta(path):
    front = path.read_text().split("---\n", 2)[1]
    return dict(re.findall(r"^([\w-]+):\s*(.*)$", front, re.M))


def render(target, **env):
    out = pathlib.Path(tempfile.mkdtemp())
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_MODEL", "CODEX_MODEL"))}
    base.update(PROFILE_FILE=str(REPO / "core" / "profile.example.md"), VAULT_DIR="/tmp/vault", **env)
    subprocess.run([sys.executable, str(RENDER), target, str(out)], env=base, check=True)
    return out


class CoreAgents(unittest.TestCase):
    def test_frontmatter_is_complete(self):
        self.assertTrue(AGENTS)
        for path in AGENTS:
            with self.subTest(agent=path.stem):
                meta = core_meta(path)
                self.assertEqual(meta.get("name"), path.stem)
                self.assertTrue(meta.get("description"))
                self.assertIn(meta.get("tier"), TIERS)
                self.assertIn(meta.get("effort"), {"low", "medium", "high", "xhigh", "max"})
                self.assertIn(meta.get("access", "full"), ACCESS)

    def test_bodies_are_toml_safe(self):
        for path in AGENTS:
            self.assertNotIn("'''", path.read_text(), path.name)


class Claude(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("claude")

    def test_rules_have_no_leftover_markers(self):
        text = (self.out / "CLAUDE.md").read_text()
        self.assertNotIn("{{", text)
        self.assertNotIn("<!-- if", text)
        self.assertNotIn("$commit", text)

    def test_every_agent_is_rendered(self):
        for path in AGENTS:
            meta = core_meta(path)
            with self.subTest(agent=meta["name"]):
                text = (self.out / "agents" / f"{meta['name']}.md").read_text()
                front = dict(re.findall(r"^([\w-]+):\s*(.*)$", text.split("---\n", 2)[1], re.M))
                self.assertEqual(front["name"], meta["name"])
                self.assertEqual(front["effort"], meta["effort"])
                self.assertIn("model", front)
                if meta.get("access") == "read-only":
                    self.assertIn("Edit", front.get("disallowedTools", ""))
                    self.assertIn("Write", front.get("disallowedTools", ""))
                if meta.get("access") == "vault":
                    self.assertNotIn("mcp__", front.get("tools", ""))

    def test_agent_scoped_mcp_servers(self):
        out = render("claude", TWENTYFIRST_API_KEY="")
        front = (out / "agents" / "frontend.md").read_text().split("---\n", 2)[1]
        self.assertIn("mcpServers:", front)
        self.assertIn("  - shadcn: {", front)
        self.assertIn("  - magicui: {", front)
        self.assertNotIn("21st", front)
        for path in AGENTS:
            if "claude_mcp" not in core_meta(path):
                self.assertNotIn("mcpServers", (out / "agents" / path.name).read_text().split("---\n", 2)[1])

    def test_keyed_mcp_server_is_private(self):
        out = render("claude", TWENTYFIRST_API_KEY="k-123")
        dest = out / "agents" / "frontend.md"
        self.assertIn('"x-api-key": "k-123"', dest.read_text())
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)

    def test_windows_agent_mcp_uses_cmd_wrapper(self):
        front = (render("claude", IS_WINDOWS="1", TWENTYFIRST_API_KEY="") / "agents" / "frontend.md").read_text()
        self.assertIn('"command": "cmd", "args": ["/c", "npx", "-y", "shadcn@latest", "mcp"]', front)
        no_node = (render("claude", HAS_NODE="0", TWENTYFIRST_API_KEY="") / "agents" / "frontend.md").read_text()
        self.assertNotIn("mcpServers", no_node.split("---\n", 2)[1])

    def test_empty_tier_model_inherits(self):
        out = render("claude", CLAUDE_MODEL_FAST="")
        text = next((out / "agents").glob("scribe.md")).read_text()
        self.assertNotRegex(text.split("---\n", 2)[1], r"(?m)^model:")


class Codex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("codex")

    def test_rules_have_no_leftover_markers(self):
        text = (self.out / "AGENTS.md").read_text()
        self.assertNotIn("{{", text)
        self.assertNotIn("<!-- if", text)
        self.assertNotIn("`/commit`", text)

    def test_every_agent_is_valid_toml(self):
        for path in AGENTS:
            meta = core_meta(path)
            with self.subTest(agent=meta["name"]):
                data = tomllib.loads((self.out / "agents" / f"{meta['name']}.toml").read_text())
                self.assertEqual(data["name"], meta["name"])
                self.assertTrue(data["developer_instructions"].strip())
                self.assertIn(data["model_reasoning_effort"], {"low", "medium", "high", "xhigh"})
                if meta.get("access") == "read-only":
                    self.assertEqual(data.get("sandbox_mode"), "read-only")
                if meta.get("access") == "vault":
                    self.assertEqual(data["sandbox_workspace_write"]["writable_roots"], ["/tmp/vault"])

    def test_hooks_json(self):
        hooks = json.loads((self.out / "hooks.json").read_text())["hooks"]
        self.assertIn("SessionStart", hooks)
        self.assertIn("PreToolUse", hooks)
        off = json.loads((render("codex", DB_GUARD="off") / "hooks.json").read_text())["hooks"]
        self.assertNotIn("PreToolUse", off)

    def test_windows_hooks_use_explicit_interpreters(self):
        out = render("codex", CODEX_HOME="C:/Users/u/.codex", HOOK_BASH="C:/Git/bin/bash.exe", HOOK_PYTHON="C:/Py/python.exe")
        hooks = json.loads((out / "hooks.json").read_text())["hooks"]
        self.assertEqual(hooks["SessionStart"][0]["hooks"][0]["command"],
                         '"C:/Git/bin/bash.exe" "C:/Users/u/.codex/hooks/vault-context.sh"')
        self.assertEqual(hooks["PreToolUse"][0]["hooks"][0]["command"],
                         '"C:/Py/python.exe" -X utf8 "C:/Users/u/.codex/hooks/db-guard.py" --codex')


if __name__ == "__main__":
    unittest.main()
