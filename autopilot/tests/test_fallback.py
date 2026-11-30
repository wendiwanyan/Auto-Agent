"""主模型额度用完时自动换备用模型（用户 2026-11-10 要的：Fable 5.2 每周有限额，用完换回 Opus 5.5 Max）。

引擎是冻结文件，新版在更新包里时这样测：
  AUTOPILOT_TEST_OVERLAY=autopilot/updates/<包名>/files python3 -m unittest discover autopilot/tests
应用之后不带环境变量照常跑。政策里没配备用模型（旧版）时这几项跳过。
"""

import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sandbox import REPO, Sandbox, source  # noqa: E402

OVERLAY = Path(os.environ["AUTOPILOT_TEST_OVERLAY"]).resolve() if os.environ.get("AUTOPILOT_TEST_OVERLAY") else None
POLICY = (OVERLAY / "autopilot/policy.json") if OVERLAY and (OVERLAY / "autopilot/policy.json").is_file() else REPO / "autopilot/policy.json"
# Explicit legacy scenarios: the production Codex default has no automatic Claude fallback.
FALLBACK = "claude-opus-5-5"
PRIMARY = "claude-fable-5-2"
# 11-11 的修复（第二个更新包）：一点活没干就被额度拒的轮次，叫醒原样退回、重新开一轮，不去续那段空会话
REQUEUE = "叫醒原样退回" in source("autopilot/engine.py")


