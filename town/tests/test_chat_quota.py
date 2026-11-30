"""额度、默认模型和空成功回归；不启动 CLI、HTTP 或远程进程。"""
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chat


class ChatQuotaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = datetime.datetime(2026, 11, 12, 6)
        self.manager = chat.ChatManager(self.root / "chats", lambda: [], project_root=self.root,
                                        now_fn=lambda: self.now)
        self.manager.today_cost = lambda: 0.0
        self.manager.job_finished = mock.Mock()
        self.manager.record_reply = mock.Mock()
        patcher = mock.patch.object(chat.subprocess, "Popen", side_effect=AssertionError("no model processes"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.policy = self.root / "autopilot" / "policy.json"
        self.policy.parent.mkdir()
        self.write_policy()

    def write_policy(self, *, model="claude-fable-5-2", effort="high", backup=True):
        defaults = {"model": model, "effort": effort, "ultracode": False}
        if backup:
            defaults["fallback"] = {"model": "claude-opus-5-5", "effort": "max"}
        self.policy.write_text(json.dumps({"defaults": defaults}))

    def job(self, hosted=False):
        args = (self.manager, "a" * 16, {"key": "acl", "cwd": str(self.root)},
                "20261112-060000-abc123", {"model": "claude-fable-5-2", "effort": "high", "ultracode": False},
                "hello", [], None)
        if hosted:
            return chat.HostedJob(*args, ctx=None, env={}, session_id="11111111-2222-3333-4444-555555555555",
                                  aware=lambda value: value)
        return chat.Job(*args)

    @staticmethod
    def feed(job, message):
        job._handle_line(json.dumps(message).encode())

    def test_new_turn_and_resume_flags_reload_policy(self):
        self.assertEqual(self.manager.term_model_flags(), ("--model", "claude-fable-5-2", "--effort", "high"))
        self.write_policy(effort="medium")
        self.assertEqual(self.manager.defaults_now()["effort"], "medium")
        argv = chat.build_argv("/fake/claude", {"key": "acl", "name": "ACL", "cwd": str(self.root)},
                               self.manager.defaults_now(), "11111111-2222-3333-4444-555555555555", self.root)
        self.assertEqual(argv[argv.index("--effort") + 1], "medium")
        self.assertIn("--resume", argv)
        # An explicit UI choice is passed directly to the CLI; file settings do not silently replace it.
        opts = {**self.manager.defaults_now(), "effort": "low"}
        argv = chat.build_argv("/fake/claude", {"key": "acl", "name": "ACL", "cwd": str(self.root)}, opts, None, self.root)
        self.assertEqual(argv[argv.index("--effort") + 1], "low")

    def test_unreadable_policy_falls_back_to_default_high(self):
        self.policy.write_text("{broken")
        self.assertEqual(self.manager.model_now(), ("gemini-4-carbon-high", "high"))
        self.policy.unlink()
        self.assertEqual(self.manager.model_now(), ("gemini-4-carbon-high", "high"))

    def test_shared_or_unknown_limit_never_creates_model_cooldown(self):
        until = self.now + datetime.timedelta(hours=3)
        for text, kind in [("You've hit your session limit", None), ("", "five_hour"),
                           ("You've reached your Fable limit", "seven_day"),
                           ("usage limit reached", None)]:
            with self.subTest(text=text, kind=kind):
                hint = self.manager.note_limit("claude-fable-5-2", until, text=text, limit_type=kind)
                self.assertNotIn("claude-opus-5-5", hint)
                self.assertIsNone(self.manager.primary_out_until)
                self.assertEqual(self.manager.model_now(), ("claude-fable-5-2", "high"))

    def test_model_weekly_cooldown_survives_a_shared_window_failure(self):
        until = self.now + datetime.timedelta(days=3)
        hint = self.manager.note_limit("claude-fable-5-2", until, text="You've reached your Fable limit")
        self.assertIn("claude-opus-5-5", hint)
        self.assertEqual(self.manager.model_now(), ("claude-opus-5-5", "max"))
        self.manager.note_limit("claude-opus-5-5", self.now + datetime.timedelta(hours=3),
                                text="You've hit your session limit", limit_type="five_hour")
        self.assertEqual(self.manager.primary_out_until, until)
        self.now = until
        self.assertEqual(self.manager.model_now(), ("claude-fable-5-2", "high"))

    def test_cooldown_from_old_primary_does_not_follow_a_new_model(self):
        self.manager.note_limit("claude-fable-5-2", text="You've reached your Fable limit")
        self.write_policy(model="claude-fable-5-1", effort="medium")
        self.assertEqual(self.manager.model_now(), ("claude-fable-5-1", "medium"))

    def test_old_board_shared_failure_does_not_select_backup(self):
        board = self.root / chat.BOARD_REL
        board.parent.mkdir(parents=True, exist_ok=True)
        engine = {"on_fallback": True, "primary_model": "claude-fable-5-2",
                  "fallback_until": chat.iso(self.now + datetime.timedelta(hours=3)),
                  "fallback_reason": "撞到额度（five_hour）：You've hit your session limit"}
        board.write_text(json.dumps({"engine": engine}))
        self.assertEqual(self.manager.model_now(), ("claude-fable-5-2", "high"))
        engine["fallback_reason"] = "You've reached your Fable limit"
        board.write_text(json.dumps({"engine": engine}))
        self.assertEqual(self.manager.model_now(), ("claude-opus-5-5", "max"))

    def test_rejected_quota_with_empty_success_is_error_in_both_modes(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                job = self.job(hosted)
                self.feed(job, {"type": "rate_limit_event", "rate_limit_info": {
                    "status": "rejected", "rateLimitType": "five_hour", "resetsAt": 1794514800}})
                self.feed(job, {"type": "result", "subtype": "success", "is_error": False, "result": "",
                                "total_cost_usd": 0})
                self.assertTrue(job.is_error)
                self.assertEqual(job._final_status(0), "error")
                self.assertIn("额度", job.error_message)
                self.assertIsNone(self.manager.primary_out_until)

    def test_assistant_api_error_with_empty_success_is_error(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                job = self.job(hosted)
                self.feed(job, {"type": "assistant", "error": "rate_limit", "message": {
                    "content": [{"type": "text", "text": "You've reached your Fable limit"}]}})
                self.feed(job, {"type": "result", "subtype": "success", "result": "",
                                "api_error": "model_requires_usage_credits"})
                self.assertEqual(job._final_status(0), "error")
                if hosted:  # Full mode records each segment before the process exits.
                    self.assertEqual(self.manager.model_now(), ("claude-opus-5-5", "max"))

    def test_literal_quota_quote_in_success_is_not_an_api_rejection(self):
        job = self.job()
        self.feed(job, {"type": "result", "subtype": "success", "is_error": False,
                        "result": "The previous message said: You've hit your session limit"})
        self.assertEqual(job._final_status(0), "done")

    def test_allowed_rate_event_does_not_fail_a_successful_response(self):
        job = self.job()
        self.feed(job, {"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed_warning", "rateLimitType": "five_hour", "utilization": 0.9}})
        self.feed(job, {"type": "result", "subtype": "success", "result": "ok"})
        self.assertEqual(job._final_status(0), "done")

    def test_nested_shared_window_is_used_without_outer_reset(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                job = self.job(hosted)
                self.feed(job, {"type": "rate_limit_event", "rate_limit_info": {
                    "status": "rejected", "rateLimitType": "seven_day_overage_included",
                    "unifiedWindows": {"five_hour": {"status": "rejected", "resetsAt": 1794514800}}}})
                self.assertEqual(job.limit_type, "five_hour")
                self.assertEqual(job.limit_reset_at, datetime.datetime.fromtimestamp(1794514800))
                self.feed(job, {"type": "result", "subtype": "success", "api_error": "model_requires_usage_credits",
                                "result": "You've reached your Fable limit"})
                if not hosted:
                    job._finish(job._final_status(1))
                self.assertIsNone(self.manager.primary_out_until)
                self.assertEqual(self.manager.model_now(), ("claude-fable-5-2", "high"))

    def test_late_quota_window_keeps_success_and_does_not_taint_next_segment(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                job = self.job(hosted)
                self.feed(job, {"type": "result", "subtype": "success", "result": "done"})
                self.feed(job, {"type": "rate_limit_event", "rate_limit_info": {
                    "status": "rejected", "rateLimitType": "five_hour", "resetsAt": 1794514800}})
                self.assertEqual(job._final_status(0), "done")
                self.assertFalse(job.limit_rejected)
                self.assertEqual(self.manager.limit_type, "five_hour")
                self.assertEqual(self.manager.limit_reset_at, datetime.datetime.fromtimestamp(1794514800))
                if hosted:
                    self.feed(job, {"type": "system", "subtype": "init"})
                    self.feed(job, {"type": "result", "subtype": "success", "result": "next"})
                    self.assertEqual(job._final_status(0), "done")

    def test_weekly_failure_is_recorded_once_without_automatic_cli_retry(self):
        job = self.job()
        self.feed(job, {"type": "result", "subtype": "success", "is_error": True,
                        "api_error": "model_requires_usage_credits", "result": "You've reached your Fable limit"})
        job._finish(job._final_status(1))
        self.manager.record_reply.assert_called_once()
        self.assertEqual(job.status, "error")
        self.assertEqual(self.manager.model_now(), ("claude-opus-5-5", "max"))

    def test_same_conversation_cannot_start_two_jobs(self):
        room = {"key": "acl", "name": "ACL", "cwd": str(self.root)}
        opts = self.manager.defaults_now()
        turn = lambda *args: ("hello", {"text": "hello"})
        with mock.patch.object(self.manager, "claude_bin", return_value="/fake/claude"), \
                mock.patch.object(chat.Job, "start") as start:
            first = self.manager._launch(room, opts, turn)
            with self.assertRaises(chat.ChatError) as raised:
                self.manager._launch(room, opts, turn, conversation_id=first["conversation_id"])
            self.assertEqual(raised.exception.status, 409)
            self.assertEqual(start.call_count, 1)


if __name__ == "__main__":
    unittest.main()
