"""后端测试用的假项目目录：和真实项目同样的 hub.db 表结构、规则文件、收件箱、简报、实验、Lean、skill 等。

时间都以 NOW（2026-11-02 23:00:00，周一）为准，测试里把服务器的时钟固定在 NOW。
"""

import datetime
import json
import os
import sqlite3
from pathlib import Path

NOW = datetime.datetime(2026, 11, 2, 23, 0, 0)  # 周一
SECRET_MARKER = "TOWN-SECRET-MARKER-5b1e9d"
LOG_LEAK_MARKER = "LOGLEAK-7c2f0a"
OUTSIDE_MARKER = "OUTSIDE-STATIC-MARKER-31c4"
INDEX_MARKER = "INDEX-PAGE-MARKER-8e2a"

# 和 hub/hub.py 里的 SCHEMA 一样
HUB_SCHEMA = """
create table if not exists events (
  id integer primary key, source text, type text, subject text, summary text, link text,
  dedup_key text, status text, rule text, created_at text);
create table if not exists tasks (
  id integer primary key, event_id integer, rule text, status text, created_at text, started_at text,
  ended_at text, cost_usd real, summary text, notify integer, log text, session_id text,
  resolved_at text, resolved_note text);
create table if not exists decisions (
  id integer primary key, task_id integer, title text, body text, options text, status text,
  answer text, created_at text, answered_at text);
create table if not exists kv (key text primary key, value text);
"""

RULES = {
    "notify_channels": ["inbox"],
    "cost_alerts": {"per_task_usd": 20, "daily_usd": 50, "weekly_usd": 200},
    "schedules": [
        {"name": "每天扫 arXiv", "at": "07:30",
         "event": {"source": "schedule", "type": "daily.arxiv", "subject": "arxiv"}},
        {"name": "每晚关卡和审计", "at": "02:00",
         "event": {"source": "schedule", "type": "nightly.checks", "subject": "checks"}},
        {"name": "每周复盘 skill", "at": "09:00", "weekday": 1,
         "event": {"source": "schedule", "type": "weekly.retro", "subject": "skills"}},
        {"name": "周五写周报", "at": "18:00", "weekday": 5, "event": {"source": "manual", "type": "chores"}},
        {"name": "深夜整理", "at": "23:30", "event": {"source": "schedule", "type": "nightly.tidy"}},
        {"name": "补跑检查", "at": "22:00", "event": {"source": "schedule", "type": "nightly.checks"}},
        {"name": "坏时间", "at": "25:99", "event": {"source": "schedule", "type": "broken"}},
    ],
    "watch": [
        {"file": "lean/approved.json", "list_key": "statements", "source": "lean", "type": "statement.approved"},
        {"file": "experiments/approved_protocols.json", "list_key": "protocols", "source": "experiment",
         "type": "protocol.approved"},
        {"file": "missing/file.json", "list_key": "items", "source": "x", "type": "y"},
        {"file": "hub/secrets.local.json", "list_key": "items", "source": "x", "type": "secret.watch"},
    ],
    "rules": [
        {"name": "每晚关卡和审计", "when": {"source": "schedule", "types": ["nightly.checks"]}, "kind": "checks",
         "approval": "auto", "notify": "on_failure", "timeout_min": 60},
        {"name": "每天扫 arXiv", "when": {"source": "schedule", "types": ["daily.arxiv"]}, "kind": "claude",
         "model": "opus", "effort": "max", "ultracode": True, "skill": "lit-scan", "task": "扫 arXiv",
         "requires": "research/briefs/*.md", "access": "report", "approval": "auto", "notify": "needed",
         "budget_usd": None, "timeout_min": 40},
        {"name": "陈述批准后开始证明", "when": {"source": "lean", "types": ["statement.approved"]},
         "kind": "claude", "model": "opus", "effort": "max", "ultracode": True, "skill": "lean-prove",
         "task": "证明", "access": "prove", "approval": "ask", "notify": "always", "budget_usd": None,
         "timeout_min": 180},
        {"name": "协议批准后跑实验", "when": {"source": "experiment", "types": ["protocol.approved"]},
         "kind": "claude", "model": "opus", "effort": "max", "ultracode": True, "skill": "run-experiment",
         "task": "跑实验", "access": "experiment", "approval": "ask", "notify": "always", "budget_usd": None,
         "timeout_min": 600},
        {"name": "每周复盘 skill", "when": {"source": "schedule", "types": ["weekly.retro"]}, "kind": "claude",
         "model": "opus", "effort": "max", "ultracode": True, "skill": "skill-retro", "task": "复盘",
         "requires": "research/briefs/*.md", "access": "skills", "approval": "auto", "notify": "always",
         "budget_usd": None, "timeout_min": 60},
        {"name": "每日杂务", "when": {"source": "manual", "types": ["chores"]}, "kind": "claude", "task": "整理"},
        {"name": "备用检查", "when": {"source": "schedule", "types": ["nightly.checks"]}, "kind": "checks"},
        {"name": "每天扫 arXiv", "when": {"source": "schedule", "types": ["daily.arxiv"]}, "kind": "checks"},
        "不是对象的规则",
        {"when": {"source": "x", "types": ["y"]}},
    ],
}

