#!/usr/bin/env python3
"""Run Auto-Agent workflows natively on Gemini Antigravity CLI (`agy`).

Translates Auto-Agent's standard CLI invocations (autopilot director/receipt/
reviewer, hub weekly tasks, town chat readonly/edit/todo, and interactive
terminals) into native `agy` calls while preserving:
- Exact tool/path/command boundaries via `providers/agy_guard.py`
- `usage_pause_threshold` quota reserve checks via live `agy -p "/usage"`
- Auto-Agent `StreamLog` JSONL event contract (`system/init`, `stream_event`,
  `assistant`, `rate_limit_event`, `result`)
- Strict cost honesty (`total_cost_usd: null`, `cost_status: "unknown"`)
- Zero silent fallback to Claude, Codex, or paid API keys
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
DEFAULT_MODEL = "gemini-4-carbon-high"
DEFAULT_EFFORT = "high"
KNOWN_EFFORTS = ("low", "medium", "high", "xhigh", "max")
PAID_API_VARS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_BASE_URL",
)
LIMIT_RE = re.compile(r"(?:quota|rate[ _-]?limit|usage[ _-]?limit|limit reached|exhausted|429|resource_exhausted)", re.I)

# Flags taking a single value in Claude CLI commands.
SINGLE_VALUE_FLAGS = {
    "-p", "--print", "--prompt",
    "--model", "--effort", "--max-turns", "--max-budget-usd",
    "--resume", "-r", "--conversation", "--session-id",
    "--output-format", "--input-format",
    "--permission-mode", "--permission-prompt-tool",
    "--append-system-prompt", "--system-prompt", "--system-prompt-snapshot",
    "--settings", "--tools", "--agent", "--json-schema",
    "-n", "--name", "--print-timeout",
}
# Flags taking variadic values (until the next `--flag` / `-flag`).
VARIADIC_FLAGS = {"--allowedTools", "--disallowedTools", "--add-dir"}
BOOL_FLAGS = {
    "--verbose", "--restricted", "--strict-mcp-config",
    "--include-partial-messages", "--continue", "-c",
    "--disable-slash-commands", "--sandbox",
}


def find_agy(explicit: str | None = None) -> str:
    candidates = [
        explicit,
        os.environ.get("AUTOAGENT_AGY_BIN"),
        str(HOME / ".local" / "bin" / "agy"),
        shutil.which("agy"),
        "/opt/homebrew/bin/agy",
        "/usr/local/bin/agy",
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    raise RuntimeError(
        "找不到 Gemini Antigravity CLI（agy）。请确认 ~/.local/bin/agy 已安装并登录；拒绝静默回退到旧模型或付费 API。"
    )


def build_env(extra: dict | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for key in PAID_API_VARS:
        env.pop(key, None)
    prefix = [
        str(HOME / ".local" / "bin"),
        str(HOME / ".elan" / "bin"),
        str(HOME / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    cur = env.get("PATH", "")
    parts = [p for p in prefix if p] + ([cur] if cur else [])
    env["PATH"] = os.pathsep.join(parts)
    if extra:
        env.update(extra)
    return env


def load_policy_defaults() -> dict:
    try:
        data = json.loads((ROOT / "autopilot" / "policy.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def usage_threshold() -> float:
    limits = load_policy_defaults().get("limits") or {}
    raw = limits.get("usage_pause_threshold", 0.8)
    try:
        val = float(raw)
        return val if 0.0 < val <= 1.0 else 0.8
    except (TypeError, ValueError):
        return 0.8


def normalize_model_effort(model: str | None, effort: str | None) -> tuple[str, str]:
    defaults = load_policy_defaults().get("defaults") or {}
    m = (model or defaults.get("model") or DEFAULT_MODEL).strip()
    e = (effort or defaults.get("effort") or DEFAULT_EFFORT).strip().lower()
    if e not in KNOWN_EFFORTS:
        e = DEFAULT_EFFORT
    # If caller specified a bare Gemini 4 family name (e.g. gemini-4-neon), attach effort suffix.
    if m in ("gemini-4-neon", "gemini-4-carbon"):
        suffix = "xhigh" if e == "max" else e
        m = f"{m}-{suffix}"
    # If caller specified a full suffixed slug without explicit effort, align effort.
    if effort is None:
        for cand in ("xhigh", "high", "medium", "low"):
            if m.endswith("-" + cand):
                e = cand
                break
    return m, e


def model_matches(requested: str, actual: str | None) -> bool:
    """Verify agy actually initialized the requested Gemini model (fail loud on unexpected swap)."""
    if not actual:
        return True
    req, act = requested.strip().lower(), actual.strip().lower()
    if req == act:
        return True
    # Allow exact effort-qualified family match when agy normalizes aliases.
    req_base = re.sub(r"-(?:low|medium|high|xhigh|max)$", "", req)
    act_base = re.sub(r"-(?:low|medium|high|xhigh|max)$", "", act)
    return req_base == act_base and (req.endswith(act.split("-")[-1]) or act.startswith(req_base))


def agy_conversation_exists(conv_id: str | None) -> bool:
    if not conv_id:
        return False
    base = Path(os.environ.get("AUTOAGENT_AGY_CONVERSATIONS_DIR") or (HOME / ".gemini" / "antigravity-cli" / "conversations"))
    return (base / f"{conv_id}.db").is_file()


def parse_wrapped_command(argv: list[str]) -> dict:
    """Parse Auto-Agent's wrapped claude/agy command into structured options."""
    parsed = {
        "program": argv[0] if argv else "agy",
        "print_mode": False,
        "prompt": None,
        "model": None,
        "effort": None,
        "max_turns": None,
        "max_budget_usd": None,
        "resume": None,
        "output_format": None,
        "input_format": None,
        "permission_mode": None,
        "permission_prompt_tool": None,
        "append_system_prompt": None,
        "system_prompt": None,
        "settings": None,
        "tools_whitelist": [],
        "allowed_tools": [],
        "disallowed_tools": [],
        "add_dirs": [],
        "restricted": False,
        "agent": None,
        "json_schema": None,
        "print_timeout": None,
        "disable_slash_commands": False,
        "sandbox": False,
        "positionals": [],
    }
    i, n = 1, len(argv)
    while i < n:
        arg = argv[i]
        if arg in ("-p", "--print", "--prompt"):
            parsed["print_mode"] = True
            if i + 1 < n and not argv[i + 1].startswith("-"):
                parsed["prompt"] = argv[i + 1]
                i += 2
            else:
                i += 1
        elif arg in VARIADIC_FLAGS:
            vals = []
            j = i + 1
            while j < n and not argv[j].startswith("-"):
                vals.append(argv[j])
                j += 1
            if arg == "--allowedTools":
                parsed["allowed_tools"].extend(vals)
            elif arg == "--disallowedTools":
                parsed["disallowed_tools"].extend(vals)
            elif arg == "--add-dir":
                parsed["add_dirs"].extend(vals)
            i = j
        elif arg in SINGLE_VALUE_FLAGS:
            val = argv[i + 1] if i + 1 < n else None
            if arg == "--model":
                parsed["model"] = val
            elif arg == "--effort":
                parsed["effort"] = val
            elif arg == "--max-turns" and val is not None:
                try:
                    parsed["max_turns"] = int(val)
                except ValueError:
                    parsed["max_turns"] = None
            elif arg == "--max-budget-usd":
                parsed["max_budget_usd"] = val
            elif arg in ("--resume", "-r", "--conversation"):
                parsed["resume"] = val
            elif arg == "--output-format":
                parsed["output_format"] = val
            elif arg == "--input-format":
                parsed["input_format"] = val
            elif arg == "--permission-mode":
                parsed["permission_mode"] = val
            elif arg == "--permission-prompt-tool":
                parsed["permission_prompt_tool"] = val
            elif arg == "--append-system-prompt":
                parsed["append_system_prompt"] = val
            elif arg == "--system-prompt":
                parsed["system_prompt"] = val
            elif arg == "--settings":
                parsed["settings"] = val
            elif arg == "--tools" and val:
                parsed["tools_whitelist"].extend(t.strip() for t in val.split(",") if t.strip())
            elif arg == "--agent":
                parsed["agent"] = val
            elif arg == "--json-schema":
                parsed["json_schema"] = val
            elif arg == "--print-timeout":
                parsed["print_timeout"] = val
            i += 2 if val is not None else 1
        elif arg in BOOL_FLAGS:
            if arg == "--restricted":
                parsed["restricted"] = True
            elif arg == "--disable-slash-commands":
                parsed["disable_slash_commands"] = True
            elif arg == "--sandbox":
                parsed["sandbox"] = True
            i += 1
        elif arg.startswith("-"):
            # Skip unknown option cleanly (and consume its arg if non-flag only when needed).
            i += 1
        else:
            parsed["positionals"].append(arg)
            i += 1
    if parsed["output_format"] in ("stream-json", "json", "text"):
        parsed["print_mode"] = True
    return parsed


