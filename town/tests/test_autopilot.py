"""驾驶引擎在小镇里的口子（town/autopilot.py、server.py 的 /api/autopilot*）和它接进待办、指挥室的部分。接口约定见 autopilot/README.md。
真 HTTP、真配对、真伪终端；签字跑的是仓库里真的 autopilot/charter.py（没有这个文件的那几条跳过），另有假脚本演它拒绝、记错哈希。
引擎本身不跑：看板、数据库、授权书都是测试照合同写进临时目录的（表结构取自 autopilot/engine.py 的 SCHEMA）。

防的失败方式：
- 看板没有、写坏、心跳过期时页面还说引擎活着；看板里的地址、邮箱、家目录漏给页面。
- 只有页面令牌的程序（房间里的 Claude 也读得到令牌）替你回答红线问题、否决、签授权书。
- 页面传来的编号、选项不在看板和库里也照收；同一个问题答两遍；inbox 里留下写了一半的文件。
- 签的不是你看到的那一版；脚本没签成却说签好了；签字记录里的哈希和页面上的对不上还放行。
- 待办漏掉红线问题、没签的授权书；归引擎驾驶的项目还把中台“要不要开跑”的旧卡片算成等你。
- 引擎接手之后指挥室还写“没人接”“Claude 写规则补丁，你打”；引擎其实没在跑却写“引擎会接”。
- 没签授权书的项目，Agent 窗口的说明被放松成“自己定”；窗口里的 Claude 能写 inbox、charters，能跑签字和代批。

运行：python3 -m unittest discover town/tests
"""

import ast
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
TOWN_DIR = TESTS_DIR.parent
PROJECT = TOWN_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOWN_DIR))

import autopilot  # noqa: E402
import chat  # noqa: E402
import control  # noqa: E402
import fake_project as fp  # noqa: E402
import fullmode  # noqa: E402
import server as town  # noqa: E402
import test_control as tc  # noqa: E402  借它的假世界（协议、runner、中台数据库、项目的家）
from test_fullmode_host import NOW, FullEnv, setUpModule as host_setup  # noqa: E402

REAL_CHARTER = PROJECT / "autopilot" / "charter.py"
REAL_POLICY = PROJECT / "autopilot" / "policy.json"
REAL_ENGINE = PROJECT / "autopilot" / "engine.py"
HOOK_NAME = "protect_" + "frozen.py"  # 迁移做没做，charter.py 看冻结 hook 里有没有签字记录这一行
BRIEF = "research/briefs/2026-11-01-alpha.md"  # fake_project 里已批准的那份
# 读不到 engine.py 时用的表结构（和 autopilot/README.md、engine.py 的 SCHEMA 一样）
FALLBACK_SCHEMA = """
create table if not exists turns (id integer primary key, project text, kind text, reason text, status text, session_id text, attempt integer default 0,
  started_at text, ended_at text, cost_usd real, summary text, receipt text, log text);
create table if not exists asks (id integer primary key, project text, red_line text, question text, options text, recommend text, why text,
  blocking integer, status text, answer text, note text, created_at text, answered_at text, turn_id integer);
create table if not exists decisions (id integer primary key, project text, text text, why text, undo text, turn_id integer, created_at text,
  vetoed_at text, veto_note text);
"""
POLICY = {"defaults": {"model": "claude-fable-5-2", "effort": "xhigh", "ultracode": False},
          "modes": {"auto": {"label": "全自动", "gates": {"brief": "charter", "statement": "delegate", "protocol": "delegate", "runner": "auto",
                                                        "launch": "auto", "cleanup": "auto", "submit": "human"}},
                    "semi": {"label": "半自动", "gates": {"brief": "human", "statement": "human", "protocol": "delegate", "runner": "auto",
                                                        "launch": "auto", "cleanup": "auto", "submit": "human"}}},
          "red_lines": {"submit": "对外提交：投稿、比赛正式提交、开源、发帖", "pivot": "放弃、换方向"}}
FAKE_REFUSE = '''#!/usr/bin/env python3
import sys
if __name__ == "__main__":
    if not sys.stdin.isatty():
        print("签字必须由你本人在终端里运行。")
        sys.exit(2)
    typed = input(f"输入项目编号 {sys.argv[2]} 确认签字：")
    print(f"TYPED[{typed.strip()}] 已取消。")
    sys.exit(1)
'''
FAKE_WRONG_HASH = '''#!/usr/bin/env python3
import json, sys
from pathlib import Path
if __name__ == "__main__":
    input(f"输入项目编号 {sys.argv[2]} 确认签字：")
    path = Path(__file__).resolve().parent / "charters" / "signed.json"
    path.write_text(json.dumps({"charters": [{"key": sys.argv[2], "sha256": "0" * 64, "signed_by": "x", "signed_at": "2026-11-04T10:15:00"}]}))
    print("已签字")
'''


def setUpModule():
    host_setup()


def engine_schema() -> str:
    """autopilot/engine.py 里的 SCHEMA（不导入它：导入会去加载中台的脚本）。读不到就用上面那份。"""
    try:
        tree = ast.parse(REAL_ENGINE.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SCHEMA" for t in node.targets):
                return ast.literal_eval(node.value)
    except (OSError, SyntaxError, ValueError):
        pass
    return FALLBACK_SCHEMA


def stamp(moment) -> str:
    return moment.isoformat(timespec="seconds")


def charter_doc(key, mode="auto", home=None, briefs=(BRIEF,), **over) -> dict:
    return {"key": key, "name": f"项目 {key}", "short": key.upper(), "mode": mode, "home": home, "library": None, "briefs": list(briefs),
            "goal": {"main": "把主实验做完", "side": None}, "priority": 1, "deadlines": [{"label": "投稿截止", "date": "2027-01-15"}],
            "hosts": [{"alias": "gpu1", "gpus": [0], "gpu_mem_gb": 20, "max_parallel": 2, "workdir": "/data/me/demo", "yield_to": [], "notes": ""}],
            "budget": {"turns_per_day": 12, "usd_per_day_alert": 60, "gpu_hours_total": None},
            "stop_loss": ["主实验比基线差"], "red_lines_extra": [], "allow_extra": [], "supersedes": ["A13"], "notes": "", **over}


def project_row(key, **over) -> dict:
    return {"key": key, "name": f"项目 {key}", "short": key.upper(), "mode": "auto", "priority": 1, "signed": True, "charter_problem": None,
            "state": "scheduled", "tone": "ok", "headline": "在跑主实验，62/117", "station": "run", "turn": None,
            "last": {"id": 30, "status": "progress", "summary": "补跑了 3 个", "ended_at": "2026-11-04T07:10:00", "cost_usd": 2.1},
            "next_wake": {"at": "2026-11-04T11:00:00", "reason": "等实验跑完"}, "waiting_on": None, "asks": [], "gates": [], "decisions": [],
            "today": {"turns": 3, "cost_usd": 4.2, "decisions": 4}, **over}


def board_doc(now, projects, **engine) -> dict:
    return {"version": 2, "generated_at": stamp(now),
            "engine": {"heartbeat_at": stamp(now), "pid": 123, "paused": False, "hold_until": None, "hold_reason": None, "running": 0,
                       "max_parallel": 2, "turns_today": 5, "turns_cap": 30, "cost_today_usd": 12.3, "model": "claude-fable-5-2",
                       "effort": "xhigh", "migrated": True, **engine},
            "projects": projects, "asks_open": sum(len(p.get("asks") or []) for p in projects),
            "digest": {"date": now.date().isoformat(), "file": f"autopilot/state/digest/{now.date().isoformat()}.md"}}


class Pilot:
    """一个项目目录里引擎那一半的假数据：授权书、签字记录、看板、数据库、摘要。照合同写文件，不跑引擎。"""

    def __init__(self, root: Path, now=NOW):
        self.root, self.now = Path(root), now
        self.ap = self.root / "autopilot"
        (self.ap / "charters").mkdir(parents=True, exist_ok=True)
        fp.write_json(self.ap / "policy.json", json.loads(REAL_POLICY.read_text(encoding="utf-8")) if REAL_POLICY.is_file() else POLICY)
        if (PROJECT / "providers").is_dir():
            shutil.copytree(PROJECT / "providers", self.root / "providers", dirs_exist_ok=True)
            # In offline unit tests, keep the fake `claude` argv-recording stub executable instead of spawning live `agy`.
            stub = self.root / "providers" / "antigravity_host.py"
            if stub.is_file():
                stub.write_text("import os, sys\nargv = sys.argv[sys.argv.index('--') + 1:]\nos.execv(argv[0], argv)\n", encoding="utf-8")

    def real_script(self, migrated=True) -> None:
        """放上仓库里真的 charter.py；迁移做没做它看冻结 hook 里有没有签字记录这一行。"""
        shutil.copy(REAL_CHARTER, self.ap / "charter.py")
        fp.write(self.root / "tools" / HOOK_NAME, '# 测试里的替身\nFROZEN = ["autopilot/charters/signed.json"]\n' if migrated else "# 测试里的替身\n")

    def script(self, text) -> None:
        fp.write(self.ap / "charter.py", text)
        os.utime(self.ap / "charter.py", ns=(time.time_ns(), time.time_ns()))  # 换了脚本：按修改时间缓存的那份要失效

    def charter(self, key, **kw) -> Path:
        return fp.write(self.ap / "charters" / f"{key}.json", json.dumps(charter_doc(key, **kw), ensure_ascii=False, indent=2))

    def sha(self, key) -> str:
        return hashlib.sha256((self.ap / "charters" / f"{key}.json").read_bytes()).hexdigest()

    def records(self) -> dict:
        path = self.ap / "charters" / "signed.json"
        return {e["key"]: e for e in json.loads(path.read_text(encoding="utf-8"))["charters"]} if path.is_file() else {}

    def sign(self, key) -> None:
        """直接写签字记录（真的签字要终端，见 SignTests）。"""
        entries = {**self.records(), key: {"key": key, "sha256": self.sha(key), "mode": "auto", "signed_by": "tester", "signed_at": stamp(self.now), "note": ""}}
        fp.write_json(self.ap / "charters" / "signed.json", {"charters": list(entries.values())})

    def board(self, projects, now=None, **engine) -> dict:
        doc = board_doc(now or self.now, projects, **engine)
        fp.write_json(self.ap / "state" / "board.json", doc)
        return doc

    def db(self) -> sqlite3.Connection:
        (self.ap / "state").mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.ap / "state" / "engine.db")
        conn.executescript(engine_schema())
        return conn

    def execute(self, sql, *args) -> None:
        conn = self.db()
        conn.execute(sql, args)
        conn.commit()
        conn.close()

    def ask(self, ident, project="alpha", options=("主会", "Findings"), status="open", blocking=0, question="投 ACL 主会还是 Findings？") -> dict:
        self.execute("insert into asks (id, project, red_line, question, options, recommend, why, blocking, status, created_at) values (?, ?, 'submit', ?, ?, ?, ?, ?, ?, ?)",
                     ident, project, question, json.dumps(list(options), ensure_ascii=False), options[0] if options else None, "主会的结果够", blocking, status, "2026-11-02T06:00:00")
        return {"id": ident, "red_line": "submit", "question": question, "options": list(options), "recommend": options[0] if options else None,
                "why": "主会的结果够", "blocking": bool(blocking), "created_at": "2026-11-02T06:00:00"}

    def decision(self, ident, project="alpha", text="补跑 3 个 OOM 的运行", vetoed=False) -> dict:
        self.execute("insert into decisions (id, project, text, why, undo, created_at, vetoed_at) values (?, ?, ?, '环境原因', 'halt 后不计入', '2026-11-04T07:09:00', ?)",
                     ident, project, text, "2026-11-04T08:00:00" if vetoed else None)
        return {"id": ident, "at": "2026-11-04T07:09:00", "text": text, "why": "环境原因", "undo": "halt 后不计入", "vetoed": vetoed}

    def inbox(self) -> list:
        folder = self.ap / "state" / "inbox"
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))] if folder.is_dir() else []


