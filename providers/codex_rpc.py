"""Codex app-server used strictly as a model, never as a tool executor.

All tool calls are returned to the existing Claude Code host for its original
permission checks. No dynamic tool implementation is executed in this process.
"""
import copy
import json
import os
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path

MODEL = "gpt-6.2-astra"
EFFORT = "xhigh"
FEATURES_OFF = ("shell_tool", "apps", "plugins", "multi_agent", "multi_agent_v2",
                "code_mode", "code_mode_host", "computer_use", "browser_use",
                "image_generation", "view_image", "memories", "memory_tool", "goals",
                "hooks", "shell_snapshot", "skill_mcp_dependency_install")
BASE = ("You are the model backend for Auto-Agent. The host owns all tools and permissions. "
        "Use only the supplied dynamic tools; their calls are returned to the host without execution. "
        "Do not use native tools, access files, load projects, run commands, or spawn agents. "
        "Continue the supplied conversation, following its system instructions. Return the next assistant "
        "message or tool call only. Do not summarize the transcript or discuss this relay.")


class RPCError(RuntimeError):
    pass


def catalog(target, enable_search=False):
    """Keep model capabilities but remove native shell/patch/search tool affordances."""
    home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    source = json.loads((home / "models_cache.json").read_text())
    model = copy.deepcopy(next(m for m in source["models"] if m["slug"] == MODEL))
    model.update(shell_type="disabled", apply_patch_tool_type=None, web_search_tool_type="text",
                 experimental_supported_tools=[], supports_search_tool=enable_search,
                 include_skills_usage_instructions=False, include_plugin_usage_instructions=False,
                 include_apps_usage_instructions=False, node_repl_disabled=True,
                 default_reasoning_level=EFFORT, tool_mode="direct")
    target.write_text(json.dumps({"models": [model]}))


