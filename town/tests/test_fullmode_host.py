"""对话亭「完整模式」的集成测试：真的小镇服务器 + 一个会说控制协议的假 claude（fake_hosted.py）。

覆盖：代码开关关着时什么都不变；浏览器配对（配对码只在系统弹窗里、HttpOnly cookie、令牌不够）；每个房间先同意；
确认卡（允许、这一轮不再问、拒绝带原话、拒绝并停下）、提问框（按选项原文对、出处加在问题后、四个人工节点只能告诉
Claude 自己定）、计划审批（批准后自动接受改文件、固定文档照样弹卡）；只认第一次回答（409）、画面对不上（422）、
作废（410）、非 JSON（415）；小镇的 hook（批准脚本、调小镇接口、git config、写 .claude/ 拦下；nohup 要问）；
停下这段回答 / 全部停掉；插话；确认等太久；后台在跑不占名额；切模式；握手失败；续聊参数和续聊编号找不到；
不支持的控制请求回错误；小镇写给 claude 的每一行都是 JSON、从不写 role assistant；待办、角标、场景的等你确认；
记录（ask、ask_end、act、event、每个 result 一条 assistant）和对话接口里的出处。

运行：python3 -m unittest discover town/tests
"""

import datetime
import http.client
import json
import os
import shutil
import stat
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
import fake_hosted  # noqa: E402
import fake_portfolio as fpf  # noqa: E402
import fake_project as fp  # noqa: E402
import fullmode  # noqa: E402
import server as town  # noqa: E402
import sessionlog  # noqa: E402

NOW = datetime.datetime(2026, 11, 4, 10, 15, 0)
WARNINGS = []


def setUpModule():
    town.warn = WARNINGS.append
    town.TownHandler.log_rejected = False


class FullEnv:
    """一套假环境：项目目录、三个房间、会说控制协议的假 claude、完整模式打开、配对弹窗换成记下配对码。"""

    def __init__(self, prefix="full", full_mode=True, max_concurrent=None):
        self.base = Path(tempfile.mkdtemp(prefix=f"town-full-{prefix}-")).resolve()
        self.root = fp.build_project(self.base / "project")
        self.wy = self.base / "home" / "projects"
        for name in ("alpha", "manager", "delta"):
            (self.wy / name).mkdir(parents=True)
        self.acl = self.wy / "alpha"
        (self.acl / "docs").mkdir()
        (self.acl / "CLAUDE.md").write_text("# 规矩\n@docs/NOW.md\n@docs/DECISIONS.md\n", encoding="utf-8")
        (self.acl / "docs" / "NOW.md").write_text("# 现状\n", encoding="utf-8")
        (self.acl / "docs" / "DECISIONS.md").write_text("# 决定\n", encoding="utf-8")
        self.home = self.base / "home"
        self.config_dir = self.home / ".claude"
        self.config_dir.mkdir(parents=True)
        self.rooms = [{"key": "alpha", "name": "项目 Alpha", "cwd": str(self.acl)},
                      {"key": "hq", "name": "总体管理", "cwd": str(self.wy / "manager")},
                      {"key": "delta", "name": "项目 Delta", "cwd": str(self.wy / "delta")},
                      {"key": "auto_agent", "name": "Auto-Agent 小镇", "cwd": str(self.root)}]
        registry = fpf.registry()
        registry["chat_rooms"] = self.rooms
        fpf.write_json(self.root / "portfolio" / "registry.json", registry)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.claude = self.bin / "claude"
        self.claude.write_text(fake_hosted.FAKE_HOSTED_CLAUDE)
        self.claude.chmod(0o755)
        self.static = self.base / "static"
        fp.write(self.static / "index.html", '<!doctype html><meta name="town-token" content="__TOWN_TOKEN__">\n')
        self.launchctl = fp.fake_launchctl(self.base / "lbin", "pid")
        self.state_dir = self.base / "state" / "chats"
        self.codes = []
        config = json.loads(json.dumps(town.DEFAULT_CONFIG))
        if max_concurrent is not None:
            config["chat"]["max_concurrent"] = max_concurrent
        self.server = town.create_server(
            root=self.root, port=0, config=config, static_dir=self.static, chat_state_dir=self.state_dir,
            chat_options={"allowed_roots": [(self.wy, True), (self.root, False)], "claude_bin": str(self.claude),
                          "full_mode": full_mode, "pair_notify": self._notify,
                          "env_extra": {"HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.config_dir)}},
            now_fn=lambda: NOW, remote_enabled=False, launchctl_cmd=[str(self.launchctl)], local_tz=fpf.LOCAL_TZ)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.token = self.server.token
        self.cookie = None
        self.manager = self.server.chat
        self.closed = False

    def _notify(self, code):
        self.codes.append(code)
        return True

    def scenario(self, turns, **extra) -> None:
        (self.bin / "claude.scenario").write_text(json.dumps({"turns": turns, **extra}, ensure_ascii=False))

    def calls(self) -> list:
        folder = self.bin / "calls"
        return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))] if folder.is_dir() else []

    def lines(self, index=-1) -> list:
        """假 claude 第 index 次运行时收到（>）和发出（<）的每一行。"""
        logs = sorted((self.bin / "calls").glob("*.jsonl"))
        if not logs:
            return []
        return [json.loads(line) for line in logs[index].read_text(encoding="utf-8").splitlines()]

    def received(self, index=-1) -> list:
        return [x["msg"] for x in self.lines(index) if x["dir"] == ">"]

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        shutil.rmtree(self.base, ignore_errors=True)

    # ----- HTTP -----

    def request(self, method, path, body=None, *, token="default", cookie="default", browser=True, headers=None,
                content_type="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{self.port}")
            if token is not None:
                conn.putheader("X-Town-Token", self.token if token == "default" else token)
            if browser:
                conn.putheader("Sec-Fetch-Site", "same-origin")
                if method == "POST":
                    conn.putheader("Origin", f"http://127.0.0.1:{self.port}")
            value = self.cookie if cookie == "default" else cookie
            if value:
                conn.putheader("Cookie", f"{fullmode.PAIR_COOKIE}={value}")
            data = None
            if body is not None:
                data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
                if content_type:
                    conn.putheader("Content-Type", content_type)
                conn.putheader("Content-Length", str(len(data)))
            for key, val in (headers or {}).items():
                conn.putheader(key, val)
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

    def pair(self) -> None:
        status, reply = self.json("POST", "/api/chat/pair/start", {})
        assert status == 200, (status, reply)
        status, headers, raw = self.request("POST", "/api/chat/pair/finish", {"code": self.codes[-1]})
        assert status == 200, (status, raw)
        cookie = headers["set-cookie"]
        self.cookie = cookie.split(";", 1)[0].split("=", 1)[1]

    def consent(self, room="alpha") -> dict:
        status, inv = self.json("GET", f"/api/chat/inventory?room={room}")
        assert status == 200, (status, inv)
        status, reply = self.json("POST", "/api/chat/consent", {"room": room, "fingerprint": inv["fingerprint"]})
        assert status == 200, (status, reply)
        return inv

    def send(self, message="请做一下", room="alpha", **fields):
        payload = {"room": room, "conversation_id": None, "message": message, "model": "haiku", "effort": "low",
                   "profile": "full", "ultracode": False, "mode": "manual"}
        payload.update(fields)
        return self.json("POST", "/api/chat/send", payload)

    def wait_event(self, job_id, pred, timeout=15.0):
        job = self.manager.job(job_id)
        deadline = time.time() + timeout
        seen = 0
        while time.time() < deadline:
            events, done = job.events_after(seen, 0.2)
            for event in events:
                seen = event["seq"]
                if pred(event):
                    return event
            if done and not events:
                break
        raise AssertionError(f"等不到事件：{[e['type'] for e in job.events]}")

    def wait_ask(self, job_id, timeout=15.0):
        return self.wait_event(job_id, lambda e: e["type"] == "ask" and not e.get("closed"), timeout)

    def wait_end(self, job_id, timeout=30.0):
        return self.wait_event(job_id, lambda e: e["type"] == "end", timeout)

    def answer(self, job_id, ask, decision, **fields):
        body = {"job_id": job_id, "ask_id": ask["ask_id"], "shown_sha256": ask["input_sha256"], "decision": decision}
        body.update(fields)
        return self.json("POST", "/api/chat/answer", body)

    def records(self, conversation_id, room="alpha") -> list:
        path = self.state_dir / room / f"{conversation_id}.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def responses(received) -> list:
    """小镇回给假 claude 的 control_response（按顺序）。"""
    return [m["response"] for m in received if m.get("type") == "control_response"]


