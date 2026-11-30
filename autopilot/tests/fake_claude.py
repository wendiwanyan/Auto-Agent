#!/usr/bin/env python3
"""假的 claude：照 fake/plan.json 演，不调模型。测试把它复制进沙盒，用 AUTOPILOT_CLAUDE 指过去。

每次被调用：把参数记进 fake/argv.jsonl；按提示词认出是哪种轮次（director、resume、receipt、review）；
从 plan.json 里这种轮次的队列取下一步（取完了用默认的）；照这一步写回执、输出 stream-json。
一步的 mode：ok（默认）、no_receipt（不写回执）、limit（撞会话额度，报错里写 resets 几点）、hang（一直不结束）、
crash（什么都不输出就退出）。plan 里写 limited_models 时，用这些模型起的轮次照真实的 Fable 周额度报错的样子被拒。
"""

import datetime
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # 沙盒根目录：这份文件被复制到 <沙盒>/fake/claude
FAKE = ROOT / "fake"
DEFAULTS = {"director": {"receipt": {"status": "waiting", "station": "run", "summary": "默认的一轮", "next": {"wake_after_min": 600, "reason": "默认"}}},
            "resume": {"receipt": {"status": "progress", "station": "run", "summary": "续上做完了", "next": {"wake_after_min": 600}}},
            "receipt": {"receipt": {"status": "progress", "station": "run", "summary": "补的回执", "next": {"wake_after_min": 600}}},
            "review": {"verdict": {"verdict": "pass", "summary": "没发现问题", "issues": []}}}


