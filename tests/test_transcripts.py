from __future__ import annotations

import gzip
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".claude" / "provenance"))
import transcripts
from test_provenance import OTHER, PROVENANCE, SESSION, RepoTestCase

FAKE_GCLOUD = Path(__file__).resolve().parent / "fake_gcloud.py"
TOKEN = "EAA" + "B" * 60

ENTRIES = [
    {"type": "user", "timestamp": "2026-12-10T10:00:00Z", "message": {"role": "user", "content": "Shorten the timeout please"}},
    {"type": "user", "isMeta": True, "message": {"role": "user", "content": "meta"}},
    {"type": "user", "message": {"role": "user", "content": "<pasted_content id='1'>an email from a colleague</pasted_content>"}},
    {"type": "user", "message": {"role": "user", "content": "<bash-stdout>secret output</bash-stdout>"}},
    {"type": "user", "message": {"role": "user", "content": "<task-notification>subagent result</task-notification>"}},
    {"type": "attachment", "attachment": {"big": "x" * 100}},
    {"type": "assistant", "timestamp": "2026-12-10T10:00:05Z", "message": {"role": "assistant", "content": [
        {"type": "thinking", "thinking": f"API token {TOKEN} is in the logs", "signature": "SIG" * 50},
        {"type": "text", "text": "Reading the config."},
        {"type": "tool_use", "id": "toolu_read", "name": "Read", "input": {"file_path": "/repo/.env"}},
    ]}},
    {"type": "user", "toolUseResult": {"file": "API_TOKEN=secret-value-123"}, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_read", "content": "API_TOKEN=secret-value-123 customer John Doe"},
        {"type": "text", "text": "<system-reminder>user email is someone@example.com</system-reminder>"},
    ]}},
    {"type": "assistant", "timestamp": "2026-12-10T10:00:09Z", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_edit", "name": "Write",
         "input": {"file_path": "/repo/cfg.py", "content": "TIMEOUT = 5\nAPI_KEY = 'abcdefgh12345'\n"}},
    ]}},
]


def shared_text(path: Path, secrets: list[str] | None = None) -> str:
    return gzip.decompress(transcripts.shareable(path, secrets or [])).decode()


