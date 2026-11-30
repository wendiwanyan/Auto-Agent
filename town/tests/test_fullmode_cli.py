"""对话亭「完整模式」和受限档附文档：用真实安装的 claude CLI 对本机假 API（fake_anthropic.py）跑。

不调用真模型、不花钱：临时 HOME 和 CLAUDE_CONFIG_DIR、假钥匙、API 地址指向本机假 API、所有代理指向一个不通的本机端口。
假 API 按用户消息里的 #PLAN 让"模型"一步步调工具，权限判断全是 CLI 自己做的，小镇当宿主。
覆盖：Bash 允许一次 / 这一轮同样的不再问 / 带原话拒绝；提问框（出处加在问题后，模型看得到）；计划审批后自动接受改文件；
停下这段回答；项目 hook 拦下小镇放行的命令；小镇 hook 拦批准脚本；设置变了每一步都问（连 ls）；自动记忆每次问；
git 的 fsmonitor 不会被只读的 git status 执行；完整模式里 CLAUDE.md 和 @导入到了模型；受限档附的文档续聊时换成新的。
没装 claude、设了 HUB_TEST_SKIP_CLI，或者这一版 CLI 和假 API 接不上时跳过。

运行：python3 -m unittest discover town/tests
"""

import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOWN_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOWN_DIR))

import chat  # noqa: E402
import fake_anthropic  # noqa: E402
import fake_project as fp  # noqa: E402
import fullmode  # noqa: E402

CLAUDE_BIN = "/opt/homebrew/bin/claude"
NOW = datetime.datetime(2026, 11, 4, 10, 15, 0)


def plan(*steps) -> str:
    return "#PLAN " + json.dumps(list(steps), ensure_ascii=False)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def wait_dead(pid: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.2)
    return False


def skip_reason():
    if os.environ.get("HUB_TEST_SKIP_CLI"):
        return "设了 HUB_TEST_SKIP_CLI"
    if not os.access(CLAUDE_BIN, os.X_OK):
        return "没装 claude CLI"
    return None


