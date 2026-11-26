import argparse
import copy
import json
import os
import pathlib
import queue
import shlex
import subprocess
import tempfile
import threading
import tomllib

from render import REPO, env, hook_command


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def update_json(path, before, after, private=False):
    if before == after and not path.is_symlink():
        if private and path.exists():
            path.chmod(0o600)
        return "unchanged"
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            json.dump(after, file, indent=2, ensure_ascii=False)
            file.write("\n")
        os.replace(temporary, path)
    finally:
        pathlib.Path(temporary).unlink(missing_ok=True)
    return "changed"


def merge_hooks(current, desired, hooks_dir, target):
    known_dirs = [hooks_dir]
    if target == "claude":
        known_dirs.append("~/.claude/hooks")
    managed_commands = {
        "SessionStart": [f"{path}/vault-context.sh" for path in known_dirs],
        "PreToolUse": [f"{path}/db-guard.py" for path in known_dirs],
    }
    for event, commands in managed_commands.items():
        suffix = " --codex" if target == "codex" and event == "PreToolUse" else ""
        spellings = {
            spelling + suffix
            for path in commands
            for spelling in (path, shlex.quote(path), f'"{path}"', hook_command(path))
        }
        groups = []
        for group in current.get(event, []):
            handlers = [h for h in group.get("hooks", []) if (h.get("command") or "").strip() not in spellings]
            if handlers:
                groups.append(dict(group, hooks=handlers))
        groups += desired.get(event, [])
        if groups:
            current[event] = groups
        else:
            current.pop(event, None)
    for event, groups in desired.items():
        if event not in managed_commands:
            for group in groups:
                if group not in current.setdefault(event, []):
                    current[event].append(group)


def settings(args):
    before = read_json(args.file)
    after = copy.deepcopy(before)
    if args.target == "claude":
        base = read_json(REPO / "targets/claude/settings.base.json")
        for groups in base["hooks"].values():
            for group in groups:
                for handler in group["hooks"]:
                    handler["command"] = hook_command(f'{args.hooks_dir}/{handler["command"]}')
        if env("DB_GUARD", "on").lower() == "off":
            base["hooks"].pop("PreToolUse", None)
        after.setdefault("attribution", {}).update(base["attribution"])
        if model := env("CLAUDE_MODEL"):
            after["model"] = model
        if language := env("RESPONSE_LANGUAGE"):
            after["language"] = language
    else:
        base = read_json(args.rendered)
        after.setdefault("description", base["description"])
    merge_hooks(after.setdefault("hooks", {}), base["hooks"], args.hooks_dir, args.target)
    print(update_json(args.file, before, after))


def mcp_defaults(target):
    servers = {
        "context7": {"url": "https://mcp.context7.com/mcp"},
        "atlassian": {"url": "https://mcp.atlassian.com/v2/mcp"},
    }
    if env("HAS_NODE") == "1":
        command, prefix = ("cmd", ["/c", "npx"]) if env("IS_WINDOWS") == "1" else ("npx", [])
        for name, package in {
            "playwright": ["@playwright/mcp@latest"],
            "shadcn": ["shadcn@latest", "mcp"],
            "magicui": ["@magicuidesign/mcp@latest"],
        }.items():
            servers[name] = {"command": command, "args": [*prefix, "-y", *package]}
    headers = "headers" if target == "claude" else "http_headers"
    if key := env("TWENTYFIRST_API_KEY"):
        servers["21st"] = {"url": "https://21st.dev/api/mcp", headers: {"x-api-key": key}}
    if token := env("GITHUB_PAT"):
        servers["github"] = {"url": "https://api.githubcopilot.com/mcp", headers: {"Authorization": f"Bearer {token}"}}
    if target == "claude":
        for server in servers.values():
            server["type"] = "http" if "url" in server else "stdio"
    return servers


def mcp_updates(current, target):
    headers = "headers" if target == "claude" else "http_headers"
    updates = {}
    for name, desired in mcp_defaults(target).items():
        existing = current.get(name)
        if existing is None:
            updates[name] = desired
        elif (
            headers in desired
            and existing.get("url") == desired["url"]
            and (target == "codex" or existing.get("type") in ("http", "streamable-http"))
        ):
            updates[name] = dict(existing, **{headers: {**existing.get(headers, {}), **desired[headers]}})
        elif (
            name == "playwright"
            and existing.get("command") == desired["command"]
            and existing.get("args") == [arg for arg in desired["args"] if arg != "-y"]
        ):
            updates[name] = dict(existing, args=desired["args"])
    return {name: config for name, config in updates.items() if config != current.get(name)}


