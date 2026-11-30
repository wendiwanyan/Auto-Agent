#!/usr/bin/env python3
"""授权书：每个交给引擎驾驶的项目一份，写明目标、轨道、能用的机器和卡、花费线、止损条件。

你签一次，之后引擎在授权书的范围里替你驾驶这个项目；出了范围（红线）才来问你。
签字记下授权书文件的 sha256：签完再改，签字就失效，引擎停下这个项目并通知你。

签字和撤销只能由你本人在终端里运行（或者在小镇配对过的浏览器里点），Agent 不能运行。

用法（在项目根目录）：
  python3 autopilot/charter.py check [key]     校验授权书，列出签没签、有没有被改过
  python3 autopilot/charter.py show <key>      把授权书排成给人看的摘要
  python3 autopilot/charter.py sign <key>      签字（要打项目编号确认）
  python3 autopilot/charter.py unsign <key>    撤销签字：引擎不再驾驶这个项目
"""

import argparse
import datetime
import getpass
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(os.environ.get("AUTOPILOT_ROOT") or Path(__file__).resolve().parent.parent).resolve()
AP = ROOT / "autopilot"
CHARTERS = Path(os.environ.get("AUTOPILOT_CHARTERS") or AP / "charters")
SIGNED = CHARTERS / "signed.json"
POLICY = Path(os.environ.get("AUTOPILOT_POLICY") or AP / "policy.json")
HOOK = ROOT / "tools" / "protect_frozen.py"
MIGRATION_MARK = "autopilot/charters/signed.json"  # 迁移之后冻结 hook 里会有这一行
NOT_CHARTERS = {"signed.json", "example.json"}
KEY = re.compile(r"[a-z][a-z0-9_]{1,31}")
SSH_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
EXTRA_RULE = re.compile(r"(?:Bash|Edit|Read|WebFetch)\((.+)\)")
MAX_TURNS_PER_DAY = 48


def load_policy() -> dict:
    return json.loads(POLICY.read_text(encoding="utf-8"))


def charter_path(key: str) -> Path:
    return CHARTERS / f"{key}.json"


