"""上下文清理（portfolio/bin/janitor.py）：硬规则、可达性、只有卡片同意才动手，以及和真中台走一遍。

每个测试在临时目录里搭一个假项目和一份脚本的副本，HOME 也指到临时目录，碰不到真实项目。
JANITOR_SRC 可以指到还没打补丁的副本（放 janitor.py 和 janitor.json 的目录）。
"""

import json
import os
import pty
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("JANITOR_SRC", REPO / "portfolio" / "bin"))
RULES_SRC = Path(os.environ.get("JANITOR_RULES", REPO / "hub" / "rules.json"))
OLD = time.time() - 30 * 86400


def write(root: Path, rel: str, text: str = "x\n", old: bool = True) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if old:
        os.utime(path, (OLD, OLD))
    return path


@unittest.skipUnless((SRC / "janitor.py").is_file(), "janitor 补丁还没打")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="janitor-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.aa = self.tmp / "aa"
        (self.aa / "portfolio" / "bin").mkdir(parents=True)
        shutil.copy(SRC / "janitor.py", self.aa / "portfolio" / "bin" / "janitor.py")
        self.proj = self.tmp / "proj"
        self.proj.mkdir()
        write(self.proj, "CLAUDE.md", "现役文档见 current_plan.md 和 code/main_tool.py\n")
        write(self.proj, "docs/NOW.md", "现状\n")
        write(self.proj, "docs/MAP.md", "# 位置\n最后更新：2026-01-01 00:00 PST · 会话 x\n\n## 迁移记录（旧路径 → 新路径 → 日期 → 原因）\n- 旧 → 新\n\n## 其他\n- y\n")
        write(self.proj, "docs/LOG.md", "# 日志\n<!-- 新记录加在这一行下面 -->\n")
        write(self.proj, "current_plan.md", "现役计划\n")
        write(self.proj, "code/main_tool.py", "print('still_used_data.json')\n")
        write(self.proj, "still_used_data.json", "{}\n")
        (self.aa / "portfolio" / "bin" / "janitor.json").write_text(json.dumps({
            "attic": str(self.tmp / "attic"), "window_days": 14, "quiet_days": 7, "max_candidates": 150, "max_items": 40,
            "fold_at": 8, "hash_limit_bytes": 1 << 27, "protect_paths": ["docs", ".claude", ".git", "CLAUDE.md", "AGENTS.md"],
            "protect_segments": ["runs", "results"], "protect_suffixes": [".ckpt", ".pt"], "zone_names": ["node_modules"],
            "shared_logs": [".codex/sessions/**/*.jsonl"],
            "projects": {"demo": {"root": str(self.proj), "transcript_dirs": ["-proj"], "protect_paths": ["keepme"], "external_refs": []}},
        }, ensure_ascii=False), encoding="utf-8")
        self.env = {**os.environ, "HOME": str(self.home), "HUB_STATE_DIR": str(self.aa / "hub" / "state"), "HUB_NO_MACOS": "1",
                    "HUB_INBOX": str(self.aa / "inbox"), "HUB_SECRETS": str(self.aa / "no-secrets.json"), "HUB_RULES": str(self.aa / "hub" / "rules.json")}

    def run_tool(self, *args):
        return subprocess.run([sys.executable, "-I", str(self.aa / "portfolio" / "bin" / "janitor.py"), *args], cwd=self.aa, env=self.env, capture_output=True, text=True)

    def scan(self) -> dict:
        result = self.run_tool("scan", "--project", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = next((self.aa / "hub" / "reports" / "janitor").glob("*/evidence-demo.json"))
        return json.loads(path.read_text(encoding="utf-8"))

    def rows(self) -> dict:
        return {c["path"]: c for c in self.scan()["candidates"]}

    def write_plan(self, *items, date="2026-11-09", notes=()):
        plan = {"project": "demo", "items": [{"path": p, "why": "旧的"} for p in items], "doc_notes": list(notes)}
        path = self.aa / "hub" / "reports" / "janitor" / date / "plan-demo.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    def install_fake_hub(self):
        """只记事件的假中台：这组测试只管 janitor 自己，真中台见 HubEndToEnd。"""
        hub = self.aa / "hub"
        (hub / "state").mkdir(parents=True, exist_ok=True)
        (hub / "hub.py").write_text(
            "import sqlite3,sys,os\nc=sqlite3.connect(os.environ['HUB_STATE_DIR']+'/hub.db')\n"
            "c.execute('create table if not exists events(id integer primary key,source,type,subject,summary)')\n"
            "c.execute('create table if not exists tasks(id integer primary key,event_id,status)')\n"
            "a=sys.argv\nc.execute('insert into events(source,type,subject,summary) values(?,?,?,?)',(a[2],a[3],a[4],a[6]))\nc.commit()\n", encoding="utf-8")

    def approve(self, status="running"):
        conn = sqlite3.connect(self.aa / "hub" / "state" / "hub.db")
        event = conn.execute("select max(id) from events").fetchone()[0]
        conn.execute("insert into tasks(event_id,status) values(?,?)", (event, status))
        conn.commit()
        conn.close()

    def attic_files(self) -> list:
        return sorted(str(p.relative_to(self.tmp / "attic")) for p in (self.tmp / "attic").rglob("*") if p.is_file()) if (self.tmp / "attic").exists() else []


class Evidence(Base):
    def test_newer_version_and_duplicate_are_flagged_and_newest_stays(self):
        write(self.proj, "notes/plan_v1.md", "旧\n")
        write(self.proj, "notes/plan_v2.md", "新\n")
        body = "same " * 2000
        write(self.proj, "a_report.txt", body)
        write(self.proj, "bundle/deep/a_report.txt", body)
        write(self.proj, "CLAUDE.md", "现役：notes/plan_v2.md、a_report.txt、bundle/deep/keep_this.md\n")
        write(self.proj, "bundle/deep/keep_this.md")
        rows = self.rows()
        self.assertIn("有更新的版本", rows["notes/plan_v1.md"]["signals"][0])
        self.assertNotIn("notes/plan_v2.md", rows)
        self.assertIn("内容完全相同", rows["bundle/deep/a_report.txt"]["signals"][0])
        self.assertNotIn("a_report.txt", rows)

    def test_live_reference_is_not_a_candidate(self):
        rows = self.rows()
        self.assertNotIn("current_plan.md", rows)
        self.assertNotIn("still_used_data.json", rows)

    def test_dead_files_citing_each_other_stay_dead(self):
        write(self.proj, "old_area/first_script.py", "open('second_script.py')\n")
        write(self.proj, "old_area/second_script.py", "open('first_script.py')\n")
        self.assertIn("old_area", self.rows())

    def test_old_doc_does_not_keep_what_it_mentions_alive(self):
        write(self.proj, "old_doc.md", "见 older_doc.md\n")
        write(self.proj, "older_doc.md", "很旧\n")
        write(self.proj, "CLAUDE.md", "历史：old_doc.md\n")
        self.assertIn("older_doc.md", self.rows())

    def test_map_and_log_mentions_do_not_keep_files_alive(self):
        write(self.proj, "history_doc.md", "很旧\n")
        write(self.proj, "docs/MAP.md", "- history_doc.md 是历史\n")
        write(self.proj, "docs/LOG.md", "- 读了 history_doc.md\n")
        row = self.rows()["history_doc.md"]
        self.assertIsNone(row["blocked"])
        self.assertTrue(row["refs"]["soft"])

    def test_common_filename_elsewhere_does_not_protect(self):
        write(self.proj, "code/train_tool.py", "keep\n")
        write(self.proj, "CLAUDE.md", "入口 code/train_tool.py\n")
        write(self.proj, "old_clone/train_tool.py", "old\n")
        write(self.proj, "old_clone/other.py", "old\n")
        self.assertIn("old_clone", self.rows())

    def test_chinese_filename_next_to_chinese_text_counts_as_live(self):
        write(self.proj, "现行方案_长程任务.md", "x\n")
        write(self.proj, "CLAUDE.md", "现在看现行方案_长程任务.md，别的都是历史\n")
        self.assertNotIn("现行方案_长程任务.md", self.rows())

    def test_agent_reads_are_counted_and_same_name_goes_to_shallowest(self):
        write(self.proj, "stale_doc.md", "旧\n")
        write(self.proj, "bundle/stale_doc.md", "打包的\n")
        logs = self.home / ".claude" / "projects" / "-proj"
        logs.mkdir(parents=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        lines = [{"timestamp": stamp, "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "grep x stale_doc.md"}}]}},
                 {"timestamp": stamp, "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": str(self.proj / "stale_doc.md")}}]}}]
        (logs / "s.jsonl").write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
        rows = self.rows()
        self.assertEqual(rows.get("bundle/stale_doc.md", {"touches": {"count": 0}})["touches"]["count"], 0)
        self.assertNotIn("stale_doc.md", rows)  # 被读过、没有旧版信号：是评审要自己判断的

    def test_dead_reference_in_live_doc_is_reported(self):
        write(self.proj, "code/x.py", "pass\n")
        write(self.proj, "docs/NOW.md", "看 code/gone_file.py\n")
        self.assertIn({"doc": "docs/NOW.md", "path": "code/gone_file.py"}, self.scan()["dead_refs"])

    def test_scan_writes_nothing_in_project(self):
        before = sorted(str(p) for p in self.proj.rglob("*"))
        self.scan()
        self.assertEqual(before, sorted(str(p) for p in self.proj.rglob("*")))


