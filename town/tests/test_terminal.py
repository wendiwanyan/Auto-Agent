"""对话亭的“开终端”：不真开窗口（open_in_terminal 换成记下脚本），脚本文字另外真用 zsh 跑一次。

运行：python3 -m unittest discover town/tests
"""

import datetime
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent))

import chat  # noqa: E402
import fake_project as fp  # noqa: E402
import sessionlog  # noqa: E402

SESSION = "12345678-1234-4234-8234-123456789abc"
CONV = "20261106-101500-abcdef"


class OpenTerminalTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-term-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.wy = self.base / "wy"
        self.room_dir = self.wy / "proj"
        self.room_dir.mkdir(parents=True)
        self.project = fp.build_project(self.base / "project")
        self.rooms = [{"key": "acl", "name": "房间", "cwd": str(self.room_dir), "cwd_label": "~/x"},
                      {"key": "auto_agent", "name": "AA", "cwd": str(self.project), "cwd_label": "~/a"}]
        self.claude = self.base / "claude"
        self.claude.write_text("#!/bin/sh\n")
        self.claude.chmod(0o755)
        self.manager = chat.ChatManager(self.base / "state" / "chats", lambda: self.rooms, {}, project_root=self.project,
                                        now_fn=datetime.datetime.now, allowed_roots=[(self.wy, True), (self.project, False)],
                                        claude_bin=str(self.claude), full_mode=True, pair_notify=lambda code: True,
                                        env_extra={"HOME": str(self.base / "home")})
        self.addCleanup(self.manager.shutdown, 1.0)
        self.scripts = []
        for target, kwargs in ((chat, {"open_in_terminal": self.scripts.append}),):
            patcher = mock.patch.multiple(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def conversation(self, full=True, session=SESSION, transcript=True):
        self.manager.store.append("acl", CONV, {"kind": "meta", "id": CONV, "room": "acl", "title": "t", "created_at": "2026-11-06T10:15:00"})
        self.manager.store.summary = lambda room, cid: {"full": full, "session_id": session}
        if transcript:
            fp.write(self.base / "home" / ".claude" / "projects" / sessionlog.folder_name(self.room_dir) / f"{session}.jsonl", "{}\n")

    def test_new_session_when_no_conversation(self):
        reply = self.manager.open_terminal({"room": "acl"})
        self.assertFalse(reply["resumed"])
        self.assertNotIn("--resume", self.scripts[0])
        self.assertIn(f"--session-id {reply['terminal']['session_id']}", self.scripts[0])  # 编号小镇定好，记进历史
        self.assertTrue(self.manager.store.exists("acl", reply["conversation_id"]))
        self.assertIn(f"cd {self.room_dir}", self.scripts[0])

    def test_resumes_full_conversation(self):
        self.conversation()
        with mock.patch.object(chat, "session_open_elsewhere", return_value=False):
            self.assertTrue(self.manager.open_terminal({"room": "acl", "conversation_id": CONV})["resumed"])
        self.assertIn(f"--resume {SESSION}", self.scripts[0])

    def test_restricted_conversation_resumes_too(self):
        self.conversation(full=False)
        with mock.patch.object(chat, "session_open_elsewhere", return_value=False):
            self.assertTrue(self.manager.open_terminal({"room": "acl", "conversation_id": CONV})["resumed"])
        self.assertIn(f"--resume {SESSION}", self.scripts[0])

    def test_session_without_a_transcript_starts_under_that_id(self):
        self.conversation(transcript=False)
        with mock.patch.object(chat, "session_open_elsewhere", return_value=False):
            reply = self.manager.open_terminal({"room": "acl", "conversation_id": CONV})
        self.assertFalse(reply["resumed"])
        self.assertIn(f"--session-id {SESSION}", self.scripts[0])

    def test_system_terminal_can_open_codex(self):
        fake = self.base / "codex"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)
        self.manager._codex_setting = str(fake)
        self.conversation()
        self.assertFalse(self.manager.open_terminal({"room": "acl", "tool": "codex", "conversation_id": CONV})["resumed"])
        self.assertIn(str(fake), self.scripts[0])
        self.assertNotIn("--resume", self.scripts[0])

    def test_page_cannot_inject(self):
        for payload in ({"room": "acl", "conversation_id": "x; rm -rf ~"}, {"room": "nope"}, {"room": "auto_agent"}, {}, "x"):
            with self.assertRaises(chat.ChatError):
                self.manager.open_terminal(payload)
        self.conversation(session="abc; touch /tmp/pwned", transcript=False)
        with self.assertRaises(chat.ChatError):
            self.manager.open_terminal({"room": "acl", "conversation_id": CONV})
        self.assertEqual(self.scripts, [])

    def test_refuses_when_already_open(self):
        self.conversation()
        with mock.patch.object(chat, "session_open_elsewhere", return_value=True), self.assertRaises(chat.ChatError) as caught:
            self.manager.open_terminal({"room": "acl", "conversation_id": CONV})
        self.assertEqual(caught.exception.code, "open_elsewhere")

    def test_refuses_while_running(self):
        self.conversation()
        running = mock.Mock(conversation_id=CONV)
        with mock.patch.object(self.manager, "running_jobs", return_value=[running]), self.assertRaises(chat.ChatError) as caught:
            self.manager.open_terminal({"room": "acl", "conversation_id": CONV})
        self.assertEqual(caught.exception.code, "busy")

    def test_switch_off_refuses(self):
        self.manager.state_root.mkdir(parents=True, exist_ok=True)
        (self.manager.state_root / "full-mode.off").write_text("")
        with self.assertRaises(chat.ChatError):
            self.manager.open_terminal({"room": "acl"})
        self.assertEqual(self.scripts, [])


