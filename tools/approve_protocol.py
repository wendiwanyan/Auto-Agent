#!/usr/bin/env python3
"""批准一份实验协议：记录协议文件的哈希。

批准后协议即被冻结，正式运行和调参运行只能按它进行。之后再改协议需要重新批准，
旧版协议下的运行不再计入结果。

只能由用户本人运行，Agent 不能运行。运行时要手动输入协议编号确认。

用法（在项目根目录）：
  python3 tools/approve_protocol.py experiments/<协议编号>/protocol.json
"""

import argparse
import datetime
import getpass
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runlog import EXPERIMENTS, MANIFEST, ROOT, sha256_file

ROLES = ("method", "baseline", "ablation", "condition")
MIN_SEEDS = 3


def validate(spec: dict) -> list:
    """返回协议里的问题，空列表表示没有问题。"""
    problems = []
    if not isinstance(spec.get("id"), str) or not spec["id"]:
        problems.append("缺少协议编号 id")
    experiments = spec.get("experiments")
    if not isinstance(experiments, list) or not experiments:
        return problems + ["experiments 至少要有一个实验"]
    seen = set()
    for exp in experiments:
        name = exp.get("id") or "<没有 id 的实验>"
        if name in seen:
            problems.append(f"实验编号重复：{name}")
        seen.add(name)
        for key in ("question", "expected", "primary_metric"):
            if not exp.get(key):
                problems.append(f"{name}：缺少 {key}")
        if exp.get("goal") not in ("max", "min"):
            problems.append(f"{name}：goal 只能是 max 或 min")
        seeds = exp.get("seeds")
        if (not isinstance(seeds, list) or not all(isinstance(s, int) for s in seeds)
                or len(set(seeds)) != len(seeds) or len(seeds) < MIN_SEEDS):
            problems.append(f"{name}：seeds 至少要有 {MIN_SEEDS} 个互不相同的整数")
        arms = exp.get("arms") or []
        if not arms:
            problems.append(f"{name}：至少要有一个组")
        names = [a.get("name") for a in arms]
        if len(set(names)) != len(names) or not all(names):
            problems.append(f"{name}：每个组都要有名字，且不能重名")
        for arm in arms:
            if arm.get("role") not in ROLES:
                problems.append(f"{name} / {arm.get('name')}：role 只能是 {'、'.join(ROLES)}")
            budget = arm.get("tuning_budget", 0)
            if not isinstance(budget, int) or budget < 0:
                problems.append(f"{name} / {arm.get('name')}：tuning_budget 必须是非负整数")
    return problems


def unequal_budgets(spec: dict) -> list:
    """调参预算少于本方法的基线。"""
    issues = []
    for exp in spec["experiments"]:
        method = max((a.get("tuning_budget", 0) for a in exp["arms"] if a["role"] == "method"), default=0)
        for arm in exp["arms"]:
            if arm["role"] == "baseline" and arm.get("tuning_budget", 0) < method:
                issues.append(f"{exp['id']} / {arm['name']}：调参预算 {arm.get('tuning_budget', 0)} 次，少于本方法的 {method} 次")
    return issues


def describe_arm(arm: dict) -> str:
    return f"{arm['name']}（{arm['role']}，调参 {arm.get('tuning_budget', 0)} 次）"


def main() -> int:
    parser = argparse.ArgumentParser(description="批准一份实验协议（只能由用户本人运行）")
    parser.add_argument("protocol_file", help="协议文件，例如 experiments/demo-gd-rate/protocol.json")
    parser.add_argument("--by", default=getpass.getuser(), help="批准人，默认是当前系统用户")
    parser.add_argument("--note", default="", help="备注")
    parser.add_argument("--allow-unequal-budget", action="store_true",
                        help="允许基线的调参预算少于本方法，必须同时用 --note 写明原因")
    args = parser.parse_args()

    path = Path(args.protocol_file).resolve()
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"读不了协议文件：{exc}")
        return 2
    problems = validate(spec)
    if problems:
        print("协议有问题，不能批准：\n  " + "\n  ".join(problems))
        return 2
    expected_path = (EXPERIMENTS / spec["id"] / "protocol.json").resolve()
    if path != expected_path:
        print(f"协议文件必须放在 {expected_path.relative_to(ROOT)}")
        return 2
    unequal = unequal_budgets(spec)
    if unequal and not (args.allow_unequal_budget and args.note):
        print("基线的调参预算少于本方法，对比会不公平：\n  " + "\n  ".join(unequal)
              + "\n确实需要的话，加上 --allow-unequal-budget，并用 --note 写明原因。")
        return 2

    print(f"协议 {spec['id']}：{spec.get('title', '')}")
    for exp in spec["experiments"]:
        print(f"- {exp['id']}：{exp['question']}")
        print(f"  组：{'、'.join(describe_arm(a) for a in exp['arms'])}")
        print(f"  种子：{exp['seeds']}　主指标：{exp['primary_metric']}（{'越大越好' if exp['goal'] == 'max' else '越小越好'}）")
        print(f"  实验前的预期：{exp['expected']}")
    if not sys.stdin.isatty():
        print("批准必须由你本人在终端里输入确认。")
        return 2
    if input(f"批准后协议即被冻结。输入协议编号 {spec['id']} 确认批准：").strip() != spec["id"]:
        print("已取消。")
        return 1

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.is_file() else {"protocols": []}
    old = next((e for e in manifest["protocols"] if e["id"] == spec["id"]), None)
    history = (old.get("history", []) + [{"sha256": old["sha256"], "approved_at": old["approved_at"]}]) if old else []
    entry = {
        "id": spec["id"],
        "file": str(path.relative_to(ROOT)),
        "sha256": sha256_file(path),
        "approved_by": args.by,
        "approved_at": datetime.date.today().isoformat(),
        "note": args.note,
        "history": history,
    }
    manifest["protocols"] = [e for e in manifest["protocols"] if e["id"] != spec["id"]] + [entry]
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已批准 {spec['id']}，记录在 {MANIFEST.relative_to(ROOT)}。"
          + ("旧版协议下的运行不再计入结果。" if old else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
