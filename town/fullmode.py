#!/usr/bin/env python3
"""对话亭「完整模式」的规矩：小镇当宿主时用到的纯函数和两份小存档。只用标准库，不导入 chat.py（chat.py 导入这里）。

- 小镇自己的 hook（town_bash、town_write、town_read、town_web）：在 CLI 的权限判断之前跑，每种模式都跑
  （实测 claude 2.1.311：block 和 ask 都盖得过项目 hook 的 allow）。按字面认，绕得开：真正的防线是
  非只读的操作每条都弹给用户看原文；hook 负责让最要紧的几类就算点了"允许"也跑不了。
- 确认卡的显示内容：CLI 发来的输入原样给页面（input_json），另给按工具整理的几段；看不见的字符变成看得见的记号。
- 回答的清洗：小镇发给 CLI 的回答只留 destination "session" 的规则，不许 setMode、addDirectories。
- 房间里会替用户放行或自动运行的东西（hook、allow 规则、MCP、agent 的 permissionMode、*Helper）：只读清点、算指纹。
- 小镇给房间加的目录（--add-dir 的资料库；总体管理读的家目录只给读的规则，不当工作目录）：hook、自动接受、保护和
  房间目录一样，也进清单和指纹；家目录里不是 docs/ 下 Markdown 的写，hook 回 ask。
- 浏览器配对（HttpOnly cookie）和每个房间"同意过完整模式"：存在 town/state/ 下，房间改不了。
"""

import collections
import datetime
import glob as _glob
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import stat
import subprocess
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

# 四个人工节点的批准脚本名（评审复核 M1：gate 必须保持硬拦，不许降成问）
GATE_SCRIPTS = ("approve_statement.py", "approve_protocol.py")
GATE_REASON = "四个人工节点和中台拍板只能用户本人做（小镇待办的审批台或终端）。"
# 驾驶引擎（autopilot/README.md）：签授权书、回答红线问题、否决、留话只归用户本人；代批只由引擎调用；迁移只能用户本人运行
AUTOPILOT_REASON = "签授权书、回答红线问题、否决、留话只能用户本人做（小镇的悬浮岛、待办或终端）；代批和迁移不归这里的 Claude 运行。"
AUTOPILOT_CMD = re.compile(r"charter\.py\b[^;&|\n]*\b(?:un)?sign\b|engine\.py\b[^;&|\n]*\b(?:answer|veto|say)\b|\bdelegate\.py\b"
                           r"|autopilot[^;&|\n]*\bmigrate\.py\b|apply-user\.(?:py|command)\b")
# 去掉通配/字符类/花括号/引号后仍连着 appr…(statement|protocol)：approve_statement、appr*e_statement、
# appro[v][e]_statement、appro?e_statement 都认（appr 恒在，中间最多 10 个通配/字符类字符）
GATE_OBFUSCATED = re.compile(r"appr[\w?*\[\]{},.\-]{0,10}(?:statement|protocol)")


def _expand_braces(token: str, limit: int = 64) -> list:
    """展开 shell 的花括号 {a,b}（一层层来，有上限），好让 {x,appro}ve_protocol.py 这类也能解析到真实文件名。"""
    match = re.search(r"\{([^{}]*)\}", token)
    if not match or "," not in match.group(1):
        return [token]
    out = []
    for part in match.group(1).split(","):
        out.extend(_expand_braces(token[:match.start()] + part + token[match.end():], limit))
        if len(out) >= limit:
            break
    return out[:limit]

# ---------- 常量（town/config.json 冻结，开关和上限都写在代码里） ----------

FULL_PROFILE = "full"
FULL_LABEL = "完整模式（和终端一样）"
MODES = ("auto", "manual", "acceptEdits", "plan")
MODE_LABELS = {"auto": "自动（auto）", "manual": "每步都问", "acceptEdits": "自动接受改文件", "plan": "只做计划"}
ASK_WAIT_S = 900            # 一个确认最多等 15 分钟，到时替用户拒绝
ASK_MAX_BYTES = 2 * 1024 * 1024  # 要确认的内容超过这么多：确认框显示不全，直接拒绝
HANDSHAKE_S = 10.0
WALL_S = 4 * 3600           # 一个完整模式作业的墙钟上限（含后台任务）
CLOSE_WAIT_S = 15.0         # 关掉标准输入后最多等这么久
TERM_GRACE_S = 12.0         # 先 SIGTERM，至少等这么久让 CLI 清掉后台命令，再 SIGKILL（实测 SIGKILL 会留下孤儿）
QUIET_S = 1.0               # 顶层 result 之后安静这么久、没有新一轮，才收尾
BACKGROUND_MAX = 3          # 只剩后台任务的作业另算名额，最多这么多个
INTERRUPT_KILL_S = 5.0      # 打断以后这么久还没停：全部停掉
MAX_WORDS = 4000            # 拒绝原因、"再改改"、自己写的回答最多这么多字
MAX_RULE_CHARS = 300        # "这一轮里同样的命令不再问"只给这么短的命令
MEMORY_WRITES = "ask"       # 房间改自动记忆：ask = 每次问用户（建议），block = 一律不许（§17 第 2 条，用户定）
# 完整模式默认开给哪些房间：auto_agent（小镇自己的目录）最后单独开（评审 B10，用户定）
EXCLUDED_ROOMS = ("auto_agent",)
PAIR_COOKIE = "town_pair"
PAIR_MAX_AGE_S = 30 * 24 * 3600
PAIR_CODE_TTL_S = 180
PAIR_START_GAP_S = 10
PAIR_MAX_TRIES = 5          # 一个配对码最多试这么多次
PAIR_MAX_FAILS = 30         # 一个时间窗里错这么多次就临时退避（不是锁到重启，评审 M3）
PAIR_FAIL_WINDOW_S = 300    # 退避的时间窗：窗口过了自动解锁
PAIR_START_WINDOW_S = 60    # "配对"点击的限流窗口
PAIR_START_MAX = 6          # 一个限流窗里最多弹这么多次系统配对框（评审 M3，少被骚扰）
PAIR_MAX_KEPT = 10
CONSENT_FILE = "chat-consent.json"
PAIRS_FILE = "chat-pairs.json"
OFF_FILE = "full-mode.off"
INVENTORY_MAX_BYTES = 256 * 1024
TEXT_CAP = 64 * 1024        # 记录里的副本：每个字符串最多这么多字

ASK_KINDS = ("permission", "question", "plan")
DECISIONS = {
    "permission": ("allow", "allow_turn", "deny", "deny_stop"),
    "question": ("answer", "skip", "gate", "stop"),
    "plan": ("approve", "revise", "stop"),
}
TOOL_LABELS = {"Bash": "运行命令", "Edit": "改文件", "MultiEdit": "改文件", "Write": "写文件", "NotebookEdit": "改笔记本",
               "WebFetch": "看网页", "Read": "读文件", "Grep": "搜文件", "Glob": "找文件", "AskUserQuestion": "提问",
               "ExitPlanMode": "计划审批", "Agent": "子任务", "Task": "子任务", "WebSearch": "网上搜索",
               "Skill": "用 skill"}
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# A5：这些永远弹卡（被 CLAUDE.md 导入、以后每个会话都会载入，或者被当成"用户定过的事"）
ALWAYS_ASK_DOCS = ("docs/decisions.md", "docs/now.md", "docs/evidence.md", "docs/project.md", "docs/map.md")
# A5：auto_agent 房间里中台无人值守地跑的目录，改动也不自动接受
ALWAYS_ASK_AA_DIRS = ("hub/", "experiments/", ".github/")
# Auto-Agent 里命令改不了的目录（town_bash 按字面拦）：小镇、登记、冻结的工具、lean、中台，和驾驶引擎
# （autopilot/：引擎和代批的代码、政策、授权书和签字记录、你给引擎的话 state/inbox/——能写就能替你回答红线问题）
PROTECTED_AA_DIRS = ("town", "portfolio", "tools", "lean", "hub", "autopilot")

# ---------- 看不见的字符 ----------

INVISIBLE_KINDS = {"control": "控制字符", "bidi": "双向文字控制符", "zero": "零宽字符", "format": "格式字符",
                   "space": "特殊空格", "private": "私用区字符", "marker": "和记号长得一样的字符"}
BIDI = set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A)) | {0x200E, 0x200F, 0x061C}
ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF}
MARKER_LOOKALIKES = {"⟨", "⟩", "↵", "⇥"}  # 小镇自己用的记号：原文里有就照码位标出来，免得和记号混在一起
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]")


def _code(ch: str) -> str:
    return f"⟨U+{ord(ch):04X}⟩"


def mark_invisible(text) -> tuple:
    """看不见的字变看得见：返回 (显示用的字, 出现过的种类列表)。换行照常换行、行尾标 ↵；制表符画成 ⇥；
    回车 ⟨CR⟩；其余控制字符、双向控制符、零宽字符、格式字符、特殊空格、私用区字符写成 ⟨U+XXXX⟩。"""
    text = str(text if text is not None else "")
    out, kinds = [], []

    def note(kind):
        label = INVISIBLE_KINDS[kind]
        if label not in kinds:
            kinds.append(label)

    for ch in text:
        cp = ord(ch)
        if ch == "\n":
            out.append("↵\n")
            continue
        if ch == "\t":
            out.append("⇥")
            continue
        if ch == "\r":
            out.append("⟨CR⟩")
            note("control")
            continue
        if ch in MARKER_LOOKALIKES:
            out.append(_code(ch))
            note("marker")
            continue
        category = unicodedata.category(ch)
        if cp in BIDI:
            out.append(_code(ch))
            note("bidi")
        elif cp in ZERO_WIDTH:
            out.append(_code(ch))
            note("zero")
        elif category in ("Cc", "Cs"):
            out.append(_code(ch))
            note("control")
        elif category in ("Cf", "Zl", "Zp"):
            out.append(_code(ch))
            note("format")
        elif category == "Zs" and ch not in (" ", "　"):
            out.append(_code(ch))
            note("space")
        elif category == "Co":
            out.append(_code(ch))
            note("private")
        else:
            out.append(ch)
    shown = "".join(out)
    if shown.endswith("↵\n"):
        shown = shown[:-1]  # 最后一个换行只留记号，不多画一个空行
    return shown, kinds


def strip_ansi(text) -> str:
    return ANSI.sub("", str(text or ""))


def input_json(tool_input) -> str:
    """发给页面的原文：不排序、不删字段。"""
    return json.dumps(tool_input if tool_input is not None else {}, ensure_ascii=False, indent=2)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _view(label, value, *, note=None):
    shown, kinds = mark_invisible(value)
    item = {"label": label, "shown": shown, "warnings": kinds}
    if note:
        item["note"] = note
    return item