@unittest.skipUnless(FALLBACK, "政策里没配备用模型")
class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)

    def models(self):
        return [(c["kind"], c["argv"][c["argv"].index("--model") + 1], c["argv"][c["argv"].index("--effort") + 1]) for c in self.box.calls()]

    def test_primary_limit_switches_to_fallback_at_once(self):
        """防：Fable 的周额度用完，全部项目跟着停到下周。报错照 CLI 实测的样子（model_requires_usage_credits，恢复时刻只在
        rate_limit_event 里）：换备用模型马上续上同一段会话，只通知一次，看板写明在代班，恢复时间用 CLI 给的、不是猜的。"""
        self.box.plan(limited_models=[PRIMARY], limit_hours={PRIMARY: 100})
        self.box.once()
        self.assertEqual([m[1:] for m in self.models()], [(PRIMARY, "high"), (FALLBACK, "max")])
        second = self.box.calls()[1]["argv"]
        if REQUEUE:  # 第一次调用就被拒、一点活没干：重新开一轮，叫醒的原因原样带过去
            self.assertNotIn("--resume", second)
            self.assertIn("授权书刚签字", (self.box.root / "autopilot/state/packets/2.md").read_text(encoding="utf-8"))
        else:  # 旧版：续上同一段会话
            self.assertEqual(second[second.index("--resume") + 1], "sess-1")
        self.assertEqual([t["status"] for t in self.box.rows("select status from turns order by id")], ["held", "done"])
        engine = self.box.board()["engine"]
        self.assertEqual((engine["on_fallback"], engine["model"], engine["primary_model"], engine["hold_until"]), (True, FALLBACK, PRIMARY, None))
        import datetime
        ahead = datetime.datetime.fromisoformat(engine["fallback_until"]) - datetime.datetime.now()
        self.assertTrue(datetime.timedelta(hours=99) < ahead < datetime.timedelta(hours=101), ahead)  # 用的是 resetsAt
        self.assertEqual(self.box.project()["state"], "scheduled")  # 没有挂起
        notices = [n for n in self.box.notices() if "额度用完了" in n]
        self.assertEqual(len(notices), 1)
        self.assertIn(FALLBACK, notices[0])

    def test_stays_on_fallback_until_primary_is_due_then_switches_back(self):
        """防：换过去就再也不换回来（Opus 一直烧），或者每一轮都先去撞一次 Fable。到点才再试主模型，恢复了自动换回。"""
        self.box.plan(limited_models=[PRIMARY])
        self.box.once()
        self.box.due_now()
        self.box.once()  # 主模型还没到再试的时间：直接用备用的，不去撞
        self.assertEqual(self.models()[-1][1], FALLBACK)
        self.assertEqual(len([m for m in self.models() if m[1] == PRIMARY]), 1)
        self.box.plan()  # 主模型恢复了
        self.box.execute("update kv set value = '2026-01-01T00:00:00' where key = 'primary_out_until'")
        self.box.due_now()
        self.box.once()
        self.assertEqual(self.models()[-1][1:], (PRIMARY, "high"))
        self.assertFalse(self.box.board()["engine"]["on_fallback"])
        self.assertEqual(self.box.rows("select * from kv where key like 'primary_out%'"), [])
        self.assertEqual(len([n for n in self.box.notices() if "额度用完了" in n]), 1)  # 来回只说过一次

    def test_primary_still_out_backs_off_quietly(self):
        """防：主模型一直没恢复时反复通知。再试没成就接着用备用的，下次等得更久，不再通知。"""
        self.box.plan(limited_models=[PRIMARY])
        self.box.once()
        self.box.execute("update kv set value = '2026-01-01T00:00:00' where key = 'primary_out_until'")
        self.box.due_now()
        self.box.once()
        self.assertEqual([m[1] for m in self.models()][-2:], [PRIMARY, FALLBACK])
        self.assertEqual(self.box.rows("select value from kv where key = 'primary_out_tries'")[0]["value"], "2")
        self.assertEqual(len([n for n in self.box.notices() if "额度用完了" in n]), 1)

    def test_both_out_holds_everything(self):
        """防：两个模型都用完了（多半是共用的会话额度）还在来回撞；或者发一条"换了 Opus 接着跑"的误导通知；
        或者恢复以后白白接着用备用模型。备用的也撞到额度就全部挂起，不通知；恢复的时候先试主模型。"""
        self.box.plan(limited_models=[PRIMARY, FALLBACK], limit_hours={PRIMARY: 5, FALLBACK: 2})
        self.box.once()
        self.assertEqual([m[1] for m in self.models()], [PRIMARY, FALLBACK])
        engine = self.box.board()["engine"]
        self.assertIsNotNone(engine["hold_until"])
        self.assertEqual(self.box.project()["state"], "held")
        self.assertEqual([n for n in self.box.notices() if "额度用完了" in n], [])
        kv = {r["key"]: r["value"] for r in self.box.rows("select * from kv where key in ('hold_until', 'primary_out_until')")}
        self.assertGreater(kv["primary_out_until"], kv["hold_until"])  # 模型专属冷却不被另一个模型的恢复时间缩短
        self.box.once()
        self.assertEqual(len(self.models()), 2)  # 挂起期间不再起
        self.box.plan()  # 额度恢复了
        self.box.execute("update kv set value = '2026-01-01T00:00:00' where key = 'primary_out_until'")
        self.box.due_now()
        self.box.once()
        self.assertEqual(self.models()[-1][1:], (PRIMARY, "high"))

    def test_reviews_follow_the_active_model(self):
        """防：主管换了备用模型，代批的审查还在用额度用完的主模型，关卡卡死。"""
        self.box.protocol()
        send = {"receipt": {"status": "waiting", "summary": "送审", "gates": [{"kind": "protocol", "id": "demo-proto"}]}}
        # 换模型后新版是新开一轮（director），旧版是续上（resume）：送审的回执给到那一种
        self.box.plan(limited_models=[PRIMARY], **({"director": [send]} if REQUEUE else {"resume": [send]}))
        self.box.once()
        reviews = [m for m in self.models() if m[0] == "review"]
        self.assertEqual(reviews, [("review", FALLBACK, "max")])
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "passed")


