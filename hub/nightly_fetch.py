#!/usr/bin/env python3
"""每晚拉账本（零花费，不调用模型）：对每个进行中的协议，运行它冻结的 runner 的 fetch，
把服务器上的账本、结果和日志原样拷回本机。

有运行没跑完、服务器上却没有活的 worker 时算失败（卡空着，推送给你）；全部跑完时发一次 runs.done，零花费的收尾规则接手。

中台的"每晚拉账本"规则在本机时间每晚 01:30 运行它；02:00 的"每晚关卡和审计"再审计拷回的账本。
"进行中"指：协议已批准（在 experiments/approved_protocols.json 里），有 experiments/<协议>/runner/remote.sh，
并且 runner/runner.json 写着 "active": true。runner 目录是冻结的，active 只有你能改：协议跑完以后改成 false。

每个协议打印一段输出（runner 的原始输出缩进显示）；某个协议没拉成时打印一行"[失败] …"，最后以 1 退出，
中台据此推送。只读服务器；本机只写各协议目录里 fetch 写的那几样（账本、结果、日志、control/），不删除任何文件。
全部协议合计最多 25 分钟，留在规则的 30 分钟时限以内；超时只停掉本机这次拉取用的进程。

用法（在项目根目录）：python3 -I hub/nightly_fetch.py
"""

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "experiments" / "approved_protocols.json"
TOTAL_S = 25 * 60       # 全部协议合计最多这么久
EACH_S = 15 * 60        # 单个协议最多这么久
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", re.ASCII)


def active_protocols() -> list:
    """[(协议编号, 问题)]：问题是 None 表示进行中、可以拉；否则是 runner 配置的问题，照样报失败。"""
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = []
    for entry in manifest.get("protocols", []) if isinstance(manifest, dict) else []:
        pid = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(pid, str) or not SAFE_ID.fullmatch(pid):
            continue
        runner = ROOT / "experiments" / pid / "runner"
        if not (runner / "runner.json").exists():
            continue  # 没有 runner 的协议（本地实验，或者在 Auto-Agent 外面跑的）不归这里管
        try:
            config = json.loads((runner / "runner.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found.append((pid, "runner/runner.json 读不了"))
            continue
        if not isinstance(config, dict) or config.get("active") is not True:
            continue
        if not (runner / "remote.sh").is_file():
            found.append((pid, "runner.json 写着 active，但没有 runner/remote.sh"))
            continue
        found.append((pid, None))
    return found


def fetch(pid: str, limit_s: float):
    """运行这个协议 runner 的 fetch。返回（退出码，输出）；超时返回 -1。"""
    proc = subprocess.Popen(["bash", f"experiments/{pid}/runner/remote.sh", "fetch"], cwd=str(ROOT),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            universal_newlines=True, start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=limit_s)
        return proc.returncode, output
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):  # 只停本机这次拉取用的进程组（bash、ssh、rsync）
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                proc.wait(timeout=10)
                break
            except subprocess.TimeoutExpired:
                continue
        try:
            output, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            output = ""
        return -1, (output or "") + f"\n超过 {int(limit_s // 60)} 分钟，已停下"


def summary(pid: str) -> str:
    """从刚拉回的 control/status.json 里摘一句进度。"""
    try:
        status = json.loads((ROOT / "experiments" / pid / "control" / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "没有状态文件"
    progress = status.get("progress") or {}
    lease = status.get("lease") or {}
    alive = sum(1 for w in status.get("workers") or [] if isinstance(w, dict) and w.get("alive"))
    parts = [f"进度 {progress.get('done')}/{progress.get('total')}",
             "租约有效" if lease.get("valid") else f"租约失效（{lease.get('problem') or '没有租约'}）",
             f"在跑的 worker {alive} 个"]
    if progress.get("total") and progress.get("done") == progress.get("total") and not alive:
        parts.append("全部跑完")
    return "；".join(parts)


def run_state(pid: str):
    """stalled：有运行没跑完，服务器上却没有活的 worker（卡空着，没人知道，A-R3）；finished：全部跑完；别的情况 None。
    状态文件读不出来时也是 None：拉取失败自己会报。"""
    try:
        status = json.loads((ROOT / "experiments" / pid / "control" / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    progress = status.get("progress") or {}
    total, done = progress.get("total"), progress.get("done")
    if not isinstance(total, int) or not isinstance(done, int) or not total:
        return None
    if any(isinstance(w, dict) and w.get("alive") for w in status.get("workers") or []):
        return None
    return "finished" if done == total else "stalled"


def emit_done(pid: str) -> None:
    """全部跑完：这份批准版本只发一次 runs.done（记在 hub/state/），收尾规则只拉账本和审计，不调用模型。"""
    try:
        entry = next(e for e in json.loads(MANIFEST.read_text(encoding="utf-8")).get("protocols", []) if e.get("id") == pid)
        marker = ROOT / "hub" / "state" / f"runs-done-{pid}"
        if marker.is_file() and marker.read_text(encoding="utf-8").strip() == entry.get("sha256"):
            return
        result = subprocess.run([sys.executable, "-I", str(ROOT / "hub" / "hub.py"), "emit", "portfolio", "runs.done", pid,
                                 "--summary", "每晚拉账本发现全部跑完"], cwd=str(ROOT), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if result.returncode == 0:
            marker.write_text(str(entry.get("sha256")) + "\n", encoding="utf-8")
            print("  全部跑完，发了 runs.done，收尾规则接手")
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError) as exc:
        print(f"  全部跑完，但 runs.done 没发出去（{type(exc).__name__}）；手动发：python3 hub/hub.py emit portfolio runs.done {pid}")


def main() -> int:
    protocols = active_protocols()
    if not protocols:
        print("没有进行中的协议，不需要拉账本")
        return 0
    deadline = time.monotonic() + TOTAL_S
    failed = 0
    for pid, problem in protocols:
        print(f"== {pid}")
        if problem is None:
            left = deadline - time.monotonic()
            if left < 60:
                problem = "今晚的时间用完了，没轮到"
            else:
                code, output = fetch(pid, min(EACH_S, left))
                for line in (output or "").strip().splitlines()[-20:]:
                    print(f"  | {line}")  # 缩进：runner 自己的"[失败]"行不重复推送，每个协议只推下面一行
                if code != 0:
                    reasons = [line[4:].strip() for line in (output or "").splitlines() if line.startswith("[失败]")]
                    problem = f"拉账本没有成功（退出码 {code}）" + (f"：{reasons[0][:80]}" if reasons else "")
                else:
                    print(f"  {summary(pid)}")
                    state = run_state(pid)
                    if state == "stalled":
                        problem = "有运行没跑完，服务器上没有活的 worker，卡空着：看一眼 remote.sh status，要接着跑得新卡片"
                    elif state == "finished":
                        emit_done(pid)
        if problem:
            failed += 1
            print(f"[失败] {pid}：{problem}")
    print(f"拉了 {len(protocols)} 个协议的账本，{failed} 个没成功")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
