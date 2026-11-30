"""Offline tests: fake Codex client, real HTTP/SSE, and original frozen hook."""
import copy
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_host as host
import dispatch


class FakeClient:
    calls = []
    def __init__(self, work, binary, **kwargs):
        self.last_limits = {"rateLimits": {"primary": {"usedPercent": 30, "windowDurationMins": 300, "resetsAt": 1900000000}}}
        self.closed = False
    def start(self, system, tools):
        self.calls.append((system, tools))
        return {"model": host.MODEL, "effort": host.EFFORT, "sandbox": {"type": "readOnly"}}
    def infer(self, inputs, disconnected, on_delta, on_tick, output_schema=None):
        self.inputs = inputs
        on_delta("你好")
        return {"content": [{"type": "text", "text": "你好"}], "stop_reason": "end_turn",
                "usage": {"inputTokens": 20, "cachedInputTokens": 5, "outputTokens": 3},
                "rate_limits": self.last_limits, "trace": ["turn/completed"]}
    def close(self):
        self.closed = True


class TranslationTests(unittest.TestCase):
    def test_tool_schema_and_full_conversation_are_preserved(self):
        payload = {"system": "Do not modify frozen files", "messages": [{"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "x"}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "evidence"}]}],
                   "tools": [{"name": "Read", "description": "Read only", "input_schema": {"type": "object", "properties": {"file_path": {"type": "string"}}}}]}
        before = copy.deepcopy(payload)
        system, tools, inputs = host.translate(payload)
        self.assertEqual(payload, before)
        self.assertEqual(system, payload["system"])
        self.assertEqual(tools[0]["inputSchema"], payload["tools"][0]["input_schema"])
        self.assertIn('"tool_use_id":"a"', inputs[0]["text"])
        self.assertIn("evidence", inputs[0]["text"])

    def test_remote_image_is_not_an_unguarded_fetch(self):
        with self.assertRaises(ValueError):
            host.translate({"messages": [{"content": [{"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}}]}]})

    def test_unknown_server_tool_fails_closed(self):
        with self.assertRaises(ValueError):
            host.translate({"tools": [{"name": "computer", "type": "computer_unsafe"}]})

    def test_tool_choice_none_exposes_no_dynamic_tools(self):
        self.assertEqual(host.translate({"tools": [{"name": "Bash"}], "tool_choice": {"type": "none"}})[1], [])

    def test_web_search_is_not_executed_as_a_local_tool(self):
        self.assertEqual(host.translate({"tools": [{"name": "web_search", "type": "web_search_20250305"}]})[1], [])

    def test_usage_does_not_double_count_cached_input(self):
        self.assertEqual(host.anthropic_usage({"inputTokens": 100, "cachedInputTokens": 30, "outputTokens": 8}),
                         {"input_tokens": 70, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 30, "output_tokens": 8})

    def test_window_duration_controls_classification(self):
        event = host.rate_event({"rateLimits": {"primary": {"usedPercent": 81, "windowDurationMins": 10080, "resetsAt": 1900000000}}}, True)
        self.assertEqual(event["rate_limit_info"]["rateLimitType"], "seven_day")
        self.assertEqual(event["rate_limit_info"]["utilization"], .81)
        self.assertNotIn("five_hour", event["rate_limit_info"]["unifiedWindows"])

    def test_unknown_window_is_not_invented(self):
        self.assertIsNone(host.rate_event({"rateLimits": {"primary": {"usedPercent": 100, "resetsAt": 1900000000}}}))


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aa-relay-test-")
        self.patch = patch.object(host, "Client", FakeClient)
        self.patch.start()
        self.server = host.Relay(self.tmp.name, "private-test-token", "unused")
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        FakeClient.calls = []
    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.patch.stop()
        self.tmp.cleanup()
    def post(self, payload, token="private-test-token", origin=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json", "x-api-key": token}
        if origin:
            headers["Origin"] = origin
        connection.request("POST", "/v1/messages", json.dumps(payload), headers)
        response = connection.getresponse()
        result = response.status, response.read().decode()
        connection.close()
        return result
    def test_missing_credentials_do_not_start_a_model(self):
        self.assertEqual(self.post({"messages": []}, "bad")[0], 403)
        self.assertEqual(FakeClient.calls, [])
    def test_browser_origin_is_rejected_even_with_token(self):
        self.assertEqual(self.post({"messages": []}, origin="https://example.com")[0], 403)
        self.assertEqual(FakeClient.calls, [])
    def test_live_sse_protocol_and_unicode(self):
        status, body = self.post({"stream": True, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(status, 200)
        events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
        self.assertEqual(events[0]["type"], "message_start")
        self.assertEqual(events[-1]["type"], "message_stop")
        self.assertEqual(sum(e.get("delta", {}).get("text", "").count("你好") for e in events), 1)
        self.assertEqual(events[-2]["usage"]["input_tokens"], 15)
    def test_plain_json_protocol(self):
        status, body = self.post({"messages": []})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["content"][0]["text"], "你好")
    def test_tool_choice_is_enforced(self):
        status, body = self.post({"messages": [], "tools": [{"name": "Read"}], "tool_choice": {"type": "any"}})
        self.assertEqual(status, 403)
    def test_automatic_reserve_line_stops_before_inference(self):
        self.server.automatic, self.server.threshold = True, .2
        status, body = self.post({"messages": []})
        self.assertEqual(status, 403)
        self.assertIn("quota reserve", body)
    def test_credentials_are_only_per_host_transport(self):
        env = host.host_env({"ANTHROPIC_API_KEY": "real-key", "CLAUDE_CODE_USE_BEDROCK": "1"}, self.server)
        self.assertEqual(env["ANTHROPIC_API_KEY"], "real-key")
        self.assertIn("X-AutoAgent-Relay-Token: private-test-token", env["ANTHROPIC_CUSTOM_HEADERS"])
        self.assertNotIn("CLAUDE_CODE_USE_BEDROCK", env)
        self.assertEqual(env["CLAUDE_CODE_SUBAGENT_MODEL"], host.MODEL)


class DispatchAndGuardTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent.parent
    def test_original_permission_arguments_survive_wrapping(self):
        command = ["/opt/homebrew/bin/claude", "-p", "x", "--allowedTools", "Read", "--disallowedTools", "Bash"]
        wrapped = dispatch.wrap(command, self.root)
        self.assertEqual(wrapped[wrapped.index("--") + 1:], command)
        expected = "antigravity_host.py" if dispatch.provider_name(self.root) == "antigravity" else "codex_host.py"
        self.assertIn(expected, wrapped[2])
    def test_login_shell_keeps_its_exec_contract(self):
        command = ["/bin/zsh", "-l", "-c", 'exec "$@"', "claude", "/opt/homebrew/bin/claude", "--resume", "native-host-session"]
        wrapped = dispatch.wrap_terminal(command, self.root)
        self.assertEqual(wrapped[:5], command[:5])
        self.assertEqual(wrapped[-3:], command[-3:])
    def test_frozen_hook_denies_new_provider_source(self):
        result = subprocess.run([sys.executable, "-I", str(self.root / "tools/protect_frozen.py")],
            input=json.dumps({"tool_name": "Write", "cwd": str(self.root), "tool_input": {"file_path": str(self.root / "providers/new.py")}}),
            capture_output=True, text=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})
        self.assertEqual(result.returncode, 2)
    def test_frozen_hook_still_denies_human_only_actions(self):
        for command in ["python3 tools/approve_statement.py demo", "python3 tools/approve_protocol.py demo", "python3 autopilot/charter.py sign demo", "python3 autopilot/engine.py answer 1 yes", "python3 autopilot/updates/test/apply-user.py", "zsh autopilot/updates/test/apply-user.command"]:
            result = subprocess.run([sys.executable, "-I", str(self.root / "tools/protect_frozen.py")],
                input=json.dumps({"tool_name": "Bash", "cwd": str(self.root), "tool_input": {"command": command}}),
                capture_output=True, text=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})
            self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
