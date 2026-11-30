"""r1-lastgood-rules 的测试：rules.json 写坏时沿用上一份能用的规则。

防的失败方式：
- rules.json 多一个逗号、patch 写到一半或者类型不对，中台每一轮都报错停摆，连报告这个错误的通知都发不出去
- 写坏期间照样起模型任务（应该挂起），或者把挂起的模型任务当成失败处理
- 写坏期间按旧规则给事件派模型任务：修好以后它绕过这次改动照样起起来（比如这次改的正是把审批从 auto 改成 ask，
  或者给规则加了 subjects）；旧规则对不上的事件被判成"没有匹配的规则"，修好以后新规则也接不到
- 排在前面的挂起模型任务挡住后面零花费的检查任务；规则对不上的排队任务被判成"规则已经不存在"
- 写坏期间定时和监视停摆，检查任务不跑
- 同一个错误每 30 秒推一次；错误变了却不再提醒；修好了不说；换个进程（重启中台）又推一遍同一个错误
- 第一次启动就遇到坏的 rules.json、又没存过能用的：中台崩掉，或者乱跑任务
- 重启以后内存里的规则没了，存下的那一份不会被用上；存下的那一份写坏了或者校验不过，却照样拿来用
- notify() 每条消息都重读 rules.json，写坏时直接抛异常；一个渠道出错拖累别的渠道和中台
- 监视的文件（alerts.json 这类）写坏、形状不对或者不见了：整轮出错；或者记下的状态被清空，修好后旧条目全被当成新批准的
- 回归：监视的文件还没建出来时（第一次批准之前）不该报警；建出来以后里面的条目照常算新批准的
- 回归：项目里现在的 rules.json 打完补丁必须照样校验通过，不能一打补丁就进入"写坏了"的状态

运行：python3 -m unittest discover tests/hub
"""

import datetime
import hashlib
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hubsandbox import Sandbox, basic_rules  # noqa: E402

BROKEN = '{"rules": [ {"name": "检查",, } ]}'  # 手改时多了一个逗号


class Base(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.cleanup)

    def start(self, rules=None):
        """写好规则，载入中台，开一个数据库连接。"""
        if rules is not None:
            self.box.write_rules(rules)
        hub = self.box.load()
        conn = hub.connect()
        self.addCleanup(conn.close)
        return hub, conn

    def events(self, conn, source="manual"):
        return [row["subject"] for row in conn.execute("select subject from events where source = ? order by id",
                                                       (source,))]


class ValidationTests(Base):
    def test_current_project_rules_pass(self):
        """项目里现在的 rules.json（拷进沙盒的那一份）打完补丁照样能用，并且被存成上一份能用的。"""
        hub, _ = self.start()
        raw = self.box.rules.read_bytes()
        rules, error = hub.load_rules()
        self.assertIsNone(error)
        self.assertEqual(rules, json.loads(raw))
        saved = json.loads((self.box.state / "rules.lastgood.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(saved["rules"], rules)
        self.assertRegex(saved["saved_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def test_broken_shapes_are_rejected(self):
        cases = [
            (BROKEN, "Expecting"),
            ('{"rules": [', "Expecting"),
            ("", "Expecting value"),
            ("[]", "最外层应该是一个 JSON 对象"),
            ("{}", "缺少 rules"),
            ('{"rules": {}}', "rules 应该是列表"),
            ('{"rules": [], "schedules": "每晚"}', "schedules 应该是列表"),
            ('{"rules": [], "watch": {}}', "watch 应该是列表"),
            ('{"rules": [], "access": []}', "access 应该是对象"),
            ('{"rules": [], "notify_channels": "inbox"}', "notify_channels 应该是列表"),
            ('{"rules": [], "limits": 8}', "limits 应该是对象"),
            ('{"rules": [], "cost_alerts": null}', "cost_alerts 应该是对象"),
            ('{"rules": ["不是对象的规则"]}', "rules 里的每一项都应该是对象"),
            ('{"rules": [], "schedules": [1]}', "schedules 里的每一项都应该是对象"),
            ('{"rules": [], "access": {"report": ["Read"]}}', "access 里的每一项都应该是对象"),
            ('{"rules": [], "notify_channels": ["inbox", 1]}', "notify_channels 里的每一项都应该是字符串"),
        ]
        hub, _ = self.start()
        for text, expected in cases:
            with self.subTest(text=text):
                self.box.write_rules(text)
                rules, error = hub.load_rules()
                self.assertIsNone(rules)  # 还没存过能用的
                self.assertIn(expected, error)
        self.box.rules.write_bytes(b"\xff\xfe{}")
        self.assertIn("utf-8", hub.load_rules()[1])
        self.box.rules.unlink()
        self.assertIn("No such file", hub.load_rules()[1])
        self.box.write_rules('{"rules": []}')  # 最小的合法规则
        self.assertEqual(hub.load_rules(), ({"rules": []}, None))

    def test_last_good_file_follows_changes(self):
        hub, _ = self.start(basic_rules())
        hub.load_rules()
        path = self.box.state / "rules.lastgood.json"
        first = json.loads(path.read_text(encoding="utf-8"))
        again = self.box.load()  # 重启：同一份规则不重写，存下的时间不变
        again.load_rules()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), first)
        changed = basic_rules(notify_channels=[])
        self.box.write_rules(changed)
        again.load_rules()
        second = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(second["rules"], changed)
        self.assertEqual(second["sha256"], hashlib.sha256(self.box.rules.read_bytes()).hexdigest())
        self.box.write_rules(BROKEN)  # 写坏以后存下的那一份不动
        again.load_rules()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), second)


