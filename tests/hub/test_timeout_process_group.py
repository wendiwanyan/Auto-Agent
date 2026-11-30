"""r3-timeout-process-group 的测试：超时停掉整组进程，超时任务的输出和花费照实记下。

防的失败方式：
- 超时只杀 claude 本身：它起的子进程（Bash、ssh、lake、leanchecker）还在跑，包括忽略 SIGTERM 的、
  像 claude 的 Bash 工具那样另开了会话和进程组的；claude 自己不理 SIGTERM 时也停不掉
- 不先 SIGTERM 就直接强杀（claude 来不及收拾它起的命令），或者 SIGTERM 以后不等、不补 SIGKILL
- 超时的任务什么记录都不留：输出要到结束才写；失败通知里的日志路径指向不存在的文件
- 超时任务的会话编号和已用 token 丢了；同一条消息分几行写时 token 被重复计算
- 花费不照实：没有最终结果却记了花费、记成 0，或者有最终结果却记成未知；最终结果之后模型又干了活，
  却把那个中间数当成最终花费
- costs、status 和花费提醒的合计里悄悄漏掉花费未知的任务；花费未知挡住了后面的任务（不许加新的花费上限）
- claude 正常退出以后，进程组里剩下的子进程没人管
- claude 给出最终结果以后因为后台进程迟迟不退出（真实 CLI 就是这样），中台一直等到超时、把做完的任务记成失败
- 检查任务超时同样只杀直接子进程；检查程序的输出到结束才写；[失败] 行不再进摘要
- 中台自己被停掉（launchctl kickstart -k 先发 SIGTERM，实测约 5 秒后强杀；关终端发 SIGHUP）：任务另开了会话，
  不会跟着停，变成没人管的孤儿继续花钱；或者中台清理得太慢，被强杀时还没发出 SIGKILL
- 中台正好在超时的 10 秒宽限里被停掉：claude 收到 SIGTERM 已经退了，再停一次时顺着它找不到子孙，
  第一次找到的另开会话、不理 SIGTERM 的孙进程被漏掉
- 中台重启时还在跑的模型任务：日志里的会话编号和 token 数没捞回来，花费没标成未知，或者被自动重跑
- 老格式（--output-format json 的一整个 JSON）认不出来；撞到会话额度认不出来（h6）
- 旧数据库没有新列时出错；已有的花费被改掉

RealCliTests 用真实安装的 claude CLI 和本机假 API（fakeapi.py，不调用模型、不联网）跑一遍正常结束和超时；
没装 claude 或者设了 HUB_TEST_SKIP_CLI 时跳过。
运行：python3 -m unittest discover tests/hub
"""

import contextlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakeapi import FakeAPI  # noqa: E402
from hubsandbox import Sandbox, basic_rules  # noqa: E402

CLAUDE_BIN = "/opt/homebrew/bin/claude"

# 孙进程：忽略 SIGTERM（收到时记下时间），setsid 时像 claude 的 Bash 工具那样另开会话和进程组
CHILD = r'''
import os, signal, sys, time
marker, kind = sys.argv[1], sys.argv[2]
if kind == "setsid":
    os.setsid()
signal.signal(signal.SIGTERM, lambda s, f: open(marker + ".term", "a").write(f"{time.time()}\n"))
with open(marker + ".tmp", "w") as fh:
    fh.write(str(os.getpid()))
os.rename(marker + ".tmp", marker)
while True:
    time.sleep(0.2)
'''

SPAWN = r'''
def spawn(here, kinds):
    pids = {}
    for i, kind in enumerate(kinds):
        marker = here / f"child-{i}"
        subprocess.Popen([sys.executable, "-c", CHILD, str(marker), kind], stdin=subprocess.DEVNULL)
        while not marker.exists():
            time.sleep(0.02)
        pids[f"child-{i}"] = int(marker.read_text())
    return pids
'''

FAKE_CLAUDE = r'''#!__PYTHON__
# 假的 claude：按同目录的 plan.json 写 stream-json、起孙进程、睡觉、退出。绝不调用模型
import json, os, signal, subprocess, sys, time
from pathlib import Path
CHILD = __CHILD__
__SPAWN__
here = Path(__file__).resolve().parent
plan = json.loads((here / "plan.json").read_text(encoding="utf-8"))
with open(here / "claude_argv.jsonl", "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
if plan.get("ignore_term"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
pids = {"claude": os.getpid(), **spawn(here, plan.get("children", []))}
(here / "pids.json").write_text(json.dumps(pids))
for line in plan.get("lines", []):
    sys.stdout.write((line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)) + "\n")
    sys.stdout.flush()
    time.sleep(plan.get("gap", 0))
sys.stderr.write(plan.get("stderr", ""))
sys.stderr.flush()
time.sleep(plan.get("sleep", 0))
sys.exit(plan.get("exit", 0))
'''

