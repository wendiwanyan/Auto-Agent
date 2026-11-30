#!/usr/bin/env python3
"""给冻结文件应用更新包。冻结的文件 Claude 改不了：它把改动写成 autopilot/updates/<包名>/，由你本人在这里应用。

换之前逐个核对：每个文件必须和写包时一字不差，有一个对不上就一个都不换。旧文件留底在 autopilot/state/backups/，可以原样退回。
包里的 README.md 写了改了什么、放松和收紧了什么；逐行差异在包的 diff/ 里。

用法（在项目根目录；apply 和 rollback 必须在终端里由你本人运行，也可以双击 autopilot/update.command）：
  python3 autopilot/update.py list               有哪些更新包、各自应用了没有
  python3 autopilot/update.py check [包名]       只看：每个文件会不会换、对不对得上
  python3 autopilot/update.py apply [包名]       应用（要输入包名确认）；不写包名就是最新的那个还没应用的
  python3 autopilot/update.py rollback <包名>    退回这个包应用之前的文件
"""

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPDATES = ROOT / "autopilot" / "updates"
BACKUPS = ROOT / "autopilot" / "state" / "backups"
SERVICES = {"hub/hub.py": ("com.autoagent.hub", "中台"), "autopilot/engine.py": ("com.autoagent.autopilot", "驾驶引擎"),
            "autopilot/charter.py": ("com.autoagent.autopilot", "驾驶引擎"), "autopilot/delegate.py": ("com.autoagent.autopilot", "驾驶引擎")}


