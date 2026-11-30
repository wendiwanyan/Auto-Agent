#!/usr/bin/env python3
"""Auto-Agent 自动化中台：收事件，按规则派任务，需要你拍板时推卡片。

全部跑在本机：
- 事件来源：定时（rules.json 的 schedules）、批准记录的变化（watch）、命令行 emit
- 每个事件按 rules.json 匹配第一条符合的规则（when 里写了 subjects 的，事件对象还要匹配其中一个通配模式），生成任务。approval 为 ask 的任务先推决策卡片，等你回复
- 任务分两种：checks 直接运行检查脚本，不调用模型；claude 用 claude -p 无人值守运行，
  只给规则 access 里列出的工具，并有花费和时间上限
- 结果按规则的 notify 推送：飞书机器人（在 hub/secrets.local.json 里配置）、macOS 通知、inbox/ 收件箱
- rules.json 写坏时沿用上一份能用的规则（存在 hub/state/rules.lastgood.json），只警告一次：
  模型任务先挂起不起，零花费的检查和通知照旧；改好以后自动恢复

用法（在项目根目录）：
  python3 hub/hub.py install                 装成登录后自动运行的后台服务（launchd）
  python3 hub/hub.py uninstall               停掉并卸载后台服务
  python3 hub/hub.py status                  最近的事件、任务和等你回复的卡片
  python3 hub/hub.py inbox                   列出等你回复的决策卡片和结果不确定的任务
  python3 hub/hub.py costs                   最近的花费
  python3 hub/hub.py decide <编号> <选项>     回复决策卡片（必须在终端里由你本人运行）
  python3 hub/hub.py resolve <编号> <说明>    给失败或结果不确定的任务补记"已收尾"，原记录本身不改（必须在终端里由你本人运行）
  python3 hub/hub.py emit <来源> <类型> <对象> [--summary 摘要]   手动发一个事件
  python3 hub/hub.py test-notify             发一条测试通知
  python3 hub/hub.py run                     前台常驻运行（后台服务用的就是它）
  python3 hub/hub.py once                    只处理一轮，测试用

任务不会一直停在"运行中"：派任务时出了异常记为失败并通知；中台重启时还在跑的任务记为 unknown（结果不确定），
附上报告、日志和补跑命令，绝不自动重跑，你看过以后用 resolve 补记。
"""

import argparse
import base64
import datetime
import fcntl
import fnmatch
import glob
import hashlib
import hmac
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import zoneinfo
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HUB = ROOT / "hub"
STATE = Path(os.environ.get("HUB_STATE_DIR", HUB / "state"))
RULES = Path(os.environ.get("HUB_RULES", HUB / "rules.json"))
LAST_GOOD = STATE / "rules.lastgood.json"  # 上一份校验通过的 rules.json：写坏时沿用它
SECRETS = Path(os.environ.get("HUB_SECRETS", HUB / "secrets.local.json"))
INBOX = Path(os.environ.get("HUB_INBOX", ROOT / "inbox"))
CLAUDE = os.environ.get("HUB_CLAUDE") or shutil.which("claude") or "/opt/homebrew/bin/claude"
LABEL = "com.autoagent.hub"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
SEARCH_PATH = [Path.home() / ".local" / "bin", Path.home() / ".elan" / "bin", Path.home() / "bin",
               Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin"),
               Path("/usr/sbin"), Path("/sbin")]
TICK_SECONDS = 30
# 还没处理完的任务状态：同一事件的新事件会被当成重复丢掉。unknown（中台重启时还在跑、结果不确定）故意不算，
# 不然这个事件永远发不出去
OPEN_TASK_STATES = ("pending_approval", "queued", "running")
DAILY_CLAUDE_TASKS = 8  # 每天（本机时间 0 点起）最多起几个模型任务；rules.json 的 limits.claude_tasks_per_day 可以改
KILL_GRACE_SECONDS = 10     # 停任务时先发 SIGTERM，等这么久还有没退的再 SIGKILL
EXIT_GRACE_SECONDS = 3      # 中台自己被停掉时只等这么久：launchctl kickstart -k 发 SIGTERM 以后约 5 秒就强杀中台（实测）
RESULT_LINGER_SECONDS = 30  # claude 给出最终结果以后还不退出（它会一直等自己起的后台进程），最多再等这么久
WATCH_SECONDS = 300         # 每隔这么久跑一次 hub/watch_runs.py（盯进度：只读 ssh，不调用模型）
WATCH_LIMIT_SECONDS = 180   # 它最多跑这么久，不能把这一轮卡住
TOKEN_KEYS = (("input_tokens", "输入"), ("output_tokens", "输出"), ("cache_creation_input_tokens", "缓存写入"),
              ("cache_read_input_tokens", "缓存读取"))
SCHEMA = """
create table if not exists events (
  id integer primary key, source text, type text, subject text, summary text, link text,
  dedup_key text, status text, rule text, created_at text);
create table if not exists tasks (
  id integer primary key, event_id integer, rule text, status text, created_at text, started_at text,
  ended_at text, cost_usd real, summary text, notify integer, log text, session_id text,
  resolved_at text, resolved_note text, cost_status text, usage text);
create table if not exists decisions (
  id integer primary key, task_id integer, title text, body text, options text, status text,
  answer text, created_at text, answered_at text);
create table if not exists kv (key text primary key, value text);
"""


@dataclass
class Result:
    ok: bool
    summary: str
    notify: bool = False
    cost: float = None
    log: str = None
    session: str = None
    title: str = None
    limit_until: str = None  # 撞到会话额度时，预计恢复的本机时间
    # 模型任务的花费从哪来：reported（claude 最终结果里报的）、unknown（没拿到最终结果，cost 留空）；检查任务不填。
    # estimated 留给以后按 token 数估算，这一版不估
    cost_status: str = None
    usage: dict = None  # 日志里逐条消息加起来的 token 数
    limit_kind: str = None  # five_hour / seven_day*；未知时不猜成模型专属额度
    usage_window: dict = None  # 五小时账户窗口的已观察高水位；不是 token 总量


def log(message: str) -> None:
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {message}", flush=True)


