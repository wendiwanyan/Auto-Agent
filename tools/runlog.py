#!/usr/bin/env python3
"""实验运行记账：每次运行（正式、调参、探索）都往账本追加一条记录。

账本是 experiments/<协议编号>/ 下的 runs*.jsonl，每行一条 JSON，带 prev 字段（上一行的哈希）。
中间任何一行被删除或改动，tools/audit_runs.py 都能发现。

实验脚本里这样用：

    import sys
    sys.path.insert(0, "<项目根目录>/tools")
    from runlog import Run

    with Run("demo-gd-rate", "rate-vs-step", "eta_L=0.25", seed=0, config={"steps": 400}) as run:
        run.metrics["rate"] = measure()

kind 有三种：
- final：正式运行，计入结果。协议必须已批准，实验、组和种子都必须是协议里写好的
- tune：调参运行，计入调参预算，不计入结果。协议必须已批准
- explore：协议批准之前的探索，不计入结果

运行中抛出异常时记为 failed（异常照常抛出），被 Ctrl-C 中断时记为 interrupted。
"""

import datetime
import fcntl
import hashlib
import json
import math
import os
import socket
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENTS = ROOT / "experiments"
MANIFEST = EXPERIMENTS / "approved_protocols.json"
GENESIS = "0" * 64
KINDS = ("final", "tune", "explore")
# 95% 双侧 t 分布临界值，下标是自由度减 1
T95 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
       2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
       2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def protocol_dir(protocol_id: str) -> Path:
    return EXPERIMENTS / protocol_id


def approved_entry(protocol_id: str):
    if not MANIFEST.is_file():
        return None
    for entry in json.loads(MANIFEST.read_text(encoding="utf-8")).get("protocols", []):
        if entry["id"] == protocol_id:
            return entry
    return None


def load_protocol(protocol_id: str, require_approved: bool = True) -> dict:
    """读取协议。require_approved 时要求协议已批准，且文件和批准时一致。"""
    path = protocol_dir(protocol_id) / "protocol.json"
    if require_approved:
        entry = approved_entry(protocol_id)
        if entry is None:
            raise RuntimeError(f"协议 {protocol_id} 还没有批准，只能做 explore 运行")
        if sha256_file(path) != entry["sha256"]:
            raise RuntimeError(f"协议文件 {path.relative_to(ROOT)} 在批准后被改动过")
    return json.loads(path.read_text(encoding="utf-8"))


