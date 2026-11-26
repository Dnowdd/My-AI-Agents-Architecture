#!/usr/bin/env bash
# My AI Agents Architecture installer: global rules, subagents, hooks, the commit skill, the
# Obsidian vault, MCP servers, skills and plugins, for Claude Code and Codex. Idempotent:
# re-running applies only what changed, including changes to .env.
#
#   ./install.sh            install / update everything
#   ./install.sh --offline  write local configuration and skip third-party skill and plugin downloads
#
# On Windows, run it from Git Bash. Files are copied instead of symlinked, so run it again after
# changing core/ or .env.
set -euo pipefail
umask 077

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLAUDE_HOME="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
CODEX_HOME="${CODEX_HOME:-$HOME/.codex}"
CLAUDE_MCP_CONFIG="$HOME/.claude.json"
[ -z "${CLAUDE_CONFIG_DIR:-}" ] || CLAUDE_MCP_CONFIG="$CLAUDE_HOME/.claude.json"
ENV_FILE="$REPO/.env"
CONFIG_DIR="$HOME/.config/my-ai-agents"
SECRETS="$CONFIG_DIR/secrets.env"
PROFILE="$CONFIG_DIR/profile.md"
BUILD="$REPO/build"
STAMP="$(date +%Y%m%d-%H%M%S)-$$"
OFFLINE=0
[ "${1:-}" = "--offline" ] && OFFLINE=1

step() { printf '\n\033[1;36m▸ %s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }

IS_WINDOWS=0
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) IS_WINDOWS=1 ;; esac
export PYTHONUTF8=1
# Native Windows tools don't understand Git Bash paths (/c/Users/...); this gives C:/Users/....
winpath() { if [ "$IS_WINDOWS" = 1 ]; then cygpath -m "$1"; else printf '%s\n' "$1"; fi; }
[ "$IS_WINDOWS" = 1 ] && BUILD="$CONFIG_DIR/build"

# Points $2 at $1 and backs up a different existing destination to $3.
# On Windows $2 becomes a copy of $1; copies made by an earlier run are tracked in $MANAGED.
MANAGED="$CONFIG_DIR/managed-copies.txt"
link() {
  local src="$1" dst="$2" backup="$3"
  mkdir -p "$(dirname "$dst")"
  if [ "$IS_WINDOWS" = 1 ]; then
    if [ -e "$dst" ] && ! grep -qxF "$dst" "$MANAGED" 2>/dev/null; then
      mkdir -p "$backup"
      mv "$dst" "$backup/"
      warn "previous $(basename "$dst") moved to $backup"
    fi
    if [ -e "$dst" ] && diff -rq -x __pycache__ "$src" "$dst" >/dev/null 2>&1; then ok "$dst (ok)"; return; fi
    rm -rf "$dst"
    cp -r "$src" "$dst"
    rm -rf "$dst/__pycache__"
    mkdir -p "$(dirname "$MANAGED")"
    grep -qxF "$dst" "$MANAGED" 2>/dev/null || echo "$dst" >> "$MANAGED"
    ok "$dst (copied)"
    return
  fi
  if [ -L "$dst" ] && [ "$(readlink "$dst")" = "$src" ]; then ok "$dst (ok)"; return; fi
  if [ -L "$dst" ] || [ -e "$dst" ]; then
    mkdir -p "$backup"
    mv "$dst" "$backup/"
    warn "previous $(basename "$dst") moved to $backup"
  fi
  ln -s "$src" "$dst"
  ok "$dst → $src"
}

# Writes stdin to $1 only if the content changed. Prints "changed" or "unchanged".
prepare_dir() {
  local dst="$1" backup="$2" stage
  if [ -L "$dst" ]; then
    stage="$(mktemp -d "$(dirname "$dst")/.my-ai-agents.XXXXXX")"
    if [ -d "$dst" ]; then
      cp -a "$dst/." "$stage/"
      python3 - "$dst" "$stage" <<'PY'
import os, pathlib, sys

source = pathlib.Path(sys.argv[1]).resolve()
staging = pathlib.Path(sys.argv[2])
for link in staging.rglob("*"):
    if not link.is_symlink():
        continue
    reference = link.readlink()
    if reference.is_absolute():
        continue
    target = source / link.parent.relative_to(staging) / reference
    if pathlib.Path(os.path.abspath(target)).is_relative_to(source):
        continue
    link.unlink()
    link.symlink_to(target, target_is_directory=target.is_dir())
PY
    fi
    mkdir -p "$backup"
    mv "$dst" "$backup/"
    mv "$stage" "$dst"
  elif [ -e "$dst" ] && [ ! -d "$dst" ]; then
    mkdir -p "$backup"
    mv "$dst" "$backup/"
  fi
  mkdir -p "$dst"
}

