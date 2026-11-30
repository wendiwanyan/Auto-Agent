"""town/server.py 的测试：在临时目录里造一个假的项目根目录（同样表结构的 hub.db 等），在随机端口上启动服务器来测。

运行：python3 -m unittest discover town/tests
"""

import contextlib
import datetime
import hashlib
import http.client
import json
import os
import random
import re
import select
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
TOWN_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOWN_DIR))

import fake_project as fp  # noqa: E402
import server as town  # noqa: E402

NOW = fp.NOW

# ---------- 用审计钩子证明服务器从不打开 secrets 文件、只用只读模式连数据库 ----------

WATCHING = threading.Event()
SECRET_OPENS = []
DB_CONNECTS = []


def _audit(event, args):
    if event not in ("open", "sqlite3.connect") or not WATCHING.is_set() or not args:
        return
    target = args[0]
    if target is None or isinstance(target, int):
        return
    try:
        name = os.fsdecode(os.fspath(target))
    except TypeError:
        return
    if event == "sqlite3.connect":
        DB_CONNECTS.append(name)
    if "secrets.local" in name or ("secret" in name.lower() and "town-test-" in name):
        SECRET_OPENS.append((event, name))


sys.addaudithook(_audit)


@contextlib.contextmanager
def unwatched():
    """测试自己造文件时暂停记录。"""
    was = WATCHING.is_set()
    WATCHING.clear()
    try:
        yield
    finally:
        if was:
            WATCHING.set()


# ---------- 契约：字段名和规格书第 2 节完全一致 ----------

TOP_KEYS = {"generated_at", "stale", "demo", "hub", "rules", "schedules", "watches", "events", "tasks", "decisions",
            "costs", "inbox", "research", "experiments", "lean", "skills", "remote", "portfolio", "control",
            "autopilot"}  # portfolio 的细节见 test_portfolio.py；autopilot（驾驶引擎的看板）见 test_autopilot.py
HUB_KEYS = {"alive", "pid", "tick_seconds", "log_tail"}
RULE_KEYS = {"name", "kind", "skill", "trigger", "approval", "notify", "model", "effort", "ultracode", "timeout_min",
             "budget_usd", "access", "requires", "building", "schedule", "watch", "stats"}
RULE_SCHEDULE_KEYS = {"name", "at", "weekday", "last_slot", "next_run", "seconds_to_next"}
STATS_KEYS = {"total", "done", "failed", "skipped", "running", "pending_approval", "queued", "rejected", "unknown",
              "cost_usd", "last_task_id"}
SCHEDULE_KEYS = {"name", "at", "weekday", "event_type", "rule", "last_slot", "next_run", "seconds_to_next"}
WATCH_KEYS = {"file", "list_key", "source", "type", "rule", "entries"}
EVENT_KEYS = {"id", "source", "type", "subject", "summary", "status", "rule", "created_at"}
TASK_KEYS = {"id", "event_id", "rule", "status", "created_at", "started_at", "ended_at", "cost_usd", "summary",
             "elapsed_s", "timeout_min", "resolved_at", "resolved_note"}
OPEN_CARD_KEYS = {"id", "task_id", "title", "created_at", "options"}
RECENT_CARD_KEYS = {"id", "task_id", "title", "answer", "answered_at"}
COSTS_KEYS = {"day", "week", "month", "alerts", "running_tasks"}
ALERT_KEYS = {"per_task_usd", "daily_usd", "weekly_usd"}
INBOX_KEYS = {"file", "title", "time"}
BRIEF_KEYS = {"file", "title", "status", "created"}
EXPERIMENT_KEYS = {"id", "title", "approved", "approved_at", "expected_final_runs", "ledger", "audit"}
REMOTE_KEYS = {"enabled", "host", "ok", "checked_at", "error", "gpu", "processes", "jobs", "ledger_final_lines"}
GPU_KEYS = {"name", "used_mib", "total_mib", "util"}
PROCESS_KEYS = {"pid", "used_mib", "owner", "label"}
JOB_KEYS = {"name", "mtime"}
TASK_STATES = {"queued", "pending_approval", "running", "done", "failed", "skipped", "rejected", "unknown"}
EVENT_STATES = {"new", "routed", "unmatched"}
BUILDINGS = {"inspection", "observatory", "forge", "lab", "workshop", "factory"}
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


def check_contract(tc: unittest.TestCase, state: dict) -> None:
    """检查快照的每一层字段名、类型和取值范围。"""
    def time_ok(value, nullable=True):
        if value is None:
            tc.assertTrue(nullable, "这个时间不能是 null")
        else:
            tc.assertRegex(value, TIME_RE)

    def number_or_none(value):
        tc.assertTrue(value is None or (isinstance(value, (int, float)) and not isinstance(value, bool)), value)

    tc.assertEqual(set(state), TOP_KEYS)
    time_ok(state["generated_at"], nullable=False)
    tc.assertIsInstance(state["stale"], bool)
    tc.assertIsInstance(state["demo"], bool)
    hub = state["hub"]
    tc.assertEqual(set(hub), HUB_KEYS)
    tc.assertIn(hub["alive"], (True, False, None))
    tc.assertTrue(hub["pid"] is None or isinstance(hub["pid"], int))
    tc.assertIsInstance(hub["tick_seconds"], int)
    for entry in hub["log_tail"]:
        tc.assertEqual(set(entry), {"time", "text"})
        time_ok(entry["time"])
        tc.assertIsInstance(entry["text"], str)
    names = [rule["name"] for rule in state["rules"]]
    tc.assertEqual(len(names), len(set(names)), "规则名字不能重复（建筑编号 rule:<名字> 要唯一）")
    for rule in state["rules"]:
        tc.assertEqual(set(rule), RULE_KEYS)
        tc.assertEqual(set(rule["trigger"]), {"source", "types"})
        tc.assertIsInstance(rule["trigger"]["types"], list)
        tc.assertIn(rule["building"], BUILDINGS)
        tc.assertIsInstance(rule["ultracode"], bool)
        number_or_none(rule["timeout_min"])
        number_or_none(rule["budget_usd"])
        tc.assertEqual(set(rule["stats"]), STATS_KEYS)
        tc.assertIsInstance(rule["stats"]["cost_usd"], float)
        if rule["schedule"] is not None:
            tc.assertEqual(set(rule["schedule"]), RULE_SCHEDULE_KEYS)
            time_ok(rule["schedule"]["last_slot"])
            time_ok(rule["schedule"]["next_run"])
        if rule["watch"] is not None:
            tc.assertEqual(set(rule["watch"]), WATCH_KEYS)
    for schedule in state["schedules"]:
        tc.assertEqual(set(schedule), SCHEDULE_KEYS)
        time_ok(schedule["last_slot"])
        time_ok(schedule["next_run"])
        tc.assertTrue(schedule["seconds_to_next"] is None or schedule["seconds_to_next"] >= 0)
    for watch in state["watches"]:
        tc.assertEqual(set(watch), WATCH_KEYS)
        tc.assertIsInstance(watch["entries"], list)
    for event in state["events"]:
        tc.assertEqual(set(event), EVENT_KEYS)
        tc.assertIn(event["status"], EVENT_STATES)
        time_ok(event["created_at"])
    for task in state["tasks"]:
        tc.assertEqual(set(task), TASK_KEYS)
        tc.assertIn(task["status"], TASK_STATES)
        for key in ("created_at", "started_at", "ended_at", "resolved_at"):
            time_ok(task[key])
        tc.assertTrue(task["resolved_note"] is None or isinstance(task["resolved_note"], str))
        number_or_none(task["cost_usd"])
        tc.assertTrue(task["elapsed_s"] is None or (isinstance(task["elapsed_s"], int) and task["elapsed_s"] >= 0))
    tc.assertEqual(set(state["decisions"]), {"open", "recent"})
    for card in state["decisions"]["open"]:
        tc.assertEqual(set(card), OPEN_CARD_KEYS)
        tc.assertIsInstance(card["options"], list)
        time_ok(card["created_at"])
    for card in state["decisions"]["recent"]:
        tc.assertEqual(set(card), RECENT_CARD_KEYS)
        time_ok(card["answered_at"])
    costs = state["costs"]
    tc.assertEqual(set(costs), COSTS_KEYS)
    for window in ("day", "week", "month"):
        tc.assertEqual(set(costs[window]), {"usd", "tasks"})
        tc.assertIsInstance(costs[window]["usd"], float)
        tc.assertIsInstance(costs[window]["tasks"], int)
    tc.assertEqual(set(costs["alerts"]), ALERT_KEYS)
    tc.assertIsInstance(costs["running_tasks"], int)
    tc.assertLessEqual(len(state["inbox"]), 20)
    for note in state["inbox"]:
        tc.assertEqual(set(note), INBOX_KEYS)
        time_ok(note["time"])
    tc.assertEqual(set(state["research"]), {"briefs"})
    for brief in state["research"]["briefs"]:
        tc.assertEqual(set(brief), BRIEF_KEYS)
    for experiment in state["experiments"]:
        tc.assertEqual(set(experiment), EXPERIMENT_KEYS)
        tc.assertEqual(set(experiment["ledger"]), {"final", "explore", "tune"})
        for counts in experiment["ledger"].values():
            tc.assertEqual(set(counts), {"success", "failed", "interrupted"})
        tc.assertEqual(set(experiment["audit"]), {"exists", "passed"})
        tc.assertIn(experiment["audit"]["passed"], (True, False, None))
    tc.assertEqual(set(state["lean"]), {"approved_statements"})
    tc.assertEqual(set(state["skills"]), {"skills", "agents", "changelog_entries"})
    remote = state["remote"]
    tc.assertEqual(set(remote), REMOTE_KEYS)
    time_ok(remote["checked_at"])
    if remote["gpu"] is not None:
        tc.assertEqual(set(remote["gpu"]), GPU_KEYS)
    for process in remote["processes"]:
        tc.assertEqual(set(process), PROCESS_KEYS)
        tc.assertIn(process["owner"], ("neighbor", "town", "other"))
    for job in remote["jobs"]:
        tc.assertEqual(set(job), JOB_KEYS)
        time_ok(job["mtime"])
    json.dumps(state, allow_nan=False)  # 必须是合法 JSON（没有 NaN）