def home_label(path, home) -> str:
    text = str(path)
    home = str(home)
    if text == home:
        return "~"
    if text.startswith(home + os.sep):
        return "~/" + text[len(home) + 1:]
    return text


def ask_views(tool: str, data, *, cwd, home, real_target=None, diff=None) -> list:
    """按工具整理的几段（显示用；完整原文另在 input_json）。"""
    data = data if isinstance(data, dict) else {}
    views = []
    if tool == "Bash":
        views.append(_view("命令", data.get("command", "")))
        if data.get("description"):
            views.append(_view("Claude 写的说明（不一定准）", data.get("description")))
        if data.get("timeout") is not None:
            views.append(_view("超时（毫秒）", data.get("timeout")))
        if data.get("run_in_background"):
            views.append(_view("放到后台跑", "是：这一轮结束后它还可能在跑，小镇看得见、停得掉"))
    elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Read"):
        path = data.get("file_path") or data.get("notebook_path") or ""
        views.append(_view("文件", home_label(path, home)))
        if real_target and real_target != os.path.normpath(str(path)):
            views.append(_view("真实目标（顺着链接）", home_label(real_target, home), note="请求的路径是一个链接"))
        if tool == "Edit":
            views.append(_view("改前", data.get("old_string", "")))
            views.append(_view("改后", data.get("new_string", "")))
            if data.get("replace_all"):
                views.append(_view("全部替换", "是"))
        elif tool == "MultiEdit":
            for i, edit in enumerate(data.get("edits") or []):
                edit = edit if isinstance(edit, dict) else {}
                views.append(_view(f"第 {i + 1} 处 改前", edit.get("old_string", "")))
                views.append(_view(f"第 {i + 1} 处 改后", edit.get("new_string", "")))
        elif tool == "Write":
            if diff:
                views.append(_view("和现在的文件比（- 删掉 / + 加上）", diff))
            views.append(_view("全文", data.get("content", "")))
        elif tool == "NotebookEdit":
            for key, label in (("cell_id", "单元"), ("edit_mode", "方式"), ("new_source", "新内容")):
                if data.get(key) is not None:
                    views.append(_view(label, data.get(key)))
    elif tool == "WebFetch":
        views.append(_view("完整网址", data.get("url", "")))
        if data.get("prompt"):
            views.append(_view("要它看什么", data.get("prompt")))
    elif tool in ("Grep", "Glob"):
        for key in ("pattern", "path", "glob"):
            if data.get(key):
                views.append(_view(key, data.get(key)))
    else:
        views.append(_view("完整输入", input_json(data)))
    return views


def all_warnings(views, *extra_texts) -> list:
    found = []
    for view in views:
        for kind in view.get("warnings") or []:
            if kind not in found:
                found.append(kind)
    for text in extra_texts:
        for kind in mark_invisible(text)[1]:
            if kind not in found:
                found.append(kind)
    return found


def question_views(questions) -> tuple:
    """提问框的每道题：(整理好的题目列表, 问题描述)。问题描述不是 None 时这张卡不能答（只能跳过或停下）。"""
    out, problem = [], None
    if not isinstance(questions, list) or not questions:
        return [], "提问框里没有问题"
    for i, q in enumerate(questions):
        q = q if isinstance(q, dict) else {}
        options = []
        seen = set()
        for o in q.get("options") or []:
            o = o if isinstance(o, dict) else {}
            label = o.get("label")
            if not isinstance(label, str) or not label.strip():
                problem = problem or f"第 {i + 1} 题有空的选项"
                continue
            key = unicodedata.normalize("NFKC", label).strip().casefold()
            if key in seen:
                problem = problem or f"第 {i + 1} 题有两个一样的选项（{label[:40]}）"
            seen.add(key)
            shown, kinds = mark_invisible(label)
            desc_shown, desc_kinds = mark_invisible(o.get("description") or "")
            options.append({"label": label, "shown": shown, "description": desc_shown,
                            "warnings": kinds + [k for k in desc_kinds if k not in kinds]})
        question = q.get("question") if isinstance(q.get("question"), str) else ""
        if not question.strip():
            problem = problem or f"第 {i + 1} 题没有问题文字"
        q_shown, q_kinds = mark_invisible(question)
        h_shown, h_kinds = mark_invisible(q.get("header") or "")
        out.append({"q": i, "question": question, "shown": q_shown, "header": h_shown,
                    "multiSelect": q.get("multiSelect") is True, "options": options,
                    "warnings": q_kinds + [k for k in h_kinds if k not in q_kinds]})
    return out, problem


# ---------- 回答的清洗 ----------

def sanitize_decision(decision, kind="permission") -> dict:
    """发给 CLI 之前最后一道：只留 session 的放行规则；不许 setMode、addDirectories、replaceRules、removeRules；
    deny 一定带 message；updatedInput 只给提问框。"""
    if not isinstance(decision, dict) or decision.get("behavior") not in ("allow", "deny"):
        return {"behavior": "deny", "message": "小镇没算出合法的回答，这一步不做。"}
    if decision["behavior"] == "deny":
        out = {"behavior": "deny", "message": str(decision.get("message") or "用户拒绝了这一步。")}
        if decision.get("interrupt") is True:
            out["interrupt"] = True
        return out
    out = {"behavior": "allow"}
    if kind == "question" and isinstance(decision.get("updatedInput"), dict):
        out["updatedInput"] = decision["updatedInput"]
    rules = []
    for update in decision.get("updatedPermissions") or []:
        if not isinstance(update, dict) or update.get("type") != "addRules":
            continue
        if update.get("destination") != "session" or update.get("behavior") != "allow":
            continue
        for rule in update.get("rules") or []:
            if (isinstance(rule, dict) and rule.get("toolName") in ("Bash", "WebFetch")
                    and isinstance(rule.get("ruleContent"), str) and rule["ruleContent"]):
                rules.append({"toolName": rule["toolName"], "ruleContent": rule["ruleContent"]})
    if rules:
        out["updatedPermissions"] = [{"type": "addRules", "rules": rules, "behavior": "allow", "destination": "session"}]
    return out


WEB_DOMAIN = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
                        r"\.[a-z]{2,63}$")
RULE_UNSAFE = set("*?[]{}()$`;&|<>\\\n\r\t'\"!#~")


def turn_rule(tool: str, data, reason_type, hook_verdict) -> tuple:
    """"这一轮里同样的不再问"的规则：(规则对象, 显示用的原文) 或 (None, None)。
    只给一条简单的 Bash 命令（不超过 300 字、没有通配和 shell 特殊字符、hook 没有意见）或者一个网站。"""
    data = data if isinstance(data, dict) else {}
    if reason_type in ("safetyCheck", "classifier", "hook", "mode"):
        return None, None
    if tool == "Bash":
        command = data.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > MAX_RULE_CHARS:
            return None, None
        if any(ch in RULE_UNSAFE for ch in command) or mark_invisible(command)[1] or hook_verdict:
            return None, None
        if command != command.strip() or "  " in command:
            return None, None
        return {"toolName": "Bash", "ruleContent": command}, f"Bash({command})"
    if tool == "WebFetch":
        try:
            host = (urlsplit(str(data.get("url") or "")).hostname or "").lower().rstrip(".")
        except ValueError:
            return None, None
        if not WEB_DOMAIN.match(host) or host.endswith(".localhost"):
            return None, None
        return {"toolName": "WebFetch", "ruleContent": f"domain:{host}"}, f"WebFetch(domain:{host})"
    return None, None


# ---------- 路径规则（gitignore 风格，不分大小写；和 claude 2.1.311 的规则语义一样） ----------

_RULE_CACHE = {}


def rule_regex(pattern: str):
    hit = _RULE_CACHE.get(pattern)
    if hit is not None:
        return hit
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    compiled = re.compile("^" + out + "$", re.IGNORECASE)
    _RULE_CACHE[pattern] = compiled
    return compiled


def rel_inside(path: str, base: str):
    """path 在 base 里面时返回相对路径（POSIX 写法），否则 None。"""
    try:
        if os.path.normcase(path) == os.path.normcase(base):
            return ""
        rel = os.path.relpath(path, base)
    except ValueError:
        return None
    if rel == ".." or rel.startswith(".." + os.sep) or os.path.isabs(rel):
        return None
    return rel.replace(os.sep, "/")


def resolve_target(path, cwd) -> tuple:
    """(字面上的绝对路径, 真实路径)。不存在的路径按能解析的部分算（os.path.realpath 本来就这样）。"""
    text = str(path or "")
    if text.startswith("~"):
        text = os.path.expanduser(text)
    literal = os.path.normpath(text if os.path.isabs(text) else os.path.join(cwd, text))
    try:
        real = os.path.realpath(literal)
    except (OSError, ValueError):
        real = literal
    return literal, real


def home_doc_ok(rel) -> bool:
    """总体管理在项目家目录里能改的：docs/ 下的 Markdown（rel 是相对家目录的 POSIX 路径）。和 chat.HOME_DOCS_ALLOW
    （docs/**/*.md）、HOME_DOCS_DENY（docs/**/*.md/*：名字叫 x.md 的目录里的文件不算）一个口径，只会更严：
    路径中间任何一级叫 *.md 都不算。"""
    parts = str(rel or "").split("/")
    if len(parts) < 2 or parts[0].lower() != "docs" or any(p in ("", ".", "..") for p in parts):
        return False
    return parts[-1].lower().endswith(".md") and not any(p.lower().endswith(".md") for p in parts[1:-1])