write_if_changed() {
  local dst="$1" tmp
  tmp="$(mktemp)"; cat > "$tmp"
  if [ -f "$dst" ] && cmp -s "$tmp" "$dst"; then rm "$tmp"; echo unchanged
  else mkdir -p "$(dirname "$dst")"; mv "$tmp" "$dst"; echo changed; fi
}

step "Requirements"
command -v git >/dev/null && ok git || { warn "missing git — install it and run again"; exit 1; }
PYTHON=""
for candidate in python3 python py; do
  if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
    PYTHON="$candidate"; break
  fi
done
[ -n "$PYTHON" ] && ok "python ($PYTHON)" || { warn "missing Python 3.11+ — install it and run again"; exit 1; }
if [ "$PYTHON" != python3 ]; then
  python3() { command "$PYTHON" "$@"; }
fi
HAS_NODE=0
if command -v node >/dev/null && command -v npx >/dev/null; then HAS_NODE=1; ok "node, npx"
else warn "Node.js not found — MCP servers and skills that run through npx will be skipped (install Node.js LTS and run again)"
fi
export HAS_NODE IS_WINDOWS
if [ "$IS_WINDOWS" = 1 ]; then
  HOOK_BASH="$(cygpath -m "$(command -v bash)")"
  HOOK_PYTHON="$(cygpath -m "$(command -v "$PYTHON")")"
  export HOOK_BASH HOOK_PYTHON
  ok "Windows (Git Bash): hooks run with $HOOK_BASH and $HOOK_PYTHON"
fi

step "Configuration (.env)"
if [ ! -f "$ENV_FILE" ]; then
  cp "$REPO/.env.example" "$ENV_FILE"
  warn ".env created from .env.example — fill it in and run ./install.sh again"
fi
added=$(python3 - "$REPO/.env.example" "$ENV_FILE" <<'PY'
import re, sys
example, env = open(sys.argv[1]).read().splitlines(), open(sys.argv[2]).read()
have = set(re.findall(r"^\s*([A-Z_][A-Z0-9_]*)=", env, re.M))
new = [l for l in example if (m := re.match(r"\s*([A-Z_][A-Z0-9_]*)=", l)) and m.group(1) not in have]
if new:
    with open(sys.argv[2], "a") as f:
        f.write("\n" + "\n".join(new) + "\n")
print(" ".join(l.split("=")[0] for l in new))
PY
)
[ -n "$added" ] && warn "new options appended to .env with their defaults: $added"
chmod 600 "$ENV_FILE"
set -a; . "$ENV_FILE"; set +a
CLAUDE_MODEL="${CLAUDE_MODEL:-${DEFAULT_MODEL:-}}"
TARGETS="${TARGETS:-claude codex}"
read -r -a target_list <<< "$TARGETS"
for target in "${target_list[@]}"; do
  case "$target" in claude|codex) ;; *) warn "unknown target: $target"; exit 1 ;; esac
done
TARGETS="${target_list[*]:-claude codex}"
has_target() { [[ " $TARGETS " == *" $1 "* ]]; }

ok "$SECRETS ($(write_if_changed "$SECRETS" < "$ENV_FILE"))"
chmod 600 "$SECRETS"
LINE='[ -f "$HOME/.config/my-ai-agents/secrets.env" ] && { set -a; . "$HOME/.config/my-ai-agents/secrets.env"; set +a; }'
for rc in "$HOME/.zshrc" "$HOME/.bashrc"; do
  [ -f "$rc" ] || continue
  if grep -qF ".config/claude-setup/secrets.env" "$rc"; then
    sed -i 's#\.config/claude-setup/secrets\.env#.config/my-ai-agents/secrets.env#g; s/^# claude-setup$/# my-ai-agents/' "$rc"
    ok "$(basename "$rc"): updated to the new secrets path"
  fi
  grep -qF "my-ai-agents/secrets.env" "$rc" || { printf '\n# my-ai-agents\n%s\n' "$LINE" >> "$rc"; ok ".env variables exported in $(basename "$rc")"; }
done

step "Your profile"
if [ -f "$PROFILE" ]; then
  ok "$PROFILE (yours, untouched)"
elif [ -f "$CLAUDE_HOME/profile.md" ] && [ ! -L "$CLAUDE_HOME/profile.md" ]; then
  mv "$CLAUDE_HOME/profile.md" "$PROFILE"
  ok "$PROFILE (moved from $CLAUDE_HOME/profile.md)"
else
  cp "$REPO/core/profile.example.md" "$PROFILE"
  warn "$PROFILE created — describe yourself there (who you are, stacks, environment), then run ./install.sh again"
fi