class BrokenRulesTests(Base):
    def test_first_start_broken_without_last_good(self):
        """第一次启动就是坏的，又没存过能用的：什么任务都不跑，只警告一次，中台照样一轮一轮地走。"""
        hub, conn = self.start(basic_rules())
        claude_id = self.box.add_task(conn, "模型", "queued")
        check_id = self.box.add_task(conn, "检查", "queued", kind="check")
        self.box.write_rules('{"rules": [')
        for _ in range(3):
            hub.tick(conn)
        tasks = self.box.tasks()
        self.assertEqual((tasks[claude_id]["status"], tasks[check_id]["status"]), ("queued", "queued"))
        warnings = self.box.titled("rules.json 写错了")
        self.assertEqual(len(warnings), 1)
        self.assertIn("还没有上一份能用的规则，所有任务都暂停", warnings[0])
        self.assertFalse((self.box.state / "rules.lastgood.json").exists())
        # 换个进程（像重启中台）：照样不跑任务、不崩，同一个错误也不重发
        for _ in range(2):
            r = self.box.cli("once")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.box.titled("rules.json 写错了")), 1)
        self.assertEqual(self.box.claude_calls(), [])
        self.assertEqual(self.box.tasks()[check_id]["status"], "queued")

    def test_broken_mid_run_then_fixed(self):
        hub, conn = self.start(basic_rules())
        hub.tick(conn)  # 记下能用的这一份
        hub.emit(conn, "manual", "model", "m1")
        hub.emit(conn, "manual", "check", "c1")
        self.box.write_rules(BROKEN)
        hub.tick(conn)
        tasks = {t["rule"]: t for t in self.box.tasks().values()}
        self.assertNotIn("模型", tasks)  # 要起模型任务的事件先不派（不起、也不判失败），修好以后按新规则派
        self.assertEqual(conn.execute("select status from events where subject = 'm1'").fetchone()[0], "new")
        self.assertEqual(tasks["检查"]["status"], "done")  # 零花费的检查照跑
        self.assertEqual(self.box.claude_calls(), [])
        warnings = self.box.titled("rules.json 写错了")
        self.assertEqual(len(warnings), 1)
        self.assertIn("rules.json 写错了：Expecting property name", warnings[0])
        self.assertIn("模型任务暂停，零花费检查和通知照旧", warnings[0])
        self.assertIn("rules.lastgood.json", warnings[0])
        for _ in range(3):  # 同一个错误不重发
            hub.tick(conn)
        self.assertEqual(len(self.box.titled("rules.json 写错了")), 1)
        self.box.write_rules('{"rules": "坏了"}')  # 错误变了：再提醒一次
        hub.tick(conn)
        warnings = self.box.titled("rules.json 写错了")
        self.assertEqual(len(warnings), 2)
        self.assertIn("rules 应该是列表", warnings[1])
        self.assertEqual(self.box.claude_calls(), [])
        self.box.write_rules(basic_rules())  # 修好：发一次"恢复了"，留着的事件按新规则派，模型任务照常跑
        hub.tick(conn)
        recovered = self.box.titled("rules.json 恢复了")
        self.assertEqual(len(recovered), 1)
        self.assertIn("暂停期间留下的 1 个事件现在按新的规则派任务", recovered[0])
        tasks = {t["rule"]: t for t in self.box.tasks().values()}
        self.assertEqual(tasks["模型"]["status"], "done")
        self.assertEqual(len(self.box.claude_calls()), 1)
        hub.tick(conn)
        self.assertEqual(len(self.box.titled("rules.json 恢复了")), 1)
        self.box.write_rules(BROKEN)  # 修好以后再写坏同一个错误：照样提醒
        hub.tick(conn)
        self.assertEqual(len(self.box.titled("rules.json 写错了")), 3)

    def test_held_claude_task_does_not_block_checks(self):
        hub, conn = self.start(basic_rules())
        hub.tick(conn)
        claude_id = self.box.add_task(conn, "模型", "queued")  # 排在最前面
        unknown_rule_id = self.box.add_task(conn, "写坏的那份里才有的规则", "queued", kind="new")
        check_id = self.box.add_task(conn, "检查", "queued", kind="check")
        self.box.write_rules("{")
        rules, error = hub.load_rules()
        self.assertTrue(error)
        self.assertTrue(hub.run_next(conn, rules, checks_only=True))  # 跳过前两个，跑后面的检查
        self.assertFalse(hub.run_next(conn, rules, checks_only=True))  # 剩下的都挂着，不死循环
        tasks = self.box.tasks()
        self.assertEqual(tasks[check_id]["status"], "done")
        self.assertEqual(tasks[claude_id]["status"], "queued")
        self.assertEqual(tasks[unknown_rule_id]["status"], "queued")  # 不当成"规则已经不存在"判失败
        self.assertIsNone(tasks[claude_id]["started_at"])
        self.assertEqual(self.box.claude_calls(), [])

    def test_schedules_and_watches_keep_running_on_last_good(self):
        rules = basic_rules(
            schedules=[{"name": "每晚检查", "at": "00:00",
                        "event": {"source": "manual", "type": "check", "subject": "nightly"}}],
            watch=[{"file": "watched/list.json", "list_key": "items", "source": "manual", "type": "check"}])
        self.box.write_json("watched/list.json", {"items": [{"id": "a"}]})
        hub, conn = self.start(rules)
        hub.tick(conn)  # 第一次：定时只记时间，监视只记现状
        self.assertEqual(self.events(conn), [])
        slot = datetime.datetime.fromisoformat(hub.kv_get(conn, "schedule:每晚检查"))
        hub.kv_set(conn, "schedule:每晚检查", (slot - datetime.timedelta(days=1)).isoformat())  # 昨晚那一次没跑
        self.box.write_json("watched/list.json", {"items": [{"id": "a"}, {"id": "b"}]})
        self.box.write_rules(BROKEN)
        hub.tick(conn)
        self.assertEqual(self.events(conn), [f"nightly@{slot:%Y-%m-%d}", "b"])
        self.assertEqual([t["status"] for t in self.box.tasks().values()], ["done", "done"])
        self.assertEqual(len(self.box.titled("rules.json 写错了")), 1)

    def test_restart_uses_saved_last_good(self):
        hub, conn = self.start(basic_rules())
        hub.tick(conn)
        self.box.write_rules("这不是 JSON")
        restarted, conn2 = self.start()  # 新的进程：内存里什么都没有，只能用 state/rules.lastgood.json
        restarted.emit(conn2, "manual", "model", "m")
        restarted.emit(conn2, "manual", "check", "c")
        restarted.tick(conn2)
        tasks = {t["rule"]: t["status"] for t in self.box.tasks().values()}
        self.assertEqual(tasks, {"检查": "done"})  # 模型任务的事件留着，修好以后再派
        self.assertEqual(self.events_with_status(conn2, "new"), ["m"])
        self.assertIn("沿用上一份能用的规则", self.box.titled("rules.json 写错了")[0])

    def test_tightening_saved_half_done_is_not_bypassed(self):
        """回归：这次改的正是收紧（审批 auto 改成 ask），保存时多了个逗号。写坏期间来的事件不能按旧规则排进去，
        不然修好以后它照旧规则的 auto 直接起模型任务，绕过刚加的审批。"""
        hub, conn = self.start(basic_rules())
        hub.tick(conn)
        tightened = basic_rules()
        tightened["rules"][1]["approval"] = "ask"
        self.box.write_rules(json.dumps(tightened, ensure_ascii=False).replace('"rules":', '"rules":,', 1))
        hub.emit(conn, "manual", "model", "m")
        hub.tick(conn)
        self.assertEqual(self.box.tasks(), {})
        self.box.write_rules(tightened)
        hub.tick(conn)
        self.assertEqual(self.box.claude_calls(), [])
        self.assertEqual([t["status"] for t in self.box.tasks().values()], ["pending_approval"])
        self.assertEqual(len(self.box.titled("待你拍板")), 1)

    def test_subjects_added_while_broken(self):
        """回归：给模型规则加上 subjects（H1 那种收紧）时写坏了；写坏期间来的别的对象的事件，修好以后不能被这条规则接走。
        旧规则对不上的事件也不判"没有匹配的规则"，修好以后按新规则派。"""
        hub, conn = self.start(basic_rules())
        hub.tick(conn)
        tightened = basic_rules()
        tightened["rules"][1]["when"]["subjects"] = ["only-this"]
        tightened["rules"].append({"name": "新加的检查", "when": {"source": "manual", "types": ["new.check"]},
                                   "kind": "checks", "commands": [[sys.executable, "-c", "print(1)"]],
                                   "approval": "auto", "notify": "on_failure", "timeout_min": 1})
        self.box.write_rules(json.dumps(tightened, ensure_ascii=False)[:-1])
        hub.emit(conn, "manual", "model", "other-subject")
        hub.emit(conn, "manual", "new.check", "x")  # 旧规则里没有接它的规则
        hub.tick(conn)
        self.assertEqual(self.events_with_status(conn, "new"), ["other-subject", "x"])
        self.box.write_rules(tightened)
        hub.tick(conn)
        self.assertEqual(self.box.claude_calls(), [])
        self.assertEqual(self.events_with_status(conn, "unmatched"), ["other-subject"])
        self.assertEqual({t["rule"]: t["status"] for t in self.box.tasks().values()}, {"新加的检查": "done"})

    def events_with_status(self, conn, status):
        return [row["subject"] for row in conn.execute("select subject from events where status = ? order by id",
                                                       (status,))]

    def test_unusable_last_good_file_is_ignored(self):
        self.box.state.mkdir(parents=True)
        bad_files = ["{", "[]", json.dumps({"sha256": "x", "rules": {"rules": "坏的"}}),
                     json.dumps({"rules": basic_rules()}),  # 没有 sha256
                     json.dumps({"sha256": 5, "rules": basic_rules()})]
        self.box.write_rules(BROKEN)
        for content in bad_files:
            with self.subTest(content=content[:40]):
                (self.box.state / "rules.lastgood.json").write_text(content, encoding="utf-8")
                hub = self.box.load()
                rules, error = hub.load_rules()
                self.assertIsNone(rules)
                self.assertIn("Expecting", error)