def _parse_iso_epoch(text: str | None) -> int | None:
    if not text or not isinstance(text, str):
        return None
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return int(dt.timestamp())
    except ValueError:
        return None


def parse_usage_response(raw_stdout: str) -> list[dict]:
    """Parse `agy -p '/usage' --output-format json` into normalized Gemini quota windows."""
    if not raw_stdout or not raw_stdout.strip():
        return []
    try:
        outer = json.loads(raw_stdout)
    except ValueError:
        return []
    payload = outer
    if isinstance(outer, dict):
        cmd_data = (outer.get("command") or {}).get("data") if isinstance(outer.get("command"), dict) else None
        if isinstance(cmd_data, dict) and isinstance(cmd_data.get("groups"), list):
            payload = cmd_data
        elif isinstance(outer.get("response"), str):
            try:
                parsed_resp = json.loads(outer["response"])
                if isinstance(parsed_resp, dict):
                    payload = parsed_resp
            except ValueError:
                pass
    if not isinstance(payload, dict):
        return []
    groups = payload.get("groups")
    if not isinstance(groups, list):
        return []
    windows: list[dict] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "")
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        # Focus on Gemini quota buckets (skip unrelated third-party groups).
        if "gemini" not in name.lower() and not any("gemini" in str(b.get("id") or "").lower() for b in buckets if isinstance(b, dict)):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            rem = bucket.get("remaining_fraction")
            if not isinstance(rem, (int, float)) or isinstance(rem, bool):
                continue
            util = round(max(0.0, min(1.0, 1.0 - float(rem))), 4)
            bid = str(bucket.get("id") or "").lower()
            win = str(bucket.get("window") or "").lower()
            if "5h" in bid or "5h" in win or "five" in win:
                kind = "five_hour"
            elif "week" in bid or "week" in win or "7d" in win:
                kind = "seven_day"
            else:
                kind = bid or win or "unknown"
            windows.append({
                "id": bucket.get("id"),
                "group": name,
                "kind": kind,
                "remaining_fraction": float(rem),
                "utilization": util,
                "resets_at": _parse_iso_epoch(bucket.get("reset_time")),
                "reset_time": bucket.get("reset_time"),
            })
    return windows


