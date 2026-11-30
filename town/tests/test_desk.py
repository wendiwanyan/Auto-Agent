"""审批台（town/desk.py、server.py 的 /api/todo/desk）的测试。真 HTTP、真配对、真伪终端；批准协议跑真的批准脚本，
补丁用真的 patch，remote.sh、hub.py、launchctl 是假的。

覆盖：谁能看、谁能点（只有令牌不行、开关关着不开）；接入流程的状态只看真实文件、顺序卡得住；看到的和批的是同一份（sha）；
打补丁全有或全无、认不出的写法和不许改的文件一律不打；批准协议的打字确认、留底、只读；简报的回答原样写进去；选版本；
复制 runner 先校验；交接；干跑和急停实测；中台卡片；Lean 陈述；人工节点。

运行：python3 -m unittest discover town/tests
"""

import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOWN_DIR = TESTS_DIR.parent
PROJECT = TOWN_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOWN_DIR))

import desk as town_desk  # noqa: E402
import fake_portfolio as fpf  # noqa: E402
import fake_project as fp  # noqa: E402
import fullmode  # noqa: E402
import todo  # noqa: E402
from test_fullmode_host import FullEnv, setUpModule as host_setup  # noqa: E402

PROTO = "alpha-demo"
BRIEF = "research/briefs/2026-11-06-alpha-demo.md"
HANDOVER_SESSION = "7e570000-0000-4000-8000-000000000001"  # 不能是真会话的编号：这台机器上开着时，测试会被 session_open_elsewhere 挡住
BRIEF_TEXT = """# 研究简报：演示

- 编号：RB-1
- 状态：草稿，等用户确认（第 11 节的 2 个问题待答）
- 创建日期：2026-11-06
- 批准日期：
- 项目的家：{home}

## 10. 变更记录

| 日期 | 改了哪一节 | 改动内容 | 批准人 |
|---|---|---|---|
| 2026-11-06 | 全部 | 起草 | 未批准 |

## 11. 确认时要你答的 2 个问题

1. **主张：** 讲三关吗？选项：① 讲三关 ② 不讲；建议：① 讲三关
2. **Lean：** 迁不迁？

## 12. 后面还有一节

别动我。
"""
SPEC = {"id": PROTO, "title": "演示协议", "brief": BRIEF,
        "host": {"alias": "target", "device": "cuda", "gpus": [2], "gpu_mem_gb": 40, "max_parallel": 1, "yield_to": []},
        "experiments": [{"id": "e1", "question": "问什么", "expected": "预期", "against": "反对", "primary_metric": "m", "goal": "max",
                         "seeds": [1, 2, 3], "arms": [{"name": "a", "role": "method", "tuning_budget": 0}]}]}
RUNNER_JSON = {"protocol": PROTO, "driver": "hub", "active": True, "host": "target", "remote_root": f"/mnt/x/hub/{PROTO}",
               "python": "/usr/bin/python3", "entry": "run_one.py", "ledger": "runs-target.jsonl", "outputs": ["results"], "lease_hours": 24,
               "yield_to": [], "stop_files": [], "env": {}, "wrapper": []}
PATCH_ONE = """--- a/hub/settings-a.json
+++ b/hub/settings-a.json
@@ -1,3 +1,3 @@
 {
-  "x": 1
+  "x": 2
 }
"""
PATCH_TWO = """--- a/hub/settings-a.json
+++ b/hub/settings-a.json
@@ -1,3 +1,3 @@
 {
-  "x": 2
+  "x": 3
 }
"""
FAKE_HUB = """#!/usr/bin/env python3
import sqlite3, sys
from pathlib import Path
if not sys.stdin.isatty():
    print("决策卡片只能由你本人在终端里回复。")
    sys.exit(2)
root = Path(__file__).resolve().parent
conn = sqlite3.connect(root / "state" / "hub.db")
conn.execute("update decisions set status = 'answered', answer = ?, answered_at = '2026-11-04T10:15:00' where id = ?", (sys.argv[3], int(sys.argv[2])))
conn.commit()
print(f"已回复卡片 #{sys.argv[2]}：{sys.argv[3]}")
"""
FAKE_REMOTE = """#!/usr/bin/env bash
set -eu
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
echo "$1" >> "$HERE/calls.log"
case "$1" in
  sync) echo "同步好了"; [ ! -f "$HERE/fail-sync" ] ;;
  preflight) echo "[通过] 准入"; [ ! -f "$HERE/fail-preflight" ] ;;
  start)
    if [ -f "$HERE/start-anyway" ]; then echo "起来了"; exit 0; fi
    if [ -f "$ROOT/portfolio/STOP_ALL" ]; then echo "[失败] STOP_ALL：本机有 portfolio/STOP_ALL，不起新作业"; exit 1; fi
    echo "没有急停也不该走到这里"; exit 0 ;;
  halt) echo "停了" ;;
  status) echo '{"workers": 0}' ;;
esac
"""
FAKE_STATEMENT = """#!/usr/bin/env python3
import sys
if not sys.stdin.isatty():
    print("批准必须由你本人在终端里运行。")
    sys.exit(2)
print("ARGS", sys.argv[1:])
if input("确认批准？批准后以上文件将被冻结 [y/N] ").strip().lower() != "y":
    print("已取消。")
    sys.exit(1)
print("已批准")
"""


def setUpModule():
    host_setup()


