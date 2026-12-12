session_env=${CLAUDE_CODE_SESSION_ID:-}
context_file="$(git rev-parse --path-format=absolute --git-common-dir)/claude-commit-context/${session_env:-none}.json"

fresh_claude_context() {
  [[ "$session_env" =~ ^[0-9a-f-]+$ && -f "$context_file" ]] || return 1
  [[ "$(jq -r '.session_id // ""' "$context_file")" == "$session_env" ]] || return 1
  local ts
  ts=$(jq -r '.ts // 0' "$context_file")
  (( $(date +%s) - ts < 300 ))
}