@unittest.skipUnless(FALLBACK and REQUEUE, "这一版还没有 11-11 的修复")
class RealRunFixTests(unittest.TestCase):
    """真实多轮运行中出现过的几种边界情况，照原样在沙盒里复现。"""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)

    def calls(self):
        return [(c["kind"], c["argv"][c["argv"].index("--model") + 1], "--resume" in c["argv"]) for c in self.box.calls()]

    def test_rejected_at_once_keeps_what_woke_it(self):
        """防：一轮刚开始就被额度拒了，下一轮去续别的会话，这一轮带来的事（你的留话、夜检失败）没交到主管手里（11-11 第 9、10 轮）。"""
        self.box.drop({"kind": "say", "project": "demo", "text": "先做消融"})
        self.box.plan(limited_models=[PRIMARY])
        self.box.once()
        self.assertEqual(self.calls()[:2], [("director", PRIMARY, False), ("director", FALLBACK, False)])
        packet = (self.box.root / "autopilot/state/packets/2.md").read_text(encoding="utf-8")
        self.assertIn("先做消融", packet)
        self.assertIn("授权书刚签字", packet)

    def test_cut_off_midway_resumes_the_same_session(self):
        """防：干了一半才撞到额度（11-10 第 4 轮干了 25 分钟），换模型以后从头再来、白干。续上同一段会话接着做。"""
        self.box.plan(director=[{"mode": "credits", "cost": 3}])
        self.box.once()
        self.assertEqual(self.calls()[:2], [("director", PRIMARY, False), ("resume", FALLBACK, True)])
        second = self.box.calls()[1]["argv"]
        self.assertEqual(second[second.index("--resume") + 1], "sess-1")

    def test_cost_is_per_turn_not_the_session_total(self):
        """防：CLI 报的是整段会话的累计花费，续上的每一轮都把前面的又算一遍（11-10 第 4 到 6 轮各记 28.19 美元，两轮是断网）。"""
        self.box.plan(director=[{"mode": "no_receipt", "cost": 2.0}], receipt=[{"receipt": {"status": "progress", "summary": "补的"}, "cost": 0.25}])
        self.box.once()
        rows = self.box.rows("select kind, cost_usd, spec from turns order by id")
        self.assertEqual([(r["kind"], r["cost_usd"]) for r in rows], [("director", 2.0), ("receipt", 0.25)])
        self.assertEqual(json.loads(rows[1]["spec"])["raw_cost"], 2.25)  # CLI 原样报的累计数留着
        self.assertEqual(self.box.board()["engine"]["cost_today_usd"], 2.25)

    def test_old_cumulative_costs_are_repaired_once(self):
        """防：修好以前记下的累计花费一直把今天和这周的花费算高。引擎启动时按会话改成每一轮自己的，只改一次。"""
        self.box.once()
        for n, cost in enumerate((6.95, 6.95, 28.19, 28.19), start=2):
            self.box.execute("insert into turns (id, project, kind, reason, status, session_id, started_at, ended_at, cost_usd) "
                             "values (?, 'demo', 'director', 'resume', 'failed', 'sess-old', '2026-01-01T00:00:00', '2026-01-01T00:01:00', ?)", n, cost)
        self.box.once()
        self.box.once()
        costs = [r["cost_usd"] for r in self.box.rows("select cost_usd from turns where session_id = 'sess-old' order by id")]
        self.assertEqual(costs, [6.95, 0.0, 21.24, 0.0])

    def test_rejected_without_an_error_flag_counts_as_a_limit(self):
        """防：五小时窗口在一轮中间被拒时，CLI 给的是 is_error 为假、0 轮、没有文字的"成功"（11-10 第 2 轮），被当成普通错误、
        报错里只剩那行无害的 unrecognized_model 提醒。认成额度被拒，照常换模型或挂起。"""
        self.box.plan(director=[{"mode": "silent_reject"}])
        self.box.once()
        first = self.box.rows("select status, summary from turns order by id")[0]
        self.assertEqual(first["status"], "held")
        self.assertIn("撞到额度", first["summary"])
        self.assertNotIn("unrecognized_model", first["summary"])

    def test_the_same_nightly_failure_wakes_the_director_once(self):
        """防：定了不补跑、每晚都报的同一条审计失败，每晚都叫醒主管花钱再看一遍。一字不差的失败 7 天内只叫醒一次；夜检全过以后再失败照叫。"""
        import sqlite3
        self.box.protocol()
        self.box.once()  # 第一拍只记下中台的进度
        hub = sqlite3.connect(self.box.root / "hub/state/hub.db")

        def nightly(status, summary):
            hub.execute("insert into tasks (rule, status, summary, created_at) values ('每晚关卡和审计', ?, ?, '2026-01-01T02:00:00')", (status, summary))
            hub.commit()
            self.box.due_now()
            self.box.once()
        failure = "1 项检查未通过：\ntools/audit_runs.py demo-proto：[失败] main：缺少成功的正式运行：ours / 种子 2"
        nightly("failed", failure)
        nightly("failed", failure)
        woke = [r for r in self.box.rows("select reason from turns") if "checks.failed" in r["reason"]]
        self.assertEqual(len(woke), 1)
        nightly("done", "3 项检查全部通过")
        nightly("failed", failure)
        woke = [r for r in self.box.rows("select reason from turns") if "checks.failed" in r["reason"]]
        self.assertEqual(len(woke), 2)
        hub.close()