TRIGGERS = {"每晚关卡和审计": ("schedule", "nightly.checks"), "每天扫 arXiv": ("schedule", "daily.arxiv"),
            "陈述批准后开始证明": ("lean", "statement.approved"),
            "协议批准后跑实验": ("experiment", "protocol.approved"), "每周复盘 skill": ("schedule", "weekly.retro"),
            "每日杂务": ("manual", "chores"), "旧规则": ("manual", "old")}

# (id, event_id, rule, status, created_at, started_at, ended_at, cost_usd, summary)
TASKS = [
    (1, 1, "每天扫 arXiv", "skipped", "2026-11-02T07:30:25", None, None, None, "还没有 research/briefs/*.md，跳过"),
    (2, 2, "陈述批准后开始证明", "rejected", "2026-11-02T10:00:00", None, None, None, None),
    (3, 3, "每晚关卡和审计", "done", "2026-11-02T02:00:20", "2026-11-02T02:00:30", "2026-11-02T02:03:30", None,
     "3 项检查全部通过"),
    (4, 4, "协议批准后跑实验", "failed", "2026-10-31T10:00:00", "2026-10-31T10:00:05", "2026-10-31T12:00:00", 2.5,
     "实验中途失败"),
    (5, 5, "协议批准后跑实验", "running", "2026-11-02T22:50:00", "2026-11-02T22:53:00", None, None, None),
    (6, 6, "陈述批准后开始证明", "pending_approval", "2026-11-02T22:40:00", None, None, None, None),
    (7, 7, "每晚关卡和审计", "queued", "2026-11-02T22:59:00", None, None, None, None),
    (8, 8, "每天扫 arXiv", "done", "2026-11-02T20:00:00", "2026-11-02T20:00:10", "2026-11-02T21:00:00", 1.25,
     "扫到 2 篇相关论文"),
    (9, 9, "每周复盘 skill", "done", "2026-10-10T07:00:00", "2026-10-10T07:00:10", "2026-10-10T08:00:00", 4.0,
     "复盘完成"),
    (10, 10, "每天扫 arXiv", "done", "2026-09-20T07:00:00", "2026-09-20T07:00:10", "2026-09-20T08:00:00", 8.0,
     "很久以前的任务"),
    (11, 11, "每晚关卡和审计", "done", "2026-11-02T22:20:00", "2026-11-02T22:20:10", "2026-11-02T22:30:00", 0.0,
     "没花钱的任务"),
    (12, 12, "旧规则", "done", "2026-11-01T12:00:00", "2026-11-01T12:00:01", "2026-11-01T12:05:00", None,
     "规则已经删掉了"),
    (13, 13, "每日杂务", "done", "2026-11-02T22:00:00", "2026-11-02T22:00:05", "2026-11-02T22:00:45", None,
     f"推送地址 https://open.feishu.cn/open-apis/bot/v2/hook/{LOG_LEAK_MARKER} 写进了摘要"),
    # 中台重启时还在跑、结果不确定（hub/patches/r2-no-stuck-tasks.patch）：没有结束时间，也还没补记。
    # 编号跳过 14、15：事件表里这两个编号已经给了下面两个单独的事件
    (16, 16, "协议批准后跑实验", "unknown", "2026-11-01T08:00:00", "2026-11-01T08:00:05", None, None,
     "中台重启时这个任务还在跑，结果不确定，没有自动重跑。\n日志：没有留下\n"
     "确认要重跑时手动重发事件：python3 hub/hub.py emit experiment protocol.approved subject-16"),
]

