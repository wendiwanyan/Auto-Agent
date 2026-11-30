#!/usr/bin/env python3
"""Auto-Agent 小镇后端：只读地汇总自动化中台的真实状态，给小镇网页提供 /api/state。

用法（在项目根目录）：
  python3 town/server.py                       启动后打开它打印的地址（端口读 town/config.json，现在是 8766）
  python3 town/server.py --port 18765          换端口（--port 0 让系统挑一个空闲端口）
  python3 town/server.py --root <项目目录>      读别的项目目录（测试用；也可以设环境变量 TOWN_ROOT）
  TOWN_REMOTE=0 python3 town/server.py         不轮询远程 GPU 服务器

路由：
  GET /               页面（town/static/index.html，把里面的 __TOWN_TOKEN__ 换成这次启动的随机令牌）
  GET /static/<路径>   town/static/ 下的文件
  GET /api/state      中台状态快照，字段见 town/SPEC.md 第 2 节；加 ?demo=1 返回合成的演示数据（demo 为 true）；
                      portfolio 字段是四个项目的群岛数据（docs/town-projects-plan.md §2.6）
  GET /api/health     {"ok": true}
  /api/chat/*         对话亭（town/chat.py）：config、send、stream、cancel、conversations、conversation；
                      完整模式另有 answer、followup、mode、pending、inventory、consent、pair/start、pair/finish。
                      都要带请求头 X-Town-Token；Origin（有的话）只能是本服务器自己，Sec-Fetch-Site（有的话）只能是 same-origin。
                      完整模式的代码开关开着时，除了 config 和配对，都另要配对过的浏览器（HttpOnly cookie town_pair）
  GET  /api/todo        待办清单（town/todo.py）：要你回复的、要你在终端定的、最近已记；和对话亭一样三道检查
  POST /api/todo/terminal 这个项目专门处理待办的 Claude 终端 {room, action, key, choice, cols, rows}：要配对；字打进输入框，回车你按
  POST /api/todo/reply  回复一件待办 {key, choice, text}：服务器按 key 重新算出这一条，交给那个项目房间的 Claude
                      （对话亭的 todo 档，只能改那个项目的 docs/）；中台卡片和四个批准节点走下面的审批台，不走这里
  GET  /api/todo/desk?key=  审批台（town/desk.py）：一件事的详情（要批的内容、按钮、内容的 sha）；要配对
  POST /api/todo/desk/act   审批台的动作 {key, action, sha, typed, choice, answers, text}：要配对，sha 对不上 409
  /api/control*         指挥室（town/control.py）：每个项目的流水线、谁在做、有没有断；开 Agent 窗口和急停要配对
  /api/autopilot*       驾驶引擎的口子（town/autopilot.py，约定见 autopilot/README.md）：GET 看板、轮次、摘要、授权书（三道检查）；
                      POST answer、veto、say、wake、pause、sign 要配对、只收 JSON：往 autopilot/state/inbox/ 写一个 JSON、
                      建或删暂停文件、在伪终端里跑 autopilot/charter.py sign

底线（town/SPEC.md 第 0 节）：
- 只读：hub.db 用 SQLite 只读模式打开；不写项目里的任何文件；不调用 hub/hub.py。
  写入只有对话亭自己的记录 town/state/chats/（小镇自己的状态目录）、审批台里你点的按钮（town/desk.py），
  和配对过的浏览器里你给驾驶引擎的话：autopilot/state/inbox/ 里的 JSON、暂停文件（town/autopilot.py）
- 只读 Auto-Agent 目录里的文件（portfolio/ 也一样）；项目目录里只读每个对话房间固定的两份文件
  docs/NOW.md、docs/DECISIONS.md（待办用，不许指到房间目录外面）；绝不读取、绝不返回任何 secrets 文件
- 输出前清洗：不出现 IP、user@host、webhook、密钥、claude.ai 链接
- 只监听 127.0.0.1；Host 头只能是 127.0.0.1:<端口> 或 localhost:<端口>；不加 CORS 头
- 远程轮询只跑查询命令（nvidia-smi、ps、readlink、grep -c、ls、stat），间隔不少于 60 秒，失败只记错误
"""

import argparse
import datetime
import hmac
import base64
import json
import math
import mimetypes
import os
import random
import re
import secrets
import shlex
import shutil
import signal
import socketserver
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import zoneinfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote

TOWN_DIR = Path(__file__).resolve().parent
if str(TOWN_DIR) not in sys.path:
    sys.path.insert(0, str(TOWN_DIR))
import chat as town_chat  # noqa: E402  对话亭（同一目录下的 chat.py）
import fullmode as town_fullmode  # noqa: E402  完整模式的配对 cookie
import todo as town_todo  # noqa: E402  待办清单（同一目录下的 todo.py）
import desk as town_desk  # noqa: E402  审批台（同一目录下的 desk.py）
import control as town_control  # noqa: E402  指挥室（同一目录下的 control.py）
import autopilot as town_autopilot  # noqa: E402  驾驶引擎的口子（同一目录下的 autopilot.py；引擎本身在 <项目>/autopilot/）
DEFAULT_ROOT = TOWN_DIR.parent
STATIC_DIR = TOWN_DIR / "static"
HUB_LABEL = "com.autoagent.hub"

# unknown：中台重启时这个任务还在跑，结果不确定（hub/patches/r2-no-stuck-tasks.patch 加的）。
# 不算进行中（不在 OPEN_TASK_STATES 里）：中台不会自动重跑它，等你看过以后用 hub.py resolve 补记
TASK_STATES = ("queued", "pending_approval", "running", "done", "failed", "skipped", "rejected", "unknown")
OPEN_TASK_STATES = ("queued", "pending_approval", "running")
LEDGER_KINDS = ("final", "explore", "tune")
LEDGER_STATUSES = ("success", "failed", "interrupted")
BUILDING_BY_SKILL = {"lit-scan": "observatory", "lean-prove": "forge", "run-experiment": "lab",
                     "skill-retro": "workshop"}

DEFAULT_TICK_SECONDS = 30      # hub/hub.py 的 TICK_SECONDS，读不到时用它
LAUNCHCTL_TTL_S = 10           # launchctl 的结果缓存 10 秒
MIN_REMOTE_INTERVAL_S = 60     # 远程轮询的间隔不少于 60 秒
PROBE_POLL_TIMEOUT_S = 30      # portfolio/probe.json 打开的机器：一次查询最多这么久（target 隔着跳板机，实测约 3 秒）
PROBE_POLL_BUNDLES = {"gpu", "apps", "ps", "cwd"}  # 轮询脚本查的就是这几样：probe.json 没全写的机器不轮询
MAX_EVENTS = 50                # 返回最近 50 个事件
MAX_TASKS = 50                 # 返回最近 50 个任务；没结束的任务另外全部带上
MAX_RECENT_DECISIONS = 10
MAX_INBOX = 20
LOG_TAIL_LINES = 40
MAX_TEXT = 1000                # 摘要等自由文本最多返回这么多字

DEFAULT_CONFIG = {
    "port": 8765,
    "remote": {"enabled": False, "host": "gpu1", "interval_s": 60, "timeout_s": 20,
               "workdir": "/data/your-user/your-project",
               "ledger": "experiments/demo-gd-rate/runs.jsonl",
               "own_process_hint": "demo-gd-rate",
               "neighbor_process_hint": ""},
    # 对话亭：claude_bin 为 null 时按 PATH、/opt/homebrew/bin、/usr/local/bin 找；budget_usd_per_turn 为 null 表示每轮不设上限
    "chat": {"enabled": True, "claude_bin": None, "max_concurrent": 2, "timeout_min": 30,
             "max_message_chars": 20000, "budget_usd_per_turn": None},
}
MAX_CHAT_BODY = 64 * 1024      # 对话亭 POST 体最大 64 KB
SSE_PING_S = 15.0              # 流式输出没有新事件时，每 15 秒发一行注释保持连接


# ---------- 小工具 ----------

def warn(message: str) -> None:
    print(f"[小镇] {message}", file=sys.stderr, flush=True)