CHECK_SCRIPT = r'''
# 检查程序：按 check_plan.json 边跑边打印、起孙进程、睡觉、退出
import json, os, subprocess, sys, time
from pathlib import Path
CHILD = __CHILD__
__SPAWN__
here = Path(sys.argv[1])
plan = json.loads((here / "check_plan.json").read_text(encoding="utf-8"))
pids = {"check": os.getpid(), **spawn(here, plan.get("children", []))}
(here / "pids.json").write_text(json.dumps(pids))
for line in plan.get("lines", []):
    print(line, flush=True)
    time.sleep(plan.get("gap", 0))
time.sleep(plan.get("sleep", 0))
sys.exit(plan.get("exit", 0))
'''

GRANDCHILD_FOR_CLI = r'''
# 真实 CLI 的 Bash 工具运行它：另开会话、忽略 SIGTERM、记下 pid、一直睡
import os, signal, sys, time
os.setsid()
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open(sys.argv[1] + ".tmp", "w").write(str(os.getpid()))
os.rename(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(600)
'''


def fill(template: str) -> str:
    return template.replace("__CHILD__", repr(CHILD)).replace("__SPAWN__", SPAWN)


def init(session):
    return {"type": "system", "subtype": "init", "session_id": session, "tools": ["Read"]}


def assistant(session, msg_id, inp, out, cache_read=0, cache_write=0, text="在干活"):
    usage = {"input_tokens": inp, "output_tokens": out, "cache_creation_input_tokens": cache_write,
             "cache_read_input_tokens": cache_read}
    return {"type": "assistant", "session_id": session, "parent_tool_use_id": None,
            "message": {"id": msg_id, "type": "message", "role": "assistant",
                        "content": [{"type": "text", "text": text}], "usage": usage}}


def result(session, cost, summary="假 claude 做完了", is_error=False, text=None):
    report = json.dumps({"notify": False, "title": "假任务", "summary": summary}, ensure_ascii=False)
    return {"type": "result", "subtype": "error_during_execution" if is_error else "success", "is_error": is_error,
            "total_cost_usd": cost, "session_id": session, "result": text if text is not None else f"好了\n{report}"}


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def processes_mentioning(text: str) -> list:
    """命令行里带着 text（沙盒路径）的进程：用来确认什么都没剩下。"""
    out = subprocess.run(["/bin/ps", "-A", "-ww", "-o", "pid=,command="], capture_output=True, text=True).stdout
    return [line.strip()[:200] for line in out.splitlines() if text in line and "/bin/ps" not in line]