step "Obsidian vault \"Claude Brain\""
if [ -n "${CLAUDE_BRAIN_DIR:-}" ]; then
  VAULT="${CLAUDE_BRAIN_DIR/#\~/$HOME}"
  [[ "$IS_WINDOWS" = 1 && "$VAULT" =~ ^/mnt/([a-z])/(.*)$ ]] && VAULT="/${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"
elif [ "$IS_WINDOWS" = 1 ]; then
  VAULT="/c/Claude Brain"
elif grep -qi microsoft /proc/version 2>/dev/null; then
  VAULT="/mnt/c/Claude Brain"
else
  VAULT="$HOME/Claude Brain"
fi
if [ -f "$VAULT/Home.md" ]; then
  ok "$VAULT (existing vault, untouched)"
else
  mkdir -p "$VAULT"/{Projects,Decisions,Sessions,Knowledge,Inbox}
  cp -r --update=none "$REPO/vault/." "$VAULT/" 2>/dev/null || cp -rn "$REPO/vault/." "$VAULT/"
  ok "$VAULT (new vault created from the skeleton)"
fi
if [ "$IS_WINDOWS" = 1 ]; then
  [ -e "$HOME/claude-brain" ] || (cd "$HOME" && MSYS_NO_PATHCONV=1 cmd.exe /c mklink /J "$(cygpath -w "$HOME/claude-brain")" "$(cygpath -w "$VAULT")" >/dev/null)
elif [ -L "$HOME/claude-brain" ] || [ ! -e "$HOME/claude-brain" ]; then
  ln -sfn "$VAULT" "$HOME/claude-brain"
fi
[ -d "$VAULT/${VAULT_PROJECTS_DIR:-Projects}" ] \
  || warn "projects folder '$VAULT/${VAULT_PROJECTS_DIR:-Projects}' not found — check VAULT_PROJECTS_DIR in .env"
ok "shortcut ~/claude-brain. In Obsidian: Open folder as vault → $VAULT"

step "Rendering core/ for: $TARGETS"
AGENT_MEMORY="$CLAUDE_HOME/agent-memory"
mkdir -p "$AGENT_MEMORY"
for target in claude codex; do
  has_target "$target" || continue
  if [ "$target" = claude ]; then target_home="$CLAUDE_HOME"
  else target_home="$CODEX_HOME"; fi
  backup="$target_home/backups/my-ai-agents-$STAMP"
  prepare_dir "$target_home/agents" "$backup"
  prepare_dir "$target_home/hooks" "$backup"
  if [ "$target" = codex ] && [ -L "$target_home/hooks.json" ]; then
    mkdir -p "$backup"
    if [ -f "$target_home/hooks.json" ]; then cp "$target_home/hooks.json" "$backup/hooks.json.previous"; fi
    mv "$target_home/hooks.json" "$backup/"
    if [ -f "$backup/hooks.json.previous" ]; then cp "$backup/hooks.json.previous" "$target_home/hooks.json"; fi
  fi
  PROFILE_FILE="$(winpath "$PROFILE")" VAULT_DIR="$(winpath "$VAULT")" AGENT_MEMORY_DIR="$(winpath "$AGENT_MEMORY")" \
    CODEX_HOME="$(winpath "$CODEX_HOME")" python3 "$REPO/scripts/render.py" "$target" "$BUILD/$target"
  if [ "$target" = claude ]; then instructions=CLAUDE.md; extension=md; skills="$CLAUDE_HOME/skills"
  else instructions=AGENTS.md; extension=toml; skills="$HOME/.agents/skills"; fi
  link "$BUILD/$target/$instructions" "$target_home/$instructions" "$backup"
  for source in "$REPO"/core/agents/*.md; do
    name="$(basename "$source" .md).$extension"
    link "$BUILD/$target/agents/$name" "$target_home/agents/$name" "$backup/agents-files"
  done
  for source in "$REPO"/core/hooks/*.sh "$REPO"/core/hooks/*.py; do
    [ -f "$source" ] || continue
    name="$(basename "$source")"
    link "$source" "$target_home/hooks/$name" "$backup/hooks-files"
  done
  for source in "$REPO"/core/skills/*; do
    [ -f "$source/SKILL.md" ] || continue
    link "$source" "$skills/$(basename "$source")" "$backup/skills"
  done
done

find_cli() {
  command -v "$1" 2>/dev/null && return
  local pattern
  for pattern in "${@:2}"; do
    compgen -G "$pattern" || true
  done | sort -V | tail -1
}
CLAUDE_BIN="$(find_cli claude "$HOME/.vscode-server/extensions/anthropic.claude-code-*/resources/native-binary/claude" \
  "$HOME/.vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude.exe" || true)"
