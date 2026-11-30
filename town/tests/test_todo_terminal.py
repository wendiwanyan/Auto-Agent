"""每个项目专门处理待办的 Claude 终端：说明文件 docs/todo-brief.json、开终端的接口、打进终端的字。真 PTY、假 claude。

运行：python3 -m unittest discover town/tests
"""

import json
import os
import stat
import sys
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent))

import chat  # noqa: E402
import chatterm  # noqa: E402
import todo  # noqa: E402
from test_chatterm import read_until, wait_exit  # noqa: E402
from test_fullmode_host import FullEnv  # noqa: E402

# 把命令行一个参数一行打出来，再回显输入（raw：括号粘贴的字节原样看得到）
FAKE = '#!/bin/sh\nfor a in "$@"; do echo "ARG[$a]"; done\ntty\nstty raw -echo\nexec cat\n'
NOW = """# 现状

## 等你拍板
- A13：主张定哪个？选项：① 三关 ② 赢窗口；建议：① 三关
- A15：谁核对引用
- A16：决定投稿到哪个会议，什么时候投稿
"""
Q13 = "主张定哪个？"
Q15 = "谁核对引用"
Q16 = "决定投稿到哪个会议，什么时候投稿"


def brief_row(key, question, **extra):
    row = {"key": key, "q": todo._hash(question), "why_you": "这是研究方向的取舍。", "impact": "定了才能开始写第 3 节。",
           "options": [{"label": "第二个", "effect": "要重跑"}, {"label": "推荐的", "effect": "不用重跑", "recommended": True}],
           "recommend_reason": "结果撑得住。"}
    row.update(extra)
    return row


class BriefParseTests(unittest.TestCase):
    def test_keeps_good_rows_and_skips_bad_ones(self):
        out = todo.parse_brief(json.dumps({"items": [{"key": "a:1", "q": "x", "options": [{"label": "甲"}, {"nope": 1}, "乙"]},
                                                     {"q": "没有 key"}, "不是字典"]}))
        self.assertEqual(list(out), ["a:1"])
        self.assertEqual(out["a:1"]["options"], [{"label": "甲"}])

    def test_broken_file_raises(self):
        for text in ("{not json", "[]", '{"items": 3}'):
            with self.assertRaises(ValueError):
                todo.parse_brief(text)


class TtyTextTests(unittest.TestCase):
    def test_keys_cannot_be_smuggled(self):
        item = {"key": "alpha:A1", "id": "A1\x1b[201~", "question": "问\r题\x1b[201~\n‮"}
        for message in (todo.decide_message(item, "选\x1b[201~\r项"), todo.discuss_message(item), todo.brief_message([item])):
            self.assertNotIn("\x1b", message)
            self.assertNotIn("\r", message)
            self.assertNotIn("‮", message)
        self.assertIn("我选：选[201~项", todo.decide_message(item, "选\x1b[201~\r项"))


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = FullEnv("todoterm")
        cls.env.claude.write_text(FAKE)
        cls.env.pair()
        (cls.env.acl / "docs" / "NOW.md").write_text(NOW, encoding="utf-8")
        cls.brief_path = cls.env.acl / "docs" / "todo-brief.json"

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def setUp(self):
        self.brief_path.unlink(missing_ok=True)
        self.addCleanup(self.stop_all)

    def stop_terms(self):
        for term in list(self.env.manager.terms.sessions.values()):
            term.close()
            wait_exit(term)

    def stop_all(self):
        self.stop_terms()
        self.env.manager.terms.sessions.clear()
        for path in self.env.config_dir.glob("projects/*/*.jsonl"):
            path.unlink()

    def write_brief(self, *rows):
        self.brief_path.write_text(json.dumps({"version": 1, "items": list(rows)}, ensure_ascii=False), encoding="utf-8")

    def view(self):
        status, data = self.env.json("GET", "/api/todo")
        self.assertEqual(status, 200)
        return data

    def item(self, key):
        return next(x for x in self.view()["items"] if x["key"] == key)

    def open(self, **body):
        return self.env.json("POST", "/api/todo/terminal", {"room": "alpha", **body})

    def term(self, reply):
        return self.env.manager.term(reply["id"])

    def mark_saved(self):
        """真 claude 说过第一句就有这份记录。"""
        session = json.loads((self.env.manager.state_root / chat.TODO_TERM_FILE).read_text())["alpha"]
        path = self.env.config_dir / "projects" / "x" / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        return session


