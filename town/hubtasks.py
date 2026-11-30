#!/usr/bin/env python3
"""中台的模型任务在对话亭里的对话口（你 11-06 要的：“每个 skill 做对应项目时应该有个独立的对话口……我也能实时看到 Claude 在做什么”）。

中台用 claude -p 跑模型任务，stream-json 边跑边写进 hub/state/logs/task-<编号>.jsonl（补丁 r3）。这里只读这份日志、hub.db 和
rules.json，每个任务画成一段对话；hub.py 不用改，任务怎么跑、有什么权限都和原来一样。-p 不接受输入，所以跑的时候只能看；
跑完会话还在，能在终端接着说（chat.py）。

只取 Claude 的文字、用了哪些工具（只写对象，命令原文不进页面，和对话亭一样）、权限挡下的步骤和最后的结果；思考、工具结果、
子任务里面的内容都不要。清洗由 chat.py 做。只读，有大小上限，按修改时间缓存。只用标准库。
"""

import collections
import datetime
import json
import os
import re
import sqlite3
import threading
from pathlib import Path

LOG_DIR = ("hub", "state", "logs")
TAIL_BYTES = 32 * 1024 * 1024   # 再大的日志也只读最后这么多
MAX_TASKS = 60
MAX_MESSAGES = 400
MAX_TEXT = 40000
CACHE_SIZE = 16
TASK_ID = re.compile(r"^hub-(\d{1,9})$")

_cache = collections.OrderedDict()
_lock = threading.Lock()


def log_path(root, task_id) -> Path:
    return Path(root).joinpath(*LOG_DIR) / f"task-{int(task_id)}.jsonl"


def read_tasks(root, task_id=None) -> list:
    """hub.db 里的任务（只读连接），新的在前，连着触发它的事件的对象。读不了就是空的。"""
    path = Path(root) / "hub" / "state" / "hub.db"
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        conn.row_factory = sqlite3.Row
        sql = ("select t.id, t.rule, t.status, t.created_at, t.started_at, t.ended_at, t.cost_usd, t.summary, t.session_id, e.subject from tasks t "
               "left join events e on e.id = t.event_id ")
        if task_id is not None:
            return [dict(row) for row in conn.execute(sql + "where t.id = ?", (int(task_id),))]
        return [dict(row) for row in conn.execute(sql + "order by t.id desc limit ?", (MAX_TASKS * 4,))]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def read_rules(root) -> dict:
    """rules.json 里的规则：{名字: 规则}。写坏了就是空的（只用来显示）。"""
    try:
        doc = json.loads((Path(root) / "hub" / "rules.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = doc.get("rules") if isinstance(doc, dict) else None
    return {r["name"]: r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("name"), str)}


def _moment(value):
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _entries(path: Path) -> tuple:
    size = os.path.getsize(path)
    rows = []
    with open(path, "rb") as handle:
        cut = size > TAIL_BYTES
        if cut:
            handle.seek(size - TAIL_BYTES)
            handle.readline()  # 半行不要
        for raw in handle:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue  # 正在写的最后半行
            if isinstance(entry, dict):
                rows.append(entry)
    return rows, cut


def _parse(path: Path, detail) -> dict:
    rows, cut = _entries(path)
    out = {"session": None, "model": None, "cut": cut, "messages": []}
    messages = out["messages"]
    current, by_tool = None, {}
    last_at = None

    def reply(at):
        nonlocal current
        current = {"role": "assistant", "text": "", "at": at, "tools": [], "cost_usd": None, "duration_ms": None, "is_error": False, "error": None}
        messages.append(current)
        return current

    for entry in rows:
        kind, sub = entry.get("type"), entry.get("subtype")
        if isinstance(entry.get("session_id"), str) and out["session"] is None:
            out["session"] = entry["session_id"]
        at = _moment(entry.get("timestamp")) or last_at
        last_at = at or last_at
        if kind == "system" and sub == "init":
            out["model"] = entry.get("model") if isinstance(entry.get("model"), str) else None
            continue
        if entry.get("parent_tool_use_id"):
            continue  # 子任务里面的
        body = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        blocks = body.get("content") if isinstance(body.get("content"), list) else []
        if kind == "assistant":
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                    item = {"name": block["name"], "detail": detail(block["name"], block.get("input")), "error": False}
                    (current or reply(at))["tools"].append(item)
                    current["at"] = at
                    if isinstance(block.get("id"), str):
                        by_tool[block["id"]] = item
                elif block.get("type") == "text" and str(block.get("text") or "").strip():
                    target = current or reply(at)
                    target["text"] = str(block["text"]).strip()[:MAX_TEXT]
                    target["at"] = at
                    current = None  # 文字出来这一条就收口，后面的工具另起一条
        elif kind == "user":
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error") and block.get("tool_use_id") in by_tool:
                    by_tool[block["tool_use_id"]]["error"] = True
        elif kind == "system" and sub == "permission_denied":
            if entry.get("tool_use_id") in by_tool:
                by_tool[entry["tool_use_id"]]["error"] = True
            messages.append({"role": "note", "text": f"权限挡下了一步：{str(entry.get('tool_name') or '工具')[:40]}", "at": at})
            current = None
        elif kind == "system" and sub == "task_started" and entry.get("task_type") != "local_bash":
            messages.append({"role": "note", "text": f"子任务开始：{str(entry.get('description') or '')[:80]}", "at": at})
            current = None
        elif kind == "result":
            last = next((m for m in reversed(messages) if m["role"] == "assistant"), None)
            if last is None or (not last["text"] and entry.get("result")):
                last = last or reply(at)
                last["text"] = str(entry.get("result") or "").strip()[:MAX_TEXT]
            last["cost_usd"] = entry.get("total_cost_usd") if isinstance(entry.get("total_cost_usd"), (int, float)) else None
            last["duration_ms"] = entry.get("duration_ms") if isinstance(entry.get("duration_ms"), (int, float)) else None
            if entry.get("is_error"):
                last["is_error"] = True
                last["error"] = str(entry.get("result") or sub or "出错了")[:300]
            current = None
    if len(messages) > MAX_MESSAGES:
        del messages[:len(messages) - MAX_MESSAGES]
        out["cut"] = True
    return out


def read_log(path, detail) -> dict:
    """一个任务的日志：{session, model, cut, messages[...]}。detail(工具名, 输入) 给一句话说明。没有日志返回 None。"""
    path = Path(path)
    try:
        info = os.stat(path)
    except OSError:
        return None
    sign = (info.st_mtime_ns, info.st_size)
    with _lock:
        hit = _cache.get(path)
        if hit and hit[0] == sign:
            _cache.move_to_end(path)
            return hit[1]
    try:
        value = _parse(path, detail)
    except OSError:
        return None
    with _lock:
        _cache[path] = (sign, value)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return value


def project_home(root, subject):
    """这个任务归哪个项目：对象是协议的话，协议写的简报开头写着项目的家。认不出来返回 None。"""
    if not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", subject):
        return None
    try:
        spec = json.loads((Path(root) / "experiments" / subject / "protocol.json").read_text(encoding="utf-8"))
        brief = spec.get("brief") if isinstance(spec, dict) else None
        if not isinstance(brief, str) or not re.fullmatch(r"research/briefs/[\w.-]+\.md", brief):
            return None
        text = (Path(root) / brief).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    found = re.search(r"^- 项目的家[：:][ \t]*(/[^，,\s]+)", text, re.M)
    return found.group(1) if found else None
