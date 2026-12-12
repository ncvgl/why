---
name: why
description: Find the reasoning behind a piece of code by tracing git blame to the Claude session that wrote it. Use whenever you need to understand why code is the way it is, before changing code whose intent is unclear, or when the user asks why something was done.
---

The reasoning behind the code lives in commit messages and in the Claude session transcripts they point to. Agent commits carry a `Claude-Session` trailer (the session id) and a `Claude-Tool-Use` trailer (the tool call that made the commit).

## Quick path

```bash
python3 .claude/provenance/why.py path/to/file.py:LINE
```

It blames the line, prints the commit message, reads the trailers, opens the session transcript, finds the edit that wrote the line, and prints the user requests, thinking, messages and tool calls leading up to it. `--before N` shows more context; `--width N` prints longer blocks (cut at 1500 characters by default). If the user requests shown don't explain the line, the reason is often in the agent's own messages and thinking just before the edit.

## Where the transcript comes from

- **Local first.** If the session ran on this machine (under `$CLAUDE_CONFIG_DIR` or any `~/.claude*` folder), it reads the full local transcript, tool outputs included.
- **Otherwise the shared bucket**, if one is set (`git config provenance.bucket` or `$PROVENANCE_BUCKET`). It downloads `<bucket>/sessions/<session>.jsonl.gz` (plus subagent transcripts) into `~/.cache/claude-sessions/<session>/`.
- `--remote` forces the shared copy even when a local one exists, to see what teammates see.

Shared copies hold messages, thinking and tool inputs only: tool outputs show as `[omitted]` and secrets as `[REDACTED]`. When you need what a tool returned, read the code or rerun the command.

Each commit uploads the session as it stood at that moment; the newest upload includes all earlier commits of the session, so `why.py` always uses it. With object versioning on the bucket, `gcloud storage ls -a <bucket>/sessions/<session>.jsonl.gz` lists the versions.

If the download fails, `why.py` says why: no bucket set, no access (shows the gcloud account in use), never uploaded (the committer can run `python3 .claude/provenance/transcripts.py upload <transcript> <session> .`), or gcloud missing.

Commits with `Claude-Session: https://claude.ai/code/session_...` come from claude.ai cloud sessions; open the URL or ask their author to share the session.

## When blame points at the wrong commit

Blame shows the last commit that touched the line. If that commit was a reformat, rename, move or unrelated tweak, the real reasoning is further back:

- `why.py file:LINE --rev <sha>^` blames as of the parent of that commit, finding the same line there by its code even if line numbers shifted.
- `git log -L LINE,LINE:file` lists every commit that changed the line.
- `git log --follow -p -- file` tracks the file across renames.
- `git blame -w -M -C` ignores whitespace and follows moved or copied lines.

Keep going back until the commit message or transcript explains the decision.

## Reading a transcript by hand

Transcripts are JSONL at `$CLAUDE_CONFIG_DIR/projects/<project>/<session>.jsonl`; subagent transcripts are under `<session>/`. Each line is one entry: `message.content` holds `thinking`, `text`, `tool_use` (with `id`) and `tool_result` blocks. Search with `grep` or `jq` for the `Claude-Tool-Use` id (the commit) or for a distinctive string from the code (the edit), then read the entries before it.

Commits without trailers were made by hand or before this setup; fall back to the commit message and `git log -L`.