def env_off(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("0", "false", "no", "off")


def iso(dt):
    """本机本地时间的 ISO 字符串，精确到秒，不带时区。"""
    return dt.isoformat(timespec="seconds") if dt is not None else None


def from_ts(seconds: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(seconds)


def parse_time(value):
    """ISO 时间字符串转成本机本地时间（不带时区）；转不了返回 None。"""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def norm_time(value):
    return iso(parse_time(value))


def num(value):
    """有限的数字原样返回；None、NaN、布尔值、字符串等一律返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


def text_or_none(value, limit=200):
    return clean_text(value, limit) if isinstance(value, str) else None


# 链接开头按 ASCII 判断边界：紧贴着中文写的链接（"见https://…"）也认得出来
HOOK_URL = re.compile(r"(?<![A-Za-z0-9])(?:https?|wss?)://[^\s'\"<>]*hook[^\s'\"<>]*", re.IGNORECASE)
SECRET_PAIR = re.compile(r"(?<![A-Za-z])(webhook|secret|token|password|passwd|api[_-]?key|access[_-]?key|sign"
                         r"|密码|口令|令牌|密钥|秘钥)([\"'“”]?\s*[=:：＝]\s*[\"'“”]?)[^\s,;'\"，；。）)]{6,}", re.IGNORECASE)
# 不带 http(s):// 的 webhook 地址（"open.feishu.cn/open-apis/bot/v2/hook/…"、"hooks.slack.com/services/…"）
BARE_URL = re.compile(r"(?<![\w.@/-])(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?::\d+)?/[^\s'\"<>）)】」，。；]*")
# 单独出现的 22 位 artifact 编号（大小写字母和数字混着）
ARTIFACT_ID = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9]{22}(?![A-Za-z0-9_-])")
# 带"IP、地址、服务器、主机、叫"这类上下文的半截 IP（"服务器（文档里叫 60.171）"）
HALF_IP = re.compile(r"(IP|ip|Ip|地址|服务器|主机|机器|叫做|叫)(\s*[:：（(]?\s*)((?:\d{1,3}\.){1,2}\d{1,3})(?![\d.])")
CLAUDE_AI_LINK = re.compile(r"(?:https?://)?(?:[\w-]+\.)*claude\.ai\b[^\s'\"<>）)】」]*", re.IGNORECASE)
ANY_URL = re.compile(r"(?<![A-Za-z0-9])(?:https?|wss?|ftp)://[^\s<>\"'）)】」]+", re.IGNORECASE)
IPV4 = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])")
IPV6 = re.compile(r"(?<![\w:.])(?:(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}"
                  r"|(?:[0-9A-Fa-f]{1,4}:)*[0-9A-Fa-f]{0,4}::(?:[0-9A-Fa-f]{1,4}:)*[0-9A-Fa-f]{0,4})(?![\w:])",
                  re.ASCII)  # ASCII：紧贴中文的地址也认得出来
USER_AT_HOST = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*")
HOME_DIR = str(Path.home())
HOME_RE = re.compile(re.escape(HOME_DIR) + r"(?![\w.-])") if HOME_DIR not in ("", "/") else None


def _bare_hook(match) -> str:
    text = match.group(0).lower()
    return "（已隐藏的链接）" if "hook" in text or "open-apis/bot" in text else match.group(0)


def _artifact_id(match) -> str:
    token = match.group(0)
    if re.search(r"[A-Z]", token) and re.search(r"[a-z]", token) and re.search(r"\d", token):
        return "（已隐藏的编号）"
    return token


def _half_ip(match) -> str:
    parts = match.group(3).split(".")
    if all(int(x) <= 255 for x in parts) and any(len(x) >= 2 for x in parts):
        return match.group(1) + match.group(2) + "（已隐藏的地址）"
    return match.group(0)


def _hide_ipv6(match) -> str:
    """只隐藏真的像 IPv6 地址的（规则和对话亭一样，见 chat.looks_like_ipv6）；Lean 和 Haskell 里的 ::、
    std::vector、a::b、Python 切片 a[1::2] 照常显示。"""
    return "（已隐藏的地址）" if town_chat.looks_like_ipv6(match.group(0)) else match.group(0)


def clean_text(value, limit=MAX_TEXT, strict=False):
    """返回给网页的自由文本：隐藏像 webhook 的链接、claude.ai 链接、IP 地址和 user@host（含邮箱），
    家目录写成 ~（不显示本机用户名）；strict 时再隐藏 secret=… 这类写法；过长的截断。"""
    if value is None:
        return None
    text = str(value)
    if len(text) > 4 * limit + 200:  # 很长的文字先粗截一下，免得正则跑太久
        text = text[:4 * limit + 200]
    text = HOOK_URL.sub("（已隐藏的链接）", text)
    text = BARE_URL.sub(_bare_hook, text)
    text = CLAUDE_AI_LINK.sub("（已隐藏的链接）", text)
    text = ARTIFACT_ID.sub(_artifact_id, text)
    text = USER_AT_HOST.sub("（已隐藏）", text)
    text = IPV4.sub("（已隐藏的地址）", text)
    text = HALF_IP.sub(_half_ip, text)
    text = IPV6.sub(_hide_ipv6, text)
    if HOME_RE is not None:
        text = HOME_RE.sub("~", text)
    if strict:
        text = SECRET_PAIR.sub(r"\1\2（已隐藏）", text)
    return text if len(text) <= limit else text[:limit] + "…"


def is_secret_path(path, root) -> bool:
    """路径本身或它指向的真实文件，只要有一段名字含 secret，就当作 secrets 文件，一律不读。"""
    candidates = [Path(path)]
    try:
        candidates.append(Path(os.path.realpath(path)))
    except (OSError, ValueError):
        return True
    for candidate in candidates:
        try:
            parts = candidate.relative_to(root).parts
        except ValueError:
            parts = candidate.parts
        if any("secret" in part.lower() for part in parts):
            return True
    return False


def dicts(value) -> list:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def scan(folder) -> list:
    """目录里的条目，按名字排序；目录不存在时返回空列表。"""
    try:
        with os.scandir(folder) as entries:
            return sorted(entries, key=lambda entry: entry.name)
    except OSError:
        return []


def entry_is_file(entry) -> bool:
    try:
        return entry.is_file()
    except OSError:
        return False


def entry_is_dir(entry) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        return False


def visible(name: str) -> bool:
    """不是隐藏文件，名字也不含 secret。"""
    return not name.startswith(".") and "secret" not in name.lower()


# ---------- 配置 ----------

def load_config(town_dir=TOWN_DIR) -> dict:
    """读 town/config.json；没有（或读不了）就用 town/config.example.json；缺的字段用内置默认值补上。"""
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    for name in ("config.json", "config.example.json"):
        path = Path(town_dir) / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            warn(f"配置文件 {path.name} 读不了（{exc}），改用下一个")
            continue
        if not isinstance(data, dict):
            warn(f"配置文件 {path.name} 不是 JSON 对象，改用下一个")
            continue
        if isinstance(data.get("port"), int) and not isinstance(data.get("port"), bool):
            config["port"] = data["port"]
        if isinstance(data.get("remote"), dict):
            config["remote"].update(data["remote"])
        if isinstance(data.get("chat"), dict):
            config["chat"].update(data["chat"])
        break
    return config


# ---------- 读文件 ----------

def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def read_head(path, max_lines=60) -> list:
    """文件开头的几行（每行最多 4096 字），不读整个文件。"""
    lines = []
    with open(path, encoding="utf-8", errors="replace") as handle:
        for _ in range(max_lines):
            line = handle.readline(4096)
            if not line:
                break
            lines.append(line.rstrip("\r\n"))
    return lines


def read_tail(path, count) -> list:
    """文件最后 count 个非空行：从尾部往前读，不读整个文件。"""
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = position = handle.tell()
        data = b""
        block = 8192
        while position > 0 and data.count(b"\n") <= count and size - position < 8 * 1024 * 1024:
            step = min(block, position)
            position -= step
            handle.seek(position)
            data = handle.read(step) + data
            block *= 2
    lines = data.decode("utf-8", errors="replace").splitlines()
    if position > 0 and lines:
        lines = lines[1:]  # 第一行可能只读到一半
    return [line for line in lines if line.strip()][-count:]


LOG_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) ?(.*)$")


def parse_log_tail(path) -> list:
    """中台日志最后 40 行。每行形如 `2026-11-02 22:33:17 内容`；对不上格式的行（比如报错堆栈）time 为 null。"""
    entries = []
    for line in read_tail(path, LOG_TAIL_LINES):
        match = LOG_LINE.match(line)
        if match:
            entries.append({"time": f"{match.group(1)}T{match.group(2)}",
                            "text": clean_text(match.group(3), 500, strict=True)})
        else:
            entries.append({"time": None, "text": clean_text(line.rstrip(), 500, strict=True)})
    return entries


def parse_tick(path) -> int:
    with open(path, encoding="utf-8", errors="replace") as handle:
        match = re.search(r"^TICK_SECONDS\s*=\s*(\d+)", handle.read(), re.MULTILINE)
    value = int(match.group(1)) if match else DEFAULT_TICK_SECONDS
    return value if value > 0 else DEFAULT_TICK_SECONDS


def read_title(path):
    """收件箱通知的标题：第一行去掉开头的 #。"""
    lines = read_head(path, 1)
    if not lines:
        return None
    first = lines[0].lstrip("﻿").strip()
    if first.startswith("#"):
        first = first.lstrip("#").strip()
    return clean_text(first, 200) or None


BRIEF_STATUS = re.compile(r"^-\s*状态\s*[：:]\s*(.*)$")
BRIEF_CREATED = re.compile(r"^-\s*创建日期\s*[：:]\s*(.*)$")


def parse_brief(path) -> dict:
    """研究简报的标题（`# 研究简报：` 后面的部分）、状态（`- 状态：` 那一行，去掉括号里的说明）和创建日期。"""
    lines = read_head(path, 60)
    title = status = created = None
    if lines:
        first = lines[0].lstrip("﻿").strip()
        for prefix in ("# 研究简报：", "# 研究简报:"):
            if first.startswith(prefix):
                first = first[len(prefix):]
                break
        else:
            if first.startswith("#"):
                first = first.lstrip("#")
        title = clean_text(first.strip(), 200) or None
    for line in lines:
        line = line.strip()
        match = BRIEF_STATUS.match(line)
        if match and status is None:
            status = re.split(r"[（(]", match.group(1), maxsplit=1)[0].strip() or None
        match = BRIEF_CREATED.match(line)
        if match and created is None:
            created = match.group(1).strip() or None
    return {"title": title, "status": status, "created": created}


def parse_audit(path):
    """审计报告是否通过：看 `- 结论：通过/未通过`；没有结论行时，含"全部通过"算通过、含"[失败]"算没通过，否则 null。"""
    with open(path, encoding="utf-8", errors="replace") as handle:
        text = handle.read(200_000)
    match = re.search(r"结论\s*[：:]\s*(未通过|通过)", text)
    if match:
        return match.group(1) == "通过"
    if "全部通过" in text:
        return True
    if "[失败]" in text:
        return False
    return None


def count_changelog(path) -> int:
    with open(path, encoding="utf-8", errors="replace") as handle:
        return sum(1 for line in handle if line.startswith("| 20"))


def expected_final_runs(protocol: dict):
    """协议里每个实验的组数 × 种子数之和。"""
    experiments = protocol.get("experiments")
    if not isinstance(experiments, list):
        return None
    total = 0
    for experiment in dicts(experiments):
        arms, seeds = experiment.get("arms"), experiment.get("seeds")
        total += (len(arms) if isinstance(arms, list) else 0) * (len(seeds) if isinstance(seeds, list) else 0)
    return total


class FileCache:
    """按修改时间缓存文件的解析结果：文件没变就不重新读。不读任何 secrets 文件。"""

    def __init__(self, root: Path):
        self.root = root
        self._entries = {}
        self._lock = threading.Lock()

    def get(self, path: Path, parse, default=None):
        if is_secret_path(path, self.root):
            return default
        try:
            info = os.stat(path)
        except OSError:
            return default
        if not stat.S_ISREG(info.st_mode):
            return default
        key = (info.st_mtime_ns, info.st_size, info.st_ino)
        with self._lock:
            hit = self._entries.get(path)
        if hit is not None and hit[0] == key:
            return hit[1]
        try:
            value = parse(path)
        except Exception as exc:  # 文件坏了就当没有，下次文件变了再试
            warn(f"{path} 读不了：{exc!r}")
            value = default
        with self._lock:
            self._entries[path] = (key, value)
        return value


def add_ledger_line(counts: dict, raw: bytes) -> None:
    raw = raw.strip()
    if not raw:
        return
    try:
        record = json.loads(raw)
    except ValueError:
        return
    if isinstance(record, dict):
        key = (record.get("kind"), record.get("status"))
        if all(isinstance(part, str) for part in key):
            counts[key] = counts.get(key, 0) + 1


class LedgerCounter:
    """统计账本 runs*.jsonl 里每种 kind × status 的条数，文件没变就用缓存。
    小文件一变就从头数（结果精确）；大文件只读新追加的部分（账本只追加），
    文件被换掉、变短、开头或已读部分的末尾对不上时从头再数。"""

    ANCHOR = 64                           # 记下开头和已读部分末尾各 64 个字节，用来确认文件只是在后面追加
    FULL_RECOUNT_BYTES = 4 * 1024 * 1024  # 不超过这么大的文件，每次变了都从头数

    def __init__(self, root: Path):
        self.root = root
        self._files = {}
        self._lock = threading.Lock()

    def counts(self, path: Path) -> dict:
        if is_secret_path(path, self.root):
            return {}
        try:
            info = os.stat(path)
        except OSError:
            return {}
        if not stat.S_ISREG(info.st_mode):
            return {}
        key = (info.st_mtime_ns, info.st_size, info.st_ino)
        with self._lock:
            entry = self._files.get(path)
            if entry is not None and entry["key"] == key:
                return entry["total"]
            if info.st_size <= self.FULL_RECOUNT_BYTES:
                entry = None
            try:
                entry = self._update(path, info, entry)
            except OSError:
                return {}
            entry["key"] = key
            self._files[path] = entry
            return entry["total"]

    def _update(self, path, info, entry):
        with open(path, "rb") as handle:
            if entry is not None and entry["ino"] == info.st_ino and entry["offset"] <= info.st_size:
                head = handle.read(len(entry["head"]))
                start = entry["offset"] - len(entry["anchor"])
                handle.seek(start)
                if head != entry["head"] or handle.read(entry["offset"] - start) != entry["anchor"]:
                    entry = None
            else:
                entry = None
            if entry is None:
                entry = {"ino": info.st_ino, "offset": 0, "head": b"", "anchor": b"", "counts": {}}
                handle.seek(0)
            data = handle.read(max(0, info.st_size - entry["offset"]))
        end = data.rfind(b"\n") + 1
        counts = dict(entry["counts"])
        for line in data[:end].splitlines():
            add_ledger_line(counts, line)
        if end:
            if len(entry["head"]) < self.ANCHOR:
                entry["head"] = (entry["head"] + data[:end])[:self.ANCHOR]
            entry["anchor"] = (entry["anchor"] + data[:end])[-self.ANCHOR:]
            entry["offset"] += end
        entry["counts"] = counts
        total = dict(counts)
        add_ledger_line(total, data[end:])  # 最后一行还没换行时，能解析就先算上，但不记进已读部分
        entry["total"] = total
        return entry


# ---------- hub.db（只读） ----------

def empty_db() -> dict:
    return {"kv": {}, "events": [], "tasks": [], "task_stats": [], "cost_rows": [],
            "decisions_open": [], "decisions_recent": []}


class HubDb:
    """用 SQLite 只读模式读 hub.db。被锁时重试一次，再失败就返回上一次读到的快照并标记 stale。"""

    def __init__(self, path: Path, root: Path, timeout: float = 2.0):
        self.path = path
        self.root = root
        self.timeout = timeout
        self._last = None

    def read(self, now: datetime.datetime):
        """返回 (数据, 是否过期)。数据库文件不存在时返回空数据（不算过期）。"""
        if is_secret_path(self.path, self.root) or not self.path.is_file():
            return empty_db(), False
        error = None
        for _ in range(2):
            try:
                data = self._query(now)
            except sqlite3.Error as exc:
                error = exc
                continue
            self._last = data
            return data, False
        warn(f"hub.db 暂时读不了（{error}），先返回上一次的快照")
        return (self._last if self._last is not None else empty_db()), True

    def _query(self, now):
        conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=self.timeout,
                               isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
            conn.execute("begin")  # 一个读事务里读完，几张表互相对得上
            data = empty_db()
            data["kv"] = {row["key"]: row["value"]
                          for row in self._rows(conn, "select key, value from kv where key like 'schedule:%'")}
            data["events"] = [dict(row) for row in self._rows(
                conn, "select * from events order by id desc limit ?", (MAX_EVENTS,))][::-1]
            data["tasks"] = [dict(row) for row in self._rows(
                conn, "select * from tasks where status in (?, ?, ?) "
                      "or id in (select id from tasks order by id desc limit ?) order by id",
                (*OPEN_TASK_STATES, MAX_TASKS))]
            data["task_stats"] = [tuple(row) for row in self._rows(
                conn, "select rule, status, count(*), coalesce(sum(cost_usd), 0), max(id) from tasks "
                      "group by rule, status",
                fallback="select rule, status, count(*), 0, max(id) from tasks group by rule, status")]
            since = (now - datetime.timedelta(days=31)).isoformat(timespec="seconds")
            data["cost_rows"] = [tuple(row) for row in self._rows(
                conn, "select ended_at, cost_usd from tasks where cost_usd > 0 and ended_at >= ?", (since,))]
            data["decisions_open"] = [dict(row) for row in self._rows(
                conn, "select * from decisions where status = 'open' order by id")]
            data["decisions_recent"] = [dict(row) for row in self._rows(
                conn, "select * from decisions where status = 'answered' "
                      "order by coalesce(answered_at, '') desc, id desc limit ?", (MAX_RECENT_DECISIONS,))]
            conn.execute("commit")
            return data
        finally:
            conn.close()

    @staticmethod
    def _rows(conn, sql, params=(), fallback=None):
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such column" in str(exc) and fallback:
                return HubDb._rows(conn, fallback, params)
            if "no such table" in str(exc) or "no such column" in str(exc):
                return []  # 空数据库或者老版本的表结构：这张表当作空的
            raise


# ---------- 中台是否活着 ----------

class LaunchctlProbe:
    """`launchctl list com.autoagent.hub`，解析 "PID" = 数字;，结果缓存 10 秒。
    返回 (状态, pid)，状态是 ok（服务已加载）、not_loaded（没有这个服务）或 unavailable（launchctl 用不了）。"""

    def __init__(self, command=None, label=HUB_LABEL, ttl=LAUNCHCTL_TTL_S):
        self.command = list(command) if command else [shutil.which("launchctl") or "/bin/launchctl"]
        self.label = label
        self.ttl = ttl
        self._cached = None
        self._at = 0.0
        self._lock = threading.Lock()

    def get(self):
        with self._lock:
            if self._cached is not None and time.monotonic() - self._at < self.ttl:
                return self._cached
            self._cached = self._probe()
            self._at = time.monotonic()
            return self._cached

    def _probe(self):
        try:
            result = subprocess.run([*self.command, "list", self.label], capture_output=True, text=True,
                                    timeout=3, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return "unavailable", None
        output = (result.stdout or "") + (result.stderr or "")
        if result.returncode == 0:
            match = re.search(r'"PID"\s*=\s*(\d+)\s*;', result.stdout or "")
            return "ok", int(match.group(1)) if match else None
        if result.returncode == 113 or "could not find service" in output.lower():
            return "not_loaded", None
        return "unavailable", None


# ---------- 规则、定时任务和各类视图 ----------

def last_slot(schedule: dict, now: datetime.datetime) -> datetime.datetime:
    """复刻 hub/hub.py 的 last_slot：不晚于 now 的最近一个计划时间。weekday 用 ISO 编号，1 是周一。
    （hub 用 `"weekday" in schedule` 判断；这里把 weekday 写成 null 也当作每天。）"""
    hour, minute = map(int, str(schedule["at"]).split(":"))
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    weekday = schedule.get("weekday")
    if weekday is not None:
        slot -= datetime.timedelta(days=(slot.isoweekday() - int(weekday)) % 7)
        if slot > now:
            slot -= datetime.timedelta(days=7)
    elif slot > now:
        slot -= datetime.timedelta(days=1)
    return slot


def schedule_timing(schedule: dict, recorded, now: datetime.datetime) -> dict:
    """last_slot 取 kv 表里中台记下的时间；next_run 按 hub 的算法再加 1 天或 7 天。
    这一轮已经到点而中台还没处理（kv 里的时间早于这一轮）时，next_run 就是这一轮，倒计时为 0。"""
    result = {"last_slot": norm_time(recorded), "next_run": None, "seconds_to_next": None}
    try:
        slot = last_slot(schedule, now)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return result
    recorded_at = parse_time(recorded)
    if recorded_at is not None and recorded_at < slot:
        next_run = slot
    else:
        next_run = slot + datetime.timedelta(days=7 if schedule.get("weekday") is not None else 1)
    result["next_run"] = iso(next_run)
    result["seconds_to_next"] = max(0, math.ceil(next_run.timestamp() - now.timestamp()))
    return result


def building_for(rule: dict) -> str:
    if rule.get("kind") == "checks":
        return "inspection"
    skill = rule.get("skill")
    return BUILDING_BY_SKILL.get(skill, "factory") if isinstance(skill, str) else "factory"


def rule_timeout(rule: dict):
    """hub 的默认值：checks 任务 60 分钟，claude 任务 30 分钟。"""
    kind = rule.get("kind")
    default = {"checks": 60, "claude": 30}.get(kind) if isinstance(kind, str) else None
    return num(rule.get("timeout_min", default))


def rule_budget(rule: dict):
    """hub 的默认值：claude 任务 1 美元，写成 null 表示不设上限；checks 任务不花钱。"""
    if rule.get("kind") == "claude":
        return num(rule.get("budget_usd", 1))
    return num(rule.get("budget_usd"))


def empty_stats() -> dict:
    return {"total": 0, "done": 0, "failed": 0, "skipped": 0, "running": 0, "pending_approval": 0,
            "queued": 0, "rejected": 0, "unknown": 0, "cost_usd": 0.0, "last_task_id": None}


def stats_by_rule(task_stats) -> dict:
    out = {}
    for rule, status, count, cost, max_id in task_stats:
        stats = out.setdefault(rule, empty_stats())
        stats["total"] += count
        if status in TASK_STATES:
            stats[status] += count
        stats["cost_usd"] += num(cost) or 0.0
        if isinstance(max_id, int) and (stats["last_task_id"] is None or max_id > stats["last_task_id"]):
            stats["last_task_id"] = max_id
    for stats in out.values():
        stats["cost_usd"] = round(float(stats["cost_usd"]), 4)
    return out


def rule_view(rule: dict, schedule, watch, stats) -> dict:
    when = rule.get("when") if isinstance(rule.get("when"), dict) else {}
    types = when.get("types")
    return {
        "name": rule["name"],
        "kind": rule.get("kind"),
        "skill": rule.get("skill"),
        "trigger": {"source": when.get("source"),
                    "types": [t for t in types if isinstance(t, str)] if isinstance(types, list) else []},
        "approval": rule.get("approval", "ask"),
        "notify": rule.get("notify", "always"),
        "model": rule.get("model"),
        "effort": rule.get("effort"),
        "ultracode": bool(rule.get("ultracode", False)),
        "timeout_min": rule_timeout(rule),
        "budget_usd": rule_budget(rule),
        "access": rule.get("access"),
        "requires": rule.get("requires"),
        "building": building_for(rule),
        "schedule": schedule,
        "watch": watch,
        "stats": stats,
    }


def event_view(row: dict) -> dict:
    return {"id": row.get("id"), "source": row.get("source"), "type": row.get("type"),
            "subject": row.get("subject"), "summary": clean_text(row.get("summary")),
            "status": row.get("status"), "rule": row.get("rule"), "created_at": norm_time(row.get("created_at"))}


def task_view(row: dict, rules_by_name: dict, now: datetime.datetime) -> dict:
    started, ended = parse_time(row.get("started_at")), parse_time(row.get("ended_at"))
    elapsed = None
    if started is not None:
        end = ended or (now if row.get("status") == "running" else None)
        if end is not None:
            elapsed = max(0, int((end - started).total_seconds()))
    rule = rules_by_name.get(row.get("rule"))
    return {"id": row.get("id"), "event_id": row.get("event_id"), "rule": row.get("rule"),
            "status": row.get("status"), "created_at": norm_time(row.get("created_at")),
            "started_at": iso(started), "ended_at": iso(ended), "cost_usd": num(row.get("cost_usd")),
            "summary": clean_text(row.get("summary")), "elapsed_s": elapsed,
            "timeout_min": rule["timeout_min"] if rule else None,
            # 失败后由你用 hub.py resolve 补记的"已收尾"；旧数据库没有这两列时都是 null
            "resolved_at": norm_time(row.get("resolved_at")), "resolved_note": text_or_none(row.get("resolved_note"), 300)}


def parse_options(raw) -> list:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if isinstance(v, (str, int, float)) and not isinstance(v, bool)]


def decisions_view(db: dict) -> dict:
    return {
        "open": [{"id": row.get("id"), "task_id": row.get("task_id"), "title": clean_text(row.get("title"), 300),
                  "created_at": norm_time(row.get("created_at")), "options": parse_options(row.get("options"))}
                 for row in db["decisions_open"]],
        "recent": [{"id": row.get("id"), "task_id": row.get("task_id"), "title": clean_text(row.get("title"), 300),
                    "answer": row.get("answer"), "answered_at": norm_time(row.get("answered_at"))}
                   for row in db["decisions_recent"]],
    }


def empty_costs() -> dict:
    return {"day": {"usd": 0.0, "tasks": 0}, "week": {"usd": 0.0, "tasks": 0}, "month": {"usd": 0.0, "tasks": 0},
            "alerts": {"per_task_usd": None, "daily_usd": None, "weekly_usd": None}, "running_tasks": 0}


def costs_view(cost_rows, alerts, running: int, now: datetime.datetime) -> dict:
    """按 tasks.ended_at 统计最近 24 小时、7 天、30 天的花费；和 `hub.py costs` 一样只数花了钱的任务。"""
    out = empty_costs()
    rows = [(parse_time(ended_at), num(cost)) for ended_at, cost in cost_rows]
    for name, days in (("day", 1), ("week", 7), ("month", 30)):
        since = now - datetime.timedelta(days=days)
        picked = [cost for ended, cost in rows if ended is not None and cost is not None and cost > 0 and ended >= since]
        out[name] = {"usd": round(float(sum(picked)), 4), "tasks": len(picked)}
    alerts = alerts if isinstance(alerts, dict) else {}
    out["alerts"] = {key: num(alerts.get(key)) for key in ("per_task_usd", "daily_usd", "weekly_usd")}
    out["running_tasks"] = running
    return out


def default_hub() -> dict:
    return {"alive": None, "pid": None, "tick_seconds": DEFAULT_TICK_SECONDS, "log_tail": []}


def empty_skills() -> dict:
    return {"skills": [], "agents": [], "changelog_entries": 0}


def disabled_remote(host) -> dict:
    return {"enabled": False, "host": host, "ok": None, "checked_at": None, "error": None, "gpu": None,
            "processes": [], "jobs": [], "ledger_final_lines": None}


def empty_state(now: datetime.datetime, remote: dict) -> dict:
    return {"generated_at": iso(now), "stale": True, "demo": False, "hub": default_hub(), "rules": [],
            "schedules": [], "watches": [], "events": [], "tasks": [], "decisions": {"open": [], "recent": []},
            "costs": empty_costs(), "inbox": [], "research": {"briefs": []}, "experiments": [],
            "lean": {"approved_statements": []}, "skills": empty_skills(), "remote": remote,
            "portfolio": disabled_portfolio("汇总状态出错，项目群岛暂时不显示"), "autopilot": {"enabled": False}, "control": None}


# ---------- 远程 GPU 服务器（只读查询） ----------

REMOTE_SECTIONS = ("GPU", "APPS", "GPUIDX", "APPGPU", "PS", "CWD", "LEDGER", "JOBS", "END")
MAX_REMOTE_GPUS = 16


def remote_script(workdir: str, ledger: str) -> str:
    """在远程服务器上跑的命令：只查询，不写任何东西。各段用 ##名字 分隔，最后一行 ##END 表示跑完了。"""
    lines = [
        "echo '##GPU'",
        "nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits "
        "2>&1 | head -n 16",
        "echo '##APPS'",
        "apps=$(nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits 2>/dev/null)",
        "printf '%s\\n' \"$apps\" | head -n 64",
        "echo '##GPUIDX'",  # 每张卡的编号和 UUID，用来把进程对到具体哪张卡（多卡机器）
        "nvidia-smi --query-gpu=index,uuid --format=csv,noheader,nounits 2>/dev/null | head -n 16",
        "echo '##APPGPU'",
        "nvidia-smi --query-compute-apps=pid,gpu_uuid --format=csv,noheader,nounits 2>/dev/null | head -n 64",
        "echo '##PS'",
        "pids=$(printf '%s\\n' \"$apps\" | cut -d, -f1 | tr -dc '0-9\\n' | grep . | head -n 64 | paste -sd, -)",
        "[ -n \"$pids\" ] && ps -o pid=,args= -p \"$pids\" 2>/dev/null | cut -c1-400",
        "echo '##CWD'",  # 工作目录：我们的实验常用相对路径启动，光看命令行认不出来
        "for p in $(printf '%s' \"$pids\" | tr ',' ' '); do "
        "printf '%s %s\\n' \"$p\" \"$(readlink /proc/$p/cwd 2>/dev/null | cut -c1-300)\"; done",
        "echo '##LEDGER'",
    ]
    base = workdir.rstrip("/")
    if base and ledger:
        lines.append(f"grep -c '\"kind\": \"final\"' {shlex.quote(base + '/' + ledger)} 2>/dev/null")
    lines.append("echo '##JOBS'")
    if base:
        lines.append(f"cd {shlex.quote(base + '/logs')} 2>/dev/null && ls -t 2>/dev/null | head -n 16 | "
                     "while IFS= read -r f; do printf '%s %s\\n' \"$(stat -c %Y -- \"$f\" 2>/dev/null || echo -)\" "
                     "\"$f\"; done")
    lines.append("echo '##END'")
    return "\n".join(lines)


def to_int(text):
    try:
        return int(float(str(text).strip()))
    except (ValueError, OverflowError):
        return None


def classify_process(args, hint: str, cwd=None, neighbor_hint: str = "") -> str:
    """命令行或工作目录含 neighbor_hint 算 neighbor（同机邻居任务）；含 own_process_hint 算 town（我们的实验）；其他算 other。
    （实验常在代码目录里用相对路径启动，所以工作目录也看。）"""
    text = f"{args or ''} {cwd or ''}"
    if neighbor_hint and neighbor_hint.lower() in text.lower():
        return "neighbor"
    if hint and hint in text:
        return "town"
    return "other"


def process_label(args):
    """进程的短名字：脚本文件名（.py/.sh），或 python -m 的模块名，或程序名。不返回完整命令行。"""
    if not args:
        return None
    parts = args.split()
    for part in parts[1:]:
        base = part.rsplit("/", 1)[-1]
        if base.endswith((".py", ".sh")):
            return clean_text(base, 80)
    for index, part in enumerate(parts[:-1]):
        if part == "-m":
            return clean_text(parts[index + 1], 80)
    return clean_text(parts[0].rsplit("/", 1)[-1], 80)


def parse_remote_output(text: str, hint: str, neighbor_hint: str = ""):
    """解析远程命令的输出。返回 (数据, 是否完整跑完)。
    gpu 仍是第一张卡（老字段不变）；所有卡和"哪个进程在哪张卡上"放在 detail 里，只给项目群岛内部用，不直接返回给网页。"""
    sections, current = {}, None
    for line in text.splitlines():
        marker = line.strip()
        if marker.startswith("##") and marker[2:] in REMOTE_SECTIONS:
            current = marker[2:]
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    gpus = []
    for line in sections.get("GPU", []):
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 4 and to_int(parts[2]) is not None and len(gpus) < MAX_REMOTE_GPUS:
            gpus.append({"index": len(gpus), "name": clean_text(parts[0], 80), "used_mib": to_int(parts[1]),
                         "total_mib": to_int(parts[2]), "util": to_int(parts[3])})
    gpu = {key: gpus[0][key] for key in ("name", "used_mib", "total_mib", "util")} if gpus else None
    uuid_by_index = {}
    for line in sections.get("GPUIDX", []):
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 2 and parts[0].isdigit():
            uuid_by_index[int(parts[0])] = parts[1]
    for item in gpus:
        item["uuid"] = uuid_by_index.get(item["index"])
    gpu_of_pid = {}
    for line in sections.get("APPGPU", []):
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 2 and parts[0].isdigit():
            gpu_of_pid[int(parts[0])] = parts[1]
    args_by_pid, cwd_by_pid = {}, {}
    for section, target in (("PS", args_by_pid), ("CWD", cwd_by_pid)):
        for line in sections.get(section, []):
            fields = line.strip().split(None, 1)
            if fields and fields[0].isdigit():
                target[int(fields[0])] = fields[1] if len(fields) > 1 else ""
    processes, procs = [], []
    for line in sections.get("APPS", []):
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 2 and parts[0].isdigit():
            pid = int(parts[0])
            args = args_by_pid.get(pid)
            owner = classify_process(args, hint, cwd_by_pid.get(pid), neighbor_hint)
            processes.append({"pid": pid, "used_mib": to_int(parts[1]), "owner": owner,
                              "label": process_label(args)})
            # 命令行和工作目录只留在服务器内存里，用来按 hosts.json 的规则认项目；绝不返回给网页
            procs.append({"pid": pid, "used_mib": to_int(parts[1]), "owner": owner, "gpu_uuid": gpu_of_pid.get(pid),
                          "text": f"{args or ''} {cwd_by_pid.get(pid) or ''}"[:800]})
    ledger = next((to_int(line) for line in sections.get("LEDGER", []) if line.strip()), None)
    jobs = {}
    for line in sections.get("JOBS", []):
        stamp_text, _, name = line.partition(" ")
        name = name.strip()
        if not name:
            continue
        stem = name.rsplit(".", 1)[0] if "." in name.lstrip(".") else name
        mtime = int(stamp_text) if stamp_text.isdigit() else None
        if stem not in jobs or (mtime or 0) > (jobs[stem] or 0):
            jobs[stem] = mtime
    ordered = sorted(jobs.items(), key=lambda item: (item[1] is None, -(item[1] or 0)))[:8]
    job_list = [{"name": clean_text(name, 80), "mtime": iso(from_ts(mtime)) if mtime is not None else None}
                for name, mtime in ordered]
    data = {"gpu": gpu, "processes": processes, "jobs": job_list, "ledger_final_lines": ledger,
            "detail": {"gpus": gpus, "procs": procs}}
    return data, "END" in sections


class RemotePoller:
    """后台线程：每 interval_s 秒（不少于 60）用 ssh 跑一次只读查询。失败不重试，记下错误，下一轮再来。"""

    HOST = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._@-]*$")

    def __init__(self, cfg: dict, ssh_cmd=None, now_fn=None):
        cfg = cfg if isinstance(cfg, dict) else {}
        self.host = str(cfg.get("host") or "")
        self.interval = max(MIN_REMOTE_INTERVAL_S, num(cfg.get("interval_s")) or MIN_REMOTE_INTERVAL_S)
        timeout = num(cfg.get("timeout_s"))
        self.timeout = min(120, max(1, timeout if timeout is not None else 20))
        self.workdir = str(cfg.get("workdir") or "")
        self.ledger = str(cfg.get("ledger") or "")
        self.hint = str(cfg.get("own_process_hint") or "")
        self.neighbor_hint = str(cfg.get("neighbor_process_hint") or "")
        self.ssh_cmd = list(ssh_cmd) if ssh_cmd else [shutil.which("ssh") or "/usr/bin/ssh"]
        self.now_fn = now_fn or datetime.datetime.now
        self.problem = None if self.HOST.match(self.host) else f"远程主机名不合法：{self.host!r}"
        self._state = {"ok": None, "checked_at": None, "error": None, "gpu": None, "processes": [], "jobs": [],
                       "ledger_final_lines": None, "detail": None}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._proc = None

    def command(self) -> list:
        return [*self.ssh_cmd, "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", self.host,
                remote_script(self.workdir, self.ledger)]

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="town-remote", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:  # 一轮出错不影响下一轮
                self._finish(False, clean_text(f"远程轮询出错：{exc!r}", 300))
            if self._stop.wait(self.interval):
                break

    def poll_once(self) -> None:
        if self.problem:
            self._finish(False, self.problem)
            return
        try:
            proc = subprocess.Popen(self.command(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, start_new_session=True)
        except OSError as exc:
            self._finish(False, f"运行 ssh 失败：{exc.strerror or exc}")
            return
        self._proc = proc
        try:
            out, err = proc.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            self._kill(proc)
            self._finish(False, f"连接 {self.host} 超时（超过 {self.timeout:g} 秒）")
            return
        finally:
            self._proc = None
        data, complete = parse_remote_output(out.decode("utf-8", errors="replace"), self.hint, self.neighbor_hint)
        if not complete:
            lines = [line.strip() for line in err.decode("utf-8", errors="replace").splitlines() if line.strip()]
            self._finish(False, clean_text(lines[-1] if lines else f"ssh 退出码 {proc.returncode}", 300))
            return
        self._finish(True, None if data["gpu"] else "没拿到显卡信息（nvidia-smi 没有正常输出）", data)

    @staticmethod
    def _kill(proc) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.communicate(timeout=2)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass

    def _finish(self, ok: bool, error, data=None) -> None:
        """记下这一轮的结果。失败时保留上一次成功拿到的数据（ok 为 false 表示它们可能过时了）。"""
        with self._lock:
            self._state["ok"] = ok
            self._state["error"] = error
            self._state["checked_at"] = iso(self.now_fn())
            if data is not None:
                self._state.update(data)

    def view(self) -> dict:
        with self._lock:
            state = self._state
            return {"enabled": True, "host": self.host, "ok": state["ok"], "checked_at": state["checked_at"],
                    "error": state["error"], "gpu": dict(state["gpu"]) if state["gpu"] else None,
                    "processes": [dict(p) for p in state["processes"]], "jobs": [dict(j) for j in state["jobs"]],
                    "ledger_final_lines": state["ledger_final_lines"]}

    def detail(self):
        """所有卡和进程的明细（含命令行），只给项目群岛内部认归属用，不返回给网页。"""
        with self._lock:
            detail = self._state.get("detail")
            if not detail:
                return None
            return {"gpus": [dict(g) for g in detail["gpus"]], "procs": [dict(p) for p in detail["procs"]]}


# ---------- 项目群岛：portfolio/（只读，docs/town-projects-plan.md §2.6–§3.4） ----------
#
# 读这些文件（都在 Auto-Agent 目录里；路径解析后必须还在项目目录里，名字含 secret 的一律不读）：
#   portfolio/registry.json               登记：项目、主线、产出、截止、关卡、决定、负结果、关联、chat_rooms
#   portfolio/hosts.json                  机器、名义分卡、进程归属规则（只用来显示）
#   portfolio/automations.json            自动化清单（列表，或 {"automations": [...]}）
#   portfolio/projects/<key>/status.json  现状摘要（"摘要"）
#   portfolio/projects/<key>/evidence.jsonl  结论登记（证据四色）
#   portfolio/state/snapshot.json         采集器的实测快照（"实测"）
#   portfolio/state/events/alerts.json    告警 {"events": [...]}
# 快照里认这些字段（都可以缺）：generated_at；projects.<key>.{last_activity_at, sources[{path, mtime}],
#   decisions{pending, items[]}, papers[], lean{}, lines.<主线>.{state, jobs[]}}；
#   automations（列表或按 id 的对象）；hosts.<别名>.{ok, checked_at, gpus[], host_mem, disk}；local{disk_free_gb, claude_limit_hit_at}。
# 文件按修改时间缓存；JSON 写坏了沿用上一份合法的（ok 为 false 并说明）；portfolio/ 不存在或登记读不了时 enabled 为 false。
# 证据级别只降不升：没有通过审计的协议撑腰的 E-A 一律按 E-X 算；工位的 verified 只认有 E-A 的协议轨主线。

PF_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
PF_ID = re.compile(r"^[A-Za-z0-9一-鿿][A-Za-z0-9一-鿿._:+/#-]{0,63}$")
PF_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
PF_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
PF_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
PF_CRON = re.compile(r"^\s*((?:[\d*/,\-]+\s+){4}[\d*/,\-]+)")
PF_PLATES = ("nw", "ne", "sw", "se")
STATION_STATES = ("none", "planned", "external", "active", "blocked", "paused", "done", "verified", "failed", "closed")
STATION_HEAT = {"failed": 9, "blocked": 8, "active": 7, "paused": 6, "verified": 5, "done": 4, "external": 3,
                "planned": 2, "closed": 1, "none": 0}
# 九列工位（§2.3）：同一列永远是同一个阶段，三种主线的工位名字互不重复，所以一张表就能换算
STATION_COLUMN = {"brief": 0, "rules": 0, "lit": 1, "intel": 1, "math": 2, "theory": 2, "counterex": 2,
                  "protocol": 3, "rubric": 3, "statement": 3, "run": 4, "train": 4, "prove": 4,
                  "audit": 5, "arena": 5, "gate": 5, "figure": 6, "select": 6, "paper": 7, "package": 7,
                  "section": 7, "submit": 8, "upload": 8}
# 街区光柱的优先级（§2.5），从最急到最不急
HEALTH_ORDER = ("blocked", "waiting_user", "waiting_gpu", "stale", "paused", "waiting_result", "running")
LINE_STATES = HEALTH_ORDER + ("unknown", "dormant", "lot", "closed", "done", "idle")
QUIET_LINE_STATES = ("dormant", "lot", "closed", "done", "idle")  # 不参与项目健康度
# 阻塞种类 → 主线状态。红色（blocked）只留给工程卡住和失败：等上游主线出结果（dependency）算等结果，
# 等协议写好、由你批准（protocol）算等你；认不出的种类仍按 blocked
BLOCKER_STATE = {"decision": "waiting_user", "user": "waiting_user", "relay": "waiting_user", "action": "waiting_user",
                 "protocol": "waiting_user", "gpu": "waiting_gpu", "machine": "waiting_gpu", "result": "waiting_result",
                 "dependency": "waiting_result", "engineering": "blocked"}
CERTAINTIES = ("official", "estimated", "conflict", "internal", "proposed", "unknown")
ALERT_LEVELS = {"red": "red", "amber": "amber", "yellow": "amber", "orange": "amber", "info": "info",
                "decision": "info", "green": "info"}
DRIVERS = ("session", "hub", "clock", "user", "none")
LEVELS = ("L0", "L1", "L2", "L3")
EVIDENCE_CLASSES = ("E-A", "E-R", "E-X", "E-U")
PF_SNAPSHOT_STALE_S = 30 * 60    # 快照超过 30 分钟算过期（采集器每 10 分钟一轮）
INACTIVE_AUTOMATION_STATES = ("planned", "stopped", "paused", "disabled", "retired")  # 不会自己跑的自动化
PF_STALE_HOURS = 48              # 项目 48 小时没有动静算停摆
PF_MAX_FILE = 4 * 1024 * 1024
PF_MAX_ITEMS = 200
PF_DEFAULT_TZ = "Asia/Shanghai"  # 设计文档里时间默认是北京时间
LIMIT_HIT = re.compile(r"hit your (?:session |usage |weekly |daily |monthly )?limit|usage limit reached|额度上限",
                       re.IGNORECASE)


def pf_text(value, limit=200):
    """登记和快照里的文字：先按 clean_text 清洗，再去掉所有链接，家目录写成 ~，过长截断。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return None
    text = clean_text(value, 4 * limit + 100, strict=True)
    text = ANY_URL.sub("（链接已隐藏）", text)
    if HOME_RE is not None:
        text = HOME_RE.sub("~", text)
    text = text.strip()
    if not text:
        return None
    return text if len(text) <= limit else text[:limit] + "…"


def pf_id(value):
    """编号原样返回，所以要先确认里面没有链接、IP、claude.ai 和家目录；有就当编号坏了。"""
    if not isinstance(value, str) or not PF_ID.match(value) or ANY_URL.search(value):
        return None
    if IPV4.search(value) or CLAUDE_AI_LINK.search(value) or (HOME_RE is not None and HOME_RE.search(value)):
        return None
    if any(_hide_ipv6(match) != match.group(0) for match in IPV6.finditer(value)):
        return None
    return value


def pf_key(value):
    return value if isinstance(value, str) and PF_KEY.match(value) else None


def pf_int(value):
    value = num(value)
    return int(value) if value is not None else None


def pf_bool(value):
    return value if isinstance(value, bool) else None


def pf_list(value, limit=PF_MAX_ITEMS) -> list:
    return value[:limit] if isinstance(value, list) else []


def pf_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def pf_tz(name):
    """时区名换成 tzinfo：AoE（UTC−12）、UTC、±hh:mm、IANA 名字。认不出来返回 None。"""
    if not isinstance(name, str) or not name.strip():
        return None
    name = name.strip()
    if name.lower() in ("aoe", "anywhere on earth"):
        return datetime.timezone(datetime.timedelta(hours=-12), "AoE")
    if name.upper() in ("UTC", "GMT", "Z"):
        return datetime.timezone.utc
    match = re.match(r"^(?:UTC|GMT)?([+-])(\d{1,2})(?::?(\d{2}))?$", name, re.IGNORECASE)
    if match:
        minutes = int(match.group(2)) * 60 + int(match.group(3) or 0)
        if minutes <= 14 * 60:
            sign = 1 if match.group(1) == "+" else -1
            return datetime.timezone(datetime.timedelta(minutes=sign * minutes))
        return None
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        fixed = {"Asia/Shanghai": 8, "Asia/Hong_Kong": 8, "Asia/Taipei": 8, "Asia/Singapore": 8, "Asia/Tokyo": 9}
        if name in fixed:
            return datetime.timezone(datetime.timedelta(hours=fixed[name]), name)
        return None


def parse_registry(path):
    data = read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
        raise ValueError("registry.json 要是对象，并且有 projects 列表")
    return data


def parse_object(path):
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("要是 JSON 对象")
    return data


def parse_list_or_object(path):
    data = read_json(path)
    if not isinstance(data, (dict, list)):
        raise ValueError("要是 JSON 对象或列表")
    return data


def parse_jsonl(path) -> list:
    """一行一个 JSON 对象；坏行跳过，不影响别的行。"""
    out = []
    with open(path, "rb") as handle:
        for raw in handle:
            if len(out) >= 5000:
                break
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if isinstance(record, dict):
                out.append(record)
    return out


class JsonFiles:
    """按修改时间缓存 portfolio/ 里的 JSON。返回 (内容, 状态)，状态是 ok、missing、bad、refused、too_big。
    文件写坏了（bad）返回上一份合法的内容；文件被删了（missing）就不再沿用。只读项目目录里的文件，不读 secrets。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._entries = {}
        self._lock = threading.Lock()

    def inside(self, path: Path) -> bool:
        try:
            return Path(os.path.realpath(path)).is_relative_to(Path(os.path.realpath(self.root)))
        except (OSError, ValueError):
            return False

    def load(self, path: Path, parse=parse_object):
        path = Path(path)
        if is_secret_path(path, self.root) or not self.inside(path):
            return None, "refused"
        try:
            info = os.stat(path)
        except OSError:
            with self._lock:
                self._entries.pop(path, None)
            return None, "missing"
        if not stat.S_ISREG(info.st_mode):
            return None, "missing"
        key = (info.st_mtime_ns, info.st_size, info.st_ino)
        with self._lock:
            entry = self._entries.get(path)
        if entry is not None and entry["key"] == key:
            return entry["value"], entry["status"]
        last_good = entry["last_good"] if entry is not None else None
        if info.st_size > PF_MAX_FILE:
            value, status = last_good, "too_big"
        else:
            try:
                value, status = parse(path), "ok"
                last_good = value
            except Exception:  # JSON 写坏了：沿用上一份合法的
                value, status = last_good, "bad"
        with self._lock:
            self._entries[path] = {"key": key, "value": value, "status": status, "last_good": last_good}
        return value, status


def disabled_portfolio(error=None) -> dict:
    """portfolio/ 不存在（error 为 None）或读不了时的退化：场景只画老城。"""
    return {"enabled": False, "ok": error is None, "error": error, "registry_as_of": None, "snapshot_at": None,
            "stale": True, "projects": [], "deadlines": [], "congestion": [], "hosts": [], "links": [],
            "automations": [], "alerts": [], "local": {"disk_free_gb": None, "claude_limit_hit_at": None,
                                                       "claude_limit_task": None, "claude_limit_where": None},
            "totals": {"decisions_pending": 0, "stale_projects": 0, "gpus_in_use": None, "gpus_total": None,
                       "gpus_polled": 0},
            "hq": {"priority": None, "decisions": {"pending": 0, "items": []}}, "chat_rooms": []}


def cron_field(spec: str, low: int, high: int):
    """cron 的一个字段换成取值集合；只认数字、*、a-b、*/n、a-b/n 和逗号。认不出来返回 None。"""
    values = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, _, step_text = part.partition("/")
            if not step_text.isdigit() or int(step_text) == 0:
                return None
            step = int(step_text)
        if part == "*":
            start, end = low, high
        elif "-" in part:
            a, _, b = part.partition("-")
            if not (a.isdigit() and b.isdigit()):
                return None
            start, end = int(a), int(b)
        elif part.isdigit():
            start = end = int(part)
        else:
            return None
        if start < low or end > high or start > end:
            return None
        values.update(range(start, end + 1, step))
    return values


def cron_next(expr: str, after: datetime.datetime):
    """五段 cron 在 after 之后的下一次运行时间（after 带时区，按它的时区算）。算不出来返回 None。"""
    fields = expr.split()
    if len(fields) != 5:
        return None
    minutes, hours = cron_field(fields[0], 0, 59), cron_field(fields[1], 0, 23)
    days, months = cron_field(fields[2], 1, 31), cron_field(fields[3], 1, 12)
    weekdays = cron_field(fields[4], 0, 7)
    if None in (minutes, hours, days, months, weekdays):
        return None
    weekdays = {0 if d == 7 else d for d in weekdays}
    any_day, any_weekday = fields[2] == "*", fields[4] == "*"
    start = after.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    day = start.date()
    for _ in range(400):
        cron_weekday = (day.weekday() + 1) % 7
        if any_day and any_weekday:
            day_ok = True
        elif any_day:
            day_ok = cron_weekday in weekdays
        elif any_weekday:
            day_ok = day.day in days
        else:
            day_ok = day.day in days or cron_weekday in weekdays
        if day_ok and day.month in months:
            for hour in sorted(hours):
                for minute in sorted(minutes):
                    candidate = datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=after.tzinfo)
                    if candidate >= start:
                        return candidate
        day += datetime.timedelta(days=1)
    return None


class PortfolioReader:
    """把 portfolio/ 汇总成 /api/state 的 portfolio 字段。只读，只用脚本判定，不调用模型。"""

    def __init__(self, root, local_tz=None):
        self.root = Path(root)
        self.dir = self.root / "portfolio"
        self.files = JsonFiles(self.root)
        self.local_tz = local_tz  # None 表示用本机时区；测试里固定成洛杉矶

    # ----- 时间 -----

    def aware(self, naive: datetime.datetime) -> datetime.datetime:
        return naive.replace(tzinfo=self.local_tz) if self.local_tz is not None else naive.astimezone()

    def local(self, moment: datetime.datetime) -> datetime.datetime:
        return moment.astimezone(self.local_tz).replace(tzinfo=None)

    def moment(self, value):
        """ISO 时间换成带时区的时刻；不带时区的按本机时间。只有日期的按那天 0 点。"""
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = datetime.datetime.fromisoformat(value.strip())
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else self.aware(parsed)

    def local_iso(self, value):
        parsed = self.moment(value)
        return iso(self.local(parsed)) if parsed is not None else None

    # ----- 文件 -----

    def available(self) -> bool:
        return self.dir.is_dir() and self.files.inside(self.dir)

    def registry(self):
        if not self.available():
            return None
        value, _ = self.files.load(self.dir / "registry.json", parse_registry)
        return value

    def chat_rooms(self):
        """registry 顶层的 chat_rooms，原样交给对话亭去校验。"""
        registry = self.registry()
        return registry.get("chat_rooms") if isinstance(registry, dict) else None

    # ----- 汇总 -----

    def view(self, now: datetime.datetime, *, rules_doc=None, remote=None, remote_detail=None, hub_tasks=(),
             audited=(), chat_rooms=None, chat_limit_hit_at=None, hub_stats=None, remote_extra=()) -> dict:
        if not self.dir.exists():
            return disabled_portfolio()
        if not self.available():
            return disabled_portfolio("portfolio 不是项目目录里的普通目录，没有读")
        registry, status = self.files.load(self.dir / "registry.json", parse_registry)
        if registry is None:
            return disabled_portfolio({"missing": "缺少 portfolio/registry.json",
                                       "too_big": "portfolio/registry.json 太大了，没有读"}
                                      .get(status, "portfolio/registry.json 读不了（不是合法的 JSON）"))
        problems = []

        def note(name, file_status):
            if file_status == "bad":
                problems.append(f"{name} 写坏了，先沿用上一份")
            elif file_status == "too_big":
                problems.append(f"{name} 太大了，没有读")

        note("registry.json", status)
        hosts_doc, st = self.files.load(self.dir / "hosts.json", parse_object)
        note("hosts.json", st)
        automations_doc, st = self.files.load(self.dir / "automations.json", parse_list_or_object)
        note("automations.json", st)
        snapshot, st = self.files.load(self.dir / "state" / "snapshot.json", parse_object)
        note("state/snapshot.json", st)
        alerts_doc, st = self.files.load(self.dir / "state" / "events" / "alerts.json", parse_list_or_object)
        note("state/events/alerts.json", st)
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        now_at = self.aware(now)
        rules_by_name = {rule["name"]: rule for rule in dicts(pf_dict(rules_doc).get("rules"))
                         if isinstance(rule.get("name"), str)}

        snap_alerts = pf_dict(snapshot.get("alerts"))
        # 采集器的快照里有"现在还成立"的告警（open）就用它；没有快照时退回告警文件最后 20 条
        alerts = self._alerts(snap_alerts["open"] if isinstance(snap_alerts.get("open"), list) else alerts_doc)
        red_projects = {alert["project"] for alert in alerts if alert["level"] == "red" and alert["project"]}
        snap_projects = self._by_key(snapshot.get("projects"))
        # 采集器发现：写现状摘要（status.json）之后，项目的 STATUS 又有了新记录（摘要过期了）
        outdated = {}
        for item in dicts(snapshot.get("status_outdated"))[:20]:
            if pf_key(item.get("project")):
                outdated[item["project"]] = dicts(item.get("newer_sources"))[:5]
        projects, deadlines, seen = [], [], set()
        for raw in dicts(registry.get("projects"))[:50]:
            key = pf_key(raw.get("key"))
            if key is None or key in seen:
                continue
            seen.add(key)
            status_doc, st = self.files.load(self.dir / "projects" / key / "status.json", parse_object)
            note(f"projects/{key}/status.json", st)
            evidence, _ = self.files.load(self.dir / "projects" / key / "evidence.jsonl", parse_jsonl)
            project, project_deadlines = self._project(
                raw, pf_dict(status_doc), pf_dict(snap_projects.get(key)), pf_dict(snapshot.get("decisions")).get(key),
                evidence if isinstance(evidence, list) else [], rules_by_name, set(audited), now_at,
                key in red_projects, outdated.get(key))
            projects.append(project)
            deadlines += project_deadlines
        hq_raw = pf_dict(registry.get("hq"))
        for item in dicts(hq_raw.get("deadlines")):
            deadline = self._deadline(item, "hq", now_at)
            if deadline:
                deadlines.append(deadline)
        deadlines.sort(key=lambda d: (d["at_local"] or "9999", d["id"]))
        hq_status, st = self.files.load(self.dir / "projects" / "hq" / "status.json", parse_object)
        note("projects/hq/status.json", st)
        hq_status = pf_dict(hq_status)
        hq = {"priority": pf_text(hq_raw.get("priority"), 120),
              "priority_note": pf_text(hq_raw.get("priority_note"), 160),
              # 总体管理的一句话现状和几条要点（摘要，来自 projects/hq/status.json）
              "headline": pf_text(hq_status.get("headline"), 160),
              "notes": [{"id": pf_id(ident), "headline": pf_text(item.get("headline"), 200),
                         "source": pf_text(item.get("source"), 120)}
                        for ident, item in list(pf_dict(hq_status.get("items")).items())[:12]
                        if isinstance(item, dict) and pf_text(item.get("headline"), 200)],
              "decisions": self._decision_block(None, None, hq_raw.get("decisions"), now_at),
              "actions": [{"id": pf_id(a.get("id")), "title": pf_text(a.get("title"), 120),
                           "who": pf_text(a.get("who"), 20), "where": pf_text(a.get("where"), 60),
                           "urgent": a.get("urgent") is True} for a in dicts(hq_raw.get("actions"))[:20]]}
        for name in ("source", "measured", "stale", "from_source", "from_registry"):
            hq["decisions"].pop(name, None)
        hosts = self._hosts(hosts_doc, snapshot, remote, remote_detail, remote_extra)
        polled = [gpu for host in hosts if host["polled"] for gpu in host["gpus"] if gpu["live"]]
        local = self._local(pf_dict(snapshot.get("local")), hub_tasks, chat_limit_hit_at)
        taken = next((snapshot.get(k) for k in ("snapshot_at", "generated_at", "as_of", "at")
                      if isinstance(snapshot.get(k), str)), None)
        snapshot_at = self.local_iso(taken)
        snapshot_moment = self.moment(taken)
        stale = snapshot_moment is None or (now_at - snapshot_moment).total_seconds() > PF_SNAPSHOT_STALE_S
        totals = {
            "decisions_pending": sum(p["decisions"]["pending"] for p in projects) + hq["decisions"]["pending"],
            # 写法像已经做完、或者登记写明在别处定了的（不算进 decisions_pending）
            "decisions_maybe_done": sum(p["decisions"]["maybe_done"] for p in projects) + hq["decisions"]["maybe_done"],
            "stale_projects": sum(1 for p in projects if p["health"] == "stale" or "stale" in p["health_icons"]),
            "gpus_in_use": sum(1 for gpu in polled if gpu["in_use"]) if polled else None,
            "gpus_total": sum(host["gpu_count"] or 0 for host in hosts if host["managed"] or host["polled"]) or None,  # 分子会数轮询到的卡，分母也要算上
            "gpus_polled": len(polled),
        }
        rooms = []
        for room in chat_rooms if isinstance(chat_rooms, list) else []:
            if isinstance(room, dict) and pf_key(room.get("key")):
                waiting = room.get("waiting")
                rooms.append({"key": room["key"], "name": pf_text(room.get("name"), 40) or room["key"],
                              "running": bool(room.get("running")),
                              "waiting": waiting if isinstance(waiting, int) and not isinstance(waiting, bool) else 0})
        return {
            "enabled": True, "ok": not problems, "error": "；".join(problems) if problems else None,
            "registry_as_of": self.local_iso(registry.get("as_of")), "snapshot_at": snapshot_at, "stale": stale,
            "projects": projects,
            "deadlines": deadlines,
            "congestion": self._congestion(deadlines),
            "hosts": hosts,
            "links": self._links(hq_raw.get("links") if "links" in hq_raw else registry.get("links")),
            "automations": self._automations(automations_doc, snapshot.get("automations"), projects, now_at,
                                             hub_tasks if hub_stats is not None else None, hub_stats),
            "alerts": alerts,
            "local": local,
            "totals": totals,
            "hq": hq,
            "chat_rooms": rooms,
        }

    @staticmethod
    def _by_key(value) -> dict:
        """{key: {...}} 或 [{key: ..., ...}] 都认。"""
        if isinstance(value, dict):
            return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, dict)}
        out = {}
        for item in dicts(value):
            ident = item.get("key") or item.get("id") or item.get("alias")
            if isinstance(ident, str):
                out.setdefault(ident, item)
        return out

    # ----- 一个项目 -----

    def _project(self, raw, status_doc, snap, snap_decisions, evidence, rules_by_name, audited, now_at, red_alert,
                 outdated=None):
        key = raw["key"]
        status_lines = self._by_key(status_doc.get("lines"))
        snap_lines = self._by_key(snap.get("lines"))
        counts, negatives_from_evidence, unconfirmed = self._evidence(evidence, raw, audited,
                                                                     pf_dict(snap.get("evidence")))
        snap_lean = self._lean_from_snapshot(snap.get("lean"))
        decisions = self._decision_block(key, raw.get("decisions"), None, now_at, status_doc.get("decisions"),
                                         snap.get("decisions") if "decisions" in snap else snap_decisions)
        decision_titles = {item["id"]: item["title"] for item in decisions["items"] if item.get("id")}
        lines = []
        seen_lines = set()
        for line in dicts(raw.get("lines"))[:40]:
            lid = pf_id(line.get("id"))
            if lid is None or lid in seen_lines or line.get("archived") is True or line.get("state") == "archived":
                continue
            seen_lines.add(lid)
            lines.append(self._line(line, lid, pf_dict(status_lines.get(lid)), pf_dict(snap_lines.get(lid)),
                                    rules_by_name, counts.get(lid), decision_titles, now_at,
                                    snap_lean["by_line"].get(lid), unconfirmed.get(lid, 0)))
        papers = self._papers(raw, status_doc, snap)
        last_activity = self._last_activity(status_doc, snap)
        stale_hours = None
        if last_activity is not None:
            stale_hours = max(0, int((now_at - last_activity).total_seconds() // 3600))
        health, icons = self._health(lines, stale_hours, decisions["pending"], red_alert)
        deadlines = [d for d in (self._deadline(item, key, now_at) for item in dicts(raw.get("deadlines"))) if d]
        upcoming = sorted((d for d in deadlines if d["days_left"] is not None and d["days_left"] >= 0),
                          key=lambda d: d["at_local"])
        hard = [d for d in upcoming if d["kind"] in ("submit", "competition")]  # 硬截止优先，内部节点其次
        pick = (hard or upcoming)[0] if upcoming else None
        next_deadline = {k: pick[k] for k in ("id", "label", "days_left", "certainty", "at_local", "kind")} \
            if pick else None
        headline = pf_text(status_doc.get("headline"), 120)
        if headline is None:
            headline = next((line["headline"] for line in lines
                             if line["headline"] and line["state"] not in QUIET_LINE_STATES), None)
        # 负结果：evidence.jsonl 里的（带证据级别和编号）为准；登记里写了 claim_id 的、和 evidence 同一条的不再重复算，
        # 只按全文去重会把同一条结论的两种写法算成两条（碑林"负结果 N 条"翻倍）
        negatives = []
        seen_neg, seen_claims = set(), {item["claim_id"] for item in negatives_from_evidence if item.get("claim_id")}
        for item in negatives_from_evidence + dicts(raw.get("negatives")):
            text = pf_text(item.get("text"), 160)
            claim = pf_id(item.get("claim_id"))
            from_registry = "from_evidence" not in item
            if not text or text in seen_neg or (from_registry and claim and claim in seen_claims):
                continue
            seen_neg.add(text)
            cls = item.get("class") if item.get("class") in EVIDENCE_CLASSES else None
            negatives.append({"text": text, "line": pf_id(item.get("line")), "class": cls, "claim_id": claim,
                              "source": "证据登记" if not from_registry else "登记"})
        lean = snap_lean["total"] or pf_dict(status_doc.get("lean"))
        lean_source = "实测" if snap_lean["total"] else ("摘要" if status_doc.get("lean") else "登记")
        theorems = pf_int(lean.get("theorems"))
        if theorems is None:  # 登记里写了数字才算砖数；"claimed" 那段文字只照原样给出
            theorems = sum(pf_int(pf_dict(line.get("lean")).get("theorems")) or 0 for line in dicts(raw.get("lines")))
            theorems = theorems or None
        gate_passed = pf_int(lean.get("gate_passed"))
        if gate_passed is None:
            gate_passed = sum(pf_int(pf_dict(line.get("lean")).get("gate_passed")) or 0
                              for line in dicts(raw.get("lines")))
        project = {
            "key": key, "short": pf_text(raw.get("short"), 20) or key, "name": pf_text(raw.get("name"), 60) or key,
            "color": raw.get("color") if isinstance(raw.get("color"), str) and PF_COLOR.match(raw["color"]) else None,
            "plate": raw.get("plate") if raw.get("plate") in PF_PLATES else None,
            "kind": pf_text(raw.get("kind"), 20),
            "health": health, "health_icons": icons, "headline": headline,
            "last_activity_at": iso(self.local(last_activity)) if last_activity is not None else None,
            "stale_hours": stale_hours,
            "next_deadline": next_deadline,
            "decisions": decisions,
            "takeover": {"hub_lines": sum(1 for line in lines if line["level_now"] != "L0"), "lines": len(lines)},
            "lines": lines,
            "papers": papers,
            "competitions": self._competitions(raw),
            "gates": self._gates(raw),
            # gate_passed：过了 Auto-Agent lean_gate 的条数（金砖）；theorems：项目自证的条数（粉笔白砖，会话自报）
            "lean": {"gate_passed": gate_passed or 0, "sorry": pf_int(lean.get("sorry")),
                     "admit": pf_int(lean.get("admit")), "theorems": theorems, "source": lean_source},
            "negatives": negatives[:50],
            "artifacts": self._artifacts(raw.get("artifacts")),
            "automations": [a for a in (pf_id(x) for x in pf_list(raw.get("automations"))) if a],
            "source": "实测" if snap else ("摘要" if status_doc else "登记"),
            "summary_outdated": self._summary_outdated(outdated, snap),
        }
        return project, deadlines

    def _line(self, line, lid, status_line, snap_line, rules_by_name, counts, decision_titles, now_at,
              snap_lean=None, unconfirmed=0):
        evidence_track = pf_text(line.get("evidence"), 20) if isinstance(line.get("evidence"), str) else None
        counts = dict(counts or {cls: 0 for cls in EVIDENCE_CLASSES})
        stations = self._stations(line.get("stations"))
        if "verified" in stations and not (evidence_track == "protocol" and counts.get("E-A", 0) > 0):
            # 金边只认审计过的协议轨；别的一律按"完成"画，不拔高
            stations = ["done" if s == "verified" else s for s in stations]
        blockers = self._blockers(pf_list(line.get("blockers")) + pf_list(status_line.get("waiting_on")),
                                  decision_titles, now_at)
        state, source = None, "登记"
        for candidate, origin in ((snap_line.get("state"), "实测"), (status_line.get("state"), "摘要"),
                                  (line.get("state"), "登记")):
            if isinstance(candidate, str) and candidate:
                state = "blocked" if candidate == "failed" else candidate
                source = origin
                break
        if state not in LINE_STATES:
            state = self._derive_state(stations, blockers)
        elif state == "blocked" and blockers:  # "卡住了"按卡在什么上细分：等你、等卡、等结果，工程问题才是红色
            state = self._blocked_by(blockers)
        if source == "登记" and (status_line or snap_line):
            source = "实测" if snap_line else "摘要"
        driver = pf_dict(line.get("driver"))
        driver_type = driver.get("type") if driver.get("type") in DRIVERS else "none"
        level_target = line.get("level_target") if line.get("level_target") in LEVELS else None
        paused = pf_dict(line.get("paused")) or pf_dict(status_line.get("paused"))
        jobs = []
        for job in dicts(snap_line.get("jobs") if "jobs" in snap_line else status_line.get("jobs"))[:30]:
            jobs.append({"host": pf_id(job.get("host")), "gpu": pf_int(job.get("gpu")),
                         "label": pf_text(job.get("label"), 60), "state": pf_text(job.get("state"), 20)})
        numbers = []
        for item in dicts(status_line.get("numbers"))[:12]:
            value = item.get("value")
            numbers.append({"label": pf_text(item.get("label"), 60),
                            "value": value if num(value) is not None else pf_text(value, 80),
                            "class": item.get("class") if item.get("class") in EVIDENCE_CLASSES else None,
                            # "暂判"和"未复算"照原样带出来，前端不能把它们画成通过
                            "provisional": item.get("provisional") is True,
                            "recomputed": item.get("recomputed") is True,
                            "source": pf_text(item.get("source"), 120)})
        nodes = {name: pf_text(value, 20) for name, value in pf_dict(line.get("nodes")).items()
                 if isinstance(name, str) and name in STATION_COLUMN}
        lean_spec = pf_dict(line.get("lean"))
        lean = None
        if lean_spec or snap_lean:
            snap_lean = pf_dict(snap_lean)
            lean = {"claimed": pf_text(lean_spec.get("claimed"), 160),
                    "gate_passed": pf_int(snap_lean.get("gate_passed", lean_spec.get("gate_passed"))) or 0,
                    "sorry": pf_int(snap_lean.get("sorry")), "admit": pf_int(snap_lean.get("admit")),
                    "migrate": [m for m in (pf_text(x, 60) for x in pf_list(lean_spec.get("migrate"), 10)) if m],
                    "source": "实测" if snap_lean else "登记"}
        return {
            "id": lid, "name": pf_text(line.get("name"), 80) or lid,
            "track": line.get("track") if line.get("track") in ("research", "competition", "theory") else "research",
            "evidence": counts, "evidence_track": evidence_track,
            # 按 E-R 登记、但还没经你确认导入的条数（§5.2：导入时由你确认一次）；前端标"待你确认"
            "evidence_unconfirmed": unconfirmed,
            "stations": stations, "nodes": nodes,
            "state": state, "headline": pf_text(status_line.get("headline"), 160),
            "since": self.local_iso(status_line.get("since")), "next": pf_text(status_line.get("next"), 160),
            "driver": driver_type, "driver_ref": pf_text(driver.get("ref"), 60),
            "level_now": self._level_now(line.get("hub_rules"), rules_by_name), "level_target": level_target,
            "blockers": blockers, "jobs": jobs, "numbers": numbers,
            "gate": pf_id(line.get("gate")), "paper": pf_id(line.get("paper")),
            "paused": ({"by": pf_text(paused.get("by"), 20), "at": self.local_iso(paused.get("at")),
                        "note": pf_text(paused.get("note"), 120)} if paused else None),
            "lean": lean,
            # 负结论的主线（例如 memory 的 A：当前帧几何没用）：前端标"负结论"、立碑，不标"完成"
            "negative": line.get("negative") is True,
            "stone": pf_text(line.get("stone"), 80),
            # 登记写明"待核实"的工位（按列号）：前端标"待核实"，不当成做完
            "unknown": sorted({STATION_COLUMN[name] for name in pf_list(line.get("unknown"), 9)
                               if isinstance(name, str) and name in STATION_COLUMN}),
            "source": source,
        }

    @staticmethod
    def _stations(raw) -> list:
        """登记里按名字写（{"brief": "external", ...}），换算成九列；也接受直接给九个的列表。"""
        out = ["none"] * 9
        if isinstance(raw, list):
            for index, value in enumerate(raw[:9]):
                out[index] = value if value in STATION_STATES else "none"
            return out
        for name, value in pf_dict(raw).items():
            column = STATION_COLUMN.get(name)
            if column is None or value not in STATION_STATES:
                continue
            if STATION_HEAT[value] > STATION_HEAT[out[column]]:
                out[column] = value
        return out

    @staticmethod
    def _blocked_by(blockers) -> str:
        kinds = [BLOCKER_STATE.get(b["kind"], "blocked") for b in blockers]
        return next((state for state in HEALTH_ORDER if state in kinds), "blocked")

    @classmethod
    def _derive_state(cls, stations, blockers) -> str:
        """登记和摘要都没写状态时，按工位和阻塞项推断。"""
        if "failed" in stations:
            return "blocked"
        if "blocked" in stations or blockers:
            return cls._blocked_by(blockers)
        if "paused" in stations:
            return "paused"
        if "active" in stations:
            return "running"
        return "unknown"

    def _blockers(self, items, decision_titles, now_at) -> list:
        out, seen = [], set()
        for item in items[:30]:
            if isinstance(item, str):
                item = {"kind": "other", "text": item}
            if not isinstance(item, dict):
                continue
            kind = item.get("kind") if isinstance(item.get("kind"), str) and re.match(r"^[a-z_]{1,20}$", item["kind"]) \
                else "other"
            ref = pf_id(item.get("ref")) if isinstance(item.get("ref"), str) else None
            text = pf_text(item.get("text"), 120)
            if text is None and ref is not None:
                title = decision_titles.get(ref)
                text = f"{ref}：{title}" if title else (f"等你定 {ref}" if kind == "decision" else ref)
            if text is None:
                text = pf_text(item.get("ref"), 60) or kind
            marker = (kind, ref or text)
            if marker in seen:
                continue
            seen.add(marker)
            blocker = {"kind": kind, "text": text}
            if ref:
                blocker["ref"] = ref
            eta = self.local_iso(item.get("eta"))
            if eta:
                blocker["eta"] = eta
            out.append(blocker)
        return out

    @staticmethod
    def _level_now(hub_rules, rules_by_name) -> str:
        """接管等级只看 rules.json 里真的有的规则：checks 是 L1，调模型的是 L2，跑实验的是 L3。"""
        level = 0
        for name in pf_list(hub_rules):
            rule = rules_by_name.get(name) if isinstance(name, str) else None
            if rule is None:
                continue
            if rule.get("kind") == "claude":
                access = str(rule.get("access") or "")
                level = max(level, 3 if rule.get("skill") == "run-experiment" or access.startswith("exp") else 2)
            else:
                level = max(level, 1)
        return f"L{level}"

    @staticmethod
    def _lean_from_snapshot(items) -> dict:
        """采集器按主线给的 Lean 工程统计（列表），合成项目总数；也接受直接给的对象。"""
        if isinstance(items, dict):
            return {"total": items, "by_line": {}}
        by_line, total = {}, {}
        for item in dicts(items):
            line = item.get("line") if isinstance(item.get("line"), str) else None
            if line:
                by_line[line] = item
            for name in ("sorry", "admit", "gate_passed"):
                value = pf_int(item.get(name))
                if value is not None:
                    total[name] = total.get(name, 0) + value
        return {"total": total, "by_line": by_line}

    @staticmethod
    def _evidence(records, raw, audited, snap_evidence=None):
        """evidence.jsonl 按主线数证据四色，只降不升：E-A 要么有已批准、审计通过的 Auto-Agent 协议撑腰，
        要么在采集器这一轮核对通过的名单里；否则按采集器降的级（没有就按 E-X）算。
        返回 (按主线的四色计数, 负结果, 按主线的"E-R 还没经你确认导入"条数)。"""
        snap_evidence = pf_dict(snap_evidence)
        verified = {c for c in pf_list(snap_evidence.get("verified")) if isinstance(c, str)}
        downgraded = {item.get("claim_id"): item.get("to") for item in dicts(snap_evidence.get("downgraded"))}
        line_ids = sorted((line["id"] for line in dicts(raw.get("lines")) if isinstance(line.get("id"), str)),
                          key=len, reverse=True)
        counts, negatives, unconfirmed = {}, [], {}
        for record in records:
            cls = record.get("class")
            if cls not in EVIDENCE_CLASSES:
                continue
            # 结论对应的 Auto-Agent 协议：protocol 字段，或者 origin "oldtown:<协议>"、criteria_ref "<协议>/<实验>"
            origin = record.get("origin") if isinstance(record.get("origin"), str) else ""
            criteria = record.get("criteria_ref") if isinstance(record.get("criteria_ref"), str) else ""
            protocol = record.get("protocol") if isinstance(record.get("protocol"), str) else None
            protocols = {protocol, origin[len("oldtown:"):] if origin.startswith("oldtown:") else None,
                         criteria.split("/", 1)[0] if "/" in criteria else None} - {None, ""}
            if cls == "E-A" and not (protocols & set(audited)) and record.get("claim_id") not in verified:
                cls = downgraded.get(record.get("claim_id")) if downgraded.get(record.get("claim_id")) in (
                    "E-X", "E-U") else "E-X"
            line = record.get("line") if isinstance(record.get("line"), str) else None
            if line is None:
                claim = str(record.get("claim_id") or "")
                line = next((lid for lid in line_ids if claim == lid or claim.startswith(lid + ".")), None)
            if line is None:
                continue
            bucket = counts.setdefault(line, {c: 0 for c in EVIDENCE_CLASSES})
            bucket[cls] += 1
            if cls == "E-R" and record.get("import_confirmed") is not True:  # 没写或写了 false：都算还没确认
                unconfirmed[line] = unconfirmed.get(line, 0) + 1
            if record.get("negative") is True and isinstance(record.get("text"), str):
                # 级别用降过以后的（E-A 没核对通过就按 E-X 画），碑的颜色照四色
                negatives.append({"text": record["text"], "line": line, "class": cls,
                                  "claim_id": record.get("claim_id"), "from_evidence": True})
        return counts, negatives, unconfirmed

    def _decision_block(self, key, spec, hq_items, now_at, status_decisions=None, snap_decisions=None) -> dict:
        """待拍板事项：实测（采集器从 overview.html 解析的）> 摘要（status.json）> 登记的 extra。以"已定"开头的不算。"""
        spec = pf_dict(spec)
        base, explicit, source, measured, stale = [], None, "登记", False, False
        block_extra = []
        for block, label in ((snap_decisions, "实测"), (status_decisions, "摘要")):
            if block is None:
                continue
            raw_items = block if isinstance(block, list) else pf_list(pf_dict(block).get("items"))
            if isinstance(block, dict):
                # 采集器的 pending 含登记里的 extra，pending_overview 才是 overview.html 里的件数
                if "pending_overview" in block:
                    explicit = pf_int(block.get("pending_overview"))
                elif "extra" not in block:
                    explicit = pf_int(block.get("pending"))
                block_extra = dicts(block.get("extra"))
                stale = block.get("stale") is True
            base = [item for item in (self._decision_item(x, now_at) for x in dicts(raw_items)) if item is not None]
            if label == "实测":
                src = pf_dict(spec.get("source"))
                file_name = Path(src["file"]).name if isinstance(src.get("file"), str) else None
                named = pf_text(block.get("source"), 60) if isinstance(block, dict) else None
                source = named or (f"{file_name}#{key}" if file_name and key else "实测")
                measured = source != "登记"  # 采集器只是转抄登记的，不算量到
            else:
                source = "摘要"
            break
        known = {item["id"] for item in base if item["id"]}
        extra = []
        for raw_item in block_extra + dicts(spec.get("extra")) + dicts(hq_items):
            item = self._decision_item(raw_item, now_at)
            if item is not None and (item["id"] is None or item["id"] not in known):
                extra.append(item)
                if item["id"]:
                    known.add(item["id"])
        base_count = explicit if explicit is not None and explicit >= len(base) else len(base)
        # 登记里写明"已经在别处定了"的（例如 D16 由 HQ-D4 按推荐定了、overview.html 还没更新）：照样列出，标成可能已定
        elsewhere = pf_dict(spec.get("decided_elsewhere"))
        for item in base + extra:
            note = pf_text(elsewhere.get(item["id"]), 120) if item["id"] in elsewhere else None
            if note:
                item["done_like"] = True
                item["done_note"] = note
        # 写法像已经做完、但没标"已定"的（done_like）单独计数：pending 只算确实还在等你的，maybe_done 是可能已经不用你定的
        maybe_done = sum(1 for item in base + extra if item.get("done_like"))
        # from_source：来源（overview.html 或 status.json）里的件数；from_registry：登记里另记的（含跨项目项）
        return {"pending": max(0, base_count + len(extra) - maybe_done), "maybe_done": maybe_done,
                "source": source, "measured": measured, "stale": stale,
                "from_source": base_count, "from_registry": len(extra), "items": (base + extra)[:60]}

    def _decision_item(self, item, now_at):
        title = pf_text(item.get("title"), 120)
        status = item.get("status")
        if item.get("decided") is True or item.get("resolved") is True or status in ("decided", "answered", "已定") \
                or (title or "").startswith("已定"):
            return None
        since = self.moment(item.get("since")) if isinstance(item.get("since"), str) else None
        wait_days = pf_int(item.get("wait_days"))
        if wait_days is None:
            wait_days = pf_int(item.get("wait_days_min"))  # 采集器第一次看到它到现在，至少等了这么多天
        if since is not None:
            wait_days = max(0, (now_at.date() - since.astimezone(now_at.tzinfo).date()).days)
        out = {"id": pf_id(item.get("id")), "title": title or pf_text(item.get("id"), 40) or "待定事项",
               "answer_in": pf_text(item.get("answer_in"), 40), "wait_days": wait_days}
        when = pf_text(item.get("when"), 20)  # "阶段到了再定"这类（总体管理的第 7、8、11 条）：照写，前端标出来
        if when:
            out["when"] = when
        if item.get("done_like") is True:  # 写法像是已经定了，但没标"已定"：照样列出，单独计数，前端标"可能已经不用你定"
            out["done_like"] = True
            out["done_note"] = pf_text(item.get("head"), 80)
        return out

    def _papers(self, raw, status_doc, snap) -> list:
        measured = self._by_key(snap.get("papers"))
        summary = self._by_key(status_doc.get("papers"))
        out = []
        for paper in dicts(pf_dict(raw.get("outputs")).get("papers"))[:10]:
            pid = pf_id(paper.get("id"))
            if pid is None:
                continue
            data, source = pf_dict(measured.get(pid)), "实测"
            problems = [p for p in (pf_text(x, 100) for x in pf_list(data.get("errors"), 5)) if p]
            if data.get("ok") is False:  # 采集器这次没量成：退回摘要，并说明原因
                data = {}
            if not data:
                data, source = pf_dict(summary.get(pid)), "摘要"
            if not data:
                source = "登记"
            out.append({
                "id": pid, "title": pf_text(paper.get("title"), 160), "venue": pf_text(paper.get("venue"), 80),
                "page_limit": pf_int(paper.get("page_limit")),
                "pages_total": pf_int(data.get("pages_total")), "pages_main": pf_int(data.get("pages_main")),
                "pending_lines": pf_int(data.get("pending_lines")), "bib_total": pf_int(data.get("bib_total")),
                "bib_verify": pf_int(data.get("bib_verify")), "built_at": self.local_iso(data.get("built_at")),
                "sources_newer_than_build": pf_bool(data.get("sources_newer_than_build")),
                "over_limit": pf_bool(data.get("over_limit")), "undefined_refs": pf_int(data.get("undefined_refs")),
                "undefined_cites": pf_int(data.get("undefined_cites")),
                "dormant": bool(paper.get("dormant_until")), "writer": pf_text(paper.get("writer"), 40),
                "problems": problems, "source": source})
        return out

    def _summary_outdated(self, outdated, snap):
        """现状摘要过期：摘要依据的那份 STATUS 之后又有新记录（采集器的 status_outdated，实测）。
        给出摘要依据到哪、STATUS 最新一条在什么时候、标题是什么；没有过期返回 None。"""
        if not outdated:
            return None
        docs = {d.get("path"): d for d in dicts(snap.get("status_docs")) if isinstance(d.get("path"), str)}
        out = []
        for src in outdated:
            doc = pf_dict(docs.get(src.get("path")))
            out.append({"label": pf_text(doc.get("label"), 40) or "STATUS",
                        "summary_from": self.local_iso(src.get("seen")),
                        "latest_at": self.local_iso(doc.get("last_record_at") or src.get("now")),
                        "latest_title": pf_text(doc.get("last_record_title"), 80)})
        return out or None

    @staticmethod
    def _competitions(raw) -> list:
        out = []
        for item in dicts(pf_dict(raw.get("outputs")).get("competitions"))[:5]:
            quota = pf_dict(item.get("quota"))
            window = pf_dict(item.get("upload_window"))
            per_day = pf_int(quota.get("per_day"))
            if per_day is None:
                per_day = pf_int(quota.get("per_day_success"))  # 旧写法
            out.append({"id": pf_id(item.get("id")), "name": pf_text(item.get("name"), 80),
                        "quota": {"total": pf_int(quota.get("total")), "used": pf_int(quota.get("used")),
                                  "per_day": per_day, "per_day_note": pf_text(quota.get("per_day_note"), 40)},
                        "upload_window": {"from": pf_text(window.get("from"), 8), "to": pf_text(window.get("to"), 8),
                                          "tz": pf_text(window.get("tz"), 40)},
                        "uploader": pf_text(item.get("uploader"), 20), "ranking": pf_text(item.get("ranking"), 120),
                        "final": pf_text(item.get("final"), 160)})
        return out

    @staticmethod
    def _gates(raw) -> list:
        out = []
        for gate in dicts(raw.get("gates"))[:10]:
            out.append({"id": pf_id(gate.get("id")), "line": pf_id(gate.get("line")),
                        "decision": pf_id(gate.get("decision")), "set_on": pf_text(gate.get("set_on"), 20),
                        "set_before_results": pf_bool(gate.get("set_before_results")),
                        "criteria": [{"name": pf_text(c.get("name"), 40), "where": pf_text(c.get("where"), 80),
                                      "stat": pf_text(c.get("stat"), 80), "pass_if": pf_text(c.get("pass_if"), 40)}
                                     for c in dicts(gate.get("criteria"))[:8]],
                        # status：goal（目标标准，不是协议）、preregistered_outside（先写了、不在 Auto-Agent 账本里）、
                        # passed_by_rule（按预设规则判过）这类，照登记原样；verdict 是判定的一句话（不画成绿勾）
                        "status": pf_text(gate.get("status"), 30),
                        "verdict": pf_text(gate.get("verdict"), 120),
                        "confirmed_by": pf_text(gate.get("confirmed_by"), 120),
                        "confirm_note": pf_text(gate.get("confirm_note"), 160),
                        "note": pf_text(gate.get("note"), 160)})
        return out

    @staticmethod
    def _artifacts(items) -> list:
        """只给标题、状态、更新日期和本地路径；claude.ai 的链接和编号一律不给。"""
        out = []
        for item in dicts(items)[:20]:
            local = item.get("local") if isinstance(item.get("local"), str) else None
            if local is None and isinstance(item.get("path"), str) and not ANY_URL.search(item["path"]):
                local = item["path"]
            out.append({"title": pf_text(item.get("title"), 80), "kind": pf_text(item.get("kind"), 20),
                        "state": pf_text(item.get("state"), 20), "updated": pf_text(item.get("updated"), 20),
                        "local": pf_text(local, 160) if local else None,
                        "stale_after_h": pf_int(item.get("stale_after_h")),
                        "writer": pf_text(item.get("writer") or item.get("publisher"), 60)})
        return out

    def _last_activity(self, status_doc, snap):
        """最近一次真实动静：采集器量到的文件修改时间（实测）优先，其次 status.json 里写的。"""
        activity = pf_dict(snap.get("activity"))
        moments = [self.moment(snap.get("last_activity_at")), self.moment(activity.get("last_activity_at"))]
        for source in dicts(snap.get("sources")):
            moments.append(self.moment(source.get("mtime")))
        for mark in dicts(activity.get("marks")):
            moments.append(self.moment(mark.get("at")))
        moments = [m for m in moments if m is not None]
        if moments:
            return max(moments)
        return self.moment(status_doc.get("last_activity_at"))

    @staticmethod
    def _health(lines, stale_hours, pending, red_alert):
        """§2.5：只显示最急的一种（红 > 等你 > 等卡 > 停摆 > 暂停 > 等结果 > 在跑），其余挂成小图标。
        待拍板的事只挂图标，不单独决定光柱（四个项目都有待定事项，否则全是琥珀色）。"""
        states = set()
        active = [line for line in lines if line["state"] not in QUIET_LINE_STATES]
        for line in active:
            if line["state"] in HEALTH_ORDER:
                states.add(line["state"])
        if red_alert:
            states.add("blocked")
        all_paused = bool(active) and all(line["state"] == "paused" for line in active)
        if stale_hours is not None and stale_hours >= PF_STALE_HOURS and not all_paused:
            states.add("stale")
        health = next((state for state in HEALTH_ORDER if state in states), "unknown")
        icons = [state for state in HEALTH_ORDER if state in states and state != health]
        if pending and health != "waiting_user" and "waiting_user" not in icons:
            icons.append("waiting_user")
            icons.sort(key=HEALTH_ORDER.index)
        return health, icons

    def _deadline(self, item, project, now_at):
        ident = pf_id(item.get("id"))
        match = PF_DATE.match(item.get("date")) if isinstance(item.get("date"), str) else None
        if ident is None or match is None:
            return None
        try:
            day = datetime.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
        tz_name = item.get("tz") if isinstance(item.get("tz"), str) and item["tz"].strip() else PF_DEFAULT_TZ
        tz = pf_tz(tz_name) or pf_tz(PF_DEFAULT_TZ)
        time_match = PF_TIME.match(item.get("time")) if isinstance(item.get("time"), str) else None
        if time_match and int(time_match.group(1)) < 24 and int(time_match.group(2)) < 60:
            moment = datetime.datetime(day.year, day.month, day.day, int(time_match.group(1)),
                                       int(time_match.group(2)), int(time_match.group(3) or 0), tzinfo=tz)
        else:  # 只有日期：那一天结束（次日 0 点）为止
            nxt = day + datetime.timedelta(days=1)
            moment = datetime.datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
        # 天数按截止所在时区的日历日数（设计文档：11-03 时 12-03 是 30 天）；时刻已经过了就算 -1 以下
        days_left = (day - now_at.astimezone(tz).date()).days
        if moment <= now_at:
            days_left = min(days_left, -1)
        alt = [d for d in pf_list(item.get("alt"), 5) if isinstance(d, str) and PF_DATE.match(d)]
        certainty = item.get("certainty") if item.get("certainty") in CERTAINTIES else "unknown"
        return {"id": ident, "project": project, "label": pf_text(item.get("label"), 40) or ident,
                "date": day.isoformat(), "at_local": iso(self.local(moment)), "tz": pf_text(tz_name, 40),
                "days_left": days_left, "certainty": certainty, "alt": alt, "kind": pf_text(item.get("kind"), 20),
                "source": pf_text(item.get("source"), 160)}

    @staticmethod
    def _congestion(deadlines) -> list:
        """任意 14 天里有 ≥3 个截止（两说的日期都算点，按截止编号去重）的路段，合并成区间。只看今天以后的。"""
        points = []
        for deadline in deadlines:
            if deadline["days_left"] is None or deadline["days_left"] < 0:
                continue
            for text in [deadline["date"]] + deadline["alt"]:
                try:
                    points.append((datetime.date.fromisoformat(text), deadline["id"]))
                except ValueError:
                    continue
        points.sort()
        spans = []
        for i, (start, _) in enumerate(points):
            window = [(d, ident) for d, ident in points[i:] if (d - start).days <= 13]
            if len({ident for _, ident in window}) >= 3:
                end = window[-1][0]
                if spans and start <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], end)
                else:
                    spans.append([start, end])
        return [{"from": a.isoformat(), "to": b.isoformat(),
                 "count": len({ident for d, ident in points if a <= d <= b})} for a, b in spans]

    @staticmethod
    def _gpu_count(cfg):
        for name in ("gpus_total", "gpu_count", "gpus"):
            value = pf_int(cfg.get(name))
            if value is not None and 0 < value <= 64:
                return value
        label = cfg.get("label") if isinstance(cfg.get("label"), str) else ""
        match = re.search(r"(\d+)\s*[×xX]\s*[A-Za-z]", label)
        if match and 0 < int(match.group(1)) <= 64:
            return int(match.group(1))
        return 1 if "单卡" in label else None

    def _hosts(self, hosts_doc, snapshot, remote, remote_detail, remote_extra=()) -> list:
        raw = pf_dict(hosts_doc).get("hosts") if isinstance(hosts_doc, dict) else hosts_doc
        if isinstance(raw, dict):
            entries = [(alias, cfg) for alias, cfg in raw.items() if isinstance(cfg, dict)]
        else:
            entries = [(item.get("alias"), item) for item in dicts(raw)]
        snap_hosts = self._by_key(snapshot.get("hosts"))
        remote = remote if isinstance(remote, dict) else {}
        sources = [(remote, remote_detail), *remote_extra]  # config.json 的主远程机，和 probe.json 打开的机器
        out = []
        for alias, cfg in entries[:20]:
            alias = pf_id(alias)
            if alias is None:
                continue
            nominal = pf_dict(cfg.get("nominal"))
            nominal_gpus = {str(k): pf_key(v) for k, v in pf_dict(nominal.get("gpus")).items()}
            whole_owner = pf_key(nominal.get("owner"))
            rules = [(str(r.get("match")).lower(), r.get("project")) for r in dicts(cfg.get("owners"))
                     if isinstance(r.get("match"), str) and r["match"] and isinstance(r.get("project"), str)]
            count = self._gpu_count(cfg)
            live, polled, ok, checked_at, error, host_mem, disk = {}, False, None, None, None, None, None
            ssh_alias = cfg.get("ssh") if isinstance(cfg.get("ssh"), str) else None
            source = next((pair for pair in sources if pair[0].get("enabled") and pair[0].get("host") in (alias, ssh_alias)), None)
            if source is not None:
                view, detail = source
                polled = view.get("ok") is not None
                ok, checked_at = view.get("ok"), view.get("checked_at")
                error = pf_text(view.get("error"), 160)
                live = self._live_from_remote(view, detail, rules)
            elif alias in snap_hosts:
                snap = snap_hosts[alias]
                polled = True
                ok = pf_bool(snap.get("ok"))
                checked_at = self.local_iso(snap.get("checked_at"))
                error = pf_text(snap.get("error"), 160)
                live = self._live_from_snapshot(snap)
                host_mem = self._small_numbers(snap.get("host_mem"))
                disk = self._small_numbers(snap.get("disk"))
            indices = set(range(count)) if count else set()
            indices |= {int(k) for k in nominal_gpus if k.isdigit() and int(k) < 64}
            indices |= set(live)
            gpus = []
            for index in sorted(indices):
                data = live.get(index, {})
                users = data.get("users", [])
                actual = max(users, key=lambda u: u["used_mib"] or 0)["project"] if users else None
                util, used = data.get("util"), data.get("used_mib")
                gpus.append({"index": index, "assigned": nominal_gpus.get(str(index)) or whole_owner,
                             "actual": actual, "users": users, "util": util, "used_mib": used,
                             "total_mib": data.get("total_mib") or pf_int(cfg.get("gpu_mem_mib")),
                             "name": data.get("name") or pf_text(cfg.get("gpu_model"), 60),
                             "contended": len({u["project"] for u in users}) >= 2,
                             # 只看利用率不算在用：部分 GPU 刚被 nvidia-smi 唤醒时会闪一下低显存占用
                             "in_use": bool(users) or (used or 0) > 1024 or ((util or 0) > 5 and (used or 0) > 256),
                             "live": index in live})
            watchdog = pf_dict(cfg.get("watchdog"))
            out.append({
                "alias": alias, "label": pf_text(cfg.get("label"), 80) or alias, "managed": cfg.get("managed") is True,
                "polled": polled, "ok": ok, "checked_at": checked_at, "error": error,
                "gpu_count": count if count is not None else (len(gpus) or None),
                "gpus": gpus, "host_mem": host_mem, "disk": disk,
                "watchdog": ({"installed": pf_bool(watchdog.get("installed")),
                              "missing": [k for k in (pf_key(x) for x in pf_list(watchdog.get("missing"))) if k]}
                             if watchdog else None),
                "offline_is_normal": cfg.get("offline_is_normal") is True,
                "offline_label": pf_text(cfg.get("offline_label"), 40),
                "status": pf_text(cfg.get("status"), 40),
                "note": pf_text(cfg.get("note") or nominal.get("policy"), 160),
            })
        return out

    @staticmethod
    def _owner(text, owner, rules) -> str:
        """进程归属：先按 hosts.json 的规则（命令行或工作目录命中标记），认不出来的一律算别人的。"""
        lowered = (text or "").lower()
        for match, project in rules:
            if match in lowered:
                return project if PF_KEY.match(project) else "other"
        return {"neighbor": "neighbor", "town": "auto_agent"}.get(owner, "other")

    def _live_from_remote(self, remote, detail, rules) -> dict:
        detail = detail if isinstance(detail, dict) else {}
        gpus = dicts(detail.get("gpus"))
        if not gpus and isinstance(remote.get("gpu"), dict):
            gpus = [dict(remote["gpu"], index=0, uuid=None)]
        live = {}
        by_uuid = {}
        for gpu in gpus:
            index = pf_int(gpu.get("index"))
            if index is None:
                continue
            live[index] = {"util": pf_int(gpu.get("util")), "used_mib": pf_int(gpu.get("used_mib")),
                           "total_mib": pf_int(gpu.get("total_mib")), "name": pf_text(gpu.get("name"), 60),
                           "users": []}
            if isinstance(gpu.get("uuid"), str) and gpu["uuid"]:
                by_uuid[gpu["uuid"]] = index
        totals = {}
        procs = dicts(detail.get("procs"))
        if not procs:
            procs = [dict(p, text=p.get("label"), gpu_uuid=None) for p in dicts(remote.get("processes"))]
        for proc in procs:
            index = by_uuid.get(proc.get("gpu_uuid"))
            if index is None and len(live) == 1:
                index = next(iter(live))
            if index is None:
                continue
            project = self._owner(proc.get("text"), proc.get("owner"), rules)
            totals.setdefault(index, {})
            totals[index][project] = totals[index].get(project, 0) + (pf_int(proc.get("used_mib")) or 0)
        for index, by_project in totals.items():
            live[index]["users"] = [{"project": project, "used_mib": mib}
                                    for project, mib in sorted(by_project.items(), key=lambda kv: -kv[1])]
        return live

    @staticmethod
    def _live_from_snapshot(snap) -> dict:
        live = {}
        for gpu in dicts(snap.get("gpus"))[:64]:
            index = pf_int(gpu.get("index"))
            if index is None or index < 0:
                continue
            users = []
            for user in dicts(gpu.get("users"))[:16]:
                project = user.get("project")
                if isinstance(project, str) and PF_KEY.match(project):
                    users.append({"project": project, "used_mib": pf_int(user.get("used_mib"))})
            live[index] = {"util": pf_int(gpu.get("util")), "used_mib": pf_int(gpu.get("used_mib")),
                           "total_mib": pf_int(gpu.get("total_mib")), "name": pf_text(gpu.get("name"), 60),
                           "users": users}
        return live

    @staticmethod
    def _small_numbers(value):
        if not isinstance(value, dict):
            return None
        out = {k: num(v) for k, v in list(value.items())[:8] if isinstance(k, str) and re.match(r"^[a-z_]{1,24}$", k)}
        return {k: v for k, v in out.items() if v is not None} or None

    @staticmethod
    def _links(items) -> list:
        out = []
        for item in dicts(items)[:40]:
            ident = pf_id(item.get("id"))
            if ident is None:
                continue
            to = [t for t in (pf_id(x) for x in (item.get("to") if isinstance(item.get("to"), list)
                                                   else [item.get("to")])) if t]
            out.append({"id": ident, "kind": pf_text(item.get("kind"), 20), "from": pf_id(item.get("from")),
                        "to": to, "label": pf_text(item.get("label"), 80), "line": pf_id(item.get("line"))})
        return out

    @staticmethod
    def _last_hub_tasks(hub_tasks, hub_stats):
        """中台规则最近一次真的起了任务：{规则名: {task_id, status, at}}（任务表，实时），以及有过任务的规则名。
        中台 kv 表里的 schedule:<名字> 只是计划时刻（第一次启动只记下时间、不补跑），不算运行过。"""
        latest = {}
        for task in hub_tasks or ():
            if not isinstance(task, dict) or not isinstance(task.get("rule"), str) or not isinstance(task.get("id"), int):
                continue
            if task["rule"] not in latest or task["id"] > latest[task["rule"]]["task_id"]:
                latest[task["rule"]] = {"task_id": task["id"], "status": task.get("status"),
                                        "at": norm_time(task.get("started_at") or task.get("created_at"))}
        ever = {row[0] for row in hub_stats or () if isinstance(row, (list, tuple)) and row and isinstance(row[0], str)}
        return latest, ever

    def _automations(self, doc, snap_automations, projects, now_at, hub_tasks=None, hub_stats=None) -> list:
        """自动化清单：automations.json 是登记，采集器量到的（桌面版定时任务的 lastRunAt 等）覆盖登记；
        量到了但没登记的定时任务也列出来（registered 为 false），免得漏掉会自己动的东西。
        中台规则的"上次运行"取任务表里这条规则最近一次任务（跳过、失败照实写；没有任务就是"还没跑过"）；
        计划中（planned）、已停（stopped）这类条目不算下次运行时间。"""
        latest_tasks, ever_ran = self._last_hub_tasks(hub_tasks, hub_stats) if hub_tasks is not None else ({}, set())
        items = doc.get("automations") if isinstance(doc, dict) else doc
        snap_items = snap_automations.get("items") if isinstance(snap_automations, dict) \
            and isinstance(snap_automations.get("items"), list) else snap_automations
        measured = self._by_key(snap_items)
        owner_project = {}
        for project in projects:
            for ident in project["automations"]:
                owner_project.setdefault(ident, project["key"])
        out, seen = [], set()
        registered = [(item, True) for item in dicts(items)[:60]]
        extra = [(item, False) for ident, item in measured.items()
                 if ident not in {i.get("id") for i, _ in registered} and item.get("registered") is False]
        for item, is_registered in registered + extra[:20]:
            ident = pf_id(item.get("id"))
            if ident is None or ident in seen:
                continue
            seen.add(ident)
            snap = pf_dict(measured.get(ident)) if is_registered else item
            schedule = item.get("cron") if isinstance(item.get("cron"), str) else item.get("schedule")
            if isinstance(snap.get("cron"), str) and snap["cron"].strip():
                schedule = snap["cron"]
            match = PF_CRON.match(schedule) if isinstance(schedule, str) else None
            cron = match.group(1).strip() if match else None
            status = pf_text(item.get("status"), 20)
            inactive = status in INACTIVE_AUTOMATION_STATES  # 还没装、已经停了的：不会自己跑，不给下次运行时间
            next_run = None if inactive else self.local_iso(snap.get("next_run"))
            if next_run is None and not inactive and cron and (pf_bool(snap.get("enabled")) is not False):
                tz = pf_tz(item.get("tz")) if item.get("tz") else None
                found = cron_next(cron, now_at.astimezone(tz) if tz is not None else now_at)
                next_run = iso(self.local(found)) if found is not None else None
            last_run = self.local_iso(snap.get("last_run") or snap.get("lastRunAt") or item.get("last_run"))
            last_status = pf_text(snap.get("last_status"), 20)
            last_task = pf_int(snap.get("last_task"))
            measured_from = None
            rule = item.get("rule") if isinstance(item.get("rule"), str) else None
            if item.get("owner") == "hub" and rule and hub_tasks is not None:
                hit = latest_tasks.get(rule)
                if hit is not None:  # 中台任务表（实时）
                    last_run, last_status, last_task, measured_from = hit["at"], hit["status"], hit["task_id"], "实时"
                elif rule not in ever_ran and last_status is None:
                    last_run, last_status, last_task, measured_from = None, "never", None, "实时"
                elif last_status is None:  # 有过任务但不在最近的窗口里，采集器也没给：不知道
                    last_run = None
            if last_status is not None and last_status not in TASK_STATES + ("never",):
                last_status = None
            hosts = [h for h in (pf_id(x) for x in pf_list(item.get("hosts"), 8)) if h]
            project = pf_key(item.get("project")) or owner_project.get(ident)
            where = pf_text(item.get("place"), 40) or project or (f"plant:{hosts[0]}" if hosts else "oldtown")
            enabled = pf_bool(snap.get("enabled")) if "enabled" in snap else pf_bool(item.get("enabled"))
            out.append({"id": ident, "name": pf_text(item.get("name") or item.get("displayName"), 60) or ident,
                        "owner": pf_text(item.get("owner"), 20), "where": where,
                        "where_text": pf_text(item.get("where"), 60), "project": project, "cron": cron,
                        "schedule": pf_text(item.get("schedule") or schedule, 80), "enabled": enabled,
                        "status": status,
                        # last_status：done / failed / skipped / running…（中台任务的状态）；never 表示还没跑过
                        "last_run": last_run, "last_status": last_status, "last_task": last_task,
                        "next_run": next_run,
                        "writes": [w for w in (pf_text(x, 60) for x in pf_list(item.get("writes"), 10)) if w],
                        "hosts": hosts,
                        "alive": None if inactive else (pf_bool(snap.get("alive")) if "alive" in snap
                                                        else pf_bool(item.get("alive"))),
                        "stop": pf_text(item.get("stop"), 80), "registered": is_registered,
                        "source": measured_from or ("实测" if (snap and (snap is not item or not is_registered))
                                                    else "登记")})
        return out

    def _alerts(self, doc) -> list:
        items = doc.get("events") if isinstance(doc, dict) else doc
        out = []
        for item in dicts(items)[-50:]:
            text = pf_text(item.get("text") or item.get("summary"), 160)
            if text is None:
                continue
            raw_level = item.get("level") if isinstance(item.get("level"), str) else ""
            out.append({"id": pf_id(item.get("id")), "level": ALERT_LEVELS.get(raw_level, "info"),
                        "kind": pf_text(raw_level, 20), "text": text, "project": pf_key(item.get("project")),
                        "at": self.local_iso(item.get("at") or item.get("created_at"))})
        return out[-20:]

    def _local(self, snap_local, hub_tasks, chat_limit_hit_at=None) -> dict:
        disk = num(snap_local.get("disk_free_gb"))
        if disk is None:
            try:
                disk = round(shutil.disk_usage(self.root).free / 1e9)
            except OSError:
                disk = None
        limit_at = self.local_iso(snap_local.get("claude_limit_hit_at"))
        limit_task = pf_int(snap_local.get("claude_limit_task"))
        if limit_at is None:  # 从中台任务的摘要里找"撞到额度上限"
            hits = [task for task in hub_tasks or () if isinstance(task, dict)
                    and isinstance(task.get("summary"), str) and LIMIT_HIT.search(task["summary"])]
            if hits:
                latest = max(hits, key=lambda t: str(t.get("ended_at") or t.get("created_at") or ""))
                limit_at = norm_time(latest.get("ended_at") or latest.get("created_at"))
                limit_task = latest.get("id") if isinstance(latest.get("id"), int) else None
        where = "中台" if limit_at else None
        chat_at = norm_time(chat_limit_hit_at)
        if chat_at and (limit_at is None or chat_at > limit_at):  # 对话亭里撞到的更近
            limit_at, limit_task, where = chat_at, None, "对话亭"
        return {"disk_free_gb": disk, "claude_limit_hit_at": limit_at, "claude_limit_task": limit_task,
                "claude_limit_where": where}


