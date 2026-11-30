"""中台补丁测试的公用工具（本身不是测试）。

搭沙盒：把项目里当前的 hub/hub.py 和 hub/rules.json 拷进临时目录，按顺序打上 hub/patches 里这一组补丁
（已经打进项目的认出来跳过），再用 HUB_* 环境变量把状态、收件箱、密钥和 claude 都指到临时目录里。
绝不碰真的中台：不读 hub/state 和密钥文件，不连网，不调用模型，不在项目里运行 patch。
"""

import contextlib
import fcntl
import importlib.util
import io
import itertools
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

PROJECT = Path(__file__).resolve().parents[2]
PATCH_DIR = PROJECT / "hub" / "patches"
HUB_REL = Path("hub") / ("hub" + ".py")
RULES_REL = Path("hub") / "rules.json"
# 按顺序打（r3 改了 r2 加的代码，必须排在 r1、r2 后面）；每个补丁带一句打上以后才有的代码，用来认出项目里是不是已经打过
SERIES = [("r1-lastgood-rules", "rules.lastgood.json"), ("r2-no-stuck-tasks", "def mark_interrupted("),
          ("r3-timeout-process-group", "def stop_task(")]
PY39 = "/usr/bin/python3"  # 这台 Mac 自带的 3.9，补丁后的代码也要能在它上面编译
_names = itertools.count()

FAKE_CLAUDE = r'''#!__PYTHON__
# 假的 claude：记下命令行，按真 claude 的样子输出一个 JSON，绝不调用模型
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
with open(here / "claude_argv.jsonl", "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
report = {"notify": False, "title": "假任务", "summary": "假 claude 的摘要"}
print(json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.01, "session_id": "fake",
                  "result": "做完了\n" + json.dumps(report, ensure_ascii=False)}, ensure_ascii=False))
'''


def build_tree(root: Path):
    """把项目里当前的中台文件拷到 root，按顺序打上还没打进项目的补丁。返回 (这次打上的, 项目里已经有的)。"""
    for rel in (HUB_REL, RULES_REL):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        src = PROJECT / rel
        if rel == RULES_REL and not src.is_file():
            src = PROJECT / "hub" / "rules.example.json"
        shutil.copy2(src, root / rel)
    applied, already = [], []
    for name, marker in SERIES:
        if marker in (root / HUB_REL).read_text(encoding="utf-8"):
            already.append(name)
            continue
        with open(PATCH_DIR / f"{name}.patch", "rb") as fh:
            r = subprocess.run(["patch", "-p1", "-N", "-V", "none"], cwd=root, stdin=fh, capture_output=True,
                               text=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"{name} 打不上：{r.stdout}{r.stderr}")
        applied.append(name)
    return applied, already


def basic_rules(**extra) -> dict:
    """测试用的小规则：一条零花费的检查，一条模型任务，只发收件箱。"""
    rules = {
        "notify_channels": ["inbox"],
        "schedules": [],
        "watch": [],
        "rules": [
            {"name": "检查", "when": {"source": "manual", "types": ["check"]}, "kind": "checks",
             "commands": [[sys.executable, "-c", "print('检查通过')"]], "approval": "auto", "notify": "always",
             "timeout_min": 1},
            {"name": "模型", "when": {"source": "manual", "types": ["model"]}, "kind": "claude", "task": "做点事",
             "access": "report", "approval": "auto", "notify": "always", "budget_usd": None, "timeout_min": 1},
        ],
        "access": {"report": {"allow": ["Read"]}},
    }
    rules.update(extra)
    return rules


class FakeTTY(io.StringIO):
    """假装是终端的标准输入：只用来在沙盒里测 resolve 的逻辑，真中台的 resolve 仍然只能由用户在终端里运行。"""

    def isatty(self):
        return True


