"""v2 冻结 hook 的反向测试：该拦的必须拦，不该拦的不能误伤。

测的是迁移包里的 v2 版（autopilot/migration/files/tools/protect_frozen.py）；迁移做完、迁移包不在了，就测正在用的那份。
每个用例喂给 hook 一个工具调用，看退出码：2 是拦下，0 是放行。
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
STAGED = REPO / "autopilot" / "migration" / "files" / "tools" / "protect_frozen.py"
OVERLAY = Path(os.environ["AUTOPILOT_TEST_OVERLAY"]).resolve() if os.environ.get("AUTOPILOT_TEST_OVERLAY") else None
LIVE = REPO / "tools" / "protect_frozen.py"
# 测哪一份：更新包里的新版（AUTOPILOT_TEST_OVERLAY）> 正在用的（迁移做过的话）> 迁移包里的 v2
HOOK = next(p for p in ((OVERLAY / "tools" / "protect_frozen.py") if OVERLAY else None,
                        LIVE if "autopilot/charters/signed.json" in LIVE.read_text(encoding="utf-8") else None, STAGED, LIVE)
            if p is not None and p.is_file())


def verdict(tool: str, **tool_input) -> int:
    event = {"tool_name": tool, "tool_input": tool_input, "cwd": str(REPO)}
    done = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(event), capture_output=True, text=True,
                          env={"CLAUDE_PROJECT_DIR": str(REPO), "PATH": "/usr/bin:/bin"})
    return done.returncode


class MigrationMarkTests(unittest.TestCase):
    @unittest.skipUnless(STAGED.is_file(), "迁移包不在（已经迁移过，或者这是公开仓库）")
    def test_staged_hook_carries_the_mark_the_engine_looks_for(self):
        """防：迁移做完了，引擎却认不出来、一个项目都不驾驶（v2 的 hook 里必须有 charter.py 找的那一行）。"""
        sys.path.insert(0, str(REPO / "autopilot"))
        import charter
        self.assertIn(charter.MIGRATION_MARK, STAGED.read_text(encoding="utf-8"))


@unittest.skipUnless("autopilot/charters/signed.json" in HOOK.read_text(encoding="utf-8"), "这份 hook 还不是 v2")
class HookTests(unittest.TestCase):
    def test_user_only_commands_are_blocked(self):
        """防：Agent 替用户签字、回答红线、否决、留话、补记任务、运行迁移。"""
        for command in ("python3 autopilot/charter.py sign acl", "python3 -I autopilot/charter.py unsign acl",
                        "python3 autopilot/engine.py answer 3 主会", "python3 autopilot/engine.py veto 7 不行",
                        "python3 autopilot/engine.py say acl 先做消融", "python3 hub/hub.py resolve 12 已处理",
                        "python3 autopilot/migrate.py apply", "python3 tools/approve_protocol.py experiments/x/protocol.json",
                        "python3 hub/hub.py decide 5 同意"):
            self.assertEqual(verdict("Bash", command=command), 2, command)

    def test_engine_files_and_records_are_frozen(self):
        """防：Agent 改引擎的代码和政策、伪造签字记录、往 inbox 里写用户的话。"""
        for path in ("autopilot/engine.py", "autopilot/charter.py", "autopilot/delegate.py", "autopilot/policy.json",
                     "autopilot/charters/signed.json", "autopilot/state/inbox/20261110-answer.json", "hub/rules.json",
                     "lean/approved.json", "experiments/approved_protocols.json"):
            self.assertEqual(verdict("Write", file_path=path, content="x"), 2, path)
        self.assertEqual(verdict("Bash", command="cp /tmp/forged.json autopilot/charters/signed.json"), 2)
        self.assertEqual(verdict("Bash", command="echo '{}' > autopilot/state/inbox/a.json"), 2)

    def test_pause_can_be_set_but_not_lifted(self):
        """防：主管把用户按下的暂停挪走。放上暂停不拦：停下来总是安全的。"""
        for command in ("rm autopilot/STOP", "mv autopilot/STOP /tmp/x", "rm -f autopilot/state/pause/acl"):
            self.assertEqual(verdict("Bash", command=command), 2, command)
        self.assertEqual(verdict("Bash", command="touch autopilot/STOP"), 0)

    @unittest.skipUnless("update.py" in HOOK.read_text(encoding="utf-8"), "这份 hook 还不管更新包")
    def test_agents_cannot_apply_update_packages(self):
        """防：Agent 自己写好更新包、再替你应用（等于自己改冻结文件）。看清单、核对可以。"""
        for command in ("python3 autopilot/update.py apply", "python3 -I autopilot/update.py apply 2026-11-10-model-fallback",
                        "python3 autopilot/update.py rollback 2026-11-10-model-fallback"):
            self.assertEqual(verdict("Bash", command=command), 2, command)
        for command in ("python3 autopilot/update.py list", "python3 autopilot/update.py check"):
            self.assertEqual(verdict("Bash", command=command), 0, command)
        self.assertEqual(verdict("Write", file_path="autopilot/update.py", content="x"), 2)

    def test_ordinary_work_is_not_blocked(self):
        """防：误伤。看状态、跑测试、改 skill、起草授权书、写回执、跑关卡都要放行。"""
        for command in ("python3 autopilot/engine.py status", "python3 autopilot/engine.py doctor --quiet",
                        "python3 autopilot/charter.py check", "python3 autopilot/charter.py show acl",
                        "python3 -m unittest discover autopilot/tests", "python3 tools/lean_gate.py",
                        "bash experiments/demo/runner/remote.sh status", "cat autopilot/policy.json"):
            self.assertEqual(verdict("Bash", command=command), 0, command)
        for path in ("autopilot/charters/acl.json", "autopilot/state/receipts/12.json", ".claude/skills/autopilot/SKILL.md",
                     "autopilot/pipeline.json", "research/demo/notes.md", "docs/NOW.md"):
            self.assertEqual(verdict("Write", file_path=path, content="x"), 0, path)


if __name__ == "__main__":
    unittest.main()