# ---------- 汇总 ----------

class Town:
    """把项目目录里的中台数据汇总成 /api/state 的快照。只读。"""

    def __init__(self, root, config=None, *, now_fn=None, launchctl_cmd=None, ssh_cmd=None, db_timeout=2.0,
                 remote_enabled=None, local_tz=None):
        self.root = Path(root).resolve()
        self.config = config if isinstance(config, dict) else load_config()
        self.now_fn = now_fn or datetime.datetime.now
        self.files = FileCache(self.root)
        self.ledgers = LedgerCounter(self.root)
        self.db = HubDb(self.root / "hub" / "state" / "hub.db", self.root, timeout=db_timeout)
        self.launchctl = LaunchctlProbe(launchctl_cmd)
        self.portfolio = PortfolioReader(self.root, local_tz=local_tz)
        self.chat = None  # create_server 接上对话亭后，场景能看到哪个对话亭正在跑
        self.desk = None  # create_server 接上对话亭后才有审批台
        # 驾驶引擎的口子：看板、授权书、你给引擎的话。给页面的文字过 clean_text（连 xx=密钥 这类一起藏）
        self.autopilot = town_autopilot.Autopilot(self.root, clean=lambda text, limit: clean_text(text, limit, strict=True), now_fn=self.now_fn)
        self.todo = town_todo.TodoBuilder(self.root, files=self.files, clean=pf_text, clean_id=pf_id, autopilot=self.autopilot)
        remote_cfg = self.config.get("remote") if isinstance(self.config.get("remote"), dict) else {}
        self.remote_host = remote_cfg.get("host") if isinstance(remote_cfg.get("host"), str) else None
        if remote_enabled is None:
            remote_enabled = bool(remote_cfg.get("enabled")) and not env_off("TOWN_REMOTE")
        self.remote = RemotePoller(remote_cfg, ssh_cmd=ssh_cmd, now_fn=self.now_fn) if remote_enabled else None
        self.remote_allowed = bool(remote_enabled)
        self.ssh_cmd = ssh_cmd
        self.probe_pollers = {}  # portfolio/probe.json 打开的机器：ssh 别名 → RemotePoller
        self.control = town_control.ControlRoom(self, clean_text)  # 指挥室：每个项目的流水线、谁在做、有没有断
        self._lock = threading.Lock()
        self._warned = {}

    def start(self) -> None:
        if self.remote is not None:
            self.remote.start()
        self._guard("轮询", self._sync_probe_pollers, None)

    def stop(self) -> None:
        if self.remote is not None:
            self.remote.stop()
        for poller in self.probe_pollers.values():
            poller.stop()
        self.control.stop()

    def _probe_hosts(self) -> dict:
        """portfolio/probe.json 里打开的机器：{ssh 别名: 轮询间隔（秒）}。能连哪台只由这份冻结的文件决定，你批准才打开
        （docs/town-projects-plan.md §3）；hosts.json 只描述，写什么都不会多连一台。"""
        doc = self.files.get(self.path("portfolio", "probe.json"), read_json, {})
        section = doc.get("remote") if isinstance(doc, dict) and isinstance(doc.get("remote"), dict) else {}
        out = {}
        for host, cfg in section.items():
            if not isinstance(cfg, dict) or cfg.get("enabled") is not True or host == self.remote_host or not RemotePoller.HOST.match(host):
                continue
            if not PROBE_POLL_BUNDLES <= {b for b in cfg.get("bundles") or [] if isinstance(b, str)}:
                self._warn(f"轮询 {host}", f"probe.json 打开了 {host}，但 bundles 没写全 {sorted(PROBE_POLL_BUNDLES)}，没有轮询")
                continue
            out[host] = max(MIN_REMOTE_INTERVAL_S, 60 * (num(cfg.get("every_min")) or 1))
        return out

    def _sync_probe_pollers(self) -> None:
        """按 probe.json 现在写的开关起停轮询：你在待办里点了，不用重启小镇，下一次刷新就生效。"""
        wanted = self._probe_hosts() if self.remote_allowed else {}
        for host, poller in list(self.probe_pollers.items()):
            if wanted.get(host) != poller.interval:
                poller.stop()
                del self.probe_pollers[host]
        for host, interval in wanted.items():
            if host not in self.probe_pollers:
                poller = RemotePoller({"host": host, "interval_s": interval, "timeout_s": PROBE_POLL_TIMEOUT_S}, ssh_cmd=self.ssh_cmd, now_fn=self.now_fn)
                self.probe_pollers[host] = poller
                poller.start()

    def path(self, *parts) -> Path:
        return self.root.joinpath(*parts)

    def snapshot(self, demo: bool = False) -> dict:
        with self._lock:
            now = self.now_fn()
            try:
                state = self._build(now)
            except Exception as exc:  # 绝不 500：最坏也返回字段齐全的空快照
                self._warn("快照", f"汇总状态出错：{exc!r}")
                state = empty_state(now, self._guard("远程", self._remote_view, disabled_remote(self.remote_host)))
            if demo:
                try:
                    state = demo_state(state, now)
                except Exception as exc:
                    self._warn("演示", f"演示数据生成失败，返回真实数据：{exc!r}")
            return state

    # ----- 待办（town/todo.py） -----

    def todo_view(self, include_asks=True) -> dict:
        """GET /api/todo：用这一刻的真实快照（不含演示数据）现算待办清单。
        include_asks=False：没配对的浏览器，不给"对话亭在等你确认"的详情（评审 L1、e2e 问题 6）。"""
        state = self.snapshot()
        view = self.todo.build(state, self.chat, self.now_fn(), registry=self.portfolio.registry(),
                               include_asks=include_asks)
        view["flows"] = []
        if self.desk is not None:
            try:
                view = self.desk.annotate(view, state)
            except Exception as exc:  # noqa: BLE001  审批台坏了，待办照样出
                self._warn("审批台", f"审批台：{exc!r}")
        return view

    def _desk_inputs(self) -> tuple:
        if self.desk is None:
            raise town_chat.ChatError(503, "审批台没有启用", "desk_off")
        state = self.snapshot()
        items = self.todo.build(state, self.chat, self.now_fn(), registry=self.portfolio.registry())["items"]
        # 卡片的正文（任务、权限、上限）只给审批台：/api/state 只要页面令牌，不放它
        db, _ = self.db.read(self.now_fn())
        bodies = {row.get("id"): row.get("body") for row in db["decisions_open"]}
        for card in state["decisions"]["open"]:
            card["body"] = clean_text(bodies.get(card.get("id")), 2000)
        return state, items

    def desk_view(self, key) -> dict:
        """GET /api/todo/desk：一件事的详情。内容、按钮都是这一刻现算的。"""
        state, items = self._desk_inputs()
        return self.desk.view(key, state, items)

    def desk_act(self, payload) -> dict:
        """POST /api/todo/desk/act：配对过的浏览器里你点的按钮。"""
        state, items = self._desk_inputs()
        return self.desk.act(payload, state, items)

    def todo_reply(self, payload) -> dict:
        """POST /api/todo/reply {key, choice, text}。服务器重新算清单、按 key 找到这一条：问题和选项永远来自服务器，
        不来自浏览器。找不到 409；中台卡片和四个批准节点 400（只能你在终端定）；其余检查在 ChatManager.send_todo。"""
        if self.chat is None:
            raise town_chat.ChatError(503, "对话亭没有启用")
        if not isinstance(payload, dict):
            raise town_chat.ChatError(400, "请求体要是 JSON 对象")
        key = payload.get("key")
        if not isinstance(key, str) or not key.strip() or len(key) > 300:
            raise town_chat.ChatError(400, "key 不合法")
        choice, text = payload.get("choice"), payload.get("text")
        if choice is not None and not isinstance(choice, str):
            raise town_chat.ChatError(400, "choice 只能是选项文字或 null")
        if text is not None and not isinstance(text, str):
            raise town_chat.ChatError(400, "text 要是文字")
        view = self.todo_view()
        item = next((x for x in view["items"] if x["key"] == key), None)
        if item is None:
            if any(x["key"] == key for x in view["recorded_recent"]):
                raise town_chat.ChatError(409, "这条已经记进文档了；要改主意，在对话亭里接着这段对话说")
            raise town_chat.ChatError(409, "这条待办已经不在了，刷新一下")
        if str(item["kind"]).startswith("autopilot_"):
            raise town_chat.ChatError(400, "这件事直接在这条待办上答或者签（发给驾驶引擎），不走项目房间的回复")
        if item["kind"] != "reply":
            raise town_chat.ChatError(400, "这件事只能你本人定（在终端里运行命令，或者在项目主会话里说），小镇不代答")
        result = self.chat.send_todo(item, choice, text)
        return {**result, "key": key, "room": item["room"]}

    def todo_terminal(self, payload) -> dict:
        """POST /api/todo/terminal。问题和选项都来自服务器重新算的清单，页面只说哪一件、点了哪个字。
        open 只开（新对话有没整理的才让它整理）；brief 整理没整理的；decide 打一句“我选”；discuss 打一句“讲讲”。"""
        if self.chat is None:
            raise town_chat.ChatError(503, "对话亭没有启用")
        if not isinstance(payload, dict):
            raise town_chat.ChatError(400, "请求体要是 JSON 对象")
        action, room, key = payload.get("action"), payload.get("room"), payload.get("key")
        if action not in ("open", "brief", "decide", "discuss", "handover"):
            raise town_chat.ChatError(400, "action 不对")
        if action == "handover":  # 接入流程的交接：打开那段会话，把那句话打进输入框，回车你按
            if self.desk is None:
                raise town_chat.ChatError(503, "审批台没有启用", "desk_off")
            target, session, say = self.desk.handover_target(key, payload.get("index"))
            return self.chat.session_term(target, session, payload.get("cols"), payload.get("rows"), typed=town_todo.tty_text(say))
        view = self.todo_view()
        # 能在这段对话里谈的：要你回复的，和项目文档里问到人工节点的；中台卡片和 Auto-Agent 的批准节点不在项目房间里
        items = [x for x in view["items"] if x["room"] == room and (x["kind"] == "reply" or x.get("gate") == "human")]
        first, typed = None, None
        if action in ("open", "brief"):
            todo = [x for x in items if town_todo.needs_brief(x)]
            first = town_todo.brief_message(todo) if todo else None
            typed = first if action == "brief" else None
        else:
            item = next((x for x in items if x["key"] == key), None)
            if item is None:
                raise town_chat.ChatError(409, "这条待办已经不在了，刷新一下")
            if action == "discuss":
                typed = town_todo.discuss_message(item)
            else:
                if item["kind"] != "reply":
                    raise town_chat.ChatError(400, "这件事只能你本人定（在终端里运行命令，或者在项目主会话里说），小镇不代答")
                choices = set(item.get("options") or []) | {o["label"] for o in (item.get("brief") or {}).get("options", [])}
                if payload.get("choice") not in choices:
                    raise town_chat.ChatError(409, "这件待办的选项刚刚变了，看一眼新的选项再选")
                typed = town_todo.decide_message(item, payload["choice"])
        return self.chat.todo_term(room, payload.get("cols"), payload.get("rows"), first=first, typed=typed)

    def _warn(self, name, message) -> None:
        if self._warned.get(name) != message:  # 同样的错误只提示一次
            self._warned[name] = message
            warn(message)

    def _guard(self, name, fn, default):
        try:
            return fn()
        except Exception as exc:
            self._warn(name, f"{name}：{exc!r}")
            return default

    def _build(self, now: datetime.datetime) -> dict:
        rules_doc = self._guard("rules.json", self._rules_doc, {})
        db, stale = self._guard("hub.db", lambda: self.db.read(now), (empty_db(), True))
        rules, schedules, watches = self._guard("规则", lambda: self._rules_section(rules_doc, db, now), ([], [], []))
        rules_by_name = {rule["name"]: rule for rule in rules}
        running = sum(row[2] for row in db["task_stats"] if row[1] == "running")
        experiments = self._guard("实验", self._experiments, [])
        remote = self._guard("远程", self._remote_view, disabled_remote(self.remote_host))
        state = {
            "generated_at": iso(now),
            "stale": stale,
            "demo": False,
            "hub": self._guard("中台", self._hub_section, default_hub()),
            "rules": rules,
            "schedules": schedules,
            "watches": watches,
            "events": self._guard("事件", lambda: [event_view(row) for row in db["events"]], []),
            "tasks": self._guard("任务", lambda: [task_view(row, rules_by_name, now) for row in db["tasks"]], []),
            "decisions": self._guard("卡片", lambda: decisions_view(db), {"open": [], "recent": []}),
            "costs": self._guard("花费", lambda: costs_view(db["cost_rows"], rules_doc.get("cost_alerts"), running,
                                                           now), empty_costs()),
            "inbox": self._guard("收件箱", self._inbox, []),
            "research": {"briefs": self._guard("简报", self._briefs, [])},
            "experiments": experiments,
            "lean": {"approved_statements": self._guard("Lean", self._lean, [])},
            "skills": self._guard("skill", self._skills, empty_skills()),
            "remote": remote,
            "portfolio": self._guard("项目群岛", lambda: self._portfolio_view(now, rules_doc, db, experiments, remote,
                                                                              stale),
                                     disabled_portfolio("项目群岛汇总出错，先不显示")),
        }
        # 驾驶引擎的看板（autopilot/state/board.json，清洗过）加 enabled、engine.alive；没有看板文件就是 {"enabled": false}
        state["autopilot"] = self._guard("驾驶引擎", self.autopilot.state_view, {"enabled": False})
        state["control"] = self._guard("指挥室", lambda: self.control.summary(state), None)  # 每个项目一行：有没有断、谁在做
        return state

    def _portfolio_view(self, now, rules_doc, db, experiments, remote, db_stale=False) -> dict:
        audited = {e["id"] for e in experiments if e.get("approved") and pf_dict(e.get("audit")).get("passed") is True}
        rooms = None
        if self.chat is not None:
            running = self.chat.running_rooms()
            waiting = self.chat.waiting_rooms()
            rooms = [{"key": room["key"], "name": room["name"], "running": room["key"] in running,
                      "waiting": int(waiting.get(room["key"], 0))}
                     for room in self.chat.rooms()]
        else:
            raw = self.portfolio.chat_rooms()
            rooms = [{"key": r.get("key"), "name": r.get("name"), "running": False} for r in dicts(raw)]
        self._guard("轮询", self._sync_probe_pollers, None)
        return self.portfolio.view(now, rules_doc=rules_doc, remote=remote,
                                   remote_detail=self.remote.detail() if self.remote is not None else None,
                                   remote_extra=[(poller.view(), poller.detail()) for poller in self.probe_pollers.values()],
                                   hub_tasks=db["tasks"], audited=audited,
                                   # 数据库这一轮没读成、手里也没有上一份：不知道中台跑没跑过，不能写"还没跑过"
                                   hub_stats=None if db_stale and not db["task_stats"] else db["task_stats"],
                                   chat_rooms=rooms,
                                   chat_limit_hit_at=self.chat.limit_hit_at if self.chat is not None else None)

    def _rules_doc(self) -> dict:
        doc = self.files.get(self.path("hub", "rules.json"), read_json, {})
        return doc if isinstance(doc, dict) else {}

    def _rules_section(self, rules_doc: dict, db: dict, now: datetime.datetime):
        rules, seen = [], set()
        for rule in dicts(rules_doc.get("rules")):
            if isinstance(rule.get("name"), str) and rule["name"] not in seen:  # 重名的规则 hub 只会用到第一条
                seen.add(rule["name"])
                rules.append(rule)

        def route(source, event_type):
            """和 hub 的路由一样：第一条 source 相同、types 里有这个类型的规则。"""
            for rule in rules:
                when = rule.get("when") if isinstance(rule.get("when"), dict) else {}
                types = when.get("types") if isinstance(when.get("types"), list) else []
                if when.get("source") == source and event_type in types:
                    return rule["name"]
            return None

        schedules = []
        for schedule in dicts(rules_doc.get("schedules")):
            if not isinstance(schedule.get("name"), str):
                continue
            event = schedule.get("event") if isinstance(schedule.get("event"), dict) else {}
            timing = schedule_timing(schedule, db["kv"].get(f"schedule:{schedule['name']}"), now)
            schedules.append({"name": schedule["name"], "at": schedule.get("at"), "weekday": schedule.get("weekday"),
                              "event_type": event.get("type"), "rule": route(event.get("source"), event.get("type")),
                              **timing})
        watches = []
        for watch in dicts(rules_doc.get("watch")):
            watches.append({"file": watch.get("file"), "list_key": watch.get("list_key"),
                            "source": watch.get("source"), "type": watch.get("type"),
                            "rule": route(watch.get("source"), watch.get("type")),
                            "entries": self._watch_entries(watch)})
        stats = stats_by_rule(db["task_stats"])
        views = []
        for rule in rules:
            own = [s for s in schedules if s["rule"] == rule["name"]]
            soonest = min(own, key=lambda s: (s["seconds_to_next"] is None, s["seconds_to_next"] or 0), default=None)
            schedule = ({key: soonest[key] for key in ("name", "at", "weekday", "last_slot", "next_run",
                                                       "seconds_to_next")} if soonest else None)
            watch = next((dict(w, entries=list(w["entries"])) for w in watches if w["rule"] == rule["name"]), None)
            views.append(rule_view(rule, schedule, watch, stats.get(rule["name"]) or empty_stats()))
        return views, schedules, watches

    def _watch_entries(self, watch: dict) -> list:
        """被监视的批准记录里现有条目的 id。只读项目目录里的文件。"""
        name, key = watch.get("file"), watch.get("list_key")
        if not isinstance(name, str) or not name or not isinstance(key, str):
            return []
        path = Path(name) if Path(name).is_absolute() else self.root / name
        try:
            if not path.resolve().is_relative_to(self.root):
                return []
        except (OSError, RuntimeError):
            return []
        doc = self.files.get(path, read_json, {})
        items = doc.get(key) if isinstance(doc, dict) else None
        return [item["id"] for item in dicts(items) if isinstance(item.get("id"), str)]

    def _hub_section(self) -> dict:
        tick = self.files.get(self.path("hub", "hub.py"), parse_tick, DEFAULT_TICK_SECONDS)
        log_path = self.path("hub", "state", "hub.log")
        status, pid = self.launchctl.get()
        if status == "ok":
            alive = pid is not None  # 服务已加载：有 PID 就是活着
        elif status == "not_loaded":
            alive = False
        else:  # launchctl 用不了：日志 2 个心跳内刚写过就算活着，否则不确定
            try:
                fresh = time.time() - os.stat(log_path).st_mtime <= 2 * tick
            except OSError:
                fresh = False
            alive = True if fresh else None
        return {"alive": alive, "pid": pid, "tick_seconds": tick,
                "log_tail": [dict(entry) for entry in self.files.get(log_path, parse_log_tail, [])]}

    def _inbox(self) -> list:
        folder = self.path("inbox")
        names = sorted((entry.name for entry in scan(folder)
                        if entry.name.endswith(".md") and visible(entry.name) and entry_is_file(entry)),
                       reverse=True)[:MAX_INBOX]
        out = []
        for name in names:
            match = re.match(r"^(\d{8}-\d{6})", name)
            when = None
            if match:
                try:
                    when = iso(datetime.datetime.strptime(match.group(1), "%Y%m%d-%H%M%S"))
                except ValueError:
                    pass
            out.append({"file": name, "title": self.files.get(folder / name, read_title, None), "time": when})
        return out

    def _briefs(self) -> list:
        folder = self.path("research", "briefs")
        out = []
        for entry in scan(folder):
            if not (entry.name.endswith(".md") and visible(entry.name) and entry_is_file(entry)):
                continue
            info = self.files.get(folder / entry.name, parse_brief, None) or {}
            created = info.get("created")
            if not created:
                match = re.match(r"^(\d{4}-\d{2}-\d{2})", entry.name)
                created = match.group(1) if match else None
            out.append({"file": entry.name, "title": info.get("title"), "status": info.get("status"),
                        "created": created})
        return out

    def _experiments(self) -> list:
        folder = self.path("experiments")
        manifest = self.files.get(folder / "approved_protocols.json", read_json, {})
        approved = {item["id"]: item for item in dicts(manifest.get("protocols") if isinstance(manifest, dict) else None)
                    if isinstance(item.get("id"), str)}
        out = []
        for entry in scan(folder):
            if not (visible(entry.name) and entry_is_dir(entry)):
                continue
            directory = folder / entry.name
            protocol_path = directory / "protocol.json"
            if not protocol_path.is_file():
                continue
            protocol = self.files.get(protocol_path, read_json, None)
            parsed = isinstance(protocol, dict)
            protocol = protocol if parsed else {}
            ident = protocol.get("id") if isinstance(protocol.get("id"), str) else entry.name
            record = approved.get(ident)
            out.append({
                "id": ident,
                "title": text_or_none(protocol.get("title"), 300),
                "approved": record is not None,
                "approved_at": text_or_none(record.get("approved_at"), 40) if record else None,
                "expected_final_runs": expected_final_runs(protocol) if parsed else None,
                "ledger": self._ledger(directory),
                "audit": self._audit(directory),
            })
        return out

    def _ledger(self, directory: Path) -> dict:
        totals = {kind: {status: 0 for status in LEDGER_STATUSES} for kind in LEDGER_KINDS}
        for entry in scan(directory):
            if entry.name.startswith("runs") and entry.name.endswith(".jsonl") and visible(entry.name) \
                    and entry_is_file(entry):
                for (kind, status), count in self.ledgers.counts(directory / entry.name).items():
                    if kind in totals and status in totals[kind]:
                        totals[kind][status] += count
        return totals

    def _audit(self, directory: Path) -> dict:
        path = directory / "audit.md"
        if not path.is_file():
            return {"exists": False, "passed": None}
        return {"exists": True, "passed": self.files.get(path, parse_audit, None)}

    def _lean(self) -> list:
        doc = self.files.get(self.path("lean", "approved.json"), read_json, {})
        statements = doc.get("statements") if isinstance(doc, dict) else None
        return [item["id"] for item in dicts(statements) if isinstance(item.get("id"), str)]

    def _skills(self) -> dict:
        skills_dir, agents_dir = self.path(".claude", "skills"), self.path(".claude", "agents")
        skills = [entry.name for entry in scan(skills_dir)
                  if visible(entry.name) and entry_is_dir(entry) and (skills_dir / entry.name / "SKILL.md").is_file()]
        agents = [entry.name[:-3] for entry in scan(agents_dir)
                  if entry.name.endswith(".md") and visible(entry.name) and entry_is_file(entry)]
        changelog = self.files.get(self.path("docs", "skills-changelog.md"), count_changelog, 0)
        return {"skills": skills, "agents": agents, "changelog_entries": changelog}

    def _remote_view(self) -> dict:
        return self.remote.view() if self.remote is not None else disabled_remote(self.remote_host)