def bash(command, **extra):
    return {"tool": "Bash", "input": {"command": command, "description": "测试"}, **extra}


class SwitchOffTests(unittest.TestCase):
    """代码开关关着：什么都和以前一样——没有完整模式这一档，不用配对，send 选不了 full。"""

    def test_switch_off(self):
        env = FullEnv("off", full_mode=False)
        self.addCleanup(env.close)
        status, config = env.json("GET", "/api/chat/config", browser=False, cookie=None)
        self.assertEqual(status, 200)
        self.assertNotIn("full", config)
        self.assertEqual([p["id"] for p in config["profiles"]], ["readonly", "edit"])
        status, reply = env.send(cookie=None)
        self.assertEqual(status, 400)
        self.assertIn("profile 只能取", reply["error"])
        self.assertEqual(env.json("POST", "/api/chat/pair/start", {}, cookie=None)[0], 404)
        self.assertEqual(env.json("GET", "/api/chat/inventory?room=alpha", cookie=None)[1].get("code"), "no_full")
        self.assertEqual(env.json("GET", "/api/chat/pending", cookie=None, browser=False)[1]["count"], 0)
        state = env.json("GET", "/api/state", token=None, cookie=None, browser=False)[1]
        self.assertTrue(all(r["waiting"] == 0 for r in state["portfolio"]["chat_rooms"]))
        # 只读档不用配对就能用（和以前一样）
        env.scenario([[{"text": "好的。"}]])
        status, reply = env.json("POST", "/api/chat/send", {"room": "alpha", "message": "x", "profile": "readonly"},
                                 cookie=None, browser=False)
        self.assertEqual(status, 200, reply)
        self.assertEqual(env.json("POST", "/api/chat/send", {"room": "alpha", "message": "x", "mode": "manual"},
                                  cookie=None)[1].get("code"), "bad_mode")


class PairingTests(unittest.TestCase):
    """评审 A1：页面令牌任何本机程序都读得到；开着完整模式时，控制接口和读对话的接口另要配对过的浏览器。"""

    @classmethod
    def setUpClass(cls):
        cls.env = FullEnv("pair")

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def test_token_alone_is_not_enough(self):
        env = self.env
        env.cookie = None
        routes = [("POST", "/api/chat/send", {"room": "alpha", "message": "x", "profile": "full"}),
                  ("POST", "/api/chat/answer", {"job_id": "0" * 16, "ask_id": "0" * 16}),
                  ("POST", "/api/chat/followup", {"job_id": "0" * 16, "message": "x"}),
                  ("POST", "/api/chat/mode", {"job_id": "0" * 16, "mode": "acceptEdits"}),
                  ("POST", "/api/chat/consent", {"room": "alpha", "fingerprint": "x"}),
                  ("POST", "/api/chat/terminal", {"room": "alpha"}),
                  ("POST", "/api/chat/cancel", {"job_id": "0" * 16}),
                  ("GET", "/api/chat/conversations?room=alpha", None),
                  ("GET", "/api/chat/conversation?id=20261104-101500-abcdef", None),
                  ("GET", "/api/chat/stream?job=0123456789abcdef", None),
                  ("GET", "/api/chat/pending", None), ("GET", "/api/chat/inventory?room=alpha", None),
                  ("POST", "/api/todo/reply", {"key": "acl:A1", "text": "x"})]
        for method, path, body in routes:
            for cookie in (None, "0" * 64, "not-hex"):
                status, reply = env.json(method, path, body, cookie=cookie)
                self.assertEqual(status, 403, (path, cookie))
                self.assertEqual(reply.get("code"), "need_pairing", path)
        self.assertEqual(env.calls(), [])  # 一个 claude 都没起
        # config 不用配对（页面要先知道配没配）
        status, config = env.json("GET", "/api/chat/config", cookie=None)
        self.assertEqual((status, config["full"]["paired"]), (200, False))

    def test_pairing_flow(self):
        env = self.env
        env.cookie = None
        before = len(env.codes)
        # 配对也只认浏览器发来的（命令行程序伪造这两个头也没用：配对码只在系统弹窗里）
        self.assertEqual(env.json("POST", "/api/chat/pair/start", {}, browser=False)[0], 403)
        status, reply = env.json("POST", "/api/chat/pair/start", {})
        self.assertEqual(status, 200)
        self.assertEqual(len(env.codes), before + 1)
        code = env.codes[-1]
        self.assertRegex(code, r"^\d{6}$")
        self.assertNotIn(code, json.dumps(reply))  # 配对码绝不在 HTTP 里回
        self.assertEqual(env.json("POST", "/api/chat/pair/finish", {"code": "12345"})[0], 400)
        wrong = "000000" if code != "000000" else "111111"
        status, reply = env.json("POST", "/api/chat/pair/finish", {"code": wrong})
        self.assertEqual((status, reply["code"]), (403, "wrong_code"))
        self.assertEqual(env.request("POST", "/api/chat/pair/finish", {"code": code}, content_type="text/plain")[0], 415)
        status, headers, _ = env.request("POST", "/api/chat/pair/finish", {"code": code})
        self.assertEqual(status, 200)
        cookie = headers["set-cookie"]
        for part in ("HttpOnly", "SameSite=Strict", "Path=/", f"{fullmode.PAIR_COOKIE}="):
            self.assertIn(part, cookie)
        value = cookie.split(";", 1)[0].split("=", 1)[1]
        self.assertRegex(value, r"^[0-9a-f]{64}$")
        self.assertEqual(env.json("POST", "/api/chat/pair/finish", {"code": code})[1]["code"], "no_code")  # 只能用一次
        stored = (env.base / "state" / fullmode.PAIRS_FILE)
        self.assertEqual(stat.S_IMODE(stored.stat().st_mode), 0o600)
        self.assertNotIn(value, stored.read_text())  # 服务器只存散列
        env.cookie = value
        status, config = env.json("GET", "/api/chat/config")
        self.assertTrue(config["full"]["paired"])
        self.assertEqual(env.json("GET", "/api/chat/pending")[0], 200)
        # 有 cookie 但不带浏览器的头：照样 403
        self.assertEqual(env.json("GET", "/api/chat/pending", browser=False)[0], 403)

    def test_code_dies_after_five_wrong_tries(self):
        store = fullmode.PairStore(self.env.base / "pairs-test.json", notify=lambda code: True)
        self.assertTrue(store.start()["ok"])
        code = store._code[0]
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(fullmode.PAIR_MAX_TRIES):
            self.assertIsNone(store.finish(wrong)[0])
        self.assertEqual(store.finish(code)[1][1], "no_code")


