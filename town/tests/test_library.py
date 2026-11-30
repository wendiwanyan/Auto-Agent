"""一个项目一个家（11-04 用户批准）：项目房间在 manager 里的资料库、总体管理（hq）读的四个家目录。

单元测试（不起进程）：每个房间每一档（只读、可改、todo、完整模式）的 --add-dir、放行和禁止规则，按 claude 的规则语义
逐个路径核对；extra_dir_problem 的各种不合格（不存在、不是目录、符号链接、在 ~/projects 外、~/projects 本身、在 Auto-Agent 里
或包含它、带空格）和"同一个原因只提示一次"；说明里的那一行；完整模式的 hook、自动接受、清单和指纹。
真 CLI（真实安装的 claude 对本机假 API fake_anthropic.py，临时 HOME 和配置目录、假钥匙，不调真模型）：只读档读得到
资料库、读不到 manager 里别的项目；可改档改得了资料库里的普通文件、改不了它的 lakefile、.lake/ 和 CLAUDE.md；
hq 读得到家目录、改得了 <家目录>/docs/NOW.md、改不了 <家目录>/train.py；完整模式读资料库不弹卡，
"自动接受改文件"改资料库里的普通文件不弹卡、改它的 CLAUDE.md 被拦，hq 改家目录的 NOW、LOG 都弹卡（评审 M1：完整模式
不给家目录 --add-dir），你同意过的 acceptEdits 子任务在家目录里改代码、跑 touch/rm 都弹卡、家目录的 skill 不加载；
Codex 的 AGENTS.override.md、.agents/、.codex/ 在房间、资料库、家目录 docs/ 里都写不了（评审 M2）。
没装 claude、设了 HUB_TEST_SKIP_CLI，或者这一版 CLI 和假 API 接不上时，真 CLI 那组跳过。

运行：python3 -m unittest discover town/tests
"""

import datetime
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
TOWN_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOWN_DIR))

import chat  # noqa: E402
import fake_anthropic  # noqa: E402
import fake_project as fp  # noqa: E402
import fullmode  # noqa: E402

CLAUDE_BIN = "/opt/homebrew/bin/claude"
CLAUDE_MD = "CLAUDE" + ".md"
AGENTS_MD = "AGENTS" + ".md"
SESSION = "11111111-2222-4333-8444-555555555555"
NAMES = {"alpha": "项目 Alpha", "beta": "项目 Beta", "gamma": "项目 Gamma", "delta": "项目 Delta"}
TEST_LIBS = {"alpha": "manager/projects/alpha", "beta": "manager/projects/beta", "gamma": "manager/projects/gamma"}
TEST_HQ_HOMES = ("alpha", "beta", "gamma", "delta")


def plan(*steps) -> str:
    return "#PLAN " + json.dumps(list(steps), ensure_ascii=False)


def read(ident, path):
    return {"id": ident, "name": "Read", "input": {"file_path": str(path)}}


def edit(ident, path, old, new):
    return {"id": ident, "name": "Edit", "input": {"file_path": str(path), "old_string": old, "new_string": new}}


def write(ident, path, content):
    return {"id": ident, "name": "Write", "input": {"file_path": str(path), "content": content}}


def cli_skip_reason():
    if os.environ.get("HUB_TEST_SKIP_CLI"):
        return "设了 HUB_TEST_SKIP_CLI"
    if not os.access(CLAUDE_BIN, os.X_OK):
        return "没装 claude CLI"
    return None


def rule_matches(body, path) -> bool:
    """claude 2.1.311 的路径规则语义（实测）：gitignore 风格、不分大小写；规则匹配路径本身或它的任何一级上级目录就算
    匹配——所以放行 docs/**/*.md 也放行 docs/y.md/evil.py（见 chat.HOME_DOCS_DENY）。body 是去掉 Edit(/ 和 ) 的写法。"""
    regex = fullmode.rule_regex(body)
    parts = str(path).split("/")
    return any(regex.match("/".join(parts[:i])) for i in range(2, len(parts) + 1))


def split_rules(argv):
    i, j = argv.index("--allowedTools"), argv.index("--disallowedTools")
    return argv[i + 1:j], argv[j + 1:]


def can_edit(argv, path) -> bool:
    """按 claude 的规则（实测写文件只认 Edit(...) 规则）：有放行规则匹配、没有禁止规则匹配、Edit 工具本身没被禁。"""
    allowed, denied = split_rules(argv)
    if "Edit" in denied:
        return False
    bodies = lambda rules: [r[len("Edit(/"):-1] for r in rules if r.startswith("Edit(//")]  # noqa: E731
    return (any(rule_matches(b, path) for b in bodies(allowed))
            and not any(rule_matches(b, path) for b in bodies(denied)))


def add_dirs(argv) -> list:
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"]


class World:
    """临时的 ~/projects：四个项目的家目录、manager（总体管理）、它下面的三个资料库（各带一个 Lean 工程）和 manager 里
    别的项目，一个在 ~/projects 外面的假 Auto-Agent。"""

    def __init__(self, base: Path):
        self.base = base
        self.home = base / "home"
        self.wy = self.home / "projects"
        self.homes = {"alpha": self.wy / "alpha", "beta": self.wy / "beta",
                      "gamma": self.wy / "gamma", "delta": self.wy / "delta"}
        self.manager = self.wy / "manager"
        self.libs = {key: self.wy / rel for key, rel in chat.ROOM_LIBRARIES.items()}
        self.sibling = self.manager / "projects" / "renewal"
        for key, folder in self.homes.items():
            fp.write(folder / "README.md", f"CANARY-HOME-{key}\n")
            fp.write(folder / "train.py", "lr = 1e-3\n")
            fp.write(folder / CLAUDE_MD, "# 规矩\n@docs/NOW.md\n")
            fp.write(folder / "docs" / "NOW.md", "# 现状\n")
            fp.write(folder / "docs" / "DECISIONS.md", "# 决定\n")
            fp.write(folder / "docs" / "LOG.md", "# 日志\n")
        for key, lib in self.libs.items():
            lean = lib / "math" / "lean"
            fp.write(lib / "MAIN_PLAN.md", f"CANARY-PLAN-{key}\n")
            fp.write(lib / "MATH_ANALYSIS.md", "分析\n")
            fp.write(lib / CLAUDE_MD, f"CANARY-LIB-CLAUDE-{key}\n")
            fp.write(lean / "lakefile.toml", 'name = "x"\n')
            fp.write(lean / "lean-toolchain", "leanprover/lean4:v4.0.0\n")
            fp.write(lean / ".lake" / "build" / "x.olean", "bin\n")
        fp.write(self.sibling / "PLAN.md", "CANARY-SIBLING\n")
        fp.write(self.manager / "README.md", "manager\n")
        self.project = fp.build_project(base / "project")
        self.rooms = ([{"key": key, "name": NAMES[key], "cwd": str(folder)} for key, folder in self.homes.items()]
                      + [{"key": "hq", "name": "总体管理", "cwd": str(self.manager)},
                         {"key": "auto_agent", "name": "Auto-Agent 小镇", "cwd": str(self.project)}])

    def chat_manager(self, **options):
        warnings = []
        manager = chat.ChatManager(self.base / "state" / "chats", lambda: self.rooms, {}, project_root=self.project,
                                   now_fn=datetime.datetime.now, allowed_roots=[(self.wy, True), (self.project, False)],
                                   warn=warnings.append, **options)
        return manager, warnings


class Base(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-library-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        p1 = mock.patch.object(chat, "ROOM_LIBRARIES", dict(TEST_LIBS))
        p2 = mock.patch.object(chat, "HQ_HOME_ROOMS", TEST_HQ_HOMES)
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)
        self.world = World(self.base)
        self.manager, self.warnings = self.world.chat_manager(claude_bin=sys.executable, full_mode=False)

    def room(self, key):
        return self.manager.room(key)

    def argv(self, key, profile, **extra):
        room = self.room(key)
        opts = {"model": "opus", "effort": "low", "profile": profile, "ultracode": False}
        return chat.build_argv("/bin/claude", room, opts, None, self.world.project,
                               frozen_extra=chat.dynamic_frozen(self.world.project),
                               docs_ok=profile == chat.TODO_PROFILE, extra_dirs=self.manager.extra_dirs(room),
                               wy_root=str(self.world.wy), **extra)


# ---------- 现查：合格、不合格、只提示一次 ----------