class Context:
    """一次完整模式作业里 hook 要用的东西（路径都是这一轮 claude 子进程看到的：HOME、CLAUDE_CONFIG_DIR 取自它的环境）。
    extra_dirs：小镇给这个房间加的目录（chat.ChatManager.extra_dirs：资料库 library、总体管理读的家目录 home）。
    hook、自动接受、保护对它们和房间目录一样（受保护的名字、硬链接、链接的真实目标）；家目录里自动接受只认 docs/ 下的
    Markdown（home_doc_ok），别的写 hook 一律回 ask（评审 M1）。所有房间目录和额外目录里的固定文档、这些目录
    CLAUDE.md 的 @导入（imports）永远弹卡。"""

    def __init__(self, *, room, rooms, project_root, home, config_dir, frozen, protected, port=None, strict=False,
                 memory=MEMORY_WRITES, imports=(), extra_dirs=()):
        self.room = room
        self.cwd = os.path.realpath(room["cwd"])
        self.room_key = room["key"]
        self.home = os.path.realpath(str(home))
        self.home_label = str(home)
        self.config_dir = os.path.realpath(str(config_dir))
        self.config_dirs = sorted({self.config_dir, os.path.join(self.home, ".claude")})
        self.project = sorted({str(project_root).rstrip("/"), os.path.realpath(project_root)})
        self.project_real = os.path.realpath(project_root)
        self.room_dirs = sorted({os.path.realpath(r["cwd"]) for r in rooms} | {self.cwd})
        self.extras = [(os.path.realpath(str(x["path"])), "library" if x.get("kind") == "library" else "home")
                       for x in extra_dirs or ()]
        self.extra_paths = sorted({path for path, _ in self.extras})
        env_root = os.environ.get("AUTOAGENT_PROJECTS_ROOT", "").strip()
        proj_root = os.path.expanduser(env_root) if env_root else os.path.join(self.home, "projects")
        self.protected_bases = sorted(set(self.room_dirs) | set(self.project) | {proj_root, os.path.realpath(proj_root)}
                                      | set(self.extra_paths))
        self.doc_bases = sorted(set(self.room_dirs) | set(self.extra_paths))  # 固定文档永远弹卡的范围
        self.frozen = tuple(frozen)
        self.protected = tuple(protected)
        self.port = port
        self.strict = bool(strict)
        self.memory = memory
        self.imports = {os.path.normcase(p) for p in imports}
        self.is_project_room = self.cwd == self.project_real
        # 评审 H4：房间（和额外目录）的 .git/config 里有会执行程序的项
        self.git_exec_config = any(git_config_has_exec(path) for path in [self.cwd] + self.extra_paths)

    def in_work_dirs(self, path) -> bool:
        """在房间目录或小镇加的目录（资料库、家目录）里面（不含这些目录本身）。"""
        return any(rel_inside(path, base) for base in [self.cwd] + self.extra_paths)

    def _edit_area(self, candidate):
        """自动接受改文件的范围：房间目录和资料库里 → None；总体管理的家目录里只有 docs/ 下的 Markdown → None；
        别的返回原因。"""
        if rel_inside(candidate, self.cwd):
            return None
        for path, kind in self.extras:
            rel = rel_inside(candidate, path)
            if not rel:
                continue
            if kind == "library" or home_doc_ok(rel):
                return None
            return "总体管理在项目家目录里只自动接受 docs/ 下的 Markdown 文档"
        return "在房间目录外面"

    def _home_reason(self, candidate):
        """总体管理的家目录里（含家目录本身）不是 docs/ 下 Markdown 的：返回要弹卡的原因，否则 None（评审 M1）。"""
        for path, kind in self.extras:
            if kind != "home":
                continue
            rel = rel_inside(candidate, path)
            if rel is not None and not home_doc_ok(rel):
                return "总体管理在项目家目录里只能改 docs/ 下的 Markdown 文档；别的文件（代码、脚本、配置）改它要你看一眼。"
        return None

    # ----- 写 -----

    def write_verdict(self, path, auto=False) -> tuple:
        """("block" | "ask" | None, 原因)。字面路径和真实路径都查（顺着链接改到外面的也拦）。
        固定文档、CLAUDE.md 导入、硬链接在这里就回 ask（评审 H3、M5）：这样 acceptEdits 的子 agent、skill 这些
        绕过主 can_use_tool 的路径（它们还是会触发这个 hook）也拦得住。总体管理的家目录里不是 docs/ 下 Markdown 的
        也在这里回 ask（评审 M1，防御纵深：家目录本来就不当工作目录给）。
        auto：CLI 在 auto 模式，固定文档不再回 ask（用户 11-05 要的：和终端一样不审），别的照旧。"""
        literal, real = resolve_target(path, self.cwd)
        verdict, reason = None, None
        for candidate in (literal, real):
            got, why = self._write_one(candidate)
            if got == "block":
                return "block", why
            if got == "ask" and verdict is None:
                verdict, reason = got, why
        for candidate in (literal, real):  # 评审 H3：固定文档、CLAUDE.md 导入、auto_agent 的无人值守目录永远弹卡
            doc = self._always_ask(candidate, auto) or self._home_reason(candidate)
            if doc and verdict is None:
                verdict, reason = "ask", doc
        if verdict is None:  # 评审 M5：硬链接可能是受保护文件的第二个名字
            link = self._hardlink_reason(real)
            if link:
                return "ask", link
        return verdict, reason

    def _write_one(self, path: str) -> tuple:
        for base in self.project:
            rel = rel_inside(path, base)
            if rel is not None and any(rule_regex(p).match(rel) for p in self.frozen):
                return "block", "这是 Auto-Agent 的冻结文件、lean/、已批准的协议或者小镇自己的代码和记录，只能在终端会话里改。"
        for base in self.protected_bases:
            rel = rel_inside(path, base)
            if rel and any(rule_regex(p).match(rel) for p in self.protected):
                return "block", ("这是会被自动执行或自动加载的文件（CLAUDE.md、.claude/、.git/、lakefile、.venv/ 这类），"
                                 "小镇里改不了，要改请在终端会话里做。")
        name = os.path.basename(path).lower()
        if name in (".gitattributes", ".gitconfig", ".npmrc", ".yarnrc", "pip.conf", ".pypirc", ".envrc"):
            return "block", "这是会让别的程序自动执行命令的配置文件，小镇里改不了。"
        for conf in self.config_dirs:
            rel = rel_inside(path, conf)
            if rel is None:
                continue
            low = rel.lower()
            first = low.split("/", 1)[0]
            if low.startswith("plans/") or low == "plans":
                return None, None  # 只做计划模式里 CLI 要往这里写计划文件
            if re.match(r"^projects/[^/]+/memory(/|$)", rel, re.IGNORECASE):
                if self.memory == "block":
                    return "block", "完整模式不许改自动记忆。"
                return "ask", "改的是自动记忆：以后终端里的会话也会读到它。"
            if low in ("settings.json", "settings.local.json", "claude.md", "keybindings.json", ".claude.json",
                       ".credentials.json") or first in ("skills", "agents", "commands", "hooks", "plugins",
                                                         "output-styles"):
                return "block", "这是你的 Claude 配置（所有会话都会照着做），小镇里改不了，要改请在终端里做。"
            # 评审 L4：会话转写（--resume 当历史重放）、shell 快照（每次 Bash 前 source）、todos、历史这些也不许写
            if first in ("projects", "sessions", "shell-snapshots", "todos", "statsig", "backups", "logs", "file-history",
                         "ide", "shell-snapshots") or first.startswith("history"):
                return "block", "这是 Claude 的内部状态（会话转写、shell 快照这类，会被自动加载或作为历史重放），小镇里改不了。"
        if rel_inside(path, os.path.join(self.home, ".claude.json")) == "":
            return "block", "这是你的 Claude 配置（MCP、目录信任），小镇里改不了。"
        for sub in CODEX_USER_DIRS:  # 和评审 M2 同类：Codex 的用户配置、全局说明（AGENTS.md）和 skill
            if rel_inside(path, os.path.join(self.home, sub)) is not None:
                return "block", "这是你的 Codex 配置、说明或 skill（之后的 Codex 会话都会照着做，它能运行命令），小镇里改不了。"
        for sub in ("Library/LaunchAgents", "bin", ".local/bin", ".elan/bin", ".gitconfig", ".config/git", ".ssh",
                    ".config/pip", ".pip", "Library/Application Support/pip", ".config/fish", ".aws", ".gnupg",
                    "Library/Keychains"):
            if rel_inside(path, os.path.join(self.home, sub)) is not None:
                return "block", "这是会被自动执行的地方或者登录信息（开机自启、命令目录、git/ssh/pip 配置），小镇里改不了。"
        if rel_inside(path, self.home) is not None and "/" not in rel_inside(path, self.home):
            if name in SHELL_STARTUP:
                return "block", "这是 shell 的启动文件（每开一个终端都会执行），小镇里改不了。"
        for base in ("/opt/homebrew/bin", "/usr/local/bin"):
            if rel_inside(path, base) is not None:
                return "block", "这是命令目录（小镇按 PATH 找 claude），小镇里改不了。"
        return None, None

    def _always_ask(self, candidate, auto=False):
        """固定文档 / CLAUDE.md 导入链 / auto_agent 的无人值守目录：改它们永远弹卡（返回原因，否则 None）。
        固定文档按每个房间目录和小镇加的目录（资料库、总体管理读的家目录）算：总体管理改四个项目 docs/ 里的固定文档也弹卡。"""
        if os.path.normcase(candidate) in self.imports:
            return "这是被 CLAUDE.md 导入的文档（以后每个会话都会载入），改它要你看一眼。"
        for base in () if auto else self.doc_bases:
            rel = rel_inside(candidate, base)
            if rel and rel.lower() in ALWAYS_ASK_DOCS:
                return "这是项目的固定文档（NOW、DECISIONS、EVIDENCE、PROJECT、MAP），改它要你看一眼。"
        rel = rel_inside(candidate, self.cwd)
        if rel and self.is_project_room and any(rel.lower().startswith(p) for p in ALWAYS_ASK_AA_DIRS):
            return "这是中台无人值守地会跑的目录（hub/、experiments/、.github/），改它要你看一眼。"
        return None

    def _hardlink_reason(self, real):
        """评审 M5：房间里（和小镇加的目录里）st_nlink>1 的普通文件——同一个 inode 还有别的名字
        （可能是受保护文件的硬链接）。"""
        if not self.in_work_dirs(real):
            return None
        try:
            info = os.lstat(real)
        except OSError:
            return None
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            return "这个文件还有别的名字（硬链接），可能同时是受保护文件的另一个名字，改它要你看一眼。"
        return None

    def auto_accept_blocker(self, path) -> str:
        """自动接受改文件：这个路径要是还得弹卡，返回原因；可以自动接受返回空字符串。
        范围是房间目录和资料库（总体管理的家目录里只有 docs/ 下的 Markdown），字面路径和真实路径都要在范围里。"""
        literal, real = resolve_target(path, self.cwd)
        for candidate in (literal, real):
            outside = self._edit_area(candidate)
            if outside:
                return outside
            doc = self._always_ask(candidate)
            if doc:
                return doc
            verdict, _ = self._write_one(candidate)
            if verdict:
                return "受保护的文件"
        if literal != real:
            return "是一个链接"
        link = self._hardlink_reason(real)
        if link:
            return link
        return ""

    # ----- 读 -----

    def read_verdict(self, path) -> tuple:
        literal, real = resolve_target(path, self.cwd)
        for candidate in (literal, real):
            why = self._read_one(candidate)
            if why:
                return "block", why
        return None, None

    def _read_one(self, path: str):
        name = os.path.basename(path).lower()
        if name == ".env" or name.startswith(".env.") or name == "secrets.local.json":
            return "这是放密钥的文件，小镇一律不让读。"
        for sub in (".ssh", ".aws", ".gnupg", ".netrc", ".claude.json", "Library/Keychains", "Library/Cookies",
                    "Library/Application Support/Google/Chrome", "Library/Application Support/BraveSoftware",
                    "Library/Application Support/Firefox", "Library/Safari"):
            if rel_inside(path, os.path.join(self.home, sub)) is not None:
                return "这是登录信息、钥匙串或浏览器资料，小镇一律不让读。"
        for conf in self.config_dirs:
            rel = rel_inside(path, conf)
            if rel is None:
                continue
            if rel.lower() in (".credentials.json", ".claude.json"):
                return "这是 Claude 的登录信息，小镇一律不让读。"
            if rel.lower().startswith("projects/") and rel.lower().endswith(".jsonl"):
                return "这是会话记录，小镇一律不让读。"
        for base in self.project:
            rel = rel_inside(path, base)
            if rel is None:
                continue
            low = rel.lower()
            if low.startswith("town/state") or low.startswith("hub/state") or low.startswith("hub/secrets"):
                return "这是小镇的对话记录或中台的状态、密钥，小镇一律不让读。"
            if low.startswith("autopilot/state"):
                return "这是驾驶引擎的状态（数据库、每一轮的日志、你给引擎的话），小镇一律不让读。"
        return None

    # ----- 命令 -----

    def bash_verdict(self, command, auto=False) -> tuple:
        """town_bash：("block" | "ask" | None, 原因)。先拦，再问。
        cs 是保留大小写的扁平化（区分 git -C 换目录和 git -c 改配置，评审 e2e 问题 1）；words 是 shlex 拆的词。
        auto：CLI 在 auto 模式（用户 11-05 要的）。block 一条不少；ask 里常见的那几类（$(…)、python -c、nohup、grep -r）
        交给 CLI 的分类模型，要留卡的是：解码后执行这类故意看不出的、挨着批准脚本的、launchctl、另起 claude、git 执行配置。"""
        text = str(command or "")
        raw = unicodedata.normalize("NFKC", text).lower()
        flat = re.sub(r"\s+", " ", raw.replace("\\\n", "").replace("\\", "").replace("'", "").replace('"', ""))
        cs = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).replace("\\\n", "").replace("'", "").replace('"', ""))
        for check in (self._gates, self._secrets, self._town_api, self._autorun_config, self._nested_claude_block,
                      self._writes_protected):
            why = check(flat, raw, cs)
            if why:
                return "block", why
        asks = ((self._nested_claude_ask, self._persists, self._opaque_auto, self._git_exec) if auto else
                (self._nested_claude_ask, self._detach, self._opaque, self._git_exec, self._recursive_read))
        for check in asks:
            why = check(flat, raw, cs)
            if why:
                return "ask", why
        if self.strict:
            return "ask", STRICT_REASON
        return None, None

    def _gate_glob_hits(self, cs) -> bool:
        """命令里带通配/字符类/花括号的 token，像 shell 那样展开成真实文件名（只读列目录，绝不执行）；
        任何一个结果的文件名是批准脚本就算命中（评审复核 M1：appr*e_statement.py、appro[v][e]_statement.py、
        {x,appro}ve_protocol.py 这些 glob 原来只返回 None，会被降成普通确认卡）。"""
        for token in _shlex_tokens(cs):
            if not re.search(r"[*?\[{]", token):
                continue
            for pattern in _expand_braces(token):
                base = pattern if os.path.isabs(pattern) else os.path.join(self.cwd, pattern)
                try:
                    matches = _glob.glob(base)
                except (OSError, ValueError):
                    matches = []
                for path in matches[:40]:
                    if os.path.basename(path).lower() in GATE_SCRIPTS:
                        return True
        return False

    def _gates(self, flat, raw, cs):
        # 1) 连着的写法（引号、全角、\换行都已扁平化），含原来覆盖的 appro?e_/appro[v]e_/{appro,x}ve_
        if (re.search(r"appro[\w?*\[\]{},.\-]{0,4}(?:_|e_|ve_)?(?:statement|protocol)", flat)
                or GATE_OBFUSCATED.search(flat)):
            return GATE_REASON
        # 2) 变量拼装（A=appro; B=ve_statement; … ${A}${B}）：单独出现裸 appro 且命令里有 statement/protocol（评审复核 M1）
        if re.search(r"\bappro\b", flat) and re.search(r"statement|protocol", flat):
            return GATE_REASON
        # 3) 通配/字符类/花括号展开到批准脚本（像 shell 那样解析文件名）
        if self._gate_glob_hits(cs):
            return GATE_REASON
        if (re.search(r"hub(?:\.py)?\b[^;&|\n]*\b(?:decide|resolve)\b", flat)
                or (re.search(r"\bhub\b", flat) and ".py" in flat and re.search(r"\b(?:decide|resolve)\b", flat))):
            return GATE_REASON
        if re.search(r"approved(?:_protocols)?\.json", flat) and WRITE_ACTION.search(_drop_harmless(flat)):
            return "四个人工节点和中台拍板只能用户本人做（小镇待办的审批台或终端；批准记录改不了）。"
        if AUTOPILOT_CMD.search(flat):
            return AUTOPILOT_REASON
        return None

    @staticmethod
    def _secrets(flat, raw, cs):
        for word in ("town/state", "state/chats", "hub/state", "hub/secrets", "autopilot/state", "secrets.local", "/.ssh", "~/.ssh", " .ssh",
                     ".aws/", ".gnupg", ".netrc", ".claude.json", ".credentials.json", ".claude/projects",
                     "library/keychains", "library/cookies", "find-generic-password", "find-internet-password",
                     "dump-keychain", "application support/google/chrome", "library/safari",
                     "application support/firefox"):
            if word in flat:
                return "这些文件（密钥、登录信息、对话记录、小镇和中台的状态、浏览器资料）小镇一律不让碰。"
        if re.search(r"(?:^|[\s/=:<>(])\.env(?:\.[\w.-]+)?(?:$|[\s;|&)<>])", flat):
            return "这些文件（密钥、登录信息、对话记录、小镇和中台的状态、浏览器资料）小镇一律不让碰。"
        return None

    def _town_api(self, flat, raw, cs):
        if any(word in flat for word in ("/api/chat", "/api/todo", "/api/autopilot", "/api/control", "town-token", "town_pair", "x-town-token")):
            return "不能调用小镇自己的接口。"
        # 本机地址 + 小镇端口：短写、十进制、十六进制、v4-mapped 都认（评审 M1）
        if self.port and re.search(r"(?<![\d.])" + str(int(self.port)) + r"(?!\d)", flat) and mentions_loopback(flat):
            return "不能调用小镇自己的接口。"
        return None

    @staticmethod
    def _autorun_config(flat, raw, cs):
        # git 的配置：按 shlex 拆词找子命令（不把 git add config.yaml 当成 git config），-c/-C 区分大小写（评审 e2e 问题 1）
        for inv in git_invocations(cs):
            if inv["subcommand"] == "config" or inv["opts"]:
                return "git 的配置改不了（会让以后的 git 命令自动执行程序），要改请在终端里做。"
        # 评审复核 should_fix：GIT_PAGER/GIT_EXTERNAL_DIFF/GIT_SSH_COMMAND/GIT_SEQUENCE_EDITOR/GIT_EDITOR/GIT_ASKPASS
        # 这些环境变量会让 git 执行指定的程序（真 CLI 自己也会弹卡，这里再堵一道，防御纵深）
        if re.search(r"git_config|git_pager|git_external_diff|git_ssh_command|git_sequence_editor|git_editor|git_askpass"
                     r"|core\.fsmonitor|core\.hookspath|core\.sshcommand|\.gitconfig|\.config/git|"
                     r"\.gitattributes|pip\.conf|\.config/pip|\.npmrc|\.yarnrc|\.pypirc|\bcrontab\b"
                     r"|\bpip3?\s+config\b|\b(?:npm|pnpm|yarn)\s+(?:config\s+set|set)\b", flat):
            return "这是会让别的程序自动执行命令的配置（git、pip、npm、crontab），小镇里改不了。"
        if re.search(r"(?:^|[\s/=:<>(~])\.(?:zshrc|zshenv|zprofile|zlogin|zlogout|bashrc|bash_profile|bash_login|profile)"
                     r"(?:$|[\s;|&)<>])", flat):
            return "这是 shell 的启动文件（每开一个终端都会执行），小镇里改不了。"
        return None

    @staticmethod
    def _nested_claude_block(flat, raw, cs):
        if not CLAUDE_CMD.search(flat):
            return None
        if re.search(r"dangerously|bypasspermissions|dontask|acceptedits|--permission-mode|--allowedtools|"
                     r"--allowed-tools|--settings|--add-dir|--permission-prompt|--mcp-config", flat):
            return "不能在房间里另起一个放宽了权限的 claude。"
        return None

    @staticmethod
    def _nested_claude_ask(flat, raw, cs):
        if CLAUDE_CMD.search(flat):
            return "这条命令会另起一个 claude：它不受小镇管，单独花钱。"
        return None

    def _writes_protected(self, flat, raw, cs):
        cleaned = _drop_harmless(flat)
        # 评审复核 should_fix：.git/ 下（config、hooks）的写也拦（Write/Edit 工具本来就拦 .git/**，Bash 重定向也要一致）
        # 评审 M2：Codex 的同类文件（AGENTS.override.md、.agents/、.codex/）也拦
        targets = [".claude/", ".git/", "claude.md", "agents.md", ".mcp.json", "settings.json", "settings.local.json",
                   "launchagents", "/opt/homebrew/bin", "~/bin", ".local/bin", ".elan/bin", "lakefile", "lean-toolchain",
                   "/usr/local/bin", "agents.override.md", ".agents/", ".codex/", ".gemini/"]
        for base in self.project:
            low = base.lower()
            targets += [f"{low}/{d}" for d in PROTECTED_AA_DIRS]
        name = os.path.basename(self.project_real).lower()
        targets += [f"{name}/{d}" for d in PROTECTED_AA_DIRS]
        protected = re.compile(r"(?:^|[\s=:<>(])(?:\./)?(?:" + "|".join(PROTECTED_AA_DIRS) + r")(?:/|\s|$)")
        # 重定向只看目标（cat settings.json > /tmp/x 不算改 settings.json，评审 e2e 问题 1）
        for dest in redirect_targets(cleaned):
            if (any(t in dest for t in targets) or AUTOLOAD_DIR_NAME.search(dest)
                    or (self.is_project_room and protected.match(" " + dest))):
                return "这会改到小镇、Claude 自己的配置或者会被自动执行的文件，只能在终端会话里做。"
        # 别的写命令（cp、mv、rm、tee、sed -i、install…；不含裸重定向和 heredoc）里出现受保护的名字就拦；
        # 目录名本身（mv x .agents、cp -r x .codex、ln -s x .claude，后面不带 /）也认
        if WRITE_VERBS.search(cleaned):
            if any(t in cleaned for t in targets) or AUTOLOAD_DIR_NAME.search(cleaned):
                return "这会改到小镇、Claude 自己的配置或者会被自动执行的文件，只能在终端会话里做。"
            if self.is_project_room and protected.search(cleaned):
                return "这会改到小镇、中台、驾驶引擎、冻结的工具或 lean/，只能在终端会话里做。"
        return None

    @staticmethod
    def _detach(flat, raw, cs):
        cleaned = _drop_harmless(flat)
        if (re.search(r"\b(?:nohup|setsid|disown|start_new_session|daemonize)\b", flat)
                or re.search(r"launchctl\s+(?:submit|load|bootstrap|enable|kickstart|start)", flat)
                or re.search(r"(?:^|[;&|]\s*)at\s", flat) or re.search(r"\bscreen\b[^;&|]*\s-d", flat)
                or re.search(r"\btmux\b[^;&|]*\bnew(?:-session)?\b[^;&|]*\s-d", flat)
                or re.search(r"(?<![&>|])&(?![&>])\s*(?:$|[;)])", cleaned)):
            return "这条命令会在小镇管不到的地方一直跑（这一轮结束或停下时小镇停不掉它）。要长时间跑请用后台运行。"
        return None

    @staticmethod
    def _persists(flat, raw, cs):
        """auto 里 _detach 只留这两类：登记成系统服务、定时跑的，这一轮结束以后还会自己再起来。"""
        if re.search(r"launchctl\s+(?:submit|load|bootstrap|enable|kickstart|start)", flat) or re.search(r"(?:^|[;&|]\s*)at\s", flat):
            return "这条命令会在小镇管不到的地方一直跑（这一轮结束或停下时小镇停不掉它）。"
        return None

    @staticmethod
    def _opaque_hard(flat, raw, cs):
        # 两个紧挨着的变量展开（${A}${B}、$A$B）：多半是在把文件名拼起来绕开检查，看不出真实目标，弹卡让人看原文
        if (re.search(r"(?:\$\{?\w+\}?){2,}", raw) or re.search(r"(?:^|[;&|(]\s*|\bxargs\s+)eval\b", flat)
                or re.search(r"base64\s+(?:-d|-D|--decode)", raw)
                or re.search(r"xxd\s+-r", flat) or re.search(r"printf[^|;&]*\\x[0-9a-f]{2}", raw) or "$'" in raw
                or re.search(r"\|\s*(?:sh|bash|zsh|dash)\b", flat)
                or re.search(r"\bosascript\b", flat)):
            return OPAQUE_REASON
        return None

    @classmethod
    def _opaque(cls, flat, raw, cs):
        if cls._opaque_hard(flat, raw, cs):
            return OPAQUE_REASON
        if ("$(" in raw or "`" in raw or re.search(r"\b(?:sh|bash|zsh|dash|fish)\s+-c\b", flat)
                or re.search(r"\|\s*(?:python3?|perl|ruby|node)\b", flat)
                or re.search(r"\b(?:python3?(?:\.\d+)?|perl|ruby|node|php)\s+(?:-[a-z]*[ce])(?:\s|$)", flat)):
            return OPAQUE_REASON
        return None

    @classmethod
    def _opaque_auto(cls, flat, raw, cs):
        """auto 里 $(…)、python -c 这类不弹卡，除非命令挨着批准脚本、冻结目录（认不出的拼装至少弹卡，评审复核 M1）。"""
        return cls._opaque(flat, raw, cs) if GATE_NEAR.search(flat) else cls._opaque_hard(flat, raw, cs)

    def _git_exec(self, flat, raw, cs):
        """评审 H4：仓库配置里的 filter/diff.external/core.pager 这类会让"只读"的 git status/diff 执行程序；
        这个房间的 .git/config 里有这些键时，git 命令一律弹卡（置空会破坏正常 git diff，所以是 ask 不是拦）。"""
        if self.git_exec_config and git_invocations(cs):
            return ("这个仓库的配置里有会让 git 自动执行程序的项（filter、diff.external、core.pager/editor/sshCommand 这类），"
                    "所以连 git status、git diff 也先弹给你看。")
        return None

    @staticmethod
    def _recursive_read(flat, raw, cs):
        """评审 H3：按目录递归或用通配读文件内容的命令（grep -r、rg、find -name、cat .e*…）会读到房间里的
        .env、secrets.local.json 这类，CLI 当只读不弹卡。小镇改成弹给你看（只读命令里唯一要确认的一类）。"""
        if reads_recursively(flat):
            return "这条命令会按目录递归或用通配读取文件内容，可能读到房间里的 .env、密钥这类；看一下再允许。"
        return None

    # ----- 网页 -----

    def web_verdict(self, url) -> tuple:
        if self.strict:
            return "ask", STRICT_REASON
        return None, None