def stamp() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    STATE.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(STATE / "hub.db", timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    columns = {row["name"] for row in conn.execute("pragma table_info(tasks)")}
    for column in ("resolved_at", "resolved_note", "cost_status", "usage"):  # 旧数据库补上后来加的列
        if column not in columns:
            conn.execute(f"alter table tasks add column {column} text")
    if "cost_status" not in columns:  # 旧数据库补上花费的来历
        # 记了花费的都来自 claude 的最终结果；没记花费、日志路径是 .json 的，是超时或出错的模型任务
        # （以前的代码超时也照样记下这个路径）。检查任务（.log）和没跑起来的任务（没有日志）留空
        conn.execute("update tasks set cost_status = 'reported' where cost_usd is not null")
        conn.execute("update tasks set cost_status = 'unknown' where cost_usd is null and log like '%.json'")
        conn.commit()
    return conn


def model_provider():
    path = ROOT / "autopilot" / "policy.json"
    if not path.is_file():
        return "claude"
    return (json.loads(path.read_text()).get("defaults") or {}).get("provider", "claude")


def quota_key(key):
    scoped = key in ("hold_until", "hold_reason", "usage:last_window", "claude:usage_window") or key.startswith(("primary_out_", "claude_limit_"))
    provider = model_provider()
    return f"provider:{provider}:{key}" if scoped and provider != "claude" else key


def kv_get(conn, key):
    key = quota_key(key)
    row = conn.execute("select value from kv where key = ?", (key,)).fetchone()
    return row["value"] if row else None


def kv_set(conn, key, value) -> None:
    key = quota_key(key)
    conn.execute("insert into kv (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
                 (key, value))
    conn.commit()


# rules.json 顶层各项应有的类型；rules 必须有，其他的可以不写
RULES_TYPES = {"rules": list, "schedules": list, "watch": list, "access": dict, "notify_channels": list,
               "limits": dict, "cost_alerts": dict}
_last_good = {}  # 上一份校验通过的规则：{"sha256": 原文的哈希, "saved_at": 存下的时间, "rules": 规则}


def rules_problem(rules) -> str:
    """rules.json 的基本校验：最外层是对象，有 rules，顶层各项类型对。没问题时返回空字符串。
    只防"写坏了"（少个逗号、patch 写到一半、类型不对），字段名写错这类问题这里不管。"""
    if not isinstance(rules, dict):
        return "最外层应该是一个 JSON 对象"
    if "rules" not in rules:
        return "缺少 rules"
    for key, kind in RULES_TYPES.items():
        if key in rules and not isinstance(rules[key], kind):
            return f"{key} 应该是{'列表' if kind is list else '对象'}"
    for key in ("rules", "schedules", "watch"):
        if not all(isinstance(item, dict) for item in rules.get(key, [])):
            return f"{key} 里的每一项都应该是对象"
    if not all(isinstance(item, dict) for item in rules.get("access", {}).values()):
        return "access 里的每一项都应该是对象"
    if not all(isinstance(name, str) for name in rules.get("notify_channels", [])):
        return "notify_channels 里的每一项都应该是字符串"
    return ""


def read_last_good() -> dict:
    """state/rules.lastgood.json 里存的上一份能用的规则。没有、读不了或者校验不过时返回空字典。"""
    try:
        saved = json.loads(LAST_GOOD.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict) or not isinstance(saved.get("sha256"), str) or rules_problem(saved.get("rules")):
        return {}
    return saved


def save_last_good() -> None:
    """把内存里这份能用的规则存进 state/rules.lastgood.json：先写临时文件再改名。存不了只记日志。"""
    saved = read_last_good()
    if saved.get("sha256") == _last_good["sha256"]:  # 已经存过这一份：沿用当时的时间，不重写
        _last_good["saved_at"] = saved.get("saved_at")
        return
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        tmp = LAST_GOOD.with_name(f"{LAST_GOOD.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(_last_good, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, LAST_GOOD)
    except OSError as exc:
        log(f"存不了上一份能用的规则：{exc}")


def load_rules():
    """读 rules.json，返回 (规则, 错误说明)。
    读得了、校验也过了：错误说明是 None，顺手记下这一份（内存里和 state/rules.lastgood.json）。
    读不了、不是合法 JSON 或者校验不过：沿用上一份能用的（先看内存，再看 state/rules.lastgood.json）；
    一份都没有时规则是 None。"""
    try:
        raw = RULES.read_bytes()
        rules = json.loads(raw.decode("utf-8"))
        problem = rules_problem(rules)
    except (OSError, ValueError) as exc:  # 不是合法 JSON、不是 UTF-8 都算 ValueError
        problem = str(exc) or type(exc).__name__
    if problem:
        if not _last_good:
            _last_good.update(read_last_good())
        return _last_good.get("rules"), problem
    digest = hashlib.sha256(raw).hexdigest()
    if _last_good.get("sha256") != digest:
        _last_good.clear()
        _last_good.update(sha256=digest, saved_at=stamp(), rules=rules)
        save_last_good()
    return rules, None


def child_env() -> dict:
    """子进程的环境：补全 PATH。在 Claude Code 会话里测试时，去掉会话注入的变量，和后台服务的环境保持一致。"""
    env = dict(os.environ)
    if "CLAUDECODE" in env:
        env = {k: v for k, v in env.items() if not k.startswith("CLAUDE") and k != "ANTHROPIC_BASE_URL"}
    env["PATH"] = os.pathsep.join([str(p) for p in SEARCH_PATH] + [env.get("PATH", "")])
    return env


# ---------- 事件 ----------

def emit(conn, source: str, kind: str, subject: str, summary: str = "", link: str = ""):
    """记下一个事件。同一事件还没处理完时，重复的事件直接忽略。"""
    key = f"{source}:{kind}:{subject}"
    duplicate = conn.execute(
        "select e.id from events e left join tasks t on t.event_id = e.id "
        "where e.dedup_key = ? and (e.status = 'new' or t.status in (?, ?, ?))", (key, *OPEN_TASK_STATES)).fetchone()
    if duplicate:
        log(f"忽略重复事件 {key}：同一事件 #{duplicate['id']} 还没处理完")
        return None
    cur = conn.execute("insert into events (source, type, subject, summary, link, dedup_key, status, created_at) "
                       "values (?, ?, ?, ?, ?, ?, 'new', ?)", (source, kind, subject, summary, link, key, stamp()))
    conn.commit()
    log(f"事件 #{cur.lastrowid}：{key}")
    return cur.lastrowid


def last_slot(schedule: dict, now: datetime.datetime) -> datetime.datetime:
    """不晚于 now 的最近一个计划时间。weekday 用 ISO 编号，1 是周一。"""
    hour, minute = map(int, schedule["at"].split(":"))
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if "weekday" in schedule:
        slot -= datetime.timedelta(days=(slot.isoweekday() - schedule["weekday"]) % 7)
        if slot > now:
            slot -= datetime.timedelta(days=7)
    elif slot > now:
        slot -= datetime.timedelta(days=1)
    return slot


def fire_schedules(conn, rules: dict, now: datetime.datetime = None) -> None:
    """到点的定时任务发出事件。电脑睡眠错过的只补一次；第一次启动只记下时间，不补跑。"""
    now = now or datetime.datetime.now()
    for schedule in rules.get("schedules", []):
        key = f"schedule:{schedule['name']}"
        slot = last_slot(schedule, now)
        last = kv_get(conn, key)
        if last is not None and datetime.datetime.fromisoformat(last) < slot:
            event = schedule["event"]
            emit(conn, event["source"], event["type"], f"{event.get('subject', schedule['name'])}@{slot:%Y-%m-%d}",
                 summary=f"定时任务：{schedule['name']}")
        if last is None or datetime.datetime.fromisoformat(last) < slot:
            kv_set(conn, key, slot.isoformat())


def warn_once(conn, key: str, error: str, title: str, body: str) -> None:
    """同一个错误只警告一次：错误说明的 sha256 记在 kv 里，说明变了才再发，重启中台也不重发。"""
    digest = hashlib.sha256(error.encode("utf-8")).hexdigest()
    if kv_get(conn, key) != digest:
        kv_set(conn, key, digest)
        log(f"{title}：{error}")
        notify(title, body, "warning")


def clear_warning(conn, key: str) -> bool:
    """错误好了：清掉 warn_once 的记录，以后再出错还会警告。返回之前是不是在出错。"""
    if kv_get(conn, key) is None:
        return False
    conn.execute("delete from kv where key = ?", (key,))
    conn.commit()
    return True


def watched_entries(path: Path, list_key: str, previous) -> dict:
    """监视文件里每个条目的编号和内容哈希。读不了、不是合法 JSON 或者形状不对时抛异常。
    文件不存在时：还没记下过条目就当作空的（以后建出来，里面的条目照常算新批准的）；
    记下过条目就算出错，免得文件回来时旧条目全被当成新批准的。"""
    if not path.is_file():
        if previous in (None, "{}"):
            return {}
        raise FileNotFoundError(f"文件不见了：{path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get(list_key, []) if isinstance(data, dict) else None
    if not isinstance(entries, list) or not all(isinstance(e, dict) and isinstance(e.get("id"), str) for e in entries):
        raise ValueError(f"{list_key} 应该是条目列表，每个条目都要有字符串的 id")
    return {e["id"]: hashlib.sha256(json.dumps(e, sort_keys=True).encode("utf-8")).hexdigest() for e in entries}


def scan_watches(conn, rules: dict) -> None:
    """批准记录里新增或改动的条目发出事件。第一次扫描只记下现状。
    文件读不了、不是合法 JSON 或者形状不对时，这一轮跳过它，记下的状态不动；同一个错误只警告一次。"""
    for watch in rules.get("watch", []):
        path = Path(watch["file"]) if Path(watch["file"]).is_absolute() else ROOT / watch["file"]
        key = f"watch:{path}"
        previous = kv_get(conn, key)
        try:
            current = watched_entries(path, watch["list_key"], previous)
        except (OSError, ValueError) as exc:
            warn_once(conn, f"warned:{key}", str(exc), f"监视的文件读不了：{watch['file']}",
                      f"{exc}\n这一轮先跳过它，记下的状态不动；修好以后照常比对，不会把旧条目当成新批准的。")
            continue
        if clear_warning(conn, f"warned:{key}"):
            log(f"监视的文件恢复了：{watch['file']}")
        if previous is not None:
            before = json.loads(previous)
            for entry_id, digest in current.items():
                if before.get(entry_id) != digest:
                    emit(conn, watch["source"], watch["type"], entry_id,
                         summary=f"{watch['file']} 里的 {entry_id} 刚被批准")
        if previous != json.dumps(current, sort_keys=True):
            kv_set(conn, key, json.dumps(current, sort_keys=True))


# ---------- 路由和决策 ----------

def add_task(conn, event, rule: dict, status: str, summary: str = None) -> int:
    cur = conn.execute("insert into tasks (event_id, rule, status, created_at, summary) values (?, ?, ?, ?, ?)",
                       (event["id"], rule["name"], status, stamp(), summary))
    conn.commit()
    log(f"任务 #{cur.lastrowid}（{rule['name']}）：{status}" + (f"，{summary}" if summary else ""))
    return cur.lastrowid


def matches(when: dict, event) -> bool:
    """规则的 when 是否匹配这个事件。写了 subjects 时，事件对象还要匹配其中一个通配模式（fnmatch，区分大小写）：
    subjects 是空列表时什么都不匹配；没写 subjects（或写成 null）的规则照旧匹配任何对象。
    定时事件的对象带日期后缀，例如 arxiv@2026-11-03，要写成 arxiv@*。"""
    if when["source"] != event["source"] or event["type"] not in when["types"]:
        return False
    patterns = when.get("subjects")
    if patterns is None:
        return True
    if isinstance(patterns, str):
        patterns = [patterns]
    if not isinstance(patterns, list):
        return False
    return any(isinstance(p, str) and fnmatch.fnmatchcase(event["subject"] or "", p) for p in patterns)


def route(conn, rules: dict, checks_only: bool = False) -> None:
    """checks_only：rules.json 写坏了，用的是上一份能用的规则。只给要跑检查的事件派任务，别的事件原样留着、修好以后按新规则派：
    免得按旧规则排下的模型任务，修好以后绕过这次改动（比如审批从 auto 改成 ask、加了 subjects）照样起起来。"""
    for event in conn.execute("select * from events where status = 'new' order by id").fetchall():
        rule = next((r for r in rules["rules"] if matches(r["when"], event)), None)
        if checks_only and (rule is None or rule.get("kind") != "checks"):
            continue
        if rule is None:
            conn.execute("update events set status = 'unmatched' where id = ?", (event["id"],))
            conn.commit()
            log(f"事件 #{event['id']} 没有匹配的规则")
            if (event["type"] or "").endswith(".approved"):  # 批准了却没人接：后面什么都不会发生，要让你知道
                notify(f"批准事件没有规则接手：{event['subject']}",
                       f"{event['source']}/{event['type']}，对象 {event['subject']}。后面什么都不会自动发生；"
                       "多半是规则补丁还没打。打上之后重发一次事件。", "warning")
            continue
        conn.execute("update events set status = 'routed', rule = ? where id = ?", (rule["name"], event["id"]))
        conn.commit()
        requires = rule.get("requires")
        if requires and not glob.glob(str(ROOT / requires)):
            add_task(conn, event, rule, "skipped", f"还没有 {requires}，跳过")
        elif rule.get("approval", "ask") == "auto":
            add_task(conn, event, rule, "queued")
        else:
            ask_user(conn, add_task(conn, event, rule, "pending_approval"), event, rule)


def ask_user(conn, task_id: int, event, rule: dict) -> None:
    options = ["同意", "拒绝"]
    title = f"要执行「{rule['name']}」吗？"
    lines = [f"触发事件：{event['source']} / {event['type']}，对象 {event['subject']}",
             event["summary"] or "",
             f"任务：{rule.get('task') or '运行检查脚本'}",
             f"权限：{rule.get('access') or '只运行检查脚本'}"]
    if rule.get("kind") == "claude":
        lines.append(f"模型：{rule.get('model') or '默认'}，推理强度 {rule.get('effort') or '默认'}"
                     + ("，开启 ultracode" if rule.get("ultracode") else ""))
        budget = rule.get("budget_usd", 1)
        lines.append(f"上限：花费{'不设上限' if budget is None else f' {budget} 美元'}，时间 {rule.get('timeout_min', 30)} 分钟")
    body = "\n".join(line for line in lines if line)
    cur = conn.execute("insert into decisions (task_id, title, body, options, status, created_at) "
                       "values (?, ?, ?, ?, 'open', ?)",
                       (task_id, title, body, json.dumps(options, ensure_ascii=False), stamp()))
    conn.commit()
    decision_id = cur.lastrowid
    notify(f"待你拍板 #{decision_id}：{title}", body, "decision",
           footer=f"在终端回复：python3 hub/hub.py decide {decision_id} 同意（或 拒绝）")


def answer(conn, decision_id: int, option: str) -> int:
    decision = conn.execute("select * from decisions where id = ?", (decision_id,)).fetchone()
    if decision is None:
        print(f"没有编号为 {decision_id} 的决策卡片")
        return 2
    if decision["status"] != "open":
        print(f"卡片 #{decision_id} 已经回复过：{decision['answer']}")
        return 1
    options = json.loads(decision["options"])
    if option not in options:
        print(f"选项只能是：{'、'.join(options)}")
        return 2
    conn.execute("update decisions set status = 'answered', answer = ?, answered_at = ? where id = ?",
                 (option, stamp(), decision_id))
    if decision["task_id"]:
        conn.execute("update tasks set status = ? where id = ? and status = 'pending_approval'",
                     ("queued" if option == "同意" else "rejected", decision["task_id"]))
    conn.commit()
    print(f"已回复卡片 #{decision_id}：{option}" + ("，任务已排队" if option == "同意" else "，任务已取消"))
    return 0


# ---------- 执行 ----------

def default_checks() -> list:
    """每晚的检查：Lean 关卡、每份已批准实验协议的审计、每篇论文的检查。"""
    commands = []
    if (ROOT / "lean" / "approved.json").is_file():
        commands.append(["tools/lean_gate.py"])
    manifest = ROOT / "experiments" / "approved_protocols.json"
    if manifest.is_file():
        commands += [["tools/audit_runs.py", p["id"]]
                     for p in json.loads(manifest.read_text(encoding="utf-8")).get("protocols", [])]
    commands += [["tools/check_paper.py", str(tex.relative_to(ROOT))]
                 for tex in sorted((ROOT / "paper").glob("*/main.tex")) if tex.parent.name != "template"]
    return [[sys.executable, "-I", *command] for command in commands]


def label(command: list) -> str:
    return " ".join(c for c in command if c not in (sys.executable, "-I"))


def run_child(command: list, stdout, stderr, limit: float, finished=None):
    """在新会话里起一个任务进程（它自己当进程组组长），输出直接写进日志文件，不经过管道，边跑边写。
    超时、或者 finished() 说最终结果已经有了它却迟迟不退出：停掉它的全部进程。正常退出以后剩下的子进程也一并停掉。
    返回 (结局, 退出码)，结局是 exited、lingered 或 timeout。"""
    proc = subprocess.Popen(command, cwd=ROOT, env=child_env(), stdin=subprocess.DEVNULL, stdout=stdout,
                            stderr=stderr, start_new_session=True)
    seen = set()  # 找到过的进程组：超时停到一半中台自己要退出时，claude 可能已经退了、顺着它找不到子孙，再停一次也要算上
    try:
        ended = wait_child(proc, limit, finished)
        stop_task(proc, KILL_GRACE_SECONDS, seen)
    except BaseException:  # 中台自己要退出（SIGTERM、SIGHUP、Ctrl-C）或者出了错：赶在被强杀之前先停掉任务
        log("中台要退出或者出了错，先停掉正在跑的任务")
        stop_task(proc, EXIT_GRACE_SECONDS, seen)
        raise
    return ended, proc.returncode


def wait_child(proc, limit: float, finished=None) -> str:
    """等任务进程结束。返回 exited（自己退出了）、timeout（超过时限）或 lingered（finished() 说最终结果已经有了，
    却过了 RESULT_LINGER_SECONDS 秒还不退出）。"""
    deadline = time.monotonic() + limit
    settled_at = None
    while True:
        try:
            proc.wait(timeout=1)
            return "exited"
        except subprocess.TimeoutExpired:
            pass
        now = time.monotonic()
        if finished is None or not finished():
            settled_at = None
        elif settled_at is None:
            settled_at = now
        if settled_at is not None and now - settled_at >= RESULT_LINGER_SECONDS:
            return "lingered"
        if now >= deadline:
            return "timeout"


def stop_task(proc, grace: float, seen: set = None) -> None:
    """停掉一个任务的全部进程：它的进程组，连同子孙另开的进程组（claude 的 Bash 工具每条命令都另开一个组）。
    先 SIGTERM（claude 收到后会自己收拾它起的命令），最多等 grace 秒；还有没退的 SIGKILL，再等它们退干净。
    seen：之前找到过的进程组，一并停掉；这次找到的也记进去。"""
    seen = set() if seen is None else seen
    seen |= task_groups(proc)
    groups = set(seen)
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 30)):
        for pgid in groups:
            try:
                os.killpg(pgid, sig)
            except OSError:  # 组里已经没有进程了
                pass
        deadline = time.monotonic() + wait
        while True:
            proc.poll()  # 收掉组长，免得它的僵尸进程占着组
            groups = {pgid for pgid in groups if group_alive(pgid)}
            if not groups or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        if not groups:
            return
    log(f"进程组 {'、'.join(map(str, sorted(groups)))} 收到 SIGKILL 以后 30 秒还没退干净")


def task_groups(proc) -> set:
    """任务进程的进程组，加上它所有子孙所在的组。只在它还没退出时去找子孙：退出以后它的 pid 可能已经给了别的进程。
    中台自己的组绝不算进来。"""
    groups = {proc.pid}
    if proc.poll() is None:
        try:  # 平时几十毫秒；限 2 秒，中台被停掉时要赶在约 5 秒的强杀之前
            table = subprocess.run(["/bin/ps", "-A", "-o", "pid=,ppid=,pgid="], capture_output=True, text=True,
                                   timeout=2).stdout
            rows = [tuple(int(x) for x in line.split()) for line in table.splitlines() if len(line.split()) == 3]
        except (OSError, ValueError, subprocess.SubprocessError):
            rows = []
        children = {}
        for pid, ppid, pgid in rows:
            children.setdefault(ppid, []).append((pid, pgid))
            if pid == proc.pid:
                groups.add(pgid)
        todo, seen = [proc.pid], set()
        while todo:
            parent = todo.pop()
            if parent not in seen:
                seen.add(parent)
                for pid, pgid in children.get(parent, []):
                    groups.add(pgid)
                    todo.append(pid)
    return {pgid for pgid in groups if pgid > 1 and pgid != os.getpgrp()}


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # 组里还有进程，只是发不了信号
        pass
    return True


def tail(path: Path, size: int = 300) -> str:
    """文件末尾的一段文字，读不了就是空的。"""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(path) - size * 4))
            return fh.read().decode("utf-8", errors="replace").strip()[-size:]
    except OSError:
        return ""