def real_sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Env(FullEnv):
    def __init__(self, prefix="desk", **kw):
        super().__init__(prefix=prefix, **kw)
        self.desk = self.server.town.desk
        self.desk.docs_script = None
        self.desk.state_dir.mkdir(parents=True, exist_ok=True)
        self.desk._hub_stale = lambda: False  # 假的 launchctl 给的进程号不是中台
        tools = self.root / "tools"
        tools.mkdir(parents=True, exist_ok=True)
        for name in ("approve_protocol.py", "runlog.py"):
            shutil.copy(PROJECT / "tools" / name, tools / name)
        self.write_kickstart()
        conn = sqlite3.connect(self.root / "hub" / "state" / "hub.db")  # 假数据里有在跑的任务，中台重启不了
        conn.execute("update tasks set status = 'done' where status = 'running'")
        conn.commit()
        conn.close()
        (self.root / "hub" / "hub.py").write_text(FAKE_HUB, encoding="utf-8")
        for name in ("remote.sh", "worker.py"):
            fp.write(self.root / town_desk.TEMPLATE_DIR / name, (PROJECT / town_desk.TEMPLATE_DIR / name).read_text(encoding="utf-8"))
        fp.write_json(self.root / "hub" / "patches" / f"{PROTO}-runner.json", RUNNER_JSON)
        fp.write(self.root / BRIEF, BRIEF_TEXT.format(home=self.acl))
        fp.write_json(self.root / "experiments" / PROTO / "protocol.json", SPEC)
        fp.write(self.root / "experiments" / PROTO / "protocol.md", "# 协议说明\n\n一段话。\n")
        fp.write(self.root / "hub" / "settings-a.json", '{\n  "x": 1\n}\n')
        fp.write(self.root / "hub" / "patches" / "one.patch", PATCH_ONE)
        fp.write(self.root / "hub" / "patches" / "two.patch", PATCH_TWO)
        (self.root / "portfolio").mkdir(exist_ok=True)
        self.flow(self.default_steps())

    def write_kickstart(self):
        """假 launchctl：kickstart 时往中台日志写一行"中台启动"，list 照旧。"""
        script = self.launchctl
        log = self.root / "hub" / "state" / "hub.log"
        script.write_text(f"""#!/bin/sh
dir=$(dirname "$0")
echo "$*" >> "$dir/launchctl.calls"
case "$1" in
  kickstart) echo "$(date) 中台启动，规则文件 x" >> "{log}" ;;
  *) printf '{{\\n\\t"Label" = "com.autoagent.hub";\\n\\t"PID" = 4242;\\n}};\\n' ;;
esac
""", encoding="utf-8")

    def launchctl_calls(self) -> list:
        path = self.launchctl.parent / "launchctl.calls"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def default_steps(self) -> list:
        return [
            {"id": "patches", "kind": "patches", "title": "中台补丁", "patches": ["one", "two"], "restart_hub": True, "why": "因为要修"},
            {"id": "brief", "kind": "brief", "title": "确认简报"},
            {"id": "runner", "kind": "runner", "title": "复制 runner"},
            {"id": "handover", "kind": "handover", "title": "交接", "say": "这条线交给小镇了",
             "sessions": [{"name": "管理会话", "room": "hq", "session": HANDOVER_SESSION}]},
            {"id": "approve", "kind": "protocol", "title": "批准协议"},
            {"id": "dryrun", "kind": "dryrun", "title": "干跑"},
            {"id": "card", "kind": "card", "title": "回卡片"},
        ]

    def flow(self, steps) -> None:
        fp.write_json(self.root / town_desk.MANIFEST, {"version": 1, "flows": [{"protocol": PROTO, "title": "演示", "room": "alpha", "steps": steps}]})

    def close(self) -> None:
        for path in self.root.glob("experiments/*/protocol.json"):
            self.desk._set_frozen(path, False)
        super().close()

    # ----- 接口 -----

    def view(self, key):
        return self.json("GET", f"/api/todo/desk?key={key}")

    def act(self, key, action, sha=None, **fields):
        if sha is None:
            status, view = self.view(key)
            assert status == 200, view
            sha = view["sha"]
        return self.json("POST", "/api/todo/desk/act", {"key": key, "action": action, "sha": sha, **fields})

    def steps(self) -> dict:
        status, data = self.json("GET", "/api/todo")
        assert status == 200, data
        return {s["id"]: s for s in data["flows"][0]["steps"]}

    def key(self, step) -> str:
        return f"flow:{PROTO}:{step}"

    def manifest(self) -> dict:
        path = self.root / town_desk.APPROVED
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"protocols": []}

    def walk_to(self, step) -> None:
        """把流程走到某一步之前（用真实动作走）。"""
        order = ["patches", "brief", "runner", "handover", "approve", "dryrun", "card"]
        for name in order[:order.index(step)]:
            key = self.key(name)
            if name == "patches":
                status, reply = self.act(key, "apply")
            elif name == "brief":
                status, reply = self.act(key, "confirm", answers=[{"n": 1, "choice": "讲三关"}, {"n": 2, "text": "先不迁"}])
            elif name == "runner":
                status, reply = self.act(key, "copy")
            elif name == "handover":
                status, reply = self.act(key, "handover")
            elif name == "approve":
                status, reply = self.act(key, "approve", typed=PROTO)
            else:
                self.install_fake_remote()
                status, reply = self.act(key, "dryrun")
                self.wait_job(key)
            assert status == 200, (name, status, reply)

    def install_fake_remote(self) -> Path:
        path = self.root / "experiments" / PROTO / "runner" / "remote.sh"
        path.write_text(FAKE_REMOTE, encoding="utf-8")
        # 流程认的是模板：模板也换成假的，才不算"和模板不一样"
        (self.root / town_desk.TEMPLATE_DIR / "remote.sh").write_text(FAKE_REMOTE, encoding="utf-8")
        return path.parent

    def wait_job(self, key, seconds=15) -> dict:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            status, view = self.view(key)
            assert status == 200, view
            job = view.get("job") or {}
            if not job.get("running"):
                return job
            time.sleep(0.05)
        raise AssertionError("干跑没结束")


class Base(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.close)
        self.env.pair()


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.env = Env(prefix="access")
        self.addCleanup(self.env.close)

    def test_token_alone_is_not_enough(self):
        key = self.env.key("patches")
        status, reply = self.env.view(key)
        self.assertEqual((status, reply["code"]), (403, "need_pairing"))
        status, reply = self.env.json("POST", "/api/todo/desk/act", {"key": key, "action": "apply", "sha": "x"})
        self.assertEqual((status, reply["code"]), (403, "need_pairing"))
        self.assertEqual((self.env.root / "hub" / "settings-a.json").read_text(), '{\n  "x": 1\n}\n')

    def test_cookie_without_browser_headers_is_refused(self):
        self.env.pair()
        status, _ = self.env.json("GET", f"/api/todo/desk?key={self.env.key('patches')}", browser=False)
        self.assertEqual(status, 403)
        status, _ = self.env.json("POST", "/api/todo/desk/act", {"key": "k", "action": "a", "sha": "x"}, browser=False)
        self.assertEqual(status, 403)

    def test_wrong_token_is_refused(self):
        self.env.pair()
        status, _ = self.env.json("GET", f"/api/todo/desk?key={self.env.key('patches')}", token="nope")
        self.assertEqual(status, 403)

    def test_json_only(self):
        self.env.pair()
        status, reply = self.env.json("POST", "/api/todo/desk/act", {"key": "k", "action": "a", "sha": "x"}, content_type="text/plain")
        self.assertEqual((status, reply["code"]), (415, "json_only"))

    def test_kill_switch_closes_the_desk(self):
        self.env.pair()
        (self.env.manager.state_root / fullmode.OFF_FILE).write_text("")
        status, reply = self.env.view(self.env.key("patches"))
        self.assertEqual((status, reply["code"]), (403, "desk_off"))

    def test_list_shows_steps_but_says_not_enabled(self):
        status, data = self.env.json("GET", "/api/todo")
        self.assertEqual(status, 200)
        self.assertFalse(data["desk"]["enabled"])
        self.assertEqual(data["flows"][0]["steps"][0]["id"], "patches")
        self.env.pair()
        self.assertTrue(self.env.json("GET", "/api/todo")[1]["desk"]["enabled"])