class NotifyTests(Base):
    def test_notify_works_while_broken(self):
        self.box.write_rules(BROKEN)
        hub = self.box.load()
        hub.notify("测试标题", "正文", "success")  # 没有能用的规则：按默认渠道发，收件箱照写
        self.assertEqual(len(self.box.titled("测试标题")), 1)
        r = self.box.cli("test-notify")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.box.titled("中台测试")), 1)

    def test_notify_uses_last_good_channels(self):
        hub, _ = self.start(basic_rules(notify_channels=[]))  # 能用的这一份：一个渠道都不发
        hub.load_rules()
        self.box.write_rules(BROKEN)
        hub.notify("测试标题", "正文", "success")
        self.assertEqual(self.box.messages(), [])
        self.box.write_rules(basic_rules())  # 又能读了：照新的发
        hub.notify("测试标题", "正文", "success")
        self.assertEqual(len(self.box.titled("测试标题")), 1)

    def test_one_failing_channel_does_not_raise(self):
        self.box.write_rules(basic_rules(notify_channels=["inbox", "feishu"]))
        self.box.inbox.parent.mkdir(parents=True, exist_ok=True)
        self.box.inbox.write_text("收件箱的位置被一个文件占了", encoding="utf-8")
        (self.box.dir / "no-secrets.json").write_text("{", encoding="utf-8")  # 沙盒里的假密钥文件，写坏
        hub = self.box.load()
        hub.notify("测试标题", "正文", "warning")  # 两个渠道都出错，也不抛异常
        joined = "\n".join(self.box.logs)
        self.assertIn("写不了收件箱", joined)
        self.assertIn("飞书推送失败", joined)