def report_mcp(current, updates):
    for name in ("context7", "atlassian", "playwright", "shadcn", "magicui", "21st", "github"):
        if name in current or name in updates:
            print(f"  {name} ({'updated' if name in updates else 'already configured'})")
        elif name in ("21st", "github"):
            key = "TWENTYFIRST_API_KEY" if name == "21st" else "GITHUB_PAT"
            print(f"  {name} skipped ({key} is empty)")
        else:
            print(f"  {name} skipped (requires Node.js)")


def claude_mcp(args):
    before = read_json(args.file)
    after = copy.deepcopy(before)
    servers = after.setdefault("mcpServers", {})
    updates = mcp_updates(servers, "claude")
    servers.update(updates)
    update_json(args.file, before, after, private=True)
    report_mcp(servers, updates)


def codex_write(binary, file, values):
    file.touch(mode=0o600, exist_ok=True)
    file.chmod(0o600)
    process_env = dict(os.environ, CODEX_HOME=str(file.parent))
    edits = [{"keyPath": key, "value": value, "mergeStrategy": "replace"} for key, value in values.items()]
    with subprocess.Popen(
        [binary, "--disable", "plugins", "app-server"], cwd=file.parent, env=process_env, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
    ) as process:
        responses = queue.Queue()

        def read_responses():
            try:
                for line in process.stdout:
                    responses.put(json.loads(line))
            finally:
                responses.put(None)

        def send(method, params=None, request_id=None):
            message = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                message["params"] = params
            if request_id is not None:
                message["id"] = request_id
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        def receive(request_id):
            while True:
                response = responses.get(timeout=15)
                if response is None or response.get("id") == request_id:
                    if not response or "result" not in response:
                        raise RuntimeError("Codex rejected the configuration update")
                    return

        threading.Thread(target=read_responses, daemon=True).start()
        try:
            send("initialize", {"clientInfo": {"name": "my-ai-agents", "version": "1"}}, 0)
            receive(0)
            send("initialized")
            send("config/batchWrite", {"edits": edits, "filePath": str(file)}, 1)
            receive(1)
        except (OSError, queue.Empty) as error:
            raise RuntimeError("Could not communicate with the Codex app server") from error
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    file.chmod(0o600)


def codex_config(args):
    raw = tomllib.loads(args.file.read_text(encoding="utf-8")) if args.file.exists() else {}
    edits = {}
    if (model := env("CODEX_MODEL")) and raw.get("model") != model:
        edits["model"] = model
    roots = raw.get("sandbox_workspace_write", {}).get("writable_roots", [])
    wanted = list(dict.fromkeys([*roots, *args.root]))
    if wanted != roots:
        edits["sandbox_workspace_write.writable_roots"] = wanted
    servers = raw.get("mcp_servers", {})
    updates = mcp_updates(servers, "codex")
    edits.update({f"mcp_servers.{name}": config for name, config in updates.items()})
    if edits:
        if not args.binary:
            raise RuntimeError("Install Codex CLI to update its global config.toml")
        codex_write(args.binary, args.file, edits)
    report_mcp(servers, updates)
    print(f"  {args.file} ({'updated' if edits else 'unchanged'})")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("settings", "claude-mcp", "codex-config"))
    parser.add_argument("file", type=lambda value: pathlib.Path(value).absolute())
    parser.add_argument("--target", choices=("claude", "codex"))
    parser.add_argument("--hooks-dir")
    parser.add_argument("--rendered", type=pathlib.Path)
    parser.add_argument("--binary")
    parser.add_argument("--root", action="append", default=[])
    args = parser.parse_args()
    actions = {"settings": settings, "claude-mcp": claude_mcp, "codex-config": codex_config}
    try:
        actions[args.mode](args)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Configuration failed: {type(error).__name__} in {args.file}\n"
                    + (f"{error}\n" if isinstance(error, RuntimeError) else ""))


if __name__ == "__main__":
    main()