class OffSwitchTests(unittest.TestCase):
    def test_no_pairing_means_no_desk(self):
        env = Env(prefix="off", full_mode=False)
        self.addCleanup(env.close)
        status, reply = env.view(env.key("patches"))
        self.assertEqual((status, reply["code"]), (403, "desk_off"))
        self.assertFalse(env.json("GET", "/api/todo")[1]["desk"]["enabled"])


class FlowTests(Base):
    def test_first_unfinished_step_is_current_and_rest_wait(self):
        steps = self.env.steps()
        self.assertEqual(steps["patches"]["status"], "todo")
        self.assertTrue(steps["patches"]["current"])
        for name in ("brief", "runner", "handover", "approve", "dryrun", "card"):
            self.assertEqual(steps[name]["status"], "later", name)

    def test_later_steps_cannot_be_acted_on(self):
        key = self.env.key("approve")
        status, view = self.env.view(key)
        self.assertEqual(status, 200)
        self.assertEqual(view["actions"], [])
        self.assertIn("还点不了", view["locked"])
        status, reply = self.env.act(key, "approve", sha=view["sha"], typed=PROTO)
        self.assertEqual((status, reply["code"]), (409, "not_allowed"))
        self.assertNotIn(PROTO, [x["id"] for x in self.env.manifest()["protocols"]])

    def test_badge_counts_a_waiting_flow_and_hides_duplicates(self):
        status, data = self.env.json("GET", "/api/todo")
        self.assertEqual(data["counts"]["flows"], 1)
        keys = {x["key"] for x in data["items"]}
        self.assertNotIn(f"gate:protocol:{PROTO}", keys)
        self.assertNotIn(f"gate:brief:{Path(BRIEF).name}", keys)
        self.assertIn("gate:protocol:unapproved-exp", keys)

    def test_step_state_comes_from_real_files(self):
        (self.env.root / "hub" / "settings-a.json").write_text('{\n  "x": 3\n}\n')  # 有人在终端里打过了
        self.assertEqual(self.env.steps()["patches"]["status"], "done")

    def test_full_walk(self):
        self.env.walk_to("card")
        steps = self.env.steps()
        for name in ("patches", "brief", "runner", "handover", "approve", "dryrun"):
            self.assertEqual(steps[name]["status"], "done", (name, steps[name]))
        self.assertEqual(steps["card"]["status"], "waiting")

    def test_optional_step_can_be_skipped_required_cannot(self):
        steps = self.env.default_steps()
        steps[0]["optional"] = True
        self.env.flow(steps)
        status, view = self.env.view(self.env.key("patches"))
        self.assertIn("skip", [a["id"] for a in view["actions"]])
        status, reply = self.env.act(self.env.key("patches"), "skip")
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.env.steps()["patches"]["status"], "skipped")
        self.assertTrue(self.env.steps()["brief"]["current"])
        status, reply = self.env.act(self.env.key("brief"), "skip")
        self.assertEqual((status, reply["code"]), (409, "not_allowed"))

    def test_agent_step_waits_for_its_report(self):
        steps = self.env.default_steps()
        steps.insert(0, {"id": "smoke", "kind": "agent", "title": "冒烟", "done_file": "hub/patches/smoke.json"})
        self.env.flow(steps)
        self.assertEqual(self.env.steps()["smoke"]["status"], "waiting")
        status, data = self.env.json("GET", "/api/todo")
        self.assertEqual(data["counts"]["flows"], 0)  # 等 Claude 的不算等你
        fp.write_json(self.env.root / "hub" / "patches" / "smoke.json", {"ok": True, "summary": "三个入口都跑通了"})
        self.assertEqual(self.env.steps()["smoke"]["note"], "三个入口都跑通了")
        self.assertTrue(self.env.steps()["patches"]["current"])


