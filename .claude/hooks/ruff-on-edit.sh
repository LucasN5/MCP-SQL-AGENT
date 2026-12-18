#!/usr/bin/env bash
# PostToolUse hook: format and lint a Python file right after Claude edits it.
# Reports remaining lint errors back to Claude (exit 2) so it fixes them.
set -uo pipefail

file_path=$(jq -r '.tool_input.file_path // empty')
[[ "$file_path" == *.py && -f "$file_path" ]] || exit 0

cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
uv run --quiet ruff format --quiet "$file_path"
if ! output=$(uv run --quiet ruff check --fix --quiet "$file_path" 2>&1); then
    echo "ruff found issues in $file_path:" >&2
    echo "$output" >&2
    exit 2
fi
exit 0
