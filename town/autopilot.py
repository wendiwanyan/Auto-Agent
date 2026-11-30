#!/usr/bin/env python3
"""驾驶引擎（autopilot/）在小镇里的口子：悬浮岛、待办和指挥室都从这里读写。接口约定见 autopilot/README.md，这里不抄。

小镇不调引擎的代码，只做三件事：
- 读引擎写的东西：看板 autopilot/state/board.json（引擎每一拍重写）、数据库 autopilot/state/engine.db（SQLite 只读）、
  每日摘要 autopilot/state/digest/；读 autopilot/charters/ 里的授权书和签字记录、autopilot/policy.json 里两条轨道的关卡政策。
- 往 autopilot/state/inbox/ 写一个 JSON（回答红线问题、否决一条 AI 自定的决定、留话、叫醒），引擎下一拍读走；
  暂停是文件：autopilot/STOP（全部）、autopilot/state/pause/<key>（一个项目）。
- 签授权书：在伪终端里跑 autopilot/charter.py sign <key>（和审批台批协议同一个办法），把你在页面上打的项目编号原样打进
  它的提示；写签字记录的还是那个脚本，这里一个字不替它写。

规矩：
- 读的接口过小镇原有的三道检查；写的接口另要配对过的浏览器、只收 JSON（server.py 查）。Claude 的各个权限档都写不了
  inbox 和 charters（chat.FROZEN_IN_PROJECT、chat.AGENT_TERM_DENY、fullmode 的 hook）。
- 问题、选项、项目都由服务器重新算，页面只说哪一件、点了哪个字；看板和库里都没有的编号一律不收。
- 签的就是你看到的那一版：详情带授权书文件的 sha256，点的时候原样带回来，对不上 409，什么都不动；签完核对签字记录里的哈希。
- 给页面的文字都过清洗（IP、user@host、密钥、像 webhook 的链接，家目录写成 ~）。看板写坏了沿用上一份并标 stale；
  心跳超过 90 秒不算活着。代批不是你的批准，哪里都不写成“你批准”。

只用标准库。不导入 todo、desk、control（它们用这里）。
"""

import datetime
import hashlib
import importlib.util
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

import chat as town_chat  # 同一目录下的 chat.py（清洗、ChatError、终端的环境）；chat.py 不导入这里
import chatterm
import fullmode
import hubtasks

ChatError = town_chat.ChatError

BOARD = "autopilot/state/board.json"
ENGINE_DB = "autopilot/state/engine.db"
INBOX = "autopilot/state/inbox"
PAUSE_DIR = "autopilot/state/pause"
DIGEST_DIR = "autopilot/state/digest"
STOP = "autopilot/STOP"
CHARTERS = "autopilot/charters"
SIGNED = "autopilot/charters/signed.json"
POLICY = "autopilot/policy.json"
CHARTER_SCRIPT = "autopilot/charter.py"
SIGN_PROMPT = "输入项目编号"     # charter.py sign 要你打项目编号时的提示语里有这几个字
SIGN_TIMEOUT_S = 60.0
HEARTBEAT_ALIVE_S = 90          # 引擎的心跳这么久之内才算活着
BOARD_MAX_BYTES = 2 * 1024 * 1024
CHARTER_MAX_BYTES = 256 * 1024
DIGEST_MAX_BYTES = 512 * 1024
INBOX_FILE_MAX_BYTES = 64 * 1024
INBOX_SCAN_MAX = 200
MAX_TURNS = 30
OPTION_SHOW_CHARS = 300         # 选项给页面看时最多这么多字（和看板的清洗同一个上限，点回来才对得上）
MAX_OPTION_CHARS = 500          # 自己写的回答
MAX_NOTE_CHARS = 2000
MAX_SAY_CHARS = 4000
MAX_REASON_CHARS = 200
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")  # 和 autopilot/charter.py 的 KEY 一样
RESERVED_KEYS = ("signed", "example", "all")  # charters/ 里这两个文件不是授权书；all 是“全部项目”
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
BAD_CHARS = town_chat.BAD_MESSAGE_CHARS
MODES = {"auto": "全自动", "semi": "半自动"}
# 两条轨道每个关卡谁定（autopilot/README.md「两条轨道」）。以 autopilot/policy.json 的 modes 为准，读不到才用这份
GATE_POLICIES = ("charter", "delegate", "auto", "human")
DEFAULT_GATES = {
    "auto": {"brief": "charter", "statement": "delegate", "protocol": "delegate", "runner": "auto", "launch": "auto", "cleanup": "auto", "submit": "human"},
    "semi": {"brief": "human", "statement": "human", "protocol": "delegate", "runner": "auto", "launch": "auto", "cleanup": "auto", "submit": "human"},
}
NOT_MIGRATED = "v2 迁移还没做：双击 autopilot/migrate.command，做完再签授权书"
TEXT_LIMITS = {"question": 600, "why": 600, "summary": 600, "text": 600, "headline": 300, "undo": 400, "options": OPTION_SHOW_CHARS,
               "hold_reason": 300, "charter_problem": 400, "detail": 600}
ASK_WHY = "红线之一（{label}）：两条轨道都要先问你，主管和引擎都不能替你定。"
ASK_IMPACT = {True: "主管停在这件事上等你；你答了，引擎下一拍叫醒它，由它记进项目 docs 并照做。",
              False: "不挡路：主管先做别的，这件事等你答了才动。你答了，引擎下一拍叫醒它照做。",
              None: "你答了，引擎下一拍叫醒主管，由它记进项目 docs 并照做。"}
CHARTER_WHY = "授权书只能你本人签：它定下这个项目走哪条轨道、能用哪些机器和卡、每天几轮、花费提醒线、止损条件和红线。Agent 只能起草。"
CHARTER_IMPACT = {"unsigned": "签了之后引擎开始驾驶这个项目（第一轮做接管对账），授权书范围内的事不再问你；不签，这个项目引擎不动。",
                  "changed": "签字之后授权书被改过，引擎已经停下这个项目。看一眼改了什么再签；不签，引擎不动。"}