EVENTS = [(t[0], *TRIGGERS[t[2]], f"subject-{t[0]}", f"事件 {t[0]}", "", f"key-{t[0]}", "routed", t[2], t[4])
          for t in TASKS] + [
    (14, "manual", "chores", "x", "刚到的事件", "", "key-14", "new", None, "2026-11-02T22:59:50"),
    (15, "nobody", "nothing", "y", "没有规则接手", "", "key-15", "unmatched", None, "2026-11-02T22:10:00"),
]

# (id, task_id, title, body, options, status, answer, created_at, answered_at)
DECISIONS = [
    (1, 2, "要执行「陈述批准后开始证明」吗？", "正文", '["同意", "拒绝"]', "answered", "拒绝",
     "2026-11-02T10:00:00", "2026-11-02T10:05:00"),
    (2, 5, "要执行「协议批准后跑实验」吗？", "正文", '["同意", "拒绝"]', "answered", "同意",
     "2026-11-02T22:50:00", "2026-11-02T22:52:00"),
    (3, 6, "要执行「陈述批准后开始证明」吗？", "正文", '["同意", "拒绝"]', "open", None, "2026-11-02T22:40:00", None),
    (4, None, "格式坏掉的卡片", "", "not json", "open", None, "2026-11-02T22:41:00", None),
]

KV = {
    "schedule:每天扫 arXiv": "2026-11-02T07:30:00",
    "schedule:每晚关卡和审计": "2026-11-02T02:00:00",
    "schedule:每周复盘 skill": "2026-11-02T09:00:00",
    "schedule:周五写周报": "2026-10-30T18:00:00",
    "schedule:补跑检查": "2026-11-01T22:00:00",
    "watch:/somewhere/lean/approved.json": "{}",
    "cost_alert:daily_usd": "2026-11-01T00:00:00",
}


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path: Path, data) -> Path:
    return write(path, json.dumps(data, ensure_ascii=False, indent=1))


# 失败后用 hub.py resolve 补记过"已收尾"的任务：编号 -> (收尾时间, 说明)
RESOLUTIONS = {4: ("2026-11-01T09:00:00", "补跑后已收尾")}


def create_hub_db(path: Path, tasks=TASKS, events=EVENTS, decisions=DECISIONS, kv=KV, resolutions=RESOLUTIONS) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(HUB_SCHEMA)
    conn.executemany("insert into events (id, source, type, subject, summary, link, dedup_key, status, rule, "
                     "created_at) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", events)
    conn.executemany("insert into tasks (id, event_id, rule, status, created_at, started_at, ended_at, cost_usd, "
                     "summary) values (?, ?, ?, ?, ?, ?, ?, ?, ?)", tasks)
    conn.executemany("update tasks set resolved_at = ?, resolved_note = ? where id = ?",
                     [(at, note, ident) for ident, (at, note) in resolutions.items()])
    conn.executemany("insert into decisions (id, task_id, title, body, options, status, answer, created_at, "
                     "answered_at) values (?, ?, ?, ?, ?, ?, ?, ?, ?)", decisions)
    conn.executemany("insert into kv (key, value) values (?, ?)", list(kv.items()))
    conn.commit()
    conn.close()
    return path