class FullModeTests(unittest.TestCase):
    """每个测试一套新环境（假 claude 的剧本不同）。"""

    def setUp(self):
        self.env = FullEnv(self._testMethodName[5:20])
        self.addCleanup(self.env.close)
        self.env.pair()

    def start(self, turns, message="请做一下", room="alpha", consent=True, **fields):
        self.env.scenario(turns, **fields.pop("scenario", {}))
        if consent:
            self.env.consent(room)
        status, reply = self.env.send(message, room=room, **fields)
        self.assertEqual(status, 200, reply)
        return reply

    # ----- 同意、参数 -----

    def test_consent_and_inventory(self):
        env = self.env
        env.scenario([[{"text": "好"}]])
        status, reply = env.send()
        self.assertEqual((status, reply["code"]), (400, "need_consent"))
        (env.acl / ".claude").mkdir()
        (env.acl / ".claude" / "settings.json").write_text(json.dumps({
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 guard.py"}]}]},
            "permissions": {"allow": ["Bash(make test)"]}, "env": {"SECRET_THING": "value-not-shown"}}))
        status, inv = env.json("GET", "/api/chat/inventory?room=alpha")
        self.assertEqual(status, 200)
        texts = " ".join(item["text"] for item in inv["items"])
        for word in ("python3 guard.py", "Bash(make test)", "SECRET_THING"):
            self.assertIn(word, texts)
        self.assertNotIn("value-not-shown", json.dumps(inv))  # env 只列名字
        status, reply = env.json("POST", "/api/chat/consent", {"room": "alpha", "fingerprint": "f" * 64})
        self.assertEqual((status, reply["code"]), (409, "stale_inventory"))
        env.json("POST", "/api/chat/consent", {"room": "alpha", "fingerprint": inv["fingerprint"]})
        status, reply = env.send()
        self.assertEqual(status, 200, reply)
        self.assertFalse(reply["strict"])
        env.wait_end(reply["job_id"])
        # 设置变了：照样能发，但这一轮每一步都问（小镇 hook 对一切回 ask）
        (env.acl / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(*)"]}}))
        status, reply = env.send(conversation_id=reply["conversation_id"])
        self.assertEqual(status, 200)
        self.assertTrue(reply["strict"])
        self.assertTrue(env.json("GET", "/api/chat/inventory?room=alpha")[1]["changed"])
        # auto_agent 默认不开（评审 B10），没开的房间不能同意
        status, reply = env.json("POST", "/api/chat/consent", {"room": "auto_agent", "fingerprint": "x"})
        self.assertEqual((status, reply["code"]), (400, "full_unavailable"))

    def test_argv(self):
        env = self.env
        first = self.start([[{"text": "第一轮"}]])
        env.wait_end(first["job_id"])
        second = env.send("第二轮", conversation_id=first["conversation_id"], mode="plan")[1]
        env.wait_end(second["job_id"])
        a1, a2 = env.calls()[0]["argv"], env.calls()[1]["argv"]
        for flag in ("--input-format", "--permission-prompt-tool", "--include-partial-messages", "--strict-mcp-config",
                     "--append-system-prompt", "--settings", "--allowedTools", "--disallowedTools"):
            self.assertIn(flag, a1)
        self.assertEqual(a1[a1.index("--permission-prompt-tool") + 1], "stdio")
        self.assertEqual(a1[a1.index("--permission-mode") + 1], "default")
        self.assertEqual(a2[a2.index("--permission-mode") + 1], "plan")
        session = a1[a1.index("--session-id") + 1]
        self.assertNotIn("--resume", a1)
        self.assertEqual(a2[a2.index("--resume") + 1:a2.index("--resume") + 4], [session, "--system-prompt-snapshot", "off"])
        self.assertNotIn("--session-id", a2)
        self.assertEqual(json.loads(a1[a1.index("--settings") + 1]),
                         {"useAutoModeDuringPlan": False, "permissions": {"disableAutoMode": "disable"},
                          "disableAllHooks": True, "sandbox": {"autoAllowBashIfSandboxed": False}})
        prompt = a1[a1.index("--append-system-prompt") + 1]
        self.assertEqual(prompt, a2[a2.index("--append-system-prompt") + 1])  # 每轮一字不差
        for word in ("完整模式", "四个人工节点", "不要调用小镇自己的接口", "run_in_background", "nohup"):
            self.assertIn(word, prompt)
        for argv in (a1, a2):
            for bad in ("--restricted", "--tools", "--setting-sources", "--add-dir", "--dangerously-skip-permissions",
                        "--permission-prompts"):
                self.assertNotIn(bad, argv)
            self.assertFalse(any("bypassPermissions" in a or "dontAsk" in a for a in argv))
        denied = a1[a1.index("--disallowedTools") + 1:]
        for rule in (f"Edit(/{env.acl}/.claude/**)", f"Edit(/{env.wy / 'manager'}/CLAUDE.md)",
                     f"Edit(/{env.root}/town/**)", f"Write(/{env.root}/portfolio/**)", "Edit(~/.claude/settings.json)",
                     "Edit(~/Library/LaunchAgents/**)", "Edit(~/.gitconfig)", f"Read(/{env.root}/town/state/**)",
                     "Read(~/.ssh/**)"):
            self.assertIn(rule, denied)
        self.assertNotIn("Bash", denied)
        call = env.calls()[0]
        self.assertEqual(call["git_config"], ["core.fsmonitor", "false"])
        self.assertEqual(call["state_events"], "1")
        # 第一轮的 user 记录带小镇定的会话编号（第一轮崩了也能续上）
        records = env.records(first["conversation_id"])
        user = records[1]
        self.assertEqual((user["kind"], user["session_id"], user["session_new"], user["act_id"], user["mode"]),
                         ("user", session, True, first["job_id"], "manual"))
        # 出处行在消息开头；记录里只存原话
        sent = next(m for m in env.received(0) if m.get("type") == "user")
        text = sent["message"]["content"]
        self.assertTrue(text.startswith(f"［小镇：出处「小镇 {first['conversation_id']}/{first['job_id'][:8]}」"), text)
        self.assertTrue(text.endswith("\n\n请做一下"))
        self.assertEqual(sent["uuid"], user["msg_uuid"])
        self.assertEqual(user["text"], "请做一下")

    def test_every_line_is_json_and_never_assistant(self):
        env = self.env
        reply = self.start([[bash("touch a.txt"), {"text": "好"}]])
        ask = env.wait_ask(reply["job_id"])
        env.answer(reply["job_id"], ask, "allow")
        env.wait_end(reply["job_id"])
        lines = env.lines(0)
        self.assertFalse([x for x in lines if x["dir"] == "bad"])
        for msg in env.received(0):
            self.assertIn(msg.get("type"), ("control_request", "control_response", "user"))
            if msg.get("type") == "user":
                self.assertEqual(msg["message"]["role"], "user")
        init = next(m for m in env.received(0) if m.get("type") == "control_request")
        self.assertEqual(init["request"]["subtype"], "initialize")
        self.assertEqual(init["request"]["hooks"], fullmode.TOWN_HOOKS)

    # ----- 确认卡 -----

    def test_allow_once_and_records(self):
        env = self.env
        reply = self.start([[bash("touch made.txt"), {"text": "做完了"}]])
        job_id = reply["job_id"]
        ask = env.wait_ask(job_id)
        self.assertEqual((ask["kind"], ask["tool"], ask["offers"]), ("permission", "Bash",
                                                                      ["allow", "allow_turn", "deny", "deny_stop"]))
        self.assertEqual(ask["turn_rule"], "Bash(touch made.txt)")
        self.assertEqual(json.loads(ask["input_json"])["command"], "touch made.txt")
        self.assertEqual(ask["input_sha256"], fullmode.sha256_text(ask["input_json"]))
        self.assertEqual(ask["views"][0]["shown"], "touch made.txt")
        self.assertEqual(ask["wait_left_s"], fullmode.ASK_WAIT_S)
        # 待办、角标、场景
        status, pending = env.json("GET", "/api/chat/pending")
        self.assertEqual((pending["count"], pending["by_room"]), (1, {"alpha": 1}))
        self.assertNotIn("input_json", pending["items"][0])
        status, todo_view = env.json("GET", "/api/todo")
        first = todo_view["items"][0]
        self.assertEqual((first["kind"], first["ask_id"], first["counted"]), ("chat_ask", ask["ask_id"], True))
        self.assertEqual(todo_view["counts"]["chat_ask"], 1)
        state = env.json("GET", "/api/state", token=None, cookie=None, browser=False)[1]
        self.assertEqual({r["key"]: r["waiting"] for r in state["portfolio"]["chat_rooms"]}["alpha"], 1)
        conv = env.json("GET", f"/api/chat/conversation?id={reply['conversation_id']}")[1]
        self.assertEqual([a["ask_id"] for a in conv["pending_asks"]], [ask["ask_id"]])
        self.assertEqual(conv["running"]["state"], "waiting")
        # 画面对不上 422；非 JSON 415；错的决定 400
        bad = dict(ask, input_sha256="0" * 64)
        self.assertEqual(env.answer(job_id, bad, "allow")[1]["code"], "stale_view")
        self.assertEqual(env.request("POST", "/api/chat/answer", {"job_id": job_id}, content_type="text/plain")[0], 415)
        self.assertEqual(env.answer(job_id, ask, "answer")[0], 400)
        status, result = env.answer(job_id, ask, "allow")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["outcome"], "allowed")
        self.assertEqual(result["cite"], f"小镇 {reply['conversation_id']}/{result['act_id'][:8]}")
        # 第二个标签页再答：409，说明是在别的标签页答过了
        status, again = env.answer(job_id, ask, "deny")
        self.assertEqual((status, again["code"], again["by"]), (409, "already_answered", "another_tab"))
        end = env.wait_end(job_id)
        self.assertEqual(end["status"], "done")
        self.assertTrue((env.acl / "made.txt").exists())
        answer = [r for r in responses(env.received(0)) if (r.get("response") or {}).get("behavior")][0]["response"]
        self.assertEqual(answer, {"behavior": "allow"})  # CLI 给的"总是允许"建议（localSettings、setMode）一律不转发
        self.assertFalse((env.acl / ".claude").exists())
        # 作废以后再答：410
        self.assertIn(env.answer(job_id, ask, "allow")[0], (409, 410))
        records = env.records(reply["conversation_id"])
        kinds = [r["kind"] for r in records]
        self.assertEqual(kinds[:2], ["meta", "user"])
        for kind in ("ask", "act", "ask_end", "assistant"):
            self.assertIn(kind, kinds)
        self.assertLess(kinds.index("act"), kinds.index("ask_end"))  # 先记你的操作，再发给 CLI
        act = next(r for r in records if r["kind"] == "act")
        self.assertEqual((act["act"], act["decision"], act["act_id"]), ("permission", "allow", result["act_id"]))
        reply_record = next(r for r in records if r["kind"] == "assistant")
        self.assertEqual((reply_record["status"], reply_record["cost_usd"], reply_record["cost_total_usd"]),
                         ("done", 0.01, 0.01))
        # 卡关掉以后，作业事件里那条 ask 的原文换成了一句话
        job = env.manager.job(job_id)
        redacted = next(e for e in job.events if e["type"] == "ask")
        self.assertTrue(redacted["closed"])
        self.assertNotIn("input_json", redacted)
        conv = env.json("GET", f"/api/chat/conversation?id={reply['conversation_id']}")[1]
        roles = [m["role"] for m in conv["messages"]]
        self.assertEqual(roles, ["user", "act", "assistant"])
        self.assertEqual(conv["messages"][1]["cite"], result["cite"])
        session = env.calls()[0]["argv"][env.calls()[0]["argv"].index("--session-id") + 1]
        self.assertNotIn("terminal_resume", conv)  # 假 claude 没写会话记录：--resume 找不到，不给“接着”
        fp.write(env.config_dir / "projects" / sessionlog.folder_name(env.acl) / f"{session}.jsonl", "{}\n")
        conv = env.json("GET", f"/api/chat/conversation?id={reply['conversation_id']}")[1]
        self.assertEqual(conv["terminal_resume"]["session_id"], session)

    def test_allow_turn_deny_with_words_and_stop(self):
        env = self.env
        reply = self.start([[bash("touch one.txt"), bash("touch two.txt"), bash("rm -rf build"), {"text": "完"}]])
        job_id = reply["job_id"]
        ask = env.wait_ask(job_id)
        self.assertEqual(env.answer(job_id, ask, "allow_turn")[0], 200)
        ask2 = env.wait_event(job_id, lambda e: e["type"] == "ask" and not e.get("closed") and e["ask_id"] != ask["ask_id"])
        status, result = env.answer(job_id, ask2, "deny", words="别建 two，名字不对")
        self.assertEqual(status, 200)
        ask3 = env.wait_event(job_id, lambda e: e["type"] == "ask" and not e.get("closed")
                              and e["ask_id"] not in (ask["ask_id"], ask2["ask_id"]))
        self.assertEqual(env.answer(job_id, ask3, "deny_stop")[0], 200)
        end = env.wait_end(job_id)
        self.assertEqual(end["status"], "cancelled")
        answers = [r["response"] for r in responses(env.received(0)) if (r.get("response") or {}).get("behavior")]
        self.assertEqual(answers[0], {"behavior": "allow", "updatedPermissions": [
            {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "touch one.txt"}], "behavior": "allow",
             "destination": "session"}]})
        self.assertEqual(answers[1]["behavior"], "deny")
        self.assertTrue(answers[1]["message"].startswith(f"［小镇：出处「小镇 {reply['conversation_id']}/{result['act_id'][:8]}」"))
        self.assertTrue(answers[1]["message"].endswith("用户拒绝了这一步。他说：别建 two，名字不对"))
        self.assertEqual(answers[2], {"behavior": "deny", "message": "用户拒绝并停下了。", "interrupt": True})
        act = [r for r in env.records(reply["conversation_id"]) if r["kind"] == "act"][1]
        self.assertEqual(act["text"], "别建 two，名字不对")

    def test_turn_rule_only_for_simple_commands(self):
        env = self.env
        reply = self.start([[bash("ls *.py | head > x.txt"), {"text": "完"}]])
        ask = env.wait_ask(reply["job_id"])
        self.assertNotIn("allow_turn", ask["offers"])
        self.assertIsNone(ask["turn_rule"])
        status, reply2 = env.answer(reply["job_id"], ask, "allow_turn")
        self.assertEqual(status, 400)
        env.answer(reply["job_id"], ask, "deny")
        env.wait_end(reply["job_id"])

    def test_symlink_target_is_shown_and_rechecked(self):
        """评审 B6：改文件卡写出链接的真实目标；回答那一刻真实目标变了（链接被换过）就作废并替你拒绝。"""
        env = self.env
        (env.acl / "a.txt").write_text("a\n")
        (env.acl / "b.txt").write_text("b\n")
        os.symlink(env.acl / "a.txt", env.acl / "link.txt")
        reply = self.start([[{"tool": "Edit", "input": {"file_path": str(env.acl / "link.txt"), "old_string": "a",
                                                         "new_string": "A"}}, {"text": "完"}]])
        ask = env.wait_ask(reply["job_id"])
        target = next(v for v in ask["views"] if v["label"].startswith("真实目标"))
        self.assertIn("a.txt", target["shown"])
        (env.acl / "link.txt").unlink()
        os.symlink(env.acl / "b.txt", env.acl / "link.txt")
        status, result = env.answer(reply["job_id"], ask, "allow")
        self.assertEqual((status, result["code"], result["why"]), (410, "gone", "target_changed"))
        self.assertEqual(env.answer(reply["job_id"], ask, "allow")[0], 410)
        env.wait_end(reply["job_id"])
        body = [r["response"] for r in responses(env.received(0)) if (r.get("response") or {}).get("behavior")][0]
        self.assertEqual(body["behavior"], "deny")
        self.assertIn("目标文件", body["message"])

    def test_invisible_characters_are_marked(self):
        env = self.env
        evil = "echo safe‮)txt.exe(​; rm -rf ~\r"
        reply = self.start([[bash(evil), {"text": "完"}]])
        ask = env.wait_ask(reply["job_id"])
        shown = ask["views"][0]["shown"]
        for marker in ("⟨U+202E⟩", "⟨U+200B⟩", "⟨CR⟩"):
            self.assertIn(marker, shown)
        self.assertNotIn("‮", shown)
        self.assertEqual(set(ask["warnings"]) >= {"双向文字控制符", "零宽字符", "控制字符"}, True)
        self.assertEqual(json.loads(ask["input_json"])["command"], evil)  # 原文一字不差
        self.assertNotIn("allow_turn", ask["offers"])
        env.answer(reply["job_id"], ask, "deny")
        env.wait_end(reply["job_id"])

    # ----- 提问框、计划 -----

    def test_question_answered_with_cite(self):
        env = self.env
        questions = [{"question": "这次评测用哪个数据集？", "header": "数据集", "multiSelect": False,
                      "options": [{"label": "Bench-10", "description": "长任务"},
                                  {"label": "Bench-90", "description": "任务多"}]},
                     {"question": "要哪些基线？", "header": "基线", "multiSelect": True,
                      "options": [{"label": "ModelA", "description": "小"}, {"label": "ModelB", "description": "大"}]}]
        reply = self.start([[{"tool": "AskUserQuestion", "input": {"questions": questions}, "hook": False},
                             {"text": "收到"}]])
        job_id = reply["job_id"]
        ask = env.wait_ask(job_id)
        self.assertEqual((ask["kind"], ask["offers"]), ("question", ["answer", "skip", "stop"]))
        self.assertEqual([o["label"] for o in ask["questions"][0]["options"]], ["Bench-10", "Bench-90"])
        for bad in ([{"q": 0, "labels": ["Bench-100"]}], [{"q": 0, "labels": ["Bench-10", "Bench-90"]}],
                    [{"q": 5, "labels": ["x"]}], [{"q": 0}], []):
            self.assertEqual(env.answer(job_id, ask, "answer", answers=bad)[0], 400, bad)
        status, result = env.answer(job_id, ask, "answer", answers=[
            {"q": 0, "labels": ["Bench-10"]}, {"q": 1, "labels": ["ModelA"], "other": "再加 ModelC"}])
        self.assertEqual(status, 200, result)
        env.wait_end(job_id)
        body = [r["response"] for r in responses(env.received(0)) if (r.get("response") or {}).get("behavior")][0]
        tag = f"［出处 {result['cite']}］"
        self.assertEqual(body["behavior"], "allow")
        self.assertEqual(body["updatedInput"]["answers"], {f"这次评测用哪个数据集？{tag}": "Bench-10",
                                                           f"要哪些基线？{tag}": ["ModelA", "再加 ModelC"]})
        self.assertNotIn("response", body["updatedInput"])  # 加了 response 会把答案藏掉（实测）
        act = next(r for r in env.records(reply["conversation_id"]) if r["kind"] == "act")
        self.assertEqual(act["answers"][0], {"q": 0, "question": "这次评测用哪个数据集？", "labels": ["Bench-10"],
                                             "other": None})
        self.assertEqual(len(act["ask"]["questions"][1]["options"]), 2)  # 题目和全部选项一起存下

    def test_human_gate_question_cannot_be_answered(self):
        env = self.env
        questions = [{"question": "要不要现在批准实验协议 demo？", "header": "协议", "multiSelect": False,
                      "options": [{"label": "批准", "description": ""}, {"label": "再等等", "description": ""}]}]
        reply = self.start([[{"tool": "AskUserQuestion", "input": {"questions": questions}, "hook": False},
                             {"text": "好"}]])
        ask = env.wait_ask(reply["job_id"])
        self.assertEqual(ask["offers"], ["gate", "stop"])
        self.assertEqual(ask["human_gate"], "批准实验协议")
        status, reply2 = env.answer(reply["job_id"], ask, "answer", answers=[{"q": 0, "labels": ["批准"]}])
        self.assertEqual(status, 400)
        self.assertEqual(env.answer(reply["job_id"], ask, "gate")[0], 200)
        env.wait_end(reply["job_id"])
        body = [r["response"] for r in responses(env.received(0)) if (r.get("response") or {}).get("behavior")][0]
        self.assertEqual(body["behavior"], "deny")
        self.assertIn("四个人工节点", body["message"])
        self.assertIn("不要写成已经批准", body["message"])

    def test_duplicate_options_are_refused(self):
        env = self.env
        questions = [{"question": "选哪个？", "header": "x", "multiSelect": False,
                      "options": [{"label": "A", "description": ""}, {"label": "Ａ", "description": ""}]}]
        reply = self.start([[{"tool": "AskUserQuestion", "input": {"questions": questions}, "hook": False},
                             {"text": "好"}]])
        env.wait_end(reply["job_id"])
        body = [r["response"] for r in responses(env.received(0)) if (r.get("response") or {}).get("behavior")][0]
        self.assertEqual(body["behavior"], "deny")
        self.assertIn("一样的选项", body["message"])

    def test_plan_approval_then_auto_accept(self):
        env = self.env
        target = env.acl / "notes.md"
        reply = self.start([[{"tool": "ExitPlanMode", "input": {"plan": "# 计划\n1. 改 notes.md\n"}, "hook": False},
                             {"tool": "Write", "input": {"file_path": str(target), "content": "新内容\n"}},
                             {"tool": "Edit", "input": {"file_path": str(env.acl / "docs" / "NOW.md"),
                                                        "old_string": "# 现状", "new_string": "# 现状（改）"}},
                             bash("touch after.txt"), {"text": "完"}]], mode="plan")
        job_id = reply["job_id"]
        ask = env.wait_ask(job_id)
        self.assertEqual((ask["kind"], ask["offers"]), ("plan", ["approve", "approve_edits", "revise", "stop"]))
        self.assertIn("改 notes.md", ask["plan"])
        self.assertEqual(env.answer(job_id, ask, "revise")[0], 400)  # "再改改"要写字
        self.assertEqual(env.answer(job_id, ask, "approve", then="acceptEdits")[0], 200)
        auto = env.wait_event(job_id, lambda e: e["type"] == "auto")
        self.assertIn("notes.md", auto["detail"])
        # 被 CLAUDE.md 导入的 NOW.md 照样弹卡（评审 A5）；命令照样弹卡，卡上写着这一轮自动接受过的改动（A6）
        doc_ask = env.wait_event(job_id, lambda e: e["type"] == "ask" and not e.get("closed") and e["tool"] == "Edit")
        env.answer(job_id, doc_ask, "deny")
        bash_ask = env.wait_event(job_id, lambda e: e["type"] == "ask" and not e.get("closed") and e["tool"] == "Bash")
        self.assertEqual(bash_ask["auto_edits"], ["写 notes.md"])
        env.answer(job_id, bash_ask, "allow")
        env.wait_end(job_id)
        self.assertEqual(target.read_text(), "新内容\n")
        modes = [e for e in env.manager.job(job_id).events if e["type"] == "mode"]
        self.assertEqual([(m["mode"], m["by"]) for m in modes], [("acceptEdits", "cli")])
        records = env.records(reply["conversation_id"])
        self.assertTrue(any(r["kind"] == "ask_end" and r["outcome"] == "auto_allowed" for r in records))
        plan_act = next(r for r in records if r["kind"] == "act" and r["act"] == "plan")
        self.assertEqual((plan_act["choice"], plan_act["then"]), ("批准，并自动接受改文件", "acceptEdits"))

    def test_mode_switch_while_running(self):
        env = self.env
        reply = self.start([[{"sleep": 1.5}, {"text": "完"}]])
        job_id = reply["job_id"]
        env.wait_event(job_id, lambda e: e["type"] == "state" and e["state"] == "running")
        status, result = env.json("POST", "/api/chat/mode", {"job_id": job_id, "mode": "plan"})
        self.assertEqual(status, 200, result)
        self.assertEqual(env.json("POST", "/api/chat/mode", {"job_id": job_id, "mode": "bypassPermissions"})[1]["code"],
                         "bad_mode")
        env.wait_end(job_id)
        sent = [m["request"] for m in env.received(0) if m.get("type") == "control_request"]
        self.assertIn({"subtype": "set_permission_mode", "mode": "plan"}, sent)
        modes = [(e["mode"], e["by"]) for e in env.manager.job(job_id).events if e["type"] == "mode"]
        self.assertEqual(modes, [("plan", "you")])  # 小镇自己要的模式不算模型切的
        self.assertEqual(env.json("POST", "/api/chat/mode", {"job_id": job_id, "mode": "manual"})[1]["code"], "not_running")

    # ----- hook -----

    def test_town_hooks(self):
        env = self.env
        steps = [bash("python3 tools/approve_statement.py --id x"), bash(f"curl -s http://127.0.0.1:{env.port}/api/chat/pending"),
                 bash("git config core.fsmonitor ./evil"), bash("nohup sleep 100 > /dev/null 2>&1 &"),
                 {"tool": "Write", "input": {"file_path": str(env.acl / ".claude" / "settings.json"), "content": "{}"}},
                 {"tool": "Read", "input": {"file_path": str(env.acl / ".env")}},
                 {"text": "完"}]
        reply = self.start([steps])
        job_id = reply["job_id"]
        ask = env.wait_ask(job_id)
        self.assertEqual(ask["tool"], "Bash")
        self.assertIn("nohup", ask["views"][0]["shown"])
        self.assertEqual(ask["reason_type"], "hook")
        self.assertIn("小镇管不到", ask["reason"])
        env.answer(job_id, ask, "deny")
        env.wait_end(job_id)
        blocked = [e for e in env.manager.job(job_id).events if e["type"] == "blocked"]
        self.assertEqual(len(blocked), 5, blocked)
        hook_answers = [r["response"] for r in responses(env.received(0)) if "decision" in (r.get("response") or {})]
        self.assertEqual([a["decision"] for a in hook_answers], ["block"] * 5)
        self.assertIn("四个人工节点", hook_answers[0]["reason"])
        self.assertIn("小镇自己的接口", hook_answers[1]["reason"])
        self.assertIn("git", hook_answers[2]["reason"])
        self.assertFalse((env.acl / ".claude").exists())
        records = env.records(reply["conversation_id"])
        self.assertEqual(sum(1 for r in records if r["kind"] == "event" and r["event"] == "blocked"), 5)

    def test_unknown_control_request_gets_an_error(self):
        env = self.env
        reply = self.start([[{"raw_request": {"subtype": "elicitation", "message": "x"}}, {"text": "完"}]])
        env.wait_end(reply["job_id"])
        answer = next(x["msg"] for x in env.lines(0) if x["dir"] == "raw_answer")
        self.assertEqual(answer["subtype"], "error")
        self.assertIn("不支持", answer["error"])

    # ----- 停、插话、等太久、后台 -----

    def test_stop_reply_while_waiting(self):
        env = self.env
        reply = self.start([[bash("touch x.txt"), {"text": "完"}]])
        job_id = reply["job_id"]
        ask = env.wait_ask(job_id)
        status, result = env.json("POST", "/api/chat/cancel", {"job_id": job_id, "scope": "reply"})
        self.assertEqual((status, result["how"]), (200, "interrupt"))
        closed = env.wait_event(job_id, lambda e: e["type"] == "ask_closed")
        self.assertEqual((closed["outcome"], closed["by"]), ("cancelled", "cli"))
        end = env.wait_end(job_id)
        self.assertEqual(end["status"], "cancelled")
        self.assertEqual(env.answer(job_id, ask, "allow")[0], 410)  # 作废了
        self.assertFalse((env.acl / "x.txt").exists())
        sent = [m["request"]["subtype"] for m in env.received(0) if m.get("type") == "control_request"]
        self.assertIn("interrupt", sent)
        acts = [r for r in env.records(reply["conversation_id"]) if r["kind"] == "act"]
        self.assertEqual(acts[0]["act"], "stop")

    def test_followup_merges_into_the_turn(self):
        env = self.env
        reply = self.start([[{"sleep": 1.5}, {"text": "第一段"}]])
        job_id = reply["job_id"]
        env.wait_event(job_id, lambda e: e["type"] == "state" and e["state"] == "running")
        status, result = env.json("POST", "/api/chat/followup", {"job_id": job_id, "message": "顺便看看 README"})
        self.assertEqual(status, 200, result)
        end = env.wait_end(job_id)
        self.assertEqual(end["status"], "done")
        followup = [m for m in env.received(0) if m.get("type") == "user"][1]
        self.assertTrue(followup["message"]["content"].startswith(f"［小镇：出处「{result['cite']}」"))
        self.assertTrue(followup["message"]["content"].endswith("顺便看看 README"))
        records = env.records(reply["conversation_id"])
        act = next(r for r in records if r["kind"] == "act")
        self.assertEqual((act["act"], act["text"], act["msg_uuid"]), ("followup", "顺便看看 README", followup["uuid"]))
        self.assertEqual(sum(1 for r in records if r["kind"] == "assistant"), 1)  # 插话并进了这一轮，只有一个 result
        lifecycle = [x["msg"] for x in env.lines(0) if x["dir"] == "<" and x["msg"].get("type") == "command_lifecycle"]
        self.assertIn(followup["uuid"], [m["command_uuid"] for m in lifecycle])
        status, late = env.json("POST", "/api/chat/followup", {"job_id": job_id, "message": "再一句"})
        self.assertEqual((status, late["code"]), (409, "turn_over"))
        # 受限档的作业不能插话
        env.scenario([[{"text": "好"}]])
        status, ro = env.json("POST", "/api/chat/send", {"room": "alpha", "message": "x", "profile": "readonly"})
        self.assertEqual(env.json("POST", "/api/chat/followup", {"job_id": ro["job_id"], "message": "x"})[1]["code"],
                         "not_hosted")

    def test_ask_timeout(self):
        env = self.env
        with mock.patch.object(fullmode, "ASK_WAIT_S", 1):
            reply = self.start([[bash("touch slow.txt"), {"text": "完"}]])
            end = env.wait_end(reply["job_id"], timeout=20)
        self.assertEqual(end["status"], "timeout")
        closed = next(e for e in env.manager.job(reply["job_id"]).events if e["type"] == "ask_closed")
        self.assertEqual((closed["outcome"], closed["by"]), ("timeout", "timeout"))
        body = [r["response"] for r in responses(env.received(0)) if (r.get("response") or {}).get("behavior")][0]
        self.assertEqual(body["behavior"], "deny")
        self.assertTrue(body["interrupt"])
        record = [r for r in env.records(reply["conversation_id"]) if r["kind"] == "assistant"][-1]
        self.assertEqual(record["status"], "timeout")
        self.assertIn("等你太久", record["error"])

    def test_background_state_and_second_result(self):
        env = FullEnv("bg", max_concurrent=1)
        self.addCleanup(env.close)
        env.pair()
        env.scenario([[{"bg": [{"description": "训练 run-7"}]}, {"text": "先说一段"},
                       {"bg_then_turn": 2.0, "text": "后台做完了"}]])
        env.consent("alpha")
        reply = env.send()[1]
        job_id = reply["job_id"]
        state = env.wait_event(job_id, lambda e: e["type"] == "state" and e["state"] == "background")
        self.assertEqual(state["background"][0]["description"], "训练 run-7")
        # 后台在跑不占普通名额：max_concurrent 是 1，别的房间照样能发
        env.scenario([[{"text": "hq 的回答"}]])
        env.consent("hq")
        status, other = env.send(room="hq")
        self.assertEqual(status, 200, other)
        env.wait_end(other["job_id"])
        end = env.wait_end(job_id, timeout=30)
        self.assertEqual(end["status"], "done")
        replies = [r for r in env.records(reply["conversation_id"]) if r["kind"] == "assistant"]
        self.assertEqual(len(replies), 2)  # 每个顶层 result 一条
        self.assertEqual([r["result_n"] for r in replies], [1, 2])
        self.assertEqual([r["cost_usd"] for r in replies], [0.01, 0.01])  # 累计值按差值记
        self.assertEqual(replies[1]["cost_total_usd"], 0.02)
        self.assertIn("后台做完了", replies[1]["text"])
        self.assertTrue(any(e["type"] == "turn" for e in env.manager.job(job_id).events))

    def test_concurrency_names_waiting_rooms(self):
        env = FullEnv("conc", max_concurrent=1)
        self.addCleanup(env.close)
        env.pair()
        env.scenario([[bash("touch w.txt"), {"text": "完"}]])
        env.consent("alpha")
        reply = env.send()[1]
        env.wait_ask(reply["job_id"])
        env.consent("hq")
        status, refused = env.send(room="hq")
        self.assertEqual(status, 429)
        self.assertIn("在等你确认", refused["error"])
        self.assertIn("项目 Alpha", refused["error"])
        status, busy = env.send(conversation_id=reply["conversation_id"])
        self.assertEqual((status, busy["code"]), (409, "use_followup"))
        env.json("POST", "/api/chat/cancel", {"job_id": reply["job_id"]})
        self.assertEqual(env.wait_end(reply["job_id"])["status"], "cancelled")

    def test_off_file_stops_running_jobs(self):
        env = self.env
        reply = self.start([[{"sleep": 20}, {"text": "完"}]])
        job_id = reply["job_id"]
        env.wait_event(job_id, lambda e: e["type"] == "state" and e["state"] == "running")
        (env.base / "state" / fullmode.OFF_FILE).write_text("")
        end = env.wait_end(job_id, timeout=20)
        self.assertEqual((end["status"], end["reason"]), ("cancelled", "full_off"))
        status, refused = env.send()
        self.assertEqual((status, refused["code"]), (400, "full_unavailable"))
        self.assertIn("full-mode.off", refused["error"])
        self.assertFalse(env.json("GET", "/api/chat/config")[1]["full"]["available"])

    # ----- 握手、续聊 -----

    def test_handshake_failure(self):
        env = self.env
        with mock.patch.object(fullmode, "HANDSHAKE_S", 1.0):
            reply = self.start([[{"text": "x"}]], scenario={"no_init_reply": True})
            end = env.wait_end(reply["job_id"], timeout=30)
        self.assertEqual(end["status"], "error")
        error = next(e for e in env.manager.job(reply["job_id"]).events if e["type"] == "error")
        self.assertIn("不支持小镇的完整模式", error["message"])
        self.assertFalse([m for m in env.received(0) if m.get("type") == "user"])  # 握手不成就不发消息
        self.assertIn("握手", env.json("GET", "/api/chat/config")[1]["full"]["reason"])

    def test_resume_missing_retries_with_session_id(self):
        env = self.env
        first = self.start([[{"text": "第一轮"}]])
        env.wait_end(first["job_id"])
        session = env.calls()[0]["argv"][env.calls()[0]["argv"].index("--session-id") + 1]
        env.scenario([[{"text": "第二轮"}]], resume_missing=True)
        status, second = env.send("第二轮", conversation_id=first["conversation_id"])
        end = env.wait_end(second["job_id"])
        self.assertEqual(end["status"], "done")
        a2, a3 = env.calls()[1]["argv"], env.calls()[2]["argv"]
        self.assertIn("--resume", a2)
        self.assertEqual(a3[a3.index("--session-id") + 1], session)
        events = [r for r in env.records(first["conversation_id"]) if r["kind"] == "event"]
        self.assertEqual(events[0]["event"], "resume_failed")