def all_keys() -> list:
    """charters/ 下所有授权书的项目编号（不算签字记录和模板）。"""
    if not CHARTERS.is_dir():
        return []
    return sorted(p.stem for p in CHARTERS.glob("*.json") if p.name not in NOT_CHARTERS and KEY.fullmatch(p.stem))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(key: str):
    """返回 (授权书, 问题)。读不了或不是合法 JSON 时授权书是 None。"""
    path = charter_path(key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None, f"没有授权书 {path.relative_to(ROOT) if ROOT in path.parents else path}"
    except ValueError as exc:
        return None, f"授权书不是合法的 JSON：{exc}"
    if not isinstance(data, dict):
        return None, "授权书最外层应该是一个 JSON 对象"
    return data, None


def problems(data: dict, policy: dict, key: str = None) -> list:
    """授权书里的问题，空列表表示没有问题。"""
    found = []
    if not isinstance(data.get("key"), str) or not KEY.fullmatch(data["key"]):
        found.append("key 应该是小写字母开头、只含小写字母数字下划线的项目编号")
    elif key is not None and data["key"] != key:
        found.append(f"key 写的是 {data['key']}，和文件名 {key}.json 对不上")
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        found.append("缺少 name（项目名）")
    modes = policy.get("modes", {})
    if data.get("mode") not in modes:
        found.append(f"mode 只能是 {'、'.join(modes)}")
    for field in ("home", "library"):
        value = data.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or not os.path.isabs(value):
            found.append(f"{field} 要么是 null，要么是绝对路径")
        elif not Path(value).is_dir():
            found.append(f"{field} 指的目录不存在：{value}")
    briefs = data.get("briefs", [])
    if not isinstance(briefs, list) or not all(isinstance(b, str) for b in briefs):
        found.append("briefs 应该是研究简报路径的列表")
    else:
        for brief in briefs:
            if os.path.isabs(brief) or ".." in Path(brief).parts or not (ROOT / brief).is_file():
                found.append(f"找不到研究简报（相对框架根目录的路径）：{brief}")
    goal = data.get("goal")
    if not isinstance(goal, dict) or not isinstance(goal.get("main"), str) or not goal["main"].strip():
        found.append("goal.main 要写一句话主目标")
    if not isinstance(data.get("priority", 1), int) or isinstance(data.get("priority", 1), bool):
        found.append("priority 应该是整数，越小越优先")
    hosts = data.get("hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, dict) for h in hosts):
        found.append("hosts 应该是机器的列表")
    else:
        for host in hosts:
            alias = host.get("alias")
            if not isinstance(alias, str) or not SSH_ALIAS.fullmatch(alias):
                found.append(f"hosts 里的 alias 不像 ssh 别名：{alias!r}")
                continue
            gpus = host.get("gpus", [])
            if not isinstance(gpus, list) or not all(isinstance(g, int) and not isinstance(g, bool) and g >= 0 for g in gpus):
                found.append(f"{alias}：gpus 应该是卡号的列表")
            mem = host.get("gpu_mem_gb")
            if mem is not None and (isinstance(mem, bool) or not isinstance(mem, (int, float)) or mem <= 0):
                found.append(f"{alias}：gpu_mem_gb 应该是正数")
            parallel = host.get("max_parallel", 1)
            if isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 1:
                found.append(f"{alias}：max_parallel 应该是不小于 1 的整数")
            workdir = host.get("workdir")
            if workdir is not None and (not isinstance(workdir, str) or not workdir.startswith(("/", "~/")) or ".." in workdir.split("/")):
                found.append(f"{alias}：workdir 应该是服务器上的绝对路径（或者 ~/ 开头）")
            if not isinstance(host.get("yield_to", []), list):
                found.append(f"{alias}：yield_to 应该是让路名单的列表")
    budget = data.get("budget", {})
    if not isinstance(budget, dict):
        found.append("budget 应该是对象")
    else:
        turns = budget.get("turns_per_day", 12)
        if isinstance(turns, bool) or not isinstance(turns, int) or not 1 <= turns <= MAX_TURNS_PER_DAY:
            found.append(f"budget.turns_per_day 应该是 1 到 {MAX_TURNS_PER_DAY} 的整数")
        for name in ("usd_per_day_alert", "gpu_hours_total"):
            value = budget.get(name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0):
                found.append(f"budget.{name} 要么是 null，要么是正数")
    for field in ("stop_loss", "red_lines_extra", "allow_extra", "deny_extra", "supersedes", "protocols"):
        value = data.get(field, [])
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            found.append(f"{field} 应该是文字的列表")
    if data.get("mode") == "auto" and not data.get("stop_loss"):
        found.append("全自动的授权书至少要写一条 stop_loss（出现什么情况就停下来找你）")
    for rule in data.get("allow_extra", []) if isinstance(data.get("allow_extra", []), list) else []:
        match = EXTRA_RULE.fullmatch(rule) if isinstance(rule, str) else None
        if not match:
            found.append(f"allow_extra 只收 Bash(…)、Edit(…)、Read(…)、WebFetch(…) 这样的权限规则：{rule!r}")
        elif match.group(1).strip() in ("*", "**", "/**", "//**"):
            found.append(f"allow_extra 不收什么都放行的规则：{rule}")
        elif re.search(r"approve_|hub\.py|charter\.py|delegate\.py|migrate\.py|secrets", rule):
            found.append(f"allow_extra 不能放行批准、签字和密钥相关的命令：{rule}")
    for rule in data.get("deny_extra", []) if isinstance(data.get("deny_extra", []), list) else []:
        if not isinstance(rule, str) or not EXTRA_RULE.fullmatch(rule):
            found.append(f"deny_extra 只收 Bash(…)、Edit(…)、Read(…)、WebFetch(…) 这样的权限规则：{rule!r}")
    return found


def signed() -> dict:
    """签字记录：项目编号 → 记录。读不了时是空的（等于都没签）。"""
    try:
        data = json.loads(SIGNED.read_text(encoding="utf-8"))
        entries = data.get("charters", [])
        return {e["key"]: e for e in entries if isinstance(e, dict) and isinstance(e.get("key"), str)}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def migration_applied() -> bool:
    """v2 迁移做过了：冻结 hook 已经护住签字记录。没做之前引擎不驾驶任何项目，也不让签字。"""
    try:
        return MIGRATION_MARK in HOOK.read_text(encoding="utf-8")
    except OSError:
        return False


def status(key: str, policy: dict = None) -> dict:
    """一个项目的授权书现在算不算数。ok 为真时引擎才驾驶它；problem 是给人看的一句话。"""
    policy = policy or load_policy()
    info = {"key": key, "ok": False, "exists": False, "signed": False, "sha256": None, "signed_at": None,
            "signed_by": None, "mode": None, "problems": [], "problem": None, "charter": None}
    data, error = read(key)
    if data is None:
        info["problem"] = error
        return info
    info.update(exists=True, charter=data, mode=data.get("mode"), sha256=sha256(charter_path(key)))
    info["problems"] = problems(data, policy, key)
    record = signed().get(key)
    if record:
        info.update(signed_at=record.get("signed_at"), signed_by=record.get("signed_by"))
    if info["problems"]:
        info["problem"] = "授权书有问题：" + "；".join(info["problems"][:3])
    elif not migration_applied():
        info["problem"] = "v2 迁移还没做：双击 autopilot/migrate.command，做完再签授权书"
    elif not record:
        info["problem"] = "授权书还没签字"
    elif record.get("sha256") != info["sha256"]:
        info["problem"] = "授权书签字后被改过，要重新签"
    else:
        info.update(ok=True, signed=True)
    return info


def summary(data: dict, policy: dict) -> str:
    """把授权书排成给人看的 Markdown：签字前在终端和小镇里显示的就是它。"""
    mode = policy.get("modes", {}).get(data.get("mode"), {})
    gate_names = {"brief": "研究简报", "statement": "Lean 陈述", "protocol": "实验协议", "runner": "runner",
                  "launch": "起作业、续租、补跑", "cleanup": "项目目录清理", "submit": "对外提交"}
    how = {"human": "你来定", "delegate": "独立审查 Agent 代批", "auto": "自动", "charter": "签这份授权书时一并确认"}
    goal = data.get("goal") or {}
    budget = data.get("budget") or {}
    lines = [f"# 授权书：{data.get('name')}（{data.get('key')}）", "",
             f"- 轨道：{mode.get('label', data.get('mode'))}",
             f"- 主目标：{goal.get('main')}"]
    if goal.get("side"):
        lines.append(f"- 副目标：{goal['side']}")
    lines.append(f"- 项目的家：{data.get('home') or '在框架里（只有研究简报）'}")
    if data.get("briefs"):
        lines.append(f"- 研究简报：{'、'.join(data['briefs'])}")
    lines.append(f"- 优先级：{data.get('priority', 1)}（数字越小越优先，抢卡时低的让）")
    for item in data.get("deadlines") or []:
        if isinstance(item, dict):
            lines.append(f"- 期限：{item.get('label')}　{item.get('date')}")
    lines += ["", "## 谁来定", ""]
    for gate, label in gate_names.items():
        lines.append(f"- {label}：{how.get((mode.get('gates') or {}).get(gate), '—')}")
    lines += ["", "## 能用的机器", ""]
    if not data.get("hosts"):
        lines.append("- 不用服务器（只在本机）")
    for host in data.get("hosts") or []:
        parts = [f"卡 {host.get('gpus')}" if host.get("gpus") else "不占卡"]
        if host.get("gpu_mem_gb"):
            parts.append(f"每个进程显存不超过 {host['gpu_mem_gb']} GB")
        parts.append(f"最多 {host.get('max_parallel', 1)} 个并行")
        if host.get("workdir"):
            parts.append(f"只在 {host['workdir']} 下写")
        if host.get("yield_to"):
            parts.append(f"给 {'、'.join(host['yield_to'])} 让路")
        lines.append(f"- {host.get('alias')}：{'，'.join(parts)}" + (f"。{host['notes']}" if host.get("notes") else ""))
    lines += ["", "## 花费", "",
              f"- 每天最多叫醒 {budget.get('turns_per_day', 12)} 轮",
              f"- 一天花费过 {budget.get('usd_per_day_alert')} 美元时在摘要里提醒" if budget.get("usd_per_day_alert") else "- 没设每天的花费提醒线",
              f"- GPU 时总预算 {budget.get('gpu_hours_total')}，用完算超出授权书" if budget.get("gpu_hours_total") else "- 没设 GPU 时预算"]
    lines += ["", "## 什么时候来找你（红线）", ""]
    lines += [f"- {text}" for text in policy.get("red_lines", {}).values()]
    lines += [f"- {text}" for text in data.get("red_lines_extra") or []]
    lines += ["", "## 止损条件（触发就停下来找你）", ""]
    lines += [f"- {text}" for text in data.get("stop_loss") or ["没写"]]
    if data.get("allow_extra"):
        lines += ["", "## 额外放行的命令", ""] + [f"- `{rule}`" for rule in data["allow_extra"]]
    if data.get("deny_extra"):
        lines += ["", "## 这个项目另外禁止的命令", ""] + [f"- `{rule}`" for rule in data["deny_extra"]]
    if data.get("supersedes"):
        lines += ["", "## 签字后作废的旧规矩", "", "- " + "、".join(data["supersedes"])]
    if data.get("notes"):
        lines += ["", "## 备注", "", str(data["notes"])]
    lines += ["", "其余的事由项目主管自己定，记进项目日志（标“AI 自定”），每天摘要里列出来，你可以事后否决。"]
    return "\n".join(lines)


def write_signed(entries: dict) -> None:
    """签字记录先写临时文件再改名。"""
    CHARTERS.mkdir(parents=True, exist_ok=True)
    tmp = SIGNED.with_name(f".{SIGNED.name}.{os.getpid()}.tmp")
    payload = {"about": "授权书的签字记录。只有 autopilot/charter.py sign 写，Agent 不能改。",
               "charters": [entries[k] for k in sorted(entries)]}
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, SIGNED)


def cmd_check(args) -> int:
    policy = load_policy()
    keys = [args.key] if args.key else all_keys()
    if not keys:
        print("还没有授权书。照 autopilot/charters/example.json 写一份，文件名是 <项目编号>.json。")
        return 0
    bad = 0
    for key in keys:
        info = status(key, policy)
        if info["ok"]:
            print(f"[通过] {key}：{policy['modes'][info['mode']]['label']}，{info['signed_at']} 由 {info['signed_by']} 签字")
        else:
            bad += 1
            print(f"[{'失败' if info['problems'] or not info['exists'] else '未签'}] {key}：{info['problem']}")
            for line in info["problems"][3:]:
                print(f"       {line}")
    return 1 if bad else 0


def cmd_show(args) -> int:
    data, error = read(args.key)
    if data is None:
        print(error)
        return 2
    print(summary(data, load_policy()))
    return 0


def cmd_sign(args) -> int:
    policy = load_policy()
    data, error = read(args.key)
    if data is None:
        print(error)
        return 2
    found = problems(data, policy, args.key)
    if found:
        print("授权书有问题，不能签：\n  " + "\n  ".join(found))
        return 2
    print(summary(data, policy))
    digest = sha256(charter_path(args.key))
    print("-" * 60)
    print(f"文件：{charter_path(args.key)}\nsha256：{digest}")
    if not migration_applied():
        print("v2 迁移还没做，现在不能签：先双击 autopilot/migrate.command（或在终端运行 python3 autopilot/migrate.py）。")
        return 2
    if not sys.stdin.isatty():  # 和批准脚本一样：没有终端就不签
        print("签字必须由你本人在终端里运行。")
        return 2
    if input(f"签字后引擎就按这份授权书驾驶这个项目。输入项目编号 {args.key} 确认签字：").strip() != args.key:
        print("已取消。")
        return 1
    if sha256(charter_path(args.key)) != digest:
        print("授权书在你确认的时候被改了，没有签。再看一遍新的。")
        return 1
    entries = signed()
    entries[args.key] = {"key": args.key, "sha256": digest, "mode": data["mode"], "signed_by": getpass.getuser(),
                         "signed_at": datetime.datetime.now().isoformat(timespec="seconds"), "note": args.note}
    write_signed(entries)
    print(f"已签字：{args.key}（{policy['modes'][data['mode']]['label']}）。引擎下一拍开始接手，第一轮先做接管对账。")
    return 0


def cmd_unsign(args) -> int:
    if not sys.stdin.isatty():
        print("撤销签字必须由你本人在终端里运行。")
        return 2
    entries = signed()
    if args.key not in entries:
        print(f"{args.key} 本来就没签。")
        return 1
    if input(f"撤销后引擎不再驾驶这个项目，在跑的那一轮跑完为止。输入项目编号 {args.key} 确认撤销：").strip() != args.key:
        print("已取消。")
        return 1
    del entries[args.key]
    write_signed(entries)
    print(f"已撤销 {args.key} 的签字。服务器上的作业不受影响，要停用 runner 的 halt。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="授权书：校验、签字、查验")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check")
    check.add_argument("key", nargs="?")
    check.set_defaults(handler=cmd_check)
    for name, handler in (("show", cmd_show), ("sign", cmd_sign), ("unsign", cmd_unsign)):
        item = sub.add_parser(name)
        item.add_argument("key")
        if name == "sign":
            item.add_argument("--note", default="")
        item.set_defaults(handler=handler)
    args = parser.parse_args()
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
