"""portfolio/probe.json 打开的机器：小镇只读轮询，结果进 portfolio.hosts。假 ssh，不连任何机器。

运行：python3 -m unittest discover town/tests
"""

import datetime
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent))

import fake_portfolio as fpf  # noqa: E402
import fake_project as fp  # noqa: E402
import server as town  # noqa: E402

NOW = datetime.datetime(2026, 11, 6, 9, 0, 0)
BUNDLES = ["gpu", "apps", "ps", "cwd", "mem", "disk"]
TARGET_OUTPUT = """Welcome banner
##GPU
""" + "".join(f"NVIDIA A800-SXM4-80GB, {2000 * i}, 81920, {10 * i}\n" for i in range(8)) + """##APPS
111, 19722
222, 42468
333, 500
##GPUIDX
""" + "".join(f"{i}, GPU-{i}\n" for i in range(8)) + """##APPGPU
111, GPU-2
222, GPU-4
333, GPU-7
##PS
 111 /data/shared/alpha/envs/demo/bin/python run_one.py --experiment secret-arg
 222 python train.py
 333 jupyter kernel
##CWD
111 /data/shared/alpha/hub/alpha-exp/experiments/alpha-exp/code
222 /data/shared/alpha/subproj
333 /home/other
##LEDGER
##JOBS
##END
"""
ONE_CARD_OUTPUT = """##GPU
NVIDIA RTX PRO 6000 Blackwell Workstation Edition, 47099, 97887, 72
##APPS
501, 16830
##GPUIDX
0, GPU-0
##APPGPU
501, GPU-0
##PS
 501 python render.py --out /data/sim-data/runs/demo_collection/exp1/views
##CWD
501 /data/sim-data/runs/demo_collection/exp1
##LEDGER
##JOBS
##END
"""
IDLE_LAPTOP_OUTPUT = """##GPU
NVIDIA Laptop GPU (Test), 16, 8151, 27
##APPS
##GPUIDX
0, GPU-0
##APPGPU
##PS
##CWD
##LEDGER
##JOBS
##END
"""


class ProbePollTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-probe-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = fp.build_project(self.base / "project")
        fpf.build_portfolio(self.root)
        self.ssh = fp.fake_ssh(self.base / "bin", "ok", TARGET_OUTPUT)
        self.probe(False)
        config = json.loads(json.dumps(town.DEFAULT_CONFIG))
        config["remote"]["enabled"] = False
        self.town = town.Town(self.root, config, now_fn=lambda: NOW, remote_enabled=True, ssh_cmd=[str(self.ssh)],
                              launchctl_cmd=[str(fp.fake_launchctl(self.base / "lbin", "pid"))], local_tz=fpf.LOCAL_TZ)
        self.town.remote = None  # 这里只看 probe.json 打开的那些
        self.addCleanup(self.town.stop)

    def probe(self, enabled, bundles=BUNDLES, every_min=1, host="cluster"):
        path = self.root / "portfolio" / "probe.json"
        fp.write_json(path, {"version": 1, "remote": {"note": "说明", host: {"enabled": enabled, "every_min": every_min, "bundles": bundles}}})
        # 同一秒里改两次时缓存认不出来：修改时间往后拨
        stamp = time.time() + getattr(self, "_bump", 0)
        self._bump = getattr(self, "_bump", 0) + 2
        import os
        os.utime(path, (stamp, stamp))

    def target(self, wait=True):
        deadline = time.monotonic() + 8
        while True:
            hosts = {h["alias"]: h for h in self.town.snapshot()["portfolio"]["hosts"]}
            host = hosts["cluster"]
            if not wait or host["polled"] or time.monotonic() > deadline:
                return host
            time.sleep(0.05)

    def calls(self) -> int:
        path = self.base / "bin" / "ssh.calls"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def test_closed_means_no_ssh_at_all(self):
        host = self.target(wait=False)
        self.assertFalse(host["polled"])
        self.assertEqual(self.town.probe_pollers, {})
        self.assertEqual(self.calls(), 0)

    def test_open_polls_and_fills_the_host(self):
        self.probe(True)
        host = self.target()
        self.assertTrue(host["polled"])
        self.assertTrue(host["ok"])
        self.assertEqual(len(host["gpus"]), 8)
        self.assertTrue(all(g["live"] for g in host["gpus"]))
        cards = {g["index"]: g for g in host["gpus"]}
        self.assertEqual(cards[2]["users"], [{"project": "alpha", "used_mib": 19722}])
        self.assertEqual(cards[2]["used_mib"], 4000)
        self.assertEqual(cards[2]["util"], 20)
        self.assertEqual(cards[4]["actual"], "alpha")
        self.assertEqual(cards[7]["users"][0]["project"], "other")  # 认不出来的算别人的
        self.assertFalse(cards[0]["users"])
        args = (self.base / "bin" / "ssh.args").read_text().split("\0")
        self.assertIn("cluster", args)
        self.assertIn("BatchMode=yes", args)

    def test_command_lines_never_reach_the_page(self):
        self.probe(True)
        self.target()
        text = json.dumps(self.town.snapshot(), ensure_ascii=False)
        self.assertNotIn("secret-arg", text)
        self.assertNotIn("/data/shared/alpha/hub/alpha-exp", text)

    def test_script_is_read_only(self):
        self.probe(True)
        self.target()
        script = (self.base / "bin" / "ssh.args").read_text().split("\0")[-2]
        for word in ("rm ", "kill", "mv ", "touch", "tee", "nohup", "> /", ">>"):
            self.assertNotIn(word, script.replace("2>/dev/null", "").replace("2>&1", ""), word)

    def test_top_level_remote_stays_the_old_host(self):
        self.probe(True)
        self.target()
        self.assertEqual(self.town.snapshot()["remote"], town.disabled_remote("gpu1"))

    def test_switch_is_read_while_running(self):
        self.probe(True)
        self.assertTrue(self.target()["polled"])
        self.probe(False)
        self.town.snapshot()
        self.assertEqual(self.town.probe_pollers, {})
        self.assertFalse(self.target(wait=False)["polled"])

    def test_failure_is_reported_not_hidden(self):
        (self.base / "bin" / "ssh.mode").write_text("fail")
        self.probe(True)
        host = self.target()
        self.assertTrue(host["polled"])
        self.assertFalse(host["ok"])
        self.assertIn("Connection refused", host["error"])

    def test_hosts_json_cannot_add_a_machine(self):
        path = self.root / "portfolio" / "hosts.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["hosts"]["cluster"]["polled_by_town"] = True
        doc["hosts"]["cluster"]["enabled"] = True
        fp.write_json(path, doc)
        self.assertFalse(self.target(wait=False)["polled"])
        self.assertEqual(self.calls(), 0)

    def test_incomplete_bundles_or_bad_names_are_not_polled(self):
        self.probe(True, bundles=["gpu"])
        self.town.snapshot()
        self.assertEqual(self.town.probe_pollers, {})
        self.probe(True, host="cluster; touch /tmp/x")
        self.town.snapshot()
        self.assertEqual(self.town.probe_pollers, {})
        self.probe("true")
        self.town.snapshot()
        self.assertEqual(self.town.probe_pollers, {})

    def test_interval_never_below_a_minute(self):
        self.probe(True, every_min=0.1)
        self.town.snapshot()
        self.assertEqual(self.town.probe_pollers["cluster"].interval, 60)
        self.probe(True, every_min=10)
        self.town.snapshot()
        self.assertEqual(self.town.probe_pollers["cluster"].interval, 600)

    def test_remote_off_switch_also_stops_this(self):
        config = json.loads(json.dumps(town.DEFAULT_CONFIG))
        self.probe(True)
        off = town.Town(self.root, config, now_fn=lambda: NOW, remote_enabled=False, ssh_cmd=[str(self.ssh)],
                        launchctl_cmd=[str(fp.fake_launchctl(self.base / "lbin2", "pid"))], local_tz=fpf.LOCAL_TZ)
        off.snapshot()
        self.assertEqual(off.probe_pollers, {})

    def host_view(self, alias):
        deadline = time.monotonic() + 8
        while True:
            hosts = {h["alias"]: h for h in self.town.snapshot()["portfolio"]["hosts"]}
            if hosts[alias]["polled"] or time.monotonic() > deadline:
                return hosts[alias]
            time.sleep(0.05)

    def test_ssh_alias_finds_the_registered_machine(self):
        """probe.json 写 ssh 别名，hosts.json 登记成机器名：ws1 要落到 workstation 上。"""
        path = self.root / "portfolio" / "hosts.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["hosts"]["workstation"]["owners"] = [{"match": "/data/sim-data/runs/demo_collection", "project": "data_collection"}]
        fp.write_json(path, doc)
        fp.fake_ssh(self.base / "bin", "ok", ONE_CARD_OUTPUT)
        self.probe(True, host="ws1")
        host = self.host_view("workstation")
        self.assertTrue(host["polled"])
        self.assertTrue(host["ok"])
        self.assertFalse(host["managed"])  # 打开轮询不等于纳入管理
        self.assertEqual(host["gpu_count"], 1)
        self.assertEqual(host["gpus"][0]["actual"], "data_collection")
        self.assertEqual(host["gpus"][0]["used_mib"], 47099)
        args = (self.base / "bin" / "ssh.args").read_text().split("\0")
        self.assertIn("ws1", args)
        text = json.dumps(self.town.snapshot(), ensure_ascii=False)
        self.assertNotIn("demo_collection", text)  # 工作目录不给网页

    def test_polled_unmanaged_machine_counts_on_both_sides(self):
        before = self.town.snapshot()["portfolio"]["totals"]["gpus_total"]
        fp.fake_ssh(self.base / "bin", "ok", ONE_CARD_OUTPUT)
        self.probe(True, host="ws1")
        self.host_view("workstation")
        totals = self.town.snapshot()["portfolio"]["totals"]
        self.assertEqual(totals["gpus_total"], before + 1)
        self.assertEqual((totals["gpus_in_use"], totals["gpus_polled"]), (1, 1))

    def test_laptop_wake_up_flash_is_not_in_use(self):
        """laptop 空着时第一次 nvidia-smi 读到过利用率 27%、显存 16 MiB：这不算在用。"""
        fp.fake_ssh(self.base / "bin", "ok", IDLE_LAPTOP_OUTPUT)
        self.probe(True, host="laptop")
        host = self.host_view("laptop")
        self.assertEqual(host["gpus"][0]["util"], 27)
        self.assertFalse(host["gpus"][0]["in_use"])
        self.assertIsNone(host["gpus"][0]["actual"])
        self.assertEqual(self.town.snapshot()["portfolio"]["totals"]["gpus_in_use"], 0)

    def test_sleeping_laptop_is_quiet(self):
        (self.base / "bin" / "ssh.mode").write_text("fail")
        self.probe(True, host="laptop")
        host = self.host_view("laptop")
        self.assertTrue(host["polled"])
        self.assertFalse(host["ok"])
        self.assertTrue(host["offline_is_normal"])  # 页面写"可能休眠"


@unittest.skipUnless(
    (TESTS_DIR.parent.parent / "portfolio" / "probe.json").is_file()
    and (TESTS_DIR.parent.parent / "portfolio" / "hosts.json").is_file(),
    "个人 portfolio 配置未包含在开源仓库中",
)
class RealPatchTests(unittest.TestCase):
    def test_real_probe_and_hosts_are_valid_json(self):
        project = TESTS_DIR.parent.parent
        probe = json.loads((project / "portfolio" / "probe.json").read_text(encoding="utf-8"))
        hosts = json.loads((project / "portfolio" / "hosts.json").read_text(encoding="utf-8"))
        self.assertIsInstance(probe.get("remote"), dict)
        self.assertIsInstance(hosts.get("hosts"), dict)