def run_checks(task, rule: dict) -> Result:
    commands = rule.get("commands") or default_checks()
    log_path = STATE / "logs" / f"task-{task['id']}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    minutes = rule.get("timeout_min", 60)
    failures = []
    with open(log_path, "w+b", buffering=0) as fh:  # 检查程序的输出直接写进日志，边跑边写
        for command in commands:
            fh.write(f"$ {label(command)}\n".encode("utf-8"))
            start = fh.tell()
            ended, code = run_child(command, fh, subprocess.STDOUT, minutes * 60)
            fh.seek(start)
            output = fh.read().decode("utf-8", errors="replace")
            if ended == "timeout":
                fh.write(f"\n超时：超过 {minutes} 分钟，已停掉整个进程组\n\n".encode("utf-8"))
                failures.append(f"{label(command)}：超时（超过 {minutes} 分钟，已停掉整个进程组）")
                continue
            fh.write(f"\n退出码 {code}\n\n".encode("utf-8"))
            if code != 0:
                failed = [line for line in output.splitlines() if line.startswith("[失败]")][:5]
                failures.append(f"{label(command)}：" + ("；".join(failed) or f"退出码 {code}"))
    if failures:
        return Result(False, f"{len(failures)} 项检查未通过：\n" + "\n".join(failures), True, log=str(log_path))
    return Result(True, f"{len(commands)} 项检查全部通过", log=str(log_path))


