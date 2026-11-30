"""portfolio 巡检的共用代码：白名单读取、输出清洗、原子写入和几种只读解析。只用 Python 标准库。

安全边界（第 1 阶段起和 probe.json 一起冻结）：
- 能读什么只由 probe.json 决定（Guard）。路径里任何一段含 deny_names 的一律不读，符号链接按真实位置判断。
- 只往 probe.json 的 write_root（必须在 portfolio/ 里，默认 portfolio/state/）写（StateStore），写入一律先写临时文件再改名。
- 没有任何网络和 ssh 代码；中台数据库只用 SQLite 的只读模式打开。
- 输出前清洗 IP、user@host、webhook、Claude 网页链接和常见的密钥写法。
"""

import contextlib
import datetime
import fcntl
import fnmatch
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import urllib.parse
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

VERSION = "1"
CLASSES = ("E-A", "E-R", "E-X", "E-U")
RESOLVED_PREFIXES = ("已定",)                    # 设计 §3.1：以"已定"开头的算已定
DONE_LIKE_PREFIXES = ("已做完", "已完成", "已执行")  # 不算已定，但单独标出来
NOTES_COMPETITION_FIELDS = ("prelim_deadline", "finals_start", "finals_deadline", "results", "registered",
                            "submissions_used", "submissions_max", "submission_window")


class NotAllowed(Exception):
    """路径不在白名单里，或者名字里有禁读字样。"""


class TooLarge(Exception):
    """文件超过 probe.json 的大小上限。"""


class ParseError(Exception):
    """文件能读，但格式和预期不一样。"""


class ProbeError(Exception):
    """probe.json 缺失或写错。"""


class Busy(Exception):
    """另一个进程正拿着锁。"""


# ---------- 时间 ----------

def now_local() -> datetime.datetime:
    return datetime.datetime.now().replace(microsecond=0)


def iso(dt):
    return dt.replace(microsecond=0).isoformat(timespec="seconds") if dt else None


def from_ts(ts: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(ts).replace(microsecond=0)


def to_local(value):
    """ISO 字符串转成本机本地时间（不带时区）：带时区的先换算，不带时区的当作本机时间，只有日期的取当天 0 点。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime.datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.datetime.fromisoformat(text)
        except ValueError:
            try:
                dt = datetime.datetime.combine(datetime.date.fromisoformat(text[:10]), datetime.time())
            except ValueError:
                return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt.replace(microsecond=0)


def hours_between(later, earlier):
    if later is None or earlier is None:
        return None
    return round((later - earlier).total_seconds() / 3600, 1)


_FIXED_OFFSETS = {"Asia/Shanghai": 8, "Asia/Hong_Kong": 8, "UTC": 0}


def wall_to_local(dt: datetime.datetime, zone: str) -> datetime.datetime:
    """把某个时区的墙上时间换成本机时间。"""
    tz = None
    if ZoneInfo is not None:
        try:
            tz = ZoneInfo(zone)
        except Exception:  # noqa: BLE001 时区库不可用时退回固定偏移
            tz = None
    if tz is None:
        if zone not in _FIXED_OFFSETS:
            return dt
        tz = datetime.timezone(datetime.timedelta(hours=_FIXED_OFFSETS[zone]))
    return dt.replace(tzinfo=tz).astimezone().replace(tzinfo=None)


# ---------- 清洗 ----------

_STOP = r"""\s"'<>()（）\[\]【】，。；、"""
_CLAUDE = re.compile(r"(?i)(?:https?://)?(?:[\w-]+\.)*claude\.ai(/[^" + _STOP + r"]*)?")
_URL = re.compile(r"(?i)\b(?:https?|wss?)://[^" + _STOP + r"]+")
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*")
_SECRET_LIT = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b")
_SECRET_KV = re.compile(r"(?i)\b(api[_-]?key|access[_-]?key|secret|token|password|passwd|signature)(\s*[=:：＝]\s*)([^\s,;，；]+)")
# 中文的键（"密码：xxx"）：中文字之间没有词边界，单独写
_SECRET_KV_ZH = re.compile(r"(密码|口令|令牌|密钥|秘钥)(\s*[=:：＝]\s*)([^\s,;，；。）)]+)")
# 不带 http(s):// 的 webhook 地址（"open.feishu.cn/open-apis/bot/v2/hook/…"、"hooks.slack.com/services/…"）
_BARE_URL = re.compile(r"(?i)(?<![\w.@/-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?/[^" + _STOP + r"]*")
# 单独出现的 22 位 artifact 编号（Claude 网页版的那种：大小写字母和数字混着）
_ARTIFACT_ID = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9]{22}(?![A-Za-z0-9_-])")
# 带"IP、地址、服务器、主机、叫"这类上下文的半截 IP（"服务器（文档里叫 60.171）"）
_HALF_IP = re.compile(r"(IP|ip|Ip|地址|服务器|主机|机器|叫做|叫)(\s*[:：（(]?\s*)((?:\d{1,3}\.){1,2}\d{1,3})(?![\d.])")
_USERHOST = re.compile(r"(?<![\w.+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")
_IPV6_FULL = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{1,4}:){5,7}[0-9A-Fa-f]{1,4}(?![0-9A-Fa-f:])")
_IPV6_SHORT = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{1,4}:){1,6}:(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,5})?(?![0-9A-Fa-f:])")
_HOOK_WORDS = ("hook", "feishu", "larksuite", "lark", "slack.com", "discord", "token=", "key=", "secret", "sign=")


