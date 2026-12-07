import hashlib
import io
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

SCRIPT_DIR = (
    pathlib.Path(__file__).resolve().parent.parent
    / "skills"
    / "catch-up-agent"
    / "scripts"
)
sys.path.insert(0, str(SCRIPT_DIR))

import catchup  # noqa: E402


class CatchupAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.workspace = self.root / "Projects" / "demo-app"
        self.workspace.mkdir(parents=True)
        self.env = {
            "CLAUDE_HOME": str(self.root / "claude"),
            "ANTIGRAVITY_HOME": str(self.root / "antigravity"),
            "CODEX_HOME": str(self.root / "codex"),
            "OPENCODE_HOME": str(self.root / "opencode"),
            "GEMINI_HOME": str(self.root / "gemini"),
        }
        self.patcher = mock.patch.dict(os.environ, self.env, clear=False)
        self.patcher.start()

    def tearDown(self) -> None:
        self.patcher.stop()
        self.tmp.cleanup()

    def test_claude_compacts_tail_turns_and_memory(self) -> None:
        encoded = catchup.norm_path(self.workspace).replace("/", "-")
        pdir = pathlib.Path(self.env["CLAUDE_HOME"]) / "projects" / encoded
        pdir.mkdir(parents=True)
        session = pdir / "sess-abc.jsonl"
        rows = [
            {
                "type": "user",
                "isCompactSummary": True,
                "timestamp": "2026-12-07T10:00:00Z",
                "message": {
                    "role": "user",
                    "content": "<system-reminder>noise</system-reminder>\nFirst compact: deployed backend.",
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "old turn before second compact"},
            },
            {
                "type": "user",
                "isCompactSummary": True,
                "timestamp": "2026-12-07T11:00:00Z",
                "message": {
                    "role": "user",
                    "content": "<artifact-content-authored-by-others/>\nSecond compact: built Read button.",
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "try it on the emulator"},
            },
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Worked on test site; WEBTOON failed."}],
                },
            },
        ]
        session.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

        mem = pdir / "memory"
        mem.mkdir()
        (mem / "emulator.md").write_text("Use .timing suffix on emulator.", encoding="utf-8")

        listed = catchup.list_claude(str(self.workspace))
        self.assertEqual(len(listed), 1)
        digest = catchup.read_claude(listed[0], compacts=2)
        self.assertEqual(len(digest.compacts), 2)
        self.assertIn("First compact: deployed backend.", digest.compacts[0].text)
        self.assertNotIn("system-reminder", digest.compacts[0].text)
        self.assertIn("Second compact: built Read button.", digest.compacts[1].text)
        self.assertEqual([t.role for t in digest.turns], ["user", "assistant"])
        self.assertEqual(digest.turns[0].text, "try it on the emulator")
        self.assertEqual(digest.turns[1].text, "Worked on test site; WEBTOON failed.")
        self.assertEqual(len(digest.memory_notes), 1)
        self.assertIn(".timing suffix", digest.memory_notes[0].excerpt)

    def test_antigravity_expands_truncated_checkpoint_and_excludes_self(self) -> None:
        brain = pathlib.Path(self.env["ANTIGRAVITY_HOME"]) / "brain"
        conv_old = brain / "conv-old" / ".system_generated" / "logs"
        conv_cur = brain / "conv-cur" / ".system_generated" / "logs"
        conv_old.mkdir(parents=True)
        conv_cur.mkdir(parents=True)

        cwd_str = catchup.norm_path(self.workspace)
        compact_rows = [
            {"type": "USER_INPUT", "content": f"Working in {cwd_str}"},
            {
                "type": "CHECKPOINT",
                "created_at": "2026-12-07T12:00:00Z",
                "content": "Truncated summary...",
                "truncated_fields": ["content"],
            },
            {
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>\nbuild release aab\n</USER_REQUEST>\n<ADDITIONAL_METADATA>meta</ADDITIONAL_METADATA>",
            },
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command"}]},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Built ascon-0.1.0-610-release.aab.",
            },
        ]
        full_rows = list(compact_rows)
        full_rows[1] = {
            "type": "CHECKPOINT",
            "created_at": "2026-12-07T12:00:00Z",
            "content": "Full untruncated checkpoint summary with all details.",
        }
        (conv_old / "transcript.jsonl").write_text(
            "\n".join(json.dumps(r) for r in compact_rows) + "\n", encoding="utf-8"
        )
        (conv_old / "transcript_full.jsonl").write_text(
            "\n".join(json.dumps(r) for r in full_rows) + "\n", encoding="utf-8"
        )
        (conv_cur / "transcript.jsonl").write_text(
            json.dumps({"type": "USER_INPUT", "content": f"Active in {cwd_str}"}) + "\n",
            encoding="utf-8",
        )

        listed = catchup.list_antigravity(str(self.workspace), exclude_session="conv-cur")
        self.assertEqual([s.session_id for s in listed], ["conv-old"])

        digest = catchup.read_antigravity(listed[0])
        self.assertEqual(len(digest.compacts), 1)
        self.assertIn("Full untruncated checkpoint summary", digest.compacts[0].text)
        self.assertEqual(len(digest.turns), 2)
        self.assertEqual(digest.turns[0].text, "build release aab")
        self.assertEqual(digest.turns[1].text, "Built ascon-0.1.0-610-release.aab.")

    def test_codex_reads_messages_and_flags_encrypted_compaction(self) -> None:
        sdir = pathlib.Path(self.env["CODEX_HOME"]) / "sessions" / "2026" / "12" / "07"
        sdir.mkdir(parents=True)
        rollout = sdir / "rollout-2026-12-07T10-00-00-abc.jsonl"
        rows = [
            {
                "type": "session_meta",
                "payload": {"session_id": "codex-1", "cwd": str(self.workspace)},
            },
            {
                "type": "response_item",
                "payload": {"type": "compaction", "encrypted_content": "opaque"},
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "developer",
                    "content": [{"type": "input_text", "text": "system prompt"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "fix lint errors"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Fixed 3 lint issues and pushed."}],
                },
            },
        ]
        rollout.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

        listed = catchup.list_codex(str(self.workspace))
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].session_id, "codex-1")
        digest = catchup.read_codex(listed[0])
        self.assertEqual([t.text for t in digest.turns], ["fix lint errors", "Fixed 3 lint issues and pushed."])
        self.assertTrue(any("encrypted" in w.lower() for w in digest.warnings))

    def test_opencode_v2_sqlite_with_compaction(self) -> None:
        odir = pathlib.Path(self.env["OPENCODE_HOME"])
        odir.mkdir(parents=True)
        db = odir / "opencode.db"
        conn = sqlite3.connect(db)
        conn.executescript(
            """
            CREATE TABLE session_v2 (
                id TEXT PRIMARY KEY,
                directory TEXT,
                title TEXT,
                time_created INTEGER,
                time_updated INTEGER
            );
            CREATE TABLE session_message (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                type TEXT,
                seq INTEGER,
                time_created INTEGER,
                data TEXT
            );
            CREATE TABLE session_part (
                message_id TEXT,
                session_id TEXT,
                ordinal INTEGER,
                type TEXT,
                data TEXT
            );
            """
        )
        cwd_str = catchup.norm_path(self.workspace)
        conn.execute(
            "INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?)",
            ("ses_1", cwd_str, "Refactor CLI", 1796500000000, 1796500100000),
        )
        conn.execute(
            "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?)",
            (
                "m1",
                "ses_1",
                "compaction",
                1,
                1796500010000,
                json.dumps({"summary": "## Objective\n- Shipped CLI v2"}),
            ),
        )
        conn.execute(
            "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?)",
            (
                "m2",
                "ses_1",
                "user",
                2,
                1796500020000,
                json.dumps({"metadata": {"displayText": "run all tests"}}),
            ),
        )
        conn.execute(
            "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?)",
            ("m3", "ses_1", "assistant", 3, 1796500030000, json.dumps({})),
        )
        conn.execute(
            "INSERT INTO session_part VALUES (?, ?, ?, ?, ?)",
            ("m3", "ses_1", 0, "text", json.dumps({"type": "text", "text": "All 14 tests pass."})),
        )
        conn.commit()
        conn.close()

        listed = catchup.list_opencode(str(self.workspace))
        self.assertEqual(len(listed), 1)
        digest = catchup.read_opencode(listed[0])
        self.assertEqual(digest.title, "Refactor CLI")
        self.assertEqual(len(digest.compacts), 1)
        self.assertIn("Shipped CLI v2", digest.compacts[0].text)
        self.assertEqual([t.text for t in digest.turns], ["run all tests", "All 14 tests pass."])

    def test_gemini_cli_hashed_chats(self) -> None:
        h = hashlib.sha256(catchup.norm_path(self.workspace).encode("utf-8")).hexdigest()
        chats = pathlib.Path(self.env["GEMINI_HOME"]) / "tmp" / h / "chats"
        chats.mkdir(parents=True)
        chat = chats / "session-001.json"
        chat.write_text(
            json.dumps(
                {
                    "messages": [
                        {"type": "user", "content": "audit dockerfile"},
                        {"type": "gemini", "content": "Switched base image to distroless."},
                    ]
                }
            ),
            encoding="utf-8",
        )

        listed = catchup.list_gemini(str(self.workspace))
        self.assertEqual(len(listed), 1)
        digest = catchup.read_gemini(listed[0])
        self.assertEqual(
            [t.text for t in digest.turns],
            ["audit dockerfile", "Switched base image to distroless."],
        )

    def test_cli_json_and_list(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = catchup.main(["--list", "--cwd", str(self.workspace), "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue()), [])

        rc_bad = catchup.main(["--agent", "unknown-agent"])
        self.assertEqual(rc_bad, 2)


if __name__ == "__main__":
    unittest.main()
