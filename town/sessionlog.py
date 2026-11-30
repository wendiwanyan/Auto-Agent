#!/usr/bin/env python3
"""Claude 的会话记录里终端那边的轮次：窗口和终端是同一段会话，对话亭的窗口要看得到你在终端里说了什么（你 11-06 要的）。

记录在 <配置目录>/projects/<目录名>/<会话编号>.jsonl，每行一条。小镇的窗口用 claude -p 跑（entrypoint 是 sdk-cli），那些轮
小镇自己有记录，这里跳过；别的（终端里是 cli）只在这里有。只取你打的字、Claude 的文字回答和用过哪些工具；思考、工具结果、
注入的块（<system-reminder> 这类）、子任务、压缩总结都不要。只读，有大小上限，按修改时间缓存。只用标准库。
"""

import collections
import datetime
import json
import os
import re
import threading
from pathlib import Path

TAIL_BYTES = 32 * 1024 * 1024   # 再大的记录也只读最后这么多
MAX_TURNS = 400                 # 窗口里最多显示这么多条
MAX_TEXT = 40000                # 一条最多这么长
CACHE_SIZE = 32
WINDOW_ENTRYPOINTS = (None, "sdk-cli")
# 用户消息里不是你说的话（和 project-docs 的 recall.py 同一套口径）
INJECTED = re.compile(r"<(system-reminder|artifact-view-context|local-command-caveat|user-prompt-submit-hook"
                      r"|ide_opened_file|ide_selection|ide_diagnostics)\b[^>]*>.*?</\1\s*>", re.S)
NOT_YOURS = ("<local-command", "<bash-", "[Request interrupted", "<task-notification", "<scheduled-task", "<cross-session",
             "<agent-message", "<side-sessions", "This session is being continued", "Another Claude session sent a message",
             "Background (from the session", "Task (from the session", "[Usage limit", "[Earlier usage-limit", "The app was quit while")
COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.S)
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)

_cache = collections.OrderedDict()
_lock = threading.Lock()


def folder_name(cwd) -> str:
    """CLI 给一个工作目录起的记录目录名：除了字母数字都换成横线。"""
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def session_file(config_dir, cwd, session):
    """这个目录里这段会话的记录文件，没有返回 None。--resume 也只在当前目录的记录里找，所以不去别的目录找。"""
    path = Path(config_dir) / "projects" / folder_name(cwd) / f"{session}.jsonl"
    return path if path.is_file() else None


def _blocks(content) -> list:
    return content if isinstance(content, list) else [{"type": "text", "text": content}] if isinstance(content, str) else []


def user_text(entry: dict):
    """一条 type=user 的记录里你说的话；不是你说的（工具结果、注入的、通知、别的会话转来的）返回 None。"""
    if entry.get("isMeta") or entry.get("isSidechain") or entry.get("isCompactSummary"):
        return None
    if entry.get("turnOrigin") not in (None, "human") or entry.get("promptSource") not in (None, "typed"):
        return None
    blocks = _blocks((entry.get("message") or {}).get("content"))
    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks):
        return None
    text = "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    text = INJECTED.sub("", text).strip()
    if not text or text.startswith(NOT_YOURS):
        return None
    command = COMMAND.search(text)
    if command:
        args = COMMAND_ARGS.search(text)
        return f"{command.group(1).strip()} {args.group(1).strip() if args else ''}".strip()
    return text


def _moment(value):
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _lines(path: Path) -> tuple:
    """记录的每一行（只留可能有用的），和前面有没有没读到的。"""
    size = os.path.getsize(path)
    with open(path, "rb") as handle:
        cut = size > TAIL_BYTES
        if cut:
            handle.seek(size - TAIL_BYTES)
            handle.readline()  # 半行不要
        rows = []
        for raw in handle:
            if b'"user"' not in raw and b'"assistant"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("type") in ("user", "assistant"):
                rows.append(entry)
    return rows, cut


def _parse(path: Path) -> tuple:
    rows, cut = _lines(path)
    turns, reply = [], None

    def flush():
        nonlocal reply
        if reply and (reply["parts"] or reply["tools"]):
            turns.append({"role": "assistant", "text": "\n\n".join(reply["parts"])[:MAX_TEXT], "at": reply["at"],
                          "uuid": reply["uuid"], "tools": reply["tools"]})
        reply = None

    for entry in rows:
        at = _moment(entry.get("timestamp"))
        if at is None or entry.get("isSidechain"):
            continue
        if entry.get("entrypoint") in WINDOW_ENTRYPOINTS:  # 窗口跑的：小镇自己有记录
            flush()
            continue
        if entry["type"] == "user":
            text = user_text(entry)
            if text:
                flush()
                turns.append({"role": "user", "text": text[:MAX_TEXT], "at": at, "uuid": str(entry.get("uuid") or ""), "tools": []})
            continue
        if entry.get("isApiErrorMessage"):
            continue
        if reply is None:
            reply = {"parts": [], "tools": [], "at": at, "uuid": str(entry.get("uuid") or "")}
        reply["at"] = at
        for block in _blocks((entry.get("message") or {}).get("content")):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and str(block.get("text") or "").strip():
                reply["parts"].append(str(block["text"]).strip())
            elif block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                reply["tools"].append(block["name"])
    flush()
    dropped = max(0, len(turns) - MAX_TURNS)
    return turns[dropped:], bool(cut or dropped)


def terminal_turns(path) -> tuple:
    """这段会话里不是窗口跑的那些轮，按时间排好：([{role, text, at, uuid, tools}], 前面有没有没显示的)。读不了就是空的。"""
    path = Path(path)
    try:
        info = os.stat(path)
    except OSError:
        return [], False
    sign = (info.st_mtime_ns, info.st_size)
    with _lock:
        hit = _cache.get(path)
        if hit and hit[0] == sign:
            _cache.move_to_end(path)
            return hit[1]
    try:
        value = _parse(path)
    except OSError:
        return [], False
    with _lock:
        _cache[path] = (sign, value)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return value


def first_words(path):
    """这段会话里你在终端说的第一句（终端里开的对话用它当标题）。"""
    turns, _ = terminal_turns(path)
    return next((t["text"] for t in turns if t["role"] == "user"), None)
