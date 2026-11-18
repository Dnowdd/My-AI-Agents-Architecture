#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

shell_files=(install.sh scripts/check.sh core/hooks/*.sh)

echo "▸ bash -n"
for f in "${shell_files[@]}"; do bash -n "$f"; done

echo "▸ shellcheck"
if command -v shellcheck >/dev/null; then
  shellcheck -S warning "${shell_files[@]}"
elif [ -n "${CI:-}" ]; then
  echo "shellcheck is required in CI" >&2; exit 1
else
  echo "  skipped: shellcheck not installed"
fi

echo "▸ python compile"
python3 -m py_compile scripts/render.py core/hooks/*.py

echo "▸ tests"
python3 -m unittest discover -s tests -q

echo "✓ all checks passed"