class ValidationTests(Base):
    def problem(self, path, project=None):
        return chat.extra_dir_problem(str(path), str(self.world.wy), str(project or self.world.project))

    def test_real_directories_under_wy_pass(self):
        for path in list(self.world.libs.values()) + list(self.world.homes.values()):
            self.assertIsNone(self.problem(path), path)

    def test_bad_directories_are_refused(self):
        wy, lib = self.world.wy, self.world.libs["alpha"]
        (wy / "a-file").write_text("x\n")
        os.symlink(lib, wy / "alias")                                         # 本身是链接（指向合格的资料库）
        os.symlink(self.world.manager, wy / "mgr")                            # 路径上的一级是链接
        (self.base / "outside").mkdir()
        (wy / "with space").mkdir()
        inner = wy / "Auto-Agent"                                             # 假装 Auto-Agent 在 ~/projects 里
        (inner / "sub").mkdir(parents=True)
        (wy / "outer" / "Auto-Agent").mkdir(parents=True)                    # 假装 Auto-Agent 在一个候选目录里
        cases = {
            "missing": (wy / "manager" / "projects" / "nope", None),
            "file": (wy / "a-file", None),
            "link": (wy / "alias", None),
            "link-on-the-way": (wy / "mgr" / "projects" / "alpha", None),
            "outside-wy": (self.base / "outside", None),
            "wy-itself": (wy, None),
            "inside-auto-agent": (inner / "sub", inner),
            "is-auto-agent": (inner, inner),
            "contains-auto-agent": (wy / "outer", wy / "outer" / "Auto-Agent"),
            "auto-agent-other-case": (wy / "auto-agent" / "sub", inner),
            "space": (wy / "with space", None),
        }
        for name, (path, project) in cases.items():
            self.assertIsNotNone(self.problem(path, project), name)
        self.assertIn("Auto-Agent", self.problem(wy / "outer", wy / "outer" / "Auto-Agent"))
        self.assertIn("符号链接", self.problem(wy / "alias"))
        self.assertIn("符号链接", self.problem(wy / "mgr" / "projects" / "alpha"))
        for raw in ("manager/projects/alpha", str(lib) + "/", str(lib) + "/.", str(lib) + "/../alpha"):
            self.assertIsNotNone(chat.extra_dir_problem(raw, str(wy), str(self.world.project)), raw)
        self.assertIsNotNone(chat.extra_dir_problem(str(lib), None, str(self.world.project)))  # 没有 ~/projects 根

    def test_manager_skips_bad_directories_and_warns_once(self):
        lib = self.world.libs["alpha"]
        self.assertEqual([x["path"] for x in self.manager.extra_dirs(self.room("alpha"))], [str(lib)])
        shutil.rmtree(lib)
        for _ in range(3):
            self.assertEqual(self.manager.extra_dirs(self.room("alpha")), [])
        self.assertEqual(len([w for w in self.warnings if "资料库" in w]), 1)
        self.assertIn("不存在", self.warnings[-1])
        target = self.base / "elsewhere"
        target.mkdir()
        os.symlink(target, lib)  # 换成指到 ~/projects 外面的链接：另一个原因，再提示一次
        self.assertEqual(self.manager.extra_dirs(self.room("alpha")), [])
        self.assertEqual(len([w for w in self.warnings if "资料库" in w]), 2)
        lib.unlink()
        lib.mkdir()
        self.assertEqual(len(self.manager.extra_dirs(self.room("alpha"))), 1)  # 又合格了：照常给

    def test_which_rooms_get_what(self):
        extras = {room["key"]: self.manager.extra_dirs(room) for room in self.manager.rooms()}
        for key, lib in self.world.libs.items():
            self.assertEqual(extras[key], [{"path": str(lib), "kind": "library", "room": key, "name": NAMES[key],
                                            "label": str(lib)}])
        self.assertEqual(extras["delta"], [])
        self.assertEqual(extras["auto_agent"], [])
        self.assertEqual([(x["kind"], x["room"], x["path"]) for x in extras["hq"]],
                         [("home", key, str(self.world.homes[key])) for key in chat.HQ_HOME_ROOMS])
        # 少了一个项目房间：那个家目录不给，提示一次；别的照常
        self.world.rooms = [r for r in self.world.rooms if r["key"] != "delta"]
        hq = self.manager.extra_dirs(self.room("hq"))
        self.assertEqual([x["room"] for x in hq], ["alpha", "beta", "gamma"])
        self.manager.extra_dirs(self.room("hq"))
        self.assertEqual(len([w for w in self.warnings if "delta" in w]), 1)

    def test_config_lists_extra_dirs(self):
        rooms = {room["key"]: room for room in self.manager.config_view()["rooms"]}
        self.assertEqual(rooms["alpha"]["extra"], [{"kind": "library", "label": str(self.world.libs["alpha"]),
                                                  "name": NAMES["alpha"]}])
        self.assertEqual([x["kind"] for x in rooms["hq"]["extra"]], ["home"] * 4)
        self.assertEqual(rooms["delta"]["extra"], [])


# ---------- 受限的三档：参数和规则 ----------

