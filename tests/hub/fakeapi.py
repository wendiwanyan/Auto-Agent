"""本机假的 Anthropic Messages API（本身不是测试）：让真实安装的 claude CLI 按脚本一次发一个工具调用，记下 CLI 回传的结果。

用途：检查权限规则在真实 CLI 上到底放行什么、拒绝什么——权限判断是 CLI 自己做的，"模型"的回复是写死的。
不调用任何真实模型，不花钱；只监听 127.0.0.1；不记录请求头（里面有密钥字段）。
- 主循环的请求（带 Bash、Read 这类工具定义）：第 i 次回 plan[i] 这一个工具调用，脚本走完后回一句话结束。
- 其他请求（例如 WebFetch 的摘要）：回一句固定的话，并记下系统提示的开头，用来发现 CLI 有没有拿模型做权限判断。
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAIN_TOOLS = {"Bash", "Read", "Write", "Edit", "WebFetch"}


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


class FakeAPI:
    def __init__(self, plan: list):
        self.plan = plan            # [{"id": 标签, "name": 工具名, "input": {...}}, ...]
        self.results = {}           # tool_use_id -> {"is_error": bool, "content": str}
        self.side_requests = []
        self.count = 0
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.server.server_address[1]

    def tool_use_id(self, step: int) -> str:
        return f"toolu_{step:03d}_{self.plan[step]['id']}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def _reply(self, body: dict):
        """返回 (内容块, stop_reason)。"""
        tools = {t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
        messages = body.get("messages") or []
        with self.lock:
            if not tools & MAIN_TOOLS:
                system = body.get("system")
                if isinstance(system, list):
                    system = " ".join(str(s.get("text", "")) for s in system if isinstance(s, dict))
                self.side_requests.append(str(system or "")[:160])
                return [{"type": "text", "text": "ok"}], "end_turn"
            for message in messages:  # 记下 CLI 回传的每个工具结果
                for block in message.get("content") if isinstance(message.get("content"), list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        content = block.get("content")
                        if isinstance(content, list):
                            content = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
                        self.results[block.get("tool_use_id")] = {"is_error": bool(block.get("is_error")),
                                                                  "content": str(content or "")}
            # 按已经发出的工具调用数算第几步（CLI 会把同一编号的助手消息合并，不能数助手消息）
            step = sum(1 for m in messages if m.get("role") == "assistant" and isinstance(m.get("content"), list)
                       for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_use")
        if step < len(self.plan):
            call = self.plan[step]
            return [{"type": "tool_use", "id": self.tool_use_id(step), "name": call["name"],
                     "input": call["input"]}], "tool_use"
        return [{"type": "text", "text": "脚本走完了。"}], "end_turn"

    def _handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # 不打印访问日志
                pass

            def _json(self, code: int, data: dict) -> None:
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "fake"}})

            def do_HEAD(self):
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                except ValueError:
                    body = {}
                if "count_tokens" in self.path:
                    return self._json(200, {"input_tokens": 100})
                if not self.path.startswith("/v1/messages"):
                    return self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "fake"}})
                blocks, stop = api._reply(body)
                with api.lock:
                    api.count += 1
                    message_id = f"msg_fake_{api.count:05d}"  # 每次回复用不同的编号，CLI 才不会把几轮合成一条
                usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0,
                         "cache_read_input_tokens": 0}
                head = {"id": message_id, "type": "message", "role": "assistant", "model": body.get("model") or "fake",
                        "stop_sequence": None, "usage": usage}
                if not body.get("stream"):
                    return self._json(200, {**head, "content": blocks, "stop_reason": stop})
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
                        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"], ensure_ascii=False)}
                    else:
                        start, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": block["text"]}
                    out.append(_sse("content_block_start", {"type": "content_block_start", "index": i,
                                                            "content_block": start}))
                    out.append(_sse("content_block_delta", {"type": "content_block_delta", "index": i, "delta": delta}))
                    out.append(_sse("content_block_stop", {"type": "content_block_stop", "index": i}))
                out.append(_sse("message_delta", {"type": "message_delta", "usage": {"output_tokens": 5},
                                                  "delta": {"stop_reason": stop, "stop_sequence": None}}))
                out.append(_sse("message_stop", {"type": "message_stop"}))
                self.wfile.write(b"".join(out))
                self.wfile.flush()

        return Handler