def _claude_repl(match):
    return "<Claude 网页链接已隐去>" if match.group(1) and len(match.group(1)) > 1 else "Claude 网页"


def _url_repl(match):
    url = match.group(0)
    return "<webhook 已隐去>" if any(word in url.lower() for word in _HOOK_WORDS) else url


def _bare_url_repl(match):
    text = match.group(0).lower()
    return "<webhook 已隐去>" if any(word in text for word in ("hook", "open-apis/bot")) else match.group(0)


def _artifact_repl(match):
    token = match.group(0)
    if re.search(r"[A-Z]", token) and re.search(r"[a-z]", token) and re.search(r"\d", token):
        return "<编号已隐去>"
    return token


def _half_ip_repl(match):
    parts = match.group(3).split(".")
    if all(int(x) <= 255 for x in parts) and any(len(x) >= 2 for x in parts):
        return match.group(1) + match.group(2) + "<IP>"
    return match.group(0)


def sanitize_text(text, limit: int = 2000):
    """去掉不该出现在输出里的东西。宁可多遮，不可漏。"""
    if not isinstance(text, str):
        return text
    text = _CLAUDE.sub(_claude_repl, text)
    text = _URL.sub(_url_repl, text)
    text = _BARE_URL.sub(_bare_url_repl, text)
    text = _BEARER.sub("<密钥已隐去>", text)
    text = _SECRET_LIT.sub("<密钥已隐去>", text)
    text = _SECRET_KV.sub(lambda m: m.group(1) + m.group(2) + "<已隐去>", text)
    text = _SECRET_KV_ZH.sub(lambda m: m.group(1) + m.group(2) + "<已隐去>", text)
    text = _ARTIFACT_ID.sub(_artifact_repl, text)
    text = _USERHOST.sub("<用户@主机>", text)
    text = _IPV4.sub("<IP>", text)
    text = _HALF_IP.sub(_half_ip_repl, text)
    text = _IPV6_FULL.sub("<IP>", text)
    text = _IPV6_SHORT.sub("<IP>", text)
    if limit and len(text) > limit:
        text = text[:limit - 1] + "…"
    return text


def sanitize(value, limit: int = 2000):
    """递归清洗 JSON 结构里的每个字符串（键名是我们自己起的，不动）。"""
    if isinstance(value, str):
        return sanitize_text(value, limit)
    if isinstance(value, dict):
        return {key: sanitize(item, limit) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(item, limit) for item in value]
    return value


def short_path(path) -> str:
    """显示用：把家目录写成 ~。"""
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


# ---------- probe.json 和白名单 ----------

def load_probe(path: Path) -> dict:
    try:
        probe = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProbeError("没有 probe.json") from exc
    except (OSError, ValueError) as exc:
        raise ProbeError(f"probe.json 读不了：{exc}") from exc
    if not isinstance(probe, dict) or probe.get("version") != 1:
        raise ProbeError("probe.json 的 version 不是 1")
    for key in ("local_roots", "deny_names"):
        if not isinstance(probe.get(key), list) or not all(isinstance(x, str) and x for x in probe[key]):
            raise ProbeError(f"probe.json 的 {key} 必须是非空字符串列表")
    for key in ("auto_agent_reads", "portfolio_reads", "local_mtime_only"):
        if key in probe and (not isinstance(probe[key], list) or not all(isinstance(x, str) and x for x in probe[key])):
            raise ProbeError(f"probe.json 的 {key} 必须是字符串列表")
    for pattern in probe.get("auto_agent_reads", []) + probe.get("portfolio_reads", []):
        if pattern.startswith("/") or ".." in pattern.split("/") or "**" in pattern:
            raise ProbeError(f"白名单写法不对：{pattern}（只能写相对路径，不能用 .. 和 **）")
    return probe