class BriefViewTests(Base):
    def test_explanation_and_recommended_first(self):
        self.write_brief(brief_row("alpha:A15", Q15))
        item = self.item("alpha:A15")
        brief = item["brief"]
        self.assertEqual((brief["why_you"], brief["impact"]), ("这是研究方向的取舍。", "定了才能开始写第 3 节。"))
        self.assertEqual(brief["recommend_reason"], "结果撑得住。")
        self.assertEqual([o["label"] for o in brief["options"]], ["推荐的", "第二个"])
        self.assertEqual(brief["options"][0]["effect"], "不用重跑")
        self.assertTrue(brief["options"][0]["recommended"])
        self.assertFalse(brief["stale"])
        self.assertEqual(item["options"], ["推荐的", "第二个"])  # 自己没有选项的，回复框也能点这几个

    def test_own_options_stay_and_changed_question_is_stale(self):
        self.write_brief(brief_row("alpha:A13", "以前的问法"))
        item = self.item("alpha:A13")
        self.assertTrue(item["brief"]["stale"])
        self.assertEqual(item["options"], ["三关", "赢窗口"])

    def test_counts_and_status(self):
        self.write_brief(brief_row("alpha:A15", Q15), brief_row("alpha:A13", "以前的问法"))
        briefs = self.view()["briefs"]["alpha"]
        self.assertEqual((briefs["status"], briefs["items"], briefs["missing"]), ("ok", 3, 2))  # A13 过时、A16 没整理

    def test_broken_file_is_ignored_and_reported(self):
        self.brief_path.write_text("{oops", encoding="utf-8")
        data = self.view()
        self.assertEqual(data["briefs"]["alpha"]["status"], "bad")
        self.assertIsNone(next(x for x in data["items"] if x["key"] == "alpha:A15")["brief"])

    def test_symlink_out_of_the_room_is_not_read(self):
        outside = self.env.base / "outside.json"
        outside.write_text(json.dumps({"items": [brief_row("alpha:A15", Q15)]}), encoding="utf-8")
        self.brief_path.symlink_to(outside)
        data = self.view()
        self.assertEqual(data["briefs"]["alpha"]["status"], "refused")
        self.assertIsNone(next(x for x in data["items"] if x["key"] == "alpha:A15")["brief"])

    def test_human_gate_keeps_explanation(self):
        self.write_brief(brief_row("alpha:A16", Q16))
        item = self.item("alpha:A16")
        self.assertEqual((item["kind"], item["gate"]), ("terminal", "human"))
        self.assertEqual(item["brief"]["impact"], "定了才能开始写第 3 节。")
        self.assertIn("只能你本人定", item["why_you"])

    def test_gates_have_fixed_notes(self):
        for gate in ("hub", "protocol", "statement", "brief"):
            why_you, impact = todo.GATE_NOTES[gate]
            self.assertTrue(why_you and impact)

    def test_term_rooms_need_pairing(self):
        rooms = self.view()["term_rooms"]
        self.assertIn("alpha", rooms)
        self.assertNotIn("auto_agent", rooms)
        status, data = self.env.json("GET", "/api/todo", cookie=None)
        self.assertEqual((status, data["term_rooms"]), (200, []))


class OpenTests(Base):
    def test_new_conversation_starts_on_the_list_with_rules(self):
        status, reply = self.open(action="brief", cols=90, rows=30)
        self.assertEqual(status, 200, reply)
        self.assertEqual((reply["reused"], reply["submitted"], reply["typed"]), (False, True, False))
        seen = read_until(self.term(reply), b"/dev/ttys").decode()
        self.assertIn("ARG[【整理待办】", seen)
        self.assertIn("key=alpha:A15", seen)
        self.assertIn(f"q={todo._hash(Q15)}", seen)
        self.assertIn("key=alpha:A16", seen)  # 人工节点也要整理（只是不能在这里定）
        self.assertIn("ARG[--session-id]", seen)
        self.assertIn("ARG[--permission-mode]\r\nARG[auto]", seen)
        self.assertIn("ARG[--append-system-prompt]", seen)
        for rule in chat.TODO_TERM_DENY:
            self.assertIn(rule, seen)
        self.assertLess(seen.index("ARG[【整理待办】"), seen.index("ARG[--session-id]"))

    def test_session_file_is_private_and_stays_the_same(self):
        self.open(action="open")
        path = self.env.manager.state_root / chat.TODO_TERM_FILE
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        first = json.loads(path.read_text())["alpha"]
        self.stop_all()
        self.open(action="open")
        self.assertEqual(json.loads(path.read_text())["alpha"], first)

    def test_reopen_reuses_the_terminal(self):
        first = self.open(action="open")[1]
        second = self.open(action="open")[1]
        self.assertEqual((second["id"], second["reused"]), (first["id"], True))

    def test_resume_sends_nothing_when_just_opening(self):
        self.open(action="open")
        session = self.mark_saved()
        self.stop_terms()
        status, reply = self.open(action="open")
        self.assertEqual((status, reply["submitted"], reply["typed"]), (200, False, False))
        seen = read_until(self.term(reply), b"/dev/ttys").decode()
        self.assertIn(f"ARG[--resume]\r\nARG[{session}]", seen)
        self.assertNotIn("ARG[【整理待办】", seen)
        self.assertNotIn("--session-id", seen)

    def test_brief_on_a_running_terminal_types_without_enter(self):
        first = self.open(action="open")[1]
        term = self.term(first)
        offset = len(read_until(term, b"/dev/ttys"))
        self.mark_saved()
        status, reply = self.open(action="brief")
        self.assertEqual((status, reply["reused"], reply["typed"], reply["submitted"]), (200, True, True, False))
        seen = read_until(term, b"\x1b[201~", offset=offset)
        self.assertIn("\x1b[200~【整理待办】".encode(), seen)
        self.assertNotIn(b"\r", seen.split(b"\x1b[201~")[-1])

    def test_all_briefed_opens_quietly(self):
        self.write_brief(brief_row("alpha:A13", Q13), brief_row("alpha:A15", Q15), brief_row("alpha:A16", Q16))
        status, reply = self.open(action="brief")
        self.assertEqual((status, reply["submitted"], reply["typed"]), (200, False, False))

    def test_needs_pairing_and_token(self):
        status, reply = self.env.json("POST", "/api/todo/terminal", {"room": "alpha", "action": "open"}, cookie=None)
        self.assertEqual((status, reply["code"]), (403, "need_pairing"))
        self.assertEqual(self.env.request("POST", "/api/todo/terminal", {"room": "alpha", "action": "open"}, token=None)[0], 403)
        self.assertEqual(self.env.request("GET", "/api/todo/terminal")[0], 405)

    def test_only_full_rooms_and_known_actions(self):
        self.assertEqual(self.open(action="sh")[0], 400)
        self.assertEqual(self.env.json("POST", "/api/todo/terminal", {"room": "auto_agent", "action": "open"})[0], 400)
        self.assertEqual(self.env.json("POST", "/api/todo/terminal", {"room": "nope", "action": "open"})[0], 400)
        self.assertEqual(self.env.json("POST", "/api/todo/terminal", [1])[0], 400)

    def test_page_cannot_choose_what_runs(self):
        status, reply = self.open(action="open", argv=["/bin/sh"], cwd="/", first="恶意", typed="恶意", prompt="恶意")
        self.assertEqual(status, 200)
        self.assertNotIn("恶意", read_until(self.term(reply), b"/dev/ttys").decode())

    def test_off_switch_refuses(self):
        off = self.env.manager.state_root / "full-mode.off"
        off.write_text("")
        self.addCleanup(off.unlink)
        self.assertEqual(self.open(action="open")[0], 400)


