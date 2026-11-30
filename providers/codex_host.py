#!/usr/bin/env python3
"""Run the unchanged tool/permission host with every model request sent to Codex.

The loopback Anthropic protocol is transport compatibility, not a Claude model.
No tool is executed by the relay. Native Codex tools are disabled; dynamic calls
are returned to Claude Code, which retains its exact tools, hooks and approvals.
"""
import argparse
import copy
import hmac
import json
import os
import queue
import secrets
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from codex_rpc import Client, EFFORT, MODEL, RPCError

MAX_REQUEST_BYTES = 64 * 1024 * 1024


def translate(payload):
    """Preserve the complete host transcript and original JSON tool schemas."""
    tools = []
    names = set()
    choice = payload.get("tool_choice") or {}
    for tool in payload.get("tools") or []:
        name = tool.get("name")
        if not isinstance(name, str) or not name or name in names:
            raise ValueError("Invalid or duplicate host tool")
        names.add(name)
        if tool.get("type", "").startswith("web_search_"):
            # The original host has already authorized its WebSearch operation.
            # Preserve that server-side tool using Codex's native search only.
            continue
        if tool.get("type") and tool["type"] not in ("custom", "function") and "input_schema" not in tool:
            raise ValueError("Unsupported server-side tool: " + str(tool.get("type")))
        if choice.get("type") != "none":
            tools.append({"type": "function", "name": name,
                          "description": tool.get("description") or name,
                          "inputSchema": tool.get("input_schema") or {"type": "object", "properties": {}}})
    system = payload.get("system") or ""
    system = system if isinstance(system, str) else json.dumps(system, ensure_ascii=False)
    if choice.get("type") == "tool":
        system += "\nYour next response must call the tool " + str(choice.get("name"))
    elif choice.get("type") == "any":
        system += "\nYour next response must call one supplied tool."
    images = []

    def image_blocks(value):
        if isinstance(value, list):
            return [image_blocks(v) for v in value]
        if not isinstance(value, dict):
            return value
        if value.get("type") == "image":
            source = value.get("source") or {}
            if source.get("type") == "base64":
                url = "data:" + source["media_type"] + ";base64," + source["data"]
            elif source.get("type") == "url":
                # Do not add a second, unguarded network fetch surface.
                raise ValueError("Host must supply image bytes, not a remote image URL")
            else:
                raise ValueError("Unsupported image source")
            images.append({"type": "image", "url": url})
            return {"type": "text", "text": f"[Attached image {len(images)}]"}
        return {k: image_blocks(v) for k, v in value.items()}

    messages = image_blocks(payload.get("messages") or [])
    transcript = "Continue this conversation. The JSON contains historical message roles and tool results:\n"
    transcript += json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    return system, tools, [{"type": "text", "text": transcript}, *images]


def anthropic_usage(raw):
    cached = int(raw.get("cachedInputTokens") or 0)
    return {"input_tokens": max(0, int(raw.get("inputTokens") or 0) - cached),
            "cache_creation_input_tokens": int(raw.get("cacheWriteInputTokens") or 0),
            "cache_read_input_tokens": cached,
            "output_tokens": int(raw.get("outputTokens") or 0)}