def fetch_usage(agy_bin: str, env: dict[str, str], timeout_s: float = 30.0) -> list[dict]:
    if os.environ.get("AUTOAGENT_AGY_SKIP_USAGE") == "1":
        return []
    try:
        proc = subprocess.run(
            [agy_bin, "-p", "/usage", "--output-format", "json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout_s,
        )
        if proc.returncode == 0:
            return parse_usage_response(proc.stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    return []


def pick_primary_window(windows: list[dict]) -> dict | None:
    if not windows:
        return None
    # Prefer the bucket closest to exhaustion (highest utilization), tie-breaking to five_hour.
    return max(windows, key=lambda w: (w.get("utilization", 0.0), 1 if w.get("kind") == "five_hour" else 0))


def make_rate_limit_event(window: dict, status: str = "allowed", all_windows: list[dict] | None = None) -> dict:
    info = {
        "status": status,
        "rateLimitType": window.get("kind") or "five_hour",
        "utilization": window.get("utilization"),
    }
    if window.get("resets_at") is not None:
        info["resetsAt"] = window["resets_at"]
    return {
        "type": "rate_limit_event",
        "provider": "antigravity",
        "rate_limit_info": info,
        "antigravity_usage": all_windows if all_windows is not None else [window],
    }


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def map_usage(raw_usage: dict | None) -> dict:
    u = raw_usage if isinstance(raw_usage, dict) else {}
    return {
        "input_tokens": int(u.get("input_tokens") or 0),
        "output_tokens": int(u.get("output_tokens") or 0),
        "cache_read_input_tokens": int(u.get("cache_read_tokens") or u.get("cache_read_input_tokens") or 0),
        "cache_creation_input_tokens": 0,
        "thinking_tokens": int(u.get("thinking_tokens") or 0),
    }


def run_interactive(agy_bin: str, parsed: dict, env: dict[str, str]) -> int:
    model, effort = normalize_model_effort(parsed["model"], parsed["effort"])
    argv = [agy_bin, "--model", model, "--effort", effort]
    for extra_dir in parsed["add_dirs"]:
        argv += ["--add-dir", extra_dir]
    if parsed["agent"]:
        argv += ["--agent", parsed["agent"]]
    if parsed["sandbox"]:
        argv.append("--sandbox")
    if parsed["resume"] and agy_conversation_exists(parsed["resume"]):
        argv += ["--conversation", parsed["resume"]]
    # If an initial prompt positional was passed (e.g., town todo_term `first`), pass `-i`.
    if parsed["positionals"]:
        argv += ["-i", parsed["positionals"][0]]
    os.execvpe(agy_bin, argv, env)
    return 0


def run_headless(agy_bin: str, parsed: dict, env: dict[str, str]) -> int:
    # 1. Fail loudly on unsupported flags (never silently fall back to Claude or paid API).
    if parsed["max_budget_usd"] is not None:
        sys.stderr.write(
            "Antigravity 订阅模式无法按美元强制执行 --max-budget-usd（订阅美元账单未知）。"
            "请使用 --max-turns 限制单轮调用次数，或设 budget_usd 为 null。\n"
        )
        return 2
    if parsed["permission_prompt_tool"] == "stdio":
        sys.stderr.write(
            "Antigravity CLI 不支持 Claude Code 的 --permission-prompt-tool stdio 交互确认协议，"
            "已拒绝静默回退到旧模型。请在小镇使用只读/可改/待办/终端模式，或手动选择旧 Claude 模型。\n"
        )
        return 2

    prompt = parsed["prompt"]
    if prompt is None:
        if parsed["positionals"]:
            prompt = parsed["positionals"][0]
        elif not sys.stdin.isatty():
            prompt = sys.stdin.read()
        else:
            prompt = ""
    if parsed["append_system_prompt"]:
        prompt = (
            "[System Instructions — follow strictly]\n"
            + parsed["append_system_prompt"].strip()
            + "\n[End System Instructions]\n\n"
            + prompt
        )
    if parsed["system_prompt"]:
        prompt = (
            "[System Instructions — follow strictly]\n"
            + parsed["system_prompt"].strip()
            + "\n[End System Instructions]\n\n"
            + prompt
        )

    model, effort = normalize_model_effort(parsed["model"], parsed["effort"])
    out_fmt = parsed["output_format"] or "stream-json"
    stream_mode = out_fmt == "stream-json"
    automatic = parsed["max_turns"] is not None

    # 2. Quota reserve pre-check for automated engine/hub turns (matches codex_host.py behavior).
    if automatic:
        windows = fetch_usage(agy_bin, env)
        thresh = usage_threshold()
        blocked = next(
            (w for w in windows if w.get("utilization", 0.0) >= thresh or w.get("remaining_fraction", 1.0) <= 0.0),
            None,
        )
        if blocked is not None:
            if stream_mode:
                emit(make_rate_limit_event(blocked, status="rejected", all_windows=windows))
            msg = (
                f"Antigravity Gemini {blocked['kind']} usage reached {blocked['utilization']:.0%} "
                f"(reserve threshold {thresh:.0%}); holding until reset."
            )
            res = {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "api_error": "usage_limit_reached",
                "quota_reserve": True,
                "duration_ms": 0,
                "num_turns": 0,
                "result": msg,
                "session_id": None,
                "total_cost_usd": None,
                "cost_status": "unknown",
                "provider": "antigravity",
                "backend_model": model,
                "backend_effort": effort,
                "antigravity_usage": windows,
            }
            if stream_mode or out_fmt == "json":
                emit(res)
            else:
                sys.stderr.write(msg + "\n")
            return 1
        primary = pick_primary_window(windows)
        if primary and stream_mode:
            emit(make_rate_limit_event(primary, status="allowed", all_windows=windows))

    # 3. Prepare per-run policy and hook directory.
    cwd = Path(os.getcwd()).resolve()
    work = Path(tempfile.mkdtemp(prefix="autoagent-agy-"))
    os.chmod(work, 0o700)
    try:
        policy_path = work / "policy.json"
        denials_path = work / "denials.jsonl"
        policy_obj = {
            "cwd": str(cwd),
            "root": str(ROOT),
            "guard_dir": str(work),
            "allowed_tools": parsed["allowed_tools"],
            "disallowed_tools": parsed["disallowed_tools"],
            "tools_whitelist": parsed["tools_whitelist"],
            "restricted": parsed["restricted"],
            "max_turns": parsed["max_turns"],
            "add_dirs": parsed["add_dirs"],
            "denials_log": str(denials_path),
        }
        fd = os.open(policy_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(policy_obj, fh, ensure_ascii=False)

        agy_cmd = [
            agy_bin,
            "-p", prompt,
            "--model", model,
            "--effort", effort,
            "--output-format", "stream-json",
            "--settings", json.dumps({
                "toolPermission": "request-review",
                "agentMode": "",
                "allowNonWorkspaceAccess": not parsed["restricted"],
            }),
        ]
        for extra_dir in parsed["add_dirs"]:
            agy_cmd += ["--add-dir", extra_dir]

        # When cwd is NOT Auto-Agent root (e.g. town/chat.py in ~/projects/my-project), attach a private
        # temp hook dir so agy_guard.py still enforces every rule without exposing Auto-Agent files.
        if cwd != ROOT.resolve():
            guard_script = ROOT / "providers" / "agy_guard.py"
            hooks_dir = work / ".agents"
            hooks_dir.mkdir(mode=0o700)
            hook_cmd = f"{sys.executable} -I {guard_script}"
            (hooks_dir / "hooks.json").write_text(json.dumps({
                "autoagent-guard": {
                    "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": hook_cmd, "timeout": 15}]}],
                    "PreInvocation": [{"type": "command", "command": hook_cmd, "timeout": 15}],
                }
            }), encoding="utf-8")
            agy_cmd += ["--add-dir", str(work)]

        if parsed["resume"] and agy_conversation_exists(parsed["resume"]):
            agy_cmd += ["--conversation", parsed["resume"]]
        if parsed["agent"]:
            agy_cmd += ["--agent", parsed["agent"]]
        if parsed["json_schema"]:
            agy_cmd += ["--json-schema", parsed["json_schema"]]
        if parsed["print_timeout"]:
            agy_cmd += ["--print-timeout", parsed["print_timeout"]]
        if parsed["disable_slash_commands"]:
            agy_cmd.append("--disable-slash-commands")
        if parsed["sandbox"]:
            agy_cmd.append("--sandbox")

        child_env = dict(env)
        child_env["AUTOAGENT_AGY_POLICY"] = str(policy_path)
        child_env["AUTOAGENT_PROVIDER"] = "antigravity"

        started = time.monotonic()
        proc = subprocess.Popen(
            agy_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
            start_new_session=True,
        )

        def _forward_signal(signum, _frame):
            try:
                os.killpg(proc.pid, signum)
            except OSError:
                pass

        old_term = signal.signal(signal.SIGTERM, _forward_signal)
        old_int = signal.signal(signal.SIGINT, _forward_signal)

        conv_id = None
        actual_model = model
        model_mismatch_err = None
        accumulated: list[str] = []
        raw_result: dict | None = None
        last_usage: dict = {}

        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                etype = ev.get("event")
                if etype == "init":
                    conv_id = ev.get("conversation_id") or conv_id
                    init_obj = ev.get("init") if isinstance(ev.get("init"), dict) else {}
                    actual_model = str(init_obj.get("model") or actual_model)
                    if not model_matches(model, actual_model):
                        model_mismatch_err = (
                            f"Antigravity 模型核对失败：请求 {model}，实际返回 {actual_model}；拒绝继续执行。"
                        )
                        try:
                            os.killpg(proc.pid, signal.SIGTERM)
                        except OSError:
                            pass
                        break
                    if stream_mode:
                        emit({
                            "type": "system",
                            "subtype": "init",
                            "session_id": conv_id,
                            "model": actual_model,
                            "provider": "antigravity",
                            "backend_model": actual_model,
                            "backend_effort": effort,
                        })
                elif etype == "step_update":
                    su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else {}
                    conv_id = su.get("conversation_id") or conv_id
                    if isinstance(su.get("usage"), dict):
                        last_usage = su["usage"]
                    delta = su.get("text_delta")
                    if su.get("step_type") == "agent_response" and isinstance(delta, str) and delta:
                        accumulated.append(delta)
                        if stream_mode:
                            emit({
                                "type": "stream_event",
                                "event": {
                                    "type": "content_block_delta",
                                    "index": 0,
                                    "delta": {"type": "text_delta", "text": delta},
                                },
                            })
                elif etype == "result":
                    raw_result = ev.get("result") if isinstance(ev.get("result"), dict) else {}
                    conv_id = raw_result.get("conversation_id") or conv_id
                    if isinstance(raw_result.get("usage"), dict):
                        last_usage = raw_result["usage"]
            stderr_text = proc.stderr.read() if proc.stderr else ""
            rc = proc.wait()
        finally:
            signal.signal(signal.SIGTERM, old_term)
            signal.signal(signal.SIGINT, old_int)

        if stderr_text.strip():
            sys.stderr.write(stderr_text)
            sys.stderr.flush()

        denials: list[dict] = []
        if denials_path.is_file():
            for ln in denials_path.read_text(encoding="utf-8").splitlines():
                try:
                    denials.append(json.loads(ln))
                except ValueError:
                    pass

        # Post-turn usage refresh (best-effort) so engine/hub records real utilization.
        post_windows = fetch_usage(agy_bin, env, timeout_s=30.0) if automatic else []
        primary_post = pick_primary_window(post_windows)

        if model_mismatch_err:
            res = {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "num_turns": 0,
                "result": model_mismatch_err,
                "session_id": conv_id,
                "total_cost_usd": None,
                "cost_status": "unknown",
                "provider": "antigravity",
                "backend_model": actual_model,
                "backend_effort": effort,
            }
            if stream_mode or out_fmt == "json":
                emit(res)
            else:
                sys.stderr.write(model_mismatch_err + "\n")
            return 2

        usage_mapped = map_usage((raw_result or {}).get("usage") or last_usage)
        dur_ms = int(float((raw_result or {}).get("duration_seconds") or (time.monotonic() - started)) * 1000)
        num_turns = int((raw_result or {}).get("num_turns") or (1 if accumulated else 0))
        response_text = ""
        if raw_result and isinstance(raw_result.get("response"), str):
            response_text = raw_result["response"]
        elif accumulated:
            response_text = "".join(accumulated)

        error_text = str((raw_result or {}).get("error") or "")
        status_str = str((raw_result or {}).get("status") or ("SUCCESS" if rc == 0 else "ERROR")).upper()

        hit_max_turns = "AUTOAGENT_MAX_TURNS_REACHED" in error_text or "MAX_INVOCATIONS" in error_text
        hit_limit = bool(LIMIT_RE.search(error_text or stderr_text))

        if primary_post and stream_mode:
            rstatus = "rejected" if hit_limit else "allowed"
            emit(make_rate_limit_event(primary_post, status=rstatus, all_windows=post_windows))
        elif hit_limit and stream_mode:
            emit({
                "type": "rate_limit_event",
                "provider": "antigravity",
                "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour"},
            })

        if hit_max_turns:
            subtype = "error_max_turns"
            is_error = False
            terminal_reason = "max_turns"
            exit_code = 0
        elif status_str != "SUCCESS" or rc != 0 or raw_result is None:
            subtype = "error_during_execution"
            is_error = True
            terminal_reason = "rate_limit" if hit_limit else "error"
            if not response_text:
                response_text = error_text or stderr_text.strip() or f"agy exited with status {rc}"
            exit_code = rc if rc != 0 else 1
        else:
            subtype = "success"
            is_error = False
            terminal_reason = "completed"
            exit_code = 0

        if stream_mode and response_text and not is_error:
            emit({
                "type": "assistant",
                "session_id": conv_id,
                "message": {
                    "role": "assistant",
                    "model": actual_model,
                    "content": [{"type": "text", "text": response_text}],
                    "usage": usage_mapped,
                },
            })

        final_event = {
            "type": "result",
            "subtype": subtype,
            "terminal_reason": terminal_reason,
            "is_error": is_error,
            "duration_ms": dur_ms,
            "num_turns": num_turns,
            "result": response_text,
            "session_id": conv_id,
            "total_cost_usd": None,
            "cost_status": "unknown",
            "provider": "antigravity",
            "backend_model": actual_model,
            "backend_effort": effort,
            "usage": usage_mapped,
            "modelUsage": {
                actual_model: {
                    "inputTokens": usage_mapped["input_tokens"],
                    "outputTokens": usage_mapped["output_tokens"],
                    "cacheReadInputTokens": usage_mapped["cache_read_input_tokens"],
                    "costUSD": None,
                    "costBasis": "unknown",
                    "provider": "antigravity",
                }
            },
            "permission_denials": denials,
        }
        if hit_limit:
            final_event["api_error"] = "rate_limit_error"
        if post_windows:
            final_event["antigravity_usage"] = post_windows

        if stream_mode or out_fmt == "json":
            emit(final_event)
        else:
            sys.stdout.write(response_text)
            if response_text and not response_text.endswith("\n"):
                sys.stdout.write("\n")
            sys.stdout.flush()
        return exit_code
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-Agent Gemini Antigravity CLI host")
    parser.add_argument("--agy-bin", default=None)
    parser.add_argument("rest", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.rest[1:] if args.rest and args.rest[0] == "--" else args.rest
    if not command:
        sys.stderr.write("用法：antigravity_host.py [--agy-bin PATH] -- <command...>\n")
        return 2
    try:
        agy_bin = find_agy(args.agy_bin)
    except RuntimeError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 2
    env = build_env()
    parsed = parse_wrapped_command(command)
    if parsed["print_mode"]:
        return run_headless(agy_bin, parsed, env)
    return run_interactive(agy_bin, parsed, env)


if __name__ == "__main__":
    raise SystemExit(main())