class PatchTests(Base):
    def target(self):
        return self.env.root / "hub" / "settings-a.json"

    def test_view_shows_diff_and_targets(self):
        status, view = self.env.view(self.env.key("patches"))
        self.assertEqual(status, 200)
        self.assertEqual(view["why"], "因为要修")
        self.assertIn("hub/settings-a.json", view["subtitle"])
        self.assertIn('+  "x": 2', view["blocks"][0]["text"])
        self.assertEqual(view["actions"][0]["id"], "apply")

    def test_apply_is_all_or_nothing_and_restarts_hub(self):
        status, reply = self.env.act(self.env.key("patches"), "apply")
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.target().read_text(), '{\n  "x": 3\n}\n')
        self.assertTrue(any(c.startswith("kickstart -k gui/") for c in self.env.launchctl_calls()))
        self.assertIn("中台启动", reply["message"])
        backups = list((self.env.desk.state_dir / "backups").rglob("settings-a.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), '{\n  "x": 1\n}\n')
        self.assertEqual(list(self.target().parent.glob(".settings-a*")), [])

    def test_sha_must_match_what_you_saw(self):
        status, view = self.env.view(self.env.key("patches"))
        (self.env.root / "hub" / "patches" / "one.patch").write_text(PATCH_ONE.replace('"x": 2', '"x": 9').replace('"x": 2', '"x": 9'))
        status, reply = self.env.act(self.env.key("patches"), "apply", sha=view["sha"])
        self.assertEqual(status, 409)
        self.assertEqual(self.target().read_text(), '{\n  "x": 1\n}\n')

    def test_conflict_changes_nothing(self):
        self.target().write_text('{\n  "x": 7\n}\n')
        steps = self.env.steps()
        self.assertEqual(steps["patches"]["status"], "problem")
        status, view = self.env.view(self.env.key("patches"))
        self.assertEqual(view["actions"], [])
        self.assertEqual(self.target().read_text(), '{\n  "x": 7\n}\n')

    def test_file_changed_after_applying_here_stays_done(self):
        status, reply = self.env.act(self.env.key("patches"), "apply")
        self.assertEqual(status, 200, reply)
        self.target().write_text('{\n  "x": 3,\n  "y": 4\n}\n')  # 后来别的补丁又改了这个文件
        steps = self.env.steps()
        self.assertEqual(steps["patches"]["status"], "done")
        self.assertTrue(steps["brief"]["current"])
        status, view = self.env.view(self.env.key("patches"))
        self.assertEqual(view["actions"], [])

    def test_second_patch_failing_leaves_first_unapplied(self):
        (self.env.root / "hub" / "patches" / "two.patch").write_text(PATCH_TWO.replace('"x": 2', '"x": 5'))
        self.assertEqual(self.env.steps()["patches"]["status"], "problem")
        self.assertEqual(self.target().read_text(), '{\n  "x": 1\n}\n')

    def test_broken_result_changes_nothing(self):
        steps = self.env.default_steps()
        steps[0]["patches"] = ["one"]
        self.env.flow(steps)
        (self.env.root / "hub" / "patches" / "one.patch").write_text(PATCH_ONE.replace('+  "x": 2', '+  "x": '))
        status, reply = self.env.act(self.env.key("patches"), "apply")
        self.assertEqual((status, reply["code"]), (409, "patch_broken"))
        self.assertEqual(self.target().read_text(), '{\n  "x": 1\n}\n')

    def test_ed_scripts_and_foreign_paths_are_refused(self):
        bad = {
            "ed": "1c\n!touch /tmp/pwned\n.\n",
            "lean": PATCH_ONE.replace("hub/settings-a.json", "lean/lakefile.toml"),
            "claude": PATCH_ONE.replace("hub/settings-a.json", ".claude/settings.json"),
            "up": PATCH_ONE.replace("hub/settings-a.json", "hub/../../outside.json"),
            "secret": PATCH_ONE.replace("hub/settings-a.json", "hub/secrets.local.json"),
            "abs": PATCH_ONE.replace("a/hub/settings-a.json", "/etc/passwd").replace("b/hub/settings-a.json", "/etc/passwd"),
            "smuggled": PATCH_ONE + "!rm -rf /\n",
            "town": PATCH_ONE.replace("hub/settings-a.json", "town/chat.py"),
        }
        for name, text in bad.items():
            with self.assertRaises(ValueError, msg=name):
                town_desk.parse_patch(text)

    def test_valid_patch_parses(self):
        sample = (
            "--- a/hub/rules.json\n"
            "+++ b/hub/rules.json\n"
            "@@ -1,3 +1,3 @@\n"
            " {\n"
            "-  \"x\": 1\n"
            "+  \"x\": 2\n"
            " }\n"
        )
        self.assertTrue(town_desk.parse_patch(sample))

    def test_hub_busy_patches_but_does_not_restart(self):
        original = self.env.server.town.snapshot

        def busy(*a, **k):
            state = original(*a, **k)
            state["costs"]["running_tasks"] = 2
            return state
        self.env.server.town.snapshot = busy
        status, reply = self.env.act(self.env.key("patches"), "apply")
        self.assertEqual(status, 200, reply)
        self.assertIn("任务在跑", " ".join(reply["notes"]))
        self.assertFalse(any(c.startswith("kickstart") for c in self.env.launchctl_calls()))
        self.env.desk._hub_stale = lambda: True
        self.assertEqual(self.env.steps()["patches"]["status"], "todo")
        status, view = self.env.view(self.env.key("patches"))
        self.assertEqual(view["actions"][0]["id"], "restart")


class ProtocolTests(Base):
    def setUp(self):
        super().setUp()
        self.env.walk_to("approve")
        self.key = self.env.key("approve")
        self.path = self.env.root / "experiments" / PROTO / "protocol.json"

    def test_view_shows_what_you_approve(self):
        status, view = self.env.view(self.key)
        self.assertEqual(status, 200)
        self.assertEqual(view["sha"], real_sha(self.path))
        self.assertIn("问什么", view["blocks"][0]["text"])
        self.assertTrue(any("协议说明" in b["text"] for b in view["blocks"]))
        self.assertEqual(view["actions"][0]["confirm"], PROTO)

    def test_wrong_typed_id_does_nothing(self):
        for typed in ("", "nope", None):
            status, reply = self.env.act(self.key, "approve", typed=typed)
            self.assertEqual((status, reply["code"]), (400, "bad_confirm"))
        self.assertNotIn(PROTO, [x["id"] for x in self.env.manifest()["protocols"]])

    def test_stale_view_is_refused(self):
        status, view = self.env.view(self.key)
        self.path.write_text(self.path.read_text().replace("问什么", "问别的"), encoding="utf-8")
        status, reply = self.env.act(self.key, "approve", sha=view["sha"], typed=PROTO)
        self.assertEqual((status, reply["code"]), (409, "stale_view"))
        self.assertNotIn(PROTO, [x["id"] for x in self.env.manifest()["protocols"]])

    def test_approve_runs_real_script_snapshots_and_freezes(self):
        sha = real_sha(self.path)
        status, reply = self.env.act(self.key, "approve", typed=PROTO)
        self.assertEqual(status, 200, reply)
        entry = next(x for x in self.env.manifest()["protocols"] if x["id"] == PROTO)
        self.assertEqual(entry["sha256"], sha)
        self.assertEqual(entry["note"], town_desk.SESSION_TAG)
        self.assertIn("已批准", reply["output"])
        snap = self.env.desk.state_dir / "protocols" / PROTO / sha[:16]
        self.assertEqual(real_sha(snap / "protocol.json"), sha)
        self.assertTrue((snap / "brief.md").is_file())
        self.assertTrue(self.path.stat().st_flags & stat.UF_IMMUTABLE)
        with self.assertRaises(OSError):
            self.path.write_text("改一下")
        self.assertEqual(self.env.steps()["approve"]["status"], "done")

    def test_unfreeze_then_changed_file_needs_reapproval(self):
        self.env.act(self.key, "approve", typed=PROTO)
        status, view = self.env.view(self.key)
        self.assertEqual([a["id"] for a in view["actions"]], ["unfreeze"])
        status, reply = self.env.act(self.key, "unfreeze")
        self.assertEqual(status, 200, reply)
        self.path.write_text(self.path.read_text().replace("问什么", "问别的"), encoding="utf-8")
        steps = self.env.steps()
        self.assertEqual(steps["approve"]["status"], "todo")
        self.assertIn("被改过", steps["approve"]["note"])
        status, view = self.env.view(self.key)
        self.assertIn("差在哪", view["blocks"][0]["title"])
        self.assertIn("e1.question", view["blocks"][0]["text"])
        self.assertIn("问别的", view["blocks"][0]["text"])
        status, reply = self.env.act(self.key, "approve", typed=PROTO)
        self.assertEqual(status, 200, reply)
        entry = next(x for x in self.env.manifest()["protocols"] if x["id"] == PROTO)
        self.assertEqual(len(entry["history"]), 1)

    def test_script_refusal_is_shown_and_nothing_recorded(self):
        spec = json.loads(self.path.read_text())
        spec["experiments"][0]["seeds"] = [1]
        self.path.write_text(json.dumps(spec))
        status, reply = self.env.act(self.key, "approve", typed=PROTO)
        self.assertEqual((status, reply["code"]), (400, "script_refused"))
        self.assertIn("seeds", reply["error"])
        self.assertNotIn(PROTO, [x["id"] for x in self.env.manifest()["protocols"]])
        self.assertFalse(self.path.stat().st_flags & stat.UF_IMMUTABLE)

    def test_standalone_protocol_gate(self):
        status, view = self.env.view("gate:protocol:unapproved-exp")
        self.assertEqual(status, 200)
        self.assertEqual(view["actions"][0]["id"], "approve")

    def test_changed_after_approval_is_listed_in_todo(self):
        path = self.env.root / "experiments" / "other" / "protocol.json"
        fp.write_json(path, {"id": "other", "title": "别的"})
        manifest = self.env.manifest()
        manifest["protocols"].append({"id": "other", "sha256": "0" * 64, "approved_at": "2026-11-01"})
        fp.write_json(self.env.root / town_desk.APPROVED, manifest)
        status, data = self.env.json("GET", "/api/todo")
        row = next(x for x in data["items"] if x["key"] == "gate:protocol:other")
        self.assertIn("批准后被改过", row["detail"])


class BriefTests(Base):
    def setUp(self):
        super().setUp()
        self.env.walk_to("brief")
        self.key = self.env.key("brief")
        self.path = self.env.root / BRIEF

    def test_questions_are_parsed_with_options(self):
        status, view = self.env.view(self.key)
        self.assertEqual(status, 200)
        q1, q2 = view["questions"]
        self.assertEqual(q1["options"], ["讲三关", "不讲"])
        self.assertEqual(q1["recommendation"], "① 讲三关")
        self.assertEqual(q2["options"], [])
        self.assertIn("讲三关吗", q1["question"])

    def test_every_question_must_be_answered(self):
        status, reply = self.env.act(self.key, "confirm", answers=[{"n": 1, "choice": "讲三关"}])
        self.assertEqual((status, reply["code"]), (400, "need_answer"))
        self.assertIn("等用户确认", self.path.read_text())

    def test_unknown_choice_does_not_count(self):
        status, reply = self.env.act(self.key, "confirm", answers=[{"n": 1, "choice": "编的"}, {"n": 2, "text": "先不迁"}])
        self.assertEqual((status, reply["code"]), (400, "need_answer"))

    def test_confirm_writes_answers_verbatim_and_records(self):
        status, reply = self.env.act(self.key, "confirm", answers=[{"n": 1, "choice": "讲三关", "text": "但要写清局限"}, {"n": 2, "text": "先不迁"}])
        self.assertEqual(status, 200, reply)
        text = self.path.read_text()
        self.assertRegex(text, r"(?m)^- 状态：已批准（小镇审批台")
        self.assertRegex(text, r"(?m)^- 批准日期：\d{4}-\d{2}-\d{2}$")
        self.assertIn("| 用户确认（小镇审批台）", text)
        self.assertIn("1. 选了：讲三关；但要写清局限", text)
        self.assertIn("2. 先不迁", text)
        self.assertLess(text.index("### 你的回答"), text.index("## 12. 后面还有一节"))
        self.assertIn("别动我。", text)
        self.assertEqual(self.env.steps()["brief"]["status"], "done")
        status, data = self.env.json("GET", "/api/todo")
        # 回答交给房间的 Claude 记进 DECISIONS：有这件待办的对话
        conv = self.env.manager.todo_conversation("alpha", f"desk:{self.key}")
        self.assertIsNotNone(conv)

    def test_brief_field_must_point_into_briefs_folder(self):
        path = self.env.root / "experiments" / PROTO / "protocol.json"
        fp.write_json(path, {**json.loads(path.read_text()), "brief": "hub/rules.json"})
        self.assertEqual(self.env.steps()["brief"]["status"], "problem")
        status, reply = self.env.view(self.key)
        self.assertEqual(status, 409, reply)

    def test_stale_brief_is_refused(self):
        status, view = self.env.view(self.key)
        self.path.write_text(self.path.read_text() + "\n多一行\n")
        status, reply = self.env.act(self.key, "confirm", sha=view["sha"], answers=[{"n": 1, "choice": "讲三关"}, {"n": 2, "text": "x"}])
        self.assertEqual((status, reply["code"]), (409, "stale_view"))

    def test_await_status_is_recognized_in_todo(self):
        self.assertTrue(todo.BRIEF_AWAIT.search("草稿，等用户确认"))
        self.assertFalse(todo.BRIEF_AWAIT.search("草稿"))


class VariantTests(Base):
    def setUp(self):
        super().setUp()
        self.base_spec = json.loads((self.env.root / "experiments" / PROTO / "protocol.json").read_text())
        fp.write_json(self.env.root / "hub" / "patches" / "v-a.json", {**self.base_spec, "title": "甲版"})
        fp.write_json(self.env.root / "hub" / "patches" / "v-b.json", {**self.base_spec, "title": "乙版"})
        fp.write(self.env.root / "hub" / "patches" / "v-a.md", "# 甲版说明\n")
        steps = [{"id": "version", "kind": "variant", "title": "重批哪一版", "question": "重批哪一版？", "options": [
            {"label": "甲", "effect": "推荐", "recommended": True, "file": "hub/patches/v-a.json", "md": "hub/patches/v-a.md"},
            {"label": "乙", "file": "hub/patches/v-b.json"}]},
            {"id": "approve", "kind": "protocol", "title": "批准"}]
        self.env.flow(steps)
        self.key = self.env.key("version")

    def test_choice_replaces_file_and_unblocks_approve(self):
        status, view = self.env.view(self.key)
        self.assertEqual([o["label"] for o in view["options_full"]], ["甲", "乙"])
        self.assertTrue(view["options_full"][0]["recommended"])
        status, reply = self.env.act(self.key, "choose", choice="甲")
        self.assertEqual(status, 200, reply)
        spec = json.loads((self.env.root / "experiments" / PROTO / "protocol.json").read_text())
        self.assertEqual(spec["title"], "甲版")
        self.assertIn("甲版说明", (self.env.root / "experiments" / PROTO / "protocol.md").read_text())
        steps = self.env.steps()
        self.assertEqual(steps["version"]["status"], "done")
        self.assertTrue(steps["approve"]["current"])

    def test_unknown_choice_refused(self):
        before = (self.env.root / "experiments" / PROTO / "protocol.json").read_bytes()
        status, reply = self.env.act(self.key, "choose", choice="丙")
        self.assertEqual(status, 409, reply)
        self.assertEqual((self.env.root / "experiments" / PROTO / "protocol.json").read_bytes(), before)

    def test_changing_file_after_choice_reopens_the_step(self):
        self.env.act(self.key, "choose", choice="甲")
        (self.env.root / "experiments" / PROTO / "protocol.json").write_text(json.dumps({**self.base_spec, "title": "丙版"}))
        self.assertEqual(self.env.steps()["version"]["status"], "todo")


class RemoteTests(Base):
    """假 ssh：不连任何机器，把命令在本地 sh 里跑，脚本从标准输入来。"""

    def setUp(self):
        super().setUp()
        self.folder = self.env.base / "remote-dir"
        fake = self.env.base / "bin" / "fake-ssh"
        fake.write_text(f'#!/bin/sh\nPATH="{fake.parent}:$PATH"\nexport PATH\nshift\nexec /bin/sh -c "$1"\n')
        fake.chmod(0o755)
        shim = fake.parent / "setsid"  # 服务器是 Linux，这台 Mac 上没有 setsid
        shim.write_text('#!/bin/sh\nexec "$@"\n')
        shim.chmod(0o755)
        self.env.desk.ssh_cmd = [str(fake)]
        self.env.desk.remote_poll_s = 0.05
        self.script = self.env.root / "hub" / "patches" / "smoke.sh"
        self.script.write_text('echo "a rc=0 seconds=1" >> status.txt\necho finished >> status.txt\n')
        self.step = {"id": "smoke", "kind": "remote", "title": "冒烟", "host": "target", "remote_dir": str(self.folder),
                     "script": "hub/patches/smoke.sh", "status_file": "status.txt", "optional": True}
        self.env.flow([self.step, {"id": "approve", "kind": "protocol", "title": "批准"}])
        self.key = self.env.key("smoke")

    def wait(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            step = self.env.steps()["smoke"]
            if step["status"] != "waiting":
                return step
            time.sleep(0.05)
        raise AssertionError("一直在等")

    def test_view_shows_script_and_needs_a_click(self):
        status, view = self.env.view(self.key)
        self.assertEqual(status, 200, view)
        self.assertIn("rc=0", view["blocks"][0]["text"])
        self.assertIn("target", view["subtitle"])
        self.assertEqual(self.env.steps()["smoke"]["status"], "todo")
        self.assertFalse(self.folder.exists())

    def test_click_runs_and_passes(self):
        status, reply = self.env.act(self.key, "remote")
        self.assertEqual(status, 200, reply)
        step = self.wait()
        self.assertEqual(step["status"], "done", step)
        self.assertTrue(self.env.steps()["approve"]["current"])
        self.assertTrue(list(self.folder.glob("desk-run-*.sh")))

    def test_failure_shows_problem_and_can_rerun(self):
        self.script.write_text('echo "a rc=1 seconds=1" >> status.txt\necho finished >> status.txt\n')
        self.env.act(self.key, "remote")
        self.assertEqual(self.wait()["status"], "problem")
        status, view = self.env.view(self.key)
        self.assertFalse(view["job"]["ok"])
        self.assertEqual([a["id"] for a in view["actions"]], ["remote", "skip"])
        self.assertFalse(self.env.steps()["approve"].get("current"))

    def test_changed_script_reopens(self):
        self.env.act(self.key, "remote")
        self.wait()
        self.script.write_text(self.script.read_text() + "# 改了\n")
        self.assertEqual(self.env.steps()["smoke"]["status"], "todo")

    def test_town_restart_picks_up_result(self):
        self.env.act(self.key, "remote")
        self.wait()
        self.env.desk._jobs.clear()
        events = self.env.desk.state_dir / "log.jsonl"
        lines = [x for x in events.read_text().splitlines() if '"remote_done"' not in x]
        events.write_text("\n".join(lines) + "\n")
        self.assertEqual(self.env.steps()["smoke"]["status"], "waiting")
        status, view = self.env.view(self.key)
        self.assertEqual(status, 200, view)
        self.assertTrue(view["job"]["ok"])
        self.assertEqual(self.env.steps()["smoke"]["status"], "done")

    def test_running_script_lets_later_steps_go_but_not_approval(self):
        self.script.write_text('sleep 30\n')
        steps = [self.step, {"id": "handover", "kind": "handover", "title": "交接", "say": "交给小镇"}, {"id": "approve", "kind": "protocol", "title": "批准"}]
        self.env.flow(steps)
        self.env.desk.remote_poll_s = 60
        self.env.act(self.key, "remote")
        now = self.env.steps()
        self.assertEqual(now["smoke"]["status"], "waiting")
        self.assertTrue(now["handover"].get("current"))
        status, reply = self.env.act(self.env.key("handover"), "handover")
        self.assertEqual(status, 200, reply)
        now = self.env.steps()
        self.assertEqual(now["approve"]["status"], "later")
        self.assertIn("跑完", now["approve"]["note"])
        status, view = self.env.view(self.env.key("approve"))
        self.assertEqual(view["actions"], [])
        status, data = self.env.json("GET", "/api/todo")
        self.assertFalse(data["flows"][0]["finished"])

    def test_bad_manifest_values_are_refused(self):
        for field, value in (("host", "target; rm -rf /"), ("remote_dir", "/tmp/$(whoami)"), ("remote_dir", "relative"), ("status_file", "../x")):
            self.env.flow([{**self.step, field: value}])
            status, reply = self.env.view(self.key)
            self.assertEqual((status, reply["code"]), (409, "bad_remote"), (field, value))


class RunnerTests(Base):
    def setUp(self):
        super().setUp()
        self.env.walk_to("runner")
        self.key = self.env.key("runner")
        self.folder = self.env.root / "experiments" / PROTO / "runner"

    def test_copy_writes_exactly_three_files(self):
        status, reply = self.env.act(self.key, "copy")
        self.assertEqual(status, 200, reply)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["remote.sh", "runner.json", "worker.py"])
        self.assertEqual(self.env.steps()["runner"]["status"], "done")

    def test_bad_config_writes_nothing(self):
        fp.write_json(self.env.root / "hub" / "patches" / f"{PROTO}-runner.json", {**RUNNER_JSON, "lease_hours": 9999})
        status, reply = self.env.act(self.key, "copy")
        self.assertEqual((status, reply["code"]), (400, "bad_runner"))
        self.assertIn("lease_hours", reply["error"])
        self.assertFalse(self.folder.exists())

    def test_template_changed_later_offers_overwrite_with_backup(self):
        self.env.act(self.key, "copy")
        template = self.env.root / town_desk.TEMPLATE_DIR / "worker.py"
        template.write_text(template.read_text() + "\n# 改过\n")
        steps = self.env.steps()
        self.assertEqual(steps["runner"]["status"], "todo")
        self.assertIn("worker.py", steps["runner"]["note"])
        status, reply = self.env.act(self.key, "copy")
        self.assertEqual(status, 200, reply)
        self.assertIn("# 改过", (self.folder / "worker.py").read_text())
        self.assertTrue(list((self.env.desk.state_dir / "backups").rglob("worker.py")))


class HandoverTests(Base):
    def setUp(self):
        super().setUp()
        self.env.walk_to("handover")
        self.key = self.env.key("handover")

    def test_record_marks_done(self):
        status, view = self.env.view(self.key)
        self.assertEqual(view["say"], "这条线交给小镇了")
        self.assertEqual(view["sessions"][0]["session8"], HANDOVER_SESSION[:8])
        status, reply = self.env.act(self.key, "handover")
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.env.steps()["handover"]["status"], "done")

    def test_terminal_types_the_sentence_without_pressing_enter(self):
        status, reply = self.env.json("POST", "/api/todo/terminal", {"action": "handover", "key": self.key, "index": 0, "room": "hq", "cols": 80, "rows": 24})
        self.assertEqual(status, 200, reply)
        self.assertTrue(reply["typed"])
        self.assertFalse(reply["submitted"])
        term = self.env.manager.term(reply["id"])
        self.assertEqual(term.key[1:], ("session", HANDOVER_SESSION))
        term.close()

    def test_terminal_bad_index(self):
        status, reply = self.env.json("POST", "/api/todo/terminal", {"action": "handover", "key": self.key, "index": 5, "room": "hq"})
        self.assertEqual(status, 400, reply)

    def test_terminal_needs_pairing(self):
        status, _ = self.env.json("POST", "/api/todo/terminal", {"action": "handover", "key": self.key, "index": 0, "room": "hq"}, cookie=None)
        self.assertEqual(status, 403)


class DryRunTests(Base):
    def setUp(self):
        super().setUp()
        self.env.walk_to("dryrun")
        self.folder = self.env.install_fake_remote()
        self.key = self.env.key("dryrun")
        self.stop = self.env.root / "portfolio" / "STOP_ALL"

    def test_pass_removes_stop_file(self):
        status, reply = self.env.act(self.key, "dryrun")
        self.assertEqual(status, 200, reply)
        job = self.env.wait_job(self.key)
        self.assertTrue(job["ok"], job["output"])
        self.assertIn("急停有效", job["output"])
        self.assertFalse(self.stop.exists())
        self.assertEqual((self.folder / "calls.log").read_text().split(), ["sync", "preflight", "start"])
        self.assertEqual(self.env.steps()["dryrun"]["status"], "done")

    def test_preflight_failure_does_not_pass(self):
        (self.folder / "fail-preflight").write_text("")
        self.env.act(self.key, "dryrun")
        self.assertFalse(self.env.wait_job(self.key)["ok"])
        self.assertFalse(self.stop.exists())
        self.assertEqual(self.env.steps()["dryrun"]["status"], "todo")
        self.assertEqual(self.env.steps()["dryrun"]["note"], "上次没过")

    def test_start_getting_through_halts_and_fails(self):
        (self.folder / "start-anyway").write_text("")
        self.env.act(self.key, "dryrun")
        job = self.env.wait_job(self.key)
        self.assertFalse(job["ok"])
        self.assertIn("halt", (self.folder / "calls.log").read_text())
        self.assertFalse(self.stop.exists())

    def test_existing_stop_file_is_left_alone(self):
        self.stop.write_text("你建的")
        self.env.act(self.key, "dryrun")
        self.assertTrue(self.env.wait_job(self.key)["ok"])
        self.assertEqual(self.stop.read_text(), "你建的")

    def test_second_click_while_running_is_refused(self):
        self.env.desk._busy.acquire()
        try:
            status, reply = self.env.act(self.key, "dryrun")
            self.assertEqual((status, reply["code"]), (409, "busy"))
        finally:
            self.env.desk._busy.release()

    def test_result_expires_when_protocol_changes(self):
        self.env.act(self.key, "dryrun")
        self.env.wait_job(self.key)
        self.assertEqual(self.env.steps()["dryrun"]["status"], "done")
        approve = self.env.key("approve")
        self.env.act(approve, "unfreeze")
        path = self.env.root / "experiments" / PROTO / "protocol.json"
        path.write_text(path.read_text().replace("问什么", "问别的"), encoding="utf-8")
        self.assertEqual(self.env.steps()["approve"]["status"], "todo")


class CardTests(Base):
    def add_card(self, title=f"要执行「{PROTO}：起作业」吗？", ident=50):
        conn = sqlite3.connect(self.env.root / "hub" / "state" / "hub.db")
        conn.execute("insert into decisions (id, task_id, title, body, options, status, created_at) values (?, null, ?, ?, ?, 'open', ?)",
                     (ident, title, "任务：起作业\n上限：90 分钟", '["同意", "拒绝"]', "2026-11-04T10:00:00"))
        conn.commit()
        conn.close()
        time.sleep(0.01)

    def status(self, ident):
        conn = sqlite3.connect(self.env.root / "hub" / "state" / "hub.db")
        row = conn.execute("select status, answer from decisions where id = ?", (ident,)).fetchone()
        conn.close()
        return row

    def test_standalone_card(self):
        self.add_card(title="要执行「别的规则」吗？", ident=51)
        key = "hub:51"
        status, view = self.env.view(key)
        self.assertEqual(status, 200, view)
        self.assertIn("上限：90 分钟", view["blocks"][0]["text"])
        self.assertEqual([a["choice"] for a in view["actions"]], ["同意", "拒绝"])
        status, reply = self.env.act(key, "answer", choice="同意")
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.status(51), ("answered", "同意"))
        status, reply = self.env.act(key, "answer", sha=view["sha"], choice="同意")
        self.assertEqual(status, 409)

    def test_made_up_option_refused(self):
        self.add_card(title="要执行「别的规则」吗？", ident=52)
        status, reply = self.env.act("hub:52", "answer", choice="都行")
        self.assertEqual(status, 409, reply)
        self.assertEqual(self.status(52)[0], "open")

    def test_flow_card_goes_through_flow(self):
        self.env.walk_to("card")
        self.add_card()
        steps = self.env.steps()
        self.assertEqual(steps["card"]["status"], "todo")
        status, data = self.env.json("GET", "/api/todo")
        self.assertNotIn("hub:50", {x["key"] for x in data["items"]})
        status, reply = self.env.act(self.env.key("card"), "answer", choice="同意")
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.status(50), ("answered", "同意"))
        steps = self.env.steps()
        self.assertEqual(steps["card"]["status"], "done")
        status, data = self.env.json("GET", "/api/todo")
        self.assertTrue(data["flows"][0]["finished"])
        status, view = self.env.view(self.env.key("card"))
        self.assertEqual(view["actions"][0]["id"], "status")
        status, reply = self.env.act(self.env.key("card"), "status")
        self.assertEqual(status, 200, reply)
        self.assertIn("workers", reply["output"])


