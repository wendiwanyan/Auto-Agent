"""完整模式测试用的假 claude：会说 stream-json 控制协议（照 claude 2.1.311 实测的帧，见 SPEC 第 8 节「完整模式」）。

写成一个可执行文件（FAKE_HOSTED_CLAUDE 的源码），放进测试目录的 bin/claude。它：
- 标准输入每行一个 JSON；不是 JSON、或者 role 是 assistant 的消息，直接退出码 1（和真 CLI 一样）；
- 先等 initialize，回 success（带 hooks_applied）；剧本 no_init_reply 时不回、bad_init 时回 hooks_applied false；
- 每收到一条用户消息开一轮：system/init，然后照剧本 claude.scenario 的这一轮一步步做：
  {"text": "…"}                          说一段话（流式 + assistant）
  {"tool": "Bash", "input": {…}, "hook": true, "ask": true, "reason_type": …, "agent": …}
                                         调一个工具：先 hook_callback（hook 为真时），再 can_use_tool（ask 为真时），
                                         按回答给 tool_result；Bash 的 touch 会真的建文件
  {"status": "plan"}                      CLI 换了模式（system/status）
  {"bg": [{"description": "…"}]}          后台任务变了（background_tasks_changed）
  {"sleep": 秒}                           等一会儿（期间照样处理插话、打断、切模式）
  {"bg_then_turn": 秒, "text": "…"}       result 之后过几秒后台任务做完：tasks 清空，再自己开一轮说这段话
- 结果 result 的 total_cost_usd 是整段会话的累计值（存在 bin/costs/<会话>，跨进程累加，和真 CLI 一样）；
- 等确认时收到 interrupt：先发 control_cancel_request，再回 interrupt，result 是 error_during_execution；
- 收到 set_permission_mode：回 success，再发 system/status；
- 一轮里收到的用户消息（插话）记下来，在这一轮的 result 之前给 command_lifecycle completed；
- 标准输入关了：有后台任务时等它做完再退，否则退出码 = 最后一个 result 是不是成功。
每一行收到的和发出的都记进 bin/calls/<序号>.jsonl，argv、目录、环境里的几项记进 bin/calls/<序号>.json。
"""

import sys