@unittest.skipUnless("草稿是常态" in source("autopilot/engine.py"), "这一版的体检还把没签的草稿算失败")
class DoctorDraftTests(unittest.TestCase):
    def test_unsigned_drafts_are_not_failures(self):
        """防：每晚 02:30 的引擎体检因为几份还没签的授权书草稿推一条"失败"（11-11 实测：4 份草稿各算一条失败）。"""
        box = Sandbox(signed=False)
        self.addCleanup(box.close)
        done = box.run("engine.py", "doctor", "--quiet")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, ""))
        self.assertIn("草稿", box.run("engine.py", "doctor").stdout)


HUB = (OVERLAY / "hub/hub.py") if OVERLAY and (OVERLAY / "hub/hub.py").is_file() else REPO / "hub" / "hub.py"


@unittest.skipUnless("fallback_model" in HUB.read_text(encoding="utf-8"), "中台还不认规则里的 fallback_model")
class HubFallbackTests(unittest.TestCase):
    """中台自己的模型任务（每周扫 arXiv、清理评审、复盘 skill）：规则写了 fallback_model 时同样换着跑。"""

    def setUp(self):
        import shutil
        import subprocess
        import tempfile
        self.subprocess = subprocess
        self.root = Path(tempfile.mkdtemp(prefix="hub-fallback-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        for name in ("hub/state", "fake", "inbox"):
            (self.root / name).mkdir(parents=True)
        shutil.copyfile(HUB, self.root / "hub" / "hub.py")
        shutil.copyfile(Path(__file__).resolve().parent / "fake_claude.py", self.root / "fake" / "claude")
        (self.root / "fake" / "claude").chmod(0o755)
        rules = {"notify_channels": ["inbox"], "rules": [{
            "name": "每周扫 arXiv", "when": {"source": "schedule", "types": ["weekly.arxiv"]}, "kind": "claude",
            "model": PRIMARY, "effort": "high", "fallback_model": FALLBACK, "fallback_effort": "max", "task": "扫一遍",
            "access": "report", "approval": "auto", "notify": "always", "budget_usd": None, "timeout_min": 5}],
            "access": {"report": {"allow": ["Read(research/**)"]}}}
        (self.root / "hub" / "rules.json").write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", str(self.root)), "HUB_NO_MACOS": "1",
                    "HUB_STATE_DIR": str(self.root / "hub/state"), "HUB_RULES": str(self.root / "hub/rules.json"),
                    "HUB_INBOX": str(self.root / "inbox"), "HUB_SECRETS": str(self.root / "hub/none.json"),
                    "HUB_CLAUDE": str(self.root / "fake/claude")}

    def hub(self, *args):
        return self.subprocess.run([sys.executable, "-I", str(self.root / "hub" / "hub.py"), *args], cwd=self.root, env=self.env,
                                   capture_output=True, text=True, timeout=120)

    def run_task(self, limited):
        (self.root / "fake" / "plan.json").write_text(json.dumps({"limited_models": limited}), encoding="utf-8")
        self.hub("emit", "schedule", "weekly.arxiv", "arxiv@test")
        done = self.hub("once")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        import sqlite3
        conn = sqlite3.connect(self.root / "hub/state/hub.db")
        conn.row_factory = sqlite3.Row
        task = dict(conn.execute("select * from tasks order by id desc limit 1").fetchone())
        kv = {row["key"]: row["value"] for row in conn.execute("select * from kv")}
        conn.close()
        calls = [json.loads(line)["argv"] for line in (self.root / "fake/argv.jsonl").read_text(encoding="utf-8").splitlines()]
        return task, kv, [(argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]) for argv in calls]

    def test_hub_task_reruns_on_fallback(self):
        """防：Fable 的周额度用完，中台每周的三个任务直接失败，还把"额度用完"记成几天后才恢复。"""
        task, kv, calls = self.run_task([PRIMARY])
        self.assertEqual(calls, [(PRIMARY, "high"), (FALLBACK, "max")])
        self.assertEqual(task["status"], "done")
        self.assertIn(FALLBACK, task["summary"])
        self.assertNotIn("claude_limit_until", kv)

    def test_hub_task_fails_when_both_are_out(self):
        """防：两个模型都用完了还报成功。照旧记失败、记下恢复时间，不自动重跑。"""
        task, kv, calls = self.run_task([PRIMARY, FALLBACK])
        self.assertEqual([c[0] for c in calls], [PRIMARY, FALLBACK])
        self.assertEqual(task["status"], "failed")
        self.assertIn("claude_limit_until", kv)


