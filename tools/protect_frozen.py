#!/usr/bin/env python3
"""Claude Code 的 PreToolUse hook：拦截对冻结文件的修改。

冻结文件包括：lean/approved.json 里登记的陈述及其依赖的项目模块、批准记录本身、
Lean 的版本配置、验证和批准脚本、Claude Code 的配置、中台每晚拉账本的脚本、采集器的探测范围和小镇配置、
驾驶引擎的代码和政策、授权书的签字记录；
采集器脚本（portfolio/bin/）、各协议的 runner（experiments/*/runner/）和用户给引擎的话（autopilot/state/inbox/）
按目录冻结，以后新建的文件也算。

这是第一道防线，挡得住顺手的修改，挡不住刻意绕过；最终以 tools/lean_gate.py 的哈希检查为准。
"""

import fnmatch
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parent.parent).resolve()
MANIFEST = ROOT / "lean" / "approved.json"
ALWAYS_FROZEN = [
    ROOT / "lean" / "approved.json",
    ROOT / "lean" / "lakefile.toml",
    ROOT / "lean" / "lakefile.lean",  # 还不存在：一旦建出来就会顶替 lakefile.toml，所以不许新建
    ROOT / "lean" / "lean-toolchain",
    ROOT / "lean" / "lake-manifest.json",
    ROOT / "tools" / "lean_gate.py",
    ROOT / "tools" / "approve_statement.py",
    ROOT / "tools" / "protect_frozen.py",
    ROOT / ".claude" / "settings.json",
    ROOT / ".claude" / "settings.local.json",
    ROOT / ".agents" / "hooks.json",
    ROOT / ".agents" / "skills.json",
    Path.home() / ".claude" / "settings.json",
    ROOT / "experiments" / "approved_protocols.json",
    ROOT / "tools" / "approve_protocol.py",
    ROOT / "tools" / "audit_runs.py",
    ROOT / "tools" / "runlog.py",
    ROOT / "tools" / "check_refs.py",
    ROOT / "tools" / "check_paper.py",
    ROOT / "CLAUDE.md",
    ROOT / "docs" / "skills-maintenance.md",
    ROOT / "hub" / "rules.json",
    ROOT / "hub" / "hub.py",
    ROOT / "hub" / "nightly_fetch.py",
    ROOT / "hub" / "watch_runs.py",
    ROOT / "portfolio" / "probe.json",
    ROOT / "town" / "config.json",
    ROOT / "town" / "desk.py",  # 审批台：替你跑批准脚本、打补丁
    ROOT / "autopilot" / "engine.py",    # 驾驶引擎：代码、政策、代批、签字、迁移
    ROOT / "autopilot" / "charter.py",
    ROOT / "autopilot" / "delegate.py",
    ROOT / "autopilot" / "migrate.py",
    ROOT / "autopilot" / "update.py",    # 给冻结文件应用更新包的脚本：只能你本人运行
    ROOT / "autopilot" / "policy.json",
    ROOT / "autopilot" / "charters" / "signed.json",  # 授权书的签字记录 autopilot/charters/signed.json：只有 charter.py sign 写
]
# 按目录冻结（相对项目根目录，按路径段匹配，不分大小写）：* 只匹配一段，结尾的 ** 匹配下面的任何文件，
# 目录里以后新建的文件也算
FROZEN_GLOBS = ["portfolio/bin/**", "experiments/*/runner/**", "autopilot/state/inbox/**", "providers/**"]
# Bash 命令里提到这些目录、又带写操作时拦截：用 Bash 在里面写新文件靠这一条
FROZEN_DIRS = re.compile(r"portfolio/bin\b|experiments/[^/\s'\"]+/runner\b|autopilot/state/inbox\b|(?<![\w.])providers(?:/|\b)", re.IGNORECASE)
# 只有用户本人能做的事：签授权书、回答红线问题、否决决定、给主管留话、补记中台任务、运行迁移
USER_ONLY = re.compile(r"charter\.py\s+(?:sign|unsign)\b|engine\.py\s+(?:answer|veto|say)\b|hub\.py\s+resolve\b"
                       r"|\bpython[0-9.]*\s[^|;&]*migrate\.py|\bpython[0-9.]*\s[^|;&]*autopilot/update\.py\s+(?:apply|rollback)\b|apply-user\.(?:py|command)\b")
# 用户按下的暂停（引擎的急停文件）只有用户能解开：Agent 可以放上，不能挪走或删掉
UNPAUSE = re.compile(r"\b(?:rm|mv|unlink|trash)\b[^|;&]*autopilot/(?:STOP\b|state/pause)")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# 会改写文件的命令；命令里同时提到冻结文件时拦截
WRITING_COMMAND = re.compile(
    r"\bsed\b[^|;&]*\s-[a-zA-Z]*i"
    r"|\bperl\b[^|;&]*\s-[a-zA-Z]*i"
    r"|\b(?:tee|mv|cp|rm|truncate|dd|ln|install|chmod|touch|rsync)\b"
    r"|\bgit\s+(?:checkout|restore|reset|rm|mv|apply|stash)\b"
    r"|\b(?:python[0-9.]*|node|ruby|perl|osascript)\b[^|;&]*\s-[a-zA-Z]*[ce]\b"
    r"|\b(?:python[0-9.]*|node|ruby|perl)\b[^|;&]*\s-\s*<<"
)
REDIRECT_TARGET = re.compile(r">>?\|?[ \t]*(['\"]?)([^\s'\";&|<>]+)\1")