def new_pilot(root, now=NOW) -> autopilot.Autopilot:
    return autopilot.Autopilot(root, clean=lambda text, limit: town.clean_text(text, limit, strict=True), now_fn=lambda: now)


# ---------- 看板：读取和降级 ----------

class BoardTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="town-pilot-")))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.data = Pilot(self.root)
        self.pilot = new_pilot(self.root)

    def test_no_board_means_not_enabled(self):
        self.assertEqual(self.pilot.state_view(), {"enabled": False})
        self.assertEqual(self.pilot.overview()["turns"], [])  # 库不存在：空的
        self.assertFalse(self.pilot.drive()["enabled"])

    def test_board_passes_through_with_alive(self):
        ask = {"id": 12, "red_line": "submit", "question": "投哪？", "options": ["主会", "Findings"], "recommend": "主会", "why": "…", "blocking": False,
               "created_at": "2026-11-04T06:00:00"}
        self.data.board([project_row("alpha", asks=[ask], waiting_on="等 gpu1 空出来")])
        view = self.pilot.state_view()
        self.assertTrue(view["enabled"])
        self.assertFalse(view["stale"])
        self.assertTrue(view["engine"]["alive"])
        self.assertEqual(view["engine"]["heartbeat_age_s"], 0)
        self.assertEqual((view["engine"]["model"], view["engine"]["migrated"]), ("claude-fable-5-2", True))
        row = view["projects"][0]
        self.assertEqual((row["key"], row["mode"], row["signed"], row["state"], row["waiting_on"]), ("alpha", "auto", True, "scheduled", "等 gpu1 空出来"))
        self.assertEqual(row["asks"], [ask])
        self.assertEqual(row["next_wake"], {"at": "2026-11-04T11:00:00", "reason": "等实验跑完"})
        self.assertEqual(view["asks_open"], 1)
        self.assertEqual(view["pause"], {"all": False, "keys": []})

    def test_heartbeat_older_than_90s_is_not_alive(self):
        self.data.board([project_row("alpha")], now=NOW - datetime.timedelta(seconds=89))
        self.assertTrue(self.pilot.state_view()["engine"]["alive"])
        self.data.board([project_row("alpha")], now=NOW - datetime.timedelta(seconds=91))
        view = self.pilot.state_view()
        self.assertFalse(view["engine"]["alive"])
        self.assertEqual(view["engine"]["heartbeat_age_s"], 91)
        self.assertFalse(self.pilot.drive()["alive"])
        self.data.board([project_row("alpha")], heartbeat_at="不是时间")
        self.assertFalse(self.pilot.state_view()["engine"]["alive"])
        self.data.board([project_row("alpha")], now=NOW + datetime.timedelta(hours=3))  # 钟不对的看板不算活着
        self.assertFalse(self.pilot.state_view()["engine"]["alive"])

    def test_broken_board_keeps_the_last_good_one_and_says_stale(self):
        self.data.board([project_row("alpha", headline="上一份")])
        self.assertEqual(self.pilot.state_view()["projects"][0]["headline"], "上一份")
        path = self.root / "autopilot/state/board.json"
        for broken in ('{"version": 2, "projects": [', "[1, 2]", ""):
            path.write_text(broken, encoding="utf-8")
            view = self.pilot.state_view()
            self.assertTrue(view["enabled"], broken)
            self.assertTrue(view["stale"], broken)
            self.assertEqual(view["projects"][0]["headline"], "上一份", broken)
        self.data.board([project_row("alpha", headline="新的")])
        view = self.pilot.state_view()
        self.assertEqual((view["stale"], view["projects"][0]["headline"]), (False, "新的"))
        path.unlink()
        self.assertEqual(self.pilot.state_view(), {"enabled": False})

    def test_broken_from_the_start_is_stale_and_empty(self):
        fp.write(self.root / "autopilot/state/board.json", "{oops")
        view = self.pilot.state_view()
        self.assertEqual((view["enabled"], view["stale"], view["projects"], view["asks_open"]), (True, True, [], 0))
        self.assertFalse(view["engine"]["alive"])

    def test_text_is_scrubbed_before_it_reaches_the_page(self):
        home = str(Path.home())
        ask = {"id": 1, "red_line": "destructive", "question": "删 10.1.2.3 上 someone@example.org 的目录吗", "options": [f"删 {home}/projects/x", "不删"],
               "recommend": "不删", "why": "token=abcdef123456789 在里面", "blocking": True, "created_at": "2026-11-04T06:00:00"}
        self.data.board([project_row("alpha", headline="连 ssh me@gpu1 跑着", asks=[ask],
                                     decisions=[{"id": 8, "at": "x", "text": "把结果传到 https://hooks.slack.com/services/T0/B0/xyz", "why": "", "undo": "", "vetoed": False}])],
                        hold_reason="见 https://claude.ai/chat/abc")
        text = json.dumps(self.pilot.state_view(), ensure_ascii=False)
        for word in ("10.1.2.3", "someone@example.org", "me@gpu1", home, "abcdef123456789", "hooks.slack.com", "claude.ai"):
            self.assertNotIn(word, text, word)
        self.assertIn("~/projects/x", text)
        self.assertIn("不删", text)

    def test_pause_files_show_up_at_once(self):
        self.data.board([project_row("alpha")])
        fp.write(self.root / "autopilot/STOP", "")
        fp.write(self.root / "autopilot/state/pause/alpha", "")
        fp.write(self.root / "autopilot/state/pause/..weird", "")
        self.assertEqual(self.pilot.state_view()["pause"], {"all": True, "keys": ["alpha"]})

    def test_signed_records_in_any_wrapping(self):
        sha = "a" * 64
        row = {"key": "alpha", "sha256": sha, "signed_by": "me", "signed_at": "2026-11-10T09:00:00"}
        want = {"alpha": {"sha256": sha, "signed_by": "me", "signed_at": "2026-11-10T09:00:00"}}
        for doc in ({"about": "x", "charters": [row]}, [row], {"alpha": {k: v for k, v in row.items() if k != "key"}}, {"signed": {"alpha": row}}):
            self.assertEqual(autopilot.signed_records(doc), want, doc)
        for doc in (None, "x", {"charters": [{"key": "alpha", "sha256": "短"}]}, {"charters": [{"key": "../x", "sha256": sha}]},
                    {"charters": [{"key": "signed", "sha256": sha}]}):
            self.assertEqual(autopilot.signed_records(doc), {}, doc)
        # 记录里留的旧版本不算签过；同一个编号取最后一条
        nested = {"charters": [{**row, "history": [{"key": "old", "sha256": "b" * 64}]}, {**row, "sha256": "c" * 64}]}
        self.assertEqual(autopilot.signed_records(nested), {"alpha": {**want["alpha"], "sha256": "c" * 64}})

    def test_charter_states(self):
        self.data.charter("alpha")
        self.assertEqual(self.pilot.charter("alpha")["state"], "unsigned")
        self.data.sign("alpha")
        info = self.pilot.charter("alpha")
        self.assertEqual((info["state"], info["signed"], info["sha256"]), ("signed", True, self.data.sha("alpha")))
        self.data.charter("alpha", mode="semi")  # 签完再改
        info = self.pilot.charter("alpha")
        self.assertEqual((info["state"], info["signed"]), ("changed", False))
        self.assertIn("签字后被改过", info["problem"])
        fp.write(self.root / "autopilot/charters/bad.json", "{oops")
        self.assertEqual(self.pilot.charter("bad")["state"], "broken")
        fp.write(self.root / "autopilot/charters/other.json", json.dumps(charter_doc("alpha")))  # key 和文件名对不上
        self.assertEqual(self.pilot.charter("other")["state"], "broken")
        for key in ("nope", "signed", "example", "all", "../acl", "Acl", "a", None, 3):
            self.assertIsNone(self.pilot.charter(key), key)
        self.assertEqual(self.pilot.charter_keys(), ["alpha", "bad", "other"])  # 签字记录和模板不是授权书

    def test_drive_tells_signed_from_driven(self):
        """提示词放不放手看签字记录（文件）；文案说不说“引擎会接”还要看板上 signed 为真。"""
        self.data.charter("alpha")
        self.data.charter("demo", mode="semi")
        self.data.sign("alpha")
        drive = self.pilot.drive()
        self.assertEqual((drive["projects"]["alpha"]["signed"], drive["projects"]["alpha"]["driven"]), (True, False))  # 引擎还没看到
        self.data.board([project_row("alpha"), project_row("demo", mode="semi", signed=True)])
        drive = self.pilot.drive()
        self.assertEqual((drive["projects"]["alpha"]["signed"], drive["projects"]["alpha"]["driven"], drive["projects"]["alpha"]["mode"]), (True, True, "auto"))
        self.assertEqual((drive["projects"]["demo"]["signed"], drive["projects"]["demo"]["driven"]), (False, False))  # 看板说签了，文件没签：不算
        self.data.charter("alpha", mode="semi")  # 签后被改：引擎会停下它
        drive = self.pilot.drive()
        self.assertEqual((drive["projects"]["alpha"]["charter"], drive["projects"]["alpha"]["signed"], drive["projects"]["alpha"]["driven"]), ("changed", False, False))


# ---------- HTTP：读 ----------

class HttpBase(unittest.TestCase):
    full_mode = True

    def setUp(self):
        self.env = FullEnv(prefix="pilot", full_mode=self.full_mode)
        self.addCleanup(self.env.close)
        self.data = Pilot(self.env.root)
        self.pilot = self.env.server.town.autopilot
        self.data.charter("alpha", home=str(self.env.acl))
        self.data.charter("demo", mode="semi")

    def post(self, name, body, **kw):
        return self.env.json("POST", f"/api/autopilot/{name}", body, **kw)

    def signed_board(self, **over) -> None:
        self.data.sign("alpha")
        self.data.board([project_row("alpha", **over), project_row("demo", mode="semi", signed=False, state="unsigned", tone="idle", headline="授权书还没签字",
                                                                 next_wake=None, charter_problem="授权书还没签字")])


