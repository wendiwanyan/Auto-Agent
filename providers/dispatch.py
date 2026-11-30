"""Select the model transport without changing host tools or permission arguments."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def policy_defaults(root=ROOT):
    policy = Path(root) / "autopilot/policy.json"
    if not policy.is_file():
        return {}
    data = json.loads(policy.read_text(encoding="utf-8"))
    return data.get("defaults") or {} if isinstance(data, dict) else {}


def provider_name(root=ROOT):
    return str(policy_defaults(root).get("provider") or "claude")


def enabled(root=ROOT):
    return provider_name(root) in ("codex", "antigravity")


def _flag_value(command, flag):
    if flag in command:
        idx = command.index(flag)
        if idx + 1 < len(command):
            return command[idx + 1]
    return None


def wrap(command, root=ROOT):
    defaults = policy_defaults(root)
    provider = str(defaults.get("provider") or "claude")
    if provider == "claude":
        return list(command)

    default_model = defaults.get("model") or ""
    default_effort = defaults.get("effort") or "high"
    prog = Path(command[0]).name if command else ""
    explicit_model = _flag_value(command, "--model")

    if provider == "antigravity":
        script = Path(root) / "providers/antigravity_host.py"
        if not script.is_file():
            raise RuntimeError("Antigravity host is missing; refusing legacy fallback")
        if str(script) in command:
            return list(command)
        # Native `agy` terminal invocation: ensure default model/effort are attached.
        if prog == "agy":
            extra = []
            if "--model" not in command and default_model:
                extra += ["--model", default_model]
            if "--effort" not in command and default_effort:
                extra += ["--effort", default_effort]
            return [command[0], *extra, *command[1:]]
        # Only wrap Claude CLI host commands (leave explicit codex or unrelated binaries alone).
        if prog != "claude":
            return list(command)
        # Preserve an explicit manual selection of a legacy non-Gemini model.
        if explicit_model and explicit_model != default_model and not explicit_model.startswith("gemini-"):
            return list(command)
        return [sys.executable, "-I", str(script), "--", *command]

    if provider == "codex":
        script = Path(root) / "providers/codex_host.py"
        if not script.is_file():
            raise RuntimeError("Codex relay is missing; refusing to use a Claude model")
        if str(script) in command:
            return list(command)
        if prog == "codex":
            model = default_model or "gpt-6.2-astra"
            return [command[0], "--model", model, "-c", f'model_reasoning_effort="{default_effort}"', *command[1:]]
        # Preserve an explicit manual selection of a legacy model.
        if explicit_model and explicit_model != default_model:
            return list(command)
        return [sys.executable, "-I", str(script), "--", *command]

    return list(command)


def wrap_terminal(command, root=ROOT):
    """Keep the login shell/PTY contract; replace only its host command payload."""
    command = list(command)
    if not enabled(root):
        return command
    if 'exec "$@"' in command:
        index = command.index('exec "$@"') + 2  # shell's $0 precedes the payload
        return command[:index] + wrap(command[index:], root)
    return wrap(command, root)
