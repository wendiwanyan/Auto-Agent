"""额度/调度的事故回归；只用临时项目和 fake claude，不连网。"""
import datetime
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sandbox import Sandbox


class EfficiencyTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)

    def turns(self):
        return self.box.rows("select * from turns order by id")

    def test_shared_window_never_probes_fallback_and_preserves_session(self):
        self.box.plan(director=[{"mode": "limit", "cost": 2}])
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        row = self.turns()[0]
        self.assertEqual(json.loads(row["spec"])["limit_scope"], "shared")
        self.assertEqual(self.box.rows("select * from kv where key like 'primary_out%'"), [])
        self.box.plan()
        self.box.due_now()
        self.box.once()
        argv = self.box.calls()[-1]["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], row["session_id"])

    def test_silent_shared_rejection_does_not_switch_models(self):
        self.box.plan(director=[{"mode": "silent_reject", "cost": 0}])
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        self.assertEqual(self.turns()[0]["status"], "held")
        self.assertEqual(json.loads(self.turns()[0]["spec"])["limit_kind"], "five_hour")

    def test_primary_weekly_cooldown_survives_shared_fallback_limit(self):
        primary = self.box.models()[0]
        self.box.plan(limited_models=[primary], limit_hours={primary: 100}, director=[{"mode": "limit", "cost": 0}])
        self.box.once()
        kv = {r["key"]: r["value"] for r in self.box.rows("select * from kv")}
        self.assertGreater(kv["primary_out_until"], kv["hold_until"])
        self.box.plan()
        self.box.due_now()
        self.box.once()
        argv = self.box.calls()[-1]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], self.box.models()[1])

    def test_max_turns_keeps_context_and_cools_down_without_approving(self):
        self.box.set_limit("director_max_turns", 40)
        self.box.set_limit("max_turns_cooldown_min", 30)
        self.box.set_limit("subagent_max_parallel", 1)
        self.box.set_limit("subagent_max_depth", 1)
        self.box.protocol()
        incomplete = {"status": "done", "checkpoint": True, "gates": [{"kind": "protocol", "id": "demo-proto"}]}
        self.box.plan(director=[{"mode": "max_turns", "receipt": incomplete}])
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        self.assertEqual(self.turns()[0]["status"], "checkpoint")
        self.assertEqual(self.box.rows("select * from gates"), [])
        self.assertEqual(self.box.rows("select * from kv where key='done:demo'"), [])
        argv = self.box.calls()[0]["argv"]
        self.assertEqual(argv[argv.index("--max-turns") + 1], "40")
        self.assertEqual(self.box.calls()[0]["child_env"], {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "1", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1"})
        self.box.drop({"kind": "wake", "project": "demo", "reason": "new event cannot bypass cooldown"})
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        self.box.plan()
        self.box.due_now()
        self.box.once()
        self.assertIn("--resume", self.box.calls()[-1]["argv"])

    def test_reserve_line_keeps_events_pending_and_resumes_after_reset(self):
        self.box.set_limit("usage_pause_threshold", 0.8)
        self.box.plan(director=[{"utilization": 0.81}])
        self.box.once()
        self.assertIn("保留额度", self.box.board()["engine"]["hold_reason"])
        self.box.drop({"kind": "say", "project": "demo", "text": "下一件工作"})
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        pending = self.box.rows("select reason from wakes where status='pending'")
        self.assertIn({"reason": "user.say"}, pending)
        self.box.plan()
        self.box.due_now()
        self.box.once()
        self.assertEqual(len(self.box.calls()), 2)

    def test_latest_plan_replaces_timer_instead_of_keeping_earliest(self):
        self.box.plan(director=[{"receipt": {"status": "waiting", "next": {"wake_after_min": 30, "reason": "old"}}}])
        self.box.once()
        self.box.plan(director=[{"receipt": {"status": "waiting", "next": {"wake_after_min": 600, "reason": "latest"}}}])
        self.box.drop({"kind": "wake", "project": "demo"})
        self.box.once()
        pending = self.box.rows("select * from wakes where status='pending' and reason='timer'")
        self.assertEqual(len(pending), 1)
        self.assertGreater(datetime.datetime.fromisoformat(pending[0]["due_at"]), datetime.datetime.now() + datetime.timedelta(hours=9))
        self.assertEqual(json.loads(pending[0]["payload"])[0]["reason"], "latest")

    def test_done_cancels_fallback_timers_but_keeps_real_events(self):
        self.box.once()
        future = (datetime.datetime.now() + datetime.timedelta(days=1)).isoformat()
        for reason in ("runs.trouble:demo-proto", "user.say", "heartbeat"):
            self.box.execute("insert into wakes (project, due_at, reason, payload, status, created_at) values ('demo', ?, ?, '[]', 'pending', ?)", future, reason, future)
        self.box.plan(director=[{"receipt": {"status": "done", "next": {"wake_after_min": 1}}}])
        self.box.drop({"kind": "wake", "project": "demo"})
        self.box.once()
        pending = self.box.rows("select reason from wakes where status='pending'")
        self.assertEqual({r["reason"] for r in pending}, {"runs.trouble:demo-proto", "user.say"})
        self.assertEqual(self.box.project()["state"], "done")

    def test_transient_429_backs_off_without_model_switch(self):
        self.box.set_limit("transient_retry_backoff_min", 5)
        self.box.plan(director=[{"mode": "transient", "text": "API Error: rate_limit_error (429)"}])
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        self.assertIsNone(self.box.board()["engine"]["hold_until"])
        wake = self.box.rows("select * from wakes where reason='resume' and status='pending'")[0]
        self.assertGreater(datetime.datetime.fromisoformat(wake["due_at"]), datetime.datetime.now() + datetime.timedelta(minutes=4))
        self.box.plan()
        self.box.due_now()
        self.box.once()
        self.assertIn("--resume", self.box.calls()[-1]["argv"])

    def test_empty_success_is_not_done(self):
        self.box.plan(director=[{"mode": "empty_success"}])
        self.box.once()
        self.assertEqual(self.turns()[0]["status"], "failed")
        self.assertIn("空成功", self.turns()[0]["summary"])

    def test_review_max_turns_resumes_readonly_without_premature_gate(self):
        self.box.protocol()
        self.box.set_limit("review_max_turns", 30)
        self.box.set_limit("review_budget_usd_per_turn", 12)
        self.box.plan(director=[{"receipt": {"status": "waiting", "gates": [{"kind": "protocol", "id": "demo-proto"}]}}],
                      review=[{"mode": "max_turns", "text": '{"verdict":"pass","summary":"partial","issues":[]}'}])
        self.box.once()
        review = [t for t in self.turns() if t["kind"] == "review"][0]
        self.assertEqual(review["status"], "checkpoint")
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "reviewing")
        self.assertFalse((self.box.root / "experiments/approved_protocols.json").exists())
        argv = [c["argv"] for c in self.box.calls() if c["kind"] == "review"][0]
        self.assertEqual(argv[argv.index("--max-turns") + 1], "30")
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "12")
        self.box.plan()
        self.box.due_now()
        self.box.once()
        argv = [c["argv"] for c in self.box.calls() if c["kind"] == "review"][-1]
        self.assertEqual(argv[argv.index("--resume") + 1], review["session_id"])
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "passed")

    def test_generic_weekly_limit_is_shared_not_model_specific(self):
        self.box.plan(director=[{"mode": "credits", "quota_kind": "seven_day", "api_error": "rate_limit_error", "text": "Usage limit reached"}])
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        self.assertEqual(json.loads(self.turns()[0]["spec"])["limit_scope"], "shared")

    def test_included_limit_without_model_evidence_does_not_switch(self):
        self.box.plan(director=[{"mode": "credits", "quota_kind": "seven_day_overage_included", "api_error": "rate_limit_error", "text": "Usage limit reached"}])
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        self.assertEqual(json.loads(self.turns()[0]["spec"])["limit_scope"], "unknown")

    def test_review_shared_limit_resumes_original_review(self):
        self.box.protocol()
        self.box.plan(director=[{"receipt": {"status": "waiting", "gates": [{"kind": "protocol", "id": "demo-proto"}]}}], review=[{"mode": "limit", "cost": 2}])
        self.box.once()
        review = [t for t in self.turns() if t["kind"] == "review"][0]
        self.assertEqual(review["status"], "held")
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "reviewing")
        self.box.plan()
        self.box.due_now()
        self.box.once()
        argv = [c["argv"] for c in self.box.calls() if c["kind"] == "review"][-1]
        self.assertEqual(argv[argv.index("--resume") + 1], review["session_id"])

    def test_failed_gate_identical_material_does_not_restart_review_budget(self):
        self.box.protocol()
        self.box.set_limit("gate_max_rounds", 1)
        send = {"receipt": {"status": "waiting", "gates": [{"kind": "protocol", "id": "demo-proto"}]}}
        self.box.plan(director=[send], review=[{"verdict": {"verdict": "fail", "summary": "fix design", "issues": []}}])
        self.box.once()
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "exhausted")
        review_count = len([t for t in self.turns() if t["kind"] == "review"])
        self.box.plan(director=[send])
        self.box.drop({"kind": "wake", "project": "demo"})
        self.box.once()
        self.assertEqual(len([t for t in self.turns() if t["kind"] == "review"]), review_count)
        self.assertEqual(self.box.rows("select round from gates")[0]["round"], 1)
        path = self.box.root / "experiments/demo-proto/protocol.json"
        data = json.loads(path.read_text())
        data["experiments"][0]["expected"] += "；补充判据"
        path.write_text(json.dumps(data))
        self.box.plan(director=[send])
        self.box.drop({"kind": "wake", "project": "demo"})
        self.box.once()
        gate = self.box.rows("select * from gates")[0]
        self.assertEqual((gate["round"], gate["status"]), (2, "pending"))
        self.assertGreater(datetime.datetime.fromisoformat(json.loads(gate["spec"])["not_before"]), datetime.datetime.now() + datetime.timedelta(minutes=29))

    def test_usage_highwater_cannot_be_undone_by_lower_sample(self):
        self.box.set_limit("usage_pause_threshold", 0.8)
        self.box.plan(director=[{"utilizations": [0.85, 0.70]}])
        self.box.once()
        self.assertEqual(self.box.board()["engine"]["usage_window"]["utilization"], 0.85)
        self.assertIsNotNone(self.box.board()["engine"]["hold_until"])

    def test_usage_highwater_survives_later_lower_round_and_old_window(self):
        self.box.set_limit("usage_pause_threshold", 0.8)
        reset = int((datetime.datetime.now() + datetime.timedelta(hours=2)).timestamp())
        self.box.plan(director=[{"utilization": 0.85, "usage_reset_at": reset}])
        self.box.once()
        self.box.plan(director=[{"utilization": 0.7, "usage_reset_at": reset}])
        self.box.due_now()
        self.box.once()
        self.assertEqual(self.box.board()["engine"]["usage_window"]["utilization"], 0.85)
        self.assertIsNotNone(self.box.board()["engine"]["hold_until"])
        self.box.plan(director=[{"utilization": 0.95, "usage_reset_at": reset - 600}])
        self.box.due_now()
        self.box.once()
        self.assertEqual(self.box.board()["engine"]["usage_window"], {"utilization": 0.85, "resets_at": reset})

    def test_quoted_historical_limit_does_not_discard_completed_receipt(self):
        self.box.plan(director=[{"text": "历史记录是 You've hit your session limit，现已完成", "receipt": {"status": "done", "summary": "done"}}])
        self.box.once()
        self.assertEqual(self.turns()[0]["status"], "done")
        self.assertEqual(self.box.project()["state"], "done")
        self.assertIsNone(self.box.board()["engine"]["hold_until"])

    def test_real_late_shared_quota_keeps_valid_receipt_and_holds_new_calls(self):
        self.box.plan(director=[{"mode": "late_quota", "receipt": {"status": "done", "summary": "完整产出"}}])
        self.box.once()
        self.assertEqual(self.turns()[0]["status"], "done")
        self.assertEqual(json.loads(self.turns()[0]["receipt"])["summary"], "完整产出")
        self.assertEqual(self.box.project()["state"], "done")
        self.assertIsNotNone(self.box.board()["engine"]["hold_until"])
        self.assertEqual(len(self.box.calls()), 1)

    def test_project_pause_blocks_independent_review(self):
        self.box.protocol()
        self.box.set_limit("turns_per_day_total", 1)
        self.box.plan(director=[{"receipt": {"status": "waiting", "gates": [{"kind": "protocol", "id": "demo-proto"}]}}])
        self.box.once()
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "reviewing")
        (self.box.root / "autopilot/state/pause/demo").touch()
        self.box.set_limit("turns_per_day_total", 30)
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)

    def test_receipt_recovery_stays_receipt_only_and_keeps_original_target(self):
        self.box.once()
        self.box.execute("insert into turns (project, kind, reason, status, started_at, session_id, spec) values ('demo', 'receipt', 'receipt', 'running', '2026-01-01T00:00:00', 'sess-1', ?)", json.dumps({"receipt_for": 1}))
        self.box.once()
        last = self.box.calls()[-1]
        self.assertEqual(last["kind"], "receipt")
        self.assertIn("receipts/1.json", last["argv"][last["argv"].index("-p") + 1])

    def test_most_recent_resume_is_selected_once_and_old_resume_consumed(self):
        self.box.once()
        past = (datetime.datetime.now() - datetime.timedelta(minutes=1)).isoformat()
        payload = [{"turn": 1, "session": "old-session"}, {"turn": 8, "session": "new-session"}]
        self.box.execute("insert into wakes (project,due_at,reason,payload,status,created_at) values ('demo',?,'resume',?,'pending',?)", past, json.dumps(payload), past)
        self.box.once()
        argv = self.box.calls()[-1]["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], "new-session")
        self.assertEqual(self.box.rows("select * from wakes where reason='resume' and status='pending'"), [])

    def test_incomplete_review_json_retries_same_session_after_cooldown(self):
        self.box.protocol()
        self.box.plan(director=[{"receipt": {"status": "waiting", "gates": [{"kind": "protocol", "id": "demo-proto"}]}}], review=[{"mode": "no_verdict"}])
        self.box.once()
        review = [t for t in self.turns() if t["kind"] == "review"][0]
        self.assertEqual(review["status"], "failed")
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "reviewing")
        self.box.plan()
        self.box.due_now()
        self.box.once()
        argv = [c["argv"] for c in self.box.calls() if c["kind"] == "review"][-1]
        self.assertEqual(argv[argv.index("--resume") + 1], review["session_id"])

    def test_approved_next_version_is_not_reviewed_again_after_registration(self):
        path = self.box.protocol()
        path.with_name("protocol.next.json").write_bytes(path.read_bytes())
        send = {"receipt": {"status": "waiting", "gates": [{"kind": "protocol", "id": "demo-proto"}]}}
        self.box.plan(director=[send])
        self.box.once()
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "passed")
        self.assertFalse(path.with_name("protocol.next.json").exists())
        reviews = len([t for t in self.turns() if t["kind"] == "review"])
        self.box.plan(director=[send])
        self.box.drop({"kind": "wake", "project": "demo"})
        self.box.once()
        self.assertEqual(len([t for t in self.turns() if t["kind"] == "review"]), reviews)
        self.assertEqual(len(self.box.rows("select * from gates")), 1)

    def test_protocol_description_changed_during_review_cannot_be_approved(self):
        self.box.protocol()
        self.box.plan(director=[{"receipt": {"status": "waiting", "gates": [{"kind": "protocol", "id": "demo-proto"}]}}], review=[{"mode": "change_protocol_md"}])
        self.box.once()
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "failed")
        self.assertFalse((self.box.root / "experiments/approved_protocols.json").exists())

    def test_reserve_warning_does_not_shorten_existing_shared_hold(self):
        self.box.set_limit("usage_pause_threshold", 0.8)
        self.box.once()
        later = (datetime.datetime.now() + datetime.timedelta(hours=5)).isoformat(timespec="seconds")
        # 在一轮已在运行时，另一路先记录较晚的共享暂停；结果的 warning 不能把它缩短。
        self.box.execute("insert into kv (key,value) values ('hold_until',?)", later)
        script = self.box.put("fake/record_usage.py", "import sys,datetime\nsys.path.insert(0,'autopilot')\nimport engine\ne=engine.Engine()\ne.record_usage({'resets_at':(datetime.datetime.now()+datetime.timedelta(hours=2)).timestamp(),'utilization':0.85}, {'limits':{'usage_pause_threshold':0.8}})\n")
        import subprocess
        done = subprocess.run([sys.executable, '-I', str(script)], cwd=self.box.root, env=self.box.env(), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.box.rows("select value from kv where key='hold_until'")[0]["value"], later)

    def test_empty_receipt_reply_can_finish_original_receipt_target(self):
        self.box.plan(director=[{"mode": "no_receipt"}], receipt=[{"mode": "empty_success", "receipt": {"status": "done", "summary": "receipt saved"}}])
        self.box.once()
        rows = self.turns()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["status"], "done")
        self.assertEqual(json.loads(rows[0]["receipt"])["summary"], "receipt saved")

    def test_hub_shared_usage_reserve_prevents_engine_start(self):
        self.box.set_limit("usage_pause_threshold", 0.8)
        import sqlite3
        conn = sqlite3.connect(self.box.root / "hub/state/hub.db")
        window = {"resets_at": int((datetime.datetime.now() + datetime.timedelta(hours=2)).timestamp()), "utilization": 0.9}
        conn.execute("insert into kv (key,value) values ('claude:usage_window',?)", (json.dumps(window),))
        conn.commit()
        conn.close()
        self.box.once()
        self.assertEqual(self.box.calls(), [])
        self.assertEqual(self.box.board()["engine"]["usage_window"], window)
        self.assertIsNotNone(self.box.board()["engine"]["hold_until"])

    def test_hub_model_specific_reset_does_not_pause_engine(self):
        import sqlite3
        conn = sqlite3.connect(self.box.root / "hub/state/hub.db")
        conn.execute("insert into kv (key,value) values ('claude_limit_until',?)", ((datetime.datetime.now() + datetime.timedelta(days=3)).isoformat(),))
        conn.commit()
        conn.close()
        self.box.once()
        self.assertEqual(len(self.box.calls()), 1)
        self.assertIsNone(self.box.board()["engine"]["hold_until"])


if __name__ == "__main__":
    unittest.main()