# ---------- 演示模式（合成数据，demo 为 true） ----------

DEMO_SLOT_S = 12               # 平均每 12 秒来一个事件
DEMO_WINDOW_SLOTS = 150        # 只模拟最近 30 分钟
DEMO_EPOCH = datetime.datetime(2026, 11, 1)  # 演示任务编号从这一天起算
DEMO_TIMEOUT_MIN = 3           # 演示任务的时间上限，让进度环看得出在走
DEMO_EXTRA_RULES = [  # 模型和推理强度跟小镇的默认值走（chat.TOWN_MODEL、TOWN_EFFORT，来自 autopilot/policy.json）
    {"name": "每小时扫新论文", "when": {"source": "schedule", "types": ["hourly.arxiv"]}, "kind": "claude",
     "skill": "lit-scan", "approval": "auto", "notify": "needed", "model": town_chat.TOWN_MODEL, "effort": town_chat.TOWN_EFFORT,
     "budget_usd": 2, "access": "report"},
    {"name": "子引理批量证明", "when": {"source": "lean", "types": ["lemma.approved"]}, "kind": "claude",
     "skill": "lean-prove", "approval": "ask", "notify": "always", "model": town_chat.TOWN_MODEL, "effort": town_chat.TOWN_EFFORT,
     "budget_usd": None, "access": "prove"},
    {"name": "消融实验补跑", "when": {"source": "experiment", "types": ["ablation.approved"]}, "kind": "claude",
     "skill": "run-experiment", "approval": "ask", "notify": "always", "model": town_chat.TOWN_MODEL, "effort": town_chat.TOWN_EFFORT,
     "budget_usd": None, "access": "experiment"},
    {"name": "整理周报", "when": {"source": "manual", "types": ["report.weekly"]}, "kind": "claude",
     "approval": "auto", "notify": "always", "model": town_chat.TOWN_MODEL, "effort": town_chat.TOWN_EFFORT, "budget_usd": 1,
     "access": "report"},
]
DEMO_BASE_RULES = [  # rules.json 读不到时，演示用这几条
    {"name": "每晚关卡和审计", "when": {"source": "schedule", "types": ["nightly.checks"]}, "kind": "checks",
     "approval": "auto", "notify": "on_failure"},
    {"name": "每天扫 arXiv", "when": {"source": "schedule", "types": ["daily.arxiv"]}, "kind": "claude",
     "skill": "lit-scan", "approval": "auto", "notify": "needed", "requires": "research/briefs/*.md"},
    {"name": "陈述批准后开始证明", "when": {"source": "lean", "types": ["statement.approved"]}, "kind": "claude",
     "skill": "lean-prove", "approval": "ask"},
    {"name": "协议批准后跑实验", "when": {"source": "experiment", "types": ["protocol.approved"]}, "kind": "claude",
     "skill": "run-experiment", "approval": "ask"},
    {"name": "每周复盘 skill", "when": {"source": "schedule", "types": ["weekly.retro"]}, "kind": "claude",
     "skill": "skill-retro", "approval": "auto", "requires": "research/briefs/*.md"},
]