class HardRules(Base):
    def refused(self, *paths) -> str:
        self.install_fake_hub()
        self.write_plan(*paths)
        return self.run_tool("propose", "--project", "demo").stdout

    def assert_blocked(self, rel):
        self.install_fake_hub()
        self.write_plan(rel)
        out = self.run_tool("propose", "--project", "demo").stdout
        self.assertIn("评审没有留下可挪的项", out, f"{rel} 应该被拦下：{out}")

    def test_protected_paths(self):
        for rel in ("docs/NOW.md", "CLAUDE.md", "docs"):
            with self.subTest(rel):
                self.assert_blocked(rel)

    def test_directory_containing_protected_project_path(self):
        write(self.proj, "keepme/a.md")
        write(self.proj, "keepme/b.md")
        self.assert_blocked("keepme")

    def test_results_and_checkpoints_even_inside_a_directory(self):
        write(self.proj, "area/runs/r1/metrics.txt")
        write(self.proj, "area2/model.pt")
        self.assert_blocked("area")
        self.assert_blocked("area2")
        self.assert_blocked("area/runs/r1/metrics.txt")

    def test_live_reference_from_outside_blocks_a_directory(self):
        write(self.proj, "pack/used_thing.json")
        write(self.proj, "pack/other_thing.json")
        write(self.proj, "code/main_tool.py", "open('used_thing.json')\n")
        self.assert_blocked("pack")

    def test_recently_changed(self):
        write(self.proj, "fresh_doc.md", old=False)
        self.assert_blocked("fresh_doc.md")

    def test_bad_paths(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("x")
        os.symlink(outside, self.proj / "link.txt")
        for rel in ("/etc/hosts", "../outside.txt", "a/../../outside.txt", "~/x", "", "link.txt", "not_there.md"):
            with self.subTest(rel):
                self.assert_blocked(rel)


class ApplyAndRestore(Base):
    def proposed(self, *paths):
        self.install_fake_hub()
        self.write_plan(*paths)
        out = self.run_tool("propose", "--project", "demo")
        self.assertEqual(out.returncode, 0, out.stdout)

    def state(self) -> dict:
        return json.loads((self.aa / "portfolio" / "state" / "janitor" / "state.json").read_text(encoding="utf-8"))

    def test_agent_running_apply_without_card_moves_nothing(self):
        write(self.proj, "old_doc.md")
        self.proposed("old_doc.md")
        result = self.run_tool("apply", "--project", "demo")
        self.assertEqual(result.returncode, 1)
        self.assertIn("只能由你在待办里点同意", result.stdout)
        self.assertTrue((self.proj / "old_doc.md").exists())
        self.assertEqual(self.attic_files(), [])

    def test_pending_or_rejected_card_moves_nothing(self):
        write(self.proj, "old_doc.md")
        self.proposed("old_doc.md")
        for status in ("pending_approval", "skipped", "rejected"):
            self.approve(status)
            self.assertEqual(self.run_tool("apply", "--project", "demo").returncode, 1)
        self.assertTrue((self.proj / "old_doc.md").exists())

    def test_proposal_changed_after_card_moves_nothing(self):
        write(self.proj, "old_doc.md")
        write(self.proj, "secret_extra.md")
        self.proposed("old_doc.md")
        state = self.state()
        state["proposals"]["demo"]["items"].append({"path": "secret_extra.md", "why": "偷加的", "size": 1, "text_tokens": 1, "touches": 0})
        state["proposals"]["demo"]["summary"] += "\n改过"
        (self.aa / "portfolio" / "state" / "janitor" / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.approve()
        result = self.run_tool("apply", "--project", "demo")
        self.assertIn("对不上", result.stdout)
        self.assertTrue((self.proj / "secret_extra.md").exists())

    def test_approved_moves_records_and_restores_byte_for_byte(self):
        write(self.proj, "old_doc.md", "原样内容\n")
        write(self.proj, "old_area/a.txt", "a\n")
        write(self.proj, "old_area/b.txt", "b\n")
        self.proposed("old_doc.md", "old_area")
        self.approve()
        result = self.run_tool("apply", "--project", "demo")  # 假 HOME 里没有 docs_log，LOG 记不上要报失败，文件照挪
        self.assertIn("找不到 docs_log", result.stdout)
        self.assertFalse((self.proj / "old_doc.md").exists())
        self.assertFalse((self.proj / "old_area").exists())
        batch = self.state()["proposals"]["demo"]["batch"]
        manifest = json.loads((self.tmp / "attic" / "demo" / batch / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(e["path"] for e in manifest["items"]), ["old_area", "old_doc.md"])
        self.assertEqual((self.tmp / "attic" / "demo" / batch / "files" / "old_doc.md").read_text(encoding="utf-8"), "原样内容\n")
        doc = (self.proj / "docs" / "MAP.md").read_text(encoding="utf-8")
        section = doc.split("## 迁移记录")[1].split("## 其他")[0]
        self.assertIn("2 项", section)
        self.assertIn("会话 中台清理", doc.splitlines()[1])
        self.assertEqual(self.run_tool("apply", "--project", "demo").returncode, 1, "同一批不能再执行一次")

        write(self.proj, "old_doc.md", "后来又建了一份\n", old=False)
        self.assertIn("不覆盖", self.run_tool("restore", "--project", "demo", "--batch", batch).stdout)
        self.assertEqual((self.proj / "old_doc.md").read_text(encoding="utf-8"), "后来又建了一份\n")
        self.assertEqual((self.proj / "old_area" / "b.txt").read_text(encoding="utf-8"), "b\n")
        (self.proj / "old_doc.md").unlink()
        self.run_tool("restore", "--project", "demo", "--batch", batch, "--path", "old_doc.md")
        self.assertEqual((self.proj / "old_doc.md").read_text(encoding="utf-8"), "原样内容\n")

    def test_item_that_became_live_after_approval_is_skipped(self):
        write(self.proj, "old_doc.md")
        write(self.proj, "other_old.md")
        self.proposed("old_doc.md", "other_old.md")
        write(self.proj, "CLAUDE.md", "现在又要用 other_old.md\n")
        self.approve()
        out = self.run_tool("apply", "--project", "demo").stdout
        self.assertIn("没挪：other_old.md", out)
        self.assertTrue((self.proj / "other_old.md").exists())
        self.assertFalse((self.proj / "old_doc.md").exists())

    def test_same_plan_is_not_proposed_twice_and_card_lists_every_item(self):
        write(self.proj, "old_doc.md")
        self.proposed("old_doc.md")
        self.assertEqual(self.run_tool("propose", "--project", "demo").stdout, "")
        conn = sqlite3.connect(self.aa / "hub" / "state" / "hub.db")
        self.assertEqual(conn.execute("select count(*) from events").fetchone()[0], 1)
        self.assertIn("old_doc.md", conn.execute("select summary from events").fetchone()[0])

    def test_new_plan_waits_while_old_card_is_open(self):
        write(self.proj, "old_doc.md")
        write(self.proj, "other_old.md")
        self.proposed("old_doc.md")
        self.approve("pending_approval")
        self.write_plan("other_old.md", date="2026-11-16")
        self.assertIn("上一张卡片还没回", self.run_tool("propose", "--project", "demo").stdout)
        self.assertEqual(self.state()["proposals"]["demo"]["items"][0]["path"], "old_doc.md")

    def test_no_delete_code(self):
        source = (SRC / "janitor.py").read_text(encoding="utf-8")
        for word in ("shutil.rmtree", "shutil.move", "os.remove", "os.rmdir", "os.removedirs"):
            self.assertNotIn(word, source)
        self.assertEqual(source.count(".unlink("), 1, "只有扫描时清掉上周的评审标记")


@unittest.skipUnless(RULES_SRC.is_file() and "janitor" in RULES_SRC.read_text(encoding="utf-8"), "规则补丁还没打")
class HubEndToEnd(Base):
    """真 hub.py + 补丁后的 rules.json：提案 → 卡片 → 回卡片 → 挪动。不调用模型。"""

    def setUp(self):
        super().setUp()
        hub = self.aa / "hub"
        (hub / "state").mkdir(parents=True)
        shutil.copy(REPO / "hub" / "hub.py", hub / "hub.py")
        rules = json.loads(RULES_SRC.read_text(encoding="utf-8"))
        rules["rules"] = [r for r in rules["rules"] if (r.get("when") or {}).get("source") == "janitor"]
        for rule in rules["rules"]:
            rule["when"]["subjects"] = ["demo-*"]
            rule["commands"] = [[c.replace("--project=", "") for c in rule["commands"][0][:-1]] + ["demo"]]
        rules["rules"] = rules["rules"][:1]
        rules["schedules"], rules["watch"] = [], []
        rules["notify_channels"] = ["inbox"]
        (hub / "rules.json").write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        write(self.proj, "old_doc.md")
        self.write_plan("old_doc.md")

    def hub(self, *args):
        return subprocess.run([sys.executable, "-I", str(self.aa / "hub" / "hub.py"), *args], cwd=self.aa, env=self.env, capture_output=True, text=True)

    def answer(self, card_id, choice):
        """回卡片要终端，这里和审批台一样在伪终端里跑。只回这个临时目录里的假中台，HUB_STATE_DIR 指到临时目录。"""
        master, slave = pty.openpty()
        try:
            done = subprocess.run([sys.executable, "-I", str(self.aa / "hub" / "hub.py"), "decide", str(card_id), choice], cwd=self.aa, env=self.env,
                                  stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(done.returncode, 0, done.stdout)

    def card(self) -> dict:
        conn = sqlite3.connect(self.aa / "hub" / "state" / "hub.db")
        conn.row_factory = sqlite3.Row
        return dict(conn.execute("select * from decisions order by id desc limit 1").fetchone())

    def test_card_shows_list_and_agree_moves(self):
        self.assertEqual(self.run_tool("propose", "--project", "demo").returncode, 0)
        self.hub("once")
        card = self.card()
        self.assertIn("old_doc.md", card["body"])
        self.assertTrue((self.proj / "old_doc.md").exists(), "卡片没回之前不能动")
        self.answer(card["id"], "同意")
        self.hub("once")
        self.assertFalse((self.proj / "old_doc.md").exists())
        self.assertEqual(len([p for p in self.attic_files() if p.endswith("old_doc.md")]), 1)

    def test_reject_moves_nothing(self):
        self.run_tool("propose", "--project", "demo")
        self.hub("once")
        self.answer(self.card()["id"], "拒绝")
        self.hub("once")
        self.assertTrue((self.proj / "old_doc.md").exists())
        self.assertEqual(self.attic_files(), [])


if __name__ == "__main__":
    unittest.main()