class Base(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.cleanup)
        self.addCleanup(self.kill_leftovers)  # 先于 cleanup 运行：测试失败时也不在机器上留下进程
        self.box.claude.write_text(fill(FAKE_CLAUDE).replace("__PYTHON__", sys.executable), encoding="utf-8")
        self.checkdir = self.box.dir / "check"
        self.checkdir.mkdir()
        self.check_script = self.box.dir / "check.py"
        self.check_script.write_text(fill(CHECK_SCRIPT), encoding="utf-8")

    def kill_leftovers(self):
        for path in self.box.dir.rglob("pids.json"):
            with contextlib.suppress(OSError, ValueError):
                for pid in json.loads(path.read_text()).values():
                    if alive(pid):
                        os.kill(pid, signal.SIGKILL)

    def start(self, plan=None, rules=None, **constants):
        """写好假 claude 的剧本和规则，载入中台；constants 改中台里的时间常数（只在这个测试里）。"""
        if plan is not None:
            (self.box.fakebin / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        self.box.write_rules(rules or basic_rules())
        hub = self.box.load()
        for name, value in constants.items():
            setattr(hub, name, value)
        conn = hub.connect()
        self.addCleanup(conn.close)
        return hub, conn

    def rules(self, model_minutes=1, check_minutes=1, check_plan=None, **extra):
        rules = basic_rules(**extra)
        rules["rules"][1]["timeout_min"] = model_minutes
        rules["rules"][0]["timeout_min"] = check_minutes
        if check_plan is not None:
            (self.checkdir / "check_plan.json").write_text(json.dumps(check_plan, ensure_ascii=False), encoding="utf-8")
            rules["rules"][0]["commands"] = [[sys.executable, str(self.check_script), str(self.checkdir)]]
        return rules

    def pids(self, where: Path) -> dict:
        return json.loads((where / "pids.json").read_text())

    def assert_all_dead(self, pids: dict):
        for name, pid in pids.items():
            self.assertTrue(self.box.wait_for(lambda: not alive(pid), timeout=5), f"{name}（pid {pid}）还活着")
        self.assertEqual(processes_mentioning(str(self.box.dir)), [])

    def task(self, task_id=1) -> dict:
        return self.box.tasks()[task_id]


class TimeoutTests(Base):
    def test_timeout_stops_the_whole_group(self):
        """要求里的那个场景：假 claude 边跑边写 stream-json，起两个忽略 SIGTERM 的孙进程（一个同组、一个另开会话），
        睡过时限。整组都停掉；先 SIGTERM，10 秒后 SIGKILL；日志在，会话编号和 token 捞回来了，花费记为未知。"""
        lines = [init("sess-timeout"), assistant("sess-timeout", "msg_1", 100, 7, cache_read=30),
                 assistant("sess-timeout", "msg_1", 100, 7, cache_read=30),  # 同一条消息的第二个内容块
                 assistant("sess-timeout", "msg_2", 50, 3, cache_write=4)]
        hub, conn = self.start({"children": ["same", "setsid"], "lines": lines, "sleep": 600},
                               self.rules(model_minutes=0.05))
        self.assertEqual(hub.KILL_GRACE_SECONDS, 10)
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        ended = time.time()
        pids = self.pids(self.box.fakebin)
        for pgid in (pids["claude"], pids["child-1"]):  # tick 返回时两个进程组都已经一个不剩
            with self.assertRaises(ProcessLookupError):
                os.killpg(pgid, 0)
        self.assert_all_dead(pids)
        terms = [float((self.box.fakebin / f"child-{i}.term").read_text().split()[0]) for i in (0, 1)]
        for term in terms:  # 两个孙进程都先收到了 SIGTERM，忍了 10 秒左右才被 SIGKILL
            self.assertGreaterEqual(ended - term, 9.5)
            self.assertLess(ended - term, 14)

        task = self.task()
        self.assertEqual(task["status"], "failed")
        self.assertTrue(task["summary"].startswith("超时：超过 0.05 分钟还没结束，已停掉它的整个进程组"), task["summary"])
        log = Path(task["log"])
        self.assertEqual(log.name, "task-1.jsonl")
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(),
                         [json.dumps(line, ensure_ascii=False) for line in lines])
        self.assertEqual(task["session_id"], "sess-timeout")
        self.assertEqual(json.loads(task["usage"]), {"input_tokens": 150, "output_tokens": 10,
                                                     "cache_creation_input_tokens": 4, "cache_read_input_tokens": 30})
        self.assertIn("已用 token（日志里逐条消息加起来，可能偏少）：输入 150，输出 10，缓存写入 4，缓存读取 30",
                      task["summary"])
        self.assertIsNone(task["cost_usd"])
        self.assertEqual(task["cost_status"], "unknown")
        notices = self.box.titled("失败 #1")
        self.assertEqual(len(notices), 1)
        self.assertIn("超时", notices[0])
        self.assertIn("花费未知：后端未报告可核实的美元金额", notices[0])
        self.assertIn(f"日志：{log}", notices[0])
        self.assertTrue(log.is_file())
        self.assertFalse((log.parent / "task-1.stderr.log").exists())  # 没有报错输出就不留空文件

    def test_stop_waits_until_nothing_is_left(self):
        """SIGKILL 以后要等到组里一个不剩才往下走（进程退得慢时也一样，比如卡在磁盘读写上）。
        真进程收到 SIGKILL 几乎立刻就没了，看不出等没等，所以这里把"组里还有没有进程"换成假的。"""
        hub, _ = self.start(rules=self.rules())
        sent, checks = [], []

        def fake_killpg(pgid, sig):
            sent.append(sig)

        def fake_alive(pgid):
            checks.append(len(sent))
            return len(checks) < 25  # 前 24 次检查组里都还有进程

        proc = types.SimpleNamespace(pid=4242, poll=lambda: 0)
        with mock.patch.object(hub, "task_groups", lambda p: {4242}), \
                mock.patch.object(hub, "group_alive", fake_alive), mock.patch.object(hub.os, "killpg", fake_killpg):
            hub.stop_task(proc, 0.5)
        self.assertEqual(sent, [signal.SIGTERM, signal.SIGKILL])
        self.assertGreater(checks.count(2), 10)  # 发完 SIGKILL 以后还一直在等
        self.assertFalse([m for m in self.box.logs if "还没退干净" in m])

    def test_claude_that_ignores_sigterm_is_killed(self):
        hub, conn = self.start({"ignore_term": True, "children": ["same"], "lines": [init("s")], "sleep": 600},
                               self.rules(model_minutes=0.03), KILL_GRACE_SECONDS=1)
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        self.assert_all_dead(self.pids(self.box.fakebin))
        self.assertTrue(self.task()["summary"].startswith("超时"))

    def test_result_followed_by_more_work_is_still_a_timeout(self):
        """最终结果之后模型又干活了（后台任务结束后又起了一轮）：那个结果里的花费不是最终的，不能记成 reported。"""
        lines = [init("s"), assistant("s", "m1", 10, 1), result("s", 0.3), assistant("s", "m2", 20, 2)]
        hub, conn = self.start({"lines": lines, "sleep": 600}, self.rules(model_minutes=0.03),
                               KILL_GRACE_SECONDS=1, RESULT_LINGER_SECONDS=1)
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        task = self.task()
        self.assertEqual(task["status"], "failed")
        self.assertTrue(task["summary"].startswith("超时"))
        self.assertIsNone(task["cost_usd"])
        self.assertEqual(task["cost_status"], "unknown")
        self.assertEqual(json.loads(task["usage"])["input_tokens"], 30)


