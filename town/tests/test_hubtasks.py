"""中台模型任务的对话口（town/hubtasks.py、chat.py）：每个任务一段只读的对话，边跑边看，跑完能在终端接着。
真 hub.db 结构、照真实格式写的 stream-json 日志、假 claude。

运行：python3 -m unittest discover town/tests
"""

import datetime
import json
import shutil
import sqlite3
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
import hubtasks  # noqa: E402
import sessionlog  # noqa: E402

SESSION = "7200d500-2d8f-4191-8a9f-caf1939b1add"
TZ = datetime.timezone(datetime.timedelta(hours=-8))
PROTO = "acl-demo"


def rec(kind, sub=None, **extra):
    out = {"type": kind, "session_id": SESSION, "uuid": "u"}
    if sub:
        out["subtype"] = sub
    out.update(extra)
    return json.dumps(out, ensure_ascii=False)


def assistant(ts, *blocks, parent=None):
    return rec("assistant", timestamp=ts, parent_tool_use_id=parent, message={"role": "assistant", "content": list(blocks)})


def tool(name, tool_id, **data):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": data}


def result(tool_id, ts="2026-11-06T16:34:36Z", error=False, text="结果里的内容 SECRETOUT"):
    return rec("user", timestamp=ts, parent_tool_use_id=None,
               message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "is_error": error, "content": text}]})


