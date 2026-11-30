"""/api/state 的 portfolio 字段（项目群岛，docs/town-projects-plan.md §2.6–§2.8）的测试。

覆盖：字段契约、九列工位换算、天数和时区、截止拥堵段、健康度、接管等级、证据只降不升、待拍板事项、
portfolio 为空、快照缺失或过期、主机连不上、同一台机器混着多个项目、归档的主线、status.json 写坏沿用上一份、
路径穿越、绝不读也绝不返回 secrets、输出里没有 claude.ai / IP / user@host / webhook、登记 300 KB 时 200 毫秒内返回。

运行：python3 -m unittest discover town/tests
"""

import datetime
import http.client
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOWN_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOWN_DIR))

import fake_portfolio as fpf  # noqa: E402
import fake_project as fp  # noqa: E402
import server as town  # noqa: E402

NOW = fpf.NOW
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
PORTFOLIO_KEYS = {"enabled", "ok", "error", "registry_as_of", "snapshot_at", "stale", "projects", "deadlines",
                  "congestion", "hosts", "links", "automations", "alerts", "local", "totals", "hq", "chat_rooms"}
PROJECT_KEYS = {"key", "short", "name", "color", "plate", "kind", "health", "health_icons", "headline",
                "last_activity_at", "stale_hours", "next_deadline", "decisions", "takeover", "lines", "papers", "lean",
                "negatives", "artifacts"}  # §2.6 列出的字段，一个都不能少（可以多）
LINE_KEYS = {"id", "name", "track", "evidence", "stations", "state", "driver", "driver_ref", "level_now",
             "level_target", "blockers", "jobs", "source"}
PAPER_KEYS = {"id", "pages_total", "pages_main", "page_limit", "pending_lines", "bib_total", "bib_verify", "built_at",
              "sources_newer_than_build", "source"}
DEADLINE_KEYS = {"id", "project", "label", "at_local", "tz", "days_left", "certainty", "alt"}
HOST_KEYS = {"alias", "label", "polled", "ok", "checked_at", "gpus", "host_mem", "disk", "watchdog"}
GPU_KEYS = {"index", "assigned", "actual", "util", "used_mib", "total_mib"}
AUTOMATION_KEYS = {"id", "name", "owner", "where", "cron", "enabled", "last_run", "next_run", "writes", "alive"}
TOTALS_KEYS = {"decisions_pending", "stale_projects", "gpus_in_use", "gpus_total"}
HEALTH = {"running", "waiting_result", "waiting_user", "waiting_gpu", "paused", "stale", "blocked", "unknown"}
STATIONS = {"none", "planned", "external", "active", "blocked", "paused", "done", "verified", "failed", "closed"}
LEAK_MARKERS = [fpf.IP_MARKER, fpf.IPV6_MARKER, fpf.EMAIL_MARKER, fpf.USER_HOST_MARKER, fpf.CLAUDE_MARKER,
                fpf.WEBHOOK_MARKER, fpf.TOKEN_MARKER, fpf.SECRET_FILE_MARKER, fpf.OVERLEAF_MARKER, fp.SECRET_MARKER,
                "claude.ai"]

SECRET_OPENS = []
WATCH_SECRETS = threading.Event()


def _audit(event, args):
    if event != "open" or not WATCH_SECRETS.is_set() or not args or args[0] is None or isinstance(args[0], int):
        return
    try:
        name = os.fsdecode(os.fspath(args[0]))
    except TypeError:
        return
    if "secret" in name.lower() and "town-pf-" in name:
        SECRET_OPENS.append(name)


sys.addaudithook(_audit)


def new_dir(prefix):
    return Path(tempfile.mkdtemp(prefix=f"town-pf-{prefix}-")).resolve()


def test_config():
    return json.loads(json.dumps(town.DEFAULT_CONFIG))


def make_town(root, launchctl, **options):
    options.setdefault("remote_enabled", False)
    return town.Town(root, test_config(), now_fn=lambda: NOW, launchctl_cmd=[str(launchctl)],
                     local_tz=fpf.LOCAL_TZ, **options)


def check_portfolio(tc, p):
    """§2.6 的字段名、取值和类型。"""
    tc.assertEqual(set(p), PORTFOLIO_KEYS)
    tc.assertIsInstance(p["enabled"], bool)
    for project in p["projects"]:
        tc.assertTrue(PROJECT_KEYS <= set(project), PROJECT_KEYS - set(project))
        tc.assertIn(project["health"], HEALTH)
        tc.assertTrue(set(project["health_icons"]) <= HEALTH)
        tc.assertNotIn(project["health"], project["health_icons"])
        tc.assertEqual(set(project["decisions"]) >= {"pending", "source", "items"}, True)
        tc.assertEqual(set(project["takeover"]), {"hub_lines", "lines"})
        tc.assertEqual(set(project["lean"]) >= {"gate_passed", "sorry"}, True)
        for line in project["lines"]:
            tc.assertTrue(LINE_KEYS <= set(line), LINE_KEYS - set(line))
            tc.assertEqual(len(line["stations"]), 9)
            tc.assertTrue(set(line["stations"]) <= STATIONS)
            tc.assertEqual(set(line["evidence"]), {"E-A", "E-R", "E-X", "E-U"})
            tc.assertIn(line["level_now"], ("L0", "L1", "L2", "L3"))
            for blocker in line["blockers"]:
                tc.assertTrue({"kind", "text"} <= set(blocker))
        for paper in project["papers"]:
            tc.assertTrue(PAPER_KEYS <= set(paper))
        if project["next_deadline"] is not None:
            tc.assertTrue({"id", "label", "days_left", "certainty"} <= set(project["next_deadline"]))
        for value in (project["last_activity_at"],):
            tc.assertTrue(value is None or TIME_RE.match(value))
    for deadline in p["deadlines"]:
        tc.assertTrue(DEADLINE_KEYS <= set(deadline))
        tc.assertRegex(deadline["at_local"], TIME_RE)
        tc.assertIsInstance(deadline["alt"], list)
    for span in p["congestion"]:
        tc.assertEqual(set(span), {"from", "to", "count"})
    for host in p["hosts"]:
        tc.assertTrue(HOST_KEYS <= set(host))
        for gpu in host["gpus"]:
            tc.assertTrue(GPU_KEYS <= set(gpu))
    for item in p["automations"]:
        tc.assertTrue(AUTOMATION_KEYS <= set(item))
    for alert in p["alerts"]:
        tc.assertTrue({"id", "level", "text"} <= set(alert))
        tc.assertIn(alert["level"], ("red", "amber", "info"))
    tc.assertTrue({"disk_free_gb", "claude_limit_hit_at"} <= set(p["local"]))
    tc.assertTrue(TOTALS_KEYS <= set(p["totals"]))
    for room in p["chat_rooms"]:
        tc.assertEqual(set(room), {"key", "name", "running", "waiting"})  # 不带目录；waiting 只是个数（完整模式在等你确认的）
        tc.assertIsInstance(room["waiting"], int)
    for value in (p["registry_as_of"], p["snapshot_at"]):
        tc.assertTrue(value is None or TIME_RE.match(value), value)
    json.dumps(p, allow_nan=False)