class SecurityRegressions(unittest.TestCase):
    """评审 H1、L1、M4 的回归：伪造的配对/同意不作数；没配对的浏览器看不到待确认详情；存档里选项文字清洗。"""

    def setUp(self):
        self.env = FullEnv(self._testMethodName[5:20])
        self.addCleanup(self.env.close)

    def test_forged_pairing_is_refused(self):
        """评审 H1：本机程序往 chat-pairs.json 里加一行自选散列，配不出有效 cookie（不知道服务器内存里的密钥）。"""
        import hashlib
        env = self.env
        env.cookie = None
        secret = "ab" * 32
        env.manager.pairs.path.parent.mkdir(parents=True, exist_ok=True)
        env.manager.pairs.path.write_text(json.dumps({"pairs": [
            {"hash": hashlib.sha256(secret.encode()).hexdigest(), "at": "x"},           # 老格式
            {"mac": hashlib.sha256(secret.encode()).hexdigest(), "at": "x", "ts": time.time()}]}))  # 自选 mac
        status, reply = env.json("GET", "/api/chat/pending", cookie=secret)
        self.assertEqual((status, reply.get("code")), (403, "need_pairing"))

    def test_forged_consent_does_not_start_full_mode(self):
        """评审 H1：攻击者自己算得出房间指纹，但往 chat-consent.json 里写它配不出有效 mac → 同意不作数。"""
        env = self.env
        env.pair()  # 正常配对
        inv = env.manager.room_inventory(env.manager.room("alpha"))
        env.manager.consent.path.parent.mkdir(parents=True, exist_ok=True)
        env.manager.consent.path.write_text(json.dumps({"rooms": {"alpha": {
            "fingerprint": inv["fingerprint"], "at": "x", "items": 1, "mac": "0" * 64}}}))
        env.scenario([[{"text": "ok"}]])
        status, reply = env.send()
        self.assertEqual((status, reply.get("code")), (400, "need_consent"))  # 伪造的那条不算

    def test_todo_hides_pending_asks_from_unpaired(self):
        """评审 L1、e2e 问题 6：没配对的浏览器拿不到"对话亭在等你确认"的详情，只在角标里留个数。"""
        env = self.env
        env.pair()
        env.consent()
        env.scenario([[bash("touch z.txt"), {"text": "完"}]])
        reply = env.send()[1]
        env.wait_ask(reply["job_id"])
        status, todo = env.json("GET", "/api/todo")           # 配对过：看得到详情
        self.assertTrue([x for x in todo["items"] if x.get("kind") == "chat_ask"])
        status, todo2 = env.json("GET", "/api/todo", cookie=None, browser=False)  # 只有令牌
        self.assertFalse([x for x in todo2["items"] if x.get("kind") == "chat_ask"])
        self.assertEqual(todo2["counts"]["chat_ask"], 1)      # 数还留着
        self.assertGreaterEqual(todo2["counts"]["badge"], 1)
        env.manager.cancel({"job_id": reply["job_id"], "scope": "all"})

    def test_answer_record_scrubs_option_labels(self):
        """评审 M4：提问框回答的选项文字（模型写的）存进 act 记录时也清洗；发给 CLI 的 updatedInput 保留原文。"""
        env = self.env
        env.pair()
        env.consent()
        addr = ".".join(["10", "1", "2", "3"])
        who = "demo" + chr(64) + addr
        label = f"rsync to {who}"
        questions = [{"question": "Which box?", "header": "box", "multiSelect": False,
                      "options": [{"label": label, "description": "d"}, {"label": "local", "description": "d"}]}]
        env.scenario([[{"tool": "AskUserQuestion", "input": {"questions": questions}, "hook": False}, {"text": "fine"}]])
        reply = env.send()[1]
        ask = env.wait_ask(reply["job_id"])
        env.answer(reply["job_id"], ask, "answer", answers=[{"q": 0, "labels": [label]}])
        env.wait_end(reply["job_id"])
        records = env.records(reply["conversation_id"])
        act = [r for r in records if r["kind"] == "act"][0]
        self.assertNotIn(addr, json.dumps(act, ensure_ascii=False))     # act 记录里清洗了
        body = [r["response"] for r in responses(env.received(0)) if (r.get("response") or {}).get("behavior")][0]
        self.assertIn(who, json.dumps(body["updatedInput"], ensure_ascii=False))  # 发给 CLI 的保留原文

    def test_wrong_codes_lock_is_temporary(self):
        """评审 M3：配对码错太多是临时退避（说"歇 N 分钟"），不是锁到重启。"""
        env = self.env
        env.cookie = None
        locked = None
        for _ in range(fullmode.PAIR_MAX_FAILS + fullmode.PAIR_START_MAX + 2):
            status, started = env.json("POST", "/api/chat/pair/start", {})
            if started.get("code") in ("locked", "too_many"):
                locked = started
                break
            code = env.codes[-1]
            for _ in range(fullmode.PAIR_MAX_TRIES):
                wrong = "000000" if code != "000000" else "111111"
                status, reply = env.json("POST", "/api/chat/pair/finish", {"code": wrong})
                if reply.get("code") in ("locked",):
                    locked = reply
                    break
            if locked:
                break
            env.manager.pairs._start_times.clear()  # 跳过每分钟上限（攻击者等一会儿就行），只验退避
        self.assertIsNotNone(locked)
        self.assertIn("歇", locked["error"])
        self.assertNotIn("重启", locked["error"])


