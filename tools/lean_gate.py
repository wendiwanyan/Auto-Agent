#!/usr/bin/env python3
"""Lean 验证关卡：确认已批准的陈述被忠实证明。

依次检查：
0. lean/ 里没有 lakefile.lean（它会顶替冻结的 lakefile.toml，lake build 时执行里面的代码；有就直接判失败，不运行任何 lake 命令）
1. 工具链和 Mathlib 版本与批准时一致
2. 冻结文件（已批准的陈述，以及它依赖的项目模块）没有被改动
3. 源码里没有禁用写法；sorry、admit 只允许出现在与已批准命题无关的草稿里
4. 证明模块能编译
5. 每个命题确实定义在已批准的陈述里
6. 证出来的定理正是批准的命题，而且只依赖 Lean 的三个标准公理
7. 用工具链自带的 leanchecker 在内核里重放已批准命题依赖的每个本项目模块

用法：在项目根目录运行 python3 tools/lean_gate.py
退出码：0 全部通过；1 有检查未通过；2 环境或配置有误
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEAN_DIR = ROOT / "lean"
SRC_DIR = LEAN_DIR / "AutoResearch"
MANIFEST = LEAN_DIR / "approved.json"
GATE_DIR = LEAN_DIR / ".lake" / "gate"
ELAN_BIN = Path.home() / ".elan" / "bin"
STANDARD_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}

# 任何文件里都不允许出现
FORBIDDEN_ANYWHERE = [
    (re.compile(r"^[ \t]*(?:@\[[^\]]*\][ \t]*)?(?:(?:private|protected|noncomputable)[ \t]+)*axiom\b", re.M),
     "自定义 axiom"),
    (re.compile(r"\bnative_decide\b"), "native_decide"),
    (re.compile(r"\bdebug\.skipKernelTC\b"), "跳过内核检查的 debug.skipKernelTC"),
    (re.compile(r"\baddDeclWithoutChecking\b"), "绕过内核检查的 addDeclWithoutChecking"),
    (re.compile(r"\bimplemented_by\b"), "implemented_by"),
    (re.compile(r"@\[[^\]]*\bextern\b"), "extern"),
    (re.compile(r"\bunsafe\b"), "unsafe"),
]
# 已批准命题依赖的模块里不允许出现；其他草稿里只提醒
FORBIDDEN_IN_APPROVED = [
    (re.compile(r"\bsorry\b"), "sorry"),
    (re.compile(r"\badmit\b"), "admit"),
]
IMPORT_RE = re.compile(r"^[ \t]*(?:(?:public|private|meta)[ \t]+)*import[ \t]+(.+)$", re.M)
ERROR_RE = re.compile(r"^.*?:(\d+):\d+: error\b", re.M)
AXIOMS_RE = re.compile(r"'([^']+)' depends on axioms: \[([^\]]*)\]")
NO_AXIOMS_RE = re.compile(r"'([^']+)' does not depend on any axioms")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def strip_comments(text: str) -> str:
    """去掉 Lean 注释（块注释可以嵌套），保留换行，方便报告行号。"""
    out = []
    i, n, depth, in_string = 0, len(text), 0, False
    while i < n:
        if depth:
            if text.startswith("/-", i):
                depth += 1
                i += 2
            elif text.startswith("-/", i):
                depth -= 1
                i += 2
            else:
                if text[i] == "\n":
                    out.append("\n")
                i += 1
        elif in_string:
            out.append(text[i])
            if text[i] == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if text[i] == '"':
                in_string = False
            i += 1
        elif text.startswith("/-", i):
            depth = 1
            i += 2
        elif text.startswith("--", i):
            end = text.find("\n", i)
            i = n if end < 0 else end
        else:
            if text[i] == '"':
                in_string = True
            out.append(text[i])
            i += 1
    return "".join(out)


def module_path(module: str) -> Path:
    return LEAN_DIR.joinpath(*module.split(".")).with_suffix(".lean")


def module_name(path: Path) -> str:
    return ".".join(path.resolve().relative_to(LEAN_DIR).with_suffix("").parts)


def imports_of(path: Path) -> list[str]:
    modules = []
    for match in IMPORT_RE.finditer(strip_comments(path.read_text(encoding="utf-8"))):
        modules.extend(match.group(1).split())
    return modules


def is_project_module(module: str) -> bool:
    return module == "AutoResearch" or module.startswith("AutoResearch.")


def project_closure(modules) -> set[str]:
    """给定的模块，加上它们直接或间接导入的全部本项目模块。"""
    seen, stack = set(), list(modules)
    while stack:
        module = stack.pop()
        if module in seen or not is_project_module(module):
            continue
        seen.add(module)
        path = module_path(module)
        if path.is_file():
            stack.extend(imports_of(path))
    return seen


def current_versions() -> tuple:
    """当前的 Lean 工具链和 Mathlib 提交。"""
    toolchain_file = LEAN_DIR / "lean-toolchain"
    toolchain = toolchain_file.read_text(encoding="utf-8").strip() if toolchain_file.is_file() else None
    mathlib_rev = None
    lake_manifest = LEAN_DIR / "lake-manifest.json"
    if lake_manifest.is_file():
        for package in json.loads(lake_manifest.read_text(encoding="utf-8")).get("packages", []):
            if package.get("name") == "mathlib":
                mathlib_rev = package.get("rev")
    return toolchain, mathlib_rev


def find_lake():
    found = shutil.which("lake")
    if found:
        return found
    fallback = ELAN_BIN / "lake"
    return str(fallback) if fallback.is_file() else None


def run(cmd: list, timeout: int = 3600) -> subprocess.CompletedProcess:
    env = dict(os.environ, PATH=f"{ELAN_BIN}{os.pathsep}{os.environ.get('PATH', '')}")
    try:
        return subprocess.run(cmd, cwd=LEAN_DIR, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, returncode=-1, stdout="", stderr=f"超时（{timeout} 秒）")


def tail(text: str, lines: int = 30) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def lean_sources() -> list:
    root_module = LEAN_DIR / "AutoResearch.lean"
    return ([root_module] if root_module.is_file() else []) + sorted(SRC_DIR.rglob("*.lean"))


def write_check_file(name: str, lines: list) -> Path:
    GATE_DIR.mkdir(parents=True, exist_ok=True)
    path = GATE_DIR / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main() -> int:
    lake = find_lake()
    if lake is None:
        print("找不到 lake，请先安装 elan（Lean 的版本管理器）。")
        return 2
    try:
        entries = json.loads(MANIFEST.read_text(encoding="utf-8"))["statements"] if MANIFEST.is_file() else []
    except (ValueError, KeyError) as exc:
        print(f"{MANIFEST.relative_to(ROOT)} 格式有误：{exc}")
        return 2

    failed = False

    def ok(message):
        print(f"[通过] {message}")

    def warn(message):
        print(f"[提醒] {message}")

    def fail(message):
        nonlocal failed
        failed = True
        print(f"[失败] {message}")

    def finish() -> int:
        print("结果：" + ("有检查未通过" if failed else "全部通过"))
        return 1 if failed else 0

    print("Lean 验证关卡")
    # 0. 只认冻结的 lakefile.toml。lean/lakefile.lean 一旦存在，Lake 会优先用它（两个都在时用 lakefile.lean），
    #    而 lake build 会执行里面的任意代码。所以一律判失败，并且在这之前不运行任何 lake 命令。不分大小写：本机的磁盘不分大小写
    stray = sorted(p.name for p in LEAN_DIR.iterdir() if p.name.lower() == "lakefile.lean") if LEAN_DIR.is_dir() else []
    if stray:
        fail(f"lean/ 里有 {'、'.join(stray)}：它会顶替冻结的 lakefile.toml，lake build 时会执行里面的代码。"
             "这次没有运行任何 lake 命令；确认来历后由你本人删掉它，再重跑关卡")
        return finish()
    statement_modules = sorted({module_name(LEAN_DIR / e["statement"]) for e in entries})
    proof_modules = sorted({e["proof_module"] for e in entries})
    approved_closure = project_closure(proof_modules + statement_modules)

    # 1. 版本
    toolchain, mathlib_rev = current_versions()
    stale = [e["id"] for e in entries if (e.get("toolchain"), e.get("mathlib_rev")) != (toolchain, mathlib_rev)]
    if stale:
        fail(f"工具链或 Mathlib 版本和批准时不同，需要重新批准：{'、'.join(stale)}"
             f"（现在是 {toolchain}，Mathlib {mathlib_rev}）")
    elif entries:
        ok("工具链和 Mathlib 版本与批准时一致")

    # 2. 冻结文件
    for e in entries:
        changed = [p for p, digest in e["frozen_files"].items()
                   if not (LEAN_DIR / p).is_file() or sha256(LEAN_DIR / p) != digest]
        if changed:
            fail(f"{e['id']}：冻结文件被改动或缺失：{'、'.join(changed)}")
        else:
            ok(f"{e['id']}：冻结文件未被改动")

    # 3. 禁用写法
    blocking, drafts = [], []
    for path in lean_sources():
        text = strip_comments(path.read_text(encoding="utf-8"))
        rel = path.relative_to(LEAN_DIR)
        in_closure = module_name(path) in approved_closure
        for pattern, label in FORBIDDEN_ANYWHERE + FORBIDDEN_IN_APPROVED:
            hits = [f"{rel}:{text.count(chr(10), 0, m.start()) + 1} {label}" for m in pattern.finditer(text)]
            if (pattern, label) in FORBIDDEN_IN_APPROVED and not in_closure:
                drafts += hits
            else:
                blocking += hits
    if blocking:
        fail("发现禁用写法：\n  " + "\n  ".join(blocking))
    else:
        ok("没有发现禁用写法")
    if drafts:
        warn("这些草稿还有没完成的证明，不影响已批准的命题：\n  " + "\n  ".join(drafts))

    if not entries:
        print("还没有已批准的陈述，只做了源码扫描。")
        return finish()

    # 4. 编译。编译不过，后面的检查都没有意义
    build_failed = False
    for module in proof_modules:
        result = run([lake, "build", module])
        if result.returncode != 0:
            build_failed = True
            fail(f"编译 {module} 失败：\n{tail(result.stdout + result.stderr)}")
        else:
            ok(f"编译 {module}")
    if build_failed:
        return finish()

    # 5. 命题来自已批准的陈述：只导入陈述模块，命题名必须能解析
    lines = [f"import {m}" for m in statement_modules] + [""]
    check_at_line = {}
    for e in entries:
        for o in e["obligations"]:
            lines.append(f"#check ({o['prop']} : Prop)")
            check_at_line[len(lines)] = o
    result = run([lake, "env", "lean", str(write_check_file("GateStatements.lean", lines))])
    output = result.stdout + result.stderr
    bad_lines = {int(m.group(1)) for m in ERROR_RE.finditer(output)}
    for line, o in check_at_line.items():
        if line in bad_lines:
            fail(f"命题 {o['prop']} 不在已批准的陈述里")
    if result.returncode != 0 and not bad_lines & check_at_line.keys():
        fail(f"检查命题来源时出错：\n{tail(output)}")
    elif result.returncode == 0:
        ok("所有命题都定义在已批准的陈述里")

    # 6. 证明的类型和公理
    lines = [f"import {m}" for m in proof_modules] + [""]
    example_at_line = {}
    for e in entries:
        for o in e["obligations"]:
            lines.append(f"example : {o['prop']} := @{o['proof']}")
            example_at_line[len(lines)] = o
            lines.append(f"#print axioms {o['proof']}")
    result = run([lake, "env", "lean", str(write_check_file("GateProofs.lean", lines))])
    output = result.stdout + result.stderr
    bad_lines = {int(m.group(1)) for m in ERROR_RE.finditer(output)}
    axioms = {name: {a.strip() for a in listed.split(",") if a.strip()} for name, listed in AXIOMS_RE.findall(output)}
    axioms.update({name: set() for name in NO_AXIOMS_RE.findall(output)})
    for line, o in example_at_line.items():
        used = axioms.get(o["proof"])
        if line in bad_lines:
            fail(f"{o['proof']} 证明的不是批准的命题 {o['prop']}，或者这个定理不存在")
        elif used is None:
            fail(f"没有拿到 {o['proof']} 的公理信息：\n{tail(output)}")
        elif used - STANDARD_AXIOMS:
            fail(f"{o['proof']} 用到了非标准公理：{'、'.join(sorted(used - STANDARD_AXIOMS))}")
        else:
            ok(f"{o['proof']} 证明了 {o['prop']}，公理：{'、'.join(sorted(used)) or '无'}")
    if bad_lines - example_at_line.keys():
        fail(f"检查证明时出错：\n{tail(output)}")

    # 7. 内核重放。leanchecker 只重放目标模块新增的声明、信任它导入的模块，
    #    所以已批准命题依赖的每个本项目模块都要列出来
    prefix = run([lake, "env", "lean", "--print-prefix"]).stdout.strip()
    checker = Path(prefix) / "bin" / "leanchecker" if prefix else None
    if checker is None or not checker.is_file():
        warn("工具链里没有 leanchecker，跳过内核重放")
    else:
        modules = sorted(m for m in approved_closure if module_path(m).is_file())
        # 每个模块单独起一个进程、依次重放：每次都要把整个 Mathlib 载入内存（约 5 GB），并行容易撑爆内存
        broken = []
        for module in modules:
            result = run([lake, "env", str(checker), module])
            if result.returncode != 0:
                broken.append(f"{module}：\n{tail(result.stdout + result.stderr)}")
        if broken:
            fail("leanchecker 内核重放失败：\n" + "\n".join(broken))
        else:
            ok(f"leanchecker 在内核里重放了 {len(modules)} 个模块：{'、'.join(modules)}")

    return finish()


if __name__ == "__main__":
    sys.exit(main())