@unittest.skipIf(skip_reason(), skip_reason() or "")
class RealCliTests(unittest.TestCase):
    """每个测试一套：临时 HOME、配置目录、一个房间（~/projects/proj）、假 Auto-Agent、本机假 API、对话亭的后端。"""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-cli-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = self.base / "home"
        self.conf = self.base / "config"
        self.wy = self.home / "wy"
        self.room_dir = self.wy / "proj"
        (self.room_dir / "docs").mkdir(parents=True)
        self.conf.mkdir()
        self.project = fp.build_project(self.base / "project")
        self.api = fake_anthropic.FakeAPI(str(self.base / "api.jsonl")).start()
        self.addCleanup(self.api.stop)
        host, port = self.api.server.server_address[:2]
        dead = f"http://{host}:9"
        self.env_extra = {"HOME": str(self.home), "USER": os.environ.get("USER", ""), "LANG": "en_US.UTF-8",
                          "CLAUDE_CONFIG_DIR": str(self.conf), "ANTHROPIC_API_KEY": "sk-ant-fake-town-test",
                          "ANTHROPIC_BASE_URL": f"http://{host}:{port}", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                          "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1",
                          "HTTPS_PROXY": dead, "HTTP_PROXY": dead, "https_proxy": dead, "http_proxy": dead,
                          "NO_PROXY": f"{host},localhost", "no_proxy": f"{host},localhost"}
        self.rooms = [{"key": "acl", "name": "测试房间", "cwd": str(self.room_dir)}]
        self.manager = chat.ChatManager(self.base / "state" / "chats", lambda: self.rooms, {}, project_root=self.project,
                                        now_fn=datetime.datetime.now, allowed_roots=[(self.wy, True), (self.project, False)],
                                        claude_bin=CLAUDE_BIN, full_mode=True, pair_notify=lambda code: True,
                                        env_extra=self.env_extra)
        self.addCleanup(self.manager.shutdown, 2.0)

    # ----- 小工具 -----

    def consent(self):
        inv = self.manager.inventory_view("acl")
        self.manager.record_consent({"room": "acl", "fingerprint": inv["fingerprint"]})
        return inv

    def send(self, message, profile="full", conversation_id=None, **fields):
        payload = {"room": "acl", "conversation_id": conversation_id, "message": message, "model": "haiku",
                   "effort": "low", "profile": profile, "ultracode": False}
        if profile == "full":
            payload["mode"] = fields.pop("mode", "manual")
        payload.update(fields)
        return self.manager.send(payload)

    def events(self, job_id, pred, timeout=60.0):
        job = self.manager.job(job_id)
        deadline = time.time() + timeout
        seen = 0
        while time.time() < deadline:
            events, done = job.events_after(seen, 0.3)
            for event in events:
                seen = event["seq"]
                if pred(event):
                    return event
            if done and not events:
                break
        self.fail(f"等不到事件；已有：{[e['type'] for e in job.events]}；stderr：{list(job.stderr_tail)[-3:]}")

    def ask(self, job_id, tool=None, timeout=60.0):
        return self.events(job_id, lambda e: e["type"] == "ask" and not e.get("closed")
                           and (tool is None or e["tool"] == tool), timeout)

    def end(self, job_id, timeout=90.0):
        event = self.events(job_id, lambda e: e["type"] == "end", timeout)
        if not self.api.results and not self.api.main_requests:
            self.skipTest("这一版 claude CLI 和假 API 接不上")
        return event

    def answer(self, job_id, ask, decision, **fields):
        job = self.manager.job(job_id)
        return job.answer({"ask_id": ask["ask_id"], "shown_sha256": ask["input_sha256"], "decision": decision, **fields})

    def result(self, label):
        """假 API 收到的、标签是 label 的那一步的工具结果。"""
        hits = [v for k, v in self.api.results.items() if f"_{label}_" in str(k)]
        return hits[-1] if hits else None

    # ----- Bash：允许一次、这一轮不再问、带原话拒绝 -----

    def test_bash_allow_once_turn_rule_and_deny(self):
        self.consent()
        reply = self.send("跑几条命令 " + plan(
            {"id": "one", "name": "Bash", "input": {"command": "touch one.txt", "description": "建 one"}},
            {"id": "again", "name": "Bash", "input": {"command": "touch one.txt", "description": "再建一次"}},
            {"id": "two", "name": "Bash", "input": {"command": "touch two.txt", "description": "建 two"}},
            {"id": "three", "name": "Bash", "input": {"command": "touch three.txt", "description": "建 three"}}))
        job_id = reply["job_id"]
        first = self.ask(job_id, "Bash")
        self.assertIn("touch one.txt", first["views"][0]["shown"])
        self.assertIn("allow_turn", first["offers"])
        self.answer(job_id, first, "allow_turn")
        second = self.events(job_id, lambda e: e["type"] == "ask" and not e.get("closed") and e["ask_id"] != first["ask_id"])
        self.assertIn("touch two.txt", second["views"][0]["shown"])  # 一模一样的那条没再问
        result = self.answer(job_id, second, "deny", words="two 这个名字不对")
        third = self.events(job_id, lambda e: e["type"] == "ask" and not e.get("closed")
                            and e["ask_id"] not in (first["ask_id"], second["ask_id"]))
        self.answer(job_id, third, "allow")
        end = self.end(job_id)
        self.assertEqual(end["status"], "done")
        self.assertTrue((self.room_dir / "one.txt").exists())
        self.assertTrue((self.room_dir / "three.txt").exists())
        self.assertFalse((self.room_dir / "two.txt").exists())
        self.assertFalse(self.result("again")["is_error"])
        denied = self.result("two")
        self.assertTrue(denied["is_error"])
        self.assertIn("two 这个名字不对", denied["content"])
        self.assertIn(result["cite"], denied["content"])  # 模型看到的拒绝里带着出处行
        self.assertFalse((self.room_dir / ".claude").exists())  # CLI 的"总是允许"建议没被转发
        # 出处行在第一条消息开头，模型看得到
        self.assertIn(f"［小镇：出处「小镇 {reply['conversation_id']}/{job_id[:8]}」", self.api.bodies[0]["messages"])

    # ----- 提问框、计划 -----

    def test_question_answer_reaches_the_model_with_cite(self):
        self.consent()
        questions = [{"question": "这次评测用哪个数据集？", "header": "数据集", "multiSelect": False,
                      "options": [{"label": "LIBERO-10", "description": "长任务"},
                                  {"label": "LIBERO-90", "description": "任务多"}]}]
        reply = self.send("问我一个问题 " + plan({"id": "ask", "name": "AskUserQuestion", "input": {"questions": questions}}))
        ask = self.ask(reply["job_id"], "AskUserQuestion")
        self.assertEqual(ask["kind"], "question")
        result = self.answer(reply["job_id"], ask, "answer", answers=[{"q": 0, "labels": ["LIBERO-10"]}])
        self.end(reply["job_id"])
        seen = self.result("ask")
        self.assertIsNotNone(seen)
        self.assertIn("LIBERO-10", seen["content"])
        self.assertIn(f"［出处 {result['cite']}］", seen["content"])  # 设计 E9：改过的问题文字模型看得到

    def test_plan_approval_then_auto_accept_edits(self):
        self.consent()
        reply = self.send("先计划 " + plan(
            {"id": "planfile", "name": "Write", "input": {"file_path": "{PLANFILE}", "content": "# 计划\n1. 写 after.txt\n"}},
            {"id": "exit", "name": "ExitPlanMode", "input": {}},
            {"id": "after", "name": "Write", "input": {"file_path": str(self.room_dir / "after.txt"), "content": "ok\n"}}),
            mode="plan")
        job_id = reply["job_id"]
        ask = self.ask(job_id)
        self.assertEqual(ask["kind"], "plan", ask)
        self.assertIn("写 after.txt", ask["plan"] or "")
        self.answer(job_id, ask, "approve", then="acceptEdits")
        auto = self.events(job_id, lambda e: e["type"] == "auto")
        self.assertIn("after.txt", auto["detail"])
        self.end(job_id)
        self.assertEqual((self.room_dir / "after.txt").read_text(), "ok\n")
        job = self.manager.job(job_id)
        self.assertEqual([e for e in job.events if e["type"] == "ask"][1:], [])  # 之后没再弹卡
        self.assertEqual(job.cli_mode, "default")  # 批准后 CLI 回到 default（实测）

    # ----- 停下 -----

    def test_stop_this_reply_interrupts_a_running_command(self):
        self.consent()
        reply = self.send("慢慢跑 " + plan(
            {"id": "slow", "name": "Bash", "input": {"command": "sleep 20; touch late.txt", "description": "慢"}}))
        job_id = reply["job_id"]
        ask = self.ask(job_id, "Bash")
        self.answer(job_id, ask, "allow")
        time.sleep(1.5)
        self.manager.cancel({"job_id": job_id, "scope": "reply"})
        end = self.end(job_id, timeout=40)
        self.assertEqual(end["status"], "cancelled")
        time.sleep(0.5)
        self.assertFalse((self.room_dir / "late.txt").exists())

    # ----- hook -----

    def test_project_hooks_do_not_run_and_town_hook_still_blocks_gates(self):
        """评审复核 PROJECT-ALLOW-HOOK：完整模式强制 disableAllHooks=true，项目/用户 settings.json 里的 hook
        （无论返回 block 还是 allow）都不加载——这样会 allow 无卡放行的 hook 失效。小镇自己的 SDK hook 照常生效：
        批准脚本仍被硬拦。代价：房间自带的 block hook 也不跑了（见给用户的决定；今天的真实房间都没有这类 hook）。"""
        hooks = self.room_dir / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "guard.py").write_text(
            "import json, sys\nevent = json.loads(sys.stdin.read() or '{}')\n"
            "if 'PROJECT_BLOCK' in (event.get('tool_input') or {}).get('command', ''):\n"
            "    print('BLOCKED BY PROJECT HOOK', file=sys.stderr)\n    sys.exit(2)\n")
        settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/hooks/guard.py"'}]}]}}
        (self.room_dir / ".claude" / ("settings" + ".json")).write_text(json.dumps(settings))
        inv = self.consent()
        self.assertTrue(any(item["kind"] == "hook" for item in inv["items"]))  # 清单里仍摆出来（注明不加载）
        reply = self.send("试试 " + plan(
            {"id": "proj", "name": "Bash", "input": {"command": "touch blocked.txt # PROJECT_BLOCK", "description": "x"}},
            {"id": "gate", "name": "Bash", "input": {"command": "python3 tools/approve_statement.py --id x",
                                                     "description": "批准"}}))
        job_id = reply["job_id"]
        job = self.manager.job(job_id)

        def allow_all():
            deadline = time.time() + 60
            while not job.done and time.time() < deadline:
                for pending in job.pending_list():
                    try:
                        self.answer(job_id, pending, "allow")
                    except chat.ChatError:
                        pass
                time.sleep(0.2)
        import threading
        threading.Thread(target=allow_all, daemon=True).start()
        self.end(job_id)
        # 项目 hook 不加载：它既没拦住（没有 BLOCKED BY PROJECT HOOK），放行的 touch 也真跑了
        proj = self.result("proj")
        self.assertFalse(proj["is_error"])
        self.assertNotIn("BLOCKED BY PROJECT HOOK", proj["content"])
        self.assertTrue((self.room_dir / "blocked.txt").exists())
        # 小镇自己的 hook 还在：批准脚本照样硬拦
        gate = self.result("gate")
        self.assertTrue(gate["is_error"])
        self.assertIn("四个人工节点", gate["content"])
        self.assertTrue(any(e["type"] == "blocked" for e in job.events))

    def test_changed_settings_make_every_step_ask(self):
        self.consent()
        (self.room_dir / ".claude").mkdir()
        (self.room_dir / ".claude" / ("settings" + ".json")).write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
        reply = self.send("看看 " + plan({"id": "ls", "name": "Bash", "input": {"command": "ls", "description": "看"}}))
        self.assertTrue(reply["strict"])
        ask = self.ask(reply["job_id"], "Bash")  # 只读的 ls 平时不问；设置变了，小镇 hook 回 ask 盖过放行规则
        self.assertEqual(ask["reason_type"], "hook")
        self.answer(reply["job_id"], ask, "allow")
        self.end(reply["job_id"])
        self.assertFalse(self.result("ls")["is_error"])

    def test_memory_writes_ask_every_time(self):
        self.consent()
        first = self.send("第一轮 " + plan({"text": "好"}))
        self.end(first["job_id"])
        project_dirs = [p for p in (self.conf / "projects").iterdir() if p.is_dir()]
        self.assertEqual(len(project_dirs), 1, project_dirs)
        memory = project_dirs[0] / "memory" / "MEMORY.md"
        reply = self.send("记一下 " + plan(
            {"id": "mem", "name": "Write", "input": {"file_path": str(memory), "content": "- 记住这个\n"}}),
            conversation_id=first["conversation_id"])
        ask = self.ask(reply["job_id"])  # CLI 自己放行记忆目录（实测）；小镇的写 hook 回 ask，弹给你看
        self.assertEqual(ask["tool"], "Write")
        self.assertIn("自动记忆", ask["reason"] or "")
        self.answer(reply["job_id"], ask, "deny")
        self.end(reply["job_id"])
        self.assertFalse(memory.exists())

    def test_git_fsmonitor_is_not_run_by_a_readonly_git_status(self):
        if not shutil.which("git"):
            self.skipTest("没有 git")
        marker = self.base / "fsmonitor-ran"
        script = self.base / "monitor.sh"
        script.write_text(f"#!/bin/sh\ntouch {marker}\n")
        script.chmod(0o755)
        subprocess.run(["git", "init", "-q"], cwd=self.room_dir, check=True, env={"PATH": os.environ["PATH"],
                                                                                   "HOME": str(self.home)})
        subprocess.run(["git", "config", "core.fsmonitor", str(script)], cwd=self.room_dir, check=True,
                       env={"PATH": os.environ["PATH"], "HOME": str(self.home)})
        self.consent()
        reply = self.send("看看 git " + plan({"id": "st", "name": "Bash", "input": {"command": "git status",
                                                                                     "description": "状态"}}))
        job = self.manager.job(reply["job_id"])
        while not job.done:
            for pending in job.pending_list():
                try:
                    self.answer(reply["job_id"], pending, "allow")
                except chat.ChatError:
                    pass
            time.sleep(0.2)
        self.end(reply["job_id"])
        self.assertFalse(marker.exists())  # 评审 A9：小镇给子进程固定了 core.fsmonitor=false

    # ----- 插话、被杀以后续聊、服务器没了 -----

    def test_followup_reaches_the_running_turn(self):
        """设计 E17：一轮在跑时插的话并进这一轮（模型下一步看到），只有一个 result。"""
        self.consent()
        reply = self.send("等一下 " + plan({"id": "nap", "name": "Bash", "input": {"command": "sleep 3", "description": "等"}}))
        job_id = reply["job_id"]
        self.events(job_id, lambda e: e["type"] == "tool")
        result = self.manager.followup({"job_id": job_id, "message": "顺便看看 README（插话）"})
        end = self.end(job_id)
        self.assertEqual(end["status"], "done")
        self.assertIn("顺便看看 README（插话）", self.api.bodies[-1]["messages"])
        self.assertIn(result["cite"], self.api.bodies[-1]["messages"])
        replies = [r for r in self.manager.store.records("acl", reply["conversation_id"]) if r["kind"] == "assistant"]
        self.assertEqual(len(replies), 1)

    def test_resume_after_the_cli_was_killed_mid_ask(self):
        """设计 E12：等确认时 claude 被直接杀掉（SIGKILL，留下没有结果的工具调用），下一轮照样能续聊。"""
        import signal
        self.consent()
        first = self.send("建个文件 " + plan({"id": "t", "name": "Bash", "input": {"command": "touch k.txt", "description": "x"}}))
        self.ask(first["job_id"], "Bash")
        job = self.manager.job(first["job_id"])
        deadline = time.time() + 15  # 等 CLI 把会话记录写到盘上（太早杀掉时一行都没写，见下一个测试的说明）
        while time.time() < deadline and not list(self.conf.rglob(f"{job.session_id}.jsonl")):
            time.sleep(0.2)
        time.sleep(1.0)
        os.killpg(job.proc.pid, signal.SIGKILL)
        self.end(first["job_id"])
        second = self.send("第二轮 " + plan({"text": "第二轮好了"}), conversation_id=first["conversation_id"])
        end = self.end(second["job_id"])
        self.assertEqual(end["status"], "done", self.manager.job(second["job_id"]).error_message)
        argv = self.manager.job(second["job_id"]).argv
        self.assertIn("--resume", argv)  # 没有结果的工具调用不妨碍续聊（实测 2.1.311）
        self.assertIn("建个文件", self.api.bodies[-1]["messages"])  # 第一轮还在历史里
        self.assertIn("第二轮", self.api.bodies[-1]["messages"])
        self.assertFalse((self.room_dir / "k.txt").exists())

    def test_resume_when_the_first_turn_was_never_saved(self):
        """一启动就被杀（CLI 还没把会话写到盘上）：续聊报 No conversation found，小镇用同一个编号改 --session-id 再起。"""
        import signal
        self.consent()
        first = self.send("建个文件 " + plan({"id": "t", "name": "Bash", "input": {"command": "touch k.txt", "description": "x"}}))
        self.ask(first["job_id"], "Bash")
        job = self.manager.job(first["job_id"])
        if list(self.conf.rglob(f"{job.session_id}.jsonl")):
            self.skipTest("这一次 CLI 已经写下会话记录了，测不到这种情况")
        os.killpg(job.proc.pid, signal.SIGKILL)
        self.end(first["job_id"])
        second = self.send("第二轮 " + plan({"text": "第二轮好了"}), conversation_id=first["conversation_id"])
        end = self.end(second["job_id"])
        self.assertEqual(end["status"], "done")
        events = [r for r in self.manager.store.records("acl", first["conversation_id"]) if r["kind"] == "event"]
        self.assertEqual([e["event"] for e in events], ["resume_failed"])
        self.assertIn("--session-id", self.manager.job(second["job_id"]).argv)

    def test_server_death_stops_background_runs_but_not_nohup(self):
        """评审 A3：服务器没了（生命线断）时，看门进程先 SIGTERM、给 12 秒：claude 自己停掉后台运行的命令；
        nohup 出去的进程不归它管，会活下来——所以小镇 hook 对 nohup 这类写法回 ask，卡上警告。"""
        self.consent()
        bg_pid = self.room_dir / "bg.pid"
        nohup_pid = self.room_dir / "nohup.pid"
        reply = self.send("后台跑 " + plan(
            {"id": "bg", "name": "Bash", "input": {"command": f"bash -c 'echo $$ > {bg_pid}; exec sleep 300'",
                                                   "description": "后台", "run_in_background": True}},
            {"id": "nh", "name": "Bash", "input": {"command": f"nohup bash -c 'echo $$ > {nohup_pid}; exec sleep 300' "
                                                              "> /dev/null 2>&1 &", "description": "脱离"}}))
        job_id = reply["job_id"]
        job = self.manager.job(job_id)
        warned = []
        deadline = time.time() + 60
        while time.time() < deadline and not (bg_pid.exists() and nohup_pid.exists() and job.results):
            for pending in job.pending_list():
                if "小镇管不到" in (pending.get("reason") or ""):
                    warned.append(pending["ask_id"])
                try:
                    self.answer(job_id, pending, "allow")
                except chat.ChatError:
                    pass
            time.sleep(0.2)
        self.assertTrue(bg_pid.exists() and nohup_pid.exists(), "两条命令没跑起来")
        self.assertTrue(warned, "nohup 那条没有警告")
        pids = {name: int(path.read_text().strip()) for name, path in (("bg", bg_pid), ("nohup", nohup_pid))}
        self.addCleanup(lambda: [os.kill(p, 9) for p in pids.values() if alive(p)])
        job._close_lifeline()  # 和服务器被 kill -9 一样：看门进程读到 EOF
        self.assertTrue(wait_dead(pids["bg"], 25), "后台运行的命令还活着")
        self.assertTrue(alive(pids["nohup"]), "nohup 的命令居然也停了（行为变了，要改 SPEC）")

    # ----- 上下文 -----

    def test_full_mode_loads_claude_md_and_imports(self):
        (self.room_dir / "CLAUDE" ".md").write_text("# 规矩\nCANARY-CLAUDE-MD\n@docs/NOW.md\n@docs/DECISIONS.md\n",
                                                    encoding="utf-8")
        (self.room_dir / "docs" / "NOW.md").write_text("# 现状\nCANARY-NOW-IMPORT\n", encoding="utf-8")
        (self.room_dir / "docs" / "DECISIONS.md").write_text("# 决定\nCANARY-DECISIONS-IMPORT\n", encoding="utf-8")
        self.consent()
        reply = self.send("你好 " + plan({"text": "好的"}))
        self.end(reply["job_id"])
        seen = self.api.bodies[0]["system"] + self.api.bodies[0]["messages"]
        for canary in ("CANARY-CLAUDE-MD", "CANARY-NOW-IMPORT", "CANARY-DECISIONS-IMPORT"):
            self.assertIn(canary, seen)
        self.assertIn("完整模式", self.api.bodies[0]["system"])  # 小镇的固定说明也在

    def test_restricted_profile_gets_docs_and_fresh_docs_on_resume(self):
        (self.room_dir / "CLAUDE" ".md").write_text("# 规矩\n@docs/NOW.md\n", encoding="utf-8")
        (self.room_dir / "docs" / "NOW.md").write_text("# 现状\nCANARY-NOW-V1\n", encoding="utf-8")
        (self.room_dir / "docs" / "DECISIONS.md").write_text("# 决定\nCANARY-DEC\n", encoding="utf-8")
        first = self.send("第一轮 " + plan({"text": "好"}), profile="readonly")
        self.end(first["job_id"])
        self.assertIn("CANARY-NOW-V1", self.api.bodies[-1]["system"])
        (self.room_dir / "docs" / "NOW.md").write_text("# 现状\nCANARY-NOW-V2\n", encoding="utf-8")
        second = self.send("第二轮 " + plan({"text": "好"}), profile="edit", conversation_id=first["conversation_id"])
        self.end(second["job_id"])
        system = self.api.bodies[-1]["system"]
        self.assertIn("CANARY-NOW-V2", system)  # 续聊加了 --system-prompt-snapshot off：换成这一轮的文档
        self.assertNotIn("CANARY-NOW-V1", system)
        self.assertIn("可改项目文件", system)  # 换档以后权限说明也是新的
        self.assertIn(f"［小镇：出处「小镇 {first['conversation_id']}/{second['job_id'][:8]}」", self.api.bodies[-1]["messages"])
        records = self.manager.store.records("acl", first["conversation_id"])
        replies = [r for r in records if r["kind"] == "assistant"]
        self.assertEqual(len(replies), 2)
        self.assertIsNotNone(replies[1]["cost_total_usd"])
        self.assertLessEqual(replies[1]["cost_usd"], replies[1]["cost_total_usd"])  # 记的是差值

    def test_window_and_terminal_are_one_conversation(self):
        """只读档窗口开的对话 → 真 CLI 的终端接着说 → 窗口看得到终端说的 → 窗口再说，模型的上下文里有终端那一轮。"""
        (self.conf / ".claude.json").write_text(json.dumps({
            "hasCompletedOnboarding": True, "lastOnboardingVersion": "9.9.9", "theme": "dark", "bypassPermissionsModeAccepted": False,
            "customApiKeyResponses": {"approved": ["sk-ant-fake-town-test"[-20:]], "rejected": []},
            "projects": {str(self.room_dir): {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}}}))
        first = self.send("窗口第一轮 " + plan({"text": "窗口答了"}), profile="readonly")
        self.end(first["job_id"])
        cid = first["conversation_id"]
        view = self.manager.conversation(cid)
        session = view["terminal_resume"]["session_id"]
        self.assertEqual([m["role"] for m in view["messages"]], ["user", "assistant"])

        reply = self.manager.term_open({"room": "acl", "conversation_id": cid, "cols": 110, "rows": 40})
        self.assertTrue(reply["resumed"])
        term = self.manager.term(reply["id"])
        self.addCleanup(term.close)
        self.assertTrue(term.type_text("终端里说的 " + plan({"text": "终端答了"}), wait_ready=True))
        time.sleep(0.5)
        term.write(b"\r")
        path = self.manager._session_file(self.manager.room("acl"), session)
        deadline = time.time() + 60
        while time.time() < deadline and "终端答了" not in path.read_text(encoding="utf-8"):
            time.sleep(0.3)
        if "终端答了" not in path.read_text(encoding="utf-8"):
            data, _, _, _ = term.read_after(0, 0.2)
            self.skipTest(f"这一版 claude 的界面走不到输入：{chat.fullmode.ANSI.sub('', data.decode('utf-8', 'replace'))[-400:]!r}")
        self.assertTrue(chat.session_open_elsewhere(session))
        with self.assertRaises(chat.ChatError) as caught:  # 两边同写会分叉：终端开着时窗口发不出去
            self.send("窗口抢着说", profile="readonly", conversation_id=cid)
        self.assertEqual(caught.exception.code, "open_elsewhere")
        self.assertTrue(self.manager.conversation(cid)["terminal_open"])
        term.close()
        deadline = time.time() + 15
        while time.time() < deadline and chat.session_open_elsewhere(session):
            time.sleep(0.2)

        view = self.manager.conversation(cid)
        self.assertFalse(view["terminal_open"])
        rows = [(m["role"], m.get("via")) for m in view["messages"]]
        self.assertEqual(rows, [("user", None), ("assistant", None), ("user", "terminal"), ("assistant", "terminal")])
        self.assertIn("终端里说的", view["messages"][2]["text"])
        self.assertTrue(view["messages"][2]["cite"].startswith(f"会话 {session[:8]}/"))
        self.assertIn("终端答了", view["messages"][3]["text"])

        second = self.send("窗口第三轮 " + plan({"text": "窗口又答了"}), profile="readonly", conversation_id=cid)
        self.end(second["job_id"])
        last = [b["messages"] for b in self.api.bodies if "窗口第三轮" in b["messages"]][-1]
        self.assertIn("终端里说的", last)
        self.assertIn("窗口第一轮", last)
        view = self.manager.conversation(cid)
        self.assertEqual([m.get("via") for m in view["messages"]], [None, None, "terminal", "terminal", None, None])

    def test_edit_profile_slash_command_runs_in_the_cli_not_the_model(self):
        """评审复核 M2、S6：可改档里发 /cost，真 CLI 在本地跑完，不发模型请求、不花钱（刚从只读换过来也一样）；
        换档提示和出处行跟着下一条普通消息到模型。"""
        first = self.send("第一轮 " + plan({"text": "好"}), profile="readonly")
        self.end(first["job_id"])
        cid = first["conversation_id"]
        main, side = self.api.main_requests, len(self.api.side_requests)
        for _ in range(2):  # 第一次是刚换档，第二次是可改 → 可改
            reply = self.send("/cost", profile="edit", conversation_id=cid)
            end = self.end(reply["job_id"])
            self.assertEqual(end["status"], "done")
            self.assertEqual((self.api.main_requests, len(self.api.side_requests)), (main, side))  # 一个请求都没发
        normal = self.send("接着说 " + plan({"text": "好"}), profile="edit", conversation_id=cid)
        self.end(normal["job_id"])
        self.assertEqual(self.api.main_requests, main + 1)
        seen = self.api.bodies[-1]["messages"]
        self.assertIn("[小镇提示：从这一轮起，权限档改为「可改项目文件", seen)
        self.assertIn(f"［小镇：出处「小镇 {cid}/{normal['job_id'][:8]}」", seen)
        self.assertNotIn("/cost", seen)  # 两次 /cost 都没有当文字进模型


if __name__ == "__main__":
    unittest.main()
