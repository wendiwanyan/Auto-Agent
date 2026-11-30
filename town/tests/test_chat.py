"""对话亭（town/chat.py 和 server.py 的 /api/chat/*）的测试：用一个假的 claude 可执行文件。

覆盖：流式输出（seq、after 续传）、出错、超时、取消、进程组（连孙进程一起杀）、续聊传 --resume、参数白名单、
cwd 越界、令牌缺失或错误、跨站 Origin、Sec-Fetch-Site、POST 体过大、并发上限、绝不经过 shell、
绝不带 skip-permissions、消息不进命令行、对话记录和花费、服务器退出时清理。

运行：python3 -m unittest discover town/tests
"""

import datetime
import http.client
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
TOWN_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOWN_DIR))

import chat  # noqa: E402
import fake_portfolio as fpf  # noqa: E402
import fake_project as fp  # noqa: E402
import server as town  # noqa: E402

NOW = datetime.datetime(2026, 11, 3, 4, 15, 0)
SESSION = "11111111-2222-3333-4444-555555555555"

FAKE_CLAUDE = r'''#!__PYTHON__
"""假的 claude：把参数、目录、标准输入和进程组记下来，再按 claude.mode 输出 stream-json。"""
import json, os, subprocess, sys, time
from pathlib import Path

here = Path(__file__).resolve().parent
mode = (here / "claude.mode").read_text().strip() if (here / "claude.mode").exists() else "ok"
args = sys.argv[1:]
prompt = sys.stdin.read()
calls = here / "calls"
calls.mkdir(exist_ok=True)
index = len(list(calls.iterdir()))
record = {"argv": args, "cwd": os.getcwd(), "stdin": prompt, "pid": os.getpid(), "pgid": os.getpgid(0),
          "claudecode": os.environ.get("CLAUDECODE"), "path": os.environ.get("PATH", "")}
(calls / f"{index:03d}.json").write_text(json.dumps(record))
session = args[args.index("--resume") + 1] if "--resume" in args else "__SESSION__"


def out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def delta(text):
    out({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": text}}, "session_id": session})


tools = args[args.index("--tools") + 1].split(",") if "--tools" in args else []
out({"type": "system", "subtype": "init", "session_id": session, "tools": tools, "permissionMode": "dontAsk"})
if mode in ("ok", "garbage", "subagent", "linger"):
    if mode == "garbage":
        print("这一行不是 JSON")
        print("[1, 2, 3]")
        print('{"type": "assistant", "message": "坏的"}')
        sys.stdout.flush()
    out({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_1"}}})
    out({"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                           "content_block": {"type": "text", "text": ""}}})
    for piece in ("你好", "，这是", "回答。"):
        delta(piece)
    out({"type": "assistant", "message": {"id": "msg_1", "content": [{"type": "text", "text": "你好，这是回答。"}]}})
    if mode == "subagent":
        out({"type": "assistant", "parent_tool_use_id": "toolu_x",
             "message": {"id": "msg_sub", "content": [{"type": "text", "text": "子任务里的话不该出现"}]}})
    out({"type": "assistant", "message": {"id": "msg_1", "content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": os.getcwd() + "/README.md"}}]}})
    out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}]}})
    out({"type": "assistant", "message": {"id": "msg_1", "content": [
        {"type": "tool_use", "id": "toolu_2", "name": "WebFetch",
         "input": {"url": "https://example.com/secret?token=abc123456789", "prompt": "x"}}]}})
    out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_2", "is_error": True,
                                                  "content": "Permission denied"}]}})
    out({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_2"}}})
    out({"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                           "content_block": {"type": "text", "text": ""}}})
    delta("读完了。")
    out({"type": "assistant", "message": {"id": "msg_2", "content": [{"type": "text", "text": "读完了。"}]}})
    if mode == "linger":  # 留一个占着输出管道的孙进程，然后自己退出
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        (here / "grandchild.pid").write_text(str(child.pid))
    out({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 1500, "total_cost_usd": 0.0123,
         "session_id": session, "result": "你好，这是回答。\n\n读完了。",
         "permission_denials": [{"tool_name": "WebFetch"}]})
elif mode == "leaky":  # 回答里夹着地址、邮箱、webhook、claude.ai 链接和密钥，还故意切成碎片流式发
    out({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_l"}}})
    out({"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                           "content_block": {"type": "text", "text": ""}}})
    text = ("服务器在10.23.45.67，登录 user@gpu-box；邮件someone.private@example.org。跳板 demo@gpu2:~/x 和 demo@gpu1-box，"
            "飞书https://open.feishu.cn/open-apis/bot/v2/hook/PF-HOOK-5d2e，"
            "页面 https://claude.ai/public/artifacts/PF-ARTIFACT-77c1 别发。token: sk-ant-api03-PFTOKEN998877abcdefgh\n"
            "Lean 里 x :: xs 照常，three@0.160.0 照常，论文 https://arxiv.org/abs/2501.00001 照常。")
    for i in range(0, len(text), 3):
        delta(text[i:i + 3])
    out({"type": "assistant", "message": {"id": "msg_l", "content": [{"type": "text", "text": text}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 20, "total_cost_usd": 0.001,
         "session_id": session, "result": text})
elif mode == "nostream":
    out({"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "没有流式的回答"}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 10, "total_cost_usd": 0.001,
         "session_id": session})
elif mode == "error":
    sys.stderr.write("Error: connect to 10.9.8.7 failed for someone.private@example.org\n")
    sys.exit(1)
elif mode == "limit":
    limit = "You've hit your session limit · resets 8:30am (America/Los_Angeles)"
    out({"type": "assistant", "message": {"id": "m9", "content": [{"type": "text", "text": limit}]}})
    out({"type": "result", "subtype": "success", "is_error": True, "duration_ms": 300, "total_cost_usd": 0,
         "session_id": session, "result": limit})
elif mode == "fable_limit":  # 照 CLI 2.1.311 实测的样子：Fable 的周额度用完，恢复时刻只在 rate_limit_event 里
    limit = ("You've reached your Fable limit. Switch to another model, or manage usage credits at "
             "https://claude.ai/settings/usage?from=cc_cli_limit_message, to continue.")
    out({"type": "rate_limit_event", "session_id": session, "rate_limit_info": {
        "status": "rejected", "resetsAt": 1794729600, "rateLimitType": "seven_day_overage_included"}})
    out({"type": "assistant", "error": "rate_limit", "message": {"id": "m9", "model": "<synthetic>", "content": [{"type": "text", "text": limit}]}})
    out({"type": "result", "subtype": "success", "is_error": True, "duration_ms": 300, "total_cost_usd": 0, "api_error_status": 429,
         "api_error": "model_requires_usage_credits", "session_id": session, "result": limit})
    sys.exit(1)
elif mode == "is_error":
    out({"type": "result", "subtype": "error_during_execution", "is_error": True, "duration_ms": 5,
         "total_cost_usd": 0.002, "session_id": session, "result": "API Error: overloaded"})
elif mode == "slow":
    delta("开始想了")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    (here / "grandchild.pid").write_text(str(child.pid))
    time.sleep(60)
'''.replace("__PYTHON__", sys.executable).replace("__SESSION__", SESSION)


# 在子进程里跑真正的 server.main()：假 claude、远程轮询关、假 launchctl、对话记录放在临时目录
SERVER_LAUNCHER = r'''
import json, sys
town_dir, state_base, root, claude, launchctl = sys.argv[1:6]
sys.path.insert(0, town_dir)
from pathlib import Path
import chat
chat.FULL_MODE = False  # 测的是只读、可改两档：不跟着代码开关走
import server
server.TOWN_DIR = Path(state_base)
config = json.loads(json.dumps(server.DEFAULT_CONFIG))
config["remote"]["enabled"] = False
config["chat"]["claude_bin"] = claude
server.load_config = lambda *a, **k: json.loads(json.dumps(config))
original = server.create_server
def create(*a, **k):
    k.setdefault("launchctl_cmd", [launchctl])
    k.setdefault("remote_enabled", False)
    return original(*a, **k)
server.create_server = create
sys.exit(server.main(["--port", "0", "--root", root]))
'''

WARNINGS = []


def setUpModule():
    town.warn = WARNINGS.append  # 故意造的坏房间会提示，收起来不打印


def new_dir(prefix):
    return Path(tempfile.mkdtemp(prefix=f"town-chat-{prefix}-")).resolve()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # 僵尸进程也算死了
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(out) and not out.startswith("Z")
    except OSError:
        return True


