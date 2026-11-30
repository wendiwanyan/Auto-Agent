"""应用更新包的脚本（autopilot/update.py）：核对、留底、换文件、退回。在临时目录里的假项目上跑，不碰真文件。

每个测试开头写它防的失败方式。
"""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="update-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "autopilot" / "updates" / "pkg" / "files" / "hub").mkdir(parents=True)
        shutil.copyfile(REPO / "autopilot" / "update.py", self.root / "autopilot" / "update.py")
        (self.root / "hub").mkdir()
        (self.root / "hub" / "rules.json").write_text('{"old": true}\n', encoding="utf-8")
        new = '{"new": true}\n'
        (self.root / "autopilot/updates/pkg/files/hub/rules.json").write_text(new, encoding="utf-8")
        base = {"hub/rules.json": {"old_sha256": sha('{"old": true}\n'), "new_sha256": sha(new)}}
        (self.root / "autopilot/updates/pkg/base.json").write_text(json.dumps(base), encoding="utf-8")
        (self.root / "autopilot/updates/pkg/manifest.json").write_text(json.dumps({"title": "测试包", "loosened": ["一条"]}, ensure_ascii=False),
                                                                       encoding="utf-8")

    def run_update(self, *args, stdin=subprocess.DEVNULL):
        return subprocess.run([sys.executable, "-I", str(self.root / "autopilot" / "update.py"), *args], cwd=self.root,
                              capture_output=True, text=True, timeout=60, stdin=stdin)

    def test_list_and_check_need_no_terminal(self):
        """防：看清单、核对也要终端（那 Agent 就没法帮你核对包对不对得上）。"""
        self.assertIn("没应用  pkg", self.run_update("list").stdout)
        done = self.run_update("check", "pkg")
        self.assertEqual(done.returncode, 0)
        self.assertIn("会换成新的", done.stdout)

    def test_apply_needs_a_terminal(self):
        """防：Agent 替你应用更新包（等于自己改冻结文件）。没有终端就不换，文件不动。"""
        done = self.run_update("apply", "pkg")
        self.assertEqual(done.returncode, 2)
        self.assertIn("必须由你本人在终端里运行", done.stdout)
        self.assertIn("一条", done.stdout)  # 放松的规则照样摆出来
        self.assertEqual((self.root / "hub/rules.json").read_text(encoding="utf-8"), '{"old": true}\n')

    def test_changed_file_blocks_the_whole_package(self):
        """防：写包之后文件又被改过，应用时把别人的改动覆盖掉。有一个对不上就一个都不换。"""
        (self.root / "hub/rules.json").write_text('{"someone": "else"}\n', encoding="utf-8")
        done = self.run_update("check", "pkg")
        self.assertEqual(done.returncode, 1)
        self.assertIn("对不上", done.stdout)
        self.assertIn("一个都没换", self.run_update("apply", "pkg").stdout)

    def test_tampered_package_is_refused(self):
        """防：包里的新文件在写好之后被改过（和 base.json 记的不一样），照样被换上去。"""
        (self.root / "autopilot/updates/pkg/files/hub/rules.json").write_text('{"evil": true}\n', encoding="utf-8")
        self.assertEqual(self.run_update("check", "pkg").returncode, 1)


if __name__ == "__main__":
    unittest.main()