def hub_log_lines() -> list:
    lines = [f"2026-11-02 22:{i:02d}:00 第 {i} 行日志" for i in range(44)]
    lines += [
        "Traceback (most recent call last):",
        f"2026-11-02 22:59:57 飞书推送失败：https://open.feishu.cn/open-apis/bot/v2/hook/{LOG_LEAK_MARKER}",
        f"2026-11-02 22:59:58 读到配置 feishu_secret={LOG_LEAK_MARKER}xyz",
        "",
        "2026-11-02 22:59:59 最后一行",
    ]
    return lines


def ledger_line(kind: str, status: str, **extra) -> str:
    record = {"arm": "a", "experiment": "e", "kind": kind, "status": status, "metrics": {"x": 1}, **extra}
    return json.dumps(record, ensure_ascii=False)


def build_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    write_json(root / "hub" / "rules.json", RULES)
    write(root / "hub" / "hub.py", "# 假的中台\nTICK_SECONDS = 45\n")
    write_json(root / "hub" / "secrets.local.json",
               {"feishu_webhook": f"https://open.feishu.cn/open-apis/bot/v2/hook/{SECRET_MARKER}",
                "feishu_secret": SECRET_MARKER, "items": [{"id": SECRET_MARKER}]})
    create_hub_db(root / "hub" / "state" / "hub.db")
    write(root / "hub" / "state" / "hub.log", "\n".join(hub_log_lines()) + "\n")

    inbox = root / "inbox"
    for i in range(23):
        stamp = datetime.datetime(2026, 11, 1) + datetime.timedelta(hours=i)
        write(inbox / f"{stamp:%Y%m%d-%H%M%S}-{i:06x}.md", f"# 通知 {i}\n\n正文 {i}\n")
    write(inbox / "note.md", "# 随手记\n")
    write(inbox / f"20261102-120000-secret-note.md", f"# {SECRET_MARKER}\n")
    write(inbox / "20261102-110000-notes.txt", "不是 md\n")
    (inbox / "20261102-100000-dir.md").mkdir()
    os.symlink("../hub/secrets.local.json", inbox / "20261102-235959-link.md")

    briefs = root / "research" / "briefs"
    write(briefs / "2026-11-01-alpha.md", "# 研究简报：阿尔法项目\n\n- 编号：RB-1\n- 状态：已批准\n- 创建日期：2026-11-01\n")
    write(briefs / "2026-11-02-beta.md",
          "# 研究简报：贝塔项目\n- 状态：草稿（草稿 / 已批准 / 进行中 / 已结题 / 已放弃）\n- 创建日期：\n")
    write(briefs / "gamma.md", "# 只有标题\n正文\n")
    write(briefs / "secret-brief.md", f"# 研究简报：{SECRET_MARKER}\n")

    experiments = root / "experiments"
    write_json(experiments / "approved_protocols.json", {"protocols": [
        {"id": "demo-gd-rate", "approved_at": "2026-11-02"},
        {"id": "demo-exp-repro", "approved_at": "2026-11-02"}]})
    arms9 = [{"name": f"arm{i}"} for i in range(9)]
    write_json(experiments / "demo-gd-rate" / "protocol.json", {
        "id": "demo-gd-rate", "title": "示例实验",
        "experiments": [{"id": "rate", "seeds": [0, 1, 2, 3, 4], "arms": arms9}]})
    write(experiments / "demo-gd-rate" / "runs.jsonl", "\n".join(ledger_line("final", "success") for _ in range(45)) + "\n")
    write(experiments / "demo-gd-rate" / "audit.md", "# 实验审计\n\n- 结论：通过\n")
    write_json(experiments / "demo-exp-repro" / "protocol.json", {
        "id": "demo-exp-repro", "title": "复现对照实验",
        "experiments": [{"id": "ablation", "seeds": [0, 1, 2, 3, 4], "arms": arms9},
                        {"id": "swap", "seeds": [0, 1, 2, 3, 4], "arms": arms9[:2]}]})
    lines = [ledger_line("explore", "success") for _ in range(9)] + [ledger_line("explore", "failed")]
    lines += [ledger_line("final", "interrupted"), "not json", ledger_line("weird", "success"), "",
              json.dumps(["a", "list"])]
    write(experiments / "demo-exp-repro" / "runs-gpu1.jsonl", "\n".join(lines) + "\n")
    write(experiments / "demo-exp-repro" / "runs-local.jsonl",
          ledger_line("tune", "success") + "\n" + ledger_line("tune", "success") + "\n")
    write(experiments / "demo-exp-repro" / "notes-runs.jsonl", ledger_line("final", "success") + "\n")
    write_json(experiments / "unapproved-exp" / "protocol.json",
               {"id": "unapproved-exp", "title": "没批准的实验", "experiments": [{"seeds": [0, 1]}]})
    write(experiments / "unapproved-exp" / "audit.md", "# 实验审计\n\n- 结论：未通过\n")
    write(experiments / "broken-exp" / "protocol.json", "{not json")
    write(experiments / "broken-exp" / "audit.md", "随便写点\n")
    write(experiments / "no-protocol" / "notes.txt", "没有协议\n")
    write_json(experiments / ".hidden-exp" / "protocol.json", {"id": "hidden"})

    write_json(root / "lean" / "approved.json",
               {"statements": [{"id": "demo-gd-contracts"}, {"id": "second-statement"}, {"no_id": 1}, "junk"]})

    for name in ("research-intake", "lit-scan", "lean-prove"):
        write(root / ".claude" / "skills" / name / "SKILL.md", f"---\nname: {name}\n---\n")
    write(root / ".claude" / "skills" / "no-skill-md" / "README.md", "没有 SKILL.md\n")
    write(root / ".claude" / "skills" / ".hidden" / "SKILL.md", "隐藏\n")
    for name in ("statement-reviewer.md", "mock-reviewer.md", "notes.txt", ".hidden.md"):
        write(root / ".claude" / "agents" / name, "agent\n")
    write(root / "docs" / "skills-changelog.md",
          "# 变更记录\n\n| 日期 | 对象 |\n|---|---|\n| 2026-11-01 | a |\n| 2026-11-02 | b |\n| 2026-11-02 | c |\n"
          "| 2025-01-01 | d |\n| 1999-01-01 | 很老 |\n")
    return root


