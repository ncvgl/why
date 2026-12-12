from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

PROVENANCE = Path(__file__).resolve().parents[1] / ".claude" / "provenance"
GITHOOKS = PROVENANCE / "githooks"
RECORD_HOOK = PROVENANCE / "record-commit-session.sh"
CLEAR_HOOK = PROVENANCE / "clear-commit-session.sh"
OTHER = "99999999-8888-7777-6666-555555555555"
WHY = PROVENANCE / "why.py"
SESSION = "11111111-2222-3333-4444-555555555555"


class Repo:
    def __init__(self, root: Path, env: dict):
        self.root = root
        self.env = env

    def run(self, *args: str, check: bool = True, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(args, cwd=self.root, env=self.env, input=stdin, capture_output=True, text=True, check=check)

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return self.run("git", *args, check=check)

    def write(self, name: str, content: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self, name: str, content: str, message: str = "change") -> subprocess.CompletedProcess:
        self.write(name, content)
        self.git("add", name)
        return self.git("commit", "-q", "-m", message, check=False)

    def claude_runs(self, command: str, tool_use_id: str = "toolu_test", session: str = SESSION,
                    transcript: str = "/dev/null") -> None:
        payload = {
            "session_id": session,
            "tool_use_id": tool_use_id,
            "transcript_path": transcript,
            "cwd": str(self.root),
            "tool_input": {"command": command},
        }
        self.run(str(RECORD_HOOK), stdin=json.dumps(payload))
        self.env["CLAUDE_CODE_SESSION_ID"] = session

    def claude_done(self, tool_use_id: str = "toolu_test", session: str = SESSION) -> None:
        payload = {"session_id": session, "tool_use_id": tool_use_id, "cwd": str(self.root)}
        self.run(str(CLEAR_HOOK), stdin=json.dumps(payload))

    def human(self) -> None:
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)

    def context_for(self, session: str) -> Path:
        return self.root / ".git" / "claude-commit-context" / f"{session}.json"

    @property
    def context_file(self) -> Path:
        return self.context_for(SESSION)

    def message(self) -> str:
        return self.git("log", "-1", "--format=%B").stdout


class RepoTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "CLAUDE_CODE_SESSION_ID"},
            "CLAUDE_CONFIG_DIR": str(base / "claude"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
        }
        root = base / "repo"
        root.mkdir()
        self.repo = Repo(root, env)
        self.repo.git("init", "-q", "-b", "main")
        self.repo.git("config", "core.hooksPath", str(GITHOOKS))
        self.assertEqual(self.repo.commit("README.md", "seed\n").returncode, 0)

    def tearDown(self):
        self.tmp.cleanup()