class NormalRunTests(Base):
    def test_final_result_is_reported(self):
        lines = [init("sess-ok"), assistant("sess-ok", "m1", 12, 3), result("sess-ok", 0.42, summary="写好了报告")]
        hub, conn = self.start({"lines": lines}, self.rules())
        hub.emit(conn, "manual", "model", "m")
        started = time.time()
        hub.tick(conn)
        self.assertLess(time.time() - started, 8)  # 正常退出不用等 SIGTERM 的宽限
        task = self.task()
        self.assertEqual((task["status"], task["cost_usd"], task["cost_status"]), ("done", 0.42, "reported"))
        self.assertEqual(task["summary"], "写好了报告")
        self.assertEqual(task["session_id"], "sess-ok")
        self.assertEqual(json.loads(task["usage"])["output_tokens"], 3)
        self.assertEqual(Path(task["log"]).read_text(encoding="utf-8").count("\n"), 3)
        argv = json.loads(self.box.claude_calls()[0])
        self.assertEqual(argv[argv.index("--output-format") + 1], "stream-json")
        self.assertIn("--verbose", argv)
        self.assertIn("花费 0.42 美元", self.box.titled("完成 #1")[0])

    def test_final_result_without_a_cost_is_unknown(self):
        """最终结果里没有花费、或者花费不是数字：照样算完成，但花费记为未知，不当成 0。"""
        for i, cost in enumerate((None, "0.5", True), start=1):
            with self.subTest(cost=cost):
                line = result("s", 0)
                line.pop("total_cost_usd")
                if cost is not None:
                    line["total_cost_usd"] = cost
                hub, conn = self.start({"lines": [init("s"), line]}, self.rules())
                hub.emit(conn, "manual", "model", f"m{i}")
                hub.tick(conn)
                task = self.task(i)
                self.assertEqual((task["status"], task["cost_usd"], task["cost_status"]), ("done", None, "unknown"))

    def test_leftover_children_are_stopped_after_a_normal_exit(self):
        lines = [init("s"), result("s", 0.05)]
        hub, conn = self.start({"children": ["same"], "lines": lines}, self.rules(), KILL_GRACE_SECONDS=1)
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        self.assertEqual(self.task()["status"], "done")
        pids = self.pids(self.box.fakebin)
        self.assertTrue((self.box.fakebin / "child-0.term").exists())  # 先 SIGTERM，忍住了才 SIGKILL
        self.assert_all_dead(pids)

    def test_result_then_waiting_for_background_process(self):
        """真实 CLI 给出最终结果以后会一直等它起的后台进程（另开了会话）。中台等一会儿就停掉整组，任务照常算完成。"""
        lines = [init("s"), assistant("s", "m1", 10, 2), result("s", 0.2, summary="起了后台进程")]
        hub, conn = self.start({"children": ["setsid"], "lines": lines, "sleep": 600}, self.rules(model_minutes=0.2),
                               KILL_GRACE_SECONDS=1, RESULT_LINGER_SECONDS=2)
        hub.emit(conn, "manual", "model", "m")
        started = time.time()
        hub.tick(conn)
        self.assertLess(time.time() - started, 10)  # 不等到 12 秒的时限
        task = self.task()
        self.assertEqual((task["status"], task["cost_usd"], task["cost_status"]), ("done", 0.2, "reported"))
        self.assertTrue(task["summary"].startswith("起了后台进程\n（claude 给出结果以后一直没退出"), task["summary"])
        self.assert_all_dead(self.pids(self.box.fakebin))

    def test_exit_without_final_result(self):
        lines = [init("s"), assistant("s", "m1", 5, 1)]
        hub, conn = self.start({"lines": lines, "stderr": "Error: 连不上\n", "exit": 1}, self.rules())
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        task = self.task()
        self.assertEqual(task["status"], "failed")
        self.assertTrue(task["summary"].startswith("claude 没有给出最终结果（退出码 1）：Error: 连不上"), task["summary"])
        self.assertEqual((task["cost_usd"], task["cost_status"], task["session_id"]), (None, "unknown", "s"))
        stderr = Path(task["log"]).parent / "task-1.stderr.log"
        self.assertEqual(stderr.read_text(encoding="utf-8"), "Error: 连不上\n")

    def test_old_whole_json_output_still_works(self):
        whole = json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.07, "session_id": "old",
                            "result": '好了\n{"notify": false, "title": "t", "summary": "老格式"}'},
                           ensure_ascii=False, indent=2)
        hub, conn = self.start({"lines": [whole]}, self.rules())
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        task = self.task()
        self.assertEqual((task["status"], task["summary"], task["cost_usd"], task["cost_status"], task["session_id"]),
                         ("done", "老格式", 0.07, "reported", "old"))

    def test_usage_limit_is_still_recognized(self):
        text = "You've hit your session limit · resets 3:30am (America/Los_Angeles)"
        hub, conn = self.start({"lines": [init("s"), result("s", 1.5, is_error=True, text=text)], "exit": 1},
                               self.rules())
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        task = self.task()
        self.assertEqual((task["status"], task["cost_usd"], task["cost_status"]), ("failed", 1.5, "reported"))
        self.assertTrue(task["summary"].startswith(("撞到会话额度上限", "撞到额度上限")), task["summary"])
        self.assertIsNotNone(hub.kv_get(conn, "claude_limit_until"))