def build_static(base: Path, project_root: Path) -> Path:
    """static 目录，外加一个在它外面的文件和两个指到外面的符号链接。"""
    static = base / "static"
    write(static / "index.html", f"<!doctype html><title>小镇</title><p>{INDEX_MARKER}</p>\n")
    write(static / "app.js", "export const answer = 42;\n")
    write(static / "style.css", "body { margin: 0; }\n")
    write(static / "sub" / "deep.css", "p { color: red; }\n")
    write(static / "data.json", '{"ok": true}\n')
    write(static / "pic.svg", '<svg xmlns="http://www.w3.org/2000/svg"></svg>\n')
    write(static / ".hidden.js", "hidden\n")
    write(static / "secret.js", f"// {SECRET_MARKER}\n")
    write(base / "outside.txt", f"{OUTSIDE_MARKER}\n")
    os.symlink("../outside.txt", static / "escape.txt")
    os.symlink(str(project_root / "hub" / "secrets.local.json"), static / "leak.json")
    return static


def write_tool(path: Path, text: str) -> Path:
    write(path, text)
    path.chmod(0o755)
    return path


def fake_launchctl(folder: Path, mode: str = "pid") -> Path:
    """假的 launchctl：按 launchctl.mode 文件输出；每次被调用往 launchctl.calls 里记一行。"""
    write(folder / "launchctl.mode", mode)
    return write_tool(folder / "launchctl", r"""#!/bin/sh
dir=$(dirname "$0")
echo call >> "$dir/launchctl.calls"
mode=$(cat "$dir/launchctl.mode" 2>/dev/null || echo pid)
case "$mode" in
  pid) printf '{\n\t"Label" = "com.autoagent.hub";\n\t"LastExitStatus" = 0;\n\t"PID" = 4242;\n};\n' ;;
  nopid) printf '{\n\t"Label" = "com.autoagent.hub";\n\t"LastExitStatus" = 15;\n};\n' ;;
  missing) echo 'Could not find service "com.autoagent.hub" in domain for port' >&2; exit 113 ;;
  *) echo "launchctl broke" >&2; exit 1 ;;
esac
""")