def frozen_files() -> set:
    files = {p.resolve() for p in ALWAYS_FROZEN}
    try:
        for entry in json.loads(MANIFEST.read_text(encoding="utf-8")).get("statements", []):
            files.update((ROOT / "lean" / p).resolve() for p in entry.get("frozen_files", {}))
    except (OSError, ValueError, AttributeError):
        pass
    try:  # 已批准的协议（11-06 的事故：批准 3 分半后被别的会话重新生成，要等夜检才发现）
        for entry in json.loads((ROOT / "experiments" / "approved_protocols.json").read_text(encoding="utf-8")).get("protocols", []):
            files.add((ROOT / entry["file"]).resolve())
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        pass
    return files


def in_frozen_globs(path: Path) -> bool:
    """这个路径落在 FROZEN_GLOBS 的范围里（还不存在的新文件也算）。不分大小写：本机的磁盘不分大小写。"""
    text, root = str(path).lower(), str(ROOT).lower().rstrip("/") + "/"
    if not text.startswith(root):
        return False
    parts = text[len(root):].split("/")
    for pattern in FROZEN_GLOBS:
        pats = pattern.lower().split("/")
        if pats[-1] == "**":
            if len(parts) >= len(pats) and all(fnmatch.fnmatchcase(p, q) for p, q in zip(parts, pats[:-1])):
                return True
        elif len(parts) == len(pats) and all(fnmatch.fnmatchcase(p, q) for p, q in zip(parts, pats)):
            return True
    return False


def is_frozen(path: Path, frozen: set) -> bool:
    """这个路径是冻结文件（不分大小写），或者落在按目录冻结的范围里。"""
    lowered = str(path).lower()
    return path in frozen or any(lowered == str(p).lower() for p in frozen) or in_frozen_globs(path)


def glob_files() -> set:
    """按目录冻结的范围里已经有的文件（跳过 __pycache__ 和 .DS_Store）。"""
    found = set()
    for pattern in FROZEN_GLOBS:
        for folder in ROOT.glob(pattern[:-3] if pattern.endswith("/**") else pattern):
            if folder.is_dir():
                found.update(f.resolve() for f in folder.rglob("*")
                             if f.is_file() and "__pycache__" not in f.parts and f.name != ".DS_Store")
    return found


def path_names(path: Path) -> set:
    """按目录冻结的文件只按路径认：这些文件名很常见（README.md、worker.py 之类），按名字拦会误伤别处的同名文件。"""
    names = {str(path)}
    if ROOT in path.parents:
        names.add(str(path.relative_to(ROOT)))
    return names


def names_for(path: Path) -> set:
    """命令里可能指代这个文件的写法。"""
    names = {str(path)}
    if ROOT in path.parents:
        names.add(str(path.relative_to(ROOT)))
    if "Statements" in path.parts:
        names.add("/".join(path.parts[path.parts.index("Statements"):]))
    else:
        names.add(path.name)
    return names


def deny(reason: str) -> None:
    print(reason, file=sys.stderr)
    sys.exit(2)


def check(event: dict) -> None:
    tool = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or ROOT)
    frozen = frozen_files()

    if tool in EDIT_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        if target and is_frozen((cwd / target).resolve(), frozen):
            deny(f"{target} 已冻结，不能修改。需要改动时，请写成变更提案交给用户批准。")
        return
    if tool != "Bash":
        return

    command = tool_input.get("command", "")
    if "approve_statement" in command or "approve_protocol" in command or "hub.py decide" in command:
        deny("批准只能由用户本人做（小镇审批台，或者终端里运行批准脚本），Agent 不能运行。")
    if USER_ONLY.search(command):
        deny("签授权书、回答红线问题、否决决定、给主管留话、补记任务和迁移只能由用户本人做，Agent 不能运行。")
    if UNPAUSE.search(command):
        deny("引擎的暂停是用户按的，只有用户能解开，Agent 不能挪走或删掉暂停文件。")
    frozen_names = {p.name for p in frozen}
    for _, target in REDIRECT_TARGET.findall(command):
        if is_frozen((cwd / target).resolve(), frozen) or Path(target).name in frozen_names:
            deny(f"命令会写入冻结文件 {target}。如果要改的是证明文件，请用 Edit 或 Write 工具。")
    names = {name for p in frozen for name in names_for(p)}
    names |= {name for p in glob_files() for name in path_names(p)}
    mentioned = sorted(name for name in names if name in command)
    if mentioned and WRITING_COMMAND.search(command):
        deny(f"命令可能修改冻结文件（{'、'.join(mentioned)}）。只读查看请用 cat、grep 等命令；"
             "需要改动时，请写成变更提案交给用户批准。")
    folder = FROZEN_DIRS.search(command)
    if folder and WRITING_COMMAND.search(command):
        deny(f"命令可能修改冻结目录里的文件（{folder.group(0)}）。只读查看请用 cat、grep 等命令；"
             "需要改动时，请写成变更提案交给用户批准。")


def main() -> int:
    try:
        raw = sys.stdin.read()
        if raw.strip():
            check(json.loads(raw))
    except SystemExit:
        raise
    except Exception as exc:  # hook 自身出错时不阻塞正常工作
        print(f"protect_frozen.py 出错，本次未做检查：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