def build_prompt(task, rule: dict, event) -> str:
    lead = f"先用 Skill 工具加载 {rule['skill']}，再按它完成下面的任务：" if rule.get("skill") else "完成下面的任务："
    return "\n".join([
        f"你是 Auto-Agent 自动化中台派来的任务（任务 #{task['id']}，规则「{rule['name']}」），运行时没有人看着。",
        "",
        lead,
        rule["task"].replace("{subject}", event["subject"]),
        "",
        f"触发事件：{event['source']} / {event['type']}，对象 {event['subject']}。{event['summary'] or ''}",
        "",
        "要求：",
        "- 遵守 CLAUDE.md 里的不变规则；不运行任何批准脚本；不修改冻结文件",
        "- 只能使用中台给你的工具；做不到的事写进报告，不要想办法绕过",
        f"- 报告用中文写到 hub/reports/task-{task['id']}.md",
        '- 最后一行只输出一个 JSON：{"notify": true 或 false, "title": "一句话标题", "summary": "三句话以内的摘要"}。'
        "只有需要用户知道或决定的事，notify 才设为 true",
    ])


def last_json(text: str):
    """从输出里找最后一行带 notify 字段的 JSON。"""
    for line in reversed(text.strip().splitlines()):
        line = line.strip().strip("`")
        if line.startswith("{") and line.endswith("}"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and "notify" in value:
                return value
    return None


def denied_reads() -> list:
    """模型任务一律不能读的文件：中台密钥、ssh 配置和密钥、Claude Code 的会话记录、各处的 .env。
    规则 access 里不带路径的 Read 也读不了它们：Claude Code 里禁止规则优先于放行规则。"""
    envs = [".env", ".env.*", "*.env", ".envrc"]
    return ([f"Read(/{SECRETS.resolve()})", "Read(hub/secrets.local.json)", "Read(~/.ssh/**)",
             "Read(~/.claude/projects/**)"]
            + [f"Read(**/{name})" for name in envs] + [f"Read(~/**/{name})" for name in envs])


class StreamLog:
    """claude 的 stream-json 日志（一行一个 JSON）：边跑边读，记下会话编号、每条消息的 token 数和最终结果。
    同一条消息可能分几行写，token 数按消息编号只算一次。"""

    def __init__(self, path: Path):
        self.path, self.offset, self.rest = path, 0, b""
        self.session, self.result, self.tokens = None, None, {}
        self.after_result = False  # 最终结果之后模型又干活了（又出现了助手消息）
        self.reset_at = None  # 被拒的额度事件（rate_limit_event，status rejected）给的恢复时刻，Unix 时间
        self.reset_kind = None
        self.window = {}

    def read(self):
        """读新写进来的部分。文件读不了时当作没有新内容。"""
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                chunk = fh.read()
        except OSError:
            return self
        self.offset += len(chunk)
        *lines, self.rest = (self.rest + chunk).split(b"\n")
        for line in lines:
            self.feed(line)
        return self

    def finish(self):
        """进程结束以后：读完剩下的，最后一行没写换行也算上。"""
        self.read()
        self.feed(self.rest)
        self.rest = b""
        return self

    def feed(self, line: bytes) -> None:
        try:
            item = json.loads(line)
        except ValueError:  # 空行、不是 JSON 的行、被停掉时只写了一半的行
            return
        if not isinstance(item, dict):
            return
        if isinstance(item.get("session_id"), str):
            self.session = item["session_id"]
        message = item.get("message") if isinstance(item.get("message"), dict) else {}
        if item.get("type") == "assistant":
            self.after_result = self.result is not None
            if isinstance(message.get("usage"), dict):
                self.tokens[message.get("id") or len(self.tokens)] = message["usage"]
        elif item.get("type") == "result" and not item.get("parent_tool_use_id"):
            self.result, self.after_result = item, False
        elif item.get("type") == "rate_limit_event":
            # 实测：Fable 的周额度用完时，报错文字里没有恢复时间，只有这一行的 resetsAt 有
            info = item.get("rate_limit_info") if isinstance(item.get("rate_limit_info"), dict) else {}
            reset = info.get("resetsAt")
            windows = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
            shared = windows.get("five_hour") if isinstance(windows.get("five_hour"), dict) else {}
            window = shared or (info if info.get("rateLimitType") == "five_hour" else {})
            window_reset, used = window.get("resetsAt"), window.get("utilization")
            if (isinstance(window_reset, (int, float)) and not isinstance(window_reset, bool) and math.isfinite(window_reset)
                    and isinstance(used, (int, float)) and not isinstance(used, bool) and math.isfinite(used) and used >= 0):
                try:
                    datetime.datetime.fromtimestamp(window_reset)
                    if not self.window or window_reset > self.window["resets_at"]:
                        self.window = {"resets_at": window_reset, "utilization": used}
                    elif window_reset == self.window["resets_at"]:
                        self.window["utilization"] = max(self.window["utilization"], used)
                except (ValueError, OverflowError, OSError):
                    pass
            # 所有被拒共享窗口都必须恢复；不能只取五小时而漏掉全模型周窗口。
            candidates = []
            for kind in ("five_hour", "seven_day"):
                rejected = windows.get(kind) if isinstance(windows.get(kind), dict) else {}
                if rejected.get("status") == "rejected":
                    candidates.append((kind, rejected.get("resetsAt")))
            if info.get("status") == "rejected":
                candidates.append((info.get("rateLimitType"), reset))
            for kind, candidate_reset in candidates:
                if not isinstance(candidate_reset, (int, float)) or isinstance(candidate_reset, bool) or not math.isfinite(candidate_reset):
                    continue
                if kind in ("five_hour", "seven_day"):
                    if self.reset_kind not in ("five_hour", "seven_day") or not self.reset_at or candidate_reset > self.reset_at:
                        self.reset_kind, self.reset_at = kind, candidate_reset
                elif self.reset_kind not in ("five_hour", "seven_day"):
                    self.reset_kind, self.reset_at = kind, candidate_reset

    def settled(self) -> bool:
        """最终结果已经有了，之后模型没有再干活。"""
        return self.result is not None and not self.after_result

    def usage(self) -> dict:
        total = {}
        for usage in self.tokens.values():
            for key, _ in TOKEN_KEYS:
                if isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool):
                    total[key] = total.get(key, 0) + usage[key]
        return total


def usage_text(usage: dict) -> str:
    return "，".join(f"{name} {usage[key]}" for key, name in TOKEN_KEYS if key in usage) or "没有记录"


def reported_cost(data):
    """claude 最终结果里报的花费；没有或者不是数字时返回 None。"""
    cost = data.get("total_cost_usd") if isinstance(data, dict) else None
    return cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None