class DecideTests(Base):
    def wait_for(self, term, needle):
        return read_until(term, needle, timeout=30.0)

    def test_pick_is_typed_not_sent(self):
        self.write_brief(brief_row("alpha:A15", Q15))
        status, reply = self.open(action="decide", key="alpha:A15", choice="推荐的")
        self.assertEqual((status, reply["typed"], reply["submitted"]), (200, True, False))
        seen = self.wait_for(self.term(reply), b"\x1b[201~")
        self.assertIn(f"\x1b[200~【待办 A15】我选：推荐的（问题：{Q15}）".encode(), seen)
        self.assertTrue(seen.endswith(b"\x1b[201~"))  # 后面没有回车
        self.assertNotIn("ARG[【待办".encode(), seen.split(b"\x1b[200~")[0])  # 不在命令行上：不会一开就发

    def test_own_options_can_be_picked(self):
        status, reply = self.open(action="decide", key="alpha:A13", choice="赢窗口")
        self.assertEqual(status, 200, reply)
        self.wait_for(self.term(reply), "我选：赢窗口".encode())

    def test_choice_must_be_on_the_list(self):
        self.write_brief(brief_row("alpha:A15", Q15))
        for choice in ("不在清单里", None, 3):
            self.assertEqual(self.open(action="decide", key="alpha:A15", choice=choice)[0], 409, choice)
        self.assertEqual(self.env.manager.terms.sessions, {})

    def test_gone_item(self):
        self.assertEqual(self.open(action="decide", key="alpha:NOPE", choice="x")[0], 409)
        self.assertEqual(self.open(action="discuss", key="delta:A15")[0], 409)  # 别的房间的不认

    def test_human_gate_cannot_be_decided_only_discussed(self):
        self.write_brief(brief_row("alpha:A16", Q16))
        status, reply = self.open(action="decide", key="alpha:A16", choice="推荐的")
        self.assertEqual(status, 400)
        self.assertIn("本人", reply["error"])
        status, reply = self.open(action="discuss", key="alpha:A16")
        self.assertEqual(status, 200, reply)
        self.wait_for(self.term(reply), "先别记".encode())

    def test_hub_cards_are_not_in_a_project_terminal(self):
        for item in self.view()["items"]:
            if item["kind"] == "terminal" and item.get("gate") != "human":
                self.assertEqual(self.open(action="discuss", key=item["key"])[0], 409)


class TypeTextTests(unittest.TestCase):
    def test_waits_until_the_screen_settles(self):
        term = chatterm.TermSession("k", ["/bin/sh", "-c", "stty raw -echo; echo a; sleep 0.8; echo b; exec cat"], "/tmp",
                                    {"PATH": os.environ["PATH"], "LANG": "en_US.UTF-8"}, 80, 24)
        self.addCleanup(term.close)
        start = time.monotonic()
        self.assertTrue(term.type_text("字", True))
        self.assertGreater(time.monotonic() - start, 1.5)
        seen = read_until(term, b"\x1b[201~")
        self.assertLess(seen.index(b"b"), seen.index(b"\x1b[200~"))


if __name__ == "__main__":
    unittest.main()