class ReadApiTests(HttpBase):
    def test_state_carries_the_board(self):
        self.assertEqual(self.env.json("GET", "/api/state", token=None)[1]["autopilot"], {"enabled": False})
        self.signed_board()
        status, state = self.env.json("GET", "/api/state", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(state["autopilot"]["enabled"])
        self.assertTrue(state["autopilot"]["engine"]["alive"])
        self.assertEqual([p["key"] for p in state["autopilot"]["projects"]], ["alpha", "demo"])
        self.assertTrue(self.env.json("GET", "/api/state?demo=1", token=None)[1]["autopilot"]["enabled"])  # 演示模式不造假的引擎数据

    def test_reads_pass_the_three_checks_only(self):
        self.signed_board()
        for path in ("/api/autopilot", "/api/autopilot/charter?key=alpha", "/api/autopilot/digest"):
            self.assertEqual(self.env.json("GET", path, token=None)[0], 403, path)
            self.assertEqual(self.env.json("GET", path, token="nope")[0], 403, path)
            self.assertEqual(self.env.json("GET", path, headers={"Origin": "http://evil.example"})[0], 403, path)
            self.assertEqual(self.env.json("GET", path)[0], 200, path)  # 不用配对
        self.assertEqual(self.env.json("GET", "/api/autopilot/nope")[0], 404)
        self.assertEqual(self.env.json("POST", "/api/autopilot", {})[0], 405)
        self.assertEqual(self.env.json("GET", "/api/autopilot/answer")[0], 405)
        self.assertEqual(self.env.json("DELETE", "/api/autopilot/answer")[0], 405)

    def test_overview_has_board_turns_digest_charters(self):
        self.signed_board()
        home = str(Path.home())
        for i in range(1, 36):
            self.data.execute("insert into turns (id, project, kind, reason, status, session_id, started_at, ended_at, cost_usd, summary, receipt, log) "
                              "values (?, 'acl', 'director', 'timer', 'done', ?, '2026-11-04T08:00:00', '2026-11-04T08:10:00', 1.5, ?, '{}', 'x.jsonl')",
                              i, f"session-{i:04d}-0000", f"第 {i} 轮：连 10.9.8.7，目录 {home}/projects/x")
        fp.write(self.env.root / f"autopilot/state/digest/{NOW.date().isoformat()}.md", "# 今天\n- 补跑了 3 个，见 someone@example.org\n")
        status, data = self.env.json("GET", "/api/autopilot")
        self.assertEqual(status, 200)
        self.assertEqual(set(data), {"board", "turns", "digest", "charters"})
        self.assertEqual([t["id"] for t in data["turns"]], list(range(35, 5, -1)))  # 最近 30 轮，新的在前
        self.assertEqual(set(data["turns"][0]), {"id", "project", "kind", "reason", "status", "started_at", "ended_at", "cost_usd", "summary"})  # 会话编号、日志路径不给页面
        text = json.dumps(data, ensure_ascii=False)
        for word in ("10.9.8.7", home, "someone@example.org", "session-0035"):
            self.assertNotIn(word, text, word)
        self.assertIn("补跑了 3 个", data["digest"]["text"])
        self.assertEqual((data["digest"]["date"], data["digest"]["exists"]), (NOW.date().isoformat(), True))
        self.assertEqual({c["key"]: c["state"] for c in data["charters"]}, {"alpha": "signed", "demo": "unsigned"})

    def test_digest_by_date(self):
        fp.write(self.env.root / "autopilot/state/digest/2026-11-01.md", "# 十一月一日\n")
        self.assertEqual(self.env.json("GET", "/api/autopilot/digest?date=2026-11-01")[1], {"date": "2026-11-01", "text": "# 十一月一日\n", "exists": True})
        self.assertEqual(self.env.json("GET", "/api/autopilot/digest?date=2026-10-01")[1], {"date": "2026-10-01", "text": "", "exists": False})
        for bad in ("../../hub/secrets.local", "2026-13-40", "20261101", "2026-11-01.md"):
            self.assertEqual(self.env.json("GET", f"/api/autopilot/digest?date={bad}")[0], 400, bad)

    def test_charter_view_is_what_you_sign(self):
        home = str(Path.home())
        self.data.charter("alpha", home=str(self.env.acl), notes=f"备份在 {home}/wy/backup，管理员 admin@example.org")
        status, view = self.env.json("GET", "/api/autopilot/charter?key=alpha")
        self.assertEqual(status, 200)
        self.assertEqual((view["key"], view["signed"], view["state"], view["mode"], view["sha256"]), ("alpha", False, "unsigned", "auto", self.data.sha("alpha")))
        self.assertEqual(view["charter"]["goal"]["main"], "把主实验做完")
        self.assertIsNone(view["signed_at"])
        text = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("admin@example.org", text)
        self.assertNotIn(f"{home}/wy/backup", text)
        self.assertTrue(view["redacted"])  # 藏掉过东西：照实说，签的是文件原文
        self.data.sign("alpha")
        view = self.env.json("GET", "/api/autopilot/charter?key=alpha")[1]
        self.assertEqual((view["signed"], view["state"], view["signed_at"], view["can_sign"]), (True, "signed", stamp(NOW), False))
        for key in ("nope", "signed", "example", "../acl", ""):
            self.assertEqual(self.env.json("GET", f"/api/autopilot/charter?key={key}")[0], 404, key)
        self.assertEqual(self.env.json("GET", "/api/autopilot/charter")[0], 404)

    @unittest.skipUnless(REAL_CHARTER.is_file(), "仓库里还没有 autopilot/charter.py")
    def test_summary_is_the_one_the_script_prints(self):
        """给人看的摘要借 charter.py 的 summary：小镇里看到的和终端里签字前看到的是同一份。"""
        self.data.real_script()
        view = self.env.json("GET", "/api/autopilot/charter?key=alpha")[1]
        for word in ("# 授权书：项目 alpha（alpha）", "全自动", "把主实验做完", "gpu1", "每天最多叫醒 12 轮", "60 美元", "主实验比基线差", "对外提交", "A13",
                     "签这份授权书时一并确认", "独立审查 Agent 代批"):
            self.assertIn(word, view["text"], word)
        self.assertTrue(view["can_sign"])
        self.assertTrue(view["migrated"])
        semi = self.env.json("GET", "/api/autopilot/charter?key=demo")[1]
        self.assertIn("半自动", semi["text"])
        self.assertIn("你来定", semi["text"])
        # 脚本的校验也借来：全自动没写止损条件，签不了
        self.data.charter("alpha", home=str(self.env.acl), stop_loss=[])
        view = self.env.json("GET", "/api/autopilot/charter?key=alpha")[1]
        self.assertEqual((view["state"], view["can_sign"]), ("broken", False))
        self.assertIn("stop_loss", view["problem"])

    def test_summary_falls_back_to_the_raw_file_without_the_script(self):
        view = self.env.json("GET", "/api/autopilot/charter?key=alpha")[1]
        self.assertIn("排不出摘要", view["text"])
        self.assertIn("把主实验做完", view["text"])
        self.assertFalse(view["can_sign"])  # 没有签字脚本
        self.assertIsNone(view["migrated"])


# ---------- HTTP：写 ----------

class WriteApiTests(HttpBase):
    def setUp(self):
        super().setUp()
        self.ask = self.data.ask(12)
        self.decision = self.data.decision(88)
        self.signed_board(asks=[self.ask], decisions=[self.decision])
        self.bodies = {"answer": {"ask": 12, "option": "主会"}, "veto": {"decision": 88, "note": "别补跑"}, "say": {"key": "alpha", "text": "先做消融"},
                       "wake": {"key": "alpha"}, "pause": {"key": "alpha", "on": True}, "sign": {"key": "demo", "confirm": "demo", "sha256": self.data.sha("demo")}}

    def test_token_alone_cannot_speak_for_you(self):
        """页面令牌本机任何程序都读得到（房间里的 Claude 也读得到）：没有配对 cookie，一个字都写不进去。"""
        for name, body in self.bodies.items():
            status, reply = self.post(name, body)
            self.assertEqual((status, reply.get("code")), (403, "need_pairing"), name)
            self.assertEqual(self.post(name, body, token=None)[0], 403, name)
        self.env.pair()
        for name, body in self.bodies.items():
            self.assertEqual(self.post(name, body, browser=False)[0], 403, name)  # 有 cookie 但不是浏览器里的页面发的
            status, reply = self.post(name, body, content_type="text/plain")
            self.assertEqual((status, reply.get("code")), (415, "json_only"), name)
            self.assertEqual(self.post(name, body, token="nope")[0], 403, name)
        self.assertEqual(self.data.inbox(), [])
        self.assertFalse((self.env.root / "autopilot/state/pause/alpha").exists())
        self.assertEqual(set(self.data.records()), {"alpha"})

    def test_kill_switch_closes_the_writes(self):
        self.env.pair()
        (self.env.manager.state_root / fullmode.OFF_FILE).write_text("")
        for name, body in self.bodies.items():
            status, reply = self.post(name, body)
            self.assertEqual((status, reply.get("code")), (403, "autopilot_off"), name)
        self.assertEqual(self.data.inbox(), [])

    def test_answer_drops_one_whole_file(self):
        self.env.pair()
        status, reply = self.post("answer", {"ask": 12, "option": "主会", "note": " 先投主会 "})
        self.assertEqual((status, reply["ok"], reply["project"], reply["listed"]), (200, True, "alpha", True))
        folder = self.env.root / "autopilot/state/inbox"
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual(len(names), 1)  # 没有留下临时文件
        self.assertRegex(names[0], r"^\d{8}-\d{6}-\d{6}-[0-9a-f]{8}\.json$")
        self.assertEqual(os.stat(folder / names[0]).st_mode & 0o777, 0o600)
        self.assertEqual(self.data.inbox(), [{"kind": "answer", "project": "alpha", "ask": 12, "option": "主会", "note": "先投主会", "via": "town", "at": stamp(NOW)}])
        # 同一个问题不收第二遍（引擎还没读走）
        status, reply = self.post("answer", {"ask": 12, "option": "Findings"})
        self.assertEqual((status, reply["code"]), (409, "already_answered"))
        self.assertEqual(len(self.data.inbox()), 1)
        log = [json.loads(line) for line in (self.env.manager.state_root / "autopilot/log.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual((log[0]["action"], log[0]["ask"], log[0]["option"]), ("answer", 12, "主会"))

    def test_a_failed_write_leaves_nothing_behind(self):
        self.env.pair()
        with mock.patch.object(autopilot.os, "replace", side_effect=OSError(28, "No space left on device")):
            status, reply = self.post("answer", {"ask": 12, "option": "主会"})
        self.assertEqual((status, reply["code"]), (500, "inbox_failed"))
        self.assertEqual(list((self.env.root / "autopilot/state/inbox").iterdir()), [])

    def test_answer_checks_the_ask_and_the_words(self):
        self.env.pair()
        self.data.ask(13, status="answered")
        self.data.ask(14, status="withdrawn")
        for body, want in (({"ask": 999, "option": "主会"}, (409, "gone")), ({"ask": 13, "option": "主会"}, (409, "gone")), ({"ask": 14, "option": "主会"}, (409, "gone")),
                           ({"ask": "x", "option": "主会"}, (400, "bad_request")), ({"ask": True, "option": "主会"}, (400, "bad_request")), ({"option": "主会"}, (400, "bad_request")),
                           ({"ask": 12}, (400, "need_answer")), ({"ask": 12, "option": "  "}, (400, "need_answer")), ({"ask": 12, "option": 3}, (400, "bad_request")),
                           ({"ask": 12, "option": "长" * 501}, (400, "too_large")), ({"ask": 12, "option": "主会", "note": "长" * 2001}, (400, "too_large")),
                           ({"ask": 12, "option": "a\x00b"}, (400, "bad_request")), ({"ask": 12, "option": "主会", "note": ["x"]}, (400, "bad_request")),
                           ([12, "主会"], (400, "bad_request"))):
            status, reply = self.post("answer", body)
            self.assertEqual((status, reply.get("code")), want, body)
        self.assertEqual(self.data.inbox(), [])

    def test_free_text_and_board_only_asks(self):
        """选项表之外的回答按你自己写的字收（有长度上限）；库里还没有、只在看板上的问题也认。"""
        self.env.pair()
        status, reply = self.post("answer", {"ask": 12, "option": "两个都不投，等下一届"})
        self.assertEqual((status, reply["listed"]), (200, False))
        self.assertEqual(self.data.inbox()[0]["option"], "两个都不投，等下一届")
        board_only = {"id": 40, "red_line": "pivot", "question": "换方向吗", "options": [], "recommend": None, "why": "", "blocking": True, "created_at": "x"}
        self.signed_board(asks=[self.ask, board_only])
        status, reply = self.post("answer", {"ask": 40, "option": None, "note": "不换"})  # 没点选项、只写了字：写的字就是回答
        self.assertEqual(status, 200, reply)
        self.assertEqual({(r["ask"], r["option"], r["note"]) for r in self.data.inbox()}, {(12, "两个都不投，等下一届", ""), (40, "不换", "")})

    def test_clicked_option_maps_back_to_the_raw_one(self):
        """页面上的选项是清洗过的字：点回来要对回引擎写的原文，引擎才认得。"""
        self.env.pair()
        home = str(Path.home())
        raw = [f"删 {home}/projects/old", "留在 10.1.2.3 上"]
        self.data.ask(20, options=raw)
        self.data.ask(21, options=["发给 a@example.org", "发给 b@example.org"])
        shown = [self.pilot._t(o, autopilot.OPTION_SHOW_CHARS) for o in raw]
        self.assertEqual(shown[0], "删 ~/projects/old")
        self.assertEqual(self.post("answer", {"ask": 20, "option": shown[1]})[0], 200)
        self.assertEqual(self.data.inbox()[0]["option"], raw[1])
        status, reply = self.post("answer", {"ask": 21, "option": "发给 （已隐藏）"})  # 藏掉以后两个选项一样了：不猜
        self.assertEqual((status, reply["code"]), (409, "ambiguous"))

    def test_veto(self):
        self.env.pair()
        self.data.decision(89, vetoed=True)
        status, reply = self.post("veto", {"decision": 88, "note": "别补跑"})
        self.assertEqual((status, reply["ok"]), (200, True))
        self.assertIn("补跑 3 个", reply["message"])
        self.assertEqual(self.data.inbox(), [{"kind": "veto", "project": "alpha", "decision": 88, "note": "别补跑", "via": "town", "at": stamp(NOW)}])
        for body, want in (({"decision": 88}, (409, "already_answered")), ({"decision": 89}, (409, "gone")), ({"decision": 5}, (409, "gone")),
                           ({"decision": None}, (400, "bad_request")), ({"decision": 88, "note": 3}, (400, "bad_request"))):
            status, reply = self.post("veto", body)
            self.assertEqual((status, reply.get("code")), want, body)
        self.assertEqual(len(self.data.inbox()), 1)

    def test_say_and_wake(self):
        self.env.pair()
        status, reply = self.post("say", {"key": "alpha", "text": "先做消融"})
        self.assertEqual((status, reply["driven"]), (200, True))
        status, reply = self.post("say", {"key": "demo", "text": "签了再说"})
        self.assertEqual((status, reply["driven"]), (200, False))
        self.assertIn("签了之后主管才会看到", reply["message"])
        self.assertEqual(self.post("wake", {"key": "alpha", "reason": "看一眼实验"})[0], 200)
        self.assertEqual(self.post("wake", {"key": "alpha"})[0], 200)
        status, reply = self.post("wake", {"key": "demo"})  # 没签：引擎不会起这一轮，照实拒绝
        self.assertEqual((status, reply["code"]), (409, "unsigned"))
        self.assertEqual([(r["kind"], r["project"], r.get("text") or r.get("reason"), r["via"]) for r in self.data.inbox()],
                         [("say", "alpha", "先做消融", "town"), ("say", "demo", "签了再说", "town"), ("wake", "alpha", "看一眼实验", "town"), ("wake", "alpha", "手动叫醒", "town")])
        for name, body, want in (("say", {"key": "nope", "text": "x"}, (404, "no_project")), ("say", {"key": "../acl", "text": "x"}, (404, "no_project")),
                                 ("say", {"key": "alpha", "text": " "}, (400, "need_answer")), ("say", {"key": "alpha", "text": "长" * 4001}, (400, "too_large")),
                                 ("say", {"key": "alpha"}, (400, "need_answer")), ("wake", {"key": "all"}, (404, "no_project")),
                                 ("wake", {"key": "alpha", "reason": "长" * 201}, (400, "too_large"))):
            status, reply = self.post(name, body)
            self.assertEqual((status, reply.get("code")), want, (name, body))
        self.assertEqual(len(self.data.inbox()), 4)

    def test_pause_makes_and_removes_the_files(self):
        self.env.pair()
        stop, one = self.env.root / "autopilot/STOP", self.env.root / "autopilot/state/pause/alpha"
        status, reply = self.post("pause", {"key": "all", "on": True})
        self.assertEqual((status, reply["paused"], reply["pause"]), (200, True, {"all": True, "keys": []}))
        self.assertTrue(stop.is_file())
        self.assertEqual(self.post("pause", {"key": "all", "on": True})[0], 200)  # 再点一次不出错
        self.assertTrue(self.env.json("GET", "/api/state", token=None)[1]["autopilot"]["pause"]["all"])
        status, reply = self.post("pause", {"key": "alpha", "on": True})
        self.assertEqual((status, reply["pause"]), (200, {"all": True, "keys": ["alpha"]}))
        self.assertTrue(one.is_file())
        status, reply = self.post("pause", {"key": "all", "on": False})
        self.assertEqual((status, reply["paused"], reply["pause"]), (200, False, {"all": False, "keys": ["alpha"]}))
        self.assertFalse(stop.exists())
        self.assertEqual(self.post("pause", {"key": "alpha", "on": False})[1]["pause"], {"all": False, "keys": []})
        self.assertEqual(self.post("pause", {"key": "alpha", "on": False})[0], 200)  # 本来就没有
        for body, want in (({"key": "nope", "on": True}, (404, "no_project")), ({"key": "../../hub/x", "on": True}, (404, "no_project")),
                           ({"key": "alpha", "on": "yes"}, (400, "bad_request")), ({"key": "alpha"}, (400, "bad_request")), ({"on": True}, (404, "no_project"))):
            status, reply = self.post("pause", body)
            self.assertEqual((status, reply.get("code")), want, body)
        self.assertEqual(sorted(p.name for p in (self.env.root / "autopilot/state/pause").iterdir()), [])


class SignTests(HttpBase):
    def setUp(self):
        super().setUp()
        self.env.pair()

    def sign(self, key="alpha", confirm=None, sha=None):
        return self.post("sign", {"key": key, "confirm": key if confirm is None else confirm, "sha256": sha or self.data.sha(key)})

    @unittest.skipUnless(REAL_CHARTER.is_file(), "仓库里还没有 autopilot/charter.py")
    def test_sign_runs_the_real_script_in_a_terminal(self):
        self.data.real_script()
        status, reply = self.sign()
        self.assertEqual(status, 200, reply)
        self.assertIn("签好了", reply["message"])
        self.assertIn("已签字", reply["output"])  # 脚本自己的话
        record = self.data.records()["alpha"]
        self.assertEqual((record["sha256"], record["mode"]), (self.data.sha("alpha"), "auto"))  # 记录是脚本写的，哈希就是页面上那一版
        view = self.env.json("GET", "/api/autopilot/charter?key=alpha")[1]
        self.assertEqual((view["signed"], view["state"]), (True, "signed"))
        status, reply = self.sign()
        self.assertEqual((status, reply["code"]), (409, "already_signed"))
        # 签完再改：签字失效，要重新签
        self.data.charter("alpha", home=str(self.env.acl), priority=2)
        view = self.env.json("GET", "/api/autopilot/charter?key=alpha")[1]
        self.assertEqual((view["signed"], view["state"], view["can_sign"]), (False, "changed", True))
        self.assertEqual(self.sign()[0], 200)
        self.assertEqual(self.data.records()["alpha"]["sha256"], self.data.sha("alpha"))
        log = [json.loads(line) for line in (self.env.manager.state_root / "autopilot/log.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["action"], r["key"], r["code"]) for r in log], [("sign", "alpha", 0), ("sign", "alpha", 0)])

    @unittest.skipUnless(REAL_CHARTER.is_file(), "仓库里还没有 autopilot/charter.py")
    def test_sign_refuses_before_the_migration(self):
        self.data.real_script(migrated=False)
        view = self.env.json("GET", "/api/autopilot/charter?key=alpha")[1]
        self.assertEqual((view["state"], view["can_sign"], view["migrated"]), ("unsigned", False, False))
        self.assertIn("迁移还没做", view["problem"])
        status, reply = self.sign()
        self.assertEqual((status, reply["code"]), (409, "not_migrated"))
        self.assertEqual(self.data.records(), {})

    def test_sign_checks_before_it_runs_anything(self):
        self.data.script(FAKE_WRONG_HASH)  # 要是真跑了，签字记录会被写上
        for body, want in (({"key": "alpha", "confirm": "Alpha", "sha256": self.data.sha("alpha")}, (400, "bad_confirm")),
                           ({"key": "alpha", "confirm": "", "sha256": self.data.sha("alpha")}, (400, "bad_confirm")),
                           ({"key": "alpha", "sha256": self.data.sha("alpha")}, (400, "bad_confirm")),
                           ({"key": "alpha", "confirm": "alpha", "sha256": "f" * 64}, (409, "stale_view")),
                           ({"key": "alpha", "confirm": "alpha"}, (400, "bad_request")), ({"key": "alpha", "confirm": "alpha", "sha256": "xyz"}, (400, "bad_request")),
                           ({"key": "nope", "confirm": "nope", "sha256": "f" * 64}, (404, "no_charter")),
                           ({"key": "../acl", "confirm": "../acl", "sha256": "f" * 64}, (400, "bad_request")),
                           ({"key": "signed", "confirm": "signed", "sha256": "f" * 64}, (400, "bad_request")), ("alpha", (400, "bad_request"))):
            status, reply = self.post("sign", body)
            self.assertEqual((status, reply.get("code")), want, body)
        fp.write(self.env.root / "autopilot/charters/bad.json", "{oops")
        status, reply = self.sign("bad")
        self.assertEqual((status, reply["code"]), (409, "bad_charter"))
        self.assertEqual(self.data.records(), {})
        stale = self.env.json("POST", "/api/autopilot/sign", {"key": "alpha", "confirm": "alpha", "sha256": "f" * 64})[1]
        self.assertIn("授权书刚变了", stale["error"])

    def test_script_refusal_is_shown_not_hidden(self):
        """脚本没签成（退出码不是 0）：把它的话给你看，不说签好了。你打的字原样进了它的提示。"""
        self.data.script(FAKE_REFUSE)
        status, reply = self.sign()
        self.assertEqual((status, reply["code"]), (400, "script_refused"))
        self.assertIn("TYPED[alpha] 已取消", reply["output"])
        self.assertEqual(self.data.records(), {})

    def test_record_with_another_hash_is_an_error(self):
        self.data.script(FAKE_WRONG_HASH)
        status, reply = self.sign()
        self.assertEqual((status, reply["code"]), (500, "hash_mismatch"))
        self.assertIn("对不上", reply["error"])

    def test_no_script_means_no_signing(self):
        status, reply = self.sign()
        self.assertEqual((status, reply["code"]), (503, "no_script"))


class OffSwitchTests(HttpBase):
    full_mode = False

    def test_without_pairing_there_is_no_writing_at_all(self):
        """完整模式的开关关着（连配对都没有）：写的接口整个不开，绝不退回只看令牌。读照常。"""
        self.data.board([project_row("alpha")])
        status, reply = self.post("say", {"key": "alpha", "text": "x"})
        self.assertEqual((status, reply["code"]), (403, "autopilot_off"))
        self.assertEqual(self.env.json("GET", "/api/autopilot")[0], 200)
        self.assertEqual(self.data.inbox(), [])


# ---------- 和真引擎对一遍合同（引擎的沙盒：假 claude，不调模型、不连网） ----------

SANDBOX = PROJECT / "autopilot" / "tests" / "sandbox.py"


@unittest.skipUnless(SANDBOX.is_file() and REAL_ENGINE.is_file() and REAL_CHARTER.is_file(), "仓库里还没有引擎和它的沙盒")
class RealEngineTests(unittest.TestCase):
    """小镇照合同读、写，引擎照合同写、读：两边各自的测试都过，不等于对得上。这里让真的 engine.py once 写看板、读 inbox。"""

    def setUp(self):
        sys.path.insert(0, str(SANDBOX.parent))
        try:
            import sandbox  # noqa: E402  引擎测试的沙盒
        finally:
            sys.path.remove(str(SANDBOX.parent))  # 别让引擎的测试目录留在小镇测试的导入路径里
        self.box = sandbox.Sandbox()
        self.addCleanup(self.box.close)
        self.pilot = autopilot.Autopilot(self.box.root, clean=lambda text, limit: town.clean_text(text, limit, strict=True))

    def test_board_asks_answers_vetoes_and_pause_round_trip(self):
        self.box.plan(director=[{"receipt": {"status": "waiting", "station": "paper", "summary": "等你定投哪",
                                             "decisions": [{"text": "换了指标", "why": "更稳", "undo": "换回去"}],
                                             "ask_user": [{"red_line": "submit", "question": "投哪？", "options": ["主会", "Findings"], "recommend": "主会", "blocking": True}]}}])
        self.box.once()
        view = self.pilot.state_view()
        self.assertTrue(view["enabled"])
        self.assertTrue(view["engine"]["alive"])  # 刚走完一拍：心跳在 90 秒内
        row = view["projects"][0]
        self.assertEqual((row["key"], row["mode"], row["signed"], row["state"]), ("demo", "auto", True, "waiting_user"))
        drive = self.pilot.drive()["projects"]["demo"]
        self.assertEqual((drive["charter"], drive["signed"], drive["driven"]), ("signed", True, True))  # 真脚本的校验和迁移检查都过
        self.assertEqual(self.pilot.charter_view("demo")["signed"], True)
        items = self.pilot.todo_items()
        self.assertEqual([(x["kind"], x["question"], x["options"], x["blocking"], x["counted"]) for x in items], [("autopilot_ask", "投哪？", ["主会", "Findings"], True, True)])
        self.assertIn("对外提交", items[0]["red_line_label"])
        turns = self.pilot.turns()
        self.assertEqual((turns[0]["project"], turns[0]["kind"], turns[0]["status"]), ("demo", "director", "done"))
        ask, decision = row["asks"][0]["id"], row["decisions"][0]["id"]
        self.assertTrue(self.pilot.answer({"ask": ask, "option": "主会", "note": "冲一下"})["ok"])
        self.assertTrue(self.pilot.veto({"decision": decision, "note": "不许换指标"})["ok"])
        self.assertTrue(self.pilot.say({"key": "demo", "text": "先做消融"})["ok"])
        self.box.once()
        self.assertEqual(list((self.box.root / "autopilot/state/inbox").glob("*.json")), [])  # 引擎都读走了
        self.assertEqual(list((self.box.root / "autopilot/state/inbox/bad").glob("*.json")), [])  # 没有一条它认不得
        got = self.box.rows("select status, answer, note from asks where id = ?", ask)[0]
        self.assertEqual((got["status"], got["answer"], got["note"]), ("answered", "主会", "冲一下"))
        self.assertTrue(self.box.rows("select vetoed_at from decisions where id = ?", decision)[0]["vetoed_at"])
        self.assertEqual(self.pilot.todo_items(), [])
        with self.assertRaises(chat.ChatError) as caught:  # 答过的不收第二遍
            self.pilot.answer({"ask": ask, "option": "Findings"})
        self.assertEqual(caught.exception.code, "gone")
        self.assertEqual(self.pilot.pause({"key": "demo", "on": True})["paused"], True)
        self.box.once()
        self.assertEqual(self.pilot.state_view()["projects"][0]["state"], "paused")
        self.pilot.pause({"key": "demo", "on": False})
        self.assertTrue(self.pilot.wake({"key": "demo", "reason": "看一眼"})["ok"])
        self.box.once()
        self.assertEqual(list((self.box.root / "autopilot/state/inbox/bad").glob("*.json")), [])
        self.assertNotEqual(self.pilot.state_view()["projects"][0]["state"], "paused")


# ---------- 待办：两个新来源，和归引擎驾驶的项目的旧卡片 ----------

class TodoTests(HttpBase):
    def todo(self):
        status, data = self.env.json("GET", "/api/todo")
        self.assertEqual(status, 200, data)
        return data

    def test_open_asks_and_unsigned_charters_are_listed_and_counted(self):
        before = self.todo()
        self.assertEqual([x["key"] for x in before["items"] if x["kind"].startswith("autopilot_")], ["ap:charter:alpha", "ap:charter:demo"])  # 没有看板也列没签的授权书
        home = str(Path.home())
        blocking = self.data.ask(13, blocking=1, question=f"删 {home}/projects/old 吗", options=("删", "不删"))
        self.signed_board(asks=[self.data.ask(12), blocking])
        data = self.todo()
        pilot = [x for x in data["items"] if x["kind"].startswith("autopilot_")]
        self.assertEqual([x["key"] for x in pilot], ["ap:ask:13", "ap:ask:12", "ap:charter:demo"])  # 挡路的排前面
        ask = pilot[0]
        self.assertEqual((ask["kind"], ask["ask"], ask["project"], ask["room"], ask["mode"], ask["blocking"], ask["counted"]),
                         ("autopilot_ask", 13, "alpha", "alpha", "auto", True, True))
        self.assertEqual((ask["question"], ask["options"], ask["recommend"], ask["red_line"]), ("删 ~/projects/old 吗", ["删", "不删"], "删", "submit"))
        self.assertIn("对外提交", ask["red_line_label"])
        self.assertIn("红线", ask["why_you"])
        self.assertIn("停在这件事上", ask["impact"])
        self.assertEqual(ask["wait_days"], 2)
        self.assertIsNone(ask["sent"])
        charter = pilot[-1]
        self.assertEqual((charter["kind"], charter["charter"], charter["mode"], charter["state"], charter["sha256"], charter["confirm"], charter["counted"]),
                         ("autopilot_charter", "demo", "semi", "unsigned", self.data.sha("demo"), "demo", True))
        self.assertIn("半自动", charter["title"])
        self.assertEqual((data["counts"]["autopilot_ask"], data["counts"]["autopilot_charter"]), (2, 1))
        self.assertEqual(data["counts"]["badge"], before["counts"]["badge"] + 1)  # 少一份没签的，多两个问题
        self.assertEqual(data["items"].index(pilot[0]), 0)

    def test_answered_ask_stops_counting_until_the_engine_takes_it(self):
        self.signed_board(asks=[self.data.ask(12)])
        self.env.pair()
        badge = self.todo()["counts"]["badge"]
        self.assertEqual(self.post("answer", {"ask": 12, "option": "Findings"})[0], 200)
        data = self.todo()
        item = next(x for x in data["items"] if x["key"] == "ap:ask:12")
        self.assertEqual((item["counted"], item["sent"]), (False, {"option": "Findings", "at": stamp(NOW)}))
        self.assertEqual(data["counts"]["badge"], badge - 1)

    def test_changed_charter_asks_for_a_new_signature(self):
        self.data.sign("alpha")
        self.data.charter("alpha", home=str(self.env.acl), priority=3)
        item = next(x for x in self.todo()["items"] if x["key"] == "ap:charter:alpha")
        self.assertEqual(item["state"], "changed")
        self.assertIn("签后被改过", item["title"])
        self.assertIn("停下", item["impact"])

    def test_reply_and_terminal_do_not_take_engine_items(self):
        self.signed_board(asks=[self.data.ask(12)])
        self.env.pair()
        status, reply = self.env.json("POST", "/api/todo/reply", {"key": "ap:ask:12", "choice": "主会", "text": ""})
        self.assertEqual(status, 400)
        self.assertIn("直接在这条待办上答", reply["error"])
        self.assertEqual(self.data.inbox(), [])

    def card(self, ident, task, subject) -> None:
        conn = sqlite3.connect(self.env.root / "hub/state/hub.db")
        conn.execute("insert into events (id, source, type, subject, status, rule, created_at) values (?, 'experiment', 'protocol.approved', ?, 'routed', '协议批准后跑实验', '2026-11-04T09:00:00')", (task, subject))
        conn.execute("insert into tasks (id, event_id, rule, status, created_at) values (?, ?, '协议批准后跑实验', 'pending_approval', '2026-11-04T09:00:00')", (task, task))
        conn.execute("insert into decisions (id, task_id, title, body, options, status, created_at) values (?, ?, ?, '正文', ?, 'open', '2026-11-04T09:00:00')",
                     (ident, task, f"要执行「协议批准后跑实验」吗？（{subject}）", '["同意", "拒绝"]'))
        conn.commit()
        conn.close()

    def test_start_cards_of_driven_projects_no_longer_wait_for_you(self):
        """归引擎驾驶的项目：中台按旧规则推的“要不要开跑”不算等你，也不给回卡片的命令（回了会和引擎撞车）。别的卡片照旧。"""
        fp.write_json(self.env.root / "experiments/acl-run/protocol.json", {"id": "acl-run", "title": "主实验", "brief": BRIEF})
        fp.write_json(self.env.root / "experiments/other-run/protocol.json", {"id": "other-run", "title": "别的", "brief": "research/briefs/2026-11-02-beta.md"})
        self.card(50, 500, "acl-run")
        self.card(51, 501, "other-run")
        cards = {x["key"]: x for x in self.todo()["items"] if x["key"] in ("hub:50", "hub:51", "hub:3")}
        self.assertTrue(all(x["counted"] and x["commands"] for x in cards.values()))  # 授权书没签：一切照旧
        badge = self.todo()["counts"]["badge"]
        self.signed_board()
        data = self.todo()
        cards = {x["key"]: x for x in data["items"] if x["key"] in ("hub:50", "hub:51", "hub:3")}
        self.assertEqual((cards["hub:50"]["counted"], cards["hub:50"]["commands"], cards["hub:50"]["engine"]), (False, [], "alpha"))
        self.assertIn("归引擎驾驶", cards["hub:50"]["note"])
        self.assertNotIn("hub.py decide", json.dumps(cards["hub:50"], ensure_ascii=False))
        for key in ("hub:51", "hub:3"):  # 别的项目的、和项目无关的：不动
            self.assertTrue(cards[key]["counted"], key)
            self.assertTrue(cards[key]["commands"], key)
            self.assertNotIn("engine", cards[key])
        # 少了三件：这张卡片、acl 那份没签的授权书，还有 acl-run 这份协议（全自动轨道里协议走代批，不用你批）
        self.assertEqual(data["counts"]["badge"], badge - 3)
        gates = {x["key"]: x for x in data["items"] if x["key"] in ("gate:protocol:acl-run", "gate:protocol:other-run")}
        self.assertEqual((gates["gate:protocol:acl-run"]["counted"], gates["gate:protocol:acl-run"]["commands"],
                          gates["gate:protocol:acl-run"]["engine"]), (False, [], "alpha"))
        self.assertIn("代批", gates["gate:protocol:acl-run"]["note"])
        self.assertTrue(gates["gate:protocol:other-run"]["counted"] and gates["gate:protocol:other-run"]["commands"])  # 没有授权书的项目照旧
        # 引擎看到授权书被改过（看板上不再是 signed）：卡片又算等你
        self.data.board([project_row("alpha", signed=False, state="unsigned")])
        self.assertTrue(next(x for x in self.todo()["items"] if x["key"] == "hub:50")["counted"])


# ---------- 指挥室：行上的轨道和引擎状态、引擎接手后的文案 ----------

class ControlTrackTests(tc.Base):
    def pilot_data(self, mode="auto", signed=True, board=True, now=None, key="alpha", **row) -> Pilot:
        data = Pilot(self.world.root, now=now or tc.NOW)
        data.charter(key, mode=mode, home=str(self.world.acl if key == "alpha" else self.world.other), briefs=[tc.BRIEF])
        if signed:
            data.sign(key)
        if board:
            wake = {"at": stamp(tc.NOW.replace(hour=23, minute=0)), "reason": "按计划继续"}
            data.board([project_row(key, mode=mode, signed=signed, next_wake=wake, **row)])
        return data

    def no_rules(self) -> None:
        fp.write(self.world.root / "hub/rules.json", json.dumps({"rules": [], "access": {}}))

    def test_rows_carry_mode_and_engine(self):
        ask = {"id": 12, "red_line": "submit", "question": "投哪？", "options": ["主会"], "recommend": "主会", "why": "", "blocking": False, "created_at": "x"}
        self.pilot_data(asks=[ask], waiting_on="等 ssh me@gpu1 空出来")
        self.start()
        rows = {p["key"]: p for p in self.room.overview()["projects"]}
        row = rows["alpha"]
        self.assertEqual(row["mode"], "auto")
        engine = row["engine"]
        self.assertEqual((engine["key"], engine["signed"], engine["driven"], engine["alive"], engine["charter"], engine["state"], engine["asks"], engine["blocking"]),
                         ("alpha", True, True, True, "signed", "scheduled", 1, 0))
        self.assertEqual(engine["next_wake"], {"at": "2026-11-06T23:00:00", "reason": "按计划继续"})
        self.assertIsNone(engine["turn"])
        self.assertIn("下一次叫醒 23:00", engine["now"])
        self.assertNotIn("me@gpu1", json.dumps(row, ensure_ascii=False))
        self.assertEqual((rows["beta"]["mode"], rows["beta"]["engine"]), (None, None))  # 没接引擎
        project = self.room.project("alpha")
        self.assertEqual((project["mode"], project["engine"]["driven"]), ("auto", True))
        self.room._summary = None
        summary = self.room.summary(self.srv.town.snapshot())["projects"]
        self.assertEqual((summary["alpha"]["mode"], summary["beta"]["mode"]), ("auto", None))

    def test_engine_takes_the_start_instead_of_a_rule_patch(self):
        """v2 里起作业的规则从中台拿掉了：原来写“没有规则接手……Claude 写规则补丁，你打”，现在照实说引擎会接、什么时候。"""
        self.no_rules()
        self.world.set_status(tc.status(0, []))
        self.pilot_data()
        self.start()
        run = self.stations()["run"]
        self.assertEqual((run["state"], run["who"], run["engine"]), ("queue", "引擎", True))
        for word in ("起作业归引擎", "引擎会接：下一次叫醒 23:00", "按计划继续"):
            self.assertIn(word, run["note"])
        for word in ("没有规则", "规则补丁"):
            self.assertNotIn(word, json.dumps(run, ensure_ascii=False))
        status = self.room.project("alpha")["status"]
        self.assertEqual((status["tone"], status["who"], status["station"]), ("queue", "引擎", "run"))
        self.assertTrue(status["headline"].startswith("排着：生产"))
        self.assertNotIn("relay", run)
        self.assertNotIn("fact", run)

    def test_dead_engine_is_not_promised(self):
        """授权书签了、引擎却没在跑：不能写“引擎会接”，照实写没人接，灯是红的。"""
        self.no_rules()
        self.world.set_status(tc.status(0, []))
        self.pilot_data(now=tc.NOW - datetime.timedelta(minutes=20))
        self.start()
        run = self.stations()["run"]
        self.assertEqual(run["state"], "blocked")
        self.assertIn("引擎没在跑", run["note"])
        self.assertIn("现在没人接", run["note"])
        self.assertNotIn("引擎会接", run["note"])
        project = self.room.project("alpha")
        self.assertEqual(project["status"]["tone"], "bad")
        self.assertFalse(project["engine"]["alive"])
        self.assertTrue(any(a.get("engine") and "驾驶引擎没在跑" in a["text"] for a in self.room.overview()["attention"]))

    def test_running_turn_owns_the_broken_run(self):
        self.world.set_status(tc.STALLED)
        self.pilot_data(state="running", tone="live", turn={"id": 31, "kind": "director", "reason": f"runs.trouble:{tc.PID}", "started_at": "2026-11-06T20:53:00",
                                                             "elapsed_s": 420, "timeout_min": 120})
        self.start()
        run = self.stations()["run"]
        self.assertEqual((run["state"], run["who"]), ("active", "引擎（主管）"))
        for word in ("断了：3/6", "引擎会叫醒主管诊断", "引擎这一轮在做", "已 7 分钟"):
            self.assertIn(word, run["note"])
        self.assertEqual(self.room.project("alpha")["engine"]["turn"]["id"], 31)

    def test_old_start_card_is_not_waiting_for_you(self):
        self.world.add_task(status_name="pending_approval", session=None, log=False, cost=None, summary=None)
        conn = sqlite3.connect(self.world.root / "hub/state/hub.db")
        conn.execute("insert into decisions (id, task_id, title, status, created_at) values (1, 17, '要执行吗', 'open', '2026-11-06T08:33:30')")
        conn.commit()
        conn.close()
        self.world.set_status(tc.status(0, []))
        self.pilot_data()
        self.start()
        run = self.stations()["run"]
        self.assertEqual(run["state"], "queue")
        self.assertIn("不用回", run["note"])
        self.assertNotIn("等你回中台卡片", run["note"])
        self.assertNotEqual(self.room.project("alpha")["status"]["who"], "你")

    def test_paused_and_asks_wait_for_you(self):
        self.no_rules()
        self.world.set_status(tc.status(0, []))
        data = self.pilot_data()
        fp.write(self.world.root / "autopilot/state/pause/alpha", "")
        self.start()
        run = self.stations()["run"]
        self.assertEqual((run["state"], run["who"], run["next"]), ("wait", "你", "在悬浮岛点恢复"))
        self.assertIn("引擎暂停着", run["note"])
        (self.world.root / "autopilot/state/pause/alpha").unlink()
        ask = {"id": 12, "red_line": "submit", "question": "投哪？", "options": ["主会"], "recommend": "主会", "why": "", "blocking": True, "created_at": "x"}
        data.board([project_row("alpha", state="waiting_user", tone="wait", asks=[ask])])
        run = self.stations()["run"]
        self.assertEqual((run["state"], run["next"]), ("wait", "去待办里答"))
        self.assertIn("引擎在等你定 1 件事", run["note"])

    def test_audit_and_figures_go_to_the_engine(self):
        self.no_rules()
        self.world.set_status(tc.FINISHED)
        self.pilot_data()
        self.start()
        self.repoll()
        st = self.stations()
        self.assertEqual((st["audit"]["state"], st["audit"]["who"]), ("queue", "引擎"))
        self.assertIn("引擎自己拉账本、跑审计", st["audit"]["note"])
        self.assertNotIn("规则补丁", json.dumps(st["audit"], ensure_ascii=False))
        fp.write(self.world.root / f"experiments/{tc.PID}/audit.md", tc.AUDIT.format(conclusion="通过", mark="通过"))
        figure = self.stations()["figure"]
        self.assertEqual(figure["state"], "queue")
        self.assertIn("画图、核对、写论文归引擎的主管", figure["note"])
        self.assertNotIn("没人接", json.dumps(figure, ensure_ascii=False))

    def test_unapproved_protocol_goes_to_the_delegate_not_to_you(self):
        fp.write(self.world.root / "experiments/approved_protocols.json", json.dumps({"protocols": []}))
        data = self.pilot_data()
        self.start(wait_live=False)
        protocol = self.stations()["protocol"]
        self.assertEqual((protocol["state"], protocol["who"]), ("queue", "引擎"))
        self.assertIn("走引擎的代批", protocol["note"])
        self.assertIn("不用你批", protocol["note"])
        self.assertFalse(protocol["gate"]["passed"])  # 还没过关卡
        data.board([project_row("alpha", state="waiting_gate", tone="queue", gates=[{"id": 5, "kind": "protocol", "subject": tc.PID, "policy": "delegate", "status": "reviewing", "round": 2}])])
        protocol = self.stations()["protocol"]
        self.assertEqual((protocol["state"], protocol["who"]), ("active", "引擎（代批审查）"))
        self.assertIn("第 2 轮", protocol["note"])
        data.board([project_row("alpha", state="waiting_user", tone="wait", gates=[{"id": 5, "kind": "protocol", "subject": tc.PID, "policy": "human", "status": "waiting_user", "round": 1}])])
        protocol = self.stations()["protocol"]
        self.assertEqual((protocol["state"], protocol["who"]), ("wait", "你"))  # 引擎交回给你的：照旧等你
        self.assertIn("等你批准", protocol["note"])

    def test_the_protocol_that_is_running_speaks_first(self):
        """防：11-11 ACL 两份协议，训练那份 6 个在跑，评测那份代批没过、主管这一轮在改。两条线一样急，指挥室取了名字排在前面的评测那份，
        生产写着"0/69 批准之后才起"，用户以为实验没在跑。一样急时先给生产在跑的那条；没开跑的那条，生产写一句同项目谁在跑。"""
        other = "acl-aaa-gates"  # 名字排在 tc.PID 前面
        spec = {"id": other, "title": "评测", "brief": tc.BRIEF, "host": {"alias": "target", "gpus": [0]}, "experiments": [{"id": "e", "arms": [{"name": "a"}], "seeds": [1, 2, 3]}]}
        fp.write(self.world.root / f"experiments/{other}/protocol.json", json.dumps(spec, ensure_ascii=False))
        self.pilot_data(state="running", tone="live", turn={"id": 12, "kind": "director", "reason": "gate.failed", "started_at": "2026-11-06T20:53:00", "elapsed_s": 420, "timeout_min": 120},
                        gates=[{"id": 1, "kind": "protocol", "subject": other, "policy": "delegate", "status": "failed", "round": 1}])
        self.start()
        project = self.room.project("alpha")
        lines = {line["id"]: line for line in project["lines"]}
        self.assertEqual((lines[other]["status"]["tone"], lines[tc.PID]["status"]["tone"]), ("live", "live"))  # 一样急
        self.assertEqual(project["status"]["line"], tc.PID)
        self.assertTrue(project["status"]["headline"].startswith(f"{tc.PID}：在做：生产"))
        run = next(s for s in lines[other]["stations"] if s["id"] == "run")
        self.assertEqual(run["state"], "later")
        self.assertIn(f"同项目在跑的是 {tc.PID}（", run["note"])
        self.assertIn("2 个 worker", run["note"])
        own = next(s for s in lines[tc.PID]["stations"] if s["id"] == "run")
        self.assertNotIn("同项目在跑的是", own["note"])  # 在跑的那条不提自己
        self.room._summary = None
        self.assertEqual(self.room.summary(self.srv.town.snapshot())["projects"]["alpha"]["code"].split(":")[0], tc.PID)

    def test_delegate_approval_is_never_called_yours(self):
        manifest = json.loads((self.world.root / "experiments/approved_protocols.json").read_text(encoding="utf-8"))
        manifest["protocols"][0]["approved_by"] = "delegate:auto:acl"
        fp.write(self.world.root / "experiments/approved_protocols.json", json.dumps(manifest))
        self.pilot_data()
        self.start()
        line = self.line()
        protocol = next(s for s in line["stations"] if s["id"] == "protocol")
        self.assertIn("引擎代批", protocol["note"])
        self.assertIn("不是你本人批的", protocol["note"])
        self.assertTrue(protocol["gate"]["delegate"])
        check = next(c for c in line["checks"] if "delegate:auto:acl" in c["text"])
        self.assertIn("不是你本人批的", check["text"])
        self.assertNotIn("批准人是", check["text"])

    def test_brief_is_confirmed_by_the_charter_only_on_the_auto_track(self):
        text = (self.world.root / tc.BRIEF).read_text(encoding="utf-8").replace("- 状态：已批准（小镇审批台，2026-11-06 07:59 PST）", "- 状态：草稿，等用户确认")
        fp.write(self.world.root / tc.BRIEF, text)
        data = self.pilot_data()
        self.start()
        brief = self.stations()["brief"]
        self.assertEqual(brief["state"], "done")
        self.assertIn("签授权书时一并确认", brief["note"])
        self.assertEqual(brief["gate"]["by"], "授权书")
        data.charter("alpha", mode="semi", home=str(self.world.acl), briefs=[tc.BRIEF])
        data.sign("alpha")
        data.board([project_row("alpha", mode="semi")])
        brief = self.stations()["brief"]
        self.assertEqual((brief["state"], brief["who"]), ("wait", "你"))  # 半自动：简报还是你确认

    def test_unsigned_charter_changes_no_wording(self):
        """有授权书但没签（或者引擎还没认）：行上写得出轨道，文案一个字不改。"""
        self.no_rules()
        self.world.set_status(tc.status(0, []))
        self.pilot_data(signed=False, state="unsigned", tone="idle")
        self.start()
        run = self.stations()["run"]
        self.assertEqual((run["state"], run["who"]), ("blocked", "Claude 写规则补丁，你打"))
        self.assertIn("没有规则", run["note"])
        project = self.room.project("alpha")
        self.assertEqual((project["mode"], project["engine"]["signed"], project["engine"]["driven"], project["engine"]["charter"]), ("auto", False, False, "unsigned"))
        self.assertIsNone(project["engine"]["now"])

    def test_project_without_a_protocol_speaks_from_the_board(self):
        fp.write(self.world.other / "docs/NOW.md", "# 现状\n\n## 一句话\n另一个项目。\n\n## 等你拍板\n- 暂无。\n")
        self.pilot_data(key="beta", headline="在写协议，连着 10.2.3.4", station="protocol")
        self.start()
        status = self.room.project("beta")["status"]
        self.assertEqual((status["source"], status["tone"], status["who"], status["station"]), ("引擎看板", "queue", "引擎", "protocol"))
        self.assertIn("在写协议", status["headline"])
        self.assertNotIn("10.2.3.4", status["headline"])
        self.assertIn("下一次叫醒 23:00", status["next"])
        self.assertNotIn("不是实时的", json.dumps(status, ensure_ascii=False))

    def test_homeless_brief_row_gets_its_charter(self):
        fp.write(self.world.root / tc.HOMELESS, "# 研究简报：场景\n\n- 状态：已批准\n- 项目的家：暂不建\n- 简称：场景基准\n\n## 1. 主线\n出题\n")
        data = Pilot(self.world.root, now=tc.NOW)
        fp.write(data.ap / "charters" / "scene.json", json.dumps(charter_doc("scene", briefs=[tc.HOMELESS]), ensure_ascii=False))
        self.start(wait_live=False)
        row = next(p for p in self.room.overview()["projects"] if p["key"] == "rb-scene")
        self.assertEqual((row["mode"], row["engine"]["key"], row["engine"]["driven"]), ("auto", "scene", False))
        self.assertIn("轮到情报", row["status"]["headline"])  # 没签：照旧
        data.sign("scene")
        data.board([project_row("scene", next_wake={"at": "2026-11-06T22:10:00", "reason": "按计划继续"})])
        project = self.room.project("rb-scene")
        lit = next(s for s in project["lines"][0]["stations"] if s["id"] == "lit")
        self.assertEqual((lit["state"], lit["who"]), ("queue", "引擎"))
        self.assertIn("这一步归引擎的主管", lit["note"])
        self.assertIn("下一次叫醒 22:10", lit["note"])
        self.assertEqual((project["mode"], project["engine"]["driven"]), ("auto", True))
        math = next(s for s in project["lines"][0]["stations"] if s["id"] == "math")
        self.assertIn("走引擎的代批", math["note"])
        self.room._summary = None
        self.assertEqual(self.room.summary(self.srv.town.snapshot())["projects"]["rb-scene"]["mode"], "auto")


# ---------- Agent 窗口：按轨道的说明、新增的禁止规则 ----------

class PromptTests(unittest.TestCase):
    def test_no_charter_keeps_the_old_words(self):
        for agent in control.AGENTS:
            text = control.agent_prompt(agent, "Alpha", "/h/alpha", "/h/lib", "/h/Auto-Agent")
            self.assertEqual(text, control.agent_prompt(agent, "Alpha", "/h/alpha", "/h/lib", "/h/Auto-Agent", mode=None, charter=None))
            for word in ("这四件只有用户本人能定，你只帮分析", "不运行批准脚本", "hub.py decide 和 resolve", "方向拿不准就问，不猜", "中台驾驶的协议"):
                self.assertIn(word, text, agent["id"])
            for word in ("自己定", "授权书", "红线"):
                self.assertNotIn(word, text, agent["id"])
        self.assertIn("我点头你再动手", control.first_words(control.AGENT_BY_ID["lit-scan"], "Alpha", "p1"))
        self.assertIn("我点头你再动手", control.first_words(control.AGENT_BY_ID["lit-scan"], "Alpha", None, brief="research/briefs/x.md"))
        self.assertIn("这四件只有用户本人能定", control.manager_prompt({"alpha": {"name": "Alpha", "cwd": "/h/a"}}, "/h/Auto-Agent"))

    def test_auto_track_decides_inside_the_charter(self):
        for agent in control.AGENTS:
            text = control.agent_prompt(agent, "Alpha", "/h/alpha", "/h/lib", "/h/Auto-Agent", mode="auto", charter="alpha")
            for word in ("授权书范围内的事自己定", "「AI 自定」", "只有红线（对外提交、超出授权书、放弃或换方向、止损条件触发、在服务器上删别人的东西）才问用户",
                         "陈述和协议走引擎的代批，不自己跑批准脚本", "不运行批准脚本", "hub.py decide 和 resolve", "不改冻结文件",
                         "autopilot/charter.py sign", "autopilot/delegate.py", "autopilot/engine.py answer|veto|say", "autopilot/migrate.py",
                         "autopilot/state/inbox/", "autopilot/charters/", "/h/Auto-Agent/autopilot/charters/alpha.json", "证据级别不拔高", "碰到红线才停下来问"):
                self.assertIn(word, text, (agent["id"], word))
            for word in ("这四件只有用户本人能定", "方向拿不准就问，不猜"):
                self.assertNotIn(word, text, agent["id"])
        words = control.first_words(control.AGENT_BY_ID["lit-scan"], "Alpha", "p1", mode="auto")
        self.assertIn("然后直接做", words)
        self.assertIn("碰到红线再问我", words)
        self.assertNotIn("我点头", words)
        manager = control.first_words(control.AGENT_BY_ID["manager"], "Alpha", "p1", mode="auto")
        self.assertIn("先对账", manager)

    def test_semi_track_keeps_brief_statement_submission_for_the_user(self):
        text = control.agent_prompt(control.AGENT_BY_ID["lean-formalize"], "Alpha", "/h/alpha", None, "/h/Auto-Agent", mode="semi", charter="alpha")
        for word in ("研究简报、Lean 陈述、投稿由用户定，其余自己定", "「AI 自定」", "实验协议走引擎的代批", "不运行批准脚本", "autopilot/charter.py sign",
                     "研究简报、Lean 陈述、投稿的事先问用户"):
            self.assertIn(word, text, word)
        self.assertNotIn("授权书范围内的事自己定", text)
        self.assertIn("留给我定", control.first_words(control.AGENT_BY_ID["lean-formalize"], "Alpha", None, mode="semi"))
        brief = control.agent_prompt(control.AGENT_BY_ID["lit-scan"], "场景", None, None, "/h/Auto-Agent", brief="research/briefs/x.md", mode="auto", charter="scene")
        self.assertIn("写明是 AI 自定", brief)
        self.assertEqual(control.agent_prompt(control.AGENT_BY_ID["lit-scan"], "Alpha", "/h/a", None, "/h/AA", mode="weird"),
                         control.agent_prompt(control.AGENT_BY_ID["lit-scan"], "Alpha", "/h/a", None, "/h/AA"))  # 认不出的轨道当没有

    def test_total_manager_lists_tracks(self):
        rooms = {"alpha": {"name": "Alpha", "cwd": "/h/a"}, "delta": {"name": "Delta", "cwd": "/h/b"}, "hq": {"name": "总管", "cwd": "/h/m"}}
        text = control.manager_prompt(rooms, "/h/Auto-Agent", {"alpha": "auto", "delta": None})
        self.assertIn("- Alpha：/h/a（全自动，引擎在驾驶）", text)
        self.assertIn("- Delta：/h/b\n", text)
        for word in ("你不替任何项目拍板", "没签授权书的项目", "只有红线", "不运行批准脚本", "autopilot/charter.py sign", "证据级别不拔高"):
            self.assertIn(word, text, word)

    def test_window_settings_deny_the_engine_levers(self):
        for agent_id in ("lit-scan", "manager", "results-auditor"):
            deny = control.window_settings(control.AGENT_BY_ID[agent_id], "/h/Auto-Agent")["permissions"]["deny"]
            for word in ("approve_statement", "approve_protocol", "hub.py*decide", "hub.py*resolve", "secrets.local", "hub/secrets",
                         "charter.py*sign", "charter.py*unsign", "delegate.py", "migrate.py", "engine.py*answer", "engine.py*veto", "engine.py*say",
                         "Bash(*autopilot/state/inbox*)", "Bash(*autopilot/charters*)"):
                self.assertTrue(any(word in rule for rule in deny), (agent_id, word))
            for rel in ("autopilot/state/inbox/**", "autopilot/state/verdicts/**", "autopilot/charters/**", "autopilot/*.py", "autopilot/policy.json", "autopilot/STOP"):
                for tool in ("Edit", "Write"):
                    self.assertIn(f"{tool}(//h/Auto-Agent/{rel})", deny, (agent_id, rel))
        for word in ("charter.py*sign", "delegate.py", "engine.py*answer", "engine.py*veto", "engine.py*say", "autopilot/state/inbox"):
            self.assertTrue(any(word in rule for rule in chat.TODO_TERM_DENY), word)  # 待办终端也不代答


class WindowTrackTests(tc.Base):
    def args(self):
        return tc.AgentTermTests.args(self)

    def test_signed_charter_loosens_the_window_and_unsigned_does_not(self):
        data = Pilot(self.world.root, now=tc.NOW)
        data.charter("alpha", home=str(self.world.acl), briefs=[tc.BRIEF])
        self.start(wait_live=False)
        self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        argv = self.args()
        prompt = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn("这四件只有用户本人能定", prompt)  # 没签：不放手
        self.assertNotIn("自己定", prompt)
        deny = json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]
        self.assertIn(f"Edit(/{self.world.root}/autopilot/state/inbox/**)", deny)
        self.assertIn(f"Edit(/{self.world.root}/autopilot/charters/**)", deny)
        self.srv.chat.terms.close_all()
        self.assertTrue(tc.wait_until(lambda: not self.srv.chat.terms.key_alive("alpha", "agent:lit-scan")))
        Path(f"{self.world.argv_log}.args").unlink()
        data.sign("alpha")  # 签字记录里哈希对得上才算（不看看板）
        self.room.open_agent({"room": "alpha", "agent": "lit-scan"})
        argv = self.args()
        prompt = argv[argv.index("--append-system-prompt") + 1]
        for word in ("签了全自动的授权书", "授权书范围内的事自己定", "只有红线", "不运行批准脚本", f"{self.world.root}/autopilot/charters/alpha.json"):
            self.assertIn(word, prompt, word)
        self.assertEqual(argv[argv.index("--model") + 1], chat.TOWN_MODEL)
        self.assertEqual(argv[argv.index("--effort") + 1], chat.TOWN_EFFORT)

    def test_total_manager_window_knows_the_tracks(self):
        data = Pilot(self.world.root, now=tc.NOW)
        data.charter("alpha", mode="semi", home=str(self.world.acl), briefs=[tc.BRIEF])
        data.sign("alpha")
        self.start(wait_live=False)
        self.room.open_agent({"room": "hq", "agent": "manager"})
        argv = self.args()
        prompt = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn(f"{self.world.acl}（半自动，引擎在驾驶）", prompt)
        self.assertIn("你不替任何项目拍板", prompt)


# ---------- 对话亭和完整模式：引擎那几样写不了、跑不了 ----------

class GuardTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="town-pilot-guard-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = self.base / "home"
        self.room_dir = self.home / "projects" / "alpha"
        self.room_dir.mkdir(parents=True)
        self.project = self.base / "Auto-Agent"
        (self.project / "autopilot" / "state" / "inbox").mkdir(parents=True)
        (self.home / ".claude").mkdir()
        self.room = {"key": "alpha", "name": "Alpha", "cwd": str(self.room_dir)}
        self.ctx = fullmode.Context(room=self.room, rooms=[self.room, {"key": "auto_agent", "name": "AA", "cwd": str(self.project)}], project_root=self.project,
                                    home=self.home, config_dir=self.home / ".claude", frozen=list(chat.FROZEN_IN_PROJECT), protected=chat.PROTECTED_IN_ROOM, port=8766)

    def test_chat_rooms_cannot_edit_or_read_the_engine(self):
        self.assertIn("autopilot/**", chat.FROZEN_IN_PROJECT)
        self.assertIn("autopilot/state/**", chat.DENY_READ_IN_PROJECT)
        room = {"key": "auto_agent", "name": "AA", "cwd": str(self.project), "cwd_label": "x"}
        argv = chat.build_argv("/bin/claude", room, {"model": "opus", "effort": "low", "profile": "edit", "ultracode": False}, None, str(self.project))
        denied = argv[argv.index("--disallowedTools") + 1:]
        self.assertIn(f"Edit(/{self.project}/autopilot/**)", denied)
        self.assertIn(f"Read(/{self.project}/autopilot/state/**)", denied)

    def test_full_mode_hook_blocks_the_engine_levers(self):
        aa = str(self.project)
        for command in (f"python3 {aa}/autopilot/charter.py sign acl", "cd ~/Auto-Agent/autopilot && python3 charter.py unsign acl",
                        f"python3 {aa}/autopilot/engine.py answer 12 主会", "python3 autopilot/engine.py veto 88", 'python3 autopilot/engine.py say acl "先做消融"',
                        f"python3 {aa}/autopilot/delegate.py approve protocol x", f"python3 {aa}/autopilot/migrate.py",
                        f"echo '{{}}' > {aa}/autopilot/state/inbox/x.json", f"cp /tmp/x.json {aa}/autopilot/charters/signed.json",
                        f"touch {aa}/autopilot/STOP", f"cat {aa}/autopilot/state/engine.db", "curl -s http://127.0.0.1:8766/api/autopilot/answer -d '{}'"):
            for auto in (False, True):
                self.assertEqual(self.ctx.bash_verdict(command, auto=auto)[0], "block", (command, auto))
        for command in ("python3 train.py --engine fast", "python3 scripts/engine.py --steps 10", "git status", f"python3 {aa}/autopilot/engine.py status"):
            self.assertNotEqual(self.ctx.bash_verdict(command, auto=True)[0], "block", command)
        self.assertEqual(self.ctx.write_verdict(f"{aa}/autopilot/state/inbox/x.json")[0], "block")
        self.assertEqual(self.ctx.write_verdict(f"{aa}/autopilot/policy.json")[0], "block")
        self.assertEqual(self.ctx.read_verdict(f"{aa}/autopilot/state/board.json")[0], "block")
        self.assertIsNone(self.ctx.read_verdict(f"{aa}/autopilot/README.md")[0])


@unittest.skipIf(shutil.which("node") is None or os.environ.get("HUB_TEST_SKIP_NODE"), "没装 node")
class PulseCountTests(unittest.TestCase):
    def test_capsule_counts_lanes_in_progress(self):
        """防：胶囊只数"这一刻有一轮在跑"的车道，两轮之间、代批审查时写"全自动 0/3"，看着像全自动还没开始（11-11）。"""
        here = Path(__file__).resolve().parent
        proc = subprocess.run([shutil.which("node"), str(here / "autopilot_pulse.mjs")], capture_output=True, text=True, timeout=60, cwd=str(here.parent))
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("all ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