class ChecksTests(Base):
    def test_checks_timeout_stops_the_whole_tree(self):
        plan = {"children": ["same", "setsid"], "lines": ["进度 1/3", "[失败] 写到一半的检查"], "sleep": 600}
        hub, conn = self.start(rules=self.rules(check_minutes=0.03, check_plan=plan), KILL_GRACE_SECONDS=1)
        hub.emit(conn, "manual", "check", "c")
        hub.tick(conn)
        self.assert_all_dead(self.pids(self.checkdir))
        task = self.task()
        self.assertEqual(task["status"], "failed")
        self.assertIn("超时（超过 0.03 分钟，已停掉整个进程组）", task["summary"])
        log = Path(task["log"]).read_text(encoding="utf-8")
        self.assertIn("进度 1/3\n[失败] 写到一半的检查\n", log)  # 超时之前写下的输出还在
        self.assertIn("超时：超过 0.03 分钟，已停掉整个进程组", log)
        self.assertIsNone(task["cost_status"])  # 检查任务不调用模型，没有花费可言

    def test_checks_output_is_written_while_running(self):
        plan = {"lines": ["第一行", "第二行"], "gap": 3}
        self.box.write_rules(self.rules(check_plan=plan))
        self.assertEqual(self.box.cli("emit", "manual", "check", "c").returncode, 0)
        proc = subprocess.Popen([sys.executable, "-I", str(self.box.hub_file), "once"], cwd=self.box.root,
                                env={**os.environ, **self.box.env}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, stdin=subprocess.DEVNULL)
        log = self.box.state / "logs" / "task-1.log"
        try:
            seen_early = self.box.wait_for(lambda: log.is_file() and "第一行" in log.read_text(encoding="utf-8"),
                                           timeout=20)
            still_running = proc.poll() is None
            out, _ = proc.communicate(timeout=60)
        finally:
            if proc.poll() is None:
                proc.kill()
        self.assertTrue(seen_early and still_running, out)  # 程序还没跑完，第一行就已经在日志里了
        self.assertEqual(log.read_text(encoding="utf-8"),
                         f"$ {self.check_script} {self.checkdir}\n第一行\n第二行\n\n退出码 0\n\n")
        self.assertEqual(self.task()["status"], "done")

    def test_checks_leftover_after_exit_and_failure_lines(self):
        plan = {"children": ["same"], "lines": ["[失败] 审计没过", "别的输出"], "exit": 1}
        rules = self.rules(check_plan=plan)
        rules["rules"][0]["commands"].append([sys.executable, "-c", "print('第二项通过')"])
        hub, conn = self.start(rules=rules, KILL_GRACE_SECONDS=1)
        hub.emit(conn, "manual", "check", "c")
        hub.tick(conn)
        self.assert_all_dead(self.pids(self.checkdir))
        task = self.task()
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["summary"], f"1 项检查未通过：\n{self.check_script} {self.checkdir}：[失败] 审计没过")
        log = Path(task["log"]).read_text(encoding="utf-8")
        self.assertIn("[失败] 审计没过\n别的输出\n\n退出码 1\n\n$ -c print('第二项通过')\n第二项通过\n\n退出码 0\n", log)


