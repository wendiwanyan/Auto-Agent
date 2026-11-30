#!/usr/bin/env python3
"""代批：授权书把某个关卡交给引擎时，由这里替你登记批准。只由引擎调用，没有命令行入口。

三件事：
- Lean 陈述：确定性检查（位置、依赖、有 Satisfiable、能编译）过了，独立审查全部通过，才登记进 lean/approved.json
- 实验协议：批准脚本的校验、调参预算公平、host 段不出授权书，独立审查通过，才登记进 experiments/approved_protocols.json
- runner：从模板原样复制，配置过 worker.py 自己的校验，不出授权书写明的机器和目录

登记的记录和你亲手批的放在同一个文件里，但 approved_by 是 delegate:<轨道>:<项目>，另带 delegate{…}：
它不是你的批准，任何地方都不能写成"用户批准"。关卡（lean_gate、audit_runs）照样逐字核对哈希，代批不绕过它们。
"""

import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("AUTOPILOT_ROOT") or Path(__file__).resolve().parent.parent).resolve()
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import charter  # noqa: E402  同目录

EXPERIMENTS = ROOT / "experiments"
PROTOCOLS = EXPERIMENTS / "approved_protocols.json"
LEAN_DIR = ROOT / "lean"
STATEMENTS = LEAN_DIR / "approved.json"
TEMPLATE = ROOT / "hub" / "patches" / "runner-template"
RUNNER_FILES = ("remote.sh", "worker.py")
STATE = Path(os.environ.get("AUTOPILOT_STATE") or ROOT / "autopilot" / "state")
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
STATEMENT_FLAGS = {"--id", "--statement", "--proof-module", "--obligation", "--note"}
MAX_LEASE_HOURS = 72
LAKE_LIMIT_S = 20 * 60


class Refused(Exception):
    """代批被拒：问题列表在 args[0]。"""


def _engine_only() -> None:
    """只有引擎进程自己能登记。挡得住顺手的调用，挡不住刻意绕过；真正的保障是后面的关卡。"""
    if os.environ.get("AUTOPILOT_ENGINE_PID") != str(os.getpid()):
        raise Refused(["代批只能由引擎调用"])


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _stamp(info: dict, verdicts: list) -> dict:
    """写进批准记录的 delegate 段：哪份授权书、哪几份审查意见。"""
    return {"charter": info["key"], "charter_sha256": info["sha256"], "mode": info["mode"], "at": _now(),
            "verdicts": [{"reviewer": v.get("reviewer"), "turn": v.get("turn"), "sha256": v.get("sha256"),
                          "summary": str(v.get("summary") or "")[:300]} for v in verdicts]}


def _charter(key: str, gate: str) -> dict:
    """这个项目的授权书算数，而且它的轨道把这个关卡交给了代批。"""
    policy = charter.load_policy()
    info = charter.status(key, policy)
    if not info["ok"]:
        raise Refused([f"{key} 的授权书不算数：{info['problem']}"])
    how = policy["modes"][info["mode"]]["gates"].get(gate)
    if how not in ("delegate", "auto"):
        raise Refused([f"{policy['modes'][info['mode']]['label']}轨道里这一关不代批（{gate}：{how}），要用户本人批"])
    return info


# ---------- 实验协议 ----------

def protocol_candidate(ident: str) -> Path:
    """要批的那一份：改过的协议写在 protocol.next.json，第一次批的就是 protocol.json。"""
    folder = EXPERIMENTS / ident
    return folder / "protocol.next.json" if (folder / "protocol.next.json").is_file() else folder / "protocol.json"


def owns_protocol(data: dict, spec: dict) -> bool:
    """协议属于这份授权书：协议的 brief 在授权书的 briefs 里，或者授权书的 protocols 点了它的名。"""
    return spec.get("brief") in (data.get("briefs") or []) or spec.get("id") in (data.get("protocols") or [])


def host_problems(spec: dict, data: dict) -> list:
    """协议的 host 段出没出授权书。没有 host 段（只在本机跑）不用查。"""
    host = spec.get("host")
    if host is None:
        return []
    if not isinstance(host, dict):
        return ["host 段应该是对象"]
    allowed = next((h for h in data.get("hosts") or [] if h.get("alias") == host.get("alias")), None)
    if allowed is None:
        return [f"host 段的机器 {host.get('alias')!r} 不在授权书里"]
    found = []
    if allowed.get("gpus") and not set(host.get("gpus") or []) <= set(allowed["gpus"]):
        found.append(f"host 段要用卡 {host.get('gpus')}，授权书只给了 {allowed['gpus']}")
    if allowed.get("gpu_mem_gb") and (host.get("gpu_mem_gb") or 0) > allowed["gpu_mem_gb"]:
        found.append(f"host 段的显存上限 {host.get('gpu_mem_gb')} GB 超过授权书的 {allowed['gpu_mem_gb']} GB")
    if (host.get("max_parallel") or 1) > allowed.get("max_parallel", 1):
        found.append(f"host 段的并行数 {host.get('max_parallel')} 超过授权书的 {allowed.get('max_parallel', 1)}")
    missing = set(allowed.get("yield_to") or []) - set(host.get("yield_to") or [])
    if missing:
        found.append(f"host 段的让路名单少了授权书要求的 {'、'.join(sorted(missing))}")
    return found