def demo_item(slot: int, base_slot: int, rules: list) -> dict:
    """第 slot 个时间片的合成事件及其任务的一生（同一个时间片每次算出来都一样）。"""
    rng = random.Random(slot * 7919 + 104729)
    rule = rules[rng.randrange(len(rules))]
    t_event = slot * DEMO_SLOT_S + rng.uniform(0, DEMO_SLOT_S * 0.6)
    item = {"id": slot - base_slot if slot > base_slot else slot, "rule": rule, "t_event": t_event,
            "t_route": t_event + rng.uniform(0.5, 2.0)}
    item["skip"] = bool(rule.get("requires")) and rng.random() < 0.15
    t = item["t_route"]
    if not item["skip"] and rule.get("approval") == "ask":
        item["t_answer"] = t + rng.uniform(15, 50)
        item["approved"] = rng.random() < 0.85
        t = item["t_answer"]
    item["t_start"] = t + rng.uniform(2, 8)
    item["t_end"] = item["t_start"] + rng.uniform(25, 150)
    item["ok"] = rng.random() < 0.88
    item["cost"] = round(rng.uniform(0.05, 2.8), 2) if rule.get("kind") == "claude" else None
    return item


def demo_status(item: dict, t: float):
    if t < item["t_route"]:
        return None  # 事件刚到，还没分拣
    if item["skip"]:
        return "skipped"
    if "t_answer" in item:
        if t < item["t_answer"]:
            return "pending_approval"
        if not item["approved"]:
            return "rejected"
    if t < item["t_start"]:
        return "queued"
    if t < item["t_end"]:
        return "running"
    return "done" if item["ok"] else "failed"


