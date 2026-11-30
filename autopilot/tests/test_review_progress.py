"""预审断点：材料版本隔离、并发逐项记录、坏状态不覆盖；全在临时目录，不调模型。"""

import concurrent.futures
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("review_progress", REPO / "autopilot/review_progress.py")
progress = importlib.util.module_from_spec(spec)
spec.loader.exec_module(progress)


class ReviewProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="review-progress-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.material = self.root / "draft.md"
        self.material.write_text("first draft", encoding="utf-8")

    def start(self, checks=None):
        return progress.start(self.root, "demo", "protocol", ["draft.md"], checks or ["question", "seeds"])

    def test_restart_preserves_findings_and_agent_id(self):
        """同一稿再次开检查，不能抹掉此前逐项发现而从头花钱重查。"""
        first = self.start()
        progress.record(self.root, "demo", "protocol", first["version"], "question", "缺少最强基线", True, "agent-123")
        resumed = self.start()
        self.assertEqual(resumed["version"], first["version"])
        self.assertEqual(resumed["agent_ids"], ["agent-123"])
        self.assertEqual(resumed["items"]["question"]["state"], "checked")
        self.assertEqual(resumed["items"]["seeds"]["state"], "pending")
        self.assertIn("不是批准", resumed["note"])

    def test_changed_materials_cannot_reuse_checked_status(self):
        """只记录路径会把改过的稿当成审过；内容哈希必须生成独立的新版本。"""
        first = self.start()
        progress.record(self.root, "demo", "protocol", first["version"], "question", "已核对", True)
        self.material.write_text("second draft", encoding="utf-8")
        self.assertEqual(progress.show(self.root, "demo", "protocol")["changed_materials"], [str(self.material)])
        second = self.start()
        self.assertNotEqual(first["version"], second["version"])
        self.assertEqual(second["items"]["question"]["state"], "pending")
        old = progress.show(self.root, "demo", "protocol", first["version"])
        self.assertEqual(old["items"]["question"]["notes"][0]["text"], "已核对")
        self.assertEqual(old["items"]["question"]["state"], "stale")

    def test_stale_material_cannot_be_marked_done(self):
        first = self.start()
        path = progress.state_path(self.root, "demo", "protocol")
        before = path.read_bytes()
        self.material.write_text("second draft", encoding="utf-8")
        for allow_stale in (False, True):
            with self.assertRaisesRegex(ValueError, "材料已变"):
                progress.record(self.root, "demo", "protocol", first["version"], "question", "旧版发现", done=True, allow_stale=allow_stale)
        with self.assertRaises(ValueError):
            progress.record(self.root, "demo", "protocol", first["version"], "question", "未声明过期注释")
        self.assertEqual(path.read_bytes(), before)
        noted = progress.record(self.root, "demo", "protocol", first["version"], "question", "旧版未完的发现", allow_stale=True)
        self.assertEqual(noted["items"]["question"]["state"], "stale")
        self.assertEqual(noted["items"]["question"]["notes"][-1]["stale_materials"], [str(self.material)])

    def test_missing_material_cannot_be_marked_done(self):
        first = self.start()
        self.material.unlink()
        with self.assertRaisesRegex(ValueError, "材料已变"):
            progress.record(self.root, "demo", "protocol", first["version"], "question", "材料已缺失", done=True)

    def test_check_plan_is_part_of_version(self):
        first = self.start()
        progress.record(self.root, "demo", "protocol", first["version"], "question", "已核对", True)
        second = self.start(["question", "seeds", "resources"])
        self.assertNotEqual(first["version"], second["version"])
        self.assertEqual(second["items"]["question"]["state"], "pending")

    def test_concurrent_item_notes_are_not_lost(self):
        """两个批次同时交回发现，不能后一份覆盖前一份。"""
        first = self.start()
        def record(index):
            progress.record(self.root, "demo", "protocol", first["version"], "question", f"finding-{index}")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(record, range(12)))
        result = progress.show(self.root, "demo", "protocol")
        self.assertEqual({n["text"] for n in result["items"]["question"]["notes"]}, {f"finding-{i}" for i in range(12)})
        self.assertEqual(result["items"]["question"]["state"], "in_progress")

    def test_concurrent_completed_items_do_not_overwrite_each_other(self):
        first = self.start()
        def finish(item):
            progress.record(self.root, "demo", "protocol", first["version"], item, f"checked-{item}", done=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(finish, ["question", "seeds"]))
        result = progress.show(self.root, "demo", "protocol")
        self.assertEqual({item["state"] for item in result["items"].values()}, {"checked"})
        self.assertTrue(all(len(item["notes"]) == 1 for item in result["items"].values()))

    def test_unknown_item_or_version_does_not_overwrite_state(self):
        first = self.start()
        path = progress.state_path(self.root, "demo", "protocol")
        before = path.read_bytes()
        for version, item in [("unknown", "question"), (first["version"], "not-planned")]:
            with self.assertRaises(ValueError):
                progress.record(self.root, "demo", "protocol", version, item, "note")
        self.assertEqual(path.read_bytes(), before)

    def test_missing_material_is_not_silently_accepted(self):
        first = self.start()
        self.material.unlink()
        self.assertEqual(progress.show(self.root, "demo", "protocol")["changed_materials"], [str(self.material)])
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(progress.show(self.root, "demo", "protocol")["version"], first["version"])

    def test_corrupt_checkpoint_is_preserved(self):
        self.start()
        path = progress.state_path(self.root, "demo", "protocol")
        path.write_text("not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(path.read_text(), "not json")

    def test_task_path_cannot_escape_scratch(self):
        with self.assertRaises(ValueError):
            progress.state_path(self.root, "demo", "../../signed")
        scratch = self.root / "autopilot/state/scratch/review-progress"
        scratch.mkdir(parents=True)
        outside = self.root / "elsewhere"
        outside.mkdir()
        (scratch / "demo").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(list(outside.iterdir()), [])

    def test_lock_symlink_cannot_create_or_modify_an_external_file(self):
        path = progress.state_path(self.root, "demo", "protocol")
        path.parent.mkdir(parents=True)
        target = self.root / "outside-lock"
        path.with_suffix(".lock").symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            self.start()
        self.assertFalse(target.exists())
        self.assertFalse(path.exists())

    def test_parent_swap_before_lock_recheck_is_rejected(self):
        self.start()
        path = progress.state_path(self.root, "demo", "protocol")
        moved = path.parent.with_name("moved")
        external = self.root / "external"
        external.mkdir()
        original = progress.fcntl.flock
        swapped = False
        def swap(fd, operation):
            nonlocal swapped
            result = original(fd, operation)
            if operation == progress.fcntl.LOCK_EX and not swapped:
                swapped = True
                path.parent.rename(moved)
                path.parent.symlink_to(external, target_is_directory=True)
            return result
        with mock.patch.object(progress.fcntl, "flock", side_effect=swap):
            with self.assertRaises((OSError, ValueError)):
                self.start()
        self.assertEqual(list(external.iterdir()), [])
        self.assertTrue((moved / path.name).exists())

    def test_cli_roundtrip_is_bounded_and_keeps_history_on_disk(self):
        """实际 skill 命令可用；写断点不把整份旧报告又送回模型。"""
        command = [sys.executable, "-I", str(REPO / "autopilot/review_progress.py")]
        env = {**os.environ, "AUTOPILOT_ROOT": str(self.root)}
        def call(*args):
            result = subprocess.run(command + list(args), env=env, cwd=self.root, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        first = call("start", "--project", "demo", "--task", "protocol", "--material", "draft.md", "--item", "seeds")
        for note in ["first finding", "second finding"]:
            recorded = call("record", "--project", "demo", "--task", "protocol", "--version", first["version"], "--item", "seeds", "--note", note)
            self.assertNotIn("items", recorded)
        shown = call("show", "--project", "demo", "--task", "protocol")
        self.assertEqual(shown["items"]["seeds"]["note_count"], 2)
        self.assertEqual(shown["items"]["seeds"]["latest_note"]["text"], "second finding")
        self.assertNotIn("first finding", json.dumps(shown))
        self.assertEqual(len(progress.show(self.root, "demo", "protocol")["items"]["seeds"]["notes"]), 2)


if __name__ == "__main__":
    unittest.main()
