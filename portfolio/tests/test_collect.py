"""portfolio/bin 的测试：白名单、禁读名字、清洗、坏 JSON 沿用上一份、告警只推一次、论文体检的失败口径。

运行：PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s portfolio/tests -t portfolio/tests
"""

import builtins
import contextlib
import datetime
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_env  # noqa: E402
from fake_env import NOW, FakeEnv, load_script  # noqa: E402

lib = load_script("pflib")


def run_quiet(func, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = func(*args)
    return code, out.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = FakeEnv(Path(self.tmp.name))
        self.guard = lib.Guard(self.env.probe(), self.env.root, home=self.env.home)

    def tearDown(self):
        self.tmp.cleanup()

    def state_text(self):
        return "\n".join(p.read_text(encoding="utf-8", errors="replace")
                         for p in sorted(self.env.state.rglob("*")) if p.is_file())


# ---------- 白名单和禁读名字 ----------

class GuardTests(Base):
    def test_outside_whitelist_is_refused(self):
        for path in (self.env.outside / "STATUS.md", self.env.base / "elsewhere.txt", Path("/etc/hosts")):
            with self.assertRaises(lib.NotAllowed):
                self.guard.read_text(path)
            with self.assertRaises(lib.NotAllowed):
                self.guard.stat(path)

    def test_symlink_escaping_whitelist_is_refused(self):
        with self.assertRaises(lib.NotAllowed):
            self.guard.read_text(self.env.proj / "escape.json")

    def test_symlink_loop_is_refused(self):
        (self.env.proj / "loop_a").symlink_to(self.env.proj / "loop_b")
        (self.env.proj / "loop_b").symlink_to(self.env.proj / "loop_a")
        with self.assertRaises(lib.NotAllowed):
            self.guard.read_text(self.env.proj / "loop_a")

    def test_relative_path_is_refused(self):
        with self.assertRaises(lib.NotAllowed):
            self.guard.read_text("wy/proj/notes.json")

    def test_deny_names_are_skipped(self):
        for name in ("secret.txt", "my_token.json", "webhook.md", ".env", "credentials.json", "TOKENS/a.md"):
            path = self.env.proj / name
            fake_env.write(path, "x")
            with self.assertRaises(lib.NotAllowed, msg=name):
                self.guard.read_text(path)
        files, _ = self.guard.walk(self.env.proj)
        self.assertFalse([f for f in files if any(w in str(f).lower() for w in ("secret", "token", "webhook"))])

    def test_secret_lean_file_and_lake_are_not_read(self):
        stats = lib.lean_stats(self.guard, self.env.proj / "lean")
        self.assertEqual(stats["files"], 1)          # 只有 Proj.lean
        self.assertEqual(stats["sorry"], 0)          # secret_notes.lean 和 .lake 里的 sorry 都没算

    def test_mtime_only_root_cannot_be_read(self):
        note = self.env.claude_dir / "side-session-notes" / "local_abc" / "pilot.md"
        self.guard.stat(note)
        with self.assertRaises(lib.NotAllowed):
            self.guard.read_text(note)

    def test_auto_agent_patterns(self):
        root = self.env.root
        self.guard.check(root / "hub" / "state" / "hub.db")
        self.guard.check(root / "experiments" / "exp1" / "protocol.json")
        for bad in (root / "hub" / "secrets.local.json", root / "experiments" / "exp1" / "code" / "run.py",
                    root / "hub" / "hub.py", root / "experiments" / "approved_protocols.json" / ".." / ".." / "x"):
            with self.assertRaises(lib.NotAllowed, msg=str(bad)):
                self.guard.check(bad)

    def test_desktop_tasks_only_whitelisted_fields(self):
        tasks, errors = self.guard.desktop_tasks()
        self.assertEqual(errors, [])
        self.assertEqual({t["id"] for t in tasks}, {"dash", "extra"})   # acct-token 目录名里有 token，跳过
        for task in tasks:
            self.assertEqual(set(task), {"id", "displayName", "cronExpression", "enabled", "lastRunAt"})
        self.assertNotIn(fake_env.DESKTOP_LEAK, json.dumps(tasks))

    def test_state_store_cannot_escape(self):
        store = lib.StateStore(self.guard.state_dir)
        for rel in ("../registry.json", "/tmp/x.json", "a/../../x.json"):
            with self.assertRaises(lib.NotAllowed):
                store.write_json(rel, {})

    def test_bad_probe_is_rejected(self):
        bad = self.env.probe()
        bad["auto_agent_reads"] = ["../outside/*"]
        path = self.env.base / "probe.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaises(lib.ProbeError):
            lib.load_probe(path)
        bad = self.env.probe()
        bad["write_root"] = "hub"
        with self.assertRaises(lib.ProbeError):
            lib.Guard(bad, self.env.root)


# ---------- 清洗 ----------

class SanitizeTests(unittest.TestCase):
    def test_masks_sensitive_things(self):
        text = ("服务器 10.20.5.11:22，ssh me@box.lab 或 root@gpu1；推送 https://open.feishu.cn/open-apis/bot/v2/hook/abc-123；"
                "看 https://claude.ai/artifact/XYZ 和 claude.ai/chat/1；密钥 sk-abcdefghijklmnop1234，token=abc123，"
                "Bearer abcdefghijklmnopqrstuvwxyz；v6 fe80::1:2:3 和 2001:db8:0:0:0:0:2:1")
        clean = lib.sanitize_text(text)
        for leak in ("10.20.5.11", "me@box", "root@gpu1", "feishu.cn", "claude.ai", "sk-abcdefghijklmnop1234",
                     "abc123", "abcdefghijklmnopqrstuvwxyz", "fe80::1", "2001:db8"):
            self.assertNotIn(leak, clean, leak)

    def test_masks_bare_hooks_ids_half_ips_and_chinese_keys(self):
        text = ("推送 open.feishu.cn/open-apis/bot/v2/hook/PF-HOOK-1 和 hooks.slack.com/services/T0/B0/x；"
                "看板 DemoId9988776655443322；共享 GPU 服务器（文档里叫 60.171）；地址 10.12；"
                "token：abc123xyz，密码：hunter2，令牌＝zz998877")
        clean = lib.sanitize_text(text)
        for leak in ("PF-HOOK-1", "feishu.cn", "slack.com", "DemoId9988776655443322", "60.171", "10.12", "abc123xyz",
                     "hunter2", "zz998877"):
            self.assertNotIn(leak, clean, leak)
        kept = ("均值 3.5259，服务器 gpu1 上 2.5 小时，arxiv.org/abs/2501.00001，README.md/x，"
                "E0_FG15K_GlobalPlusSubtask_Raw15K，token 数 128000，sha 9f86d081884c7d659a2feaa0c55ad015")
        self.assertEqual(lib.sanitize_text(kept), kept)

    def test_keeps_ordinary_numbers_and_links(self):
        text = ("均值 3.5259，区间 [−0.026, +0.005]，0.11 [0.05, 0.20]，Lean v4.35.0，时间 2026-11-03T05:00:00，"
                "17:44 HKT，arXiv https://arxiv.org/abs/2506.04761，路径 /mnt/data/demo-proj")
        self.assertEqual(lib.sanitize_text(text), text)

    def test_bare_claude_domain_mention(self):
        self.assertEqual(lib.sanitize_text("不放 claude.ai 链接"), "不放 Claude 网页 链接")

    def test_sanitize_recurses(self):
        data = {"a": ["10.1.2.3", {"b": "x@y.z"}], "n": 3}
        self.assertEqual(lib.sanitize(data), {"a": ["<IP>", {"b": "<用户@主机>"}], "n": 3})


# ---------- 解析 ----------

class ParserTests(unittest.TestCase):
    def test_overview_decisions(self):
        parsed = lib.parse_overview_decisions(fake_env.OVERVIEW)
        alpha = {row["id"]: row for row in parsed["alpha"]}
        self.assertEqual(set(alpha), {"A1", "A2", "A3"})          # 尾逗号也能解析
        self.assertTrue(alpha["A2"]["resolved"])                  # 以"已定"开头算已定
        self.assertFalse(alpha["A3"]["resolved"])
        self.assertTrue(alpha["A3"]["done_like"])                 # "已做完"单独标出来，但不算已定
        self.assertEqual([r["id"] for r in parsed["beta"]], ["B1"])

    def test_overview_without_data_fails(self):
        with self.assertRaises(lib.ParseError):
            lib.parse_overview_decisions("<html>no data</html>")

    def test_status_records(self):
        records = lib.parse_status_records(fake_env.STATUS_MD)
        latest = max(records, key=lambda r: r[0])
        self.assertEqual(latest[0], datetime.datetime(2026, 11, 3, 4, 51))
        self.assertTrue(latest[1].startswith("新结果"))
        old = min(records, key=lambda r: r[0])
        self.assertEqual(old[0], datetime.datetime(2026, 10, 30, 0, 30))
        self.assertEqual(old[1], "旧记录")

    def test_extract_asof(self):
        today = datetime.date(2026, 11, 3)
        readme = "# x\n最后更新：2026-10-21 20:30。\n后面 截至北京 10-29。"
        self.assertEqual(lib.extract_asof(readme, today), datetime.date(2026, 10, 21))
        self.assertEqual(lib.extract_asof(fake_env.OVERVIEW, today, 'id="digest"'), datetime.date(2026, 10, 30))
        self.assertIsNone(lib.extract_asof("截至北京 10-30", today, "没有这个锚点"))

    def test_bib_and_pending(self):
        stats = lib.bib_stats(fake_env.REFS_BIB)
        self.assertEqual(stats, {"bib_total": 3, "bib_verify": 1, "bib_verify_mentions": 2})
        self.assertEqual(lib.count_pending(fake_env.SECTION_A), 3)   # 注释行不算，同一行两次算一行
        self.assertEqual(lib.count_pending(fake_env.MACROS_TEX), 0)  # 定义宏的行不算

    def test_lean_comments_and_strings(self):
        self.assertEqual(lib._SORRY.findall(lib.strip_lean_comments(fake_env.LEAN_OK)), [])
        self.assertEqual(len(lib._SORRY.findall(lib.strip_lean_comments(fake_env.LEAN_SORRY))), 1)

    def test_cron_next(self):
        now = datetime.datetime(2026, 11, 3, 5, 0)
        self.assertEqual(lib.cron_next("0 17 * * *", now), datetime.datetime(2026, 11, 3, 17, 0))
        self.assertEqual(lib.cron_next("20 2,10,18 * * *", now), datetime.datetime(2026, 11, 3, 10, 20))
        self.assertEqual(lib.cron_next("0 9 * * 1", now), datetime.datetime(2026, 11, 9, 9, 0))  # 11-03 是周二
        self.assertEqual(lib.cron_next("*/10 * * * *", now), datetime.datetime(2026, 11, 3, 5, 10))
        self.assertIsNone(lib.cron_next("@reboot", now))
        self.assertIsNone(lib.cron_next("0 0 1 * *", now))      # 不支持的写法返回 None，不乱猜
        self.assertEqual(lib.cron_period_hours("0 17 * * *", now), 24.0)


# ---------- 采集 ----------

class CollectTests(Base):
    def test_snapshot_contents(self):
        code, snap = self.env.collect()
        self.assertEqual(code, 0)
        alpha, beta = snap["projects"]["alpha"], snap["projects"]["beta"]
        self.assertEqual(alpha["decisions"]["pending_overview"], 2)
        self.assertEqual(alpha["decisions"]["pending"], 3)          # 加上登记表的 AX-1
        self.assertEqual(alpha["decisions"]["resolved"], 1)
        self.assertEqual(alpha["decisions"]["done_like"], 1)
        self.assertEqual(beta["decisions"]["pending"], 1)
        self.assertEqual(snap["totals"]["decisions_pending"], 3 + 1 + 1)
        doc = alpha["status_docs"][0]
        self.assertEqual(doc["last_record_at"], "2026-11-03T04:51:00")
        self.assertTrue(alpha["status_json"]["outdated"])           # STATUS 比 status.json 引用的那版新
        paper = beta["papers"][0]
        self.assertEqual((paper["pages_total"], paper["pages_main"], paper["appendix_from"]), (12, 10, 11))
        self.assertTrue(paper["over_limit"])
        self.assertEqual((paper["pending_lines"], paper["bib_total"], paper["bib_verify"]), (3, 3, 1))
        self.assertFalse(paper["sources_newer_than_build"])
        self.assertEqual(beta["lean"][0]["sorry"], 0)
        self.assertEqual(beta["competition"]["competition"]["submissions_used"], 2)
        self.assertEqual(beta["competition"]["submissions_left"], 18)
        self.assertNotIn("private_note", beta["competition"]["competition"])
        self.assertEqual(snap["local"]["claude_limit_hit_at"], "2026-11-03T01:55:06")
        self.assertEqual(snap["local"]["claude_limit_task"], 1)
        self.assertIsNotNone(snap["local"]["disk_free_gb"])
        ev = alpha["evidence"]
        self.assertEqual(ev["totals"], {"E-A": 1, "E-R": 1, "E-X": 1, "E-U": 0})
        self.assertEqual(ev["verified"], ["alpha.ea"])
        self.assertEqual(ev["pending_confirm"], 1)
        autos = {a["id"]: a for a in snap["automations"]["items"]}
        self.assertEqual(autos["desk-dash"]["source"], "实测")
        self.assertTrue(autos["desk-dash"]["alive"])
        # 中台规则的"上次运行"取任务表（真的起了的任务），不取 kv 表里的计划时刻
        self.assertEqual((autos["hub-nightly"]["last_run"], autos["hub-nightly"]["last_status"],
                          autos["hub-nightly"]["last_task"]), ("2026-11-03T02:00:08", "done", 2))
        self.assertEqual((autos["hub-arxiv"]["last_run"], autos["hub-arxiv"]["last_status"]), (None, "never"))
        self.assertIsNotNone(autos["hub-arxiv"]["next_run"])
        self.assertIsNone(autos["patrol"]["next_run"])             # 计划中（还没装）：没有下次运行
        self.assertIn("desk:extra", autos)                          # 没登记的桌面任务也列出来
        docs = {d["label"]: d for d in snap["hq"]["docs"]}
        self.assertEqual(docs["README"]["declared_asof"], "2026-10-21")
        self.assertEqual(docs["图谱首页"]["declared_asof"], "2026-10-30")
        self.assertTrue(snap["collector"]["baseline_run"])

    def test_never_reads_outside_whitelist(self):
        opened = []
        real_os_open, real_open, real_connect = os.open, builtins.open, sqlite3.connect

        def track_os_open(path, *args, **kwargs):
            opened.append(str(path))
            return real_os_open(path, *args, **kwargs)

        def track_open(file, *args, **kwargs):
            if isinstance(file, (str, bytes, os.PathLike)):
                opened.append(os.fsdecode(file))
            return real_open(file, *args, **kwargs)

        def track_connect(database, *args, **kwargs):
            opened.append(str(database))
            return real_connect(database, *args, **kwargs)

        with mock.patch("os.open", track_os_open), mock.patch("builtins.open", track_open), \
                mock.patch("io.open", track_open), mock.patch("sqlite3.connect", track_connect):
            code, snap = self.env.collect()
        self.assertEqual(code, 0)
        base = str(self.env.base)
        allowed = [str(self.env.manager), str(self.env.proj), str(self.env.root / "portfolio"),
                   str(self.env.root / "hub" / "state" / "hub.db"), str(self.env.root / "experiments"),
                   str(self.env.claude_dir / "claude-code-sessions" / "acct1")]
        inside = [p for p in opened if base in p]
        self.assertTrue(inside)
        for path in inside:
            self.assertTrue(any(a in path for a in allowed), path)
            self.assertNotIn(str(self.env.outside), path)
            low = path.lower()
            for word in ("secret", "token", "webhook"):
                self.assertNotIn(word, low, path)
            self.assertNotIn("side-session-notes", path)      # 只看修改时间，不打开
            self.assertNotIn("/code/", path)
        errors = json.dumps(snap["collector"]["errors"], ensure_ascii=False)
        self.assertIn("白名单外的 STATUS", errors)
        self.assertIn("禁读名字", errors)
        self.assertIn("逃出白名单的链接", errors)

    def test_outputs_are_sanitized(self):
        self.env.collect()
        text = self.state_text()
        for leak in fake_env.LEAKS:
            self.assertNotIn(leak, text, leak)

    def test_only_writes_portfolio_state(self):
        def tree(*folders):
            out = {}
            for folder in folders:
                for path in folder.rglob("*"):
                    if path.is_file() and self.env.state not in path.parents:
                        out[str(path)] = (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
            return out
        before = tree(self.env.root, self.env.wy, self.env.outside, self.env.home)
        self.env.collect()
        after = tree(self.env.root, self.env.wy, self.env.outside, self.env.home)
        self.assertEqual(before, after)
        self.assertFalse(list(fake_env.BIN.glob("__pycache__")))

    def test_bad_json_keeps_previous(self):
        self.env.collect()
        (self.env.proj / "notes.json").write_text("{坏了", encoding="utf-8")
        (self.env.root / "portfolio" / "projects" / "alpha" / "status.json").write_text("{坏了", encoding="utf-8")
        overview = self.env.manager / "overview.html"
        overview.write_text(overview.read_text(encoding="utf-8").replace("const DATA", "const NOPE"), encoding="utf-8")
        code, snap = self.env.collect(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(code, 0)
        beta, alpha = snap["projects"]["beta"], snap["projects"]["alpha"]
        self.assertTrue(beta["competition"]["stale"])
        self.assertEqual(beta["competition"]["competition"]["submissions_used"], 2)
        self.assertTrue(alpha["status_json"]["from_lastgood"])
        self.assertEqual(alpha["status_json"]["lines"], {"alpha.main": "waiting_result"})
        good = json.loads((self.env.state / "lastgood" / "projects" / "alpha" / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(good["key"], "alpha")
        self.assertTrue(alpha["decisions"]["stale"])
        self.assertEqual(alpha["decisions"]["pending_overview"], 2)
        keys = [e["key"] for e in self.env.alerts()["events"]]
        self.assertIn("source_error:overview.html", keys)
        # 坏掉的登记表也沿用上一份
        (self.env.root / "portfolio" / "registry.json").write_text("[]", encoding="utf-8")
        code, snap = self.env.collect(NOW + datetime.timedelta(minutes=20))
        self.assertFalse(snap["registry"]["ok"])
        self.assertTrue(snap["registry"]["from_lastgood"])
        self.assertEqual(set(snap["projects"]), {"alpha", "beta"})

    def test_one_broken_project_does_not_stop_others(self):
        self.env.collect()
        registry = self.env.registry()
        registry["projects"][0]["lines"].append({"name": "没有 id 的主线"})   # 会让这个项目的采集出错
        fake_env.write_json(self.env.root / "portfolio" / "registry.json", registry)
        code, snap = self.env.collect(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(code, 0)
        self.assertTrue(snap["projects"]["alpha"]["stale"])                 # 沿用上一份
        self.assertEqual(snap["projects"]["alpha"]["decisions"]["pending_overview"], 2)
        self.assertNotIn("stale", snap["projects"]["beta"])                 # 别的项目照常
        self.assertIn("项目 alpha", json.dumps(snap["collector"]["errors"], ensure_ascii=False))

    def test_ea_is_downgraded_when_protocol_changes(self):
        protocol = self.env.root / "experiments" / "exp1" / "protocol.json"
        protocol.write_text(protocol.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        _, snap = self.env.collect()
        ev = snap["projects"]["alpha"]["evidence"]
        self.assertEqual(ev["totals"]["E-A"], 0)
        self.assertEqual(ev["downgraded"][0]["to"], "E-X")
        levels = {e["key"]: e["level"] for e in self.env.alerts()["events"]}
        self.assertEqual(levels.get("evidence_downgrade:alpha.ea"), "red")

    def test_new_decision_is_flagged_only_after_baseline(self):
        self.env.collect()
        self.assertFalse([e for e in self.env.alerts()["events"] if e["key"].startswith("decision_new")])
        overview = self.env.manager / "overview.html"
        text = overview.read_text(encoding="utf-8").replace(
            '["A1", "第一件要不要做？", "建议：做。"],', '["A1", "第一件要不要做？", "建议：做。"],\n      ["A9", "新问题？", "建议：等等"],')
        overview.write_text(text, encoding="utf-8")
        _, snap = self.env.collect(NOW + datetime.timedelta(minutes=10))
        keys = [e["key"] for e in self.env.alerts()["events"]]
        self.assertEqual(keys.count("decision_new:alpha:A9"), 1)
        self.assertIn({"kind": "decision-raised", "project": "alpha", "id": "A9"}, snap["changes"])


# ---------- 告警只推一次 ----------

class AlertTests(Base):
    def notify(self, *extra, now=NOW):
        module = load_script("notify_pending")
        return run_quiet(module.main, self.env.args(*extra, now=now))

    def test_alert_pushed_once(self):
        self.env.make_stale()
        self.env.collect()
        events = self.env.alerts()["events"]
        stale = [e for e in events if e["key"] == "stale_activity:alpha"]
        self.assertEqual(len(stale), 1)
        self.assertIn("在等：等种子", stale[0]["text"])
        code, out = self.notify()
        self.assertEqual(code, 1)
        self.assertEqual(sum(1 for line in out.splitlines() if line.startswith("[失败]")), len(events))
        code, out = self.notify(now=NOW + datetime.timedelta(minutes=5))
        self.assertEqual(code, 0)
        self.assertNotIn("[失败]", out)
        # 异常还在：采集器不再追加同一条，已有条目一个字都不改
        before = json.dumps(events, sort_keys=True)
        self.env.collect(NOW + datetime.timedelta(minutes=10))
        after_events = self.env.alerts()["events"]
        self.assertEqual(json.dumps(after_events[:len(events)], sort_keys=True), before)
        self.assertEqual([e for e in after_events if e["key"] == "stale_activity:alpha"], stale)
        code, out = self.notify(now=NOW + datetime.timedelta(minutes=15))
        self.assertEqual(code, 0)

    def test_dry_run_does_not_mark(self):
        self.env.make_stale()
        self.env.collect()
        self.assertEqual(self.notify("--dry-run")[0], 1)
        self.assertEqual(self.notify()[0], 1)
        self.assertEqual(self.notify()[0], 0)

    def test_condition_cleared_and_back(self):
        self.env.make_stale()
        self.env.collect()
        status = self.env.manager / "projects" / "alpha" / "STATUS.md"
        fake_env.set_mtime(status, NOW + datetime.timedelta(hours=1))
        self.env.collect(NOW + datetime.timedelta(hours=1))           # 恢复了
        fake_env.set_mtime(status, NOW - datetime.timedelta(hours=100))
        self.env.collect(NOW + datetime.timedelta(hours=2))           # 2 小时后又停摆：不重复告警
        keys = [e["key"] for e in self.env.alerts()["events"]]
        self.assertEqual(keys.count("stale_activity:alpha"), 1)
        fake_env.set_mtime(status, NOW + datetime.timedelta(hours=3))
        self.env.collect(NOW + datetime.timedelta(hours=3))
        fake_env.set_mtime(status, NOW - datetime.timedelta(hours=100))
        self.env.collect(NOW + datetime.timedelta(hours=30))          # 隔了一天以上再出现：重新告警
        keys = [e["key"] for e in self.env.alerts()["events"]]
        self.assertEqual(keys.count("stale_activity:alpha"), 2)

    def test_more_than_five_are_condensed(self):
        store = lib.StateStore(self.guard.state_dir)
        events = [{"id": f"a-{i}", "key": f"k{i}", "level": "yellow", "project": None,
                   "text": f"第 {i} 条 10.9.8.7", "at": NOW.isoformat()} for i in range(7)]
        store.write_json("events/alerts.json", {"version": 1, "events": events})
        code, out = self.notify()
        lines = [line for line in out.splitlines() if line.startswith("[失败]")]
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 5)
        self.assertIn("另有 3 条", lines[-1])
        self.assertNotIn("10.9.8.7", out)
        self.assertEqual(self.notify()[0], 0)

    def test_old_alerts_are_not_pushed(self):
        store = lib.StateStore(self.guard.state_dir)
        old = (NOW - datetime.timedelta(hours=30)).isoformat()
        store.write_json("events/alerts.json", {"version": 1, "events": [
            {"id": "a-old", "key": "k", "level": "red", "text": "很久以前", "at": old}]})
        code, out = self.notify()
        self.assertEqual(code, 0)
        self.assertIn("过期没推", out)
        notified = store.read_json("events/notified.json")
        self.assertFalse(notified["ids"]["a-old"]["pushed"])

    def test_prefix_after_h8(self):
        self.env.make_stale()
        self.env.collect()
        code, out = self.notify("--prefix", "通知")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("[通知]"))

    def test_alerts_file_is_safe_for_hub_watch(self):
        """中台的 scan_watches 要求：顶层是对象、events 是列表、每条都有 id；条目一改就会再发一次事件。"""
        self.env.make_stale()
        self.env.collect()
        doc = self.env.alerts()
        self.assertIsInstance(doc, dict)
        digests = {e["id"]: hashlib.sha256(json.dumps(e, sort_keys=True).encode()).hexdigest() for e in doc["events"]}
        self.assertTrue(digests)
        self.env.collect(NOW + datetime.timedelta(minutes=10))
        again = {e["id"]: hashlib.sha256(json.dumps(e, sort_keys=True).encode()).hexdigest()
                 for e in self.env.alerts()["events"]}
        for key, value in digests.items():
            self.assertEqual(again[key], value)
        self.assertFalse(list((self.env.state / "events").glob(".*.tmp")))


# ---------- 论文体检 ----------

class PaperHealthTests(Base):
    def health(self, *extra):
        module = load_script("paper_health")
        return run_quiet(module.main, self.env.args("--all", *extra))

    def set_paper(self, **changes):
        registry = self.env.registry()
        registry["projects"][1]["outputs"]["papers"][0].update(changes)
        fake_env.write_json(self.env.root / "portfolio" / "registry.json", registry)

    def test_over_page_limit_is_not_a_failure(self):
        code, out = self.health()
        self.assertEqual(code, 0, out)
        self.assertIn("12 页", out)
        self.assertIn("上限 8", out)
        self.assertNotIn("[失败]", out)
        saved = json.loads((self.env.state / "paper_health.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["papers"][0]["over_limit"])

    def test_no_build_is_not_a_failure(self):
        (self.env.paper / "main.log").unlink()
        (self.env.paper / "main.aux").unlink()
        code, out = self.health()
        self.assertEqual(code, 0, out)
        self.assertIn("还没有构建产物", out)

    def test_missing_directory_fails(self):
        self.set_paper(dir=str(self.env.proj / "no-such-paper"))
        code, out = self.health()
        self.assertEqual(code, 1)
        self.assertIn("[失败] beta-main", out)

    def test_missing_input_fails(self):
        (self.env.paper / "sections" / "a.tex").unlink()
        code, out = self.health()
        self.assertEqual(code, 1)
        self.assertIn("a.tex", out)

    def test_directory_outside_whitelist_fails(self):
        fake_env.write(self.env.outside / "paper" / "main.tex", "x")
        self.set_paper(dir=str(self.env.outside / "paper"))
        code, out = self.health()
        self.assertEqual(code, 1)
        self.assertIn("白名单", out)
        self.assertNotIn(fake_env.OUTSIDE_MARKER, out)

    def test_sources_newer_than_build_is_reported_not_failed(self):
        fake_env.set_mtime(self.env.paper / "sections" / "a.tex", NOW)
        code, out = self.health()
        self.assertEqual(code, 0)
        self.assertIn("源文件比构建产物新", out)


if __name__ == "__main__":
    unittest.main()
