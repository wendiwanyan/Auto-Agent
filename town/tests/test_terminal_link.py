"""窗口和终端是同一段对话（town/sessionlog.py、chat.py）：什么档开的对话都能在终端接着，终端里开的对话进历史，终端说的窗口看得到。
真的 ChatStore、假的 claude、照真实格式写的 CLI 会话记录。真 CLI 对假 API 的来回在 test_fullmode_cli.py。

运行：python3 -m unittest discover town/tests
"""

import datetime
import json
import os
import shutil
import sys
import tempfile
import time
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
TZ = datetime.timezone(datetime.timedelta(hours=-8))


def line(kind, ts, content, entry="cli", uuid="u", **extra) -> str:
    return json.dumps({"type": kind, "timestamp": ts, "entrypoint": entry, "uuid": uuid, "message": {"content": content}, **extra},
                      ensure_ascii=False)


def typed(ts, text, uuid="u1"):
    return line("user", ts, text, uuid=uuid, promptSource="typed", turnOrigin="human")


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-log-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.path = self.base / "s.jsonl"

    def turns(self, *lines):
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return sessionlog.terminal_turns(self.path)[0]

    def test_keeps_what_you_typed_and_the_text_answer(self):
        rows = self.turns(
            typed("2026-11-06T18:00:00Z", "你好"),
            line("assistant", "2026-11-06T18:00:01Z", [{"type": "thinking", "thinking": "想想"}]),
            line("assistant", "2026-11-06T18:00:02Z", [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]),
            line("user", "2026-11-06T18:00:03Z", [{"type": "tool_result", "content": "结果"}]),
            line("assistant", "2026-11-06T18:00:04Z", [{"type": "text", "text": "答完了"}], uuid="a1"))
        self.assertEqual([r["role"] for r in rows], ["user", "assistant"])
        self.assertEqual(rows[0]["text"], "你好")
        self.assertEqual(rows[0]["uuid"], "u1")
        self.assertEqual(rows[1]["text"], "答完了")
        self.assertEqual(rows[1]["tools"], ["Bash"])

    def test_window_turns_are_skipped(self):
        rows = self.turns(
            line("user", "2026-11-06T18:00:00Z", "［小镇：出处］窗口说的", entry="sdk-cli", promptSource="sdk", turnOrigin="sdk"),
            line("assistant", "2026-11-06T18:00:01Z", [{"type": "text", "text": "窗口答的"}], entry="sdk-cli"),
            typed("2026-11-06T18:01:00Z", "终端说的"),
            line("assistant", "2026-11-06T18:01:01Z", [{"type": "text", "text": "终端答的"}]))
        self.assertEqual([r["text"] for r in rows], ["终端说的", "终端答的"])

    def test_not_your_words_are_dropped(self):
        rows = self.turns(
            line("user", "t" and "2026-11-06T18:00:00Z", "技能说明", isMeta=True),
            line("user", "2026-11-06T18:00:01Z", "This session is being continued from a previous conversation", isCompactSummary=True),
            line("user", "2026-11-06T18:00:02Z", "子任务", isSidechain=True),
            line("user", "2026-11-06T18:00:03Z", "<system-reminder>注入的</system-reminder>"),
            line("user", "2026-11-06T18:00:04Z", "<local-command-stdout>输出</local-command-stdout>"),
            line("user", "2026-11-06T18:00:05Z", [{"type": "text", "text": "[Request interrupted by user]"}]),
            line("user", "2026-11-06T18:00:06Z", "<task-notification>做完了</task-notification>", promptSource="system", turnOrigin="task_notification"),
            line("user", "2026-11-06T18:00:07Z", "别的会话转来的", promptSource="system", turnOrigin="peer"),
            line("assistant", "2026-11-06T18:00:08Z", [{"type": "text", "text": "API Error"}], isApiErrorMessage=True),
            line("assistant", "2026-11-06T18:00:09Z", [{"type": "text", "text": "子任务的回答"}], isSidechain=True))
        self.assertEqual(rows, [])

    def test_injected_block_is_stripped_but_the_message_stays(self):
        rows = self.turns(typed("2026-11-06T18:00:00Z", "<system-reminder>注入</system-reminder>\n真正的话"))
        self.assertEqual(rows[0]["text"], "真正的话")

    def test_slash_command_shows_as_typed(self):
        rows = self.turns(line("user", "2026-11-06T18:00:00Z", "<command-name>/effort</command-name>\n<command-message>effort</command-message>\n<command-args>max</command-args>"))
        self.assertEqual(rows[0]["text"], "/effort max")

    def test_broken_lines_are_skipped(self):
        self.path.write_text('not json "user"\n' + typed("2026-11-06T18:00:00Z", "还在") + '\n{"type": "user", "timestamp": "坏的"}\n', encoding="utf-8")
        self.assertEqual([r["text"] for r in sessionlog.terminal_turns(self.path)[0]], ["还在"])

    def test_missing_file_is_empty(self):
        self.assertEqual(sessionlog.terminal_turns(self.base / "没有.jsonl"), ([], False))

    def test_new_lines_show_up_and_big_files_are_cut(self):
        self.turns(typed("2026-11-06T18:00:00Z", "第一句"))
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(typed("2026-11-06T18:00:01Z", "第二句") + "\n")
        rows, cut = sessionlog.terminal_turns(self.path)
        self.assertEqual([r["text"] for r in rows], ["第一句", "第二句"])
        self.assertFalse(cut)
        with mock.patch.object(sessionlog, "TAIL_BYTES", 200):
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(typed("2026-11-06T18:00:02Z", "最后一句") + "\n")
            rows, cut = sessionlog.terminal_turns(self.path)
        self.assertTrue(cut)
        self.assertEqual(rows[-1]["text"], "最后一句")
        self.assertNotIn("第一句", [r["text"] for r in rows])

    def test_folder_name_matches_the_cli(self):
        self.assertEqual(sessionlog.folder_name("/Users/demo/projects/alpha"), "-Users-demo-projects-alpha")
        self.assertEqual(sessionlog.folder_name("/private/var/folders/h_/a.b/T"), "-private-var-folders-h--a-b-T")


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-link-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.wy = self.base / "wy"
        self.room_dir = self.wy / "proj"
        self.room_dir.mkdir(parents=True)
        self.home = self.base / "home"
        self.home.mkdir()
        self.project = fp.build_project(self.base / "project")
        rooms = [{"key": "acl", "name": "房间", "cwd": str(self.room_dir)}, {"key": "auto_agent", "name": "AA", "cwd": str(self.project)}]
        self.claude = self.base / "claude"
        self.claude.write_text('#!/bin/sh\necho "$@" >> "' + str(self.base) + '/args.txt"\nexit 0\n')
        self.claude.chmod(0o755)
        self.options = dict(project_root=self.project, now_fn=lambda: datetime.datetime(2026, 11, 6, 12, 0, 0), allowed_roots=[(self.wy, True), (self.project, False)],
                            claude_bin=str(self.claude), pair_notify=lambda code: True, env_extra={"HOME": str(self.home)}, local_tz=TZ)
        self.manager = chat.ChatManager(self.base / "state" / "chats", lambda: rooms, {}, full_mode=True, **self.options)
        self.addCleanup(self.manager.shutdown, 1.0)
        self.transcript = self.home / ".claude" / "projects" / sessionlog.folder_name(self.room_dir) / f"{SESSION}.jsonl"

    def window_conversation(self, profile="readonly"):
        """窗口里只读档聊过一轮（10:00 PST）。"""
        store = self.manager.store
        store.append("acl", CONV, {"kind": "meta", "id": CONV, "room": "acl", "title": "窗口开的", "created_at": "2026-11-06T10:00:00"})
        store.append("acl", CONV, {"kind": "user", "at": "2026-11-06T10:00:00", "job_id": "a" * 16, "text": "窗口说的", "profile": profile, "model": "opus", "effort": "high"})
        store.append("acl", CONV, {"kind": "assistant", "at": "2026-11-06T10:00:30", "job_id": "a" * 16, "text": "窗口答的", "session_id": SESSION, "status": "ok", "profile": profile})

    def write_transcript(self, *lines):
        fp.write(self.transcript, "\n".join(lines) + "\n")

    def test_every_profile_can_continue_in_the_terminal(self):
        for profile in ("readonly", "edit", "todo", "full"):
            shutil.rmtree(self.manager.store.base / "acl", ignore_errors=True)
            self.window_conversation(profile)
            self.write_transcript(line("user", "2026-11-06T18:00:00Z", "窗口说的", entry="sdk-cli"))
            view = self.manager.conversation(CONV)
            self.assertEqual(view["terminal_resume"]["session_id"], SESSION, profile)
            self.assertFalse(view["terminal_open"])
            reply = self.manager.term_open({"room": "acl", "conversation_id": CONV})
            self.assertTrue(reply["resumed"], profile)
            self.assertNotIn("conversation_id", reply)
            self.assertIn(("acl", "claude", SESSION), [t.key for t in self.manager.terms.sessions.values()])
            self.manager.terms.close_all()
            self.manager.terms.wait_all(3)

    def test_no_transcript_no_continue(self):
        self.window_conversation()
        self.assertNotIn("terminal_resume", self.manager.conversation(CONV))

    def test_terminal_turns_are_merged_by_time(self):
        self.window_conversation()
        self.write_transcript(
            line("user", "2026-11-06T18:00:00Z", "窗口说的", entry="sdk-cli"),  # PST 10:00：窗口那一轮，已经有记录了
            line("assistant", "2026-11-06T18:00:20Z", [{"type": "text", "text": "窗口答的"}], entry="sdk-cli"),
            typed("2026-11-06T18:05:00Z", "终端说的，地址 10.1.2.3", uuid="abcdef0123"),
            line("assistant", "2026-11-06T18:05:05Z", [{"type": "tool_use", "name": "Read", "input": {}}]),
            line("assistant", "2026-11-06T18:05:09Z", [{"type": "text", "text": "终端答的"}]))
        self.manager.store.append("acl", CONV, {"kind": "user", "at": "2026-11-06T10:10:00", "job_id": "b" * 16, "text": "窗口又说", "profile": "readonly"})
        self.manager.store.append("acl", CONV, {"kind": "assistant", "at": "2026-11-06T10:10:30", "job_id": "b" * 16, "text": "窗口又答", "session_id": SESSION, "status": "ok", "profile": "readonly"})
        rows = self.manager.conversation(CONV)["messages"]
        self.assertEqual([(m["role"], m.get("via"), m["at"]) for m in rows], [
            ("user", None, "2026-11-06T10:00:00"), ("assistant", None, "2026-11-06T10:00:30"),
            ("user", "terminal", "2026-11-06T10:05:00"), ("assistant", "terminal", "2026-11-06T10:05:09"),
            ("user", None, "2026-11-06T10:10:00"), ("assistant", None, "2026-11-06T10:10:30")])
        self.assertEqual(rows[2]["cite"], f"会话 {SESSION[:8]}/abcdef01")
        self.assertNotIn("10.1.2.3", rows[2]["text"])  # 和存档一样清洗
        self.assertEqual(rows[3]["tools"], [{"name": "Read", "detail": "", "error": False}])

    def test_full_switch_off_shows_no_terminal_turns(self):
        manager = chat.ChatManager(self.base / "state2" / "chats", lambda: [{"key": "acl", "name": "房间", "cwd": str(self.room_dir)}], {}, full_mode=False, **self.options)
        self.addCleanup(manager.shutdown, 1.0)
        self.manager = manager
        self.window_conversation()
        self.write_transcript(typed("2026-11-06T18:05:00Z", "终端说的"))
        self.assertEqual([m.get("via") for m in manager.conversation(CONV)["messages"]], [None, None])

    def test_new_terminal_goes_into_history_once_you_said_something(self):
        reply = self.manager.term_open({"room": "acl"})
        cid, session = reply["conversation_id"], reply["terminal"]["session_id"]
        self.assertFalse(reply["resumed"])
        self.assertEqual(self.manager.terms.get(reply["id"]).key, ("acl", "claude", session))
        self.assertEqual(self.manager.conversations("acl"), [])  # 还没说话：不算一段对话
        view = self.manager.conversation(cid)
        self.assertEqual(view["terminal_resume"]["session_id"], session)
        self.assertTrue(view["terminal_open"])
        self.manager.terms.close_all()
        self.manager.terms.wait_all(3)
        path = self.home / ".claude" / "projects" / sessionlog.folder_name(self.room_dir) / f"{session}.jsonl"
        fp.write(path, typed("2026-11-06T20:00:00Z", "在终端里开的第一句话") + "\n")
        later = datetime.datetime(2026, 11, 6, 13, 0, 0, tzinfo=TZ).timestamp()
        os.utime(path, (later, later))
        rows = self.manager.conversations("acl")
        self.assertEqual([r["id"] for r in rows], [cid])
        self.assertEqual(rows[0]["title"], "在终端里开的第一句话")
        self.assertTrue(rows[0]["terminal"])
        self.assertEqual(rows[0]["updated_at"], "2026-11-06T13:00:00")  # 最近在哪边说的都算
        view = self.manager.conversation(cid)
        self.assertEqual(view["title"], "在终端里开的第一句话")
        self.assertEqual([m["via"] for m in view["messages"]], ["terminal"])
        again = self.manager.term_open({"room": "acl", "conversation_id": cid})  # 再开就是接着，不是又一段新的
        self.assertTrue(again["resumed"])
        self.assertNotIn("conversation_id", again)
        self.assertEqual(self.manager.terms.get(again["id"]).key, ("acl", "claude", session))

    def test_each_new_terminal_is_its_own_conversation(self):
        first = self.manager.term_open({"room": "acl"})
        second = self.manager.term_open({"room": "acl"})
        self.assertNotEqual(first["conversation_id"], second["conversation_id"])
        self.assertNotEqual(first["id"], second["id"])

    def test_too_many_terminals_writes_no_conversation(self):
        before = list((self.manager.store.base / "acl").glob("*")) if (self.manager.store.base / "acl").exists() else []
        with mock.patch.object(self.manager.terms, "open", side_effect=OverflowError(8)), self.assertRaises(chat.ChatError):
            self.manager.term_open({"room": "acl"})
        after = list((self.manager.store.base / "acl").glob("*")) if (self.manager.store.base / "acl").exists() else []
        self.assertEqual(before, after)

    def test_codex_stays_out_of_history(self):
        fake = self.base / "codex"
        fake.write_text("#!/bin/sh\nexec cat\n")
        fake.chmod(0o755)
        self.manager._codex_setting = str(fake)
        reply = self.manager.term_open({"room": "acl", "tool": "codex"})
        self.assertNotIn("conversation_id", reply)
        self.assertNotIn("terminal", reply)

    def test_window_turn_after_an_empty_terminal_starts_fresh(self):
        reply = self.manager.term_open({"room": "acl"})
        self.manager.terms.close_all()
        self.manager.terms.wait_all(3)
        args = self.base / "args.txt"
        args.unlink(missing_ok=True)
        sent = self.manager.send({"room": "acl", "conversation_id": reply["conversation_id"], "message": "窗口接着说", "model": "haiku", "effort": "low", "profile": "readonly", "ultracode": False})
        self.manager.job(sent["job_id"])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not args.exists():
            time.sleep(0.05)
        self.assertNotIn("--resume", args.read_text())

    def test_window_turn_after_terminal_talk_resumes_that_session(self):
        reply = self.manager.term_open({"room": "acl"})
        session = reply["terminal"]["session_id"]
        self.manager.terms.close_all()
        self.manager.terms.wait_all(3)
        path = self.home / ".claude" / "projects" / sessionlog.folder_name(self.room_dir) / f"{session}.jsonl"
        fp.write(path, typed("2026-11-06T20:00:00Z", "在终端说过了") + "\n")
        args = self.base / "args.txt"
        args.unlink(missing_ok=True)
        self.manager.send({"room": "acl", "conversation_id": reply["conversation_id"], "message": "窗口接着说", "model": "haiku", "effort": "low", "profile": "readonly", "ultracode": False})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not args.exists():
            time.sleep(0.05)
        self.assertIn(f"--resume {session}", args.read_text())


if __name__ == "__main__":
    unittest.main()