def is_under(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def _until_wildcard(parts):
    """glob 模式里第一个带通配符的段之前的部分。"""
    for part in parts:
        if any(ch in part for ch in "*?["):
            return
        yield part


def _match_rel(rel: Path, pattern: str) -> bool:
    """逐段匹配：* 不跨目录。"""
    parts = pattern.split("/")
    return len(parts) == len(rel.parts) and all(fnmatch.fnmatchcase(a, b) for a, b in zip(rel.parts, parts))


class Guard:
    """所有读文件、看修改时间、开数据库的操作都要经过这里。"""

    def __init__(self, probe: dict, aa_root, home=None):
        self.home = Path(home) if home else Path.home()
        self.aa_root = Path(aa_root).resolve()
        self.portfolio = (self.aa_root / "portfolio").resolve()
        self.state_dir = (self.aa_root / probe.get("write_root", "portfolio/state")).resolve()
        if not is_under(self.state_dir, self.portfolio) or self.state_dir == self.portfolio:
            raise ProbeError("write_root 必须是 portfolio/ 下面的子目录")
        self.deny = [d.lower() for d in probe.get("deny_names", []) if d]
        self.roots = [self.expand(r).resolve() for r in probe.get("local_roots", [])]
        self.mtime_roots = [self.expand(r).resolve() for r in probe.get("local_mtime_only", [])]
        self.aa_patterns = list(probe.get("auto_agent_reads", []))
        self.pf_patterns = list(probe.get("portfolio_reads", []))
        desktop = probe.get("desktop_tasks") or {}
        self.desktop_globs = [str(self.expand(g)) for g in desktop.get("globs", [])]
        self.desktop_fields = list(desktop.get("fields", []))
        self.skip_dirs = set(probe.get("skip_dirs", []))
        limits = probe.get("limits") or {}
        self.max_bytes = int(float(limits.get("max_file_mb", 4)) * 1024 * 1024)
        self.max_walk_files = int(limits.get("max_walk_files", 4000))
        self.max_walk_depth = int(limits.get("max_walk_depth", 6))
        self.disk_path = self.expand((probe.get("disk") or {}).get("path", "~"))

    def expand(self, path) -> Path:
        text = str(path)
        if text == "~":
            return self.home
        if text.startswith("~/"):
            return self.home / text[2:]
        return Path(text)

    def denied_name(self, path: Path) -> bool:
        return any(word in part.lower() for part in Path(path).parts for word in self.deny)

    def check(self, path, mode: str = "read") -> Path:
        """返回解析符号链接之后的真实路径；不允许就抛 NotAllowed。mode 是 read 或 stat。"""
        given = self.expand(path)
        if not given.is_absolute():
            raise NotAllowed("不是绝对路径")
        if self.denied_name(given):
            raise NotAllowed("名字里有禁读字样")
        try:
            real = given.resolve(strict=True)
        except FileNotFoundError:
            real = given.resolve()  # 不存在的路径照常判断，读的时候再报"文件不存在"
        except (OSError, RuntimeError) as exc:  # 例如符号链接成环
            raise NotAllowed(f"路径解析失败：{type(exc).__name__}") from exc
        if self.denied_name(real):
            raise NotAllowed("名字里有禁读字样")
        if any(is_under(real, root) for root in self.roots) or is_under(real, self.state_dir):
            return real
        if is_under(real, self.aa_root) and any(_match_rel(real.relative_to(self.aa_root), p) for p in self.aa_patterns):
            return real
        if is_under(real, self.portfolio) and any(_match_rel(real.relative_to(self.portfolio), p) for p in self.pf_patterns):
            return real
        if mode == "stat" and any(is_under(real, root) for root in self.mtime_roots):
            return real
        raise NotAllowed("不在 probe.json 白名单里")

    def allowed(self, path, mode: str = "read") -> bool:
        try:
            self.check(path, mode)
            return True
        except NotAllowed:
            return False

    def _read_real(self, real: Path) -> bytes:
        fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(self.max_bytes + 1)
        if len(data) > self.max_bytes:
            raise TooLarge(f"超过 {self.max_bytes // (1024 * 1024)} MB")
        return data

    def read_bytes(self, path) -> bytes:
        return self._read_real(self.check(path, "read"))

    def read_text(self, path) -> str:
        return self.read_bytes(path).decode("utf-8", errors="replace")

    def stat(self, path) -> os.stat_result:
        return os.stat(self.check(path, "stat"))

    def mtime(self, path):
        return from_ts(self.stat(path).st_mtime)

    def walk(self, root, exts=None, max_depth=None, max_files=None, mode="read"):
        """列出 root 下的文件（不跟随符号链接，跳过 skip_dirs、隐藏目录和禁读名字）。返回 (文件列表, 是否截断)。"""
        real_root = self.check(root, mode)
        max_depth = self.max_walk_depth if max_depth is None else max_depth
        max_files = self.max_walk_files if max_files is None else max_files
        files, truncated = [], False
        if real_root.is_file():
            return [real_root], False
        base_depth = len(real_root.parts)
        for current, dirnames, filenames in os.walk(real_root, followlinks=False):
            depth = len(Path(current).parts) - base_depth
            dirnames[:] = sorted(d for d in dirnames if d not in self.skip_dirs and not d.startswith(".")
                                 and not any(word in d.lower() for word in self.deny) and depth < max_depth)
            for name in sorted(filenames):
                if name.startswith(".") or any(word in name.lower() for word in self.deny):
                    continue
                if exts and not name.endswith(tuple(exts)):
                    continue
                if len(files) >= max_files:
                    truncated = True
                    break
                files.append(Path(current) / name)
            if truncated:
                break
        return files, truncated

    def latest_mtime(self, root, exts=None, max_depth=2, max_files=800, mode="stat"):
        """root 下最新的修改时间（只看元数据，用 lstat，不读内容）。"""
        real_root = self.check(root, mode)
        if real_root.is_file():
            return from_ts(os.lstat(real_root).st_mtime), 1, False
        files, truncated = self.walk(real_root, exts=exts, max_depth=max_depth, max_files=max_files, mode=mode)
        newest = None
        for path in files:
            try:
                stamp = os.lstat(path).st_mtime
            except OSError:
                continue
            newest = stamp if newest is None or stamp > newest else newest
        return (from_ts(newest) if newest is not None else None), len(files), truncated

    def sqlite_ro(self, path) -> sqlite3.Connection:
        real = self.check(path, "read")
        uri = "file:" + urllib.parse.quote(str(real)) + "?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=2)

    def desktop_tasks(self):
        """桌面版定时任务：只取 probe.json 列的字段（默认 5 个），别的字段读进内存后立刻丢掉。"""
        tasks, errors, seen = [], [], set()
        for pattern in self.desktop_globs:
            base = Path(*[part for part in _until_wildcard(Path(pattern).parts)]).resolve()
            for name in sorted(glob.glob(pattern)):
                path = Path(name)
                if path in seen or path.name != "scheduled-tasks.json" or self.denied_name(path):
                    continue
                seen.add(path)
                real = path.resolve()
                # 符号链接也只能指向同一个目录树里的 scheduled-tasks.json
                if self.denied_name(real) or real.name != "scheduled-tasks.json" or not is_under(real, base):
                    continue
                try:
                    data = json.loads(self._read_real(real).decode("utf-8", errors="replace"))
                except (OSError, ValueError, TooLarge) as exc:
                    errors.append(f"桌面版定时任务文件读不了：{type(exc).__name__}")
                    continue
                items = data.get("scheduledTasks") if isinstance(data, dict) else data
                for item in items if isinstance(items, list) else []:
                    if isinstance(item, dict):
                        tasks.append({field: item.get(field) for field in self.desktop_fields})
        return tasks, errors

    def disk_free(self):
        usage = shutil.disk_usage(self.disk_path)
        return {"free_gib": round(usage.free / 2 ** 30, 1), "total_gib": round(usage.total / 2 ** 30, 1)}


# ---------- 状态目录 ----------

class StateStore:
    """portfolio/state/ 下的读写。所有写入都是先写临时文件再改名，读的一方不会看到写了一半的文件。"""

    def __init__(self, state_dir):
        self.dir = Path(state_dir)

    def path(self, rel) -> Path:
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts or not rel_path.parts:
            raise NotAllowed("只能写 portfolio/state/ 里面")
        return self.dir / rel_path

    def read_json(self, rel, default=None):
        try:
            return json.loads(self.path(rel).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            return default

    def write_json(self, rel, data, indent=1):
        target = self.path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix="." + target.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def append_jsonl(self, rel, rows):
        target = self.path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    @contextlib.contextmanager
    def lock(self, rel):
        target = self.path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        handle = open(target, "w")
        try:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Busy(str(rel)) from exc
            yield
        finally:
            handle.close()

    def prune(self, rel_dir, prefix, keep_days, today):
        """删掉 history 里超过 keep_days 天的按日期命名的文件（文件名形如 <prefix>YYYY-MM-DD.json）。"""
        folder = self.path(rel_dir)
        if not folder.is_dir():
            return 0
        removed = 0
        for item in folder.glob(prefix + "*.json"):
            stem = item.stem[len(prefix):]
            try:
                day = datetime.date.fromisoformat(stem)
            except ValueError:
                continue
            if (today - day).days > keep_days:
                item.unlink()
                removed += 1
        return removed


# ---------- 读 JSON ----------

def load_json(guard: Guard, path):
    """返回 (数据, 错误)。错误是给人看的一句话。"""
    try:
        return json.loads(guard.read_text(path)), None
    except FileNotFoundError:
        return None, "文件不存在"
    except NotAllowed as exc:
        return None, f"不读：{exc}"
    except TooLarge as exc:
        return None, f"太大：{exc}"
    except ValueError as exc:
        return None, f"不是合法 JSON：{exc}"
    except OSError as exc:
        return None, f"读不了：{type(exc).__name__}"


def load_jsonl(guard: Guard, path):
    """返回 (行列表, 坏行数, 错误)。"""
    try:
        text = guard.read_text(path)
    except FileNotFoundError:
        return [], 0, "文件不存在"
    except (NotAllowed, TooLarge, OSError) as exc:
        return [], 0, f"读不了：{exc}"
    rows, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            bad += 1
    return rows, bad, None


# ---------- overview.html 的待拍板事项 ----------

_DATA_START = re.compile(r"\bconst\s+DATA\s*=\s*\{")
_TOP_KEY = re.compile(r"\n  ([A-Za-z_]\w*)\s*:\s*\{")
_DECISIONS = re.compile(r"\n\s{4}decisions\s*:\s*\[")


def _match_bracket(text: str, start: int, opener: str, closer: str) -> int:
    """start 指向开括号的下一个字符，返回配对的闭括号位置；跳过字符串里的括号。"""
    depth, i, quote, n = 1, start, None, len(text)
    while i < n:
        char = text[i]
        if quote:
            if char == "\\":
                i += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'`":
            quote = char
        elif char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ParseError("括号没有配对")


def _strip_trailing_commas(raw: str) -> str:
    """去掉字符串以外、紧挨着 ] 或 } 的逗号（JS 允许，JSON 不允许）。"""
    out, quote, i, n = [], None, 0, len(raw)
    while i < n:
        char = raw[i]
        if quote:
            out.append(char)
            if char == "\\" and i + 1 < n:
                out.append(raw[i + 1])
                i += 2
                continue
            if char == quote:
                quote = None
        elif char == '"':
            quote = char
            out.append(char)
        elif char == ",":
            j = i + 1
            while j < n and raw[j] in " \t\r\n":
                j += 1
            if j >= n or raw[j] not in "]}":
                out.append(char)
        else:
            out.append(char)
        i += 1
    return "".join(out)


def parse_overview_decisions(text: str) -> dict:
    """解析 overview.html 里 DATA.<项目>.decisions。返回 {项目键: [{id, title, head, resolved, done_like}]}。"""
    start = _DATA_START.search(text)
    if not start:
        raise ParseError("没找到 const DATA")
    body = text[start.end():_match_bracket(text, start.end(), "{", "}")]
    keys = [(m.group(1), m.start()) for m in _TOP_KEY.finditer(body)]
    result = {}
    for index, (key, pos) in enumerate(keys):
        block = body[pos:keys[index + 1][1] if index + 1 < len(keys) else len(body)]
        found = _DECISIONS.search(block)
        if not found:
            continue
        raw = "[" + block[found.end():_match_bracket(block, found.end(), "[", "]")] + "]"
        try:
            items = json.loads(_strip_trailing_commas(raw))
        except ValueError as exc:
            raise ParseError(f"{key} 的 decisions 不是合法的数组：{exc}") from exc
        rows = []
        for item in items:
            if not isinstance(item, list) or not item:
                continue
            status = str(item[2]).lstrip() if len(item) > 2 else ""
            resolved = status.startswith(RESOLVED_PREFIXES)
            rows.append({"id": str(item[0]), "title": str(item[1]) if len(item) > 1 else "",
                         "head": status[:28], "resolved": resolved,
                         "done_like": (not resolved) and status.startswith(DONE_LIKE_PREFIXES)})
        result[key] = rows
    if not result:
        raise ParseError("没找到任何 decisions 数组")
    return result


# ---------- STATUS.md 的检查记录和各页面的"截至"日期 ----------

_RECORD = re.compile(r"^#{2,4}\s+(20\d{2}-\d{2}-\d{2})(?:\s+(\d{1,2}):([0-5x][0-9x]))?\s*(PST|PDT|UTC|CST|HKT|北京)?(.*)$", re.M)
_ZONE_OF = {"PST": "America/Los_Angeles", "PDT": "America/Los_Angeles", "UTC": "UTC",
            "CST": "Asia/Shanghai", "HKT": "Asia/Hong_Kong", "北京": "Asia/Shanghai"}


def parse_status_records(text: str) -> list:
    """STATUS.md 里形如 "### 2026-11-03 04:51 PST · 标题" 的检查记录。返回 [(本机时间, 标题, 有没有钟点)]。"""
    records = []
    for match in _RECORD.finditer(text):
        day, hour, minute, zone, rest = match.groups()
        try:
            date = datetime.date.fromisoformat(day)
        except ValueError:
            continue
        stamp = datetime.datetime(date.year, date.month, date.day,
                                  min(int(hour), 23) if hour else 0,
                                  min(int(minute.replace("x", "0")), 59) if minute else 0)
        if zone and _ZONE_OF.get(zone) not in (None, "America/Los_Angeles"):
            stamp = wall_to_local(stamp, _ZONE_OF[zone])
        elif zone in ("PST", "PDT"):
            stamp = wall_to_local(stamp, "America/Los_Angeles")
        title = re.sub(r"^（[^）]*）", "", rest.strip().lstrip("·:：- ").strip()).strip()
        records.append((stamp, title, bool(hour)))
    return records


_ASOF = re.compile(r"(?:截至|最后更新[:：]?)\s*(?:北京)?\s*(?:(20\d{2})-)?(\d{1,2})-(\d{1,2})")


def extract_asof(text: str, today: datetime.date, after: str = None):
    """页面自己写的"截至 10-30""最后更新：2026-10-21"：取 after 这个锚点（没有就从头）之后的第一个日期。"""
    start = 0
    if after:
        start = text.find(after)
        if start < 0:
            return None
    for match in _ASOF.finditer(text, start):
        year = int(match.group(1)) if match.group(1) else today.year
        try:
            day = datetime.date(year, int(match.group(2)), int(match.group(3)))
        except ValueError:
            continue
        if not match.group(1) and day > today + datetime.timedelta(days=7):
            day = day.replace(year=year - 1)
        return day
    return None


# ---------- 论文体检（只读已有的构建产物，不编译） ----------

_INPUT = re.compile(r"\\(?:input|include)\s*\{([^}]+)\}")
_BIBLIO = re.compile(r"\\bibliography\s*\{([^}]+)\}")
_PENDING = re.compile(r"\\pending(?![A-Za-z])")
_DEFINES = re.compile(r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand|def)\b")
_TOC_SECTION = re.compile(r"\\contentsline\s*\{section\}\{\\numberline\s*\{([^}]*)\}(.*?)\}\{(\d+)\}\{")
_BIB_ENTRY = re.compile(r"@\s*(\w+)\s*[{(]")
_VERIFY = re.compile(r"\bVERIFY\b")


def _strip_tex_comment(line: str) -> str:
    return re.sub(r"(?<!\\)%.*$", "", line)


def count_pending(text: str) -> int:
    """含 \\pending 的行数（不算注释和定义这个宏的行）。"""
    total = 0
    for line in text.splitlines():
        code = _strip_tex_comment(line)
        if _PENDING.search(code) and not _DEFINES.search(code):
            total += 1
    return total


def bib_stats(text: str) -> dict:
    """bib 条目数；紧挨在条目上方的注释里写着 VERIFY 的条目数；所有含 VERIFY 的注释行数。"""
    entries = flagged = mentions = 0
    block = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("%"):
            block.append(stripped)
            mentions += bool(_VERIFY.search(stripped))
            continue
        match = _BIB_ENTRY.match(stripped)
        if match and match.group(1).lower() not in ("comment", "string", "preamble"):
            entries += 1
            flagged += any(_VERIFY.search(c) for c in block)
        block = []
    return {"bib_total": entries, "bib_verify": flagged, "bib_verify_mentions": mentions}


def _gather_tex(guard: Guard, root: Path, main: Path, main_text: str, errors: list) -> list:
    """从 main.tex 顺着 \\input/\\include 找到所有源文件（最多 4 层，只在论文目录里）。"""
    found, queue, seen = [(main, main_text)], [(main_text, 0)], {main.resolve()}
    while queue:
        text, depth = queue.pop()
        if depth >= 4:
            continue
        code = "\n".join(_strip_tex_comment(line) for line in text.splitlines())
        for name in _INPUT.findall(code):
            name = name.strip()
            path = (root / name)
            if path.suffix != ".tex":
                path = path.with_name(path.name + ".tex")
            real = path.resolve()
            if real in seen:
                continue
            seen.add(real)
            if not is_under(real, root.resolve()):
                errors.append(f"跳过论文目录以外的 {name}")
                continue
            try:
                sub = guard.read_text(path)
            except FileNotFoundError:
                errors.append(f"读不了 {name}.tex（文件不存在）")
                continue
            except (OSError, NotAllowed, TooLarge) as exc:
                errors.append(f"读不了 {name}.tex（{exc}）")
                continue
            found.append((path, sub))
            queue.append((sub, depth + 1))
    return found


def paper_health(guard: Guard, paper: dict) -> dict:
    """一篇论文的体检。ok 为 False 只表示有文件读不了；页数超限这类已知情况只记在结果里。"""
    result = {"id": paper.get("id"), "dir": paper.get("dir"), "ok": True, "errors": [], "built": False,
              "pages_total": None, "pages_main": None, "appendix_from": None, "page_limit": paper.get("page_limit"),
              "over_limit": None, "pending_lines": None, "bib_total": None, "bib_verify": None,
              "bib_verify_mentions": None, "undefined_refs": None, "undefined_cites": None, "built_at": None,
              "latest_source_at": None, "sources_newer_than_build": None, "source": "实测"}
    if not paper.get("dir"):
        result.update(ok=None, note="没有本地目录")
        return result
    root = Path(paper["dir"])
    try:
        real_root = guard.check(root, "read")
    except NotAllowed as exc:
        result["ok"] = False
        result["errors"].append(f"论文目录不读：{exc}")
        return result
    if not real_root.is_dir():
        result["ok"] = False
        result["errors"].append("论文目录不存在")
        return result
    main = root / paper.get("main", "main.tex")
    try:
        main_text = guard.read_text(main)
    except FileNotFoundError:
        result["ok"] = False
        result["errors"].append(f"读不了 {main.name}（文件不存在）")
        return result
    except (OSError, NotAllowed, TooLarge) as exc:
        result["ok"] = False
        result["errors"].append(f"读不了 {main.name}（{exc}）")
        return result

    read_errors = []
    sources = _gather_tex(guard, root, main, main_text, read_errors)
    result["pending_lines"] = sum(count_pending(text) for _, text in sources)
    mtimes = [guard.mtime(path) for path, _ in sources]
    code = "\n".join(_strip_tex_comment(line) for line in main_text.splitlines())
    bib_names = [n.strip() for group in _BIBLIO.findall(code) for n in group.split(",") if n.strip()]
    if bib_names:
        totals = {"bib_total": 0, "bib_verify": 0, "bib_verify_mentions": 0}
        for name in bib_names:
            bib = root / (name if name.endswith(".bib") else name + ".bib")
            try:
                stats = bib_stats(guard.read_text(bib))
                mtimes.append(guard.mtime(bib))
            except FileNotFoundError:
                read_errors.append(f"读不了 {bib.name}（文件不存在）")
                continue
            except (OSError, NotAllowed, TooLarge) as exc:
                read_errors.append(f"读不了 {bib.name}（{exc}）")
                continue
            for key in totals:
                totals[key] += stats[key]
        result.update(totals)
    if mtimes:
        result["latest_source_at"] = iso(max(mtimes))

    log = main.with_suffix(".log")
    aux = main.with_suffix(".aux")
    try:
        log_text = guard.read_text(log)
        result["built"] = True
        built_at = guard.mtime(log)
        result["built_at"] = iso(built_at)
        pages = re.search(r"Output written on .*?\((\d+) pages?", log_text)
        result["pages_total"] = int(pages.group(1)) if pages else None
        result["undefined_refs"] = len(re.findall(r"Reference `[^']*' on page \d+\s+undefined", log_text))
        result["undefined_cites"] = len(re.findall(r"Citation `[^']*' on page \d+\s+undefined", log_text))
        if mtimes:
            result["sources_newer_than_build"] = max(mtimes) > built_at + datetime.timedelta(seconds=1)
    except FileNotFoundError:
        result["note"] = "还没有构建产物（没有 main.log）"
    except (OSError, NotAllowed, TooLarge) as exc:
        read_errors.append(f"读不了 {log.name}（{exc}）")
    try:
        aux_text = guard.read_text(aux)
        sections = _TOC_SECTION.findall(aux_text)
        main_pages = [int(p) for number, _, p in sections if number.strip().isdigit()]
        appendix_pages = [int(p) for number, _, p in sections if number.strip().isalpha()]
        result["pages_main"] = max(main_pages) if main_pages else None
        result["appendix_from"] = min(appendix_pages) if appendix_pages else None
        if main_pages:
            last = max((s for s in sections if s[0].strip().isdigit()), key=lambda s: int(s[2]))
            result["pages_main_note"] = f"正文最后一节（{last[1].strip()[:40]}）从第 {last[2]} 页开始"
    except FileNotFoundError:
        pass
    except (OSError, NotAllowed, TooLarge) as exc:
        read_errors.append(f"读不了 {aux.name}（{exc}）")
    limit = paper.get("page_limit")
    if limit and result["pages_main"]:
        result["over_limit"] = result["pages_main"] > limit
    if read_errors:
        result["ok"] = False
        result["errors"].extend(read_errors)
    return result


# ---------- Lean 工程里的 sorry ----------

def strip_lean_comments(text: str) -> str:
    """去掉 Lean 的 -- 行注释、可嵌套的 /- -/ 块注释和字符串字面量。"""
    out, i, n, depth = [], 0, len(text), 0
    while i < n:
        if text.startswith("/-", i):
            depth += 1
            i += 2
            continue
        if depth:
            if text.startswith("-/", i):
                depth -= 1
                i += 2
            else:
                i += 1
            continue
        if text.startswith("--", i):
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        if text[i] == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append('""')
            i = j + 1
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


_SORRY = re.compile(r"(?<![\w.'])sorry(?![\w'])")
_ADMIT = re.compile(r"(?<![\w.'])admit(?![\w'])")


def lean_stats(guard: Guard, lean_dir) -> dict:
    files, truncated = guard.walk(lean_dir, exts=(".lean",))
    sorry = admit = 0
    newest = None
    errors = []
    for path in files:
        try:
            code = strip_lean_comments(guard.read_text(path))
            stamp = guard.mtime(path)
        except (OSError, NotAllowed, TooLarge) as exc:
            errors.append(f"读不了 {path.name}（{exc}）")
            continue
        sorry += len(_SORRY.findall(code))
        admit += len(_ADMIT.findall(code))
        newest = stamp if newest is None or stamp > newest else newest
    return {"files": len(files), "sorry": sorry, "admit": admit, "latest_at": iso(newest),
            "truncated": truncated, "errors": errors}


# ---------- 中台数据库（只读） ----------

_LIMIT = re.compile(r"(?i)(hit your (?:\w+ )?limit|session limit|usage limit|limit reached|额度用完)")


def read_hub(guard: Guard, db_path) -> dict:
    conn = guard.sqlite_ro(db_path)
    try:
        rows = conn.execute("select id, rule, status, created_at, started_at, ended_at, summary "
                            "from tasks order by id").fetchall()
        kv = conn.execute("select key, value from kv where key like 'schedule:%'").fetchall()
    finally:
        conn.close()
    counts = {}
    for row in rows:
        counts[row[2]] = counts.get(row[2], 0) + 1
    limit_hits = [{"task_id": r[0], "rule": r[1], "at": iso(to_local(r[5] or r[4] or r[3]))}
                  for r in rows if r[6] and _LIMIT.search(r[6])]
    failed = [r for r in rows if r[2] == "failed"]
    # 每条规则最近一次真的起了的任务（按编号，后面的覆盖前面的）：自动化清单的"上次运行"取这个，跳过、失败照实写。
    # kv 表的 schedule:<名字> 只是计划时刻（中台第一次启动只记下时间、不补跑），不代表跑过
    last_tasks = {}
    for r in rows:
        if isinstance(r[1], str):
            last_tasks[r[1]] = {"task_id": r[0], "status": r[2], "at": iso(to_local(r[4] or r[3]))}
    return {
        "ok": True,
        "tasks": counts,
        "last_tasks": last_tasks,
        "running": [{"task_id": r[0], "rule": r[1], "started_at": r[4]} for r in rows if r[2] == "running"],
        "last_failed": ({"task_id": failed[-1][0], "rule": failed[-1][1], "ended_at": failed[-1][5]} if failed else None),
        "limit_hits": limit_hits[-5:],
        "schedules": {key[len("schedule:"):]: value for key, value in kv},
    }


# ---------- E-A 核对 ----------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_ea(guard: Guard, spec: dict, criteria_ref=None):
    """E-A 只在两件事都成立时给：audit.md 结论是通过；协议文件的哈希和批准记录一致（设计 §5.2）。
    返回 (是否通过, 一句话原因, 审计文件是否存在)。"""
    root = guard.aa_root
    needed = ("protocol_id", "protocol_file", "audit_file", "approvals_file")
    if not all(spec.get(k) for k in needed):
        return False, "登记里缺少核对用的文件路径", False
    audit_path = root / spec["audit_file"]
    try:
        audit = guard.read_text(audit_path)
    except FileNotFoundError:
        return False, "没有审计报告", False
    except (OSError, NotAllowed, TooLarge) as exc:
        return False, f"审计报告读不了：{exc}", False
    approvals, error = load_json(guard, root / spec["approvals_file"])
    if error:
        return False, f"批准记录读不了：{error}", True
    entry = next((p for p in (approvals or {}).get("protocols", []) if p.get("id") == spec["protocol_id"]), None)
    if entry is None:
        return False, "批准记录里没有这个协议", True
    try:
        digest = sha256_bytes(guard.read_bytes(root / spec["protocol_file"]))
    except (OSError, NotAllowed, TooLarge) as exc:
        return False, f"协议文件读不了：{exc}", True
    if digest != entry.get("sha256"):
        return False, "协议文件和批准时的哈希不一致", True
    if spec.get("protocol_sha256") and digest != spec["protocol_sha256"]:
        return False, "协议哈希和登记时不一致", True
    conclusion = re.search(r"^-\s*结论[:：]\s*(\S+)", audit, re.M)
    if not conclusion or conclusion.group(1) != "通过":
        return False, "审计结论不是\"通过\"", True
    if spec["protocol_file"] not in audit:
        return False, "审计报告没写明是哪份协议", True
    if criteria_ref and "/" in str(criteria_ref):
        experiment = str(criteria_ref).split("/", 1)[1]
        if not re.search(r"^##\s+" + re.escape(experiment) + r"\s*$", audit, re.M):
            return False, f"审计报告里没有 {experiment} 这一节", True
    return True, "审计通过，协议哈希和批准记录一致", True


# ---------- 定时任务的下一次运行 ----------

def _cron_field(spec: str, low: int, high: int) -> list:
    values = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            step = max(1, int(step_text))
        if part == "*":
            start, end = low, high
        elif "-" in part:
            start, end = (int(x) for x in part.split("-", 1))
        else:
            start = end = int(part)
        values.update(range(start, end + 1, step))
    return sorted(v for v in values if low <= v <= high)


def cron_next(expr, after: datetime.datetime):
    """只支持本项目用到的写法：分、时可以是 *、*/n、列表、区间；日和月必须是 *；星期是 * 或数字（0 和 7 是周日）。"""
    if not expr or expr.startswith("@"):
        return None
    fields = expr.split()
    if len(fields) != 5 or fields[2] != "*" or fields[3] != "*":
        return None
    try:
        minutes = _cron_field(fields[0], 0, 59)
        hours = _cron_field(fields[1], 0, 23)
        weekdays = None if fields[4] == "*" else {d % 7 for d in _cron_field(fields[4], 0, 7)}
    except ValueError:
        return None
    start = after.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    for offset in range(9):
        day = (start + datetime.timedelta(days=offset)).date()
        if weekdays is not None and day.isoweekday() % 7 not in weekdays:
            continue
        for hour in hours:
            for minute in minutes:
                candidate = datetime.datetime.combine(day, datetime.time(hour, minute))
                if candidate >= start:
                    return candidate
    return None


def cron_period_hours(expr, now: datetime.datetime):
    first = cron_next(expr, now)
    second = cron_next(expr, first) if first else None
    return hours_between(second, first) if second else None