class ShutdownTests(Base):
    """中台自己被停掉时（launchctl kickstart -k、bootout 发 SIGTERM，关终端发 SIGHUP），任务不能变成孤儿。"""

    def run_and_stop(self, sig, command="run"):
        lines = [init("sess-stop"), assistant("sess-stop", "m1", 40, 4)]
        (self.box.fakebin / "plan.json").write_text(json.dumps({"children": ["same", "setsid"], "lines": lines,
                                                                "sleep": 600}), encoding="utf-8")
        self.box.write_rules(self.rules(model_minutes=10))
        self.assertEqual(self.box.cli("emit", "manual", "model", "m").returncode, 0)
        proc = subprocess.Popen([sys.executable, "-I", str(self.box.hub_file), command], cwd=self.box.root,
                                env={**os.environ, **self.box.env}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, stdin=subprocess.DEVNULL)
        try:
            started = self.box.wait_for(lambda: (self.box.fakebin / "pids.json").exists()
                                        and "m1" in (self.box.state / "logs" / "task-1.jsonl").read_text(), timeout=30)
            self.assertTrue(started)
            pids = self.pids(self.box.fakebin)
            sent = time.time()
            proc.send_signal(sig)
            proc.wait(timeout=15)
            took = time.time() - sent
        finally:
            out = self.box.stop_run(proc)
        self.assertLess(took, 4.5, out)  # launchd 发 SIGTERM 以后约 5 秒就强杀中台：要在那之前发完 SIGKILL、退出
        self.assertEqual(proc.returncode, 128 + sig)
        self.assertIn("中台要退出或者出了错，先停掉正在跑的任务", out)
        self.assert_all_dead(pids)
        self.assertEqual(self.task()["status"], "running")  # 下次启动时由 r2 改成结果不确定
        return out

    def test_sigterm_stops_the_task_and_restart_marks_it_unknown(self):
        self.run_and_stop(signal.SIGTERM)
        proc = self.box.start_run()
        try:
            swept = self.box.wait_for(lambda: self.task()["status"] == "unknown", timeout=20)
        finally:
            out = self.box.stop_run(proc)
        self.assertTrue(swept, out)
        task = self.task()
        self.assertEqual((task["cost_status"], task["cost_usd"], task["session_id"]), ("unknown", None, "sess-stop"))
        self.assertEqual(json.loads(task["usage"])["input_tokens"], 40)
        self.assertEqual(task["summary"].splitlines()[-1], "已用 token（日志里逐条消息加起来，可能偏少）：输入 40，输出 4，缓存写入 0，缓存读取 0")
        self.assertEqual(len(self.box.claude_calls()), 1)  # 绝不自动重跑
        self.assertEqual(len(self.box.titled("中台重启时有 1 个任务还在跑")), 1)

    def test_sighup_stops_the_task(self):
        self.run_and_stop(signal.SIGHUP)

    def test_sigterm_during_once(self):
        self.run_and_stop(signal.SIGTERM, command="once")

    def test_sigterm_during_the_timeout_grace(self):
        """回归：超时以后中台正在等 SIGTERM 的宽限，这时它自己被停掉。claude 已经退了，顺着它找不到子孙；
        第一次停任务时找到的进程组（另开会话、不理 SIGTERM 的孙进程）照样要在中台退出前被 SIGKILL。"""
        plan = {"children": ["same", "setsid"], "lines": [init("s")], "sleep": 600}
        (self.box.fakebin / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.box.write_rules(self.rules(model_minutes=0.05))
        self.assertEqual(self.box.cli("emit", "manual", "model", "m").returncode, 0)
        proc = subprocess.Popen([sys.executable, "-I", str(self.box.hub_file), "once"], cwd=self.box.root,
                                env={**os.environ, **self.box.env}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, stdin=subprocess.DEVNULL)
        try:
            in_grace = self.box.wait_for(  # 两个孙进程都收到了超时的那次 SIGTERM：中台正在等宽限
                lambda: all((self.box.fakebin / f"child-{i}.term").exists() for i in (0, 1)), timeout=30)
            self.assertTrue(in_grace)
            pids = self.pids(self.box.fakebin)
            self.assertTrue(self.box.wait_for(lambda: not alive(pids["claude"]), timeout=5))  # claude 自己已经退了
            sent = time.time()
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=15)
            took = time.time() - sent
        finally:
            out = self.box.stop_run(proc)
        self.assertLess(took, 4.5, out)
        self.assertEqual(proc.returncode, 128 + signal.SIGTERM)
        self.assert_all_dead(pids)