OPAQUE_REASON = "看不出这条命令会做什么（有命令替换、解码或内联脚本），请仔细看原文。"
GATE_NEAR = re.compile(r"auto-agent|auto_agent|approv|\bappro\b|\btools/|\bhub\b|\blean/")
STRICT_REASON = "这个房间的设置（hook、放行规则、MCP、agent）和你上次同意的不一样，这一轮每一步都会问你。"
SHELL_STARTUP = {".zshrc", ".zshenv", ".zprofile", ".zlogin", ".zlogout", ".bashrc", ".bash_profile", ".bash_login",
                 ".profile", ".inputrc", ".tmux.conf", ".screenrc"}
# Codex / Antigravity 的用户目录（相对 HOME）：~/.codex、~/.agents、~/.gemini——和 ~/.claude 一样改不了
CODEX_USER_DIRS = (".codex", ".agents", ".gemini")
# 会自动加载的目录名本身（写命令里单独出现、后面不带 / 的 .claude、.agents、.codex、.gemini：mv x .agents 这类），评审 M2
AUTOLOAD_DIR_NAME = re.compile(r"(?:^|[\s/=:<>(~])\.(?:claude|agents|codex|gemini)(?=$|[\s;&|)<>/])")
WRITE_ACTION = re.compile(r">|\btee\b|\bcp\b|\bmv\b|\brm\b|\bln\b|\btouch\b|\bmkdir\b|\bchmod\b|\bchown\b|\btruncate\b"
                          r"|\bdd\b|\binstall\b|\brsync\b|sed\s+(?:-[a-z]*i|--in-place)|perl\s+-[a-z]*i|\bpatch\b"
                          r"|git\s+apply|curl\b[^;&|]*\s-o|wget\b[^;&|]*\s-o|\btar\b[^;&|]*\s-?x|\bunzip\b|<<|\bditto\b")