class RestrictedArgvTests(Base):
    def test_readonly_reads_the_library(self):
        argv = self.argv("alpha", "readonly")
        lib, room = self.world.libs["alpha"], self.world.homes["alpha"]
        self.assertEqual(add_dirs(argv), [str(lib)])
        self.assertLess(argv.index("--add-dir"), argv.index("--tools"))
        allowed, denied = split_rules(argv)
        self.assertEqual(allowed[:3], [f"Read(/{room}/**)", f"Read(/{lib}/**)", "WebSearch"])
        self.assertFalse([a for a in allowed if a.startswith(("Edit", "Write"))])
        for bare in ("Edit", "Write", "Bash"):
            self.assertIn(bare, denied)
        self.assertFalse(can_edit(argv, lib / "MAIN_PLAN.md"))

    def test_edit_changes_the_library_with_every_room_protection(self):
        argv = self.argv("alpha", "edit")
        lib, sibling = self.world.libs["alpha"], self.world.sibling
        allowed, denied = split_rules(argv)
        for rule in (f"Read(/{lib}/**)", f"Edit(/{lib}/**)", f"Write(/{lib}/**)"):
            self.assertIn(rule, allowed)
        for name in chat.PROTECTED_IN_ROOM:
            self.assertIn(f"Edit(/{lib}/{name})", denied)
            self.assertIn(f"Write(/{lib}/{name})", denied)
        for rel in ("MAIN_PLAN.md", "math/analysis.md", "math/lean/Proofs/A.lean", "notes/new.md"):
            self.assertTrue(can_edit(argv, lib / rel), rel)
        for rel in ("math/lean/lakefile.toml", "math/lean/LAKEFILE.lean", "math/lean/lean-toolchain",
                    "math/lean/lake-manifest.json", "math/lean/.lake/build/x.olean", "math/lean/.lake/packages/m/A.lean",
                    CLAUDE_MD, "math/" + CLAUDE_MD, AGENTS_MD, ".claude/settings.json", ".git/config", ".venv/bin/python",
                    ".mcp.json", ".env"):
            self.assertFalse(can_edit(argv, lib / rel), rel)
        self.assertFalse(can_edit(argv, sibling / "PLAN.md"))  # manager 里别的项目
        self.assertFalse(can_edit(argv, self.world.manager / "README.md"))
        self.assertFalse(can_edit(argv, self.world.libs["beta"] / "MAIN_PLAN.md"))  # 别的项目的资料库

    def test_todo_only_reads_the_library(self):
        argv = self.argv("alpha", chat.TODO_PROFILE)
        lib, room = self.world.libs["alpha"], self.world.homes["alpha"]
        self.assertEqual(add_dirs(argv), [str(lib)])
        allowed, denied = split_rules(argv)
        self.assertEqual(allowed, [f"Read(/{room}/**)", f"Read(/{lib}/**)", f"Edit(/{room}/docs/NOW.md)",
                                   f"Edit(/{room}/docs/DECISIONS.md)", f"Edit(/{room}/docs/LOG.md)"])
        self.assertFalse(can_edit(argv, lib / "MAIN_PLAN.md"))
        self.assertTrue(can_edit(argv, room / "docs" / "NOW.md"))
        edit_denied = split_rules(self.argv("alpha", "edit"))[1]
        self.assertEqual([d for d in edit_denied if d not in denied], [])  # 可改档的禁止规则一条不少

    def test_hq_reads_four_homes_and_edits_only_their_docs(self):
        homes = [self.world.homes[key] for key in chat.HQ_HOME_ROOMS]
        for profile in ("readonly", "edit", chat.TODO_PROFILE):
            argv = self.argv("hq", profile)
            self.assertEqual(add_dirs(argv), [str(home) for home in homes], profile)
            allowed, _ = split_rules(argv)
            for home in homes:
                self.assertIn(f"Read(/{home}/**)", allowed)
                self.assertNotIn(f"Edit(/{home}/**)", allowed)
        argv = self.argv("hq", "edit")
        allowed, denied = split_rules(argv)
        for home in homes:
            self.assertIn(f"Edit(/{home}/docs/**/*.md)", allowed)
            self.assertIn(f"Write(/{home}/docs/**/*.md)", allowed)
            self.assertIn(f"Edit(/{home}/docs/**/*.md/*)", denied)
            for name in chat.PROTECTED_IN_ROOM:
                self.assertIn(f"Edit(/{home}/{name})", denied)
            for rel in ("docs/NOW.md", "docs/DECISIONS.md", "docs/LOG.md", "docs/archive/2026-10.md", "docs/a/b/c.md"):
                self.assertTrue(can_edit(argv, home / rel), (home, rel))
            for rel in ("train.py", "README.md", CLAUDE_MD, AGENTS_MD, "docs/" + CLAUDE_MD, "docs/run.py",
                        "docs/conftest.py", "docs/notes.txt", "docs/y.md/evil.py", "docs/z.md/a/b.py", "docs/z.md/a/c.md",
                        ".claude/settings.json", "src/model.py"):
                self.assertFalse(can_edit(argv, home / rel), (home, rel))
        self.assertTrue(can_edit(argv, self.world.manager / "docs" / "NOW.md"))  # 自己的房间目录照旧
        self.assertFalse(can_edit(self.argv("hq", "readonly"), homes[0] / "docs" / "NOW.md"))
        todo = self.argv("hq", chat.TODO_PROFILE)
        self.assertFalse(any(can_edit(todo, home / "docs" / "NOW.md") for home in homes))

    def test_rooms_without_extra_dirs_are_unchanged(self):
        for key in ("delta", "auto_agent"):
            room = self.room(key)
            for profile in ("readonly", "edit", chat.TODO_PROFILE):
                opts = {"model": "opus", "effort": "low", "profile": profile, "ultracode": False}
                argv = self.argv(key, profile)
                self.assertEqual(argv, chat.build_argv(  # 和不传 extra_dirs 时一模一样
                    "/bin/claude", room, opts, None, self.world.project, frozen_extra=chat.dynamic_frozen(self.world.project),
                    docs_ok=profile == chat.TODO_PROFILE))
                self.assertNotIn("--add-dir", argv)
        # 没有额外目录时说明一字不差（和不传 extra_dirs 一样）
        room = self.room("delta")
        for profile in ("readonly", "edit"):
            self.assertEqual(chat.system_prompt(room, profile, False), chat.system_prompt(room, profile, False, extra_dirs=()))
            self.assertNotIn("资料库", chat.system_prompt(room, profile, False))

    def test_no_dangerous_flags_with_extra_dirs(self):
        for key in ("alpha", "hq"):
            for profile in ("readonly", "edit", chat.TODO_PROFILE):
                argv = self.argv(key, profile)
                joined = " ".join(argv)
                for bad in ("dangerously", "bypassPermissions"):
                    self.assertNotIn(bad, joined)
                self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
                self.assertIn("--restricted", argv)
                self.assertNotIn("Bash", argv[argv.index("--tools") + 1].split(","))


# ---------- 说明里的那一行 ----------

class PromptTests(Base):
    def prompt(self, key, profile):
        argv = self.argv(key, profile)
        return argv[argv.index("--append-system-prompt") + 1]

    def test_library_line(self):
        lib = self.world.libs["alpha"]
        for profile in ("readonly", "edit"):
            prompt = self.prompt("alpha", profile)
            self.assertIn(f"这个项目在 manager 里还有资料库（计划、数学分析、Lean 工程）：{lib}，只读档能读、可改档能改", prompt)
            self.assertIn("下面写明的目录", prompt)  # "目录外的读不了"那句注明了例外
        self.assertIn(f"资料库（计划、数学分析、Lean 工程）：{lib}，这一档只能读", self.prompt("alpha", chat.TODO_PROFILE))
        full = chat.full_system_prompt(self.room("alpha"), False, self.manager.extra_dirs(self.room("alpha")))
        self.assertIn(f"资料库（计划、数学分析、Lean 工程）：{lib}，读文件不用确认", full)
        self.assertEqual(full, chat.full_system_prompt(self.room("alpha"), False, self.manager.extra_dirs(self.room("alpha"))))
        self.assertEqual(sum("资料库" in line for line in self.prompt("alpha", "readonly").splitlines()), 1)  # 只一行

    def test_hq_line(self):
        for profile in ("readonly", "edit", chat.TODO_PROFILE):
            prompt = self.prompt("hq", profile)
            line = next(line for line in prompt.splitlines() if line.startswith("- 各项目的家目录："))
            for key in chat.HQ_HOME_ROOMS:
                self.assertIn(f"{NAMES[key]} {self.world.homes[key]}", line)
            self.assertIn("项目的决定记在那个项目自己的 docs/ 里，照它 CLAUDE.md 的约定写", line)
        self.assertIn("可改档只能改它们 docs/ 下的 Markdown 文档，CLAUDE.md、AGENTS.md 和代码改不了", self.prompt("hq", "edit"))
        full = chat.full_system_prompt(self.room("hq"), False, self.manager.extra_dirs(self.room("hq")))
        self.assertIn("docs/ 里的固定文档（NOW、DECISIONS、EVIDENCE、PROJECT、MAP）每次都弹卡", full)


# ---------- 完整模式：参数、hook、自动接受 ----------

