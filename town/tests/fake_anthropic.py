"""Local fake Anthropic Messages API for the town's real-CLI tests (copied from the full-mode probes' fakeapi2.py,
which extends tests/hub/fakeapi.py; town tests import only town/). Never calls a real model.

Extra for the town tests: every main-loop request's system prompt and message text is kept in `bodies`
(so a test can check what reached the model: the project instructions and their @imports, or the docs the town
attached in the restricted profiles).


Never calls a real model, listens on loopback ("localhost") only, never logs request headers (they carry the key field).

Plans come from the conversation itself, so one CLI process can run several turns:
- The latest user *text* that contains "#PLAN " followed by a JSON list sets the plan for that turn.
  Each step: {"name": tool, "input": {...}} (one tool call), or {"text": "..."} (final text),
  optional "delay": seconds to wait before answering (to test interrupts while the API is busy),
  optional "id": label used in the tool_use id.
- Step index = number of tool_use blocks the assistant sent after that user text.
- When the plan is used up the model answers "DONE" plus a short summary of the tool results it saw.
Side requests (no main-loop tools: title generation, classifiers, WebFetch summaries) get "ok" and are logged.
"""

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAIN_TOOLS = {"Bash", "Read", "Write", "Edit", "WebFetch", "Grep", "Glob", "AskUserQuestion", "ExitPlanMode",
              "TodoWrite", "WebSearch", "NotebookEdit", "Agent", "Task"}


def _sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for c in content:
            if isinstance(c, dict):
                if c.get("type") == "text":
                    out.append(str(c.get("text", "")))
                elif c.get("type") == "tool_result":
                    out.append("[tool_result]")
        return "\n".join(out)
    return ""


def _clip(text, n=3000):
    text = str(text)
    return text if len(text) <= n else text[:n] + f"...<{len(text) - n} more chars>"


