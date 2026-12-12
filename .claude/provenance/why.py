#!/usr/bin/env python3
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
import transcripts

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def blame(file: str, line: int, rev: str | None) -> tuple[str, str, str]:
    out = git("blame", "--porcelain", "-L", f"{line},{line}", *([rev] if rev else []), "--", file)
    sha = out.split()[0]
    filename = re.search(r"^filename (.+)$", out, re.M).group(1)
    content = next(l[1:] for l in out.splitlines() if l.startswith("\t"))
    return sha, filename, content


def code_part(text: str) -> str:
    return re.sub(r"\s+(#|//)\s.*$", "", text).strip()


def locate(file: str, line: int, rev: str) -> int:
    current = Path(file).read_text().splitlines()[line - 1]
    old = git("show", f"{rev}:{file}").splitlines()
    want = code_part(current)
    matches = [i for i, l in enumerate(old, 1) if want and code_part(l) == want]
    if matches:
        return min(matches, key=lambda i: abs(i - line))
    current_lines = Path(file).read_text().splitlines()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, current_lines, autojunk=False).get_opcodes():
        if j1 <= line - 1 < j2 and i2 > i1:
            mapped = i1 + min(line - 1 - j1, i2 - i1 - 1) + 1
            if tag != "equal":
                print(f"Line changed since {rev}; following it to line {mapped} there.", file=sys.stderr)
            return mapped
    print(f"Line not found in {rev}; using line {line} there.", file=sys.stderr)
    return line


def trailers(sha: str) -> dict[str, str]:
    out = git("log", "-1", "--format=%(trailers:only,unfold)", sha)
    found: dict[str, str] = {}
    for l in out.splitlines():
        key, sep, value = l.partition(": ")
        if sep and key.startswith("Claude-"):
            found[key] = value.strip()
    return found


def find_transcripts(session: str, remote: bool) -> list[Path]:
    if not remote and not os.environ.get("PROVENANCE_REMOTE_ONLY"):
        roots = {Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))} | set(Path.home().glob(".claude*"))
        for root in roots:
            main = list((root / "projects").glob(f"*/{session}.jsonl"))
            if main:
                return main + list((root / "projects").glob(f"*/{session}/**/*.jsonl"))
        print("Transcript not on this machine (another person's session?): using the shared copy.", file=sys.stderr)
    print(f"Fetching session {session} from {transcripts.BUCKET} ...", file=sys.stderr)
    try:
        return transcripts.download(session)
    except transcripts.Unavailable as e:
        sys.exit(str(e))


def load(path: Path) -> list[dict]:
    entries = []
    with path.open() as lines:
        for raw in lines:
            try:
                entries.append(json.loads(raw))
            except json.JSONDecodeError:
                pass
    return entries


def blocks(entry: dict) -> list[dict]:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)]


def index_of_tool_use(entries: list[dict], tool_use_id: str | None) -> int:
    if tool_use_id:
        for i, e in enumerate(entries):
            if any(b.get("id") == tool_use_id for b in blocks(e)):
                return i
    return len(entries) - 1


def squash(text: str) -> str:
    return re.sub(r"[\\\s'\"]", "", text)


def edit_writes(block: dict, needle: str, filename: str, loose: bool) -> bool:
    if block.get("type") != "tool_use":
        return False
    tool_input = block.get("input") or {}
    contains = (lambda hay: squash(needle) in squash(hay)) if loose else (lambda hay: needle in hay)
    if block.get("name") == "Bash":
        command = tool_input.get("command", "")
        return contains(command) and (not loose or Path(filename).name in command)
    if block.get("name") not in EDIT_TOOLS:
        return False
    if not str(tool_input.get("file_path", "")).endswith(filename):
        return False
    written = [tool_input.get("new_string", ""), tool_input.get("content", "")]
    written += [e.get("new_string", "") for e in tool_input.get("edits", [])]
    return any(contains(w) for w in written)


def find_edit(entries: list[dict], end: int, needle: str, filename: str) -> int | None:
    passes = [False, True] if len(squash(needle)) >= 12 else [False]
    for loose in passes:
        for i in range(end, -1, -1):
            if any(edit_writes(b, needle, filename, loose) for b in blocks(entries[i])):
                return i
    return None


def is_request(entry: dict) -> bool:
    if entry.get("type") != "user" or entry.get("isMeta"):
        return False
    texts = [b.get("text", "") for b in blocks(entry) if b.get("type") == "text"]
    return any(t.strip() and not transcripts.HARNESS_TAGS.match(t) for t in texts)


