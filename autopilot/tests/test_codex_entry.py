"""Exercise the real hub dispatch and one engine turn without calling a model."""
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


class CodexEntryTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        root = self.box.root
        policy = json.loads((root / "autopilot/policy.json").read_text())
        policy["defaults"] = {"provider": "codex", "model": "gpt-6.1-sol", "effort": "xhigh",
                              "fallback": None, "ultracode": False}
        self.box.put("autopilot/policy.json", json.dumps(policy))
        self.box.put("providers/dispatch.py", (REPO / "providers/dispatch.py").read_bytes())
        # Only the model transport is a fake. The engine and hub dispatch are real.
        self.box.put("providers/codex_host.py", '''import json,os,sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
assert sys.argv[1]=="--"
argv=sys.argv[2:]
(root/"fake/wrapped.json").write_text(json.dumps(argv))
os.execv(argv[0],argv)
''')
        name = "codex_entry_" + uuid.uuid4().hex
        spec = importlib.util.spec_from_file_location(name, root / "hub/hub.py")
        self.hub = importlib.util.module_from_spec(spec)
        sys.modules[name] = self.hub
        self.addCleanup(sys.modules.pop, name, None)
        spec.loader.exec_module(self.hub)

    def test_hub_default_entry_preserves_all_host_arguments(self):
        command = ["claude", "-p", "test", "--model", "gpt-6.1-sol", "--effort", "xhigh",
                   "--allowedTools", "Read", "--disallowedTools", "Write", "--max-turns", "8"]
        wrapped = self.hub.model_command(command)
        self.assertIn(str(self.box.root / "providers/codex_host.py"), wrapped)
        self.assertEqual(wrapped[wrapped.index("--") + 1:], command)

    def test_engine_first_codex_turn_reaches_host_and_records_receipt(self):
        self.box.plan()
        self.box.once()
        calls = self.box.calls()
        self.assertEqual(len(calls), 1)
        args = calls[0]["argv"]
        self.assertEqual(args[args.index("--model") + 1], "gpt-6.1-sol")
        self.assertEqual(args[args.index("--effort") + 1], "xhigh")
        self.assertTrue((self.box.root / "fake/wrapped.json").is_file())
        self.assertEqual(self.box.rows("select status from turns")[0]["status"], "done")
        self.assertEqual(self.box.board()["engine"]["provider"], "codex")

    def test_missing_codex_transport_fails_without_legacy_fallback(self):
        (self.box.root / "providers/codex_host.py").unlink()
        with self.assertRaisesRegex(RuntimeError, "missing"):
            self.hub.model_command(["claude", "--model", "gpt-6.1-sol"])

    def test_explicit_manual_legacy_selection_is_preserved(self):
        command = ["claude", "--model", "claude-opus-5-5", "--effort", "max"]
        self.assertEqual(self.hub.model_command(command), command)

    def test_native_codex_terminal_uses_sol_xhigh(self):
        wrapped = self.hub.model_command(["/opt/homebrew/bin/codex", "--sandbox", "read-only"])
        self.assertEqual(wrapped[1:5], ["--model", "gpt-6.1-sol", "-c", 'model_reasoning_effort="xhigh"'])


if __name__ == "__main__":
    unittest.main()
