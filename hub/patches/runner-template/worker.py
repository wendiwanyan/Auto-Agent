#!/usr/bin/env python3
"""协议 runner 的 worker：本机和服务器共用这一份，只用标准库（Python 3.8 及以上）。

位置：experiments/<协议编号>/runner/worker.py（从 hub/patches/runner-template/ 复制，由你冻结）。
本机的 remote.sh 用它读配置、做本机检查；sync 之后它也在服务器的
<remote_root>/experiments/<协议编号>/runner/ 下，由 remote.sh 经 ssh 调用。

子命令：
  shellvars                 （本机）打印 remote.sh 要用的配置，制表符分隔
  check-param <值>          （本机）参数只收 ^[A-Za-z0-9_.-]{1,64}$，并且不能以 . 或 - 开头
  local-check <动作>        （本机）协议已批准且没改动、host 段、驾驶员、本机的 portfolio/STOP_ALL
  admit                     （服务器，只读）准入检查
  start <作业名> <凭据>     （服务器）准入通过后登记或续上租约，在后台起一个 worker，马上返回
  loop <作业名> <租约号>    （服务器，由 start 起）逐个认领运行；每次认领前查租约、STOP、让路名单和资源
  status                    （服务器，只读）租约、worker、进度、让路状态，打印 JSON（不含服务器路径）
  alive                     （服务器，只读）打印还活着的 worker 数
  snapshot                  （服务器）在账本的共享锁下把它复制成 control/ledger-snapshot.jsonl，fetch 拉这一份
  present                   （服务器，只读）列出可以拉回本机的东西
  adopt-snapshot            （本机）拉回的账本快照只追加、没删改时，才替换本机的账本
  halt / unhalt             （服务器，只给你用）放上 / 拿掉本协议的 STOP

准入线（设计文档 §4.7）：起作业后这张卡至少还空 6 GiB；卡上别人的占用不超过 12 GiB；主机可用内存不少于 16 GiB；
开机至少 10 分钟；没有让路名单里的进程；项目自己的停止开关不在；没超过协议的并行数。协议 host 段只能把这些改得更严。
worker 只管自己的进程：不给任何别的进程发信号（查活只读 /proc，os.kill(pid, 0) 只是探测、不发信号），
不 pip install，只写本协议在服务器上的目录。显存上限由入口脚本按 GPU_MEM_GB 自己守，worker 只在认领前查空闲显存。
"""

import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent          # .../experiments/<协议编号>/runner
PDIR = HERE.parent                              # .../experiments/<协议编号>
PROTOCOL = PDIR.name
ROOT = PDIR.parent.parent                       # 本机是项目根目录；服务器上是 remote_root
CONTROL = PDIR / "control"                      # 租约、STOP、认领记录、worker 状态
LOGS = PDIR / "logs"
PROC = Path("/proc")
NVIDIA_SMI = "nvidia-smi"

SAFE = re.compile(r"[A-Za-z0-9_.-]{1,64}", re.ASCII)
SAFE_PATH = re.compile(r"/[A-Za-z0-9_./-]{1,255}", re.ASCII)
ENV_KEY = re.compile(r"[A-Z_][A-Z0-9_]{0,63}", re.ASCII)
RESERVED = {"code", "runner", "control", "logs", "cache"}
HEADROOM_GB = 6.0        # 起作业后这张卡至少还空这么多
OTHERS_MAX_GB = 12.0     # 这张卡上别人的占用不超过这么多
HOST_MEM_MIN_GB = 16.0   # 主机可用内存至少这么多
MIN_UPTIME_S = 600       # 机器开机至少 10 分钟
MAX_LEASE_HOURS = 72
DROP_ENV = ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY", "SSH_AUTH_SOCK", "DISPLAY")  # 运行用不着，也不该带进去
NEWLINE = b"\n"
IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", re.ASCII)
ABS_PATH = re.compile(r"(?<![A-Za-z0-9_.-])/[A-Za-z0-9_.~@%+=:-]+(?:/[A-Za-z0-9_.~@%+=:-]+)*/?", re.ASCII)


class Problem(Exception):
    """检查没通过：消息直接给人看。"""


# ---------- 小工具 ----------