def whole_json(path: Path):
    """老的 --output-format json：整个输出是一个 JSON 对象。不是的话返回 None。"""
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def model_command(command: list) -> list:
    """Wrap only model calls. The original permission/tool arguments stay intact."""
    path = ROOT / "providers" / "dispatch.py"
    if not path.is_file():
        policy_path = ROOT / "autopilot" / "policy.json"
        provider = (json.loads(policy_path.read_text()).get("defaults") or {}).get("provider", "claude") if policy_path.is_file() else "claude"
        if provider != "claude":
            raise RuntimeError(f"{provider} transport is missing; refusing Claude fallback")
        return command
    spec = importlib.util.spec_from_file_location("autoagent_dispatch", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.wrap(command, ROOT)


def run_claude(task, rule: dict, event, rules: dict) -> Result:
    command = [CLAUDE, "-p", build_prompt(task, rule, event), "--output-format", "stream-json", "--verbose",
               "--permission-mode", "dontAsk"]
    if rule.get("budget_usd", 1) is not None:  # budget_usd 写成 null 表示不设花费上限
        command += ["--max-budget-usd", str(rule.get("budget_usd", 1))]
    if rule.get("model"):
        command += ["--model", rule["model"]]
    if rule.get("effort"):
        command += ["--effort", rule["effort"]]
    if rule.get("max_turns") is not None:
        turns = rule["max_turns"]
        if isinstance(turns, bool) or not isinstance(turns, int) or turns < 1:
            return Result(False, "max_turns 必须是正整数，模型任务没有启动", True)
        command += ["--max-turns", str(turns)]
    allowed = list(rules["access"][rule["access"]]["allow"])
    if rule.get("ultracode"):  # 让模型在一轮里编排多个 agent 并行干活，需要账户开通 Workflow 功能
        command += ["--settings", json.dumps({"ultracode": True})]
        allowed.append("Workflow")
    command += ["--allowedTools", *allowed]
    command += ["--disallowedTools", *denied_reads()]  # 禁读名单优先于 access 里放行的 Read
    command = model_command(command)
    log_path = STATE / "logs" / f"task-{task['id']}.jsonl"  # stream-json：一行一条，边跑边写
    err_path = STATE / "logs" / f"task-{task['id']}.stderr.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    minutes = rule.get("timeout_min", 30)
    stream = StreamLog(log_path)
    with open(log_path, "wb") as out, open(err_path, "wb") as err:
        ended, code = run_child(command, out, err, minutes * 60, lambda: stream.read().settled())
    stream.finish()
    tokens = stream.usage()
    errors = tail(err_path)
    if not errors:  # 没有报错输出就不留空文件
        try:
            err_path.unlink()
        except OSError:
            pass
    data = stream.result if stream.settled() else None
    if data is None and ended == "exited" and not stream.tokens:  # 老的 --output-format json：整个输出是一个 JSON
        data = whole_json(log_path)
    if data is None and stream.reset_at:
        until = datetime.datetime.fromtimestamp(stream.reset_at)
        return Result(False, f"额度被拒且没有最终结果；预计 {until:%m-%d %H:%M} 恢复，不重跑未完成的工作。",
                      True, log=str(log_path), session=stream.session, limit_until=until.isoformat(timespec="seconds"),
                      cost_status="unknown", usage=tokens, limit_kind=stream.reset_kind, usage_window=stream.window)
    if data is None:  # 没有最终结果：花费不知道，只记下日志里的 token 数
        summary = (f"超时：超过 {minutes} 分钟还没结束，已停掉它的整个进程组（连同它起的子进程）" if ended == "timeout"
                   else f"claude 没有给出最终结果（退出码 {code}）：{errors or tail(log_path) or '没有输出'}")
        if tokens:
            summary += f"\n已用 token（日志里逐条消息加起来，可能偏少）：{usage_text(tokens)}"
        return Result(False, summary, True, None, str(log_path), stream.session, cost_status="unknown", usage=tokens,
                      usage_window=stream.window)
    text = data.get("result") if isinstance(data.get("result"), str) else ""
    report = last_json(text) or {}
    cost = reported_cost(data)
    status = "reported" if cost is not None else "unknown"
    session = stream.session or data.get("session_id")
    ok = not data.get("is_error") and (code == 0 or ended != "exited")
    stopped = "" if ended == "exited" else "\n（claude 给出结果以后一直没退出，多半在等后台进程，已停掉它的整个进程组）"
    # rejected 事件可伴随 is_error=false 的空 success；不能把它当成完成。
    if usage_limited(data, text) or (stream.reset_at and not text.strip() and not report):
        until = datetime.datetime.fromtimestamp(stream.reset_at) if stream.reset_at else limit_reset_time(text)
        return Result(False, f"{'已到额度保留线' if data.get('quota_reserve') else '撞到额度上限'}：{text.strip()[:160]}\n中台不会自动重跑这个任务。额度预计 "
                             f"{until:%m-%d %H:%M}（本机时间）恢复，在那之前不再起新的模型任务；要重跑，到时手动重发事件。",
                      True, cost, str(log_path), session, "撞到会话额度上限", until.isoformat(timespec="seconds"),
                      status, tokens, stream.reset_kind, stream.window)
    if data.get("subtype") in ("error_max_turns", "error_max_budget_usd"):
        return Result(False, f"任务达到单轮限制，未完成；保留会话 {session or '（未知）'} 和日志，不自动从头重跑。" + text[-300:],
                      True, cost, str(log_path), session, cost_status=status, usage=tokens, usage_window=stream.window)
    # 任务已正常完成以后才收到共享窗口事件：保留完成结果，但下一任务仍应暂停。
    quota_until = (datetime.datetime.fromtimestamp(stream.reset_at).isoformat(timespec="seconds")
                   if stream.reset_at and stream.reset_kind in ("five_hour", "seven_day") else None)
    return Result(ok, (report.get("summary") or text[-500:] or "（没有输出）") + stopped,
                  bool(report.get("notify")) or not report, cost, str(log_path), session, report.get("title"),
                  limit_until=quota_until, cost_status=status, usage=tokens, limit_kind=stream.reset_kind, usage_window=stream.window)


def claude_tasks_today(conn, rules: dict) -> int:
    """今天（本机时间 0 点起）已经开始过的模型任务数。"""
    names = [r["name"] for r in rules["rules"] if r.get("kind") == "claude"]
    if not names:
        return 0
    midnight = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
    marks = ", ".join("?" * len(names))
    return conn.execute(f"select count(*) from tasks where started_at >= ? and rule in ({marks})",
                        (midnight, *names)).fetchone()[0]


def claude_hold_reason(conn, rules: dict):
    """模型任务现在不能起的原因：今天的数量到了上限，或者会话额度还没恢复。能起时返回 None。"""
    cap = (rules.get("limits") or {}).get("claude_tasks_per_day")
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:  # 没写、写成 null 或写错，都按 8 个算
        cap = DAILY_CLAUDE_TASKS
    started = claude_tasks_today(conn, rules)
    if started >= cap:
        return f"今天（本机时间 0 点起）已经起了 {started} 个模型任务，到了每天 {cap} 个的上限"
    until = kv_get(conn, "claude_limit_until")
    try:
        if until and datetime.datetime.now() < datetime.datetime.fromisoformat(until):
            return f"会话额度用完了，预计 {until[5:16].replace('T', ' ')}（本机时间）恢复"
    except ValueError:
        pass
    # 引擎的共享窗口暂停也约束中台自动任务；模型专属的 fallback_until 不在这里使用。
    try:
        board = json.loads((ROOT / "autopilot/state/board.json").read_text(encoding="utf-8"))
        engine = board.get("engine") if isinstance(board, dict) else None
        same_provider = isinstance(engine, dict) and engine.get("provider", "claude") == model_provider()
        until = engine.get("hold_until") if same_provider else None
        if isinstance(until, str) and datetime.datetime.now() < datetime.datetime.fromisoformat(until):
            return "驾驶引擎已暂停自动模型调用：" + str(engine.get("hold_reason") or f"共享额度恢复时间 {until}")
    except (OSError, ValueError, TypeError):
        pass
    return None


def usage_limited(data: dict, text: str) -> bool:
    """claude 因为会话或用量额度用完而停下（例如任务 #3、#6 的 "You've hit your session limit"）。
    也认某个模型自己的额度用完：实测（CLI 2.1.311，11-10）Fable 的周额度用完时 api_error 是 model_requires_usage_credits，
    报错是 "You've reached your Fable limit. Switch to another model…"。"""
    if data.get("api_error") in ("usage_limit_reached", "model_requires_usage_credits"):
        return True
    # 正常研究报告可能引用先前的报错；只有失败/空结果或本身就是报错时才看文字兜底。
    error_result = bool(data.get("is_error")) or str(data.get("subtype", "success")) != "success" or data.get("num_turns") == 0
    direct_error = bool(re.match(r"^\s*(?:API Error:\s*)?You(?:'ve| have) (?:hit|reached) your [\w .'-]{0,40}limit", text or "", re.I))
    return (error_result or direct_error) and bool(
        re.search(r"(?:hit|reached) your [\w .'-]{0,40}limit|usage limit reached", text or "", re.I))


def model_specific_limit(result: Result) -> bool:
    """只有明确点名某个模型的额度才换模型；seven_day 也可能是全账户额度。"""
    if result.limit_kind in ("five_hour", "seven_day"):
        return False
    return bool(re.search(r"reached your (?:Fable|Opus|Sonnet|Haiku)[\w .'-]{0,30}limit", result.summary or "", re.I))


def record_usage_reserve(conn, window: dict, rules: dict) -> None:
    """正常 warning 也更新共享窗口高水位；只在任务结束后暂停后续自动调用。"""
    if not window:
        return
    try:
        previous = json.loads(kv_get(conn, "claude:usage_window") or "{}")
        if previous.get("resets_at", 0) > window["resets_at"]:
            return
        if previous.get("resets_at") == window["resets_at"]:
            window = {**window, "utilization": max(previous["utilization"], window["utilization"])}
        until = datetime.datetime.fromtimestamp(window["resets_at"])
        threshold = (rules.get("limits") or {}).get("usage_pause_threshold", 0.8)
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
            return
        kv_set(conn, "claude:usage_window", json.dumps(window))
        if window["utilization"] >= threshold and until > datetime.datetime.now():
            old = kv_get(conn, "claude_limit_until")
            try:
                until = max(until, datetime.datetime.fromisoformat(old)) if old else until
            except (ValueError, TypeError):
                pass
            kv_set(conn, "claude_limit_until", until.isoformat(timespec="seconds"))
            kv_set(conn, "claude_limit_kind", "five_hour")
    except (ValueError, TypeError, KeyError, OverflowError, OSError):
        return


def limit_reset_time(text: str, now: datetime.datetime = None) -> datetime.datetime:
    """从"resets 3:30am (America/Los_Angeles)"这样的提示算出额度恢复的本机时间（不带时区）。
    也认"resets Mon 9am"、"resets Nov 4, 9am"和旧式的"usage limit reached|<时间戳>"；认不出来就按一小时后。"""
    now = now or datetime.datetime.now()
    fallback = now + datetime.timedelta(hours=1)
    stamp = re.search(r"limit reached\|(\d{9,11})\b", text or "")
    if stamp:
        return datetime.datetime.fromtimestamp(int(stamp.group(1)))
    found = re.search(r"resets\s+([^\n]{1,80})", text or "", re.I)
    clock = found and (re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap]m)\b", found.group(1), re.I)
                       or re.search(r"\b(\d{1,2}):(\d{2})()\b", found.group(1)))
    if not clock:
        return fallback
    hour, minute, half = int(clock.group(1)), int(clock.group(2) or 0), (clock.group(3) or "").lower()
    if half and not 1 <= hour <= 12:
        return fallback
    if half:
        hour = hour % 12 + (12 if half == "pm" else 0)
    if hour > 23 or minute > 59:
        return fallback
    zone_name = re.search(r"\(([A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+|UTC)\)", found.group(1))
    try:
        zone = zoneinfo.ZoneInfo(zone_name.group(1)) if zone_name else None
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        zone = None
    there = now.astimezone(zone) if zone else now
    before = found.group(1)[:clock.start()].lower()
    months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    weekdays = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    on_day = re.search(r"\b([a-z]{3})[a-z]*\.?\s+(\d{1,2})\b", before)
    weekday = next((weekdays.index(w[:3]) for w in re.findall(r"[a-z]+", before) if w[:3] in weekdays), None)
    reset = there.replace(hour=hour, minute=minute, second=0, microsecond=0)
    try:
        if on_day and on_day.group(1) in months:
            reset = reset.replace(month=months.index(on_day.group(1)) + 1, day=int(on_day.group(2)))
            if reset <= there:
                reset = reset.replace(year=reset.year + 1)
        elif weekday is not None:
            reset += datetime.timedelta(days=(weekday - reset.weekday()) % 7)
            if reset <= there:
                reset += datetime.timedelta(days=7)
        elif reset <= there:
            reset += datetime.timedelta(days=1)
    except ValueError:
        return fallback
    return reset.astimezone().replace(tzinfo=None) if zone else reset


