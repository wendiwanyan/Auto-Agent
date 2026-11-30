"""Exercise real hub dispatch and engine turns under provider=antigravity without calling a live model."""
import importlib.util
import json
import os
import sys
import unittest
import uuid
from pathlib import Path

REPO = Path(os.environ.get("AUTOPILOT_TEST_REPO", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(REPO / "autopilot/tests"))
from sandbox import Sandbox  # noqa: E402


class AntigravityEntryTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        root = self.box.root
        policy = json.loads((root / "autopilot/policy.json").read_text())
        policy["defaults"] = {
            "provider": "antigravity",
            "model": "gemini-4-carbon-high",
            "effort": "high",
            "fallback": None,
            "ultracode": False,
        }
        self.box.put("autopilot/policy.json", json.dumps(policy))
        self.box.put("providers/dispatch.py", (REPO / "providers/dispatch.py").read_bytes())
        self.box.put("providers/antigravity_host.py", '''import json, os, sys
from pathlib import Path
root = Path(__file__).resolve().parents[1]
assert sys.argv[1] == "--"
argv = sys.argv[2:]
(root / "fake/wrapped.json").write_text(json.dumps(argv))
os.execv(argv[0], argv)
''')
        name = "agy_entry_" + uuid.uuid4().hex
        spec = importlib.util.spec_from_file_location(name, root / "hub/hub.py")
        self.hub = importlib.util.module_from_spec(spec)
        sys.modules[name] = self.hub
        self.addCleanup(sys.modules.pop, name, None)
        spec.loader.exec_module(self.hub)

    def test_hub_default_entry_wraps_with_antigravity_host(self):
        command = ["claude", "-p", "test", "--model", "gemini-4-carbon-high", "--effort", "high",
                   "--allowedTools", "Read", "--disallowedTools", "Write", "--max-turns", "8"]
        wrapped = self.hub.model_command(command)
        self.assertIn(str(self.box.root / "providers/antigravity_host.py"), wrapped)
        self.assertEqual(wrapped[wrapped.index("--") + 1:], command)

    def test_engine_first_antigravity_turn_reaches_host_and_records_receipt(self):
        self.box.plan()
        self.box.once()
        calls = self.box.calls()
        self.assertEqual(len(calls), 1)
        args = calls[0]["argv"]
        self.assertEqual(args[args.index("--model") + 1], "gemini-4-carbon-high")
        self.assertEqual(args[args.index("--effort") + 1], "high")
        self.assertTrue((self.box.root / "fake/wrapped.json").is_file())
        row = self.box.rows("select status, spec from turns")[0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(json.loads(row["spec"])["provider"], "antigravity")
        self.assertEqual(self.box.board()["engine"]["provider"], "antigravity")
        self.assertEqual(self.box.board()["engine"]["model"], "gemini-4-carbon-high")

    def test_missing_antigravity_host_fails_without_fallback(self):
        (self.box.root / "providers/antigravity_host.py").unlink()
        with self.assertRaisesRegex(RuntimeError, "missing"):
            self.hub.model_command(["claude", "--model", "gemini-4-carbon-high"])

    def test_explicit_manual_legacy_model_preserved(self):
        command = ["claude", "--model", "claude-opus-5-5", "--effort", "max"]
        self.assertEqual(self.hub.model_command(command), command)

    def test_cutover_releases_stale_codex_failing_and_skips_foreign_session(self):
        # Seed a failed Codex turn + failing flag + pending resume wake carrying old Codex session ID.
        self.box.plan()
        self.box.once()  # creates DB + signs charter + runs turn 1
        # Simulate a legacy Codex failure state on project "demo"
        conn = self.box.db()
        old_sid = "af1c6ad1-2b46-4091-81a6-0d998916faeb"
        conn.execute(
            "insert into turns (project, kind, reason, status, started_at, ended_at, session_id, spec) "
            "values ('demo', 'director', 'resume', 'failed', '2026-11-20T21:21:00', '2026-11-20T21:21:20', ?, ?)",
            (old_sid, json.dumps({"provider": "codex", "model": "gpt-6.2-astra"})),
        )
        conn.execute("delete from kv where key = 'provider:antigravity:legacy_quota_resumed'")
        conn.execute("insert or replace into kv (key, value) values ('failing:demo', '2026-11-20T21:21:20')")
        conn.execute("insert or replace into kv (key, value) values ('resume_not_before:demo', '2099-01-01T00:00:00')")
        conn.execute("update wakes set status = 'superseded' where project = 'demo' and status = 'pending'")
        conn.execute(
            "insert into wakes (project, due_at, reason, payload, status) values ('demo', '2099-01-01T00:00:00', 'resume', ?, 'pending')",
            (json.dumps([{"turn": 99, "session": old_sid, "why": "codex 403"}]),),
        )
        conn.commit()
        conn.close()
        self.box.plan()
        self.box.once()
        calls = self.box.calls()
        self.assertEqual(len(calls), 2)
        second_args = calls[1]["argv"]
        self.assertNotIn("--resume", second_args)
        self.assertEqual(second_args[second_args.index("--model") + 1], "gemini-4-carbon-high")
        self.assertEqual(self.box.board()["projects"][0]["state"], "scheduled")


if __name__ == "__main__":
    unittest.main()