class TranscriptsTest(RepoTestCase):
    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name)
        self.gcs = base / "gcs"
        self.repo.env.update({
            "FAKE_GCS": str(self.gcs),
            "PROVENANCE_GCLOUD": f"{sys.executable} {FAKE_GCLOUD}",
            "PROVENANCE_BUCKET": "gs://bucket",
            "PROVENANCE_CACHE": str(base / "cache"),
        })
        self.transcript = base / "claude" / "projects" / "-repo" / f"{SESSION}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text("\n".join(json.dumps(e) for e in ENTRIES) + "\n")

    def test_only_messages_thinking_and_tool_inputs_are_kept(self):
        text = shared_text(self.transcript)
        self.assertIn("Shorten the timeout please", text)
        self.assertIn("Reading the config.", text)
        self.assertIn('"file_path": "/repo/.env"', text)
        self.assertIn("TIMEOUT = 5", text)
        self.assertIn("an email from a colleague", text)
        for gone in ("secret output", "subagent result", "customer John Doe", "secret-value-123", "someone@example.com", "SIGSIG", "attachment", "meta"):
            self.assertNotIn(gone, text)
        self.assertIn('"content": "[omitted]"', text)

    def test_secrets_are_redacted(self):
        text = shared_text(self.transcript, ["a-known-env-value"])
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("abcdefgh12345", text)
        self.assertIn("API_KEY = '[REDACTED]", text)
        self.assertEqual(transcripts.redact("x a-known-env-value y", ["a-known-env-value"]), "x [REDACTED] y")
        self.assertEqual(transcripts.redact('{"access_token": "abcdefgh1234"}', []), '{"access_token": "[REDACTED]"}')
        code = "def redact(text: str, secrets: list[str]) -> str:\n    secrets = known_secrets(repo)"
        self.assertEqual(transcripts.redact(code, []), code)
        for secret in ("AKIA" + "A" * 16, "AIza" + "a" * 35, "ghp_" + "a" * 36, "sk-ant-" + "a" * 30, "ya29." + "a" * 30,
                       "Bearer " + "a" * 30, "eyJ" + "a" * 12 + ".eyJ" + "b" * 12 + "." + "c" * 12):
            self.assertNotIn(secret, transcripts.redact(f"value {secret} end", []))

    def test_redaction_is_fast(self):
        big = self.transcript.parent / "big.jsonl"
        big.write_text("\n".join(json.dumps(ENTRIES[3]) for _ in range(5000)) + "\n")
        start = time.monotonic()
        transcripts.shareable(big, ["a-known-env-value"])
        self.assertLess(time.monotonic() - start, 3)

    def wait_for(self, path: Path) -> None:
        for _ in range(100):
            if path.exists():
                return
            time.sleep(0.1)
        self.fail(f"{path} never appeared")

    def agent_commit(self) -> None:
        self.repo.claude_runs("git commit -m t", "toolu_commit", transcript=str(self.transcript))
        self.repo.commit("cfg.py", "TIMEOUT = 5\n", "Shorter timeout")

    def test_agent_commit_uploads_the_stripped_transcript(self):
        self.agent_commit()
        uploaded = self.gcs / "bucket" / "sessions" / f"{SESSION}.jsonl.gz"
        self.wait_for(uploaded)
        text = gzip.decompress(uploaded.read_bytes()).decode()
        self.assertIn("Shorten the timeout please", text)
        self.assertNotIn("customer John Doe", text)
        self.assertFalse(self.repo.context_file.exists())

    def test_session_without_a_commit_is_never_uploaded(self):
        other = self.transcript.parent / f"{OTHER}.jsonl"
        other.write_text(self.transcript.read_text())
        self.repo.claude_runs("git commit -m x", "toolu_blocked", session=OTHER, transcript=str(other))
        self.assertNotEqual(self.repo.git("commit", "-q", "-m", "nothing staged", check=False).returncode, 0)
        self.repo.claude_runs("echo 'git commit later'", "toolu_echo", session=OTHER, transcript=str(other))
        self.repo.human()
        self.assertEqual(self.repo.commit("b.py", "y = 1\n").returncode, 0)
        self.agent_commit()
        self.wait_for(self.gcs / "bucket" / "sessions" / f"{SESSION}.jsonl.gz")
        time.sleep(1)
        uploaded = {p.name for p in (self.gcs / "bucket" / "sessions").iterdir()}
        self.assertEqual(uploaded, {f"{SESSION}.jsonl.gz"})

    def test_no_bucket_uploads_nothing(self):
        self.repo.env.pop("PROVENANCE_BUCKET")
        self.agent_commit()
        time.sleep(0.5)
        self.assertFalse(self.gcs.exists())
        self.assertIn("Claude-Session", self.repo.message())

    def test_bucket_from_git_config(self):
        self.repo.env.pop("PROVENANCE_BUCKET")
        self.repo.git("config", "provenance.bucket", "gs://bucket")
        self.agent_commit()
        self.wait_for(self.gcs / "bucket" / "sessions" / f"{SESSION}.jsonl.gz")

    def test_no_bucket_and_no_local_copy_is_explained(self):
        self.repo.env.pop("PROVENANCE_BUCKET")
        self.agent_commit()
        self.transcript.unlink()
        result = self.why("cfg.py:1")
        self.assertIn("no shared bucket is set", result.stderr)

    def test_manual_commit_uploads_nothing(self):
        self.repo.commit("cfg.py", "TIMEOUT = 5\n")
        time.sleep(0.5)
        self.assertFalse(self.gcs.exists())

    def entry(self, kind: str, **block) -> dict:
        return {"type": "assistant", "timestamp": block.pop("ts"), "message": {"role": "assistant", "content": [
            {"type": kind, **block}]}}

    def append(self, *entries: dict) -> None:
        with self.transcript.open("a") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

    def commit_as_agent(self, content: str, tool_use_id: str, message: str) -> None:
        self.repo.claude_runs("git commit", tool_use_id, transcript=str(self.transcript))
        self.assertEqual(self.repo.commit("cfg.py", content, message).returncode, 0)

    def why(self, *args: str) -> subprocess.CompletedProcess:
        why_py = PROVENANCE / "why.py"
        return self.repo.run("python3", str(why_py), *args, check=False)

    def test_same_line_changed_in_two_commits_of_one_session(self):
        uploaded = self.gcs / "bucket" / "sessions" / f"{SESSION}.jsonl.gz"
        self.append(
            self.entry("thinking", thinking="First guess: 30 seconds.", ts="2026-12-10T11:00:00Z"),
            self.entry("tool_use", id="toolu_e1", name="Write", input={"file_path": "/r/cfg.py", "content": "TIMEOUT = 30\n"}, ts="2026-12-10T11:00:01Z"),
            self.entry("tool_use", id="toolu_c1", name="Bash", input={"command": "git commit -m first"}, ts="2026-12-10T11:00:02Z"),
        )
        self.commit_as_agent("TIMEOUT = 30\n", "toolu_c1", "first")
        self.wait_for(uploaded)
        first_upload = gzip.decompress(uploaded.read_bytes()).decode()
        self.append(
            self.entry("thinking", thinking="Stripe retries at 20s, so 15 is safer.", ts="2026-12-10T12:00:00Z"),
            self.entry("tool_use", id="toolu_e2", name="Write", input={"file_path": "/r/cfg.py", "content": "TIMEOUT = 15\n"}, ts="2026-12-10T12:00:01Z"),
            self.entry("tool_use", id="toolu_c2", name="Bash", input={"command": "git commit -m second"}, ts="2026-12-10T12:00:02Z"),
        )
        self.commit_as_agent("TIMEOUT = 15\n", "toolu_c2", "second")
        for _ in range(100):
            if "toolu_c2" in gzip.decompress(uploaded.read_bytes()).decode():
                break
            time.sleep(0.1)
        self.assertNotIn("toolu_c2", first_upload)

        latest = self.why("cfg.py:1", "--remote", "--before", "1").stdout
        self.assertIn("Stripe retries at 20s", latest)
        self.assertIn("toolu_e2", latest)
        self.assertNotIn("toolu_e1", latest)

        older = self.why("cfg.py:1", "--remote", "--before", "1", "--rev", "HEAD^").stdout
        self.assertIn("First guess: 30 seconds.", older)
        self.assertIn("toolu_e1", older)
        self.assertNotIn("toolu_e2", older)

    def test_remote_only_env_skips_local_transcripts(self):
        self.agent_commit()
        self.wait_for(self.gcs / "bucket" / "sessions" / f"{SESSION}.jsonl.gz")
        self.repo.env["PROVENANCE_REMOTE_ONLY"] = "1"
        result = self.why("cfg.py:1")
        self.assertIn("Fetching session", result.stderr)
        self.assertIn(str(self.repo.env["PROVENANCE_CACHE"]), result.stdout)

    def test_no_access_explains_how_to_sign_in(self):
        self.agent_commit()
        self.repo.env["FAKE_GCS_ERROR"] = "AccessDeniedException: 403 someone@gmail.com does not have storage.objects.get access"
        result = self.why("cfg.py:1", "--remote")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("someone@gmail.com", result.stderr)
        self.assertIn("gcloud auth login", result.stderr)

    def test_missing_upload_is_explained(self):
        self.agent_commit()
        self.repo.env["FAKE_GCS_ERROR"] = "ERROR: (gcloud.storage.cp) The following URLs matched no objects or files"
        result = self.why("cfg.py:1", "--remote")
        self.assertIn("was never uploaded", result.stderr)

    def test_missing_gcloud_is_explained(self):
        self.agent_commit()
        self.repo.env["PROVENANCE_GCLOUD"] = "/nonexistent/gcloud"
        result = self.why("cfg.py:1", "--remote")
        self.assertIn("gcloud isn't installed", result.stderr)

    def test_why_reads_the_shared_copy_when_not_local(self):
        self.agent_commit()
        self.wait_for(self.gcs / "bucket" / "sessions" / f"{SESSION}.jsonl.gz")
        self.transcript.unlink()
        result = self.repo.run("python3", str(PROVENANCE / "why.py"), "cfg.py:1")
        self.assertIn("Shorten the timeout please", result.stdout)
        self.assertIn("2026-12-10 10:00:09 UTC [tool_use Write toolu_edit]", result.stdout)
        self.assertIn("shared copy", result.stderr)


if __name__ == "__main__":
    unittest.main()