class ProvenanceTest(RepoTestCase):
    def test_record_hook_ignores_other_commands(self):
        self.repo.claude_runs("git status && ls")
        self.assertFalse(self.repo.context_file.exists())

    def test_record_hook_turns_the_git_hooks_on(self):
        self.repo.git("config", "--unset", "core.hooksPath")
        (self.repo.root / ".claude" / "provenance" / "githooks").mkdir(parents=True)
        self.repo.claude_runs("git commit -m x")
        self.assertEqual(self.repo.git("config", "core.hooksPath").stdout.strip(), ".claude/provenance/githooks")

    def test_record_hook_keeps_an_existing_hooks_path(self):
        self.repo.git("config", "core.hooksPath", ".husky")
        (self.repo.root / ".claude" / "provenance" / "githooks").mkdir(parents=True)
        self.repo.claude_runs("git commit -m x")
        self.assertEqual(self.repo.git("config", "core.hooksPath").stdout.strip(), ".husky")

    def test_record_hook_writes_session_and_tool_use(self):
        self.repo.claude_runs("git add -A && git commit -m x", "toolu_abc")
        context = json.loads(self.repo.context_file.read_text())
        self.assertEqual(context["session_id"], SESSION)
        self.assertEqual(context["tool_use_id"], "toolu_abc")

    def test_agent_commit_gets_trailers_and_consumes_context(self):
        self.repo.claude_runs("git commit -m x", "toolu_abc")
        self.assertEqual(self.repo.commit("a.py", "x = 1\n").returncode, 0)
        message = self.repo.message()
        self.assertIn(f"Claude-Session: {SESSION}", message)
        self.assertIn("Claude-Tool-Use: toolu_abc", message)
        self.assertFalse(self.repo.context_file.exists())

    def test_failed_agent_commit_leaves_nothing_for_a_human_commit(self):
        self.repo.claude_runs("git commit -m x", "toolu_blocked")
        self.assertNotEqual(self.repo.git("commit", "-q", "-m", "nothing staged", check=False).returncode, 0)
        self.repo.claude_done("toolu_blocked")
        self.assertFalse(self.repo.context_file.exists())
        self.repo.human()
        self.assertEqual(self.repo.commit("b.py", "y = 1\n").returncode, 0)
        self.assertNotIn("Claude-Session", self.repo.message())

    def test_human_commit_ignores_a_leftover_context(self):
        self.repo.claude_runs("grep -r 'git commit' .", "toolu_grep")
        self.assertTrue(self.repo.context_file.exists())
        self.repo.human()
        self.assertEqual(self.repo.commit("b.py", "y = 1\n").returncode, 0)
        self.assertNotIn("Claude-Session", self.repo.message())

    def test_concurrent_sessions_each_get_their_own_commit(self):
        self.repo.claude_runs("git commit -m mine", "toolu_mine", session=SESSION)
        self.repo.claude_runs("git commit -m other", "toolu_other", session=OTHER)
        self.assertEqual(self.repo.commit("b.py", "y = 1\n").returncode, 0)
        message = self.repo.message()
        self.assertIn(f"Claude-Session: {OTHER}", message)
        self.assertIn("Claude-Tool-Use: toolu_other", message)
        self.assertTrue(self.repo.context_for(SESSION).exists())

    def test_clear_hook_only_removes_its_own_tool_call(self):
        self.repo.claude_runs("git commit -m x", "toolu_new")
        self.repo.claude_done("toolu_old")
        self.assertTrue(self.repo.context_file.exists())
        self.repo.claude_done("toolu_new")
        self.assertFalse(self.repo.context_file.exists())

    def test_manual_commit_has_no_trailers(self):
        self.assertEqual(self.repo.commit("a.py", "x = 1\n").returncode, 0)
        self.assertNotIn("Claude-Session", self.repo.message())

    def test_stale_context_is_ignored(self):
        self.repo.claude_runs("git commit -m x")
        context = json.loads(self.repo.context_file.read_text())
        context["ts"] = int(time.time()) - 3600
        self.repo.context_file.write_text(json.dumps(context))
        self.assertEqual(self.repo.commit("a.py", "x = 1\n").returncode, 0)
        self.assertNotIn("Claude-Session", self.repo.message())

    def test_amend_replaces_trailers(self):
        self.repo.claude_runs("git commit -m x", "toolu_first")
        self.repo.commit("a.py", "x = 1\n")
        self.repo.claude_runs("git commit --amend --no-edit", "toolu_second")
        self.repo.git("commit", "-q", "--amend", "--no-edit")
        message = self.repo.message()
        self.assertEqual(message.count("Claude-Tool-Use:"), 1)
        self.assertIn("toolu_second", message)

    def test_why_finds_the_edit_and_its_reasoning(self):
        line = "TIMEOUT_SECONDS = 42"
        transcript = Path(self.repo.env["CLAUDE_CONFIG_DIR"]) / "projects" / "-repo" / f"{SESSION}.jsonl"
        transcript.parent.mkdir(parents=True)
        entries = [
            {"type": "user", "timestamp": "2026-12-01T09:30:00.000Z", "message": {"role": "user", "content": "Make the webhook wait longer"}},
            {"type": "assistant", "message": {"content": [
                {"type": "thinking", "thinking": "Stripe retries after 40s, so 42 avoids a double delivery."},
                {"type": "tool_use", "id": "toolu_edit", "name": "Write",
                 "input": {"file_path": str(self.repo.root / "cfg.py"), "content": line + "\n"}},
            ]}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "toolu_commit", "name": "Bash", "input": {"command": "git commit -m t"}},
            ]}},
        ]
        transcript.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
        self.repo.claude_runs("git commit -m t", "toolu_commit")
        self.repo.commit("cfg.py", line + "\n", "Webhook timeout")
        out = self.repo.run("python3", str(WHY), "cfg.py:1").stdout
        self.assertIn("Stripe retries after 40s", out)
        self.assertIn("toolu_edit", out)
        self.assertIn("2026-12-01 09:30:00 UTC [user] Make the webhook wait longer", out)

    def test_why_with_cloud_session_url(self):
        self.repo.write("a.py", "x = 1\n")
        self.repo.git("add", "a.py")
        self.repo.git("commit", "-q", "-m", "x", "-m", "Claude-Session: https://claude.ai/code/session_abc")
        out = self.repo.run("python3", str(WHY), "a.py:1").stdout
        self.assertIn("cloud session", out)
        self.assertIn("https://claude.ai/code/session_abc", out)

    def test_why_rev_follows_the_line_not_the_number(self):
        self.repo.commit("a.py", "one = 1\ntwo = 2\nkeep = 1\n", "original")
        self.repo.commit("a.py", "keep = 1\n", "cleanup")
        sha = self.repo.git("rev-parse", "HEAD").stdout.strip()
        out = self.repo.run("python3", str(WHY), "a.py:1", "--rev", f"{sha}^").stdout
        self.assertIn("Line:   keep = 1", out)
        self.assertIn("original", out)

    def write_transcript(self, *blocks: dict) -> None:
        transcript = Path(self.repo.env["CLAUDE_CONFIG_DIR"]) / "projects" / "-repo" / f"{SESSION}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        entries = [{"type": "assistant", "message": {"content": [b]}} for b in blocks]
        transcript.write_text("".join(json.dumps(e) + "\n" for e in entries))

    def test_why_finds_an_edit_made_by_an_escaped_shell_command(self):
        line = 'print("a\\n".join(rows) + "\\n")'
        self.write_transcript(
            {"type": "thinking", "thinking": "Join rows with real newlines."},
            {"type": "tool_use", "id": "toolu_sed", "name": "Bash",
             "input": {"command": "sed -i '' 's|old|print(\"a\\\\n\".join(rows) + \"\\\\n\")|' out.py"}},
            {"type": "tool_use", "id": "toolu_commit", "name": "Bash", "input": {"command": "git commit"}},
        )
        self.repo.claude_runs("git commit", "toolu_commit")
        self.repo.commit("out.py", line + "\n")
        out = self.repo.run("python3", str(WHY), "out.py:1").stdout
        self.assertIn("toolu_sed", out)
        self.assertIn("Join rows with real newlines.", out)

    def test_why_rev_follows_a_line_whose_content_changed(self):
        self.repo.commit("a.py", "x = 1\nvalue = compute(1)\ny = 2\n", "original")
        self.repo.commit("a.py", "import os\nimport sys\nx = 1\nvalue = compute(2)\ny = 2\n", "changed")
        out = self.repo.run("python3", str(WHY), "a.py:4", "--rev", "HEAD^").stdout
        self.assertIn("value = compute(1)", out)
        self.assertIn("original", out)

    def test_why_explains_bad_locations(self):
        self.repo.commit("a.py", "x = 1\n")
        self.repo.write("a.py", "x = 1\ny = 2\n")
        cases = {"a.py": "expected path/to/file:LINE", "a.py:99": "no line 99", "a.py:0": "Lines start at 1",
                 "a.py:2": "isn't committed yet", "nope.py:1": "nope.py not found"}
        for location, message in cases.items():
            with self.subTest(location):
                result = self.repo.run("python3", str(WHY), location, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_why_follows_lines_shifted_by_uncommitted_edits(self):
        self.repo.commit("a.py", "x = 1\nkeep = 2\n", "original")
        self.repo.write("a.py", "import os\nx = 1\nkeep = 2\n")
        out = self.repo.run("python3", str(WHY), "a.py:3").stdout
        self.assertIn("Line:   keep = 2", out)
        self.assertIn("original", out)

    def test_why_leaves_no_bytecode_behind(self):
        self.repo.commit("a.py", "x = 1\n")
        shutil.rmtree(PROVENANCE / "__pycache__", ignore_errors=True)
        self.repo.run("python3", str(WHY), "a.py:1")
        self.assertFalse((PROVENANCE / "__pycache__").exists())

    def test_why_without_trailer_points_to_history(self):
        self.repo.commit("a.py", "x = 1\n")
        out = self.repo.run("python3", str(WHY), "a.py:1").stdout
        self.assertIn("No Claude-Session trailer", out)
        self.assertIn("--rev", out)

    def test_why_on_the_root_commit_offers_no_parent(self):
        root = self.repo.git("rev-list", "--max-parents=0", "HEAD").stdout.strip()
        out = self.repo.run("python3", str(WHY), "README.md:1").stdout
        self.assertIn("No Claude-Session trailer", out)
        self.assertNotIn(f"{root}^", out)


if __name__ == "__main__":
    unittest.main()
