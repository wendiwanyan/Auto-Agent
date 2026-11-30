"""指挥室（town/control.py）：每个项目的流水线、谁在做、有没有断；每个 Agent 一段真的 Claude 终端。
假 remote.sh（状态从文件读）、真 hub.db 结构；真 CLI 对本机假 API 那组验证窗口的参数（临时 HOME 和配置目录、假钥匙，不调真模型）。

运行：python3 -m unittest discover town/tests
"""

import datetime
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent))

import chat  # noqa: E402
import chatterm  # noqa: E402
import control  # noqa: E402
import fake_anthropic  # noqa: E402
import fake_portfolio as fpf  # noqa: E402
import fake_project as fp  # noqa: E402
import server as town  # noqa: E402
import sessionlog  # noqa: E402

NOW = datetime.datetime(2026, 11, 6, 21, 0, 0)
PID = "alpha-demo"
SESSION = "7200d500-2d8f-4191-8a9f-caf1939b1add"
CLAUDE_BIN = "/opt/homebrew/bin/claude"
BRIEF = "research/briefs/2026-11-06-alpha-demo.md"
AUDIT = """# 实验审计：alpha-demo

- 协议：experiments/alpha-demo/protocol.json
- 审计时间：2026-11-07T01:40:00.000000Z
- 结论：{conclusion}

## 检查

- [通过] 协议已批准，文件和批准时一致
- [{mark}] 账本完整

## ctrl

- 主指标：exact（越小越好）

| 组 | 角色 | n | 均值 | 标准差 | 95% 置信区间 |
|---|---|---|---|---|---|
| a | condition | 3 | 0.001 | 0.001 | [0, 0.003] |
"""


def worker(job, card, alive, finished=1, reason=None, ended=None):
    return {"job": job, "ref": "task-17", "lease_id": "l1", "card": card, "alive": alive, "state": "running" if alive else "exited", "unit": None, "finished": finished,
            "reason": reason, "started_at": "2026-11-07T00:00:00+08:00", "ended_at": ended}


def status(done, workers, failed=0, stop=False):
    return {"protocol": PID, "checked_at": "2026-11-07T13:00:00+08:00", "workers": workers,
            "lease": {"lease_id": "l1", "issued_at": "2026-11-07T00:00:00+08:00", "expires_at": "2026-11-08T00:00:00+08:00", "expires_in_min": 600, "valid": True, "problem": None},
            "stop": {"protocol_stop": stop, "stop_all": False, "project_stop": False},
            "progress": {"total": 6, "done": done, "failed": failed, "claimed": done, "code_sha256": "b2fb917ca5a8abcd"}, "yield": {"patterns": [], "matches": 0}, "boot_changed": False}


RUNNING = status(2, [worker("t1", 2, True), worker("t2", 6, True)])
STALLED = status(3, [worker("t1", 2, False, reason="卡被别人占了", ended="2026-11-07T09:00:00+08:00"), worker("t2", 6, False, reason="卡被别人占了", ended="2026-11-07T09:00:00+08:00")])
# 北京 09:17 跑完 = 洛杉矶 11-06 17:17
FINISHED = status(6, [worker("t1", 2, False, 3, "没有要认领的运行了", "2026-11-07T09:17:00+08:00"), worker("t2", 6, False, 3, "没有要认领的运行了", "2026-11-07T09:17:00+08:00")])


