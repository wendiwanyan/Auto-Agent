"""r1-lastgood-rules、r2-no-stuck-tasks、r3-timeout-process-group 三个补丁文件本身的测试。
只在临时目录里运行 patch，绝不在项目里运行。

防的失败方式：
- 补丁在现在的项目文件上按顺序（r1 → r2 → r3）打不上，或者打的时候有偏移、模糊匹配，留下 .orig、.rej
- 补丁改了 hub/hub.py 以外的文件、路径前缀不对，用户照 README 的命令（patch -p1 -N -V none）打不上
- 用户不小心把 README 的打补丁循环再跑一遍：补丁被撤掉、文件被改，或者报"打不上"而不是"已经打过"
  （后一个补丁紧贴着前一个补丁的第一处改动时就会这样：patch 只看第一处改动来认"已经打过"）
- r1、r2 顺序打反时打不上，或者结果和正常顺序不一样
- r3 改了 r2 加的代码，只能最后打：没先打 r1、r2 就打 r3 时，干跑必须报错、文件一点不动
  （不干跑直接打会改一半、留下 .rej，所以 README 先在临时副本上整套演练一遍）
- 打完的代码在 3.13 或这台 Mac 自带的 3.9 上编译不过
- 倒序撤回（-R）以后回不到原样
- 补丁里带了 IP 地址、用户名、本机路径或网页链接

项目里已经打上这些补丁以后，只和"打之前"有关的用例会跳过，其余照常检查。

运行：python3 -m unittest discover tests/hub
"""

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hubsandbox import HUB_REL, PATCH_DIR, PROJECT, PY39, RULES_REL, SERIES  # noqa: E402

NAMES = [name for name, _ in SERIES]


@unittest.skipUnless(all((PATCH_DIR / f"{name}.patch").is_file() for name in NAMES), "历史补丁文件未包含在开源仓库中")
class PatchSeriesTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="hub-patch-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.tree = self.dir / "tree"
        for rel in (HUB_REL, RULES_REL):
            (self.tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(PROJECT / rel, self.tree / rel)
        self.original = self.hub_bytes()
        self.already = [name for name, marker in SERIES if marker in self.original.decode("utf-8")]

    def hub_bytes(self) -> bytes:
        return (self.tree / HUB_REL).read_bytes()

    def patch(self, name, *flags):
        with open(PATCH_DIR / f"{name}.patch", "rb") as fh:
            r = subprocess.run(["patch", "-p1", *flags], cwd=self.tree, stdin=fh, capture_output=True, text=True,
                               timeout=60)
        return r.returncode, (r.stdout + r.stderr).strip()

    def apply_missing(self):
        for name in NAMES:
            if name not in self.already:
                self.assertEqual(self.patch(name, "-N", "-V", "none")[0], 0, name)

    def require_unapplied(self):
        if self.already:
            self.skipTest(f"项目里已经打上了 {', '.join(self.already)}，这个用例只在打之前有意义")

    def leftovers(self):
        return sorted(str(p.relative_to(self.tree)) for p in self.tree.rglob("*") if p.suffix in (".orig", ".rej"))

    def assert_compiles(self):
        path = self.tree / HUB_REL
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
        if Path(PY39).exists():
            r = subprocess.run([PY39, "-I", "-m", "py_compile", str(path)], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_patch_files_only_touch_hub_py(self):
        for name in NAMES:
            text = (PATCH_DIR / f"{name}.patch").read_text(encoding="utf-8")
            headers = [line for line in text.splitlines() if line.startswith(("--- ", "+++ "))]
            self.assertEqual(headers, ["--- a/hub/hub.py", "+++ b/hub/hub.py"], name)
            self.assertIsNone(re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|/Users/|claude\.ai|\w@\w+\.\w", text), name)

    def test_apply_in_order_is_clean(self):
        self.require_unapplied()
        for name in NAMES:
            code, out = self.patch(name, "--verbose", "--dry-run", "-N", "-V", "none")
            self.assertEqual(code, 0, out)
            for word in ("fuzz", "offset", "failed", "rej", "reversed"):
                self.assertNotIn(word, out.lower(), f"{name}：{out}")
            before = self.hub_bytes()
            self.assertEqual(self.patch(name, "-N", "-V", "none"), (0, "patching file 'hub/hub.py'"))
            self.assertNotEqual(self.hub_bytes(), before)
        self.assertEqual(self.leftovers(), [])
        self.assert_compiles()

    def test_r1_r2_either_order_then_r3(self):
        self.require_unapplied()
        for name in NAMES:
            self.assertEqual(self.patch(name, "-N", "-V", "none")[0], 0)
        in_order = self.hub_bytes()
        (self.tree / HUB_REL).write_bytes(self.original)
        for name in ["r2-no-stuck-tasks", "r1-lastgood-rules", "r3-timeout-process-group"]:
            code, out = self.patch(name, "-N", "-V", "none")
            self.assertEqual(code, 0, out)
        self.assertEqual(self.hub_bytes(), in_order)
        self.assertEqual(self.leftovers(), [])

    def test_r3_refuses_to_go_before_r1_and_r2(self):
        """只打了 r1、或者一个都没打时，r3 的干跑必须报错、什么都不改：README 的演练循环在这里停下。"""
        self.require_unapplied()
        for before in ([], ["r1-lastgood-rules"]):
            (self.tree / HUB_REL).write_bytes(self.original)
            for name in before:
                self.assertEqual(self.patch(name, "-N", "-V", "none")[0], 0)
            snapshot = self.hub_bytes()
            code, out = self.patch("r3-timeout-process-group", "--dry-run", "-N", "-V", "none")
            self.assertNotEqual(code, 0, out)
            self.assertIn("hunks failed", out)
            self.assertEqual(self.hub_bytes(), snapshot)
            self.assertEqual(self.leftovers(), [])

    def test_running_the_readme_loop_again_changes_nothing(self):
        self.apply_missing()
        before = self.hub_bytes()
        for name in NAMES:
            code, out = self.patch(name, "-N", "-V", "none", "--dry-run")
            self.assertNotEqual(code, 0, out)  # README 的循环在这里 break
            self.assertIn("Ignoring previously applied", out, name)
            self.assertNotIn("failed", out, name)
            self.assertEqual(self.hub_bytes(), before)
        self.assertEqual(self.leftovers(), [])
        self.assert_compiles()

    def test_reverse_in_reverse_order(self):
        self.apply_missing()
        for name in reversed(NAMES):
            code, out = self.patch(name, "-R", "-N", "-V", "none")
            self.assertEqual(code, 0, out)
        text = self.hub_bytes().decode("utf-8")
        for name, marker in SERIES:
            self.assertNotIn(marker, text, name)
        if not self.already:
            self.assertEqual(self.hub_bytes(), self.original)
        self.assertEqual(self.leftovers(), [])
        self.assert_compiles()


if __name__ == "__main__":
    unittest.main()