def next_step(kind: str) -> dict:
    """取这种轮次的下一步。几个审查会同时跑，取号要加锁。"""
    with open(FAKE / "cursor.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            plan = json.loads((FAKE / "plan.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            plan = {}
        try:
            cursor = json.loads((FAKE / "cursor.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cursor = {}
        index = cursor.get(kind, 0)
        cursor[kind] = index + 1
        (FAKE / "cursor.json").write_text(json.dumps(cursor), encoding="utf-8")
    steps = plan.get(kind) or []
    return steps[index] if index < len(steps) else DEFAULTS[kind]


def session_total(session: str, spent: float) -> float:
    """这段会话到现在一共花了多少：CLI 的 total_cost_usd 是整段会话的累计，--resume 的新进程接着累加（11-11 实测）。"""
    with open(FAKE / "cursor.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            totals = json.loads((FAKE / "costs.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            totals = {}
        totals[session] = round(totals.get(session, 0) + spent, 6)
        (FAKE / "costs.json").write_text(json.dumps(totals), encoding="utf-8")
    return totals[session]


def main() -> int:
    argv = sys.argv[1:]
    prompt = argv[argv.index("-p") + 1]
    kind = ("review" if "独立审查" in prompt else "receipt" if "没有写回执" in prompt
            else "resume" if "上一轮被打断" in prompt else "director")
    with open(FAKE / "argv.jsonl", "a", encoding="utf-8") as fh:
        child_env = {k: os.environ.get(k) for k in ("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH")}
        fh.write(json.dumps({"kind": kind, "argv": argv, "child_env": child_env}, ensure_ascii=False) + "\n")
    model = argv[argv.index("--model") + 1] if "--model" in argv else ""
    try:
        plan = json.loads((FAKE / "plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    # plan 里的 limited_models：这些模型的额度用完了，用它们起的轮次一律被拒（不占用队列里的步骤），样子照 CLI 2.1.311 实测：
    # 先一行 rate_limit_event（status rejected、resetsAt），再一条合成的助手消息，最后 api_error 是 model_requires_usage_credits 的结果，
    # 报错文字里不写恢复时间。limit_hours：各模型几小时后恢复（默认 2）
    # limit_style 写 session 时换成会话额度的样子（usage_limit_reached，报错里写 resets 几点：所有模型共用的那种）
    style = "limit" if plan.get("limit_style") == "session" else "credits"
    step = ({"mode": style, "limit_hours": (plan.get("limit_hours") or {}).get(model, 2), "cost": 0}
            if model in (plan.get("limited_models") or []) else next_step(kind))
    mode = step.get("mode", "ok")
    found = re.search(r"receipts/(\d+)\.json", prompt)
    session = argv[argv.index("--resume") + 1] if "--resume" in argv else f"sess-{found.group(1) if found else int(time.time() * 1000)}"
    print(json.dumps({"type": "system", "subtype": "init", "session_id": session}), flush=True)
    if mode == "crash":
        return 2
    if mode == "hang":
        time.sleep(600)
        return 0
    if mode == "credits":  # 默认一点活没干就被拒（花费 0）；step 里写 cost 就是干了一半才被拒（11-10 第 4 轮）
        reset = datetime.datetime.now() + datetime.timedelta(hours=step["limit_hours"] if "limit_hours" in step else 2)
        text = step.get("text") or ("You've reached your Fable limit. Switch to another model, or manage usage credits at "
                "https://claude.ai/settings/usage?from=cc_cli_limit_message, to continue.")
        print(json.dumps({"type": "rate_limit_event", "session_id": session, "rate_limit_info": {
            "status": "rejected", "resetsAt": int(reset.timestamp()), "rateLimitType": step.get("quota_kind", "seven_day_overage_included")}}), flush=True)
        print(json.dumps({"type": "assistant", "error": "rate_limit", "session_id": session,
                          "message": {"id": "m0", "model": "<synthetic>", "content": [{"type": "text", "text": text}]}}), flush=True)
        print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429,
                          "api_error": step.get("api_error", "model_requires_usage_credits"), "result": text,
                          "total_cost_usd": session_total(session, step.get("cost", 0)), "session_id": session}), flush=True)
        return 1
    if mode == "silent_reject":  # 11-10 第 2 轮的样子：五小时窗口在一轮中间被拒，结果却是 is_error 为假、0 轮、没有文字
        reset = datetime.datetime.now() + datetime.timedelta(hours=step.get("limit_hours", 2))
        print(json.dumps({"type": "rate_limit_event", "session_id": session, "rate_limit_info": {
            "status": "rejected", "resetsAt": int(reset.timestamp()), "rateLimitType": "five_hour"}}), flush=True)
        print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 0, "duration_ms": 56, "result": "",
                          "total_cost_usd": session_total(session, step.get("cost", 0)), "session_id": session}), flush=True)
        return 1
    print(json.dumps({"type": "assistant", "session_id": session,
                      "message": {"id": "m1", "usage": {"input_tokens": 10, "output_tokens": 5}}}), flush=True)
    if mode == "limit":
        reset = datetime.datetime.now() + datetime.timedelta(hours=step.get("limit_hours", 2))
        text = f"You've hit your session limit · resets {reset.strftime('%-I:%M%p').lower()} (America/Los_Angeles)"
        print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "api_error": "usage_limit_reached",
                          "result": text, "total_cost_usd": session_total(session, step.get("cost", 0)), "session_id": session}), flush=True)
        return 1
    if mode == "transient":
        print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True,
                          "api_error": "rate_limit_error", "result": step.get("text", "API Error: temporarily overloaded (503)"),
                          "total_cost_usd": session_total(session, step.get("cost", 0)), "session_id": session}), flush=True)
        return 1
    if mode in ("max_turns", "empty_success"):
        if step.get("receipt") and found:
            (ROOT / "autopilot/state/receipts" / f"{found.group(1)}.json").write_text(json.dumps(step["receipt"]), encoding="utf-8")
        print(json.dumps({"type": "result", "subtype": "error_max_turns" if mode == "max_turns" else "success",
                          "is_error": mode == "max_turns", "num_turns": 40 if mode == "max_turns" else 0,
                          "total_cost_usd": session_total(session, step.get("cost", 1)), "session_id": session,
                          "result": step.get("text", "")}), flush=True)
        return 1 if mode == "max_turns" else 0
    if "utilization" in step or "utilizations" in step:
        reset = step.get("usage_reset_at") or (datetime.datetime.now() + datetime.timedelta(hours=2)).timestamp()
        for utilization in step.get("utilizations", [step.get("utilization")]):
            print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning", "rateLimitType": "five_hour",
                              "unifiedWindows": {"five_hour": {"utilization": utilization, "resetsAt": reset, "status": "allowed_warning"}}}}), flush=True)
    text = step.get("text", "做完了")
    if kind == "review" and mode != "no_verdict":
        text += "\n" + json.dumps(step.get("verdict") or DEFAULTS["review"]["verdict"], ensure_ascii=False)
        if mode == "change_protocol_md":
            (ROOT / "experiments/demo-proto/protocol.md").write_text("changed concurrently", encoding="utf-8")
    elif mode != "no_receipt" and found:
        path = ROOT / "autopilot" / "state" / "receipts" / f"{found.group(1)}.json"
        path.write_text(json.dumps(step.get("receipt") or DEFAULTS[kind]["receipt"], ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
                      "total_cost_usd": session_total(session, step.get("cost", 0.5)), "session_id": session, "result": text}), flush=True)
    if mode == "late_quota":
        reset = datetime.datetime.now() + datetime.timedelta(hours=2)
        print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": reset.timestamp()}}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