def requests_before(entries: list[dict], hit: int) -> list[dict]:
    starts = [i for i in range(hit + 1) if is_request(entries[i])]
    return [entries[i] for i in starts[-3:]]


def render(entry: dict, width: int, seen: set[str]) -> list[str]:
    role = entry.get("type")
    if role not in ("user", "assistant"):
        return []
    lines = []
    for b in blocks(entry):
        kind = b.get("type")
        key = b.get("id") or b.get("tool_use_id")
        if key:
            key = f"{kind}:{key}"
            if key in seen:
                continue
            seen.add(key)
        if kind == "thinking" and b.get("thinking"):
            lines.append(f"[thinking] {b['thinking']}")
        elif kind == "text" and b.get("text", "").strip():
            text = b["text"]
            if role == "user" and transcripts.HARNESS_TAGS.match(text):
                continue
            lines.append(f"[{role}] {text}")
        elif kind == "tool_use":
            lines.append(f"[tool_use {b.get('name')} {b.get('id')}] {json.dumps(b.get('input'))}")
        elif kind == "tool_result":
            content = b.get("content")
            text = content if isinstance(content, str) else " ".join(
                c.get("text", "") for c in content or [] if isinstance(c, dict)
            )
            lines.append(f"[tool_result] {text}")
    stamp = (entry.get("timestamp") or "")[:19].replace("T", " ")
    lines = [f"{stamp} UTC {l}" if stamp else l for l in lines]
    return [l if len(l) <= width else l[:width] + " …" for l in lines]


def main() -> None:
    parser = argparse.ArgumentParser(description="Show the Claude session reasoning behind a line of code.")
    parser.add_argument("location", help="path/to/file:LINE")
    parser.add_argument("--rev", help="blame as of this revision (to dig past a refactor); default: your working copy")
    parser.add_argument("--before", type=int, default=12, help="transcript entries to show before the edit")
    parser.add_argument("--width", type=int, default=1500, help="truncate each printed block to this many chars")
    parser.add_argument("--remote", action="store_true", help="read the shared copy from the bucket even if a local one exists")
    args = parser.parse_args()

    file, _, line_text = args.location.rpartition(":")
    if not file or not line_text.isdigit():
        parser.error("expected path/to/file:LINE")
    if not Path(file).is_file():
        sys.exit(f"{file} not found.")
    if int(line_text) < 1:
        sys.exit("Lines start at 1.")
    if int(line_text) > len(Path(file).read_text(errors="ignore").splitlines()):
        sys.exit(f"{file} has no line {line_text}.")
    try:
        line = locate(file, int(line_text), args.rev) if args.rev else int(line_text)
        sha, filename, content = blame(file, line, args.rev)
    except subprocess.CalledProcessError as e:
        sys.exit(f"git couldn't blame {file}:{line_text}: {e.stderr.strip()}")
    if set(sha) == {"0"}:
        sys.exit(f"{file}:{line} isn't committed yet, so it has no history (see git diff).")
    print(f"Line:   {content.strip()}")
    print(f"Commit: {git('log', '-1', '--format=%h %ad %an%n%n%B', '--date=short', sha).strip()}\n")

    meta = trailers(sha)
    session = meta.get("Claude-Session")
    if not session:
        older = f"  or  --rev {sha}^" if git("rev-list", "--parents", "-n", "1", sha).split()[1:] else ""
        print(f"No Claude-Session trailer. Older history: git log -L {line},{line}:{file}{older}")
        return
    if session.startswith("http"):
        print(f"Made in a cloud session: {session}")
        print("Open the URL to read it, or ask its author to share it.")
        return

    needle = content.strip()
    paths = find_transcripts(session, args.remote)
    for path in paths:
        entries = load(path)
        end = index_of_tool_use(entries, meta.get("Claude-Tool-Use")) if path.stem == session else len(entries) - 1
        hit = find_edit(entries, end, needle, filename) if needle else None
        if hit is None:
            continue
        print(f"Transcript: {path}  (entry {hit} of {len(entries)})\n")
        print("== User requests leading to the edit ==")
        for e in requests_before(entries, hit):
            for l in render(e, args.width, set()):
                print(l)
        print("\n== Session right before and at the edit ==")
        seen: set[str] = set()
        for e in entries[max(0, hit - args.before): hit + 2]:
            for l in render(e, args.width, seen):
                print(l)
        return

    print(f"Edit not located (line may have been reshaped later in the session). Transcript: {paths[0]}")
    print(f"Search it for: {needle!r}")


if __name__ == "__main__":
    main()
