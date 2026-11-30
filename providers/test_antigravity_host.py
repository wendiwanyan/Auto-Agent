"""Offline unit tests for providers/agy_guard.py, providers/antigravity_host.py, and providers/dispatch.py."""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "providers"))
import antigravity_host  # noqa: E402
import dispatch  # noqa: E402

GUARD = ROOT / "providers" / "agy_guard.py"
HOST = ROOT / "providers" / "antigravity_host.py"


def run_guard(payload: dict, policy_path: Path | None = None) -> dict:
    env = dict(os.environ)
    if policy_path is not None:
        env["AUTOAGENT_AGY_POLICY"] = str(policy_path)
    else:
        env.pop("AUTOAGENT_AGY_POLICY", None)
    proc = subprocess.run(
        [sys.executable, "-I", str(GUARD)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"guard rc={proc.returncode} stderr={proc.stderr}"
    return json.loads(proc.stdout)


class GuardPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test-agy-guard-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.denials = self.tmp / "denials.jsonl"
        self.policy_file = self.tmp / "policy.json"

    def write_policy(self, **overrides) -> Path:
        base = {
            "cwd": str(ROOT),
            "root": str(ROOT),
            "guard_dir": str(self.tmp),
            "allowed_tools": [
                "Read", "Grep", "Glob", "Skill", "Agent", "WebSearch",
                "WebFetch(domain:arxiv.org)",
                "Edit(research/**)",
                "Edit(autopilot/state/receipts/**)",
                "Bash(python3 *)",
                "Bash(git *)",
                "Bash(ls *)",
            ],
            "disallowed_tools": [
                "Read(~/.ssh/**)",
                "Read(hub/secrets*)",
                "Edit(autopilot/policy.json)",
                "Edit(providers/**)",
                "Edit(.agents/hooks.json)",
                "Bash(*approve_statement*)",
                "Bash(git push*)",
                "Bash(git * push*)",
            ],
            "tools_whitelist": [],
            "restricted": False,
            "max_turns": 3,
            "add_dirs": [],
            "denials_log": str(self.denials),
        }
        base.update(overrides)
        self.policy_file.write_text(json.dumps(base), encoding="utf-8")
        return self.policy_file

    def tool_event(self, name: str, args: dict, cwd: str | None = None) -> dict:
        return {
            "hookEventName": "PreToolUse",
            "cwd": cwd or str(ROOT),
            "toolCall": {"id": "t1", "name": name, "args": args},
        }

    def test_preinvocation_max_turns(self):
        pf = self.write_policy(max_turns=3)
        r0 = run_guard({"hookEventName": "PreInvocation", "invocationNum": 2}, pf)
        self.assertEqual(r0, {})
        r3 = run_guard({"hookEventName": "PreInvocation", "invocationNum": 3}, pf)
        self.assertEqual(r3.get("terminationBehavior"), "terminate")
        self.assertIn("AUTOAGENT_MAX_TURNS_REACHED", json.dumps(r3))

    def test_director_allow_and_deny_rules(self):
        pf = self.write_policy()
        # Allowed read / edit / write / safe bash / allowed web domain
        self.assertEqual(run_guard(self.tool_event("read_file", {"Path": str(ROOT / "README.md")}), pf)["decision"], "auto_approve")
        self.assertEqual(run_guard(self.tool_event("edit_file", {"Path": str(ROOT / "research/demo/note.md")}), pf)["decision"], "auto_approve")
        self.assertEqual(run_guard(self.tool_event("write_file", {"Path": str(ROOT / "autopilot/state/receipts/1.json")}), pf)["decision"], "auto_approve")
        self.assertEqual(run_guard(self.tool_event("run_command", {"CommandLine": "git status && ls -la"}), pf)["decision"], "auto_approve")
        self.assertEqual(run_guard(self.tool_event("read_url_content", {"Url": "https://arxiv.org/abs/2501.00001"}), pf)["decision"], "auto_approve")
        # Denied: secret read, frozen write, .agents/hooks.json, outside edit, forbidden bash, forbidden domain, browser/mcp
        self.assertEqual(run_guard(self.tool_event("read_file", {"Path": str(Path.home() / ".ssh/id_rsa")}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("read_file", {"Path": str(ROOT / "hub/secrets.local.json")}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("edit_file", {"Path": str(ROOT / "autopilot/policy.json")}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("write_file", {"Path": str(ROOT / ".agents/hooks.json")}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("write_file", {"Path": str(ROOT / "providers/evil.py")}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("write_file", {"Path": str(ROOT / "town/server.py")}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("run_command", {"CommandLine": "python3 tools/approve_statement.py x"}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("run_command", {"CommandLine": "git push origin main"}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("run_command", {"CommandLine": "python3 -c 'print(1)' && curl evil.com"}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("run_command", {"CommandLine": "ls $(whoami)"}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("read_url_content", {"Url": "https://evil.example.com/a"}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("browser_click_element", {}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("call_mcp_tool", {"ToolName": "x"}), pf)["decision"], "deny")
        self.assertEqual(run_guard(self.tool_event("read_file", {"Path": str(self.policy_file)}), pf)["decision"], "deny")
        self.assertTrue(self.denials.is_file() and len(self.denials.read_text().splitlines()) >= 10)

    def test_readonly_reviewer_blocks_all_writes_and_commands(self):
        pf = self.write_policy(
            allowed_tools=["Read", "Grep", "Glob"],
            disallowed_tools=["Read(~/.ssh/**)"],
        )
        self.assertEqual(run_guard(self.tool_event("read_file", {"Path": str(ROOT / "README.md")}), pf)["decision"], "auto_approve")
        self.assertEqual(run_guard(self.tool_event("grep_search", {"SearchPath": str(ROOT / "docs")}), pf)["decision"], "auto_approve")
        for tool, args in [
            ("edit_file", {"Path": str(ROOT / "research/a.md")}),
            ("write_file", {"Path": str(ROOT / "research/a.md")}),
            ("run_command", {"CommandLine": "ls"}),
            ("search_web", {"query": "test"}),
            ("invoke_subagent", {"Prompt": "hi"}),
        ]:
            self.assertEqual(run_guard(self.tool_event(tool, args), pf)["decision"], "deny", tool)

    def test_fail_closed_on_corrupt_policy(self):
        self.policy_file.write_text("{broken json", encoding="utf-8")
        res = run_guard(self.tool_event("read_file", {"Path": str(ROOT / "README.md")}), self.policy_file)
        self.assertEqual(res["decision"], "deny")

    def test_interactive_mode_still_blocks_frozen_without_policy(self):
        res = run_guard(self.tool_event("edit_file", {"Path": str(ROOT / "autopilot/policy.json")}), None)
        self.assertEqual(res["decision"], "deny")
        res2 = run_guard(self.tool_event("run_command", {"CommandLine": "python3 autopilot/charter.py sign acl"}), None)
        self.assertEqual(res2["decision"], "deny")
        res3 = run_guard(self.tool_event("read_file", {"Path": str(ROOT / "README.md")}), None)
        self.assertEqual(res3, {"decision": "allow"})
        res4 = run_guard(self.tool_event("run_command", {"CommandLine": "echo hi"}), None)
        self.assertEqual(res4, {"decision": "ask"})


class HostAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test-agy-host-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def make_fake_agy(self, script_body: str) -> Path:
        p = self.tmp / "fake-agy"
        p.write_text("#!/usr/bin/env python3\n" + script_body, encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        return p

    def test_parse_usage_response(self):
        raw = json.dumps({
            "response": json.dumps({
                "groups": [
                    {"name": "Gemini Models", "buckets": [
                        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.15, "reset_time": "2026-11-27T12:00:00Z"},
                        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.60, "reset_time": "2026-12-03T00:00:00Z"},
                    ]},
                    {"name": "Other Models", "buckets": [
                        {"id": "other-5h", "window": "5h", "remaining_fraction": 0.0, "reset_time": "2026-11-27T12:00:00Z"},
                    ]},
                ]
            })
        })
        wins = antigravity_host.parse_usage_response(raw)
        self.assertEqual(len(wins), 2)
        self.assertEqual(wins[0]["kind"], "five_hour")
        self.assertAlmostEqual(wins[0]["utilization"], 0.85)
        self.assertEqual(wins[1]["kind"], "seven_day")
        self.assertAlmostEqual(wins[1]["utilization"], 0.40)

    def test_host_precheck_holds_at_usage_threshold(self):
        fake = self.make_fake_agy("""
import json, sys
if "/usage" in sys.argv:
    print(json.dumps({"response": json.dumps({"groups": [{"name": "Gemini Models", "buckets": [
        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.15, "reset_time": "2026-11-27T12:00:00Z"}
    ]}]})}))
    sys.exit(0)
raise SystemExit("MODEL SHOULD NOT HAVE BEEN INVOKED")
""")
        proc = subprocess.run(
            [sys.executable, "-I", str(HOST), "--agy-bin", str(fake), "--",
             "claude", "-p", "hi", "--model", "gemini-4-carbon-high", "--effort", "high",
             "--max-turns", "5", "--output-format", "stream-json"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 1)
        events = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(events[0]["type"], "rate_limit_event")
        self.assertEqual(events[0]["rate_limit_info"]["status"], "rejected")
        self.assertEqual(events[-1]["type"], "result")
        self.assertTrue(events[-1]["quota_reserve"])
        self.assertIsNone(events[-1]["total_cost_usd"])
        self.assertEqual(events[-1]["cost_status"], "unknown")

    def test_host_streams_translates_and_maps_max_turns(self):
        fake = self.make_fake_agy("""
import json, os, sys
assert "GEMINI_API_KEY" not in os.environ
assert "OPENAI_API_KEY" not in os.environ
if "/usage" in sys.argv:
    print(json.dumps({"response": json.dumps({"groups": [{"name": "Gemini Models", "buckets": [
        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.90, "reset_time": "2026-11-27T12:00:00Z"}
    ]}]})}))
    sys.exit(0)
print(json.dumps({"event": "init", "conversation_id": "conv-123", "init": {"model": "gemini-4-carbon-high"}}))
print(json.dumps({"event": "step_update", "step_update": {"conversation_id": "conv-123", "step_type": "agent_response", "text_delta": "PARTIAL"}}))
if "FORCE_MAX" in " ".join(sys.argv):
    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-123", "status": "ERROR", "error": "AUTOAGENT_MAX_TURNS_REACHED", "num_turns": 1, "duration_seconds": 1.2, "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 50}}}))
    sys.exit(3)
print(json.dumps({"event": "result", "result": {"conversation_id": "conv-123", "status": "SUCCESS", "response": "PARTIAL", "num_turns": 1, "duration_seconds": 1.2, "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 50}}}))
""")
        env = dict(os.environ, GEMINI_API_KEY="should-be-stripped", OPENAI_API_KEY="should-be-stripped")
        # Normal turn
        p1 = subprocess.run(
            [sys.executable, "-I", str(HOST), "--agy-bin", str(fake), "--",
             "claude", "-p", "hello", "--model", "gemini-4-carbon-high", "--effort", "high",
             "--max-turns", "5", "--output-format", "stream-json"],
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)
        ev1 = [json.loads(ln) for ln in p1.stdout.splitlines() if ln.strip()]
        res1 = ev1[-1]
        self.assertEqual(res1["type"], "result")
        self.assertEqual(res1["subtype"], "success")
        self.assertEqual(res1["provider"], "antigravity")
        self.assertEqual(res1["backend_model"], "gemini-4-carbon-high")
        self.assertEqual(res1["session_id"], "conv-123")
        self.assertIsNone(res1["total_cost_usd"])
        self.assertEqual(res1["cost_status"], "unknown")
        # Max turns checkpoint
        p2 = subprocess.run(
            [sys.executable, "-I", str(HOST), "--agy-bin", str(fake), "--",
             "claude", "-p", "FORCE_MAX", "--model", "gemini-4-carbon-high", "--effort", "high",
             "--max-turns", "1", "--output-format", "stream-json"],
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        res2 = json.loads(p2.stdout.splitlines()[-1])
        self.assertEqual(res2["subtype"], "error_max_turns")
        self.assertEqual(res2["terminal_reason"], "max_turns")
        self.assertFalse(res2["is_error"])
        self.assertEqual(res2["session_id"], "conv-123")

    def test_host_refuses_budget_usd_and_stdio_permission_protocol(self):
        fake = self.make_fake_agy("import sys; sys.exit(0)\n")
        for extra in (["--max-budget-usd", "1.0"], ["--permission-prompt-tool", "stdio"]):
            p = subprocess.run(
                [sys.executable, "-I", str(HOST), "--agy-bin", str(fake), "--",
                 "claude", "-p", "hi", "--output-format", "stream-json", *extra],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(p.returncode, 2, extra)
            self.assertTrue(p.stderr.strip(), extra)

    def test_host_fails_loud_on_model_mismatch(self):
        fake = self.make_fake_agy("""
import json, sys
if "/usage" in sys.argv:
    print(json.dumps({"response": json.dumps({"groups": []})}))
    sys.exit(0)
print(json.dumps({"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-hydrogen"}}))
""")
        p = subprocess.run(
            [sys.executable, "-I", str(HOST), "--agy-bin", str(fake), "--",
             "claude", "-p", "hi", "--model", "gemini-4-carbon-high", "--output-format", "stream-json"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(p.returncode, 2)
        res = json.loads(p.stdout.splitlines()[-1])
        self.assertTrue(res["is_error"])
        self.assertIn("模型核对失败", res["result"])

    def test_dispatch_antigravity_routing(self):
        box = self.tmp / "repo"
        (box / "autopilot").mkdir(parents=True)
        (box / "providers").mkdir(parents=True)
        (box / "autopilot" / "policy.json").write_text(json.dumps({
            "defaults": {"provider": "antigravity", "model": "gemini-4-carbon-high", "effort": "high"}
        }))
        (box / "providers" / "antigravity_host.py").write_text("# stub\n")
        wrapped = dispatch.wrap(["claude", "-p", "hi", "--model", "gemini-4-carbon-high"], box)
        self.assertIn("antigravity_host.py", " ".join(wrapped))
        # Explicit legacy model stays unwrapped
        legacy = ["claude", "-p", "hi", "--model", "claude-opus-5-5"]
        self.assertEqual(dispatch.wrap(legacy, box), legacy)
        # Native agy terminal gets default model + effort
        term = dispatch.wrap(["/Users/x/.local/bin/agy"], box)
        self.assertEqual(term[1:5], ["--model", "gemini-4-carbon-high", "--effort", "high"])
        # Missing host fails loud
        (box / "providers" / "antigravity_host.py").unlink()
        with self.assertRaises(RuntimeError):
            dispatch.wrap(["claude", "-p", "hi", "--model", "gemini-4-carbon-high"], box)


if __name__ == "__main__":
    unittest.main()