class StatementTests(Base):
    def setUp(self):
        super().setUp()
        self.ident = "demo-thm"
        lean = self.env.root / "lean" / "AutoResearch" / "Statements" / "Demo.lean"
        fp.write(lean, "theorem demo : 1 = 1 := by rfl\n")
        (self.env.root / "tools" / "approve_statement.py").write_text(FAKE_STATEMENT, encoding="utf-8")
        self.package = self.env.root / "research" / "topic" / "formal" / "demo-approval.md"
        self.write_package("")
        self.key = f"gate:statement:{self.ident}"

    def write_package(self, extra):
        fp.write(self.package, f"""# 审批包：演示

自然语言：一等于一。

## 批准命令

```bash
python3 tools/approve_statement.py \\
  --id {self.ident} \\
  --statement lean/AutoResearch/Statements/Demo.lean \\
  --proof-module AutoResearch.Proofs.Demo \\
  --obligation A=B{extra}
```
""")

    def test_view_shows_package_and_lean(self):
        status, view = self.env.view(self.key)
        self.assertEqual(status, 200, view)
        self.assertIn("一等于一", view["blocks"][0]["text"])
        self.assertIn("theorem demo", view["blocks"][1]["text"])
        self.assertEqual(view["actions"][0]["confirm"], self.ident)

    def test_approve_goes_through_tty_with_y(self):
        status, reply = self.env.act(self.key, "approve", typed=self.ident)
        self.assertEqual(status, 200, reply)
        self.assertIn("已批准", reply["output"])
        self.assertIn("--note", reply["output"])

    def test_unknown_flags_are_refused(self):
        self.write_package(" --by 别人")
        status, view = self.env.view(self.key)
        self.assertEqual(status, 200, view)
        self.assertEqual(view["actions"], [])
        self.assertIn("批不了", view["blocks"][0]["text"])

    def test_args_parser(self):
        self.assertEqual(town_desk.statement_args("python3 tools/approve_statement.py --id a --statement b"), ["--id", "a", "--statement", "b"])
        for bad in ("没有命令", "approve_statement.py --yes x", "approve_statement.py --id"):
            with self.assertRaises(ValueError, msg=bad):
                town_desk.statement_args(bad)


