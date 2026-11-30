#!/usr/bin/env python3
"""Auto-Agent 小镇的审批台：中台卡片、四个人工节点和一条协议的接入流程，都在待办面板里看内容、点按钮（你 11-06 要的）。

规矩（SPEC 第 9.1 节）：
- 只有配对过的浏览器能看详情、能点（server.py 查令牌、Origin、Sec-Fetch-Site、配对 cookie，完整模式的开关关着时整个不开）。
  配对 cookie 是 HttpOnly，配对码只弹在系统对话框里；房间里的程序拿不到它，小镇的 hook 也拦调用 /api/todo 的命令。
- 问题、选项、路径、命令都由服务器重新算，页面只说哪一步、点了哪个按钮、打了什么字。
- 你看到什么就批什么：详情带一个 sha（内容的散列），点的时候原样带回来，内容变过就 409，一个字都不动。
- 批准协议和陈述、回中台卡片还是跑原来的脚本（tools/approve_protocol.py、tools/approve_statement.py、hub/hub.py decide），
  这几个脚本一个字没改：它们要终端，就在伪终端里跑，你在页面上打的字原样打进去，写批准记录的还是它们。
- 接入流程写在 hub/patches/onboarding.json（Agent 写，只决定显示什么、按什么顺序），每一步是否做完只看真实文件和这里的记录；
  前面没做完，后面点不了：11-06 的事故就是批准走在了规则前面、事件没人接。
- 打补丁先在临时副本上打完、查过语法再整批换上，打不上就一个文件都不动；只认普通的 unified diff，改的文件有白名单。
- 每个动作记进 <状态目录>/desk/log.jsonl（权限 600）。批准协议时留一份副本、把 protocol.json 设成只读（chflags uchg），
  批准后再改要先在这里点"解冻"。

只用标准库。
"""

import datetime
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import chat as town_chat  # 同一目录下的 chat.py；chat.py 不导入这里
import chatterm
import fullmode
import todo as town_todo

ChatError = town_chat.ChatError

MANIFEST = "hub/patches/onboarding.json"
PATCH_DIR = "hub/patches"
TEMPLATE_DIR = "hub/patches/runner-template"
APPROVED = "experiments/approved_protocols.json"
STOP_ALL = "portfolio/STOP_ALL"
HUB_LABEL = "com.autoagent.hub"
SESSION_TAG = "小镇审批台"
DOCS_SCRIPT = Path.home() / ".claude" / "skills" / "project-docs" / "scripts" / "docs_log.py"
MAX_SHOW_BYTES = 2 * 1024 * 1024    # 超过的不给批（看不完就不算看过），和确认卡一样
MAX_ANSWER_CHARS = 4000
SAFE_REL = re.compile(r"[\w./-]+")
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
PATCH_HEADER = ("diff --git ", "index ", "new file mode ", "deleted file mode ", "similarity index ", "rename from ", "rename to ")
# 补丁能改的文件：中台、关卡脚本、采集器、runner 和 runner 模板、审批台自己；.claude、lean、对话亭的代码不从这里改
PATCH_TARGETS = re.compile(r"hub/[\w.-]+\.(?:py|json)|hub/patches/runner-template/[\w.-]+|tools/[\w.-]+\.py|town/desk\.py"
                           r"|portfolio/bin/[\w.-]+|portfolio/(?:probe|registry)\.json|experiments/[\w.-]+/runner/[\w.-]+")
RUNNER_FILES = ("remote.sh", "worker.py")
BRIEF_DONE = ("已批准", "进行中", "已结题", "已放弃")
QUESTION_SECTION = "确认时要你答"
STATEMENT_FLAGS = {"--id", "--statement", "--proof-module", "--obligation", "--note"}
STEP_KINDS = ("patches", "brief", "variant", "remote", "runner", "agent", "handover", "protocol", "dryrun", "card")
SSH_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
REMOTE_PATH = re.compile(r"[\w./-]+")
REMOTE_POLL_S = 30.0
REMOTE_MAX_S = 8 * 3600.0
OWNERS = {"agent": "Claude", "card": "你（中台推来的卡片）"}


def sha_bytes(*parts) -> str:
    digest = hashlib.sha256()
    for part in parts:
        data = part if isinstance(part, bytes) else str(part).encode("utf-8")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def visible(text) -> tuple:
    """要给你看的原文：看不见的字变看得见（双向控制符、零宽字符这类），换行和制表符照常。返回 (字, 出现过的种类)。"""
    marked, kinds = fullmode.mark_invisible(text)
    return marked.replace("↵\n", "\n").replace("⇥", "\t"), kinds


def tty_clean(data: bytes) -> str:
    return fullmode.ANSI.sub("", data.decode("utf-8", errors="replace")).replace("\r\n", "\n").replace("\r", "\n").strip()


def parse_patch(text: str) -> list:
    """补丁改哪些文件（相对项目根目录）。只认普通的 unified diff：别的写法（ed 脚本、夹着的命令）一律报错。
    patch 能执行 ed 脚本，所以逐行核对，不交给它去猜。"""
    lines, targets, i = text.split("\n"), [], 0
    while i < len(lines):
        line = lines[i]
        if not line and i == len(lines) - 1:
            break
        if line.startswith(PATCH_HEADER):
            i += 1
            continue
        if not line.startswith("--- ") or i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
            raise ValueError(f"第 {i + 1} 行不是 unified diff：{line[:60]}")
        old, new = line[4:].split("\t")[0].strip(), lines[i + 1][4:].split("\t")[0].strip()
        name = old if new == "/dev/null" else new
        if not name.startswith(("a/", "b/")):
            raise ValueError(f"路径要写成 a/… b/…：{name[:80]}")
        name = name[2:]
        if ".." in name.split("/") or "secret" in name.lower() or not PATCH_TARGETS.fullmatch(name):
            raise ValueError(f"这个文件不能从审批台改：{name[:80]}")
        targets.append(name)
        i += 2
        hunks = 0
        while i < len(lines) and lines[i].startswith("@@ "):
            match = HUNK.match(lines[i])
            if not match:
                raise ValueError(f"第 {i + 1} 行不是 hunk 头")
            before = int(match.group(1)) if match.group(1) is not None else 1
            after = int(match.group(2)) if match.group(2) is not None else 1
            i += 1
            while before > 0 or after > 0:
                if i >= len(lines):
                    raise ValueError("补丁在 hunk 中间断了")
                mark = lines[i][:1]
                if mark in ("", " "):
                    before, after = before - 1, after - 1
                elif mark == "-":
                    before -= 1
                elif mark == "+":
                    after -= 1
                elif mark != "\\":
                    raise ValueError(f"第 {i + 1} 行不是 diff 的内容")
                i += 1
            while i < len(lines) and lines[i].startswith("\\"):
                i += 1
            hunks += 1
        if not hunks:
            raise ValueError(f"{name} 没有 hunk")
    if not targets:
        raise ValueError("补丁是空的")
    return sorted(set(targets))


def protocol_summary(spec: dict) -> str:
    """协议里你真正批的东西，写成一页：每个实验问什么、哪几组、几个种子、主指标、预期、什么算失败。"""
    host = spec.get("host") if isinstance(spec.get("host"), dict) else {}
    experiments = [e for e in spec.get("experiments") or [] if isinstance(e, dict)]
    runs = sum(len(e.get("arms") or []) * len(e.get("seeds") or []) for e in experiments)
    lines = [f"**{spec.get('title') or spec.get('id')}**", "",
             f"- {len(experiments)} 个实验，{runs} 次运行。机器 {host.get('alias', '未写')}，"
             f"卡 {host.get('gpus', '未写')}，每个进程显存上限 {host.get('gpu_mem_gb', '未写')} GiB，最多 {host.get('max_parallel', '未写')} 个并行。"]
    for exp in experiments:
        arms = "、".join(f"{a.get('name')}（{a.get('role')}，调参 {a.get('tuning_budget', 0)} 次）"
                        for a in exp.get("arms") or [] if isinstance(a, dict))
        goal = "越大越好" if exp.get("goal") == "max" else "越小越好"
        lines += ["", f"### {exp.get('id')}", f"- 问题：{exp.get('question')}", f"- 组：{arms}",
                  f"- 种子：{exp.get('seeds')}　主指标：{exp.get('primary_metric')}（{goal}）",
                  f"- 实验前的预期：{exp.get('expected')}"]
        if exp.get("against"):
            lines.append(f"- 什么结果算反对：{exp.get('against')}")
    return "\n".join(lines)


def spec_changes(old: dict, new: dict) -> str:
    """两版协议差在哪，写给人看：每个改过的字段写原来和现在，实验按编号对上，顺序变了单写一行。比 diff 好读：
    挪一个实验 diff 就是几百行，真正改的两行淹没在里面。全部字段都走一遍，没有哪个字段不看。"""
    missing = object()
    lines = []

    def show(value):
        return "（没有）" if value is missing else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    def walk(path, a, b):
        if a == b:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for name in list(a) + [k for k in b if k not in a]:
                walk(f"{path}.{name}" if path else str(name), a.get(name, missing), b.get(name, missing))
        else:
            lines.extend([f"- **{path}**", f"  - 原来：{show(a)}", f"  - 现在：{show(b)}"])

    def by_id(spec):
        rows = spec.get("experiments")
        return {e.get("id"): e for e in rows if isinstance(e, dict)} if isinstance(rows, list) else {}

    walk("", {k: v for k, v in old.items() if k != "experiments"}, {k: v for k, v in new.items() if k != "experiments"})
    before, after = by_id(old), by_id(new)
    if list(before) != list(after):
        lines.append(f"- **实验顺序**：现在是 {'、'.join(str(x) for x in after)}")
    for name in list(before) + [k for k in after if k not in before]:
        walk(str(name), before.get(name, missing), after.get(name, missing))
    return "\n".join(lines) or "（完全一样）"


def brief_status(text: str):
    match = re.search(r"^- 状态[：:][ \t]*(.*)$", text, re.M)
    return match.group(1).strip() if match else None


def brief_questions(text: str) -> list:
    """简报里「确认时要你答的问题」那一节：和 NOW「等你拍板」一样的写法（问题。选项：① … ② …；建议：…）。"""
    found = town_todo.sections(text, (QUESTION_SECTION,)).get(QUESTION_SECTION)
    out = []
    for n, raw in enumerate(town_todo.items(found or []), 1):
        parsed = town_todo.parse_bullet(raw)
        out.append({"n": n, "question": parsed["question"], "options": parsed["options"],
                    "options_text": None if parsed["options"] else parsed["options_text"],
                    "recommendation": parsed["recommendation"]})
    return out


