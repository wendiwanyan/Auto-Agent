"""测试用的假环境：假的 Auto-Agent 根目录、白名单里的假项目目录、白名单以外的目录和假的家目录。

时间都以 NOW（2026-11-03 05:00:00，本机时间）为准；跟时间有关的文件修改时间都显式设好。
"""

import datetime
import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.dont_write_bytecode = True

NOW = datetime.datetime(2026, 11, 3, 5, 0, 0)
BIN = Path(__file__).resolve().parents[1] / "bin"
OUTSIDE_MARKER = "OUTSIDE-NOT-WHITELISTED-7f3a"
SECRET_MARKER = "SECRET-FILE-CONTENT-91c2"
DESKTOP_LEAK = "DESKTOP-PRIVATE-FIELD-55d0"
LEAKS = ("10.20.5.11", "me@box", "feishu.cn", "claude.ai", "sk-abcdefghijklmnop1234", "fe80::1:2:3",
         OUTSIDE_MARKER, SECRET_MARKER, DESKTOP_LEAK)

HUB_SCHEMA = """
create table if not exists events (
  id integer primary key, source text, type text, subject text, summary text, link text,
  dedup_key text, status text, rule text, created_at text);
create table if not exists tasks (
  id integer primary key, event_id integer, rule text, status text, created_at text, started_at text,
  ended_at text, cost_usd real, summary text, notify integer, log text, session_id text);
create table if not exists decisions (
  id integer primary key, task_id integer, title text, body text, options text, status text,
  answer text, created_at text, answered_at text);
create table if not exists kv (key text primary key, value text);
"""

OVERVIEW = """<html><body>
<section id="digest"><h2>进展总览</h2><p>截至北京 10-30 晚 · 每个项目一行</p></section>
<script>
const DATA = {
  alpha: {
    verdict: "方向站得住",
    links: [["report", "页面", "说明 [不是决定]", "file:///x.html", ""]],
    decisions: [
      ["A1", "第一件要不要做？", "建议：做。"],
      ["A2", "第二件？", "已定（11-01）：做。"],
      ["A3", "服务器 10.20.5.11 上 ssh me@box 看 https://open.feishu.cn/open-apis/bot/v2/hook/abcd", "已做完（11-02）：测过了"],
    ],
    evidence: [["x", "y", 1, "弱"]]
  },
  beta: {
    decisions: [
      ["B1", "看这页 https://claude.ai/artifact/XYZ123", "等你定"]
    ]
  }
};
</script></body></html>
"""

STATUS_MD = """# alpha · 项目状态

最后检查：2026-11-02 20:46 PST。服务器 10.20.5.11 的状态来自会话记录。

## 检查记录

### 2026-11-02 20:46 PST · 三个种子出来了
内容。
### 2026-11-03 04:51 PST · 新结果（服务器 10.1.2.3 上 me@box 跑的）
内容。
### 2026-10-30 00:3x PDT（北京 10-30 15:3x）旧记录
"""

MAIN_TEX = r"""\documentclass{article}
% \input{sections/commented}
\input{macros}
\begin{document}
\input{sections/a}
\bibliography{refs}
\appendix
\end{document}
"""

MACROS_TEX = r"""% \pending marks claims that wait on experiments
\newcommand{\pending}[1]{[#1]}
"""

SECTION_A = r"""\section{Intro}
We get \pending{0.01} better.
% \pending in a comment does not count
Twice \pending{a} and \pending{b} on one line.
Third \pending{c}.
"""

REFS_BIB = """% Header: entries marked VERIFY must be checked.

% VERIFIED (arXiv)
@inproceedings{a2024,
  title = {A}
}

% VERIFY: author list
@article{b2024,
  title = {B}
}

@misc{c2024,
  title = {C}
}
"""

MAIN_LOG = "This is pdfTeX\nOutput written on main.pdf (12 pages, 1000 bytes).\n"

MAIN_AUX = "\n".join([
    r"\@writefile{toc}{\contentsline {section}{\numberline {1}Introduction}{1}{section.1}\protected@file@percent }",
    r"\@writefile{toc}{\contentsline {section}{\numberline {2}Method}{3}{section.2}\protected@file@percent }",
    r"\@writefile{toc}{\contentsline {section}{\numberline {3}Conclusion}{10}{section.3}\protected@file@percent }",
    r"\@writefile{toc}{\contentsline {section}{\numberline {A}Proofs}{11}{appendix.A}\protected@file@percent }",
]) + "\n"

LEAN_OK = """theorem t1 : True := by trivial
-- sorry in a line comment
/- sorry in a block comment /- nested sorry -/ still comment -/
def s : String := "sorry"
"""

LEAN_SORRY = """theorem t2 : 1 = 1 := by
  sorry
"""