def run_next(conn, rules: dict, checks_only: bool = False) -> bool:
    """执行最早排队、现在能跑的一个任务。没有能跑的任务时返回 False。
    checks_only：rules.json 写坏了，只跑零花费的检查任务；模型任务（和规则对不上的任务）留在队里不起，修好以后照常跑。"""
    kinds = {r.get("name"): r.get("kind") for r in rules["rules"]}
    queued = conn.execute("select * from tasks where status = 'queued' order by id").fetchall()
    task = next((t for t in queued if not checks_only or kinds.get(t["rule"]) == "checks"), None)
    if task is None:
        return False
    event = conn.execute("select * from events where id = ?", (task["event_id"],)).fetchone()
    rule = next((r for r in rules["rules"] if r.get("name") == task["rule"]), None)
    held = claude_hold_reason(conn, rules) if rule is not None and rule.get("kind") == "claude" else None
    if held:  # 不跑，也不排到以后自动跑：记为跳过并通知你，要不要重发由你定
        conn.execute("update tasks set status = 'skipped', ended_at = ?, summary = ? where id = ?",
                     (stamp(), held, task["id"]))
        conn.commit()
        log(f"任务 #{task['id']}（{task['rule']}）没有运行：{held}")
        again = f"python3 hub/hub.py emit {event['source']} {event['type']} {event['subject']}" if event else "hub.py emit"
        notify(f"没有运行 #{task['id']}：{task['rule']}", f"{held}\n需要的话，到时候手动重发事件：{again}", "warning")
        return True
    conn.execute("update tasks set status = 'running', started_at = ? where id = ?", (stamp(), task["id"]))
    conn.commit()
    log(f"开始任务 #{task['id']}（{task['rule']}）")
    try:
        if rule is None:
            result = Result(False, f"规则「{task['rule']}」已经不存在", True)
        elif rule.get("kind") == "checks":
            result = run_checks(task, rule)
        elif rule.get("kind") == "claude":
            result = run_claude(task, rule, event, rules)
            backup = rule.get("fallback_model")
            if (not result.ok and result.limit_until and backup and backup != rule.get("model") and model_specific_limit(result)
                    and result.cost == 0 and not any((result.usage or {}).values())):
                # 主模型的额度用完了（有的模型每周另有限额）：换规则里写的备用模型从头再跑这一次。备用的也撞到额度，才照旧挂起
                log(f"任务 #{task['id']}：{rule.get('model')} 的额度用完了，换 {backup} 再跑一次")
                # 只对尚未开始干活的失败重跑；部分完成或花费未知时不能从头执行一遍。
                spent = result.cost or 0
                for suffix in (".jsonl", ".stderr.log"):
                    attempt_log = STATE / "logs" / f"task-{task['id']}{suffix}"
                    if attempt_log.is_file():
                        attempt_log.rename(STATE / "logs" / f"task-{task['id']}.primary-limit{suffix}")
                result = run_claude(task, {**rule, "model": backup, "effort": rule.get("fallback_effort") or rule.get("effort")}, event, rules)
                result.cost = (result.cost or 0) + spent if (result.cost or spent) else result.cost
                if result.ok:
                    result.summary = f"（{rule.get('model')} 的额度用完了，这一次用的是 {backup}）\n{result.summary}"
        else:
            result = Result(False, f"不认识的任务类型：{rule.get('kind')}", True)
    except Exception as exc:  # 权限档名写错、claude 换了位置、磁盘满……：记为失败并通知，不能一直停在"运行中"
        logs = [p for p in task_logs(task["id"]) if p.is_file()]
        result = Result(False, f"运行任务时出错，中台没拿到结果，按失败处理（不会自动重跑）：{type(exc).__name__}: {exc}",
                        True, log=str(logs[0]) if logs else None)
    conn.execute("update tasks set status = ?, ended_at = ?, cost_usd = ?, cost_status = ?, usage = ?, summary = ?, "
                 "notify = ?, log = ?, session_id = ? where id = ?",
                 ("done" if result.ok else "failed", stamp(), result.cost, result.cost_status,
                  json.dumps(result.usage) if result.usage else None, result.summary, int(result.notify),
                  result.log, result.session, task["id"]))
    conn.commit()
    log(f"任务 #{task['id']} {'完成' if result.ok else '失败'}：{result.summary[:200]}")
    if result.limit_until:  # 小镇据此显示"最近一次撞到额度上限"
        kv_set(conn, "claude_limit_hit_at", stamp())
        kv_set(conn, "claude_limit_until", result.limit_until)
        kv_set(conn, "claude_limit_kind", result.limit_kind or "unknown")
    record_usage_reserve(conn, result.usage_window, rules)
    policy = (rule or {}).get("notify", "always")
    repeat = repeated_failure(conn, rule, result) if rule is not None and rule.get("kind") == "checks" else None
    if repeat is not None:  # 和上次推过的失败一字不差（比如定了不补跑、每晚都报的那条）：7 天内只记日志，不再推
        log(f"任务 #{task['id']}（{task['rule']}）：和 {repeat} 天前推过的失败一样，这次不推")
    elif policy == "always" or not result.ok or (policy == "needed" and result.notify):
        extra = [f"花费 {result.cost:.2f} 美元" if result.cost else "",
                 "花费未知：后端未报告可核实的美元金额" if result.cost_status == "unknown" else "",
                 f"日志：{result.log}" if result.log else ""]
        notify(f"{'完成' if result.ok else '失败'} #{task['id']}：{result.title or task['rule']}",
               "\n".join([result.summary, *[e for e in extra if e]]), "success" if result.ok else "failure")
    if result.cost:
        check_costs(conn, rules, task["id"], result.cost)
    return True


REPEAT_QUIET_DAYS = 7  # 同样的检查失败，推过以后这么多天内不再推（满了再推一次，当作提醒）


def repeated_failure(conn, rule: dict, result: Result):
    """检查任务的失败和上次推过的一字不差：返回上次推送是几天前（这次不推）；第一次失败、内容变了、隔了 7 天返回 None（照常推）。
    检查通过时清掉记录；之前在失败、平时成功不推的规则（notify 是 on_failure），推一次"恢复了"。"""
    key = f"failsig:{rule.get('name')}"
    if result.ok:
        if kv_get(conn, key) is not None:
            conn.execute("delete from kv where key = ?", (key,))
            conn.commit()
            if rule.get("notify", "always") == "on_failure":
                notify(f"恢复了：{rule.get('name')}", "上次报的失败这次没有了。", "success")
        return None
    sig = hashlib.sha256((result.summary or "").encode("utf-8")).hexdigest()
    seen = (kv_get(conn, key) or "").split("@", 1)
    try:
        days = (datetime.datetime.now() - datetime.datetime.fromisoformat(seen[1])).days if len(seen) == 2 else None
    except ValueError:
        days = None
    if seen[0] == sig and days is not None and days < REPEAT_QUIET_DAYS:
        return days
    kv_set(conn, key, f"{sig}@{stamp()}")
    return None


def task_logs(task_id: int) -> list:
    """一个任务可能留下的日志：模型任务是 .jsonl（stream-json）和 .stderr.log，检查任务是 .log；
    .json 是以前的模型任务留下的。"""
    return [STATE / "logs" / f"task-{task_id}{suffix}" for suffix in
            (".jsonl", ".stderr.log", ".log", ".json", ".primary-limit.jsonl", ".primary-limit.stderr.log")]