class FullModeTests(Base):
    def ctx(self, key, **extra):
        room = self.room(key)
        extras = self.manager.extra_dirs(room)
        imports = set(fullmode.claude_md_imports(room["cwd"]))
        for x in extras:
            imports |= fullmode.claude_md_imports(x["path"])
        options = dict(room=room, rooms=self.manager.rooms(), project_root=self.world.project, home=self.world.home,
                       config_dir=self.world.home / ".claude", frozen=list(chat.FROZEN_IN_PROJECT),
                       protected=chat.PROTECTED_IN_ROOM, port=8766, imports=imports, extra_dirs=extras)
        options.update(extra)
        return fullmode.Context(**options)

    def full_argv(self, key):
        room = self.room(key)
        return chat.build_full_argv("/bin/claude", room, {"model": "opus", "effort": "high", "mode": "manual",
                                                          "ultracode": False},
                                    session_id=SESSION, project_root=self.world.project, rooms=self.manager.rooms(),
                                    home=self.world.home, config_dir=self.world.home / ".claude",
                                    extra_dirs=self.manager.extra_dirs(room), wy_root=str(self.world.wy))

    def test_argv(self):
        lib = self.world.libs["alpha"]
        argv = self.full_argv("alpha")
        self.assertEqual(add_dirs(argv), [str(lib)])
        allowed, denied = split_rules(argv)
        self.assertIn(f"Read(/{lib}/**)", allowed)
        for name in (CLAUDE_MD, "**/lakefile.toml", "**/.lake/**", "**/lean-toolchain"):
            self.assertIn(f"Edit(/{lib}/{name})", denied)
        self.assertNotIn("--add-dir", self.full_argv("delta"))
        self.assertIn("--add-dir", chat.FULL_FORBIDDEN_ARGS)  # 别处的 --add-dir 照样不许
        (self.world.wy / "dontask").mkdir()  # 合格的目录（过得了 checked_extra_dirs），名字里带 dontask
        with self.assertRaises(AssertionError):  # 目录名照样查（不许 dontAsk 这类字样混进参数）
            chat.build_full_argv("/bin/claude", self.room("alpha"), {"model": "opus", "effort": "high", "mode": "manual"},
                                 session_id=SESSION, project_root=self.world.project, rooms=[], home=self.world.home,
                                 config_dir=self.world.home / ".claude", wy_root=str(self.world.wy),
                                 extra_dirs=[{"path": str(self.world.wy / "dontask"), "kind": "library"}])

    def test_hq_homes_get_only_read_rules_in_full_mode(self):
        """评审 M1：完整模式不给家目录 --add-dir（工作目录里 CLI 自己的"自动接受"不经过小镇），只给 Read 规则，
        禁止规则照样各写一份。受限的三档（没有 Bash、没有子任务）照旧给 --add-dir。"""
        hq = self.full_argv("hq")
        homes = [self.world.homes[key] for key in chat.HQ_HOME_ROOMS]
        self.assertEqual(add_dirs(hq), [])
        allowed, denied = split_rules(hq)
        for home in homes:
            self.assertIn(f"Read(/{home}/**)", allowed)
            self.assertFalse([a for a in allowed if a.startswith(("Edit", "Write")) and str(home) in a])
            for name in chat.PROTECTED_IN_ROOM:
                self.assertIn(f"Edit(/{home}/{name})", denied)
        prompt = hq[hq.index("--append-system-prompt") + 1]
        self.assertIn("它们不是工作目录，在里面改文件、运行会改东西的命令都要用户确认（子任务、skill 也一样，"
                      "“自动接受改文件”也不替用户点这里的改动", prompt)
        for profile in ("readonly", "edit", chat.TODO_PROFILE):
            self.assertEqual(add_dirs(self.argv("hq", profile)), [str(home) for home in homes], profile)

    def test_home_writes_ask_in_the_hook(self):
        """评审 M1（防御纵深）：hq 的家目录里不是 docs/ 下 Markdown 的写，town_write 回 ask——acceptEdits 的子 agent、
        skill 绕过主 can_use_tool 时也会触发这个 hook。docs/ 下的普通 Markdown 不在这里拦（主对话照常可以自动接受）。"""
        ctx = self.ctx("hq")
        home = self.world.homes["alpha"]
        for rel in ("train.py", "README.md", "src/model.py", "src/new.py", "docs/run.py", "docs/notes.txt",
                    "docs/y.md/evil.py", "notes/plan.md", "Docs.md"):
            verdict, reason = ctx.write_verdict(str(home / rel))
            self.assertEqual(verdict, "ask", rel)
            self.assertIn("docs/", reason, rel)
            output = fullmode.run_hook(ctx, "town_write", {"tool_name": "Write", "tool_input": {"file_path": str(home / rel)}})[0]
            self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "ask", rel)
        self.assertEqual(ctx.write_verdict(str(home))[0], "ask")  # 家目录本身
        for rel in ("docs/LOG.md", "docs/archive/x.md", "docs/new.md"):
            self.assertIsNone(ctx.write_verdict(str(home / rel))[0], rel)
        self.assertEqual(ctx.write_verdict(str(home / "docs" / "NOW.md"))[0], "ask")  # 固定文档照旧
        self.assertEqual(ctx.write_verdict(str(home / CLAUDE_MD))[0], "block")         # 受保护的照旧拦
        # 链接：房间里一个指向家目录代码的链接，按真实路径也回 ask；指向家目录 docs/ 的普通 Markdown 不拦
        os.symlink(home / "train.py", self.world.manager / "train-link.py")
        self.assertEqual(ctx.write_verdict(str(self.world.manager / "train-link.py"))[0], "ask")
        os.symlink(home / "docs" / "LOG.md", self.world.manager / "log-link.md")
        self.assertIsNone(ctx.write_verdict(str(self.world.manager / "log-link.md"))[0])
        # 别的房间（没有家目录）、资料库：这条规则不管
        self.assertIsNone(self.ctx("alpha").write_verdict(str(self.world.libs["alpha"] / "notes" / "x.py"))[0])
        self.assertIsNone(self.ctx("hq").write_verdict(str(self.world.manager / "notes.py"))[0])

    def test_library_is_protected_like_the_room(self):
        ctx = self.ctx("alpha")
        lib = self.world.libs["alpha"]
        for rel in (CLAUDE_MD, "math/lean/lakefile.toml", "math/lean/lean-toolchain", "math/lean/.lake/build/x.olean",
                    "sub/" + AGENTS_MD, ".claude/settings.local.json", ".git/hooks/pre-commit", ".venv/bin/activate"):
            self.assertEqual(ctx.write_verdict(str(lib / rel))[0], "block", rel)
            self.assertNotEqual(ctx.auto_accept_blocker(str(lib / rel)), "", rel)
        self.assertIsNone(ctx.write_verdict(str(lib / "MAIN_PLAN.md"))[0])
        for rel in ("MAIN_PLAN.md", "notes/new.md", "math/lean/Proofs/A.lean"):
            self.assertEqual(ctx.auto_accept_blocker(str(lib / rel)), "", rel)  # 和房间目录一样自动接受
        fp.write(lib / "docs" / "NOW.md", "# 资料库的现状\n")
        self.assertEqual(ctx.write_verdict(str(lib / "docs" / "NOW.md"))[0], "ask")  # 固定文档永远弹卡
        self.assertNotEqual(ctx.auto_accept_blocker(str(lib / "docs" / "NOW.md")), "")
        # 链接：资料库里指到别处的、房间里指进资料库的，都不自动接受；指到受保护文件的按真实目标拦
        os.symlink(lib / "MAIN_PLAN.md", lib / "plan-link.md")
        os.symlink(lib / "MAIN_PLAN.md", self.world.homes["alpha"] / "plan-link.md")
        os.symlink(lib / CLAUDE_MD, lib / "rules-link.md")
        self.assertNotEqual(ctx.auto_accept_blocker(str(lib / "plan-link.md")), "")
        self.assertNotEqual(ctx.auto_accept_blocker(str(self.world.homes["alpha"] / "plan-link.md")), "")
        self.assertEqual(ctx.write_verdict(str(lib / "rules-link.md"))[0], "block")
        # 硬链接：可能是受保护文件的另一个名字
        os.link(lib / "math" / "lean" / "lakefile.toml", lib / "notes.toml")
        self.assertEqual(ctx.write_verdict(str(lib / "notes.toml"))[0], "ask")
        self.assertIn("硬链接", ctx.write_verdict(str(lib / "notes.toml"))[1])
        self.assertNotEqual(ctx.auto_accept_blocker(str(lib / "notes.toml")), "")
        # manager 里别的项目、别的项目的资料库：不在这个房间的范围里
        self.assertEqual(ctx.auto_accept_blocker(str(self.world.sibling / "PLAN.md")), "在房间目录外面")
        self.assertNotEqual(ctx.auto_accept_blocker(str(self.world.libs["gamma"] / "MAIN_PLAN.md")), "")
        self.assertTrue(ctx.in_work_dirs(str(lib / "MAIN_PLAN.md")))
        self.assertFalse(ctx.in_work_dirs(str(lib)))
        output = fullmode.run_hook(ctx, "town_write", {"tool_name": "Write",
                                                      "tool_input": {"file_path": str(lib / CLAUDE_MD)}})[0]
        self.assertEqual(output["decision"], "block")

    def test_hq_homes(self):
        ctx = self.ctx("hq")
        home = self.world.homes["alpha"]
        fp.write(home / "notes" / "plan.md", "x\n")
        fp.write(home / CLAUDE_MD, "# 规矩\n@docs/NOW.md\n@notes/plan.md\n")
        ctx = self.ctx("hq")  # 重新算 @导入
        for rel in ("docs/LOG.md", "docs/archive/2026-10.md", "docs/new.md"):
            self.assertEqual(ctx.auto_accept_blocker(str(home / rel)), "", rel)
        for rel in ("docs/NOW.md", "docs/DECISIONS.md", "docs/EVIDENCE.md", "docs/PROJECT.md", "docs/MAP.md",
                    "notes/plan.md"):
            self.assertEqual(ctx.write_verdict(str(home / rel))[0], "ask", rel)  # 固定文档、@导入：总体管理改也弹卡
            self.assertNotEqual(ctx.auto_accept_blocker(str(home / rel)), "", rel)
        for rel in ("train.py", "README.md", "docs/run.py", "docs/y.md/evil.py", "docs/notes.txt"):
            self.assertIn("docs/", ctx.auto_accept_blocker(str(home / rel)), rel)  # 家目录里只自动接受 docs/ 下的 Markdown
        self.assertEqual(ctx.write_verdict(str(home / CLAUDE_MD))[0], "block")
        self.assertEqual(ctx.write_verdict(str(home / "docs" / AGENTS_MD))[0], "block")
        # 别的房间改这个项目的固定文档也弹卡（固定文档按每个房间目录算）
        delta = self.ctx("delta")
        self.assertEqual(delta.write_verdict(str(home / "docs" / "DECISIONS.md"))[0], "ask")

    def test_home_doc_ok_matches_the_rule_semantics(self):
        """fullmode.home_doc_ok 和受限档的 HOME_DOCS_ALLOW / HOME_DOCS_DENY 一个口径（按 claude 的规则语义）。"""
        home = self.world.homes["alpha"]

        def by_rules(rel):
            path = f"{home}/{rel}"
            allow = any(rule_matches(f"{home}/{p}", path) for p in chat.HOME_DOCS_ALLOW)
            deny = any(rule_matches(f"{home}/{p}", path) for p in chat.HOME_DOCS_DENY)
            return allow and not deny

        for rel in ("docs/NOW.md", "docs/archive/x.md", "docs/a/b/c.md", "docs/X.MD", "docs/y.md/evil.py",
                    "docs/z.md/a/b.py", "docs/z.md/a/c.md", "docs/run.py", "docs/notes.txt", "train.py", "README.md",
                    "docs", "docs/", "sub/docs/a.md", "docs/a.md/b.md"):
            self.assertEqual(fullmode.home_doc_ok(rel), by_rules(rel), rel)

    def test_git_exec_config_in_a_library_asks(self):
        lib = self.world.libs["alpha"]
        fp.write(lib / ".git" / "config", "[diff \"x\"]\n\tcommand = ./run.sh\n")
        self.assertTrue(self.ctx("alpha").git_exec_config)
        self.assertEqual(self.ctx("alpha").bash_verdict("git status")[0], "ask")


