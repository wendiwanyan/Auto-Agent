#!/usr/bin/env python3
"""盯进度（零花费，不调用模型）：中台每 5 分钟跑一次。对每个进行中的协议跑一次它冻结的 runner 的 status（只读 ssh），
把状态写进 hub/state/watch/<协议>.json，小镇的指挥室读它。

有要你知道的事就打印一行 JSON（{"title", "body", "level"}），中台推给你：开始盯、第一个运行跑完（入口跑通了）、进度过 1/4 1/2 3/4、
有运行失败、少了 worker、全断了（卡空着）、进程活着但进度很久没动、租约快到期、停止开关开着、连续连不上服务器、全部跑完。同一件事只推一次，记在状态文件里，重启不重推。
跑完、收尾过的协议改成一小时看一次：同一份批准改了代码重跑时，进度从头算，跑完再发一次 runs.done。
全部跑完时发一次 runs.done（和每晚拉账本同一个记号，不会发两次），零花费的收尾规则马上拉账本、审计，不用等到夜里。

只读服务器；本机只写 hub/state/watch/ 和 runs.done 的记号。不碰任何进程，不起作业。

用法（在项目根目录）：python3 -I hub/watch_runs.py（中台调用）
"""

import datetime
import importlib.util
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "hub" / "state" / "watch"
EACH_S = 45                 # 一个协议最多等这么久
SSH_DOWN_AFTER = 3          # 连续这么多次连不上才推（5 分钟一次，约 15 分钟）
LEASE_SOON_MIN = 120
RECHECK_S = 3600            # 跑完、收尾过的协议多久再看一次（防改了代码重跑）
STUCK_MIN_S = 2 * 3600      # 进程活着、这么久没有新的运行跑完，提示可能卡住（至少）
STUCK_UNKNOWN_S = 6 * 3600  # 还不知道一个运行要多久（跑完不到 3 个）时
STUCK_FACTOR = 5            # 或者平均用时的这么多倍


