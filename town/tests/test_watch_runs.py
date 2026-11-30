"""中台盯进度（补丁 hub/patches/watch-runs.patch、watch-runs-2.patch）：在临时目录里把补丁打到真的中台脚本的副本上，假 remote.sh，真跑。
补丁打上之前、之后这份测试都能过：已经打上的话，副本本来就是打好的。

运行：python3 -m unittest discover town/tests
"""

import datetime
import importlib.util
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "hub" / "patches" / "watch-runs.patch"
PATCH_2 = ROOT / "hub" / "patches" / "watch-runs-2.patch"
PID = "demo-exp"
HUB = "hub/" + "hub.py"
FETCH = "hub/" + "nightly_fetch.py"
GUARD = "tools/protect_" + "frozen.py"


def worker(job, card, alive, reason=None):
    return {"job": job, "card": card, "alive": alive, "lease_id": "l1", "state": "running" if alive else "exited", "finished": 1, "reason": reason,
            "started_at": "2026-11-07T00:00:00+08:00", "ended_at": None if alive else "2026-11-07T09:00:00+08:00"}


def status(done, workers, failed=0, minutes=600, stop=False, lease="l1"):
    return {"protocol": PID, "checked_at": "2026-11-07T04:00:00+08:00", "workers": workers,
            "lease": {"lease_id": lease, "expires_in_min": minutes, "valid": True}, "stop": {"protocol_stop": stop, "stop_all": False, "project_stop": False},
            "progress": {"total": 8, "done": done, "failed": failed, "claimed": done}, "yield": {"matches": 0}, "boot_changed": False}


TWO = [worker("t1", 2, True), worker("t2", 6, True)]


class StuckSampleTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("watch_runs_sample", ROOT / "hub/watch_runs.py")
        self.watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.watch)

    def test_historical_workers_cannot_inflate_current_threshold(self):
        current = status(3, TWO)
        current["checked_at"] = "2026-11-07T12:00:00+08:00"
        original = self.watch.stuck_limit(current, 3)
        old = dict(worker("old", 1, False), lease_id="old-lease", started_at="2026-01-01T00:00:00+08:00")
        current["workers"] = [old] + TWO
        actual = self.watch.stuck_limit(current, 3)
        self.assertEqual(actual, self.watch.STUCK_UNKNOWN_S)
        self.assertLessEqual(actual, original)

    def test_missing_batch_identity_uses_unknown_not_old_start(self):
        current = status(3, [{k: v for k, v in w.items() if k != "lease_id"} for w in TWO])
        current["checked_at"] = "2026-11-30T12:00:00+08:00"
        self.assertEqual(self.watch.stuck_limit(current, 3), self.watch.STUCK_UNKNOWN_S)

    def test_successes_from_old_lease_are_not_current_duration_samples(self):
        current = status(6, TWO)
        current["progress"]["claimed"] = 1
        self.assertEqual(self.watch.stuck_limit(current, 6), self.watch.STUCK_UNKNOWN_S)