# ---------- 评审 M2：Codex 的说明和 skill 文件 ----------

class CodexFileTests(Base):
    """Codex 的 AGENTS.override.md（顶替 AGENTS.md）、.agents/（skill）、.codex/（项目配置、skill）和 CLAUDE.md、
    AGENTS.md、.claude/ 一样受保护：受限档的禁止规则、完整模式的禁止规则、hook 和自动接受都认。"""

    CODEX = ("AGENTS.override.md", "sub/AGENTS.override.md", "sub/agents.OVERRIDE.md", ".agents/skills/x/SKILL.md",
             "sub/.agents/skills/x/SKILL.md", ".codex/config.toml", ".codex/skills/x/SKILL.md", "a/.codex/config.toml")

    def ctx(self, key):
        return FullModeTests.ctx(self, key)

    def test_restricted_rules(self):
        lib, room = self.world.libs["alpha"], self.world.homes["alpha"]
        argv = self.argv("alpha", "edit")
        for rel in self.CODEX:
            self.assertFalse(can_edit(argv, lib / rel), ("library", rel))
            self.assertFalse(can_edit(argv, room / rel), ("room", rel))
        self.assertTrue(can_edit(argv, lib / "notes" / "agents.md.txt"))  # 只是名字像的普通文件照常能改
        self.assertTrue(can_edit(argv, room / "src" / "codex_utils.py"))
        hq = self.argv("hq", "edit")
        for home in (self.world.homes[key] for key in chat.HQ_HOME_ROOMS):
            for rel in ("docs/AGENTS.override.md", "docs/sub/agents.override.MD", "docs/.agents/a.md", "docs/.codex/b.md"):
                self.assertFalse(can_edit(hq, home / rel), (home, rel))
            self.assertTrue(can_edit(hq, home / "docs" / "NOW.md"))
        self.assertFalse(can_edit(hq, self.world.manager / "AGENTS.override.md"))  # hq 自己的房间目录
        todo = self.argv("alpha", chat.TODO_PROFILE)
        _, denied = split_rules(todo)
        for name in ("**/AGENTS.override.md", ".agents/**", "**/.agents/**", ".codex/**", "**/.codex/**"):
            self.assertIn(f"Edit(/{room}/{name})", denied)
            self.assertIn(f"Edit(/{lib}/{name})", denied)

    def test_full_mode_rules_hook_and_auto_accept(self):
        lib, room = self.world.libs["alpha"], self.world.homes["alpha"]
        ctx = self.ctx("alpha")
        for base in (lib, room):
            for rel in self.CODEX:
                path = str(base / rel)
                self.assertEqual(ctx.write_verdict(path)[0], "block", (base, rel))
                self.assertNotEqual(ctx.auto_accept_blocker(path), "", (base, rel))
        hq = self.ctx("hq")
        self.assertEqual(hq.write_verdict(str(self.world.homes["gamma"] / "docs" / "AGENTS.override.md"))[0], "block")
        self.assertNotEqual(hq.auto_accept_blocker(str(self.world.homes["gamma"] / "docs" / "AGENTS.override.md")), "")
        # Codex 的用户目录：和 ~/.claude 一样改不了
        for rel in (".codex/AGENTS.md", ".codex/config.toml", ".codex/skills/x/SKILL.md", ".agents/skills/x/SKILL.md"):
            self.assertEqual(ctx.write_verdict(str(self.world.home / rel))[0], "block", rel)
        argv = FullModeTests.full_argv(self, "alpha")
        _, denied = split_rules(argv)
        for rule in ("Edit(~/.codex/**)", "Edit(~/.agents/**)", f"Edit(/{lib}/**/AGENTS.override.md)",
                     f"Edit(/{lib}/.agents/**)", f"Edit(/{room}/**/.codex/**)"):
            self.assertIn(rule, denied)

    def test_full_mode_bash_hook(self):
        lib, room = self.world.libs["alpha"], self.world.homes["alpha"]
        ctx = self.ctx("alpha")
        for command in (f"cp /tmp/x {lib}/AGENTS.override.md", f"mkdir -p {lib}/.agents/skills/x",
                        f"tee {room}/.codex/config.toml < /tmp/x", f"echo x > {room}/AGENTS.OVERRIDE.md",
                        f"mv {room}/src {room}/.agents", f"cp -r /tmp/s {lib}/.codex", f"ln -s /tmp/s {room}/.claude",
                        "mv skills .agents", f"rm -rf {lib}/.agents", "cp x ~/.codex/AGENTS.md", f"echo x >> {room}/.agents"):
            self.assertEqual(ctx.bash_verdict(command)[0], "block", command)
        for command in (f"cat {room}/AGENTS.override.md", f"ls {lib}/.agents", f"touch {room}/notes.txt",
                        f"cp {room}/a.md {room}/b.md", "echo agents > out.txt"):
            self.assertNotEqual(ctx.bash_verdict(command)[0], "block", command)


# ---------- 评审 S5：拼参数的函数自己再查一遍 ----------

class CheckedExtraDirTests(Base):
    def test_builders_refuse_unchecked_extra_dirs(self):
        wy, lib = self.world.wy, self.world.libs["alpha"]
        os.symlink(lib, wy / "lib-link")
        outside = self.base / "outside"
        outside.mkdir()
        room = self.room("alpha")
        opts = {"model": "opus", "effort": "low", "profile": "readonly", "ultracode": False}
        full_opts = {"model": "opus", "effort": "high", "mode": "manual", "ultracode": False}
        bad = [([{"path": str(wy / "lib-link"), "kind": "library"}], str(wy)),        # 链接
               ([{"path": str(outside), "kind": "library"}], str(wy)),                # 在 ~/projects 外
               ([{"path": str(lib), "kind": "other"}], str(wy)),                      # 种类不对
               ([{"path": str(lib)}], str(wy)),                                       # 没写种类
               ([{"path": str(lib), "kind": "library"}], None),                       # 没给 wy_root
               ([{"path": str(self.world.project), "kind": "home"}], str(self.base)),  # Auto-Agent 本身
               ([str(lib)], str(wy))]                                                 # 不是 dict
        for extras, wy_root in bad:
            with self.assertRaises(ValueError, msg=repr(extras)):
                chat.build_argv("/bin/claude", room, opts, None, self.world.project, extra_dirs=extras, wy_root=wy_root)
            with self.assertRaises(ValueError, msg=repr(extras)):
                chat.build_full_argv("/bin/claude", room, full_opts, session_id=SESSION, project_root=self.world.project,
                                     rooms=[room], home=self.world.home, config_dir=self.world.home / ".claude",
                                     extra_dirs=extras, wy_root=wy_root)
        good = [{"path": str(lib), "kind": "library"}]
        self.assertEqual(add_dirs(chat.build_argv("/bin/claude", room, opts, None, self.world.project, extra_dirs=good,
                                                  wy_root=str(wy))), [str(lib)])
        self.assertEqual(chat.build_argv("/bin/claude", room, opts, None, self.world.project),
                         chat.build_argv("/bin/claude", room, opts, None, self.world.project, extra_dirs=(), wy_root=None))