def mark_interrupted(conn) -> None:
    """中台启动时还停在"运行中"的任务：上次中台退出时它还在跑，结果不确定。改成 unknown，
    附上报告、日志和补跑命令，发一条警告。绝不自动重跑：任务可能已经在服务器上起了作业、花了钱。
    模型任务的输出是边跑边写的：从日志里捞回会话编号和已用的 token 数，没有最终结果的花费记为未知。"""
    rows = conn.execute("select t.id, t.rule, t.started_at, e.source, e.type, e.subject from tasks t "
                        "left join events e on e.id = t.event_id where t.status = 'running' order by t.id").fetchall()
    rules, _ = load_rules()
    claude_rules = {r.get("name") for r in (rules or {}).get("rules", []) if r.get("kind") == "claude"}
    notes = []
    for row in rows:
        report = ROOT / "hub" / "reports" / f"task-{row['id']}.md"
        logs = [p for p in task_logs(row["id"]) if p.is_file()]
        stream = StreamLog(task_logs(row["id"])[0]).finish()
        cost = reported_cost(stream.result) if stream.settled() else None
        cost_status = ("reported" if cost is not None
                       else "unknown" if row["rule"] in claude_rules or stream.session else None)
        event = [row["source"], row["type"], row["subject"]]
        again = (shlex.join(["python3", "hub/hub.py", "emit", *event]) if all(isinstance(x, str) for x in event)
                 else "找不到触发它的事件，没法给出补跑命令")
        summary = "\n".join(["中台重启时这个任务还在跑，结果不确定，没有自动重跑。",
                             f"报告：{report}" + ("" if report.is_file() else "（还没有）"),
                             "日志：" + ("、".join(str(p) for p in logs) if logs else "没有留下"),
                             f"看过以后补记：python3 hub/hub.py resolve {row['id']} <说明>",
                             f"确认要重跑时手动重发事件：{again}"]
                            + ([f"已用 token（日志里逐条消息加起来，可能偏少）：{usage_text(stream.usage())}"]
                               if stream.tokens else []))
        conn.execute("update tasks set status = 'unknown', summary = ?, log = ?, cost_usd = ?, cost_status = ?, "
                     "usage = ?, session_id = coalesce(?, session_id) where id = ?",
                     (summary, str(logs[0]) if logs else None, cost, cost_status,
                      json.dumps(stream.usage()) if stream.tokens else None, stream.session, row["id"]))
        notes.append(f"#{row['id']} {row['rule']}（{row['started_at']} 开始）\n{summary}")
    conn.commit()
    if notes:
        log(f"中台重启时有 {len(notes)} 个任务还在跑，改成结果不确定：" + "、".join(f"#{r['id']}" for r in rows))
        notify(f"中台重启时有 {len(notes)} 个任务还在跑，结果不确定", "\n\n".join(notes), "warning")


def check_costs(conn, rules: dict, task_id: int, cost: float) -> None:
    """花费越过提醒线时通知你。单个任务每次超线都提醒；24 小时和 7 天的累计，每个窗口期内只提醒一次。"""
    alerts = rules.get("cost_alerts", {})
    messages = []
    if alerts.get("per_task_usd") is not None and cost > alerts["per_task_usd"]:
        messages.append(f"任务 #{task_id} 花了 {cost:.2f} 美元，超过单个任务的提醒线 {alerts['per_task_usd']} 美元")
    for key, days, label in (("daily_usd", 1, "最近 24 小时"), ("weekly_usd", 7, "最近 7 天")):
        limit = alerts.get(key)
        if limit is None:
            continue
        since = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(timespec="seconds")
        total = conn.execute("select coalesce(sum(cost_usd), 0) from tasks where ended_at >= ?", (since,)).fetchone()[0]
        last = kv_get(conn, f"cost_alert:{key}")
        if total > limit and (last is None or last < since):
            unknown = unknown_costs(conn, since)
            messages.append(f"{label}累计花了 {total:.2f} 美元，超过提醒线 {limit} 美元"
                            + (f"（另有 {unknown} 个任务花费未知，没算在内）" if unknown else ""))
            kv_set(conn, f"cost_alert:{key}", stamp())
    if messages:
        notify("花费提醒", "\n".join(messages) + "\n\n查看明细：python3 hub/hub.py costs", "warning")


def unknown_costs(conn, since: str) -> int:
    """since 以来花费未知的任务数（超时或被打断，没拿到 claude 的最终结果）。被打断的任务没有结束时间，按开始时间算。"""
    return conn.execute("select count(*) from tasks where cost_status = 'unknown' "
                        "and coalesce(ended_at, started_at) >= ?", (since,)).fetchone()[0]


def rules_alarm(conn, error, rules) -> None:
    """rules.json 写坏时发一次警告（错误说明变了才再发），修好以后发一次"恢复了"。"""
    if error is None:
        if clear_warning(conn, "warned:rules.json"):
            events = conn.execute("select count(*) from events where status = 'new'").fetchone()[0]
            waiting = conn.execute("select count(*) from tasks where status = 'queued'").fetchone()[0]
            log("rules.json 恢复了")
            notify("rules.json 恢复了", "rules.json 又能正常读了，模型任务恢复照常。"
                   + (f"暂停期间留下的 {events} 个事件现在按新的规则派任务。" if events else "")
                   + (f"排队中的 {waiting} 个任务接着按顺序执行。" if waiting else ""), "success")
        return
    if rules is None:
        body = (f"rules.json 写错了：{error}；还没有上一份能用的规则，所有任务都暂停（定时、监视和检查也不跑）。"
                "改好以后中台自己恢复，不用重启。")
    else:
        body = (f"rules.json 写错了：{error}；模型任务暂停，零花费检查和通知照旧。要起模型任务的新事件先留着，"
                "修好以后按新的规则派。\n"
                f"现在沿用上一份能用的规则（{_last_good.get('saved_at')} 存下，存在 {LAST_GOOD}），"
                "可以对照着改。改好以后中台自己恢复，不用重启。")
    warn_once(conn, "warned:rules.json", error, "rules.json 写错了", body)


def watch_runs(conn) -> None:
    """每 WATCH_SECONDS 跑一次 hub/watch_runs.py，把它打印的要紧事推给你。不进任务表：每 5 分钟一条会把真正的任务挤掉。
    不调用模型。脚本不在、出错、超时都只记日志，不耽误别的事。发现跑完时它自己发 runs.done，下一轮的 route 就接上。"""
    script = HUB / "watch_runs.py"
    try:
        last = float(kv_get(conn, "watch_runs_at") or 0)
    except ValueError:
        last = 0
    if not script.is_file() or time.time() - last < WATCH_SECONDS:
        return
    kv_set(conn, "watch_runs_at", str(time.time()))
    try:
        done = subprocess.run([sys.executable, "-I", str(script)], cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=WATCH_LIMIT_SECONDS, env=child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"盯进度没跑成：{type(exc).__name__}")
        return
    if done.returncode != 0:
        log(f"盯进度出错（退出码 {done.returncode}）：{done.stderr.strip()[-200:]}")
    for line in done.stdout.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("title"), str):
            log(f"盯进度：{item['title']}")
            notify(item["title"], str(item.get("body") or ""), str(item.get("level") or "info"))


def watch_loop() -> None:
    """盯进度自己一条线：主循环跑任务时一直占着，证明任务最长 3 小时，这期间实验断了也要有人看。自己开数据库连接。"""
    conn = connect()
    while True:
        try:
            watch_runs(conn)
        except Exception as exc:  # 一轮出错不影响下一轮
            log(f"盯进度出错：{exc!r}")
        time.sleep(TICK_SECONDS)


def tick(conn) -> None:
    rules, error = load_rules()
    rules_alarm(conn, error, rules)
    if rules is None:  # 一份能用的规则都没有：什么任务都不派，等 rules.json 改好
        return
    broken = error is not None  # rules.json 坏着：用上一份能用的规则，只跑零花费的检查，模型任务先挂起
    fire_schedules(conn, rules)
    scan_watches(conn, rules)
    route(conn, rules, checks_only=broken)
    while run_next(conn, rules, checks_only=broken):
        pass


# ---------- 通知 ----------

def notify(title: str, body: str, level: str, footer: str = None) -> None:
    """按 notify_channels 推送。rules.json 写坏时用上一份能用的规则里的渠道，一份都没有时三个渠道都发；
    一个渠道出错只记日志，不耽误别的渠道。"""
    rules, _ = load_rules()
    channels = (rules or {}).get("notify_channels", ["feishu", "macos", "inbox"])
    if "inbox" in channels:
        try:
            INBOX.mkdir(parents=True, exist_ok=True)
            name = f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{os.urandom(3).hex()}.md"  # 同一秒的同名通知不互相覆盖
            text = f"# {title}\n\n{body}\n" + (f"\n{footer}\n" if footer else "")
            (INBOX / name).write_text(text, encoding="utf-8")
        except OSError as exc:
            log(f"写不了收件箱：{exc}")
    if "macos" in channels and not os.environ.get("HUB_NO_MACOS"):
        script = (f"display notification {json.dumps(body.replace(chr(10), ' ')[:180], ensure_ascii=False)} "
                  f"with title \"Auto-Agent\" subtitle {json.dumps(title[:80], ensure_ascii=False)}")
        try:
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"macOS 通知失败：{exc}")
    if "feishu" in channels:
        try:
            feishu(title, body, level, footer)
        except Exception as exc:  # 例如密钥文件写坏了；网络错误 feishu() 自己会记
            log(f"飞书推送失败：{exc}")