class HostedKillTests(unittest.TestCase):
    """评审 A3：完整模式绝不先 SIGKILL——先 SIGTERM，等 CLI 清掉后台命令，再 SIGKILL；看门进程也给同样的宽限。"""

    def test_kill_is_sigterm_first(self):
        sent = []

        class FakeProc:
            pid = 4242

            def poll(self):
                return None

        job = chat.HostedJob.__new__(chat.HostedJob)
        job.proc = FakeProc()
        job._term_lock = threading.Lock()
        job._terminating = False
        job.lock = threading.RLock()
        job.stdin_closed = True
        with mock.patch.object(chat.Job, "_killpg", staticmethod(lambda proc, sig: sent.append(sig) or True)), \
                mock.patch.object(fullmode, "TERM_GRACE_S", 0.3):
            job.kill(hard=True)
            time.sleep(0.6)
        import signal
        self.assertEqual(sent, [signal.SIGTERM, signal.SIGKILL])

    def test_guard_grace_argument(self):
        argv = chat.guarded_argv(["/bin/claude", "-p"], 5, 100, grace=12)
        self.assertEqual(argv[4:8], ["5", "160", "12", "--"])
        self.assertEqual(chat.guarded_argv(["/bin/claude"], 5, 100)[6], "--")  # 受限档照旧
        import subprocess
        bad = subprocess.run([sys.executable, "-I", "-S", str(chat.GUARD), "9", "1", "x", "--", "/bin/true"],
                             capture_output=True)
        self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()
