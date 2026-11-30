"""额度分类和单轮边界：只用内存流/假的模型结果，不调用真实 CLI。"""

import datetime
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hubsandbox import Sandbox, basic_rules


class QuotaScopeTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.cleanup)
        self.hub = self.box.load()
        self.hub.notify = mock.Mock()
        self.conn = self.hub.connect()
        self.addCleanup(self.conn.close)
        self.rules = basic_rules()
        self.rule = self.rules['rules'][1]
        self.rule.update(model='claude-fable-5-2', effort='high',
                         fallback_model='claude-opus-5-5', fallback_effort='max')
        self.future = (datetime.datetime.now() + datetime.timedelta(hours=3)).isoformat(timespec='seconds')

    def limited(self, kind, text='session limit', cost=0, usage=None):
        return self.hub.Result(False, text, True, cost=cost, limit_until=self.future,
                               limit_kind=kind, usage=usage)

    def run_queued(self, first):
        self.box.add_task(self.conn, '模型', 'queued')
        second = self.hub.Result(True, '做完了', cost=0.1)
        with mock.patch.object(self.hub, 'run_claude', side_effect=[first, second]) as run:
            self.assertTrue(self.hub.run_next(self.conn, self.rules))
        return run

    def test_shared_window_never_switches_model(self):
        run = self.run_queued(self.limited('five_hour', "You've reached your Fable limit"))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.hub.kv_get(self.conn, 'claude_limit_until'), self.future)

    def test_generic_weekly_window_does_not_assume_model_scope(self):
        self.assertEqual(self.run_queued(self.limited('seven_day')).call_count, 1)

    def test_shared_weekly_scope_overrides_model_wording(self):
        self.assertEqual(self.run_queued(self.limited('seven_day', "You've reached your Fable limit")).call_count, 1)

    def test_unknown_scope_does_not_switch(self):
        self.assertEqual(self.run_queued(self.limited(None)).call_count, 1)

    def test_explicit_model_limit_without_work_can_switch(self):
        run = self.run_queued(self.limited('seven_day_overage_included', "You've reached your Fable limit"))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[1]['model'], 'claude-opus-5-5')

    def test_model_limit_after_partial_work_does_not_restart(self):
        run = self.run_queued(self.limited('seven_day_overage_included', "You've reached your Fable limit", cost=1.2))
        self.assertEqual(run.call_count, 1)

    def test_zero_cost_with_real_usage_still_does_not_restart(self):
        run = self.run_queued(self.limited('seven_day_overage_included', "You've reached your Fable limit", usage={'output_tokens': 100}))
        self.assertEqual(run.call_count, 1)

    def run_stream(self, lines, **rule):
        def child(command, out, err, seconds, settled):
            for line in lines:
                out.write((json.dumps(line) + '\n').encode())
            out.flush()
            return 'exited', 0
        with mock.patch.object(self.hub, 'run_child', side_effect=child) as run:
            event = {'subject': 'test', 'source': 'manual', 'type': 'model', 'summary': '', 'link': ''}
            result = self.hub.run_claude({'id': 77}, {**self.rule, **rule}, event, self.rules)
        return result, run

    def test_rejected_event_with_empty_success_is_not_success(self):
        reset = datetime.datetime.fromisoformat(self.future).timestamp()
        result, _ = self.run_stream([
            {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected', 'rateLimitType': 'five_hour', 'resetsAt': reset}},
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 0, 'total_cost_usd': 0, 'result': ''},
        ])
        self.assertFalse(result.ok)
        self.assertEqual((result.limit_kind, result.limit_until), ('five_hour', self.future))

    def test_rejected_event_without_final_result_keeps_unknown_cost(self):
        result, _ = self.run_stream([{'type': 'rate_limit_event', 'rate_limit_info': {
            'status': 'rejected', 'rateLimitType': 'five_hour', 'resetsAt': datetime.datetime.fromisoformat(self.future).timestamp()}}])
        self.assertEqual((result.ok, result.cost, result.cost_status, result.limit_kind), (False, None, 'unknown', 'five_hour'))

    def test_shared_rejection_has_priority_over_model_window(self):
        reset = datetime.datetime.fromisoformat(self.future).timestamp()
        stream = self.hub.StreamLog(self.box.dir / 'unused')
        stream.feed(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {
            'status': 'rejected', 'rateLimitType': 'seven_day_overage_included', 'resetsAt': reset + 100,
            'unifiedWindows': {'five_hour': {'status': 'rejected', 'resetsAt': reset}}}}).encode())
        self.assertEqual((stream.reset_kind, stream.reset_at), ('five_hour', reset))

    def test_nested_shared_reset_without_outer_reset_is_recognized(self):
        reset = datetime.datetime.fromisoformat(self.future).timestamp()
        stream = self.hub.StreamLog(self.box.dir / 'unused')
        stream.feed(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {
            'status': 'rejected', 'rateLimitType': 'seven_day_overage_included',
            'unifiedWindows': {'five_hour': {'status': 'rejected', 'resetsAt': reset}}}}).encode())
        self.assertEqual((stream.reset_kind, stream.reset_at), ('five_hour', reset))

    def test_all_shared_rejections_must_reset_before_next_call(self):
        reset = datetime.datetime.fromisoformat(self.future).timestamp()
        stream = self.hub.StreamLog(self.box.dir / 'unused')
        stream.feed(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {
            'status': 'rejected', 'rateLimitType': 'five_hour', 'resetsAt': reset,
            'unifiedWindows': {'seven_day': {'status': 'rejected', 'resetsAt': reset + 86400}}}}).encode())
        stream.feed(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {
            'status': 'rejected', 'rateLimitType': 'five_hour', 'resetsAt': reset}}).encode())
        self.assertEqual((stream.reset_kind, stream.reset_at), ('seven_day', reset + 86400))

    def test_report_quoting_previous_limit_is_success(self):
        result, _ = self.run_stream([{'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 3,
            'total_cost_usd': 1, 'result': "任务完成。报告引用先前错误：You've hit your session limit。"}])
        self.assertTrue(result.ok)
        self.assertIsNone(result.limit_until)

    def test_late_shared_limit_preserves_completed_work_but_holds_next_task(self):
        reset = datetime.datetime.fromisoformat(self.future).timestamp()
        result, _ = self.run_stream([
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 3, 'total_cost_usd': 1,
             'result': '完成了这次任务'},
            {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected', 'rateLimitType': 'five_hour', 'resetsAt': reset}},
        ])
        self.assertTrue(result.ok)
        self.assertEqual(result.limit_until, self.future)
        run = self.run_queued(result)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.hub.kv_get(self.conn, 'claude_limit_until'), self.future)

    def test_warning_preserves_success_and_reserves_next_automatic_task(self):
        reset = datetime.datetime.fromisoformat(self.future).timestamp()
        result, _ = self.run_stream([
            {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed_warning', 'rateLimitType': 'five_hour',
             'resetsAt': reset, 'utilization': 0.9}},
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'total_cost_usd': 1, 'result': '完成'},
        ])
        self.assertTrue(result.ok)
        self.run_queued(result)
        self.assertEqual(self.hub.kv_get(self.conn, 'claude_limit_until'), self.future)
        self.assertIsNotNone(self.hub.claude_hold_reason(self.conn, self.rules))

    def test_window_high_water_mark_survives_lower_late_events_and_tasks(self):
        reset = datetime.datetime.fromisoformat(self.future).timestamp()
        stream = self.hub.StreamLog(self.box.dir / 'unused')
        for used in (0.85, 0.7):
            stream.feed(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {
                'status': 'allowed_warning', 'rateLimitType': 'five_hour', 'resetsAt': reset, 'utilization': used}}).encode())
        self.assertEqual(stream.window['utilization'], 0.85)
        self.hub.record_usage_reserve(self.conn, stream.window, self.rules)
        self.hub.record_usage_reserve(self.conn, {'resets_at': reset, 'utilization': 0.6}, self.rules)
        self.hub.record_usage_reserve(self.conn, {'resets_at': reset - 1, 'utilization': 0.99}, self.rules)
        kept = json.loads(self.hub.kv_get(self.conn, 'claude:usage_window'))
        self.assertEqual(kept, {'resets_at': reset, 'utilization': 0.85})

    def test_max_turns_is_passed_and_never_reported_as_complete(self):
        result, run = self.run_stream([{'type': 'result', 'subtype': 'error_max_turns', 'is_error': False,
                                        'total_cost_usd': 0.5, 'session_id': 'keep-me', 'result': ''}], max_turns=40)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index('--max-turns') + 1], '40')
        self.assertFalse(result.ok)
        self.assertIn('keep-me', result.summary)

    def test_engine_shared_reserve_holds_automatic_hub_tasks(self):
        board = self.box.root / 'autopilot/state/board.json'
        board.parent.mkdir(parents=True)
        board.write_text(json.dumps({'engine': {'hold_until': self.future, 'hold_reason': '五小时已用80%'}}))
        self.assertIn('80%', self.hub.claude_hold_reason(self.conn, self.rules))
        board.write_text(json.dumps({'engine': {'fallback_until': self.future, 'hold_until': None}}))
        self.assertIsNone(self.hub.claude_hold_reason(self.conn, self.rules))

    def test_expired_or_malformed_engine_board_does_not_hold(self):
        board = self.box.root / 'autopilot/state/board.json'
        board.parent.mkdir(parents=True)
        for text in ('bad json', json.dumps({'engine': {'hold_until': '2000-01-01T00:00:00'}})):
            board.write_text(text)
            self.assertIsNone(self.hub.claude_hold_reason(self.conn, self.rules))


if __name__ == '__main__':
    unittest.main()
