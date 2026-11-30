"""对话亭里嵌的终端：真 PTY、假 claude（shell 脚本），覆盖 chatterm.py、ChatManager 的接口和 HTTP 这一层。

运行：python3 -m unittest discover town/tests
"""

import base64
import datetime
import http.client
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
import chatterm  # noqa: E402
import fake_project as fp  # noqa: E402
import sessionlog  # noqa: E402

SESSION = "12345678-1234-4234-8234-123456789abc"
CONV = "20261106-101500-abcdef"
FAKE_CLAUDE = '#!/bin/sh\necho "ARGS[$*]"\necho "CWD[$(pwd)]"\necho "TERM[$TERM]"\nstty size\ntty\nexec cat\n'


def env():
    return {"PATH": os.environ["PATH"], "TERM": "xterm-256color", "LANG": "en_US.UTF-8"}


def read_until(term, needle, timeout=10.0, offset=0) -> bytes:
    seen = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data, offset, exited, _ = term.read_after(offset, 0.2)
        seen += data
        if needle in seen:
            return seen
        if exited:
            break
    raise AssertionError(f"等不到 {needle!r}，只有 {seen!r}")


def wait_exit(term, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with term.cond:
            if term.exited:
                return term.code
        time.sleep(0.02)
    raise AssertionError("进程没退出")


class SessionTests(unittest.TestCase):
    def start(self, script, cols=100, rows=30):
        term = chatterm.TermSession("k", ["/bin/sh", "-c", script], "/tmp", env(), cols, rows)
        self.addCleanup(term.close)
        return term

    def test_is_a_real_terminal_with_the_asked_size(self):
        term = self.start("tty; stty size; exec cat")
        seen = read_until(term, b"30 100")
        self.assertIn(b"/dev/ttys", seen)
        self.assertNotIn(b"not a tty", seen)

    def test_input_reaches_the_program(self):
        term = self.start("exec cat")
        self.assertTrue(term.write("你好\n".encode()))
        read_until(term, "你好".encode())

    def test_ctrl_c_interrupts_the_foreground(self):
        term = self.start("sleep 30")
        time.sleep(0.3)
        term.write(b"\x03")
        self.assertNotEqual(wait_exit(term, 5.0), 0)

    def test_resize_reaches_the_program(self):
        term = self.start('trap "stty size" WINCH; echo READY; while :; do sleep 0.05; done')
        read_until(term, b"READY")
        term.resize(120, 40)
        read_until(term, b"40 120")

    def test_exit_code_and_last_output(self):
        term = self.start("echo bye; exit 7")
        self.assertEqual(wait_exit(term), 7)
        data, offset, exited, _ = term.read_after(0, 0.1)
        self.assertIn(b"bye", data)
        self.assertFalse(exited)  # 还有没读的输出
        data, _, exited, code = term.read_after(offset, 0.1)
        self.assertEqual((data, exited, code), (b"", True, 7))
        self.assertFalse(term.write(b"x"))

    def test_buffer_is_bounded_and_reader_catches_up(self):
        with mock.patch.object(chatterm, "BUFFER_BYTES", 1000):
            term = self.start("yes x | head -c 100000; echo END; exit 0")
            wait_exit(term)
            self.assertLessEqual(len(term.buffer), 1000)
            data, offset, _, _ = term.read_after(0, 0.1)
            self.assertIn(b"END", data)
            self.assertEqual(offset, term.total)
            self.assertGreater(term.total, 90000)

    def test_close_escalates_past_a_program_ignoring_hup(self):
        with mock.patch.object(chatterm, "TERM_GRACE_S", 0.3):
            term = self.start('trap "" HUP TERM; echo READY; while :; do sleep 0.05; done')
            read_until(term, b"READY")
            term.close()
            term.close()  # 再点一次没事
            self.assertIsNotNone(wait_exit(term, 5.0))

    def test_background_child_holding_the_pty_does_not_hang(self):
        term = self.start("sleep 30 & echo up; exit 0")
        self.assertEqual(wait_exit(term, 5.0), 0)


class HostTests(unittest.TestCase):
    def setUp(self):
        self.host = chatterm.TermHost()
        self.addCleanup(self.host.close_all)

    def spawn(self, key):
        return chatterm.TermSession(key, ["/bin/sh", "-c", "exec cat"], "/tmp", env(), 80, 24)

    def test_same_key_reuses_and_check_runs_only_for_new(self):
        check = mock.Mock()
        first, reused = self.host.open(("a", None), self.spawn, check)
        self.assertFalse(reused)
        second, reused = self.host.open(("a", None), self.spawn, check)
        self.assertTrue(reused)
        self.assertIs(first, second)
        check.assert_called_once()

    def test_limit(self):
        for i in range(chatterm.MAX_SESSIONS):
            self.host.open(("a", i), self.spawn)
        with self.assertRaises(OverflowError):
            self.host.open(("a", 99), self.spawn)

    def test_exited_is_replaced(self):
        first, _ = self.host.open(("a", None), self.spawn)
        first.close()
        wait_exit(first)
        second, reused = self.host.open(("a", None), self.spawn)
        self.assertFalse(reused)
        self.assertIsNot(first, second)
        self.assertIsNone(self.host.get(first.id))

    def test_refused_check_starts_nothing(self):
        spawn = mock.Mock()
        with self.assertRaises(ValueError):
            self.host.open(("a", None), spawn, mock.Mock(side_effect=ValueError))
        spawn.assert_not_called()


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-term-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.wy = self.base / "wy"
        self.room_dir = self.wy / "proj"
        self.room_dir.mkdir(parents=True)
        self.home = self.base / "home"
        self.home.mkdir()
        self.project = fp.build_project(self.base / "project")
        rooms = [{"key": "alpha", "name": "房间", "cwd": str(self.room_dir)},
                 {"key": "auto_agent", "name": "AA", "cwd": str(self.project)}]
        self.claude = self.base / "claude"
        self.claude.write_text(FAKE_CLAUDE)
        self.claude.chmod(0o755)
        self.manager = chat.ChatManager(self.base / "state" / "chats", lambda: rooms, {}, project_root=self.project,
                                        now_fn=datetime.datetime.now, allowed_roots=[(self.wy, True), (self.project, False)],
                                        claude_bin=str(self.claude), full_mode=True, pair_notify=lambda code: True,
                                        env_extra={"HOME": str(self.home)})
        self.addCleanup(self.manager.shutdown, 1.0)

    def conversation(self, full=True, session=SESSION):
        self.manager.store.append("alpha", CONV, {"kind": "meta", "id": CONV, "room": "alpha", "title": "t",
                                                "created_at": "2026-11-06T10:15:00"})
        self.manager.store.summary = lambda room, cid: {"full": full, "session_id": session}
        fp.write(self.home / ".claude" / "projects" / sessionlog.folder_name(self.room_dir) / f"{session}.jsonl", "{}\n")

    def test_opens_claude_in_room_with_size(self):
        reply = self.manager.term_open({"room": "alpha", "cols": 90, "rows": 33})
        self.assertEqual((reply["reused"], reply["resumed"]), (False, False))
        seen = read_until(self.manager.term(reply["id"]), b"/dev/ttys")
        self.assertIn(f"CWD[{self.room_dir}]".encode(), seen)
        self.assertIn(f"ARGS[--session-id {reply['terminal']['session_id']} --model {chat.TOWN_MODEL} --effort {chat.TOWN_EFFORT}]".encode(), seen)  # 新对话：编号小镇定好，记进历史
        self.assertTrue(reply["conversation_id"])
        self.assertIn(b"TERM[xterm-256color]", seen)
        self.assertIn(b"33 90", seen)

    def test_resumes_session_and_reuses_terminal(self):
        self.conversation()
        with mock.patch.object(chat, "session_open_elsewhere", return_value=False):
            first = self.manager.term_open({"room": "alpha", "conversation_id": CONV})
        self.assertTrue(first["resumed"])
        read_until(self.manager.term(first["id"]), f"ARGS[--resume {SESSION} --model {chat.TOWN_MODEL} --effort {chat.TOWN_EFFORT}]".encode())
        with mock.patch.object(chat, "session_open_elsewhere", return_value=True):  # 那就是它自己，要接上
            second = self.manager.term_open({"room": "alpha", "conversation_id": CONV})
        self.assertEqual((second["id"], second["reused"]), (first["id"], True))

    def test_refuses_a_session_open_elsewhere(self):
        self.conversation()
        with mock.patch.object(chat, "session_open_elsewhere", return_value=True), self.assertRaises(chat.ChatError) as caught:
            self.manager.term_open({"room": "alpha", "conversation_id": CONV})
        self.assertEqual(caught.exception.code, "open_elsewhere")

    def test_ps_sees_the_session_while_open(self):
        self.conversation()
        self.claude.write_text("#!/bin/sh\ntty\nsleep 30\n")  # 不 exec：命令行里还留着 --resume，和真 claude 一样
        reply = self.manager.term_open({"room": "alpha", "conversation_id": CONV})
        term = self.manager.term(reply["id"])
        read_until(term, b"/dev/ttys")
        self.assertTrue(chat.session_open_elsewhere(SESSION))  # 发送就靠这个挡住
        term.close()
        wait_exit(term)
        self.assertFalse(chat.session_open_elsewhere(SESSION))

    def test_refuses_while_this_conversation_runs(self):
        self.conversation()
        with mock.patch.object(self.manager, "running_jobs", return_value=[mock.Mock(conversation_id=CONV)]), \
                self.assertRaises(chat.ChatError) as caught:
            self.manager.term_open({"room": "alpha", "conversation_id": CONV})
        self.assertEqual(caught.exception.code, "busy")

    def codex(self):
        fake = self.base / "codex"
        fake.write_text('#!/bin/sh\necho "CODEX[$*]"\necho "CWD[$(pwd)]"\ntty\nexec cat\n')
        fake.chmod(0o755)
        self.manager._codex_setting = str(fake)

    def test_codex_runs_in_room_as_a_new_session(self):
        self.codex()
        reply = self.manager.term_open({"room": "alpha", "tool": "codex"})
        seen = read_until(self.manager.term(reply["id"]), b"/dev/ttys")
        self.assertIn(b"CODEX[]", seen)
        self.assertIn(f"CWD[{self.room_dir}]".encode(), seen)

    def test_codex_ignores_the_conversation_and_never_blocks_it(self):
        self.codex()
        self.conversation()
        with mock.patch.object(chat, "session_open_elsewhere", return_value=True), \
                mock.patch.object(self.manager, "running_jobs", return_value=[mock.Mock(conversation_id=CONV)]):
            reply = self.manager.term_open({"room": "alpha", "tool": "codex", "conversation_id": CONV})
        self.assertFalse(reply["resumed"])
        self.assertNotIn(b"--resume", read_until(self.manager.term(reply["id"]), b"/dev/ttys"))
        self.assertFalse(chat.session_open_elsewhere(SESSION))

    def test_claude_and_codex_are_separate_terminals_in_one_room(self):
        self.codex()
        claude = self.manager.term_open({"room": "alpha"})
        codex = self.manager.term_open({"room": "alpha", "tool": "codex"})
        self.assertNotEqual(claude["id"], codex["id"])
        again = self.manager.term_open({"room": "alpha", "tool": "codex"})
        self.assertEqual((again["id"], again["reused"]), (codex["id"], True))

    def test_only_the_two_tools(self):
        for tool in ("sh", "/bin/sh", "", None, 3):
            with self.assertRaises(chat.ChatError) as caught:
                self.manager.term_open({"room": "alpha", "tool": tool})
            self.assertEqual(caught.exception.code, "bad_tool")

    def test_missing_codex(self):
        with mock.patch.object(chat.shutil, "which", return_value=None):
            self.assertEqual(self.manager.term_tools(), ["claude"])
            with self.assertRaises(chat.ChatError) as caught:
                self.manager.term_open({"room": "alpha", "tool": "codex"})
        self.assertEqual(caught.exception.code, "no_tool")

    def test_page_cannot_choose_what_runs(self):
        for payload in ({"room": "alpha", "conversation_id": "x; rm -rf ~"}, {"room": "nope"}, {"room": "auto_agent"}, {}, "x"):
            with self.assertRaises(chat.ChatError):
                self.manager.term_open(payload)
        reply = self.manager.term_open({"room": "alpha", "argv": ["/bin/sh"], "cwd": "/", "session": "evil"})
        seen = read_until(self.manager.term(reply["id"]), b"/dev/ttys")
        self.assertIn(f"ARGS[--session-id {reply['terminal']['session_id']} --model {chat.TOWN_MODEL} --effort {chat.TOWN_EFFORT}]".encode(), seen)
        self.assertNotIn(b"evil", seen)
        self.assertIn(f"CWD[{self.room_dir}]".encode(), seen)

    def test_input_checks(self):
        reply = self.manager.term_open({"room": "alpha"})
        for payload in ({"id": "0" * 16, "data": "x"}, {"id": 3, "data": "x"}, {}, "x"):
            with self.assertRaises(chat.ChatError) as caught:
                self.manager.term_input(payload)
            self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(chat.ChatError):
            self.manager.term_input({"id": reply["id"], "data": 5})
        with self.assertRaises(chat.ChatError) as caught:
            self.manager.term_input({"id": reply["id"], "data": "x" * (chatterm.MAX_INPUT_BYTES + 1)})
        self.assertEqual(caught.exception.status, 413)

    def test_off_switch_stops_terminals(self):
        reply = self.manager.term_open({"room": "alpha"})
        term = self.manager.term(reply["id"])
        read_until(term, b"/dev/ttys")
        self.manager.state_root.mkdir(parents=True, exist_ok=True)
        (self.manager.state_root / "full-mode.off").write_text("")
        wait_exit(term, 8.0)
        with self.assertRaises(chat.ChatError):
            self.manager.term_open({"room": "alpha"})

    def test_shutdown_stops_terminals(self):
        reply = self.manager.term_open({"room": "alpha"})
        term = self.manager.term(reply["id"])
        read_until(term, b"/dev/ttys")
        self.manager.shutdown(1.0)
        wait_exit(term, 8.0)


class HttpTests(unittest.TestCase):
    """真服务器：令牌之外要配对，流和打字都通。"""

    @classmethod
    def setUpClass(cls):
        from test_fullmode_host import FullEnv  as ChatEnv
        cls.env = ChatEnv()
        cls.env.claude.write_text(FAKE_CLAUDE)
        cls.env.pair()

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def stream(self, term_id, after=0):
        conn = http.client.HTTPConnection("127.0.0.1", self.env.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", f"/api/chat/terminal/stream?id={term_id}&after={after}",
                     headers={"X-Town-Token": self.env.token, "Sec-Fetch-Site": "same-origin", "Host": f"127.0.0.1:{self.env.port}",
                              "Cookie": f"{self._cookie_name()}={self.env.cookie}"})
        return conn.getresponse()

    @staticmethod
    def _cookie_name():
        import fullmode
        return fullmode.PAIR_COOKIE

    def read_events(self, response, until):
        seen = b""
        events = []
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            line = response.fp.readline()
            if line.startswith(b"data: "):
                event = json.loads(line[6:])
                events.append(event)
                if "b" in event:
                    seen += base64.b64decode(event["b"])
                if until in seen or "exit" in event:
                    return seen, events
        self.fail(f"等不到 {until!r}：{seen!r}")

    def test_open_stream_type_resize_close(self):
        env = self.env
        status, reply = env.json("POST", "/api/chat/terminal/open", {"room": "alpha", "cols": 88, "rows": 22})
        self.assertEqual(status, 200, reply)
        term_id = reply["id"]
        response = self.stream(term_id)
        self.assertEqual(response.status, 200)
        self.assertIn("text/event-stream", response.getheader("Content-Type"))
        seen, _ = self.read_events(response, b"/dev/ttys")
        self.assertIn(b"22 88", seen)
        self.assertEqual(env.json("POST", "/api/chat/terminal/input", {"id": term_id, "data": "你好\n"})[0], 200)
        self.read_events(response, "你好".encode())
        self.assertEqual(env.json("POST", "/api/chat/terminal/resize", {"id": term_id, "cols": 100, "rows": 30})[0], 200)
        self.assertEqual(env.json("POST", "/api/chat/terminal/close", {"id": term_id})[0], 200)
        _, events = self.read_events(response, b"\0never")
        self.assertIn("exit", events[-1])

    def test_token_alone_is_not_enough(self):
        env = self.env
        status, reply = env.json("POST", "/api/chat/terminal/open", {"room": "delta"})
        self.assertEqual(status, 200, reply)
        term_id = reply["id"]
        self.addCleanup(env.json, "POST", "/api/chat/terminal/close", {"id": term_id})
        for method, path, body in (("POST", "/api/chat/terminal/open", {"room": "alpha"}),
                                   ("POST", "/api/chat/terminal/input", {"id": term_id, "data": "x"}),
                                   ("POST", "/api/chat/terminal/resize", {"id": term_id, "cols": 80, "rows": 24}),
                                   ("POST", "/api/chat/terminal/close", {"id": term_id}),
                                   ("GET", f"/api/chat/terminal/stream?id={term_id}", None)):
            self.assertEqual(env.json(method, path, body, cookie="0" * 64)[0], 403, path)

    def test_only_json_posts(self):
        status, _, _ = self.env.request("POST", "/api/chat/terminal/input", {"id": "0" * 16, "data": "x"}, content_type="text/plain")
        self.assertEqual(status, 415)

    def test_config_says_embed(self):
        full = self.env.json("GET", "/api/chat/config")[1]["full"]
        self.assertTrue(full["term_embed"])
        self.assertEqual(full["term_tools"][0], "claude")


class VendorTests(unittest.TestCase):
    def test_xterm_is_local_and_page_loads_it_from_there(self):
        static = TESTS_DIR.parent / "static"
        for name in ("xterm.js", "addon-fit.js", "xterm.css", "LICENSE.txt"):
            self.assertTrue((static / "vendor" / "xterm" / name).is_file(), name)
        page = (static / "hud" / "chatterm.js").read_text(encoding="utf-8")
        self.assertIn("/static/vendor/xterm/xterm.js", page)
        self.assertNotIn("cdn.", page)


if __name__ == "__main__":
    unittest.main()