class ScriptTests(unittest.TestCase):
    def test_script_runs_in_room_and_removes_itself(self):
        base = Path(tempfile.mkdtemp(prefix="town-term-")).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        room = base / "it's a room"
        room.mkdir()
        fake = base / "fake claude"
        fake.write_text(f"#!/bin/sh\npwd > '{base}/where'\necho \"$@\" > '{base}/args'\n")
        fake.chmod(0o755)
        script = base / "t.command"
        script.write_text(chat.terminal_script(str(fake), str(room), SESSION))
        script.chmod(0o700)
        subprocess.run([str(script)], check=True, env={**os.environ, "SHELL": "/usr/bin/true"}, timeout=20)
        self.assertEqual((base / "where").read_text().strip(), str(room))
        self.assertEqual((base / "args").read_text().strip(), f"--resume {SESSION}")
        self.assertFalse(script.exists())

    def test_open_failure_leaves_no_file(self):
        made = []
        real = tempfile.mkstemp

        def track(**kwargs):
            out = real(**kwargs)
            made.append(out[1])
            return out

        with mock.patch.object(tempfile, "mkstemp", track), mock.patch.object(
                subprocess, "run", side_effect=OSError("no")), self.assertRaises(chat.ChatError):
            chat.open_in_terminal("x")
        self.assertFalse(os.path.exists(made[0]))

    def test_script_file_is_private(self):
        made = []
        real = tempfile.mkstemp

        def track(**kwargs):
            out = real(**kwargs)
            made.append(out[1])
            return out

        with mock.patch.object(tempfile, "mkstemp", track), mock.patch.object(subprocess, "run"):
            chat.open_in_terminal("x")
        self.addCleanup(os.unlink, made[0])
        self.assertEqual(stat.S_IMODE(os.stat(made[0]).st_mode), 0o700)

    def test_detects_a_resumed_session(self):
        with mock.patch.object(subprocess, "run", return_value=mock.Mock(stdout=f"/bin/claude --resume {SESSION}\n")):
            self.assertTrue(chat.session_open_elsewhere(SESSION))
            self.assertFalse(chat.session_open_elsewhere("other"))
        with mock.patch.object(subprocess, "run", side_effect=OSError("no")):
            self.assertFalse(chat.session_open_elsewhere(SESSION))


if __name__ == "__main__":
    unittest.main()