def confirm_brief_text(text: str, questions: list, answers: dict, stamp: str, day: str, who: str) -> str:
    """改状态和批准日期，变更记录加一行，回答原样写进问题那一节。认不出状态行就抛错，一个字不写。"""
    if brief_status(text) is None:
        raise ValueError("简报里找不到「- 状态：」这一行")
    text = re.sub(r"^- 状态[：:].*$", lambda m: f"- 状态：已批准（{SESSION_TAG}，{stamp}）", text, count=1, flags=re.M)
    text = re.sub(r"^- 批准日期[：:].*$", lambda m: f"- 批准日期：{day}", text, count=1, flags=re.M)
    lines = text.split("\n")
    head = next((i for i, line in enumerate(lines) if line.startswith("## ") and "变更记录" in line), None)
    if head is not None:
        rows = [i for i in range(head + 1, len(lines)) if lines[i].startswith("|")]
        stop = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        rows = [i for i in rows if i < stop]
        if rows:
            lines.insert(rows[-1] + 1, f"| {day} | 全部 | 用户确认（{SESSION_TAG}），回答见确认那一节 | {who} |")
    block = [f"### 你的回答（{stamp}，{SESSION_TAG}）", ""]
    for q in questions:
        got = answers[q["n"]]
        block.append(f"{q['n']}. " + "；".join(x for x in (f"选了：{got['choice']}" if got["choice"] else "", got["text"]) if x))
    if questions:
        head = next((i for i, line in enumerate(lines) if line.startswith("## ") and QUESTION_SECTION in line), None)
        if head is None:
            raise ValueError("简报里找不到确认问题那一节")
        stop = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        while stop > head + 1 and not lines[stop - 1].strip():
            stop -= 1
        lines[stop:stop] = ["", *block]
    return "\n".join(lines)


def statement_args(text: str) -> list:
    """审批包最后一节的批准命令，拆成参数：只认这几个选项，别的（--by、--yes、别的路径写法）一律不给页面批。"""
    start = text.rfind("approve_statement.py")
    if start < 0:
        raise ValueError("审批包里没有批准命令")
    chunk = re.sub(r"\\\s*\n", " ", text[start:start + 4000]).split("\n")[0]
    words = shlex.split(chunk)[1:]
    if len(words) % 2 or not words:
        raise ValueError("批准命令读不懂")
    for flag in words[0::2]:
        if flag not in STATEMENT_FLAGS:
            raise ValueError(f"批准命令里有审批台不认的选项：{flag[:40]}")
    return words