def load_fetch():
    """每晚拉账本的脚本：进行中协议的口径和 runs.done 的记号都用它的。-I 下找不到同目录的模块，按路径加载。"""
    spec = importlib.util.spec_from_file_location("hub_nightly_fetch", ROOT / "hub" / "nightly_fetch.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def say(title: str, body: str, level: str = "info") -> None:
    print(json.dumps({"title": title, "body": body, "level": level}, ensure_ascii=False), flush=True)


def read_status(pid: str):
    """runner 的 status：(状态, 出错原因)。超时只停本机这次用的进程组。"""
    try:
        proc = subprocess.Popen(["bash", f"experiments/{pid}/runner/remote.sh", "status"], cwd=str(ROOT), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        return None, f"运行不了 runner：{exc.strerror or exc}"
    try:
        out, err = proc.communicate(timeout=EACH_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=2)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        return None, f"超过 {EACH_S} 秒没回话"
    if proc.returncode != 0:
        lines = [ln.strip() for ln in err.decode("utf-8", errors="replace").splitlines() if ln.strip() and not ln.startswith("**")]
        return None, (lines[-1][:200] if lines else f"退出码 {proc.returncode}")
    try:
        data = json.loads(out.decode("utf-8", errors="replace"))
    except ValueError:
        return None, "runner 的输出不是 JSON"
    if not isinstance(data, dict) or not isinstance(data.get("progress"), dict):
        return None, "runner 的输出里没有进度"
    return data, None


def load_state(pid: str) -> dict:
    try:
        data = json.loads((STATE / f"{pid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(pid: str, data: dict) -> None:
    path = STATE / f"{pid}.json"
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def eta_text(status: dict, done: int, total: int) -> str:
    """按到现在的速度估还要多久。少于 3 个运行不估。"""
    starts = [w.get("started_at") for w in status.get("workers") or [] if isinstance(w, dict) and w.get("started_at")]
    try:
        began = min(datetime.datetime.fromisoformat(s) for s in starts)
        seen = datetime.datetime.fromisoformat(status.get("checked_at"))
    except (ValueError, TypeError):
        return ""
    spent = (seen - began).total_seconds()
    if done < 3 or spent <= 0:
        return ""
    hours = (total - done) * spent / done / 3600
    return f"，按现在的速度还要约 {hours:.1f} 小时"


def stuck_limit(status: dict, done: int) -> float:
    """只用能确认同一活跃批次的样本；历史 worker 不能把阈值放大到好多天。"""
    workers = [w for w in status.get("workers") or [] if isinstance(w, dict)]
    active = [w for w in workers if w.get("alive")]
    lease = status.get("lease") if isinstance(status.get("lease"), dict) else {}
    lease_id = lease.get("lease_id")
    # runner 只给这版代码的累计 done，没有每批次 done；混有历史/退出 worker 时不能据此估当前运行耗时。
    if (not active or len(active) != len(workers) or not lease_id
            or any(w.get("lease_id") != lease_id or not w.get("started_at") for w in active)):
        return STUCK_UNKNOWN_S
    claimed = (status.get("progress") or {}).get("claimed")
    if isinstance(claimed, int) and claimed < done:
        return STUCK_UNKNOWN_S  # 成功数含旧租约结果，样本不属于当前批次
    starts = [w["started_at"] for w in active]
    try:
        spent = (datetime.datetime.fromisoformat(status.get("checked_at")) - min(datetime.datetime.fromisoformat(s) for s in starts)).total_seconds()
    except (ValueError, TypeError):
        return STUCK_UNKNOWN_S
    if done < 3 or spent <= 0:
        return STUCK_UNKNOWN_S
    return max(STUCK_MIN_S, STUCK_FACTOR * spent * len(active) / done)


def worker_activity(workers: list) -> list:
    """已观察到的活 worker/运行进度；不是进程存活探针，也不据此判断实验成功。"""
    return sorted([str(w.get("job") or ""), str(w.get("lease_id") or ""), str(w.get("started_at") or ""),
                   json.dumps(w.get("unit"), ensure_ascii=False, sort_keys=True), w.get("finished") or 0]
                  for w in workers if w.get("alive"))


def marked(pid: str, fetch) -> bool:
    """这份批准版本发过 runs.done 了（和每晚拉账本同一个记号）。"""
    try:
        entry = next((e for e in json.loads(fetch.MANIFEST.read_text(encoding="utf-8")).get("protocols", []) if e.get("id") == pid), {})
        return (ROOT / "hub" / "state" / f"runs-done-{pid}").read_text(encoding="utf-8").strip() == entry.get("sha256")
    except (OSError, ValueError):
        return False


def recently(when, seconds: float) -> bool:
    try:
        return (datetime.datetime.now() - datetime.datetime.fromisoformat(when)).total_seconds() < seconds
    except (ValueError, TypeError):
        return False


def emit_rerun(pid: str) -> None:
    """改了代码重跑完：记号按批准版本记，每晚拉账本不会再发，这里发。"""
    subprocess.run([sys.executable, "-I", str(ROOT / "hub" / "hub.py"), "emit", "portfolio", "runs.done", pid, "--summary", "盯进度发现改过代码的重跑全部跑完"],
                   cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)


def check(pid: str, status: dict, previous: dict, told: dict, fetch) -> None:
    """比对这一次和上一次，有事就说。told 是推过什么（会存下来）。"""
    progress = status.get("progress") or {}
    code = progress.get("code_sha256")
    if code and told.get("code") not in (None, code):  # 同一份批准改了代码重跑：进度从头算
        for key in ("first", "quarter", "failed", "stalled", "finished", "done_seen", "changed_at", "stuck", "worker_activity"):
            told.pop(key, None)
    if code:
        told["code"] = code
    total, done, failed = progress.get("total"), progress.get("done"), progress.get("failed") or 0
    if progress.get("error") and told.get("progress_error") != progress["error"]:  # 比如账本读不了
        told["progress_error"] = progress["error"]
        say(f"{pid}：服务器算不出进度", f"{str(progress['error'])[:200]}", "warning")
    if not isinstance(total, int) or not isinstance(done, int) or not total:
        return
    told.pop("progress_error", None)
    workers = [w for w in status.get("workers") or [] if isinstance(w, dict)]
    alive = [w for w in workers if w.get("alive")]
    lease = status.get("lease") if isinstance(status.get("lease"), dict) else {}
    line = f"{done}/{total}，失败 {failed} 个，{len(alive)} 个 worker 在跑"
    finished = done >= total and not alive
    if finished:
        if not told.get("finished"):
            told["finished"] = True
            say(f"{pid}：全部跑完", f"{done}/{total}，失败 {failed} 个。中台马上拉账本、审计，结果另外推。下一步在小镇指挥室里看。", "success")
        emitted = told.get("emitted_code")
        if emitted is None:
            fetch.emit_done(pid)  # 同一个记号：夜里不会再发一次
            if marked(pid, fetch):
                told["emitted_code"] = code or "?"
        elif code and emitted != code:
            emit_rerun(pid)
            told["emitted_code"] = code
        return
    told.pop("finished", None)
    quarter = done * 4 // total
    if "quarter" not in told:  # 第一次盯这条协议：说一声，已经过了的进度不补推
        say(f"开始盯 {pid}", f"{line}。之后每 5 分钟看一次，有事才推。", "info")
        told.update(first=done > 0, quarter=quarter, failed=failed)
    if done > 0 and not told.get("first"):
        told["first"] = True
        say(f"{pid}：入口跑通了", f"第一个运行跑完了。{line}{eta_text(status, done, total)}。", "success")
    if quarter > told.get("quarter", 0) and quarter < 4:
        told["quarter"] = quarter
        if alive:  # 全断了的话下面只说断了
            say(f"{pid}：进度过了 {quarter}/4", f"{line}{eta_text(status, done, total)}。", "info")
    if failed > told.get("failed", 0):
        say(f"{pid}：有运行失败", f"失败 {failed} 个（上次 {told.get('failed', 0)} 个）。{line}。同一份租约里失败的不重试。", "failure")
    told["failed"] = failed
    before = {w.get("job"): w for w in previous.get("workers") or [] if isinstance(w, dict)}
    gone = [w for w in workers if not w.get("alive") and (before.get(w.get("job")) or {}).get("alive")]
    # status 会保留全部历史 worker。新租约尚未 start 时，旧租约的退出记录不能当成这轮刚断了。
    # 缺 lease_id 的旧 runner 继续按原有口径判断；本次真正观察到的退出也仍然要报。
    lease_workers = [w for w in workers if not lease.get("lease_id") or not w.get("lease_id")
                     or w.get("lease_id") == lease["lease_id"]]
    if alive:
        told.pop("stalled", None)
        for worker in gone:
            say(f"{pid}：少了一个 worker", f"{worker.get('job')}（卡 {worker.get('card')}）退出了：{str(worker.get('reason') or '原因没写')[:160]}。还剩 {line}。", "warning")
    elif (lease_workers or gone) and not told.get("stalled"):  # 当前租约有运行没跑完、worker 全退
        told["stalled"] = True
        reasons = "；".join(sorted({f"{w.get('job')}：{str(w.get('reason') or '原因没写')[:80]}" for w in workers}))
        say(f"{pid}：断了", f"{done}/{total}，失败 {failed} 个，没有活的 worker，卡空着。{reasons}。要接着跑得新卡片。", "failure")
    elif not lease_workers:
        told.pop("stalled", None)
    now = datetime.datetime.now()
    activity = worker_activity(workers)
    # 等卡时积累的 quiet 时间、上一个 worker 的耗时，不能直接算到刚启动的长训练上。
    # 认领了下一项或 worker 自报完成数增加，也说明执行仍在前进，即使成功账本的 done 尚未变。
    changed_worker = any(item not in (told.get("worker_activity") or []) for item in activity)
    if told.get("done_seen") != done or changed_worker:
        told.update(done_seen=done, changed_at=now.isoformat(timespec="seconds"))
        told.pop("stuck", None)
    elif not alive:
        told.pop("stuck", None)
    elif alive and not told.get("stuck"):
        try:
            quiet = (now - datetime.datetime.fromisoformat(told.get("changed_at"))).total_seconds()
        except (ValueError, TypeError):
            quiet = 0
        if quiet > stuck_limit(status, done):
            told["stuck"] = True
            say(f"{pid}：可能卡住了", f"{len(alive)} 个 worker 还活着，但 {quiet / 3600:.1f} 小时没有新的运行跑完（{done}/{total}）。可能卡在存储或数据加载上，也可能这个运行就是长。到小镇指挥室看一眼。", "warning")
    told["worker_activity"] = activity
    minutes = lease.get("expires_in_min")
    if alive and isinstance(minutes, int) and minutes < LEASE_SOON_MIN:
        if told.get("lease_soon") != lease.get("lease_id"):
            told["lease_soon"] = lease.get("lease_id")
            say(f"{pid}：租约快到期", f"还剩 {minutes} 分钟，{line}。到期后 worker 跑完手上这个运行就停，接着跑要新卡片。", "warning")
    stop = status.get("stop") if isinstance(status.get("stop"), dict) else {}
    on = sorted(name for name, value in stop.items() if value)
    if on and told.get("stop") != on:
        say(f"{pid}：停止开关开着", f"{'、'.join(on)}。worker 跑完手上这个运行就退出，新的起不来。{line}。", "warning")
    told["stop"] = on


def main() -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "heartbeat").touch()  # 小镇据此知道中台在盯
    fetch = load_fetch()
    for pid, problem in fetch.active_protocols():
        if problem:
            continue  # 配置的问题每晚拉账本会报
        state = load_state(pid)
        told = state.get("told") if isinstance(state.get("told"), dict) else {}
        if told.get("finished") and marked(pid, fetch) and recently(state.get("checked_at"), RECHECK_S):
            continue  # 跑完、发过 runs.done 了：不用每 5 分钟连服务器
        status, error = read_status(pid)
        now = datetime.datetime.now().isoformat(timespec="seconds")
        if status is None:
            fails = int(state.get("fails") or 0) + 1
            if fails == SSH_DOWN_AFTER:
                say(f"{pid}：连不上服务器", f"连续 {fails} 次看不到进度：{error}。可能只是网络，恢复了我继续盯。", "warning")
            save_state(pid, {**state, "fails": fails, "error": error, "error_at": now, "told": told})
            continue
        check(pid, status, state.get("status") if isinstance(state.get("status"), dict) else {}, told, fetch)
        save_state(pid, {"checked_at": now, "status": status, "fails": 0, "error": None, "told": told})
    return 0


if __name__ == "__main__":
    sys.exit(main())
