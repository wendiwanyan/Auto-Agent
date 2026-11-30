"""引擎测试用的沙盒：临时目录里放一份引擎、授权书、冻结工具的副本和假的 claude，真跑 engine.py once。

不调模型、不连网、不碰真的项目文件。防的失败方式写在各测试开头。
"""

import datetime
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
BRIEF = "research/briefs/2026-01-01-demo.md"
HUB_SCHEMA = """
create table if not exists events (id integer primary key, source text, type text, subject text, summary text, link text,
  dedup_key text, status text, rule text, created_at text);
create table if not exists tasks (id integer primary key, event_id integer, rule text, status text, created_at text, started_at text,
  ended_at text, cost_usd real, summary text, notify integer, log text, session_id text, resolved_at text, resolved_note text,
  cost_status text, usage text);
create table if not exists kv (key text primary key, value text);
"""


def source(rel: str) -> str:
    """要测的那一版文件的全文：设了 AUTOPILOT_TEST_OVERLAY 且更新包里有它，就是包里的新版；否则是正在用的。
    测试据此判断这一版有没有某个修复（新行为的测试在旧版上跳过）。"""
    overlay = Path(os.environ["AUTOPILOT_TEST_OVERLAY"]).resolve() if os.environ.get("AUTOPILOT_TEST_OVERLAY") else None
    path = overlay / rel if overlay and (overlay / rel).is_file() else REPO / rel
    return path.read_text(encoding="utf-8")