def feishu(title: str, body: str, level: str, footer: str = None) -> None:
    secrets = json.loads(SECRETS.read_text(encoding="utf-8")) if SECRETS.is_file() else {}
    webhook = secrets.get("feishu_webhook")
    if not webhook or "在这里" in webhook:
        return
    elements = [{"tag": "div", "text": {"tag": "lark_md", "content": body}}]
    if footer:
        elements += [{"tag": "hr"}, {"tag": "note", "elements": [{"tag": "plain_text", "content": footer}]}]
    payload = {"msg_type": "interactive", "card": {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title},
                   "template": {"decision": "orange", "warning": "orange", "failure": "red",
                                "success": "green"}.get(level, "blue")},
        "elements": elements}}
    if secrets.get("feishu_secret"):
        timestamp = str(int(time.time()))
        digest = hmac.new(f"{timestamp}\n{secrets['feishu_secret']}".encode("utf-8"), b"", hashlib.sha256).digest()
        payload.update(timestamp=timestamp, sign=base64.b64encode(digest).decode("utf-8"))
    request = urllib.request.Request(webhook, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            reply = json.loads(response.read().decode("utf-8") or "{}")
        if reply.get("code", reply.get("StatusCode", 0)) != 0:
            log(f"飞书推送失败：{reply}")
    except Exception as exc:  # 推送失败不影响中台继续运行
        log(f"飞书推送失败：{exc}")


# ---------- 命令行 ----------

def acquire_lock():
    STATE.mkdir(parents=True, exist_ok=True)
    handle = open(STATE / "hub.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return None
    return handle


def stop_on_signals() -> None:
    """launchctl kickstart -k 和 bootout 先发 SIGTERM（实测约 5 秒后强杀），关掉终端发 SIGHUP：都当成退出处理。
    任务另开了会话，中台没了它不会跟着停，所以要走到 run_child 的清理，赶在被强杀之前停掉它的全部进程。"""
    def handler(signum, frame):
        raise SystemExit(128 + signum)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, handler)


def cmd_run(args) -> int:
    lock = acquire_lock()
    if lock is None:
        print("已经有一个中台在运行")
        return 1
    conn = connect()
    stop_on_signals()
    log(f"中台启动，规则文件 {RULES}")
    try:  # 拿到锁以后才看：上次退出时还在跑的任务改成结果不确定。出错也不耽误中台往下跑
        mark_interrupted(conn)
    except Exception as exc:
        log(f"检查上次没跑完的任务时出错：{exc!r}")
    threading.Thread(target=watch_loop, name="watch-runs", daemon=True).start()
    while True:
        try:
            tick(conn)
        except Exception as exc:  # 一轮出错不影响下一轮
            log(f"这一轮出错：{exc!r}")
        time.sleep(TICK_SECONDS)


def cmd_once(args) -> int:
    lock = acquire_lock()
    if lock is None:
        print("已经有一个中台在运行")
        return 1
    stop_on_signals()
    conn = connect()
    watch_runs(conn)
    tick(conn)
    return 0


def cmd_emit(args) -> int:
    emit(connect(), args.source, args.type, args.subject, args.summary, args.link)
    return 0


def cmd_status(args) -> int:
    conn = connect()
    print("最近的事件：")
    for e in conn.execute("select * from events order by id desc limit 10").fetchall():
        print(f"  #{e['id']} {e['created_at']} {e['source']}/{e['type']} {e['subject']}  {e['rule'] or e['status']}")
    print("最近的任务：")
    for t in conn.execute("select * from tasks order by id desc limit 10").fetchall():
        cost = f"  {t['cost_usd']:.2f} 美元" if t["cost_usd"] else "  花费未知" if t["cost_status"] == "unknown" else ""
        resolved = f"（已收尾：{t['resolved_note'][:40]}）" if t["resolved_at"] else ""
        status = "unknown（结果不确定）" if t["status"] == "unknown" else t["status"]
        print(f"  #{t['id']} {status}{resolved}  {t['rule']}  {(t['summary'] or '').splitlines()[0][:60] if t['summary'] else ''}{cost}")
    week = (datetime.datetime.now() - datetime.timedelta(days=7)).isoformat(timespec="seconds")
    unknown = unknown_costs(conn, week)
    if unknown:
        total = conn.execute("select coalesce(sum(cost_usd), 0) from tasks where ended_at >= ?", (week,)).fetchone()[0]
        print(f"最近 7 天花费 {total:.2f} 美元，另有 {unknown} 个任务花费未知（明细：python3 hub/hub.py costs）")
    cmd_inbox(args)
    return 0


def cmd_inbox(args) -> int:
    conn = connect()
    rows = conn.execute("select * from decisions where status = 'open' order by id").fetchall()
    print("等你回复的卡片：" + ("" if rows else "没有"))
    for d in rows:
        print(f"  #{d['id']} {d['title']}\n      回复：python3 hub/hub.py decide {d['id']} {'|'.join(json.loads(d['options']))}")
    unknown = conn.execute("select * from tasks where status = 'unknown' and resolved_at is null order by id").fetchall()
    if unknown:
        print("结果不确定、等你看一眼的任务：")
        for t in unknown:
            print(f"  #{t['id']} {t['rule']}（{t['started_at']} 开始）")
            for line in (t["summary"] or "").splitlines()[1:]:  # 第一行是统一的说明，后面是报告、日志和命令
                print(f"      {line}")
    return 0


def cmd_costs(args) -> int:
    conn = connect()
    now = datetime.datetime.now()
    for label, days in (("最近 24 小时", 1), ("最近 7 天", 7), ("最近 30 天", 30)):
        since = (now - datetime.timedelta(days=days)).isoformat(timespec="seconds")
        total, count = conn.execute("select coalesce(sum(cost_usd), 0), count(*) from tasks "
                                    "where ended_at >= ? and cost_usd > 0", (since,)).fetchone()
        unknown = unknown_costs(conn, since)
        print(f"{label}：{total:.2f} 美元，{count} 个任务" + (f"，另有 {unknown} 个任务花费未知" if unknown else ""))
    print("各规则累计：")
    for row in conn.execute("select rule, sum(cost_usd) as total, count(*) as n from tasks where cost_usd > 0 "
                            "group by rule order by total desc"):
        print(f"  {row['rule']}：{row['total']:.2f} 美元，{row['n']} 个任务")
    print("最贵的 5 个任务：")
    for row in conn.execute("select id, rule, cost_usd, ended_at from tasks where cost_usd > 0 "
                            "order by cost_usd desc limit 5"):
        print(f"  #{row['id']} {row['rule']}：{row['cost_usd']:.2f} 美元（{row['ended_at']}）")
    rows = conn.execute("select id, rule, started_at, usage from tasks where cost_status = 'unknown' "
                        "order by id desc limit 5").fetchall()
    if rows:
        print("花费未知的任务（超时或被打断，没拿到 claude 的最终结果；最近 5 个）：")
        for row in rows:
            tokens = usage_text(json.loads(row["usage"])) if row["usage"] else "没有记录"
            print(f"  #{row['id']} {row['rule']}（{row['started_at']} 开始），已用 token：{tokens}")
    return 0


def cmd_decide(args) -> int:
    if not sys.stdin.isatty():
        print("决策卡片只能由你本人在终端里回复。")
        return 2
    return answer(connect(), args.id, args.option)


def cmd_resolve(args) -> int:
    """给失败或结果不确定的任务补记"已收尾"：状态和原因不改，只加上收尾时间和说明，小镇据此换个颜色显示。"""
    if not sys.stdin.isatty():  # 和 decide 一样：把失败标成已处理是你的判断，Agent 不能替你做
        print("补记只能由你本人在终端里运行。")
        return 2
    note = " ".join(args.note).strip()
    if not note:
        print("请写一句是怎么收尾的。")
        return 2
    conn = connect()
    task = conn.execute("select * from tasks where id = ?", (args.id,)).fetchone()
    if task is None:
        print(f"没有任务 #{args.id}")
        return 1
    if task["status"] not in ("failed", "unknown"):
        print(f"任务 #{args.id} 的状态是 {task['status']}，只有失败或结果不确定的任务才需要补记")
        return 1
    with conn:
        conn.execute("update tasks set resolved_at = ?, resolved_note = ? where id = ?", (stamp(), note, args.id))
    with open(STATE / "hub.log", "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} 任务 #{args.id} 补记为已收尾：{note}\n")
    print(f"已给任务 #{args.id} 补记：{note}")
    return 0


def cmd_test_notify(args) -> int:
    notify("中台测试", "这是一条测试通知。收到就说明通知渠道是通的。", "success")
    print("已发送测试通知")
    return 0


def cmd_install(args) -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    path_value = os.pathsep.join(str(p) for p in SEARCH_PATH)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{sys.executable}</string>
    <string>-I</string>
    <string>{Path(__file__).resolve()}</string>
    <string>run</string>
  </array>
  <key>WorkingDirectory</key><string>{ROOT}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>60</integer>
  <key>StandardOutPath</key><string>{STATE / "hub.log"}</string>
  <key>StandardErrorPath</key><string>{STATE / "hub.log"}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>{path_value}</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
</dict>
</plist>
""", encoding="utf-8")
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], capture_output=True, text=True)
    if r.returncode != 0:
        print(f"启动后台服务失败：{r.stderr.strip()}")
        return 1
    print(f"已安装并启动后台服务 {LABEL}，日志在 {STATE / 'hub.log'}")
    return 0


def cmd_uninstall(args) -> int:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    if PLIST.exists():
        PLIST.unlink()
    print(f"已停止并卸载后台服务 {LABEL}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-Agent 自动化中台")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler in [("run", cmd_run), ("once", cmd_once), ("status", cmd_status), ("inbox", cmd_inbox),
                          ("costs", cmd_costs),
                          ("test-notify", cmd_test_notify), ("install", cmd_install), ("uninstall", cmd_uninstall)]:
        sub.add_parser(name).set_defaults(handler=handler)
    emit_parser = sub.add_parser("emit")
    emit_parser.add_argument("source")
    emit_parser.add_argument("type")
    emit_parser.add_argument("subject")
    emit_parser.add_argument("--summary", default="")
    emit_parser.add_argument("--link", default="")
    emit_parser.set_defaults(handler=cmd_emit)
    decide_parser = sub.add_parser("decide")
    decide_parser.add_argument("id", type=int)
    decide_parser.add_argument("option")
    decide_parser.set_defaults(handler=cmd_decide)
    resolve_parser = sub.add_parser("resolve")
    resolve_parser.add_argument("id", type=int)
    resolve_parser.add_argument("note", nargs="+")
    resolve_parser.set_defaults(handler=cmd_resolve)
    args = parser.parse_args()
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