FAKE_HOSTED_CLAUDE = r'''#!__PYTHON__
import json, os, queue, sys, threading, time, uuid
from pathlib import Path

here = Path(__file__).resolve().parent
args = sys.argv[1:]
calls = here / "calls"
calls.mkdir(exist_ok=True)
index = len([p for p in calls.iterdir() if p.suffix == ".json"])
log_path = calls / f"{index:03d}.jsonl"
scenario = json.loads((here / "claude.scenario").read_text()) if (here / "claude.scenario").exists() else {}
record = {"argv": args, "cwd": os.getcwd(), "pid": os.getpid(), "pgid": os.getpgid(0),
          "git_config": [os.environ.get("GIT_CONFIG_KEY_0"), os.environ.get("GIT_CONFIG_VALUE_0")],
          "state_events": os.environ.get("CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS")}
(calls / f"{index:03d}.json").write_text(json.dumps(record))
lock = threading.Lock()


def log(direction, obj):
    with lock, open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"dir": direction, "msg": obj}, ensure_ascii=False) + "\n")


def out(obj):
    log("<", obj)
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def arg(name):
    return args[args.index(name) + 1] if name in args else None


session = arg("--session-id") or arg("--resume") or "__SESSION__"
mode = arg("--permission-mode") or "default"
costs = here / "costs"
costs.mkdir(exist_ok=True)
inbox = queue.Queue()


def reader():
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            log("bad", line[:200])
            os._exit(1)
        log(">", msg)
        if msg.get("type") == "user" and (msg.get("message") or {}).get("role") == "assistant":
            os._exit(1)
        inbox.put(msg)
    inbox.put(None)


threading.Thread(target=reader, daemon=True).start()
pending_users = []      # 插话（一轮在跑时收到的用户消息）
merged = []             # 并进这一轮的插话的 uuid
eof = False
last_ok = True
background = []
turn_no = 0
interrupted = False
n_ctl = 0


def total_cost(add):
    path = costs / session
    value = float(path.read_text()) if path.exists() else 0.0
    value = round(value + add, 6)
    path.write_text(str(value))
    return value


def handle_side(msg):
    """一轮在跑时收到的不是回答的东西：插话、打断、切模式。返回 'interrupt' 表示要停下这一轮。"""
    global mode
    if msg.get("type") == "user":
        pending_users.append(msg)
        merged.append(msg.get("uuid"))
        return None
    if msg.get("type") == "control_request":
        req = msg.get("request") or {}
        sub = req.get("subtype")
        if sub == "interrupt":
            out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"],
                                                          "response": {"still_queued": []}}})
            return "interrupt"
        if sub == "set_permission_mode":
            new = req.get("mode")
            if new == "bypassPermissions":
                out({"type": "control_response", "response": {"subtype": "error", "request_id": msg["request_id"],
                                                              "error": "Cannot set permission mode to bypassPermissions"}})
                return None
            mode = new
            out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"],
                                                          "response": {"mode": new}}})
            out({"type": "system", "subtype": "status", "status": None, "permissionMode": new, "session_id": session})
            return None
        out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"],
                                                      "response": {}}})
    return None


def wait_for(rid, timeout=600):
    """等小镇对 rid 的回答；期间处理插话、切模式；打断时先撤回再回 interrupt。返回回答，或者 'interrupt'、'eof'。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            msg = inbox.get(timeout=0.2)
        except queue.Empty:
            continue
        if msg is None:
            inbox.put(None)  # 留给主循环：它也要知道标准输入关了
            return "eof"
        if msg.get("type") == "control_response" and (msg.get("response") or {}).get("request_id") == rid:
            return msg["response"]
        if msg.get("type") == "control_request" and (msg.get("request") or {}).get("subtype") == "interrupt":
            out({"type": "control_cancel_request", "request_id": rid})
            handle_side(msg)
            return "interrupt"
        handle_side(msg)
    return "timeout"


def pause(seconds):
    """等一会儿，期间照样处理插话和打断。"""
    global eof
    end = time.time() + seconds
    while time.time() < end:
        try:
            msg = inbox.get(timeout=min(0.1, max(0.01, end - time.time())))
        except queue.Empty:
            continue
        if msg is None:
            eof = True
            inbox.put(None)
            return None
        if handle_side(msg) == "interrupt":
            return "interrupt"
    return None


def say(text, mid):
    out({"type": "stream_event", "event": {"type": "message_start", "message": {"id": mid}}, "session_id": session})
    out({"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                           "content_block": {"type": "text", "text": ""}}, "session_id": session})
    out({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": text}}, "session_id": session})
    out({"type": "assistant", "message": {"id": mid, "content": [{"type": "text", "text": text}]}, "session_id": session})


HOOK_IDS = {"Bash": "town_bash", "Edit": "town_write", "Write": "town_write", "MultiEdit": "town_write",
            "NotebookEdit": "town_write", "Read": "town_read", "Grep": "town_read", "Glob": "town_read",
            "WebFetch": "town_web"}


def control(request):
    global n_ctl
    n_ctl += 1
    rid = f"cli-{n_ctl}-{uuid.uuid4().hex[:6]}"
    out({"type": "control_request", "request_id": rid, "request": request})
    return rid


def tool_step(step, k):
    """一个工具调用。返回 'interrupt' 表示这一轮停了。"""
    tool = step["tool"]
    data = step.get("input") or {}
    tid = f"toolu_{turn_no}_{k}"
    parent = step.get("agent")
    out({"type": "assistant", "message": {"id": f"m{turn_no}_{k}", "content": [
        {"type": "tool_use", "id": tid, "name": tool, "input": data}]}, "session_id": session,
        "parent_tool_use_id": "toolu_parent" if parent else None})
    reason_type = step.get("reason_type")
    reason = step.get("reason")
    if step.get("hook", True) and tool in HOOK_IDS:
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": data, "tool_use_id": tid,
                 "permission_mode": mode, "session_id": session}
        if parent:
            event["agent_id"] = parent
        rid = control({"subtype": "hook_callback", "callback_id": HOOK_IDS[tool], "input": event, "tool_use_id": tid})
        got = wait_for(rid)
        if got in ("interrupt", "eof", "timeout"):
            return "interrupt" if got == "interrupt" else None
        body = got.get("response") or {}
        if body.get("decision") == "block":
            out({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "is_error": True,
                 "content": f"PreToolUse:{tool} hook error: {body.get('reason')}"}]}, "session_id": session})
            return None
        decision = ((body.get("hookSpecificOutput") or {}).get("permissionDecision"))
        if decision == "ask":
            reason_type = "hook"
            reason = (body.get("hookSpecificOutput") or {}).get("permissionDecisionReason")
    if not step.get("ask", True) and reason_type != "hook":
        result = {"is_error": False, "content": "ran without asking"}
        run_tool(tool, data)
    else:
        request = {"subtype": "can_use_tool", "tool_name": tool, "display_name": tool, "input": data, "tool_use_id": tid,
                   "permission_suggestions": [{"type": "addRules", "rules": [{"toolName": tool, "ruleContent": "x"}],
                                               "behavior": "allow", "destination": "localSettings"},
                                              {"type": "setMode", "mode": "acceptEdits", "destination": "session"}]}
        if reason_type:
            request["decision_reason_type"] = reason_type
        if reason:
            request["decision_reason"] = reason
        if parent:
            request["agent_id"] = parent
        if tool in ("AskUserQuestion", "ExitPlanMode"):
            request["requires_user_interaction"] = True
        rid = control(request)
        got = wait_for(rid)
        if got == "interrupt":
            out({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "is_error": True,
                 "content": "The user doesn't want to proceed with this tool use."}]}, "session_id": session})
            return "interrupt"
        if got in ("eof", "timeout"):
            result = {"is_error": True, "content": "Tool permission request failed: AbortError: Tool permission stream closed"}
        else:
            body = got.get("response") or {}
            if got.get("subtype") == "error":
                result = {"is_error": True, "content": f"Tool permission request failed: Error: {got.get('error')}"}
            elif body.get("behavior") == "allow":
                if tool == "ExitPlanMode":
                    out({"type": "system", "subtype": "status", "status": None, "permissionMode": "default",
                         "session_id": session})
                run_tool(tool, body.get("updatedInput") or data)
                result = {"is_error": False, "content": "ok " + json.dumps(body.get("updatedInput") or {}, ensure_ascii=False)[:2000]}
            else:
                result = {"is_error": True, "content": body.get("message") or "invalid permission result"}
                if body.get("interrupt"):
                    out({"type": "user", "message": {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": tid, "is_error": True,
                         "content": "The user doesn't want to proceed with this tool use."}]}, "session_id": session})
                    return "interrupt"
    out({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "is_error": result["is_error"], "content": result["content"]}]},
        "session_id": session})
    return None


def run_tool(tool, data):
    if tool == "Bash" and str(data.get("command") or "").startswith("touch "):
        Path(os.getcwd(), data["command"].split()[1]).write_text("made\n")
    if tool in ("Write",) and data.get("file_path"):
        Path(data["file_path"]).write_text(str(data.get("content") or ""))


def finish_turn(ok, text):
    global last_ok
    last_ok = ok
    for ident in list(merged):
        out({"type": "command_lifecycle", "command_uuid": ident, "state": "completed", "session_id": session})
    merged.clear()
    cost = total_cost(0.01)
    if ok:
        out({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 12, "total_cost_usd": cost,
             "session_id": session, "result": text, "permission_denials": []})
    else:
        out({"type": "result", "subtype": "error_during_execution", "is_error": True, "duration_ms": 12,
             "total_cost_usd": cost, "session_id": session, "result": None, "stop_reason": "tool_use"})


def run_turn(steps):
    global turn_no, background
    turn_no += 1
    out({"type": "system", "subtype": "init", "session_id": session, "tools": ["Bash", "Edit", "Write", "Read"],
         "permissionMode": mode, "model": "fake"})
    said = []
    for k, step in enumerate(steps):
        if "text" in step and "bg_then_turn" not in step and "tool" not in step:
            say(step["text"], f"m{turn_no}_{k}_t")
            said.append(step["text"])
        elif "tool" in step:
            if tool_step(step, k) == "interrupt":
                out({"type": "user", "message": {"role": "user", "content": [
                    {"type": "text", "text": "[Request interrupted by user for tool use]"}]}, "session_id": session})
                finish_turn(False, None)
                return
        elif "status" in step:
            globals()["mode"] = step["status"]
            out({"type": "system", "subtype": "status", "status": None, "permissionMode": step["status"],
                 "session_id": session})
        elif "bg" in step:
            background = list(step["bg"])
            out({"type": "system", "subtype": "background_tasks_changed",
                 "tasks": [{"task_type": "local_bash", "description": t.get("description")} for t in background],
                 "session_id": session})
        elif "raw_request" in step:  # CLI 发一个小镇不支持的控制请求（elicitation 这类），记下回答
            got = wait_for(control(step["raw_request"]), timeout=10)
            log("raw_answer", got if isinstance(got, dict) else {"got": got})
        elif "sleep" in step:
            if pause(step["sleep"]) == "interrupt":
                out({"type": "user", "message": {"role": "user", "content": [
                    {"type": "text", "text": "[Request interrupted by user]"}]}, "session_id": session})
                finish_turn(False, None)
                return
    for msg in list(pending_users):
        said.append("SAW:" + str((msg.get("message") or {}).get("content"))[-40:])
    pending_users.clear()
    finish_turn(True, " ".join(said) or "DONE")


# 握手
first = inbox.get()
if first is None:
    sys.exit(0)
if first.get("type") == "control_request" and (first.get("request") or {}).get("subtype") == "initialize":
    if not scenario.get("no_init_reply"):
        hooks = (first.get("request") or {}).get("hooks")
        out({"type": "control_response", "response": {"subtype": "success", "request_id": first["request_id"],
                                                      "response": {"commands": [], "claude_code_version": "2.1.311",
                                                                   "hooks_applied": bool(hooks) and not scenario.get("bad_init")}}})
    first = None
turns = scenario.get("turns") or [[{"text": "好的。"}]]
later = scenario.get("later") or {}
resume_missing = scenario.get("resume_missing") and "--resume" in args
while True:
    msg = first if first is not None else inbox.get()
    first = None
    if msg is None:
        break
    if msg.get("type") == "user":
        if resume_missing:
            out({"type": "result", "subtype": "error_during_execution", "is_error": True, "duration_ms": 1,
                 "total_cost_usd": 0, "session_id": session, "errors": [f"No conversation found with session ID: {session}"]})
            sys.exit(1)
        merged.append(msg.get("uuid"))
        steps = turns[min(turn_no, len(turns) - 1)]
        run_turn(steps)
        tail = next((s for s in steps if "bg_then_turn" in s), None)
        if tail:  # 后台任务过几秒做完：清空，再自己开一轮
            if pause(tail["bg_then_turn"]) != "interrupt" and not eof:
                background = []
                out({"type": "system", "subtype": "background_tasks_changed", "tasks": [], "session_id": session})
                turn_no += 1
                out({"type": "system", "subtype": "init", "session_id": session, "tools": [], "permissionMode": mode})
                say(tail.get("text") or "后台做完了。", f"bg{turn_no}")
                finish_turn(True, tail.get("text") or "后台做完了。")
            else:
                background = []
                out({"type": "system", "subtype": "background_tasks_changed", "tasks": [], "session_id": session})
        if eof:
            break
        continue
    if handle_side(msg) == "interrupt":
        continue
sys.exit(0 if last_ok else 1)
'''.replace("__PYTHON__", sys.executable)