def precheck_protocol(key: str, ident: str) -> dict:
    """确定性检查，不登记。返回 {ok, problems, sha256, file}。"""
    import approve_protocol  # tools/ 下冻结的批准脚本：只借它的校验函数
    if not IDENT.fullmatch(ident or ""):
        return {"ok": False, "problems": [f"协议编号不合规：{ident!r}"]}
    path = protocol_candidate(ident)
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "problems": [f"读不了协议文件 {path.relative_to(ROOT)}：{exc}"]}
    found = list(approve_protocol.validate(spec))
    if spec.get("id") != ident:
        found.append(f"协议里的 id 是 {spec.get('id')!r}，和目录名 {ident} 对不上")
    if not found:
        found += [f"基线的调参预算少于本方法：{line}" for line in approve_protocol.unequal_budgets(spec)]
    data, error = charter.read(key)
    if data is None:
        found.append(error)
    else:
        if not owns_protocol(data, spec):
            found.append("协议不属于这份授权书：protocol.json 的 brief 要指向授权书 briefs 里的简报")
        found += host_problems(spec, data)
    return {"ok": not found, "problems": found, "sha256": _sha(path), "file": str(path.relative_to(ROOT))}


def _set_frozen(path: Path, on: bool) -> None:
    """批准后的协议设成只读（macOS 的 chflags uchg）。别的系统上没有这个命令，就不设。"""
    try:
        subprocess.run(["chflags", "uchg" if on else "nouchg", str(path)], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def approve_protocol(key: str, ident: str, sha256: str, verdicts: list) -> dict:
    """登记协议。sha256 是审查时看到的那一版：登记的时候文件变了就拒绝。"""
    _engine_only()
    info = _charter(key, "protocol")
    check = precheck_protocol(key, ident)
    if not check["ok"]:
        raise Refused(check["problems"])
    if check["sha256"] != sha256:
        raise Refused(["协议在审查之后被改过，要重新审"])
    source = protocol_candidate(ident)
    target = EXPERIMENTS / ident / "protocol.json"
    if source != target:  # 改过的协议：审过的 next 换上去，旧的留在批准记录的 history 里
        _set_frozen(target, False)
        shutil.copyfile(source, target)
        source.unlink()
    manifest = json.loads(PROTOCOLS.read_text(encoding="utf-8")) if PROTOCOLS.is_file() else {"protocols": []}
    old = next((e for e in manifest["protocols"] if e.get("id") == ident), None)
    history = (old.get("history", []) + [{"sha256": old["sha256"], "approved_at": old["approved_at"],
                                           "approved_by": old.get("approved_by")}]) if old else []
    entry = {"id": ident, "file": str(target.relative_to(ROOT)), "sha256": _sha(target),
             "approved_by": f"delegate:{info['mode']}:{key}", "approved_at": datetime.date.today().isoformat(),
             "note": "引擎代批：不是用户本人批准", "history": history, "delegate": _stamp(info, verdicts)}
    manifest["protocols"] = [e for e in manifest["protocols"] if e.get("id") != ident] + [entry]
    _write_json(PROTOCOLS, manifest)
    _set_frozen(target, True)
    return entry


# ---------- Lean 陈述 ----------

def packet_args(packet: Path) -> dict:
    """从审批包里读批准命令的参数（和小镇审批台认的是同一组）。"""
    text = packet.read_text(encoding="utf-8")
    match = re.search(r"approve_statement\.py((?:[^\n]*\\\n)*[^\n]*)", text)
    if not match:
        raise Refused(["审批包里没有批准命令（approve_statement.py 那一段）"])
    tokens = shlex.split(match.group(1).replace("\\\n", " "))
    args, index = {"obligations": []}, 0
    while index < len(tokens):
        flag = tokens[index]
        if flag not in STATEMENT_FLAGS or index + 1 >= len(tokens):
            raise Refused([f"批准命令里有不认识的参数：{flag}"])
        value = tokens[index + 1]
        if flag == "--obligation":
            args["obligations"].append(value)
        else:
            args[flag[2:].replace("-", "_")] = value
        index += 2
    return args


def precheck_statement(args: dict, build: bool = True) -> dict:
    """确定性检查，不登记。返回 {ok, problems, frozen_files, obligations, sha256}。"""
    import lean_gate  # tools/ 下冻结的关卡：只借它算依赖和哈希的函数
    found = []
    for name in ("id", "statement", "proof_module"):
        if not args.get(name):
            found.append(f"批准命令缺 --{name.replace('_', '-')}")
    if found:
        return {"ok": False, "problems": found}
    if not IDENT.fullmatch(args["id"]):
        return {"ok": False, "problems": [f"编号不合规：{args['id']!r}"]}
    statement = (ROOT / args["statement"]).resolve()
    folder = LEAN_DIR / "AutoResearch" / "Statements"
    if not statement.is_file() or folder not in statement.parents:
        return {"ok": False, "problems": [f"陈述文件必须放在 {folder.relative_to(ROOT)} 下：{args['statement']}"]}
    obligations = []
    for item in args.get("obligations") or []:
        prop, sep, proof = item.partition("=")
        if not sep or not prop.strip() or not proof.strip():
            found.append(f"--obligation 的格式应为 命题=定理：{item}")
        obligations.append({"prop": prop.strip(), "proof": proof.strip()})
    if not obligations:
        found.append("至少要有一条 --obligation")
    if not any(o["prop"].endswith(".Satisfiable") for o in obligations):
        found.append("要有一条 <命题>.Satisfiable 的 obligation：证明假设不自相矛盾")
    closure = lean_gate.project_closure([lean_gate.module_name(statement)])
    outside = sorted(m for m in closure if not m.startswith("AutoResearch.Statements."))
    if outside:
        found.append(f"陈述只能依赖 Mathlib 和其他陈述模块，但它导入了：{'、'.join(outside)}")
    frozen = {}
    for module in sorted(closure):
        path = lean_gate.module_path(module)
        if not path.is_file():
            found.append(f"找不到模块 {module} 对应的文件")
        else:
            frozen[str(path.relative_to(LEAN_DIR))] = lean_gate.sha256(path)
    text = statement.read_text(encoding="utf-8")
    for word in ("sorry", "axiom ", "native_decide"):
        if re.search(rf"(?m)^(?!\s*--).*\b{re.escape(word.strip())}\b", text):
            found.append(f"陈述文件里不能出现 {word.strip()}")
    if not found and build and not os.environ.get("AUTOPILOT_SKIP_LAKE"):
        found += _build(lean_gate.module_name(statement))
    digest = hashlib.sha256(json.dumps(frozen, sort_keys=True).encode("utf-8")).hexdigest()
    return {"ok": not found, "problems": found, "frozen_files": frozen, "obligations": obligations, "sha256": digest}


def _build(module: str) -> list:
    """陈述模块要能编译。找不到 lake 时只提醒，不算失败：后面的 lean_gate 还会再查。"""
    lake = shutil.which("lake") or str(Path.home() / ".elan" / "bin" / "lake")
    if not Path(lake).is_file():
        return []
    try:
        done = subprocess.run([lake, "build", module], cwd=LEAN_DIR, capture_output=True, text=True, timeout=LAKE_LIMIT_S,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return [f"lake build {module} 超过 {LAKE_LIMIT_S // 60} 分钟没编完"]
    except OSError as exc:
        return [f"运行不了 lake：{exc}"]
    if done.returncode != 0:
        return [f"陈述模块编译不过：{(done.stdout + done.stderr).strip()[-400:]}"]
    return []


def approve_statement(key: str, args: dict, sha256: str, verdicts: list) -> dict:
    """登记陈述。sha256 是审查时那一版冻结文件的指纹。"""
    _engine_only()
    import lean_gate
    info = _charter(key, "statement")
    check = precheck_statement(args, build=False)  # 编译在审查之前查过了，这里只防文件在审查之后被改
    if not check["ok"]:
        raise Refused(check["problems"])
    if check["sha256"] != sha256:
        raise Refused(["陈述在审查之后被改过，要重新审"])
    toolchain, mathlib_rev = lean_gate.current_versions()
    manifest = json.loads(STATEMENTS.read_text(encoding="utf-8")) if STATEMENTS.is_file() else {"statements": []}
    entry = {"id": args["id"], "statement": str((ROOT / args["statement"]).resolve().relative_to(LEAN_DIR)),
             "proof_module": args["proof_module"], "obligations": check["obligations"],
             "frozen_files": check["frozen_files"], "toolchain": toolchain, "mathlib_rev": mathlib_rev,
             "approved_by": f"delegate:{info['mode']}:{key}", "approved_at": datetime.date.today().isoformat(),
             "note": "引擎代批：不是用户本人批准", "delegate": _stamp(info, verdicts)}
    manifest["statements"] = [e for e in manifest["statements"] if e.get("id") != args["id"]] + [entry]
    _write_json(STATEMENTS, manifest)
    return entry


# ---------- runner ----------

def setup_runner(key: str, ident: str) -> dict:
    """照 experiments/<协议>/runner.proposed.json 建 runner：模板原样复制，配置过校验，不出授权书。"""
    _engine_only()
    info = _charter(key, "runner")
    data = info["charter"]
    if not IDENT.fullmatch(ident or ""):
        raise Refused([f"协议编号不合规：{ident!r}"])
    folder = EXPERIMENTS / ident
    try:
        spec = json.loads((folder / "protocol.json").read_text(encoding="utf-8"))
        config = json.loads((folder / "runner.proposed.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused([f"读不了协议或 runner.proposed.json：{exc}"]) from None
    found = []
    if not owns_protocol(data, spec):
        found.append("协议不属于这份授权书")
    if not is_approved("protocol", ident):
        found.append("协议还没批准：先过协议那一关")
    host = spec.get("host") if isinstance(spec.get("host"), dict) else {}
    allowed = next((h for h in data.get("hosts") or [] if h.get("alias") == host.get("alias")), None)
    if not isinstance(config, dict):
        raise Refused(["runner.proposed.json 最外层应该是对象"])
    if config.get("protocol") != ident:
        found.append("runner 配置的 protocol 要等于协议编号")
    if config.get("driver") != "hub":
        found.append("runner 配置的 driver 要写 hub（交给自动化驾驶）")
    if not host or config.get("host") != host.get("alias"):
        found.append("runner 配置的 host 要和协议 host 段的 alias 一样")
    if allowed is None:
        found.append(f"机器 {host.get('alias')!r} 不在授权书里")
    elif str(allowed.get("workdir") or "").startswith("~"):
        found.append("授权书里这台机器的 workdir 是 ~/ 开头的：建 runner 要写成绝对路径")
    elif allowed.get("workdir"):
        root = str(config.get("remote_root") or "")
        if not (root == allowed["workdir"] or root.startswith(allowed["workdir"].rstrip("/") + "/")) or ".." in root.split("/"):
            found.append(f"remote_root 要在授权书给的工作目录 {allowed['workdir']} 下面")
    lease = config.get("lease_hours")
    if isinstance(lease, bool) or not isinstance(lease, (int, float)) or not 0 < lease <= MAX_LEASE_HOURS:
        found.append(f"lease_hours 要在 0 到 {MAX_LEASE_HOURS} 之间")
    wanted = {}
    for name in RUNNER_FILES:
        try:
            wanted[name] = (TEMPLATE / name).read_bytes()
        except OSError:
            found.append(f"模板里缺 {name}")
    if found:
        raise Refused(found)
    wanted["runner.json"] = (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with tempfile.TemporaryDirectory(prefix="autopilot-runner-") as tmp:  # 先在临时副本上过 worker.py 自己的校验
        trial = Path(tmp) / "experiments" / ident / "runner"
        trial.mkdir(parents=True)
        for name, blob in wanted.items():
            (trial / name).write_bytes(blob)
        done = subprocess.run([sys.executable, "-I", str(trial / "worker.py"), "shellvars"], capture_output=True, text=True,
                              timeout=30, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise Refused([f"runner.json 没过 worker.py 的校验：{(done.stdout + done.stderr).strip()[-400:]}"])
    target = folder / "runner"
    target.mkdir(exist_ok=True)
    backup = STATE / "backups" / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-runner-{ident}"
    for name, blob in wanted.items():
        old = target / name
        if old.is_file() and old.read_bytes() != blob:
            backup.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, backup / name)
        old.write_bytes(blob)
        if name.endswith(".sh"):
            old.chmod(0o755)
    return {"protocol": ident, "host": config["host"], "files": sorted(wanted), "by": f"delegate:{info['mode']}:{key}"}


# ---------- 查 ----------

def is_approved(kind: str, ident: str) -> bool:
    """这个编号现在登记着（协议还要求文件和登记的哈希一致）。"""
    try:
        if kind == "protocol":
            entries = json.loads(PROTOCOLS.read_text(encoding="utf-8")).get("protocols", [])
            entry = next((e for e in entries if e.get("id") == ident), None)
            return bool(entry) and _sha(ROOT / entry["file"]) == entry.get("sha256")
        entries = json.loads(STATEMENTS.read_text(encoding="utf-8")).get("statements", [])
        return any(e.get("id") == ident for e in entries)
    except (OSError, ValueError, KeyError, AttributeError):
        return False


def approver(kind: str, ident: str):
    """批准人：用户名，或者 delegate:<轨道>:<项目>。没登记返回 None。"""
    path, key = (PROTOCOLS, "protocols") if kind == "protocol" else (STATEMENTS, "statements")
    try:
        entry = next((e for e in json.loads(path.read_text(encoding="utf-8")).get(key, []) if e.get("id") == ident), None)
    except (OSError, ValueError, AttributeError):
        return None
    return entry.get("approved_by") if entry else None