def _dicts(value) -> list:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _int(value):
    """编号：整数，或者写成数字的字符串。别的返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value < 10 ** 12 else None
    if isinstance(value, str) and value.isdigit() and len(value) <= 12:
        return int(value)
    return None


def _moment(value):
    """ISO 时间 → 本机时间（不带时区）；不合法返回 None。"""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo is not None else parsed


def valid_key(key) -> bool:
    return isinstance(key, str) and bool(KEY_RE.match(key)) and key not in RESERVED_KEYS and "secret" not in key.lower()


def signed_records(doc) -> dict:
    """签字记录（autopilot/charters/signed.json，只有 charter.py sign 写）→ {key: {sha256, signed_by, signed_at}}。
    每条是 {key, sha256, signed_by, signed_at}；外面怎么包（列表、{"charters": [...]}、{key: {...}}）都认，同一个 key 取最后一条。
    不往一条记录里面再找：记录里留的旧版本（history 之类）不算签过。"""
    out = {}

    def take(key, row):
        if valid_key(key) and isinstance(row.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", row["sha256"]):
            out[key] = {"sha256": row["sha256"], "signed_by": row.get("signed_by") if isinstance(row.get("signed_by"), str) else None,
                        "signed_at": row.get("signed_at") if isinstance(row.get("signed_at"), str) else None}

    def walk(value, name, depth):
        if depth > 3:
            return
        if isinstance(value, list):
            for item in value:
                walk(item, None, depth + 1)
        elif isinstance(value, dict):
            if isinstance(value.get("sha256"), str):
                take(value.get("key") if isinstance(value.get("key"), str) else name, value)
                return
            for key, item in value.items():
                walk(item, key if isinstance(key, str) else None, depth + 1)

    walk(doc, None, 0)
    return out


def gate_policies(policy, mode) -> dict:
    """这条轨道每个关卡谁定：policy.json 的 modes[mode].gates，缺的用 README 里那张表。"""
    out = dict(DEFAULT_GATES.get(mode) or {})
    modes = policy.get("modes") if isinstance(policy, dict) else None
    found = modes.get(mode) if isinstance(modes, dict) else None
    gates = found.get("gates") if isinstance(found, dict) else None
    for name, value in (gates.items() if isinstance(gates, dict) else ()):
        if isinstance(name, str) and value in GATE_POLICIES:
            out[name] = value
    return out


def red_line_labels(policy) -> dict:
    """红线的编号 → 说明（policy.json 的 red_lines）。读不出来就是空的，页面照编号显示。"""
    raw = policy.get("red_lines") if isinstance(policy, dict) else None
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(raw, dict) else {}


class Autopilot:
    def __init__(self, root, *, clean, now_fn=None, chat=None, state_dir=None, python=None):
        self.root = Path(os.path.realpath(root))
        self.clean = clean                      # server.clean_text（strict）：(文字, 上限) → 文字
        self.now_fn = now_fn or datetime.datetime.now
        self.chat = chat                        # ChatManager：签字时伪终端的环境；记录放它的状态目录
        self.state_dir = Path(state_dir) if state_dir else None
        self.python = python or sys.executable
        self._lock = threading.Lock()
        self._busy = threading.Lock()           # 同一时间只签一份
        self._good = None                       # 上一份读成了的看板
        self._good_sign = None
        self._files = {}                        # 相对路径 → (修改时间和大小, 解析结果)
        self._mod = None                        # (修改时间, 按路径加载的 autopilot/charter.py)
        self._seq = 0                           # inbox 文件名里的序号

    # ---------- 读文件 ----------

    def _t(self, value, limit=300):
        return self.clean(town_chat.scrub_reply(value), limit) if isinstance(value, str) else None

    def _tree(self, value, name=None, depth=0):
        """引擎写的结构原样留着，里面每个字符串过一遍清洗；别的类型只留数字、真假和空。"""
        if isinstance(value, str):
            return self._t(value, TEXT_LIMITS.get(name, 300))
        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if depth >= 8:
            return None
        if isinstance(value, list):
            return [self._tree(item, name, depth + 1) for item in value[:200]]
        if isinstance(value, dict):
            return {str(key)[:80]: self._tree(item, str(key), depth + 1) for key, item in list(value.items())[:200]}
        return None

    def _read(self, rel, max_bytes):
        """项目里的一个普通文件的内容；真实路径要还在项目里、名字不带 secret、不超过上限。读不了返回 None。"""
        try:
            real = Path(os.path.realpath(self.root / rel))
            if not real.is_relative_to(self.root) or "secret" in str(real.relative_to(self.root)).lower():
                return None
            fd = os.open(real, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        except (OSError, ValueError):
            return None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                return None
            return os.read(fd, max_bytes + 1)
        except OSError:
            return None
        finally:
            os.close(fd)

    def _json(self, rel, max_bytes=CHARTER_MAX_BYTES):
        """一份 JSON（按修改时间缓存）。没有、写坏了都是 None。"""
        try:
            info = os.stat(self.root / rel)
            sign = (info.st_mtime_ns, info.st_size)
        except OSError:
            return None
        with self._lock:
            hit = self._files.get(rel)
        if hit and hit[0] == sign:
            return hit[1]
        data = self._read(rel, max_bytes)
        try:
            value = json.loads(data.decode("utf-8")) if data is not None else None
        except (ValueError, UnicodeDecodeError):
            value = None
        with self._lock:
            self._files[rel] = (sign, value)
        return value

    def policy(self) -> dict:
        doc = self._json(POLICY)
        return doc if isinstance(doc, dict) else {}

    # ---------- 看板 ----------

    def _board(self) -> tuple:
        """(看板, 状态)。状态：ok；missing（没有这个文件，引擎没装或者没跑过）；stale（写坏了或读不了，给的是上一份，
        从来没读成过就是 None）。"""
        path = self.root / BOARD
        try:
            info = os.stat(path)
        except OSError:
            with self._lock:
                self._good, self._good_sign = None, None
            return None, "missing"
        sign = (info.st_mtime_ns, info.st_size)
        with self._lock:
            if self._good_sign == sign:
                return self._good, "ok"
        data = self._read(BOARD, BOARD_MAX_BYTES)
        doc = None
        if data is not None:
            try:
                parsed = json.loads(data.decode("utf-8"))
                doc = parsed if isinstance(parsed, dict) else None
            except (ValueError, UnicodeDecodeError):
                doc = None
        with self._lock:
            if doc is not None:
                self._good, self._good_sign = doc, sign
                return doc, "ok"
            return self._good, "stale"

    def _heartbeat_age(self, board):
        engine = board.get("engine") if isinstance(board, dict) and isinstance(board.get("engine"), dict) else {}
        at = _moment(engine.get("heartbeat_at"))
        return (self.now_fn() - at).total_seconds() if at is not None else None

    def _alive(self, board) -> bool:
        age = self._heartbeat_age(board)
        return age is not None and -HEARTBEAT_ALIVE_S <= age <= HEARTBEAT_ALIVE_S

    def pause_state(self) -> dict:
        """暂停文件现在的样子：{all: 有没有 autopilot/STOP, keys: [单独暂停的项目]}。点完马上看得到，不用等引擎下一拍。"""
        keys = []
        try:
            with os.scandir(self.root / PAUSE_DIR) as entries:
                keys = sorted(e.name for e in entries if valid_key(e.name) and e.is_file(follow_symlinks=False))
        except OSError:
            pass
        return {"all": os.path.lexists(self.root / STOP), "keys": keys}

    def state_view(self) -> dict:
        """/api/state 的 autopilot 字段：看板（清洗过）加 enabled、stale、engine.alive、pause。没有看板文件时 {"enabled": false}。"""
        board, status = self._board()
        if status == "missing":
            return {"enabled": False}
        view = self._tree(board or {})
        view = view if isinstance(view, dict) else {}
        engine = view.get("engine") if isinstance(view.get("engine"), dict) else {}
        age = self._heartbeat_age(board)
        engine["alive"] = self._alive(board)
        engine["heartbeat_age_s"] = int(age) if age is not None else None
        projects = _dicts(view.get("projects"))
        asks_open = view.get("asks_open")
        view.update({"enabled": True, "stale": status == "stale", "engine": engine, "projects": projects, "pause": self.pause_state(),
                     "asks_open": asks_open if isinstance(asks_open, int) and not isinstance(asks_open, bool)
                     else sum(len(_dicts(p.get("asks"))) for p in projects)})
        return view

    # ---------- 引擎的数据库（只读） ----------

    def _rows(self, sql, params=()):
        """engine.db 里查一下（只读连接）。库还没建、被锁、表不在都返回 None；查到了返回 [dict]。"""
        path = self.root / ENGINE_DB
        if not path.is_file():
            return None
        try:
            conn = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=2)
        except sqlite3.Error:
            return None
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, params)]
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def turns(self, limit=MAX_TURNS, project=None) -> list:
        """最近的轮次（新的在前）。库不存在就是空的。"""
        if project is None:
            rows = self._rows("select * from turns order by id desc limit ?", (limit,))
        else:
            rows = self._rows("select * from turns where project = ? order by id desc limit ?", (project, limit))
        number = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None  # noqa: E731
        return [{"id": row.get("id"), "project": self._t(row.get("project"), 80), "kind": self._t(row.get("kind"), 40),
                 "reason": self._t(row.get("reason"), 200), "status": self._t(row.get("status"), 20),
                 "started_at": self._t(row.get("started_at"), 40), "ended_at": self._t(row.get("ended_at"), 40),
                 "cost_usd": number(row.get("cost_usd")), "summary": self._t(row.get("summary"), 600)} for row in rows or []]

    def turn_sessions(self, project, limit=8) -> list:
        """这个项目最近几轮的会话编号（新的在前）：[{id, kind, status, session_id}]。指挥室用，不给页面。"""
        rows = self._rows("select id, kind, status, session_id from turns where project = ? order by id desc limit ?", (project, limit))
        return [row for row in rows or [] if isinstance(row.get("session_id"), str)]

    # ---------- 授权书 ----------

    def _signed(self) -> dict:
        return signed_records(self._json(SIGNED))

    def _charter_mod(self):
        """autopilot/charter.py 按路径加载（按修改时间缓存）：借它的校验（problems）、摘要（summary）和“迁移做没做”，
        小镇显示的和终端里签字前看到的是同一份。没有这个文件或者加载不了返回 None，退回这里自己的基本检查。"""
        path = self.root / CHARTER_SCRIPT
        try:
            sign = os.stat(path).st_mtime_ns
        except OSError:
            return None
        with self._lock:
            hit = self._mod
        if hit and hit[0] == sign:
            return hit[1]
        module = None
        if "AUTOPILOT_ROOT" not in os.environ:  # 这个变量会让脚本去看别的目录：那样就不借了
            try:
                name = "town_autopilot_charter_" + hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
                spec = importlib.util.spec_from_file_location(name, path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            except Exception:  # noqa: BLE001  脚本坏了不影响小镇别的东西
                module = None
        with self._lock:
            self._mod = (sign, module)
        return module

    def migrated(self):
        """v2 迁移做没做（冻结 hook 护没护住签字记录）：True、False，查不了是 None。没做之前签不了，引擎也不驾驶任何项目。"""
        module = self._charter_mod()
        try:
            return bool(module.migration_applied()) if module is not None else None
        except Exception:  # noqa: BLE001
            return None

    def charter_keys(self) -> list:
        try:
            with os.scandir(self.root / CHARTERS) as entries:
                names = sorted(e.name for e in entries if e.name.endswith(".json"))
        except OSError:
            return []
        return [name[:-5] for name in names if valid_key(name[:-5])]

    def charter(self, key):
        """一份授权书现在的样子：{key, rel, sha256, doc, problem, record, signed, state}；没有这个文件返回 None。
        state：signed（签过，文件还是签的那一版）、unsigned（还没签）、changed（签字后被改过）、broken（有问题，签不了）。"""
        if not valid_key(key):
            return None
        rel = f"{CHARTERS}/{key}.json"
        data = self._read(rel, CHARTER_MAX_BYTES)
        if data is None:
            return None
        sha = hashlib.sha256(data).hexdigest()
        doc, problem = None, None
        try:
            parsed = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            problem = "授权书不是合法的 JSON"
        else:
            if not isinstance(parsed, dict):
                problem = "授权书最外层应该是一个 JSON 对象"
            else:
                doc = parsed
                found = None
                module = self._charter_mod()
                if module is not None:
                    try:
                        found = [str(x) for x in module.problems(doc, self.policy(), key)]
                    except Exception:  # noqa: BLE001
                        found = None
                if found is None:  # 借不到脚本的校验：只查最要紧的两样
                    found = ([f"key 写的是 {str(doc.get('key'))[:40]}，和文件名 {key}.json 对不上"] if doc.get("key") != key else []) \
                        + ([] if doc.get("mode") in MODES else ["mode 只能是 auto、semi"])
                if found:
                    problem = "授权书有问题：" + "；".join(found[:3])
        record = self._signed().get(key)
        if problem:
            state = "broken"
        elif record and record["sha256"] != sha:
            state, problem = "changed", f"授权书签字后被改过（签的是 {record['sha256'][:12]}…，现在是 {sha[:12]}…），要重新签"
        elif self.migrated() is False:
            state, problem = "unsigned", NOT_MIGRATED
        elif record:
            state = "signed"
        else:
            state = "unsigned"
        return {"key": key, "rel": rel, "sha256": sha, "doc": doc, "problem": problem, "record": record, "signed": state == "signed", "state": state}

    def _board_project(self, key, board=None):
        if board is None:
            board, _ = self._board()
        return next((p for p in _dicts((board or {}).get("projects")) if p.get("key") == key), None)

    def mode_label(self, mode):
        found = (self.policy().get("modes") or {}).get(mode) if isinstance(self.policy().get("modes"), dict) else None
        label = found.get("label") if isinstance(found, dict) else None
        return label if isinstance(label, str) and label.strip() else MODES.get(mode)

    def _summary(self, doc) -> str:
        """给人看的摘要：charter.py 的 summary（终端里签字前显示的就是它）。借不到就照实说，把原文排出来。"""
        module = self._charter_mod()
        if module is not None:
            try:
                return str(module.summary(doc, self.policy()))
            except Exception:  # noqa: BLE001
                pass
        return (f"（{CHARTER_SCRIPT} 用不了，排不出摘要；下面是授权书的原文。）\n\n```json\n"
                + json.dumps(doc, ensure_ascii=False, indent=2) + "\n```")

    def can_sign(self, info) -> bool:
        return info["state"] in ("unsigned", "changed") and info["problem"] != NOT_MIGRATED and (self.root / CHARTER_SCRIPT).is_file()

    def charter_view(self, key) -> dict:
        """GET /api/autopilot/charter?key=：授权书原文（清洗过）、给人看的摘要、签没签、文件的 sha256。"""
        info = self.charter(key)
        if info is None:
            raise ChatError(404, "没有这份授权书", "no_charter")
        doc = info["doc"] or {}
        raw_text = self._summary(doc) if info["doc"] is not None else ""
        text = self._t(raw_text, CHARTER_MAX_BYTES)
        shown = self._tree(doc)
        row = self._board_project(key) or {}
        problem = info["problem"] or (row.get("charter_problem") if isinstance(row.get("charter_problem"), str) else None)
        record = info["record"] or {}
        return {"key": key, "charter": shown if info["doc"] is not None else None, "text": text, "signed": info["signed"],
                "signed_at": self._t(record.get("signed_at"), 40), "signed_by": self._t(record.get("signed_by"), 80),
                "sha256": info["sha256"], "problem": self._t(problem, 600), "state": info["state"],
                "mode": doc.get("mode") if doc.get("mode") in MODES else None, "mode_label": self.mode_label(doc.get("mode")),
                "name": self._t(doc.get("name"), 80) or key, "short": self._t(doc.get("short"), 20) or self._t(doc.get("name"), 20) or key,
                "file": info["rel"], "can_sign": self.can_sign(info), "migrated": self.migrated(),
                # 清洗藏掉过东西（地址、邮箱这类）：照实告诉你，签的是文件原文
                "redacted": shown != doc or text != raw_text}

    def charters_view(self) -> list:
        out = []
        for key in self.charter_keys():
            info = self.charter(key)
            if info is None:
                continue
            doc = info["doc"] or {}
            record = info["record"] or {}
            out.append({"key": key, "name": self._t(doc.get("name"), 80) or key, "short": self._t(doc.get("short"), 20) or self._t(doc.get("name"), 20) or key,
                        "mode": doc.get("mode") if doc.get("mode") in MODES else None, "state": info["state"], "signed": info["signed"],
                        "signed_at": self._t(record.get("signed_at"), 40), "sha256": info["sha256"], "problem": self._t(info["problem"], 600),
                        "can_sign": self.can_sign(info)})
        return out

    # ---------- 指挥室和待办要的 ----------

    def drive(self) -> dict:
        """每个有授权书或者在看板上的项目一条（原文，没清洗，给指挥室和待办自己用）：
        {enabled, alive, stale, engine{…}, pause{all, keys}, projects{key: {key, name, short, mode, charter, signed, driven, home, library, briefs,
        row（看板上那一行或 None）, problem, sha256, can_sign, paused}}}。
        signed：签字记录里的哈希和文件现在的对得上（授权书文件不在了、只剩看板那一行时信看板）。
        driven（归引擎驾驶）：看板上 signed 是真的，而且文件没在签字后被改过。提示词放不放手看 signed，文案说不说“引擎会接”看 driven。"""
        board, status = self._board()
        board = board if isinstance(board, dict) else {}
        pause = self.pause_state()
        rows = {p["key"]: p for p in _dicts(board.get("projects")) if isinstance(p.get("key"), str)}
        out = {}
        for key in list(dict.fromkeys(self.charter_keys() + list(rows))):
            info = self.charter(key)
            row = rows.get(key)
            doc = (info or {}).get("doc") or {}
            mode = doc.get("mode") if doc.get("mode") in MODES else (row or {}).get("mode") if (row or {}).get("mode") in MODES else None
            state = info["state"] if info else "missing"
            board_signed = bool(row) and row.get("signed") is True
            signed = info["signed"] if info else board_signed
            briefs = [b for b in doc.get("briefs") or [] if isinstance(b, str)] if isinstance(doc.get("briefs"), list) else []
            out[key] = {"key": key, "name": doc.get("name") if isinstance(doc.get("name"), str) else (row or {}).get("name") or key,
                        "short": doc.get("short") if isinstance(doc.get("short"), str) else (row or {}).get("short") or key,
                        "mode": mode, "charter": state, "signed": bool(signed), "driven": board_signed and bool(signed),
                        "sha256": (info or {}).get("sha256"), "can_sign": bool(info) and self.can_sign(info),
                        "home": doc.get("home") if isinstance(doc.get("home"), str) and os.path.isabs(doc["home"]) else None,
                        "library": doc.get("library") if isinstance(doc.get("library"), str) else None, "briefs": briefs,
                        "row": row, "problem": (info or {}).get("problem"), "paused": pause["all"] or key in pause["keys"]}
        engine = board.get("engine") if isinstance(board.get("engine"), dict) else {}
        return {"enabled": status != "missing", "alive": self._alive(board), "stale": status == "stale", "engine": engine, "pause": pause,
                "heartbeat_at": engine.get("heartbeat_at") if isinstance(engine.get("heartbeat_at"), str) else None, "projects": out}

    @staticmethod
    def room_of(project, rooms):
        """这个授权书项目是哪个对话房间：编号一样，或者授权书的 home 就是房间目录。对不上返回 None（没建家、没登记）。"""
        rooms = rooms if isinstance(rooms, dict) else {}
        if project["key"] in rooms:
            return project["key"]
        home = os.path.realpath(project["home"]) if project.get("home") else None
        return next((key for key, room in rooms.items() if home and os.path.realpath(room["cwd"]) == home), None)

    def subject_owner(self, subject, drive=None, rooms=None):
        """中台任务的对象（协议编号）归哪个授权书项目：协议写的简报在授权书的 briefs 里，或者简报写的项目的家就是授权书的 home
        （或者是和授权书同一个编号的房间）。认不出来返回 None。"""
        drive = drive or self.drive()
        if not drive["projects"] or not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", subject):
            return None
        spec = self._json(f"experiments/{subject}/protocol.json", BOARD_MAX_BYTES)
        brief = spec.get("brief") if isinstance(spec, dict) and isinstance(spec.get("brief"), str) else None
        home = hubtasks.project_home(self.root, subject)
        real = os.path.realpath(home) if home else None
        room_homes = {room["key"]: os.path.realpath(room["cwd"]) for room in (rooms or {}).values()} if isinstance(rooms, dict) else {}
        for key, project in drive["projects"].items():
            if brief and brief in project["briefs"]:
                return key
            if real and ((project["home"] and os.path.realpath(project["home"]) == real) or room_homes.get(key) == real):
                return key
        return None

    def todo_items(self, info=None, rooms=None, now=None) -> list:
        """待办的两个新来源：引擎里没答的红线问题（kind autopilot_ask）和没签的授权书（kind autopilot_charter）。
        info：{项目: {short, name, color}}（待办算好的）；rooms：{房间编号: 房间}。"""
        now = now or self.now_fn()
        drive = self.drive()
        answered = {record.get("ask"): record for record in self._pending() if record.get("kind") == "answer"}
        blocking = {row.get("id"): row.get("blocking") for row in self._rows("select id, blocking from asks where status = 'open'") or []}
        policy = self.policy()
        labels = red_line_labels(policy)
        asks, charters = [], []
        for key, project in drive["projects"].items():
            room = self.room_of(project, rooms)
            meta = (info or {}).get(room or key) or {}
            base = {"project": key, "short": meta.get("short") or self._t(project["short"], 20) or key,
                    "project_name": meta.get("name") or self._t(project["name"], 80) or key, "color": meta.get("color"),
                    "room": room, "mode": project["mode"], "mode_label": self.mode_label(project["mode"])}
            for ask in _dicts((project["row"] or {}).get("asks")):
                ident = _int(ask.get("id"))
                if ident is None:
                    continue
                block = ask.get("blocking") if isinstance(ask.get("blocking"), bool) else (bool(blocking[ident]) if blocking.get(ident) is not None else None)
                sent = answered.get(ident)
                created = _moment(ask.get("created_at"))
                line = ask.get("red_line") if isinstance(ask.get("red_line"), str) else None
                options = [o for o in ask.get("options") or [] if isinstance(o, str) and o.strip()] if isinstance(ask.get("options"), list) else []
                asks.append({**base, "key": f"ap:ask:{ident}", "kind": "autopilot_ask", "ask": ident, "red_line": self._t(line, 40),
                             "red_line_label": self._t(labels.get(line, line), 80) if line else None, "title": self._t(ask.get("question"), 600) or f"红线问题 #{ident}",
                             "question": self._t(ask.get("question"), 600), "options": [self._t(o, OPTION_SHOW_CHARS) for o in options],
                             "recommend": self._t(ask.get("recommend"), OPTION_SHOW_CHARS), "why": self._t(ask.get("why"), 600), "blocking": block,
                             "why_you": ASK_WHY.format(label=self._t(labels.get(line, line), 80)) if line else "红线问题：两条轨道都要先问你。",
                             "impact": ASK_IMPACT[block], "free_text": True, "max_chars": MAX_OPTION_CHARS,
                             "created_at": self._t(ask.get("created_at"), 40), "wait_days": max(0, (now.date() - created.date()).days) if created else None,
                             # 已经答了、引擎还没读走的：不再算进角标
                             "sent": {"option": self._t(sent.get("option"), OPTION_SHOW_CHARS), "at": self._t(sent.get("at"), 40)} if sent else None,
                             "counted": not sent})
            if project["charter"] in ("unsigned", "changed"):
                changed = project["charter"] == "changed"
                charters.append({**base, "key": f"ap:charter:{key}", "kind": "autopilot_charter", "charter": key,
                                 "title": f"{'授权书签后被改过，要重新签' if changed else '签授权书'}：{base['project_name']}（{base['mode_label'] or '轨道没写'}）",
                                 "detail": self._t(project["problem"], 400) or f"授权书 {CHARTERS}/{key}.json 还没签",
                                 "state": project["charter"], "sha256": project["sha256"], "why_you": CHARTER_WHY,
                                 "impact": CHARTER_IMPACT[project["charter"]], "confirm": key, "can_sign": project["can_sign"], "counted": True})
        asks.sort(key=lambda x: (x["blocking"] is not True, x["created_at"] or "", x["ask"]))
        return asks + charters

    # ---------- 读的接口 ----------

    def digest_view(self, date=None) -> dict:
        """GET /api/autopilot/digest?date=：某一天的每日摘要（Markdown，清洗过）。没写日期就是今天；那天没有摘要 text 是空的。"""
        if date in (None, ""):
            board, _ = self._board()
            found = (board or {}).get("digest") if isinstance((board or {}).get("digest"), dict) else {}
            date = found.get("date") if isinstance(found.get("date"), str) and DATE_RE.match(found["date"]) else self.now_fn().date().isoformat()
        if not isinstance(date, str) or not DATE_RE.match(date):
            raise ChatError(400, "date 要写成 YYYY-MM-DD", "bad_request")
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            raise ChatError(400, "没有这一天", "bad_request") from None
        data = self._read(f"{DIGEST_DIR}/{date}.md", DIGEST_MAX_BYTES)
        text = data.decode("utf-8", errors="replace") if data is not None else ""
        return {"date": date, "text": self._t(text, DIGEST_MAX_BYTES) or "", "exists": data is not None}

    def overview(self) -> dict:
        """GET /api/autopilot：看板、最近 30 轮、今天的摘要，外加每份授权书签没签。"""
        return {"board": self.state_view(), "turns": self.turns(), "digest": self.digest_view(), "charters": self.charters_view()}

    # ---------- 写的接口（server.py 已经查过令牌、配对、JSON） ----------

    def _log(self, action, **fields) -> None:
        """每个动作记一行（小镇自己的状态目录，权限 600）。记不了不影响动作本身。"""
        if self.state_dir is None:
            return
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.state_dir, 0o700)
            record = {"at": self.now_fn().isoformat(timespec="seconds"), "action": action, **fields}
            fd = os.open(self.state_dir / "log.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _inside(self, rel) -> Path:
        """autopilot/ 下要写的一个位置：路径上不许有指到项目外面的链接。"""
        path = self.root / rel
        if not (self.root / "autopilot").is_dir():
            raise ChatError(503, "这里没有驾驶引擎（没有 autopilot/ 目录）", "no_engine")
        if not Path(os.path.realpath(path)).is_relative_to(self.root / "autopilot"):
            raise ChatError(500, f"{rel} 指到别处去了，没有写", "bad_path")
        return path

    def _drop(self, record) -> str:
        """往 inbox 里放一个 JSON：先写旁边的临时文件再改名，引擎读到的一定是写完整的。返回文件名。"""
        folder = self._inside(INBOX)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self._inside(INBOX)  # 建出来之后再看一眼真实路径
            with self._lock:  # 同一刻写的几条也按写的先后排（引擎按文件名的顺序读）：随机那一段前半是这个进程里的序号
                self._seq = (self._seq + 1) % 0x10000
                name = f"{self.now_fn().strftime('%Y%m%d-%H%M%S-%f')}-{self._seq:04x}{secrets.token_hex(2)}.json"
            temp = folder / f".{name}.tmp"
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, folder / name)
            except BaseException:
                if os.path.lexists(temp):
                    os.unlink(temp)
                raise
        except OSError as exc:
            raise ChatError(500, f"没写进引擎的 inbox：{exc.strerror or type(exc).__name__}", "inbox_failed") from None
        return name

    def _pending(self) -> list:
        """inbox 里引擎还没读走的话（只看最近的几百个，每个有大小上限）。"""
        try:
            with os.scandir(self.root / INBOX) as entries:
                names = sorted(e.name for e in entries if e.name.endswith(".json") and not e.name.startswith("."))[-INBOX_SCAN_MAX:]
        except OSError:
            return []
        out = []
        for name in names:
            data = self._read(f"{INBOX}/{name}", INBOX_FILE_MAX_BYTES)
            try:
                doc = json.loads(data.decode("utf-8")) if data is not None else None
            except (ValueError, UnicodeDecodeError):
                doc = None
            if isinstance(doc, dict):
                out.append(doc)
        return out

    @staticmethod
    def _words(value, name, limit, required=False) -> str:
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise ChatError(400, f"{name} 要是文字", "bad_request")
        value = value.strip()
        if required and not value:
            raise ChatError(400, f"{name} 不能是空的", "need_answer")
        if len(value) > limit:
            raise ChatError(400, f"{name} 太长了（最多 {limit} 字）", "too_large")
        if BAD_CHARS.search(value):
            raise ChatError(400, f"{name} 里有不允许的字符（NUL 或不成对的代理项）", "bad_request")
        return value

    @staticmethod
    def _payload(payload) -> dict:
        if not isinstance(payload, dict):
            raise ChatError(400, "请求体要是 JSON 对象", "bad_request")
        return payload

    def _known(self, key) -> dict:
        project = self.drive()["projects"].get(key) if valid_key(key) else None
        if project is None:
            raise ChatError(404, "没有这个项目（没有它的授权书，看板上也没有）", "no_project")
        return project

    def _find_ask(self, ask_id):
        """这个红线问题：{id, project, question, options（原文）, status}。库里的状态说了算；库里没有就看看板（看板只列没答的）。"""
        rows = self._rows("select * from asks where id = ?", (ask_id,))
        row = rows[0] if rows else None
        board, _ = self._board()
        hit = next(((p.get("key"), ask) for p in _dicts((board or {}).get("projects")) for ask in _dicts(p.get("asks")) if ask.get("id") == ask_id), None)
        if row is None and hit is None:
            return None
        options = None
        if row is not None:
            try:
                parsed = json.loads(row.get("options") or "[]")
                options = parsed if isinstance(parsed, list) else None
            except (ValueError, TypeError):
                options = None
        if options is None:
            options = hit[1].get("options") if hit and isinstance(hit[1].get("options"), list) else []
        return {"id": ask_id, "project": (row or {}).get("project") or (hit[0] if hit else None),
                "question": (row or {}).get("question") or (hit[1].get("question") if hit else None),
                "options": [o for o in options if isinstance(o, str)], "status": (row or {}).get("status") or "open"}

    def _match_option(self, options, option) -> str:
        """页面上的选项是清洗过的字：对回引擎写的原文。对不上任何一个就是你自己写的回答。"""
        if option in options:
            return option
        hits = [raw for raw in options if self._t(raw, OPTION_SHOW_CHARS) == option]
        if len(hits) > 1:
            raise ChatError(409, "有两个选项藏掉地址以后长得一样，分不清你点的是哪个：到终端里答（python3 autopilot/engine.py answer）", "ambiguous")
        return hits[0] if hits else option

    def answer(self, payload) -> dict:
        """POST /api/autopilot/answer {ask, option, note?}：回答一个红线问题。写一条 answer 进 inbox。"""
        payload = self._payload(payload)
        ask_id = _int(payload.get("ask"))
        if ask_id is None:
            raise ChatError(400, "ask 要是问题的编号", "bad_request")
        option = self._words(payload.get("option"), "回答", MAX_OPTION_CHARS)
        note = self._words(payload.get("note"), "补充的话", MAX_NOTE_CHARS)
        if not option and note:  # 没点选项、只写了字：写的字就是回答
            option, note = self._words(note, "回答", MAX_OPTION_CHARS), ""
        if not option:
            raise ChatError(400, "选一个，或者写几句", "need_answer")
        ask = self._find_ask(ask_id)
        if ask is None or not valid_key(ask["project"]):
            raise ChatError(409, "这个问题已经不在了，刷新一下", "gone")
        if ask["status"] != "open":
            raise ChatError(409, "这个问题已经答过了" if ask["status"] == "answered" else "这个问题主管已经撤回了", "gone")
        sent = next((r for r in self._pending() if r.get("kind") == "answer" and r.get("ask") == ask_id), None)
        if sent is not None:
            raise ChatError(409, f"这个问题你刚答过（{self._t(str(sent.get('option')), 80)}），引擎下一拍读走；要改主意等它读走以后给主管留话", "already_answered")
        chosen = self._match_option(ask["options"], option)
        name = self._drop({"kind": "answer", "project": ask["project"], "ask": ask_id, "option": chosen, "note": note, "via": "town",
                           "at": self.now_fn().isoformat(timespec="seconds")})
        self._log("answer", project=ask["project"], ask=ask_id, option=self._t(chosen, OPTION_SHOW_CHARS), listed=chosen in ask["options"], note_chars=len(note), file=name)
        return {"ok": True, "ask": ask_id, "project": ask["project"], "listed": chosen in ask["options"],
                "message": f"已记下你的回答：{self._t(chosen, 80)}。引擎下一拍叫醒主管，由它记进项目 docs 并照做。"}

    def _find_decision(self, decision_id):
        rows = self._rows("select * from decisions where id = ?", (decision_id,))
        row = rows[0] if rows else None
        board, _ = self._board()
        hit = next(((p.get("key"), d) for p in _dicts((board or {}).get("projects")) for d in _dicts(p.get("decisions")) if d.get("id") == decision_id), None)
        if row is None and hit is None:
            return None
        vetoed = bool(row.get("vetoed_at")) if row is not None else hit[1].get("vetoed") is True
        return {"id": decision_id, "project": (row or {}).get("project") or (hit[0] if hit else None),
                "text": (row or {}).get("text") or (hit[1].get("text") if hit else None), "vetoed": vetoed}

    def veto(self, payload) -> dict:
        """POST /api/autopilot/veto {decision, note?}：否决一条 AI 自定的决定。写一条 veto 进 inbox。"""
        payload = self._payload(payload)
        decision_id = _int(payload.get("decision"))
        if decision_id is None:
            raise ChatError(400, "decision 要是决定的编号", "bad_request")
        note = self._words(payload.get("note"), "说明", MAX_NOTE_CHARS)
        decision = self._find_decision(decision_id)
        if decision is None or not valid_key(decision["project"]):
            raise ChatError(409, "这条决定已经不在了，刷新一下", "gone")
        if decision["vetoed"]:
            raise ChatError(409, "这条决定已经否决过了", "gone")
        if any(r.get("kind") == "veto" and r.get("decision") == decision_id for r in self._pending()):
            raise ChatError(409, "这条决定你刚否决过，引擎下一拍读走", "already_answered")
        name = self._drop({"kind": "veto", "project": decision["project"], "decision": decision_id, "note": note, "via": "town",
                           "at": self.now_fn().isoformat(timespec="seconds")})
        self._log("veto", project=decision["project"], decision=decision_id, note_chars=len(note), file=name)
        return {"ok": True, "decision": decision_id, "project": decision["project"],
                "message": f"已否决：{self._t(str(decision['text'] or ''), 60)}。引擎下一拍叫醒主管，由它撤回并记进项目 docs。"}

    def say(self, payload) -> dict:
        """POST /api/autopilot/say {key, text}：给这个项目的主管留一句话。写一条 say 进 inbox。"""
        payload = self._payload(payload)
        project = self._known(payload.get("key"))
        text = self._words(payload.get("text"), "留的话", MAX_SAY_CHARS, required=True)
        name = self._drop({"kind": "say", "project": project["key"], "text": text, "via": "town", "at": self.now_fn().isoformat(timespec="seconds")})
        self._log("say", project=project["key"], chars=len(text), file=name)
        tail = "引擎下一拍叫醒主管来看。" if project["driven"] else "这个项目现在不归引擎驾驶（授权书没签，或者签后被改过）：签了之后主管才会看到。"
        return {"ok": True, "project": project["key"], "driven": project["driven"], "message": f"话留下了。{tail}"}

    def wake(self, payload) -> dict:
        """POST /api/autopilot/wake {key, reason?}：现在就叫醒这个项目一轮。写一条 wake 进 inbox。"""
        payload = self._payload(payload)
        project = self._known(payload.get("key"))
        reason = self._words(payload.get("reason"), "原因", MAX_REASON_CHARS)
        if not project["signed"]:
            raise ChatError(409, "这个项目的授权书还没签（或者签后被改过），引擎不会起这一轮：先签授权书", "unsigned")
        name = self._drop({"kind": "wake", "project": project["key"], "reason": reason or "手动叫醒", "via": "town", "at": self.now_fn().isoformat(timespec="seconds")})
        self._log("wake", project=project["key"], file=name)
        return {"ok": True, "project": project["key"], "message": "叫醒了：引擎下一拍起这一轮（急停或暂停着的话，恢复以后才起）。"}

    def pause(self, payload) -> dict:
        """POST /api/autopilot/pause {key 或 "all", on}：建或删暂停文件。停的是“起新的一轮”，在跑的那一轮会跑完；
        服务器上的作业不归它管（急停作业用指挥室的急停，或者 portfolio/STOP_ALL）。"""
        payload = self._payload(payload)
        key, on = payload.get("key"), payload.get("on")
        if not isinstance(on, bool):
            raise ChatError(400, "on 只能是 true 或 false", "bad_request")
        if key == "all":
            rel, name = STOP, "所有项目"
        else:
            project = self._known(key)
            rel, name = f"{PAUSE_DIR}/{key}", str(self._t(project["name"], 80) or key)
        path = self._inside(rel)
        try:
            if on:
                path.parent.mkdir(parents=True, exist_ok=True)
                self._inside(rel)
                if not os.path.lexists(path):
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        handle.write(json.dumps({"by": "town", "at": self.now_fn().isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
            elif os.path.lexists(path):
                if path.is_dir() and not path.is_symlink():
                    raise ChatError(500, f"{rel} 是个目录，不是暂停文件：到终端里看一眼", "bad_path")
                os.unlink(path)
        except FileExistsError:
            pass
        except OSError as exc:
            raise ChatError(500, f"暂停文件没改成：{exc.strerror or type(exc).__name__}", "pause_failed") from None
        self._log("pause", key=key, on=on)
        message = (f"{name}暂停了：引擎不再起新的一轮，在跑的那一轮会跑完。服务器上的作业不归它管。" if on
                   else f"{name}恢复了：引擎下一拍接着排。")
        state = self.pause_state()
        return {"ok": True, "key": key, "paused": on, "pause": state, "message": message}

    def _env(self) -> dict:
        env = town_chat.terminal_env(self.chat.env_extra if self.chat is not None else None)
        for name in [n for n in env if n.startswith("AUTOPILOT_")]:  # 这些变量会让脚本去签别的目录里的授权书
            del env[name]
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def _run_tty(self, argv, prompt, answer, timeout=SIGN_TIMEOUT_S) -> tuple:
        """在伪终端里跑一个脚本（签字脚本要终端），看到 prompt 就把 answer 打进去。返回 (退出码, 输出)。和审批台同一个办法。"""
        term = chatterm.TermSession(("autopilot", secrets.token_hex(4)), argv, str(self.root), self._env(), 120, 40)
        out, offset, sent, deadline = b"", 0, False, time.monotonic() + timeout
        clean = lambda data: fullmode.ANSI.sub("", data.decode("utf-8", errors="replace")).replace("\r\n", "\n").replace("\r", "\n").strip()  # noqa: E731
        while True:
            data, offset, exited, code = term.read_after(offset, 0.2)
            out += data
            if exited:
                return code, clean(out)
            if not sent and prompt.encode("utf-8") in out:
                term.write(answer.encode("utf-8") + b"\n")
                sent = True
            if time.monotonic() > deadline:
                term.close()
                raise ChatError(504, f"签字脚本 {timeout:g} 秒没跑完，已经停掉：{self._t(clean(out)[-300:], 400)}", "script_timeout")

    def sign(self, payload) -> dict:
        """POST /api/autopilot/sign {key, confirm, sha256}：配对过的浏览器里你本人签授权书。confirm 要等于项目编号，
        sha256 要等于授权书文件现在的 sha256（你看到的那一版）。跑的是 autopilot/charter.py sign，签完核对签字记录。"""
        payload = self._payload(payload)
        key, confirm, shown = payload.get("key"), payload.get("confirm"), payload.get("sha256")
        if not valid_key(key):
            raise ChatError(400, "key 不合规", "bad_request")
        if not isinstance(shown, str) or not re.fullmatch(r"[0-9a-f]{64}", shown):
            raise ChatError(400, "缺 sha256：先打开授权书看一眼再签", "bad_request")
        info = self.charter(key)
        if info is None:
            raise ChatError(404, "没有这份授权书", "no_charter")
        if confirm != key:
            raise ChatError(400, f"要输入项目编号 {key} 才能签", "bad_confirm")
        if info["sha256"] != shown:
            raise ChatError(409, "授权书刚变了，看一眼新的再签", "stale_view")
        if info["state"] == "broken":
            raise ChatError(409, f"这份授权书签不了：{self._t(info['problem'], 300)}。让 Claude 改好再签", "bad_charter")
        if info["state"] == "signed":
            raise ChatError(409, "这一版已经签过了", "already_signed")
        if not (self.root / CHARTER_SCRIPT).is_file():
            raise ChatError(503, f"签不了：找不到 {CHARTER_SCRIPT}", "no_script")
        if info["problem"] == NOT_MIGRATED:
            raise ChatError(409, NOT_MIGRATED, "not_migrated")
        if not self._busy.acquire(blocking=False):
            raise ChatError(409, "上一份还没签完", "busy")
        try:
            code, output = self._run_tty([self.python, "-I", CHARTER_SCRIPT, "sign", key], SIGN_PROMPT, confirm)
            after = self.charter(key)
            recorded = ((after or {}).get("record") or {}).get("sha256")
            self._log("sign", key=key, shown=shown, code=code, recorded=recorded)
            output = self._t(output, 4000) or ""
            if code != 0:
                raise ChatError(400, f"签字脚本没签：{output[-1500:]}", "script_refused", {"output": output})
            if recorded != shown:
                raise ChatError(500, f"签字记录里的哈希和你看到的对不上（记录 {str(recorded)[:12]}…，你看到 {shown[:12]}…）：文件可能在签字那一刻被改了。"
                                     "这个项目先别放行，问 Claude。", "hash_mismatch", {"output": output})
        finally:
            self._busy.release()
        doc = info["doc"] or {}
        record = (after or {}).get("record") or {}
        return {"ok": True, "key": key, "sha256": shown, "signed_at": self._t(record.get("signed_at"), 40), "output": output,
                "message": f"签好了：{self._t(doc.get('name'), 80) or key}（{self.mode_label(doc.get('mode')) or ''}）。引擎下一拍开始接手，第一轮先做接管对账。"}