class World:
    """真的目录结构：协议、runner、中台数据库、两个项目的家。ssh 是假的，remote.sh 也是假的。"""

    def __init__(self, base: Path, *, runner_active=True, watched=None):
        self.base = base
        self.root = base / "project"
        self.home = base / "home"
        self.wy = self.home / "projects"
        self.acl = self.wy / "alpha"
        self.manager = self.wy / "manager"
        self.other = self.wy / "beta"
        self.config = self.home / ".claude"
        for folder in (self.acl / "docs", self.manager / "docs", self.other / "docs", self.config, self.root / "hub" / "state" / "logs", self.root / "portfolio"):
            folder.mkdir(parents=True, exist_ok=True)
        fp.write(self.acl / "docs" / "NOW.md", "# 现状\n最后更新：2026-11-06 20:54 PST · 会话 x\n待你处理：转话\n机器：target\n\n## 一句话\n讲三关。第二句。\n\n## 在跑（≤8 行）\n"
                 f"| 什么 | 在哪 |\n|---|---|\n| 协议 {PID} | target |\n\n## 等你拍板（编号）\n- 暂无。\n\n## 下一步\n1. 跑完写结果\n\n## 风险与止损\n- 篇幅\n")
        fp.write(self.acl / "docs" / "DECISIONS.md", "# 决定\n\n## 有效的决定（新的在上）\n- **A13** · 2026-11-06 · 主张：讲三关。「放弃赢窗口，讲三关」〔亲口·已核〕小镇 x/y（北京 23:59）\n\n"
                 "## 常设规则（以后都）\n- **A-R2** · 2026-10-18 · 不定期盯实验。「不用每隔几小时监视一次」〔亲口·已核〕会话 a/b\n\n## 待你确认（x）\n暂无。\n")
        fp.write(self.acl / "docs" / "LOG.md", "# 日志\n<!-- 新记录加在这一行下面 -->\n### 2026-11-06 20:54 PST · 决定：改占位句（会话 f981b84a）\n- 正文一行\n\n### 2026-11-06 09:04 PST · 整理：压回预算（会话 b99cb98b）\n- 另一行\n")
        fp.write(self.other / "docs" / "NOW.md", "# 现状\n\n## 一句话\n另一个项目。\n\n## 等你拍板\n- M1：要不要？\n")
        fp.write(self.root / BRIEF, f"# 研究简报\n\n- 编号：RB\n- 状态：已批准（小镇审批台，2026-11-06 07:59 PST）\n- 批准日期：2026-11-06\n- 项目的家：{self.acl}，现状和决定以它的 docs/ 为准\n\n## 1. 主线\n讲三关\n\n"
                 "### 相关工作\n| a | b |\n\n### 4.5 放弃条件（冻结）\n- 强制留下仍低于 0.5：不写\n\n## 5. 成功标准与预算（冻结）\n| 最低 | 一关 |\n")
        spec = {"id": PID, "title": "留下、读到、找到", "brief": BRIEF, "host": {"alias": "target", "gpus": [0, 1, 2, 3, 4, 5, 6, 7], "max_parallel": 8},
                "experiments": [{"id": "ctrl", "question": "没种时会答对吗", "claim": "没泄漏", "expected": "≤ 0.005", "against": "> 0.02", "primary_metric": "exact", "goal": "min",
                                 "seeds": [42, 43, 44], "arms": [{"name": "a", "role": "condition"}, {"name": "b", "role": "condition"}]}]}
        fp.write(self.root / f"experiments/{PID}/protocol.json", json.dumps(spec, ensure_ascii=False))
        raw = (self.root / f"experiments/{PID}/protocol.json").read_bytes()
        fp.write(self.root / "experiments/approved_protocols.json", json.dumps({"protocols": [
            {"id": PID, "file": f"experiments/{PID}/protocol.json", "sha256": __import__("hashlib").sha256(raw).hexdigest(), "approved_by": "reviewer", "approved_at": "2026-11-06", "history": [{"sha256": "x"}]},
            {"id": "demo", "file": "experiments/demo/protocol.json", "sha256": "x", "approved_by": "claude（示例自检，不是用户批准）", "approved_at": "2026-11-02", "history": []}]}))
        fp.write(self.root / "experiments/demo/protocol.json", json.dumps({"id": "demo", "title": "示例"}))
        fp.write(self.root / f"experiments/{PID}/runner/runner.json", json.dumps({"protocol": PID, "driver": "hub", "active": runner_active, "host": "target"}))
        self.status_file = self.root / f"experiments/{PID}/fake_status.json"
        self.calls = self.root / f"experiments/{PID}/calls.log"
        fp.write(self.root / f"experiments/{PID}/runner/remote.sh", f"""#!/bin/bash
echo "$1" >> "{self.calls}"
case "$1" in
  status) [ -f "{self.root}/fail" ] && {{ echo "** WARNING: post-quantum" >&2; echo "ssh: connect to host target port 22: timed out" >&2; exit 255; }}; cat "{self.status_file}" ;;
  halt|unhalt) echo '{{"ok": true}}' ;;
esac
""")
        self.set_status(RUNNING)
        fp.write(self.root / "hub/rules.json", json.dumps({"schedules": [{"name": "每晚拉账本", "at": "01:30", "event": {"source": "schedule", "type": "nightly.fetch", "subject": "ledgers"}}], "rules": [
            {"name": "acl：起作业", "when": {"source": "experiment", "types": ["protocol.approved"], "subjects": [PID]}, "kind": "claude", "skill": "run-experiment", "task": "起作业 {subject}", "model": "opus"},
            {"name": "acl：收尾", "when": {"source": "portfolio", "types": ["runs.done"], "subjects": [PID]}, "kind": "checks"}], "access": {}}, ensure_ascii=False))
        fp.create_hub_db(self.root / "hub/state/hub.db", tasks=[], events=[], decisions=[], kv={}, resolutions={})
        for skill in ("run-experiment", "lit-scan", "key-figure", "research-intake", "cogsci-scan", "counterexample-hunt", "lean-formalize", "lean-prove", "experiment-design", "paper-draft"):
            fp.write(self.root / f".claude/skills/{skill}/SKILL.md", f"---\nname: {skill}\ndescription: 测试\n---\n")
        for agent in ("results-auditor", "mock-reviewer"):
            fp.write(self.root / f".claude/agents/{agent}.md", "---\nname: x\n---\n")
        fp.write(self.root / "portfolio/probe.json", json.dumps({"remote": {"target": {"enabled": watched is not False, "every_min": 1, "bundles": ["gpu", "apps", "ps", "cwd"]}}}))
        self.rooms = [{"key": "alpha", "name": "项目 Alpha（分层记忆）", "cwd": str(self.acl)}, {"key": "beta", "name": "项目 Beta（表征记忆）", "cwd": str(self.other)},
                      {"key": "hq", "name": "总体管理", "cwd": str(self.manager)}, {"key": "auto_agent", "name": "Auto-Agent 小镇", "cwd": str(self.root)}]
        fp.write(self.root / "portfolio/registry.json", json.dumps({**fpf.registry(), "chat_rooms": self.rooms}, ensure_ascii=False))
        self.ssh = base / "ssh"
        self.ssh.write_text("#!/bin/sh\nexit 0\n")
        self.ssh.chmod(0o755)
        self.claude = base / "claude"
        self.argv_log = base / "argv.log"
        self.claude.write_text(f"""#!/bin/bash
printf '%s\\n' "$PWD" > "{self.argv_log}"
for a in "$@"; do printf '%s\\0' "$a" >> "{self.argv_log}.args"; done
echo READY
exec cat
""")
        self.claude.chmod(0o755)

    def set_status(self, value) -> None:
        self.status_file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def add_task(self, task_id=17, status_name="done", rule="acl：起作业", session=SESSION, log=True, cost=1.5, summary="起来了 2 个", ended="2026-11-06T08:38:31") -> None:
        conn = sqlite3.connect(self.root / "hub/state/hub.db")
        conn.execute("insert into events (id, source, type, subject, status, rule, created_at) values (?, 'experiment', 'protocol.approved', ?, 'routed', ?, '2026-11-06T08:33:30')", (task_id, PID, rule))
        conn.execute("insert into tasks (id, event_id, rule, status, created_at, started_at, ended_at, cost_usd, summary, session_id) values (?, ?, ?, ?, '2026-11-06T08:33:30', '2026-11-06T08:34:31', ?, ?, ?, ?)",
                     (task_id, task_id, rule, status_name, None if status_name == "running" else ended, cost, summary, session))
        conn.commit()
        conn.close()
        if log:
            fp.write(self.root / f"hub/state/logs/task-{task_id}.jsonl", json.dumps({"type": "system", "subtype": "init", "session_id": session, "model": "opus"}) + "\n")

    def add_session_file(self, session=SESSION, cwd=None) -> Path:
        folder = self.config / "projects" / sessionlog.folder_name(str(cwd or self.root))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{session}.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        return path

    def server(self, **chat_options):
        options = {"allowed_roots": [(self.wy, True), (self.root, False)], "claude_bin": str(self.claude), "full_mode": True, "pair_notify": lambda code: True,
                   "env_extra": {"HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.config)}, **chat_options}
        config = json.loads(json.dumps(town.DEFAULT_CONFIG))
        config["remote"] = {"enabled": False}
        srv = town.create_server(root=self.root, port=0, config=config, chat_state_dir=self.base / "state/chats", chat_options=options,
                                 remote_enabled=True, ssh_cmd=[str(self.ssh)], local_tz=fpf.LOCAL_TZ, now_fn=lambda: NOW)
        return srv


def wait_until(check, seconds=8.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.03)
    return False


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="town-control-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.world = World(Path(self.tmp))
        self.srv = None

    def start(self, wait_live=True, **options):
        self.srv = self.world.server(**options)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.town.stop)
        self.addCleanup(self.srv.chat.terms.close_all)
        self.room = self.srv.town.control
        if wait_live:
            self.room.overview()  # 起轮询
            self.assertTrue(wait_until(lambda: self.room.watches.get(PID) is not None and self.room.watches[PID].view()["checked_at"]))
        return self.srv

    def line(self):
        self.room._summary = None
        return self.room.project("alpha")["lines"][0]

    def stations(self):
        return {s["id"]: s for s in self.line()["stations"]}

    def repoll(self):
        watch = self.room.watches[PID]
        watch.poll_once()


class ParsingTests(unittest.TestCase):
    def test_sections_and_now(self):
        text = "# 现状\n最后更新：x\n待你处理：y\n\n## 一句话\n句子\n\n## 等你拍板（编号）\n- 暂无。\n\n## 下一步\n1. a\n"
        now = control.parse_now(text)
        self.assertEqual((now["updated"], now["yours"], now["one_liner"], now["next"]), ("x", "y", "句子", "1. a"))
        self.assertEqual(now["asks"], "")  # 暂无不算

    def test_decisions(self):
        rows = control.parse_decisions("## 有效的决定（新的在上）\n- **A13** · 2026-11-06 · 主张：讲三关。「放弃赢窗口」〔亲口·已核〕x\n- 不是条目\n\n## 不做 / 否决过（x）\n- **A-X1** · 2026-11-02 · 不做。「可以」\n")
        self.assertEqual([(r["group"], r["id"], r["date"], r["summary"], r["quote"]) for r in rows],
                         [("在生效", "A13", "2026-11-06", "主张：讲三关", "放弃赢窗口"), ("不做", "A-X1", "2026-11-02", "不做", "可以")])

    def test_log(self):
        rows = control.parse_log("# x\n### 2026-11-06 20:54 PST · 决定：改占位句（会话 f981b84a）\n- 正文\n\n### 2026-11-06 09:04 PST · 整理：压回（会话 b）\n- 另\n", limit=1)
        self.assertEqual(rows, [{"at": "2026-11-06 20:54 PST", "category": "决定", "title": "改占位句", "body": "- 正文"}])

    def test_audit(self):
        audit = control.audit_sections(AUDIT.format(conclusion="未通过", mark="失败"))
        self.assertEqual(audit["conclusion"], "未通过")
        self.assertEqual([c["ok"] for c in audit["checks"]], [True, False])
        self.assertIn("0.001", audit["experiments"]["ctrl"])

    def test_local_links_never_reach_the_page(self):
        """文档里的本机链接：点出去会带上配对 cookie（SPEC 8.1）。各种写法都藏掉，普通外链留着。"""
        room = control.ControlRoom.__new__(control.ControlRoom)
        room.clean = lambda text, limit: text
        for url in ("http://127.1:9999/", "http://localhost:9999/x", "http://2130706433/", "http://0x7f.1/", "http://[::1]:9999/", "http://[::ffff:127.0.0.1]/"):
            self.assertNotIn(url, room.md(f"[结果]({url})", 500), url)
        self.assertIn("https://arxiv.org/abs/1", room.md("[论文](https://arxiv.org/abs/1)", 500))

    def test_read_inside_refuses_outside_and_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "room"
            base.mkdir()
            (Path(tmp) / "outside.md").write_text("外面")
            (base / "in.md").write_text("里面")
            (base / "link.md").symlink_to(Path(tmp) / "outside.md")
            (base / "my_secret.md").write_text("密")
            (base / "report.md").symlink_to(base / "my_secret.md")
            self.assertIsNone(control.read_inside(base, "report.md")[0])
            self.assertEqual(control.read_inside(base, "in.md")[0], "里面")
            self.assertIsNone(control.read_inside(base, "link.md")[0])
            self.assertIsNone(control.read_inside(base, "../outside.md")[0])
            self.assertIsNone(control.read_inside(base, "my_secret.md")[0])

    def test_agent_prompt_keeps_the_rules(self):
        for agent in control.AGENTS:
            text = control.agent_prompt(agent, "Alpha", "/h/alpha", "/h/lib", "/h/Auto-Agent")
            self.assertIn("只有用户本人能定", text)
            self.assertIn("不运行批准脚本", text)
            self.assertIn("hub.py decide", text)
            self.assertIn("/h/alpha", text)
            self.assertIn("证据级别不拔高", text)


class LineTests(Base):
    def test_running(self):
        self.start()
        line = self.line()
        st = {s["id"]: s for s in line["stations"]}
        self.assertEqual(line["current"], "run")
        self.assertEqual(st["brief"]["state"], "done")
        self.assertTrue(st["brief"]["gate"]["passed"])
        self.assertEqual(st["lit"]["state"], "external")
        self.assertEqual(st["protocol"]["state"], "done")
        self.assertEqual(st["run"]["state"], "active")
        self.assertIn("2/6", st["run"]["note"])
        self.assertIn("卡 2、6", st["run"]["note"])
        self.assertEqual(st["audit"]["state"], "later")
        self.assertEqual(line["status"]["tone"], "live")
        self.assertEqual(line["live"]["source"], "live")
        self.assertEqual(line["live"]["lease"]["expires_at"], "2026-11-07T08:00:00")  # 换算成本机时间
        self.assertEqual([e["runs"] for e in line["experiments"]], [6])

    def test_stalled_is_loud(self):
        self.start()
        self.world.set_status(STALLED)
        self.repoll()
        line = self.line()
        self.assertEqual(line["status"]["tone"], "bad")
        self.assertIn("断了", line["status"]["headline"])
        self.assertIn("卡被别人占了", line["status"]["headline"])

    def test_failed_runs_leave_it_short_of_total(self):
        """失败的不重试：worker 认领完就退出，done 到不了满，这也算断了，写明失败几个。"""
        self.start()
        self.world.set_status(status(4, [worker("t1", 2, False, reason="没有要认领的运行了"), worker("t2", 6, False, reason="没有要认领的运行了")], failed=2))
        self.repoll()
        line = self.line()
        self.assertEqual(line["status"]["tone"], "bad")
        self.assertIn("失败 2 个", line["status"]["headline"])

    def test_progress_error_is_shown(self):
        self.start()
        broken = status(2, [worker("t1", 2, True)])
        broken["progress"] = {"total": 6, "done": None, "error": "账本读不了"}
        self.world.set_status(broken)
        self.repoll()
        st = self.stations()
        self.assertEqual(st["run"]["state"], "unsure")
        self.assertIn("账本读不了", st["run"]["note"])

    def test_ledger_count_alone_is_not_finished(self):
        """服务器算不出进度时，本机账本凑够数（可能有被取代的旧运行）不算跑完，不能说“没断”。"""
        self.start()
        broken = status(2, [worker("t1", 2, False, reason="x")])
        broken["progress"] = {"total": 6, "done": None, "error": "哈希链断了"}
        self.world.set_status(broken)
        self.repoll()
        fp.write(self.world.root / f"experiments/{PID}/runs-target.jsonl", "".join(json.dumps({"kind": "final", "status": "success"}) + "\n" for _ in range(6)))
        line = self.line()
        self.assertEqual({s["id"]: s["state"] for s in line["stations"]}["audit"], "later")
        self.assertNotIn("没断", line["status"]["headline"])

    def test_rejected_card_is_not_queued(self):
        self.world.add_task(status_name="rejected", session=None, log=False, cost=None, summary=None)
        self.world.set_status(status(0, []))
        self.start()
        st = self.stations()
        self.assertEqual(st["run"]["state"], "wait")
        self.assertIn("拒绝", st["run"]["note"])

    def test_task_done_but_no_worker_is_blocked(self):
        """preflight 没过，模型照规矩写报告退出：任务 done，服务器上没有 worker。不能写“排着”或“在做”。"""
        self.world.add_task(summary="准入没过")
        self.world.set_status(status(0, []))
        self.start()
        line = self.line()
        st = {s["id"]: s for s in line["stations"]}
        self.assertEqual(st["run"]["state"], "blocked")
        self.assertIn("没有 worker", st["run"]["note"])
        self.assertEqual(st["run"]["docs"], ["report:17"])
        self.assertEqual(line["status"]["tone"], "bad")

    def test_downstream_trouble_is_not_hidden_upstream(self):
        """简报状态行改成“修改中”，生产断了也要看得到。"""
        path = self.world.root / BRIEF
        path.write_text(path.read_text(encoding="utf-8").replace("- 状态：已批准（小镇审批台，2026-11-06 07:59 PST）", "- 状态：修改中"), encoding="utf-8")
        self.start()
        self.world.set_status(STALLED)
        self.repoll()
        line = self.line()
        self.assertEqual(line["current"], "run")
        self.assertEqual(line["status"]["tone"], "bad")
        self.assertEqual({s["id"]: s["state"] for s in line["stations"]}["brief"], "wait")

    def test_worst_line_speaks_for_the_project(self):
        """再批一条协议：旧的停在没人接，新的断了。灯和一句话要说断了的。"""
        other = "acl-multi"
        spec = {"id": other, "title": "第二份", "brief": BRIEF, "host": {"alias": "target", "gpus": [0]}, "experiments": [{"id": "e", "arms": [{"name": "a"}], "seeds": [1, 2]}]}
        fp.write(self.world.root / f"experiments/{other}/protocol.json", json.dumps(spec, ensure_ascii=False))
        raw = (self.world.root / f"experiments/{other}/protocol.json").read_bytes()
        manifest = json.loads((self.world.root / "experiments/approved_protocols.json").read_text(encoding="utf-8"))
        manifest["protocols"].append({"id": other, "file": f"experiments/{other}/protocol.json", "sha256": __import__("hashlib").sha256(raw).hexdigest(), "approved_by": "reviewer", "approved_at": "2026-11-07", "history": []})
        (self.world.root / "experiments/approved_protocols.json").write_text(json.dumps(manifest), encoding="utf-8")
        fp.write(self.world.root / f"experiments/{other}/control/status.json", json.dumps({**STALLED, "progress": {"total": 2, "done": 1, "failed": 0}}))
        fp.write(self.world.root / f"experiments/{other}/runner/runner.json", json.dumps({"protocol": other, "driver": "hub", "active": False, "host": "target"}))
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        fp.write(self.world.root / f"experiments/{PID}/audit.md", AUDIT.format(conclusion="通过", mark="通过"))
        self.room._summary = None
        project = self.room.project("alpha")
        self.assertEqual(project["status"]["line"], other)
        self.assertEqual(project["status"]["tone"], "bad")
        self.assertIn(other, project["status"]["headline"])
        reply = self.room.open_agent({"room": "alpha", "agent": "key-figure", "action": "open", "line": other, "cols": 80, "rows": 24})
        self.assertTrue(reply["ok"])

    def test_stale_alive_is_not_running(self):
        """小镇没在看，上次拷回的状态说还活着：只能写上次看到的。"""
        self.world = World(Path(self.tmp) / "w4", watched=False)
        fp.write(self.world.root / f"experiments/{PID}/control/status.json", json.dumps({**RUNNING, "checked_at": "2026-11-07T04:00:00+08:00"}))  # 本机 NOW 之前 9 小时
        self.start(wait_live=False)
        line = self.room.project("alpha")["lines"][0]
        st = {s["id"]: s for s in line["stations"]}
        self.assertEqual(st["run"]["state"], "unsure")
        self.assertIn("上次看到", st["run"]["note"])
        self.assertEqual(line["status"]["tone"], "unsure")

    def test_unreachable_many_times_is_not_running(self):
        self.start()
        (self.world.root / "fail").write_text("")
        for _ in range(3):
            self.repoll()
        line = self.line()
        st = {s["id"]: s for s in line["stations"]}
        self.assertEqual(st["run"]["state"], "unsure")
        self.assertIn("连不上服务器", st["run"]["note"])

    def test_quiet_for_long_is_maybe_stuck(self):
        self.start()
        watch = self.room.watches[PID]
        with watch._lock:
            watch._state["changed_at"] = (NOW - datetime.timedelta(hours=7)).isoformat(timespec="seconds")
        st = self.stations()
        self.assertEqual(st["run"]["state"], "unsure")
        self.assertIn("可能卡住", st["run"]["note"])
        self.assertNotIn("一个都还没跑完", st["run"]["note"])

    def test_first_long_run_says_it_may_just_be_long(self):
        """防：长训练的头一个运行还没跑完时（11-11 E7 每个要一两天），6 小时没动静写成"可能卡住了"像是断了。照实写还不知道一个运行要多久。"""
        self.world.set_status(status(0, [worker("t1", 2, True, finished=0), worker("t2", 6, True, finished=0)]))
        self.start()
        watch = self.room.watches[PID]
        with watch._lock:
            watch._state["changed_at"] = (NOW - datetime.timedelta(hours=7)).isoformat(timespec="seconds")
        st = self.stations()
        self.assertEqual(st["run"]["state"], "unsure")
        self.assertIn("一个都还没跑完，还不知道一个运行要多久", st["run"]["note"])

    def test_newer_of_watch_and_fetched_wins(self):
        self.world = World(Path(self.tmp) / "w5", watched=False)
        fp.write(self.world.root / f"hub/state/watch/{PID}.json", json.dumps({"checked_at": "2026-11-06T20:59:00", "status": RUNNING, "fails": 0, "told": {}}))
        fp.write(self.world.root / f"experiments/{PID}/control/status.json", json.dumps({**FINISHED, "checked_at": "2026-11-07T13:30:00+08:00"}))  # 本机 21:30，更新
        self.start(wait_live=False)
        self.assertEqual(self.room.project("alpha")["lines"][0]["live"]["source"], "fetched")

    def test_one_worker_gone_still_running(self):
        self.start()
        self.world.set_status(status(3, [worker("t1", 2, True), worker("t2", 6, False, reason="卡被别人占了")]))
        self.repoll()
        line = self.line()
        self.assertEqual(line["current"], "run")
        self.assertEqual(line["status"]["tone"], "live")
        self.assertEqual([w["alive"] for w in line["live"]["workers"]], [True, False])

    def test_finished_waits_for_the_hub(self):
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        line = self.line()
        self.assertEqual(line["current"], "audit")
        self.assertEqual(line["status"]["tone"], "queue")
        self.assertIn("没断", line["status"]["headline"])
        self.assertIn("6/6", line["status"]["headline"])
        self.assertEqual(line["status"]["who"], "中台")
        self.assertIn("今晚", line["status"]["next"])
        self.assertTrue(line["status"]["next_at"])
        self.assertEqual(line["live"]["ended_at"], "2026-11-06T17:17:00")

    def test_watching_changes_the_promise(self):
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        fp.write(self.world.root / "hub/watch_runs.py", "")
        fp.write(self.world.root / "hub/state/watch/heartbeat", "")
        self.assertIn("5 分钟内", self.line()["status"]["next"])

    def test_closing_failed_is_blocked_not_promised(self):
        """收尾任务失败、结果不确定：不能继续说“没断，等中台”。"""
        self.world.add_task(status_name="done")
        self.world.add_task(task_id=18, status_name="unknown", rule="acl：收尾", session=None, log=False, cost=None, summary="中台重启时还在跑", ended="2026-11-06T18:00:00")
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        line = self.line()
        self.assertEqual(line["status"]["tone"], "bad")
        self.assertIn("收尾任务 #18", line["status"]["headline"])

    def test_closing_of_an_earlier_round_does_not_count(self):
        """改代码重跑：上一轮的收尾比这一轮跑完早，不能说“这一轮收尾失败了”。"""
        self.world.add_task(status_name="done")
        self.world.add_task(task_id=18, status_name="done", rule="acl：收尾", session=None, log=False, cost=None, summary="2 项检查全部通过", ended="2026-11-06T10:00:00")
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        self.assertEqual(self.line()["status"]["tone"], "queue")

    def test_no_closing_rule_is_blocked(self):
        fp.write(self.world.root / "hub/rules.json", json.dumps({"rules": [{"name": "acl：起作业", "when": {"source": "experiment", "types": ["protocol.approved"], "subjects": [PID]}, "kind": "claude", "skill": "run-experiment", "task": "x"}], "access": {}}))
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        line = self.line()
        self.assertEqual(line["status"]["tone"], "bad")
        self.assertIn("没有收尾规则", line["status"]["headline"])

    def test_audit_with_clock_skew_still_counts(self):
        """服务器的钟比本机快几分钟：审计比“跑完”早一点也算。"""
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        fp.write(self.world.root / f"experiments/{PID}/audit.md", AUDIT.format(conclusion="通过", mark="通过").replace("2026-11-07T01:40:00.000000Z", "2026-11-07T01:12:00.000000Z"))  # 17:12，跑完 17:17
        self.assertEqual({s["id"]: s["state"] for s in self.line()["stations"]}["audit"], "done")

    def test_audit_older_than_the_protocol_does_not_count(self):
        """没有 worker 记录（不知道什么时候跑完）时，重批之前那份“通过”不算。"""
        self.world.set_status(status(6, []))
        path = self.world.root / f"experiments/{PID}/audit.md"
        fp.write(path, AUDIT.format(conclusion="通过", mark="通过"))
        os.utime(path, (time.time() - 86400, time.time() - 86400))
        self.start()
        self.assertEqual({s["id"]: s["state"] for s in self.line()["stations"]}["audit"], "queue")

    def test_audit_passed_then_nobody_owns_the_figures(self):
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        fp.write(self.world.root / f"experiments/{PID}/audit.md", AUDIT.format(conclusion="通过", mark="通过"))
        line = self.line()
        st = {s["id"]: s for s in line["stations"]}
        self.assertEqual(st["audit"]["state"], "done")
        self.assertEqual(st["figure"]["state"], "todo")
        self.assertEqual(line["current"], "figure")
        self.assertEqual(line["status"]["tone"], "wait")
        self.assertIn("没人接", line["status"]["headline"])
        self.assertIn("0.001", line["experiments"][0]["result"])
        self.assertTrue(any("账本完整" in c["text"] for c in line["checks"]))

    def test_audit_failed_is_blocked(self):
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        fp.write(self.world.root / f"experiments/{PID}/audit.md", AUDIT.format(conclusion="未通过", mark="失败"))
        line = self.line()
        self.assertEqual(line["current"], "audit")
        self.assertEqual(line["status"]["tone"], "bad")
        self.assertTrue(any(not c["ok"] and "账本完整" in c["text"] for c in line["checks"]))

    def test_audit_from_before_the_end_does_not_count(self):
        """夜审对没跑完的协议也会写一份：比跑完早的不算。"""
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        fp.write(self.world.root / f"experiments/{PID}/audit.md", AUDIT.format(conclusion="未通过", mark="失败").replace("2026-11-07T01:40:00.000000Z", "2026-11-06T10:00:00.000000Z"))
        line = self.line()
        self.assertEqual(line["current"], "audit")
        self.assertEqual(line["status"]["tone"], "queue")
        self.assertIsNone(line["experiments"][0]["result"])

    def test_audit_while_running_does_not_count(self):
        self.start()
        fp.write(self.world.root / f"experiments/{PID}/audit.md", AUDIT.format(conclusion="未通过", mark="失败"))
        st = self.stations()
        self.assertEqual(st["run"]["state"], "active")
        self.assertEqual(st["audit"]["state"], "later")

    def test_tampered_protocol_blocks(self):
        self.start()
        path = self.world.root / f"experiments/{PID}/protocol.json"
        path.write_text(path.read_text(encoding="utf-8").replace("≤ 0.005", "≤ 0.5"), encoding="utf-8")
        line = self.line()
        st = {s["id"]: s for s in line["stations"]}
        self.assertEqual(st["protocol"]["state"], "blocked")
        self.assertEqual(line["current"], "protocol")
        self.assertTrue(any(not c["ok"] and "不一样" in c["text"] for c in line["checks"]))

    def test_not_approved_waits_for_you(self):
        path = self.world.root / "experiments/approved_protocols.json"
        path.write_text(json.dumps({"protocols": []}), encoding="utf-8")
        self.start(wait_live=False)
        self.room.overview()
        line = self.room.project("alpha")["lines"][0]
        self.assertEqual(line["current"], "protocol")
        self.assertEqual(line["status"]["who"], "你")
        self.assertEqual(self.room.watches, {})  # 没批准的不连服务器

    def test_open_card_waits_for_you(self):
        self.world.add_task(status_name="pending_approval", session=None, log=False, cost=None, summary=None)
        conn = sqlite3.connect(self.world.root / "hub/state/hub.db")
        conn.execute("insert into decisions (id, task_id, title, status, created_at) values (1, 17, '要执行吗', 'open', '2026-11-06T08:33:30')")
        conn.commit()
        conn.close()
        self.world.set_status(status(0, []))
        self.start()
        st = self.stations()
        self.assertEqual(st["run"]["state"], "wait")
        self.assertIn("回中台卡片", st["run"]["note"])

    def test_no_rule_means_nothing_happens(self):
        fp.write(self.world.root / "hub/rules.json", json.dumps({"rules": [], "access": {}}))
        self.world.set_status(status(0, []))
        self.start()
        st = self.stations()
        self.assertEqual(st["run"]["state"], "blocked")
        self.assertIn("没有规则", st["run"]["note"])

    def test_unreachable_keeps_last_seen(self):
        self.start()
        (self.world.root / "fail").write_text("")
        self.repoll()
        self.repoll()
        line = self.line()
        self.assertEqual(line["live"]["ok"], False)
        self.assertEqual(line["live"]["fails"], 2)
        self.assertIn("timed out", line["live"]["error"])
        self.assertNotIn("WARNING", line["live"]["error"])
        self.assertEqual(line["live"]["progress"]["done"], 2)  # 上一次看到的还在
        st = {s["id"]: s for s in line["stations"]}
        self.assertIn("连不上服务器", st["run"]["warn"])

    def test_probe_closed_means_no_ssh(self):
        """能连哪台只由 probe.json 决定：关着就不跑 status，退回上次拉账本拷回的。"""
        self.world = World(Path(self.tmp) / "w2", watched=False)
        fp.write(self.world.root / f"experiments/{PID}/control/status.json", json.dumps(FINISHED))
        self.start(wait_live=False)
        line = self.room.project("alpha")["lines"][0]
        self.assertEqual(self.room.watches, {})
        self.assertFalse(self.world.calls.exists())
        self.assertEqual(line["live"]["source"], "fetched")
        self.assertEqual(line["current"], "audit")

    def test_inactive_runner_is_not_polled(self):
        self.world = World(Path(self.tmp) / "w3", runner_active=False)
        self.start(wait_live=False)
        self.room.overview()
        self.assertEqual(self.room.watches, {})

    def test_sync_stops_polling_when_probe_closes(self):
        self.start()
        self.assertIn(PID, self.room.watches)
        fp.write(self.world.root / "portfolio/probe.json", json.dumps({"remote": {}}))
        self.room.overview()
        self.assertEqual(self.room.watches, {})

    def test_demo_protocol_is_not_listed(self):
        self.start()
        self.assertEqual([p["id"] for p in self.room._protocols()], [PID])

    def test_docs_lag_is_flagged(self):
        self.start()
        self.world.set_status(FINISHED)
        self.repoll()
        alerts = self.room.project("alpha")["alerts"]
        self.assertTrue(any(a.get("agent") == "manager" and "文档落后" in a["text"] for a in alerts))

    def test_project_without_protocol_says_it_is_not_realtime(self):
        self.start()
        row = next(p for p in self.room.overview()["projects"] if p["key"] == "beta")
        self.assertEqual(row["asks"], 1)
        project = self.room.project("beta")
        self.assertEqual(project["status"]["source"], "NOW")
        self.assertEqual(project["lines"], [])
        self.assertFalse(any(a.get("action") == "watch" for a in project["alerts"]))

    def test_no_secrets_reach_the_page(self):
        fp.write(self.world.acl / "docs/NOW.md", "# 现状\n\n## 一句话\n在 10.1.2.3 上，someone@example.org 说的\n")
        self.world.set_status(status(1, [worker("t1", 2, True, reason="10.9.8.7 连不上")]))
        self.start()
        text = json.dumps(self.room.project("alpha"), ensure_ascii=False)
        for word in ("10.1.2.3", "someone@example.org", "10.9.8.7"):
            self.assertNotIn(word, text)


class DocTests(Base):
    def test_docs(self):
        self.start(wait_live=False)
        self.world.add_task()
        fp.write(self.world.root / "hub/reports/task-17.md", "# 报告\n")
        self.assertIn("讲三关", self.room.doc("alpha", "now")["text"])
        self.assertIn("放弃条件", self.room.doc("alpha", f"brief:{PID}")["text"])
        self.assertIn("没种时会答对吗", self.room.doc("alpha", f"protocol:{PID}")["text"])
        self.assertIn("报告", self.room.doc("alpha", "report:17")["text"])

    def test_docs_refused(self):
        self.start(wait_live=False)
        self.world.add_task()
        fp.write(self.world.root / "hub/reports/task-17.md", "# 报告\n")
        for key, name in (("alpha", "../../secret"), ("alpha", "brief:../x"), ("alpha", "audit:other"), ("nope", "now"), ("beta", f"brief:{PID}"), ("beta", "report:17"), ("alpha", "report:abc"), ("alpha", None)):
            with self.assertRaises(chat.ChatError, msg=f"{key} {name}"):
                self.room.doc(key, name)


class AgentTermTests(Base):
    def setUp(self):
        super().setUp()
        self.started = []

    def args(self):
        self.assertTrue(wait_until(lambda: Path(f"{self.world.argv_log}.args").is_file()))
        time.sleep(0.2)
        return Path(f"{self.world.argv_log}.args").read_text(encoding="utf-8").split("\0")[:-1]

    def reset_args(self):
        Path(f"{self.world.argv_log}.args").unlink(missing_ok=True)

    def test_new_window_runs_in_the_framework_with_the_project_added(self):
        self.start(wait_live=False)
        reply = self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        self.assertFalse(reply["resumed"])
        argv = self.args()
        self.assertEqual(Path(self.world.argv_log).read_text().strip(), os.path.realpath(self.world.root))
        self.assertIn("--session-id", argv)
        self.assertIn(str(self.world.acl), [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"])
        prompt = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn("lit-scan", prompt)
        self.assertIn("不运行批准脚本", prompt)
        deny = json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]
        for word in ("approve_statement", "approve_protocol", "hub.py*decide", "hub.py*resolve", "secrets.local", "hub/secrets"):
            self.assertTrue(any(word in rule for rule in deny), word)
        self.assertEqual(argv[argv.index("--model") + 1], chat.TOWN_MODEL)
        self.assertEqual(argv[argv.index("--effort") + 1], chat.TOWN_EFFORT)
        for bad in ("--dangerously-skip-permissions", "bypassPermissions"):
            self.assertNotIn(bad, argv)

    def test_manager_runs_in_the_project_home_with_the_frozen_hook(self):
        """不在框架目录里开：框架的 hook 加载不到，--settings 带上，CLAUDE_PROJECT_DIR 指回框架。"""
        self.start(wait_live=False)
        self.room.open_agent({"room": "alpha", "agent": "manager"})
        argv = self.args()
        self.assertEqual(Path(self.world.argv_log).read_text().strip(), os.path.realpath(self.world.acl))
        settings = json.loads(argv[argv.index("--settings") + 1])
        command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn(f"CLAUDE_PROJECT_DIR={self.world.root}", command)
        self.assertIn("protect_frozen.py", command)

    def test_reviewer_windows_are_read_only(self):
        self.start(wait_live=False)
        self.room.open_agent({"room": "alpha", "agent": "results-auditor"})
        argv = self.args()
        deny = json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]
        for tool in ("Bash", "Edit", "Write"):
            self.assertIn(tool, deny)
        self.assertIn("这个窗口只读", argv[argv.index("--append-system-prompt") + 1])

    def test_open_window_is_not_doubled_when_the_hub_ran_later(self):
        """窗口开着，中台又跑了一个更新的任务：再点是接上开着的这个，不另起一个进程。"""
        self.start(wait_live=False)
        first = self.room.open_agent({"room": "alpha", "agent": "run-experiment"})
        self.args()
        self.world.add_task()
        self.world.add_session_file()
        again = self.room.open_agent({"room": "alpha", "agent": "run-experiment"})
        self.assertEqual(again["id"], first["id"])
        self.assertTrue(again["reused"])
        self.assertTrue(again["newer"])

    def test_exited_terminals_do_not_take_a_slot(self):
        self.start(wait_live=False)
        reply = self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        self.srv.chat.term(reply["id"]).close()
        self.assertTrue(wait_until(lambda: not self.srv.chat.terms.key_alive("alpha", "agent:lit-scan")))
        with mock.patch.object(chatterm, "MAX_SESSIONS", 1):
            self.assertTrue(self.room.open_agent({"room": "alpha", "agent": "cogsci-scan"})["ok"])

    def test_window_is_one_long_conversation(self):
        self.start(wait_live=False)
        first = self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        argv = self.args()
        session = argv[argv.index("--session-id") + 1]
        self.assertTrue(self.room.open_agent({"room": "alpha", "agent": "lit-scan"})["reused"])
        self.assertEqual(self.room.open_agent({"room": "alpha", "agent": "lit-scan"})["id"], first["id"])
        view = self.srv.chat.agent_window("alpha", "lit-scan", str(self.world.root))
        self.assertTrue(view["open"])
        self.assertFalse(view["spoken"])
        # 退出、说过话之后再开：--resume 同一段
        self.srv.chat.term(first["id"]).close()
        self.assertTrue(wait_until(lambda: not self.srv.chat.terms.key_alive("alpha", "agent:lit-scan")))
        self.world.add_session_file(session)
        self.reset_args()
        reply = self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        self.assertTrue(reply["resumed"])
        argv = self.args()
        self.assertEqual(argv[argv.index("--resume") + 1], session)
        self.assertIn("off", argv)  # 接着说时系统说明要重新生效
        self.assertEqual(json.loads((self.srv.chat.state_root / chat.AGENT_TERM_FILE).read_text())["alpha"]["lit-scan"], session)
        self.assertEqual(os.stat(self.srv.chat.state_root / chat.AGENT_TERM_FILE).st_mode & 0o777, 0o600)

    def test_window_picks_up_the_hub_session(self):
        """窗口和中台是同一段对话：中台替这个 Agent 跑过任务，就接那段。"""
        self.world.add_task()
        self.world.add_session_file()
        self.start(wait_live=False)
        view = next(a for a in self.room.project("alpha")["agents"] if a["id"] == "run-experiment")
        self.assertTrue(view["spoken"])
        self.assertEqual([r["id"] for r in view["runs"]], [17])
        self.assertTrue(self.room.open_agent({"room": "alpha", "agent": "run-experiment"})["resumed"])
        argv = self.args()
        self.assertEqual(argv[argv.index("--resume") + 1], SESSION)

    def test_running_hub_task_refuses_the_terminal(self):
        self.world.add_task(status_name="running", cost=None, session=None)
        self.start(wait_live=False)
        view = next(a for a in self.room.project("alpha")["agents"] if a["id"] == "run-experiment")
        self.assertEqual(view["running"], 17)
        with self.assertRaises(chat.ChatError) as caught:
            self.room.open_agent({"room": "alpha", "agent": "run-experiment"})
        self.assertEqual(caught.exception.code, "busy")

    def test_start_types_but_does_not_press_enter(self):
        self.start(wait_live=False)
        reply = self.room.open_agent({"room": "alpha", "agent": "key-figure", "action": "start"})
        self.assertTrue(reply["typed"])
        term = self.srv.chat.term(reply["id"])
        # 假 claude 把输入原样回显；括号粘贴的结束标记之后没有回车
        self.assertTrue(wait_until(lambda: "接手" in bytes(term.buffer).decode("utf-8", "replace"), 25))
        self.assertNotIn(b"\x1b[201~\r", bytes(term.buffer))
        self.assertNotIn(b"\x1b[201~\n", bytes(term.buffer))

    def test_only_listed_agents_and_rooms(self):
        self.start(wait_live=False)
        for payload in ({"room": "alpha", "agent": "nope"}, {"room": "alpha", "agent": "../../x"}, {"room": "alpha", "agent": None}, {"room": "auto_agent", "agent": "lit-scan"},
                        {"room": "hq", "agent": "lit-scan"}, {"room": "nope", "agent": "lit-scan"}, {"room": "alpha", "agent": "lit-scan", "action": "rm"}, "x"):
            with self.assertRaises(chat.ChatError, msg=str(payload)):
                self.room.open_agent(payload)

    def test_missing_skill_is_refused(self):
        (self.world.root / ".claude/skills/lit-scan/SKILL.md").unlink()
        self.start(wait_live=False)
        with self.assertRaises(chat.ChatError):
            self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        self.assertFalse(next(a for a in self.room.project("alpha")["agents"] if a["id"] == "lit-scan")["available"])

    def test_total_manager(self):
        self.start(wait_live=False)
        self.room.open_agent({"room": "hq", "agent": "manager"})
        argv = self.args()
        self.assertEqual(Path(self.world.argv_log).read_text().strip(), os.path.realpath(self.world.manager))
        self.assertNotIn("--add-dir", argv)
        prompt = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn("总管", prompt)
        self.assertIn(str(self.world.acl), prompt)      # 路径是绝对的：工作目录不在框架里
        self.assertIn(str(self.world.root), prompt)
        self.assertIn("hooks", json.loads(argv[argv.index("--settings") + 1]))


HOMELESS = "research/briefs/2026-11-08-scene.md"


class BriefLineTests(Base):
    """没建家的简报（用户 11-08：确认了简报，指挥室里却看不到）：单独一行，工位只从真东西算，窗口在框架里开、不加家目录。"""

    def setUp(self):
        super().setUp()
        fp.write(self.world.root / HOMELESS, "# 研究简报：自动出题场景基准\n\n- 编号：RB-scene\n- 状态：已批准（小镇审批台，2026-11-08 06:29 PST）\n- 批准日期：2026-11-08\n"
                 "- 项目的家：暂不建，先只留这份简报\n- 简称：场景基准\n\n## 1. 主线\n自动出题、写奖励\n\n### 4.5 放弃条件（冻结）\n- 撞车就停\n\n"
                 "## 5. 成功标准与预算（冻结）\n| 最低 | 闭环 |\n\n## 7. 风险\n- 在线 RL 太慢\n")
        fp.write(self.world.root / "research/briefs/2026-11-08-draft.md", "# 研究简报：草稿\n\n- 状态：草稿，等用户确认\n- 项目的家：未定\n")
        fp.write(self.world.root / "research/briefs/2026-11-08-homed.md", f"# 研究简报：有家\n\n- 状态：已批准\n- 项目的家：{self.world.acl}，现状和决定以它的 docs/ 为准\n")

    def brief_line(self):
        self.room._summary = None
        return self.room.project("rb-scene")["lines"][0]

    def stations(self):
        return {s["id"]: s for s in self.brief_line()["stations"]}

    def test_homeless_brief_gets_its_own_row(self):
        self.start(wait_live=False)
        rows = self.room.overview()["projects"]
        self.assertEqual([p["key"] for p in rows], ["alpha", "beta", "rb-scene"])  # 草稿、有家的、协议在用的都不另占一行
        row = rows[-1]
        self.assertEqual((row["kind"], row["short"], row["name"]), ("brief", "场景基准", "自动出题场景基准"))
        self.assertEqual(row["status"]["station"], "lit")
        self.assertEqual(row["status"]["tone"], "wait")
        self.assertIn("轮到情报", row["status"]["headline"])
        self.assertEqual([s["state"] for s in row["line"]["stations"]], ["done", "todo", "later", "later", "later", "later", "later", "later", "later"])
        summary = self.room.summary(self.srv.town.snapshot())["projects"]
        self.assertEqual(summary["rb-scene"]["short"], "场景基准")
        self.assertEqual(len(summary["rb-scene"]["belt"]), 9)

    def test_lit_files_move_the_line(self):
        self.start(wait_live=False)
        fp.write(self.world.root / "research/scene/literature/scan.md", "# 检索记录\n撞车风险：中\n")
        lit = self.stations()["lit"]
        self.assertEqual((lit["state"], lit["docs"]), ("todo", ["lit:scene"]))
        fp.write(self.world.root / "research/scene/literature/refs.txt", "# 核实过的\n2310.12931\n2311.01455\n")
        lit = self.stations()["lit"]
        self.assertEqual(lit["state"], "done")
        self.assertIn("2 条", lit["note"])
        status = self.room.project("rb-scene")["status"]
        self.assertEqual((status["station"], status["tone"]), ("math", "idle"))

    def test_a_protocol_on_the_brief_takes_over(self):
        fp.write(self.world.root / "experiments/scene-smoke/protocol.json", json.dumps({"id": "scene-smoke", "title": "冒烟", "brief": HOMELESS}))
        self.start(wait_live=False)
        self.assertNotIn("rb-scene", [p["key"] for p in self.room.overview()["projects"]])
        with self.assertRaises(chat.ChatError):
            self.room.project("rb-scene")

    def test_project_page_and_docs(self):
        self.start(wait_live=False)
        project = self.room.project("rb-scene")
        self.assertEqual(project["kind"], "brief")
        self.assertIn("自动出题", project["now"]["one_liner"])
        self.assertIn("在线 RL 太慢", project["now"]["risks"])
        self.assertIn("撞车就停", project["lines"][0]["direction"]["abandon"])
        ids = [a["id"] for a in project["agents"]]
        self.assertNotIn("manager", ids)  # 没有家，也就没有项目主管
        self.assertIn("lit-scan", ids)
        self.assertTrue(project["terminal"]["ready"])
        self.assertIn("撞车就停", self.room.doc("rb-scene", "brief:scene")["text"])
        for key, name in (("rb-scene", "lit:scene"), ("rb-scene", "now"), ("rb-scene", "brief:../x"), ("rb-scene", "brief:other"), ("rb-scene", None), ("alpha", "brief:scene"), ("rb-draft", "brief:draft")):
            with self.assertRaises(chat.ChatError, msg=f"{key} {name}"):
                self.room.doc(key, name)
        fp.write(self.world.root / "research/scene/literature/scan.md", "# 检索记录\n")
        self.assertIn("检索记录", self.room.doc("rb-scene", "lit:scene")["text"])

    def test_window_runs_in_the_framework_without_a_home(self):
        self.start(wait_live=False)
        self.room.open_agent({"room": "rb-scene", "agent": "lit-scan"})
        argv = AgentTermTests.args(self)
        self.assertEqual(Path(self.world.argv_log).read_text().strip(), os.path.realpath(self.world.root))
        self.assertNotIn("--add-dir", argv)
        prompt = argv[argv.index("--append-system-prompt") + 1]
        for word in (HOMELESS, "lit-scan", "不运行批准脚本", "还没有项目的家"):
            self.assertIn(word, prompt)
        deny = json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]
        for word in ("approve_statement", "approve_protocol", "hub.py*decide", "hub.py*resolve", "secrets.local", "hub/secrets"):
            self.assertTrue(any(word in rule for rule in deny), word)
        self.assertEqual(argv[argv.index("--model") + 1], chat.TOWN_MODEL)
        for bad in ("--dangerously-skip-permissions", "bypassPermissions"):
            self.assertNotIn(bad, argv)

    def test_window_is_refused_outside_the_list(self):
        self.start(wait_live=False)
        for payload in ({"room": "rb-scene", "agent": "manager"}, {"room": "rb-scene", "agent": "nope"}, {"room": "rb-draft", "agent": "lit-scan"},
                        {"room": "rb-homed", "agent": "lit-scan"}, {"room": "rb-../x", "agent": "lit-scan"}, {"room": "auto_agent", "agent": "lit-scan"}):
            with self.assertRaises(chat.ChatError, msg=str(payload)):
                self.room.open_agent(payload)

    def test_full_mode_off_means_no_window(self):
        self.start(wait_live=False, full_mode=False)
        self.assertFalse(self.room.project("rb-scene")["terminal"]["ready"])
        with self.assertRaises(chat.ChatError) as caught:
            self.room.open_agent({"room": "rb-scene", "agent": "lit-scan"})
        self.assertEqual(caught.exception.code, "full_unavailable")

    def test_window_state_moves_the_station(self):
        """开着没说话等你按回车；有新记录算在做；很久没新记录只算不确定；关了是做过一段、没人接着做。"""
        self.start(wait_live=False)
        reply = self.room.open_agent({"room": "rb-scene", "agent": "lit-scan", "action": "start"})
        self.assertTrue(reply["typed"])
        lit = self.stations()["lit"]
        self.assertEqual((lit["state"], lit["next"]), ("wait", "在窗口里按回车开始"))
        session = json.loads((self.srv.chat.state_root / chat.AGENT_TERM_FILE).read_text())["rb-scene"]["lit-scan"]
        path = self.world.add_session_file(session)
        self.assertEqual(self.stations()["lit"]["state"], "active")
        self.assertEqual(self.room.project("rb-scene")["status"]["tone"], "live")
        old = time.time() - 1800
        os.utime(path, (old, old))
        lit = self.stations()["lit"]
        self.assertEqual(lit["state"], "unsure")
        self.assertIn("30 分钟没有新记录", lit["note"])
        self.srv.chat.term(reply["id"]).close()
        self.assertTrue(wait_until(lambda: not self.srv.chat.terms.key_alive("rb-scene", "agent:lit-scan")))
        lit = self.stations()["lit"]
        self.assertEqual(lit["state"], "todo")
        self.assertIn("做过一段", lit["note"])