def no_leaks(tc, text):
    for marker in LEAK_MARKERS:
        tc.assertNotIn(marker, text, marker)
    tc.assertNotIn(fpf.HOME + "/", text)  # 家目录写成 ~
    tc.assertIsNone(re.search(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", text))


def by(items, key, value):
    return next(item for item in items if item[key] == value)


FIX = {}


def setUpModule():
    town.warn = lambda message: None
    base = new_dir("main")
    root = fp.build_project(base / "project")
    fpf.build_portfolio(root)
    launchctl = fp.fake_launchctl(base / "bin", "pid")
    FIX.update(base=base, root=root, launchctl=launchctl)
    WATCH_SECRETS.set()
    FIX["state"] = make_town(root, launchctl).snapshot()
    WATCH_SECRETS.clear()


def tearDownModule():
    shutil.rmtree(FIX["base"], ignore_errors=True)


class ContentTests(unittest.TestCase):
    """真实格式的假登记：每个数都和设计文档里的一致。"""

    @classmethod
    def setUpClass(cls):
        cls.p = FIX["state"]["portfolio"]
        cls.projects = {project["key"]: project for project in cls.p["projects"]}

    def test_contract(self):
        check_portfolio(self, self.p)
        self.assertTrue(self.p["enabled"])
        self.assertTrue(self.p["ok"], self.p["error"])
        self.assertIsNone(self.p["error"])

    def test_times(self):
        self.assertEqual(self.p["registry_as_of"], "2026-11-03T04:00:00")  # 北京 20:00 = 本机 04:00
        self.assertEqual(self.p["snapshot_at"], "2026-11-03T04:10:00")
        self.assertFalse(self.p["stale"])

    def test_projects(self):
        self.assertEqual(list(self.projects), ["alpha", "beta", "gamma", "delta"])  # 路径穿越和重复的都丢掉
        acl = self.projects["alpha"]
        self.assertEqual((acl["short"], acl["name"], acl["color"], acl["plate"], acl["kind"]),
                         ("Alpha", "项目 Alpha（分层记忆）", "#2aa198", "nw", "paper"))
        self.assertEqual(acl["headline"], "G-B 暂判过线，等基线剩余种子终判")
        self.assertEqual(acl["last_activity_at"], "2026-11-02T20:46:00")
        self.assertEqual(acl["stale_hours"], 7)

    def test_days_left_and_time_zones(self):
        deadlines = {d["id"]: d for d in self.p["deadlines"]}
        expected = {"delta-prelim": (30, "2026-12-03T08:00:00"),  # 北京 12-03 当天结束 = 本机 12-03 08:00
                    "alpha-submit": (62, "2027-01-05T03:59:00"),     # AoE 01-04 23:59 = UTC 01-05 11:59
                    "beta-submit": (118, "2027-03-01T08:00:00"), "gamma-submit": (118, "2027-03-01T08:00:00"),
                    "beta-freeze": (89, "2027-01-31T08:00:00"), "alpha-gc": (12, "2026-11-15T08:00:00"),
                    "alpha-old": (-13, "2026-10-21T09:00:00")}  # 10-21 时还是夏令时
        for ident, (days, at_local) in expected.items():
            self.assertEqual((deadlines[ident]["days_left"], deadlines[ident]["at_local"]), (days, at_local), ident)
        self.assertEqual(deadlines["alpha-submit"]["tz"], "AoE")
        self.assertEqual(deadlines["beta-freeze"]["tz"], "Asia/Shanghai")  # 没写时区按北京时间
        self.assertEqual(deadlines["alpha-freeze"]["alt"], ["2026-12-01"])
        self.assertEqual(deadlines["alpha-freeze"]["certainty"], "conflict")
        self.assertNotIn("bad date", deadlines)
        self.assertEqual([d["at_local"] for d in self.p["deadlines"]], sorted(d["at_local"] for d in self.p["deadlines"]))

    def test_next_deadline_prefers_hard_deadlines(self):
        nxt = {key: (p["next_deadline"]["id"], p["next_deadline"]["days_left"]) for key, p in self.projects.items()}
        self.assertEqual(nxt, {"alpha": ("alpha-submit", 62), "beta": ("beta-submit", 118), "gamma": ("gamma-submit", 118),
                               "delta": ("delta-prelim", 30)})

    def test_congestion(self):
        # 12-01（ACL 冻结的另一说）、12-03 初赛、12-04/12-10 决赛两说、12-15 两个冻结：4 个截止
        self.assertEqual(self.p["congestion"], [{"from": "2026-12-01", "to": "2026-12-15", "count": 4}])

    def test_stations_nine_columns(self):
        acl = {line["id"]: line for line in self.projects["alpha"]["lines"]}
        # 登记里 audit 写了 verified，但这是既有轨、没有 E-A，只能画成 done（不拔高）
        self.assertEqual(acl["alpha.main"]["stations"],
                         ["external", "external", "external", "none", "active", "done", "none", "active", "planned"])
        self.assertEqual(acl["alpha.theory"]["stations"],  # 理论线：counterex/statement/prove/gate/section
                         ["external", "external", "external", "external", "external", "none", "none", "active", "none"])
        delta = {line["id"]: line for line in self.projects["delta"]["lines"]}
        self.assertEqual(delta["delta.A"]["stations"],  # 比赛线：rules/intel/theory/rubric/train/arena/select/...
                         ["done", "done", "external", "none", "paused", "done", "done", "done", "active"])
        memory = {line["id"]: line for line in self.projects["beta"]["lines"]}
        self.assertEqual(memory["beta.B"]["stations"][5], "verified")  # 协议轨，并且有审计过的 E-A
        self.assertEqual(memory["beta.B"]["evidence_track"], "protocol")

    def test_lines_states_sources_archived(self):
        acl = self.projects["alpha"]
        self.assertEqual([line["id"] for line in acl["lines"]],
                         ["alpha.main", "alpha.ablation", "alpha.theory", "alpha.paper", "alpha.backup", "alpha.scale"])
        states = {line["id"]: (line["state"], line["source"]) for p in self.projects.values() for line in p["lines"]}
        self.assertEqual(states["alpha.main"], ("waiting_result", "摘要"))
        self.assertEqual(states["alpha.backup"], ("dormant", "登记"))
        self.assertEqual(states["alpha.scale"], ("lot", "登记"))
        self.assertEqual(states["delta.A"], ("paused", "登记"))
        self.assertEqual(states["delta.B"], ("running", "摘要"))
        self.assertEqual(states["delta.closed"], ("closed", "登记"))
        self.assertEqual(states["gamma.step1"], ("waiting_user", "摘要"))  # blocked 但卡在两件待定的事上
        self.assertEqual(states["beta.C"][0], "unknown")
        gb = by(acl["lines"], "id", "alpha.main")
        self.assertEqual((gb["driver"], gb["driver_ref"], gb["level_target"], gb["evidence_track"]),
                         ("session", "Alpha 管理会话 08218eec", "L1", "legacy"))
        self.assertEqual(gb["blockers"], [
            {"kind": "result", "text": "基线组 seed 43/44", "eta": "2026-11-03T02:00:00"},
            {"kind": "decision", "text": "A13：G-B 不过时是否退回备选", "ref": "A13"}])
        self.assertEqual(by(acl["lines"], "id", "alpha.ablation")["jobs"],
                         [{"host": "cluster", "gpu": 2, "label": "base_s43", "state": "running"}])
        paused = by(self.projects["delta"]["lines"], "id", "delta.A")["paused"]
        self.assertEqual(paused, {"by": "你", "at": "2026-11-02T05:34:00", "note": "run1/run2/run3 停在 382/205/121 轮（共 800）"})

    def test_level_now_from_rules(self):
        levels = {line["id"]: line["level_now"] for line in self.projects["alpha"]["lines"]}
        self.assertEqual(levels["alpha.ablation"], "L1")  # checks 规则：看护
        self.assertEqual(levels["alpha.theory"], "L2")    # 调模型的规则
        self.assertEqual(levels["alpha.main"], "L0")
        self.assertEqual(self.projects["alpha"]["takeover"], {"hub_lines": 2, "lines": 6})
        self.assertEqual(self.projects["delta"]["takeover"], {"hub_lines": 0, "lines": 3})

    def test_health(self):
        health = {key: (p["health"], p["health_icons"]) for key, p in self.projects.items()}
        self.assertEqual(health["alpha"], ("waiting_result", ["waiting_user", "running"]))
        self.assertEqual(health["beta"], ("waiting_user", []))
        self.assertEqual(health["gamma"], ("waiting_user", ["stale"]))  # 10-30 后没有动静：落灰
        self.assertEqual(health["delta"], ("paused", ["waiting_user", "running"]))
        self.assertGreaterEqual(self.projects["gamma"]["stale_hours"], 48)

    def test_decisions(self):
        acl = self.projects["alpha"]["decisions"]
        # 写法像已经做完、没标"已定"的（A15）单独计数：pending 只算确实还在等你的
        self.assertEqual((acl["pending"], acl["maybe_done"], acl["source"], acl["measured"], acl["stale"]),
                         (3, 1, "overview.html#alpha", True, False))
        self.assertEqual((acl["from_source"], acl["from_registry"]), (4, 0))
        box = self.projects["delta"]["decisions"]
        self.assertEqual((box["from_source"], box["from_registry"]), (0, 2))  # Delta 不在 overview.html 里，全来自登记
        self.assertEqual([item["id"] for item in acl["items"]], ["A13", "A14", "A15", "A7"])
        self.assertEqual(acl["items"][0]["wait_days"], 1)  # 采集器给的"至少等了几天"
        self.assertTrue(acl["items"][2]["done_like"])
        self.assertIn("done_note", acl["items"][2])  # 前端照着写"可能已经不用你定"（有 head 时带上原文）
        self.assertEqual(self.projects["beta"]["decisions"]["pending"], 16)
        self.assertEqual(self.projects["gamma"]["decisions"]["pending"], 8)
        delta_dec = self.projects["delta"]["decisions"]
        self.assertEqual((delta_dec["pending"], delta_dec["source"], delta_dec["measured"]), (2, "登记", False))
        self.assertEqual(delta_dec["items"][0], {"id": "DX-1", "title": "何时恢复 gpu1 上的训练",
                                              "answer_in": "Delta 主会话", "wait_days": 1})
        self.assertEqual(self.p["hq"]["decisions"]["pending"], 2)
        self.assertIsNone(self.p["hq"]["priority"])
        self.assertEqual(self.p["totals"]["decisions_pending"], 3 + 16 + 8 + 2 + 2)
        self.assertEqual(self.p["totals"]["decisions_maybe_done"], 1)

    def test_papers_and_lean(self):
        main = by(self.projects["alpha"]["papers"], "id", "alpha-main")
        self.assertEqual({k: main[k] for k in PAPER_KEYS}, {
            "id": "alpha-main", "pages_total": 17, "pages_main": 12, "page_limit": 8, "pending_lines": 40,
            "bib_total": 47, "bib_verify": 7, "built_at": "2026-11-02T04:32:00", "sources_newer_than_build": True,
            "source": "实测"})
        self.assertEqual((main["over_limit"], main["undefined_refs"]), (True, 0))
        findings = by(self.projects["alpha"]["papers"], "id", "alpha-backup")  # 采集器没量成：退回登记并说明
        self.assertEqual((findings["dormant"], findings["source"], findings["pages_total"], findings["problems"]),
                         (True, "登记", None, ["论文目录不存在"]))
        self.assertEqual(self.projects["alpha"]["lean"],
                         {"gate_passed": 0, "sorry": 0, "admit": 0, "theorems": 7, "source": "实测"})
        theory = by(self.projects["alpha"]["lines"], "id", "alpha.theory")["lean"]
        self.assertEqual((theory["gate_passed"], theory["sorry"], theory["source"]), (0, 0, "实测"))
        self.assertEqual(self.projects["beta"]["lean"]["theorems"], 39)  # 会话自报，只是粉笔白砖
        self.assertEqual(self.projects["beta"]["lean"]["gate_passed"], 0)
        comp = self.projects["delta"]["competitions"][0]
        self.assertEqual(comp["quota"], {"total": 20, "used": 2, "per_day": 1, "per_day_note": None})
        self.assertEqual(comp["upload_window"], {"from": "10:00", "to": "18:00", "tz": "Asia/Shanghai"})

    def test_evidence_only_downgrades(self):
        acl = {line["id"]: line["evidence"] for line in self.projects["alpha"]["lines"]}
        # "自称审计过但没有协议"的 E-A：采集器核对不上、降成 E-U，就按 E-U 算；E-Z 这种不认识的不算
        self.assertEqual(acl["alpha.main"], {"E-A": 0, "E-R": 1, "E-X": 2, "E-U": 1})
        self.assertEqual(acl["alpha.ablation"], {"E-A": 0, "E-R": 0, "E-X": 1, "E-U": 0})
        memory = by(self.projects["beta"]["lines"], "id", "beta.B")["evidence"]
        # 只认已批准且审计通过的协议（protocol 字段，或 criteria_ref / origin 对到的协议）；没批准的一律按 E-X
        self.assertEqual(memory, {"E-A": 2, "E-R": 0, "E-X": 2, "E-U": 0})

    def test_ids_that_look_like_addresses_are_dropped(self):
        ids = [line["id"] for line in self.projects["beta"]["lines"]]
        self.assertEqual(ids, ["beta.A", "beta.B", "beta.C"])  # 编号是 IP 的那条整条不要
        for bad in (fpf.IP_MARKER, "x.claude.ai", f"{fpf.HOME}/projects", "fe80::1ff:fe23:4567:890a"):
            self.assertIsNone(town.pf_id(bad), bad)
        for good in ("alpha.main", "p:alpha:line:alpha.main:5", "delta-prelim", "v1.2.3", "HQ-1"):
            self.assertEqual(town.pf_id(good), good)

    def test_hq_summary(self):
        hq = self.p["hq"]
        self.assertEqual(hq["headline"], "算力争用最严重，12 月到次年 3 月截止扎堆；你还没给四个项目排优先级")
        self.assertEqual([note["id"] for note in hq["notes"]], ["compute", "security"])  # 没有 headline 的不显示
        self.assertIn("（已隐藏）", hq["notes"][0]["headline"])
        self.assertIn("（已隐藏的链接）", hq["notes"][1]["headline"])
        self.assertEqual(hq["notes"][0]["source"], "总体管理档案")
        self.assertEqual([item["id"] for item in hq["decisions"]["items"]], ["HQ-1", "HQ-2"])

    def test_negatives_reported(self):
        texts = [n["text"] for n in self.projects["alpha"]["negatives"]]
        self.assertIn("配置 B 比基线差 0.007", texts)
        self.assertIn("配置 B 反而差 0.007（证据文件里的负结果）", texts)
        self.assertEqual(len(texts), 5)
        self.assertEqual(self.projects["delta"]["negatives"][0]["line"], "delta.closed")

    def test_artifacts_without_links(self):
        artifacts = self.projects["alpha"]["artifacts"]
        retired = by(artifacts, "title", "Alpha 关键技术")
        self.assertEqual((retired["state"], retired["updated"], retired["local"]),
                         ("retired", "2026-10-22", "~/projects/manager/site/alpha/"))
        self.assertIsNone(by(artifacts, "title", "Overleaf 共享稿")["local"])  # 链接不给
        board = self.projects["delta"]["artifacts"][0]
        self.assertEqual((board["local"], board["stale_after_h"]),
                         ("~/projects/delta/dashboard/delta-dashboard.html", 36))
        for item in artifacts + [board]:
            self.assertFalse({"ref", "url", "path"} & set(item))

    def test_hosts_without_polling(self):
        hosts = {host["alias"]: host for host in self.p["hosts"]}
        self.assertEqual(list(hosts), ["cluster", "gpu1", "laptop", "workstation", "cluster2"])
        target = hosts["cluster"]
        self.assertEqual((target["polled"], target["ok"], target["gpu_count"]), (False, None, 8))
        self.assertEqual([gpu["assigned"] for gpu in target["gpus"]],
                         [None, None, "alpha", None, "alpha", "alpha", None, None])
        self.assertEqual(target["watchdog"], {"installed": True, "missing": ["alpha"]})
        self.assertEqual(hosts["gpu1"]["gpus"][0]["assigned"], "gamma")
        self.assertTrue(hosts["laptop"]["offline_is_normal"])
        self.assertFalse(hosts["workstation"]["managed"])
        self.assertEqual(hosts["workstation"]["gpus"], [])
        totals = self.p["totals"]
        self.assertEqual((totals["gpus_in_use"], totals["gpus_total"], totals["gpus_polled"]), (None, 10, 0))

    def test_links_automations_alerts(self):
        self.assertEqual([link["id"] for link in self.p["links"]],
                         ["simbench-env", "mechanism-pipe", "budget-randomization"])
        self.assertEqual(self.p["links"][0]["to"], ["beta", "gamma"])
        autos = {a["id"]: a for a in self.p["automations"]}
        desk = autos["desk-delta-dashboard"]
        self.assertEqual((desk["cron"], desk["last_run"], desk["next_run"], desk["where"], desk["enabled"], desk["alive"]),
                         ("0 17 * * *", "2026-11-02T17:04:57", "2026-11-03T17:00:00", "delta", True, True))
        queue = autos["cluster-alpha-queue"]
        self.assertEqual((queue["where"], queue["next_run"]), ("alpha", "2026-11-03T04:20:00"))
        self.assertEqual((autos["hub-nightly"]["where"], autos["hub-nightly"]["next_run"]),
                         ("oldtown", "2026-11-04T02:00:00"))
        self.assertEqual((autos["weird"]["cron"], autos["weird"]["next_run"]), (None, None))
        extra = autos["desk:demo-board"]  # 量到了但没登记的定时任务也要列出来
        self.assertEqual((extra["registered"], extra["last_run"], extra["source"]),
                         (False, "2026-11-02T09:00:10", "实测"))
        self.assertTrue(desk["registered"])
        # 只显示现在还成立的告警（快照的 open），老告警不显示；yellow 显示成 amber
        self.assertEqual([(a["id"], a["level"], a["kind"]) for a in self.p["alerts"]],
                         [("a-20261103-0210-orphan", "red", "red"), ("a-20261103-0300-stale", "amber", "yellow"),
                          ("a-bad", "info", "decision")])

    def test_local_and_chat_rooms(self):
        self.assertEqual(self.p["local"]["disk_free_gb"], 135)
        self.assertIsNone(self.p["local"]["claude_limit_hit_at"])
        self.assertEqual([room["key"] for room in self.p["chat_rooms"]],
                         ["alpha", "beta", "gamma", "delta", "hq", "auto_agent"])

    def test_no_privacy_leaks(self):
        no_leaks(self, json.dumps(self.p, ensure_ascii=False))
        text = json.dumps(self.p, ensure_ascii=False)
        self.assertIn("（已隐藏）", text)  # 确实清洗过（不是因为没读到）
        self.assertIn("（已隐藏的地址）", text)

    def test_secret_files_never_opened(self):
        self.assertEqual(SECRET_OPENS, [])


class DegradeTests(unittest.TestCase):
    """portfolio 为空、文件坏了、快照缺失或过期、路径穿越。"""

    def setUp(self):
        self.base = new_dir("degrade")
        self.root = fp.build_project(self.base / "project")
        self.launchctl = fp.fake_launchctl(self.base / "bin", "pid")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def portfolio(self, hub_town=None):
        state = (hub_town or make_town(self.root, self.launchctl)).snapshot()
        check_portfolio(self, state["portfolio"])
        return state["portfolio"]

    def test_missing_dir(self):
        p = self.portfolio()
        self.assertEqual((p["enabled"], p["ok"], p["error"]), (False, True, None))
        self.assertEqual(p, town.disabled_portfolio())

    def test_empty_dir(self):
        (self.root / "portfolio").mkdir()
        p = self.portfolio()
        self.assertEqual((p["enabled"], p["ok"]), (False, False))
        self.assertIn("registry.json", p["error"])

    def test_registry_broken_without_previous(self):
        fpf.write(self.root / "portfolio" / "registry.json", "{not json")
        p = self.portfolio()
        self.assertFalse(p["enabled"])
        self.assertIn("读不了", p["error"])
        fpf.write_json(self.root / "portfolio" / "registry.json", {"projects": "不是列表"})
        self.assertFalse(self.portfolio()["enabled"])

    def test_broken_files_keep_previous(self):
        fpf.build_portfolio(self.root)
        hub_town = make_town(self.root, self.launchctl)
        before = self.portfolio(hub_town)
        self.assertTrue(before["ok"])
        status = self.root / "portfolio" / "projects" / "alpha" / "status.json"
        doc = json.loads(status.read_text(encoding="utf-8"))
        doc["headline"] = "新的一句话现状"
        fpf.write_json(status, doc)
        self.assertEqual(by(self.portfolio(hub_town)["projects"], "key", "alpha")["headline"], "新的一句话现状")
        time.sleep(0.01)
        fpf.write(status, '{"headline": "写到一半')  # 写坏了
        fpf.write(self.root / "portfolio" / "registry.json", "{broken")
        after = self.portfolio(hub_town)
        self.assertTrue(after["enabled"])
        self.assertFalse(after["ok"])
        self.assertIn("registry.json", after["error"])
        self.assertIn("projects/alpha/status.json", after["error"])
        self.assertEqual(by(after["projects"], "key", "alpha")["headline"], "新的一句话现状")  # 沿用上一份合法的
        self.assertEqual([p["key"] for p in after["projects"]], [p["key"] for p in before["projects"]])
        status.unlink()  # 删掉了就不再沿用
        gone = by(self.portfolio(hub_town)["projects"], "key", "alpha")
        self.assertNotEqual(gone["headline"], "新的一句话现状")

    def test_snapshot_missing_or_old(self):
        fpf.build_portfolio(self.root, snapshot=False, alerts=False)
        p = self.portfolio()
        self.assertTrue(p["enabled"])
        self.assertTrue(p["stale"])
        self.assertIsNone(p["snapshot_at"])
        acl = by(p["projects"], "key", "alpha")
        self.assertEqual((acl["decisions"]["pending"], acl["decisions"]["source"]), (0, "登记"))
        self.assertEqual(by(acl["papers"], "id", "alpha-main")["source"], "登记")
        self.assertIsNone(acl["last_activity_at"])
        self.assertEqual(p["alerts"], [])
        self.assertIsInstance(p["local"]["disk_free_gb"], int)  # 没有快照时服务器自己量本机磁盘
        old = dict(fpf.SNAPSHOT, snapshot_at="2026-11-03T01:00:00")
        fpf.write_json(self.root / "portfolio" / "state" / "snapshot.json", old)
        p = self.portfolio()
        self.assertTrue(p["stale"])
        self.assertEqual(p["snapshot_at"], "2026-11-03T01:00:00")

    def test_simple_snapshot_shape(self):
        fpf.build_portfolio(self.root)
        fpf.write_json(self.root / "portfolio" / "state" / "snapshot.json", fpf.SNAPSHOT_SIMPLE)
        p = self.portfolio()
        self.assertEqual((p["snapshot_at"], p["stale"]), ("2026-11-03T04:12:00", False))
        acl = by(p["projects"], "key", "alpha")
        self.assertEqual((acl["decisions"]["pending"], [i["id"] for i in acl["decisions"]["items"]]), (5, ["A13"]))
        self.assertEqual((acl["lean"]["sorry"], acl["lean"]["theorems"]), (2, 7))
        self.assertEqual(acl["last_activity_at"], "2026-11-02T20:46:00")
        self.assertEqual(by(acl["lines"], "id", "alpha.main")["evidence"]["E-X"], 3)  # 没有核对信息：E-A 按 E-X 算
        desk = by(p["automations"], "id", "desk-delta-dashboard")
        self.assertEqual((desk["last_run"], desk["alive"]), ("2026-11-02T17:04:57", True))
        self.assertEqual(p["local"]["disk_free_gb"], 99)
        self.assertEqual(len(p["alerts"]), 4)  # 快照里没有 open：退回告警文件

    def test_dependency_and_protocol_blockers_are_not_red(self):
        """整合：等上游主线出结果（dependency）算等结果，等协议由你批准（protocol）算等你；红色只留给工程卡住。"""
        base = fpf.build_portfolio(self.root)
        reg = json.loads((base / "registry.json").read_text(encoding="utf-8"))
        vlm = next(p for p in reg["projects"] if p["key"] == "gamma")
        vlm["lines"].append({"id": "gamma.dep", "name": "只等上游", "track": "research", "state": "blocked",
                             "stations": {"run": "blocked"}, "blockers": [{"kind": "dependency", "text": "等第 1 步"}]})
        vlm["lines"].append({"id": "gamma.proto", "name": "等协议", "track": "research", "state": "blocked",
                             "stations": {"protocol": "blocked"},
                             "blockers": [{"kind": "protocol", "text": "协议还没写，写好由你批准"}]})
        vlm["lines"].append({"id": "gamma.eng", "name": "工程卡住", "track": "research", "state": "blocked",
                             "stations": {"run": "blocked"}, "blockers": [{"kind": "engineering", "text": "脚本坏了"}]})
        fpf.write_json(base / "registry.json", reg)
        lines = {line["id"]: line["state"] for line in by(self.portfolio()["projects"], "key", "gamma")["lines"]}
        self.assertEqual((lines["gamma.dep"], lines["gamma.proto"], lines["gamma.eng"]),
                         ("waiting_result", "waiting_user", "blocked"))
        for line in vlm["lines"]:
            if line["id"] == "gamma.eng":
                line["blockers"] = [{"kind": "dependency", "text": "等第 1 步"}]
        fpf.write_json(base / "registry.json", reg)
        project = by(self.portfolio()["projects"], "key", "gamma")
        self.assertNotEqual(project["health"], "blocked")  # 没有失败、也没有工程卡住：光柱不是红的
        self.assertNotIn("blocked", project["health_icons"])

    def test_unconfirmed_e_r_and_outdated_summary(self):
        """整合：按 E-R 登记、没经你确认导入的结论单独计数（前端标"待你确认"）；采集器发现现状摘要之后 STATUS
        又有新记录时（status_outdated），项目带 summary_outdated。"""
        base = fpf.build_portfolio(self.root)
        records = [{"claim_id": "alpha.main.k2", "line": "alpha.main", "class": "E-R", "import_confirmed": False, "text": "a"},
                   {"claim_id": "alpha.main.deep", "line": "alpha.main", "class": "E-R", "text": "b"},
                   {"claim_id": "alpha.main.ok", "line": "alpha.main", "class": "E-R", "import_confirmed": True, "text": "c"}]
        fpf.write(base / "projects" / "alpha" / "evidence.jsonl",
                  "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n")
        snap = json.loads((base / "state" / "snapshot.json").read_text(encoding="utf-8"))
        snap["status_outdated"] = [{"project": "alpha", "newer_sources": [
            {"path": "~/projects/manager/projects/alpha/STATUS.md", "seen": "2026-11-02T20:46:00",
             "now": "2026-11-03T03:23:37"}]}]
        snap["projects"]["alpha"]["status_docs"] = [
            {"label": "Alpha STATUS", "path": "~/projects/manager/projects/alpha/STATUS.md",
             "last_record_at": "2026-11-03T03:23:00", "last_record_title": f"新记录 {fpf.IP_MARKER}"}]
        fpf.write_json(base / "state" / "snapshot.json", snap)
        p = self.portfolio()
        acl = by(p["projects"], "key", "alpha")
        gb = by(acl["lines"], "id", "alpha.main")
        self.assertEqual((gb["evidence"]["E-R"], gb["evidence_unconfirmed"]), (3, 2))  # 没写确认也算没确认
        self.assertEqual(by(acl["lines"], "id", "alpha.ablation")["evidence_unconfirmed"], 0)
        outdated = acl["summary_outdated"]
        self.assertEqual(len(outdated), 1)
        self.assertEqual((outdated[0]["label"], outdated[0]["summary_from"], outdated[0]["latest_at"]),
                         ("Alpha STATUS", "2026-11-02T20:46:00", "2026-11-03T03:23:00"))
        self.assertTrue(outdated[0]["latest_title"].startswith("新记录"))
        self.assertIsNone(by(p["projects"], "key", "delta")["summary_outdated"])
        no_leaks(self, json.dumps(p, ensure_ascii=False))

    def test_path_traversal_and_symlinks(self):
        outside = self.base / "outside"
        fpf.build_portfolio(outside)
        fpf.symlink(outside / "portfolio", self.root / "portfolio")  # 整个 portfolio 指到项目外面
        p = self.portfolio()
        self.assertFalse(p["enabled"])
        self.assertIn("不是项目目录里的普通目录", p["error"])
        (self.root / "portfolio").unlink()
        fpf.build_portfolio(self.root)
        status = self.root / "portfolio" / "projects" / "gamma" / "status.json"
        fpf.symlink(outside / "portfolio" / "projects" / "gamma" / "status.json", status)  # 指到外面的文件
        fpf.symlink(self.root / "hub" / "secrets.local.json",
                    self.root / "portfolio" / "projects" / "delta" / "status.json")  # 指到 secrets
        SECRET_OPENS.clear()
        WATCH_SECRETS.set()
        try:
            p = self.portfolio()
        finally:
            WATCH_SECRETS.clear()
        self.assertEqual(SECRET_OPENS, [])
        vlm = by(p["projects"], "key", "gamma")
        self.assertIsNone(vlm["headline"])  # 外面的 status.json 没读
        self.assertEqual(by(vlm["lines"], "id", "gamma.step1")["source"], "登记")
        self.assertEqual([proj["key"] for proj in p["projects"]], ["alpha", "beta", "gamma", "delta"])
        no_leaks(self, json.dumps(p, ensure_ascii=False))

    def test_claude_limit_from_hub_tasks(self):
        fpf.build_portfolio(self.root)
        fpf.write_json(self.root / "portfolio" / "state" / "snapshot.json",
                       {k: v for k, v in fpf.SNAPSHOT.items() if k != "local"})
        conn = sqlite3.connect(self.root / "hub" / "state" / "hub.db")
        conn.execute("insert into tasks (id, event_id, rule, status, created_at, started_at, ended_at, cost_usd, summary) "
                     "values (40, 40, '协议批准后跑实验', 'failed', '2026-11-02T22:33:00', '2026-11-02T22:33:10', "
                     "'2026-11-03T01:55:06', 30.15, ?)", ("You've hit your session limit · resets 3am",))
        conn.commit()
        conn.close()
        local = self.portfolio()["local"]
        self.assertEqual((local["claude_limit_hit_at"], local["claude_limit_task"], local["claude_limit_where"]),
                         ("2026-11-03T01:55:06", 40, "中台"))


class TruthfulnessTests(unittest.TestCase):
    """11-03 数据评审之后补的：负结果去重并带级别、"可能已定"单独计数、自动化的上次运行取任务表、
    负结论和待核实的工位、判据门的判定和确认说明、比赛配额的旧键名。"""

    def setUp(self):
        self.base = new_dir("truth")
        self.root = fp.build_project(self.base / "project")
        self.launchctl = fp.fake_launchctl(self.base / "bin", "pid")
        self.pf = fpf.build_portfolio(self.root)

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def portfolio(self):
        state = make_town(self.root, self.launchctl).snapshot()
        check_portfolio(self, state["portfolio"])
        return state["portfolio"]

    def edit_registry(self, change):
        data = json.loads((self.pf / "registry.json").read_text(encoding="utf-8"))
        projects = {}
        for item in data["projects"]:  # 假登记里故意有坏条目和重复的编号：和服务器一样，只认第一个
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                projects.setdefault(item["key"], item)
        change(data, projects)
        fpf.write_json(self.pf / "registry.json", data)

    def test_negatives_dedupe_by_claim_and_keep_class(self):
        def change(data, projects):
            projects["alpha"]["negatives"] = [
                {"text": "配置 B 比基线差 0.007", "line": "alpha.main", "claim_id": "alpha.main.k8"},  # 和 evidence 同一条
                {"text": "只在登记里的负结果", "line": "alpha.main"}]
        self.edit_registry(change)
        records = [
            {"claim_id": "alpha.main.k8", "line": "alpha.main", "class": "E-X", "negative": True,
             "text": "配置 B 三个种子均值比基线差 0.007"},
            {"claim_id": "alpha.main.fake_ea", "line": "alpha.main", "class": "E-A", "negative": True,
             "text": "写成 E-A 但没有审计撑腰"}]
        fpf.write(self.pf / "projects" / "alpha" / "evidence.jsonl",
                  "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n")
        negatives = by(self.portfolio()["projects"], "key", "alpha")["negatives"]
        self.assertEqual(len(negatives), 3)  # 同一条结论的两种写法只算一块碑
        classes = {n["text"]: n["class"] for n in negatives}
        self.assertEqual(classes["配置 B 三个种子均值比基线差 0.007"], "E-X")
        self.assertEqual(classes["写成 E-A 但没有审计撑腰"], "E-X")  # 级别只降不升
        self.assertIsNone(classes["只在登记里的负结果"])  # 没登记级别：不替它定级
        self.assertNotIn("配置 B 比基线差 0.007", classes)

    def test_maybe_done_decisions_are_counted_separately(self):
        def change(data, projects):
            projects["gamma"]["decisions"]["decided_elsewhere"] = {"D1": "HQ-D4 已按推荐定了"}
        self.edit_registry(change)
        p = self.portfolio()
        vv = by(p["projects"], "key", "gamma")["decisions"]
        self.assertEqual((vv["pending"], vv["maybe_done"]), (7, 1))
        d1 = by(vv["items"], "id", "D1")
        self.assertEqual((d1["done_like"], d1["done_note"]), (True, "HQ-D4 已按推荐定了"))
        self.assertEqual(p["totals"]["decisions_maybe_done"], 2)  # 加上 ACL 里写法像已定的 A15
        self.assertEqual(p["totals"]["decisions_pending"],
                         sum(x["decisions"]["pending"] for x in p["projects"]) + p["hq"]["decisions"]["pending"])

    def test_automation_last_run_comes_from_the_task_table(self):
        fpf.write_json(self.pf / "automations.json", {"automations": [
            {"id": "hub-nightly", "name": "每晚关卡和审计", "owner": "hub", "rule": "每晚关卡和审计", "cron": "0 2 * * *",
             "status": "active"},
            {"id": "hub-never", "name": "从没跑过的规则", "owner": "hub", "rule": "每周扫 arXiv", "cron": "30 7 * * 1",
             "status": "active"},
            {"id": "hub-skipped", "name": "扫 arXiv", "owner": "hub", "rule": "陈述批准后开始证明", "status": "active"},
            {"id": "hub-unknown", "name": "跑实验", "owner": "hub", "rule": "协议批准后跑实验", "status": "active"},
            {"id": "patrol", "name": "巡检服务", "owner": "patrol", "cron": "*/10 * * * *", "status": "planned"},
            {"id": "old-board", "name": "旧看板", "owner": "desktop", "cron": "20 2 * * *", "status": "stopped",
             "alive": True}]})
        snap = json.loads((self.pf / "state" / "snapshot.json").read_text(encoding="utf-8"))
        # 快照里记的是中台 kv 表的计划时刻（采集器的旧写法）：不能当成上次运行
        snap["automations"] = {"items": [{"id": "hub-never", "last_run": "2026-11-02T07:30:00", "source": "实测"},
                                         {"id": "patrol", "next_run": "2026-11-03T04:20:00"}]}
        fpf.write_json(self.pf / "state" / "snapshot.json", snap)
        autos = {a["id"]: a for a in self.portfolio()["automations"]}
        nightly = autos["hub-nightly"]
        self.assertEqual((nightly["last_task"], nightly["last_status"], nightly["last_run"], nightly["source"]),
                         (11, "done", "2026-11-02T22:20:10", "实时"))
        never = autos["hub-never"]
        self.assertEqual((never["last_run"], never["last_status"]), (None, "never"))
        self.assertIsNotNone(never["next_run"])
        self.assertEqual((autos["hub-skipped"]["last_status"], autos["hub-skipped"]["last_task"]),
                         ("pending_approval", 6))
        # 中台重启时还在跑的任务（结果不确定）照实写，不能被当成认不出的状态丢掉
        self.assertEqual((autos["hub-unknown"]["last_status"], autos["hub-unknown"]["last_task"],
                          autos["hub-unknown"]["last_run"]), ("unknown", 16, "2026-11-01T08:00:05"))
        self.assertEqual((autos["patrol"]["next_run"], autos["patrol"]["alive"]), (None, None))  # 还没装
        self.assertEqual((autos["old-board"]["next_run"], autos["old-board"]["alive"]), (None, None))  # 已停

    def test_lines_and_gates_carry_their_caveats(self):
        def change(data, projects):
            line = projects["alpha"]["lines"][0]
            line.update({"negative": True, "stone": "信息重复", "unknown": ["run", "nope"]})
            gate = projects["alpha"]["gates"][0]
            gate.update({"status": "passed_by_rule", "verdict": "按预设规则通过；配对打平",
                         "confirm_note": "口径是别的会话转达的，待你本人确认", "set_before_results": None})
            projects["delta"]["outputs"]["competitions"][0]["quota"] = {"total": 20, "used": 2, "per_day_success": 1}
        self.edit_registry(change)
        p = self.portfolio()
        acl = by(p["projects"], "key", "alpha")
        line = acl["lines"][0]
        self.assertEqual((line["negative"], line["stone"], line["unknown"]), (True, "信息重复", [4]))
        gate = acl["gates"][0]
        self.assertEqual((gate["status"], gate["verdict"], gate["set_before_results"]),
                         ("passed_by_rule", "按预设规则通过；配对打平", None))
        self.assertIn("待你本人确认", gate["confirm_note"])
        quota = by(p["projects"], "key", "delta")["competitions"][0]["quota"]
        self.assertEqual(quota["per_day"], 1)  # 旧键名也认


class RemoteHostTests(unittest.TestCase):
    """gpu1 的实时数据：读全部 GPU、按 hosts.json 的规则认项目、同一张卡混着多个项目、连不上。"""

    def setUp(self):
        self.base = new_dir("remote")
        self.root = fp.build_project(self.base / "project")
        fpf.build_portfolio(self.root)
        self.launchctl = fp.fake_launchctl(self.base / "bin", "pid")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def town_with_ssh(self, mode="ok", output=fpf.SSH_MIXED):
        ssh = fp.fake_ssh(self.base / "sshbin", mode, output)
        config = test_config()
        config["remote"]["enabled"] = True
        hub_town = town.Town(self.root, config, now_fn=lambda: NOW, launchctl_cmd=[str(self.launchctl)],
                             ssh_cmd=[str(ssh)], remote_enabled=True, local_tz=fpf.LOCAL_TZ)
        return hub_town, ssh

    def test_parse_reads_all_gpus(self):
        data, complete = town.parse_remote_output(fpf.SSH_EIGHT, "your-project")
        self.assertTrue(complete)
        self.assertEqual(data["gpu"], {"name": "NVIDIA A800-SXM4-80GB", "used_mib": 0, "total_mib": 81920,
                                       "util": 0})  # 老字段还是第一张卡
        gpus = data["detail"]["gpus"]
        self.assertEqual(len(gpus), 8)
        self.assertEqual((gpus[7]["index"], gpus[7]["used_mib"], gpus[7]["util"], gpus[7]["uuid"]),
                         (7, 7000, 70, "GPU-0007"))
        self.assertEqual({p["pid"]: p["gpu_uuid"] for p in data["detail"]["procs"]}, {12: "GPU-0002", 13: "GPU-0005"})
        self.assertEqual(set(data["processes"][0]), {"pid", "used_mib", "owner", "label"})  # 老字段不变
        command = town.remote_script("/w", "l.jsonl")
        self.assertIn("nvidia-smi --query-gpu=index,uuid", command)
        self.assertIn("nvidia-smi --query-compute-apps=pid,gpu_uuid", command)

    def test_mixed_projects_on_one_gpu(self):
        hub_town, _ = self.town_with_ssh()
        hub_town.remote.poll_once()
        state = hub_town.snapshot()
        p = state["portfolio"]
        check_portfolio(self, p)
        host = by(p["hosts"], "alias", "gpu1")
        self.assertEqual((host["polled"], host["ok"], host["checked_at"]), (True, True, "2026-11-03T04:15:00"))
        gpu = host["gpus"][0]
        self.assertEqual(gpu["users"], [{"project": "neighbor", "used_mib": 12000}, {"project": "delta", "used_mib": 9000},
                                        {"project": "gamma", "used_mib": 8000},
                                        {"project": "auto_agent", "used_mib": 3500}, {"project": "other", "used_mib": 600}])
        self.assertEqual((gpu["assigned"], gpu["actual"], gpu["contended"], gpu["in_use"], gpu["util"]),
                         ("gamma", "neighbor", True, True, 91))
        self.assertEqual((p["totals"]["gpus_in_use"], p["totals"]["gpus_polled"]), (1, 1))
        text = json.dumps(p, ensure_ascii=False)
        for fragment in ("--gen", "/home/u", "train_sim", "record.py", "jupyter"):  # 命令行和工作目录不外传
            self.assertNotIn(fragment, text)
        self.assertEqual(set(state["remote"]), {"enabled", "host", "ok", "checked_at", "error", "gpu", "processes",
                                                "jobs", "ledger_final_lines"})  # 老字段不变

    def test_host_unreachable(self):
        hub_town, ssh = self.town_with_ssh()
        hub_town.remote.poll_once()
        fpf.write(ssh.parent / "ssh.mode", "custom")
        fpf.write(ssh, "#!/bin/sh\necho 'ssh: connect to host 10.23.45.67 port 22: Operation timed out' >&2\n"
                       "echo 'Permission denied for user@gpu-box' >&2\nexit 255\n")
        ssh.chmod(0o755)
        hub_town.remote.poll_once()
        state = hub_town.snapshot()
        host = by(state["portfolio"]["hosts"], "alias", "gpu1")
        self.assertIs(host["ok"], False)
        self.assertTrue(host["polled"])
        self.assertEqual(host["gpus"][0]["users"][0]["project"], "neighbor")  # 保留上一次的数据
        no_leaks(self, json.dumps(state, ensure_ascii=False))
        self.assertIn("（已隐藏", state["remote"]["error"])


class HelperTests(unittest.TestCase):
    def test_cron_next(self):
        tz = fpf.LOCAL_TZ
        at = datetime.datetime(2026, 11, 3, 4, 15, tzinfo=tz)
        cases = {"0 17 * * *": (2026, 11, 3, 17, 0), "*/10 * * * *": (2026, 11, 3, 4, 20),
                 "30 9 * * 1": (2026, 11, 9, 9, 30), "0 0 1 * *": (2026, 12, 1, 0, 0),
                 "15 4 * * *": (2026, 11, 4, 4, 15), "0 8 * * 0": (2026, 11, 8, 8, 0), "0 8 * * 7": (2026, 11, 8, 8, 0)}
        for expr, parts in cases.items():
            self.assertEqual(town.cron_next(expr, at), datetime.datetime(*parts, tzinfo=tz), expr)
        for bad in ("每天", "61 * * * *", "* * *", "*/0 * * * *", "a b c d e"):
            self.assertIsNone(town.cron_next(bad, at), bad)

    def test_days_left_counts_calendar_days(self):
        reader = town.PortfolioReader(Path("/nonexistent"), local_tz=fpf.LOCAL_TZ)
        prelim = {"id": "delta-prelim", "date": "2026-12-03", "time": "18:00", "tz": "Asia/Shanghai"}
        now_at = reader.aware(NOW)  # 北京 11-03 20:15，已经过了 18:00 这个钟点
        deadline = reader._deadline(prelim, "delta", now_at)
        self.assertEqual((deadline["days_left"], deadline["at_local"]), (30, "2026-12-03T02:00:00"))
        arr = reader._deadline({"id": "alpha-submit", "date": "2027-01-04", "time": "23:59", "tz": "Etc/GMT+12"},
                               "alpha", now_at)
        self.assertEqual((arr["days_left"], arr["at_local"]), (62, "2027-01-05T03:59:00"))
        same_day = reader.aware(datetime.datetime(2026, 12, 3, 1, 0))  # 北京 12-03 17:00：还没到
        self.assertEqual(reader._deadline(prelim, "delta", same_day)["days_left"], 0)
        passed = reader.aware(datetime.datetime(2026, 12, 3, 3, 0))    # 北京 12-03 19:00：已经过了
        self.assertEqual(reader._deadline(prelim, "delta", passed)["days_left"], -1)
        self.assertIsNone(reader._deadline({"id": "x", "date": "2026-02-30"}, "alpha", now_at))

    def test_time_zones(self):
        self.assertEqual(town.pf_tz("AoE").utcoffset(None), datetime.timedelta(hours=-12))
        self.assertEqual(town.pf_tz("+08:00").utcoffset(None), datetime.timedelta(hours=8))
        self.assertEqual(town.pf_tz("UTC-5").utcoffset(None), datetime.timedelta(hours=-5))
        self.assertIsNotNone(town.pf_tz("Asia/Shanghai"))
        for bad in ("Mars/Olympus", "", None, "+99:00"):
            self.assertIsNone(town.pf_tz(bad), bad)

    def test_clean_text_scrubs_private_bits(self):
        text = town.clean_text(f"连 {fpf.IP_MARKER} 和 {fpf.IPV6_MARKER}，找 {fpf.EMAIL_MARKER}，"
                               f"看 {fpf.CLAUDE_LINK}，ssh {fpf.USER_HOST_MARKER}")
        no_leaks(self, text)
        kept = town.clean_text("2026-11-02 22:33:17 Lean v4.35.0 算到 3.5259，NVIDIA GPU (Test)")
        self.assertEqual(kept, "2026-11-02 22:33:17 Lean v4.35.0 算到 3.5259，NVIDIA GPU (Test)")
        # Lean 的 x :: xs、a::b 不是地址；紧贴中文的地址和链接照样隐藏；家目录写成 ~（不显示本机用户名）
        self.assertEqual(town.clean_text("证明 x :: xs 和 std::vector、a::b"), "证明 x :: xs 和 std::vector、a::b")
        glued = town.clean_text(f"地址{fpf.IPV6_MARKER}，见{fpf.WEBHOOK}，日志在 {fpf.HOME}/Auto-Agent/hub")
        no_leaks(self, glued)
        self.assertIn("~/Auto-Agent/hub", glued)
        self.assertNotIn(fpf.HOME, glued)
        self.assertEqual(town.pf_text(f"{fpf.HOME}/projects/manager 和 https://arxiv.org/abs/2501.00001"),
                         "~/projects/manager 和 （链接已隐藏）")

    def test_pf_text_catches_the_review_cases(self):
        """11-03 数据评审试出来的漏网写法：不带协议头的 hook 地址、单独的 artifact 编号、带上下文的半截 IP、
        全角冒号的 key：value 密钥。"""
        text = town.pf_text("推送 open.feishu.cn/open-apis/bot/v2/hook/PF-HOOK-9 和 hooks.slack.com/services/T/B/x；"
                            "看板 DemoToken1234567890abc；测试服务器（文档里叫 60.171）；"
                            "token：abc123xyz，密码：hunter2hunter2", 400)
        for leak in ("PF-HOOK-9", "feishu", "slack.com", "DemoToken1234567890abc", "60.171", "abc123xyz", "hunter2"):
            self.assertNotIn(leak, text, leak)
        kept = "均值 3.5259，服务器 gpu1 跑 2.5 小时，README.md/x，Exp0_DemoTag_Run15K，token 数 128000"
        self.assertEqual(town.pf_text(kept, 400), kept)

    def test_station_forms(self):
        self.assertEqual(town.PortfolioReader._stations(["active", "bogus"]), ["active", "none"] + ["none"] * 7)
        self.assertEqual(town.PortfolioReader._stations({"math": "done", "theory": "failed", "unknown": "active"}),
                         ["none", "none", "failed", "none", "none", "none", "none", "none", "none"])


class HttpAndPerformanceTests(unittest.TestCase):
    def test_over_http_and_big_registry_under_200ms(self):
        base = new_dir("perf")
        try:
            root = fp.build_project(base / "project")
            fpf.build_portfolio(root)
            fpf.write_json(root / "portfolio" / "registry.json", fpf.big_registry())
            size = (root / "portfolio" / "registry.json").stat().st_size
            self.assertGreaterEqual(size, 300_000)
            launchctl = fp.fake_launchctl(base / "bin", "pid")
            hub_town = make_town(root, launchctl)
            started = time.perf_counter()
            cold = hub_town.snapshot()
            cold_s = time.perf_counter() - started
            times = []
            for _ in range(7):
                started = time.perf_counter()
                warm = hub_town.snapshot()
                times.append(time.perf_counter() - started)
            check_portfolio(self, warm["portfolio"])
            self.assertGreater(len(by(warm["portfolio"]["projects"], "key", "alpha")["lines"]), 6)
            self.assertLess(cold_s, 2.0)
            # 看中位数：整套测试和别的进程一起跑时，偶尔会有一次被系统调度拖慢（实测单跑 35–50 毫秒）
            self.assertLess(sorted(times)[len(times) // 2], 0.2, times)
            self.assertLess(min(times), 0.1, times)
            static = base / "static"
            fpf.write(static / "index.html", "<!doctype html><title>小镇</title>\n")
            server = town.create_server(root=root, port=0, config=test_config(), static_dir=static,
                                        chat_state_dir=base / "chats", now_fn=lambda: NOW, remote_enabled=False,
                                        launchctl_cmd=[str(launchctl)], local_tz=fpf.LOCAL_TZ)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                timings = []
                for _ in range(3):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                    started = time.perf_counter()
                    conn.request("GET", "/api/state")
                    body = conn.getresponse().read()
                    timings.append(time.perf_counter() - started)
                    conn.close()
                state = json.loads(body)
                self.assertTrue(state["portfolio"]["enabled"])
                self.assertLess(min(timings[1:]), 0.2, timings)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
            print(f"\n[性能] 登记 {size // 1024} KB：冷启动 {cold_s * 1000:.0f} 毫秒，热 {max(times) * 1000:.1f} 毫秒",
                  file=sys.stderr)
        finally:
            shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