def demo_state(real: dict, now: datetime.datetime) -> dict:
    """在真实快照的基础上合成一个热闹的小镇：规则、简报、实验沿用真实的，再加几条演示规则；
    事件、任务、卡片、日志、花费、远程 GPU 都是按时间推演出来的合成数据。字段和真实快照完全一样。"""
    state = json.loads(json.dumps(real))
    t_now = now.timestamp()
    rules = state["rules"] or [rule_view(rule, None, None, empty_stats()) for rule in DEMO_BASE_RULES]
    names = {rule["name"] for rule in rules}
    rules += [rule_view(rule, None, None, empty_stats()) for rule in DEMO_EXTRA_RULES if rule["name"] not in names]
    for rule in rules:
        rule["timeout_min"] = DEMO_TIMEOUT_MIN

    slot_now = int(t_now // DEMO_SLOT_S)
    base_slot = int(DEMO_EPOCH.timestamp() // DEMO_SLOT_S)
    items = [item for item in (demo_item(slot, base_slot, rules)
                               for slot in range(slot_now - DEMO_WINDOW_SLOTS, slot_now + 1))
             if item["t_event"] <= t_now]

    events, tasks, open_cards, answered, notes, logs = [], [], [], [], [], []
    summaries = {"done": "演示：任务完成，报告已写好", "failed": "演示：任务失败（模拟的错误）",
                 "skipped": "演示：缺少前置文件，跳过"}
    for item in items:
        rule, ident = item["rule"], item["id"]
        name = rule["name"]
        source = rule["trigger"]["source"] or "manual"
        event_type = (rule["trigger"]["types"] or ["demo"])[0]
        subject = f"demo-{ident}"
        status = demo_status(item, t_now)
        events.append({"id": ident, "source": source, "type": event_type, "subject": subject,
                       "summary": f"演示事件：触发「{name}」", "status": "new" if status is None else "routed",
                       "rule": None if status is None else name, "created_at": iso(from_ts(item["t_event"]))})
        logs.append((item["t_event"], f"事件 #{ident}：{source}:{event_type}:{subject}"))
        if status is None:
            continue
        first = ("skipped，还没有前置文件，跳过" if item["skip"]
                 else "pending_approval" if "t_answer" in item else "queued")
        logs.append((item["t_route"], f"任务 #{ident}（{name}）：{first}"))
        started = item["t_start"] if status in ("running", "done", "failed") else None
        ended = item["t_end"] if status in ("done", "failed") else None
        tasks.append({"id": ident, "event_id": ident, "rule": name, "status": status,
                      "created_at": iso(from_ts(item["t_route"])),
                      "started_at": iso(from_ts(started)) if started else None,
                      "ended_at": iso(from_ts(ended)) if ended else None,
                      "cost_usd": item["cost"] if ended else None, "summary": summaries.get(status),
                      "elapsed_s": int((ended or t_now) - started) if started else None,
                      "timeout_min": rule["timeout_min"], "resolved_at": None, "resolved_note": None})
        if "t_answer" in item:
            title = f"要执行「{name}」吗？"
            notes.append((item["t_route"], f"待你拍板 #{ident}：{title}", ident))
            if status == "pending_approval":
                open_cards.append({"id": ident, "task_id": ident, "title": title,
                                   "created_at": iso(from_ts(item["t_route"])), "options": ["同意", "拒绝"]})
            else:
                answered.append({"id": ident, "task_id": ident, "title": title,
                                 "answer": "同意" if item["approved"] else "拒绝",
                                 "answered_at": iso(from_ts(item["t_answer"]))})
        if started:
            logs.append((started, f"开始任务 #{ident}（{name}）"))
        if ended:
            logs.append((ended, f"任务 #{ident} {'完成' if item['ok'] else '失败'}：{summaries[status]}"))
            if rule.get("notify") == "always" or not item["ok"]:
                notes.append((ended, f"{'完成' if item['ok'] else '失败'} #{ident}：{name}", ident))

    for index, rule in enumerate(rules):
        stats = empty_stats()
        stats.update(done=14 + 5 * index, failed=1 + index % 3, skipped=index % 2, rejected=(index + 1) % 2)
        own = [task for task in tasks if task["rule"] == rule["name"]]
        for task in own:
            stats[task["status"]] += 1
        stats["total"] = sum(stats[status] for status in TASK_STATES)
        stats["cost_usd"] = round(3.2 * (index + 1) + sum(task["cost_usd"] or 0 for task in own), 2)
        stats["last_task_id"] = max((task["id"] for task in own), default=None)
        rule["stats"] = stats

    cycle = 120  # 钟楼上加一个两分钟一轮的演示定时任务，方便看到"到点发车"
    next_ts = (int(t_now // cycle) + 1) * cycle
    loop_rule = "每小时扫新论文" if any(r["name"] == "每小时扫新论文" for r in rules) else rules[0]["name"]
    loop = {"name": "演示：两分钟一轮", "at": from_ts(next_ts).strftime("%H:%M"), "weekday": None,
            "event_type": "hourly.arxiv", "rule": loop_rule, "last_slot": iso(from_ts(next_ts - cycle)),
            "next_run": iso(from_ts(next_ts)), "seconds_to_next": max(0, math.ceil(next_ts - t_now))}
    for rule in rules:
        if rule["name"] == loop_rule:
            rule["schedule"] = {key: loop[key] for key in ("name", "at", "weekday", "last_slot", "next_run",
                                                           "seconds_to_next")}

    finished_cost = [task["cost_usd"] for task in tasks if task["cost_usd"]]
    window_usd, window_n = sum(finished_cost), len(finished_cost)
    alerts = state["costs"]["alerts"]
    if all(value is None for value in alerts.values()):
        alerts = {"per_task_usd": 20, "daily_usd": 50, "weekly_usd": 200}
    running = sum(1 for task in tasks if task["status"] == "running")
    keep = {task["id"] for task in tasks if task["status"] in OPEN_TASK_STATES}
    keep.update(task["id"] for task in tasks[-MAX_TASKS:])
    recent_tasks = [task for task in tasks if task["id"] in keep]

    phase = t_now / 60
    processes = [
        {"pid": 563664, "used_mib": 8036, "owner": "neighbor", "label": "shared_eval_server.py"},
        {"pid": 563702, "used_mib": 11520 + int(900 * math.sin(phase / 2)), "owner": "neighbor",
         "label": "neighbor_train.py"},
        {"pid": 588120, "used_mib": 2210, "owner": "other", "label": "jupyter-lab"},
    ]
    for lane in range(1 + int(phase / 3) % 3):
        processes.append({"pid": 601300 + lane, "used_mib": 3480 + 40 * lane, "owner": "town",
                          "label": "run_eval.py"})
    job_names = ["s10-a", "s10-b", "smoke-1", "pf-src-1", "pf-src2-1", "gpu-smoke", "seed-3", "ablation-2"]
    remote = {"enabled": True, "host": state["remote"]["host"] or "gpu1", "ok": True,
              "checked_at": iso(from_ts(t_now - t_now % 60)), "error": None,
              "gpu": {"name": "NVIDIA GPU (Demo)", "used_mib": sum(p["used_mib"] for p in processes) + 640,
                      "total_mib": 49140, "util": int(72 + 22 * math.sin(phase / 3))},
              "processes": processes,
              "jobs": [{"name": job_names[(int(phase) + i) % len(job_names)], "mtime": iso(from_ts(t_now - 137 * i))}
                       for i in range(8)],
              "ledger_final_lines": int(t_now / 40) % 56}

    experiments = state["experiments"] or [{
        "id": "demo-experiment", "title": "演示：一个正在跑的实验", "approved": True, "approved_at": now.date().isoformat(),
        "expected_final_runs": 45, "audit": {"exists": False, "passed": None},
        "ledger": {kind: {status: 0 for status in LEDGER_STATUSES} for kind in LEDGER_KINDS}}]
    for experiment in experiments:
        expected = experiment["expected_final_runs"] or 30
        done = int(expected * ((t_now % 1200) / 1200))
        experiment["ledger"]["final"].update(success=done, failed=done // 15, interrupted=0)

    state.update({
        "generated_at": iso(now), "stale": False, "demo": True,
        "hub": {"alive": True, "pid": 4242, "tick_seconds": state["hub"]["tick_seconds"] or DEFAULT_TICK_SECONDS,
                "log_tail": [{"time": iso(from_ts(t)), "text": text}
                             for t, text in sorted(entry for entry in logs if entry[0] <= t_now)[-LOG_TAIL_LINES:]]},
        "rules": rules,
        "schedules": state["schedules"] + [loop],
        "events": events[-MAX_EVENTS:],
        "tasks": recent_tasks,
        "decisions": {"open": open_cards,
                      "recent": sorted(answered, key=lambda card: card["answered_at"], reverse=True)
                      [:MAX_RECENT_DECISIONS]},
        "costs": {"day": {"usd": round(7.8 + window_usd, 2), "tasks": 9 + window_n},
                  "week": {"usd": round(39.0 + window_usd, 2), "tasks": 37 + window_n},
                  "month": {"usd": round(123.5 + window_usd, 2), "tasks": 98 + window_n},
                  "alerts": alerts, "running_tasks": running},
        "inbox": [{"file": f"{from_ts(t):%Y%m%d-%H%M%S}-demo{ident}.md", "title": title, "time": iso(from_ts(t))}
                  for t, title, ident in sorted(notes, reverse=True)[:MAX_INBOX]],
        "research": {"briefs": state["research"]["briefs"] + [
            {"file": "demo-world-model.md", "title": "演示：给小镇接一个世界模型", "status": "草稿",
             "created": now.date().isoformat()}]},
        "experiments": experiments,
        "lean": {"approved_statements": state["lean"]["approved_statements"] + ["demo-lemma-monotone",
                                                                                 "demo-lemma-bound"]},
        "skills": state["skills"] if state["skills"]["skills"] else {
            "skills": ["lean-prove", "lit-scan", "research-intake", "run-experiment", "skill-retro"],
            "agents": ["statement-reviewer"], "changelog_entries": 3},
        "remote": remote,
    })
    return state


# ---------- HTTP ----------

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8", ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8", ".woff": "font/woff", ".woff2": "font/woff2",
    ".wasm": "application/wasm", ".glsl": "text/plain; charset=utf-8",
}


def content_type_for(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in CONTENT_TYPES:
        return CONTENT_TYPES[suffix]
    guessed = mimetypes.guess_type(path.name)[0]
    return guessed or "application/octet-stream"


def resolve_static(static_dir: Path, rel: str):
    """把 /static/ 后面的路径对应到 static 目录里的文件；路径穿越、隐藏文件、目录、指到外面的链接一律返回 None。"""
    if not rel or len(rel) > 512:
        return None
    rel = unquote(rel, errors="replace")
    if "\x00" in rel or "\\" in rel:
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") or part.startswith(".") or "secret" in part.lower() for part in parts):
        return None
    try:
        base = static_dir.resolve(strict=True)
        target = base.joinpath(*parts).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if not target.is_relative_to(base) or not target.is_file():
        return None
    return target


def sanitize(value):
    if isinstance(value, dict):
        return {str(key): sanitize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def to_json_bytes(obj) -> bytes:
    try:
        text = json.dumps(obj, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError):
        text = json.dumps(sanitize(obj), ensure_ascii=False, allow_nan=False)
    return text.encode("utf-8", errors="replace")


TOKEN_PLACEHOLDER = b"__TOWN_TOKEN__"
SECURITY_HEADERS = (("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                    ("Content-Security-Policy", "frame-ancestors 'none'"), ("Referrer-Policy", "no-referrer"))
CHAT_ROUTES = {"/api/chat/config": "GET", "/api/chat/conversations": "GET", "/api/chat/conversation": "GET",
               "/api/chat/stream": "GET", "/api/chat/send": "POST", "/api/chat/cancel": "POST",
               # 完整模式（town/chat.py 的 HostedJob、town/fullmode.py）
               "/api/chat/answer": "POST", "/api/chat/followup": "POST", "/api/chat/mode": "POST",
               "/api/chat/terminal": "POST", "/api/chat/terminal/open": "POST", "/api/chat/terminal/input": "POST",
               "/api/chat/terminal/resize": "POST", "/api/chat/terminal/close": "POST", "/api/chat/terminal/stream": "GET",
               "/api/chat/pending": "GET", "/api/chat/inventory": "GET", "/api/chat/consent": "POST",
               "/api/chat/pair/start": "POST", "/api/chat/pair/finish": "POST"}
# 新接口只收 Content-Type: application/json（否则 415），挡住表单式的跨站提交
JSON_ONLY_ROUTES = {"/api/chat/answer", "/api/chat/followup", "/api/chat/mode", "/api/chat/consent", "/api/chat/terminal",
                    "/api/chat/terminal/open", "/api/chat/terminal/input", "/api/chat/terminal/resize", "/api/chat/terminal/close",
                    "/api/chat/pair/start", "/api/chat/pair/finish"}
# 完整模式的开关开着时，不用配对就能用的只有这几个（页面要先知道配没配、能不能配）
PAIR_FREE_ROUTES = {"/api/chat/config", "/api/chat/pair/start", "/api/chat/pair/finish"}
# 带令牌、能答每张确认卡的这张页面：限制脚本和联网的来源（评审 L2）。脚本只允许自己、页面里的内联脚本和
# three.js 的 CDN；联网只允许本服务器自己和 static/sky.js 用的两个 Open-Meteo 地址（天气、城市搜索；
# 只写这两个，别处一律不许连，堵住往别处发数据）。配对 cookie 是 HttpOnly，脚本读不到它。
# （更彻底的做法是把 three.js 下到本地自带、去掉 CDN，见评审 L2；这里先收紧 CSP。）
WEATHER_ORIGINS = ("https://api.open-meteo.com", "https://geocoding-api.open-meteo.com")
INDEX_CSP = ("frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'; "
             "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
             f"connect-src 'self' {' '.join(WEATHER_ORIGINS)}; img-src 'self' data: blob:; "
             "style-src 'self' 'unsafe-inline'; font-src 'self'; worker-src 'self' blob:")
TODO_ROUTES = {"/api/todo": "GET", "/api/todo/reply": "POST", "/api/todo/terminal": "POST",  # 和对话亭一样的三道检查、一样的请求体上限
               "/api/todo/desk": "GET", "/api/todo/desk/act": "POST"}
# 指挥室：读只要令牌（和待办清单一样，本机的文档和进度，不含确认卡）；开 Agent 终端、急停要配对过的浏览器
CONTROL_ROUTES = {"/api/control": "GET", "/api/control/project": "GET", "/api/control/doc": "GET",
                  "/api/control/agent": "POST", "/api/control/halt": "POST"}
DESK_ROUTES = {"/api/todo/desk", "/api/todo/desk/act"}  # 审批台：除了三道检查，开关开着、配对过才给（读详情也要）
# 驾驶引擎的口子（town/autopilot.py，约定见 autopilot/README.md）：读只要三道检查（看板本来就在 /api/state 里）；
# 写——回答红线问题、否决、留话、叫醒、暂停、签授权书——和指挥室的动作同一套门槛：配对过的浏览器、只收 JSON
AUTOPILOT_ROUTES = {"/api/autopilot": "GET", "/api/autopilot/charter": "GET", "/api/autopilot/digest": "GET",
                    "/api/autopilot/answer": "POST", "/api/autopilot/veto": "POST", "/api/autopilot/say": "POST",
                    "/api/autopilot/wake": "POST", "/api/autopilot/pause": "POST", "/api/autopilot/sign": "POST"}


def is_todo_path(path) -> bool:
    return path == "/api/todo" or (isinstance(path, str) and path.startswith("/api/todo/"))


def is_control_path(path) -> bool:
    return path == "/api/control" or (isinstance(path, str) and path.startswith("/api/control/"))


def is_autopilot_path(path) -> bool:
    return path == "/api/autopilot" or (isinstance(path, str) and path.startswith("/api/autopilot/"))


DRAIN_LIMIT = 1024 * 1024      # 太大的请求体最多读掉这么多再回 413，免得连接被直接重置


class TownHandler(BaseHTTPRequestHandler):
    server_version = "AutoAgentTown/1.0"
    sys_version = ""
    timeout = 30
    log_rejected = True  # 在终端里记下被拒绝（403）和出错（5xx）的请求；测试里关掉

    def do_GET(self):
        self._handle(head=False)

    def do_HEAD(self):
        self._handle(head=True)

    def do_POST(self):
        body, problem = self._take_body()  # 先把请求体读掉（有上限），之后不管回什么都不会把连接弄断
        if not self._host_ok():
            self._text(403, "禁止访问：这个服务只接受 127.0.0.1 或 localhost 的请求。")
            return
        path, query = self._split_target()
        if path is not None and path.startswith("/api/chat/"):
            self._chat("POST", path, query, body, problem)
        elif is_todo_path(path):
            self._todo("POST", path, query, body, problem)
        elif is_control_path(path):
            self._control("POST", path, query, body, problem)
        elif is_autopilot_path(path):
            self._autopilot("POST", path, query, body, problem)
        else:
            self._text(405, "只支持 GET。", headers={"Allow": "GET, HEAD"})

    def _not_allowed(self):
        if not self._host_ok():
            self._text(403, "禁止访问：这个服务只接受 127.0.0.1 或 localhost 的请求。")
            return
        path, query = self._split_target()
        if path is not None and path.startswith("/api/chat/"):
            self._chat(self.command, path, query)
        elif is_todo_path(path):
            self._todo(self.command, path, query)
        elif is_autopilot_path(path):
            self._autopilot(self.command, path, query)
        else:
            self._text(405, "只支持 GET。", headers={"Allow": "GET, HEAD"})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _not_allowed

    def _host_ok(self) -> bool:
        """防 DNS 重绑定：Host 头只能是 127.0.0.1:<端口> 或 localhost:<端口>。"""
        values = self.headers.get_all("Host") or []
        if len(values) != 1:
            return False
        port = self.server.server_address[1]
        return values[0].strip().lower() in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _split_target(self):
        target = self.path
        if not target.startswith("/"):
            return None, ""
        path, _, query = target.split("#", 1)[0].partition("?")
        return path, query

    # ----- 对话亭 -----

    def _chat_allowed(self) -> bool:
        """对话亭的三道检查：X-Town-Token 等于这次启动的令牌；Origin（有的话）是本服务器自己；
        Sec-Fetch-Site（有的话）是 same-origin。任何一道不过都是 403。"""
        tokens = self.headers.get_all("X-Town-Token") or []
        expected = self.server.token.encode("ascii")
        if len(tokens) != 1 or not hmac.compare_digest(tokens[0].strip().encode("latin-1", "replace"), expected):
            return False
        origins = self.headers.get_all("Origin") or []
        if len(origins) > 1:
            return False
        if origins:
            port = self.server.server_address[1]
            if origins[0].strip().lower() not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return False
        sites = self.headers.get_all("Sec-Fetch-Site") or []
        if len(sites) > 1 or (sites and sites[0].strip().lower() != "same-origin"):
            return False
        return True

    def _take_body(self):
        """读 POST 体：返回 (字节, 问题)。问题是 None、chunked、no_length、too_big 或 short。"""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return b"", "chunked"
        length_text = (self.headers.get("Content-Length") or "").strip()
        if not length_text.isdigit():
            return b"", "no_length"
        length = int(length_text)
        if length > MAX_CHAT_BODY:
            self.close_connection = True
            remaining = min(length, DRAIN_LIMIT)
            try:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass
            return b"", "too_big"
        try:
            data = self.rfile.read(length) if length else b""
        except OSError:
            return b"", "short"
        return data, (None if len(data) == length else "short")

    def _browser_headers(self, method) -> bool:
        """配对相关和要配对的接口：必须带 Sec-Fetch-Site（POST 还要带 Origin）。浏览器的 fetch 都会带；
        命令行程序能伪造，但伪造了也拿不到配对 cookie——真正的门槛是 cookie。"""
        sites = self.headers.get_all("Sec-Fetch-Site") or []
        if len(sites) != 1 or sites[0].strip().lower() != "same-origin":
            return False
        if method == "POST" and len(self.headers.get_all("Origin") or []) != 1:
            return False
        return True

    def _paired(self, manager) -> bool:
        value = town_fullmode.cookie_value(self.headers.get_all("Cookie"))
        return value is not None and manager.pairs.check(value)

    def _chat_error(self, exc) -> None:
        body = {"error": exc.message}
        if exc.code:
            body["code"] = exc.code
            body.update({k: v for k, v in (exc.extra or {}).items() if k not in ("error", "code")})
        self._json(exc.status, body)

    def _chat(self, method, path, query, body=b"", problem=None) -> None:
        if not self._chat_allowed():
            self._json(403, {"error": "禁止访问：对话亭只接受小镇自己的页面发来、带正确令牌的请求。"})
            return
        expected = CHAT_ROUTES.get(path)
        if expected is None:
            self._json(404, {"error": "没有这个接口。"})
            return
        if method != expected:
            self._json(405, {"error": f"这个接口只支持 {expected}。"}, {"Allow": expected})
            return
        manager = self.server.chat
        if manager is None:
            self._json(503, {"error": "对话亭没有启用。"})
            return
        guarded = manager.full_switch()
        if guarded or path in JSON_ONLY_ROUTES:
            # 评审 A1：页面令牌本机任何程序都读得到（GET / 不要令牌就给），完整模式的房间里你允许过的程序也读得到；
            # 控制接口和读对话的接口另要一个房间拿不到的浏览器凭据（配对 cookie）
            if path not in PAIR_FREE_ROUTES and not (self._browser_headers(method) and self._paired(manager)):
                self._json(403, {"error": "这个浏览器还没和小镇配对（或者配对过期了）：在对话亭里点“配对”再试。",
                                 "code": "need_pairing"})
                return
            if path in ("/api/chat/pair/start", "/api/chat/pair/finish") and not self._browser_headers(method):
                self._json(403, {"error": "配对只接受浏览器里小镇自己的页面发来的请求。", "code": "browser_only"})
                return
        params = parse_qs(query)

        def arg(name):
            values = params.get(name)
            return values[-1] if values else None

        try:
            if path == "/api/chat/config":
                view = manager.config_view()
                if "full" in view:
                    view["full"]["paired"] = self._paired(manager)
                self._json(200, view)
            elif path == "/api/chat/conversations":
                self._json(200, manager.conversations(arg("room")))
            elif path == "/api/chat/conversation":
                self._json(200, manager.conversation(arg("id")))
            elif path == "/api/chat/terminal/stream":
                self._term_stream(manager, arg("id"), arg("after"))
            elif path == "/api/chat/stream":
                self._chat_stream(manager, arg("job"), arg("after"))
            elif path == "/api/chat/pending":
                self._json(200, manager.pending_view())
            elif path == "/api/chat/inventory":
                self._json(200, manager.inventory_view(arg("room")))
            else:
                ok, payload = self._payload(body, problem)
                if not ok:
                    return
                if (guarded or path in JSON_ONLY_ROUTES) and not self._json_content():
                    self._json(415, {"error": "请求体要用 Content-Type: application/json 发。", "code": "json_only"})
                    return
                self._chat_post(manager, path, payload)
        except town_chat.ChatError as exc:
            self._chat_error(exc)
        except Exception as exc:  # 绝不把堆栈给网页；日志只记异常类型（repr 里可能带着消息原文）
            warn(f"对话亭出错：{type(exc).__name__}")
            self._json(500, {"error": "对话亭出错了。"})

    def _json_content(self) -> bool:
        values = self.headers.get_all("Content-Type") or []
        return len(values) == 1 and values[0].split(";")[0].strip().lower() == "application/json"

    def _chat_post(self, manager, path, payload) -> None:
        if path == "/api/chat/send":
            self._json(200, manager.send(payload))
        elif path == "/api/chat/cancel":
            self._json(200, manager.cancel(payload))
        elif path == "/api/chat/answer":
            self._json(200, manager.answer(payload))
        elif path == "/api/chat/followup":
            self._json(200, manager.followup(payload))
        elif path == "/api/chat/mode":
            self._json(200, manager.set_mode(payload))
        elif path == "/api/chat/terminal":
            self._json(200, manager.open_terminal(payload))
        elif path == "/api/chat/terminal/open":
            self._json(200, manager.term_open(payload))
        elif path == "/api/chat/terminal/input":
            self._json(200, manager.term_input(payload))
        elif path == "/api/chat/terminal/resize":
            self._json(200, manager.term_resize(payload))
        elif path == "/api/chat/terminal/close":
            self._json(200, manager.term_close(payload))
        elif path == "/api/chat/consent":
            self._json(200, manager.record_consent(payload))
        elif path == "/api/chat/pair/start":
            if not manager.full_switch():
                raise town_chat.ChatError(404, "完整模式没开，不用配对", "no_pairing")
            result = manager.pairs.start()
            if not result.get("ok"):
                raise town_chat.ChatError(429 if result.get("code") == "locked" else 503, result.get("error"),
                                          result.get("code"))
            self._json(200, {"ok": True, "expires_in": result.get("expires_in")})
        elif path == "/api/chat/pair/finish":
            if not manager.full_switch():
                raise town_chat.ChatError(404, "完整模式没开，不用配对", "no_pairing")
            code = payload.get("code") if isinstance(payload, dict) else None
            secret, problem = manager.pairs.finish(code)
            if secret is None:
                raise town_chat.ChatError(problem[0], problem[2], problem[1])
            cookie = (f"{town_fullmode.PAIR_COOKIE}={secret}; Path=/; HttpOnly; SameSite=Strict; "
                      f"Max-Age={town_fullmode.PAIR_MAX_AGE_S}")
            self._json(200, {"ok": True}, {"Set-Cookie": cookie})

    def _payload(self, body, problem):
        """POST 体（对话亭和待办共用）：返回 (是否成功, JSON)。不成功时已经回了 411、413 或 400。"""
        if problem is not None:
            code, message = {"chunked": (411, "请用 Content-Length 发请求体，不支持分块。"),
                             "no_length": (411, "缺少 Content-Length。"),
                             "too_big": (413, f"请求体太大了（最多 {MAX_CHAT_BODY // 1024} KB）。"),
                             "short": (400, "请求体没有收全。")}[problem]
            self._json(code, {"error": message})
            return False, None
        try:
            return True, json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._json(400, {"error": "请求体不是合法的 JSON。"})
            return False, None

    # ----- 待办 -----

    def _todo(self, method, path, query, body=b"", problem=None) -> None:
        """/api/todo 和 /api/todo/reply：令牌、Origin、Sec-Fetch-Site 三道检查和对话亭一样，POST 体上限也一样。
        完整模式的代码开关开着时，回复另要配对过的浏览器（评审 A1：房间里的程序不能用你的名义回复待办）。"""
        if not self._chat_allowed():
            self._json(403, {"error": "禁止访问：待办只接受小镇自己的页面发来、带正确令牌的请求。"})
            return
        manager = self.server.chat
        if (method == "POST" and path in ("/api/todo/reply", "/api/todo/terminal") and manager is not None and manager.full_switch()
                and not (self._browser_headers(method) and self._paired(manager))):
            self._json(403, {"error": "这个浏览器还没和小镇配对：在对话亭里点“配对”再回复。", "code": "need_pairing"})
            return
        if path in DESK_ROUTES:
            # 只认配对 cookie 这一种人的凭据：完整模式的开关关着（连配对都没有）时整个不开，绝不退回只看令牌
            reason = manager.full_reason() if manager is not None else "对话亭没有启用"
            if reason:
                self._json(403, {"error": f"审批台开不了：{reason}", "code": "desk_off"})
                return
            if not (self._browser_headers(method) and self._paired(manager)):
                self._json(403, {"error": "这个浏览器还没和小镇配对：先配对，再用审批台。", "code": "need_pairing"})
                return
            if method == "POST" and not self._json_content():
                self._json(415, {"error": "请求体要用 Content-Type: application/json 发。", "code": "json_only"})
                return
        expected = TODO_ROUTES.get(path)
        if expected is None:
            self._json(404, {"error": "没有这个接口。"})
            return
        if method != expected:
            self._json(405, {"error": f"这个接口只支持 {expected}。"}, {"Allow": expected})
            return
        town = self.server.town
        try:
            if path == "/api/todo":
                # 评审 L1、e2e 问题 6：开着完整模式、这个浏览器没配对时，不给"对话亭在等你确认"的详情（标题里有命令、job/ask 编号）
                paired = manager is None or not manager.full_switch() or (self._browser_headers(method) and self._paired(manager))
                view = town.todo_view(include_asks=paired)
                reason = manager.full_reason() if manager is not None else "对话亭没有启用"
                view["desk"] = {"enabled": not reason and manager is not None and self._browser_headers(method) and self._paired(manager),
                                "reason": reason or None}
                self._json(200, view)
                return
            if path == "/api/todo/desk":
                self._json(200, town.desk_view((parse_qs(query).get("key") or [None])[-1]))
                return
            ok, payload = self._payload(body, problem)
            if ok:
                handler = {"/api/todo/terminal": town.todo_terminal, "/api/todo/desk/act": town.desk_act}.get(path, town.todo_reply)
                self._json(200, handler(payload))
        except town_chat.ChatError as exc:
            self._chat_error(exc)
        except Exception as exc:  # 绝不把堆栈给网页；日志只记异常类型
            warn(f"待办出错：{type(exc).__name__}")
            self._json(500, {"error": "待办出错了。"})

    # ----- 指挥室 -----

    def _control(self, method, path, query, body=b"", problem=None) -> None:
        if not self._chat_allowed():
            self._json(403, {"error": "禁止访问：指挥室只接受小镇自己的页面发来、带正确令牌的请求。"})
            return
        expected = CONTROL_ROUTES.get(path)
        if expected is None:
            self._json(404, {"error": "没有这个接口。"})
            return
        if method != expected:
            self._json(405, {"error": f"这个接口只支持 {expected}。"}, {"Allow": expected})
            return
        manager, town = self.server.chat, self.server.town
        if method == "POST":
            # 和审批台一样只认配对 cookie：完整模式的开关关着（连配对都没有）时整个不开，绝不退回只看令牌
            reason = manager.full_reason() if manager is not None else "对话亭没有启用"
            if reason:
                self._json(403, {"error": f"开不了：{reason}", "code": "control_off"})
                return
            if not (self._browser_headers(method) and self._paired(manager)):
                self._json(403, {"error": "这个浏览器还没和小镇配对：先配对。", "code": "need_pairing"})
                return
            if not self._json_content():
                self._json(415, {"error": "请求体要用 Content-Type: application/json 发。", "code": "json_only"})
                return
        params = parse_qs(query)

        def arg(name):
            values = params.get(name)
            return values[-1] if values else None

        try:
            if path == "/api/control":
                self._json(200, town.control.overview())
            elif path == "/api/control/project":
                self._json(200, town.control.project(arg("key")))
            elif path == "/api/control/doc":
                self._json(200, town.control.doc(arg("key"), arg("name")))
            else:
                ok, payload = self._payload(body, problem)
                if ok:
                    self._json(200, (town.control.open_agent if path == "/api/control/agent" else town.control.halt)(payload))
        except town_chat.ChatError as exc:
            self._chat_error(exc)
        except Exception as exc:  # 绝不把堆栈给网页；日志只记异常类型
            warn(f"指挥室出错：{type(exc).__name__}: {exc}")
            self._json(500, {"error": "指挥室出错了。"})

    # ----- 驾驶引擎 -----

    def _autopilot(self, method, path, query, body=b"", problem=None) -> None:
        if not self._chat_allowed():
            self._json(403, {"error": "禁止访问：这个接口只接受小镇自己的页面发来、带正确令牌的请求。"})
            return
        expected = AUTOPILOT_ROUTES.get(path)
        if expected is None:
            self._json(404, {"error": "没有这个接口。"})
            return
        if method != expected:
            self._json(405, {"error": f"这个接口只支持 {expected}。"}, {"Allow": expected})
            return
        manager, pilot = self.server.chat, self.server.town.autopilot
        if method == "POST":
            # 回答红线问题、签授权书都是你本人的事：只认配对 cookie，完整模式的开关关着（连配对都没有）时整个不开，绝不退回只看令牌
            reason = manager.full_reason() if manager is not None else "对话亭没有启用"
            if reason:
                self._json(403, {"error": f"开不了：{reason}", "code": "autopilot_off"})
                return
            if not (self._browser_headers(method) and self._paired(manager)):
                self._json(403, {"error": "这个浏览器还没和小镇配对：先配对。", "code": "need_pairing"})
                return
            if not self._json_content():
                self._json(415, {"error": "请求体要用 Content-Type: application/json 发。", "code": "json_only"})
                return
        params = parse_qs(query)

        def arg(name):
            values = params.get(name)
            return values[-1] if values else None

        try:
            if path == "/api/autopilot":
                self._json(200, pilot.overview())
            elif path == "/api/autopilot/charter":
                self._json(200, pilot.charter_view(arg("key")))
            elif path == "/api/autopilot/digest":
                self._json(200, pilot.digest_view(arg("date")))
            else:
                ok, payload = self._payload(body, problem)
                if ok:
                    action = getattr(pilot, path.rsplit("/", 1)[1])  # answer、veto、say、wake、pause、sign（路径在上面的表里才到得了这里）
                    self._json(200, action(payload))
        except town_chat.ChatError as exc:
            self._chat_error(exc)
        except Exception as exc:  # 绝不把堆栈给网页；日志只记异常类型
            warn(f"驾驶引擎的接口出错：{type(exc).__name__}")
            self._json(500, {"error": "驾驶引擎的接口出错了。"})

    def _term_stream(self, manager, term_id, after_text) -> None:
        """嵌入终端的输出：每条 data 是 {"b": base64, "o": 位置}；claude 退出时发 {"exit": 退出码} 然后关闭。"""
        term = manager.term(term_id)
        if not str(after_text or "0").isdigit():
            raise town_chat.ChatError(400, "after 要是非负整数")
        after = int(after_text or 0)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            while True:
                data, after, exited, code = term.read_after(after, SSE_PING_S)
                if data:
                    event = {"b": base64.b64encode(data).decode("ascii"), "o": after}
                elif exited:
                    event = {"exit": code, "o": after}
                else:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self.wfile.write(b"data: " + json.dumps(event).encode("utf-8") + b"\n\n")
                self.wfile.flush()
                if exited:
                    break
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass  # 浏览器断开了：前端带着 after 重新连

    def _chat_stream(self, manager, job_id, after_text) -> None:
        """text/event-stream：每条 "data: <json>\\n\\n"，json 带递增的 seq；after 用来断线续传；作业结束（end）后关闭。"""
        job = manager.job(job_id)
        after = 0
        if after_text not in (None, ""):
            if not str(after_text).isdigit():
                raise town_chat.ChatError(400, "after 要是非负整数")
            after = min(int(after_text), 10 ** 9)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            while True:
                events, done = job.events_after(after, SSE_PING_S)
                if events:
                    after = events[-1]["seq"]
                    self.wfile.write(b"".join(b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8")
                                              + b"\n\n" for event in events))
                    self.wfile.flush()
                    continue
                if done:
                    break
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass  # 浏览器断开了：前端会带着 after 重新连

    def _json(self, code: int, obj, headers=None) -> None:
        self._send(code, to_json_bytes(obj), "application/json; charset=utf-8", False,
                   {"Cache-Control": "no-store", **(headers or {})})

    # ----- 只读页面和数据 -----

    def _handle(self, head: bool) -> None:
        if not self._host_ok():
            self._text(403, "禁止访问：这个服务只接受 127.0.0.1 或 localhost 的请求。", head)
            return
        path, query = self._split_target()
        if path is None:
            self._text(404, "没有这个页面。", head)
            return
        if path.startswith("/api/chat/"):
            self._chat("HEAD" if head else "GET", path, query)
            return
        if is_todo_path(path):
            self._todo("HEAD" if head else "GET", path, query)
            return
        if is_control_path(path):
            self._control("HEAD" if head else "GET", path, query)
            return
        if is_autopilot_path(path):
            self._autopilot("HEAD" if head else "GET", path, query)
            return
        if path == "/api/state":
            demo = (parse_qs(query).get("demo") or [""])[-1].strip().lower() in ("1", "true", "yes", "on")
            try:
                state = self.server.town.snapshot(demo=demo)
            except Exception as exc:  # 绝不 500
                warn(f"/api/state 出错：{exc!r}")
                state = empty_state(datetime.datetime.now(), disabled_remote(None))
            self._send(200, to_json_bytes(state), "application/json; charset=utf-8", head,
                       {"Cache-Control": "no-store"})
        elif path == "/api/health":
            self._send(200, b'{"ok": true}', "application/json; charset=utf-8", head, {"Cache-Control": "no-store"})
        elif path == "/":
            self._static("index.html", head, inject_token=True)
        elif path.startswith("/static/"):
            self._static(path[len("/static/"):], head)
        else:
            self._text(404, "没有这个页面。", head)

    def _static(self, rel: str, head: bool, inject_token: bool = False) -> None:
        target = resolve_static(self.server.static_dir, rel)
        if target is None:
            message = "页面还没准备好：缺少 town/static/index.html。" if rel == "index.html" else "没有这个文件。"
            self._text(404, message, head)
            return
        try:
            body = target.read_bytes()
        except OSError:
            self._text(404, "没有这个文件。", head)
            return
        cache = "no-cache"
        extra = {}
        if inject_token:  # 只有 "/" 换令牌（<meta name="town-token" content="__TOWN_TOKEN__">）；带令牌的页面不许缓存
            body = body.replace(TOKEN_PLACEHOLDER, self.server.token.encode("ascii"))
            cache = "no-store"
            # 带令牌、能答确认的页面：不许被别的窗口拿到引用，不许改 base、提交表单、嵌插件（脚本来源不限：three.js 走 CDN）
            extra = {"Cross-Origin-Opener-Policy": "same-origin", "Content-Security-Policy": INDEX_CSP}
        self._send(200, body, content_type_for(target), head, {"Cache-Control": cache, **extra})

    def _text(self, code: int, message: str, head: bool = False, headers=None) -> None:
        self._send(code, (message + "\n").encode("utf-8"), "text/plain; charset=utf-8", head,
                   {"Cache-Control": "no-store", **(headers or {})})

    def _security_headers(self, skip=()) -> None:
        """所有响应都带：不许被别的页面嵌进 iframe（防点击劫持、键盘劫持），不带 Referer 出去，不猜内容类型。"""
        for key, value in SECURITY_HEADERS:
            if key not in skip:
                self.send_header(key, value)

    def _send(self, code: int, body: bytes, content_type: str, head: bool = False, headers=None) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self._security_headers(skip=tuple(headers or {}))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if not head:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_request(self, code="-", size="-"):
        try:
            status = int(code)
        except (TypeError, ValueError):
            status = 0
        if self.log_rejected and (status == 403 or status >= 500):  # 正常请求不刷屏，只记被拒绝的和出错的
            super().log_request(code, size)


class TownServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, town: Town, static_dir: Path, chat=None):
        self.town = town
        self.static_dir = Path(static_dir)
        self.chat = chat
        # 每次启动随机生成；只在返回 "/" 时写进页面。用十六进制：base64 的令牌偶尔含 "__"，会被页面当成没替换的占位符
        self.token = secrets.token_hex(32)
        super().__init__(("127.0.0.1", port), TownHandler)  # 只监听本机

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # 不做反向域名解析，启动更快
        self.server_name, self.server_port = self.server_address[:2]

    def server_close(self):
        if self.chat is not None:
            self.chat.shutdown()  # 杀掉还在跑的对话作业（整个进程组）
        self.town.stop()
        super().server_close()


def create_server(root=None, port: int = 8765, config=None, static_dir=None, chat_state_dir=None,
                  chat_options=None, desk_options=None, **town_options) -> TownServer:
    """建好服务器（已经开始监听，还没开始处理请求），并启动远程轮询。调用方负责 serve_forever 和 server_close。
    chat_state_dir：对话记录目录，默认 town/state/chats；chat_options、desk_options：传给 ChatManager、Desk 的额外参数（测试用）。"""
    config = config if isinstance(config, dict) else load_config()
    root = Path(root or os.environ.get("TOWN_ROOT") or DEFAULT_ROOT).expanduser().resolve()
    town = Town(root, config, **town_options)
    chat_config = config.get("chat") if isinstance(config.get("chat"), dict) else {}
    # local_tz：待办回复的【记录用】时间（PST/PDT 和北京）跟项目群岛用同一个时区
    options = {"local_tz": town.portfolio.local_tz, **(chat_options or {})}
    chat = town_chat.ChatManager(chat_state_dir or TOWN_DIR / "state" / "chats", town.portfolio.chat_rooms,
                                 chat_config, project_root=root, now_fn=town.now_fn,
                                 warn=lambda message: warn(message), **options)
    town.chat = chat
    town.desk = town_desk.Desk(root, chat=chat, state_dir=chat.state_root / "desk", now_fn=town.now_fn,
                               launchctl_cmd=town_options.get("launchctl_cmd"), **(desk_options or {}))
    town.autopilot.chat = chat  # 签授权书时伪终端的环境；每个动作记进 town/state/autopilot/log.jsonl
    town.autopilot.state_dir = chat.state_root / "autopilot"
    server = TownServer(port, town, Path(static_dir) if static_dir else STATIC_DIR, chat)
    chat.town_port = server.server_address[1]  # 完整模式的 hook 拦住调用小镇自己接口的命令
    town.start()
    return server


def _interrupt(signum, frame):
    raise KeyboardInterrupt


STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)  # 加上默认就会抛 KeyboardInterrupt 的 SIGINT


def install_stop_handlers() -> None:
    """SIGTERM、SIGHUP（关掉运行服务器的终端）、SIGQUIT 都按 Ctrl-C 处理：走正常退出，清理对话作业的进程组。
    服务器被 kill -9 时来不及清理，由每个作业的看门进程（chat_guard.py）读到生命线断开后自己停掉 claude。"""
    for sig in STOP_SIGNALS:
        signal.signal(sig, _interrupt)


def ignore_stop_signals() -> None:
    """清理期间不再被信号打断（清理有时限：对话作业最多等 5 秒）。"""
    for sig in STOP_SIGNALS + (signal.SIGINT,):
        signal.signal(sig, signal.SIG_IGN)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Auto-Agent 小镇后端：只读地展示自动化中台的状态")
    parser.add_argument("--port", type=int, default=None, help="端口，默认读 town/config.json（没有时 8765）；0 表示让系统挑一个空闲端口")
    parser.add_argument("--root", default=None, help="项目根目录，默认是 town/ 的上一级；也可以用环境变量 TOWN_ROOT")
    args = parser.parse_args(argv)
    config = load_config()
    port = args.port if args.port is not None else config.get("port", 8765)
    if not 0 <= port <= 65535:
        parser.error("端口要在 0 到 65535 之间")
    root = Path(args.root or os.environ.get("TOWN_ROOT") or DEFAULT_ROOT).expanduser().resolve()
    if not root.is_dir():
        print(f"项目目录不存在：{root}", file=sys.stderr)
        return 2
    try:
        server = create_server(root=root, port=port, config=config)
    except OSError as exc:
        print(f"启动失败：端口 {port} 用不了（{exc.strerror or exc}）", file=sys.stderr)
        return 1
    install_stop_handlers()
    remote = server.town.remote
    remote_note = (f"每 {remote.interval:g} 秒查一次远程服务器 {remote.host}" if remote is not None
                   else "远程轮询已关闭")
    chat_bin = server.chat.claude_bin() if server.chat is not None else None
    chat_note = (f"对话亭用 {chat_bin}，记录存在 {server.chat.store.base}" if chat_bin
                 else "对话亭找不到 claude 命令，先不能用")
    print(f"Auto-Agent 小镇：http://127.0.0.1:{server.server_address[1]}/", flush=True)
    print(f"项目目录：{root}；{remote_note}；{chat_note}。按 Ctrl-C 停止。", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        ignore_stop_signals()
        server.server_close()
        try:
            print("小镇服务器已停止", flush=True)
        except OSError:
            pass  # 终端已经关了（SIGHUP）
    return 0


if __name__ == "__main__":
    sys.exit(main())