def sha(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def packages() -> list:
    return sorted(p.name for p in UPDATES.iterdir() if (p / "base.json").is_file()) if UPDATES.is_dir() else []


def manifest(name: str) -> dict:
    try:
        data = json.loads((UPDATES / name / "manifest.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def plan(name: str) -> list:
    """每个文件现在的情况：ready（对得上，可以换）、done（已经是新的）、conflict（写包之后被改过，或者包自己被改过）。"""
    base = json.loads((UPDATES / name / "base.json").read_text(encoding="utf-8"))
    rows = []
    for rel, digests in base.items():
        now = sha(ROOT / rel)
        state = "done" if now == digests["new_sha256"] else "ready" if now == digests["old_sha256"] else "conflict"
        if sha(UPDATES / name / "files" / rel) != digests["new_sha256"]:
            state = "conflict"
        rows.append((rel, state))
    return rows


def applied(name: str) -> bool:
    return all(state == "done" for _, state in plan(name))


def show(rows: list) -> None:
    words = {"ready": "会换成新的", "done": "已经是新的", "conflict": "对不上：写包之后被改过"}
    for rel, state in rows:
        print(f"  [{'通过' if state != 'conflict' else '失败'}] {rel}：{words[state]}")


def pick(name):
    """没写包名：最新的那个还没应用的。"""
    if name:
        if name not in packages():
            print(f"没有更新包 {name}。现有的：{'、'.join(packages()) or '没有'}")
            return None
        return name
    pending = [p for p in packages() if not applied(p)]
    if not pending:
        print("没有还没应用的更新包。")
        return None
    return pending[-1]


def cmd_list(args) -> int:
    for name in packages() or []:
        print(f"{'已应用' if applied(name) else '没应用'}  {name}　{manifest(name).get('title', '')}")
    if not packages():
        print("没有更新包。")
    return 0


def cmd_check(args) -> int:
    name = pick(args.name)
    if not name:
        return 1
    rows = plan(name)
    print(f"{name}　{manifest(name).get('title', '')}")
    show(rows)
    return 1 if any(state == "conflict" for _, state in rows) else 0


def restart(label: str, what: str) -> None:
    done = subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True)
    print(f"  {what}重启{'好了' if done.returncode == 0 else '没成（它可能没装成后台服务）：' + done.stderr.strip()[:120]}")


def cmd_apply(args) -> int:
    name = pick(args.name)
    if not name:
        return 1
    info, rows = manifest(name), plan(name)
    print(f"更新包 {name}：{info.get('title', '')}\n要换这几个文件：")
    show(rows)
    if any(state == "conflict" for _, state in rows):
        print("\n有文件对不上，一个都没换。让 Claude 重新生成这个包再来。")
        return 1
    if all(state == "done" for _, state in rows):
        print("\n已经应用过了。")
        return 0
    for title, key in (("放松的规则（要你点头）", "loosened"), ("收紧的规则", "tightened"), ("行为上的变化", "changes")):
        if info.get(key):
            print(f"\n{title}：")
            for line in info[key]:
                print(f"  - {line}")
    print(f"\n说明在 autopilot/updates/{name}/README.md，逐行差异在同目录的 diff/。旧文件会留底，可以用 rollback 退回。")
    if not sys.stdin.isatty():  # 和批准脚本一样：没有终端就不换
        print("\n应用更新必须由你本人在终端里运行（或者双击 autopilot/update.command）。")
        return 2
    if input(f"\n输入包名 {name} 确认应用：").strip() != name:
        print("已取消，什么都没换。")
        return 1
    backup = BACKUPS / f"update-{name}-{datetime.datetime.now():%Y%m%d-%H%M%S}"
    todo = [rel for rel, state in rows if state == "ready"]
    for rel in todo:  # 先全部留底，再动手
        dest = backup / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / rel).is_file():
            shutil.copy2(ROOT / rel, dest)
    for rel in todo:
        (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(UPDATES / name / "files" / rel, ROOT / rel)
    (backup / "applied.json").write_text(json.dumps({"package": name, "files": todo, "at": datetime.datetime.now().isoformat(timespec="seconds")},
                                                    ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n换好了 {len(todo)} 个文件，旧的留在 {backup.relative_to(ROOT)}。")
    sync = Path.home() / ".claude" / "skills" / "project-docs" / "scripts" / "docs_entry.py"
    if "CLAUDE.md" in todo and sync.is_file():  # 有 project-docs 的话，让 Codex 的入口（AGENTS.md）跟上新的 CLAUDE.md
        subprocess.run([sys.executable, "-I", str(sync), "sync", str(ROOT)], cwd=ROOT, capture_output=True)
    services = {}
    for rel in todo:
        if rel in SERVICES:
            services[SERVICES[rel][0]] = SERVICES[rel][1]
    for label, what in services.items():
        if input(f"{what}要重启才用上新代码（在跑的任务或轮次会被打断，引擎的会自己续上）。现在重启吗？[y/N] ").strip().lower() == "y":
            restart(label, what)
        else:
            print(f"  没重启。以后要重启：launchctl kickstart -k gui/$UID/{label}")
    return 0


def cmd_rollback(args) -> int:
    done = sorted(p for p in BACKUPS.glob(f"update-{args.name}-*") if (p / "applied.json").is_file())
    if not done:
        print(f"没有 {args.name} 的留底。")
        return 1
    backup = done[-1]
    files = json.loads((backup / "applied.json").read_text(encoding="utf-8"))["files"]
    print(f"要从 {backup.relative_to(ROOT)} 退回这几个文件：\n  " + "\n  ".join(files))
    if not sys.stdin.isatty():
        print("退回必须由你本人在终端里运行。")
        return 2
    if input("输入 rollback 确认：").strip() != "rollback":
        print("已取消。")
        return 1
    for rel in files:
        if (backup / rel).is_file():
            shutil.copyfile(backup / rel, ROOT / rel)
    print("已退回。改过中台或引擎的代码时，记得重启它们。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="给冻结文件应用更新包（apply 和 rollback 只能由你本人运行）")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("list").set_defaults(handler=cmd_list)
    for name, handler in (("check", cmd_check), ("apply", cmd_apply)):
        item = sub.add_parser(name)
        item.add_argument("name", nargs="?")
        item.set_defaults(handler=handler)
    back = sub.add_parser("rollback")
    back.add_argument("name")
    back.set_defaults(handler=cmd_rollback)
    args = parser.parse_args()
    return args.handler(args) if args.command else cmd_list(args)


if __name__ == "__main__":
    sys.exit(main())
