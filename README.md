# why

Your Claude Code sessions are the best documentation your code will ever have: every prompt says why a line should exist, every reply says how the agent decided. This keeps them.

- A hook stamps every agent commit with the session that made it (`Claude-Session` and `Claude-Tool-Use` trailers).
- The `why` skill teaches the agent to go from any line, through `git blame`, to the prompt and reasoning that wrote it.
- Optionally, each agent commit uploads a stripped copy of the session to a bucket, so anyone's agent can ask about anyone's code.

```
$ python3 .claude/provenance/why.py src/timestamps.py:42
Line:   return ts + timedelta(hours=24)
Commit: 3f1c2ab 2026-12-03 Delay timestamps by 24h
...
== User requests leading to the edit ==
2026-12-03 14:02:11 UTC [user] delay the timestamp by 24h because ...
```

## Install

Needs `python3`, `jq` and Claude Code.

```bash
git clone https://github.com/ncvgl/why /tmp/why
/tmp/why/install.sh path/to/your/repo
```

It copies `.claude/provenance/` and `.claude/skills/why/` into your repo and merges the hooks into `.claude/settings.json`. The first agent commit points `core.hooksPath` at `.claude/provenance/githooks` (unless you already use another hooks path). Commits you make by hand are never touched.

## Sharing sessions (optional)

```bash
git config provenance.bucket gs://your-bucket
```

After each agent commit the session is uploaded in the background with `gcloud`: messages, thinking and tool inputs only. Tool outputs are dropped and secrets redacted (common token formats plus the values in your `.env` files). Failures go to `.git/provenance-upload.log` and never block the commit. Turn on object versioning to keep every upload. Without a bucket, nothing leaves your machine.

Read the redaction in `.claude/provenance/transcripts.py` before you share with anyone: your prompts go up as you wrote them.