# 和 WRITE_ACTION 一样，但不含裸重定向 > 和 heredoc <<（那两样只看重定向目标，评审 e2e 问题 1）
WRITE_VERBS = re.compile(r"\btee\b|\bcp\b|\bmv\b|\brm\b|\bln\b|\btouch\b|\bmkdir\b|\bchmod\b|\bchown\b|\btruncate\b"
                         r"|\bdd\b|\binstall\b|\brsync\b|sed\s+(?:-[a-z]*i|--in-place)|perl\s+-[a-z]*i|\bpatch\b"
                         r"|git\s+apply|curl\b[^;&|]*\s-o|wget\b[^;&|]*\s-o|\btar\b[^;&|]*\s-?x|\bunzip\b|\bditto\b")
CLAUDE_CMD = re.compile(r"(?:^|[\s;&|(/])claude(?:\s|$)")
# 仓库配置里会让"只读"的 git 命令执行程序的键（评审 H4）：只钉 fsmonitor 不够
GIT_EXEC_CONFIG_KEYS = ("fsmonitor", "pager", "editor", "sshcommand", "askpass", "hookspath")


def git_config_has_exec(cwd: str) -> bool:
    """读房间的 .git/config（只读、INI 解析），看有没有 filter.*.clean/smudge、diff.*.command/external、
    core.pager/editor/sshCommand/fsmonitor/hooksPath 这类会执行外部程序的键（评审 H4）。"""
    path = os.path.join(cwd, ".git", "config")
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > INVENTORY_MAX_BYTES:
            return False
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return False
    section = ""
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"\[([^\]]+)\]", line)
        if m:
            section = m.group(1).strip().lower()
            continue
        key = line.split("=", 1)[0].strip().lower()
        if not key:
            continue
        if section.startswith("filter") and key in ("clean", "smudge", "process"):
            return True
        if (section.startswith("diff") or section.startswith("merge")) and key in ("external", "command", "textconv", "driver"):
            return True
        if section == "core" and key in GIT_EXEC_CONFIG_KEYS:
            return True
    return False


def _drop_harmless(flat: str) -> str:
    """去掉不写文件的重定向（2>&1、>/dev/null），免得"读一下 town/ 下的文件 2>/dev/null"被当成写。"""
    flat = re.sub(r"\d*>&\d+|&>\s*/dev/null|\d*>\s*/dev/null", " ", flat)
    return flat


# ---------- 本机地址的各种写法（评审 M1、M2：不只认点分四段 127.0.0.1） ----------
# 一个主机名/地址 token 指向本机（127.0.0.0/8、localhost、::1、v4-mapped、0.0.0.0）时返回 True。
# 覆盖点分四段、短写（127.1）、十进制整数（2130706433）、十六进制（0x7f000001、0x7f.1）、八进制、localhost。

def _ipv4_int_from_parts(token: str):
    """按 inet_aton 的规矩把 a / a.b / a.b.c / a.b.c.d（可带 0x、0 前缀）变成 32 位整数；不是就返回 None。"""
    parts = token.split(".")
    if not 1 <= len(parts) <= 4:
        return None
    nums = []
    for p in parts:
        if not p:
            return None
        try:
            if p.lower().startswith("0x"):
                nums.append(int(p, 16))
            elif len(p) > 1 and p[0] == "0":
                nums.append(int(p, 8))
            else:
                nums.append(int(p))
        except ValueError:
            return None
    if any(n < 0 for n in nums):
        return None
    # inet_aton：前面每段占一个字节（从最高位往下），最后一段占剩下的字节（a.b 里 b 占低 3 字节）
    last_max = 256 ** (4 - len(nums) + 1)
    if any(nums[i] > 255 for i in range(len(nums) - 1)) or nums[-1] >= last_max:
        return None
    value = 0
    for i, n in enumerate(nums[:-1]):
        value |= n << (8 * (3 - i))
    return value | nums[-1]