class HumanTests(Base):
    def test_human_gate_records_through_the_room(self):
        now = self.env.acl / "docs" / "NOW.md"
        now.write_text("# 现状\n\n## 等你拍板\n- A9：决定投稿到哪个会议，什么时候投稿。选项：① 主会 ② Findings\n", encoding="utf-8")
        status, data = self.env.json("GET", "/api/todo")
        item = next(x for x in data["items"] if x.get("gate") == "human")
        status, view = self.env.view(item["key"])
        self.assertEqual(status, 200, view)
        self.assertEqual(view["options"], ["主会", "Findings"])
        status, reply = self.env.act(item["key"], "decide", choice="编的")
        self.assertEqual(status, 409, reply)
        status, reply = self.env.act(item["key"], "decide")
        self.assertEqual((status, reply["code"]), (400, "need_answer"))
        status, reply = self.env.act(item["key"], "decide", choice="主会")
        self.assertEqual(status, 200, reply)
        self.assertIsNotNone(self.env.manager.todo_conversation("alpha", item["key"]))


class PromptTests(unittest.TestCase):
    def test_visible_marks_bidi_and_keeps_newlines(self):
        text, kinds = town_desk.visible("甲‮乙\n\t丙")
        self.assertIn("⟨U+202E⟩", text)
        self.assertIn("\n\t丙", text)
        self.assertTrue(kinds)

    def test_spec_changes_finds_every_field_and_reorder(self):
        old = {"host": {"gpus": [2]}, "experiments": [{"id": "a", "expected": "旧"}, {"id": "b", "x": 1}]}
        new = {"host": {"gpus": [2, 3]}, "note": "新字段", "experiments": [{"id": "b", "x": 1}, {"id": "a", "expected": "新"}, {"id": "c"}]}
        text = town_desk.spec_changes(old, new)
        for needle in ("host.gpus", "note", "实验顺序", "a.expected", "原来：旧", "现在：新", "**c**"):
            self.assertIn(needle, text)
        self.assertEqual(town_desk.spec_changes(old, old), "（完全一样）")

    def test_protocol_candidates_differ_only_where_stated(self):
        approved = {
            "draft_note": "v1",
            "host": {"gpus": [0, 1], "max_parallel": 2},
            "experiments": [{"id": "exp-a", "expected": "baseline"}, {"id": "exp-b", "expected": "ablation"}],
        }
        recommended = {
            "draft_note": "v2",
            "host": {"gpus": [0, 1, 2, 3], "max_parallel": 4},
            "experiments": [{"id": "exp-b", "expected": "ablation"}, {"id": "exp-a", "expected": "baseline"}],
        }
        text = town_desk.spec_changes(approved, recommended)
        fields = set(re.findall(r"(?m)^- \*\*(.+?)\*\*", text))
        self.assertEqual(fields, {"draft_note", "host.gpus", "host.max_parallel", "实验顺序"}, text)

    def test_confirm_brief_refuses_unknown_format(self):
        with self.assertRaises(ValueError):
            town_desk.confirm_brief_text("# 没有状态行\n", [], {}, "x", "2026-11-06", "我")


if __name__ == "__main__":
    unittest.main()
