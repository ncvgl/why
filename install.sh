#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
target=$(git -C "${1:-.}" rev-parse --show-toplevel)

mkdir -p "$target/.claude/skills"
rm -rf "$target/.claude/provenance" "$target/.claude/skills/why"
cp -R "$src/.claude/provenance" "$target/.claude/provenance"
cp -R "$src/.claude/skills/why" "$target/.claude/skills/why"
find "$target/.claude/provenance" -name __pycache__ -prune -exec rm -rf {} +

settings="$target/.claude/settings.json"
[[ -f "$settings" ]] || echo '{}' > "$settings"
merged=$(jq --slurpfile add "$src/.claude/settings.json" '
  reduce ($add[0].hooks | to_entries[]) as $e (.;
    .hooks[$e.key] = ((.hooks[$e.key] // []) as $have | $have + ($e.value - $have)))' "$settings")
printf '%s\n' "$merged" > "$settings"

rule='Git hooks add `Claude-Session` and `Claude-Tool-Use` trailers to your commits. They are not part of the message: never bypass the hooks or strip them. To learn why code is the way it is, use the `why` skill.'
if ! grep -qs 'Claude-Session' "$target/CLAUDE.md"; then
  [[ -s "$target/CLAUDE.md" ]] && echo >> "$target/CLAUDE.md"
  echo "$rule" >> "$target/CLAUDE.md"
fi

existing=$(git -C "$target" config core.hooksPath || true)
if [[ -z "$existing" ]]; then
  git -C "$target" config core.hooksPath .claude/provenance/githooks
elif [[ "$existing" != ".claude/provenance/githooks" ]]; then
  echo "core.hooksPath is already $existing: call .claude/provenance/githooks/prepare-commit-msg and post-commit from your hooks."
fi

echo "Installed in $target. Commit .claude/ and CLAUDE.md so teammates get it too, and restart any open Claude Code session there."