LOG = [
    rec("system", "init", cwd="/x", model="claude-opus-5-5", permissionMode="dontAsk"),
    rec("system", "thinking_tokens", estimated_tokens=50),
    assistant("2026-11-06T16:34:34Z", {"type": "thinking", "thinking": "想的内容 THINKSECRET", "signature": "s"}),
    assistant("2026-11-06T16:34:35Z", tool("Skill", "t1", skill="run-experiment")),
    result("t1"),
    assistant("2026-11-06T16:34:40Z", tool("Bash", "t2", command="cat /secret/CMDSECRET", description="看 runner 的固定动作")),
    result("t2"),
    assistant("2026-11-06T16:34:50Z", tool("Bash", "t3", command="rm -rf /", description="想删东西")),
    rec("system", "permission_denied", tool_name="Bash", tool_use_id="t3", decision_reason_type="mode"),
    result("t3", error=True),
    assistant("2026-11-06T16:35:00Z", {"type": "text", "text": "先同步，地址 10.1.2.3"}),
    assistant("2026-11-06T16:35:01Z", tool("Read", "t4", file_path="/x/a.md"), parent="t9"),  # 子任务里面的
    rec("system", "task_started", task_id="b", tool_use_id="t5", description="后台命令", task_type="local_bash"),
    assistant("2026-11-06T16:36:00Z", tool("Read", "t6", file_path="/x/b.md")),
    result("t6"),
    assistant("2026-11-06T16:38:00Z", {"type": "text", "text": "起来了 2 个 worker"}),
    rec("result", "success", is_error=False, result="起来了 2 个 worker", total_cost_usd=1.56, duration_ms=240000),
]


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-hubtask-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.path = self.base / "task-1.jsonl"

    def parse(self, lines):
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return hubtasks.read_log(self.path, lambda name, data: str(data.get("description") or data.get("file_path") or data.get("skill") or ""))

    def test_shape(self):
        log = self.parse(LOG)
        self.assertEqual(log["session"], SESSION)
        self.assertEqual(log["model"], "claude-opus-5-5")
        rows = log["messages"]
        self.assertEqual([m["role"] for m in rows], ["assistant", "note", "assistant", "assistant"])
        first = rows[0]
        self.assertEqual([t["name"] for t in first["tools"]], ["Skill", "Bash", "Bash"])
        self.assertEqual([t["error"] for t in first["tools"]], [False, False, True])
        self.assertEqual(first["text"], "")
        self.assertIn("权限挡下", rows[1]["text"])
        self.assertEqual(rows[2]["text"], "先同步，地址 10.1.2.3")
        self.assertEqual([t["name"] for t in rows[3]["tools"]], ["Read"])
        self.assertEqual(rows[3]["text"], "起来了 2 个 worker")
        self.assertEqual(rows[3]["cost_usd"], 1.56)
        self.assertEqual(rows[3]["duration_ms"], 240000)

    def test_no_thinking_no_tool_output_no_command(self):
        text = json.dumps(self.parse(LOG), ensure_ascii=False, default=str)
        for word in ("THINKSECRET", "SECRETOUT", "CMDSECRET", "rm -rf"):
            self.assertNotIn(word, text)

    def test_half_written_line_and_growth(self):
        self.path.write_text("\n".join(LOG[:4]) + '\n{"type": "assist', encoding="utf-8")
        detail = lambda name, data: ""  # noqa: E731
        self.assertEqual(len(hubtasks.read_log(self.path, detail)["messages"]), 1)
        self.path.write_text("\n".join(LOG) + "\n", encoding="utf-8")
        self.assertEqual(len(hubtasks.read_log(self.path, detail)["messages"]), 4)

    def test_error_result(self):
        log = self.parse([LOG[0], assistant("2026-11-06T16:34:35Z", tool("Bash", "t1", description="x")),
                          rec("result", "error_during_execution", is_error=True, result="撞到额度", total_cost_usd=0.1)])
        self.assertTrue(log["messages"][-1]["is_error"])
        self.assertEqual(log["messages"][-1]["error"], "撞到额度")

    def test_missing_log(self):
        self.assertIsNone(hubtasks.read_log(self.base / "没有.jsonl", lambda n, d: ""))


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-hubtask-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.wy = self.base / "wy"
        self.room_dir = self.wy / "proj"
        self.room_dir.mkdir(parents=True)
        self.home = self.base / "home"
        self.home.mkdir()
        self.project = fp.build_project(self.base / "project")
        fp.write(self.project / "research" / "briefs" / "b.md", f"# 简报\n\n- 状态：已批准\n- 项目的家：{self.room_dir}，现状以它的 docs 为准\n")
        fp.write_json(self.project / "experiments" / PROTO / "protocol.json", {"id": PROTO, "brief": "research/briefs/b.md"})
        rules = json.loads((self.project / "hub" / "rules.json").read_text(encoding="utf-8"))
        rules["rules"] = [{"name": f"{PROTO}：起作业", "kind": "claude", "model": "opus", "effort": "max", "skill": "run-experiment", "task": "按协议 {subject} 起作业，地址 10.9.9.9",
                           "when": {"source": "experiment", "types": ["protocol.approved"]}},
                          {"name": "每周扫 arXiv", "kind": "claude", "model": "opus", "skill": "lit-scan", "task": "扫一遍", "when": {"source": "schedule", "types": ["x"]}}]
        fp.write_json(self.project / "hub" / "rules.json", rules)
        conn = sqlite3.connect(self.project / "hub" / "state" / "hub.db")
        conn.execute("delete from tasks")
        conn.execute("delete from events")
        for ident, subject, rule, status in ((17, PROTO, f"{PROTO}：起作业", "done"), (18, "arxiv@2026-11-09", "每周扫 arXiv", "running"), (19, "checks@x", "每晚关卡和审计", "done")):
            conn.execute("insert into events (id, source, type, subject, summary, link, dedup_key, status, rule, created_at) values (?, 's', 't', ?, '', '', ?, 'routed', ?, '2026-11-06T08:30:00')",
                         (ident, subject, f"k{ident}", rule))
            conn.execute("insert into tasks (id, event_id, rule, status, created_at, started_at, ended_at, cost_usd, summary) values (?, ?, ?, ?, '2026-11-06T08:33:00', '2026-11-06T08:34:31', ?, ?, '摘要')",
                         (ident, ident, rule, status, None if status == "running" else "2026-11-06T08:38:31", 1.56 if status == "done" else None))
        conn.commit()
        conn.close()
        logs = self.project / "hub" / "state" / "logs"
        fp.write(logs / "task-17.jsonl", "\n".join(LOG) + "\n")
        fp.write(logs / "task-18.jsonl", "\n".join(LOG[:4]) + "\n")
        fp.write(logs / "task-19.log", "检查脚本的输出\n")
        self.rooms = [{"key": "acl", "name": "房间", "cwd": str(self.room_dir)}, {"key": "auto_agent", "name": "AA", "cwd": str(self.project)}]
        self.claude = self.base / "claude"
        self.claude.write_text('#!/bin/sh\necho "ARGS[$*]"\necho "CWD[$(pwd)]"\ntty\nexec cat\n')
        self.claude.chmod(0o755)
        self.options = dict(project_root=self.project, now_fn=lambda: datetime.datetime(2026, 11, 6, 9, 0, 0), allowed_roots=[(self.wy, True), (self.project, False)],
                            claude_bin=str(self.claude), pair_notify=lambda code: True, env_extra={"HOME": str(self.home)}, local_tz=TZ)
        self.manager = chat.ChatManager(self.base / "state" / "chats", lambda: self.rooms, {}, full_mode=True, **self.options)
        self.addCleanup(self.manager.shutdown, 1.0)

    def transcript(self):
        fp.write(self.home / ".claude" / "projects" / sessionlog.folder_name(self.project) / f"{SESSION}.jsonl", "{}\n")

    def test_task_listed_in_its_project_room(self):
        rows = self.manager.conversations("acl")
        self.assertEqual([r["id"] for r in rows], ["hub-17"])
        self.assertEqual(rows[0]["title"], f"#17 {PROTO}：起作业")
        self.assertEqual(rows[0]["hub_task"], {"id": 17, "status": "done"})
        self.assertEqual(rows[0]["cost_usd"], 1.56)

    def test_tasks_without_a_project_go_to_auto_agent_and_checks_are_not_listed(self):
        rows = self.manager.conversations("auto_agent")
        self.assertEqual([r["id"] for r in rows], ["hub-18"])
        self.assertEqual(rows[0]["hub_task"]["status"], "running")

    def test_conversation_view(self):
        view = self.manager.conversation("hub-17")
        self.assertEqual(view["room"], "acl")
        task = view["hub_task"]
        self.assertEqual((task["skill"], task["running"], task["session_id"]), ("run-experiment", False, SESSION))
        rows = view["messages"]
        self.assertEqual(rows[0]["via"], "hub")
        self.assertIn(f"按协议 {PROTO} 起作业", rows[0]["text"])
        self.assertNotIn("10.9.9.9", rows[0]["text"])  # 和存档一样清洗
        self.assertEqual([m["role"] for m in rows], ["user", "assistant", "note", "assistant", "assistant"])
        self.assertNotIn("10.1.2.3", rows[3]["text"])
        self.assertEqual(rows[1]["at"], "2026-11-06T08:34:50")  # 本机时间
        self.assertEqual(rows[1]["tools"][1]["detail"], "看 runner 的固定动作")
        self.assertEqual(rows[4]["cost_usd"], 1.56)
        self.assertNotIn("CMDSECRET", json.dumps(view, ensure_ascii=False))

    def test_running_task_grows_and_cannot_be_resumed(self):
        view = self.manager.conversation("hub-18")
        self.assertTrue(view["hub_task"]["running"])
        self.assertNotIn("terminal_resume", view)
        before = len(view["messages"])
        path = self.project / "hub" / "state" / "logs" / "task-18.jsonl"
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(assistant("2026-11-06T16:40:00Z", {"type": "text", "text": "刚写的一句"}) + "\n")
        rows = self.manager.conversation("hub-18")["messages"]
        self.assertEqual(len(rows), before)  # 工具在前、文字在后，是同一条
        self.assertEqual(rows[-1]["text"], "刚写的一句")
        self.transcript()
        with self.assertRaises(chat.ChatError) as caught:
            self.manager.term_open({"room": "acl", "conversation_id": "hub-18"})
        self.assertEqual(caught.exception.code, "busy")

    def test_finished_task_resumes_in_the_project_directory(self):
        self.assertNotIn("terminal_resume", self.manager.conversation("hub-17"))  # 会话记录不在：接不上
        self.transcript()
        view = self.manager.conversation("hub-17")
        self.assertEqual(view["terminal_resume"]["session_id"], SESSION)
        with mock.patch.object(chat, "session_open_elsewhere", return_value=False):
            reply = self.manager.term_open({"room": "acl", "conversation_id": "hub-17"})
        self.assertTrue(reply["resumed"])
        self.assertNotIn("conversation_id", reply)
        term = self.manager.term(reply["id"])
        seen = b""
        offset = 0
        for _ in range(100):
            data, offset, _, _ = term.read_after(offset, 0.1)
            seen += data
            if b"/dev/ttys" in seen:
                break
        self.assertIn(f"--resume {SESSION}".encode(), seen)
        self.assertIn(f"CWD[{self.project}]".encode(), seen)
        self.assertTrue(self.manager.conversation("hub-17")["terminal_open"])
        self.manager.terms.close_all()

    def test_window_cannot_send_into_a_hub_task(self):
        with self.assertRaises(chat.ChatError):
            self.manager.send({"room": "acl", "conversation_id": "hub-17", "message": "喂", "model": "haiku", "effort": "low", "profile": "readonly", "ultracode": False})

    def test_unknown_and_malformed_ids(self):
        for bad in ("hub-999", "hub-19"):  # 没有这个任务；检查脚本的任务没有 stream-json
            with self.assertRaises(chat.ChatError) as caught:
                self.manager.conversation(bad)
            self.assertEqual(caught.exception.status, 404)
        for bad in ("hub-1; rm", "hub-", "hub-../../x"):
            with self.assertRaises(chat.ChatError) as caught:
                self.manager.conversation(bad)
            self.assertEqual(caught.exception.status, 400)

    def test_full_switch_off_shows_nothing(self):
        manager = chat.ChatManager(self.base / "state2" / "chats", lambda: self.rooms, {}, full_mode=False, **self.options)
        self.addCleanup(manager.shutdown, 1.0)
        self.assertEqual(manager.conversations("acl"), [])
        with self.assertRaises(chat.ChatError):
            manager.conversation("hub-17")

    def test_real_log_shape_if_present(self):
        real = TESTS_DIR.parent.parent / "hub" / "state" / "logs" / "task-17.jsonl"
        if not real.is_file():
            self.skipTest("这台机器上没有这个任务的日志")
        log = hubtasks.read_log(real, lambda name, data: "")
        self.assertTrue(log["session"])
        self.assertTrue(any(m["role"] == "assistant" and m["text"] for m in log["messages"]))


if __name__ == "__main__":
    unittest.main()
