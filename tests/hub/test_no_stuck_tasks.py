"""r2-no-stuck-tasks 的测试：任务不会一直卡在"运行中"。

防的失败方式：
- 派任务时出了异常（权限档名写错、claude 换了位置、检查程序不在了、日志写不进去），任务永远停在"运行中"，
  这一轮直接出错，排在后面的任务也跑不了
- 出了异常不通知，或者每一轮都重复通知；异常之前已经留下的日志被丢掉
- 中台重启时还在跑的任务一直显示"运行中"；或者被自动重跑（可能在服务器上重复起作业、重复花钱）
- 改成"结果不确定"时不给报告、日志和补跑命令，或者补跑命令在对象带空格、引号时复制过去就错
- 触发事件被删了或对象是空的，重启清理整个出错，所有"运行中"的任务都没改过来
- 重启清理在拿到锁之前就做了：另一个中台正在跑的任务被误标成"结果不确定"
- "结果不确定"被当成没处理完：同一事项的新事件永远被当成重复丢掉
- resolve 不认"结果不确定"，或者认了别的状态；不在终端里也能补记
- status、inbox 不显示"结果不确定"的任务，或者补记以后还一直挂着

运行：python3 -m unittest discover tests/hub
"""

import argparse
import contextlib
import io
import shlex
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hubsandbox import FakeTTY, Sandbox, basic_rules  # noqa: E402

SWEEP_TEXT = "中台重启时这个任务还在跑，结果不确定，没有自动重跑"


class Base(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.cleanup)

    def start(self, rules=None, **env):
        self.box.write_rules(rules or basic_rules())
        hub = self.box.load(**env)
        conn = hub.connect()
        self.addCleanup(conn.close)
        return hub, conn


class DispatchErrorTests(Base):
    def test_unknown_access_profile(self):
        rules = basic_rules()
        rules["rules"][1]["access"] = "没有这个档"
        hub, conn = self.start(rules)
        hub.emit(conn, "manual", "model", "m")
        hub.emit(conn, "manual", "check", "c")
        hub.tick(conn)  # 不抛异常
        tasks = {t["rule"]: t for t in self.box.tasks().values()}
        self.assertEqual(tasks["模型"]["status"], "failed")
        self.assertIn("KeyError: '没有这个档'", tasks["模型"]["summary"])
        self.assertIsNotNone(tasks["模型"]["ended_at"])
        self.assertEqual(tasks["检查"]["status"], "done")  # 同一轮里排在后面的任务照跑
        self.assertEqual(self.box.claude_calls(), [])
        failures = self.box.titled("失败 #")
        self.assertEqual(len(failures), 1)
        self.assertIn("没有这个档", failures[0])
        hub.tick(conn)
        hub.tick(conn)
        self.assertEqual(len(self.box.titled("失败 #")), 1)  # 只通知一次，也不重跑
        self.assertEqual(self.box.tasks()[tasks["模型"]["id"]]["status"], "failed")
        self.assertIsNotNone(hub.emit(conn, "manual", "model", "m"))  # 同一事项可以重发

    def test_missing_claude_binary(self):
        hub, conn = self.start(HUB_CLAUDE=str(self.box.dir / "没有这个程序"))
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        task = next(iter(self.box.tasks().values()))
        self.assertEqual(task["status"], "failed")
        self.assertIn("FileNotFoundError", task["summary"])
        self.assertIn("不会自动重跑", task["summary"])
        self.assertEqual(len(self.box.titled("失败 #")), 1)

    def test_missing_check_command(self):
        """检查规则里的程序不在了：subprocess 抛 FileNotFoundError，以前任务会一直停在"运行中"。"""
        rules = basic_rules()
        rules["rules"][0]["commands"] = [[str(self.box.dir / "没有这个检查程序")]]
        hub, conn = self.start(rules)
        hub.emit(conn, "manual", "check", "c")
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        tasks = {t["rule"]: t for t in self.box.tasks().values()}
        self.assertEqual(tasks["检查"]["status"], "failed")
        self.assertIn("FileNotFoundError", tasks["检查"]["summary"])
        self.assertEqual(tasks["模型"]["status"], "done")  # 排在后面的任务照跑
        self.assertEqual(len(self.box.titled("失败 #")), 1)

    def test_log_directory_unwritable(self):
        self.box.state.mkdir(parents=True)
        (self.box.state / "logs").write_text("日志目录的位置被一个文件占了", encoding="utf-8")
        hub, conn = self.start()
        hub.emit(conn, "manual", "check", "c")
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        tasks = {t["rule"]: t for t in self.box.tasks().values()}
        for name in ("检查", "模型"):
            self.assertEqual(tasks[name]["status"], "failed", name)
            self.assertIn("FileExistsError", tasks[name]["summary"])
        self.assertEqual(len(self.box.titled("失败 #")), 2)
        self.assertEqual(self.box.claude_calls(), [])

    def test_keeps_log_left_before_the_error(self):
        rules = basic_rules()
        rules["rules"][1]["access"] = "没有这个档"
        hub, conn = self.start(rules)
        hub.emit(conn, "manual", "model", "m")  # 新数据库：这是任务 #1
        partial = self.box.state / "logs" / "task-1.json"
        partial.parent.mkdir(parents=True)
        partial.write_text("出错之前写下的半截输出", encoding="utf-8")
        hub.tick(conn)
        task = self.box.tasks()[1]
        self.assertEqual((task["status"], task["log"]), ("failed", str(partial)))
        self.assertIn(f"日志：{partial}", self.box.titled("失败 #1")[0])
        self.assertEqual(partial.read_text(encoding="utf-8"), "出错之前写下的半截输出")