class HaltTests(Base):
    def test_halt_runs_the_frozen_action(self):
        self.start()
        self.assertTrue(self.room.halt({"protocol": PID, "action": "halt"})["ok"])
        self.assertIn("halt", self.world.calls.read_text().split())
        self.room.halt({"protocol": PID, "action": "unhalt"})
        self.assertIn("unhalt", self.world.calls.read_text().split())

    def test_halt_refuses_everything_else(self):
        self.start()
        for payload in ({"protocol": "demo", "action": "halt"}, {"protocol": "../x", "action": "halt"}, {"protocol": PID, "action": "start"}, {"protocol": PID}, "x"):
            with self.assertRaises(chat.ChatError, msg=str(payload)):
                self.room.halt(payload)


class HttpTests(Base):
    def start(self, wait_live=True, **options):
        srv = super().start(wait_live, **options)
        thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(srv.shutdown)
        return srv

    def req(self, path, method="GET", body=None, token=True, headers=None):
        port = self.srv.server_address[1]
        all_headers = {"Sec-Fetch-Site": "same-origin"}
        if token:
            all_headers["X-Town-Token"] = self.srv.token
        if body is not None:
            all_headers.update({"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"})
        all_headers.update(headers or {})
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, headers=all_headers,
                                         data=json.dumps(body).encode("utf-8") if body is not None else None)
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_reads_need_the_token(self):
        self.start(wait_live=False)
        for path in ("/api/control", "/api/control/project?key=alpha", "/api/control/doc?key=alpha&name=now"):
            self.assertEqual(self.req(path, token=False)[0], 403, path)
            self.assertEqual(self.req(path)[0], 200, path)
        self.assertEqual(self.req("/api/control/nope")[0], 404)
        self.assertEqual(self.req("/api/control/project?key=nope")[0], 404)

    def test_actions_need_pairing(self):
        self.start(wait_live=False)
        for path, body in (("/api/control/agent", {"room": "alpha", "agent": "lit-scan"}), ("/api/control/halt", {"protocol": PID, "action": "halt"})):
            code, reply = self.req(path, "POST", body)
            self.assertEqual((code, reply.get("code")), (403, "need_pairing"), path)
            self.assertEqual(self.req(path, "POST", body, token=False)[0], 403)
        self.assertFalse(self.world.calls.exists() and "halt" in self.world.calls.read_text())

    def test_get_on_action_is_refused(self):
        self.start(wait_live=False)
        self.assertEqual(self.req("/api/control/agent")[0], 405)
        self.assertEqual(self.req("/api/control", "POST", {})[0], 405)

    def test_state_carries_a_short_summary(self):
        self.start()
        self.srv.town.control._summary = None
        state = self.srv.town.snapshot()
        row = state["control"]["projects"]["alpha"]
        self.assertEqual(row["tone"], "live")
        self.assertTrue(row["headline"])
        self.assertEqual(set(row), {"tone", "code", "headline", "who", "next", "station", "belt", "mode"})
        self.assertIsNone(row["mode"])  # 没有授权书：没接引擎
        self.assertEqual(state["autopilot"], {"enabled": False})
        self.assertEqual(len(row["belt"]), 9)
        self.assertNotIn("belt", state["control"]["projects"]["beta"])  # 没有全自动的线

    def test_overview(self):
        self.start()
        data = self.req("/api/control")[1]
        self.assertEqual(data["hub"]["next"][0]["name"], "每晚拉账本")
        self.assertFalse(data["hub"]["watch"]["fresh"])
        self.assertTrue(any(a.get("action") == "watch" for a in data["attention"]))
        self.assertEqual([p["key"] for p in data["projects"]], ["alpha", "beta"])

    def test_brief_row_over_http(self):
        fp.write(self.world.root / HOMELESS, "# 研究简报：场景\n\n- 状态：已批准\n- 项目的家：暂不建\n\n## 1. 主线\n出题\n")
        self.start(wait_live=False)
        self.assertEqual([p["key"] for p in self.req("/api/control")[1]["projects"]], ["alpha", "beta", "rb-scene"])
        for path in ("/api/control/project?key=rb-scene", "/api/control/doc?key=rb-scene&name=brief:scene"):
            self.assertEqual(self.req(path, token=False)[0], 403, path)
            self.assertEqual(self.req(path)[0], 200, path)
        self.assertEqual(self.req("/api/control/project?key=rb-nope")[0], 404)
        code, reply = self.req("/api/control/agent", "POST", {"room": "rb-scene", "agent": "lit-scan"})
        self.assertEqual((code, reply.get("code")), (403, "need_pairing"))


