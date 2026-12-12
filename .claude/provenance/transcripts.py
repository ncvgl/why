#!/usr/bin/env python3
from __future__ import annotations

import gzip
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path



def configured_bucket() -> str:
    if os.environ.get("PROVENANCE_BUCKET"):
        return os.environ["PROVENANCE_BUCKET"]
    found = subprocess.run(["git", "config", "provenance.bucket"], capture_output=True, text=True)
    return found.stdout.strip()


BUCKET = configured_bucket().rstrip("/")
GCLOUD = os.environ.get("PROVENANCE_GCLOUD", "gcloud")
CACHE = Path(os.environ.get("PROVENANCE_CACHE", Path.home() / ".cache" / "claude-sessions"))
KEEP_BLOCKS = {"text", "thinking", "tool_use"}
HARNESS_TAGS = re.compile(
    r"\s*<(system-reminder|local-command-stdout|local-command-stderr|bash-stdout|bash-stderr"
    r"|task-notification|artifact-view-context)\b"
)
KEEP_FIELDS = ("type", "timestamp", "uuid", "parentUuid", "sessionId", "isSidechain", "agentId")

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[0-9A-Za-z]{30,}\b|\bgithub_pat_[0-9A-Za-z_]{40,}\b"),
    re.compile(r"\bsk-(?:ant-)?[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"\bEAA[0-9A-Za-z]{40,}\b"),
    re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\beyJ[0-9A-Za-z_-]{10,}\.eyJ[0-9A-Za-z_-]{10,}\.[0-9A-Za-z_-]{10,}\b"),
    re.compile(r"(?i)\bbearer\s+[0-9A-Za-z._~+/-]{20,}=*"),
]
ASSIGNMENT = re.compile(
    r"\b([A-Z0-9_]*(?:PASSWORD|SECRET|TOKEN|API_?KEY|PRIVATE_KEY)[A-Z0-9_]*)(\s*[=:]\s*[\"']?)([^\s\"'&]{8,})"
    r"|(\"(?i:password|secret|token|api_?key|access_token|client_secret)\"\s*:\s*\")([^\"]{8,})"
)


def known_secrets(repo: Path) -> list[str]:
    values = []
    for env in list(repo.glob(".env*")) + list(repo.glob("*/.env*")):
        if env.name.endswith(".example") or not env.is_file():
            continue
        for line in env.read_text(errors="ignore").splitlines():
            _, sep, value = line.partition("=")
            value = value.strip().strip("\"'")
            if sep and len(value) >= 8:
                values.append(value)
    return sorted(set(values), key=len, reverse=True)


def redact(text: str, secrets: list[str]) -> str:
    for value in secrets:
        text = text.replace(value, "[REDACTED]")
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]" if m.group(1) else f"{m.group(4)}[REDACTED]", text)


def redact_values(value, secrets: list[str]):
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, list):
        return [redact_values(v, secrets) for v in value]
    if isinstance(value, dict):
        return {k: redact_values(v, secrets) for k, v in value.items()}
    return value


def strip_block(block: dict) -> dict | None:
    kind = block.get("type")
    if kind == "tool_result":
        return {"type": "tool_result", "tool_use_id": block.get("tool_use_id"), "content": "[omitted]"}
    if kind not in KEEP_BLOCKS:
        return None
    if kind == "text" and HARNESS_TAGS.match(block.get("text", "")):
        return None
    if kind == "thinking":
        return {"type": "thinking", "thinking": block.get("thinking", "")}
    if kind == "tool_use":
        return {"type": "tool_use", "id": block.get("id"), "name": block.get("name"), "input": block.get("input")}
    return {"type": "text", "text": block.get("text", "")}


def strip_entry(entry: dict) -> dict | None:
    if entry.get("type") not in ("user", "assistant") or entry.get("isMeta"):
        return None
    message = entry.get("message") or {}
    content = message.get("content")
    if isinstance(content, str):
        if HARNESS_TAGS.match(content):
            return None
        blocks = [{"type": "text", "text": content}]
    else:
        blocks = [b for b in (strip_block(b) for b in content or [] if isinstance(b, dict)) if b]
    if not blocks:
        return None
    kept = {k: entry[k] for k in KEEP_FIELDS if k in entry}
    kept["message"] = {"role": message.get("role"), "content": blocks}
    return kept