def set_mtime(path: Path, when: datetime.datetime) -> None:
    stamp = when.timestamp()
    os.utime(path, (stamp, stamp))


def write(path: Path, text: str, when: datetime.datetime = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if when is not None:
        set_mtime(path, when)
    return path


def write_json(path: Path, data, when: datetime.datetime = None) -> Path:
    return write(path, json.dumps(data, ensure_ascii=False, indent=1), when)


def load_script(name: str):
    """按文件路径加载 portfolio/bin 下的脚本（和中台用 python3 -I 运行时一样，不依赖 sys.path）。"""
    spec = importlib.util.spec_from_file_location(f"portfolio_{name}", BIN / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeEnv:
    def __init__(self, base: Path):
        self.base = Path(base).resolve()
        self.root = self.base / "aa"
        self.wy = self.base / "wy"
        self.outside = self.base / "outside"
        self.home = self.base / "home"
        self.claude_dir = self.home / "Library" / "Application Support" / "Claude"
        self.manager = self.wy / "manager"
        self.proj = self.wy / "proj"
        self.paper = self.proj / "paper"
        self.state = self.root / "portfolio" / "state"
        self.build()

    # ---------- 搭建 ----------

    def build(self):
        old = NOW - datetime.timedelta(hours=10)
        write(self.manager / "overview.html", OVERVIEW, old)
        write(self.manager / "projects" / "alpha" / "STATUS.md", STATUS_MD, NOW - datetime.timedelta(hours=1))
        write(self.manager / "token_dump.md", f"{SECRET_MARKER}\n", old)
        write(self.manager / "README.md", "# 总看板\n\n最后更新：2026-10-21 20:30。\n\n后面写着 截至北京 10-29。\n", old)
        write(self.paper / "main.tex", MAIN_TEX, old)
        write(self.paper / "macros.tex", MACROS_TEX, old)
        write(self.paper / "sections" / "a.tex", SECTION_A, old)
        write(self.paper / "refs.bib", REFS_BIB, old)
        write(self.paper / "main.log", MAIN_LOG, NOW - datetime.timedelta(hours=9))
        write(self.paper / "main.aux", MAIN_AUX, NOW - datetime.timedelta(hours=9))
        write(self.proj / "lean" / "Proj.lean", LEAN_OK, old)
        write(self.proj / "lean" / "secret_notes.lean", LEAN_SORRY, old)          # 名字里有 secret，不能读
        write(self.proj / "lean" / ".lake" / "packages" / "Dep.lean", LEAN_SORRY, old)  # .lake 跳过
        write(self.proj / "lean2" / "Bad.lean", LEAN_SORRY, old)
        write_json(self.proj / "notes.json", {
            "competition": {"prelim_deadline": "2026-12-03", "submissions_used": 2, "submissions_max": 20,
                            "submission_window": "北京时间 10:00–18:00", "private_note": OUTSIDE_MARKER},
            "log": [{"date": "11-02", "name": "存储清理", "outcome": "done", "summary": OUTSIDE_MARKER}],
            "videos": []}, NOW - datetime.timedelta(hours=3))
        write(self.proj / "webhook.md", f"https://open.feishu.cn/open-apis/bot/v2/hook/{SECRET_MARKER}\n", old)
        write(self.outside / "STATUS.md", f"### 2026-11-03 04:00 PST · {OUTSIDE_MARKER}\n", old)
        write(self.outside / "notes.json", json.dumps({"competition": {"registered": OUTSIDE_MARKER}}), old)
        (self.proj / "escape.json").symlink_to(self.outside / "notes.json")
        notes_dir = self.claude_dir / "side-session-notes" / "local_abc"
        write(notes_dir / "pilot.md", f"{OUTSIDE_MARKER}\n", NOW - datetime.timedelta(hours=2))
        write_json(self.claude_dir / "claude-code-sessions" / "acct1" / "org1" / "scheduled-tasks.json", {
            "scheduledTasks": [
                {"id": "dash", "displayName": "看板刷新", "cronExpression": "0 17 * * *", "enabled": True,
                 "lastRunAt": "2026-11-03T01:04:57.423Z", "filePath": DESKTOP_LEAK, "cwd": DESKTOP_LEAK,
                 "permissionMode": DESKTOP_LEAK},
                {"id": "extra", "displayName": "没登记的任务", "cronExpression": "20 2,10,18 * * *", "enabled": True,
                 "lastRunAt": "2026-11-03T10:23:35Z", "filePath": DESKTOP_LEAK}],
            "recordedSkips": [DESKTOP_LEAK]})
        write_json(self.claude_dir / "claude-code-sessions" / "acct-token" / "org1" / "scheduled-tasks.json",
                   {"scheduledTasks": [{"id": "leak", "displayName": DESKTOP_LEAK, "enabled": True}]})
        write(self.root / "hub" / "secrets.local.json", json.dumps({"feishu_webhook": SECRET_MARKER}))
        self.build_hub()
        self.build_experiments()
        self.build_portfolio()

    def build_hub(self):
        path = self.root / "hub" / "state" / "hub.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.executescript(HUB_SCHEMA)
        conn.executemany("insert into tasks (id, event_id, rule, status, created_at, started_at, ended_at, summary) "
                         "values (?, ?, ?, ?, ?, ?, ?, ?)", [
                             (1, 1, "协议批准后跑实验", "failed", "2026-11-02T22:31:16", "2026-11-02T22:33:17",
                              "2026-11-03T01:55:06", "You've hit your session limit · resets 3:30am"),
                             (2, 2, "每晚关卡和审计", "done", "2026-11-03T02:00:08", "2026-11-03T02:00:08",
                              "2026-11-03T02:09:50", "4 项检查全部通过")])
        conn.executemany("insert into kv (key, value) values (?, ?)", [
            ("schedule:每晚关卡和审计", "2026-11-03T02:00:00"), ("schedule:每天扫 arXiv", "2026-11-02T07:30:00")])
        conn.commit()
        conn.close()

    def build_experiments(self):
        import hashlib
        protocol = self.root / "experiments" / "exp1" / "protocol.json"
        write_json(protocol, {"id": "exp1", "experiments": [{"id": "abl"}]})
        digest = hashlib.sha256(protocol.read_bytes()).hexdigest()
        self.protocol_sha = digest
        write_json(self.root / "experiments" / "approved_protocols.json",
                   {"protocols": [{"id": "exp1", "file": "experiments/exp1/protocol.json", "sha256": digest}]})
        write(self.root / "experiments" / "exp1" / "audit.md",
              "# 实验审计：exp1\n\n- 协议：experiments/exp1/protocol.json\n- 结论：通过\n\n## abl\n\n表格\n")
        write(self.root / "experiments" / "exp1" / "code" / "run.py", f"# {SECRET_MARKER}\n")

    def probe(self):
        return {
            "version": 1,
            "local_roots": [str(self.manager), str(self.proj)],
            "auto_agent_reads": ["hub/state/hub.db", "experiments/approved_protocols.json",
                                 "experiments/*/protocol.json", "experiments/*/audit.md"],
            "portfolio_reads": ["registry.json", "hosts.json", "automations.json",
                                "projects/*/status.json", "projects/*/evidence.jsonl"],
            "local_mtime_only": [str(self.claude_dir / "side-session-notes")],
            "desktop_tasks": {"globs": [str(self.claude_dir / "claude-code-sessions" / "*" / "*" / "scheduled-tasks.json")],
                              "fields": ["id", "displayName", "cronExpression", "enabled", "lastRunAt"]},
            "deny_names": ["secret", "token", "webhook", ".ssh", ".env", "credential"],
            "skip_dirs": [".lake", ".git", "__pycache__"],
            "limits": {"max_file_mb": 4, "max_walk_files": 4000, "max_walk_depth": 6},
            "disk": {"path": str(self.base)},
            "write_root": "portfolio/state",
            "remote": {"gpu1": {"enabled": False}},
        }

    def registry(self):
        return {
            "version": 1, "as_of": "2026-11-03T20:00:00+08:00",
            "projects": [
                {"key": "alpha", "name": "阿尔法", "short": "α", "chat_title": "α 管理会话", "kind": "paper",
                 "decisions": {"source": {"file": str(self.manager / "overview.html"), "key": "alpha", "answer_in": "α 管理会话"},
                               "extra": [{"id": "AX-1", "title": "冻结日定哪天", "answer_in": "你本人", "since": "2026-11-01"}],
                               "notes": {"A1": "按推荐"}},
                 "outputs": {"papers": []},
                 "lines": [{"id": "alpha.main", "name": "主线", "track": "research", "state": "waiting_result",
                            "blockers": [{"kind": "result", "text": "等种子"}]}],
                 "sources": [{"path": str(self.manager / "projects" / "alpha" / "STATUS.md"), "kind": "status",
                              "stale_after_h": 48, "label": "alpha STATUS"},
                             {"path": str(self.outside / "STATUS.md"), "kind": "status", "label": "白名单外的 STATUS"},
                             {"path": str(self.manager / "token_dump.md"), "kind": "doc", "label": "禁读名字"},
                             {"path": str(self.proj / "escape.json"), "kind": "doc", "label": "逃出白名单的链接"}]},
                {"key": "beta", "name": "贝塔", "short": "β", "kind": "mixed",
                 "decisions": {"source": None, "extra": [{"id": "BX-1", "title": "何时恢复", "answer_in": "β 主会话",
                                                          "since": "2026-11-02"}]},
                 "outputs": {"papers": [{"id": "beta-main", "dir": str(self.paper), "main": "main.tex", "page_limit": 8}]},
                 "lines": [{"id": "beta.A", "name": "比赛", "track": "competition", "state": "running", "blockers": []},
                           {"id": "beta.theory", "name": "理论", "track": "theory", "state": "idle",
                            "lean": {"dir": str(self.proj / "lean"), "claimed": "没有 sorry"}},
                           {"id": "beta.paused", "name": "暂停的线", "track": "research", "state": "paused",
                            "blockers": [{"kind": "gpu", "text": "没卡"}]}],
                 "sources": [{"path": str(self.proj / "notes.json"), "kind": "notes_json", "label": "notes.json"},
                             {"path": str(self.claude_dir / "side-session-notes" / "local_abc"), "kind": "notes_dir",
                              "label": "共享笔记（只看修改时间）"}]},
            ],
            "hq": {"decisions": [{"id": "HQ-1", "title": "优先级", "answer_in": "你本人", "since": "2026-11-03"}],
                   "actions": [{"id": "ACT-1", "title": "转告一句话", "urgent": True}],
                   "sources": [{"path": str(self.manager / "README.md"), "kind": "doc_asof", "label": "README", "stale_after_h": 48},
                               {"path": str(self.manager / "overview.html"), "kind": "doc_asof", "asof_after": "id=\"digest\"",
                                "label": "图谱首页", "stale_after_h": 48}]},
            "chat_rooms": [{"key": "alpha", "name": "阿尔法", "cwd": str(self.wy)}],
        }

    def build_portfolio(self):
        pf = self.root / "portfolio"
        write_json(pf / "probe.json", self.probe())
        write_json(pf / "registry.json", self.registry())
        write_json(pf / "automations.json", {"automations": [
            {"id": "desk-dash", "name": "看板刷新", "owner": "desktop", "desktop_id": "dash", "project": "beta",
             "managed": True, "cron": "0 17 * * *", "status": "active"},
            {"id": "hub-nightly", "name": "每晚关卡和审计", "owner": "hub", "rule": "每晚关卡和审计",
             "managed": True, "cron": "0 2 * * *", "status": "active"},
            # kv 表里有它的计划时刻，但任务表里一次都没有：是"还没跑过"，不是"上次 07:30 跑过"
            {"id": "hub-arxiv", "name": "每天扫 arXiv", "owner": "hub", "rule": "每天扫 arXiv",
             "managed": True, "cron": "30 7 * * *", "status": "active"},
            # 还没装的：不算下次运行时间
            {"id": "patrol", "name": "巡检服务", "owner": "patrol", "managed": True, "cron": "*/10 * * * *",
             "status": "planned"}]})
        write_json(pf / "projects" / "alpha" / "status.json", {
            "key": "alpha", "as_of": "2026-11-03T20:00:00+08:00",
            "lines": {"alpha.main": {"state": "waiting_result", "headline": "等种子"}},
            "sources_seen": {str(self.manager / "projects" / "alpha" / "STATUS.md"): "2026-11-02T20:46:00-08:00"}})
        write_json(pf / "projects" / "beta" / "status.json", {"key": "beta", "lines": {}})
        rows = [
            {"claim_id": "alpha.ea", "line": "alpha.main", "text": "审计过的结论", "class": "E-A",
             "criteria_ref": "exp1/abl",
             "verify": {"protocol_id": "exp1", "protocol_file": "experiments/exp1/protocol.json",
                        "audit_file": "experiments/exp1/audit.md", "approvals_file": "experiments/approved_protocols.json",
                        "protocol_sha256": self.protocol_sha}},
            {"claim_id": "alpha.er", "line": "alpha.main", "text": "判据先行", "class": "E-R", "import_confirmed": False},
            {"claim_id": "alpha.ex", "line": "alpha.main", "text": "既有", "class": "E-X", "negative": True},
        ]
        write(pf / "projects" / "alpha" / "evidence.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    # ---------- 运行 ----------

    def args(self, *extra, now=NOW):
        return ["--root", str(self.root), "--now", now.isoformat(timespec="seconds"), *extra]

    def collect(self, now=NOW):
        module = load_script("collect")
        code = module.main(self.args("--home", str(self.home), "--quiet", now=now))
        return code, json.loads((self.state / "snapshot.json").read_text(encoding="utf-8"))

    def alerts(self):
        path = self.state / "events" / "alerts.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def make_stale(self, hours=100):
        """让 alpha 的所有来源都变旧，触发"停摆"告警。"""
        old = NOW - datetime.timedelta(hours=hours)
        set_mtime(self.manager / "projects" / "alpha" / "STATUS.md", old)