# ---------- HTTP 小工具 ----------

def request(port, path, host="default", method="GET", headers=None):
    """发一个请求，返回 (状态码, 小写的响应头, 响应体)。host=None 表示不带 Host 头。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if host is not None:
            conn.putheader("Host", f"127.0.0.1:{port}" if host == "default" else host)
        for key, value in (headers or {}).items():
            conn.putheader(key, value)
        conn.endheaders()
        response = conn.getresponse()
        body = response.read()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, body
    finally:
        conn.close()


def raw_request(port, data: bytes):
    """直接往套接字里写原始请求（用来发 http.client 不让发的路径）。"""
    with socket.create_connection(("127.0.0.1", port), timeout=15) as sock:
        sock.sendall(data)
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    return status, head.decode("latin-1").lower(), body


def raw_get(port, path: str):
    return raw_request(port, f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
                       .encode("utf-8"))


def get_state(port, query=""):
    status, headers, body = request(port, "/api/state" + query)
    assert status == 200, (status, body[:300])
    return json.loads(body)


def test_config(**remote):
    config = json.loads(json.dumps(town.DEFAULT_CONFIG))
    config["remote"].update(remote)
    return config


def start_server(root, static_dir, **options):
    options.setdefault("now_fn", lambda: NOW)
    options.setdefault("remote_enabled", False)
    server = town.create_server(root=root, port=0, config=test_config(), static_dir=static_dir, **options)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    server.test_thread = thread
    return server


def stop_server(server):
    server.shutdown()
    server.server_close()
    server.test_thread.join(timeout=5)


def new_dir(prefix="case"):
    return Path(tempfile.mkdtemp(prefix=f"town-test-{prefix}-")).resolve()


# ---------- 整个文件共用的假项目和服务器 ----------

FIX = {}
WARNINGS = []


def setUpModule():
    town.TownHandler.log_rejected = False  # 测试里故意发很多会被拒绝的请求，不刷屏
    town.warn = WARNINGS.append  # 坏文件的提示收起来，不打印
    base = new_dir("main")
    root = fp.build_project(base / "project")
    static = fp.build_static(base, root)
    launchctl = fp.fake_launchctl(base / "bin", "pid")
    server = start_server(root, static, launchctl_cmd=[str(launchctl)])
    FIX.update(base=base, root=root, static=static, server=server, port=server.server_address[1],
               launchctl=launchctl)
    WATCHING.set()


def tearDownModule():
    WATCHING.clear()
    stop_server(FIX["server"])
    shutil.rmtree(FIX["base"], ignore_errors=True)
    if SECRET_OPENS:
        raise AssertionError(f"服务器打开过 secrets 文件：{SECRET_OPENS}")


def by_name(items, name):
    return next(item for item in items if item["name"] == name)


class StateContentTests(unittest.TestCase):
    """真实格式的假数据：每一部分的取值都和预期一致。"""

    @classmethod
    def setUpClass(cls):
        cls.state = get_state(FIX["port"])

    def test_health(self):
        status, headers, body = request(FIX["port"], "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        self.assertTrue(headers["content-type"].startswith("application/json"))

    def test_contract(self):
        check_contract(self, self.state)
        self.assertFalse(self.state["stale"])
        self.assertFalse(self.state["demo"])
        self.assertEqual(self.state["generated_at"], "2026-11-02T23:00:00")

    def test_hub(self):
        hub = self.state["hub"]
        self.assertIs(hub["alive"], True)
        self.assertEqual(hub["pid"], 4242)
        self.assertEqual(hub["tick_seconds"], 45)  # 从假的 hub/hub.py 里读出来
        tail = hub["log_tail"]
        self.assertEqual(len(tail), 40)
        self.assertEqual(tail[-1], {"time": "2026-11-02T22:59:59", "text": "最后一行"})
        self.assertIn({"time": None, "text": "Traceback (most recent call last):"}, tail)
        self.assertEqual(tail[0], {"time": "2026-11-02T22:08:00", "text": "第 8 行日志"})  # 48 行非空，取最后 40 行
        joined = json.dumps(tail, ensure_ascii=False)
        self.assertNotIn(fp.LOG_LEAK_MARKER, joined)
        self.assertIn("飞书推送失败：（已隐藏的链接）", joined)
        self.assertIn("feishu_secret=（已隐藏）", joined)

    def test_rules(self):
        rules = self.state["rules"]
        self.assertEqual([r["name"] for r in rules], ["每晚关卡和审计", "每天扫 arXiv", "陈述批准后开始证明",
                                                      "协议批准后跑实验", "每周复盘 skill", "每日杂务", "备用检查"])
        self.assertEqual({r["name"]: r["building"] for r in rules}, {
            "每晚关卡和审计": "inspection", "每天扫 arXiv": "observatory", "陈述批准后开始证明": "forge",
            "协议批准后跑实验": "lab", "每周复盘 skill": "workshop", "每日杂务": "factory", "备用检查": "inspection"})
        checks = by_name(rules, "每晚关卡和审计")
        self.assertEqual({k: checks[k] for k in ("kind", "skill", "approval", "notify", "model", "effort", "ultracode",
                                                  "timeout_min", "budget_usd", "access", "requires")},
                         {"kind": "checks", "skill": None, "approval": "auto", "notify": "on_failure", "model": None,
                          "effort": None, "ultracode": False, "timeout_min": 60, "budget_usd": None, "access": None,
                          "requires": None})
        self.assertEqual(checks["trigger"], {"source": "schedule", "types": ["nightly.checks"]})
        arxiv = by_name(rules, "每天扫 arXiv")
        self.assertEqual((arxiv["kind"], arxiv["model"], arxiv["effort"], arxiv["ultracode"], arxiv["timeout_min"],
                          arxiv["budget_usd"], arxiv["requires"], arxiv["access"]),
                         ("claude", "opus", "max", True, 40, None, "research/briefs/*.md", "report"))
        chores = by_name(rules, "每日杂务")  # 没写的字段用 hub 的默认值
        self.assertEqual((chores["approval"], chores["notify"], chores["timeout_min"], chores["budget_usd"],
                          chores["ultracode"], chores["skill"]), ("ask", "always", 30, 1, False, None))
        backup = by_name(rules, "备用检查")
        self.assertEqual((backup["timeout_min"], backup["budget_usd"], backup["schedule"]), (60, None, None))

    def test_rule_stats(self):
        stats = {r["name"]: r["stats"] for r in self.state["rules"]}
        self.assertEqual(stats["每天扫 arXiv"], {"total": 3, "done": 2, "failed": 0, "skipped": 1, "running": 0,
                                               "pending_approval": 0, "queued": 0, "rejected": 0, "unknown": 0,
                                               "cost_usd": 9.25, "last_task_id": 10})
        self.assertEqual(stats["陈述批准后开始证明"], {"total": 2, "done": 0, "failed": 0, "skipped": 0, "running": 0,
                                                "pending_approval": 1, "queued": 0, "rejected": 1, "unknown": 0,
                                                "cost_usd": 0.0, "last_task_id": 6})
        self.assertEqual(stats["每晚关卡和审计"]["queued"], 1)
        self.assertEqual(stats["每晚关卡和审计"]["done"], 2)
        self.assertEqual(stats["协议批准后跑实验"]["running"], 1)
        self.assertEqual(stats["协议批准后跑实验"]["failed"], 1)
        self.assertEqual(stats["协议批准后跑实验"]["unknown"], 1)  # 结果不确定单独数，总数照算
        self.assertEqual(stats["协议批准后跑实验"]["total"], 3)
        self.assertEqual(stats["协议批准后跑实验"]["last_task_id"], 16)
        self.assertEqual(stats["协议批准后跑实验"]["cost_usd"], 2.5)
        self.assertEqual(stats["每周复盘 skill"]["cost_usd"], 4.0)
        self.assertEqual(stats["备用检查"], town.empty_stats())

    def test_schedules(self):
        schedules = {s["name"]: s for s in self.state["schedules"]}
        expected = {
            "每天扫 arXiv": ("2026-11-02T07:30:00", "2026-11-03T07:30:00", 30600, "每天扫 arXiv", "daily.arxiv"),
            "每晚关卡和审计": ("2026-11-02T02:00:00", "2026-11-03T02:00:00", 10800, "每晚关卡和审计", "nightly.checks"),
            "每周复盘 skill": ("2026-11-02T09:00:00", "2026-11-09T09:00:00", 554400, "每周复盘 skill", "weekly.retro"),
            "周五写周报": ("2026-10-30T18:00:00", "2026-11-06T18:00:00", 327600, "每日杂务", "chores"),
            "深夜整理": (None, "2026-11-02T23:30:00", 1800, None, "nightly.tidy"),  # 中台还没记过：今晚这一轮
            "补跑检查": ("2026-11-01T22:00:00", "2026-11-02T22:00:00", 0, "每晚关卡和审计", "nightly.checks"),  # 到点没处理
            "坏时间": (None, None, None, None, "broken"),
        }
        self.assertEqual(list(schedules), list(expected))
        for name, (last, nxt, seconds, rule, event_type) in expected.items():
            s = schedules[name]
            self.assertEqual((s["last_slot"], s["next_run"], s["seconds_to_next"], s["rule"], s["event_type"]),
                             (last, nxt, seconds, rule, event_type), name)
        self.assertEqual(schedules["每周复盘 skill"]["weekday"], 1)
        self.assertIsNone(schedules["每天扫 arXiv"]["weekday"])
        rules = {r["name"]: r for r in self.state["rules"]}
        self.assertEqual(rules["每晚关卡和审计"]["schedule"]["name"], "补跑检查")  # 两条定时任务里最近的一条
        self.assertEqual(rules["每周复盘 skill"]["schedule"], {
            "name": "每周复盘 skill", "at": "09:00", "weekday": 1, "last_slot": "2026-11-02T09:00:00",
            "next_run": "2026-11-09T09:00:00", "seconds_to_next": 554400})
        self.assertEqual(rules["每日杂务"]["schedule"]["name"], "周五写周报")

    def test_watches(self):
        watches = self.state["watches"]
        self.assertEqual([(w["type"], w["rule"], w["entries"]) for w in watches], [
            ("statement.approved", "陈述批准后开始证明", ["demo-gd-contracts", "second-statement"]),
            ("protocol.approved", "协议批准后跑实验", ["demo-gd-rate", "demo-exp-repro"]),
            ("y", None, []),
            ("secret.watch", None, []),  # 指向 secrets 文件的 watch 一律不读
        ])
        self.assertEqual(watches[1]["file"], "experiments/approved_protocols.json")
        self.assertEqual(watches[1]["list_key"], "protocols")
        self.assertEqual(watches[1]["source"], "experiment")
        rules = {r["name"]: r for r in self.state["rules"]}
        self.assertEqual(rules["协议批准后跑实验"]["watch"], watches[1])
        self.assertIsNone(rules["每晚关卡和审计"]["watch"])

    def test_events(self):
        events = self.state["events"]
        self.assertEqual([e["id"] for e in events], list(range(1, 17)))
        self.assertEqual(events[13], {"id": 14, "source": "manual", "type": "chores", "subject": "x",
                                      "summary": "刚到的事件", "status": "new", "rule": None,
                                      "created_at": "2026-11-02T22:59:50"})
        self.assertEqual(events[14]["status"], "unmatched")
        self.assertEqual(events[2]["rule"], "每晚关卡和审计")

    def test_tasks(self):
        tasks = {t["id"]: t for t in self.state["tasks"]}
        self.assertEqual(sorted(tasks), [*range(1, 14), 16])
        self.assertEqual({t["status"] for t in tasks.values()}, TASK_STATES)
        # 结果不确定：不知道什么时候停的，没有结束时间、没有用时（不能按"到现在"一直往上涨）、没有花费；摘要原样带上补跑命令
        self.assertEqual({k: tasks[16][k] for k in ("status", "started_at", "ended_at", "elapsed_s", "cost_usd",
                                                     "resolved_at", "timeout_min")},
                         {"status": "unknown", "started_at": "2026-11-01T08:00:05", "ended_at": None, "elapsed_s": None,
                          "cost_usd": None, "resolved_at": None, "timeout_min": 600})
        self.assertTrue(tasks[16]["summary"].startswith("中台重启时这个任务还在跑，结果不确定，没有自动重跑。\n"))
        self.assertIn("python3 hub/hub.py emit experiment protocol.approved subject-16", tasks[16]["summary"])
        self.assertEqual(tasks[5], {"id": 5, "event_id": 5, "rule": "协议批准后跑实验", "status": "running",
                                    "created_at": "2026-11-02T22:50:00", "started_at": "2026-11-02T22:53:00",
                                    "ended_at": None, "cost_usd": None, "summary": None, "elapsed_s": 420,
                                    "timeout_min": 600, "resolved_at": None, "resolved_note": None})
        # 失败后补记过"已收尾"：状态仍是 failed，多了收尾时间和说明
        self.assertEqual((tasks[4]["status"], tasks[4]["resolved_at"], tasks[4]["resolved_note"]),
                         ("failed", "2026-11-01T09:00:00", "补跑后已收尾"))
        self.assertEqual(tasks[4]["summary"], "实验中途失败")
        self.assertEqual(tasks[3]["elapsed_s"], 180)
        self.assertEqual(tasks[4]["elapsed_s"], 7195)
        self.assertEqual(tasks[4]["cost_usd"], 2.5)
        for ident in (1, 2, 6, 7):
            self.assertIsNone(tasks[ident]["elapsed_s"])
        self.assertIsNone(tasks[12]["timeout_min"])  # 规则已经删掉
        self.assertEqual(tasks[13]["timeout_min"], 30)
        self.assertNotIn(fp.LOG_LEAK_MARKER, tasks[13]["summary"])
        self.assertIn("（已隐藏的链接）", tasks[13]["summary"])

    def test_decisions(self):
        decisions = self.state["decisions"]
        self.assertEqual(decisions["open"], [
            {"id": 3, "task_id": 6, "title": "要执行「陈述批准后开始证明」吗？", "created_at": "2026-11-02T22:40:00",
             "options": ["同意", "拒绝"]},
            {"id": 4, "task_id": None, "title": "格式坏掉的卡片", "created_at": "2026-11-02T22:41:00", "options": []}])
        self.assertEqual([(c["id"], c["answer"], c["answered_at"]) for c in decisions["recent"]],
                         [(2, "同意", "2026-11-02T22:52:00"), (1, "拒绝", "2026-11-02T10:05:00")])

    def test_costs(self):
        self.assertEqual(self.state["costs"], {
            "day": {"usd": 1.25, "tasks": 1}, "week": {"usd": 3.75, "tasks": 2}, "month": {"usd": 7.75, "tasks": 3},
            "alerts": {"per_task_usd": 20, "daily_usd": 50, "weekly_usd": 200}, "running_tasks": 1})

    def test_inbox(self):
        inbox = self.state["inbox"]
        self.assertEqual(len(inbox), 20)
        self.assertEqual(inbox[0], {"file": "note.md", "title": "随手记", "time": None})
        self.assertEqual(inbox[1], {"file": "20261102-235959-link.md", "title": None, "time": "2026-11-02T23:59:59"})
        self.assertEqual(inbox[2], {"file": "20261101-220000-000016.md", "title": "通知 22",
                                    "time": "2026-11-01T22:00:00"})
        self.assertEqual(inbox[-1]["title"], "通知 5")
        files = [note["file"] for note in inbox]
        self.assertFalse(any("secret" in name or name.endswith((".txt", "dir.md")) for name in files))

    def test_briefs(self):
        self.assertEqual(self.state["research"]["briefs"], [
            {"file": "2026-11-01-alpha.md", "title": "阿尔法项目", "status": "已批准", "created": "2026-11-01"},
            {"file": "2026-11-02-beta.md", "title": "贝塔项目", "status": "草稿", "created": "2026-11-02"},
            {"file": "gamma.md", "title": "只有标题", "status": None, "created": None}])

    def test_experiments(self):
        experiments = {e["id"]: e for e in self.state["experiments"]}
        self.assertEqual(list(experiments), ["broken-exp", "demo-exp-repro", "demo-gd-rate",
                                             "unapproved-exp"])
        demo = experiments["demo-gd-rate"]
        self.assertEqual((demo["title"], demo["approved"], demo["approved_at"], demo["expected_final_runs"]),
                         ("示例实验", True, "2026-11-02", 45))
        self.assertEqual(demo["ledger"]["final"], {"success": 45, "failed": 0, "interrupted": 0})
        self.assertEqual(demo["audit"], {"exists": True, "passed": True})
        repro = experiments["demo-exp-repro"]
        self.assertEqual(repro["expected_final_runs"], 55)
        self.assertEqual(repro["ledger"], {"final": {"success": 0, "failed": 0, "interrupted": 1},
                                           "explore": {"success": 9, "failed": 1, "interrupted": 0},
                                           "tune": {"success": 2, "failed": 0, "interrupted": 0}})
        self.assertEqual(repro["audit"], {"exists": False, "passed": None})
        unapproved = experiments["unapproved-exp"]
        self.assertEqual((unapproved["approved"], unapproved["approved_at"], unapproved["expected_final_runs"],
                          unapproved["audit"]), (False, None, 0, {"exists": True, "passed": False}))
        broken = experiments["broken-exp"]
        self.assertEqual((broken["title"], broken["expected_final_runs"], broken["audit"]),
                         (None, None, {"exists": True, "passed": None}))

    def test_lean_and_skills(self):
        self.assertEqual(self.state["lean"], {"approved_statements": ["demo-gd-contracts", "second-statement"]})
        self.assertEqual(self.state["skills"], {"skills": ["lean-prove", "lit-scan", "research-intake"],
                                                "agents": ["mock-reviewer", "statement-reviewer"],
                                                "changelog_entries": 4})

    def test_remote_disabled(self):
        self.assertEqual(self.state["remote"], town.disabled_remote("gpu1"))


class HttpTests(unittest.TestCase):
    """路由、静态文件、路径穿越、Host 头、CORS、只监听本机、secrets。"""

    def setUp(self):
        self.port = FIX["port"]

    def test_root_serves_index(self):
        status, headers, body = request(self.port, "/")
        self.assertEqual(status, 200)
        self.assertIn(fp.INDEX_MARKER.encode(), body)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")  # 页面里写着对话亭的令牌：不许缓存
        self.assertEqual(headers["x-frame-options"], "DENY")  # 也不许被别的页面嵌进 iframe
        # 带令牌、能答完整模式确认的页面：再加 base-uri、form-action、object-src、script-src、connect-src 和 COOP（评审 L2）
        csp = headers["content-security-policy"]
        for part in ("frame-ancestors 'none'", "base-uri 'none'", "form-action 'none'", "object-src 'none'",
                     "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net"):
            self.assertIn(part, csp)
        # 联网只许本服务器和天气、城市搜索用的两个 Open-Meteo 地址（只多这两个，别处一律不许；评审复核 M1/REG-CSP：
        # 只写 'self' 时天气和城市搜索全被拦）
        directives = {d.split()[0]: d.split()[1:] for d in (p.strip() for p in csp.split(";")) if d}
        self.assertEqual(directives["connect-src"],
                         ["'self'", "https://api.open-meteo.com", "https://geocoding-api.open-meteo.com"])
        self.assertEqual(headers["cross-origin-opener-policy"], "same-origin")
        status, headers, _ = request(self.port, "/static/app.js")
        self.assertEqual(headers["content-security-policy"], "frame-ancestors 'none'")  # 别的响应照旧
        self.assertNotIn("cross-origin-opener-policy", headers)

    def test_static_files(self):
        expected = {"/static/app.js": "text/javascript; charset=utf-8", "/static/style.css": "text/css; charset=utf-8",
                    "/static/sub/deep.css": "text/css; charset=utf-8",
                    "/static/data.json": "application/json; charset=utf-8", "/static/pic.svg": "image/svg+xml",
                    "/static/index.html": "text/html; charset=utf-8", "/static/app.js?v=3": "text/javascript; charset=utf-8"}
        for path, content_type in expected.items():
            status, headers, body = request(self.port, path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers["content-type"], content_type, path)
            self.assertEqual(headers["cache-control"], "no-cache", path)
            self.assertEqual(int(headers["content-length"]), len(body))
            self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(request(self.port, "/static/app.js")[2], (FIX["static"] / "app.js").read_bytes())

    def test_index_csp_allows_every_https_origin_the_page_scripts_use(self):
        """评审复核 M1/REG-CSP：页面脚本里写到的每个 https 外部地址（现在只有 sky.js 的天气和城市搜索）都在首页 CSP 的
        connect-src 里，connect-src 也没有多出别的外部地址。以后谁给页面加了新的外部请求，这里会先失败。"""
        directives = {d.split()[0]: d.split()[1:] for d in (p.strip() for p in town.INDEX_CSP.split(";")) if d}
        allowed = {s for s in directives["connect-src"] if s.startswith("https://")}
        static = TOWN_DIR / "static"
        used = set()
        for path in list(static.glob("*.js")) + list(static.glob("hud/*.js")) + list(static.glob("world/*.js")):
            used |= set(re.findall(r"https://[A-Za-z0-9.-]+", path.read_text(encoding="utf-8")))
        self.assertEqual(used, {"https://api.open-meteo.com", "https://geocoding-api.open-meteo.com"})
        self.assertEqual(allowed, used)
        self.assertEqual(set(town.WEATHER_ORIGINS), used)

    def test_api_headers(self):
        status, headers, body = request(self.port, "/api/state")
        self.assertEqual(headers["content-type"], "application/json; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertIn("每晚关卡和审计".encode(), body)  # 中文原样输出，不转义

    def test_path_traversal_blocked(self):
        attacks = [
            "/static/../outside.txt", "/static/%2e%2e/outside.txt", "/static/%2E%2E/outside.txt",
            "/static/..%2foutside.txt", "/static/..%2Foutside.txt", "/static/%2e%2e%2foutside.txt",
            "/static/sub/../../outside.txt", "/static/./../outside.txt", "/static/.%2e/outside.txt",
            "/static//outside.txt", "/static/%2fetc%2fpasswd", "/static//etc/passwd", "/static/..\\outside.txt",
            "/static/..%5coutside.txt", "/static/%00", "/static/app.js%00.html", "/static/escape.txt",
            "/static/leak.json", "/static/secret.js", "/static/.hidden.js", "/static/%2ehidden.js", "/static/",
            "/static/sub", "/static/sub/", "/static/../project/hub/secrets.local.json",
            "/static/%2e%2e/project/hub/secrets.local.json", "/static/%252e%252e/outside.txt", "/../outside.txt",
            "/hub/secrets.local.json", "/project/hub/secrets.local.json", "/outside.txt", "/index.html", "/static",
            "/api/../static/../outside.txt", "//static/../outside.txt", "/static/" + "a/" * 400 + "x.js",
            f"http://127.0.0.1:{self.port}/static/../outside.txt", "/api/state/", "/api",
        ]
        for path in attacks:
            status, _, body = raw_get(self.port, path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(fp.OUTSIDE_MARKER.encode(), body, path)
            self.assertNotIn(fp.SECRET_MARKER.encode(), body, path)
        status, _, body = raw_request(self.port, b"GET /static/\x00 HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port)
        self.assertIn(status, (400, 404))
        status, _, body = raw_get(self.port, "/static/sub/deep.css")
        self.assertEqual(status, 200)

    def test_host_header_checked(self):
        port = self.port
        good = [f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"]
        bad = ["evil.com", f"evil.com:{port}", "127.0.0.1", "localhost", f"127.0.0.1:{port + 1}",
               f"localhost.evil.com:{port}", f"127.0.0.1.nip.io:{port}", f"[::1]:{port}", f"0.0.0.0:{port}",
               f"127.0.0.2:{port}", "", f"127.0.0.1:{port}x", f"user@127.0.0.1:{port}"]
        paths = ["/", "/api/state", "/api/health", "/static/app.js", "/nope"]
        for host in good:
            self.assertEqual(request(port, "/api/health", host=host)[0], 200, host)
        for host in bad:
            for path in paths:
                status, _, body = request(port, path, host=host)
                self.assertEqual(status, 403, (host, path))
                self.assertNotIn(fp.INDEX_MARKER.encode(), body)
                self.assertNotIn(b"generated_at", body)
        self.assertEqual(request(port, "/api/state", host=None)[0], 403)
        status, _, _ = raw_request(port, b"GET /api/health HTTP/1.0\r\n\r\n")
        self.assertEqual(status, 403)
        status, _, _ = raw_request(port, (f"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                                          f"Host: evil.com\r\n\r\n").encode())
        self.assertEqual(status, 403)

    def test_no_cors_headers(self):
        origin = {"Origin": "http://evil.example"}
        for method, path in (("GET", "/api/state"), ("GET", "/api/health"), ("GET", "/"), ("GET", "/static/app.js"),
                             ("GET", "/nope"), ("OPTIONS", "/api/state"), ("POST", "/api/state")):
            headers = dict(origin, **({"Access-Control-Request-Method": "GET"} if method == "OPTIONS" else {}))
            _, response_headers, _ = request(self.port, path, method=method, headers=headers)
            self.assertFalse([h for h in response_headers if h.startswith("access-control-")], (method, path))
        _, response_headers, _ = request(self.port, "/api/state", host="evil.com", headers=origin)
        self.assertFalse([h for h in response_headers if h.startswith("access-control-")])

    def test_only_get_and_head(self):
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            status, headers, _ = request(self.port, "/api/state", method=method)
            self.assertEqual(status, 405, method)
            self.assertEqual(headers["allow"], "GET, HEAD")
            self.assertEqual(request(self.port, "/api/state", method=method, host="evil.com")[0], 403)
        status, headers, body = request(self.port, "/api/health", method="HEAD")
        self.assertEqual((status, body), (200, b""))
        self.assertGreater(int(headers["content-length"]), 0)
        status, headers, body = request(self.port, "/static/app.js", method="HEAD")
        self.assertEqual((status, body), (200, b""))

    def test_listens_on_loopback_only(self):
        self.assertEqual(FIX["server"].server_address[0], "127.0.0.1")
        try:  # 找一个本机的非回环地址（UDP connect 不发包）
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                address = probe.getsockname()[0]
        except OSError:
            address = None
        if not address or address.startswith("127.") or address == "0.0.0.0":
            self.skipTest("这台机器没有非回环地址")
        with self.assertRaises(OSError):
            socket.create_connection((address, self.port), timeout=2).close()

    def test_secrets_never_read_or_returned(self):
        SECRET_OPENS.clear()
        with unwatched():
            secret_text = (FIX["root"] / "hub" / "secrets.local.json").read_text(encoding="utf-8")
        self.assertIn(fp.SECRET_MARKER, secret_text)  # 文件确实在，测试才有意义
        bodies = []
        for path in ("/api/state", "/api/state?demo=1", "/api/health", "/", "/static/leak.json",
                     "/static/secret.js", "/static/../project/hub/secrets.local.json",
                     "/static/%2e%2e/project/hub/secrets.local.json", "/hub/secrets.local.json",
                     "/project/hub/secrets.local.json"):
            bodies.append(raw_get(self.port, path)[2])
        bodies.append(json.dumps(FIX["server"].town.snapshot(), ensure_ascii=False).encode())
        bodies.append(json.dumps(FIX["server"].town.snapshot(demo=True), ensure_ascii=False).encode())
        for body in bodies:
            self.assertNotIn(fp.SECRET_MARKER.encode(), body)
        self.assertEqual(SECRET_OPENS, [], "服务器打开过 secrets 文件")


class ScheduleTests(unittest.TestCase):
    @staticmethod
    def hub_last_slot(schedule, now):
        """原样抄自 hub/hub.py 的 last_slot，用来对照。"""
        hour, minute = map(int, schedule["at"].split(":"))
        slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if "weekday" in schedule:
            slot -= datetime.timedelta(days=(slot.isoweekday() - schedule["weekday"]) % 7)
            if slot > now:
                slot -= datetime.timedelta(days=7)
        elif slot > now:
            slot -= datetime.timedelta(days=1)
        return slot

    def test_last_slot_matches_hub(self):
        rng = random.Random(20261102)
        for _ in range(5000):
            now = datetime.datetime(2026, 1, 1) + datetime.timedelta(seconds=rng.randrange(366 * 86400),
                                                                     microseconds=rng.randrange(10 ** 6))
            at = f"{rng.randrange(24):02d}:{rng.randrange(60):02d}"
            schedule = {"at": at} if rng.random() < 0.5 else {"at": at, "weekday": rng.randint(1, 7)}
            slot = self.hub_last_slot(schedule, now)
            self.assertEqual(town.last_slot(schedule, now), slot, (schedule, now))
            period = datetime.timedelta(days=7 if "weekday" in schedule else 1)
            timing = town.schedule_timing(schedule, slot.isoformat(), now)  # 中台已经记下这一轮
            next_run = datetime.datetime.fromisoformat(timing["next_run"])
            self.assertEqual(next_run, slot + period)
            self.assertTrue(next_run - period <= now < next_run)
            naive = (next_run - now).total_seconds()
            self.assertLessEqual(abs(timing["seconds_to_next"] - naive), 3601)  # 只有夏令时切换会差一小时
            if "weekday" in schedule:
                self.assertEqual(next_run.isoweekday(), schedule["weekday"])
            due = town.schedule_timing(schedule, (slot - period).isoformat(), now)  # 中台还没处理这一轮
            self.assertEqual((due["next_run"], due["seconds_to_next"]), (slot.isoformat(), 0))

    def test_weekly_edges(self):
        monday_0859 = datetime.datetime(2026, 11, 2, 8, 59, 0)
        weekly = {"at": "09:00", "weekday": 1}
        timing = town.schedule_timing(weekly, "2026-10-26T09:00:00", monday_0859)
        self.assertEqual((timing["next_run"], timing["seconds_to_next"]), ("2026-11-02T09:00:00", 60))
        at_slot = datetime.datetime(2026, 11, 2, 9, 0, 0)
        timing = town.schedule_timing(weekly, "2026-10-26T09:00:00", at_slot)  # 刚好到点，中台下一次心跳就发
        self.assertEqual((timing["next_run"], timing["seconds_to_next"]), ("2026-11-02T09:00:00", 0))
        timing = town.schedule_timing(weekly, "2026-11-02T09:00:00", at_slot)  # 已经发过了
        self.assertEqual(timing["next_run"], "2026-11-09T09:00:00")
        sunday = {"at": "23:59", "weekday": 7}
        timing = town.schedule_timing(sunday, None, monday_0859)
        self.assertEqual(timing["next_run"], "2026-11-08T23:59:00")
        self.assertIsNone(timing["last_slot"])
        daily_null_weekday = {"at": "07:30", "weekday": None}  # weekday 写成 null 当作每天
        timing = town.schedule_timing(daily_null_weekday, "2026-11-02T07:30:00", monday_0859)
        self.assertEqual(timing["next_run"], "2026-11-03T07:30:00")

    def test_bad_schedules(self):
        for schedule in ({"at": "25:99"}, {"at": "nope"}, {}, {"at": None}, {"at": "07:30:00"},
                         {"at": "07:30", "weekday": "x"}):
            timing = town.schedule_timing(schedule, "garbage", NOW)
            self.assertEqual(timing, {"last_slot": None, "next_run": None, "seconds_to_next": None}, schedule)


class DatabaseTests(unittest.TestCase):
    """hub.db：只读打开、被锁时返回上一次快照并标 stale、空库、缺库、坏库。"""

    def setUp(self):
        self.base = new_dir("db")
        with unwatched():
            self.root = fp.build_project(self.base / "project")
        self.db = self.root / "hub" / "state" / "hub.db"
        self.launchctl = fp.fake_launchctl(self.base / "bin", "pid")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def make_town(self, **options):
        options.setdefault("db_timeout", 0.2)
        return town.Town(self.root, test_config(), now_fn=lambda: NOW, remote_enabled=False,
                         launchctl_cmd=[str(self.launchctl)], **options)

    def test_old_schema_without_resolved_columns(self):
        """补丁之前的 hub.db 没有 resolved_at、resolved_note 两列：照样能读，两个字段都是 null。"""
        self.db.unlink()
        old_schema = fp.HUB_SCHEMA.replace(",\n  resolved_at text, resolved_note text", "")
        self.assertNotIn("resolved_at", old_schema)
        conn = sqlite3.connect(self.db)
        conn.executescript(old_schema)
        conn.execute("insert into tasks (id, event_id, rule, status, created_at, summary) "
                     "values (1, 1, '协议批准后跑实验', 'failed', '2026-11-02T22:00:00', '失败了')")
        conn.commit()
        conn.close()
        state = self.make_town().snapshot()
        check_contract(self, state)
        task = next(t for t in state["tasks"] if t["id"] == 1)
        self.assertEqual((task["status"], task["resolved_at"], task["resolved_note"]), ("failed", None, None))

    def test_locked_db_returns_previous_snapshot(self):
        hub_town = self.make_town()
        first = hub_town.snapshot()
        self.assertFalse(first["stale"])
        locker = sqlite3.connect(self.db, isolation_level=None, timeout=1)
        try:
            locker.execute("insert into tasks (event_id, rule, status, created_at) "
                           "values (99, '每晚关卡和审计', 'queued', '2026-11-02T22:59:30')")
            locker.execute("begin exclusive")  # 锁住整个库，读也读不了
            started = time.perf_counter()
            second = hub_town.snapshot()
            elapsed = time.perf_counter() - started
        finally:
            locker.execute("rollback")
            locker.close()
        check_contract(self, second)
        self.assertTrue(second["stale"])
        self.assertEqual(second["tasks"], first["tasks"])  # 上一次的快照，没有新加的任务
        self.assertEqual(second["decisions"], first["decisions"])
        self.assertEqual(second["costs"], first["costs"])
        self.assertEqual(second["rules"], first["rules"])
        self.assertLess(elapsed, 2.0)  # 超时 0.2 秒，重试一次
        third = hub_town.snapshot()
        self.assertFalse(third["stale"])
        self.assertEqual(len(third["tasks"]), len(first["tasks"]) + 1)

    def test_locked_db_without_previous_snapshot(self):
        hub_town = self.make_town()
        locker = sqlite3.connect(self.db, isolation_level=None, timeout=1)
        try:
            locker.execute("begin exclusive")
            state = hub_town.snapshot()
        finally:
            locker.execute("rollback")
            locker.close()
        check_contract(self, state)
        self.assertTrue(state["stale"])
        self.assertEqual((state["tasks"], state["events"]), ([], []))
        self.assertEqual(len(state["rules"]), 7)  # 文件里的数据照常返回

    def test_locked_db_over_http(self):
        with unwatched():
            static = fp.build_static(self.base, self.root)
        server = start_server(self.root, static, launchctl_cmd=[str(self.launchctl)], db_timeout=0.2)
        try:
            port = server.server_address[1]
            self.assertFalse(get_state(port)["stale"])
            locker = sqlite3.connect(self.db, isolation_level=None, timeout=1)
            try:
                locker.execute("begin exclusive")
                state = get_state(port)
            finally:
                locker.execute("rollback")
                locker.close()
            self.assertTrue(state["stale"])
            self.assertEqual(len(state["tasks"]), len(fp.TASKS))
        finally:
            stop_server(server)

    def test_opened_read_only(self):
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        mtime = self.db.stat().st_mtime_ns
        DB_CONNECTS.clear()
        hub_town = self.make_town()
        for _ in range(3):
            hub_town.snapshot()
        connects = [name for name in DB_CONNECTS if "hub.db" in name]
        self.assertTrue(connects)
        for name in connects:
            self.assertTrue(name.startswith("file:") and name.endswith("?mode=ro"), name)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), before)
        self.assertEqual(self.db.stat().st_mtime_ns, mtime)
        leftovers = [p.name for p in self.db.parent.iterdir() if p.name.startswith("hub.db-")]
        self.assertEqual(leftovers, [])

    def assert_empty_db_state(self, state, stale):
        check_contract(self, state)
        self.assertEqual(state["stale"], stale)
        self.assertEqual((state["events"], state["tasks"]), ([], []))
        self.assertEqual(state["decisions"], {"open": [], "recent": []})
        self.assertEqual(state["costs"]["day"], {"usd": 0.0, "tasks": 0})
        self.assertEqual(state["costs"]["running_tasks"], 0)
        self.assertTrue(all(rule["stats"] == town.empty_stats() for rule in state["rules"]))
        self.assertTrue(all(s["last_slot"] is None for s in state["schedules"]))

    def test_empty_db_with_schema(self):
        self.db.unlink()
        fp.create_hub_db(self.db, tasks=[], events=[], decisions=[], kv={})
        self.assert_empty_db_state(self.make_town().snapshot(), stale=False)

    def test_zero_byte_db(self):
        self.db.write_bytes(b"")
        self.assert_empty_db_state(self.make_town().snapshot(), stale=False)

    def test_missing_db(self):
        self.db.unlink()
        self.assert_empty_db_state(self.make_town().snapshot(), stale=False)

    def test_corrupt_db(self):
        self.db.write_bytes(b"this is not a database at all" * 200)
        self.assert_empty_db_state(self.make_town().snapshot(), stale=True)

    def test_old_schema_columns_missing(self):
        self.db.unlink()
        conn = sqlite3.connect(self.db)
        conn.executescript("create table tasks (id integer primary key, rule text, status text);"
                           "insert into tasks (rule, status) values ('每晚关卡和审计', 'running');")
        conn.close()
        state = self.make_town().snapshot()
        check_contract(self, state)
        self.assertFalse(state["stale"])
        self.assertEqual(state["tasks"][0]["status"], "running")
        self.assertEqual(state["costs"]["running_tasks"], 1)


class MissingFilesTests(unittest.TestCase):
    def setUp(self):
        self.base = new_dir("missing")
        self.launchctl = fp.fake_launchctl(self.base / "bin", "pid")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def test_empty_root(self):
        root = self.base / "empty"
        root.mkdir()
        static = self.base / "nostatic"
        server = start_server(root, static, launchctl_cmd=[str(self.launchctl)])
        try:
            port = server.server_address[1]
            state = get_state(port)
            status, _, body = request(port, "/")
            self.assertEqual(status, 404)
            self.assertIn("index.html".encode(), body)
        finally:
            stop_server(server)
        check_contract(self, state)
        self.assertFalse(state["stale"])
        for key in ("rules", "schedules", "watches", "events", "tasks", "inbox", "experiments"):
            self.assertEqual(state[key], [], key)
        self.assertEqual(state["costs"], town.empty_costs() | {"running_tasks": 0})
        self.assertEqual(state["research"], {"briefs": []})
        self.assertEqual(state["lean"], {"approved_statements": []})
        self.assertEqual(state["skills"], town.empty_skills())
        self.assertEqual(state["hub"]["log_tail"], [])
        self.assertEqual(state["hub"]["tick_seconds"], 30)

    def test_malformed_files(self):
        root = self.base / "project"
        with unwatched():
            fp.build_project(root)
        fp.write(root / "hub" / "rules.json", "{not json")
        fp.write(root / "lean" / "approved.json", '{"statements": "oops"}')
        fp.write(root / "experiments" / "approved_protocols.json", "[1, 2, 3]")
        fp.write(root / "experiments" / "demo-gd-rate" / "protocol.json", '["not", "an", "object"]')
        (root / "inbox" / "20261102-130000-bin.md").write_bytes(b"\xff\xfe\x00\x80garbage\n")
        (root / "research" / "briefs" / "2026-11-03-bin.md").write_bytes(b"\xff\xfe\x00")
        (root / "docs" / "skills-changelog.md").write_bytes(b"\xff| 2026\n| 2026-01-01 |\n")
        fp.write(root / "hub" / "hub.py", "TICK_SECONDS = 0\n")
        WARNINGS.clear()
        state = town.Town(root, test_config(), now_fn=lambda: NOW, remote_enabled=False,
                          launchctl_cmd=[str(self.launchctl)]).snapshot()
        check_contract(self, state)
        self.assertTrue(any("rules.json" in warning for warning in WARNINGS), WARNINGS)  # 坏文件在终端里有提示
        self.assertEqual((state["rules"], state["schedules"], state["watches"]), ([], [], []))
        self.assertEqual(state["costs"]["alerts"], {"per_task_usd": None, "daily_usd": None, "weekly_usd": None})
        self.assertEqual(state["lean"]["approved_statements"], [])
        self.assertFalse(any(e["approved"] for e in state["experiments"]))
        self.assertIsNone(by_id(state["experiments"], "demo-gd-rate")["expected_final_runs"])
        self.assertEqual(state["skills"]["changelog_entries"], 1)
        self.assertEqual(state["hub"]["tick_seconds"], 30)
        self.assertEqual(len(state["tasks"]), len(fp.TASKS))  # 数据库照常读
        self.assertTrue(all(t["timeout_min"] is None for t in state["tasks"]))


def by_id(items, ident):
    return next(item for item in items if item["id"] == ident)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.base = new_dir("ledger")
        self.path = self.base / "runs.jsonl"
        self.counter = town.LedgerCounter(self.base)

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def write(self, text, mode="w"):
        with open(self.path, mode, encoding="utf-8") as handle:
            handle.write(text)
        stamp = time.time_ns() + random.randrange(1, 10 ** 6)
        os.utime(self.path, ns=(stamp, stamp))  # 保证修改时间变了

    @staticmethod
    def rec(kind, status):
        return json.dumps({"kind": kind, "status": status, "metrics": {"x": 1}, "pad": "y" * 40})

    def counts(self):
        return self.counter.counts(self.path)

    def test_incremental_counting(self):
        self.counter.FULL_RECOUNT_BYTES = 0  # 走"只读新追加的部分"这条路
        rec = self.rec
        self.write(rec("final", "success") + "\n" + rec("final", "success") + "\n" + rec("explore", "failed") + "\n")
        self.assertEqual(self.counts(), {("final", "success"): 2, ("explore", "failed"): 1})
        self.write(rec("tune", "success") + "\n" + rec("final", "interrupted") + "\n", "a")
        self.assertEqual(self.counts(), {("final", "success"): 2, ("explore", "failed"): 1, ("tune", "success"): 1,
                                         ("final", "interrupted"): 1})
        self.write(rec("final", "success"), "a")  # 最后一行还没换行，但已经是完整的 JSON
        self.assertEqual(self.counts()[("final", "success")], 3)
        self.write("\n", "a")  # 补上换行，不能重复计数
        self.assertEqual(self.counts()[("final", "success")], 3)
        self.write('{"kind": "fin', "a")  # 写到一半
        self.assertEqual(self.counts()[("final", "success")], 3)
        self.write('al", "status": "success"}\n', "a")
        self.assertEqual(self.counts()[("final", "success")], 4)
        self.assertEqual(sum(self.counts().values()), 7)

    def test_small_files_recounted_exactly(self):
        rec = self.rec
        self.write("\n".join(rec("final", "failed") for _ in range(5)) + "\n")
        self.assertEqual(self.counts(), {("final", "failed"): 5})
        lines = self.path.read_text(encoding="utf-8").splitlines()
        lines[2] = lines[2].replace('"failed"', '"passed"')  # 中间一行被原地改了，长度不变
        self.write("\n".join(lines) + "\n")
        self.assertEqual(self.counts(), {("final", "failed"): 4, ("final", "passed"): 1})

    def test_incremental_detects_rewrites(self):
        self.counter.FULL_RECOUNT_BYTES = 0
        rec = self.rec
        self.write("\n".join(rec("final", "success") for _ in range(10)) + "\n")
        self.assertEqual(self.counts(), {("final", "success"): 10})
        self.write(rec("explore", "success") + "\n")  # 变短了：从头数
        self.assertEqual(self.counts(), {("explore", "success"): 1})
        self.write("\n".join(rec("final", "failed") for _ in range(3)) + "\n")  # 变长了但前文不一样
        self.assertEqual(self.counts(), {("final", "failed"): 3})
        text = self.path.read_text(encoding="utf-8")
        self.write(text.replace('"failed"', '"passed"', 1) + rec("tune", "success") + "\n")  # 开头被改了
        self.assertEqual(self.counts(), {("final", "passed"): 1, ("final", "failed"): 2, ("tune", "success"): 1})
        replacement = self.base / "new.jsonl"
        replacement.write_text(rec("tune", "failed") + "\n", encoding="utf-8")
        os.replace(replacement, self.path)  # 换了一个文件（inode 变了）
        self.assertEqual(self.counts(), {("tune", "failed"): 1})
        self.path.unlink()
        self.assertEqual(self.counts(), {})


class HubAliveTests(unittest.TestCase):
    def setUp(self):
        self.base = new_dir("alive")
        self.root = self.base / "project"
        fp.write(self.root / "hub" / "state" / "hub.log", "2026-11-02 22:00:00 中台启动\n")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def hub_state(self, launchctl_cmd):
        return town.Town(self.root, test_config(), now_fn=lambda: NOW, remote_enabled=False,
                         launchctl_cmd=launchctl_cmd).snapshot()["hub"]

    def set_log_age(self, seconds):
        stamp = time.time() - seconds
        os.utime(self.root / "hub" / "state" / "hub.log", (stamp, stamp))

    def test_launchctl_states(self):
        self.set_log_age(5)  # 日志刚写过，也不能推翻 launchctl 的结论
        for mode, alive, pid in (("pid", True, 4242), ("nopid", False, None), ("missing", False, None)):
            launchctl = fp.fake_launchctl(self.base / mode, mode)
            hub = self.hub_state([str(launchctl)])
            self.assertEqual((hub["alive"], hub["pid"]), (alive, pid), mode)

    def test_launchctl_unavailable(self):
        broken = fp.fake_launchctl(self.base / "broken", "broken")
        self.set_log_age(3600)
        self.assertIsNone(self.hub_state([str(broken)])["alive"])
        self.assertIsNone(self.hub_state([str(self.base / "no-such-launchctl")])["alive"])
        self.set_log_age(10)  # launchctl 用不了时，日志 2 个心跳内刚写过就算活着
        self.assertIs(self.hub_state([str(broken)])["alive"], True)

    def test_launchctl_cached_10s(self):
        launchctl = fp.fake_launchctl(self.base / "cache", "pid")
        probe = town.LaunchctlProbe([str(launchctl)])
        self.assertEqual(probe.ttl, 10)
        for _ in range(5):
            self.assertEqual(probe.get(), ("ok", 4242))
        calls = self.base / "cache" / "launchctl.calls"
        self.assertEqual(len(calls.read_text().splitlines()), 1)
        probe.ttl = 0.2
        time.sleep(0.3)
        fp.write(self.base / "cache" / "launchctl.mode", "nopid")
        self.assertEqual(probe.get(), ("ok", None))
        self.assertEqual(len(calls.read_text().splitlines()), 2)


class RemoteTests(unittest.TestCase):
    HINT = "your-project"
    NEIGHBOR = "neighbor"

    def setUp(self):
        self.base = new_dir("remote")
        self.bin = self.base / "bin"
        self.ssh = fp.fake_ssh(self.bin, "ok")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def poller(self, **cfg):
        config = test_config(**cfg)["remote"]
        return town.RemotePoller(config, ssh_cmd=[str(self.ssh)], now_fn=lambda: NOW)

    def expected_jobs(self):
        return [{"name": "smoke-1", "mtime": town.iso(datetime.datetime.fromtimestamp(1762149000))},
                {"name": "pf-src2-1", "mtime": town.iso(datetime.datetime.fromtimestamp(1762148000))},
                {"name": "weird name", "mtime": None}]

    def test_parse_output(self):
        data, complete = town.parse_remote_output(fp.SSH_OUTPUT, self.HINT, self.NEIGHBOR)
        self.assertTrue(complete)
        self.assertEqual(data["gpu"], {"name": "NVIDIA GPU (Test)", "used_mib": 34956, "total_mib": 49140,
                                       "util": 96})
        self.assertEqual(data["processes"], [
            {"pid": 563664, "used_mib": 8036, "owner": "neighbor", "label": "shared_eval_server.py"},
            {"pid": 563700, "used_mib": 12000, "owner": "neighbor", "label": "neighbor.training.train"},
            {"pid": 600001, "used_mib": 3500, "owner": "town", "label": "run_eval.py"},
            {"pid": 600002, "used_mib": None, "owner": "other", "label": None},
            {"pid": 600003, "used_mib": 1720, "owner": "town", "label": "final.py"}])  # 靠工作目录认出来
        self.assertEqual(data["ledger_final_lines"], 12)
        self.assertEqual(data["jobs"], self.expected_jobs())
        data, complete = town.parse_remote_output("##GPU\nNVIDIA-SMI has failed\n##END\n", self.HINT)
        self.assertTrue(complete)
        self.assertEqual((data["gpu"], data["processes"], data["jobs"], data["ledger_final_lines"]),
                         (None, [], [], None))
        self.assertFalse(town.parse_remote_output("ssh: whatever", self.HINT)[1])

    def test_classify_and_label(self):
        self.assertEqual(town.classify_process("python /x/Neighbor/serve.py", self.HINT, None, self.NEIGHBOR), "neighbor")
        self.assertEqual(town.classify_process(f"python /w/{self.HINT}/neighbor_eval.py", self.HINT, None, self.NEIGHBOR), "neighbor")
        self.assertEqual(town.classify_process(f"python /w/{self.HINT}/eval.py", self.HINT, None, self.NEIGHBOR), "town")
        self.assertEqual(town.classify_process("python other.py", self.HINT), "other")
        self.assertEqual(town.classify_process(None, self.HINT), "other")
        self.assertEqual(town.classify_process("python final.py", self.HINT, f"/w/{self.HINT}/code"), "town")
        self.assertEqual(town.classify_process("python train.py", self.HINT, "/home/x/neighbor", self.NEIGHBOR), "neighbor")
        self.assertEqual(town.classify_process("python final.py", self.HINT, ""), "other")
        self.assertEqual(town.process_label("/usr/bin/python3 -u /a/b/train.py --x 1"), "train.py")
        self.assertEqual(town.process_label("bash /a/run.sh"), "run.sh")
        self.assertEqual(town.process_label("python -m pkg.scripts.eval --cfg"), "pkg.scripts.eval")
        self.assertEqual(town.process_label("/opt/bin/tritonserver --model-repo /m"), "tritonserver")
        self.assertIsNone(town.process_label(""))

    def test_command_is_read_only(self):
        poller = self.poller()
        command = poller.command()
        self.assertEqual(command[1:7], ["-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "gpu1"])
        script = command[7]
        self.assertIn("nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu "
                      "--format=csv,noheader,nounits", script)
        self.assertIn("nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits", script)
        self.assertIn("ps -o pid=,args= -p", script)
        self.assertIn("readlink /proc/$p/cwd", script)
        self.assertIn("grep -c '\"kind\": \"final\"' /data/your-user/your-project/"
                      "experiments/demo-gd-rate/runs.jsonl", script)
        self.assertIn("ls -t", script)
        without_redirects = script.replace("2>/dev/null", "").replace("2>&1", "")
        self.assertNotIn(">", without_redirects)  # 不往任何文件里写
        for word in ("rm ", "mv ", "cp ", "kill", "sudo", "touch", "mkdir", "tee", "chmod", "dd "):
            self.assertNotIn(word, script)
        weird = self.poller(workdir="/data/it's here", ledger="a b.jsonl").command()[7]
        self.assertIn("'/data/it'\"'\"'s here/a b.jsonl'", weird)  # 路径正确转义

    def test_poll_success(self):
        poller = self.poller()
        self.assertEqual(poller.view()["ok"], None)
        poller.poll_once()
        view = poller.view()
        self.assertEqual((view["enabled"], view["host"], view["ok"], view["error"], view["checked_at"]),
                         (True, "gpu1", True, None, "2026-11-02T23:00:00"))
        self.assertEqual(view["gpu"]["used_mib"], 34956)
        self.assertEqual(len(view["processes"]), 5)
        self.assertEqual(view["jobs"], self.expected_jobs())
        self.assertEqual(view["ledger_final_lines"], 12)
        args = (self.bin / "ssh.args").read_bytes().split(b"\0")[:-1]
        self.assertEqual([a.decode() for a in args[:6]], ["-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "gpu1"])

    def test_poll_failure_keeps_last_data(self):
        poller = self.poller()
        poller.poll_once()
        fp.write(self.bin / "ssh.mode", "fail")
        poller.poll_once()
        view = poller.view()
        self.assertIs(view["ok"], False)
        self.assertIn("Connection refused", view["error"])
        self.assertEqual(view["gpu"]["util"], 96)  # 保留上一次成功拿到的数据
        fp.write(self.bin / "ssh.mode", "partial")
        poller.poll_once()
        self.assertIs(poller.view()["ok"], False)
        self.assertEqual(poller.view()["gpu"]["util"], 96)

    def test_poll_timeout(self):
        fp.write(self.bin / "ssh.mode", "slow")
        poller = self.poller(timeout_s=1)
        started = time.perf_counter()
        poller.poll_once()
        self.assertLess(time.perf_counter() - started, 4)
        view = poller.view()
        self.assertIs(view["ok"], False)
        self.assertIn("超时", view["error"])

    def test_bad_host_never_runs_ssh(self):
        for host in ("-oProxyCommand=touch /tmp/x", "a b", "", "x;rm"):
            poller = self.poller(host=host)
            poller.poll_once()
            self.assertIs(poller.view()["ok"], False)
            self.assertIn("主机名", poller.view()["error"])
        self.assertFalse((self.bin / "ssh.calls").exists())

    def test_missing_ssh_binary(self):
        poller = town.RemotePoller(test_config()["remote"], ssh_cmd=[str(self.base / "no-ssh")], now_fn=lambda: NOW)
        poller.poll_once()
        self.assertIs(poller.view()["ok"], False)
        self.assertIn("ssh", poller.view()["error"])

    def test_interval_at_least_60(self):
        self.assertEqual(self.poller(interval_s=5).interval, 60)
        self.assertEqual(self.poller(interval_s=0).interval, 60)
        self.assertEqual(self.poller(interval_s=None).interval, 60)
        self.assertEqual(self.poller(interval_s=300).interval, 300)
        self.assertEqual(self.poller(timeout_s=10_000).timeout, 120)

    def test_background_thread(self):
        poller = self.poller()
        poller.start()
        try:
            deadline = time.time() + 10
            while poller.view()["ok"] is None and time.time() < deadline:
                time.sleep(0.05)
            self.assertIs(poller.view()["ok"], True)
        finally:
            poller.stop()
        self.assertFalse(poller._thread.is_alive())
        self.assertEqual(len((self.bin / "ssh.calls").read_text().splitlines()), 1)  # 60 秒内只跑一次

    def test_town_remote_switch(self):
        root = self.base / "project"
        root.mkdir()
        config = test_config(enabled=True, own_process_hint="your-project", neighbor_process_hint="neighbor")
        with mock.patch.dict(os.environ, {"TOWN_REMOTE": "0"}):
            hub_town = town.Town(root, config, now_fn=lambda: NOW, launchctl_cmd=["/nonexistent"])
            self.assertIsNone(hub_town.remote)
            self.assertEqual(hub_town.snapshot()["remote"], town.disabled_remote("gpu1"))
        with mock.patch.dict(os.environ, {"TOWN_REMOTE": "1"}):
            hub_town = town.Town(root, config, now_fn=lambda: NOW, launchctl_cmd=["/nonexistent"],
                                 ssh_cmd=[str(self.ssh)])
            self.assertIsNotNone(hub_town.remote)
            hub_town.remote.poll_once()
            state = hub_town.snapshot()
        check_contract(self, state)
        self.assertEqual(state["remote"]["gpu"]["name"], "NVIDIA GPU (Test)")
        self.assertEqual({p["owner"] for p in state["remote"]["processes"]}, {"neighbor", "town", "other"})
        disabled = town.Town(root, test_config(enabled=False), launchctl_cmd=["/nonexistent"])
        self.assertIsNone(disabled.remote)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.dir = new_dir("config")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_example_matches_defaults(self):
        example = json.loads((TOWN_DIR / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example, town.DEFAULT_CONFIG)

    def test_loading_order(self):
        self.assertEqual(town.load_config(self.dir), town.DEFAULT_CONFIG)
        fp.write_json(self.dir / "config.example.json", {"port": 9000, "remote": {"host": "h1"}})
        config = town.load_config(self.dir)
        self.assertEqual((config["port"], config["remote"]["host"], config["remote"]["interval_s"]), (9000, "h1", 60))
        fp.write_json(self.dir / "config.json", {"port": 9100, "remote": {"enabled": False}})
        config = town.load_config(self.dir)
        self.assertEqual((config["port"], config["remote"]["enabled"], config["remote"]["host"]), (9100, False, "gpu1"))
        fp.write(self.dir / "config.json", "{broken")
        self.assertEqual(town.load_config(self.dir)["port"], 9000)  # 坏了就用样例


class CliTests(unittest.TestCase):
    def setUp(self):
        self.base = new_dir("cli")
        with unwatched():
            self.root = fp.build_project(self.base / "project")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def run_cli(self, args, env_extra):
        env = dict(os.environ, TOWN_REMOTE="0", **env_extra)
        proc = subprocess.Popen([sys.executable, str(TOWN_DIR / "server.py"), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)
        try:
            ready, _, _ = select.select([proc.stdout], [], [], 15)
            self.assertTrue(ready, "服务器没有按时启动")
            line = proc.stdout.readline()
            match = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
            self.assertIsNotNone(match, line)
            port = int(match.group(1))
            self.assertEqual(request(port, "/api/health")[0], 200)
            state = get_state(port)
        finally:
            proc.send_signal(signal.SIGTERM)
            out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn("已停止", out)
        return state

    def test_cli_root_flag(self):
        state = self.run_cli(["--root", str(self.root), "--port", "0"], {})
        check_contract(self, state)
        self.assertEqual(len(state["rules"]), 7)
        self.assertFalse(state["remote"]["enabled"])

    def test_cli_root_env(self):
        state = self.run_cli(["--port", "0"], {"TOWN_ROOT": str(self.root)})
        self.assertEqual(len(state["tasks"]), len(fp.TASKS))

    def test_cli_port_in_use(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            port = busy.getsockname()[1]
            result = subprocess.run([sys.executable, str(TOWN_DIR / "server.py"), "--root", str(self.root),
                                     "--port", str(port)], capture_output=True, text=True, timeout=30,
                                    env=dict(os.environ, TOWN_REMOTE="0"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("启动失败", result.stderr)


class PerformanceTests(unittest.TestCase):
    def test_state_under_200ms(self):
        base = new_dir("perf")
        try:
            with unwatched():
                root = fp.build_big_project(base / "project")
                static = fp.build_static(base, root)
            launchctl = fp.fake_launchctl(base / "bin", "pid")
            hub_town = town.Town(root, test_config(), now_fn=lambda: NOW, remote_enabled=False,
                                 launchctl_cmd=[str(launchctl)])
            started = time.perf_counter()
            cold = hub_town.snapshot()
            cold_s = time.perf_counter() - started
            times = []
            for _ in range(5):
                started = time.perf_counter()
                warm = hub_town.snapshot()
                times.append(time.perf_counter() - started)
            check_contract(self, warm)
            self.assertEqual(by_id(warm["experiments"], "demo-exp-repro")["ledger"]["final"]["success"],
                             5000)
            self.assertLess(cold_s, 2.0)
            self.assertLess(max(times), 0.2, times)
            server = start_server(root, static, launchctl_cmd=[str(launchctl)])
            try:
                port = server.server_address[1]
                get_state(port)
                started = time.perf_counter()
                get_state(port)
                self.assertLess(time.perf_counter() - started, 0.2)
            finally:
                stop_server(server)
            print(f"\n[性能] 冷启动 {cold_s * 1000:.0f} 毫秒，热 {max(times) * 1000:.1f} 毫秒（5000 个任务、"
                  f"2 万行账本、400 条通知）", file=sys.stderr)
        finally:
            shutil.rmtree(base, ignore_errors=True)


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.clock = [NOW]
        self.town = town.Town(FIX["root"], test_config(), now_fn=lambda: self.clock[0], remote_enabled=False,
                              launchctl_cmd=[str(FIX["launchctl"])])

    def test_demo_contract(self):
        real = self.town.snapshot()
        demo = self.town.snapshot(demo=True)
        check_contract(self, demo)
        self.assertTrue(demo["demo"])
        self.assertFalse(demo["stale"])
        self.assertGreaterEqual(len(demo["rules"]), len(real["rules"]) + 4)
        self.assertTrue(demo["tasks"] and demo["events"] and demo["hub"]["log_tail"] and demo["inbox"])
        self.assertEqual(len({t["id"] for t in demo["tasks"]}), len(demo["tasks"]))
        for task in demo["tasks"]:
            for key in ("created_at", "started_at", "ended_at"):
                self.assertTrue(task[key] is None or task[key] <= demo["generated_at"])
        self.assertEqual(self.town.snapshot(), real)  # 演示数据不会改动真实快照
        self.assertTrue(demo["remote"]["ok"])
        self.assertEqual(demo["inbox"], sorted(demo["inbox"], key=lambda n: n["time"], reverse=True))

    def test_demo_evolves(self):
        seen, snapshots = set(), []
        for step in range(0, 600, 15):
            self.clock[0] = NOW + datetime.timedelta(seconds=step)
            state = self.town.snapshot(demo=True)
            check_contract(self, state)
            snapshots.append({(t["id"], t["status"]) for t in state["tasks"]})
            seen.update(t["status"] for t in state["tasks"])
            if state["decisions"]["open"]:
                seen.add("open-card")
        self.assertTrue({"running", "pending_approval", "done", "queued", "open-card"} <= seen, seen)
        self.assertNotEqual(snapshots[0], snapshots[2])
        self.clock[0] = NOW
        self.assertEqual(self.town.snapshot(demo=True), self.town.snapshot(demo=True))  # 同一时刻结果一样

    def test_demo_over_http(self):
        self.assertTrue(get_state(FIX["port"], "?demo=1")["demo"])
        self.assertFalse(get_state(FIX["port"], "?demo=0")["demo"])
        self.assertFalse(get_state(FIX["port"])["demo"])


if __name__ == "__main__":
    unittest.main()