def shareable(path: Path, secrets: list[str]) -> bytes:
    out = []
    with path.open(errors="ignore") as lines:
        for raw in lines:
            try:
                entry = strip_entry(json.loads(raw))
            except json.JSONDecodeError:
                continue
            if entry:
                out.append(json.dumps(redact_values(entry, secrets), ensure_ascii=False))
    return gzip.compress("".join(line + "\n" for line in out).encode())


def gcloud(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([*GCLOUD.split(), "storage", *args], capture_output=True, text=True)


def upload(transcript: Path, session: str, repo: Path) -> None:
    secrets = known_secrets(repo)
    files = [(transcript, f"{session}.jsonl.gz")]
    subagents = transcript.parent / session / "subagents"
    files += [(p, f"{session}/subagents/{p.stem}.jsonl.gz") for p in sorted(subagents.glob("*.jsonl"))]
    with tempfile.TemporaryDirectory() as tmp:
        for source, name in files:
            local = Path(tmp) / name
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(shareable(source, secrets))
            result = gcloud("cp", str(local), f"{BUCKET}/sessions/{name}")
            status = "ok" if result.returncode == 0 else f"failed: {result.stderr.strip()[-300:]}"
            print(f"{session} {name} {status}")


class Unavailable(Exception):
    pass


def explain(stderr: str, session: str) -> str:
    text = stderr.lower()
    if "403" in text or "accessdenied" in text or "does not have storage.objects" in text or "permission" in text:
        account = subprocess.run([*GCLOUD.split(), "config", "get-value", "account"], capture_output=True, text=True)
        who = account.stdout.strip() or "no account"
        return (
            f"Your gcloud account ({who}) can't read {BUCKET}. Sign in with an account that can:\n"
            "  gcloud auth login\n"
            "or, if it's already signed in, switch to it: gcloud config set account ACCOUNT"
        )
    if "active account" in text or "reauthentication" in text or "401" in text or "credentials" in text:
        return "gcloud isn't signed in. Run: gcloud auth login"
    if "404" in text or "matched no objects" in text or "not found" in text or "no urls matched" in text:
        return (
            f"Session {session} was never uploaded to {BUCKET}: its commit predates sharing, or the upload "
            "failed (the committer's .git/provenance-upload.log says why). Ask the committer to upload it with "
            "devtools/provenance/transcripts.py upload."
        )
    return f"Couldn't fetch session {session} from {BUCKET}:\n{stderr.strip()[-500:]}"


def download(session: str) -> list[Path]:
    if not BUCKET:
        raise Unavailable(
            f"Session {session} isn't on this machine and no shared bucket is set. "
            "Ask its author to share it, or set one: git config provenance.bucket gs://your-bucket"
        )
    target = CACHE / session
    target.mkdir(parents=True, exist_ok=True)
    try:
        result = gcloud("cp", f"{BUCKET}/sessions/{session}.jsonl.gz", str(target / f"{session}.jsonl.gz"))
    except FileNotFoundError:
        raise Unavailable(
            "gcloud isn't installed. Install it (https://cloud.google.com/sdk/docs/install), then run: gcloud auth login"
        ) from None
    if result.returncode != 0:
        raise Unavailable(explain(result.stderr, session))
    gcloud("cp", "-r", f"{BUCKET}/sessions/{session}/subagents", str(target))
    for gz in target.rglob("*.jsonl.gz"):
        gz.with_suffix("").write_bytes(gzip.decompress(gz.read_bytes()))
        gz.unlink()
    main = target / f"{session}.jsonl"
    return [main] + sorted(p for p in target.rglob("*.jsonl") if p != main)


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    if command == "upload":
        upload(Path(rest[0]), rest[1], Path(rest[2]))
    elif command == "shareable":
        sys.stdout.buffer.write(gzip.decompress(shareable(Path(rest[0]), known_secrets(Path(".")))))
    else:
        sys.exit("usage: transcripts.py upload TRANSCRIPT SESSION REPO | shareable TRANSCRIPT")