class SweepTests(Base):
    def interrupted(self, hub, conn, rule, lines):
        task_id = self.box.add_task(conn, rule, "running", kind="model" if rule == "模型" else "check",
                                    started_at="2026-11-04T07:30:05")
        if lines is not None:
            path = self.box.state / "logs" / f"task-{task_id}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
        hub.mark_interrupted(conn)
        return self.box.tasks()[task_id]

    def test_interrupted_model_task_recovers_the_stream(self):
        hub, conn = self.start(rules=self.rules())
        task = self.interrupted(hub, conn, "模型", [init("sess-x"), assistant("sess-x", "m1", 9, 2)])
        self.assertEqual((task["status"], task["cost_status"], task["cost_usd"], task["session_id"]),
                         ("unknown", "unknown", None, "sess-x"))
        self.assertEqual(json.loads(task["usage"]), {"input_tokens": 9, "output_tokens": 2,
                                                     "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
        lines = task["summary"].splitlines()
        self.assertEqual(lines[0], "中台重启时这个任务还在跑，结果不确定，没有自动重跑。")  # r2 的五行原样在前
        self.assertEqual(len(lines), 6)
        self.assertTrue(lines[2].startswith("日志：") and lines[2].endswith("task-1.jsonl"))

    def test_interrupted_after_the_final_result_keeps_the_reported_cost(self):
        hub, conn = self.start(rules=self.rules())
        task = self.interrupted(hub, conn, "模型", [init("s"), result("s", 0.7)])
        self.assertEqual((task["cost_status"], task["cost_usd"]), ("reported", 0.7))

    def test_interrupted_model_task_without_log_and_checks_task(self):
        hub, conn = self.start(rules=self.rules())
        model = self.interrupted(hub, conn, "模型", None)  # 老版本中台起的：没有边跑边写的日志
        self.assertEqual((model["cost_status"], model["usage"]), ("unknown", None))
        check = self.interrupted(hub, conn, "检查", None)
        self.assertIsNone(check["cost_status"])


class CostReportTests(Base):
    def seed(self, conn):
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        old = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 10 * 86400))
        rows = [("模型", "done", now, now, 1.25, "reported", None),
                ("模型", "failed", now, now, None, "unknown", json.dumps({"input_tokens": 70, "output_tokens": 8})),
                ("模型", "unknown", now, None, None, "unknown", None),  # 中台重启时被打断：没有结束时间
                ("模型", "failed", old, old, None, "unknown", None),  # 10 天前：只算进最近 30 天
                ("检查", "done", now, now, None, None, None)]
        for rule, status, started, ended, cost, cost_status, usage in rows:
            conn.execute("insert into tasks (event_id, rule, status, created_at, started_at, ended_at, cost_usd, "
                         "cost_status, usage, summary) values (0, ?, ?, ?, ?, ?, ?, ?, ?, '摘要')",
                         (rule, status, started, started, ended, cost, cost_status, usage))
        conn.commit()

    def test_costs_and_status_count_unknown(self):
        hub, conn = self.start(rules=self.rules())
        self.seed(conn)
        costs = self.box.cli("costs")
        self.assertEqual(costs.returncode, 0, costs.stderr)
        self.assertIn("最近 24 小时：1.25 美元，1 个任务，另有 2 个任务花费未知", costs.stdout)
        self.assertIn("最近 7 天：1.25 美元，1 个任务，另有 2 个任务花费未知", costs.stdout)
        self.assertIn("最近 30 天：1.25 美元，1 个任务，另有 3 个任务花费未知", costs.stdout)
        self.assertIn("#2 模型", costs.stdout)
        self.assertIn("已用 token：输入 70，输出 8", costs.stdout)
        status = self.box.cli("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("最近 7 天花费 1.25 美元，另有 2 个任务花费未知", status.stdout)
        self.assertIn("#2 failed  模型  摘要  花费未知", status.stdout)
        self.assertIn("#1 done  模型  摘要  1.25 美元", status.stdout)

    def test_cost_alert_mentions_unknown_and_unknown_never_blocks(self):
        rules = self.rules(cost_alerts={"daily_usd": 1})
        hub, conn = self.start({"lines": [init("s"), result("s", 2.0)]}, rules)
        self.seed(conn)
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)  # 已经有花费未知的任务：照样起模型任务，不加任何新的花费上限
        self.assertEqual(len(self.box.claude_calls()), 1)
        alert = self.box.titled("花费提醒")
        self.assertEqual(len(alert), 1)
        self.assertIn("最近 24 小时累计花了 3.25 美元，超过提醒线 1 美元（另有 2 个任务花费未知，没算在内）", alert[0])
        argv = json.loads(self.box.claude_calls()[0])
        self.assertNotIn("--max-budget-usd", argv)  # budget_usd 是 null：仍然不设花费上限

    def test_old_database_gets_the_new_columns(self):
        """旧数据库：记了花费的补记 reported，数不改；以前超时的模型任务（没记花费、留着 .json 日志路径）补记 unknown，
        不再从合计里悄悄消失；检查任务和没跑起来的任务留空。"""
        self.box.state.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(self.box.state / "hub.db")) as old:
            old.executescript(
                "create table tasks (id integer primary key, event_id integer, rule text, status text, "
                "created_at text, started_at text, ended_at text, cost_usd real, summary text, notify integer, "
                "log text, session_id text);"
                "insert into tasks (rule, status, cost_usd, log) values "
                "('模型', 'done', 30.15, '/x/logs/task-1.json'), ('检查', 'done', null, '/x/logs/task-2.log'), "
                "('模型', 'failed', null, '/x/logs/task-3.json'), ('模型', 'skipped', null, null);")
        hub, conn = self.start(rules=self.rules())
        rows = self.box.tasks()
        self.assertEqual([(rows[i]["cost_usd"], rows[i]["cost_status"]) for i in (1, 2, 3, 4)],
                         [(30.15, "reported"), (None, None), (None, "unknown"), (None, None)])
        self.assertIn("usage", rows[1])
        conn.execute("update tasks set cost_status = 'unknown' where id = 2")
        conn.commit()
        hub.connect().close()  # 再连一次：不会重新补，也不改已有的
        self.assertEqual(self.box.tasks()[2]["cost_status"], "unknown")


