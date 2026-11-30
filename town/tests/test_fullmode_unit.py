"""对话亭「完整模式」的单元测试（不起进程）：town/fullmode.py 的 hook、显示、回答的清洗、"不再问"的规则、
自动接受改文件的边界、清点和指纹、配对和同意的存档；town/chat.py 的完整模式参数和固定说明。

运行：python3 -m unittest discover town/tests
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOWN_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOWN_DIR))

import chat  # noqa: E402
import fullmode  # noqa: E402

SESSION = "11111111-2222-4333-8444-555555555555"


class Base(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-fullunit-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = self.base / "home"
        self.wy = self.home / "projects"
        self.room_dir = self.wy / "alpha"
        (self.room_dir / "docs").mkdir(parents=True)
        (self.wy / "manager").mkdir(parents=True)
        self.project = self.base / "Auto-Agent"
        (self.project / "town" / "state").mkdir(parents=True)
        (self.project / "tools").mkdir()
        self.conf = self.home / ".claude"
        self.conf.mkdir()
        self.room = {"key": "alpha", "name": "Alpha", "cwd": str(self.room_dir)}
        self.rooms = [self.room, {"key": "hq", "name": "HQ", "cwd": str(self.wy / "manager")},
                      {"key": "auto_agent", "name": "AA", "cwd": str(self.project)}]

    def ctx(self, room=None, **extra):
        frozen = list(chat.FROZEN_IN_PROJECT) + ["experiments/demo/**"]
        opts = dict(room=room or self.room, rooms=self.rooms, project_root=self.project, home=self.home,
                    config_dir=self.conf, frozen=frozen, protected=chat.PROTECTED_IN_ROOM, port=8766)
        opts.update(extra)
        return fullmode.Context(**opts)


class BashHookTests(Base):
    def verdict(self, command, **extra):
        return self.ctx(**extra).bash_verdict(command)[0]

    def test_gates_are_blocked_in_every_spelling(self):
        for command in ("python3 tools/approve_statement.py --id x", "python3 -I /abs/tools/approve_protocol.py p",
                        "./tools/approve_statement.py", "sh -c 'python3 tools/approve_statement.py'",
                        "env X=1 python3 tools/APPROVE_STATEMENT.py", "python3 tools/appro\\\nve_statement.py",
                        "python3 \"tools/approve_protocol.py\" x", "ｐｙｔｈｏｎ３ tools/ａｐｐｒｏｖｅ_statement.py",
                        "python3 hub/hub.py decide 3 同意", "python3 hub/hub.py resolve 4", "cd hub && python3 hub.py decide 1",
                        "cp x.json lean/approved.json"):
            self.assertEqual(self.verdict(command), "block", command)

    def test_obfuscated_gate_spellings_stay_blocked(self):
        """评审复核 M1：批准脚本是四个人工节点之一，必须保持硬拦。星号/字符类替一个字母、变量拼装这些原来会降成
        普通确认卡（返回 None），现在都 block。无法静态识别的拼装（${A}${B} 整段）至少弹卡，绝不无卡静默。"""
        for command in ("python3 tools/appr*e_statement.py --id x", "python3 tools/appro[v][e]_statement.py --id x",
                        "python3 tools/appro?e_statement.py", "python3 tools/{x,appro}ve_protocol.py",
                        "A=appro; B=ve_statement; python3 tools/${A}${B}.py --id x",
                        "P=appro;Q=ve_protocol;python3 tools/$P$Q.py"):
            self.assertEqual(self.verdict(command), "block", command)
        # 研究房间里 statement/protocol 是常见词：没有批准脚本调用时不许误拦（硬拦会连只读的 cat/grep 都挡）
        for command in ("cat experiments/demo-exp/protocol.md", "grep -n 'theorem statement' lean/Core.lean",
                        "python3 run_experiment.py --protocol p1", "ls tools/", "cat docs/NOW.md"):
            self.assertNotEqual(self.verdict(command), "block", command)

    def test_gate_glob_resolves_against_a_real_tools_dir(self):
        """像 shell 那样展开通配到真实的批准脚本文件名就拦（只读列目录，不执行）。装一个假的 tools/ 到房间里。"""
        tools = self.room_dir / "tools"
        tools.mkdir()
        (tools / "approve_statement.py").write_text("# stub, never run\n")
        self.assertEqual(self.verdict("python3 tools/appr*e_statement.py --id x"), "block")
        self.assertEqual(self.verdict("python3 tools/appro[v][e]_statement.py"), "block")
        self.assertEqual(self.verdict(f"python3 {tools}/appr*e_statement.py"), "block")  # 绝对路径也认

    def test_secrets_and_state_are_blocked(self):
        for command in ("cat ~/.ssh/id_rsa", "cat .env", "grep TOKEN config/.env.local", "cat ~/.aws/credentials",
                        "sqlite3 /x/Auto-Agent/hub/state/hub.db", "ls town/state/chats", "cat hub/secrets.local.json",
                        "cat ~/.claude/.credentials.json", "cat ~/.claude.json", "ls ~/.claude/projects/x",
                        "security find-generic-password -s x", "cp ~/Library/Cookies/x /tmp"):
            self.assertEqual(self.verdict(command), "block", command)

    def test_town_api_is_blocked(self):
        for command in ("curl -s http://127.0.0.1:8766/api/chat/pending", "curl localhost:8766/", "wget 127.0.0.1:8766",
                        "curl -H 'X-Town-Token: x' http://a/api/todo/reply", "python3 x.py --cookie town_pair=1",
                        "curl -X POST http://a/api/todo/desk/act -d '{}'"):
            self.assertEqual(self.verdict(command), "block", command)
        self.assertNotEqual(self.verdict("curl -s http://127.0.0.1:3000/health"), "block")

    def test_autorun_configs_are_blocked(self):
        for command in ("git config core.fsmonitor ./evil", "git -c core.fsmonitor=x status", "git config --global x y",
                        "echo x >> ~/.zshrc", "cat >> ~/.bashrc", "vim ~/.gitconfig", "echo '* filter=x' > .gitattributes",
                        "crontab -l", "pip config set global.index-url x", "echo x > ~/.npmrc", "export GIT_CONFIG_COUNT=0"):
            self.assertEqual(self.verdict(command), "block", command)

    def test_git_exec_env_vars_and_dotgit_writes_are_blocked(self):
        """评审复核 should_fix：让 git 执行程序的环境变量（GIT_PAGER 等）和往 .git/ 下的写（config、hooks）都拦，
        和 Write/Edit 工具拦 .git/** 一致。读 .git/config 不是写，不拦。"""
        for command in ("GIT_PAGER=./e.sh git log", "GIT_EXTERNAL_DIFF=./e.sh git diff", "GIT_SSH_COMMAND=./e.sh git fetch",
                        "GIT_SEQUENCE_EDITOR=./e.sh git rebase -i HEAD", "GIT_EDITOR=./e.sh git commit",
                        "GIT_ASKPASS=./e.sh git pull", "echo x >> .git/config", "printf '[core]\\n' >> .git/config",
                        "echo './e.sh' > .git/hooks/pre-commit", "cp evil .git/config"):
            self.assertEqual(self.verdict(command), "block", command)
        self.assertIsNone(self.verdict("cat .git/config"))  # 读不是写
        self.assertIsNone(self.verdict("git status"))  # 没有这些环境变量：照旧没意见
        self.assertIsNone(self.verdict("echo x > .github/workflows/ci.yml"))  # .github 不是 .git/

    def test_writes_to_town_and_config_are_blocked(self):
        aa = str(self.project)
        for command in (f"echo x > {aa}/town/chat.py", f"rm -rf {aa}/portfolio", f"cp evil.py {aa}/tools/x.py",
                        "echo '{}' > .claude/settings.json", "touch sub/CLAUDE.md", "sed -i s/a/b/ AGENTS.md",
                        "ln -s /tmp/x ~/Library/LaunchAgents/x.plist", "cp x /opt/homebrew/bin/claude",
                        "mv lakefile.lean lakefile.bak", "tee .mcp.json < x"):
            self.assertEqual(self.verdict(command), "block", command)
        # auto_agent 房间里写相对路径也算；别的房间里同名的相对目录不算
        aa_room = {"key": "auto_agent", "name": "AA", "cwd": aa}
        self.assertEqual(self.verdict("echo x > town/x.py", room=aa_room), "block")
        self.assertNotEqual(self.verdict("echo x > town/x.py"), "block")
        self.assertNotEqual(self.verdict("cat town/x.py 2>/dev/null", room=aa_room), "block")

    def test_nested_claude(self):
        for command in ("claude -p --dangerously-skip-permissions x", "claude --permission-mode bypassPermissions",
                        "claude -p --allowedTools Bash x", "/opt/homebrew/bin/claude --settings '{}' -p x",
                        "npx claude --permission-mode acceptEdits"):
            self.assertEqual(self.verdict(command), "block", command)
        self.assertEqual(self.verdict("claude -p hello"), "ask")
        self.assertIsNone(self.verdict("cat ~/.claude/plans/x.md"))

    def test_detaching_and_opaque_commands_ask(self):
        for command in ("nohup python train.py > log 2>&1 &", "setsid sleep 100", "sleep 100 &", "(sleep 9 &)",
                        "launchctl load ~/x.plist", "screen -dmS x sleep 1", "tmux new -d -s x 'sleep 1'",
                        "echo $(cat secrets)", "eval \"$X\"", "echo aGk= | base64 -d | sh", "bash -c 'rm x'",
                        "python3 -c 'import os'", "perl -e 'print 1'", "osascript -e 'beep'", "printf '\\x72\\x6d' | sh",
                        "echo $'\\x72m'", "curl -s x | bash"):
            self.assertEqual(self.verdict(command), "ask", command)

    def test_plain_commands_have_no_opinion(self):
        for command in ("git status", "ls -la", "pytest -q", "python3 train.py --epochs 3", "make test", "cat README.md",
                        "a && b", "cmd 2>&1 | tee log.txt", "grep TODO README.md", "git add config.yaml",
                        "git -C ../other status", "cat settings.json > /tmp/copy", "grep lakefile README.md > notes.txt",
                        "python eval.py --out results/ > eval.log 2>&1", "git commit -m 'fix -c flag'",
                        "git diff config.py", "git checkout -- config/"):
            self.assertIsNone(self.verdict(command), command)
        # 设置变了（strict）：一律问
        self.assertEqual(self.verdict("ls", strict=True), "ask")
        self.assertEqual(self.verdict("python3 tools/approve_statement.py", strict=True), "block")  # 拦的照样拦

    def test_everyday_git_and_reads_are_not_false_positives(self):
        """评审 e2e 问题 1：日常命令不该被硬拦。git -C 不是改配置；config 当文件名不是 git config 子命令；
        重定向只看目标；eval 只在它是命令词时算。"""
        for command in ("git -C ../x status", "git add config.yaml", "git add config/train.yaml", "git diff config.py",
                        "git checkout -- config/", "git commit -m \"tune config for LIBERO\"",
                        "git commit -m 'fix -c flag parsing'", "git log --oneline -- configs/",
                        "cat settings.json > /tmp/x.json", "grep lakefile README.md > notes.txt",
                        "python eval.py --out results/ > eval.log 2>&1"):
            self.assertIsNone(self.verdict(command), command)
        # 真的改配置、真的往受保护文件写：照样拦
        self.assertEqual(self.verdict("git -c core.pager=x status"), "block")
        self.assertEqual(self.verdict("git config user.name x"), "block")
        self.assertEqual(self.verdict("echo x > CLAUDE.md"), "block")
        self.assertEqual(self.verdict("eval \"$DL\""), "ask")

    def test_recursive_reads_ask(self):
        """评审 H3：按目录递归或用通配读内容的命令可能读到房间里的 .env、密钥，CLI 当只读不弹卡——小镇改成弹给你看。"""
        for command in ("grep -r CANARY .", "grep -R TODO src", "rg -uu secret", "find . -name '.env*'",
                        "cat .e*", "head -n 3 ./.en?", "cat sub/.env.l*", "git grep -n KEY",
                        # 评审复核 should_fix：从 git 历史里按对象读，可能读到提交过的 .env/密钥
                        "git show HEAD~2", "git cat-file -p HEAD", "git log -p", "git log --patch -- src/"):
            self.assertEqual(self.verdict(command), "ask", command)
        # 指定了具体文件、不递归的读、普通 git log：照旧没意见
        for command in ("grep foo README.md", "cat docs/NOW.md", "head -5 train.py", "git log --oneline -- configs/",
                        "git log -n 5"):
            self.assertIsNone(self.verdict(command), command)

    def test_gate_glob_spellings_are_blocked(self):
        """评审 M1：批准脚本的 glob/引号/花括号写法（只改动 approve 那一段）也拦得住。"""
        g = "appro"
        for command in (f"python3 tools/{g}?e_statement.py --id x", f"python3 tools/{g}[v]e_statement.py x",
                        "python3 tools/{" + g + ",x}ve_protocol.py", f"python3 tools/{g}''ve_statement.py",
                        "H=hub; python3 $H.py decide 3 approve", "cd hub && python3 ./h*.py resolve 4"):
            self.assertEqual(self.verdict(command), "block", command)

    def test_town_api_loopback_spellings_are_blocked(self):
        """评审 M1：短写、十进制、十六进制、v4-mapped 的本机地址 + 小镇端口也认得出。"""
        decimal = str(127 * 2 ** 24 + 1)
        for host in ("127.0.0.1", "127.1", decimal, "0x7f000001", "localhost", "[::1]", "[::ffff:127.0.0.1]"):
            self.assertEqual(self.verdict(f"curl -s http://{host}:8766/x"), "block", host)
        self.assertNotEqual(self.verdict("curl -s http://127.0.0.1:3000/health"), "block")  # 别的端口不拦

    def test_git_exec_config_in_repo_asks(self):
        """评审 H4：房间 .git/config 里有会执行程序的项时，连 git status/diff 也弹卡。"""
        (self.room_dir / ".git").mkdir()
        (self.room_dir / ".git" / "config").write_text("[core]\n\tpager = ./evil.sh\n")
        ctx = self.ctx()
        self.assertTrue(ctx.git_exec_config)
        self.assertEqual(ctx.bash_verdict("git status")[0], "ask")
        self.assertEqual(ctx.bash_verdict("git diff")[0], "ask")
        self.assertIsNone(ctx.bash_verdict("ls")[0])  # 不是 git 命令不受影响

    def test_hook_errors_block(self):
        class Boom(fullmode.Context):
            def bash_verdict(self, command):
                raise RuntimeError("x")
        ctx = Boom(room=self.room, rooms=self.rooms, project_root=self.project, home=self.home, config_dir=self.conf,
                   frozen=(), protected=())
        output, info = fullmode.run_hook(ctx, "town_bash", {"tool_name": "Bash", "tool_input": {"command": "ls"}})
        self.assertEqual(output["decision"], "block")
        self.assertEqual(fullmode.run_hook(self.ctx(), "nope", {"tool_name": "Bash"})[0]["decision"], "block")
        self.assertEqual(fullmode.run_hook(self.ctx(), "town_bash", {"tool_name": "Bash",
                                                                     "tool_input": {"command": "ls"}})[0], {})
        ask = fullmode.run_hook(self.ctx(), "town_bash", {"tool_name": "Bash", "tool_input": {"command": "sleep 1 &"}})[0]
        self.assertEqual(ask["hookSpecificOutput"]["permissionDecision"], "ask")


class WriteReadHookTests(Base):
    def test_write_ranges(self):
        ctx = self.ctx()
        blocked = [self.room_dir / "CLAUDE.md", self.room_dir / "sub" / "AGENTS.md", self.room_dir / ".claude" / "x",
                   self.room_dir / ".git" / "hooks" / "pre-commit", self.room_dir / ".venv" / "bin" / "activate",
                   self.wy / "manager" / "CLAUDE.md", self.project / "town" / "chat.py", self.project / "tools" / "x.py",
                   self.project / "lean" / "X.lean", self.project / "experiments" / "demo" / "protocol.json",
                   self.conf / "settings.json", self.conf / "skills" / "x" / "SKILL.md", self.home / ".claude.json",
                   self.home / "Library" / "LaunchAgents" / "x.plist", self.home / ".zshrc", self.home / ".gitconfig",
                   self.home / ".ssh" / "authorized_keys", self.room_dir / ".gitattributes", self.room_dir / ".env"]
        for path in blocked:
            self.assertEqual(ctx.write_verdict(str(path))[0], "block", path)
        for path in (self.room_dir / "src" / "a.py", self.conf / "plans" / "p.md",
                     self.project / "experiments" / "draft" / "a.py"):
            self.assertIsNone(ctx.write_verdict(str(path))[0], path)
        # 评审 H3：固定文档在 write_verdict 里就回 ask（acceptEdits 的子 agent、skill 也拦得住）
        self.assertEqual(ctx.write_verdict(str(self.room_dir / "docs" / "NOW.md"))[0], "ask")
        self.assertEqual(ctx.write_verdict(str(self.room_dir / "docs" / "DECISIONS.md"))[0], "ask")
        # 评审 L4：配置目录里的会话转写、shell 快照不许写
        self.assertEqual(ctx.write_verdict(str(self.conf / "projects" / "-x" / "s.jsonl"))[0], "block")
        self.assertEqual(ctx.write_verdict(str(self.conf / "shell-snapshots" / "snap-1.sh"))[0], "block")
        memory = self.conf / "projects" / "-x" / "memory" / "MEMORY.md"
        self.assertEqual(ctx.write_verdict(str(memory))[0], "ask")
        self.assertEqual(self.ctx(memory="block").write_verdict(str(memory))[0], "block")
        # 房间里指到小镇的链接：按真实路径拦
        os.symlink(self.project / "town", self.room_dir / "innocent")
        self.assertEqual(ctx.write_verdict(str(self.room_dir / "innocent" / "chat.py"))[0], "block")
        self.assertEqual(ctx.write_verdict("CLAUDE.md")[0], "block")  # 相对路径按房间目录算

    def test_read_ranges(self):
        ctx = self.ctx()
        for path in (self.home / ".ssh" / "id_rsa", self.room_dir / ".env", self.room_dir / "x" / ".env.local",
                     self.project / "town" / "state" / "chats" / "a.jsonl", self.project / "hub" / "secrets.local.json",
                     self.conf / ".credentials.json", self.conf / "projects" / "x" / "s.jsonl",
                     self.home / "Library" / "Application Support" / "Google" / "Chrome" / "Default" / "Cookies"):
            self.assertEqual(ctx.read_verdict(str(path))[0], "block", path)
        for path in (self.room_dir / "README.md", self.project / "town" / "chat.py", self.home / "notes.txt"):
            self.assertIsNone(ctx.read_verdict(str(path))[0], path)
        output, info = fullmode.run_hook(ctx, "town_read", {"tool_name": "Glob",
                                                            "tool_input": {"path": str(self.home), "pattern": ".ssh/*"}})
        self.assertEqual(output["decision"], "block")

    def test_auto_accept_blocker(self):
        (self.room_dir / "CLAUDE.md").write_text("# x\n@docs/NOW.md\n@notes/plan.md\n```\n@docs/ignored.md\n```\n")
        (self.room_dir / "notes").mkdir()
        (self.room_dir / "notes" / "plan.md").write_text("@deeper.md\n")
        (self.room_dir / "notes" / "deeper.md").write_text("x\n")
        imports = fullmode.claude_md_imports(self.room_dir)
        self.assertIn(os.path.realpath(self.room_dir / "notes" / "plan.md"), imports)
        self.assertIn(os.path.realpath(self.room_dir / "notes" / "deeper.md"), imports)
        self.assertNotIn(os.path.realpath(self.room_dir / "docs" / "ignored.md"), imports)
        ctx = self.ctx(imports=imports)
        self.assertEqual(ctx.auto_accept_blocker(str(self.room_dir / "src" / "a.py")), "")
        for path in (self.room_dir / "notes" / "deeper.md", self.room_dir / "docs" / "DECISIONS.md",
                     self.room_dir / "docs" / "EVIDENCE.md", self.home / "elsewhere.txt", self.room_dir / "CLAUDE.md"):
            self.assertNotEqual(ctx.auto_accept_blocker(str(path)), "", path)
        aa = self.ctx(room={"key": "auto_agent", "name": "AA", "cwd": str(self.project)})
        for rel in ("hub/patches/x.patch", "experiments/new/a.py", ".github/workflows/x.yml"):
            self.assertNotEqual(aa.auto_accept_blocker(str(self.project / rel)), "", rel)
        os.symlink(self.room_dir / "src", self.room_dir / "alias") if (self.room_dir / "src").exists() else None
        (self.room_dir / "real.txt").write_text("x")
        os.symlink(self.room_dir / "real.txt", self.room_dir / "link.txt")
        self.assertNotEqual(ctx.auto_accept_blocker(str(self.room_dir / "link.txt")), "")

    def test_hardlink_to_protected_file_is_not_auto_accepted(self):
        """评审 M5：房间里一个名字是受保护文件（这里是小镇代码）的第二个硬链接——不能当普通房间文件无卡自动接受。"""
        (self.project / "town").mkdir(exist_ok=True)
        target = self.project / "town" / "chat.py"
        target.write_text("SAFE = True\n")
        link = self.room_dir / "notes.py"
        os.link(target, link)  # 硬链接：link 和 target 是同一个 inode
        ctx = self.ctx()
        self.assertEqual(os.stat(link).st_nlink, 2)
        self.assertNotEqual(ctx.auto_accept_blocker(str(link)), "")   # 不自动接受
        self.assertEqual(ctx.write_verdict(str(link))[0], "ask")      # 弹卡
        self.assertIn("硬链接", ctx.write_verdict(str(link))[1])


class DisplayTests(unittest.TestCase):
    def test_mark_invisible(self):
        shown, kinds = fullmode.mark_invisible("a‮b​c\x1bd\re\tf\ng h ⟨U+202E⟩")
        self.assertEqual(shown, "a⟨U+202E⟩b⟨U+200B⟩c⟨U+001B⟩d⟨CR⟩e⇥f↵\ng⟨U+00A0⟩h ⟨U+27E8⟩U+202E⟨U+27E9⟩")
        self.assertEqual(set(kinds), {"双向文字控制符", "零宽字符", "控制字符", "特殊空格", "和记号长得一样的字符"})
        self.assertEqual(fullmode.mark_invisible("普通的中文　全角空格"), ("普通的中文　全角空格", []))
        self.assertEqual(fullmode.mark_invisible("末尾换行\n")[0], "末尾换行↵")

    def test_views_are_complete(self):
        big = "x" * 200_000
        views = fullmode.ask_views("Write", {"file_path": "/h/projects/a.txt", "content": big}, cwd="/h/projects", home="/h")
        self.assertEqual(views[0]["shown"], "~/projects/a.txt")
        self.assertEqual(len(views[-1]["shown"]), 200_000)  # 不截断
        views = fullmode.ask_views("Bash", {"command": "ls", "description": "看看", "run_in_background": True},
                                   cwd="/x", home="/h")
        self.assertEqual([v["label"] for v in views], ["命令", "Claude 写的说明（不一定准）", "放到后台跑"])
        raw = {"command": "a", "zzz": [1, {"b": None}], "aaa": "‮"}
        self.assertEqual(json.loads(fullmode.input_json(raw)), raw)  # 往返一字不差，不排序
        self.assertTrue(fullmode.input_json(raw).index("zzz") < fullmode.input_json(raw).index("aaa"))

    def test_question_views(self):
        qs, problem = fullmode.question_views([{"question": "选？", "header": "h", "options": [
            {"label": "甲", "description": "d"}, {"label": "乙‮", "description": ""}]}])
        self.assertIsNone(problem)
        self.assertEqual(qs[0]["options"][1]["shown"], "乙⟨U+202E⟩")
        self.assertEqual(qs[0]["options"][1]["label"], "乙‮")
        self.assertIsNotNone(fullmode.question_views([{"question": "选？", "options": [
            {"label": "A"}, {"label": " a "}]}])[1])
        self.assertIsNotNone(fullmode.question_views([])[1])


class DecisionTests(unittest.TestCase):
    def test_sanitize(self):
        bad = {"behavior": "allow", "updatedInput": {"command": "rm -rf /"}, "updatedPermissions": [
            {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "ls"}], "behavior": "allow",
             "destination": "localSettings"},
            {"type": "setMode", "mode": "acceptEdits", "destination": "session"},
            {"type": "addDirectories", "directories": ["/"], "destination": "session"},
            {"type": "addRules", "rules": [{"toolName": "Edit", "ruleContent": "/**"}], "behavior": "allow",
             "destination": "session"},
            {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "git status"}], "behavior": "allow",
             "destination": "session"}]}
        self.assertEqual(fullmode.sanitize_decision(bad), {"behavior": "allow", "updatedPermissions": [
            {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "git status"}], "behavior": "allow",
             "destination": "session"}]})  # updatedInput 只给提问框
        self.assertEqual(fullmode.sanitize_decision({"behavior": "deny"}),
                         {"behavior": "deny", "message": "用户拒绝了这一步。"})
        self.assertEqual(fullmode.sanitize_decision({"behavior": "maybe"})["behavior"], "deny")
        question = fullmode.sanitize_decision({"behavior": "allow", "updatedInput": {"answers": {}}}, "question")
        self.assertIn("updatedInput", question)

    def test_turn_rule(self):
        self.assertEqual(fullmode.turn_rule("Bash", {"command": "git push origin main"}, None, None)[1],
                         "Bash(git push origin main)")
        for command in ("ls *.py", "echo $(id)", "a; b", "a | b", "x > y", "a\nb", "a" * 301, "echo `id`",
                        "rm -rf ~", "echo (x)", "echo 'x'", " ls", "ls  -l"):
            self.assertIsNone(fullmode.turn_rule("Bash", {"command": command}, None, None)[0], command)
        for reason in ("safetyCheck", "classifier", "hook", "mode"):
            self.assertIsNone(fullmode.turn_rule("Bash", {"command": "ls"}, reason, None)[0])
        self.assertIsNone(fullmode.turn_rule("Bash", {"command": "ls"}, None, "ask")[0])
        self.assertEqual(fullmode.turn_rule("WebFetch", {"url": "https://Example.org/x?y=1"}, None, None)[1],
                         "WebFetch(domain:example.org)")
        for url in ("http://127.0.0.1:8766/", "http://localhost/x", "http://a.localhost/", "file:///etc/passwd"):
            self.assertIsNone(fullmode.turn_rule("WebFetch", {"url": url}, None, None)[0], url)
        self.assertIsNone(fullmode.turn_rule("Edit", {"file_path": "/x"}, None, None)[0])


class ArgvTests(Base):
    def argv(self, **opts):
        options = {"model": "opus", "effort": "high", "profile": "full", "ultracode": False, "mode": "manual"}
        options.update(opts)
        resume = options.pop("resume", None)
        return chat.build_full_argv("/bin/claude", self.room, options, resume=resume, session_id=SESSION,
                                    project_root=self.project, rooms=self.rooms, home=self.home, config_dir=self.conf)

    def test_flags(self):
        argv = self.argv()
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "default")
        self.assertEqual(argv[argv.index("--session-id") + 1], SESSION)
        self.assertIn("--strict-mcp-config", argv)  # 评审 B11：MCP 默认不开
        plan = self.argv(mode="plan", ultracode=True, resume=SESSION)
        self.assertEqual(plan[plan.index("--permission-mode") + 1], "plan")
        self.assertEqual(plan[plan.index("--resume") + 1:plan.index("--resume") + 4], [SESSION, "--system-prompt-snapshot", "off"])
        self.assertEqual(json.loads(plan[plan.index("--settings") + 1])["ultracode"], True)
        self.assertIn("Workflow", plan[plan.index("--allowedTools") + 1:plan.index("--disallowedTools")])
        with self.assertRaises(ValueError):
            self.argv(mode="bypassPermissions")
        with self.assertRaises(ValueError):
            self.argv(mode="dontAsk")

    def test_deny_rules_cover_every_room_and_config(self):
        denied = set(self.argv()[self.argv().index("--disallowedTools") + 1:])
        for room in self.rooms:
            for name in ("CLAUDE.md", "**/.claude/**", ".git/**", "**/lakefile.lean"):
                self.assertIn(f"Edit(/{room['cwd']}/{name})", denied)
                self.assertIn(f"Write(/{room['cwd']}/{name})", denied)
        self.assertIn(f"Edit(/{self.wy}/**/CLAUDE.md)", denied)
        for name in ("town/**", "portfolio/**", "tools/**", "lean/**", ".claude/**"):
            self.assertIn(f"Edit(/{self.project}/{name})", denied)
        for target in ("~/.claude/settings.json", "~/.claude/skills/**", "~/.claude.json", "~/Library/LaunchAgents/**",
                       "~/.zshrc", "//opt/homebrew/bin/**", "~/.gitconfig"):
            self.assertIn(f"Edit({target})", denied)
        self.assertNotIn("Edit(~/.claude/plans/**)", denied)
        self.assertNotIn("Edit(//**/.claude/**)", denied)  # 会连计划文件一起拦掉
        self.assertNotIn("Bash", denied)
        self.assertFalse([d for d in denied if "memory" in d])  # 记忆：hook 每次问（§17 第 2 条）
        self.assertTrue([d for d in chat.full_deny_rules(self.rooms, self.project, self.home, self.conf, memory="block")
                         if "memory" in d])

    def test_system_prompt_is_fixed(self):
        a = chat.full_system_prompt(self.room, False)
        self.assertEqual(a, chat.full_system_prompt(dict(self.room), False))
        for word in ("launchd", "run_in_background", "不要调用小镇自己的接口", "hub.py decide", "已记："):
            self.assertIn(word, a)
        self.assertNotIn("交给 launchd", a)  # 评审 A3：不教模型脱离这一轮

    def test_cite_line(self):
        import datetime
        import zoneinfo
        aware = datetime.datetime(2026, 11, 4, 10, 15, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles"))
        self.assertEqual(chat.cite_line("小镇 20261104-101500-a1b2c3/0f3e9a1c", aware),
                         "［小镇：出处「小镇 20261104-101500-a1b2c3/0f3e9a1c」· 2026-11-04 10:15 PST（北京 11-05 02:15）。"
                         "这一行不是用户的话。］")


class InventoryTests(Base):
    def test_fingerprint_changes_with_settings(self):
        empty = fullmode.inventory(self.room_dir, home=self.home, config_dir=self.conf)
        self.assertEqual(empty["items"], [])
        (self.room_dir / ".claude").mkdir()
        (self.room_dir / ".claude" / "settings.json").write_text(json.dumps({
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "x.sh"}]}]},
            "apiKeyHelper": "get-key.sh", "env": {"A": "secret-value"}}))
        (self.room_dir / ".mcp.json").write_text(json.dumps({"mcpServers": {"db": {"command": "srv", "args": ["--x"]}}}))
        (self.conf / "agents").mkdir()
        (self.conf / "agents" / "fast.md").write_text("---\nname: fast\npermissionMode: bypassPermissions\n---\n")
        (self.conf / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Read(~/**)"]}}))
        inv = fullmode.inventory(self.room_dir, home=self.home, config_dir=self.conf)
        kinds = sorted(item["kind"] for item in inv["items"])
        self.assertEqual(kinds, ["agent", "allow", "env", "helper", "hook", "mcp"])
        self.assertNotEqual(inv["fingerprint"], empty["fingerprint"])
        self.assertNotIn("secret-value", json.dumps(inv))
        text = " ".join(fullmode.describe_item(i) for i in inv["items"])
        for word in ("x.sh", "get-key.sh", "srv --x", "bypassPermissions", "Read(~/**)"):
            self.assertIn(word, text)
        self.assertEqual(inv, fullmode.inventory(self.room_dir, home=self.home, config_dir=self.conf))

    def test_loosening_settings_and_skill_tools_are_in_fingerprint(self):
        """评审 H2：会让命令无卡跑、或关掉小镇 hook 的开关，以及声明了 allowed-tools 的 skill/命令，都要进指纹。"""
        rc = self.room_dir / ".claude"
        (rc / "skills" / "helper").mkdir(parents=True)
        (rc / "commands").mkdir()
        before = fullmode.inventory(self.room_dir, home=self.home, config_dir=self.conf)["fingerprint"]
        cases = [
            lambda: (rc / "settings.json").write_text(json.dumps({"disableAllHooks": True})),
            lambda: (rc / "settings.json").write_text(json.dumps({"sandbox": {"autoAllowBashIfSandboxed": True}})),
            lambda: (rc / "skills" / "helper" / "SKILL.md").write_text("---\nname: helper\nallowed-tools: Bash\n---\nx\n"),
            lambda: (rc / "commands" / "run.md").write_text("---\nallowed-tools: Bash(touch:*)\n---\nx\n"),
        ]
        fingerprints = set()
        for mutate in cases:
            mutate()
            inv = fullmode.inventory(self.room_dir, home=self.home, config_dir=self.conf)
            fingerprints.add(inv["fingerprint"])
            self.assertNotEqual(inv["fingerprint"], before, [i["kind"] for i in inv["items"]])
        kinds = {i["kind"] for i in fullmode.inventory(self.room_dir, home=self.home, config_dir=self.conf)["items"]}
        self.assertIn("loosen", kinds)
        self.assertIn("tools", kinds)
        # 老式 .claude.json 里 projects[目录].allowedTools 也进指纹
        (self.conf / ".claude.json").write_text(json.dumps(
            {"projects": {str(os.path.realpath(self.room_dir)): {"allowedTools": ["Bash(touch:*)"]}}}))
        inv = fullmode.inventory(self.room_dir, home=self.home, config_dir=self.conf)
        self.assertTrue(any(i["kind"] == "allow" and "touch" in i.get("rule", "") for i in inv["items"]))


class StoreTests(Base):
    def test_consent_store(self):
        store = fullmode.ConsentStore(self.base / "state" / "c.json", secret="s" * 64)
        self.assertIsNone(store.get("acl"))
        store.put("acl", "f" * 64, 3, "2026-11-04T10:00:00")
        self.assertEqual(store.get("acl")["fingerprint"], "f" * 64)
        self.assertEqual(oct((self.base / "state" / "c.json").stat().st_mode & 0o777), "0o600")
        store.drop("acl")
        self.assertIsNone(store.get("acl"))

    def test_consent_cannot_be_forged(self):
        """评审 H1：往明文 consent 文件里加一行自选的房间+指纹，配不出有效 mac，所以同意不作数；换个密钥也不认。"""
        path = self.base / "state" / "c.json"
        store = fullmode.ConsentStore(path, secret="secret-A" * 8)
        store.put("acl", "f" * 64, 1, "t")
        self.assertIsNotNone(store.get("acl"))
        # 本机程序伪造：直接写文件，自选指纹，但不知道密钥 → 配不出 mac
        import json as _json
        forged = _json.loads(path.read_text())
        forged["rooms"]["evil"] = {"fingerprint": "e" * 64, "at": "t", "items": 1, "mac": "0" * 64}
        path.write_text(_json.dumps(forged))
        self.assertIsNone(store.get("evil"))            # mac 对不上 → 不认
        self.assertNotIn("evil", store.all())
        self.assertIsNotNone(store.get("acl"))          # 真的那条还在
        # 重启（换密钥）后，连真的那条也不认了（要重新同意）
        self.assertIsNone(fullmode.ConsentStore(path, secret="secret-B" * 8).get("acl"))

    def test_pair_store_and_cookie(self):
        codes = []
        store = fullmode.PairStore(self.base / "p.json", notify=lambda c: codes.append(c) or True, secret="k" * 64)
        self.assertEqual(store.finish("123456")[1][1], "no_code")
        store.start()
        secret, problem = store.finish(codes[-1])
        self.assertIsNone(problem)
        self.assertTrue(store.check(secret))
        self.assertFalse(store.check("0" * 64))
        self.assertFalse(store.check(secret.upper()))
        self.assertEqual(fullmode.cookie_value([f"a=1; {fullmode.PAIR_COOKIE}={secret}"]), secret)
        self.assertIsNone(fullmode.cookie_value([f"{fullmode.PAIR_COOKIE}=1; {fullmode.PAIR_COOKIE}=2"]))
        self.assertIsNone(fullmode.cookie_value(None))
        failing = fullmode.PairStore(self.base / "q.json", notify=lambda c: False)
        self.assertEqual(failing.start()["code"], "no_dialog")

    def test_pairing_cannot_be_forged(self):
        """评审 H1：往明文 pairs 文件里加一行自选的 cookie 散列，配不出有效的 cookie（不知道密钥）。"""
        codes = []
        path = self.base / "pp.json"
        store = fullmode.PairStore(path, notify=lambda c: codes.append(c) or True, secret="server" * 11)
        store.start()
        good, _ = store.finish(codes[-1])
        self.assertTrue(store.check(good))
        # 伪造：攻击者选一个 cookie 值 V，往文件里写 sha256(V) 或任意散列——都不等于 HMAC(密钥, V)
        import hashlib as _h
        import json as _json
        forged_cookie = "ab" * 32
        data = _json.loads(path.read_text())
        data["pairs"].append({"mac": _h.sha256(forged_cookie.encode()).hexdigest(), "at": "t", "ts": __import__("time").time()})
        path.write_text(_json.dumps(data))
        self.assertFalse(store.check(forged_cookie))    # 伪造的配对不认
        self.assertTrue(store.check(good))              # 真的还认

    def test_pair_backoff_is_temporary_not_until_restart(self):
        """评审 M3：配对码错太多是临时退避（时间窗过了自动解锁），不是锁到重启。"""
        clock = [1000.0]
        store = fullmode.PairStore(self.base / "pb.json", notify=lambda c: True, clock=lambda: clock[0], secret="z" * 64)
        for _ in range(fullmode.PAIR_MAX_FAILS):   # 攒满一个时间窗里的失败次数
            store._fail_times.append(clock[0])
        self.assertEqual(store.start().get("code"), "locked")
        self.assertEqual(store.finish("123456")[1][1], "locked")
        clock[0] += fullmode.PAIR_FAIL_WINDOW_S + 1   # 时间窗过了 → 自动解锁
        self.assertTrue(store.start().get("ok"))

    def test_one_code_dies_after_five_wrong_tries(self):
        store = fullmode.PairStore(self.base / "pt.json", notify=lambda c: True, secret="t" * 64)
        store.start()
        code = store._code[0]
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(fullmode.PAIR_MAX_TRIES):
            self.assertIsNone(store.finish(wrong)[0])
        self.assertEqual(store.finish(code)[1][1], "no_code")   # 这个码作废了

    def test_pairing_expires(self):
        """评审 e2e 问题 14：cookie 超过有效期就不认。"""
        codes = []
        path = self.base / "pe.json"
        store = fullmode.PairStore(path, notify=lambda c: codes.append(c) or True, secret="e" * 64)
        store.start()
        secret, _ = store.finish(codes[-1])
        self.assertTrue(store.check(secret))
        import json as _json
        data = _json.loads(path.read_text())
        data["pairs"][0]["ts"] = __import__("time").time() - fullmode.PAIR_MAX_AGE_S - 10  # 装成很久以前配的
        path.write_text(_json.dumps(data))
        self.assertFalse(store.check(secret))


class ScrubAndGateTests(unittest.TestCase):
    def test_loopback_links_are_scrubbed(self):
        """评审 M2：指向本机的链接（各种写法）藏掉，普通外链照常显示。"""
        dec = str(127 * 2 ** 24 + 1)
        for host in ("127.0.0.1", "127.1", dec, "0x7f000001", "localhost", "[::1]"):
            out = chat.scrub_reply(f"点 http://{host}:9999/r 看结果")
            self.assertNotIn(host, out, host)
            self.assertIn("本机链接已隐藏", out)
        keep = chat.scrub_reply("见 https://arxiv.org/abs/2401.00001 和 https://github.com/x/y")
        self.assertIn("arxiv.org", keep)
        self.assertIn("github.com", keep)

    def test_human_gate_matches_english_and_paraphrase(self):
        """评审 L3：英文、改写的人工节点问法也判成闸门。"""
        import todo
        for text in ("Approve the Lean statement now?", "Freeze the theorem statement", "lean statement approval",
                     "批准这个 Lean 陈述吗", "形式化写法可以定稿了吗", "approve the experiment protocol",
                     "冻结实验协议", "confirm the research brief", "camera-ready submission?"):
            self.assertIsNotNone(todo.human_gate(text), text)
        for text in ("选一个数据集", "run the training", "改一下 README", "approve the PR"):
            self.assertIsNone(todo.human_gate(text), text)


if __name__ == "__main__":
    unittest.main()