class Sandbox:
    def __init__(self, base: Path):
        self.root = base
        for rel in (HUB, FETCH, GUARD):
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, target)
        if (ROOT / "hub/watch_runs.py").is_file():  # 真实目录里已经打上了第一个：新文件要从那边拿
            shutil.copy(ROOT / "hub/watch_runs.py", self.root / "hub/watch_runs.py")
        if not self.has("def watch_runs(conn)"):
            self.patch(PATCH)
        if not self.has("def watch_loop()"):
            self.patch(PATCH_2)
        (self.root / "experiments" / PID / "runner").mkdir(parents=True)
        spec = self.root / "experiments" / PID / "protocol.json"
        spec.write_text("{}", encoding="utf-8")
        (self.root / "experiments/approved_protocols.json").write_text(json.dumps({"protocols": [{"id": PID, "file": f"experiments/{PID}/protocol.json", "sha256": "abc"}]}), encoding="utf-8")
        (self.root / f"experiments/{PID}/runner/runner.json").write_text(json.dumps({"protocol": PID, "active": True, "driver": "hub"}), encoding="utf-8")
        self.status_file = self.root / f"experiments/{PID}/status.fake.json"
        self.calls = self.root / f"experiments/{PID}/calls.log"
        remote = self.root / f"experiments/{PID}/runner/remote.sh"
        remote.write_text(f"""#!/bin/bash
echo "$1" >> "{self.calls}"
case "$1" in
  status) [ -f "{self.root}/fail" ] && {{ echo "** WARNING" >&2; echo "ssh: timed out" >&2; exit 255; }}; cat "{self.status_file}" ;;
  fetch) echo fetched ;;
esac
""", encoding="utf-8")
        remote.chmod(0o755)
        (self.root / "hub/rules.json").write_text(json.dumps({"notify_channels": ["inbox"], "schedules": [], "watch": [], "access": {},
                                                              "rules": [{"name": "收尾", "when": {"source": "portfolio", "types": ["runs.done"], "subjects": [PID]}, "kind": "checks",
                                                                         "commands": [["bash", f"experiments/{PID}/runner/remote.sh", "fetch"]], "approval": "auto", "notify": "always", "timeout_min": 2}]}), encoding="utf-8")
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("CLAUDE") and k != "ANTHROPIC_BASE_URL"}, "HUB_NO_MACOS": "1", "HUB_SECRETS": str(self.root / "none.json")}

    def has(self, word) -> bool:
        return word in (self.root / HUB).read_text(encoding="utf-8")

    def patch(self, path) -> None:
        done = subprocess.run(["patch", "-p1", "-u", "-N", "-F0", "-s", "-i", str(path)], cwd=self.root, capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stdout + done.stderr

    def set(self, value) -> None:
        self.status_file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def watch(self) -> list:
        """跑一次盯进度，返回它要推的 [(标题, 正文, 级别)]。"""
        done = subprocess.run([sys.executable, "-I", "hub/watch_runs.py"], cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr[-500:]
        rows = []
        for line in done.stdout.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            rows.append((row["title"], row["body"], row["level"]))
        return rows

    def hub(self, *args):
        return subprocess.run([sys.executable, "-I", HUB, *args], cwd=self.root, env=self.env, capture_output=True, text=True, timeout=120)

    def db(self, sql, *params):
        conn = sqlite3.connect(self.root / "hub/state/hub.db")
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.commit()
            conn.close()

    def state(self) -> dict:
        return json.loads((self.root / f"hub/state/watch/{PID}.json").read_text(encoding="utf-8"))

    def age(self, hours) -> None:
        """进度上次动是 hours 小时之前。"""
        data = self.state()
        data["told"]["changed_at"] = (datetime.datetime.now() - datetime.timedelta(hours=hours)).isoformat(timespec="seconds")
        (self.root / f"hub/state/watch/{PID}.json").write_text(json.dumps(data), encoding="utf-8")

    def age_checked(self, hours) -> None:
        """上次看服务器是 hours 小时之前。"""
        data = self.state()
        data["checked_at"] = (datetime.datetime.now() - datetime.timedelta(hours=hours)).isoformat(timespec="seconds")
        (self.root / f"hub/state/watch/{PID}.json").write_text(json.dumps(data), encoding="utf-8")

    def inbox(self) -> list:
        folder = self.root / "inbox"
        return sorted(p.read_text(encoding="utf-8") for p in folder.glob("*.md")) if folder.is_dir() else []


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="watch-runs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.box = Sandbox(Path(self.tmp))

    def titles(self):
        return [row[0] for row in self.box.watch()]


class PatchTests(Base):
    @unittest.skipUnless(PATCH.is_file() and PATCH_2.is_file(), "历史补丁文件未包含在开源仓库中")
    def test_patch_is_what_the_desk_accepts(self):
        sys.path.insert(0, str(ROOT / "town"))
        import desk
        self.assertEqual(desk.parse_patch(PATCH.read_text(encoding="utf-8")), sorted([HUB, "hub/watch_runs.py", GUARD]))
        self.assertEqual(desk.parse_patch(PATCH_2.read_text(encoding="utf-8")), sorted([HUB, "hub/watch_runs.py"]))

    def test_patched_files_compile(self):
        for rel in (HUB, "hub/watch_runs.py", GUARD):
            compile((self.box.root / rel).read_text(encoding="utf-8"), rel, "exec")

    def test_new_script_is_frozen(self):
        text = (self.box.root / GUARD).read_text(encoding="utf-8")
        self.assertIn('ROOT / "hub" / "watch_runs.py"', text)

    def test_no_model_and_no_writes_to_the_server(self):
        """它只会跑 runner 的 status：没有 claude，没有 start、fetch、halt、rm、kill。"""
        text = (self.box.root / "hub/watch_runs.py").read_text(encoding="utf-8")
        for word in ('"start"', '"fetch"', '"halt"', '"sync"', "claude -p", "shutil.rmtree", "os.kill(", ".unlink("):
            self.assertNotIn(word, text)
        self.assertIn('"status"', text)

    @unittest.skipUnless(PATCH.is_file() and PATCH_2.is_file(), "历史补丁文件未包含在开源仓库中")
    def test_permissions_unchanged(self):
        """补丁不碰规则：权限、审批、花费都没动。"""
        for path in (PATCH, PATCH_2):
            self.assertNotIn("rules.json\n", "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith(("--- ", "+++ "))))


class WatchTests(Base):
    def test_first_look_says_hello_once(self):
        self.box.set(status(0, TWO))
        rows = self.box.watch()
        self.assertEqual(len(rows), 1)
        self.assertIn("开始盯", rows[0][0])
        self.assertIn("0/8", rows[0][1])
        self.assertEqual(self.titles(), [])
        self.assertTrue((self.box.root / "hub/state/watch/heartbeat").is_file())
        saved = json.loads((self.box.root / f"hub/state/watch/{PID}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"]["progress"]["done"], 0)

    def test_first_run_done_means_the_entry_works(self):
        self.box.set(status(0, TWO))
        self.box.watch()
        self.box.set(status(1, TWO))
        rows = self.box.watch()
        self.assertEqual([r[0] for r in rows], [f"{PID}：入口跑通了"])
        self.assertEqual(self.titles(), [])

    def test_quarters_once_each(self):
        self.box.set(status(0, TWO))
        self.box.watch()
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.set(status(2, TWO))
        self.assertEqual(self.titles(), [f"{PID}：进度过了 1/4"])
        self.box.set(status(3, TWO))
        self.assertEqual(self.titles(), [])
        self.box.set(status(6, TWO))  # 中间跳过了 2/4：只说现在到哪
        self.assertEqual(self.titles(), [f"{PID}：进度过了 3/4"])

    def test_old_progress_is_not_replayed(self):
        self.box.set(status(4, TWO))
        self.assertEqual(self.titles(), [f"开始盯 {PID}"])
        self.assertEqual(self.titles(), [])

    def test_failures_push_when_they_grow(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.set(status(1, TWO, failed=2))
        rows = self.box.watch()
        self.assertEqual([r[2] for r in rows], ["failure"])
        self.assertIn("失败 2 个", rows[0][1])
        self.assertEqual(self.titles(), [])
        self.box.set(status(1, TWO, failed=3))
        self.assertEqual(self.titles(), [f"{PID}：有运行失败"])

    def test_worker_gone_says_why(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.set(status(1, [worker("t1", 2, True), worker("t2", 6, False, "卡被别人占了")]))
        rows = self.box.watch()
        self.assertEqual([r[0] for r in rows], [f"{PID}：少了一个 worker"])
        self.assertIn("卡被别人占了", rows[0][1])
        self.assertIn("卡 6", rows[0][1])
        self.assertEqual(self.titles(), [])

    def test_all_gone_is_a_failure_once(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.set(status(3, [worker("t1", 2, False, "卡被别人占了"), worker("t2", 6, False, "卡被别人占了")]))
        rows = self.box.watch()
        self.assertEqual([(r[0], r[2]) for r in rows], [(f"{PID}：断了", "failure")])
        self.assertIn("3/8", rows[0][1])
        self.assertIn("卡被别人占了", rows[0][1])
        self.assertEqual(self.titles(), [])
        self.box.set(status(3, [worker("t3", 2, True)], lease="l2"))  # 新卡片接上了
        self.assertEqual(self.titles(), [])
        self.box.set(status(3, [worker("t3", 2, False, "又断了")], lease="l2"))
        self.assertEqual(self.titles(), [f"{PID}：断了"])

    def test_failed_runs_leave_it_short_of_total(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.set(status(6, [worker("t1", 2, False, "没有要认领的运行了"), worker("t2", 6, False, "没有要认领的运行了")], failed=2))
        rows = self.box.watch()
        self.assertEqual([r[0] for r in rows], [f"{PID}：有运行失败", f"{PID}：断了"])
        self.assertIn("失败 2 个", rows[1][1])

    def test_progress_error_once(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        broken = status(1, TWO)
        broken["progress"] = {"total": 8, "done": None, "error": "账本读不了"}
        self.box.set(broken)
        rows = self.box.watch()
        self.assertEqual([r[0] for r in rows], [f"{PID}：服务器算不出进度"])
        self.assertEqual(self.titles(), [])

    def test_quiet_for_long_says_maybe_stuck(self):
        """进程还活着，进度很久没动：提醒一次；动了之后再卡再提醒。"""
        self.box.set(status(1, TWO))
        self.box.watch()
        self.assertEqual(self.titles(), [])
        self.box.age(hours=7)  # 跑完不到 3 个：不知道一个运行要多久，6 小时
        rows = self.box.watch()
        self.assertEqual([r[0] for r in rows], [f"{PID}：可能卡住了"])
        self.assertIn("7.0 小时", rows[0][1])
        self.assertEqual(self.titles(), [])
        self.box.set(status(2, TWO))
        self.assertEqual(self.titles(), [f"{PID}：进度过了 1/4"])
        self.box.age(hours=7)
        self.assertEqual(self.titles(), [f"{PID}：可能卡住了"])

    def test_quiet_is_fine_when_runs_are_long(self):
        """平均一个运行 4 小时（两张卡 3 个用了 12 小时墙钟时间的话），5 倍以内不提醒。"""
        slow = status(3, TWO)
        slow["checked_at"] = "2026-11-07T12:00:00+08:00"  # 开始于 00:00
        self.box.set(slow)
        self.box.watch()
        self.box.age(hours=7)
        self.assertEqual(self.titles(), [])

    def test_rerun_with_new_code_is_watched_and_closed(self):
        """同一份批准改了代码重跑：记号挡不住也接不上，这里接着盯，跑完再发一次 runs.done。"""
        over = [worker("t1", 2, False, "没有要认领的运行了")]
        self.box.set({**status(8, over), "progress": {"total": 8, "done": 8, "failed": 0, "code_sha256": "aaa"}})
        self.assertEqual(self.titles(), [f"{PID}：全部跑完"])
        self.assertEqual(len(self.box.db("select id from events")), 1)
        count = self.box.calls.read_text().split().count("status")
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.box.calls.read_text().split().count("status"), count)  # 一小时内不再连服务器
        self.box.age_checked(hours=2)
        self.box.set({**status(1, TWO), "progress": {"total": 8, "done": 1, "failed": 0, "code_sha256": "bbb"}})
        self.assertEqual(self.titles(), [f"开始盯 {PID}"])
        self.box.db("update tasks set status = 'done'")
        self.box.db("update events set status = 'routed'")
        self.box.set({**status(8, over), "progress": {"total": 8, "done": 8, "failed": 0, "code_sha256": "bbb"}})
        self.assertEqual(self.titles(), [f"{PID}：全部跑完"])
        self.assertEqual(len(self.box.db("select id from events")), 2)

    def test_not_started_is_not_stalled(self):
        self.box.set(status(0, []))
        self.assertEqual(self.titles(), [f"开始盯 {PID}"])
        self.assertEqual(self.titles(), [])

    def test_waiting_time_is_not_charged_to_new_worker(self):
        """等卡一晚后才启动：成功数仍是零，但不能立刻把刚启动的训练叫成卡住。"""
        self.box.set(status(0, []))
        self.box.watch()
        self.box.age(hours=20)
        self.box.set(status(0, TWO))
        self.assertEqual(self.titles(), [])
        self.box.age(hours=7)
        self.assertEqual(self.titles(), [f"{PID}：可能卡住了"])

    def test_worker_progress_resets_quiet_without_ledger_change(self):
        """一次失败、认领下一项等还没增加成功账本，worker 进度变了也不是静默挂住。"""
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.age(hours=7)
        progressing = [dict(w, finished=2, unit=["main", "ours", 2]) for w in TWO]
        self.box.set(status(1, progressing))
        self.assertEqual(self.titles(), [])
        self.box.age(hours=7)
        self.assertEqual(self.titles(), [f"{PID}：可能卡住了"])

    def test_replacement_worker_does_not_inherit_stuck_flag(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.age(hours=7)
        self.assertEqual(self.titles(), [f"{PID}：可能卡住了"])
        self.box.set(status(1, [worker("new", 2, True)], lease="l2"))
        self.assertEqual(self.titles(), [])
        self.assertNotIn("stuck", self.box.state()["told"])

    def test_a_worker_exit_does_not_hide_remaining_workers_stuck(self):
        """一个退出要报；它退出本身不证明剩下那个长时间静默的 worker 有了进展。"""
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.age(hours=7)
        self.box.set(status(1, [TWO[0], worker("t2", 6, False, "机器重启")]))
        self.assertEqual(self.titles(), [f"{PID}：少了一个 worker", f"{PID}：可能卡住了"])

    def test_new_lease_without_start_ignores_historical_workers(self):
        """新租约尚未启动：历史退出记录不等于这轮发生了 worker 退出。"""
        old = [dict(worker("old", 2, False, "租约到期"), lease_id="l1")]
        self.box.set(status(0, old, lease="l2"))
        self.assertEqual(self.titles(), [f"开始盯 {PID}"])
        self.assertNotIn("stalled", self.box.state()["told"])

    def test_real_exit_is_not_hidden_by_a_new_lease(self):
        old = [dict(worker("old", 2, True), lease_id="l1")]
        self.box.set(status(0, old, lease="l1"))
        self.box.watch()
        dead = [dict(worker("old", 2, False, "机器重启"), lease_id="l1")]
        self.box.set(status(0, dead, lease="l2"))
        self.assertEqual(self.titles(), [f"{PID}：断了"])

    def test_real_failure_not_hidden_while_new_lease_waits(self):
        old = [dict(worker("old", 2, False, "运行失败"), lease_id="l1")]
        self.box.set(status(0, old, lease="l2"))
        self.box.watch()
        self.box.set(status(0, old, failed=1, lease="l2"))
        self.assertEqual(self.titles(), [f"{PID}：有运行失败"])

    def test_lease_soon_once_per_lease(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.set(status(1, TWO, minutes=90))
        self.assertEqual(self.titles(), [f"{PID}：租约快到期"])
        self.assertEqual(self.titles(), [])
        self.box.set(status(1, TWO, minutes=90, lease="l2"))
        self.assertEqual(self.titles(), [f"{PID}：租约快到期"])

    def test_stop_switch(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        self.box.set(status(1, TWO, stop=True))
        self.assertEqual(self.titles(), [f"{PID}：停止开关开着"])
        self.assertEqual(self.titles(), [])

    def test_ssh_down_pushes_once_and_keeps_last_status(self):
        self.box.set(status(1, TWO))
        self.box.watch()
        (self.box.root / "fail").write_text("")
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.titles(), [])
        rows = self.box.watch()
        self.assertEqual([r[0] for r in rows], [f"{PID}：连不上服务器"])
        self.assertIn("timed out", rows[0][1])
        self.assertNotIn("WARNING", rows[0][1])
        self.assertEqual(self.titles(), [])
        saved = json.loads((self.box.root / f"hub/state/watch/{PID}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"]["progress"]["done"], 1)
        (self.box.root / "fail").unlink()
        self.assertEqual(self.titles(), [])  # 恢复了接着盯，不重复说开始

    def test_inactive_runner_is_left_alone(self):
        (self.box.root / f"experiments/{PID}/runner/runner.json").write_text(json.dumps({"active": False}), encoding="utf-8")
        self.box.set(status(1, TWO))
        self.assertEqual(self.titles(), [])
        self.assertFalse(self.box.calls.exists())


class HubTests(Base):
    def test_finished_goes_straight_to_the_closing_rule(self):
        """跑完：推一条，发 runs.done，同一轮收尾规则就接上；不进任务表的只有盯进度自己。之后不再连服务器，夜里也不再发一次。"""
        self.box.set(status(8, [worker("t1", 2, False, "没有要认领的运行了"), worker("t2", 6, False, "没有要认领的运行了")]))
        done = self.box.hub("once")
        self.assertEqual(done.returncode, 0, done.stderr[-500:])
        events = self.box.db("select type, subject from events")
        self.assertEqual([(e["type"], e["subject"]) for e in events], [("runs.done", PID)])
        tasks = self.box.db("select rule, status from tasks")
        self.assertEqual([(t["rule"], t["status"]) for t in tasks], [("收尾", "done")])
        inbox = "\n".join(self.box.inbox())
        self.assertIn(f"{PID}：全部跑完", inbox)
        self.assertIn("完成", inbox)
        self.assertEqual((self.box.root / f"hub/state/runs-done-{PID}").read_text(encoding="utf-8").strip(), "abc")
        # 再看一次：记号在，不连服务器，也不再发
        count = self.box.calls.read_text().split().count("status")
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.box.calls.read_text().split().count("status"), count)
        fetch = subprocess.run([sys.executable, "-I", FETCH], cwd=self.box.root, env=self.box.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(fetch.returncode, 0, fetch.stdout)
        self.assertEqual(len(self.box.db("select id from events")), 1)

    def test_every_five_minutes_and_no_task_rows(self):
        self.box.set(status(1, TWO))
        self.box.hub("once")
        self.assertEqual(self.box.calls.read_text().split().count("status"), 1)
        self.box.hub("once")
        self.assertEqual(self.box.calls.read_text().split().count("status"), 1)  # 没到 5 分钟
        self.box.db("update kv set value = '1' where key = 'watch_runs_at'")
        self.box.hub("once")
        self.assertEqual(self.box.calls.read_text().split().count("status"), 2)
        self.assertEqual(self.box.db("select id from tasks"), [])
        self.assertEqual(self.box.db("select id from events"), [])
        self.assertIn("开始盯", "\n".join(self.box.inbox()))

    def test_broken_script_does_not_stop_the_hub(self):
        (self.box.root / "hub/watch_runs.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
        done = self.box.hub("once")
        self.assertEqual(done.returncode, 0, done.stderr[-300:])
        self.assertIn("盯进度出错", done.stdout)

    def test_keeps_watching_while_a_task_holds_the_main_loop(self):
        """主循环在跑任务（这里睡 12 秒）时，盯进度那条线照样看服务器。"""
        rules = json.loads((self.box.root / "hub/rules.json").read_text(encoding="utf-8"))
        rules["rules"].append({"name": "慢任务", "when": {"source": "manual", "types": ["slow"]}, "kind": "checks", "commands": [["sleep", "12"]], "approval": "auto", "notify": "needed", "timeout_min": 2})
        (self.box.root / "hub/rules.json").write_text(json.dumps(rules), encoding="utf-8")
        self.box.set(status(1, TWO))
        self.assertEqual(self.box.hub("emit", "manual", "slow", "x").returncode, 0)
        proc = subprocess.Popen([sys.executable, "-I", HUB, "run"], cwd=self.box.root, env=self.box.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(self._stop, proc)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not (self.box.calls.exists() and "status" in self.box.calls.read_text()):
            time.sleep(0.1)
        rows = self.box.db("select status from tasks")
        self.assertIn("status", self.box.calls.read_text() if self.box.calls.exists() else "")
        self.assertEqual([r["status"] for r in rows], ["running"])  # 慢任务还没完

    @staticmethod
    def _stop(proc):
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)

    def test_no_script_is_fine(self):
        (self.box.root / "hub/watch_runs.py").unlink()
        self.assertEqual(self.box.hub("once").returncode, 0)


if __name__ == "__main__":
    unittest.main()