class RealCliTests(Base):
    """真实安装的 claude CLI 由中台起：模型换成本机假 API（一次回一个写死的工具调用），不调用模型、不花钱、不联网；
    家目录、配置目录和密钥都是临时的假的。"""

    def setUp(self):
        super().setUp()
        if os.environ.get("HUB_TEST_SKIP_CLI") or not os.access(CLAUDE_BIN, os.X_OK):
            self.skipTest("没装 claude CLI，或者设了 HUB_TEST_SKIP_CLI")

    def env(self, port: int) -> dict:
        home = self.box.dir / "home"
        home.mkdir(exist_ok=True)
        dead = "http://127.0.0.1:9"
        return {"HOME": str(home), "USER": os.environ.get("USER", ""), "LANG": "en_US.UTF-8",
                "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                "CLAUDE_CONFIG_DIR": str(self.box.dir / "config"), "ANTHROPIC_API_KEY": "sk-ant-fake-hub-test",
                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1",
                "HTTPS_PROXY": dead, "HTTP_PROXY": dead, "https_proxy": dead, "http_proxy": dead,
                "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
                **self.box.env, "HUB_CLAUDE": CLAUDE_BIN}

    def run_hub(self, plan: list, minutes: float):
        rules = self.rules(model_minutes=minutes)
        rules["access"]["report"] = {"allow": ["Bash"]}
        self.box.write_rules(rules)
        with FakeAPI(plan) as api:
            env = self.env(api.port)
            for args in (["emit", "manual", "model", "m"], ["once"]):
                r = subprocess.run([sys.executable, "-I", str(self.box.hub_file), *args], cwd=self.box.root, env=env,
                                   capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        task = self.task()
        if api.count == 0:
            self.skipTest(f"这一版 claude CLI 和假 API 接不上，假 API 一个请求都没收到：{task['summary'][:300]}")
        return task, api

    def test_real_cli_normal_run(self):
        task, api = self.run_hub([], minutes=2)
        self.assertEqual((task["status"], task["cost_status"]), ("done", "reported"), task["summary"])
        self.assertGreater(task["cost_usd"], 0)  # CLI 按 token 数自己算的花费
        self.assertEqual(json.loads(task["usage"]), {"input_tokens": 10, "output_tokens": 5,
                                                     "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
        stream = [json.loads(line) for line in Path(task["log"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(stream[0]["type"], "system")
        self.assertEqual(stream[0]["session_id"], task["session_id"])
        self.assertEqual(stream[-1]["type"], "result")
        self.assertEqual(processes_mentioning(str(self.box.dir)), [])

    def test_real_cli_timeout_stops_bash_tool_processes(self):
        marker = self.box.dir / "grandchild"
        script = self.box.dir / "grand.py"
        script.write_text(GRANDCHILD_FOR_CLI, encoding="utf-8")
        plan = [{"id": "sleep", "name": "Bash", "input": {"command": f"{sys.executable} {script} {marker}",
                                                          "timeout": 600000}}]
        task, api = self.run_hub(plan, minutes=0.25)
        self.assertTrue(marker.exists(), "Bash 工具没把孙进程起起来")
        pid = int(marker.read_text())
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        self.assertTrue(self.box.wait_for(lambda: not alive(pid), timeout=5), "另开会话、忽略 SIGTERM 的孙进程还活着")
        self.assertEqual(processes_mentioning(str(self.box.dir)), [])
        self.assertEqual((task["status"], task["cost_status"], task["cost_usd"]), ("failed", "unknown", None))
        self.assertTrue(task["summary"].startswith("超时：超过 0.25 分钟"), task["summary"])
        self.assertEqual(json.loads(task["usage"])["input_tokens"], 10)
        text = Path(task["log"]).read_text(encoding="utf-8")
        self.assertIn('"tool_use"', text)
        self.assertIn(task["session_id"], text)


if __name__ == "__main__":
    unittest.main()