def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(path: Path, data) -> None:
    """先写临时文件再改名，读的一方不会读到写了一半的文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))


class locked:
    """control/.lock 上的排他锁：登记租约、起 worker、改 worker 登记时都先拿它。"""

    def __enter__(self):
        CONTROL.mkdir(parents=True, exist_ok=True)
        self.handle = open(str(CONTROL / ".lock"), "a")
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        self.handle.close()
        return False


def safe_param(value: str) -> bool:
    return isinstance(value, str) and bool(SAFE.fullmatch(value)) and not value.startswith((".", "-"))


def number(value, default):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def scrub(text):
    """status 里给人看的说明去掉绝对路径和 IP：status 会被拉回本机、显示在小镇里。"""
    if not isinstance(text, str):
        return text
    return ABS_PATH.sub("<路径>", IPV4.sub("<IP>", text))


def load_runlog():
    sys.path.insert(0, str(ROOT / "tools"))
    import runlog  # noqa: E402  只在需要时导入：本机和服务器上都是 ROOT/tools/runlog.py
    return runlog


# ---------- 配置、协议和 host 段 ----------

def valid_path(value) -> bool:
    return (isinstance(value, str) and bool(SAFE_PATH.fullmatch(value)) and "/../" not in value + "/"
            and "//" not in value)


def load_config() -> dict:
    """读 runner.json 并逐项校验。不接受环境变量覆盖任何设置。"""
    if not safe_param(PROTOCOL):
        raise Problem("协议目录名只能用字母、数字、_ . -，不能以 . 或 - 开头")
    cfg = read_json(HERE / "runner.json")
    if not isinstance(cfg, dict):
        raise Problem("runner/runner.json 不存在或不是合法的 JSON")
    bad = []
    if cfg.get("protocol") != PROTOCOL:
        bad.append(f"protocol 要写成目录名 {PROTOCOL}")
    if not safe_param(cfg.get("host")):
        bad.append("host 要写 ssh 别名（字母、数字、_ . -）")
    for key in ("remote_root", "python"):
        if not valid_path(cfg.get(key)):
            bad.append(f"{key} 要写服务器上的绝对路径（字母、数字、_ . - /，不能有 ..）")
    root = cfg.get("remote_root")
    if isinstance(root, str) and (Path(root).name != PROTOCOL or Path(root).parent.name != "hub"):
        bad.append(f"remote_root 要写成 <服务器上的工作区>/hub/{PROTOCOL}，STOP_ALL 放在它的上一级 hub/ 里")
    if not isinstance(cfg.get("entry"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.py", cfg["entry"], re.ASCII):
        bad.append("entry 要写 code/ 下的入口脚本名，例如 run_one.py")
    ledger = cfg.get("ledger")
    if not safe_param(ledger) or not re.fullmatch(r"runs-[A-Za-z0-9_-]+\.jsonl", ledger):
        bad.append("ledger 要写成 runs-<机器名>.jsonl")
    outputs = cfg.get("outputs", [])
    if not isinstance(outputs, list) or not all(safe_param(o) and o not in RESERVED and not o.startswith("runs")
                                                for o in outputs):
        bad.append("outputs 要写协议目录下的结果目录名列表，不能用 code、runner、control、logs、cache")
    hours = cfg.get("lease_hours")
    if not isinstance(hours, (int, float)) or isinstance(hours, bool) or not 0 < hours <= MAX_LEASE_HOURS:
        bad.append(f"lease_hours 要在 0 到 {MAX_LEASE_HOURS} 之间")
    if not isinstance(cfg.get("yield_to", []), list) or not all(isinstance(p, str) and p.strip()
                                                               for p in cfg.get("yield_to", [])):
        bad.append("yield_to 要写进程命令行里的关键字列表，例如 [\"other_train\"]")
    stops = cfg.get("stop_files", [])
    if not isinstance(stops, list) or not all(valid_path(p) for p in stops):
        bad.append("stop_files 要写服务器上的绝对路径列表，例如项目自己的 queue/STOP")
    env = cfg.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(k, str) and ENV_KEY.fullmatch(k) and isinstance(v, str)
                                            and "\n" not in v and "\0" not in v for k, v in env.items()):
        bad.append("env 要写 {\"大写变量名\": \"字符串\"}")
    wrapper = cfg.get("wrapper", [])
    if not isinstance(wrapper, list) or not all(isinstance(w, str) and (valid_path(w) or re.fullmatch(
            r"[A-Za-z0-9_.=:%-]{1,128}", w, re.ASCII)) for w in wrapper):
        bad.append("wrapper 要写命令前缀列表，例如 [\"/path/gpu_ns_exec.sh\"]")
    if cfg.get("driver") not in ("hub", "session", "user"):
        bad.append("driver 只能是 hub、session 或 user")
    if not isinstance(cfg.get("active"), bool):
        bad.append("active 要写 true 或 false")
    if bad:
        raise Problem("runner.json 有问题：" + "；".join(bad))
    return cfg


def approved_spec():
    """协议已批准，并且文件和批准时一致；返回（协议内容，批准的哈希）。"""
    runlog = load_runlog()
    entry = runlog.approved_entry(PROTOCOL)
    if entry is None:
        raise Problem("协议还没有批准（experiments/approved_protocols.json 里没有它）")
    path = PDIR / "protocol.json"
    if not path.is_file() or runlog.sha256_file(path) != entry["sha256"]:
        raise Problem("protocol.json 和批准时不一致，要你重新批准")
    return json.loads(path.read_text(encoding="utf-8")), entry["sha256"]


def host_section(spec: dict, cfg: dict) -> dict:
    """协议的 host 段：只用这里写明的机器、卡、显存上限和并行数。"""
    host = spec.get("host")
    if not isinstance(host, dict):
        raise Problem("协议没有 host 段：runner 只在协议写明的机器和卡上起作业")
    if host.get("alias") != cfg["host"]:
        raise Problem(f"协议 host 段写的机器是 {host.get('alias')!r}，runner.json 写的是 {cfg['host']!r}")
    device = host.get("device", "cuda")
    if device not in ("cuda", "cpu"):
        raise Problem("host 段的 device 只能是 cuda 或 cpu")
    gpus = host.get("gpus", [])
    if device == "cuda" and (not isinstance(gpus, list) or not gpus or not all(
            isinstance(g, int) and not isinstance(g, bool) and g >= 0 for g in gpus)):
        raise Problem("host 段要用 gpus 写明能用哪几张卡，例如 [0]")
    mem = number(host.get("gpu_mem_gb"), 0.0)
    if device == "cuda" and mem <= 0:
        raise Problem("host 段要用 gpu_mem_gb 写明每个进程的显存上限")
    parallel = host.get("max_parallel")
    if not isinstance(parallel, int) or isinstance(parallel, bool) or parallel < 1:
        raise Problem("host 段要用 max_parallel 写明最多几个并行进程")
    extra = host.get("yield_to", [])
    patterns = list(cfg.get("yield_to", [])) + [p for p in (extra if isinstance(extra, list) else [])
                                                 if isinstance(p, str) and p.strip()]
    return {"device": device, "gpus": gpus if device == "cuda" else [], "gpu_mem_gb": mem, "max_parallel": parallel,
            "headroom_gb": max(HEADROOM_GB, number(host.get("gpu_headroom_gb"), 0.0)),
            "others_max_gb": min(OTHERS_MAX_GB, number(host.get("others_max_gb"), OTHERS_MAX_GB)),
            "host_mem_min_gb": max(HOST_MEM_MIN_GB, number(host.get("host_mem_min_gb"), 0.0)),
            "yield_to": sorted(set(patterns))}


# ---------- 服务器上的只读探测（/proc 和 nvidia-smi） ----------

def proc_text(*parts):
    try:
        return PROC.joinpath(*parts).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def boot_id():
    text = proc_text("sys", "kernel", "random", "boot_id")
    return text.strip() if text else None


def uptime_s():
    text = proc_text("uptime")
    try:
        return float(text.split()[0]) if text else None
    except (ValueError, IndexError):
        return None


def mem_available_gb():
    for line in (proc_text("meminfo") or "").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024 / 1024
    return None


def proc_stat(pid: int):
    """（父进程号，进程组号）。"""
    text = proc_text(str(pid), "stat")
    if not text or ")" not in text:
        return None
    fields = text.rsplit(")", 1)[1].split()
    try:
        return int(fields[1]), int(fields[2])
    except (ValueError, IndexError):
        return None


def processes():
    """（进程号，命令行）。读不到 /proc 时抛 Problem：读不到就不起作业。"""
    try:
        entries = [p for p in PROC.iterdir() if p.name.isdigit()]
    except OSError:
        raise Problem("读不到进程列表（/proc），不起作业")
    out = []
    for entry in entries:
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        out.append((int(entry.name), raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()))
    return out


def own_lineage() -> set:
    pids, pid = {os.getpid()}, os.getpid()
    for _ in range(64):
        stat = proc_stat(pid)
        if not stat or stat[0] <= 1:
            break
        pid = stat[0]
        pids.add(pid)
    return pids


def yield_matches(patterns) -> int:
    """命令行里带让路关键字的进程数（不算自己和自己的上级进程）。只数个数，不记命令行。"""
    if not patterns:
        return 0
    mine = own_lineage()
    return sum(1 for pid, cmd in processes() if pid not in mine and any(p in cmd for p in patterns))


def our_pids() -> set:
    """本协议的进程：工作目录在本协议目录下。"""
    out = set()
    for pid, _ in processes():
        try:
            cwd = os.readlink(str(PROC / str(pid) / "cwd"))
        except OSError:
            continue
        if cwd == str(PDIR) or cwd.startswith(str(PDIR) + "/"):
            out.add(pid)
    return out


def gpu_info() -> dict:
    """{卡号: {"used": GiB, "total": GiB, "apps": [(进程号, GiB)]}}。nvidia-smi 不正常时抛 Problem。"""
    def query(*args):
        try:
            r = subprocess.run([NVIDIA_SMI, *args, "--format=csv,noheader,nounits"], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Problem(f"nvidia-smi 运行失败：{exc.__class__.__name__}")
        if r.returncode != 0:
            raise Problem(f"nvidia-smi 退出码 {r.returncode}")
        return [[c.strip() for c in line.split(",")] for line in r.stdout.splitlines() if line.strip()]

    cards, by_uuid = {}, {}
    try:
        for index, gid, used, total in query("--query-gpu=index,uuid,memory.used,memory.total"):
            cards[int(index)] = {"used": float(used) / 1024, "total": float(total) / 1024, "apps": []}
            by_uuid[gid] = int(index)
        for gid, pid, used in query("--query-compute-apps=gpu_uuid,pid,used_memory"):
            if gid in by_uuid:
                cards[by_uuid[gid]]["apps"].append((int(pid), float(used) / 1024))
    except ValueError:
        raise Problem("看不懂 nvidia-smi 的输出")
    return cards


def gpu_problem(host: dict, card: int, me: str = None):
    """这张卡能不能再起一个本协议的进程；能起时返回 None。me 是正在问的 worker 自己（认领下一个运行时），不算在内。
    刚起的 worker 还没把模型读进显存，nvidia-smi 看不出来，所以本协议在这张卡上每个活着的 worker 都按显存上限预留。"""
    cards = gpu_info()
    if card not in cards:
        return f"没有 {card} 号卡"
    info, ours = cards[card], our_pids()
    free = info["total"] - info["used"]
    others = info["used"] - sum(gib for pid, gib in info["apps"] if pid in ours)
    need = host["gpu_mem_gb"] + host["headroom_gb"]
    if free < need:
        return f"{card} 号卡空闲 {free:.1f} GiB，不到上限加余量 {need:.1f} GiB"
    if others > host["others_max_gb"]:
        return f"{card} 号卡上别人占了 {others:.1f} GiB，超过 {host['others_max_gb']:.0f} GiB"
    mates = sum(1 for w in alive_workers() if w.get("card") == card and w.get("job") != me)
    room = info["total"] - others - mates * host["gpu_mem_gb"]
    if room < need:
        return f"{card} 号卡上已有本协议的 {mates} 个 worker，按上限预留后只剩 {room:.1f} GiB，不到上限加余量 {need:.1f} GiB"
    return None


# ---------- 租约、STOP、worker 登记 ----------

def read_lease():
    lease = read_json(CONTROL / "lease.json")
    return lease if isinstance(lease, dict) else None


def lease_problem(lease, sha: str, lease_id: str = None):
    """租约能不能用；能用时返回 None。机器重启过就作废，不自动重起。"""
    if lease is None:
        return "没有租约"
    if lease_id is not None and lease.get("lease_id") != lease_id:
        return "租约已经换过"
    if lease.get("protocol_sha256") != sha:
        return "租约登记的协议版本和现在批准的不一致"
    if lease.get("boot_id") != boot_id():
        return "机器重启过，租约作废"
    if time.time() >= number(lease.get("expires_epoch"), 0):
        return "租约到期"
    return None


def stop_problem(cfg: dict):
    """三种停止开关：本协议的 STOP（halt）、服务器上的 STOP_ALL、项目自己的停止文件（runner.json 的 stop_files）。"""
    if (CONTROL / "STOP").exists():
        return "本协议的 STOP 在（halt）"
    if (ROOT.parent / "STOP_ALL").exists():
        return "服务器上的 STOP_ALL 在"
    if any(Path(p).exists() for p in cfg.get("stop_files", [])):
        return "项目自己的停止开关在（runner.json 的 stop_files）"
    return None


def worker_records():
    out = []
    for path in sorted((CONTROL / "workers").glob("*.json")):
        info = read_json(path)
        if isinstance(info, dict):
            out.append(info)
    return out


def worker_alive(info: dict) -> bool:
    """只看这个进程还在不在、是不是本协议的 worker；不发任何信号（kill 0 只是探测）。"""
    pid = info.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or info.get("state") == "exited":
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    cmd = proc_text(str(pid), "cmdline")
    return cmd is None or ("worker.py" in cmd and str(info.get("job")) in cmd)


def alive_workers(lease_id: str = None) -> list:
    return [w for w in worker_records() if worker_alive(w) and (lease_id is None or w.get("lease_id") == lease_id)]


# ---------- 运行计划和认领 ----------

def plan(spec: dict) -> list:
    return [(e["id"], a["name"], s) for e in spec["experiments"] for a in e["arms"] for s in e["seeds"]]


def done_units(sha: str, cfg: dict):
    """（当前这版代码下已经成功的正式运行，当前代码的哈希）。代码哈希用 runlog 自己的算法，和运行时记账的一致。"""
    runlog = load_runlog()
    records, problems, _ = runlog.read_ledgers(PROTOCOL)
    if problems:
        raise Problem("账本的哈希链有问题，不起作业：" + problems[0])
    saved = sys.argv[:]
    try:
        sys.argv = [str(PDIR / "code" / cfg["entry"])]
        current = runlog.code_hash(PROTOCOL)
    finally:
        sys.argv = saved
    return {(r.get("experiment"), r.get("arm"), r.get("seed")) for r in records
            if r.get("kind") == "final" and r.get("status") == "success"
            and r.get("protocol_sha256") == sha and r.get("code_sha256") == current}, current


def claims_dir(lease_id: str, code_sha: str) -> Path:
    """认领记录按（租约，代码版本）分开：代码改了，同一份租约里的运行要按新代码重跑。"""
    return CONTROL / "claims" / lease_id / code_sha[:12]


def claim_file(lease_id: str, code_sha: str, unit) -> Path:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{unit[0]}.{unit[1]}.s{unit[2]}", flags=re.ASCII)[:80]
    digest = hashlib.sha1(json.dumps(list(unit)).encode("utf-8")).hexdigest()[:8]
    return claims_dir(lease_id, code_sha) / f"{slug}-{digest}.json"


def try_claim(lease_id: str, code_sha: str, unit, job: str):
    """原子地认领一个运行（O_EXCL）：同一份租约、同一版代码里，一个运行只会被一个 worker 认领一次。"""
    path = claim_file(lease_id, code_sha, unit)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"unit": list(unit), "job": job, "pid": os.getpid(), "claimed_at": now_iso()}, fh,
                  ensure_ascii=False)
    return path


# ---------- 准入 ----------

def admission(cfg: dict):
    """返回（检查列表，上下文）。检查项是 (名称, 是否通过, 说明)。只读。"""
    checks = []

    def add(name, ok, detail):
        checks.append((name, bool(ok), detail))

    try:
        spec, sha = approved_spec()
        host = host_section(spec, cfg)
    except Problem as exc:
        add("协议", False, str(exc))
        return checks, None
    add("协议", True, "已批准，文件和批准时一致；有 host 段")
    add("位置", Path(cfg["remote_root"]).resolve() == ROOT, "worker.py 在 runner.json 写的 remote_root 下")
    add("驾驶员", cfg["driver"] == "hub", f"runner.json 的 driver 是 {cfg['driver']}，只有 hub 才能由中台起作业")
    stop = stop_problem(cfg)
    add("STOP", stop is None, stop or "没有 STOP、STOP_ALL 和项目自己的停止开关")
    up = uptime_s()
    add("开机时间", up is not None and up >= MIN_UPTIME_S,
        "读不到开机时间" if up is None else f"已开机 {up / 60:.0f} 分钟（至少 {MIN_UPTIME_S // 60} 分钟）")
    try:
        matches = yield_matches(host["yield_to"])
        add("让路名单", matches == 0, f"{'、'.join(host['yield_to']) or '（空）'}：{matches} 个进程")
    except Problem as exc:
        add("让路名单", False, str(exc))
    mem = mem_available_gb()
    add("主机内存", mem is not None and mem >= host["host_mem_min_gb"],
        "读不到可用内存" if mem is None else f"可用 {mem:.1f} GiB（至少 {host['host_mem_min_gb']:.0f} GiB）")
    card = None
    if host["device"] == "cpu":
        add("显卡", True, "这个协议只用 CPU")
    else:
        reasons = []
        for candidate in host["gpus"]:
            try:
                problem = gpu_problem(host, candidate)
            except Problem as exc:
                problem = str(exc)
            if problem is None:
                card = candidate
                break
            reasons.append(problem)
        add("显卡", card is not None, f"用 {card} 号卡" if card is not None else "；".join(reasons))
    lease = read_lease()
    valid = lease if lease_problem(lease, sha) is None else None
    if valid:
        live = alive_workers(valid["lease_id"])
        add("并行数", len(live) < host["max_parallel"], f"这份租约下在跑 {len(live)} 个，上限 {host['max_parallel']}")
    else:
        stale = alive_workers()
        add("旧作业", not stale, f"上一份租约还有 {len(stale)} 个 worker 没退出" if stale else "没有旧作业在跑")
    try:
        done, _ = done_units(sha, cfg)
        units = plan(spec)
        left = [u for u in units if u not in done]
        add("账本", True, f"当前代码下已完成 {len(units) - len(left)}/{len(units)} 个运行")
    except Problem as exc:
        add("账本", False, str(exc))
        left = []
    return checks, {"spec": spec, "sha": sha, "host": host, "card": card, "lease": valid, "left": left}


def print_checks(checks) -> bool:
    for name, ok, detail in checks:
        print(f"[{'通过' if ok else '失败'}] {name}：{detail}")
    return all(ok for _, ok, _ in checks)


# ---------- 子命令 ----------

def cmd_shellvars(args) -> int:
    cfg = load_config()
    print("\t".join([cfg["host"], cfg["remote_root"], cfg["python"], cfg["ledger"], ",".join(cfg.get("outputs", []))]))
    return 0


def cmd_check_param(args) -> int:
    if len(args) == 1 and safe_param(args[0]):
        return 0
    print("参数不合格：只收字母、数字、_ . -，1 到 64 个字符，不能以 . 或 - 开头", file=sys.stderr)
    return 2


def cmd_local_check(args) -> int:
    """本机这一侧的检查，打印每一项。"""
    action = args[0] if args else ""
    checks = []
    try:
        cfg = load_config()
        checks.append(("runner.json", True, f"机器 {cfg['host']}，驾驶员 {cfg['driver']}"))
        spec, _ = approved_spec()
        checks.append(("协议", True, "已批准，文件和批准时一致"))
        host = host_section(spec, cfg)
        checks.append(("host 段", True, f"{host['device']}，卡 {host['gpus'] or '无'}，每个进程显存上限 "
                                       f"{host['gpu_mem_gb']} GiB，最多 {host['max_parallel']} 个并行"))
    except Problem as exc:
        checks.append(("配置和协议", False, str(exc)))
        print_checks(checks)
        return 1
    if action in ("preflight", "start"):
        checks.append(("驾驶员", cfg["driver"] == "hub",
                       "driver 是 hub" if cfg["driver"] == "hub" else f"driver 是 {cfg['driver']}，中台不能起作业"))
        stop_all = ROOT / "portfolio" / "STOP_ALL"
        checks.append(("STOP_ALL", not stop_all.exists(),
                       "本机有 portfolio/STOP_ALL，不起新作业" if stop_all.exists() else "本机没有 portfolio/STOP_ALL"))
    return 0 if print_checks(checks) else 1


def cmd_admit(args) -> int:
    checks, _ = admission(load_config())
    return 0 if print_checks(checks) else 1


def spawn_loop(cfg: dict, job: str, lease_id: str) -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    command = ["nice", "-n", "19"] + (["ionice", "-c", "3"] if shutil.which("ionice") else [])
    command += [cfg["python"], "-I", str(HERE / "worker.py"), "loop", job, lease_id]
    with open(str(LOGS / f"{job}.log"), "ab") as log:
        proc = subprocess.Popen(command, cwd=str(PDIR), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True, close_fds=True)
    return proc.pid


def cmd_start(args) -> int:
    if len(args) != 2 or not all(safe_param(a) for a in args):
        print("用法：start <作业名> <凭据>，参数只收字母、数字、_ . -", file=sys.stderr)
        return 2
    job, ref = args
    cfg = load_config()
    with locked():  # 同一时间只有一个 start 在登记租约、起 worker
        checks, ctx = admission(cfg)
        ok = print_checks(checks)
        if not ok or ctx is None:
            print(json.dumps({"ok": False, "reason": "准入检查没通过，没有起作业"}, ensure_ascii=False))
            return 1
        if not ctx["left"]:
            print(json.dumps({"ok": False, "reason": "当前代码下全部运行都已完成，没有要起的作业"}, ensure_ascii=False))
            return 1
        worker_file = CONTROL / "workers" / f"{job}.json"
        if worker_file.exists() or (LOGS / f"{job}.log").exists():
            print(json.dumps({"ok": False, "reason": f"作业名 {job} 已经用过，换一个"}, ensure_ascii=False))
            return 1
        stamp, hours = time.time(), float(cfg["lease_hours"])
        lease = ctx["lease"]
        if lease is None:  # 没有能用的租约：新登记一份
            lease = {"lease_id": uuid.uuid4().hex[:8], "protocol": PROTOCOL, "protocol_sha256": ctx["sha"],
                     "boot_id": boot_id(), "issued_at": now_iso(), "max_parallel": ctx["host"]["max_parallel"],
                     "gpu_mem_gb": ctx["host"]["gpu_mem_gb"], "refs": []}
            action = "issue"
        else:  # 新卡片批准的 start：续上同一份租约
            action = "extend"
        lease["expires_epoch"] = max(number(lease.get("expires_epoch"), 0), stamp + hours * 3600)
        lease["expires_at"] = datetime.datetime.fromtimestamp(lease["expires_epoch"]).astimezone().isoformat(
            timespec="seconds")
        lease["refs"].append({"ref": ref, "job": job, "action": action, "at": now_iso()})
        write_json(CONTROL / "lease.json", lease)
        write_json(worker_file, {"job": job, "ref": ref, "lease_id": lease["lease_id"], "card": ctx["card"],
                                 "state": "starting", "started_at": now_iso()})
        pid = spawn_loop(cfg, job, lease["lease_id"])
        info = read_json(worker_file) or {}
        info.update(pid=pid)
        write_json(worker_file, info)
    print(json.dumps({"ok": True, "job": job, "pid": pid, "lease_id": lease["lease_id"], "lease": action,
                      "expires_at": lease["expires_at"], "card": ctx["card"], "left": len(ctx["left"])},
                     ensure_ascii=False))
    return 0


def claim_gate(cfg: dict, host: dict, lease_id: str, card, job: str = None):
    """每次认领新运行前的检查：租约（到期、换过、协议重新批准过、机器重启过都算失效）、三种停止开关、
    让路名单、主机内存、这张卡的显存（job 是这个 worker 自己，预留时不算）。可以认领时返回 None。"""
    try:
        _, current = approved_spec()
    except Problem as exc:
        return str(exc)
    problem = lease_problem(read_lease(), current, lease_id) or stop_problem(cfg)
    if problem:
        return problem
    try:
        if yield_matches(host["yield_to"]):
            return f"让路：服务器上有 {'、'.join(host['yield_to'])} 的进程"
        mem = mem_available_gb()
        if mem is None or mem < host["host_mem_min_gb"]:
            return "主机可用内存不足" if mem is not None else "读不到主机内存"
        if card is not None:
            return gpu_problem(host, card, job)
    except Problem as exc:
        return str(exc)
    return None


def unit_env(cfg: dict, host: dict, card, lease_id: str, job: str) -> dict:
    cache = PDIR / "cache"
    env = {k: v for k, v in os.environ.items() if k not in DROP_ENV}
    env.update({"TMPDIR": str(cache / "tmp"), "XDG_CACHE_HOME": str(cache / "xdg"),
                "XDG_CONFIG_HOME": str(cache / "config"), "MPLCONFIGDIR": str(cache / "mpl"),
                "PYTHONDONTWRITEBYTECODE": "1"})
    env.update(cfg.get("env", {}))
    env.update({"CUDA_VISIBLE_DEVICES": "" if card is None else str(card), "GPU_MEM_GB": str(host["gpu_mem_gb"]),
                "RUNLOG_LEDGER": cfg["ledger"], "HUB_LEASE_ID": lease_id, "HUB_JOB": job})
    for key in ("TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "MPLCONFIGDIR"):
        Path(env[key]).mkdir(parents=True, exist_ok=True)
    return env


def run_unit(cfg: dict, host: dict, card, lease_id: str, job: str, unit, log_name: str) -> int:
    """跑一个（实验、组、种子）：code/<入口脚本> --experiment E --arm A --seed S。记账由入口脚本用 Run 完成。"""
    log_dir = LOGS / job
    log_dir.mkdir(parents=True, exist_ok=True)
    command = list(cfg.get("wrapper", [])) + [cfg["python"], str(PDIR / "code" / cfg["entry"]),
                                              "--experiment", unit[0], "--arm", unit[1], "--seed", str(unit[2])]
    with open(str(log_dir / f"{log_name}.log"), "ab") as out:
        proc = subprocess.Popen(command, cwd=str(PDIR / "code"), env=unit_env(cfg, host, card, lease_id, job),
                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        return proc.wait()


def cmd_loop(args) -> int:
    if len(args) != 2 or not all(safe_param(a) for a in args):
        return 2
    job, lease_id = args
    worker_file = CONTROL / "workers" / f"{job}.json"

    def update(**fields):
        with locked():
            info = read_json(worker_file) or {"job": job}
            info.update(fields)
            write_json(worker_file, info)

    update(state="running", pid=os.getpid(), lease_id=lease_id)
    reason, finished = None, 0
    try:
        cfg = load_config()
        spec, sha = approved_spec()
        host = host_section(spec, cfg)
        card = (read_json(worker_file) or {}).get("card")
        while True:
            reason = claim_gate(cfg, host, lease_id, card, job)
            if reason:
                break
            done, code_sha = done_units(sha, cfg)
            left = [u for u in plan(spec) if u not in done and not claim_file(lease_id, code_sha, u).exists()]
            if not left:
                reason = "没有要认领的运行了"
                break
            claimed = next(((u, p) for u, p in ((u, try_claim(lease_id, code_sha, u, job)) for u in left) if p), None)
            if claimed is None:
                continue  # 刚被别的 worker 认领走了，重新看一遍
            unit, path = claimed
            update(unit=list(unit), unit_started_at=now_iso())
            print(f"{now_iso()} 开始 {unit}", flush=True)
            code = run_unit(cfg, host, card, lease_id, job, unit, f"{code_sha[:12]}-{path.stem}")
            record = read_json(path) or {}
            record.update(exit_code=code, ended_at=now_iso())
            write_json(path, record)
            finished += 1
            update(unit=None, last_unit=list(unit), last_exit=code)
            print(f"{now_iso()} 结束 {unit}，退出码 {code}", flush=True)
    except Problem as exc:
        reason = str(exc)
    except Exception as exc:  # noqa: BLE001  worker 出错也要把原因写下来
        reason = f"出错：{exc!r}"[:300]
    update(state="exited", reason=reason, finished=finished, ended_at=now_iso())
    print(f"{now_iso()} worker 退出：{reason}", flush=True)
    return 0


def cmd_status(args) -> int:
    out = {"protocol": PROTOCOL, "checked_at": now_iso()}
    cfg = spec = sha = host = None
    try:
        cfg = load_config()
        spec, sha = approved_spec()
        host = host_section(spec, cfg)
    except Problem as exc:
        out["error"] = scrub(str(exc))
    lease = read_lease()
    problem = lease_problem(lease, sha) if sha else "协议没通过检查"
    out["lease"] = None if lease is None else {
        "lease_id": lease.get("lease_id"), "issued_at": lease.get("issued_at"), "expires_at": lease.get("expires_at"),
        "expires_in_min": int((number(lease.get("expires_epoch"), 0) - time.time()) // 60),
        "max_parallel": lease.get("max_parallel"), "refs": [r.get("ref") for r in lease.get("refs", [])],
        "valid": problem is None, "problem": problem}
    out["stop"] = {"protocol_stop": (CONTROL / "STOP").exists(), "stop_all": (ROOT.parent / "STOP_ALL").exists(),
                   "project_stop": bool(cfg) and any(Path(p).exists() for p in cfg.get("stop_files", []))}
    out["workers"] = [{"job": w.get("job"), "ref": w.get("ref"), "lease_id": w.get("lease_id"), "card": w.get("card"),
                       "alive": worker_alive(w), "state": w.get("state"), "unit": w.get("unit"),
                       "finished": w.get("finished"), "reason": scrub(w.get("reason")),
                       "started_at": w.get("started_at"), "ended_at": w.get("ended_at")} for w in worker_records()]
    code_sha = None
    if spec is not None and cfg is not None:
        units = plan(spec)
        try:
            done, code_sha = done_units(sha, cfg)
            out["progress"] = {"total": len(units), "done": sum(1 for u in units if u in done),
                               "code_sha256": code_sha[:12]}
        except Problem as exc:
            out["progress"] = {"total": len(units), "done": None, "error": scrub(str(exc))}
        if lease and code_sha:  # 这份租约、这版代码下的认领
            claims = [read_json(p) or {} for p in claims_dir(str(lease.get("lease_id")), code_sha).glob("*.json")]
            out["progress"].update(claimed=len(claims),
                                   failed=sum(1 for c in claims if c.get("exit_code") not in (None, 0)))
    if host is not None:
        try:
            out["yield"] = {"patterns": host["yield_to"], "matches": yield_matches(host["yield_to"])}
        except Problem as exc:
            out["yield"] = {"patterns": host["yield_to"], "matches": None, "error": scrub(str(exc))}
    out["boot_changed"] = bool(lease) and lease.get("boot_id") != boot_id()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def cmd_alive(args) -> int:
    print(len(alive_workers()))
    return 0


def cmd_snapshot(args) -> int:
    """runlog 追加账本时拿排他锁；这里拿共享锁再复制，拉回去的永远是完整的行。"""
    cfg = load_config()
    ledger = PDIR / cfg["ledger"]
    if not ledger.is_file():
        return 0
    with open(str(ledger), "rb") as fh:
        fcntl.flock(fh, fcntl.LOCK_SH)
        data = fh.read()
    CONTROL.mkdir(parents=True, exist_ok=True)
    tmp = CONTROL / f".ledger-snapshot.{os.getpid()}.tmp"
    tmp.write_bytes(data)
    os.replace(str(tmp), str(CONTROL / "ledger-snapshot.jsonl"))
    lines = data.count(NEWLINE)
    print(f"账本快照：{lines} 行")
    return 0


def cmd_present(args) -> int:
    cfg = load_config()
    for name in [*cfg.get("outputs", []), "logs", "control"]:
        if (PDIR / name).exists():
            print(name)
    return 0


def cmd_adopt_snapshot(args) -> int:
    """（本机）用拉回的快照替换本机账本。本机账本必须是快照的开头一段：账本只能追加，对不上就不覆盖、报失败。"""
    cfg = load_config()
    snapshot, ledger = CONTROL / "ledger-snapshot.jsonl", PDIR / cfg["ledger"]
    if not snapshot.is_file():
        print("还没有账本快照")
        return 0
    new = snapshot.read_bytes()
    old = ledger.read_bytes() if ledger.is_file() else b""
    if not new.startswith(old):
        print(f"[失败] 服务器上的账本和本机的 {cfg['ledger']} 对不上（不是只追加），没有覆盖本机账本；请你核对")
        return 1
    if new != old:
        tmp = PDIR / f".{cfg['ledger']}.{os.getpid()}.tmp"
        tmp.write_bytes(new)
        os.replace(str(tmp), str(ledger))
    before, after = old.count(NEWLINE), new.count(NEWLINE)
    print(f"账本 {cfg['ledger']}：本机原有 {before} 行，现在 {after} 行")
    return 0


def cmd_halt(args) -> int:
    CONTROL.mkdir(parents=True, exist_ok=True)
    (CONTROL / "STOP").write_text(f"{now_iso()} halt\n", encoding="utf-8")
    print("已放上本协议的 STOP：worker 跑完当前这个运行后不再认领，正在跑的不杀")
    return 0


def cmd_unhalt(args) -> int:
    try:
        (CONTROL / "STOP").unlink()
        print("已拿掉本协议的 STOP；要继续跑，需要一张新卡片批准的 start")
    except FileNotFoundError:
        print("本来就没有 STOP")
    return 0


COMMANDS = {"shellvars": cmd_shellvars, "check-param": cmd_check_param, "local-check": cmd_local_check,
            "admit": cmd_admit, "start": cmd_start, "loop": cmd_loop, "status": cmd_status, "alive": cmd_alive,
            "snapshot": cmd_snapshot, "present": cmd_present, "adopt-snapshot": cmd_adopt_snapshot,
            "halt": cmd_halt, "unhalt": cmd_unhalt}


def main(argv) -> int:
    if not argv or argv[0] not in COMMANDS:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        return COMMANDS[argv[0]](argv[1:])
    except Problem as exc:
        print(f"[失败] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
