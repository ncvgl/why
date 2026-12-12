# why

Ask your coding agent why any line of code exists. It finds the Claude Code conversation that wrote it and reads your original request.

![Before: the conversation behind a line is lost after the commit. After: the commit points to it, and the agent reads it before touching the line.](assets/before-after.png)

## How it works

1. Every commit Claude makes gets the ID of the conversation that made it. Your own commits are left alone.
2. The `why` skill blames a line, opens that conversation, and shows the prompt and reasoning behind the edit.
3. Your agent uses it on its own before changing code it doesn't understand.

## Install

Needs git, Python 3.9+ and `jq` (`brew install jq` or `apt install jq`).

```bash
git clone https://github.com/ncvgl/why /tmp/why
/tmp/why/install.sh path/to/your/repo
```

It adds a `.claude/` folder and one line to `CLAUDE.md`. Commit both and restart any open Claude Code session. Then ask Claude "why is line 42 of foo.py like this?"

## Share with your team (optional)

Conversations stay on your machine by default, so only you can trace your own lines. To let teammates' agents read them, point the repo at a Google Cloud Storage bucket:

```bash
git config provenance.bucket gs://your-bucket
```

Each Claude commit then uploads its conversation, minus tool outputs and secrets. Your prompts are uploaded as written, so share only with people you trust.