class Client:
    def __init__(self, work, binary="/opt/homebrew/bin/codex", timeout=600, enable_search=False, effort=EFFORT):
        version = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=15)
        if version.returncode or "codex-cli 0.167.2" not in version.stdout.splitlines():
            raise RPCError("Codex CLI version changed; review the transport before running models")
        self.timeout, self.work = timeout, Path(work)
        self.events, self.deferred, self.next_id = queue.Queue(), [], 0
        path = self.work / "models.json"
        self.enable_search = enable_search
        if effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ValueError("Unsupported reasoning effort")
        self.effort = effort
        catalog(path, enable_search)
        self.config = {"model": MODEL, "review_model": MODEL, "model_reasoning_effort": self.effort,
                       "model_catalog_json": str(path), "web_search": "live" if enable_search else "disabled",
                       "mcp_servers": {}, "features": {k: False for k in FEATURES_OFF},
                       "notify": [], "sandbox_mode": "read-only", "approval_policy": "never"}
        args = [binary, "app-server", "--stdio"]
        # JSON primitives are valid TOML here; tables are passed at thread/start.
        for key, value in self.config.items():
            if key == "features":
                for feature in value:
                    args += ["-c", f"features.{feature}=false"]
            elif key != "mcp_servers":
                args += ["-c", key + "=" + json.dumps(value)]
        args += ["-c", "mcp_servers={}"]
        self.stderr = open(self.work / "rpc.stderr", "wb")
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_") and k != "OPENAI_API_KEY"}
        self.proc = subprocess.Popen(args, cwd=self.work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.stderr, env=env, bufsize=0)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self.send("initialize", {"clientInfo": {"name": "auto_agent_relay", "version": "1.0"},
                                     "capabilities": {"experimentalApi": True}})
            self.notify("initialized", {})
            effective = self.send("config/read", {"includeLayers": False}).get("config") or {}
            self.config["mcp_servers"] = {name: {"enabled": False} for name in (effective.get("mcp_servers") or {})}
            account = self.send("account/read", {"refreshToken": False}).get("account") or {}
            if account.get("type") not in ("chatgpt", "chatgptAuthTokens"):
                raise RPCError("Codex relay requires the existing ChatGPT login; API-key fallback is disabled")
            self.last_limits = self.send("account/rateLimits/read", {})
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.proc.stdout:
                try:
                    self.events.put(json.loads(line))
                except ValueError:
                    self.events.put({"invalid_json": True})
        finally:
            self.events.put({"eof": True})

    def write(self, value):
        self.proc.stdin.write((json.dumps(value, ensure_ascii=False) + "\n").encode())
        self.proc.stdin.flush()

    def notify(self, method, params):
        self.write({"method": method, "params": params})

    def receive(self, timeout=None):
        try:
            event = self.events.get(timeout=timeout or self.timeout)
        except queue.Empty:
            raise RPCError("Codex request timed out") from None
        if event.get("eof"):
            raise RPCError("Codex app-server exited before completing the request")
        if event.get("invalid_json"):
            raise RPCError("Invalid Codex app-server JSON")
        return event

    def send(self, method, params):
        self.next_id += 1
        ident = self.next_id
        self.write({"id": ident, "method": method, "params": params})
        while True:
            event = self.receive()
            if event.get("id") == ident and "method" not in event:
                if "error" in event:
                    raise RPCError(str(event["error"])[:800])
                return event.get("result") or {}
            if "method" in event and "id" in event:
                # No native approval or tool call is ever granted in the relay.
                self.write({"id": event["id"], "error": {"code": -32000, "message": "Tool execution belongs to the host"}})
                raise RPCError("Unexpected native request during initialization")
            self.deferred.append(event)

    def start(self, system, tools):
        instructions = BASE
        if self.enable_search:
            instructions += " Exception for this request: the host has authorized its server-side web search. Use native web search, then return a sourced text answer with URLs."
        result = self.send("thread/start", {"model": MODEL, "modelProvider": "openai",
            "cwd": str(self.work), "approvalPolicy": "never", "approvalsReviewer": "user",
            "sandbox": "read-only", "ephemeral": True, "config": self.config,
            "baseInstructions": instructions, "developerInstructions": system,
            "dynamicTools": tools, "allowProviderModelFallback": False})
        if result.get("model") != MODEL or result.get("reasoningEffort") != self.effort:
            raise RPCError("Codex did not accept the requested Sol/reasoning configuration")
        if result.get("approvalPolicy") != "never" or (result.get("sandbox") or {}).get("type") != "readOnly":
            raise RPCError("Codex model relay must remain read-only with no approvals")
        self.thread = result["thread"]["id"]
        return {"model": result["model"], "effort": result["reasoningEffort"], "sandbox": result["sandbox"]}

    def infer(self, inputs, disconnected=lambda: False, on_delta=lambda text: None, on_tick=lambda: None, output_schema=None):
        params = {"threadId": self.thread, "model": MODEL, "input": inputs,
                  "approvalPolicy": "never", "effort": self.effort}
        if output_schema is not None:
            params["outputSchema"] = output_schema
        self.send("turn/start", params)
        text, tools, usage, limits, trace = {}, [], {}, self.last_limits, []
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if disconnected():
                raise RPCError("Host disconnected; model request cancelled")
            on_tick()
            if self.deferred:
                event = self.deferred.pop(0)
            else:
                try:
                    event = self.events.get(timeout=0.2)
                except queue.Empty:
                    continue
            if event.get("eof") or event.get("invalid_json"):
                raise RPCError("Codex stream ended without a complete result")
            method, params = event.get("method", ""), event.get("params") or {}
            trace.append(method)
            if method == "item/tool/call" and "id" in event:
                # Return the call to Claude Code. Kill this isolated app-server in
                # finally; it never receives a tool result or executes the tool.
                name, arguments = params.get("tool"), params.get("arguments")
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    raise RPCError("Malformed dynamic tool call")
                tools.append({"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex,
                              "name": name, "input": arguments})
                return {"content": [{"type": "text", "text": t} for t in text.values() if t] + tools,
                        "stop_reason": "tool_use", "usage": usage, "rate_limits": limits, "trace": trace}
            if "id" in event and method:
                self.write({"id": event["id"], "error": {"code": -32000, "message": "Native tool execution is disabled"}})
                raise RPCError("Unexpected native tool/approval request: " + method)
            if method == "item/started":
                kind = (params.get("item") or {}).get("type")
                trace.append("item/started:" + str(kind))
                if kind not in ("userMessage", "agentMessage", "reasoning", "dynamicToolCall", "contextCompaction", "webSearch"):
                    raise RPCError("Unexpected native item: " + str(kind))
                if kind == "webSearch" and not self.enable_search:
                    raise RPCError("Native web execution is disabled")
            elif method == "item/agentMessage/delta":
                key = params.get("itemId", "text")
                text[key] = text.get(key, "") + str(params.get("delta") or "")
                on_delta(str(params.get("delta") or ""))
            elif method == "item/completed":
                item = params.get("item") or {}
                if item.get("type") == "agentMessage":
                    text[item.get("id", "text")] = str(item.get("text") or "")
            elif method == "thread/tokenUsage/updated":
                usage = (params.get("tokenUsage") or {}).get("last") or {}
            elif method == "account/rateLimits/updated":
                limits = params
            elif method == "turn/completed":
                turn = params.get("turn") or {}
                if turn.get("status") != "completed":
                    raise RPCError(json.dumps(turn.get("error") or {"message": "Codex turn interrupted"}))
                content = [{"type": "text", "text": t} for t in text.values() if t]
                if not content:
                    raise RPCError("Codex returned an empty result")
                return {"content": content, "stop_reason": "end_turn", "usage": usage,
                        "rate_limits": limits, "trace": trace}
            elif method == "error":
                if not params.get("willRetry"):
                    raise RPCError(json.dumps(params.get("error") or params))
        raise RPCError("Codex request timed out")

    def close(self):
        if getattr(self, "proc", None) is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            self.proc.stdin.close()
            self.proc.stdout.close()
            self.stderr.close()