class Sandbox:
    """一个临时的中台沙盒。用完调用 cleanup()。"""

    def __init__(self):
        # resolve：macOS 的临时目录 /var 是 /private/var 的链接，中台的 ROOT 用的是解析后的路径
        self.dir = Path(tempfile.mkdtemp(prefix="hub-test-")).resolve()
        self.root = self.dir / "project"
        self.applied, self.already = build_tree(self.root)
        self.hub_file = self.root / HUB_REL
        self.rules = self.root / RULES_REL
        self.state = self.dir / "state"
        self.inbox = self.dir / "inbox"
        self.fakebin = self.dir / "fakebin"
        self.fakebin.mkdir()
        self.claude = self.fakebin / "claude"
        self.claude.write_text(FAKE_CLAUDE.replace("__PYTHON__", sys.executable), encoding="utf-8")
        self.claude.chmod(0o755)
        self.env = {"HUB_STATE_DIR": str(self.state), "HUB_RULES": str(self.rules), "HUB_INBOX": str(self.inbox),
                    "HUB_SECRETS": str(self.dir / "no-secrets.json"), "HUB_CLAUDE": str(self.claude),
                    "HUB_NO_MACOS": "1"}
        self._env_patch = mock.patch.dict(os.environ, {"HUB_NO_MACOS": "1"})  # notify() 每次调用时才读它
        self._env_patch.start()
        self.logs = []

    def cleanup(self):
        self._env_patch.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---------- 中台 ----------

    def load(self, **env):
        """像重启中台一样载入一份新的 hub 模块：内存里的状态都是新的。日志收进 self.logs，不打印。"""
        spec = importlib.util.spec_from_file_location(f"hub_under_test_{next(_names)}", self.hub_file)
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, {**self.env, **env}):
            spec.loader.exec_module(module)
        for path in (module.STATE, module.INBOX, module.SECRETS, module.RULES, Path(module.CLAUDE)):
            assert str(path).startswith(str(self.dir)), f"拒绝在沙盒以外运行：{path}"
        module.log = self.logs.append
        return module

    def cli(self, *args, timeout=60, **env):
        """在子进程里运行沙盒里的 hub.py（和后台服务一样用 -I）。"""
        return subprocess.run([sys.executable, "-I", str(self.hub_file), *args], cwd=self.root,
                              env={**os.environ, **self.env, **env}, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)

    def start_run(self, **env):
        """后台起一个 `hub.py run`，返回进程。用完调用 stop_run()。"""
        return subprocess.Popen([sys.executable, "-I", str(self.hub_file), "run"], cwd=self.root,
                                env={**os.environ, **self.env, **env}, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, stdin=subprocess.DEVNULL)

    @staticmethod
    def stop_run(proc) -> str:
        if proc.poll() is None:
            proc.terminate()
        out, _ = proc.communicate(timeout=20)
        return out

    @contextlib.contextmanager
    def lock_held(self):
        """像另一个正在运行的中台那样拿着 hub.lock。"""
        self.state.mkdir(parents=True, exist_ok=True)
        with open(self.state / "hub.lock", "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    # ---------- 文件和数据库 ----------

    def write_rules(self, rules) -> None:
        text = rules if isinstance(rules, str) else json.dumps(rules, ensure_ascii=False, indent=2)
        self.rules.write_text(text, encoding="utf-8")

    def write_json(self, rel: str, data) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.state / "hub.db", timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def tasks(self) -> dict:
        with contextlib.closing(self.db()) as conn:
            return {row["id"]: dict(row) for row in conn.execute("select * from tasks order by id")}

    def add_task(self, conn, rule: str, status: str, source="manual", kind="model", subject="x",
                 started_at=None) -> int:
        """直接往数据库里放一个事件和它的任务（模拟中台之前留下的状态）。"""
        event_id = conn.execute(
            "insert into events (source, type, subject, summary, link, dedup_key, status, rule, created_at) "
            "values (?, ?, ?, '', '', ?, 'routed', ?, '2026-11-03T07:30:00')",
            (source, kind, subject, f"{source}:{kind}:{subject}", rule)).lastrowid
        task_id = conn.execute("insert into tasks (event_id, rule, status, created_at, started_at) "
                               "values (?, ?, ?, '2026-11-03T07:30:01', ?)",
                               (event_id, rule, status, started_at)).lastrowid
        conn.commit()
        return task_id

    def messages(self) -> list:
        """收件箱里的通知，按时间先后：[(标题, 全文)]。"""
        if not self.inbox.is_dir():
            return []
        out = []
        for path in sorted(self.inbox.glob("*.md"), key=lambda p: (p.stat().st_mtime_ns, p.name)):
            text = path.read_text(encoding="utf-8")
            if text:  # 另一个进程正写到一半的文件，下次再读
                out.append((text.splitlines()[0][2:], text))
        return out

    def titled(self, prefix: str) -> list:
        return [text for title, text in self.messages() if title.startswith(prefix)]

    def claude_calls(self) -> list:
        path = self.fakebin / "claude_argv.jsonl"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def wait_for(self, predicate, timeout=20.0, step=0.1) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(step)
        return predicate()
