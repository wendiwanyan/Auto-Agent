#!/usr/bin/env python3
"""把还没推送过的巡检告警交给中台推送（零花费，不调用模型）。

用法（中台的"巡检告警"规则这样调用，在 Auto-Agent 根目录）：
  python3 -I portfolio/bin/notify_pending.py

中台盯着 portfolio/state/events/alerts.json，有新条目就运行本脚本：
- 有没推送过的告警：每条打印一行"[失败] …"并以 1 退出，中台把这些行推到飞书、macOS 和收件箱；
  一次最多 5 行，多出来的合成一行"另有 N 条"；
- 没有新告警：以 0 退出，中台什么也不推。
每条告警只推一次：推过的编号记在 portfolio/state/events/notified.json。超过 --max-age-h（默认 24 小时）
还没推的旧告警只记下、不再推，免得规则刚装上时把积压的旧事一起推出去。
打上补丁 H8 之后，可以加 --prefix 通知，让推送标题不再显示"失败"。
"""

import argparse
import importlib.util
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def _load_lib():
    path = Path(__file__).resolve().parent / "pflib.py"
    spec = importlib.util.spec_from_file_location("portfolio_pflib", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lib = _load_lib()

ROOT = Path(__file__).resolve().parents[2]
MAX_LINES = 5
LEVEL_NAMES = {"red": "红", "yellow": "黄", "decision": "拍板"}


def format_line(alert: dict, prefix: str) -> str:
    level = LEVEL_NAMES.get(alert.get("level"), "提醒")
    text = lib.sanitize_text(str(alert.get("text") or ""), 200).replace("\n", " ")
    return f"[{prefix}] {level}｜{text}"


def pending(store, now, max_age_h):
    """返回 (要推的告警, 过期不推的告警, notified 记录)。"""
    doc = store.read_json("events/alerts.json", None)
    events = doc.get("events") if isinstance(doc, dict) else None
    notified = store.read_json("events/notified.json", None)
    if not isinstance(notified, dict) or not isinstance(notified.get("ids"), dict):
        notified = {"version": 1, "ids": {}}
    if not isinstance(events, list):
        return None, [], notified
    fresh, expired = [], []
    for alert in sorted((e for e in events if isinstance(e, dict) and e.get("id")), key=lambda e: str(e.get("at"))):
        if alert["id"] in notified["ids"]:
            continue
        at = lib.to_local(alert.get("at"))
        if at is None or lib.hours_between(now, at) > max_age_h:
            expired.append(alert)
        else:
            fresh.append(alert)
    # 只留还在 alerts.json 里的编号，记录不会无限长
    present = {e.get("id") for e in events if isinstance(e, dict)}
    notified["ids"] = {k: v for k, v in notified["ids"].items() if k in present}
    return fresh, expired, notified


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="把新的巡检告警交给中台推送")
    parser.add_argument("--root", help="Auto-Agent 根目录（测试用）")
    parser.add_argument("--now", help="当作现在的本机时间（测试用）")
    parser.add_argument("--prefix", choices=["失败", "通知"], default="失败",
                        help="每行的前缀；打上补丁 H8 之前只能用\"失败\"")
    parser.add_argument("--max-age-h", type=float, default=24, help="超过这么多小时还没推的告警不再推")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不记为已推送")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else ROOT
    now = lib.to_local(args.now) if args.now else lib.now_local()
    try:
        guard = lib.Guard(lib.load_probe(root / "portfolio" / "probe.json"), root)
    except lib.ProbeError as exc:
        print(f"[{args.prefix}] 巡检告警脚本不能用：probe.json {exc}")
        return 1
    store = lib.StateStore(guard.state_dir)
    try:
        with store.lock("events/notify.lock"):
            fresh, expired, notified = pending(store, now, args.max_age_h)
            if fresh is None:
                print("还没有告警文件，或者告警文件读不了")
                return 0
            stamp = lib.iso(now)
            for alert in expired:
                notified["ids"][alert["id"]] = {"at": stamp, "pushed": False, "reason": "过期没推"}
            lines = [format_line(a, args.prefix) for a in fresh]
            if len(lines) > MAX_LINES:
                lines = lines[:MAX_LINES - 1] + [f"[{args.prefix}] 提醒｜另有 {len(fresh) - MAX_LINES + 1} 条新告警，请到小镇查看"]
            for line in lines:
                print(line)
            if not fresh:
                print("没有新告警" + (f"（{len(expired)} 条过期没推）" if expired else ""))
            if args.dry_run:
                return 1 if fresh else 0
            for alert in fresh:
                notified["ids"][alert["id"]] = {"at": stamp, "pushed": True}
            try:
                store.write_json("events/notified.json", notified)
            except OSError as exc:
                print(f"[{args.prefix}] 记录推送状态失败：{exc}（下次可能重复推送）")
                return 1
            return 1 if fresh else 0
    except lib.Busy:
        print("另一个推送脚本正在运行，这次跳过")
        return 0


if __name__ == "__main__":
    sys.exit(main())