CODEX_BIN="$(find_cli codex "$HOME/.vscode-server/extensions/openai.chatgpt-*/bin/*/codex" \
  "$HOME/.vscode/extensions/openai.chatgpt-*/bin/*/codex.exe" || true)"
claude() { MSYS_NO_PATHCONV=1 "$CLAUDE_BIN" "$@"; }
configure() { python3 "$REPO/scripts/configure.py" "$@"; }

FAILED=0
if has_target claude; then
  step "Claude Code ($CLAUDE_HOME)"
  state=$(CLAUDE_MODEL="$CLAUDE_MODEL" configure settings "$CLAUDE_HOME/settings.json" \
    --target claude --hooks-dir "$(winpath "$CLAUDE_HOME/hooks")")
  ok "$CLAUDE_HOME/settings.json ($state)"
  configure claude-mcp "$CLAUDE_MCP_CONFIG" || FAILED=1
  if [ "$OFFLINE" = 0 ]; then
    warn "Atlassian uses OAuth: run 'claude mcp login atlassian' if you haven't yet"
  fi
fi

if has_target codex; then
  step "Codex ($CODEX_HOME)"
  state=$(configure settings "$CODEX_HOME/hooks.json" --target codex \
    --hooks-dir "$(winpath "$CODEX_HOME/hooks")" --rendered "$BUILD/codex/hooks.json")
  ok "$CODEX_HOME/hooks.json ($state)"
  config_args=()
  [ -z "$CODEX_BIN" ] || config_args+=(--binary "$(winpath "$CODEX_BIN")")
  configure codex-config "$CODEX_HOME/config.toml" --root "$(winpath "$VAULT")" \
    --root "$(winpath "$AGENT_MEMORY")" "${config_args[@]}" || FAILED=1
  warn "Codex asks you to review hook trust in /hooks"
  if [ "$OFFLINE" = 0 ]; then
    warn "Atlassian uses OAuth: run 'codex mcp login atlassian' if you haven't yet"
  fi
fi

if [ "$OFFLINE" = 1 ]; then
  step "Skipping third-party skills and plugins (--offline)"
else
  step "Third-party skills"
  install_skill() {
    local source="$1" skill="$2" target="${3:-both}"
    local agents=() installed=()
    local file
    if [[ "$target" != codex ]] && has_target claude && [ ! -f "$CLAUDE_HOME/skills/$skill/SKILL.md" ]; then
      agents+=(-a claude-code)
      installed+=("$CLAUDE_HOME/skills/$skill/SKILL.md")
    fi
    if has_target codex && [ ! -f "$HOME/.agents/skills/$skill/SKILL.md" ]; then
      agents+=(-a codex)
      installed+=("$HOME/.agents/skills/$skill/SKILL.md")
    fi
    if [ "${#agents[@]}" = 0 ]; then
      ok "$skill (already installed)"
      return
    fi
    if [ "$HAS_NODE" = 0 ]; then warn "$skill skipped (needs Node.js)"; return; fi
    npx -y skills add "$source" -s "$skill" -g "${agents[@]}" -y || return 1
    for file in "${installed[@]}"; do
      if [ ! -f "$file" ]; then warn "Skill missing after installation: $file"; return 1; fi
    done
  }
  install_skill supabase/agent-skills supabase || FAILED=1
  install_skill supabase/agent-skills supabase-postgres-best-practices || FAILED=1
  install_skill vercel-labs/skills find-skills || FAILED=1
  install_skill anthropics/skills frontend-design || FAILED=1
  if has_target codex; then
    install_skill typesafe-ai/skills typesafe-ai codex || FAILED=1
  fi

  if has_target claude; then
    step "Official Jev plugin (Claude Code)"
    if [ -z "$CLAUDE_BIN" ]; then
      warn "Install Claude Code CLI to set up the TypeSafe plugin"
      FAILED=1
    elif claude plugin list --json | python3 -c 'import json, sys; sys.exit(not any(
        p["id"] == "typesafe@typesafe-ai" and p["scope"] == "user" and p["enabled"] for p in json.load(sys.stdin)))'; then
      ok "typesafe@typesafe-ai (already enabled in user scope)"
    else
      if (cd "$CLAUDE_HOME" && claude plugin install --scope user --marketplace typesafe-ai/skills typesafe \
        && claude plugin enable --scope user typesafe@typesafe-ai); then
        ok "typesafe@typesafe-ai"
      else
        FAILED=1
      fi
    fi
  fi
fi

if [ "$FAILED" = 1 ]; then
  warn "Installation finished with errors. See the failed steps above."
  exit 1
fi

step "Done"
[ -n "${TYPESAFE_API_KEY:-}" ] && ok "Jev: key configured" || warn "Jev: TYPESAFE_API_KEY is empty in .env (the database guard uses regex only)"
[ "${DB_GUARD:-on}" = "off" ] && warn "DB_GUARD=off — database guard disabled"
echo "  Restart Claude Code / Codex to load changes to rules, agents, hooks and settings."