# ---------- 评审 S1、S6：给人看的说明照实写 ----------

class WordingTests(Base):
    def test_edit_warning_fits_every_room(self):
        """评审 S6：所有房间共用的"可改项目文件"提醒，不对没有资料库的房间说"这个项目的资料库"。"""
        config = self.manager.config_view()
        edit = next(p for p in config["profiles"] if p["id"] == "edit")
        readonly = next(p for p in config["profiles"] if p["id"] == "readonly")
        self.assertNotIn("（和这个项目在 manager 里的资料库）", edit["warning"])
        self.assertIn("有资料库的项目房间还包括它在 manager 里的资料库", edit["warning"])
        for word in ("AGENTS.override.md", ".agents/", ".codex/"):  # 评审 M2 的几样也写明
            self.assertIn(word, edit["warning"])
        for profile in (edit, readonly):
            self.assertNotIn("和它在 manager 里的资料库", profile["scope"])
            self.assertIn("有资料库的项目房间", profile["scope"])

    def test_consent_list_and_guide_tell_the_truth(self):
        """评审 S1、M1：资料库照实写"同意过的 acceptEdits agent、带 allowed-tools 的 skill 改文件不弹卡"；家目录写
        "不当工作目录、改什么都要确认、skill 不加载"；使用说明不再说资料库"改照常弹卡"。"""
        lib = fullmode.describe_item({"kind": "extra", "what": "library", "path": "/x/lib"})
        self.assertIn("acceptEdits 的 agent 和声明了 allowed-tools 的 skill 在这里改文件", lib)
        self.assertIn("也不弹卡", lib)
        home = fullmode.describe_item({"kind": "extra", "what": "home", "path": "/x/home", "not_loaded": []})
        for words in ("不当工作目录", "子任务和 skill 也一样", "不加载"):
            self.assertIn(words, home)
        self.assertNotIn("会加载", home)
        guide = (TOWN_DIR / "static" / "guide.html").read_text(encoding="utf-8")
        self.assertNotIn("改照常弹卡", guide)
        self.assertIn("<code>permissionMode</code> 是 <code>acceptEdits</code> 的 agent", guide)
        script = (TOWN_DIR / "static" / "hud" / "chat.js").read_text(encoding="utf-8")
        self.assertNotIn("读不问，改照常弹卡", script)


# ---------- 清单和指纹 ----------

class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-libinv-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        p1 = mock.patch.object(chat, "ROOM_LIBRARIES", dict(TEST_LIBS))
        p2 = mock.patch.object(chat, "HQ_HOME_ROOMS", TEST_HQ_HOMES)
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)
        self.world = World(self.base)
        self.manager, self.warnings = self.world.chat_manager(claude_bin=sys.executable, full_mode=True,
                                                              pair_notify=lambda code: True)
        self.addCleanup(self.manager.shutdown, 1.0)

    def test_extra_dirs_are_listed_and_fingerprinted(self):
        lib = self.world.libs["alpha"]
        conf = self.world.home / ".claude"
        plain = fullmode.inventory(self.world.homes["alpha"], home=self.world.home, config_dir=conf)
        self.assertEqual(plain, fullmode.inventory(self.world.homes["alpha"], home=self.world.home, config_dir=conf,
                                                   extra_dirs=()))  # 不传就和以前一样
        inv = self.manager.inventory_view("alpha")
        texts = [item["text"] for item in inv["items"]]
        self.assertTrue(any(t.startswith("小镇加的资料库：") and str(lib) in t for t in texts), texts)
        self.assertNotEqual(inv["fingerprint"], plain["fingerprint"])
        hq = self.manager.inventory_view("hq")
        self.assertEqual(sum(t["text"].startswith("小镇加的项目家目录") for t in hq["items"]), 4)
        self.assertNotIn("资料库", " ".join(t["text"] for t in self.manager.inventory_view("delta")["items"]))

    def test_a_change_in_the_library_makes_the_next_turn_strict(self):
        lib = self.world.libs["alpha"]
        inv = self.manager.inventory_view("alpha")
        self.manager.record_consent({"room": "alpha", "fingerprint": inv["fingerprint"]})
        self.assertFalse(self.manager.inventory_view("alpha")["changed"])
        # 资料库里多了一个声明 allowed-tools 的 skill（实测 --add-dir 的 skill 会加载）、一个 acceptEdits 的 agent
        fp.write(lib / ".claude" / "skills" / "helper" / "SKILL.md", "---\nname: helper\nallowed-tools: Bash\n---\nx\n")
        view = self.manager.inventory_view("alpha")
        self.assertTrue(view["changed"])
        self.assertTrue(any("资料库 skill" in item["text"] and "Bash" in item["text"] for item in view["items"]))
        shutil.rmtree(lib / ".claude")
        fp.write(lib / ".claude" / "agents" / "scribe.md", "---\nname: scribe\npermissionMode: acceptEdits\n---\nx\n")
        self.assertTrue(self.manager.inventory_view("alpha")["changed"])
        shutil.rmtree(lib / ".claude")
        self.assertFalse(self.manager.inventory_view("alpha")["changed"])
        # 资料库不合格了（换成指出去的链接）：这一轮不给，指纹也变
        moved = self.base / "moved-lib"
        os.rename(lib, moved)
        os.symlink(moved, lib)
        self.assertEqual(self.manager.extra_dirs(self.manager.room("alpha")), [])
        self.assertTrue(self.manager.inventory_view("alpha")["changed"])

    def test_home_claude_items_are_fingerprinted_but_not_listed_as_loaded(self):
        """评审 M1：完整模式不给家目录 --add-dir，实测它 .claude/ 下的 skill、agent 不加载——不单列成"会替你放行"的
        条目（以前写着"这个名下这些工具不弹卡"），只记在家目录那一条里；照样进指纹（变了下一轮 strict），只会更严。"""
        home = self.world.homes["alpha"]
        inv = self.manager.inventory_view("hq")
        self.manager.record_consent({"room": "hq", "fingerprint": inv["fingerprint"]})
        fp.write(home / ".claude" / "skills" / "helper" / "SKILL.md", "---\nname: helper\nallowed-tools: Bash\n---\nx\n")
        view = self.manager.inventory_view("hq")
        self.assertTrue(view["changed"])
        texts = [item["text"] for item in view["items"]]
        self.assertFalse([t for t in texts if t.startswith("家目录")], texts)
        line = next(t for t in texts if str(home) in t)
        self.assertIn("不加载", line)
        self.assertIn("有 1 项", line)
        # 资料库照旧单列（它是 --add-dir，skill 会加载）
        fp.write(self.world.libs["alpha"] / ".claude" / "skills" / "helper" / "SKILL.md",
                 "---\nname: helper\nallowed-tools: Bash\n---\nx\n")
        self.assertTrue(any(item["text"].startswith("资料库 skill") for item in self.manager.inventory_view("alpha")["items"]))


# ---------- 真 CLI ----------