class FakeAPI:
    def __init__(self, log_path=None, side_reply=None):
        self.log_path = log_path
        self.side_reply = side_reply   # callable(body) -> (blocks, stop) for side requests, or None
        self.results = {}              # tool_use_id -> {"is_error", "content"}
        self.extra_user_text = []      # text blocks the CLI put next to tool results (what the model sees)
        self.main_requests = 0
        self.side_requests = []
        self.bodies = []               # [{"system": str, "messages": str}] of main-loop requests
        self.requests = []             # [{"model": str, "effort": ...}] of main-loop requests
        self.count = 0
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("localhost", 0), self._handler())
        self.port = self.server.server_address[1]
        self._log_lock = threading.Lock()

    def start(self):
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def log(self, record):
        if not self.log_path:
            return
        with self._log_lock, open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": round(time.time(), 3), **record}, ensure_ascii=False) + "\n")

    # ---------- plan ----------

    @staticmethod
    def _find_plan(messages):
        """(plan, index of the user message that carried it)."""
        for i in range(len(messages) - 1, -1, -1):
            m = messages[i]
            if m.get("role") != "user":
                continue
            text = _text_of(m.get("content"))
            pos = text.find("#PLAN ")  # the first one: a plan may carry a nested plan for a subagent
            if pos < 0:
                continue
            raw = text[pos + 6:]
            try:
                plan, _ = json.JSONDecoder().raw_decode(raw.strip())
                return plan, i
            except ValueError:
                return [{"text": "BAD PLAN"}], i
        return [], len(messages)

    def _record_results(self, messages):
        for message in messages:
            if message.get("role") != "user" or not isinstance(message.get("content"), list):
                continue
            for block in message["content"]:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_result":
                    content = block.get("content")
                    if isinstance(content, list):
                        content = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
                    self.results[block.get("tool_use_id")] = {"is_error": bool(block.get("is_error")),
                                                             "content": str(content or "")}

    def reply_blocks(self, body):
        tools = [t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
        messages = body.get("messages") or []
        if not (set(tools) & MAIN_TOOLS):
            system = body.get("system")
            if isinstance(system, list):
                system = " ".join(str(s.get("text", "")) for s in system if isinstance(s, dict))
            last = _text_of(messages[-1].get("content")) if messages else ""
            rec = {"kind": "side", "model": body.get("model"), "tools": tools, "system_head": _clip(system or "", 400),
                   "last_user_head": _clip(last, 1500), "n_messages": len(messages)}
            with self.lock:
                self.side_requests.append(rec)
            self.log(rec)
            if self.side_reply:
                got = self.side_reply(body)
                if got:
                    return got + (0,) if len(got) == 2 else got
            return [{"type": "text", "text": "ok"}], "end_turn", 0
        system = body.get("system")
        if isinstance(system, list):
            system = "\n".join(str(s.get("text", "")) for s in system if isinstance(s, dict))
        with self.lock:
            self.main_requests += 1
            self._record_results(messages)
            self.requests.append({"model": str(body.get("model") or ""), "output_config": body.get("output_config"), "thinking": body.get("thinking")})
            self.bodies.append({"system": str(system or ""),
                                "messages": json.dumps(messages, ensure_ascii=False)})
        plan, at = self._find_plan(messages)
        # one step = one assistant message that called tools (a "parallel" step sends several tool_use blocks at once;
        # every reply has its own message id, so the CLI does not merge replies)
        step = sum(1 for m in messages[at + 1:] if m.get("role") == "assistant" and isinstance(m.get("content"), list)
                   and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in m["content"]))
        # what the model sees after the plan message: tool results + any extra text blocks
        seen = []
        for m in messages[at + 1:]:
            if m.get("role") == "assistant":
                continue
            content = m.get("content")
            if isinstance(content, str):
                seen.append({"text": _clip(content, 1500)})
                continue
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result":
                    c = b.get("content")
                    if isinstance(c, list):
                        c = "\n".join(str(x.get("text", "")) for x in c if isinstance(x, dict))
                    seen.append({"tool_result": b.get("tool_use_id"), "is_error": bool(b.get("is_error")),
                                 "content": _clip(c or "", 1500)})
                elif b.get("type") == "text":
                    seen.append({"text": _clip(b.get("text", ""), 1500), **({"role": m["role"]} if m.get("role") != "user" else {})})
        self.log({"kind": "main", "model": body.get("model"), "tools": tools, "n_messages": len(messages),
                  "plan_at": at, "step": step, "plan_len": len(plan), "seen_after_plan": seen,
                  "first_user_head": _clip(_text_of(messages[0].get("content")) if messages else "", 600)})
        delay = 0
        if step < len(plan):
            call = plan[step]
            delay = float(call.get("delay") or 0)
            if "text" in call and "name" not in call and "parallel" not in call:
                return [{"type": "text", "text": call["text"]}], "end_turn", delay
            if "parallel" in call:
                blocks = [{"type": "tool_use", "id": f"toolu_{step:03d}_{c.get('id') or c['name'].lower()}_{self.main_requests:03d}",
                           "name": c["name"], "input": c.get("input") or {}} for c in call["parallel"]]
                return blocks, "tool_use", delay
            label = call.get("id") or call["name"].lower()
            tool_input = call.get("input") or {}
            raw = json.dumps(tool_input, ensure_ascii=False)
            if "{PLANFILE}" in raw:  # the plan-mode reminder names the plan file; put it into the call
                found = re.search(r"create your plan at (\S+?\.md) using the Write tool|plan file exists already at (\S+?\.md)",
                                  json.dumps(messages, ensure_ascii=False))
                path = (found.group(1) or found.group(2)) if found else "/nonexistent-plan-file.md"
                tool_input = json.loads(raw.replace("{PLANFILE}", path))
            return [{"type": "tool_use", "id": f"toolu_{step:03d}_{label}_{self.main_requests:03d}",
                     "name": call["name"], "input": tool_input}], "tool_use", delay
        summary = []
        for s in seen:
            if "tool_result" in s:
                summary.append(f"{s['tool_result']}:{'ERR' if s['is_error'] else 'OK'}:{s['content'][:120]}")
        return [{"type": "text", "text": "DONE " + " | ".join(summary)}], "end_turn", 0

    # ---------- http ----------

    def _handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, code, data):
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                api.log({"kind": "get", "path": self.path.split("?")[0]})
                self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "fake"}})

            def do_HEAD(self):
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                except ValueError:
                    body = {}
                path = self.path.split("?")[0]
                if "count_tokens" in path:
                    return self._json(200, {"input_tokens": 100})
                if not path.startswith("/v1/messages"):
                    api.log({"kind": "post_other", "path": path})
                    return self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "fake"}})
                blocks, stop, delay = api.reply_blocks(body)
                if delay:
                    time.sleep(delay)
                with api.lock:
                    api.count += 1
                    message_id = f"msg_fake_{api.count:05d}"
                usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0,
                         "cache_read_input_tokens": 0}
                head = {"id": message_id, "type": "message", "role": "assistant", "model": body.get("model") or "fake",
                        "stop_sequence": None, "usage": usage}
                if not body.get("stream"):
                    return self._json(200, {**head, "content": blocks, "stop_reason": stop})
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    out = [_sse("message_start", {"type": "message_start",
                                                  "message": {**head, "content": [], "stop_reason": None}})]
                    for i, block in enumerate(blocks):
                        if block["type"] == "tool_use":
                            start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
                            delta = {"type": "input_json_delta",
                                     "partial_json": json.dumps(block["input"], ensure_ascii=False)}
                        else:
                            start, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": block["text"]}
                        out.append(_sse("content_block_start", {"type": "content_block_start", "index": i,
                                                                "content_block": start}))
                        out.append(_sse("content_block_delta", {"type": "content_block_delta", "index": i,
                                                                "delta": delta}))
                        out.append(_sse("content_block_stop", {"type": "content_block_stop", "index": i}))
                    out.append(_sse("message_delta", {"type": "message_delta", "usage": {"output_tokens": 5},
                                                      "delta": {"stop_reason": stop, "stop_sequence": None}}))
                    out.append(_sse("message_stop", {"type": "message_stop"}))
                    self.wfile.write(b"".join(out))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    api.log({"kind": "client_gone"})

        return Handler