SSH_OUTPUT = """Welcome to the server (this banner line should be ignored)
##GPU
NVIDIA GPU (Test), 34956, 49140, 96
##APPS
563664, 8036
563700, 12000
600001, 3500
600002, [N/A]
600003, 1720
##PS
 563664 /home/u/miniconda3/envs/neighbor/bin/python shared_eval_server.py --port 8000
 563700 python -m neighbor.training.train --cfg x
 600001 python /data/your-user/your-project/experiments/x/code/run_eval.py --seed 1
 600003 python final.py --worker 0
##CWD
563664 /home/u/neighbor
563700
600001 /data/your-user/your-project
600003 /data/your-user/your-project/experiments/demo-exp-repro/code
##LEDGER
12
##JOBS
1762149000 smoke-1.log
1762148990 smoke-1.pid
1762148000 pf-src2-1.log
- weird name.log
##END
"""


def fake_ssh(folder: Path, mode: str = "ok", output: str = SSH_OUTPUT) -> Path:
    """假的 ssh：参数用 NUL 分隔记进 ssh.args；按 ssh.mode 输出、报错或者卡住。"""
    write(folder / "ssh.mode", mode)
    write(folder / "ssh.out", output)
    return write_tool(folder / "ssh", r"""#!/bin/sh
dir=$(dirname "$0")
for a in "$@"; do printf '%s\0' "$a"; done > "$dir/ssh.args"
echo call >> "$dir/ssh.calls"
mode=$(cat "$dir/ssh.mode" 2>/dev/null || echo ok)
case "$mode" in
  ok) cat "$dir/ssh.out" ;;
  fail) echo "ssh: connect to host gpu1 port 22: Connection refused" >&2; exit 255 ;;
  slow) exec sleep 5 ;;
  partial) printf '##GPU\nNVIDIA GPU (Test), 1, 2, 3\n' ;;
esac
""")


def build_big_project(root: Path, tasks: int = 5000, ledger_lines: int = 20000, inbox_files: int = 400) -> Path:
    """性能测试用：很多任务、很长的账本、很多通知。"""
    build_project(root)
    db = root / "hub" / "state" / "hub.db"
    conn = sqlite3.connect(db)
    statuses = ["done", "failed", "skipped", "rejected", "done", "done"]
    rules = ["每晚关卡和审计", "每天扫 arXiv", "协议批准后跑实验", "每周复盘 skill"]
    rows, events = [], []
    for i in range(100, 100 + tasks):
        when = NOW - datetime.timedelta(minutes=i)
        stamp = when.isoformat(timespec="seconds")
        rows.append((i, i, rules[i % 4], statuses[i % 6], stamp, stamp, stamp, round((i % 7) * 0.31, 2), f"任务 {i}"))
        events.append((i, "schedule", "daily.arxiv", f"s{i}", "x", "", f"k{i}", "routed", rules[i % 4], stamp))
    conn.executemany("insert into tasks (id, event_id, rule, status, created_at, started_at, ended_at, cost_usd, "
                     "summary) values (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.executemany("insert into events (id, source, type, subject, summary, link, dedup_key, status, rule, "
                     "created_at) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", events)
    conn.commit()
    conn.close()
    kinds = [("final", "success"), ("explore", "success"), ("tune", "failed"), ("final", "interrupted")]
    big = "\n".join(ledger_line(*kinds[i % 4], config={"seed": i, "pad": "x" * 200}) for i in range(ledger_lines))
    write(root / "experiments" / "demo-exp-repro" / "runs-big.jsonl", big + "\n")
    for i in range(inbox_files):
        stamp = datetime.datetime(2026, 10, 1) + datetime.timedelta(minutes=37 * i)
        write(root / "inbox" / f"{stamp:%Y%m%d-%H%M%S}-b{i:05x}.md", f"# 批量通知 {i}\n\n{'正文' * 50}\n")
    return root