def host_is_loopback(host) -> bool:
    h = str(host or "").strip().strip("[]").lower().rstrip(".")
    if not h:
        return False
    if h == "localhost" or h.endswith(".localhost") or h == "0.0.0.0":
        return True
    try:  # 纯十进制整数形式（2130706433 = 127.0.0.1）、0x…、0…
        as_int = int(h, 0) if re.fullmatch(r"0x[0-9a-f]+|0[0-7]*|[1-9][0-9]*|0", h) else None
    except ValueError:
        as_int = None
    if as_int is not None and 0 <= as_int <= 0xFFFFFFFF:
        return (as_int >> 24) == 127
    if ":" in h:  # IPv6
        try:
            ip = ipaddress.IPv6Address(h)
        except ValueError:
            return False
        if ip.is_loopback:
            return True
        mapped = ip.ipv4_mapped
        return mapped is not None and (int(mapped) >> 24) == 127
    value = _ipv4_int_from_parts(h)
    return value is not None and (value >> 24) == 127


# 在一段命令文字里找出可能指向本机的主机 token（给 _town_api 用；宁可多认）
_HOST_TOKEN = re.compile(r"(?:https?://)?(?:[a-z0-9._-]+@)?(\[[0-9a-f:.]+\]|[0-9a-z.:_-]+)", re.IGNORECASE)
URL_IN_TEXT = re.compile(r"\b(?:https?|wss?|ftp)://[^\s<>\"'）)】」`]+", re.IGNORECASE)


def url_host(url: str):
    try:
        return urlsplit(url if "://" in url else "//" + url).hostname
    except ValueError:
        return None


def mentions_loopback(flat: str) -> bool:
    """命令文字里出现了指向本机的地址写法（任意形式）。"""
    for m in re.finditer(r"(?:https?://|//)?(\[[0-9a-f:.]+\]|[0-9a-z][0-9a-z.]*)(?::\d+)?", flat, re.IGNORECASE):
        if host_is_loopback(m.group(1)):
            return True
    return False


# ---------- 把一段 shell 命令拆成一个个 git 调用（评审 H4、e2e 问题 1） ----------
SEPARATORS = {"&&", "||", "|", ";", "&", "\n", "(", ")", "{", "}"}


def _shlex_tokens(command: str):
    import shlex
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:
        return command.split()


def git_invocations(command: str) -> list:
    """命令里每一处 git 调用，返回 [{subcommand, opts(顶层 -c/--config… 的集合)}]。
    用 shlex 拆词，按 &&、|、; 这些分段，找出紧跟在 git 后面的子命令（跳过 -C <dir>、--git-dir=… 这类）。"""
    tokens = _shlex_tokens(command)
    out = []
    i = 0
    at_cmd_start = True
    while i < len(tokens):
        tok = tokens[i]
        if tok in SEPARATORS or tok.endswith("|") or tok in ("&&", "||"):
            at_cmd_start = True
            i += 1
            continue
        if at_cmd_start and os.path.basename(tok) == "git":
            opts = set()
            j = i + 1
            sub = None
            while j < len(tokens):
                t = tokens[j]
                if t in SEPARATORS or t in ("&&", "||") or t.endswith("|"):
                    break
                if t in ("-c", "--config", "--config-env"):
                    opts.add("-c")
                    j += 2 if t == "-c" else 1
                    continue
                if t.startswith("-c=") or t.startswith("--config="):
                    opts.add("-c")
                    j += 1
                    continue
                if t == "--exec-path" or t.startswith("--exec-path="):
                    opts.add("--exec-path")
                    j += 1
                    continue
                if t in ("-C", "--git-dir", "--work-tree", "--namespace"):
                    j += 2
                    continue
                if t.startswith("-"):  # 别的全局开关（含 -C=…、--git-dir=…）
                    j += 1
                    continue
                sub = t
                break
            out.append({"subcommand": sub, "opts": opts})
            at_cmd_start = False
            i = j
            continue
        at_cmd_start = False
        i += 1
    return out


# ---------- 重定向目标、递归/通配的只读命令（评审 H3、e2e 问题 1） ----------
REDIRECT_RE = re.compile(r"(?:^|[\s;&|)])\d*>{1,2}\s*([^\s;&|<>()]+)")
# 把文件内容按目录或通配读出来的命令：grep -r、rg、find -name、cat/head 的通配、git grep …
READ_RECURSIVE = re.compile(
    r"\bgrep\b[^;&|]*\s-[a-z]*r|\bgrep\b[^;&|]*--recursive"
    r"|\b(?:rg|ripgrep|ag|ack)\b"
    r"|\bfind\b[^;&|]*-(?:i?name|i?path|i?regex)\b"
    r"|\bgit\s+grep\b"
    # 评审复核 should_fix：从 git 历史里读提交过的内容，可能读到以前提交进去的 .env/密钥（git show <ref>:.env 已被
    # _secrets 拦；这里补 git show / cat-file / log -p 这类按对象读的）
    r"|\bgit\s+(?:show|cat-file)\b|\bgit\s+log\b[^;&|]*(?:\s-p\b|--patch)"
    r"|\b(?:cat|head|tail|bat|less|more|od|xxd|strings|nl|tac)\b[^;&|]*[*?\[]"
    r"|\bawk\b[^;&|]*[*?\[]|\bsed\b[^;&|]*[*?\[]")


def redirect_targets(command: str) -> list:
    return [m.group(1) for m in REDIRECT_RE.finditer(command)]


def reads_recursively(flat: str) -> bool:
    return bool(READ_RECURSIVE.search(_drop_harmless(flat)))


def hook_output(verdict, reason) -> dict:
    if verdict == "block":
        return {"decision": "block", "reason": reason}
    if verdict == "ask":
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                       "permissionDecisionReason": reason}}
    return {}


TOWN_HOOKS = {"PreToolUse": [
    {"matcher": "Bash", "hookCallbackIds": ["town_bash"]},
    {"matcher": "Edit|Write|MultiEdit|NotebookEdit", "hookCallbackIds": ["town_write"]},
    {"matcher": "Read|Grep|Glob", "hookCallbackIds": ["town_read"]},
    {"matcher": "WebFetch", "hookCallbackIds": ["town_web"]},
]}


def run_hook(ctx: Context, callback_id, event, auto=False) -> tuple:
    """一个 hook 回调：返回 (hook 的回答, 拦下或要问时的说明 dict 或 None)。出任何错都回 block（宁可拦错）。
    auto：CLI 这时在 auto 模式，ask 少几类（见 bash_verdict、write_verdict），block 不变。"""
    try:
        event = event if isinstance(event, dict) else {}
        tool = event.get("tool_name")
        data = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
        verdict, reason = None, None
        if callback_id == "town_bash" and tool == "Bash":
            verdict, reason = ctx.bash_verdict(data.get("command"), auto)
        elif callback_id == "town_write" and tool in EDIT_TOOLS:
            verdict, reason = ctx.write_verdict(data.get("file_path") or data.get("notebook_path") or "", auto)
            if verdict is None and ctx.strict:
                verdict, reason = "ask", STRICT_REASON
        elif callback_id == "town_read" and tool in ("Read", "Grep", "Glob"):
            path = data.get("file_path") or data.get("path") or ""
            if tool == "Glob" and isinstance(data.get("pattern"), str):
                fixed = re.split(r"[*?\[{]", data["pattern"], maxsplit=1)[0]
                if fixed:
                    path = os.path.join(path or ctx.cwd, fixed) if not os.path.isabs(fixed) else fixed
            if path:
                verdict, reason = ctx.read_verdict(path)
        elif callback_id == "town_web" and tool == "WebFetch":
            verdict, reason = ctx.web_verdict(data.get("url"))
        elif callback_id not in ("town_bash", "town_write", "town_read", "town_web"):
            verdict, reason = "block", "小镇不认识这个 hook。"
        info = {"verdict": verdict, "reason": reason, "tool": tool} if verdict else None
        return hook_output(verdict, reason), info
    except Exception as exc:  # noqa: BLE001  宁可拦错
        reason = f"小镇的检查出错了（{type(exc).__name__}），这一步先不做。"
        return hook_output("block", reason), {"verdict": "block", "reason": reason, "tool": None}


# ---------- CLAUDE.md 的 @导入（自动接受改文件时，这些永远弹卡） ----------

IMPORT_RE = re.compile(r"(?:^|\s)@((?:\.{0,2}/)?[^\s`'\"<>()]+)")


def claude_md_imports(cwd, max_files=40, max_depth=5) -> set:
    """房间 CLAUDE.md（和 CLAUDE.local.md）递归 @导入的文件（真实路径，只算房间里面的），起作业时现算。"""
    base = os.path.realpath(cwd)
    found = set()
    queue = [(os.path.join(base, "CLAUDE.md"), 0), (os.path.join(base, "CLAUDE.local.md"), 0)]
    seen = set()
    while queue and len(found) < max_files:
        path, depth = queue.pop(0)
        real = os.path.realpath(path)
        if real in seen or depth > max_depth:
            continue
        seen.add(real)
        if rel_inside(real, base) is None:
            continue
        try:
            info = os.stat(real)
            if not stat.S_ISREG(info.st_mode) or info.st_size > INVENTORY_MAX_BYTES:
                continue
            with open(real, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        if depth > 0:
            found.add(real)
        in_fence = False
        for line in text.splitlines():
            if re.match(r"^\s*(```|~~~)", line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for match in IMPORT_RE.finditer(line):
                target = match.group(1).rstrip(".,;:，。；")
                if target.startswith("~"):
                    continue
                full = os.path.realpath(os.path.join(os.path.dirname(real), target))
                if rel_inside(full, base) is not None:
                    found.add(full)
                    queue.append((full, depth + 1))
    return found


# ---------- 房间里会替你放行或自动运行的东西（A2） ----------

def _read_json(path, limit=INVENTORY_MAX_BYTES):
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _clip(text, limit=300) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit] + "…"


HELPER_KEYS = ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "otelHeadersHelper", "gcpAuthRefresh")