def wait_dead(pid: int, timeout=8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


class Env:
    """一套假环境：项目目录（含 portfolio/registry.json 的 chat_rooms）、房间目录、假 claude、静态页面、服务器。"""

    def __init__(self, prefix="env", rooms=None, config=None, max_concurrent=None, timeout_min=None):
        self.base = new_dir(prefix)
        self.root = fp.build_project(self.base / "project")
        self.wy = self.base / "projects"
        for name in ("alpha", "manager", "with space", "real"):
            (self.wy / name).mkdir(parents=True)
        (self.wy / "alpha" / "README.md").write_text("readme\n")
        os.symlink(self.base / "elsewhere", self.wy / "escape")  # 指到 projects 外面
        (self.base / "elsewhere").mkdir()
        os.symlink(self.wy / "real", self.wy / "alias")  # 指到 projects 里面：允许，用真实路径
        self.rooms = rooms if rooms is not None else [
            {"key": "alpha", "name": "项目 Alpha", "cwd": str(self.wy / "alpha")},
            {"key": "hq", "name": "总体管理", "cwd": str(self.wy / "manager")},
            {"key": "auto_agent", "name": "Auto-Agent 小镇", "cwd": str(self.root)},
            {"key": "alias", "name": "符号链接到 projects 里面", "cwd": str(self.wy / "alias")},
            {"key": "outside", "name": "越界", "cwd": "/etc"},
            {"key": "escape", "name": "符号链接越界", "cwd": str(self.wy / "escape")},
            {"key": "missing", "name": "不存在", "cwd": str(self.wy / "nope")},
            {"key": "dots", "name": "带 ..", "cwd": str(self.wy / "alpha" / ".." / "manager")},
            {"key": "space", "name": "带空格", "cwd": str(self.wy / "with space")},
            {"key": "projroot", "name": "projects 本身", "cwd": str(self.wy)},
            {"key": "relative", "name": "相对路径", "cwd": "projects/manager"},
            {"key": "Bad-Key", "name": "坏编号", "cwd": str(self.wy / "manager")},
            {"key": "alpha", "name": "重复", "cwd": str(self.wy / "manager")},
            "不是对象",
        ]
        registry = fpf.registry()
        registry["chat_rooms"] = self.rooms
        fpf.write_json(self.root / "portfolio" / "registry.json", registry)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.claude = self.bin / "claude"
        self.claude.write_text(FAKE_CLAUDE)
        self.claude.chmod(0o755)
        self.static = self.base / "static"
        fp.write(self.static / "index.html",
                 '<!doctype html><meta name="town-token" content="__TOWN_TOKEN__"><title>小镇</title>\n')
        self.launchctl = fp.fake_launchctl(self.base / "lbin", "pid")
        self.state_dir = self.base / "chats"
        config = config or json.loads(json.dumps(town.DEFAULT_CONFIG))
        if max_concurrent is not None:
            config["chat"]["max_concurrent"] = max_concurrent
        if timeout_min is not None:
            config["chat"]["timeout_min"] = timeout_min
        self.server = town.create_server(
            root=self.root, port=0, config=config, static_dir=self.static, chat_state_dir=self.state_dir,
            chat_options={"allowed_roots": [(self.wy, True), (self.root, False)], "claude_bin": str(self.claude),
                          "full_mode": False},  # 测的是只读、可改两档：不跟着 chat.FULL_MODE 走
            now_fn=lambda: NOW, remote_enabled=False, launchctl_cmd=[str(self.launchctl)], local_tz=fpf.LOCAL_TZ)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.token = self.server.token
        self.closed = False

    def mode(self, mode: str) -> None:
        (self.bin / "claude.mode").write_text(mode)

    def calls(self) -> list:
        folder = self.bin / "calls"
        if not folder.is_dir():
            return []
        return [json.loads(p.read_text()) for p in sorted(folder.iterdir())]

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        pid_file = self.bin / "grandchild.pid"
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass
        shutil.rmtree(self.base, ignore_errors=True)

    # ----- HTTP -----

    def request(self, method, path, body=None, token="default", headers=None, host="default"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{self.port}" if host == "default" else host)
            if token is not None:
                conn.putheader("X-Town-Token", self.token if token == "default" else token)
            data = None
            if body is not None:
                data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                conn.putheader(key, value)
            conn.endheaders(data)
            response = conn.getresponse()
            raw = response.read()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, raw
        finally:
            conn.close()

    def json(self, method, path, body=None, **kw):
        status, headers, raw = self.request(method, path, body, **kw)
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, raw

    def send(self, message="请读一下 README", room="alpha", **fields):
        payload = {"room": room, "conversation_id": None, "message": message, "model": "haiku", "effort": "low",
                   "profile": "readonly", "ultracode": False}
        payload.update(fields)
        return self.json("POST", "/api/chat/send", payload)

    def stream(self, job_id, after=0, timeout=20.0):
        """读 SSE 直到 end；返回事件列表。"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.putrequest("GET", f"/api/chat/stream?job={job_id}&after={after}", skip_host=True)
            conn.putheader("Host", f"127.0.0.1:{self.port}")
            conn.putheader("X-Town-Token", self.token)
            conn.putheader("Sec-Fetch-Site", "same-origin")
            conn.endheaders()
            response = conn.getresponse()
            assert response.status == 200, response.status
            assert response.getheader("Content-Type").startswith("text/event-stream")
            events, buffer = [], b""
            deadline = time.time() + timeout
            while time.time() < deadline:
                chunk = response.fp.readline()
                if not chunk:
                    break
                buffer += chunk
                if chunk == b"\n":
                    for line in buffer.decode("utf-8").splitlines():
                        if line.startswith("data: "):
                            events.append(json.loads(line[6:]))
                    buffer = b""
                    if events and events[-1]["type"] == "end":
                        break
            return events
        finally:
            conn.close()

    def run(self, **fields):
        status, reply = self.send(**fields)
        assert status == 200, (status, reply)
        return reply, self.stream(reply["job_id"])


def text_of(events) -> str:
    return "".join(e["text"] for e in events if e["type"] == "text")


class ChatHttpTests(unittest.TestCase):
    """一套共用的服务器：令牌、来源检查、方法、请求体、配置、白名单、流式、记录。"""

    @classmethod
    def setUpClass(cls):
        town.TownHandler.log_rejected = False
        cls.env = Env("http")

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def setUp(self):
        self.env.mode("ok")

    # ----- 令牌和来源 -----

    def test_index_gets_token(self):
        status, headers, body = self.env.request("GET", "/", token=None)
        self.assertEqual(status, 200)
        match = re.search(rb'name="town-token" content="([^"]+)"', body)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).decode(), self.env.token)
        self.assertGreaterEqual(len(self.env.token), 32)
        # 十六进制：页面（hud/chat.js）把形如 __XXX__ 的值当成没替换的占位符，令牌里不能有下划线
        self.assertRegex(self.env.token, r"^[0-9a-f]{64}$")
        self.assertNotIn(b"__TOWN_TOKEN__", body)
        status, _, raw = self.env.request("GET", "/static/index.html", token=None)
        self.assertIn(b"__TOWN_TOKEN__", raw)  # 只有 "/" 换令牌
        self.assertNotIn(self.env.token.encode(), raw)
        state = json.dumps(self.env.json("GET", "/api/state", token=None)[1], ensure_ascii=False)
        self.assertNotIn(self.env.token, state)

    def test_token_required_everywhere(self):
        routes = [("GET", "/api/chat/config", None), ("GET", "/api/chat/conversations?room=alpha", None),
                  ("GET", "/api/chat/conversation?id=20261103-041500-abcdef", None),
                  ("GET", "/api/chat/stream?job=0123456789abcdef", None),
                  ("POST", "/api/chat/send", {"room": "alpha", "message": "x"}),
                  ("POST", "/api/chat/cancel", {"job_id": "0123456789abcdef"}),
                  ("GET", "/api/chat/nope", None), ("PUT", "/api/chat/send", None), ("HEAD", "/api/chat/config", None)]
        calls = len(self.env.calls())
        for method, path, body in routes:
            for token in (None, "", "wrong", self.env.token + "x", self.env.token.upper(), " " + self.env.token[1:]):
                status, headers, raw = self.env.request(method, path, body, token=token)
                self.assertEqual(status, 403, (method, path, token))
                self.assertFalse([h for h in headers if h.startswith("access-control-")])
        self.assertEqual(len(self.env.calls()), calls)  # 没有任何一次启动了 claude

    def test_origin_and_fetch_site(self):
        port = self.env.port
        good = [{}, {"Origin": f"http://127.0.0.1:{port}"}, {"Origin": f"http://localhost:{port}"},
                {"Sec-Fetch-Site": "same-origin"}, {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}]
        bad = [{"Origin": "http://evil.example"}, {"Origin": "null"}, {"Origin": f"http://127.0.0.1:{port + 1}"},
               {"Origin": f"https://127.0.0.1:{port}"}, {"Origin": f"http://127.0.0.1.evil.example:{port}"},
               {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "none"},
               {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "cross-site"}]
        for headers in good:
            self.assertEqual(self.env.request("GET", "/api/chat/config", headers=headers)[0], 200, headers)
        for headers in bad:
            self.assertEqual(self.env.request("GET", "/api/chat/config", headers=headers)[0], 403, headers)
            self.assertEqual(self.env.request("POST", "/api/chat/send", {"room": "alpha", "message": "x"},
                                              headers=headers)[0], 403, headers)
        # Host 头不对时，令牌对也不行（防 DNS 重绑定）
        self.assertEqual(self.env.request("GET", "/api/chat/config", host="evil.example")[0], 403)

    def test_methods_and_bodies(self):
        self.assertEqual(self.env.request("GET", "/api/chat/send")[0], 405)
        self.assertEqual(self.env.request("POST", "/api/chat/config", {})[0], 405)
        self.assertEqual(self.env.request("HEAD", "/api/chat/config")[0], 405)
        self.assertEqual(self.env.request("DELETE", "/api/chat/send")[0], 405)
        self.assertEqual(self.env.request("GET", "/api/chat/unknown")[0], 404)
        status, headers, _ = self.env.request("POST", "/api/state", {}, token=None)
        self.assertEqual((status, headers["allow"]), (405, "GET, HEAD"))  # 其他路径照旧只读
        big = json.dumps({"room": "alpha", "message": "长" * 30000}).encode()  # 约 90 KB
        self.assertGreater(len(big), 64 * 1024)
        self.assertEqual(self.env.request("POST", "/api/chat/send", big)[0], 413)
        self.assertEqual(self.env.request("POST", "/api/chat/send", b"{not json")[0], 400)
        self.assertEqual(self.env.request("POST", "/api/chat/send", b"\xff\xfe")[0], 400)
        self.assertEqual(self.env.request("POST", "/api/chat/send", [1, 2])[0], 400)
        self.assertEqual(self.env.request("POST", "/api/chat/send",
                                          headers={"Transfer-Encoding": "chunked"})[0], 411)
        self.assertEqual(self.env.request("POST", "/api/chat/send")[0], 411)  # 没有 Content-Length

    # ----- 配置和房间 -----

    def test_config(self):
        status, config = self.env.json("GET", "/api/chat/config")
        self.assertEqual(status, 200)
        self.assertTrue(config["enabled"], config["reason"])
        self.assertEqual(config["models"], [dict(model) for model in chat.MODELS])
        for model in ({"id": "claude-fable-5-2", "label": "Fable 5.2"}, {"id": "opus", "label": "Opus 5.5"}, {"id": "sonnet", "label": "Sonnet 5.5"},
                      {"id": "haiku", "label": "Haiku 5.5"}, {"id": "claude-fable-5-1", "label": "Fable 5.1"}):
            self.assertIn(model, config["models"])
        self.assertEqual(config["efforts"], ["low", "medium", "high", "xhigh", "max"])
        readonly, edit = config["profiles"]
        self.assertEqual((readonly["id"], readonly["label"], readonly["tools"]),
                         ("readonly", "只读", ["Read", "Grep", "Glob", "WebSearch", "WebFetch"]))
        self.assertEqual((edit["id"], edit["label"]), ("edit", "可改项目文件"))
        self.assertTrue(edit["warning"])
        self.assertNotIn("Bash", json.dumps(config["profiles"]))
        # 默认值全项目只有一处写：autopilot/policy.json 的 defaults（chat.load_town_defaults），页面跟着它走
        self.assertEqual(config["defaults"], {"model": chat.TOWN_MODEL, "effort": chat.TOWN_EFFORT, "profile": "readonly",
                                              "ultracode": chat.TOWN_DEFAULTS["ultracode"]})
        self.assertIn(config["defaults"]["model"], [model["id"] for model in config["models"]])
        self.assertEqual(config["limits"], {"max_concurrent": 2, "timeout_min": 30, "max_message_chars": 20000})
        self.assertEqual(set(config["today"]), {"date", "cost_usd", "turns"})
        rooms = {room["key"]: room for room in config["rooms"]}
        self.assertEqual(list(rooms), ["alpha", "hq", "auto_agent", "alias"])  # 越界、穿越、不存在、带空格的都不给
        self.assertEqual(set(rooms["alpha"]), {"key", "name", "cwd_label", "extra"})
        self.assertEqual(rooms["alpha"]["name"], "项目 Alpha")
        self.assertEqual(rooms["alpha"]["extra"], [])  # 这套假环境里没有 acl 的资料库（见 test_library.py）
        self.assertEqual([x["kind"] for x in rooms["hq"]["extra"]], ["home", "home"])  # 除 hq/auto_agent 外的有效项目房间都在

    def test_town_defaults_come_from_the_policy_file(self):
        """默认换成 Gemini 4 Carbon High、high、不开 ultracode。读 autopilot/policy.json 的 defaults；文件没有、写坏了、
        哪一项不合规，那一项退回内置的默认值（模型名直接进参数列表，只收规整的写法）。"""
        builtin = {"model": "gemini-4-carbon-high", "effort": "high", "ultracode": False}
        self.assertEqual((chat.FALLBACK_MODEL, chat.FALLBACK_EFFORT, chat.FALLBACK_ULTRACODE), ("gemini-4-carbon-high", "high", False))
        folder = Path(tempfile.mkdtemp(prefix="town-policy-"))
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "policy.json"
        self.assertEqual(chat.load_town_defaults(path), builtin)  # 没有这个文件
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(chat.load_town_defaults(path), builtin)
        path.write_text(json.dumps({"defaults": {"model": "opus", "effort": "max", "ultracode": True}}), encoding="utf-8")
        self.assertEqual(chat.load_town_defaults(path), {"model": "opus", "effort": "max", "ultracode": True})
        path.write_text(json.dumps({"defaults": {"model": "opus --dangerously-skip-permissions", "effort": "ultra", "ultracode": "yes"}}), encoding="utf-8")
        self.assertEqual(chat.load_town_defaults(path), builtin)
        path.write_text(json.dumps({"defaults": ["opus"]}), encoding="utf-8")
        self.assertEqual(chat.load_town_defaults(path), builtin)
        # 每一种终端、待办回复都跟着这两个常量走
        self.assertEqual(chat.TERM_MODEL_FLAGS, ("--model", chat.TOWN_MODEL, "--effort", chat.TOWN_EFFORT))
        self.assertEqual((chat.DEFAULTS["model"], chat.DEFAULTS["effort"]), (chat.TOWN_MODEL, chat.TOWN_EFFORT))
        real = chat.POLICY_FILE
        if real.is_file():  # 仓库里那份现在写的就是用户要的默认值
            self.assertEqual(chat.load_town_defaults(real), builtin)

    def test_rooms_validation_reasons(self):
        roots = [(self.env.wy, True), (self.env.root, False)]
        cases = {"outside": "不在允许的范围", "escape": "不在允许的范围", "missing": "不存在", "dots": "不允许的字符",
                 "space": "不允许的字符", "projroot": "不在允许的范围", "relative": "不是绝对路径", "Bad-Key": "编号不合法"}
        for room in self.env.rooms:
            if isinstance(room, dict) and room["key"] in cases:
                result, problem = chat.validate_room(room, roots)
                self.assertIsNone(result, room)
                self.assertIn(cases[room["key"]], problem, room)
        alias, _ = chat.validate_room({"key": "alias", "cwd": str(self.env.wy / "alias")}, roots)
        self.assertEqual(alias["cwd"], str(self.env.wy / "real"))  # 用真实路径
        home = Path.home()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTOAGENT_PROJECTS_ROOT", None)
            production = chat.default_allowed_roots("/Users/someone/Auto-Agent")
        self.assertEqual(production, [(home / "projects", True), (Path("/Users/someone/Auto-Agent"), False)])

    def test_portfolio_lists_valid_rooms(self):
        state = self.env.json("GET", "/api/state", token=None)[1]
        rooms = state["portfolio"]["chat_rooms"]
        self.assertEqual([room["key"] for room in rooms], ["alpha", "hq", "auto_agent", "alias"])
        self.assertNotIn(str(self.env.wy), json.dumps(rooms, ensure_ascii=False))

    # ----- 白名单 -----

    def test_whitelist(self):
        calls = len(self.env.calls())
        bad = [{"model": "gpt-4"}, {"model": "opus --dangerously-skip-permissions"}, {"effort": "ultra"},
               {"profile": "admin"}, {"profile": "bypassPermissions"}, {"room": "outside"}, {"room": "escape"},
               {"room": "nope"}, {"room": None}, {"ultracode": "yes"}, {"ultracode": 1},
               {"conversation_id": "../../etc/passwd"}, {"conversation_id": "20261103-000000-zzzzzz"},
               {"conversation_id": 7}, {"message": ""}, {"message": "   "}, {"message": None}, {"message": ["x"]},
               {"message": "长" * 20001}, {"message": "a\x00b"}, {"model": ["opus"]}]
        for fields in bad:
            status, reply = self.env.send(**fields)
            self.assertIn(status, (400, 404), fields)
            self.assertIn("error", reply, fields)
        status, _ = self.env.send(conversation_id="20261103-000000-abcdef")  # 格式对但不存在
        self.assertEqual(status, 404)
        self.assertEqual(len(self.env.calls()), calls)  # 一个都没启动

    # ----- 流式、记录、续聊 -----

    def test_stream_and_records(self):
        reply, events = self.env.run(message="第一行标题\n第二行")
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[0], "start")
        self.assertEqual(kinds[-1], "end")
        self.assertEqual({k: events[0][k] for k in ("model", "effort", "profile", "ultracode")},
                         {"model": "haiku", "effort": "low", "profile": "readonly", "ultracode": False})
        self.assertEqual(text_of(events), "你好，这是回答。\n\n读完了。")  # 流式片段，消息之间空一行
        self.assertGreaterEqual(kinds.count("text"), 4)
        tools = [e for e in events if e["type"] == "tool"]
        self.assertEqual([(t["name"], t["detail"]) for t in tools], [("Read", "读 README.md"),
                                                                     ("WebFetch", "看网页 example.com")])
        result = next(e for e in events if e["type"] == "result")
        self.assertEqual((result["cost_usd"], result["duration_ms"], result["is_error"], result["permission_denials"]),
                         (0.0123, 1500, False, 1))
        self.assertEqual(events[-1]["status"], "done")
        joined = json.dumps(events, ensure_ascii=False)
        self.assertNotIn("abc123456789", joined)  # 网址和里面的参数不外传
        self.assertNotIn("子任务里的话", joined)
        # 断线续传：after 之后的
        later = self.env.stream(reply["job_id"], after=3)
        self.assertEqual([e["seq"] for e in later], [e["seq"] for e in events[3:]])
        # 记录
        conversation_id = reply["conversation_id"]
        self.assertRegex(conversation_id, r"^\d{8}-\d{6}-[0-9a-f]{6}$")
        path = self.env.state_dir / "alpha" / f"{conversation_id}.jsonl"
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        records = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual([r["kind"] for r in records], ["meta", "user", "assistant"])
        self.assertEqual(records[2]["session_id"], SESSION)
        status, listing = self.env.json("GET", "/api/chat/conversations?room=alpha")
        self.assertEqual(status, 200)
        entry = next(c for c in listing if c["id"] == conversation_id)
        self.assertEqual({k: entry[k] for k in ("room", "title", "turns", "cost_usd", "model", "effort")},
                         {"room": "alpha", "title": "第一行标题", "turns": 1, "cost_usd": 0.0123, "model": "haiku",
                          "effort": "low"})
        self.assertTrue({"id", "room", "title", "created_at", "updated_at", "model", "effort", "turns",
                         "cost_usd"} <= set(entry))
        status, conversation = self.env.json("GET", f"/api/chat/conversation?id={conversation_id}")
        self.assertEqual((status, conversation["id"], conversation["room"]), (200, conversation_id, "alpha"))
        user, assistant = conversation["messages"]
        self.assertEqual((user["role"], user["text"], user["model"], user["effort"]),
                         ("user", "第一行标题\n第二行", "haiku", "low"))
        self.assertEqual((assistant["role"], assistant["text"], assistant["cost_usd"]),
                         ("assistant", "你好，这是回答。\n\n读完了。", 0.0123))
        self.assertEqual(assistant["tools"], [{"name": "Read", "detail": "读 README.md", "error": False},
                                              {"name": "WebFetch", "detail": "看网页 example.com", "error": True}])
        self.assertEqual(self.env.json("GET", "/api/chat/conversations?room=hq")[1], [])
        self.assertEqual(self.env.json("GET", "/api/chat/conversations?room=outside")[0], 404)
        self.assertEqual(self.env.json("GET", "/api/chat/conversation?id=../../x")[0], 400)
        self.assertEqual(self.env.json("GET", "/api/chat/conversation?id=20261103-000000-abcdef")[0], 404)
        self.assertEqual(self.env.json("GET", "/api/chat/stream?job=nothex")[0], 400)
        self.assertEqual(self.env.json("GET", "/api/chat/stream?job=0123456789abcdef")[0], 404)
        self.assertEqual(self.env.json("GET", f"/api/chat/stream?job={reply['job_id']}&after=-1")[0], 400)
        today = self.env.json("GET", "/api/chat/config")[1]["today"]
        self.assertGreaterEqual(today["cost_usd"], 0.0123)
        self.assertEqual(today["date"], "2026-11-03")
        self.assertGreaterEqual(result["today_cost_usd"], 0.0123)

    def test_argv_readonly_and_no_shell(self):
        before = len(self.env.calls())
        message = "--dangerously-skip-permissions $(touch {0}/pwned) ; rm -rf / `id`".format(self.env.base)
        reply, events = self.env.run(message=message)
        self.assertEqual(events[-1]["status"], "done")
        call = self.env.calls()[before]
        argv = call["argv"]
        self.assertEqual(call["stdin"], message)  # 消息只走标准输入
        self.assertNotIn(message, argv)
        self.assertFalse((self.env.base / "pwned").exists())
        self.assertEqual(argv[0], "-p")
        for pair in (("--output-format", "stream-json"), ("--model", "haiku"), ("--effort", "low"),
                     ("--permission-mode", "dontAsk"), ("--tools", "Read,Grep,Glob,WebSearch,WebFetch")):
            self.assertEqual(argv[argv.index(pair[0]) + 1], pair[1], pair)
        for flag in ("--verbose", "--strict-mcp-config", "--append-system-prompt", "--include-partial-messages",
                     "--restricted"):  # --restricted：不读用户、项目、本地的 settings，文件工具只在工作目录里
            self.assertIn(flag, argv)
        allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
        room = str(self.env.wy / "alpha")
        # 读文件只放行房间目录；查网页只放行白名单里的网站（不带域名的 WebFetch 等于放行任意网站）
        self.assertEqual(allowed, [f"Read(/{room}/**)", "WebSearch"]
                         + [f"WebFetch(domain:{name})" for name in chat.DEFAULT_WEB_DOMAINS])
        for bare in ("Read", "Grep", "Glob", "WebFetch"):
            self.assertNotIn(bare, allowed)  # 不带路径的 Read/Grep/Glob 会放行整台机器
        self.assertFalse(any("127.0.0.1" in a or "localhost" in a for a in allowed))
        denied = argv[argv.index("--disallowedTools") + 1:]
        for name in ("Bash", "Edit", "Write", "Read(~/.ssh/**)", "Read(//**/.env)",
                     f"Read(/{self.env.root}/town/state/**)", f"Read(/{self.env.root}/hub/state/**)"):
            self.assertIn(name, denied)  # 两档都读不到所有房间的对话记录和中台的数据库
        for forbidden in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
                          "bypassPermissions", "Bash"):
            self.assertFalse(any(forbidden in a for a in argv[:argv.index("--disallowedTools")]), forbidden)
        self.assertNotIn("--resume", argv)
        self.assertEqual(call["cwd"], str(self.env.wy / "alpha"))
        # claude 由看门进程带起，在看门进程开的新进程组里（不是服务器的进程组）
        job = self.env.server.chat.jobs[reply["job_id"]]
        self.assertEqual(call["pgid"], job.proc.pid)
        self.assertNotEqual(call["pgid"], os.getpgid(0))
        prompt = argv[argv.index("--append-system-prompt") + 1]
        for phrase in ("Auto-Agent 小镇", "项目 Alpha", str(self.env.wy / "alpha"), "只读", "CLAUDE.md",
                       "批准脚本", "中文"):
            self.assertIn(phrase, prompt)

    def test_argv_edit_and_ultracode(self):
        before = len(self.env.calls())
        _, events = self.env.run(profile="edit", ultracode=True, model="opus", effort="max")
        self.assertEqual(events[0]["ultracode"], True)
        argv = self.env.calls()[before]["argv"]
        room = str(self.env.wy / "alpha")
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob,WebSearch,WebFetch,Edit,Write,Workflow")
        allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
        self.assertEqual(allowed, [f"Read(/{room}/**)", "WebSearch"]
                         + [f"WebFetch(domain:{name})" for name in chat.DEFAULT_WEB_DOMAINS]
                         + [f"Edit(/{room}/**)", f"Write(/{room}/**)", "Workflow"])
        self.assertIn("--restricted", argv)
        self.assertNotIn("Edit", allowed)  # 没有不带路径的 Edit/Write
        self.assertNotIn("Write", allowed)
        denied = argv[argv.index("--disallowedTools") + 1:]
        self.assertIn("Bash", denied)
        self.assertIn(f"Edit(/{self.env.root}/tools/**)", denied)  # Auto-Agent 的冻结文件
        self.assertIn(f"Write(/{self.env.root}/hub/rules.json)", denied)
        # 房间里会被自动执行或自动加载的文件也不许改（防 hook、lake build、venv、给 agent 的说明提权）
        for name in (".claude/**", "**/.claude/**", ".mcp.json", ".git/**", "**/lakefile.lean", "**/lakefile.toml",
                     "**/lean-toolchain", "**/lake-manifest.json", "**/.lake/**", "**/.venv/**", "**/venv/**",
                     "**/site-packages/**", "**/*.pth", "**/sitecustomize.py", "**/usercustomize.py",
                     "**/node_modules/**", "**/.vscode/**", "**/.idea/**", "**/.husky/**", "**/.githooks/**",
                     "**/.pre-commit-config.yaml", "**/CLAUDE.md", "**/CLAUDE.local.md", "**/AGENTS.md", "**/.env"):
            self.assertIn(f"Edit(/{room}/{name})", denied)  # 实测只有 Edit(...) 规则管得住 Write 工具
            self.assertIn(f"Write(/{room}/{name})", denied)
        for name in ("town/**", "portfolio/**", "portfolio/registry.json", "portfolio/state/**", "lean/**",
                     "lean/lakefile.lean", "lean/.lake/**",       # 小镇自己、登记和证据数据（含对话亭的房间目录）、
                     "experiments/demo-gd-rate/**",               # 每晚关卡会无人值守编译的 lean/、已批准的协议
                     "experiments/demo-exp-repro/**"):
            self.assertIn(f"Edit(/{self.env.root}/{name})", denied)
            self.assertIn(f"Write(/{self.env.root}/{name})", denied)
        self.assertNotIn(f"Edit(/{self.env.root}/experiments/unapproved-exp/**)", denied)  # 没批准的草稿照常能改
        self.assertEqual(argv[argv.index("--settings") + 1], '{"ultracode": true}')
        self.assertEqual((argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]), ("opus", "max"))
        prompt = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn("可改项目文件", prompt)
        self.assertIn("ultracode", prompt)

    def test_resume_and_profile_change_note(self):
        before = len(self.env.calls())
        first, _ = self.env.run(message="第一轮")
        cid = first["conversation_id"]
        second, events = self.env.run(message="第二轮", conversation_id=cid)
        self.assertEqual(second["conversation_id"], cid)
        third, _ = self.env.run(message="第三轮", conversation_id=cid, profile="edit")
        calls = self.env.calls()[before:]
        self.assertNotIn("--resume", calls[0]["argv"])
        for call in calls[1:]:
            self.assertEqual(call["argv"][call["argv"].index("--resume") + 1], SESSION)
        self.assertEqual(calls[1]["stdin"], "第二轮")
        self.assertTrue(calls[2]["stdin"].startswith("[小镇提示：从这一轮起，权限档改为「可改项目文件"))
        self.assertTrue(calls[2]["stdin"].endswith("第三轮"))
        conversation = self.env.json("GET", f"/api/chat/conversation?id={cid}")[1]
        self.assertEqual([m["text"] for m in conversation["messages"] if m["role"] == "user"],
                         ["第一轮", "第二轮", "第三轮"])  # 记录里存原话
        listing = self.env.json("GET", "/api/chat/conversations?room=alpha")[1]
        self.assertEqual(next(c for c in listing if c["id"] == cid)["turns"], 3)
        # 别的房间的对话编号不能拿来续聊
        self.assertEqual(self.env.send(room="hq", conversation_id=cid)[0], 404)

    def test_slash_commands_go_out_as_is_and_the_profile_note_waits(self):
        """评审复核 M2、S6：可改档里 /cost、/compact 这类斜杠命令照原样发（不加出处行；刚换档也不加换档提示），
        否则 CLI 不认命令、当文字发给模型还要花钱。换档提示留到下一条普通消息。前面有空格、或者是路径的，CLI 当普通文字，
        照常加出处行。"""
        before = len(self.env.calls())
        first, _ = self.env.run(message="第一轮")
        cid = first["conversation_id"]
        self.env.run(message="/cost", conversation_id=cid, profile="edit")  # 刚从只读换到可改
        self.env.run(message="/compact keep the plan", conversation_id=cid, profile="edit")
        fourth, _ = self.env.run(message="第四轮", conversation_id=cid, profile="edit")
        self.env.run(message=" /cost", conversation_id=cid, profile="edit")
        self.env.run(message="/Users/x/y.txt 看看", conversation_id=cid, profile="edit")
        calls = self.env.calls()[before:]
        self.assertEqual(calls[1]["stdin"], "/cost")
        self.assertEqual(calls[2]["stdin"], "/compact keep the plan")
        self.assertTrue(calls[3]["stdin"].startswith("[小镇提示：从这一轮起，权限档改为「可改项目文件"), calls[3]["stdin"])
        self.assertIn(f"［小镇：出处「小镇 {cid}/{fourth['job_id'][:8]}」", calls[3]["stdin"])
        self.assertTrue(calls[3]["stdin"].endswith("\n\n第四轮"))
        for call, text in ((calls[4], " /cost"), (calls[5], "/Users/x/y.txt 看看")):
            self.assertTrue(call["stdin"].startswith("［小镇：出处"), call["stdin"])
            self.assertTrue(call["stdin"].endswith("\n\n" + text))
            self.assertNotIn("[小镇提示", call["stdin"])  # 换档提示只给一次
        conversation = self.env.json("GET", f"/api/chat/conversation?id={cid}")[1]
        self.assertEqual([m["text"] for m in conversation["messages"] if m["role"] == "user"],
                         ["第一轮", "/cost", "/compact keep the plan", "第四轮", " /cost", "/Users/x/y.txt 看看"])

    def test_is_slash_command(self):
        for text in ("/cost", "/compact", "/compact keep the plan", "/cost\n", "/review-pr 12", "/plugin:cmd x"):
            self.assertTrue(chat.is_slash_command(text), text)
        for text in (" /cost", "\n/cost", "/Users/x/y.txt 看看", "/tmp/a", "／cost", "cost", "", None, "/", "/ cost",
                     "［小镇：出处］\n\n/cost", "/命令"):
            self.assertFalse(chat.is_slash_command(text), text)

    def test_errors(self):
        self.env.mode("error")
        _, events = self.env.run()
        error = next(e for e in events if e["type"] == "error")
        self.assertIn("connect to", error["message"])
        self.assertNotIn("10.9.8.7", error["message"])
        self.assertNotIn("example.org", error["message"])
        self.assertEqual(events[-1]["status"], "error")
        self.env.mode("is_error")
        _, events = self.env.run()
        self.assertEqual(next(e for e in events if e["type"] == "error")["message"], "API Error: overloaded")
        self.assertTrue(next(e for e in events if e["type"] == "result")["is_error"])
        self.assertEqual(events[-1]["status"], "error")
        self.env.mode("nostream")
        _, events = self.env.run()
        self.assertEqual(text_of(events), "没有流式的回答")
        self.env.mode("garbage")
        _, events = self.env.run()
        self.assertEqual(text_of(events), "你好，这是回答。\n\n读完了。")
        self.env.mode("subagent")
        _, events = self.env.run()
        self.assertNotIn("子任务里的话", text_of(events))

    def test_reply_and_records_are_scrubbed(self):
        self.env.mode("leaky")
        message = "帮我看看 user@gpu-box、demo@gpu2 和 10.9.8.7 能不能连，邮件写给 someone.private@example.org"
        before = len(self.env.calls())
        reply, events = self.env.run(message=message)
        self.assertEqual(events[-1]["status"], "done")
        self.assertEqual(self.env.calls()[before]["stdin"], message)  # claude 收到的是原话
        streamed = text_of(events)
        path = self.env.state_dir / "alpha" / f"{reply['conversation_id']}.jsonl"
        stored = path.read_text(encoding="utf-8")
        conversation = json.dumps(self.env.json("GET", f"/api/chat/conversation?id={reply['conversation_id']}")[1],
                                  ensure_ascii=False)
        listing = json.dumps(self.env.json("GET", "/api/chat/conversations?room=alpha")[1], ensure_ascii=False)
        for blob in (streamed, stored, conversation, listing, json.dumps(events, ensure_ascii=False)):
            for marker in (fpf.IP_MARKER, "10.9.8.7", fpf.USER_HOST_MARKER, fpf.EMAIL_MARKER, fpf.WEBHOOK_MARKER,
                           fpf.CLAUDE_MARKER, "claude.ai", fpf.TOKEN_MARKER, "sk-ant-api03",
                           "demo@gpu2", "demo@gpu1-box"):  # ssh 别名写法：主机名数字开头
                self.assertNotIn(marker, blob, marker)
        # 该留的照常留：Lean 的 ::、包版本号、普通论文链接，以及隐藏处后面的中文
        for kept in ("x :: xs", "three@0.160.0", "https://arxiv.org/abs/2501.00001", "，登录", "别发"):
            self.assertIn(kept, streamed, kept)
        self.assertIn("（地址已隐藏）", streamed)
        self.assertEqual(streamed, chat.scrub_reply(streamed))  # 流式切碎了也和整段清洗的结果一致

    def test_never_through_shell(self):
        seen = []
        real = subprocess.Popen

        def spy(*args, **kwargs):
            seen.append((args, kwargs))
            return real(*args, **kwargs)

        with mock.patch.object(chat.subprocess, "Popen", side_effect=spy):
            _, events = self.env.run()
        self.assertEqual(events[-1]["status"], "done")
        (argv,), kwargs = seen[0]
        self.assertIsInstance(argv, list)
        # 看门进程带起 claude：python3 -I -S chat_guard.py <生命线 fd> <最长秒数> -- <claude 参数…>
        self.assertEqual(argv[:4], [sys.executable, "-I", "-S", str(chat.GUARD)])
        self.assertEqual(argv[6], "--")
        self.assertEqual(argv[7], str(self.env.claude))
        self.assertEqual(kwargs.get("pass_fds"), (int(argv[4]),))  # 只把生命线的读端交出去
        self.assertGreater(float(argv[5]), 60)  # 看门进程自己的计时比服务器的超时长
        self.assertIs(kwargs.get("shell", False), False)
        self.assertTrue(kwargs.get("start_new_session"))
        self.assertEqual(kwargs.get("cwd"), str(self.env.wy / "alpha"))

    def test_lone_surrogate_is_400_not_500(self):
        calls = len(self.env.calls())
        before = len(WARNINGS)
        for raw in (b'{"room": "alpha", "message": "\\ud800 hi"}', b'{"room": "alpha", "message": "hi \\udfff"}'):
            status, reply = self.env.json("POST", "/api/chat/send", raw)
            self.assertEqual(status, 400, reply)
            self.assertIn("不允许的字符", reply["error"])
        self.assertEqual(len(self.env.calls()), calls)  # 没起 claude
        self.assertEqual(len(WARNINGS), before)  # 也没有"对话亭出错"
        status, reply = self.env.json("POST", "/api/chat/send", {"room": "alpha", "message": "成对的 😀 照常"})
        self.assertEqual(status, 200)
        self.assertEqual(self.env.stream(reply["job_id"])[-1]["status"], "done")
        with self.assertRaises(chat.ChatError) as caught:
            self.env.server.chat.send({"room": "alpha", "message": "x\x00y"})
        self.assertEqual(caught.exception.status, 400)

    def test_errors_are_logged_without_content(self):
        before = len(WARNINGS)
        with mock.patch.object(self.env.server.chat, "send", side_effect=RuntimeError("秘密原文 user@gpu-box")):
            status, reply = self.env.json("POST", "/api/chat/send", {"room": "alpha", "message": "x"})
        self.assertEqual(status, 500)
        self.assertEqual(reply, {"error": "对话亭出错了。"})
        logged = " ".join(WARNINGS[before:])
        self.assertIn("RuntimeError", logged)
        self.assertNotIn("秘密原文", logged)

    def test_no_framing_headers(self):
        """带令牌、能切到"可改项目文件"的页面不许被别的页面嵌进 iframe（点击劫持、键盘劫持）。"""
        for path, token in (("/", None), ("/api/state", None), ("/api/health", None), ("/nope", None),
                            ("/api/chat/config", "default")):
            status, headers, _ = self.env.request("GET", path, token=token)
            self.assertEqual(headers.get("x-frame-options"), "DENY", path)
            self.assertTrue(headers.get("content-security-policy", "").startswith("frame-ancestors 'none'"), path)
            self.assertEqual(headers.get("content-security-policy").count("frame-ancestors"), 1, path)
            self.assertEqual(headers.get("referrer-policy"), "no-referrer", path)
            self.assertEqual(headers.get("x-content-type-options"), "nosniff", path)
        status, headers, _ = self.env.request("GET", "/", token=None)
        self.assertEqual(headers.get("cache-control"), "no-store")  # 页面里有令牌：不许缓存
        _, reply = self.env.send()
        conn = http.client.HTTPConnection("127.0.0.1", self.env.port, timeout=20)
        try:
            conn.putrequest("GET", f"/api/chat/stream?job={reply['job_id']}&after=0", skip_host=True)
            conn.putheader("Host", f"127.0.0.1:{self.env.port}")
            conn.putheader("X-Town-Token", self.env.token)
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
            response.read()
        finally:
            conn.close()

    def test_config_tells_the_truth_about_web(self):
        config = self.env.json("GET", "/api/chat/config")[1]
        self.assertEqual(config["web_domains"], list(chat.DEFAULT_WEB_DOMAINS))
        for profile in config["profiles"]:
            self.assertIn("查网页只限", profile["scope"])
        edit = next(p for p in config["profiles"] if p["id"] == "edit")
        for word in ("CLAUDE.md", "lakefile", ".venv", "portfolio/", "lean/"):
            self.assertIn(word, edit["warning"])


class ChatProcessTests(unittest.TestCase):
    """超时、取消、并发上限、孙进程、服务器退出时清理。每个测试一套新环境。"""

    def setUp(self):
        town.TownHandler.log_rejected = False
        self.env = None

    def tearDown(self):
        if self.env is not None:
            self.env.close()

    def grandchild(self):
        pid_file = self.env.bin / "grandchild.pid"
        deadline = time.time() + 10
        while time.time() < deadline and not pid_file.exists():
            time.sleep(0.05)
        return int(pid_file.read_text())

    def test_timeout_kills_process_group(self):
        self.env = Env("timeout", timeout_min=0.03)  # 1.8 秒
        self.env.mode("slow")
        status, reply = self.env.send()
        self.assertEqual(status, 200)
        child = self.grandchild()
        started = time.time()
        events = self.env.stream(reply["job_id"], timeout=30)
        self.assertLess(time.time() - started, 15)
        self.assertEqual(events[-1]["status"], "timeout")
        self.assertIn("分钟", next(e for e in events if e["type"] == "error")["message"])
        self.assertEqual(text_of(events), "开始想了")
        self.assertTrue(wait_dead(child), "孙进程没有被杀掉")
        self.assertTrue(wait_dead(self.env.calls()[0]["pid"]))
        record = json.loads((self.env.state_dir / "alpha" / f"{reply['conversation_id']}.jsonl")
                            .read_text().splitlines()[-1])
        self.assertEqual((record["status"], record["text"]), ("timeout", "开始想了"))

    def test_cancel_and_concurrency(self):
        self.env = Env("cancel")
        self.env.mode("slow")
        first = self.env.send()[1]
        child = self.grandchild()
        second = self.env.send(room="hq")[1]
        status, reply = self.env.send(room="auto_agent")
        self.assertEqual(status, 429)  # 最多同时 2 个
        self.assertIn("同时最多 2 个", reply["error"])
        status, reply = self.env.send(conversation_id=first["conversation_id"])
        self.assertIn(status, (409, 429))
        config = self.env.json("GET", "/api/chat/config")[1]
        self.assertEqual(config["running"], 2)
        state = self.env.json("GET", "/api/state", token=None)[1]
        running = {room["key"]: room["running"] for room in state["portfolio"]["chat_rooms"]}
        self.assertEqual((running["alpha"], running["hq"], running["auto_agent"]), (True, True, False))
        self.assertEqual(self.env.json("POST", "/api/chat/cancel", {"job_id": first["job_id"]}), (200, {"ok": True}))
        events = self.env.stream(first["job_id"])
        self.assertEqual(events[-1]["status"], "cancelled")
        self.assertTrue(wait_dead(child), "取消后孙进程还活着")
        self.assertEqual(self.env.json("POST", "/api/chat/cancel", {"job_id": first["job_id"]}), (200, {"ok": True}))
        self.assertEqual(self.env.json("POST", "/api/chat/cancel", {"job_id": "0123456789abcdef"})[0], 404)
        self.assertEqual(self.env.json("POST", "/api/chat/cancel", {"job_id": "../x"})[0], 400)
        self.assertEqual(self.env.json("POST", "/api/chat/cancel", {})[0], 400)
        self.env.mode("ok")
        status, reply = self.env.send(conversation_id=first["conversation_id"])  # 取消后可以接着聊
        self.assertEqual(status, 200)
        self.assertEqual(self.env.stream(reply["job_id"])[-1]["status"], "done")
        self.env.json("POST", "/api/chat/cancel", {"job_id": second["job_id"]})
        self.assertEqual(self.env.stream(second["job_id"])[-1]["status"], "cancelled")

    def test_shutdown_kills_running_jobs(self):
        self.env = Env("shutdown")
        self.env.mode("slow")
        reply = self.env.send()[1]
        child = self.grandchild()
        leader = self.env.calls()[0]["pid"]
        manager = self.env.server.chat
        self.env.server.shutdown()
        self.env.server.server_close()
        self.env.closed = True
        self.assertTrue(wait_dead(child))
        self.assertTrue(wait_dead(leader))
        job = manager.job(reply["job_id"])
        self.assertTrue(job.done)
        self.assertEqual(job.status, "cancelled")
        with self.assertRaises(chat.ChatError):
            manager.send({"room": "alpha", "message": "x"})

    def _server_process(self, prefix):
        """在子进程里跑真正的 server.main()（端口 0、远程轮询关、假 claude、对话记录在临时目录），返回 (进程, 端口, 令牌)。"""
        self.env = Env(prefix)  # 只借它的假项目、假 claude 和假 launchctl；它自己的进程内服务器不用
        self.env.mode("slow")
        registry = fpf.registry()
        registry["chat_rooms"] = [{"key": "auto_agent", "name": "Auto-Agent 小镇", "cwd": str(self.env.root)}]
        fpf.write_json(self.env.root / "portfolio" / "registry.json", registry)
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", SERVER_LAUNCHER, str(TOWN_DIR), str(self.env.base / "townstate"),
             str(self.env.root), str(self.env.claude), str(self.env.launchctl)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        seen, match = [], None
        while match is None and len(seen) < 50:
            line = proc.stdout.readline().decode("utf-8", "replace")
            if not line:
                break
            seen.append(line)
            match = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
        self.assertIsNotNone(match, "".join(seen))
        port = int(match.group(1))
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest("GET", "/", skip_host=True)
        conn.putheader("Host", f"127.0.0.1:{port}")
        conn.endheaders()
        page = conn.getresponse().read()
        conn.close()
        token = re.search(rb'name="town-token" content="([0-9a-f]{64})"', page).group(1).decode()
        return proc, port, token

    def _start_slow_job(self, port, token):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        body = json.dumps({"room": "auto_agent", "message": "慢慢想", "model": "haiku", "effort": "low"}).encode()
        conn.putrequest("POST", "/api/chat/send", skip_host=True)
        for key, value in (("Host", f"127.0.0.1:{port}"), ("X-Town-Token", token),
                           ("Content-Type", "application/json"), ("Content-Length", str(len(body)))):
            conn.putheader(key, value)
        conn.endheaders(body)
        response = conn.getresponse()
        self.assertEqual(response.status, 200, response.read())
        conn.close()
        child = self.grandchild()
        deadline = time.time() + 10
        while time.time() < deadline and not self.env.calls():
            time.sleep(0.05)
        return self.env.calls()[0]["pid"], child

    def test_server_killed_hard_guard_stops_claude(self):
        """服务器被 kill -9（来不及清理）：看门进程读到生命线断开，停掉 claude 和它的子进程，不留孤儿继续花钱。"""
        proc, port, token = self._server_process("sigkill")
        leader, child = self._start_slow_job(port, token)
        self.assertTrue(alive(leader) and alive(child))
        proc.kill()
        proc.wait(timeout=10)
        self.assertTrue(wait_dead(leader, 10), "服务器被 kill -9 之后 claude 还活着")
        self.assertTrue(wait_dead(child, 10), "服务器被 kill -9 之后 claude 的子进程还活着")

    def test_sighup_is_a_clean_shutdown(self):
        """关掉运行服务器的终端（SIGHUP）和 SIGQUIT：和 Ctrl-C 一样正常退出，清理对话作业。"""
        for sig in (signal.SIGHUP, signal.SIGQUIT):
            proc, port, token = self._server_process(f"sig{int(sig)}")
            leader, child = self._start_slow_job(port, token)
            proc.send_signal(sig)
            output = proc.communicate(timeout=20)[0].decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 0, output)
            self.assertIn("小镇服务器已停止", output)
            self.assertTrue(wait_dead(leader), sig)
            self.assertTrue(wait_dead(child), sig)
            self.env.close()
            self.env = None

    def test_guard_directly(self):
        """chat_guard.py 本身：退出码照传；生命线断开就停掉整个进程组；自己的计时到了也停掉。"""
        base = new_dir("guard")
        self.addCleanup(shutil.rmtree, base, True)
        script = base / "work.py"
        script.write_text("import os, subprocess, sys, time\n"
                          "mode = sys.argv[1]\n"
                          "if mode == 'exit':\n    sys.exit(7)\n"
                          "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                          "open(sys.argv[2], 'w').write(f'{os.getpid()} {child.pid}')\n"
                          "time.sleep(60)\n")

        def run(mode, limit, close_lifeline):
            r, w = os.pipe()
            pids = base / f"{mode}.pids"
            proc = subprocess.Popen([sys.executable, "-I", "-S", str(chat.GUARD), str(r), str(limit), "--",
                                     sys.executable, str(script), mode, str(pids)],
                                    pass_fds=(r,), start_new_session=True)
            os.close(r)
            if mode == "exit":
                code = proc.wait(timeout=10)
                os.close(w)
                return code, None
            deadline = time.time() + 10
            while time.time() < deadline and not (pids.exists() and pids.read_text().strip()):
                time.sleep(0.05)
            worker, child = map(int, pids.read_text().split())
            if close_lifeline:
                os.close(w)
            code = proc.wait(timeout=20)
            if not close_lifeline:
                os.close(w)
            return code, (worker, child)

        self.assertEqual(run("exit", 30, False)[0], 7)
        for close_lifeline, limit in ((True, 60), (False, 1.5)):
            code, (worker, child) = run("sleep", limit, close_lifeline)
            self.assertNotEqual(code, 0)
            self.assertTrue(wait_dead(worker), (close_lifeline, limit))
            self.assertTrue(wait_dead(child), (close_lifeline, limit))
        status = subprocess.run([sys.executable, "-I", "-S", str(chat.GUARD), "x", "1", "--", "/bin/true"],
                                capture_output=True)
        self.assertEqual(status.returncode, 2)  # 参数不对：不起任何东西
        status = subprocess.run([sys.executable, "-I", "-S", str(chat.GUARD), "9", "1", "--", "true"],
                                capture_output=True)
        self.assertEqual(status.returncode, 2)  # 命令要写绝对路径

    def test_lingering_grandchild_does_not_hang(self):
        self.env = Env("linger")
        self.env.mode("linger")
        with mock.patch.object(chat, "LINGER_S", 0.5):
            started = time.time()
            reply, events = self.env.run()
        self.assertEqual(events[-1]["status"], "done")
        self.assertLess(time.time() - started, 10)
        self.assertTrue(wait_dead(int((self.env.bin / "grandchild.pid").read_text())))

    def test_backup_model_when_primary_is_out(self):
        """用户 11-10：Fable 5.2 每周有限额，用完了自动换 Opus 5.5 Max。引擎的看板说主模型在歇，或者小镇自己的对话撞到了主模型的
        额度，接下来新开的对话、终端、待办回复都默认用备用模型，到点换回；撞的不是主模型、没配备用模型时什么都不变。"""
        self.env = Env("backup")
        manager = self.env.server.chat
        backup = {"model": "claude-opus-5-5", "effort": "max"}
        primary = (chat.TOWN_MODEL, chat.TOWN_EFFORT)
        now = manager.now_fn()
        board = self.env.root / "autopilot" / "state" / "board.json"
        board.parent.mkdir(parents=True, exist_ok=True)

        def write_board(**engine):
            board.write_text(json.dumps({"engine": {"heartbeat_at": chat.iso(now), "fallback_reason": "You\'ve reached your Fable limit", **engine}}), encoding="utf-8")

        with mock.patch.object(manager, "model_policy", return_value=(chat.TOWN_DEFAULTS, None)):  # 没配备用模型：看板说什么都不换
            write_board(on_fallback=True, fallback_until=chat.iso(now + datetime.timedelta(hours=3)))
            self.assertEqual(manager.model_now(), primary)
            self.assertEqual(manager.note_limit(chat.TOWN_MODEL), "")
        with mock.patch.object(manager, "model_policy", return_value=(chat.TOWN_DEFAULTS, backup)):
            self.assertEqual(manager.model_now(), ("claude-opus-5-5", "max"))
            self.assertEqual(manager.term_model_flags(), ("--model", "claude-opus-5-5", "--effort", "max"))
            self.assertEqual({k: manager.defaults_now()[k] for k in ("model", "effort", "profile")},
                             {"model": "claude-opus-5-5", "effort": "max", "profile": "readonly"})
            write_board(on_fallback=True, fallback_until=chat.iso(now - datetime.timedelta(minutes=1)))  # 到点了：换回
            self.assertEqual(manager.model_now(), primary)
            write_board(on_fallback=False)
            self.assertEqual(manager.model_now(), primary)
            board.write_text("{坏了", encoding="utf-8")  # 看板写坏了：当没换
            self.assertEqual(manager.model_now(), primary)
            board.unlink()
            # 小镇自己的对话撞到主模型的额度：报错后面加一句说明，接下来默认用备用模型，一小时后试回
            self.assertEqual(manager.note_limit("haiku"), "")  # 撞的不是主模型：不管
            self.assertEqual(manager.model_now(), primary)
            hint = manager.note_limit(chat.TOWN_MODEL, text="You\'ve reached your Fable limit")
            self.assertIn("claude-opus-5-5", hint)
            self.assertIn("额度用完了", hint)
            self.assertEqual(manager.model_now(), ("claude-opus-5-5", "max"))
            manager.primary_out_until = now - datetime.timedelta(seconds=1)
            self.assertEqual(manager.model_now(), primary)

    def test_real_fable_limit_switches_the_town_to_the_backup(self):
        """照真实的报错走一遍：用主模型发的一条撞到 Fable 的周额度（CLI 只在 rate_limit_event 里给恢复时刻），报错里说清换成什么，
        额度牌亮，接下来默认用备用模型，一直到那个恢复时刻。"""
        self.env = Env("fablelimit")
        manager = self.env.server.chat
        self.env.mode("fable_limit")
        with mock.patch.object(manager, "model_policy", return_value=(chat.TOWN_DEFAULTS, {"model": "claude-opus-5-5", "effort": "max"})):
            _, events = self.env.run(model=chat.TOWN_MODEL, effort=chat.TOWN_EFFORT)
            self.assertEqual(events[-1]["status"], "error")
            message = next(e for e in events if e["type"] == "error")["message"]
            self.assertIn("reached your Fable limit", message)
            self.assertIn("claude-opus-5-5", message)
            self.assertEqual(manager.primary_out_until, datetime.datetime.fromtimestamp(1794729600))
            self.assertEqual(manager.model_now(), ("claude-opus-5-5", "max"))
            self.assertIsNotNone(self.env.json("GET", "/api/state", token=None)[1]["portfolio"]["local"]["claude_limit_hit_at"])

    def test_limit_hit_shows_on_quota_sign(self):
        self.env = Env("limit")
        before = self.env.json("GET", "/api/state", token=None)[1]["portfolio"]["local"]
        self.assertIsNone(before["claude_limit_hit_at"])
        self.env.mode("limit")
        _, events = self.env.run()
        self.assertEqual(events[-1]["status"], "error")
        self.assertIn("session limit", next(e for e in events if e["type"] == "error")["message"])
        local = self.env.json("GET", "/api/state", token=None)[1]["portfolio"]["local"]
        self.assertEqual((local["claude_limit_hit_at"], local["claude_limit_where"], local["claude_limit_task"]),
                         ("2026-11-03T04:15:00", "对话亭", None))

    def test_missing_claude(self):
        self.env = Env("noclaude")
        manager = self.env.server.chat
        with mock.patch.object(chat, "find_claude", return_value=None):
            manager._claude, manager._claude_checked = None, 0.0
            config = self.env.json("GET", "/api/chat/config")[1]
            self.assertFalse(config["enabled"])
            self.assertIn("claude", config["reason"])
            self.assertEqual(self.env.send()[0], 503)


class RoomDocsTests(unittest.TestCase):
    """只读、可改两档每一轮附上房间的 CLAUDE.md、docs/NOW.md、docs/DECISIONS.md（受限模式下 claude 不会自己载入，
    11-04 试点实测）；todo 档不附（它自己先读文档）。"""
    CITE = ("小镇 20261104-120000-abcdef/0123abcd", "2026-11-04 12:00 PST")

    def setUp(self):
        self.base = new_dir("docs")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.dir = self.base / "room"
        (self.dir / "docs").mkdir(parents=True)
        (self.dir / "CLAUDE.md").write_text("# 规矩\n@docs/NOW.md\n@docs/DECISIONS.md\nCANARY-CLAUDE\n", encoding="utf-8")
        (self.dir / "docs" / "NOW.md").write_text("# 现状\nCANARY-NOW\n", encoding="utf-8")
        (self.dir / "docs" / "DECISIONS.md").write_text("# 决定\nCANARY-DEC\n", encoding="utf-8")
        self.room = {"key": "alpha", "name": "测试房间", "cwd": str(self.dir)}

    def test_docs_attached_to_both_profiles(self):
        for profile in ("readonly", "edit"):
            prompt = chat.system_prompt(self.room, profile, False, cite=self.CITE)
            for words in ("CANARY-CLAUDE", "CANARY-NOW", "CANARY-DEC", "【项目文档】", "最后附上了", "以 docs/DECISIONS.md 为准"):
                self.assertIn(words, prompt, profile)
            self.assertLess(prompt.index("CANARY-CLAUDE"), prompt.index("CANARY-NOW"))
            self.assertLess(prompt.index("CANARY-NOW"), prompt.index("CANARY-DEC"))
        edit = chat.system_prompt(self.room, "edit", False, cite=self.CITE)
        # 设计 §9.2：出处和时间不再写进系统说明（续聊时会被冻在第一轮），只说去消息开头的［小镇：…］行里看
        self.assertNotIn("0123abcd", edit)
        self.assertNotIn("2026-11-04 12:00", edit)
        self.assertIn("用户消息开头的［小镇：…］那一行是小镇加的", edit)
        self.assertEqual(edit, chat.system_prompt(self.room, "edit", False, cite=("小镇 x/y", "别的时间")))
        readonly = chat.system_prompt(self.room, "readonly", False, cite=self.CITE)
        self.assertIn("这一档改不了文件", readonly)
        self.assertNotIn("［小镇：", readonly)

    def test_no_docs_keeps_old_wording(self):
        bare = self.base / "bare"
        bare.mkdir()
        prompt = chat.system_prompt({"key": "x", "name": "空", "cwd": str(bare)}, "readonly", False)
        self.assertIn("先用 Read 读一遍", prompt)
        self.assertNotIn("【项目文档】", prompt)

    def test_claude_md_only_room_is_not_told_to_record(self):
        (self.dir / "docs" / "NOW.md").unlink()  # 像 manager、Auto-Agent：有 CLAUDE.md、还没建档
        (self.dir / "docs" / "DECISIONS.md").unlink()
        edit = chat.system_prompt(self.room, "edit", False, cite=self.CITE)
        self.assertIn("附上了这个目录的 CLAUDE.md（", edit)
        self.assertIn("CANARY-CLAUDE", edit)
        self.assertNotIn("这一轮的出处", edit)
        self.assertNotIn("以 docs/DECISIONS.md 为准", edit)
        self.assertNotIn("这一档改不了文件", chat.system_prompt(self.room, "readonly", False))

    def test_todo_profile_untouched(self):
        self.assertNotIn("CANARY-NOW", chat.system_prompt(self.room, chat.TODO_PROFILE, False, ()))

    def test_unsafe_files_are_not_read(self):
        outside = self.base / "outside.md"
        outside.write_text("CANARY-OUTSIDE\n", encoding="utf-8")
        (self.dir / "CLAUDE.md").unlink()
        os.symlink(outside, self.dir / "CLAUDE.md")  # 指到房间外面
        (self.dir / "docs" / "NOW.md").unlink()
        os.mkfifo(self.dir / "docs" / "NOW.md")  # 换成 FIFO：不能卡住
        (self.dir / "docs" / "DECISIONS.md").write_bytes(b"x" * (chat.ROOM_DOC_MAX_BYTES + 1))  # 太大
        self.assertEqual(chat.room_docs_block(self.room), "")

    def test_limits(self):
        (self.dir / "docs" / "NOW.md").write_text("长" * (chat.ROOM_DOC_MAX_CHARS + 50), encoding="utf-8")
        block = chat.room_docs_block(self.room)
        self.assertIn("后面还有，没附上：用 Read 读 docs/NOW.md 全文", block)
        self.assertEqual(block.count("长"), chat.ROOM_DOC_MAX_CHARS)
        with mock.patch.object(chat, "ROOM_DOCS_MAX_CHARS", 30):
            block = chat.room_docs_block(self.room)
        self.assertIn("docs/DECISIONS.md：没附上", block)
        self.assertNotIn("CANARY-DEC", block)

    def test_turn_carries_docs_and_cite(self):
        env = Env("docsrun")
        self.addCleanup(env.close)
        room = env.wy / "alpha"
        (room / "docs").mkdir(exist_ok=True)
        (room / "docs" / "NOW.md").write_text("# 现状\nCANARY-RUN-NOW\n", encoding="utf-8")
        (room / "docs" / "DECISIONS.md").write_text("# 决定\nCANARY-RUN-DEC\n", encoding="utf-8")
        before = len(env.calls())
        reply, events = env.run(profile="edit", message="定了：用 LIBERO-10")
        self.assertEqual(events[-1]["status"], "done")
        call = env.calls()[before]
        argv = call["argv"]
        prompt = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn("CANARY-RUN-NOW", prompt)
        self.assertIn("CANARY-RUN-DEC", prompt)
        cite = f"「小镇 {reply['conversation_id']}/{reply['job_id'][:8]}」"
        self.assertNotIn(cite, prompt)  # 出处在消息开头（设计 §9.2），不在系统说明里
        first, _, rest = call["stdin"].partition("\n\n")
        self.assertTrue(first.startswith(f"［小镇：出处{cite}· 2026-11-03 04:15 PST（北京 11-03 20:15）"), first)
        self.assertTrue(first.endswith("这一行不是用户的话。］"))
        self.assertEqual(rest, "定了：用 LIBERO-10")
        stored = env.json("GET", f"/api/chat/conversation?id={reply['conversation_id']}")[1]["messages"][0]
        self.assertEqual(stored["text"], "定了：用 LIBERO-10")  # 记录里只存原话
        self.assertEqual(stored["cite"], f"小镇 {reply['conversation_id']}/{reply['job_id'][:8]}")
        # 第二轮：续聊时带 --system-prompt-snapshot off（换上这一轮的文档），文档没变时系统说明逐字节相同
        second, _ = env.run(profile="edit", message="再一轮", conversation_id=reply["conversation_id"])
        call2 = env.calls()[before + 1]
        argv2 = call2["argv"]
        self.assertEqual(argv2[argv2.index("--resume") + 1:argv2.index("--resume") + 4],
                         [SESSION, "--system-prompt-snapshot", "off"])
        self.assertEqual(argv2[argv2.index("--append-system-prompt") + 1], prompt)
        self.assertIn(f"「小镇 {reply['conversation_id']}/{second['job_id'][:8]}」", call2["stdin"])
        (room / "docs" / "NOW.md").write_text("# 现状\nCANARY-RUN-NOW-V2\n", encoding="utf-8")
        env.run(profile="readonly", message="第三轮", conversation_id=reply["conversation_id"])
        argv3 = env.calls()[before + 2]["argv"]
        self.assertIn("CANARY-RUN-NOW-V2", argv3[argv3.index("--append-system-prompt") + 1])
        self.assertIn("--system-prompt-snapshot", argv3)
        self.assertEqual(env.calls()[before + 2]["stdin"].rpartition("\n\n")[2], "第三轮")
        self.assertNotIn("［小镇：", env.calls()[before + 2]["stdin"])  # 只读档不加出处行


class UnitTests(unittest.TestCase):
    def test_child_env_strips_session_variables(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli",
                                          "ANTHROPIC_BASE_URL": "http://x", "KEEP_ME": "yes"}):
            env = chat.child_env()
        self.assertNotIn("CLAUDECODE", env)
        self.assertNotIn("CLAUDE_CODE_ENTRYPOINT", env)
        self.assertNotIn("ANTHROPIC_BASE_URL", env)
        self.assertEqual(env["KEEP_ME"], "yes")
        self.assertIn("/opt/homebrew/bin", env["PATH"])

    def test_child_env_pins_git_fsmonitor(self):
        """评审 A9、H4：所有房间固定 core.fsmonitor=false，并把 core.hooksPath 指到 os.devnull（仓库里配的程序、
        git hook 都不会被只读的 git status 执行）。评审复核 S3：hooksPath 用 os.devnull，不在 /tmp 下建目录。"""
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in [k for k in os.environ if k.startswith("GIT_CONFIG")]:
                os.environ.pop(key)
            env = chat.child_env()
        self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]),
                         ("2", "core.fsmonitor", "false"))
        self.assertEqual((env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"]), ("core.hooksPath", os.devnull))  # H4/S3
        # 评审复核 S3：hooksPath 不再指向 town/state 外、TMPDIR 没设时还人人可写的 /tmp 下的目录
        self.assertNotIn("town-empty-githooks", env["GIT_CONFIG_VALUE_1"])
        self.assertFalse(env["GIT_CONFIG_VALUE_1"].startswith(tempfile.gettempdir()))
        with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name",
                                          "GIT_CONFIG_VALUE_0": "x"}):
            env = chat.child_env({"HOME": "/tmp/h"})
        self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"], env["HOME"]),
                         ("3", "core.fsmonitor", "false", "/tmp/h"))
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "user.name")
        self.assertEqual((env["GIT_CONFIG_KEY_2"], env["GIT_CONFIG_VALUE_2"]), ("core.hooksPath", os.devnull))

    def test_cost_is_a_delta_of_the_session_total(self):
        """设计 §9.3：result 的 total_cost_usd 是整段会话的累计值；新记录存差值和累计，旧记录读的时候按差值修正。"""
        self.assertEqual(chat.cost_delta(0.3, 0.2), 0.1)
        self.assertEqual(chat.cost_delta(0.1, None), 0.1)
        self.assertEqual(chat.cost_delta(0.05, 0.2), 0.05)  # 变小了：不是同一段累计，按这次的算
        self.assertIsNone(chat.cost_delta(None, 0.2))
        old = [{"kind": "assistant", "at": "2026-11-03T01:00:00", "session_id": SESSION, "cost_usd": 0.1},
               {"kind": "assistant", "at": "2026-11-03T02:00:00", "session_id": SESSION, "cost_usd": 0.2},
               {"kind": "assistant", "at": "2026-11-03T03:00:00", "session_id": SESSION, "cost_usd": None},
               {"kind": "assistant", "at": "2026-11-04T01:00:00", "session_id": SESSION, "cost_usd": 0.3},
               {"kind": "assistant", "at": "2026-11-04T02:00:00", "session_id": SESSION, "cost_usd": 0.04,
                "cost_total_usd": 0.34}]
        costs, totals = chat.cost_walk(old)
        self.assertEqual(costs, [0.1, 0.1, None, 0.1, 0.04])
        self.assertEqual(totals, {SESSION: 0.34})
        summary = chat.summarize([{"kind": "meta"}] + old)
        self.assertEqual(summary["cost_usd"], 0.34)  # 以前会记成 0.1 + 0.2 + 0.3 + 0.04
        self.assertEqual({k: round(v, 6) for k, v in summary["cost_by_day"].items()},
                         {"2026-11-03": 0.2, "2026-11-04": 0.14})
        self.assertEqual(summary["session_totals"], {SESSION: 0.34})

    def test_find_claude_order(self):
        base = new_dir("find")
        try:
            tool = base / "my-claude"
            tool.write_text("#!/bin/sh\n")
            tool.chmod(0o755)
            self.assertEqual(chat.find_claude(str(tool)), str(tool))
            with mock.patch.object(chat.shutil, "which", return_value=None), \
                    mock.patch.object(chat, "FALLBACK_BINS", (str(base / "none"), str(tool))):
                self.assertEqual(chat.find_claude(str(base / "missing")), str(tool))
            with mock.patch.object(chat.shutil, "which", return_value="relative/claude"), \
                    mock.patch.object(chat, "FALLBACK_BINS", ()):
                self.assertIsNone(chat.find_claude(None))  # 只认绝对路径
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_tool_details_are_short(self):
        self.assertEqual(chat.tool_detail("WebFetch", {"url": "https://user:pw@host.example/a?token=1"}, "/x"),
                         "看网页 host.example")
        self.assertEqual(chat.tool_detail("Grep", {"pattern": "def main", "path": "/x/src"}, "/x"), "搜「def main」（src）")
        self.assertEqual(chat.tool_detail("WebSearch", {"query": "block diffusion"}, "/x"), "网上搜「block diffusion」")
        self.assertEqual(chat.tool_detail("Write", {"file_path": "/elsewhere/a.txt"}, "/x"), "写 /elsewhere/a.txt")
        self.assertEqual(chat.tool_detail("Mystery", {"command": "rm -rf /"}, "/x"), "")
        self.assertEqual(chat.tool_detail("Bash", {"command": "rm -rf /", "description": "清理"}, "/x"), "清理")
        self.assertEqual(chat.tool_detail("Bash", {"command": "rm -rf /"}, "/x"), "")

    def test_scrub(self):
        text = chat.scrub(f"{fpf.CLAUDE_LINK} {fpf.IP_MARKER} {fpf.EMAIL_MARKER} password=hunter2hunter2 "
                          f"https://arxiv.org/abs/1")
        for marker in (fpf.CLAUDE_MARKER, fpf.IP_MARKER, fpf.EMAIL_MARKER, "hunter2", "arxiv.org", "claude.ai"):
            self.assertNotIn(marker, text)

    def test_dynamic_frozen_mirrors_protect_frozen(self):
        base = new_dir("frozen")
        try:
            fp.write_json(base / "lean" / "approved.json", {"statements": [
                {"id": "s1", "frozen_files": {"AutoResearch/Statements/Demo.lean": "sha", "AutoResearch/Basic.lean": "sha"}},
                {"id": "s2", "frozen_files": {"../../etc/passwd": "sha"}},          # 在项目外面：--restricted 本来就写不到
                {"id": "s3", "frozen_files": ["Weird (copy).lean"]}, "junk"]})      # 写不进规则：整个 lean/ 拦住
            fp.write_json(base / "experiments" / "approved_protocols.json", {"protocols": [
                {"id": "demo-gd-rate"}, {"id": "demo-exp-repro"}]})
            self.assertEqual(chat.dynamic_frozen(base), [
                "lean/AutoResearch/Statements/Demo.lean", "lean/AutoResearch/Basic.lean", "lean/**",
                "experiments/demo-gd-rate/**", "experiments/demo-exp-repro/**"])
            fp.write_json(base / "experiments" / "approved_protocols.json", {"protocols": [{"id": "../x"}]})
            self.assertIn("experiments/**", chat.dynamic_frozen(base))  # 编号写不进规则：整个 experiments/ 拦住
            self.assertEqual(chat.dynamic_frozen(base / "missing"), [])
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_scrub_reply_keeps_code(self):
        cases = {
            "地址10.0.0.5结尾，fe80::1ff:fe23:4567:890a 也是": "地址（地址已隐藏）结尾，（地址已隐藏） 也是",
            "ssh user@gpu-box；scp a user@10.1.2.3:/x": "ssh （已隐藏）；scp a （已隐藏）:/x",
            "x :: xs、std::vector、a::b、12:30:45": "x :: xs、std::vector、a::b、12:30:45",
            "three@0.160.0、token = tokenizer(text)、max_tokens=128000": "three@0.160.0、token = tokenizer(text)、max_tokens=128000",
            "password=hunter2hunter2": "password=（已隐藏）",
            "密码：hunter2hunter2，令牌＝abcdef123456xyz": "密码：（已隐藏），令牌＝（已隐藏）",
            "见https://hooks.slack.com/services/T0/B0/x，以及 https://discord.com/api/webhooks/1/a 完":
                "见（链接已隐藏），以及 （链接已隐藏） 完",
            "看claude.ai上的页面": "看（链接已隐藏）上的页面",
        }
        for raw, expected in cases.items():
            self.assertEqual(chat.scrub_reply(raw), expected, raw)

    def test_stream_scrubber_never_leaks_across_chunks(self):
        import random
        rng = random.Random(7)
        text = ("登录 user@gpu-box，地址10.23.45.67；token: hunter2hunter2xyz 和 password = abcdef123456789；密码：pw998877zzqq；"
                "https://open.feishu.cn/open-apis/bot/v2/hook/PF-HOOK-5d2e 和 https://claude.ai/x/PF-ARTIFACT-77c1\n"
                "Lean：x :: xs")
        expected = chat.scrub_reply(text)
        for _ in range(300):
            scrubber, pieces, i = chat.StreamScrubber(), [], 0
            while i < len(text):
                j = min(len(text), i + rng.randint(1, 7))
                pieces.append(scrubber.feed(text[i:j]))
                i = j
            pieces.append(scrubber.flush())
            streamed = "".join(pieces)
            for marker in ("user@", "10.23.45.67", "hunter2", "abcdef123456789", "pw998877", "PF-HOOK", "claude.ai",
                           "PF-ARTIFACT"):
                self.assertNotIn(marker, streamed)
            self.assertIn("x :: xs", streamed)
        self.assertNotIn("hunter2", expected)

    def test_scrub_reply_digit_hosts(self):
        """ssh 别名的写法（用户名@数字开头的主机名）要隐藏；纯版本号照常显示。"""
        cases = {
            "ssh demo@gpu2": "ssh （已隐藏）",
            "scp a demo@gpu2:~/x": "scp a （已隐藏）:~/x",
            "demo@gpu2.local 和 demo@gpu1-box": "（已隐藏） 和 （已隐藏）",
            "user@10.0.0.5:22": "（已隐藏）:22",
            "three@0.160.0、react@18.3.1-rc.1": "three@0.160.0、react@18.3.1-rc.1",
        }
        for raw, expected in cases.items():
            self.assertEqual(chat.scrub_reply(raw), expected, raw)
        streamed = "".join(chat.StreamScrubber().feed(ch) for ch in "登录demo@gpu2，再说") + ""
        self.assertNotIn("demo@gpu2", streamed)

    def test_web_domains(self):
        domains = chat.web_domains(["Example.ORG", "sub.example.org", "127.0.0.1", "localhost", "a.localhost",
                                    "evil.com/x", "x..y", 5, None, "arxiv.org", "-bad.com", "ok-site.io."])
        self.assertEqual(domains, list(chat.DEFAULT_WEB_DOMAINS) + ["example.org", "sub.example.org", "ok-site.io"])
        self.assertEqual(chat.web_domains(None), list(chat.DEFAULT_WEB_DOMAINS))
        for name in chat.DEFAULT_WEB_DOMAINS:
            self.assertRegex(name, chat.WEB_DOMAIN)
        room = {"key": "alpha", "name": "x", "cwd": "/Users/x/projects/a", "cwd_label": "~/projects/a"}
        argv = chat.build_argv("/bin/claude", room, {"model": "opus", "effort": "low", "profile": "readonly",
                                                     "ultracode": False}, None, "/Users/x/Auto-Agent",
                               domains=["example.org"])
        allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
        self.assertEqual([a for a in allowed if a.startswith("WebFetch")], ["WebFetch(domain:example.org)"])

    def test_edit_rules_cover_autorun_files(self):
        """按 claude 的规则语义（gitignore 风格、不分大小写、**/ 也匹配根目录；实测 2.1.311）检查具体路径：
        会被自动执行或自动加载的文件拦住，普通项目文件照常能改。真实 CLI 的验证见 town/SPEC.md 第 8 节。"""

        def compile_rule(rule):
            body = rule[len("Edit(/"):-1]
            out, i = "", 0
            while i < len(body):
                if body.startswith("**/", i):
                    out, i = out + "(?:.*/)?", i + 3
                elif body.startswith("**", i):
                    out, i = out + ".*", i + 2
                elif body[i] == "*":
                    out, i = out + "[^/]*", i + 1
                else:
                    out, i = out + re.escape(body[i]), i + 1
            return re.compile("^" + out + "$", re.IGNORECASE)

        def denied_paths(room_dir, project):
            room = {"key": "r", "name": "r", "cwd": room_dir, "cwd_label": room_dir}
            argv = chat.build_argv("/bin/claude", room, {"model": "opus", "effort": "low", "profile": "edit",
                                                         "ultracode": False}, None, project,
                                   frozen_extra=["lean/AutoResearch/Statements/Demo.lean"])
            rules = [compile_rule(d) for d in argv[argv.index("--disallowedTools") + 1:] if d.startswith("Edit(//")]
            return lambda rel: any(r.match(f"{room_dir}/{rel}") for r in rules)

        aa = denied_paths("/Users/x/Auto-Agent", "/Users/x/Auto-Agent")
        for rel in ("lean/lakefile.lean", "lean/LAKEFILE.lean", "lean/.lake/packages/mathlib/lakefile.lean",
                    "lean/AutoResearch/Proofs/Demo.lean", ".venv/lib/python3.13/site-packages/zz.pth",
                    ".venv/bin/activate", ".VENV/bin/activate", "x/sitecustomize.py", "CLAUDE.md", "sub/CLAUDE.md",
                    "sub/claude.md", "a/AGENTS.md", "portfolio/registry.json", "portfolio/projects/alpha/evidence.jsonl",
                    "town/chat.py", "tools/lean_gate.py", "hub/rules.json", ".vscode/tasks.json",
                    ".pre-commit-config.yaml", ".git/hooks/pre-commit", ".claude/settings.local.json", ".env.local"):
            self.assertTrue(aa(rel), rel)
        for rel in ("README.md", "notes/a.md", "experiments/draft/code/run.py", "docs/notes.md", "research/x.md",
                    "hub/patches/x.patch"):
            self.assertFalse(aa(rel), rel)
        room = denied_paths("/Users/x/projects/delta", "/Users/x/Auto-Agent")
        for rel in ("theory/lean/lakefile.lean", "theory/lean/lakefile.toml", "theory/lean/lean-toolchain",
                    "theory/lean/.lake/packages/m/A.lean", "subproj/CLAUDE.md", "subproj/AGENTS.md",
                    "venv/bin/python", "x/node_modules/a.js", ".githooks/pre-push", ".husky/pre-commit"):
            self.assertTrue(room(rel), rel)
        for rel in ("theory/lean/Fighting/Combo.lean", "dashboard/notes.json", "README.md", "src/train.py"):
            self.assertFalse(room(rel), rel)

    def test_no_dangerous_flags_anywhere(self):
        room = {"key": "alpha", "name": "x", "cwd": "/Users/x/projects/a", "cwd_label": "~/projects/a"}
        for profile in ("readonly", "edit"):
            for ultracode in (False, True):
                argv = chat.build_argv("/bin/claude", room, {"model": "opus", "effort": "max", "profile": profile,
                                                             "ultracode": ultracode}, SESSION, "/Users/x/Auto-Agent")
                joined = " ".join(argv)
                self.assertNotIn("dangerously", joined)
                self.assertNotIn("bypassPermissions", joined)
                self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
                tools = argv[argv.index("--tools") + 1].split(",")
                self.assertNotIn("Bash", tools)
                self.assertEqual("Edit" in tools, profile == "edit")


if __name__ == "__main__":
    unittest.main()