class Sandbox:
    def __init__(self, mode: str = "auto", migrated: bool = True, limits: dict = None, signed: bool = True):
        self.root = Path(tempfile.mkdtemp(prefix="autopilot-test-")).resolve()
        # AUTOPILOT_TEST_OVERLAY：还没应用的更新包的 files/ 目录。设了就拿包里的新版来测（冻结文件要先测过才交给用户应用）
        overlay = Path(os.environ["AUTOPILOT_TEST_OVERLAY"]).resolve() if os.environ.get("AUTOPILOT_TEST_OVERLAY") else None
        for rel in ("autopilot/engine.py", "autopilot/charter.py", "autopilot/delegate.py", "autopilot/policy.json",
                    "tools/lean_gate.py", "tools/approve_protocol.py", "tools/runlog.py", "tools/audit_runs.py", "hub/hub.py"):
            source = overlay / rel if overlay and (overlay / rel).is_file() else REPO / rel
            self.put(rel, source.read_bytes())
        shutil.copytree(REPO / "hub" / "patches" / "runner-template", self.root / "hub" / "patches" / "runner-template")
        shutil.copytree(REPO / ".claude" / "agents", self.root / ".claude" / "agents")
        # 迁移做没做，引擎看冻结 hook 里有没有签字记录这一行
        self.put("tools/protect_frozen.py", '# 沙盒里的替身\nFROZEN = ["autopilot/charters/signed.json"]\n' if migrated else "# 沙盒里的替身\n")
        self.put("hub/rules.json", json.dumps({"notify_channels": ["inbox"], "rules": [],
                                               "access": {"report": {"allow": ["Read(research/**)", "WebFetch(domain:arxiv.org)"]}}}))
        self.put(BRIEF, "# 研究简报：示例\n\n- 状态：已批准\n")
        self.put("fake/claude", (Path(__file__).resolve().parent / "fake_claude.py").read_bytes())
        (self.root / "fake" / "claude").chmod(0o755)
        self.home = self.root / "home" / "demo"
        (self.home / "docs").mkdir(parents=True)
        for name in ("experiments", "lean", "inbox", "hub/state", "autopilot/charters"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        policy = json.loads((self.root / "autopilot" / "policy.json").read_text(encoding="utf-8"))
        policy["defaults"] = {"provider": "claude", "model": "claude-fable-5-2", "effort": "high", "ultracode": False, "fallback": {"model": "claude-opus-5-5", "effort": "max"}}
        policy["limits"].update({"min_gap_min": 0, **(limits or {})})
        policy["digest_at"] = "23:59"
        self.put("autopilot/policy.json", json.dumps(policy, ensure_ascii=False, indent=1))
        self.charter = {"key": "demo", "name": "示例项目", "short": "示例", "mode": mode, "home": str(self.home), "library": None,
                        "briefs": [BRIEF], "goal": {"main": "把示例做完", "side": None}, "priority": 1, "deadlines": [],
                        "hosts": [{"alias": "gpu1", "gpus": [0], "gpu_mem_gb": 20, "max_parallel": 2, "workdir": "/data/me/demo", "yield_to": ["train_x"]}],
                        "budget": {"turns_per_day": 12, "usd_per_day_alert": 60, "gpu_hours_total": None},
                        "stop_loss": ["主实验比基线差"], "red_lines_extra": [], "allow_extra": ["Bash(bash scripts/train.sh *)"],
                        "supersedes": [], "notes": ""}
        self.write_charter()
        if signed:
            self.sign()
        hub = sqlite3.connect(self.root / "hub" / "state" / "hub.db")
        hub.executescript(HUB_SCHEMA)
        hub.commit()
        hub.close()

    # ----- 文件 -----

    def put(self, rel: str, data) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return path

    def write_charter(self, key: str = "demo", data: dict = None) -> Path:
        return self.put(f"autopilot/charters/{key}.json", json.dumps(data or self.charter, ensure_ascii=False, indent=2))

    def sign(self, key: str = "demo") -> None:
        """测试里直接写签字记录（真的签字要终端，见 test_sign_needs_terminal）。"""
        path = self.root / "autopilot" / "charters" / "signed.json"
        entries = json.loads(path.read_text(encoding="utf-8"))["charters"] if path.is_file() else []
        charter = json.loads((self.root / "autopilot" / "charters" / f"{key}.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256((self.root / "autopilot" / "charters" / f"{key}.json").read_bytes()).hexdigest()
        entries = [e for e in entries if e["key"] != key] + [{"key": key, "sha256": digest, "mode": charter["mode"], "signed_by": "tester",
                                                              "signed_at": datetime.datetime.now().isoformat(timespec="seconds"), "note": ""}]
        self.put("autopilot/charters/signed.json", json.dumps({"charters": entries}, ensure_ascii=False))

    def policy(self) -> dict:
        return json.loads((self.root / "autopilot" / "policy.json").read_text(encoding="utf-8"))

    def models(self) -> list:
        """政策里配的模型：主模型，加上备用的（配了的话）。"""
        defaults = self.policy()["defaults"]
        return [defaults["model"]] + ([defaults["fallback"]["model"]] if (defaults.get("fallback") or {}).get("model") else [])

    def set_limit(self, name: str, value) -> None:
        policy = self.policy()
        policy["limits"][name] = value
        self.put("autopilot/policy.json", json.dumps(policy, ensure_ascii=False, indent=1))

    def plan(self, **steps) -> None:
        """假 claude 接下来怎么演：plan(director=[{…}], review=[{…}])。计数从头算。"""
        self.put("fake/plan.json", json.dumps(steps, ensure_ascii=False))
        (self.root / "fake" / "cursor.json").unlink(missing_ok=True)

    def protocol(self, ident: str = "demo-proto", host: dict = None, baseline_budget: int = 2, name: str = "protocol.json") -> Path:
        spec = {"id": ident, "title": "示例协议", "brief": BRIEF,
                "host": host or {"alias": "gpu1", "device": "cuda", "gpus": [0], "gpu_mem_gb": 10, "max_parallel": 1, "yield_to": ["train_x"]},
                "experiments": [{"id": "main", "question": "真的比现有方法好吗？", "expected": "比最强基线高 1 到 3 个点",
                                 "primary_metric": "accuracy", "goal": "max", "seeds": [0, 1, 2],
                                 "arms": [{"name": "ours", "role": "method", "tuning_budget": 2},
                                          {"name": "strongest", "role": "baseline", "tuning_budget": baseline_budget}]}]}
        return self.put(f"experiments/{ident}/{name}", json.dumps(spec, ensure_ascii=False, indent=2))

    # ----- 跑 -----

    def env(self) -> dict:
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", str(self.root)),
                "AUTOPILOT_ROOT": str(self.root), "AUTOPILOT_CLAUDE": str(self.root / "fake" / "claude"), "AUTOPILOT_SKIP_LAKE": "1",
                "HUB_NO_MACOS": "1", "HUB_INBOX": str(self.root / "inbox"), "HUB_STATE_DIR": str(self.root / "hub" / "state"),
                "HUB_RULES": str(self.root / "hub" / "rules.json"), "HUB_SECRETS": str(self.root / "hub" / "no-secrets.json"),
                "PYTHONUNBUFFERED": "1"}

    def run(self, *args, timeout: int = 120, stdin=subprocess.DEVNULL):
        return subprocess.run([sys.executable, "-I", str(self.root / "autopilot" / args[0]), *args[1:]], cwd=self.root, env=self.env(),
                              capture_output=True, text=True, timeout=timeout, stdin=stdin)

    def once(self, timeout: int = 120) -> str:
        done = self.run("engine.py", "once", timeout=timeout)
        if done.returncode != 0:
            raise AssertionError(f"engine.py once 退出码 {done.returncode}：\n{done.stdout}\n{done.stderr}")
        return done.stdout + done.stderr

    # ----- 看 -----

    def db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.root / "autopilot" / "state" / "engine.db")
        conn.row_factory = sqlite3.Row
        return conn

    def rows(self, sql: str, *args) -> list:
        conn = self.db()
        try:
            return [dict(row) for row in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()

    def execute(self, sql: str, *args) -> None:
        conn = self.db()
        conn.execute(sql, args)
        conn.commit()
        conn.close()

    def board(self) -> dict:
        return json.loads((self.root / "autopilot" / "state" / "board.json").read_text(encoding="utf-8"))

    def project(self, key: str = "demo") -> dict:
        return next(p for p in self.board()["projects"] if p["key"] == key)

    def calls(self) -> list:
        path = self.root / "fake" / "argv.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []

    def notices(self) -> list:
        return sorted(p.read_text(encoding="utf-8") for p in (self.root / "inbox").glob("*.md"))

    def drop(self, item: dict) -> None:
        """像小镇那样往 inbox 写一条。"""
        self.put(f"autopilot/state/inbox/{datetime.datetime.now():%Y%m%d-%H%M%S}-{os.urandom(3).hex()}.json", json.dumps({**item, "via": "town"}, ensure_ascii=False))

    def hub_event(self, source: str, kind: str, subject: str, summary: str = "") -> None:
        conn = sqlite3.connect(self.root / "hub" / "state" / "hub.db")
        conn.execute("insert into events (source, type, subject, summary, status, created_at) values (?, ?, ?, ?, 'routed', ?)",
                     (source, kind, subject, summary, datetime.datetime.now().isoformat(timespec="seconds")))
        conn.commit()
        conn.close()

    def due_now(self) -> None:
        """把排着的叫醒和额度挂起都拨到现在：测试不等真的时间。"""
        past = (datetime.datetime.now() - datetime.timedelta(minutes=1)).isoformat(timespec="seconds")
        self.execute("update wakes set due_at = ? where status = 'pending'", past)
        self.execute("delete from kv where key = 'hold_until'")
        self.execute("delete from kv where key like 'resume_not_before:%'")
        for row in self.rows("select id, spec from turns where kind = 'review'"):
            spec = json.loads(row["spec"] or "{}")
            if "retry_at" in spec:
                spec["retry_at"] = past
                self.execute("update turns set spec = ? where id = ?", json.dumps(spec), row["id"])

    def close(self) -> None:
        subprocess.run(["chflags", "-R", "nouchg", str(self.root)], capture_output=True)  # 批准过的协议是只读的
        shutil.rmtree(self.root, ignore_errors=True)