def _settings_items(source, data) -> list:
    items = []
    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    for event, groups in sorted(hooks.items()):
        for group in groups if isinstance(groups, list) else []:
            group = group if isinstance(group, dict) else {}
            for hook in group.get("hooks") or []:
                hook = hook if isinstance(hook, dict) else {}
                items.append({"kind": "hook", "source": source, "event": str(event)[:60],
                              "matcher": _clip(group.get("matcher") or "*", 80), "type": str(hook.get("type") or "")[:20],
                              "command": _clip(hook.get("command") or hook.get("url") or hook.get("prompt") or "")})
    perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
    for rule in perms.get("allow") or []:
        if isinstance(rule, str):
            items.append({"kind": "allow", "source": source, "rule": _clip(rule, 200)})
    for name in ("defaultMode", "disableBypassPermissionsMode"):
        if perms.get(name) is not None:
            items.append({"kind": "mode", "source": source, "name": name, "value": _clip(perms.get(name), 40)})
    # 评审 H2：这些开关会让命令无卡跑、或者关掉小镇的 hook，必须进指纹（改了就 strict，连 ls 也问）
    if data.get("disableAllHooks") is True:
        items.append({"kind": "loosen", "source": source, "name": "disableAllHooks", "value": "true"})
    sandbox = data.get("sandbox") if isinstance(data.get("sandbox"), dict) else {}
    if sandbox.get("autoAllowBashIfSandboxed") is True:
        items.append({"kind": "loosen", "source": source, "name": "sandbox.autoAllowBashIfSandboxed", "value": "true"})
    for key in perms.get("additionalDirectories") or []:
        if isinstance(key, str):
            items.append({"kind": "dir", "source": source, "path": _clip(key, 200)})
    for key in HELPER_KEYS:
        if data.get(key):
            items.append({"kind": "helper", "source": source, "name": key, "command": _clip(data.get(key))})
    status_line = data.get("statusLine") if isinstance(data.get("statusLine"), dict) else None
    if status_line and status_line.get("command"):
        items.append({"kind": "helper", "source": source, "name": "statusLine", "command": _clip(status_line["command"])})
    plugins = data.get("enabledPlugins") if isinstance(data.get("enabledPlugins"), dict) else {}
    for name, on in sorted(plugins.items()):
        if on:
            items.append({"kind": "plugin", "source": source, "name": _clip(name, 120)})
    env = data.get("env") if isinstance(data.get("env"), dict) else {}
    if env:
        items.append({"kind": "env", "source": source, "names": sorted(_clip(k, 60) for k in env)[:40]})
    return items


def _mcp_items(source, servers) -> list:
    items = []
    for name, spec in sorted((servers or {}).items()) if isinstance(servers, dict) else []:
        spec = spec if isinstance(spec, dict) else {}
        command = spec.get("command") or spec.get("url") or ""
        args = " ".join(str(a) for a in spec.get("args") or [] if isinstance(a, (str, int)))
        items.append({"kind": "mcp", "source": source, "name": _clip(name, 80),
                      "command": _clip(f"{command} {args}".strip())})
    return items


def _agent_items(source, folder) -> list:
    items = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return items
    for name in names[:80]:
        if not name.endswith(".md"):
            continue
        path = os.path.join(folder, name)
        try:
            info = os.stat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size > INVENTORY_MAX_BYTES:
                continue
            with open(path, encoding="utf-8", errors="replace") as handle:
                head = handle.read(8192)
        except OSError:
            continue
        match = re.search(r"^permissionMode\s*:\s*(\S+)", head, re.MULTILINE)
        if match:
            items.append({"kind": "agent", "source": source, "name": _clip(name[:-3], 80),
                          "permissionMode": _clip(match.group(1), 40)})
    return items


ALLOWED_TOOLS_RE = re.compile(r"^(allowed-tools|allowedTools)\s*:\s*(.+)$", re.MULTILINE)


def _skill_tool_items(source, folder, kind) -> list:
    """评审 H2：skill / 斜杠命令文件里声明的 allowed-tools（claude 会在这个 skill/命令名下不弹卡就让这些工具跑）。
    这类改不掉（在文件里），所以必须进指纹——strict 时小镇 hook 的 ask 能盖过它。skill 是 <名>/SKILL.md，命令是 <名>.md。"""
    items = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return items
    files = []
    for name in names[:200]:
        path = os.path.join(folder, name)
        if kind == "skill" and os.path.isdir(path):
            files.append((name, os.path.join(path, "SKILL.md")))
        elif kind == "command" and name.endswith(".md"):
            files.append((name[:-3], path))
    for label, path in files[:200]:
        try:
            info = os.stat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size > INVENTORY_MAX_BYTES:
                continue
            with open(path, encoding="utf-8", errors="replace") as handle:
                head = handle.read(8192)
        except OSError:
            continue
        match = ALLOWED_TOOLS_RE.search(head)
        if match:
            items.append({"kind": "tools", "source": source, "what": kind, "name": _clip(label, 80),
                          "tools": _clip(match.group(2), 120)})
    return items


def inventory(cwd, *, home, config_dir, extra_dirs=()) -> dict:
    """只读清点：这个房间开完整模式时会生效、能替你放行或自动运行的东西（只看结构字段，env 只列名字）。
    extra_dirs：小镇给这个房间加的目录（资料库、家目录）：目录本身进清单。资料库是 --add-dir，实测（claude 2.1.311）
    它 .claude/ 下的 skill、斜杠命令、agent 会被加载（settings 和 CLAUDE.md 不会），所以它们的 allowed-tools 和
    permissionMode 单列进清单；家目录不加 --add-dir（评审 M1），实测这些都不加载，只记在家目录那一条的 not_loaded 里
    （照样进指纹）。额外目录一变，指纹就变（下一轮 strict）。"""
    cwd = os.path.realpath(cwd)
    config_dir = os.path.realpath(str(config_dir))
    items = []
    sources = [("用户设置", os.path.join(config_dir, "settings.json")),
               ("项目设置", os.path.join(cwd, ".claude", "settings.json")),
               ("项目本地设置", os.path.join(cwd, ".claude", "settings.local.json")),
               ("系统托管设置", "/Library/Application Support/ClaudeCode/managed-settings.json")]
    for source, path in sources:
        data = _read_json(path)
        if data:
            items += _settings_items(source, data)
    project_mcp = _read_json(os.path.join(cwd, ".mcp.json"))
    if project_mcp:
        items += _mcp_items("项目 .mcp.json", project_mcp.get("mcpServers"))
    user_json = _read_json(os.path.join(config_dir, ".claude.json"), limit=8 * 1024 * 1024)
    if user_json is None and os.path.realpath(os.path.join(str(home), ".claude")) == config_dir:
        user_json = _read_json(os.path.join(str(home), ".claude.json"), limit=8 * 1024 * 1024)
    if user_json:
        items += _mcp_items("用户 MCP", user_json.get("mcpServers"))
        projects = user_json.get("projects") if isinstance(user_json.get("projects"), dict) else {}
        entry = projects.get(cwd) if isinstance(projects.get(cwd), dict) else {}
        items += _mcp_items("这个目录的 MCP", entry.get("mcpServers"))
        if entry.get("hasTrustDialogAccepted") is True:
            items.append({"kind": "trust", "source": "用户配置", "name": "这个目录被信任过（项目设置里的放行规则会生效）"})
        # 评审 H2：老式 .claude.json 里 projects[目录].allowedTools（会让这些工具不弹卡）
        for rule in entry.get("allowedTools") or []:
            if isinstance(rule, str):
                items.append({"kind": "allow", "source": "用户配置（.claude.json）", "rule": _clip(rule, 200)})
    items += _agent_items("项目 agent", os.path.join(cwd, ".claude", "agents"))
    items += _agent_items("用户 agent", os.path.join(config_dir, "agents"))
    # 评审 H2：skill / 斜杠命令声明的 allowed-tools（文件里，改不掉，必须进指纹走 strict）
    items += _skill_tool_items("项目 skill", os.path.join(cwd, ".claude", "skills"), "skill")
    items += _skill_tool_items("用户 skill", os.path.join(config_dir, "skills"), "skill")
    items += _skill_tool_items("项目命令", os.path.join(cwd, ".claude", "commands"), "command")
    items += _skill_tool_items("用户命令", os.path.join(config_dir, "commands"), "command")
    for extra in extra_dirs or ():
        path = os.path.realpath(str(extra["path"]))
        agents, skills, commands = (os.path.join(path, ".claude", name) for name in ("agents", "skills", "commands"))
        if extra.get("kind") == "library":
            # 资料库加 --add-dir（当工作目录）：它 .claude/ 下的 skill、命令、agent 会加载，单列出来
            items.append({"kind": "extra", "source": "小镇", "what": "library", "path": _clip(path, 300)})
            items += _agent_items("资料库 agent", agents)
            items += _skill_tool_items("资料库 skill", skills, "skill")
            items += _skill_tool_items("资料库命令", commands, "command")
        else:
            # 评审 M1：家目录不加 --add-dir，实测（claude 2.1.311）它 .claude/ 下的 skill（含下层目录的）、命令、agent
            # 都不加载，所以不单列成"会替你放行"的条目；照样清点进指纹（只会更严：它们一变，下一轮 strict）
            not_loaded = (_agent_items("家目录 agent", agents) + _skill_tool_items("家目录 skill", skills, "skill")
                          + _skill_tool_items("家目录命令", commands, "command"))
            items.append({"kind": "extra", "source": "小镇", "what": "home", "path": _clip(path, 300),
                          "not_loaded": not_loaded})
    # "auto"：11-05 起默认是自动模式，同意过的房间要重新看一遍同意框（之前每一步都问）
    canonical = json.dumps(["auto", items], ensure_ascii=False, sort_keys=True)
    return {"items": items, "fingerprint": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}


def describe_item(item: dict) -> str:
    kind = item.get("kind")
    src = item.get("source", "")
    if kind == "hook":
        return (f"{src} · hook（{item.get('event')}，{item.get('matcher')}）：{item.get('command')}"
                "（完整模式不加载项目/用户的 hook，小镇用自己的 hook 管权限）")
    if kind == "allow":
        return f"{src} · 放行规则：{item.get('rule')}"
    if kind == "mcp":
        return f"{src} · MCP 服务器 {item.get('name')}：{item.get('command')}（完整模式默认不启动 MCP）"
    if kind == "agent":
        return f"{src} · agent {item.get('name')} 的 permissionMode：{item.get('permissionMode')}"
    if kind == "helper":
        return f"{src} · 会自动运行的 {item.get('name')}：{item.get('command')}"
    if kind == "plugin":
        return f"{src} · 插件 {item.get('name')}（可能带 hook）"
    if kind == "env":
        return f"{src} · 环境变量：{'、'.join(item.get('names') or [])}"
    if kind == "mode":
        return f"{src} · {item.get('name')} = {item.get('value')}（小镇的命令行参数盖得过它）"
    if kind == "loosen":
        if item.get("name") == "disableAllHooks":
            return f"{src} · disableAllHooks = {item.get('value')}（完整模式本来就不加载项目/用户的 hook，小镇自己管）"
        return f"{src} · {item.get('name')} = {item.get('value')}（小镇会用自己的 --settings 强制关掉它）"
    if kind == "tools":
        what = "skill" if item.get("what") == "skill" else "斜杠命令"
        return f"{src} · {what} {item.get('name')} 声明了 allowed-tools：{item.get('tools')}（这个名下这些工具不弹卡）"
    if kind == "dir":
        return f"{src} · 额外目录：{item.get('path')}"
    if kind == "extra":
        if item.get("what") == "library":
            # 评审 S1：资料库和房间目录一样是工作目录，CLI 自己的"自动接受"在这里也生效，照实写
            return (f"小镇加的资料库：{item.get('path')}（和房间目录一样当工作目录：读文件不弹卡；改文件和房间目录里一样——"
                    "你同意过的、permissionMode 是 acceptEdits 的 agent 和声明了 allowed-tools 的 skill 在这里改文件、"
                    "跑 touch/rm/mkdir 这类命令也不弹卡；CLAUDE.md、AGENTS.md、.claude/、lakefile、.lake/ 这类谁都改不了；"
                    "里面 .claude/ 的 skill、命令、agent 会加载）")
        hidden = item.get("not_loaded") or []
        note = (f"；它 .claude/ 下有 {len(hidden)} 项声明了 allowed-tools 或 permissionMode 的，变了也会让下一轮每一步都问"
                if hidden else "")
        # 评审 M1：家目录不当工作目录给（只给读的规则），改什么都回到小镇弹卡
        return (f"小镇加的项目家目录（总体管理）：{item.get('path')}（只给读的规则、不当工作目录：读文件不弹卡；"
                "改文件、运行会改东西的命令都要你确认，子任务和 skill 也一样，“自动接受改文件”也不替你点这里的改动；"
                "CLAUDE.md、AGENTS.md、.claude/ 这类改不了；"
                f"里面 .claude/ 的 skill、命令、agent 不加载{note}）")
    if kind == "trust":
        return f"{src} · {item.get('name')}"
    return f"{src} · {kind}"


