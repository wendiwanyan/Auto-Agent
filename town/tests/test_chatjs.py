"""页面 hud/chat.js 的纯函数单测，用 node 跑（它是 ES module，import 得到导出的纯函数）。
没装 node、设了 HUB_TEST_SKIP_NODE 时跳过。

运行：python3 -m unittest discover town/tests
"""

import os
import shutil
import subprocess
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
NODE = shutil.which("node")


def skip_reason():
    if os.environ.get("HUB_TEST_SKIP_NODE"):
        return "设了 HUB_TEST_SKIP_NODE"
    if NODE is None:
        return "没装 node"
    return None


@unittest.skipIf(skip_reason(), skip_reason() or "")
class ChatJsTests(unittest.TestCase):
    def run_mjs(self, name):
        proc = subprocess.run([NODE, str(TESTS_DIR / name)], capture_output=True, text=True, timeout=60,
                              cwd=str(TESTS_DIR.parent))
        return proc

    def test_ask_closed_label_reload_and_two_tab(self):
        """评审复核 REG-RELOAD-LABEL：刷新到一半重放时，本标签页答过的卡显示成 act（带出处），
        不写成"（在别的标签页答过了）"；真的两个标签页抢答才写那句。"""
        proc = self.run_mjs("chatjs_reload_label.mjs")
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("all ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
