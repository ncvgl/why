#!/usr/bin/env bash
input=$(cat)
session=$(jq -r '.session_id // ""' <<<"$input")
[[ "$session" =~ ^[0-9a-f-]+$ ]] || exit 0
cwd=$(jq -r '.cwd // "."' <<<"$input")
git_dir=$(git -C "$cwd" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || exit 0
context_file="$git_dir/claude-commit-context/$session.json"
[[ -f "$context_file" ]] || exit 0
[[ "$(jq -r '.tool_use_id // ""' "$context_file")" == "$(jq -r '.tool_use_id // ""' <<<"$input")" ]] && rm -f "$context_file"
exit 0