@unittest.skipUnless("def repeated_failure" in HUB.read_text(encoding="utf-8"), "这一版的中台还会每晚推同样的失败")
class HubQuietTests(unittest.TestCase):
    """中台的检查任务：同样的失败不再每晚重复推送。"""

    def setUp(self):
        import shutil
        import subprocess
        import tempfile
        self.subprocess = subprocess
        self.root = Path(tempfile.mkdtemp(prefix="hub-quiet-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        for name in ("hub/state", "inbox"):
            (self.root / name).mkdir(parents=True)
        shutil.copyfile(HUB, self.root / "hub" / "hub.py")
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", str(self.root)), "HUB_NO_MACOS": "1",
                    "HUB_STATE_DIR": str(self.root / "hub/state"), "HUB_RULES": str(self.root / "hub/rules.json"),
                    "HUB_INBOX": str(self.root / "inbox"), "HUB_SECRETS": str(self.root / "hub/none.json")}

    def night(self, n: int, code: int) -> None:
        rules = {"notify_channels": ["inbox"], "rules": [{
            "name": "每晚关卡和审计", "when": {"source": "schedule", "types": ["nightly.checks"]}, "kind": "checks",
            "commands": [["bash", "-c", f"echo '[失败] 审计：缺 3 个运行'; exit {code}"]],
            "approval": "auto", "notify": "on_failure", "timeout_min": 1}]}
        (self.root / "hub" / "rules.json").write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        for args in (("emit", "schedule", "nightly.checks", f"checks@{n}"), ("once",)):
            done = self.subprocess.run([sys.executable, "-I", str(self.root / "hub" / "hub.py"), *args], cwd=self.root, env=self.env,
                                       capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def titles(self):
        return [p.read_text(encoding="utf-8").splitlines()[0] for p in sorted((self.root / "inbox").glob("*.md"))]

    def test_same_failure_is_pushed_once_then_recovery_once(self):
        """防：同一条失败每晚推一遍，新的失败和老的看起来一样；恢复了也不说。"""
        for night in (1, 2, 3):
            self.night(night, 1)
        self.assertEqual(len([t for t in self.titles() if t.startswith("# 失败")]), 1)
        self.night(4, 0)
        self.assertEqual(len([t for t in self.titles() if t.startswith("# 恢复了")]), 1)
        self.night(5, 1)  # 恢复以后又失败：照推
        self.assertEqual(len([t for t in self.titles() if t.startswith("# 失败")]), 2)


if __name__ == "__main__":
    unittest.main()
