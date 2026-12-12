#!/usr/bin/env bash
input=$(cat)
command=$(jq -r '.tool_input.command // ""' <<<"$input")
[[ "$command" == *"git commit"* || "$command" == *"git "*" commit"* ]] || exit 0

session=$(jq -r '.session_id // ""' <<<"$input")
[[ "$session" =~ ^[0-9a-f-]+$ ]] || exit 0
cwd=$(jq -r '.cwd // "."' <<<"$input")
git_dir=$(git -C "$cwd" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || exit 0
repo_root=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null) || exit 0
hooks=.claude/provenance/githooks
if [[ -d "$repo_root/$hooks" && -z "$(git -C "$repo_root" config core.hooksPath)" ]]; then
  git -C "$repo_root" config core.hooksPath "$hooks"
fi

mkdir -p "$git_dir/claude-commit-context"
jq -c --arg ts "$(date +%s)" '{session_id, tool_use_id, transcript_path, ts: ($ts|tonumber)}' <<<"$input" \
  > "$git_dir/claude-commit-context/$session.json"
exit 0