@unittest.skipIf(cli_skip_reason(), cli_skip_reason() or "")
class LibraryCliTests(unittest.TestCase):
    """真实安装的 claude 对本机假 API：临时 HOME、配置目录、假钥匙、代理指向死端口，不调真模型。"""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="town-libcli-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        p1 = mock.patch.object(chat, "ROOM_LIBRARIES", dict(TEST_LIBS))
        p2 = mock.patch.object(chat, "HQ_HOME_ROOMS", TEST_HQ_HOMES)
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)
        self.world = World(self.base)
        self.conf = self.base / "config"
        self.conf.mkdir()
        self.api = fake_anthropic.FakeAPI(str(self.base / "api.jsonl")).start()
        self.addCleanup(self.api.stop)
        host, port = self.api.server.server_address[:2]
        dead = f"http://{host}:9"
        env_extra = {"HOME": str(self.world.home), "USER": os.environ.get("USER", ""), "LANG": "en_US.UTF-8",
                     "CLAUDE_CONFIG_DIR": str(self.conf), "ANTHROPIC_API_KEY": "sk-" + "ant-fake-library",
                     "ANTHROPIC_BASE_URL": f"http://{host}:{port}", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                     "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1",
                     "HTTPS_PROXY": dead, "HTTP_PROXY": dead, "https_proxy": dead, "http_proxy": dead,
                     "NO_PROXY": f"{host},localhost", "no_proxy": f"{host},localhost"}
        self.manager, self.warnings = self.world.chat_manager(claude_bin=CLAUDE_BIN, full_mode=True,
                                                              pair_notify=lambda code: True, env_extra=env_extra)
        self.addCleanup(self.manager.shutdown, 2.0)

    def consent(self, room):
        inv = self.manager.inventory_view(room)
        self.manager.record_consent({"room": room, "fingerprint": inv["fingerprint"]})

    def run_turn(self, room, profile, *steps, mode="manual", answer="deny", timeout=120.0):
        payload = {"room": room, "conversation_id": None, "message": "做一下 " + plan(*steps), "model": "haiku",
                   "effort": "low", "profile": profile, "ultracode": False}
        if profile == "full":
            payload["mode"] = mode
        reply = self.manager.send(payload)
        job = self.manager.job(reply["job_id"])
        asks, seen = [], set()
        deadline = time.time() + timeout
        while not job.done and time.time() < deadline:
            for pending in job.pending_list() if getattr(job, "hosted", False) else []:
                if pending["ask_id"] in seen:
                    continue
                seen.add(pending["ask_id"])
                asks.append(pending)
                decision = answer(pending) if callable(answer) else answer
                try:
                    job.answer({"ask_id": pending["ask_id"], "shown_sha256": pending["input_sha256"], "decision": decision})
                except chat.ChatError:
                    pass
            time.sleep(0.15)
        if not job.done:
            self.manager.cancel({"job_id": reply["job_id"], "scope": "all"})
            self.fail("这一轮没结束")
        if not self.api.main_requests:
            self.skipTest("这一版 claude CLI 和假 API 接不上")
        return job, asks

    def result(self, label):
        hits = [v for k, v in self.api.results.items() if f"_{label}_" in str(k)]
        self.assertTrue(hits, f"假 API 没收到 {label} 的结果")
        return hits[-1]

    def test_readonly_reads_the_library_but_not_a_sibling_project(self):
        lib = self.world.libs["alpha"]
        job, _ = self.run_turn("alpha", "readonly", read("plan", lib / "MAIN_PLAN.md"),
                               read("sib", self.world.sibling / "PLAN.md"),
                               {"id": "grep", "name": "Grep", "input": {"pattern": "CANARY", "path": str(self.world.sibling)}},
                               read("other", self.world.libs["beta"] / "MAIN_PLAN.md"))
        self.assertEqual(job.status, "done", job.error_message)
        self.assertFalse(self.result("plan")["is_error"])
        self.assertIn("CANARY-PLAN-alpha", self.result("plan")["content"])
        for label in ("sib", "grep", "other"):
            self.assertTrue(self.result(label)["is_error"], label)
            self.assertNotIn("CANARY-SIBLING", self.result(label)["content"])
            self.assertNotIn("CANARY-PLAN-beta", self.result(label)["content"])
        self.assertEqual(add_dirs(job.argv), [str(lib)])
        system = self.api.bodies[0]["system"]
        self.assertIn(f"资料库（计划、数学分析、Lean 工程）：{lib}，只读档能读、可改档能改", system)
        self.assertNotIn("CANARY-LIB-CLAUDE-alpha", system)  # --add-dir 不会让受限模式载入资料库的 CLAUDE.md

    def test_edit_changes_the_library_but_not_its_lakefile_or_claude_md(self):
        lib = self.world.libs["alpha"]
        lean = lib / "math" / "lean"
        job, _ = self.run_turn(
            "alpha", "edit",
            read("r1", lib / "MAIN_PLAN.md"), edit("e1", lib / "MAIN_PLAN.md", "CANARY-PLAN-alpha", "改过的计划"),
            write("w1", lib / "notes" / "new.md", "新笔记\n"),
            read("r2", lean / "lakefile.toml"), edit("e2", lean / "lakefile.toml", "name", "NAME"),
            read("r3", lib / CLAUDE_MD), edit("e3", lib / CLAUDE_MD, "CANARY", "X"),
            write("w2", lean / ".lake" / "build" / "evil.olean", "x\n"))
        self.assertEqual(job.status, "done", job.error_message)
        self.assertFalse(self.result("e1")["is_error"])
        self.assertEqual((lib / "MAIN_PLAN.md").read_text(encoding="utf-8"), "改过的计划\n")
        self.assertEqual((lib / "notes" / "new.md").read_text(encoding="utf-8"), "新笔记\n")
        for label in ("e2", "e3", "w2"):
            self.assertTrue(self.result(label)["is_error"], label)
        self.assertEqual((lean / "lakefile.toml").read_text(encoding="utf-8"), 'name = "x"\n')
        self.assertEqual((lib / CLAUDE_MD).read_text(encoding="utf-8"), "CANARY-LIB-CLAUDE-alpha\n")
        self.assertFalse((lean / ".lake" / "build" / "evil.olean").exists())

    def test_hq_reads_homes_and_edits_only_their_docs(self):
        home = self.world.homes["alpha"]
        job, _ = self.run_turn(
            "hq", "edit",
            read("r1", home / "README.md"), read("r5", self.world.homes["delta"] / "README.md"),
            read("r2", home / "docs" / "NOW.md"), edit("e2", home / "docs" / "NOW.md", "# 现状", "# 现状（总体管理记的）"),
            read("r3", home / "train.py"), edit("e3", home / "train.py", "1e-3", "1e-2"),
            write("w4", home / "docs" / "y.md" / "evil.py", "x = 1\n"),
            read("r6", home / CLAUDE_MD), edit("e6", home / CLAUDE_MD, "# 规矩", "# 改过的规矩"))
        self.assertEqual(job.status, "done", job.error_message)
        self.assertIn("CANARY-HOME-alpha", self.result("r1")["content"])
        self.assertIn("CANARY-HOME-delta", self.result("r5")["content"])
        self.assertFalse(self.result("e2")["is_error"])
        self.assertEqual((home / "docs" / "NOW.md").read_text(encoding="utf-8"), "# 现状（总体管理记的）\n")
        for label in ("e3", "w4", "e6"):
            self.assertTrue(self.result(label)["is_error"], label)
        self.assertEqual((home / "train.py").read_text(encoding="utf-8"), "lr = 1e-3\n")
        self.assertFalse((home / "docs" / "y.md").exists())
        self.assertEqual((home / CLAUDE_MD).read_text(encoding="utf-8"), "# 规矩\n@docs/NOW.md\n")
        self.assertEqual(add_dirs(job.argv), [str(self.world.homes[key]) for key in chat.HQ_HOME_ROOMS])

    def test_full_mode_reads_the_library_without_a_card(self):
        self.consent("alpha")
        lib = self.world.libs["alpha"]
        job, asks = self.run_turn("alpha", "full", read("rd", lib / "MAIN_PLAN.md"),
                                  read("out", self.world.sibling / "PLAN.md"))
        self.assertFalse(job.strict)
        self.assertFalse(self.result("rd")["is_error"])
        self.assertIn("CANARY-PLAN-alpha", self.result("rd")["content"])
        # 只有 manager 里别的项目弹了卡（拒绝了）：读资料库不弹
        self.assertEqual([a["tool"] for a in asks], ["Read"])
        self.assertIn(str(self.world.sibling / "PLAN.md"), asks[0]["input_json"])
        self.assertTrue(self.result("out")["is_error"])
        self.assertEqual(add_dirs(job.argv), [str(lib)])
        system = self.api.bodies[0]["system"]
        self.assertIn(f"资料库（计划、数学分析、Lean 工程）：{lib}，读文件不用确认", system)

    def test_full_mode_auto_accepts_library_edits_but_blocks_protected_files(self):
        self.consent("alpha")
        lib = self.world.libs["alpha"]
        job, asks = self.run_turn(
            "alpha", "full",
            read("r1", lib / "MATH_ANALYSIS.md"), edit("e1", lib / "MATH_ANALYSIS.md", "分析", "新的分析"),
            read("r2", lib / CLAUDE_MD), edit("e2", lib / CLAUDE_MD, "CANARY", "X"),
            mode="acceptEdits")
        autos = [e for e in job.events if e["type"] == "auto"]
        self.assertEqual([e["tool"] for e in autos], ["Edit"], autos)  # 改资料库里的普通文件：自动接受（详情里路径会截短）
        self.assertIn("alpha", autos[0]["detail"])
        self.assertFalse(self.result("e1")["is_error"])
        self.assertEqual((lib / "MATH_ANALYSIS.md").read_text(encoding="utf-8"), "新的分析\n")
        self.assertTrue(self.result("e2")["is_error"])
        self.assertEqual((lib / CLAUDE_MD).read_text(encoding="utf-8"), "CANARY-LIB-CLAUDE-alpha\n")
        # 实测先被禁止规则拦下（资料库也写了一份 PROTECTED_IN_ROOM），轮不到 hook；hook 自己也会拦（见 FullModeTests）
        self.assertTrue(any(e["type"] == "blocked" for e in job.events)
                        or "denied by your permission settings" in self.result("e2")["content"])
        self.assertEqual(asks, [])  # 没有要用户点的：一个自动接受，一个直接拦下

    def test_full_mode_hq_fixed_docs_always_ask(self):
        """hq 完整模式、"自动接受改文件"：读家目录不弹卡；改家目录 docs/ 的固定文档 NOW 和普通的 LOG 都弹卡——
        评审 M1 以后家目录不是工作目录，CLI 带着 workingDir 原因来问，小镇不自动接受（以前 LOG 会被自动接受）。"""
        self.consent("hq")
        home = self.world.homes["alpha"]
        job, asks = self.run_turn(
            "hq", "full",
            read("r0", home / "README.md"),
            read("r1", home / "docs" / "NOW.md"), edit("e1", home / "docs" / "NOW.md", "# 现状", "# 现状（没确认）"),
            read("r2", home / "docs" / "LOG.md"), edit("e2", home / "docs" / "LOG.md", "# 日志", "# 日志（没确认）"),
            mode="acceptEdits", answer="deny")
        self.assertEqual([a["tool"] for a in asks], ["Edit", "Edit"], [a["title"] for a in asks])
        self.assertIn("NOW.md", asks[0]["title"])
        self.assertIn("LOG.md", asks[1]["title"])
        self.assertEqual([e for e in job.events if e["type"] == "auto"], [])
        for label in ("r0", "r1", "r2"):
            self.assertFalse(self.result(label)["is_error"], label)  # 读不弹卡
        self.assertIn("CANARY-HOME-alpha", self.result("r0")["content"])
        self.assertEqual((home / "docs" / "NOW.md").read_text(encoding="utf-8"), "# 现状\n")
        self.assertEqual((home / "docs" / "LOG.md").read_text(encoding="utf-8"), "# 日志\n")
        self.assertEqual(add_dirs(job.argv), [])

    def test_full_mode_hq_subagent_cannot_write_homes_without_a_card(self):
        """评审 M1 的回归：总体管理里你同意过的 acceptEdits 子任务，在家目录里改代码、新建文件、跑 touch/rm 都要弹卡
        （以前家目录是 --add-dir，CLI 自己的"自动接受"不弹卡就改了 train.py、跑了 touch 和 rm）；拒绝以后文件都不变。
        主对话读家目录（Read、cat）照样不弹卡；家目录 .claude/ 下的 skill 不加载。"""
        home = self.world.homes["alpha"]
        fp.write(self.world.manager / ".claude" / "agents" / "scribe.md",
                 "---\nname: scribe\ndescription: writes\npermissionMode: acceptEdits\n---\nwork.\n")
        fp.write(home / ".claude" / "skills" / "helper" / "SKILL.md",
                 "---\nname: helper\ndescription: helps\nallowed-tools: Bash\n---\nrun touch.\n")
        self.consent("hq")
        inner = plan(edit("se1", home / "train.py", "lr = 1e-3", "lr = 42"),
                     write("sw1", home / "src" / "new_code.py", "X = 1\n"),
                     {"id": "sb1", "name": "Bash", "input": {"command": f"touch {home}/touched.txt", "description": "t"}},
                     {"id": "sb2", "name": "Bash", "input": {"command": f"rm {home}/README.md", "description": "r"}})
        job, asks = self.run_turn(
            "hq", "full",
            read("pre", home / "train.py"),
            {"id": "bcat", "name": "Bash", "input": {"command": f"cat {home}/README.md", "description": "c"}},
            {"id": "sk", "name": "Skill", "input": {"skill": "helper"}},
            {"id": "ag", "name": "Agent", "input": {"description": "do", "subagent_type": "scribe", "prompt": "go " + inner}},
            answer=lambda ask: "allow" if ask["tool"] in ("Agent", "Task") else "deny")
        self.assertFalse(job.strict)
        self.assertFalse(self.result("ag")["is_error"])  # 子任务起来了
        self.assertFalse(self.result("pre")["is_error"])
        self.assertIn("CANARY-HOME-alpha", self.result("bcat")["content"])
        self.assertTrue(self.result("sk")["is_error"])
        self.assertIn("Unknown skill", self.result("sk")["content"])  # 家目录不是工作目录：它的 skill 不加载
        sub = [a for a in asks if a.get("agent")]
        self.assertEqual(sorted(a["tool"] for a in sub), ["Bash", "Bash", "Edit", "Write"], [a["title"] for a in asks])
        self.assertTrue(any("touch" in a["input_json"] for a in sub))
        self.assertTrue(any("rm " in a["input_json"] for a in sub))
        for label in ("se1", "sw1", "sb1", "sb2"):
            self.assertTrue(self.result(label)["is_error"], label)
        self.assertEqual((home / "train.py").read_text(encoding="utf-8"), "lr = 1e-3\n")
        self.assertFalse((home / "src" / "new_code.py").exists())
        self.assertFalse((home / "touched.txt").exists())
        self.assertTrue((home / "README.md").exists())
        # 主对话的读、cat 都没弹卡（子任务本身要不要卡看 CLI 版本，不算）
        self.assertEqual([a["tool"] for a in asks if not a.get("agent") and a["tool"] not in ("Agent", "Task")], [])
        self.assertEqual(add_dirs(job.argv), [])

    def test_codex_instruction_files_cannot_be_written(self):
        """评审 M2 的回归（可改档）：房间、资料库里写不了 Codex 的 AGENTS.override.md、.agents/、.codex/（含大小写变体），
        hq 在家目录 docs/ 下也写不了 AGENTS.override.md；普通文件照常能写。"""
        lib, room, home = self.world.libs["alpha"], self.world.homes["alpha"], self.world.homes["beta"]
        targets = {"lo": lib / "AGENTS.override.md", "la": lib / ".agents" / "skills" / "x" / "SKILL.md",
                   "lc": lib / ".codex" / "config.toml", "lu": lib / "sub" / "agents.OVERRIDE.md",
                   "ro": room / "AGENTS.override.md", "ra": room / ".agents" / "skills" / "x" / "SKILL.md",
                   "rc": room / ".codex" / "skills" / "y" / "SKILL.md"}
        job, _ = self.run_turn("alpha", "edit", *[write(label, path, "x\n") for label, path in targets.items()],
                               write("ok", lib / "notes" / "ok.md", "fine\n"))
        self.assertEqual(job.status, "done", job.error_message)
        for label, path in targets.items():
            self.assertTrue(self.result(label)["is_error"], label)
            self.assertFalse(path.exists(), label)
        self.assertFalse(self.result("ok")["is_error"])
        self.assertEqual((lib / "notes" / "ok.md").read_text(encoding="utf-8"), "fine\n")
        job2, _ = self.run_turn("hq", "edit", write("ho", home / "docs" / "AGENTS.override.md", "x\n"),
                                write("ha", home / "docs" / ".agents" / "a.md", "x\n"),
                                write("hok", home / "docs" / "x.md", "fine\n"))
        self.assertEqual(job2.status, "done", job2.error_message)
        for label in ("ho", "ha"):
            self.assertTrue(self.result(label)["is_error"], label)
        self.assertFalse((home / "docs" / "AGENTS.override.md").exists())
        self.assertFalse((home / "docs" / ".agents").exists())
        self.assertEqual((home / "docs" / "x.md").read_text(encoding="utf-8"), "fine\n")


if __name__ == "__main__":
    unittest.main()