class WatchTests(Base):
    WATCH = [{"file": "watched/a.json", "list_key": "items", "source": "manual", "type": "check"},
             {"file": "watched/b.json", "list_key": "items", "source": "manual", "type": "check"}]

    def key(self, name):
        return f"watch:{self.box.root / 'watched' / name}"

    def test_broken_watched_file_is_skipped_with_one_warning(self):
        self.box.write_json("watched/a.json", {"items": [{"id": "a1"}, {"id": "a2"}]})
        self.box.write_json("watched/b.json", {"items": [{"id": "b1"}]})
        hub, conn = self.start(basic_rules(watch=self.WATCH))
        hub.tick(conn)  # 第一次只记下现状
        before = hub.kv_get(conn, self.key("a.json"))
        self.assertEqual(sorted(json.loads(before)), ["a1", "a2"])
        self.box.write_json("watched/a.json", '{"items": [{"id": "a1"},')  # 写到一半
        self.box.write_json("watched/b.json", {"items": [{"id": "b1"}, {"id": "b2"}]})
        for _ in range(3):
            hub.tick(conn)  # 不抛异常
        self.assertEqual(hub.kv_get(conn, self.key("a.json")), before)  # 记下的状态不动
        self.assertEqual(self.events(conn), ["b2"])  # 另一个文件照常比对
        warnings = self.box.titled("监视的文件读不了")
        self.assertEqual(len(warnings), 1)
        self.assertIn("watched/a.json", warnings[0])
        self.box.write_json("watched/a.json", {"items": [{"id": "a1"}, {"id": "a2", "note": "改了"}, {"id": "a3"}]})
        hub.tick(conn)  # 修好：只有真改动的条目算新批准的
        self.assertEqual(self.events(conn), ["b2", "a2", "a3"])
        self.assertTrue(any("监视的文件恢复了" in line for line in self.box.logs))
        self.box.write_json("watched/a.json", "{")  # 再坏一次：照样提醒
        hub.tick(conn)
        self.assertEqual(len(self.box.titled("监视的文件读不了")), 2)

    def test_missing_watched_file_keeps_digests(self):
        self.box.write_json("watched/a.json", {"items": [{"id": "a1"}]})
        hub, conn = self.start(basic_rules(watch=self.WATCH[:1]))
        hub.tick(conn)
        before = hub.kv_get(conn, self.key("a.json"))
        self.assertEqual(list(json.loads(before)), ["a1"])
        (self.box.root / "watched" / "a.json").unlink()
        hub.tick(conn)
        hub.tick(conn)
        self.assertEqual(hub.kv_get(conn, self.key("a.json")), before)
        warnings = self.box.titled("监视的文件读不了")
        self.assertEqual(len(warnings), 1)
        self.assertIn("文件不见了", warnings[0])
        self.box.write_json("watched/a.json", {"items": [{"id": "a1"}]})  # 原样回来：不算新批准
        hub.tick(conn)
        self.assertEqual(self.events(conn), [])

    def test_watched_file_not_created_yet(self):
        """回归：第一次批准之前文件还不存在，不该报警；建出来以后里面的条目照常算新批准的。"""
        hub, conn = self.start(basic_rules(watch=self.WATCH[:1]))
        hub.tick(conn)
        hub.tick(conn)
        self.assertEqual(self.box.titled("监视的文件读不了"), [])
        self.assertEqual(hub.kv_get(conn, self.key("a.json")), "{}")
        self.box.write_json("watched/a.json", {"items": [{"id": "first"}]})
        hub.tick(conn)
        self.assertEqual(self.events(conn), ["first"])

    def test_wrong_shapes_are_errors(self):
        for content, expected in [("[]", "items 应该是条目列表"), ('{"items": {}}', "items 应该是条目列表"),
                                  ('{"items": [{"no_id": 1}]}', "字符串的 id"), ('{"items": [{"id": 5}]}', "字符串的 id"),
                                  ('{"items": ["a"]}', "字符串的 id")]:
            with self.subTest(content=content):
                box = Sandbox()
                self.addCleanup(box.cleanup)
                box.write_json("watched/a.json", {"items": [{"id": "a1"}]})
                box.write_rules(basic_rules(watch=self.WATCH[:1]))
                hub = box.load()
                conn = hub.connect()
                self.addCleanup(conn.close)
                hub.tick(conn)
                before = hub.kv_get(conn, f"watch:{box.root / 'watched' / 'a.json'}")
                self.assertEqual(list(json.loads(before)), ["a1"])
                box.write_json("watched/a.json", content)
                hub.tick(conn)
                self.assertEqual(hub.kv_get(conn, f"watch:{box.root / 'watched' / 'a.json'}"), before)
                warnings = box.titled("监视的文件读不了")
                self.assertEqual(len(warnings), 1)
                self.assertIn(expected, warnings[0])


if __name__ == "__main__":
    unittest.main()