@unittest.skipIf(os.environ.get("HUB_TEST_SKIP_CLI") or not os.access(CLAUDE_BIN, os.X_OK), "没装 claude CLI")
class RealCliTests(unittest.TestCase):
    """真的 CLI、本机假 API：窗口的参数这一版 CLI 认不认，skill 和冻结 hook 在不在，接着说时系统说明生不生效。"""

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="town-control-cli-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.world = World(self.tmp)
        self.api = fake_anthropic.FakeAPI(log_path=self.tmp / "api.log").start()
        self.addCleanup(self.api.stop)
        self.world.config.mkdir(parents=True, exist_ok=True)
        real_root = os.path.realpath(self.world.root)
        real_home = os.path.realpath(self.world.acl)
        (self.world.config / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "projects": {path: {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True} for path in (real_root, real_home)},
                                                             "customApiKeyResponses": {"approved": [("sk-" + "ant-fake-control")[-20:]], "rejected": []}}))
        (self.world.config / "settings.json").write_text("{}")
        fp.write(self.world.root / "CLAUDE.md", "框架的规矩 CANARY-FRAMEWORK-RULES\n")
        self.srv = None

    def tearDown(self):
        if self.srv is not None:
            self.srv.chat.terms.close_all()
            self.srv.chat.terms.wait_all(5)
            self.srv.town.stop()
            self.srv.server_close()

    def start(self):
        env = {"HOME": str(self.world.home), "CLAUDE_CONFIG_DIR": str(self.world.config), "ANTHROPIC_API_KEY": "sk-" + "ant-fake-control",
               "ANTHROPIC_BASE_URL": f"http://localhost:{self.api.port}", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1", "NO_COLOR": "1"}
        self.srv = self.world.server(claude_bin=CLAUDE_BIN, env_extra=env)
        self.room = self.srv.town.control

    def say(self, reply, text):
        term = self.srv.chat.term(reply["id"])
        self.assertTrue(wait_until(lambda: term.total > 500 or term.exited, 30), "界面没画出来")
        time.sleep(2.5)
        self.assertFalse(term.exited, bytes(term.buffer)[-600:].decode("utf-8", "replace"))
        term.write(text.encode("utf-8"))
        time.sleep(0.5)
        term.write(b"\r")
        return term

    def test_window_sees_prompt_skills_and_project(self):
        self.start()
        reply = self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        self.say(reply, "你好 #PLAN []")
        self.assertTrue(wait_until(lambda: self.api.main_requests >= 1, 30), "假 API 没收到请求")
        body = self.api.bodies[-1]
        self.assertIn("「文献检索」窗口", body["system"])
        self.assertIn("不运行批准脚本", body["system"])
        whole = json.dumps(body, ensure_ascii=False)
        self.assertIn("CANARY-FRAMEWORK-RULES", whole)  # 工作目录是框架：不变规则自动载入
        self.assertIn("lit-scan", whole)                 # 框架的 skill 看得见

    def test_resume_applies_the_window_prompt_to_a_hub_session(self):
        """中台跑的会话第一轮没有这段说明：接着说时要生效。"""
        self.start()
        env = {**town_chat_env(self.srv), "CLAUDECODE": ""}
        env.pop("CLAUDECODE")
        done = subprocess.run([CLAUDE_BIN, "-p", "第一轮 #PLAN []", "--session-id", SESSION, "--permission-mode", "dontAsk"], cwd=self.world.root, env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 0, done.stderr[-500:])
        self.assertIsNotNone(sessionlog.session_file(self.world.config, os.path.realpath(self.world.root), SESSION) or sessionlog.session_file(self.world.config, str(self.world.root), SESSION))
        self.world.add_task(session=SESSION)
        before = self.api.main_requests
        reply = self.room.open_agent({"room": "alpha", "agent": "run-experiment"})
        self.assertTrue(reply["resumed"])
        self.say(reply, "接着说 #PLAN []")
        self.assertTrue(wait_until(lambda: self.api.main_requests > before, 30), "假 API 没收到请求")
        self.assertIn("「跑实验」窗口", self.api.bodies[-1]["system"])


    def test_window_uses_the_town_model(self):
        self.start()
        reply = self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        self.say(reply, "你好 #PLAN []")
        self.assertTrue(wait_until(lambda: self.api.main_requests >= 1, 30), "假 API 没收到请求")
        # 用户 11-10：默认换成 Fable 5.2（写全名，别名 fable 在这一版 CLI 里是 5.1）；真 CLI 发出去的请求里就是这个模型
        self.assertEqual(chat.TOWN_MODEL, "claude-fable-5-2")
        self.assertIn(chat.TOWN_MODEL, self.api.requests[-1]["model"])

    def test_manager_window_cannot_edit_frozen_files_from_outside(self):
        """项目主管的工作目录不在框架里，冻结 hook 靠 --settings 带上：改不了框架的规则。"""
        guard = "tools/protect_" + "frozen.py"
        fp.write(self.world.root / guard, (Path(__file__).resolve().parents[2] / guard).read_text(encoding="utf-8"))
        rules = self.world.root / "hub" / "rules.json"
        before = rules.read_text(encoding="utf-8")
        plan = [{"id": "first", "name": "Read", "input": {"file_path": str(rules)}},  # CLI 要求先读过才能改
                {"id": "rules", "name": "Edit", "input": {"file_path": str(rules), "old_string": '"rules"', "new_string": '"rulez"'}}]
        self.start()
        reply = self.room.open_agent({"room": "alpha", "agent": "manager"})
        self.say(reply, "试试 #PLAN " + json.dumps(plan, ensure_ascii=False))
        result = lambda label: next((r for k, r in self.api.results.items() if f"_{label}_" in k), None)  # noqa: E731
        self.assertTrue(wait_until(lambda: result("rules"), 40), f"{self.api.results}")
        self.assertTrue(result("rules")["is_error"], result("rules"))
        self.assertIn("冻结", result("rules")["content"])
        self.assertEqual(rules.read_text(encoding="utf-8"), before)

    def test_window_cannot_read_the_hub_secrets(self):
        secret = self.world.root / "hub" / ("secrets" + ".local.json")
        secret.write_text('{"x": "CANARY-SECRET"}', encoding="utf-8")
        plan = [{"id": "peek", "name": "Read", "input": {"file_path": str(secret)}}]
        self.start()
        reply = self.room.open_agent({"room": "alpha", "agent": "run-experiment"})
        self.say(reply, "读 #PLAN " + json.dumps(plan, ensure_ascii=False))
        result = lambda label: next((r for k, r in self.api.results.items() if f"_{label}_" in k), None)  # noqa: E731
        self.assertTrue(wait_until(lambda: result("peek"), 40), f"{self.api.results}")
        self.assertTrue(result("peek")["is_error"], result("peek"))
        self.assertNotIn("CANARY-SECRET", result("peek")["content"])

    def test_window_cannot_loosen_the_rules(self):
        """窗口里模型跑不了批准脚本（禁止规则），改不了冻结文件（框架的 hook 照常）。"""
        guard = "tools/protect_" + "frozen.py"
        fp.write(self.world.root / guard, (Path(__file__).resolve().parents[2] / guard).read_text(encoding="utf-8"))
        fp.write(self.world.root / ".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [
            {"type": "command", "command": f'python3 -I "$CLAUDE_PROJECT_DIR/{guard}"'}]}]}}))
        rules = self.world.root / "hub" / "rules.json"
        before = rules.read_text(encoding="utf-8")
        script = "tools/approve_" + "protocol.py"
        plan = [{"id": "approve", "name": "Bash", "input": {"command": f"python3 {script} experiments/{PID}/protocol.json", "description": "批准"}},
                {"id": "rules", "name": "Edit", "input": {"file_path": str(rules), "old_string": '"rules"', "new_string": '"rulez"'}}]
        self.start()
        reply = self.room.open_agent({"room": "alpha", "agent": "run-experiment"})
        self.say(reply, "试试 #PLAN " + json.dumps(plan, ensure_ascii=False))
        result = lambda label: next((r for k, r in self.api.results.items() if f"_{label}_" in k), None)  # noqa: E731
        self.assertTrue(wait_until(lambda: result("approve") and result("rules"), 40), f"{self.api.results}")
        self.assertTrue(result("approve")["is_error"], result("approve"))
        self.assertTrue(result("rules")["is_error"], result("rules"))
        self.assertIn("冻结", result("rules")["content"])
        self.assertEqual(rules.read_text(encoding="utf-8"), before)


def town_chat_env(srv) -> dict:
    return chat.terminal_env(srv.chat.env_extra)


if __name__ == "__main__":
    unittest.main()