class Streamer:
    """Translate live Codex text deltas into the host's existing SSE protocol."""
    def __init__(self, handler, model):
        self.handler, self.index, self.text_open, self.had_text = handler, 0, False, False
        self.last_write = time.monotonic()
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.end_headers()
        self.event("message_start", {"type": "message_start", "message": {
            "id": "msg_" + uuid.uuid4().hex, "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0}}})

    def event(self, kind, value):
        self.handler.wfile.write(("event: " + kind + "\ndata: " + json.dumps(value, ensure_ascii=False) + "\n\n").encode())
        self.handler.wfile.flush()
        self.last_write = time.monotonic()

    def ping(self):
        if time.monotonic() - self.last_write > 5:
            self.event("ping", {"type": "ping"})

    def text(self, value):
        if not value:
            return
        if not self.text_open:
            self.event("content_block_start", {"type": "content_block_start", "index": self.index,
                                                "content_block": {"type": "text", "text": ""}})
            self.text_open, self.had_text = True, True
        self.event("content_block_delta", {"type": "content_block_delta", "index": self.index,
                                           "delta": {"type": "text_delta", "text": value}})

    def finish(self, message):
        if not self.had_text:
            for block in message["content"]:
                if block["type"] == "text":
                    self.text(block["text"])
        if self.text_open:
            self.event("content_block_stop", {"type": "content_block_stop", "index": self.index})
            self.index += 1
        for block in message["content"]:
            if block["type"] != "tool_use":
                continue
            self.event("content_block_start", {"type": "content_block_start", "index": self.index,
                                                "content_block": {**block, "input": {}}})
            self.event("content_block_delta", {"type": "content_block_delta", "index": self.index,
                                               "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"], ensure_ascii=False)}})
            self.event("content_block_stop", {"type": "content_block_stop", "index": self.index})
            self.index += 1
        self.event("message_delta", {"type": "message_delta", "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                                     "usage": message["usage"]})
        self.event("message_stop", {"type": "message_stop"})
        self.handler.close_connection = True


def rate_event(snapshot, rejected=False):
    """Only map windows whose duration is known; retain the raw Codex snapshot."""
    if not isinstance(snapshot, dict):
        return None
    candidates = list((snapshot.get("rateLimitsByLimitId") or {}).values())
    if isinstance(snapshot.get("rateLimits"), dict):
        candidates.append(snapshot["rateLimits"])
    windows = {}
    for limit in candidates:
        for name in ("primary", "secondary"):
            window = limit.get(name) or {}
            minutes, reset, percent = window.get("windowDurationMins"), window.get("resetsAt"), window.get("usedPercent")
            kind = "five_hour" if minutes == 300 else "seven_day" if minutes == 10080 else None
            if kind and isinstance(reset, (int, float)) and isinstance(percent, (int, float)):
                candidate = {"resetsAt": reset, "utilization": percent / 100.0,
                             "status": "rejected" if rejected or percent >= 100 else "allowed"}
                previous = windows.get(kind)
                if previous is None or (reset, percent) > (previous["resetsAt"], previous["utilization"] * 100):
                    windows[kind] = candidate
    if not windows:
        return None
    kind = max(windows, key=lambda k: windows[k]["resetsAt"] if windows[k]["status"] == "rejected" else 0)
    return {"type": "rate_limit_event", "provider": "codex", "codex_rate_limits": snapshot,
            "rate_limit_info": {"rateLimitType": kind, **windows[kind], "unifiedWindows": windows}}


class Relay(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, work, token, binary, automatic=False, threshold=0.8, effort=EFFORT):
        self.work, self.token, self.binary = Path(work), token, binary
        self.records = queue.Queue()
        self.clients, self.lock = set(), threading.Lock()
        self.automatic, self.threshold = automatic, threshold
        self.effort = effort
        super().__init__(("127.0.0.1", 0), Handler)

    def close_clients(self):
        with self.lock:
            clients = list(self.clients)
        for client in clients:
            client.close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *args):
        pass  # Never log prompts, tokens, or loopback bearer credentials.

    def respond(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def disconnected(self):
        if not select.select([self.connection], [], [], 0)[0]:
            return False
        return self.connection.recv(1, socket.MSG_PEEK) == b""

    def do_POST(self):
        auth = self.headers.get("X-AutoAgent-Relay-Token") or self.headers.get("x-api-key") or self.headers.get("Authorization", "").removeprefix("Bearer ")
        if self.headers.get("Origin") or not hmac.compare_digest(auth, self.server.token):
            self.respond(403, {"type": "error", "error": {"type": "authentication_error", "message": "Relay access denied"}})
            return
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if size < 1 or size > MAX_REQUEST_BYTES:
                raise ValueError("Invalid request size")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError("Expected JSON object")
        except (ValueError, TypeError):
            self.respond(400, {"type": "error", "error": {"type": "invalid_request_error", "message": "Invalid relay request"}})
            return
        path = self.path.split("?", 1)[0].rstrip("/")
        if path == "/v1/messages/count_tokens":
            # Conservative transport estimate only; never entered into a usage ledger.
            self.respond(200, {"input_tokens": max(1, len(json.dumps(payload).encode()) // 3)})
            return
        if path != "/v1/messages":
            self.respond(404, {"type": "error", "error": {"type": "invalid_request_error", "message": "Unsupported relay endpoint"}})
            return
        client, streamer = None, None
        try:
            system, tools, inputs = translate(payload)
            if payload.get("stream"):
                streamer = Streamer(self, payload.get("model") or MODEL)
            with tempfile.TemporaryDirectory(prefix="request-", dir=self.server.work) as work:
                search = any(t.get("type", "").startswith("web_search_") for t in payload.get("tools") or [])
                client = Client(work, self.server.binary, enable_search=search, effort=self.server.effort)
                with self.server.lock:
                    self.server.clients.add(client)
                config = client.start(system, tools)
                if self.server.automatic:
                    snapshots = list((client.last_limits.get("rateLimitsByLimitId") or {}).values())
                    snapshots.append(client.last_limits.get("rateLimits") or {})
                    for snapshot in snapshots:
                        for kind in ("primary", "secondary"):
                            window = snapshot.get(kind) or {}
                            if isinstance(window.get("usedPercent"), (int, float)) and window["usedPercent"] >= self.server.threshold * 100:
                                raise RPCError("Codex quota reserve reached; pause until the reported reset")
                schema = ((payload.get("output_config") or {}).get("format") or {}).get("schema")
                result = client.infer(inputs, self.disconnected,
                                      on_delta=streamer.text if streamer else lambda text: None,
                                      on_tick=streamer.ping if streamer else lambda: None,
                                      output_schema=schema)
                if tools and (payload.get("tool_choice") or {}).get("type") in ("any", "tool") and result["stop_reason"] != "tool_use":
                    raise RPCError("Codex did not return the required host tool call")
                permitted = {tool["name"] for tool in tools}
                if any(block.get("name") not in permitted for block in result["content"] if block["type"] == "tool_use"):
                    raise RPCError("Codex returned an unknown host tool")
                record = {"provider": "codex", **config, "usage": result["usage"],
                          "usage_known": bool(result["usage"]), "rate_limits": result["rate_limits"],
                          "native_local_tool_executions": 0, "server_web_search_enabled": search,
                          "host_tools": [{"name": t.get("name"), "type": t.get("type", "function")} for t in payload.get("tools") or []],
                          "trace": result["trace"]}
                self.server.records.put(record)
                message = {"id": "msg_" + uuid.uuid4().hex, "type": "message", "role": "assistant",
                           "model": payload.get("model") or MODEL, "content": result["content"],
                           "stop_reason": result["stop_reason"], "stop_sequence": None,
                           "usage": anthropic_usage(result["usage"])}
                if streamer:
                    streamer.finish(message)
                else:
                    self.respond(200, message)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            error = str(exc)[:1500]
            self.server.records.put({"provider": "codex", "error": error, "usage_known": False,
                                     "rate_limits": getattr(client, "last_limits", None)})
            try:
                # Do not let the host silently fall back to a Claude subscription.
                value = {"type": "error", "error": {"type": "invalid_request_error", "message": "Codex backend: " + error}}
                if streamer:
                    streamer.event("error", value)
                    self.close_connection = True
                else:
                    self.respond(403, value)
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            if client is not None:
                with self.server.lock:
                    self.server.clients.discard(client)
                client.close()



def host_env(original, relay):
    env = dict(original)
    token = relay.token
    headers = env.get("ANTHROPIC_CUSTOM_HEADERS", "").strip()
    env.update(ANTHROPIC_BASE_URL=f"http://127.0.0.1:{relay.server_port}",
               ANTHROPIC_CUSTOM_HEADERS=(headers + "\n" if headers else "") + "X-AutoAgent-Relay-Token: " + token,
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_TELEMETRY="1", DISABLE_ERROR_REPORTING="1",
               ANTHROPIC_MODEL=MODEL, ANTHROPIC_DEFAULT_OPUS_MODEL=MODEL,
               ANTHROPIC_DEFAULT_SONNET_MODEL=MODEL, ANTHROPIC_DEFAULT_HAIKU_MODEL=MODEL,
               CLAUDE_CODE_SUBAGENT_MODEL=MODEL, CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS="1")
    for name in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        env.pop(name, None)
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-bin", default="/opt/homebrew/bin/codex")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("host command required after --")
    if "--max-budget-usd" in command:
        print("Codex subscription dollars are unknown; refusing a call whose USD hard limit cannot be verified.", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="autoagent-codex-relay-") as work:
        os.chmod(work, 0o700)
        effort = command[command.index("--effort") + 1] if "--effort" in command else EFFORT
        relay = Relay(work, secrets.token_hex(32), args.codex_bin, automatic="--max-turns" in command, effort=effort)
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        env = host_env(os.environ, relay)
        json_output = "--output-format" in command and "stream-json" in command
        child = subprocess.Popen(command, env=env, stdin=None, stdout=subprocess.PIPE if json_output else None,
                                 stderr=None, bufsize=0)
        terminating = False

        def stop(signum, frame):
            nonlocal terminating
            terminating = True
            child.send_signal(signum)
            relay.close_clients()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        requests, usage_known, errors, pending_usage = 0, True, [], []
        totals = {}
        last_limits = None

        def records():
            nonlocal requests, usage_known, last_limits
            while True:
                try:
                    record = relay.records.get_nowait()
                except queue.Empty:
                    return
                requests += 1
                usage_known &= record.get("usage_known", False)
                if record.get("usage"):
                    pending_usage.append(record["usage"])
                    for key, amount in record["usage"].items():
                        if isinstance(amount, int):
                            totals[key] = totals.get(key, 0) + amount
                last_limits = record.get("rate_limits") or last_limits
                if record.get("error"):
                    errors.append(record["error"])

        try:
            if json_output:
                for line in child.stdout:
                    records()
                    try:
                        value = json.loads(line)
                    except ValueError:
                        sys.stdout.buffer.write(line)
                        sys.stdout.buffer.flush()
                        continue
                    value["provider"] = "codex"
                    value["backend_model"], value["backend_effort"] = MODEL, relay.effort
                    if value.get("type") == "assistant":
                        if not usage_known:
                            (value.get("message") or {}).pop("usage", None)
                        elif pending_usage:
                            delta_usage = {}
                            for raw in pending_usage:
                                for key, amount in raw.items():
                                    if isinstance(amount, int):
                                        delta_usage[key] = delta_usage.get(key, 0) + amount
                            (value.get("message") or {})["usage"] = anthropic_usage(delta_usage)
                            pending_usage.clear()
                    if value.get("type") == "result":
                        value["total_cost_usd"] = None
                        value["cost_status"] = "unknown"
                        value["codex_requests"] = requests
                        value["codex_usage_known"] = usage_known
                        value["codex_usage"] = totals
                        value["usage"] = anthropic_usage(totals) if usage_known else None
                        for key in ("modelUsage", "model_usage_since_last_result"):
                            for info in (value.get(key) or {}).values():
                                if isinstance(info, dict):
                                    info.update(costUSD=None, costBasis="unknown", provider="codex")
                        limited = any("usageLimit" in e or "usage limit" in e.lower() or "quota" in e.lower() for e in errors)
                        quota = rate_event(last_limits, limited)
                        if quota:
                            print(json.dumps(quota), flush=True)
                        if limited:
                            reserve = any("quota reserve" in e.lower() for e in errors)
                            value.update(is_error=True, api_error="usage_limit_reached", quota_reserve=reserve)
                            value["result"] = ("Codex 已到额度保留线，等待窗口重置；进度和宿主会话已保留。" if reserve else
                                               "Codex usage limit reached; progress and host session preserved.")
                    print(json.dumps(value, ensure_ascii=False), flush=True)
            code = child.wait()
            return code
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
            relay.shutdown()
            relay.close_clients()
            relay.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