class Desk:
    def __init__(self, root, *, chat, state_dir, now_fn=None, launchctl_cmd=None, docs_script=DOCS_SCRIPT, ssh_cmd=None):
        self.root = Path(root).resolve()
        self.chat = chat
        self.state_dir = Path(state_dir)
        self.now_fn = now_fn or datetime.datetime.now
        self.launchctl = list(launchctl_cmd) if launchctl_cmd else [shutil.which("launchctl") or "/bin/launchctl"]
        self.docs_script = docs_script
        self.ssh_cmd = list(ssh_cmd) if ssh_cmd else [shutil.which("ssh") or "/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
        self.remote_poll_s = REMOTE_POLL_S
        self.patch_bin = shutil.which("patch") or "/usr/bin/patch"
        self._busy = threading.Lock()   # 同一时间只做一个动作
        self._lock = threading.Lock()
        self._jobs = {}                 # key → 正在跑或刚跑完的长动作（干跑）
        self._patch_cache = {}
        self._hub_seen = None

    # ---------- 读文件 ----------

    def _path(self, rel) -> Path:
        """项目里的一个相对路径：不许 ..、不许带 secret、解析后还在项目里。不对就抛错。"""
        if not isinstance(rel, str) or not SAFE_REL.fullmatch(rel) or ".." in rel.split("/") or rel.startswith("/") \
                or "secret" in rel.lower():
            raise ChatError(400, f"路径不合规：{str(rel)[:80]}", "bad_path")
        path = self.root / rel
        if not Path(os.path.realpath(path)).is_relative_to(self.root):
            raise ChatError(400, f"路径指到项目外面了：{rel[:80]}", "bad_path")
        return path

    def _read(self, rel):
        path = self._path(rel)
        try:
            info = os.stat(path)
            if not stat.S_ISREG(info.st_mode):
                return None
            if info.st_size > MAX_SHOW_BYTES:
                raise ChatError(413, f"{rel} 太大了，页面上看不完，到终端处理", "too_large")
            return path.read_bytes()
        except OSError:
            return None

    def _json(self, rel):
        data = self._read(rel)
        if data is None:
            return None
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError:
            return None

    def _approved(self) -> dict:
        data = self._json(APPROVED)
        rows = data.get("protocols") if isinstance(data, dict) else None
        return {x["id"]: x for x in rows or [] if isinstance(x, dict) and isinstance(x.get("id"), str)}

    def _write(self, path: Path, data: bytes) -> None:
        """整个换掉：写到旁边再改名。权限照旧。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.desk-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            if path.exists():
                shutil.copymode(path, name)
            else:
                os.chmod(name, 0o644)
            os.replace(name, path)
        except BaseException:
            if os.path.exists(name):
                os.unlink(name)
            raise

    # ---------- 记录 ----------

    def _log(self, key, action, **fields) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        path = self.state_dir / "log.jsonl"
        record = {"at": self.now_fn().isoformat(timespec="seconds"), "key": key, "action": action, **fields}
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _events(self, key=None, action=None) -> list:
        try:
            text = (self.state_dir / "log.jsonl").read_text(encoding="utf-8")
        except OSError:
            return []
        out = []
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and (key is None or row.get("key") == key) and (action is None or row.get("action") == action):
                out.append(row)
        return out

    def _last(self, key, action):
        rows = self._events(key, action)
        return rows[-1] if rows else None

    def _note_docs(self, room_key, category, title, lines) -> str:
        """记进项目的 docs/LOG.md（project-docs 的脚本，会加锁、校验）。记不了不影响动作本身，把原因交回去。"""
        room = self.chat.room(room_key) if isinstance(room_key, str) else None
        if room is None or self.docs_script is None or not Path(self.docs_script).is_file():
            return "没记进项目的 LOG（找不到房间或脚本）"
        try:
            result = subprocess.run([sys.executable, "-I", str(self.docs_script), "add", "--root", room["cwd"], "--category", category,
                                     "--title", title, "--body", "\n".join(lines[:8]), "--session", SESSION_TAG],
                                    capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            return f"没记进项目的 LOG：{type(exc).__name__}"
        return "" if result.returncode == 0 else f"没记进项目的 LOG：{(result.stderr or result.stdout).strip()[:200]}"

    def _record_decision(self, room_key, key, question, options, choice, words, done) -> str:
        """决定记进项目的 DECISIONS：走待办回复（你的原话先原样存档，再交给那个房间只能改 docs/ 的 Claude，引用核得上）。
        动作已经做完了，这一步失败不回滚，把原因交回去。"""
        room = self.chat.room(room_key) if isinstance(room_key, str) else None
        if room is None:
            return "这个项目没有房间，决定没记进 docs"
        item = {"kind": "reply", "key": key, "id": None, "project": room_key, "room": room_key, "question": question,
                "options": list(options), "source": SESSION_TAG, "sources": [SESSION_TAG], "docs": True, "desk_done": done}
        try:
            self.chat.send_todo(item, choice, words)
        except ChatError as exc:
            return f"决定还没记进 docs：{exc.message}"
        return ""

    # ---------- 跑命令 ----------

    def _env(self) -> dict:
        env = town_chat.terminal_env(self.chat.env_extra if self.chat is not None else None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def _run_tty(self, argv, prompt=None, answer=None, timeout=60.0) -> tuple:
        """在伪终端里跑一个脚本（批准脚本要终端）。看到 prompt 就把 answer 打进去。返回 (退出码, 输出)。"""
        term = chatterm.TermSession(("desk", os.urandom(4).hex()), argv, str(self.root), self._env(), 120, 40)
        out, offset, sent, deadline = b"", 0, False, time.monotonic() + timeout
        while True:
            data, offset, exited, code = term.read_after(offset, 0.2)
            out += data
            if exited:
                return code, tty_clean(out)
            if prompt and not sent and prompt.encode("utf-8") in out:
                term.write(answer.encode("utf-8") + b"\n")
                sent = True
            if time.monotonic() > deadline:
                term.close()
                raise ChatError(504, f"脚本 {timeout:g} 秒没跑完，已经停掉：{tty_clean(out)[-300:]}", "script_timeout")

    def _run(self, argv, timeout=120.0) -> tuple:
        try:
            result = subprocess.run(argv, cwd=self.root, env=self._env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            return 124, tty_clean(exc.stdout or b"") + f"\n（{timeout:g} 秒没跑完，停掉了）"
        except OSError as exc:
            return 127, f"运行不了：{exc.strerror or exc}"
        return result.returncode, tty_clean(result.stdout)

    # ---------- 补丁 ----------

    def _patch_info(self, names) -> dict:
        """一组补丁的现状：{"texts": {名字: 字}, "targets": [...], "applied": 前几个已经打上了（认不出是 None）, "error": 不能打的原因}。
        按补丁和被改文件的修改时间缓存（待办每 10 秒刷新一次）。"""
        rels = [f"{PATCH_DIR}/{name}.patch" for name in names]
        texts, targets, error = {}, [], None
        for name, rel in zip(names, rels):
            data = self._read(rel)
            if data is None:
                error = f"找不到 {rel}"
                break
            texts[name] = data.decode("utf-8", errors="replace")
            try:
                targets += parse_patch(texts[name])
            except ValueError as exc:
                error = f"{name} 不能从审批台打：{exc}"
                break
        targets = sorted(set(targets))
        info = {"texts": texts, "targets": targets, "applied": None, "error": error}
        if error:
            return info
        sign = []
        for rel in rels + targets:
            try:
                st = os.stat(self.root / rel)
                sign.append((rel, st.st_mtime_ns, st.st_size))
            except OSError:
                sign.append((rel, None, None))
        key = tuple(sign)
        with self._lock:
            cached = self._patch_cache.get(tuple(names))
        if cached and cached[0] == key:
            info["applied"] = cached[1]
        else:
            info["applied"] = self._applied_count(names, targets)
            with self._lock:
                self._patch_cache[tuple(names)] = (key, info["applied"])
        if info["applied"] is None:
            info["error"] = "打不上，也撤不下来：要改的文件和补丁对不上（可能被别的补丁改过），先问 Claude"
        return info

    def _patch_one(self, name, cwd, reverse=False) -> bool:
        argv = [self.patch_bin, "-p1", "-u", "-N", "-F0", "-V", "none", "-s", "-i", str(self.root / PATCH_DIR / f"{name}.patch")]
        try:
            result = subprocess.run(argv + (["-R"] if reverse else []), cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0

    def _copy_targets(self, targets, base) -> None:
        for rel in targets:
            source = self.root / rel
            if source.is_file():
                dest = Path(base) / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
                shutil.copymode(source, dest)

    def _applied_count(self, names, targets):
        """前 k 个已经打上、后面的还打得上时返回 k；在临时副本上试，项目文件不动。都不对返回 None。"""
        for k in range(len(names), -1, -1):
            with tempfile.TemporaryDirectory(prefix="town-desk-") as back, tempfile.TemporaryDirectory(prefix="town-desk-") as ahead:
                self._copy_targets(targets, back)
                self._copy_targets(targets, ahead)
                if all(self._patch_one(n, back, reverse=True) for n in reversed(names[:k])) \
                        and all(self._patch_one(n, ahead) for n in names[k:]):
                    return k
        return None

    def _check_syntax(self, path: Path, rel: str) -> None:
        data = path.read_bytes()
        if rel.endswith(".json"):
            json.loads(data.decode("utf-8"))
        elif rel.endswith(".py"):
            compile(data, rel, "exec")
        elif rel.endswith(".sh"):
            result = subprocess.run(["/bin/bash", "-n", str(path)], capture_output=True, text=True, timeout=20)
            if result.returncode != 0:
                raise ValueError(result.stderr.strip()[:200])

    def _apply_patches(self, key, names) -> list:
        """整批打：临时副本上打完、查过语法，再留底、换上真文件。打不上就抛错，项目文件一个都不动。"""
        info = self._patch_info(names)
        if info["error"]:
            raise ChatError(409, info["error"], "patch_conflict")
        pending = names[info["applied"]:]
        if not pending:
            return []
        stamp = self.now_fn().strftime("%Y%m%d-%H%M%S")
        with tempfile.TemporaryDirectory(prefix="town-desk-") as tmp:
            self._copy_targets(info["targets"], tmp)
            for name in pending:
                if not self._patch_one(name, tmp):
                    raise ChatError(409, f"{name} 在临时副本上打不上，什么都没改", "patch_conflict")
            changed = []
            for rel in info["targets"]:
                new, old = Path(tmp) / rel, self.root / rel
                if not new.is_file():
                    raise ChatError(409, f"审批台不处理删文件的补丁：{rel}", "patch_conflict")
                if old.is_file() and new.read_bytes() == old.read_bytes():
                    continue
                try:
                    self._check_syntax(new, rel)
                except (ValueError, SyntaxError) as exc:
                    raise ChatError(409, f"打完 {rel} 语法不对，什么都没改：{exc}", "patch_broken") from None
                changed.append((rel, new))
            backup = self.state_dir / "backups" / f"{stamp}-{pending[0]}"
            for rel, _ in changed:
                if (self.root / rel).is_file():
                    dest = backup / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self.root / rel, dest)
            for rel, new in changed:
                self._write(self._path(rel), new.read_bytes())
        self._log(key, "patch", patches=pending, files=[rel for rel, _ in changed], backup=str(backup))
        return pending

    # ---------- 中台 ----------

    def _hub_pid(self):
        try:
            result = subprocess.run([*self.launchctl, "list", HUB_LABEL], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return None
        match = re.search(r'"PID"\s*=\s*(\d+)\s*;', result.stdout or "")
        return int(match.group(1)) if match else None

    def _hub_started(self):
        """中台进程是什么时候起的（epoch），缓存 10 秒（待办每 10 秒刷新一次）。查不到返回 None。"""
        with self._lock:
            if self._hub_seen and time.monotonic() - self._hub_seen[0] < 10:
                return self._hub_seen[1]
        value = self._probe_hub_started()
        with self._lock:
            self._hub_seen = (time.monotonic(), value)
        return value

    def _probe_hub_started(self):
        pid = self._hub_pid()
        if pid is None:
            return None
        try:
            text = subprocess.run(["/bin/ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
        match = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)", text)
        if not match:
            return None
        days, hours, minutes, seconds = (int(x or 0) for x in match.groups())
        return time.time() - (days * 86400 + hours * 3600 + minutes * 60 + seconds)

    def _hub_stale(self) -> bool:
        """hub.py 比中台进程新：打过补丁还没重启。"""
        started = self._hub_started()
        try:
            return started is not None and os.stat(self.root / "hub" / "hub.py").st_mtime > started + 1
        except OSError:
            return False

    def _restart_hub(self, state) -> str:
        running = ((state.get("costs") or {}).get("running_tasks")) or 0
        if running:
            raise ChatError(409, f"中台有 {running} 个任务在跑，重启会打断它们：等跑完再点重启", "hub_busy")
        log = self.root / "hub" / "state" / "hub.log"
        size = log.stat().st_size if log.is_file() else 0
        code, output = self._run([*self.launchctl, "kickstart", "-k", f"gui/{os.getuid()}/{HUB_LABEL}"], timeout=30)
        with self._lock:
            self._hub_seen = None
        if code != 0:
            raise ChatError(500, f"重启中台失败：{output[:200]}", "hub_restart")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with open(log, "rb") as handle:
                    handle.seek(size)
                    tail = handle.read().decode("utf-8", errors="replace")
            except OSError:
                tail = ""
            if "中台启动" in tail:
                return "中台重启好了，日志里有“中台启动”。"
            time.sleep(0.2)
        return "重启命令发出去了，10 秒内日志里没看到“中台启动”，看一眼中台灯。"

    # ---------- 协议 ----------

    def _protocol_rel(self, ident) -> str:
        if not town_todo.SAFE_NAME.fullmatch(ident or ""):
            raise ChatError(400, "协议编号不合规", "bad_path")
        return f"experiments/{ident}/protocol.json"

    def _snapshot(self, ident, sha, spec) -> None:
        """批准这一刻的协议、protocol.md、简报留一份，以后能比对。11-06 的事故里批准版只碰巧留在了服务器的临时目录。"""
        folder = self.state_dir / "protocols" / ident / sha[:16]
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        shutil.copyfile(self._path(self._protocol_rel(ident)), folder / "protocol.json")
        md = self.root / "experiments" / ident / "protocol.md"
        if md.is_file():
            shutil.copyfile(md, folder / "protocol.md")
        brief = spec.get("brief")
        if isinstance(brief, str):
            data = self._read(brief)
            if data is not None:
                (folder / "brief.md").write_bytes(data)

    def _snapshot_copy(self, ident, sha):
        path = self.state_dir / "protocols" / ident / str(sha)[:16] / "protocol.json"
        try:
            return path.read_bytes()
        except OSError:
            return None

    @staticmethod
    def _frozen(path: Path) -> bool:
        try:
            return bool(os.stat(path).st_flags & stat.UF_IMMUTABLE)
        except (OSError, AttributeError):
            return False

    @staticmethod
    def _set_frozen(path: Path, on: bool) -> bool:
        try:
            flags = os.stat(path).st_flags
            os.chflags(path, flags | stat.UF_IMMUTABLE if on else flags & ~stat.UF_IMMUTABLE)
            return True
        except (OSError, AttributeError):
            return False

    def _protocol_state(self, ident) -> dict:
        rel = self._protocol_rel(ident)
        data = self._read(rel)
        record = self._approved().get(ident)
        sha = hashlib.sha256(data).hexdigest() if data is not None else None
        approved_sha = record.get("sha256") if record else None
        spec = {}
        if data is not None:
            try:
                parsed = json.loads(data.decode("utf-8"))
                spec = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                spec = {}
        return {"ident": ident, "rel": rel, "data": data, "sha": sha, "record": record, "approved_sha": approved_sha, "spec": spec,
                "approved": bool(sha and sha == approved_sha), "changed": bool(record and approved_sha and sha != approved_sha)}

    def _protocol_view(self, key, ident) -> dict:
        ps = self._protocol_state(ident)
        if ps["data"] is None:
            raise ChatError(409, f"找不到 {ps['rel']}", "gone")
        blocks = [{"type": "md", "title": "这份协议要跑什么", "open": True, "text": visible(protocol_summary(ps["spec"]))[0]}]
        old = self._snapshot_copy(ident, ps["approved_sha"]) if ps["changed"] else None
        if ps["changed"]:
            if old is not None:
                diff = "\n".join(difflib.unified_diff(old.decode("utf-8", "replace").splitlines(), ps["data"].decode("utf-8", "replace").splitlines(),
                                                      "上次批准的版本", "现在的文件", lineterm="", n=2))
                try:
                    blocks.insert(0, {"type": "md", "title": "和上次批准的版本比，差在哪", "open": True,
                                      "text": visible(spec_changes(json.loads(old.decode("utf-8")), ps["spec"]))[0]})
                except ValueError:
                    pass
                blocks.append({"type": "diff", "title": "和上次批准的版本比（原始 diff）", "text": visible(diff)[0]})
            else:
                blocks.insert(0, {"type": "note", "tone": "warn", "text": f"批准后文件被改过（批准时 {ps['approved_sha'][:12]}…，现在 {ps['sha'][:12]}…），上次批准的版本没留底，比不了。"})
        md = self._read(f"experiments/{ident}/protocol.md")
        if md is not None:
            blocks.append({"type": "md", "title": "protocol.md（为什么这样设计、可能污染判据的事）", "text": visible(md.decode("utf-8", "replace"))[0]})
        blocks.append({"type": "code", "title": "protocol.json 原文", "text": visible(ps["data"].decode("utf-8", "replace"))[0]})
        path = self._path(ps["rel"])
        actions = []
        if ps["approved"]:
            if self._frozen(path):
                actions.append({"id": "unfreeze", "label": "解冻（要改协议时）", "tone": "ghost",
                                "effect": "protocol.json 变回可写。改了就要重新批准，旧版下的运行不再计入结果。"})
        else:
            actions.append({"id": "approve", "label": "批准并冻结", "tone": "primary", "confirm": ident,
                            "confirm_label": f"输入协议编号 {ident} 确认",
                            "effect": "跑 tools/approve_protocol.py，记下这份文件的哈希、留底、设成只读。批准后正式实验只能按它跑。"})
        status = "已批准" if ps["approved"] else "批准后被改过，要重批" if ps["changed"] else "还没批准"
        return {"key": key, "kind": "protocol", "title": ps["spec"].get("title") or ident, "subtitle": f"实验协议 {ident} · {status}",
                "why": town_todo.GATE_NOTES["protocol"][0], "impact": town_todo.GATE_NOTES["protocol"][1],
                "blocks": blocks, "actions": actions, "sha": ps["sha"], "frozen": self._frozen(path), "hash": ps["sha"]}

    def _approve_protocol(self, key, ident, sha, room=None) -> dict:
        ps = self._protocol_state(ident)
        if ps["sha"] != sha:
            raise ChatError(409, "协议刚刚变了，看一眼新的再批", "stale_view")
        argv = [sys.executable, "-I", "tools/approve_protocol.py", ps["rel"], "--note", SESSION_TAG]
        code, output = self._run_tty(argv, prompt="确认批准", answer=ident)
        after = self._protocol_state(ident)
        self._log(key, "approve", protocol=ident, shown=sha, code=code, recorded=after["approved_sha"])
        if code != 0:
            raise ChatError(400, f"批准脚本没批：{output[-1500:]}", "script_refused", {"output": output})
        if after["approved_sha"] != sha:
            raise ChatError(500, f"批准记录里的哈希和你看到的对不上（记录 {str(after['approved_sha'])[:12]}…，你看到 {sha[:12]}…）：文件可能在批准那一刻被改了，别回卡片，先问 Claude。", "hash_mismatch", {"output": output})
        self._snapshot(ident, sha, after["spec"])
        frozen = self._set_frozen(self._path(ps["rel"]), True)
        notes = [] if frozen else ["protocol.json 没设成只读（这台机器不支持）"]
        missed = self._note_docs(room, "决定", f"批准协议 {ident}（{SESSION_TAG}）", [f"sha256 {sha[:16]}…；留底在小镇状态目录；protocol.json 已设只读", "批准记录在 Auto-Agent 的 experiments/ 下"])
        if missed:
            notes.append(missed)
        return {"output": output, "notes": notes, "message": f"已批准 {ident}，文件设成只读了。中台半分钟内会推卡片。"}

    # ---------- 中台卡片 ----------

    def _card_view(self, key, card) -> dict:
        options = [o for o in card.get("options") or [] if isinstance(o, str) and o.strip()] or ["同意", "拒绝"]
        body = card.get("body") or ""
        blocks = [{"type": "code", "title": "中台要做的事", "open": True, "text": visible(body)[0]}] if body else []
        return {"key": key, "kind": "card", "title": card.get("title") or f"卡片 #{card.get('id')}", "subtitle": f"中台卡片 #{card.get('id')}",
                "why": town_todo.GATE_NOTES["hub"][0], "impact": town_todo.GATE_NOTES["hub"][1], "blocks": blocks,
                "actions": [{"id": "answer", "label": option, "tone": "primary" if option == "同意" else "ghost", "choice": option,
                             "effect": None} for option in options if not option.startswith("-")],
                "sha": sha_bytes(card.get("id"), card.get("title"), json.dumps(options, ensure_ascii=False), body), "card_id": card.get("id")}

    def _answer_card(self, key, card, option, protocol=None) -> dict:
        options = card.get("options") or ["同意", "拒绝"]
        if option not in options or option.startswith("-"):
            raise ChatError(409, "这个选项不在卡片上了，刷新一下", "stale_view")
        code, output = self._run_tty([sys.executable, "-I", "hub/hub.py", "decide", str(card["id"]), option], timeout=30)
        ps = self._protocol_state(protocol) if protocol else None
        self._log(key, "answer", card=card["id"], choice=option, code=code, protocol=protocol, protocol_sha=ps["sha"] if ps else None)
        if code != 0:
            raise ChatError(400, f"中台没收下：{output[-600:]}", "script_refused", {"output": output})
        return {"output": output, "message": output.splitlines()[-1] if output else "回复了"}

    # ---------- 简报 ----------

    def _brief_view(self, key, rel) -> dict:
        data = self._read(rel)
        if data is None:
            raise ChatError(409, f"找不到 {rel}", "gone")
        text = data.decode("utf-8", "replace")
        status = brief_status(text) or "读不出状态"
        done = status.startswith(BRIEF_DONE)
        questions = [] if done else brief_questions(text)
        actions = [] if done else [{"id": "confirm", "label": "确认简报", "tone": "primary",
                                    "effect": "状态改成已批准，回答原样写进简报；从此核心洞察、假设、放弃条件、成功标准、决策权都冻结。回答另外记进项目的 DECISIONS。"}]
        title = next((line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("#")), rel)
        return {"key": key, "kind": "brief", "title": title, "subtitle": f"{rel} · {status[:40]}", "why": town_todo.GATE_NOTES["brief"][0],
                "impact": town_todo.GATE_NOTES["brief"][1], "questions": questions,
                "blocks": [{"type": "md", "title": "简报全文", "text": visible(text)[0]}], "actions": actions,
                "sha": sha_bytes(data), "rel": rel}

    def _confirm_brief(self, key, rel, sha, answers, room=None) -> dict:
        data = self._read(rel)
        if data is None or sha_bytes(data) != sha:
            raise ChatError(409, "简报刚刚变了，看一眼新的再确认", "stale_view")
        text = data.decode("utf-8")
        questions = brief_questions(text)
        picked = {}
        rows = answers if isinstance(answers, list) else []
        for q in questions:
            row = next((a for a in rows if isinstance(a, dict) and a.get("n") == q["n"]), None) or {}
            choice = row.get("choice") if isinstance(row.get("choice"), str) and row.get("choice") in q["options"] else None
            words = town_chat.scrub_reply(row.get("text")).strip() if isinstance(row.get("text"), str) else ""
            if len(words) > MAX_ANSWER_CHARS:
                raise ChatError(400, f"第 {q['n']} 题写得太长了（最多 {MAX_ANSWER_CHARS} 字）", "too_large")
            if not choice and not words:
                raise ChatError(400, f"第 {q['n']} 题还没答：选一个或者写几句", "need_answer")
            picked[q["n"]] = {"choice": choice, "text": " ".join(words.split())}
        now = self.now_fn()
        stamp, day = self._stamp(now), now.date().isoformat()
        who = os.environ.get("USER") or "用户"
        try:
            new_text = confirm_brief_text(text, questions, picked, stamp, day, who)
        except ValueError as exc:
            raise ChatError(409, f"简报的格式认不出来，什么都没改：{exc}", "brief_format") from None
        self._write(self._path(rel), new_text.encode("utf-8"))
        self._log(key, "confirm_brief", rel=rel, shown=sha, answers={str(k): v for k, v in picked.items()},
                  written=sha_bytes(new_text.encode("utf-8")))
        words = "\n".join(f"第 {q['n']} 题（{q['question']}）：" + "；".join(x for x in (picked[q['n']]["choice"], picked[q['n']]["text"]) if x)
                          for q in questions)
        notes = []
        if questions and room:
            missed = self._record_decision(room, f"desk:{key}", f"确认研究简报 {rel}，回答第 11 节的问题", [], None, words,
                                           "用户已经在审批台确认了简报，状态改成已批准，回答原样写进了简报。这一轮把这些回答记进 docs。")
            if missed:
                notes.append(missed)
        elif room:
            missed = self._note_docs(room, "决定", f"确认简报 {rel}（{SESSION_TAG}）", ["状态改成已批准"])
            if missed:
                notes.append(missed)
        return {"notes": notes, "message": "简报确认了。"}

    def _stamp(self, now) -> str:
        try:
            local, _, _ = town_chat.record_times(self.chat.aware(now))
            return local
        except Exception:  # noqa: BLE001  只是显示用的时间
            return now.strftime("%Y-%m-%d %H:%M")

    # ---------- 陈述 ----------

    def _statement_view(self, key, ident, package) -> dict:
        data = self._read(package)
        if data is None:
            raise ChatError(409, f"找不到 {package}", "gone")
        text = data.decode("utf-8", "replace")
        blocks = [{"type": "md", "title": "审批包", "open": True, "text": visible(text)[0]}]
        actions, parts, problem = [], [data], None
        try:
            args = statement_args(text)
            statement = args[args.index("--statement") + 1] if "--statement" in args else None
            lean = self._read(statement) if statement else None
            if lean is None:
                raise ValueError(f"找不到陈述文件 {statement}")
            parts.append(lean)
            blocks.append({"type": "code", "title": f"Lean 陈述原文（{statement}）", "open": True, "text": visible(lean.decode("utf-8", "replace"))[0]})
            actions.append({"id": "approve", "label": "批准并冻结", "tone": "primary", "confirm": ident, "confirm_label": f"输入陈述编号 {ident} 确认",
                            "effect": "跑 tools/approve_statement.py，记下陈述和依赖的哈希。批准后这些文件冻结，证明都针对这句话。"})
        except (ValueError, ChatError) as exc:
            problem = f"审批台批不了这一份：{getattr(exc, 'message', exc)}。到终端里运行包里最后一节的命令。"
            blocks.insert(0, {"type": "note", "tone": "warn", "text": problem})
        return {"key": key, "kind": "statement", "title": next((line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("#")), ident),
                "subtitle": f"Lean 陈述 {ident} · {package}", "why": town_todo.GATE_NOTES["statement"][0], "impact": town_todo.GATE_NOTES["statement"][1],
                "blocks": blocks, "actions": actions, "sha": sha_bytes(*parts), "package": package, "ident": ident}

    def _approve_statement(self, key, ident, view) -> dict:
        text = self._read(view["package"]).decode("utf-8", "replace")
        args = statement_args(text)
        if "--id" not in args or args[args.index("--id") + 1] != ident:
            raise ChatError(409, "审批包里的编号和这件待办对不上", "stale_view")
        code, output = self._run_tty([sys.executable, "-I", "tools/approve_statement.py", *args, "--note", SESSION_TAG],
                                     prompt="确认批准", answer="y", timeout=120)
        self._log(key, "approve_statement", ident=ident, shown=view["sha"], code=code)
        if code != 0:
            raise ChatError(400, f"批准脚本没批：{output[-1500:]}", "script_refused", {"output": output})
        return {"output": output, "message": f"已批准陈述 {ident}。"}

    # ---------- 接入流程 ----------

    def _flows_spec(self) -> list:
        data = self._json(MANIFEST)
        rows = data.get("flows") if isinstance(data, dict) else None
        out = []
        for flow in rows or []:
            if not isinstance(flow, dict) or not isinstance(flow.get("protocol"), str) or not town_todo.SAFE_NAME.fullmatch(flow["protocol"]):
                continue
            steps = [s for s in flow.get("steps") or [] if isinstance(s, dict) and s.get("kind") in STEP_KINDS and isinstance(s.get("id"), str)]
            if steps:
                out.append({**flow, "steps": steps})
        return out

    @staticmethod
    def _step_key(flow, step) -> str:
        return f"flow:{flow['protocol']}:{step['id']}"

    def _find_step(self, key):
        match = re.fullmatch(r"flow:([^:]+):([^:]+)", key)
        if not match:
            return None, None
        for flow in self._flows_spec():
            if flow["protocol"] == match.group(1):
                for step in flow["steps"]:
                    if step["id"] == match.group(2):
                        return flow, step
        return None, None

    def _brief_rel(self, flow) -> str:
        ps = self._protocol_state(flow["protocol"])
        rel = ps["spec"].get("brief")
        if not isinstance(rel, str) or not re.fullmatch(r"research/briefs/[\w.-]+\.md", rel):  # 确认简报要写这个文件，只认简报目录
            raise ChatError(409, "协议的 brief 字段要写 research/briefs/ 下的文件", "gone")
        return rel

    def _flow_cards(self, flow, state) -> list:
        return [c for c in (state.get("decisions") or {}).get("open") or []
                if isinstance(c.get("title"), str) and flow["protocol"] in c["title"]]

    def _runner_state(self, flow, step) -> dict:
        ident = flow["protocol"]
        config = self._read(step.get("config") or f"{PATCH_DIR}/{ident}-runner.json")
        wanted = {name: self._read(f"{TEMPLATE_DIR}/{name}") for name in RUNNER_FILES}
        wanted["runner.json"] = config
        folder = self.root / "experiments" / ident / "runner"
        missing = [name for name, data in wanted.items() if data is None]
        have = {}
        for name in wanted:
            try:
                have[name] = (folder / name).read_bytes()
            except OSError:
                have[name] = None
        differs = [name for name in wanted if have[name] is not None and have[name] != wanted[name]]
        absent = [name for name in wanted if have[name] is None]
        return {"wanted": wanted, "missing": missing, "differs": differs, "absent": absent, "folder": folder,
                "sha": sha_bytes(*[wanted[name] or b"" for name in sorted(wanted)])}

    def _status(self, flow, step, state) -> dict:
        """这一步现在怎样：只看真实文件和这里的记录。status 是 done、skipped、todo（等你）、waiting（等别人）、problem。"""
        kind, key = step["kind"], self._step_key(flow, step)
        if self._last(key, "skip") and kind != "protocol":
            return {"status": "skipped", "note": "你跳过了"}
        if kind == "patches":
            names = [n for n in step.get("patches") or [] if isinstance(n, str)]
            info = self._patch_info(names)
            if info["applied"] is None and self._patched_here(key, names):
                return {"status": "done", "note": "在这里打过了，文件后来又改过（别的补丁或规则）"}
            if info["error"]:
                return {"status": "problem", "note": info["error"]}
            left = len(names) - info["applied"]
            if left:
                return {"status": "todo", "note": f"{left} 个补丁还没打" if len(names) > 1 else "还没打"}
            if step.get("restart_hub") and self._hub_stale():
                return {"status": "todo", "note": "补丁打上了，中台还没重启"}
            return {"status": "done", "note": "打上了"}
        if kind == "brief":
            text = (self._read(self._brief_rel(flow)) or b"").decode("utf-8", "replace")
            status = re.split(r"[（(]", brief_status(text) or "", maxsplit=1)[0].strip()
            return {"status": "done", "note": status} if status.startswith(BRIEF_DONE) else {"status": "todo", "note": status or "读不出状态"}
        if kind == "variant":
            ps = self._protocol_state(flow["protocol"])
            chosen = self._last(key, "choose")
            if ps["approved"] or (chosen and chosen.get("sha256") == ps["sha"]):
                return {"status": "done", "note": (chosen or {}).get("choice") or "现在的文件就是批准版"}
            return {"status": "todo", "note": "还没选"}
        if kind == "runner":
            rs = self._runner_state(flow, step)
            if rs["missing"]:
                return {"status": "problem", "note": f"缺模板或配置：{'、'.join(rs['missing'])}"}
            if rs["differs"]:
                return {"status": "todo", "note": f"和模板不一样：{'、'.join(rs['differs'])}"}
            return {"status": "todo", "note": "还没复制"} if rs["absent"] else {"status": "done", "note": "已复制，冻结了"}
        if kind == "remote":
            return self._remote_status(key, step)
        if kind == "agent":
            report = self._json(step.get("done_file")) if step.get("done_file") else None
            if isinstance(report, dict) and report.get("ok") is True:
                return {"status": "done", "note": str(report.get("summary") or "做完了")[:120]}
            if isinstance(report, dict) and report.get("ok") is False:
                return {"status": "problem", "note": str(report.get("summary") or "没做成")[:120]}
            return {"status": "waiting", "note": step.get("waiting") or "等 Claude 做"}
        if kind == "handover":
            return {"status": "done", "note": "记下了"} if self._last(key, "handover") else {"status": "todo", "note": "还没说"}
        if kind == "protocol":
            ps = self._protocol_state(flow["protocol"])
            if ps["approved"]:
                return {"status": "done", "note": f"已批准（{ps['sha'][:8]}…）" + ("，已设只读" if self._frozen(self._path(ps["rel"])) else "")}
            return {"status": "todo", "note": "批准后被改过，要重批" if ps["changed"] else "还没批"}
        if kind == "dryrun":
            job = self._jobs.get(key)
            if job and job["running"]:
                return {"status": "waiting", "note": "正在跑…"}
            last = self._last(key, "dryrun")
            current = self._dryrun_sign(flow, step)
            if last and last.get("ok") and last.get("sign") == current:
                return {"status": "done", "note": "通过了"}
            return {"status": "todo", "note": "上次没过" if last and last.get("sign") == current else "还没跑"}
        if kind == "card":
            ps = self._protocol_state(flow["protocol"])
            if self._flow_cards(flow, state):
                return {"status": "todo", "note": "卡片来了，等你回复"}
            answered = self._last(key, "answer")
            if answered and answered.get("protocol_sha") == ps["sha"]:
                return {"status": "done", "note": f"回复了：{answered.get('choice')}"}
            since = str((ps["record"] or {}).get("approved_at") or "")
            for card in (state.get("decisions") or {}).get("recent") or []:  # 在终端里回的也算
                if ps["approved"] and flow["protocol"] in str(card.get("title")) and str(card.get("answered_at") or "") >= since:
                    return {"status": "done", "note": f"回复了：{card.get('answer')}"}
            return {"status": "waiting", "note": "批准后半分钟内中台推卡片"}
        return {"status": "problem", "note": "认不出这一步"}

    def _patched_here(self, key, names) -> bool:
        """这几个补丁都在这一步打过。文件后来被别的补丁改过时，试着撤会撤不下来，这时不算出问题，不然后面的步骤全卡住。"""
        done = {name for row in self._events(key, "patch") for name in row.get("patches") or []}
        return set(names) <= done

    def _dryrun_sign(self, flow, step) -> str:
        ps = self._protocol_state(flow["protocol"])
        runner = next((s for s in flow["steps"] if s["kind"] == "runner"), {"id": "runner"})
        return sha_bytes(ps["sha"] or "", self._runner_state(flow, runner)["sha"])

    def flows(self, state) -> list:
        """GET /api/todo 里的 flows：每条接入流程的每一步。第一件没做完的是"现在这一步"，它后面的都点不了。
        例外：服务器上跑着的脚本（remote）不用干等，后面的步骤可以接着做，但批准协议要等它出结果。"""
        out = []
        for flow in self._flows_spec():
            steps, stuck, running = [], None, None
            for step in flow["steps"]:
                try:
                    info = self._status(flow, step, state)
                except ChatError as exc:
                    info = {"status": "problem", "note": exc.message}
                row = {"key": self._step_key(flow, step), "id": step["id"], "kind": step["kind"], "title": str(step.get("title") or step["id"]),
                       "owner": OWNERS.get(step["kind"], "你"), **info}
                if step["kind"] == "remote" and info["status"] == "waiting" and stuck is None:
                    running = row
                elif info["status"] not in ("done", "skipped"):
                    if stuck is None and not (running and step["kind"] == "protocol"):
                        stuck = row["key"]
                        row["current"] = True
                    elif stuck is None:
                        stuck = running["key"]
                        running["current"] = True
                        row["status"], row["note"] = "later", f"等「{running['title']}」跑完"
                    else:
                        row["status"], row["note"] = "later", f"等前面做完（{info['note']}）"
                steps.append(row)
            done = sum(1 for s in steps if s["status"] in ("done", "skipped"))
            current = stuck or (running["key"] if running else None)
            out.append({"protocol": flow["protocol"], "title": str(flow.get("title") or flow["protocol"]), "room": flow.get("room"),
                        "steps": steps, "done": done, "total": len(steps), "finished": current is None, "current": current})
        return out

    def annotate(self, view, state) -> dict:
        """把接入流程放进待办：已经在流程里的协议、简报、卡片不在下面再列一遍；角标加上等你的流程。"""
        flows = self.flows(state)
        hidden = set()
        for flow in self._flows_spec():
            ident = flow["protocol"]
            hidden.add(f"gate:protocol:{ident}")
            try:
                rel = self._brief_rel(flow)
                hidden.add(f"gate:brief:{Path(rel).name}")
            except ChatError:
                pass
            for card in self._flow_cards(flow, state):
                hidden.add(f"hub:{card.get('id')}")
        items = view.get("items") or []
        kept = [x for x in items if x.get("key") not in hidden]
        gone = [x for x in items if x.get("key") in hidden]
        view["items"] = kept
        counts = view.get("counts") or {}
        counts["terminal"] = sum(1 for x in kept if x.get("kind") == "terminal")
        waiting = sum(1 for f in flows if not f["finished"] and next((s for s in f["steps"] if s.get("current")), {}).get("status") in ("todo", "problem"))
        counts["flows"] = waiting
        counts["badge"] = max(0, counts.get("badge", 0) - sum(1 for x in gone if x.get("counted")) + waiting)
        view["flows"] = flows
        return view

    # ---------- 详情 ----------

    def view(self, key, state, items) -> dict:
        """一件事的详情：要批的内容、能点的按钮和 sha。"""
        if not isinstance(key, str) or not key or len(key) > 300:
            raise ChatError(400, "key 不合法")
        if key.startswith("flow:"):
            return self._flow_view(key, state)
        match = re.fullmatch(r"hub:(\d+)", key)
        if match:
            card = next((c for c in (state.get("decisions") or {}).get("open") or [] if c.get("id") == int(match.group(1))), None)
            if card is None:
                raise ChatError(409, "这张卡片已经回复过了，或者不在了", "gone")
            return self._card_view(key, card)
        match = re.fullmatch(r"gate:protocol:([A-Za-z0-9._-]+)", key)
        if match:
            return self._protocol_view(key, match.group(1))
        match = re.fullmatch(r"gate:brief:([A-Za-z0-9._-]+\.md)", key)
        if match:
            return self._brief_view(key, f"research/briefs/{match.group(1)}")
        item = next((x for x in items if x.get("key") == key), None)
        if item is None:
            raise ChatError(409, "这件事已经不在了，刷新一下", "gone")
        if item.get("gate") == "statement":
            return self._statement_view(key, item["ref"], item["commands"][0]["command"])
        if item.get("gate") == "human":
            return self._human_view(key, item)
        raise ChatError(400, "这件事不在审批台上", "bad_request")

    def _human_view(self, key, item) -> dict:
        lines = [item.get("detail")] if item.get("detail") else []
        return {"key": key, "kind": "human", "title": item["title"], "subtitle": item.get("gate_label"), "why": item.get("why_you"),
                "impact": (item.get("brief") or {}).get("impact"), "blocks": [{"type": "note", "text": x} for x in lines],
                "free_text": True, "options": item.get("options") or [], "room": item.get("room"),
                "actions": [{"id": "decide", "label": "就这样定", "tone": "primary", "effect": "你选的和写的原样存档，再交给这个项目房间的 Claude 记进 docs；只记录，不替你做别的。"}] if item.get("room") else [],
                "sha": sha_bytes(key, item["title"], json.dumps(item.get("options") or [], ensure_ascii=False))}

    def _flow_view(self, key, state) -> dict:
        flow, step = self._find_step(key)
        if step is None:
            raise ChatError(409, "这一步已经不在流程里了，刷新一下", "gone")
        row = None
        for summary in self.flows(state):
            for candidate in summary["steps"]:
                if candidate["key"] == key:
                    row = candidate
        view = self._step_detail(flow, step, row, state, key)
        view.update(key=key, step=row, flow=flow["protocol"], flow_title=str(flow.get("title") or flow["protocol"]),
                    title=str(step.get("title") or view.get("title") or step["id"]))
        for name in ("why", "impact"):
            if step.get(name):
                view[name] = str(step[name])
        if step.get("advice"):
            view["advice"] = str(step["advice"])
        locked = row["status"] == "later"
        if locked:
            view["actions"] = []
            view["locked"] = "前面的步骤没做完，这一步还点不了（顺序是定好的：批准走在规则前面，事件就没人接）。"
        elif step.get("optional") and row["status"] not in ("done", "skipped"):
            view["actions"] = list(view.get("actions") or []) + [{"id": "skip", "label": "跳过这一步", "tone": "ghost", "effect": step.get("skip_effect")}]
        return view

    def _step_detail(self, flow, step, row, state, key) -> dict:
        kind = step["kind"]
        if kind == "patches":
            return self._patches_view(step, key)
        if kind == "brief":
            return self._brief_view(key, self._brief_rel(flow))
        if kind == "variant":
            return self._variant_view(flow, step)
        if kind == "remote":
            return self._remote_view(step, key)
        if kind == "runner":
            return self._runner_view(flow, step)
        if kind == "agent":
            return self._agent_view(step)
        if kind == "handover":
            return self._handover_view(flow, step)
        if kind == "protocol":
            return self._protocol_view(key, flow["protocol"])
        if kind == "dryrun":
            return self._dryrun_view(flow, step, key)
        return self._flow_card_view(flow, step, state, key)

    def _patches_view(self, step, key) -> dict:
        names = [n for n in step.get("patches") or [] if isinstance(n, str)]
        info = self._patch_info(names)
        blocks = []
        if info["applied"] is None and self._patched_here(key, names):
            info = {**info, "error": None, "applied": len(names)}
        if info["error"]:
            blocks.append({"type": "note", "tone": "bad", "text": info["error"]})
        applied = info["applied"] or 0
        for i, name in enumerate(names):
            text = info["texts"].get(name)
            if text is None:
                continue
            state = "已打上" if i < applied else "还没打"
            blocks.append({"type": "diff", "title": f"{name}（{state}）", "text": visible(text)[0]})
        actions = []
        if not info["error"] and applied < len(names):
            restart = bool(step.get("restart_hub"))
            actions.append({"id": "apply", "label": "打上并重启中台" if restart else "打上", "tone": "primary",
                            "effect": "先在临时副本上打完、查过语法，再整批换上；打不上就什么都不改。原文件留底在小镇状态目录。"
                            + ("有任务在跑时只打补丁，不重启。" if restart else "")})
        elif not info["error"] and step.get("restart_hub") and self._hub_stale():
            actions.append({"id": "restart", "label": "重启中台", "tone": "primary", "effect": "launchctl kickstart -k。有任务在跑时不重启。"})
        return {"kind": "patches", "subtitle": "改：" + "、".join(info["targets"]), "blocks": blocks, "actions": actions,
                "sha": sha_bytes(*[info["texts"].get(n, "") for n in names])}

    def _variant_view(self, flow, step) -> dict:
        ps = self._protocol_state(flow["protocol"])
        base = (self._snapshot_copy(flow["protocol"], ps["approved_sha"]) if ps["approved_sha"] else None) or ps["data"] or b"{}"
        against = "上次批准的版本" if ps["approved_sha"] and self._snapshot_copy(flow["protocol"], ps["approved_sha"]) else "现在的文件"
        parts, options, blocks = [ps["sha"] or ""], [], []
        for option in step.get("options") or []:
            if not isinstance(option, dict) or not isinstance(option.get("label"), str):
                continue
            data = self._read(option.get("file")) if option.get("file") else None
            if data is None:
                blocks.append({"type": "note", "tone": "bad", "text": f"找不到候选文件：{option.get('file')}"})
                continue
            sha = hashlib.sha256(data).hexdigest()
            parts.append(data)
            options.append({"label": option["label"], "effect": option.get("effect"), "recommended": option.get("recommended") is True, "sha": sha[:12]})
            try:
                text = spec_changes(json.loads(base.decode("utf-8")), json.loads(data.decode("utf-8")))
            except ValueError:
                text = "（候选文件读不出来）"
            blocks.append({"type": "md", "title": f"「{option['label']}」和{against}比，差在哪", "open": not blocks, "text": visible(text)[0]})
        actions = [{"id": "choose", "label": "用选中的这一版", "tone": "primary",
                    "effect": "把选中的版本写成 protocol.json（还没批准，下面批准那一步才算）。"}] if options and not ps["approved"] else []
        return {"kind": "variant", "subtitle": f"协议 {flow['protocol']}", "options_full": options, "blocks": blocks, "actions": actions, "sha": sha_bytes(*parts)}

    def _choose_variant(self, key, flow, step, choice, room) -> dict:
        option = next((o for o in step.get("options") or [] if isinstance(o, dict) and o.get("label") == choice), None)
        if option is None:
            raise ChatError(409, "这个选项不在了，刷新一下", "stale_view")
        data = self._read(option.get("file"))
        if data is None:
            raise ChatError(409, "候选文件不见了", "gone")
        try:
            spec = json.loads(data.decode("utf-8"))
        except ValueError:
            raise ChatError(409, "候选文件不是合法的 JSON", "bad_candidate") from None
        if spec.get("id") != flow["protocol"]:
            raise ChatError(409, "候选文件的 id 和协议对不上", "bad_candidate")
        path = self._path(self._protocol_rel(flow["protocol"]))
        self._set_frozen(path, False)
        self._write(path, data)
        sha = hashlib.sha256(data).hexdigest()
        md = self._read(option.get("md")) if option.get("md") else None
        if md is not None:
            self._write(self._path(f"experiments/{flow['protocol']}/protocol.md"), md)
        self._log(key, "choose", choice=choice, sha256=sha)
        notes = []
        labels = [o.get("label") for o in step.get("options") or [] if isinstance(o, dict) and isinstance(o.get("label"), str)]
        missed = self._record_decision(room, f"desk:{key}", str(step.get("question") or step.get("title") or "选哪一版"), labels, choice, "",
                                       "用户已经在审批台选好了，protocol.json 已经换成这一版（还要他在审批台批准）。这一轮把这个决定记进 docs。")
        if missed:
            notes.append(missed)
        return {"notes": notes, "message": f"protocol.json 换成了这一版（{sha[:8]}…），还没批准。"}

    def _runner_view(self, flow, step) -> dict:
        rs = self._runner_state(flow, step)
        blocks = []
        if rs["missing"]:
            blocks.append({"type": "note", "tone": "bad", "text": f"缺：{'、'.join(rs['missing'])}"})
        config = rs["wanted"].get("runner.json")
        if config is not None:
            blocks.append({"type": "code", "title": "runner.json（这条协议跑在哪、用哪个环境）", "open": True, "text": visible(config.decode("utf-8", "replace"))[0]})
        lines = [f"{name}  {hashlib.sha256(rs['wanted'][name] or b'').hexdigest()[:16]}…" for name in RUNNER_FILES]
        blocks.append({"type": "code", "title": "从模板复制的文件（sha256）", "text": "\n".join(lines)})
        actions = []
        if not rs["missing"] and (rs["absent"] or rs["differs"]):
            replace = bool(rs["differs"])
            actions.append({"id": "copy", "label": "用模板覆盖" if replace else "复制 runner", "tone": "primary",
                            "effect": f"写进 experiments/{flow['protocol']}/runner/。写完 Agent 就改不了它了（冻结）。" + ("旧文件留底在小镇状态目录。" if replace else "")})
        return {"kind": "runner", "subtitle": f"experiments/{flow['protocol']}/runner/", "blocks": blocks, "actions": actions, "sha": rs["sha"]}

    def _copy_runner(self, key, flow, step) -> dict:
        rs = self._runner_state(flow, step)
        if rs["missing"]:
            raise ChatError(409, f"缺：{'、'.join(rs['missing'])}", "gone")
        ident = flow["protocol"]
        with tempfile.TemporaryDirectory(prefix="town-desk-") as tmp:
            folder = Path(tmp) / "experiments" / ident / "runner"
            folder.mkdir(parents=True)
            for name, data in rs["wanted"].items():
                (folder / name).write_bytes(data)
            code, output = self._run([sys.executable, "-I", str(folder / "worker.py"), "shellvars"], timeout=20)
        if code != 0:
            raise ChatError(400, f"runner.json 没过校验，什么都没写：{output[-600:]}", "bad_runner", {"output": output})
        backup = self.state_dir / "backups" / f"{self.now_fn():%Y%m%d-%H%M%S}-runner-{ident}"
        for name in rs["differs"]:
            backup.mkdir(parents=True, exist_ok=True)
            shutil.copy2(rs["folder"] / name, backup / name)
        for name, data in rs["wanted"].items():
            self._write(rs["folder"] / name, data)
        self._log(key, "copy_runner", protocol=ident, sign=rs["sha"], replaced=rs["differs"])
        missed = self._note_docs(flow.get("room"), "整理", f"runner 复制好了（{SESSION_TAG}）", [f"experiments/{ident}/runner/ 来自模板，已冻结"])
        return {"notes": [missed] if missed else [], "message": "runner 复制好了，校验过了。"}

    # ----- 在服务器上跑一个脚本（你看过脚本、点了才跑；Agent 不能自己起） -----

    def _remote_spec(self, step) -> tuple:
        host, folder, status_file = step.get("host"), step.get("remote_dir"), step.get("status_file")
        if not isinstance(host, str) or not SSH_HOST.fullmatch(host):
            raise ChatError(409, "host 要写 ssh 别名", "bad_remote")
        for path in (folder, status_file):
            if not isinstance(path, str) or not REMOTE_PATH.fullmatch(path) or ".." in path.split("/"):
                raise ChatError(409, "remote_dir、status_file 写得不合规", "bad_remote")
        if not folder.startswith("/"):
            raise ChatError(409, "remote_dir 要写绝对路径", "bad_remote")
        script = self._read(step.get("script"))
        if script is None:
            raise ChatError(409, f"找不到脚本：{step.get('script')}", "gone")
        return host, folder, status_file, script

    def _remote_read(self, host, folder, status_file):
        """读服务器上的状态文件。连不上返回 None。"""
        code, output = self._run([*self.ssh_cmd, host, f"cat {shlex.quote(folder + '/' + status_file)} 2>/dev/null || true"], timeout=30)
        if code != 0:
            return None
        return "\n".join(line for line in output.splitlines() if not line.startswith("**"))  # ssh 的提示行

    @staticmethod
    def _remote_verdict(text):
        """状态文件的结论：还没 finished 是 None；finished 了每一行 rc=0 才算过。"""
        lines = text.splitlines()
        if "finished" not in lines:
            return None
        codes = re.findall(r"\brc=(-?\d+)", text)
        return bool(codes) and all(code == "0" for code in codes)

    def _remote_settle(self, key, step, text) -> None:
        verdict = self._remote_verdict(text)
        if verdict is None or (self._last(key, "remote_done") or {}).get("run") == self._remote_run(key):
            return
        self._log(key, "remote_done", ok=verdict, run=self._remote_run(key), output=text[-6000:], sign=self._remote_sign(step))

    def _remote_run(self, key):
        started = self._last(key, "remote_start")
        return started.get("run") if started else None

    def _remote_sign(self, step) -> str:
        return sha_bytes(step.get("host"), step.get("remote_dir"), self._read(step.get("script")) or b"")

    def _remote_status(self, key, step) -> dict:
        job = self._jobs.get(key)
        if job and job["running"]:
            return {"status": "waiting", "note": "在服务器上跑（不用等，好了这里会变）"}
        started, done = self._last(key, "remote_start"), self._last(key, "remote_done")
        if started and (not done or done.get("run") != started.get("run")):
            return {"status": "waiting", "note": "起过了，还没看到结果（小镇可能重启过：点进去看一眼）"}
        if done and done.get("sign") == self._remote_sign(step):
            if done.get("ok"):
                return {"status": "done", "note": "跑通了"}
            return {"status": "problem", "note": "有的没跑通，点进去看"}
        return {"status": "todo", "note": "还没跑"}

    def _remote_view(self, step, key) -> dict:
        host, folder, status_file, script = self._remote_spec(step)
        job = self._jobs.get(key)
        started, done = self._last(key, "remote_start"), self._last(key, "remote_done")
        settled = bool(done and started and done.get("run") == started.get("run"))
        if started and not settled and not (job and job["running"]):  # 小镇重启过：看一眼服务器
            text = self._remote_read(host, folder, status_file)
            if text is not None:
                self._remote_settle(key, step, text)
                done = self._last(key, "remote_done")
                settled = bool(done and done.get("run") == started.get("run"))
                job = {"running": not settled, "ok": done.get("ok") if settled else None, "lines": text.splitlines()}
        if job:
            shown = {"running": job["running"], "ok": job["ok"], "output": "\n".join(job["lines"])}
        elif settled:
            shown = {"running": False, "ok": done.get("ok"), "output": done.get("output") or ""}
        else:
            shown = None
        actions = []
        if not (shown and shown["running"]):
            actions.append({"id": "remote", "label": f"在 {host} 上跑", "tone": "primary",
                            "effect": "把上面这个脚本原样送到服务器，在后台跑，马上回来；不用等。"})
        return {"kind": "remote", "subtitle": f"机器 {host}，目录 {folder}", "job": shown,
                "blocks": [{"type": "code", "title": "要跑的脚本（原文）", "open": True, "text": visible(script.decode("utf-8", "replace"))[0]}],
                "actions": actions, "sha": sha_bytes(script, host, folder, status_file)}

    def _start_remote(self, key, step) -> dict:
        host, folder, status_file, script = self._remote_spec(step)
        run = os.urandom(4).hex()
        remote = (f"mkdir -p {shlex.quote(folder)} && cat > {shlex.quote(folder + '/desk-run-' + run + '.sh')} && cd {shlex.quote(folder)} && "
                  f"(setsid nohup bash {shlex.quote('desk-run-' + run + '.sh')} > /dev/null 2>&1 < /dev/null &) ; echo started")
        try:
            result = subprocess.run([*self.ssh_cmd, host, remote], input=script, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
                                    env=self._env(), cwd=self.root)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ChatError(502, f"连不上 {host}：{type(exc).__name__}", "ssh_failed") from None
        output = tty_clean(result.stdout)
        if result.returncode != 0 or "started" not in output:
            raise ChatError(502, f"没起来（退出码 {result.returncode}）：{output[-300:]}", "ssh_failed", {"output": output})
        self._log(key, "remote_start", run=run, host=host, script=step.get("script"), sign=self._remote_sign(step))
        job = {"running": True, "ok": None, "lines": ["起来了，等第一条结果…"]}
        self._jobs[key] = job
        threading.Thread(target=self._remote_watch, args=(key, step, job), daemon=True, name="desk-remote").start()
        return {"message": f"在 {host} 上起了。不用等，好了这一步会变；可以先关掉。"}

    def _remote_watch(self, key, step, job) -> None:
        host, folder, status_file, _ = self._remote_spec(step)
        deadline = time.monotonic() + REMOTE_MAX_S
        while time.monotonic() < deadline:
            time.sleep(self.remote_poll_s)
            text = self._remote_read(host, folder, status_file)
            if text is None:
                continue
            if text:
                job["lines"] = text.splitlines()
            verdict = self._remote_verdict(text)
            if verdict is not None:
                self._remote_settle(key, step, text)
                job["ok"], job["running"] = verdict, False
                return
        job["lines"].append("等了 8 小时还没结束，不等了；服务器上的进程没动")
        job["running"] = False
        job["ok"] = False

    def _agent_view(self, step) -> dict:
        report = self._json(step.get("done_file")) if step.get("done_file") else None
        blocks = []
        if isinstance(report, dict):
            blocks.append({"type": "code", "title": "Claude 的报告", "open": True, "text": visible(json.dumps(report, ensure_ascii=False, indent=2))[0]})
        return {"kind": "agent", "subtitle": "这一步 Claude 做，不用你动手", "blocks": blocks, "actions": [], "sha": sha_bytes(json.dumps(report or {}, ensure_ascii=False))}

    def _handover_view(self, flow, step) -> dict:
        sessions = []
        for row in step.get("sessions") or []:
            if not isinstance(row, dict) or not isinstance(row.get("session"), str):
                continue
            is_open = town_chat.session_open_elsewhere(row["session"])
            sessions.append({"name": str(row.get("name") or row["session"][:8]), "room": row.get("room"), "session8": row["session"][:8],
                             "open_elsewhere": is_open})
        say = str(step.get("say") or "")
        return {"kind": "handover", "subtitle": f"协议 {flow['protocol']}", "say": say, "sessions": sessions,
                "blocks": [], "actions": [{"id": "handover", "label": "记下交接", "tone": "primary",
                                           "effect": "记进项目的 LOG：这条线归中台了，别的会话不再起它的作业。已经开着的会话要读了 docs 才知道；要马上生效，点上面的按钮把这句话打进那段会话，回车你按。"}],
                "sha": sha_bytes(say, json.dumps([s["session8"] for s in sessions]))}

    def handover_target(self, key, index) -> tuple:
        """接入流程里交接这一步：第 index 个会话的 (房间, 会话编号, 要说的话)。开终端用（server.py）。"""
        flow, step = self._find_step(key if isinstance(key, str) else "")
        if step is None or step["kind"] != "handover":
            raise ChatError(409, "这一步不在了，刷新一下", "gone")
        rows = [r for r in step.get("sessions") or [] if isinstance(r, dict) and isinstance(r.get("session"), str)]
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(rows):
            raise ChatError(400, "没有这个会话", "bad_request")
        return rows[index].get("room"), rows[index]["session"], str(step.get("say") or "")

    def _dryrun_view(self, flow, step, key) -> dict:
        ident = flow["protocol"]
        job = self._jobs.get(key)
        last = self._last(key, "dryrun")
        blocks = [{"type": "note", "text": "依次跑：sync（把代码和协议推到服务器的协议目录）、preflight（只读检查）、急停实测（建 portfolio/STOP_ALL，确认 start 起不来，再拿掉）。不起任何作业。"}]
        if self.root.joinpath(STOP_ALL).exists():
            blocks.append({"type": "note", "tone": "warn", "text": "portfolio/STOP_ALL 现在就在：所有 runner 都不起新作业。它要是你建的就留着；干跑不碰它。"})
        output = job["lines"] if job else None
        return {"kind": "dryrun", "subtitle": f"experiments/{ident}/runner/remote.sh", "blocks": blocks,
                "job": {"running": job["running"], "ok": job["ok"], "output": "\n".join(output)} if job else
                ({"running": False, "ok": last.get("ok"), "output": last.get("output") or ""} if last else None),
                "actions": [] if job and job["running"] else [{"id": "dryrun", "label": "开始干跑", "tone": "primary", "effect": "第一次碰真服务器：只写协议目录，不起作业。"}],
                "sha": self._dryrun_sign(flow, step)}

    def _start_dryrun(self, key, flow, step):
        if not self._busy.acquire(blocking=False):
            raise ChatError(409, "上一个动作还没做完", "busy")
        job = {"running": True, "ok": None, "lines": []}
        self._jobs[key] = job
        threading.Thread(target=self._dryrun, args=(key, flow, step, job), daemon=True, name="desk-dryrun").start()
        return {"message": "开始干跑了", "job": True}

    def _dryrun(self, key, flow, step, job) -> None:
        ident, ok = flow["protocol"], False
        script = f"experiments/{ident}/runner/remote.sh"

        def run(title, *args, timeout=300.0):
            job["lines"].append(f"== {title}")
            code, output = self._run(["/bin/bash", script, *args], timeout=timeout)
            job["lines"].extend(output.splitlines()[-40:])
            job["lines"].append(f"（退出码 {code}）")
            return code, output

        stop = self.root / STOP_ALL
        made = False
        try:
            code, _ = run("sync", "sync")
            good = code == 0
            code, _ = run("preflight", "preflight", timeout=120.0)
            good = good and code == 0
            job["lines"].append("== 急停实测：有 portfolio/STOP_ALL 时 start 应该起不来")
            if not stop.exists():
                stop.touch()
                made = True
            code, output = run("start（应该被拦）", "start", "desk-stoptest", "desk-stoptest", timeout=60.0)
            if code == 0:
                job["lines"].append("！！start 居然起来了：马上发 halt，别回卡片")
                run("halt", "halt", timeout=60.0)
                good = False
            elif "STOP_ALL" not in output:
                job["lines"].append("！！start 没起来，但原因不是 STOP_ALL，这一项不算过")
                good = False
            else:
                job["lines"].append("急停有效：start 被 STOP_ALL 拦下了")
            ok = good
        except Exception as exc:  # noqa: BLE001  写进页面，不让线程悄悄死掉
            job["lines"].append(f"出错：{type(exc).__name__}")
        finally:
            if made:
                try:
                    stop.unlink()
                except OSError:
                    job["lines"].append("！！portfolio/STOP_ALL 删不掉：手动删，不然什么都起不来")
            job["ok"], job["running"] = ok, False
            self._log(key, "dryrun", ok=ok, sign=self._dryrun_sign(flow, step), output="\n".join(job["lines"])[-6000:])
            self._busy.release()

    def _flow_card_view(self, flow, step, state, key) -> dict:
        cards = self._flow_cards(flow, state)
        if cards:
            return self._card_view(key, cards[0])
        view = {"kind": "card", "subtitle": "中台卡片", "blocks": [{"type": "note", "text": "批准协议后，中台半分钟内推卡片（也推飞书）。卡片来了这里就能回。"}],
                "actions": [], "sha": sha_bytes(key, "no-card")}
        if self.root.joinpath(f"experiments/{flow['protocol']}/runner/remote.sh").is_file() and self._last(key, "answer"):
            view["actions"].append({"id": "status", "label": "看服务器上的进度", "tone": "ghost", "effect": "只读：remote.sh status"})
        return view

    # ---------- 动作 ----------

    def act(self, payload, state, items) -> dict:
        """POST /api/todo/desk/act。按钮和内容都由服务器重新算，sha 对不上就不动。"""
        if not isinstance(payload, dict):
            raise ChatError(400, "请求体要是 JSON 对象")
        key, action, sha = payload.get("key"), payload.get("action"), payload.get("sha")
        if not isinstance(action, str) or not isinstance(sha, str):
            raise ChatError(400, "缺 action 或 sha")
        view = self.view(key, state, items)
        allowed = [a for a in view.get("actions") or [] if a["id"] == action]
        if not allowed:
            raise ChatError(409, "这一步现在不能这样做，刷新一下", "not_allowed")
        if view.get("sha") != sha:
            raise ChatError(409, "内容刚刚变了，看一眼新的再点", "stale_view")
        spec = allowed[0]
        if spec.get("confirm") and (not isinstance(payload.get("typed"), str) or payload["typed"].strip() != spec["confirm"]):
            raise ChatError(400, f"要输入 {spec['confirm']} 才能确认", "bad_confirm")
        flow, step = self._find_step(key) if key.startswith("flow:") else (None, None)
        if action == "dryrun":
            return self._start_dryrun(key, flow, step)
        if not self._busy.acquire(blocking=False):
            raise ChatError(409, "上一个动作还没做完", "busy")
        try:
            return self._dispatch(key, action, view, payload, state, flow, step)
        finally:
            self._busy.release()

    def _dispatch(self, key, action, view, payload, state, flow, step) -> dict:
        room = flow.get("room") if flow else None
        if action == "skip":
            self._log(key, "skip")
            missed = self._note_docs(room, "决定", f"接入流程跳过一步：{step.get('title') or step['id']}（{SESSION_TAG}）", [f"协议 {flow['protocol']}"])
            return {"notes": [missed] if missed else [], "message": "跳过了"}
        if action == "apply":
            names = [n for n in step.get("patches") or [] if isinstance(n, str)]
            done = self._apply_patches(key, names)
            notes, message = [], f"打上了：{'、'.join(done)}"
            if step.get("restart_hub"):
                try:
                    message += "。" + self._restart_hub(state)
                except ChatError as exc:
                    notes.append(exc.message)
            missed = self._note_docs(room, "整理", f"打补丁：{'、'.join(done)}（{SESSION_TAG}）", [f"协议 {flow['protocol']} 的接入流程"])
            return {"notes": notes + ([missed] if missed else []), "message": message}
        if action == "restart":
            return {"message": self._restart_hub(state)}
        if action == "choose":
            return self._choose_variant(key, flow, step, payload.get("choice"), room)
        if action == "copy":
            return self._copy_runner(key, flow, step)
        if action == "remote":
            return self._start_remote(key, step)
        if action == "confirm":
            return self._confirm_brief(key, view["rel"], view["sha"], payload.get("answers"), room or self._brief_room(view["rel"]))
        if action == "handover":
            self._log(key, "handover", protocol=flow["protocol"], say=view["say"])
            missed = self._note_docs(room, "交接", f"{flow['protocol']} 这条线交给中台（{SESSION_TAG}）",
                                     [f"你在审批台点的：{view['say']}", "别的会话不再起这条协议的作业；只有中台按 runner 起"])
            return {"notes": [missed] if missed else [], "message": "交接记下了。"}
        if action == "approve":
            if view["kind"] == "statement":
                return self._approve_statement(key, view["ident"], view)
            ident = flow["protocol"] if flow else key.rsplit(":", 1)[1]
            return self._approve_protocol(key, ident, view["sha"], room)
        if action == "unfreeze":
            ident = flow["protocol"] if flow else key.rsplit(":", 1)[1]
            done = self._set_frozen(self._path(self._protocol_rel(ident)), False)
            self._log(key, "unfreeze", protocol=ident, ok=done)
            return {"message": "protocol.json 可以改了；改了要重新批准。" if done else "解冻失败"}
        if action == "answer":
            cards = (state.get("decisions") or {}).get("open") or []
            card = next((c for c in cards if c.get("id") == view.get("card_id")), None)
            if card is None:
                raise ChatError(409, "这张卡片已经回复过了", "gone")
            return self._answer_card(key, card, payload.get("choice"), flow["protocol"] if flow else None)
        if action == "decide":
            return self._decide_human(key, view, payload, state)
        if action == "status":
            code, output = self._run(["/bin/bash", f"experiments/{flow['protocol']}/runner/remote.sh", "status"], timeout=60)
            return {"output": output, "message": "服务器上的进度" if code == 0 else f"读不到（退出码 {code}）"}
        raise ChatError(400, "action 不对", "bad_request")

    def _brief_room(self, rel):
        """简报开头写着项目的家：找到它对应的房间，决定才记得进那个项目的 docs。"""
        text = (self._read(rel) or b"").decode("utf-8", "replace")
        match = re.search(r"^- 项目的家[：:][ \t]*(/[^，,\s]+)", text, re.M)
        if not match:
            return None
        return next((room["key"] for room in self.chat.rooms() if os.path.realpath(room["cwd"]) == os.path.realpath(match.group(1))), None)

    def _decide_human(self, key, view, payload, state) -> dict:
        choice = payload.get("choice") if isinstance(payload.get("choice"), str) else None
        words = payload.get("text") if isinstance(payload.get("text"), str) else ""
        if choice is not None and choice not in view.get("options"):
            raise ChatError(409, "这个选项不在了，刷新一下", "stale_view")
        if choice is None and not words.strip():
            raise ChatError(400, "选一个，或者写几句再定", "need_answer")
        self._log(key, "decide", choice=choice, words=town_chat.scrub_reply(words))
        missed = self._record_decision(view.get("room"), key, view["title"], view.get("options") or [], choice, words,
                                       "这是人工节点，用户本人在审批台定的，算正式决定，不用再让他去终端。")
        return {"notes": [missed] if missed else [], "message": "定了，正在记进项目的 docs。"}