def code_hash(protocol_id: str) -> str:
    """实验代码的哈希：协议目录下 code/ 里的全部文件，加上正在运行的脚本。"""
    files = sorted(p for p in (protocol_dir(protocol_id) / "code").rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts)
    script = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
    if script is not None and script.is_file() and script not in files:
        files.append(script)
    digest = hashlib.sha256()
    for path in files:
        name = path.relative_to(ROOT) if ROOT in path.parents else path
        digest.update(str(name).encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def ledger_path(protocol_id: str) -> Path:
    name = os.environ.get("RUNLOG_LEDGER", "runs.jsonl")
    if not (name.startswith("runs") and name.endswith(".jsonl") and "/" not in name):
        raise ValueError(f"RUNLOG_LEDGER 必须形如 runs-<机器名>.jsonl：{name}")
    return protocol_dir(protocol_id) / name


def clean(value):
    """转成能写进 JSON 的值：numpy 类型转成 Python 类型，NaN 和无穷转成字符串。"""
    if type(value).__module__.startswith("numpy") and hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


def append_record(path: Path, record: dict) -> None:
    """把一条记录追加到账本并接上哈希链。多个进程同时写时用文件锁排队。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        lines = [line.rstrip("\n") for line in fh if line.strip()]
        record = dict(record, prev=sha256_bytes(lines[-1].encode("utf-8")) if lines else GENESIS)
        fh.seek(0, os.SEEK_END)
        fh.write(json.dumps(clean(record), ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


class Run:
    """一次运行。离开 with 块时，不论成功与否都会写进账本。"""

    def __init__(self, protocol: str, experiment: str, arm: str, seed: int, kind: str = "final", config=None):
        if kind not in KINDS:
            raise ValueError(f"kind 只能是 {'、'.join(KINDS)}：{kind}")
        protocol_sha = None
        if kind != "explore":
            spec = load_protocol(protocol)
            exp = next((e for e in spec["experiments"] if e["id"] == experiment), None)
            if exp is None:
                raise ValueError(f"协议 {protocol} 里没有实验 {experiment}")
            if arm not in {a["name"] for a in exp["arms"]}:
                raise ValueError(f"实验 {experiment} 里没有组 {arm}")
            if kind == "final" and seed not in exp["seeds"]:
                raise ValueError(f"种子 {seed} 不在协议里；正式运行只能用协议规定的种子 {exp['seeds']}")
            protocol_sha = approved_entry(protocol)["sha256"]
        self.metrics = {}
        self.path = ledger_path(protocol)
        self.record = {
            "run_id": f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}",
            "protocol": protocol,
            "protocol_sha256": protocol_sha,
            "experiment": experiment,
            "arm": arm,
            "seed": seed,
            "kind": kind,
            "config": config or {},
            "code_sha256": code_hash(protocol),
            "host": socket.gethostname(),
            "started_at": now(),
        }

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            status = "success"
        elif issubclass(exc_type, KeyboardInterrupt):
            status = "interrupted"
        else:
            status = "failed"
        self.record.update(status=status, ended_at=now(), metrics=self.metrics,
                           error=None if exc is None else repr(exc)[:500])
        append_record(self.path, self.record)
        return False


def read_ledgers(protocol_id: str):
    """读取协议目录下的全部账本并检查哈希链。

    返回 (记录列表, 问题列表, {账本文件名: 每行哈希的列表})。
    """
    records, problems, chains = [], [], {}
    for path in sorted(protocol_dir(protocol_id).glob("runs*.jsonl")):
        prev, chain = GENESIS, []
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            digest = sha256_bytes(line.encode("utf-8"))
            chain.append(digest)
            try:
                record = json.loads(line)
            except ValueError:
                problems.append(f"{path.name} 第 {lineno} 行不是合法的 JSON")
                prev = digest
                continue
            if record.get("prev") != prev:
                problems.append(f"{path.name} 第 {lineno} 行接不上哈希链：它前面的记录被删除、改动或调换过")
            prev = digest
            record["_where"] = f"{path.name}:{lineno}"
            records.append(record)
        chains[path.name] = chain
    return records, problems, chains


def select_final(spec: dict, records: list, approved_sha: str) -> dict:
    """按审计规则，挑出每个实验用来报告结果的正式运行。

    - 只认当前批准版本的协议；旧版协议下的运行单独列出
    - 同一实验只用最新一版代码的运行；旧版代码的运行记为已被取代
    - 同一版代码里，同一组、同一种子只能成功一次；多次成功视为挑结果
    """
    selected = {}
    for exp in spec["experiments"]:
        finals = [r for r in records if r.get("kind") == "final" and r.get("experiment") == exp["id"]]
        old_protocol = [r for r in finals if r.get("protocol_sha256") != approved_sha]
        finals = [r for r in finals if r.get("protocol_sha256") == approved_sha]
        latest = max(finals, key=lambda r: r.get("ended_at", ""))["code_sha256"] if finals else None
        current = [r for r in finals if r.get("code_sha256") == latest]
        successes = {}
        for r in current:
            if r.get("status") == "success":
                successes.setdefault((r.get("arm"), r.get("seed")), []).append(r)
        selected[exp["id"]] = {
            "code_sha256": latest,
            "runs": {key: runs[0] for key, runs in successes.items()},
            "duplicates": {key: runs for key, runs in successes.items() if len(runs) > 1},
            "failed": [r for r in current if r.get("status") != "success"],
            "superseded": [r for r in finals if r.get("code_sha256") != latest],
            "old_protocol": old_protocol,
            "missing": [(a["name"], s) for a in exp["arms"] for s in exp["seeds"] if (a["name"], s) not in successes],
        }
    return selected


def finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def summarize(values: list) -> dict:
    """均值、样本标准差和 95% 置信区间（t 分布）。只有一个值时区间为 NaN。"""
    n = len(values)
    mean = sum(values) / n if n else float("nan")
    std = math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1)) if n > 1 else 0.0
    t = T95[n - 2] if 2 <= n <= len(T95) + 1 else 1.96
    half = t * std / math.sqrt(n) if n > 1 else float("nan")
    return {"n": n, "mean": mean, "std": std, "low": mean - half, "high": mean + half}
