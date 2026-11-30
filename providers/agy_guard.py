#!/usr/bin/env python3
"""Antigravity CLI lifecycle hook guard (PreToolUse + PreInvocation).

Defense-in-depth for Auto-Agent running under Gemini Antigravity (`agy`):
1. ALWAYS enforces `tools/protect_frozen.py` frozen files/directories, user-only
   commands, and `.agents/hooks.json` / `~/.gemini/**` protection — even in
   interactive `agy` sessions without `AUTOAGENT_AGY_POLICY`.
2. When `AUTOAGENT_AGY_POLICY` points to a per-run JSON policy created by
   `providers/antigravity_host.py`, enforces the exact Auto-Agent tool
   whitelists, path allow/deny globs, shell allow/deny rules, read-only
   reviewer restrictions, domain allowlists, and `PreInvocation` max-turns
   boundaries. Fails closed on malformed policy files.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import json
import os
import re
import shlex
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home().resolve()

# Map Antigravity native tool names (plus legacy/Claude aliases) -> logical categories.
TOOL_CATEGORIES = {
    # Read
    "read_file": "Read",
    "view_file": "Read",
    "view_file_outline": "Read",
    "view_code_item": "Read",
    "read": "Read",
    # Grep
    "grep_search": "Grep",
    "grep": "Grep",
    # Glob / directory listing
    "find_by_name": "Glob",
    "list_dir": "Glob",
    "glob": "Glob",
    # Edit
    "edit_file": "Edit",
    "replace_file_content": "Edit",
    "multi_replace_file_content": "Edit",
    "sed_file": "Edit",
    "edit": "Edit",
    "multiedit": "Edit",
    # Write
    "write_file": "Write",
    "write_to_file": "Write",
    "write": "Write",
    # Notebook
    "notebook_edit": "NotebookEdit",
    "notebookedit": "NotebookEdit",
    # Shell
    "run_command": "Bash",
    "bash": "Bash",
    # Background task inspection (only allowed when Bash is permitted)
    "manage_task": "TaskManage",
    "command_status": "TaskManage",
    "send_command_input": "TaskManage",
    # Web
    "search_web": "WebSearch",
    "websearch": "WebSearch",
    "read_url_content": "WebFetch",
    "webfetch": "WebFetch",
    # Subagents / workflows
    "invoke_subagent": "Agent",
    "define_subagent": "Agent",
    "send_message": "Agent",
    "manage_subagents": "Agent",
    "agent": "Agent",
    "task": "Agent",
    "run_workflow": "Workflow",
    "workflow": "Workflow",
    # Non-mutating progress metadata tools
    "update_focus": "Meta",
    "update_steps": "Meta",
    "task_boundary": "Meta",
    "todowrite": "TodoWrite",
}

ALWAYS_DENIED_IN_UNATTENDED = {
    "ask_question",
    "ask_permission",
    "ask_custom_permission",
    "schedule",
    "swarm",
    "call_mcp_tool",
    "list_mcp_resources",
    "read_mcp_resource",
    "generate_image",
    "delete_knowledge",
    "notebook_execution",
    "list_plugin_accounts",
    "search_marketplace",
    "open_browser_url",
    "read_browser_page",
}

PATH_KEYS = (
    "Path",
    "file_path",
    "TargetFile",
    "AbsolutePath",
    "DirectoryPath",
    "SearchPath",
    "SearchDirectory",
    "path",
    "notebook_path",
    "File",
)

EXTRA_FROZEN_PATHS = (
    ROOT / ".agents" / "hooks.json",
    ROOT / ".agents" / "skills.json",
)

EXTRA_FROZEN_PREFIXES = (
    HOME / ".gemini",
    HOME / ".claude",
    HOME / ".codex",
)

EXTRA_SHELL_WRITE_TARGETS = (
    ".agents/hooks.json",
    ".agents/skills.json",
    "~/.gemini",
    "/.gemini/",
    "autopilot/update.py",
    "apply-user.py",
    "apply-user.command",
)


def _load_protect_frozen():
    path = ROOT / "tools" / "protect_frozen.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("autoagent_protect_frozen", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _glob_to_regex(pattern: str) -> re.Pattern:
    """Convert a gitignore/Claude-style path glob (with **) to a regex (case-insensitive)."""
    out = ["^"]
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out), re.IGNORECASE)


def _expand_rule_pattern(body: str, base_dir: Path) -> str:
    """Normalize Claude rule body (`//abs`, `/abs`, `~/rel`, `rel`) to an absolute glob."""
    text = body.strip()
    if text.startswith("//"):
        return "/" + text.lstrip("/")
    if text.startswith("~/"):
        return str(HOME / text[2:])
    if text == "~":
        return str(HOME)
    if text.startswith("/"):
        return text
    return str(base_dir).rstrip("/") + "/" + text.lstrip("/")


def _path_candidates(raw_path: str, cwd: Path) -> list[str]:
    """Return both lexical normalized path and realpath (for symlink defense)."""
    if not raw_path:
        return []
    expanded = os.path.expanduser(raw_path)
    p = Path(expanded)
    if not p.is_absolute():
        p = cwd / p
    lexical = os.path.normpath(str(p))
    try:
        real = os.path.realpath(lexical)
    except OSError:
        real = lexical
    return [lexical] if real == lexical else [lexical, real]


def _matches_path_glob(rule_body: str, target_path: str, base_dir: Path, *, match_ancestors: bool = False) -> bool:
    abs_pattern = _expand_rule_pattern(rule_body, base_dir)
    regex = _glob_to_regex(abs_pattern)
    norm = os.path.normpath(target_path)
    if regex.match(norm):
        return True
    if match_ancestors:
        parts = norm.split("/")
        for idx in range(2, len(parts)):
            if regex.match("/".join(parts[:idx])):
                return True
    return False


def _parse_rules(rules: list[str]) -> tuple[set[str], dict[str, list[str]]]:
    bare: set[str] = set()
    params: dict[str, list[str]] = {}
    for raw in rules or []:
        if not isinstance(raw, str):
            continue
        item = raw.strip()
        if not item:
            continue
        if "(" in item and item.endswith(")"):
            head, rest = item.split("(", 1)
            params.setdefault(head.strip(), []).append(rest[:-1])
        else:
            bare.add(item)
    return bare, params


def _extract_paths(args: dict) -> list[str]:
    found: list[str] = []
    if not isinstance(args, dict):
        return found
    for key in PATH_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            found.append(val.strip())
    return found


def _is_extra_frozen(path_str: str) -> str | None:
    low = os.path.normpath(path_str).lower()
    for p in EXTRA_FROZEN_PATHS:
        if low == str(p.resolve()).lower() or low == str(p).lower():
            return f"{path_str} 已冻结（Antigravity hook/配置），不能修改。"
    for pref in EXTRA_FROZEN_PREFIXES:
        pref_low = str(pref).lower().rstrip("/")
        if low == pref_low or low.startswith(pref_low + "/"):
            return f"{path_str} 位于受保护的用户配置目录，不能修改。"
    return None


def _check_frozen_write(paths: list[str], cwd: Path, pf) -> str | None:
    frozen = pf.frozen_files() if pf else set()
    for raw in paths:
        for cand in _path_candidates(raw, cwd):
            extra = _is_extra_frozen(cand)
            if extra:
                return extra
            if pf and pf.is_frozen(Path(cand), frozen):
                return f"{raw} 已冻结，不能修改。需要改动时，请写成变更提案交给用户批准。"
    return None


def _check_frozen_bash(command: str, cwd: Path, pf) -> str | None:
    if pf:
        # Capture protect_frozen's SystemExit(2) cleanly without exiting the hook silently.
        orig_deny = pf.deny
        reason_box: list[str] = []

        def _capture_deny(msg: str) -> None:
            reason_box.append(msg)
            raise RuntimeError("FROZEN_DENY")

        pf.deny = _capture_deny
        try:
            pf.check({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)})
        except RuntimeError:
            return reason_box[0] if reason_box else "命令触及冻结文件或用户专属操作，已拦截。"
        finally:
            pf.deny = orig_deny
    low = command.lower()
    if pf and pf.WRITING_COMMAND.search(command):
        for target in EXTRA_SHELL_WRITE_TARGETS:
            if target in low:
                return f"命令可能修改受保护配置（{target}），已拦截。"
    for _, dest in (pf.REDIRECT_TARGET.findall(command) if pf else []):
        for cand in _path_candidates(dest, cwd):
            extra = _is_extra_frozen(cand)
            if extra:
                return extra
    return None


def _normalize_bash_pattern(pat: str) -> str:
    """Convert Claude Bash(prefix:*) and Bash(prefix *) syntax into fnmatch glob."""
    p = pat.strip()
    if p.endswith(":*"):
        return p[:-2] + "*"
    return p


def _bash_pattern_matches(pat: str, segment: str) -> bool:
    seg = " ".join(segment.strip().split())
    norm = _normalize_bash_pattern(pat)
    if fnmatch.fnmatchcase(seg, norm):
        return True
    # Allow `Bash(ls *)` to match bare `ls` as well as `ls -la`.
    if norm.endswith(" *") and seg == norm[:-2]:
        return True
    return False


def _split_shell_segments(command: str) -> tuple[list[str], bool]:
    """Split a shell command into top-level segments on &&, ||, ;, |, newline outside quotes.

    Returns (segments, has_unsafe_subshell).
    """
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i, n = 0, len(command)
    unsafe_subshell = False
    while i < n:
        ch = command[i]
        if quote is None:
            if ch == "\\" and i + 1 < n:
                buf.append(ch)
                buf.append(command[i + 1])
                i += 2
                continue
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
                i += 1
                continue
            if ch == "`" or (ch == "$" and i + 1 < n and command[i + 1] == "("):
                unsafe_subshell = True
            if ch in (";", "\n"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 1
                continue
            if ch in ("&", "|"):
                if i + 1 < n and command[i + 1] == ch:
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf = []
                    i += 2
                    continue
                if ch == "|":
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf = []
                    i += 1
                    continue
            buf.append(ch)
            i += 1
        else:
            if quote == '"' and ch == "\\" and i + 1 < n:
                buf.append(ch)
                buf.append(command[i + 1])
                i += 2
                continue
            if quote == '"' and (ch == "`" or (ch == "$" and i + 1 < n and command[i + 1] == "(")):
                unsafe_subshell = True
            if ch == quote:
                quote = None
            buf.append(ch)
            i += 1
    seg = "".join(buf).strip()
    if seg:
        segments.append(seg)
    return segments, unsafe_subshell


def _strip_leading_env_assignments(segment: str) -> str:
    """Strip harmless leading `KEY=VAL` assignments before checking command prefix."""
    s = segment.strip()
    while True:
        m = re.match(r"^[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+)\s+", s)
        if not m:
            break
        s = s[m.end():].lstrip()
    return s


def _record_denial(policy: dict, tool_name: str, args: dict, reason: str) -> None:
    log_path = policy.get("denials_log")
    if not log_path:
        return
    try:
        # Store Claude-compatible permission_denials shape (engine.py reads tool_name / tool_input).
        entry = {"tool_name": tool_name, "tool_input": args, "reason": reason}
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _out(payload: dict) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


def _deny(policy: dict | None, tool_name: str, args: dict, reason: str) -> int:
    if policy:
        _record_denial(policy, tool_name, args, reason)
    return _out({"decision": "deny", "reason": reason})


def _enforce_policy(event: dict, policy: dict, pf) -> int:
    hook_event = event.get("hookEventName") or ""

    if hook_event == "PreInvocation":
        max_turns = policy.get("max_turns")
        inv = int(event.get("invocationNum") or 0)
        if isinstance(max_turns, int) and max_turns > 0 and inv >= max_turns:
            return _out({
                "injectSteps": [{"errorMessage": {"userMessage": "AUTOAGENT_MAX_TURNS_REACHED"}}],
                "terminationBehavior": "terminate",
            })
        return _out({})

    if hook_event != "PreToolUse":
        return _out({})

    tool_call = event.get("toolCall") if isinstance(event.get("toolCall"), dict) else {}
    raw_name = str(tool_call.get("name") or "")
    low_name = raw_name.lower()
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    agent_cwd = Path(event.get("cwd") or policy.get("cwd") or ROOT).resolve()
    base_dir = Path(policy.get("cwd") or ROOT).resolve()
    guard_dir = Path(policy["guard_dir"]).resolve() if policy.get("guard_dir") else None

    # 1. Hard-block unattended-forbidden tools (browser, MCP, schedule, swarm, interactive ask, etc.)
    if low_name in ALWAYS_DENIED_IN_UNATTENDED or low_name.startswith(("browser_", "mcp_")):
        return _deny(policy, raw_name, args, f"无人值守模式禁止使用工具 {raw_name}。")

    category = TOOL_CATEGORIES.get(low_name)
    if category is None:
        return _deny(policy, raw_name, args, f"策略未放行工具 {raw_name}（默认拒绝）。")

    allow_bare, allow_params = _parse_rules(policy.get("allowed_tools") or [])
    deny_bare, deny_params = _parse_rules(policy.get("disallowed_tools") or [])
    tools_whitelist = set(policy.get("tools_whitelist") or [])
    restricted = bool(policy.get("restricted"))

    # Non-mutating UI status tools (update_focus/update_steps/task_boundary) are always safe.
    if category == "Meta":
        return _out({"decision": "auto_approve"})

    # TodoWrite is safe when explicitly in allowed_tools (or not restricted).
    if category == "TodoWrite":
        if "TodoWrite" in allow_bare:
            return _out({"decision": "auto_approve"})
        return _deny(policy, raw_name, args, "当前策略未放行 TodoWrite。")

    # 2. Enforce --tools whitelist if provided (e.g. town/chat.py readonly/edit/todo).
    if tools_whitelist:
        check_cat = "Bash" if category == "TaskManage" else category
        if check_cat not in tools_whitelist:
            return _deny(policy, raw_name, args, f"当前权限档（--tools）不允许使用 {raw_name}。")

    # 3. Enforce bare tool denials (deny beats allow).
    if category in deny_bare or raw_name in deny_bare:
        return _deny(policy, raw_name, args, f"工具 {raw_name} 在禁用名单中。")
    if category == "Write" and "Edit" in deny_bare:
        return _deny(policy, raw_name, args, "写文件已被禁用。")
    if category == "TaskManage" and "Bash" in deny_bare:
        return _deny(policy, raw_name, args, "命令执行已被禁用。")

    # 4. Guard internal temporary policy directory from ever being read or modified.
    paths = _extract_paths(args)
    if guard_dir:
        for raw in paths:
            for cand in _path_candidates(raw, agent_cwd):
                cpath = Path(cand)
                if cpath == guard_dir or guard_dir in cpath.parents:
                    return _deny(policy, raw_name, args, "禁止访问宿主内部临时策略目录。")

    # 5. Category-specific enforcement.
    if category in ("Read", "Grep", "Glob"):
        read_denies = deny_params.get("Read", [])
        read_allows = allow_params.get("Read", [])
        has_bare_read = category in allow_bare or "Read" in allow_bare
        # Check paths against Read(...) deny rules (always enforced).
        for raw in paths:
            cands = _path_candidates(raw, agent_cwd)
            for cand in cands:
                for pat in read_denies:
                    if _matches_path_glob(pat, cand, base_dir, match_ancestors=True):
                        return _deny(policy, raw_name, args, f"禁止读取受保护路径：{raw}")
            # If no bare Read/Grep/Glob allow (e.g. town/chat.py restricted room), require explicit Read(...) match.
            if not has_bare_read:
                if not read_allows:
                    return _deny(policy, raw_name, args, f"当前策略未放行读取 {raw}。")
                # Allow reading project skills when Skill is allowed.
                skills_root = str((ROOT / ".claude" / "skills").resolve()).lower()
                for cand in cands:
                    if "Skill" in allow_bare and cand.lower().startswith(skills_root + "/"):
                        continue
                    if not any(_matches_path_glob(pat, cand, base_dir, match_ancestors=False) for pat in read_allows):
                        return _deny(policy, raw_name, args, f"路径不在允许读取范围内：{raw}")
        # If restricted and Glob/Grep called without an explicit path, default target is agent_cwd — verify it is allowed.
        if not paths and not has_bare_read and read_allows:
            if not any(_matches_path_glob(pat, str(agent_cwd / "x"), base_dir) for pat in read_allows):
                return _deny(policy, raw_name, args, "默认搜索目录不在允许读取范围内。")
        if restricted and not has_bare_read and not read_allows and category not in allow_bare:
            return _deny(policy, raw_name, args, f"受限模式未放行 {raw_name}。")
        return _out({"decision": "auto_approve"})

    if category in ("Edit", "Write", "NotebookEdit"):
        if not paths:
            return _deny(policy, raw_name, args, f"{raw_name} 缺少目标路径。")
        # Always enforce frozen files first.
        frozen_err = _check_frozen_write(paths, agent_cwd, pf)
        if frozen_err:
            return _deny(policy, raw_name, args, frozen_err)
        # Deny patterns from BOTH Edit(...) and Write(...) apply to all file writes.
        write_denies = deny_params.get("Edit", []) + deny_params.get("Write", [])
        write_allows = allow_params.get("Edit", []) + allow_params.get("Write", [])
        has_bare_write = ("Edit" in allow_bare) or (category in allow_bare)
        for raw in paths:
            cands = _path_candidates(raw, agent_cwd)
            for cand in cands:
                for pat in write_denies:
                    if _matches_path_glob(pat, cand, base_dir, match_ancestors=True):
                        return _deny(policy, raw_name, args, f"目标路径在禁止修改名单中：{raw}")
            if not has_bare_write:
                if not write_allows:
                    return _deny(policy, raw_name, args, f"当前策略为只读或未放行修改：{raw}")
                # Every candidate (both lexical and symlink realpath) must match an allow rule!
                for cand in cands:
                    if not any(_matches_path_glob(pat, cand, base_dir, match_ancestors=False) for pat in write_allows):
                        return _deny(policy, raw_name, args, f"目标路径不在允许修改范围内：{raw}")
        return _out({"decision": "auto_approve"})

    if category == "Bash":
        command = str(args.get("CommandLine") or args.get("command") or "").strip()
        if not command:
            return _deny(policy, raw_name, args, "空命令已拦截。")
        # 1. Always run protect_frozen Bash checks.
        frozen_err = _check_frozen_bash(command, agent_cwd, pf)
        if frozen_err:
            return _deny(policy, raw_name, args, frozen_err)
        # 2. Check redirects against Edit/Write deny patterns too.
        write_denies = deny_params.get("Edit", []) + deny_params.get("Write", [])
        if pf and write_denies:
            for _, dest in pf.REDIRECT_TARGET.findall(command):
                for cand in _path_candidates(dest, agent_cwd):
                    for pat in write_denies:
                        if _matches_path_glob(pat, cand, base_dir, match_ancestors=True):
                            return _deny(policy, raw_name, args, f"命令重定向目标在禁止修改名单中：{dest}")
        # 3. Check Bash(...) deny patterns against full command and each segment.
        bash_denies = deny_params.get("Bash", [])
        bash_allows = allow_params.get("Bash", [])
        segments, unsafe_subshell = _split_shell_segments(command)
        for pat in bash_denies:
            if _bash_pattern_matches(pat, command):
                return _deny(policy, raw_name, args, f"命令命中禁止规则 Bash({pat})。")
            for seg in segments:
                cleaned_seg = _strip_leading_env_assignments(seg)
                if _bash_pattern_matches(pat, seg) or _bash_pattern_matches(pat, cleaned_seg):
                    return _deny(policy, raw_name, args, f"子命令命中禁止规则 Bash({pat})。")
        # 4. Check allow rules.
        if "Bash" in allow_bare:
            return _out({"decision": "auto_approve"})
        if not bash_allows:
            return _deny(policy, raw_name, args, "当前策略未放行任何命令执行。")
        if unsafe_subshell:
            return _deny(policy, raw_name, args, "无人值守策略不允许命令替换（$(...) 或反引号），请拆成明确命令。")
        if not segments:
            return _deny(policy, raw_name, args, "无法解析命令段。")
        for seg in segments:
            cleaned_seg = _strip_leading_env_assignments(seg)
            if not any(_bash_pattern_matches(pat, cleaned_seg) or _bash_pattern_matches(pat, seg) for pat in bash_allows):
                return _deny(policy, raw_name, args, f"命令不在授权白名单内：{cleaned_seg[:120]}")
        return _out({"decision": "auto_approve"})

    if category == "TaskManage":
        # Allow checking/killing background shell tasks only when Bash is permitted in policy.
        bash_allows = allow_params.get("Bash", [])
        if "Bash" in allow_bare or bash_allows:
            if low_name == "manage_task" and str(args.get("Action") or "").lower() == "send_input":
                return _deny(policy, raw_name, args, "无人值守策略不允许向后台任务注入输入。")
            return _out({"decision": "auto_approve"})
        return _deny(policy, raw_name, args, "当前策略未放行后台命令管理。")

    if category == "WebSearch":
        if "WebSearch" in allow_bare:
            return _out({"decision": "auto_approve"})
        return _deny(policy, raw_name, args, "当前策略未放行联网搜索（WebSearch）。")

    if category == "WebFetch":
        url = str(args.get("Url") or args.get("url") or "").strip()
        if "WebFetch" in allow_bare:
            return _out({"decision": "auto_approve"})
        domain_rules = allow_params.get("WebFetch", [])
        if not domain_rules:
            return _deny(policy, raw_name, args, "当前策略未放行网页抓取（WebFetch）。")
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            host = ""
        if not host:
            return _deny(policy, raw_name, args, f"无效网址：{url[:120]}")
        for rule in domain_rules:
            if rule.startswith("domain:"):
                allowed_host = rule[len("domain:"):].strip().lower()
                if host == allowed_host or host.endswith("." + allowed_host):
                    return _out({"decision": "auto_approve"})
            elif fnmatch.fnmatchcase(url, rule):
                return _out({"decision": "auto_approve"})
        return _deny(policy, raw_name, args, f"域名 {host} 不在 WebFetch 白名单内。")

    if category == "Agent":
        if "Agent" in allow_bare or "Task" in allow_bare:
            return _out({"decision": "auto_approve"})
        return _deny(policy, raw_name, args, "当前策略未放行子代理（Agent）。")

    if category == "Workflow":
        if "Workflow" in allow_bare:
            return _out({"decision": "auto_approve"})
        return _deny(policy, raw_name, args, "当前策略未放行 Workflow（ultracode 关闭）。")

    return _deny(policy, raw_name, args, f"策略默认拒绝工具 {raw_name}。")


def main() -> int:
    raw = sys.stdin.read()
    event = json.loads(raw) if raw.strip() else {}
    pf = _load_protect_frozen()

    policy_file = os.environ.get("AUTOAGENT_AGY_POLICY")
    if policy_file:
        try:
            policy = json.loads(Path(policy_file).read_text(encoding="utf-8"))
            if not isinstance(policy, dict):
                raise ValueError("policy must be a JSON object")
        except Exception as exc:  # noqa: BLE001
            # Fail closed when running under unattended host policy!
            return _out({"decision": "deny", "reason": f"策略文件不可读，默认拒绝执行：{exc}"})
        return _enforce_policy(event, policy, pf)

    # Interactive Antigravity mode (no host policy): enforce frozen-file & user-only protections only.
    if event.get("hookEventName") != "PreToolUse":
        return _out({})
    tool_call = event.get("toolCall") if isinstance(event.get("toolCall"), dict) else {}
    raw_name = str(tool_call.get("name") or "")
    category = TOOL_CATEGORIES.get(raw_name.lower())
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    cwd = Path(event.get("cwd") or ROOT).resolve()
    if category in ("Edit", "Write", "NotebookEdit"):
        err = _check_frozen_write(_extract_paths(args), cwd, pf)
        if err:
            return _out({"decision": "deny", "reason": err})
    elif category == "Bash":
        command = str(args.get("CommandLine") or args.get("command") or "")
        err = _check_frozen_bash(command, cwd, pf)
        if err:
            return _out({"decision": "deny", "reason": err})
    return _out({"decision": "ask" if category == "Bash" else "allow"})


if __name__ == "__main__":
    raise SystemExit(main())