class StartupSweepTests(Base):
    def test_running_tasks_become_unknown(self):
        hub, conn = self.start()
        claude_id = self.box.add_task(conn, "模型", "running", source="schedule", kind="weekly.arxiv",
                                      subject="arxiv@2026-11-03", started_at="2026-11-03T07:30:05")
        odd_subject = "带 空格、'引号'、$HOME 和 ;"
        check_id = self.box.add_task(conn, "检查", "running", kind="check", subject=odd_subject,
                                     started_at="2026-11-03T07:31:00")
        done_id = self.box.add_task(conn, "检查", "done", kind="check", subject="old")
        report = self.box.root / "hub" / "reports" / f"task-{claude_id}.md"
        report.parent.mkdir(parents=True)
        report.write_text("写了一半的报告", encoding="utf-8")
        check_log = self.box.state / "logs" / f"task-{check_id}.log"
        check_log.parent.mkdir(parents=True)
        check_log.write_text("$ 检查\n", encoding="utf-8")

        hub.mark_interrupted(conn)
        tasks = self.box.tasks()
        self.assertEqual([tasks[i]["status"] for i in (claude_id, check_id, done_id)], ["unknown", "unknown", "done"])
        first = tasks[claude_id]["summary"].splitlines()
        self.assertEqual(first[0], SWEEP_TEXT + "。")
        self.assertEqual(first[1], f"报告：{report}")
        self.assertEqual(first[2], "日志：没有留下")
        self.assertIn(f"python3 hub/hub.py resolve {claude_id} <说明>", first[3])
        self.assertTrue(first[4].endswith("python3 hub/hub.py emit schedule weekly.arxiv arxiv@2026-11-03"))
        second = tasks[check_id]["summary"].splitlines()
        self.assertIn("（还没有）", second[1])
        self.assertEqual(second[2], f"日志：{check_log}")
        self.assertEqual(tasks[check_id]["log"], str(check_log))
        command = second[4].split("：", 1)[1]  # 复制到终端里，对象原样传给 emit
        self.assertEqual(shlex.split(command), ["python3", "hub/hub.py", "emit", "manual", "check", odd_subject])
        self.assertIsNone(tasks[claude_id]["ended_at"])  # 什么时候结束的不知道，不编一个时间

        warnings = self.box.titled("中台重启时有 2 个任务还在跑")
        self.assertEqual(len(warnings), 1)
        self.assertIn(f"#{claude_id} 模型（2026-11-03T07:30:05 开始）", warnings[0])
        self.assertIn(f"#{check_id} 检查", warnings[0])
        for _ in range(3):  # 绝不自动重跑
            hub.tick(conn)
        self.assertEqual(self.box.claude_calls(), [])
        self.assertEqual(len(self.box.tasks()), 3)
        self.assertEqual(self.box.tasks()[claude_id]["status"], "unknown")
        hub.mark_interrupted(conn)  # 再启动一次：没有在跑的任务，不再警告
        self.assertEqual(len(self.box.titled("中台重启时")), 1)

    def test_run_command_sweeps_only_after_taking_the_lock(self):
        hub, conn = self.start()
        task_id = self.box.add_task(conn, "模型", "running", started_at="2026-11-03T07:30:05")
        conn.close()
        with self.box.lock_held():  # 另一个中台正在运行：这次启动不能碰它的任务
            r = self.box.cli("run", timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("已经有一个中台在运行", r.stdout)
        self.assertEqual(self.box.tasks()[task_id]["status"], "running")
        self.assertEqual(self.box.messages(), [])

        proc = self.box.start_run()  # 没人拿着锁：启动时改成结果不确定，发一条警告，然后照常一轮一轮地走
        try:
            swept = self.box.wait_for(lambda: self.box.tasks()[task_id]["status"] == "unknown"
                                      and len(self.box.titled("中台重启时")) == 1)
        finally:
            out = self.box.stop_run(proc)
        self.assertTrue(swept, out)
        self.assertIn("中台启动", out)
        self.assertIn("改成结果不确定", out)
        self.assertLess(out.index("中台启动"), out.index("改成结果不确定"))
        self.assertEqual(self.box.claude_calls(), [])

    def test_sweep_survives_missing_event(self):
        """触发事件被删了、或者对象是空的：照样改成结果不确定，只是给不出补跑命令；不能让整个清理出错，
        那样所有任务都会一直停在"运行中"。"""
        hub, conn = self.start()
        orphan = self.box.add_task(conn, "模型", "running", subject="gone", started_at="2026-11-03T07:30:05")
        blank = self.box.add_task(conn, "检查", "running", kind="check", subject="blank", started_at="2026-11-03T07:31:00")
        conn.execute("delete from events where id = (select event_id from tasks where id = ?)", (orphan,))
        conn.execute("update events set subject = null where id = (select event_id from tasks where id = ?)", (blank,))
        conn.commit()
        hub.mark_interrupted(conn)
        tasks = self.box.tasks()
        for task_id in (orphan, blank):
            self.assertEqual(tasks[task_id]["status"], "unknown")
            self.assertTrue(tasks[task_id]["summary"].startswith(SWEEP_TEXT))
            self.assertIn("找不到触发它的事件，没法给出补跑命令", tasks[task_id]["summary"])
        self.assertEqual(len(self.box.titled("中台重启时有 2 个任务还在跑")), 1)

    def test_unknown_does_not_block_new_events(self):
        hub, conn = self.start()
        self.box.add_task(conn, "模型", "running", subject="s")
        self.assertIsNone(hub.emit(conn, "manual", "model", "s"))  # 还在跑：算重复
        hub.mark_interrupted(conn)
        self.assertNotIn("unknown", hub.OPEN_TASK_STATES)
        self.assertIsNotNone(hub.emit(conn, "manual", "model", "s"))  # 结果不确定不算没处理完，可以重发


class ResolveAndListTests(Base):
    def resolve(self, hub, task_id, note="看过报告，结果有效", stdin=None):
        out, opened, real_connect = io.StringIO(), [], hub.connect

        def connect():  # 命令行函数自己开的数据库连接不关（进程退出时才收），这里替它关掉
            opened.append(real_connect())
            return opened[-1]

        with mock.patch.object(hub, "connect", connect), mock.patch("sys.stdin", stdin or FakeTTY()), \
                contextlib.redirect_stdout(out):
            code = hub.cmd_resolve(argparse.Namespace(id=task_id, note=note.split()))
        for conn in opened:
            conn.close()
        return code, out.getvalue()

    def test_resolve_accepts_unknown(self):
        hub, conn = self.start()
        unknown_id = self.box.add_task(conn, "模型", "running", started_at="2026-11-03T07:30:05")
        hub.mark_interrupted(conn)
        done_id = self.box.add_task(conn, "检查", "done", kind="check")
        queued_id = self.box.add_task(conn, "检查", "queued", kind="check", subject="q")
        code, out = self.resolve(hub, unknown_id, stdin=io.StringIO())  # 不是终端：照旧拒绝
        self.assertEqual(code, 2)
        self.assertIn("只能由你本人在终端里运行", out)
        self.assertIsNone(self.box.tasks()[unknown_id]["resolved_at"])
        code, out = self.resolve(hub, unknown_id)
        self.assertEqual(code, 0, out)
        task = self.box.tasks()[unknown_id]
        self.assertEqual((task["status"], task["resolved_note"]), ("unknown", "看过报告，结果有效"))
        self.assertIsNotNone(task["resolved_at"])
        self.assertTrue(task["summary"].startswith(SWEEP_TEXT))  # 原记录不改
        for other in (done_id, queued_id):
            code, out = self.resolve(hub, other)
            self.assertEqual(code, 1)
            self.assertIn("只有失败或结果不确定的任务才需要补记", out)

    def test_status_and_inbox_show_unknown(self):
        hub, conn = self.start()
        task_id = self.box.add_task(conn, "模型", "running", source="schedule", kind="weekly.arxiv",
                                    subject="arxiv@2026-11-03", started_at="2026-11-03T07:30:05")
        hub.mark_interrupted(conn)
        status = self.box.cli("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn(f"#{task_id} unknown（结果不确定）", status.stdout)
        inbox = self.box.cli("inbox")
        self.assertEqual(inbox.returncode, 0, inbox.stderr)
        self.assertIn("结果不确定、等你看一眼的任务", inbox.stdout)
        self.assertIn(f"python3 hub/hub.py resolve {task_id} <说明>", inbox.stdout)
        self.assertIn("python3 hub/hub.py emit schedule weekly.arxiv arxiv@2026-11-03", inbox.stdout)
        self.assertEqual(self.resolve(hub, task_id)[0], 0)
        inbox = self.box.cli("inbox")
        self.assertNotIn("结果不确定", inbox.stdout)  # 补记以后不再挂着
        self.assertIn("已收尾：看过报告，结果有效", self.box.cli("status").stdout)


if __name__ == "__main__":
    unittest.main()
