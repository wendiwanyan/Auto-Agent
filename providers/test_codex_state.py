"""Provider cutover must not inherit Claude quota or erase pause/checkpoint state."""
import datetime
import importlib.util
import json
import queue
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "providers"))
import codex_rpc


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    sys.modules[name] = result
    spec.loader.exec_module(result)
    return result


engine = module("codex_state_engine", ROOT / "autopilot/engine.py")


class StateTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(engine.SCHEMA)
        self.e = engine.Engine.__new__(engine.Engine)
        self.e.conn = self.conn
        self.policy = {"defaults": {"provider": "codex", "model": "gpt-6.1-sol", "effort": "xhigh"}}
        self.future = engine.stamp(engine.now() + datetime.timedelta(days=1))
    def tearDown(self):
        self.conn.close()
    def test_legacy_quota_survives_for_rollback(self):
        self.conn.execute("insert into kv values ('hold_until',?)", (self.future,))
        self.assertIsNone(self.e.kv("hold_until"))
        self.e.kv_set("hold_until", "native-reset")
        self.assertEqual(self.e.kv("hold_until"), "native-reset")
        self.assertEqual(self.conn.execute("select value from kv where key='hold_until'").fetchone()[0], self.future)
        with patch.object(engine.hub, "model_provider", return_value="claude"):
            self.assertEqual(self.e.kv("hold_until"), self.future)
    def test_hub_and_engine_share_only_the_same_provider(self):
        with patch.object(engine.hub, "model_provider", return_value="codex"):
            engine.hub.kv_set(self.conn, "claude_limit_until", "codex-reset")
        self.assertEqual(self.conn.execute("select value from kv where key='provider:codex:claude_limit_until'").fetchone()[0], "codex-reset")
        self.assertIsNone(self.conn.execute("select value from kv where key='claude_limit_until'").fetchone())
        with patch.object(engine.hub, "model_provider", return_value="antigravity"):
            engine.hub.kv_set(self.conn, "claude_limit_until", "agy-reset")
        self.assertEqual(self.conn.execute("select value from kv where key='provider:antigravity:claude_limit_until'").fetchone()[0], "agy-reset")
    def seed(self, project, status, model):
        self.conn.execute("insert into turns(project,kind,status,spec) values (?,'director',?,?)", (project, status, json.dumps({"model": model})))
        self.e.kv_set("resume_not_before:" + project, self.future)
        self.conn.execute("insert into wakes(project,due_at,reason,status,payload) values (?,?,'resume','pending','[]')", (project, self.future))
    def test_only_legacy_quota_wait_is_released(self):
        self.seed("old-quota", "held", "claude-fable-5-2")
        self.seed("checkpoint", "checkpoint", "claude-fable-5-2")
        self.seed("native-quota", "held", "gpt-6.1-sol")
        timer = engine.stamp(engine.now() + datetime.timedelta(days=2))
        self.conn.execute("insert into wakes(project,due_at,reason,status) values ('old-quota',?,'timer','pending')", (timer,))
        self.e.kv_set("user_pause", "preserve")
        self.e.resume_legacy_quota(self.policy)
        rows = {(r["project"], r["reason"]): r["due_at"] for r in self.conn.execute("select * from wakes")}
        self.assertLess(rows[("old-quota", "resume")], self.future)
        self.assertEqual(rows[("checkpoint", "resume")], self.future)
        self.assertEqual(rows[("native-quota", "resume")], self.future)
        self.assertEqual(rows[("old-quota", "timer")], timer)
        self.assertEqual(self.e.kv("user_pause"), "preserve")
        self.assertEqual([r[0] for r in self.conn.execute("select status from turns")], ["held", "checkpoint", "held"])
    def test_migration_is_one_time_and_does_not_clear_new_native_hold(self):
        self.e.kv_set("hold_until", self.future)
        self.e.resume_legacy_quota(self.policy)
        self.seed("later", "held", "claude-fable-5-2")
        self.e.resume_legacy_quota(self.policy)
        self.assertEqual(self.e.kv("hold_until"), self.future)
        self.assertEqual(self.conn.execute("select due_at from wakes where project='later'").fetchone()[0], self.future)
    def test_amounts_without_a_bill_are_not_zero_on_board(self):
        self.conn.execute("insert into turns(project,kind,status,started_at,cost_usd) values ('x','director','done',?,null)", (engine.stamp(),))
        self.assertEqual(self.e.unpriced_today("x"), 1)
        self.assertEqual(self.e.unpriced_today("other"), 0)

    def test_antigravity_quota_is_isolated_from_claude_and_codex(self):
        self.conn.execute("insert into kv values ('hold_until',?)", (self.future,))
        self.conn.execute("insert into kv values ('provider:codex:hold_until',?)", (self.future,))
        with patch.object(engine.hub, "model_provider", return_value="antigravity"):
            self.assertIsNone(self.e.kv("hold_until"))
            self.e.kv_set("hold_until", "agy-reset")
            self.assertEqual(self.e.kv("hold_until"), "agy-reset")
        self.assertEqual(self.conn.execute("select value from kv where key='provider:antigravity:hold_until'").fetchone()[0], "agy-reset")
        self.assertEqual(self.conn.execute("select value from kv where key='provider:codex:hold_until'").fetchone()[0], self.future)
        self.assertEqual(self.conn.execute("select value from kv where key='hold_until'").fetchone()[0], self.future)


class BackendBoundaryTests(unittest.TestCase):
    def bare_client(self, event):
        client = codex_rpc.Client.__new__(codex_rpc.Client)
        client.thread, client.effort, client.timeout, client.enable_search = "synthetic", "xhigh", 1, False
        client.last_limits, client.deferred, client.events = {}, [event], queue.Queue()
        client.send, client.write = lambda *args: {}, lambda *args: None
        return client
    def test_native_command_item_is_rejected(self):
        client = self.bare_client({"method": "item/started", "params": {"item": {"type": "commandExecution"}}})
        with self.assertRaises(codex_rpc.RPCError):
            client.infer([])
    def test_native_permission_request_is_never_approved(self):
        client = self.bare_client({"id": 9, "method": "item/permissions/requestApproval", "params": {}})
        replies = []
        client.write = replies.append
        with self.assertRaises(codex_rpc.RPCError):
            client.infer([])
        self.assertIn("error", replies[0])
        self.assertNotIn("result", replies[0])
    def test_native_web_search_is_rejected_without_host_authorization(self):
        client = self.bare_client({"method": "item/started", "params": {"item": {"type": "webSearch"}}})
        with self.assertRaises(codex_rpc.RPCError):
            client.infer([])


if __name__ == "__main__":
    unittest.main()