# ---------- 小存档：同意过完整模式的房间、配对过的浏览器 ----------

def _write_private_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _load_private_json(path: Path):
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
            return None
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


class ConsentStore:
    """每个房间"同意过完整模式"记在服务器上（town/state/chat-consent.json，房间改不了 town/state/）。
    评审 H1：每条绑一个只存在服务器内存里、这次启动随机生成的密钥（mac = HMAC(密钥, 房间+指纹)）。
    光往这个明文文件里加一行自选的房间+指纹，配不出有效的 mac，所以伪造不了同意。重启后密钥变，要重新同意。"""

    def __init__(self, path, secret=None):
        self.path = Path(path)
        self.secret = (secret or secrets.token_hex(32)).encode()
        self._lock = threading.Lock()

    def _mac(self, room_key, fingerprint) -> str:
        return hmac.new(self.secret, f"{room_key}\x00{fingerprint}".encode(), hashlib.sha256).hexdigest()

    def _valid(self, room_key, entry) -> bool:
        return (isinstance(entry, dict) and isinstance(entry.get("fingerprint"), str) and isinstance(entry.get("mac"), str)
                and hmac.compare_digest(entry["mac"], self._mac(room_key, entry["fingerprint"])))

    def get(self, room_key):
        with self._lock:
            data = _load_private_json(self.path) or {}
        rooms = data.get("rooms") if isinstance(data.get("rooms"), dict) else {}
        entry = rooms.get(room_key)
        return entry if self._valid(room_key, entry) else None

    def all(self) -> dict:
        with self._lock:
            data = _load_private_json(self.path) or {}
        rooms = data.get("rooms") if isinstance(data.get("rooms"), dict) else {}
        return {k: v for k, v in rooms.items() if self._valid(k, v)}

    def put(self, room_key, fingerprint, count, at) -> dict:
        entry = {"fingerprint": fingerprint, "at": at, "items": int(count), "mac": self._mac(room_key, fingerprint)}
        with self._lock:
            data = _load_private_json(self.path) or {}
            rooms = data.get("rooms") if isinstance(data.get("rooms"), dict) else {}
            rooms[room_key] = entry
            _write_private_json(self.path, {"rooms": rooms})
        return entry

    def drop(self, room_key) -> None:
        with self._lock:
            data = _load_private_json(self.path) or {}
            rooms = data.get("rooms") if isinstance(data.get("rooms"), dict) else {}
            if rooms.pop(room_key, None) is not None:
                _write_private_json(self.path, {"rooms": rooms})


def show_code_dialog(code: str) -> bool:
    """用系统对话框显示配对码（osascript，脚本走标准输入，配对码不出现在进程列表里）。房间里的进程看不到这个窗口。"""
    script = (f'display dialog "AI小镇 配对码：{code}\\n\\n把这 6 位数输进小镇页面。不是你点的“配对”就别输，点“关闭”。" '
              'with title "AI小镇" buttons {"关闭"} default button "关闭" giving up after ' + str(PAIR_CODE_TTL_S))
    try:
        proc = subprocess.Popen(["/usr/bin/osascript", "-"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    except OSError:
        return False
    try:
        proc.stdin.write(script.encode("utf-8"))
        proc.stdin.close()
    except OSError:
        return False
    threading.Thread(target=lambda: _reap(proc), daemon=True).start()
    return True


def _reap(proc) -> None:
    try:
        proc.wait(timeout=PAIR_CODE_TTL_S + 30)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass


def pairing_available() -> bool:
    return os.path.isfile("/usr/bin/osascript") and os.access("/usr/bin/osascript", os.X_OK)


class PairStore:
    """浏览器配对：第一次用时服务器弹系统对话框显示 6 位配对码，页面输一次，服务器发一个 HttpOnly、SameSite=Strict 的
    cookie。服务器只存 mac = HMAC(本次启动的内存密钥, cookie 值)（town/state/chat-pairs.json）。
    评审 H1：光往这个明文文件里加一行，配不出有效 mac（不知道密钥），所以伪造不了配对。重启后密钥变，要重新配对。
    评审 M3：配对码错太多是「临时」退避（几分钟自动解锁），不是锁到重启；start 有每分钟上限，少弹系统框。
    评审 e2e 14：cookie 超过有效期（PAIR_MAX_AGE_S）就不认。"""

    def __init__(self, path, notify=None, clock=time.monotonic, secret=None):
        self.path = Path(path)
        self.notify = notify or show_code_dialog
        self.clock = clock
        self.secret = (secret or secrets.token_hex(32)).encode()
        self._lock = threading.Lock()
        self._code = None        # (配对码, 过期时刻, 还能试几次)
        self._fail_times = collections.deque()   # 最近几次输错的时刻（滑动窗口退避）
        self._start_times = collections.deque()  # 最近几次点"配对"的时刻（每分钟上限）

    def _mac(self, value) -> str:
        return hmac.new(self.secret, value.encode(), hashlib.sha256).hexdigest()

    def available(self) -> bool:
        return self.notify is not show_code_dialog or pairing_available()

    def _locked_for(self, now) -> float:
        while self._fail_times and now - self._fail_times[0] > PAIR_FAIL_WINDOW_S:
            self._fail_times.popleft()
        if len(self._fail_times) >= PAIR_MAX_FAILS:
            return PAIR_FAIL_WINDOW_S - (now - self._fail_times[0])
        return 0.0

    def start(self) -> dict:
        with self._lock:
            now = self.clock()
            left = self._locked_for(now)
            if left > 0:
                return {"ok": False, "code": "locked",
                        "error": f"配对码错的次数太多，先歇 {int(left // 60) + 1} 分钟再配。"}
            while self._start_times and now - self._start_times[0] > PAIR_START_WINDOW_S:
                self._start_times.popleft()
            if len(self._start_times) >= PAIR_START_MAX:
                return {"ok": False, "code": "too_many", "error": "配对点得太频繁了，等一会儿再点。"}
            if self._code and now - self._code[3] < PAIR_START_GAP_S and self._code[1] > now:
                return {"ok": True, "expires_in": int(self._code[1] - now), "again": True}
            code = f"{secrets.randbelow(10 ** 6):06d}"
            self._code = (code, now + PAIR_CODE_TTL_S, PAIR_MAX_TRIES, now)
            self._start_times.append(now)
        if not self.notify(code):
            with self._lock:
                self._code = None
            return {"ok": False, "code": "no_dialog", "error": "弹不出配对窗口（这台机器上没有 osascript）。"}
        return {"ok": True, "expires_in": PAIR_CODE_TTL_S}

    def finish(self, code) -> tuple:
        """(cookie 的值或 None, 出错时的 (状态码, 代号, 说明))。"""
        if not isinstance(code, str) or not re.fullmatch(r"\d{6}", code.strip()):
            return None, (400, "bad_code", "配对码是 6 位数字")
        with self._lock:
            now = self.clock()
            left = self._locked_for(now)
            if left > 0:
                return None, (429, "locked", f"配对码错的次数太多，先歇 {int(left // 60) + 1} 分钟再配。")
            if not self._code or self._code[1] <= now:
                self._code = None
                return None, (409, "no_code", "没有在等的配对码（过期了）：再点一次“配对”。")
            expected, until, tries, started = self._code
            if not hmac.compare_digest(expected.encode(), code.strip().encode()):
                self._fail_times.append(now)
                tries -= 1
                self._code = (expected, until, tries, started) if tries > 0 else None
                return None, (403, "wrong_code", "配对码不对" + ("，这个码作废了，再点一次“配对”。" if tries <= 0 else "。"))
            self._code = None
            self._fail_times.clear()
            secret = secrets.token_hex(32)
            data = _load_private_json(self.path) or {}
            pairs = [p for p in data.get("pairs") or [] if isinstance(p, dict) and isinstance(p.get("mac"), str)]
            pairs.append({"mac": self._mac(secret), "at": datetime.datetime.now().isoformat(timespec="seconds"),
                          "ts": time.time()})
            _write_private_json(self.path, {"pairs": pairs[-PAIR_MAX_KEPT:]})
        return secret, None

    def check(self, value) -> bool:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            return False
        mac = self._mac(value)
        now = time.time()
        with self._lock:
            data = _load_private_json(self.path) or {}
        for pair in data.get("pairs") or []:
            if not isinstance(pair, dict) or not isinstance(pair.get("mac"), str):
                continue
            ts = pair.get("ts")
            if isinstance(ts, (int, float)) and now - ts > PAIR_MAX_AGE_S:  # 评审 e2e 14：过期的不认
                continue
            if hmac.compare_digest(pair["mac"], mac):
                return True
        return False

    def revoke(self) -> None:
        """撤销这台机器上所有已配对的浏览器（清空存档）。"""
        with self._lock:
            _write_private_json(self.path, {"pairs": []})


def cookie_value(headers_cookie_values, name=PAIR_COOKIE):
    """从（可能有好几个的）Cookie 头里取出这个名字的值；同名出现两次就当没有。"""
    found = []
    for header in headers_cookie_values or []:
        for part in str(header).split(";"):
            key, sep, value = part.strip().partition("=")
            if sep and key == name:
                found.append(value.strip())
    return found[0] if len(found) == 1 else None
