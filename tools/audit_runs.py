#!/usr/bin/env python3
"""实验审计关卡：核对实验是否严格按批准的协议进行，并汇总结果。

检查：
1. 协议已批准，文件和批准时一致
2. 账本的哈希链完整，上次审计时已有的记录一条都没少
3. 正式运行都在协议规定的实验、组和种子之内
4. 每个实验的每个组、每个种子都恰好有一次成功的正式运行，并且来自同一版代码
5. 调参运行没有超出预算，基线的调参次数不明显少于本方法
然后按种子汇总主指标（均值、标准差、95% 置信区间），并给出本方法和每个基线的配对比较。

用法：在项目根目录运行 python3 tools/audit_runs.py <协议编号>
报告写到 experiments/<协议编号>/audit.md。论文和简报里的实验数字只能来自这份报告。
退出码：0 通过；1 有检查未通过；2 协议不存在或还没有批准
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runlog import approved_entry, finite, now, protocol_dir, read_ledgers, select_final, sha256_file, summarize

BASELINE_TUNING_RATIO = 0.8  # 基线调参次数低于本方法的这个比例时提醒


def fmt(x: float) -> str:
    return f"{x:.4g}"


def run_label(r: dict) -> str:
    return f"{r.get('arm')} / 种子 {r.get('seed')}（{r['_where']}）"


def results_section(exp: dict, sel: dict, fail) -> list:
    """一个实验的结果表、配对比较和未计入结果的运行。"""
    metric, goal = exp["primary_metric"], exp["goal"]
    out = [f"## {exp['id']}", "",
           f"- 审稿人会问：{exp['question']}",
           f"- 实验前写下的预期：{exp['expected']}",
           f"- 主指标：{metric}（{'越大越好' if goal == 'max' else '越小越好'}），区间为 95% 置信区间（t 分布）",
           "", "| 组 | 角色 | n | 均值 | 标准差 | 95% 置信区间 |", "|---|---|---|---|---|---|"]
    values = {}
    for arm in exp["arms"]:
        runs = {seed: r for (name, seed), r in sel["runs"].items() if name == arm["name"]}
        bad = [seed for seed, r in runs.items() if not finite(r.get("metrics", {}).get(metric))]
        if bad:
            fail(f"{exp['id']} / {arm['name']}：种子 {bad} 的主指标 {metric} 缺失或不是有限数值")
        values[arm["name"]] = {seed: r["metrics"][metric] for seed, r in runs.items() if seed not in bad}
        vals = list(values[arm["name"]].values())
        if vals:
            st = summarize(vals)
            out.append(f"| {arm['name']} | {arm['role']} | {st['n']} | {fmt(st['mean'])} | {fmt(st['std'])} "
                       f"| [{fmt(st['low'])}, {fmt(st['high'])}] |")
        else:
            out.append(f"| {arm['name']} | {arm['role']} | 0 | – | – | – |")

    methods = [a["name"] for a in exp["arms"] if a["role"] == "method"]
    baselines = [a["name"] for a in exp["arms"] if a["role"] == "baseline"]
    if methods and baselines:
        out += ["", "配对比较只用两组都有的种子，提升为正表示本方法更好。", "",
                "| 比较 | 配对种子数 | 提升 | 95% 置信区间 | 判断 |", "|---|---|---|---|---|"]
        sign = 1 if goal == "max" else -1
        for m in methods:
            for b in baselines:
                seeds = sorted(set(values[m]) & set(values[b]))
                if len(seeds) < 2:
                    out.append(f"| {m} 对 {b} | {len(seeds)} | – | – | 配对种子不足 |")
                    continue
                st = summarize([sign * (values[m][s] - values[b][s]) for s in seeds])
                verdict = "显著更好" if st["low"] > 0 else "显著更差" if st["high"] < 0 else "差异不显著（区间包含 0）"
                out.append(f"| {m} 对 {b} | {st['n']} | {fmt(st['mean'])} | [{fmt(st['low'])}, {fmt(st['high'])}] | {verdict} |")

    excluded = [("当前代码下失败或中断", sel["failed"]), ("旧版代码，已被取代", sel["superseded"]),
                ("旧版协议下的运行", sel["old_protocol"])]
    if any(runs for _, runs in excluded):
        out += ["", "未计入结果的运行：", ""]
        for label, runs in excluded:
            for r in runs:
                error = f"：{r['error']}" if r.get("error") else ""
                out.append(f"- {label}：{run_label(r)}{error}")
    return out + [""]


def main() -> int:
    parser = argparse.ArgumentParser(description="实验审计关卡")
    parser.add_argument("protocol", help="协议编号，例如 demo-gd-rate")
    args = parser.parse_args()

    entry = approved_entry(args.protocol)
    if entry is None:
        print(f"协议 {args.protocol} 还没有批准（见 experiments/approved_protocols.json）。")
        return 2
    directory = protocol_dir(args.protocol)
    checks, failed = [], False

    def say(status: str, message: str):
        nonlocal failed
        failed |= status == "失败"
        checks.append(f"- [{status}] {message}")
        print(f"[{status}] {message}")

    def fail(message: str):
        say("失败", message)

    def write_report(sections: list) -> int:
        text = "\n".join([f"# 实验审计：{args.protocol}", "",
                          f"- 协议：{entry['file']}",
                          f"- 审计时间：{now()}",
                          f"- 结论：{'未通过' if failed else '通过'}", "",
                          "## 检查", "", *checks, "", *sections])
        (directory / "audit.md").write_text(text, encoding="utf-8")
        print(f"结果：{'有检查未通过' if failed else '全部通过'}，报告在 {directory.name}/audit.md")
        return 1 if failed else 0

    # 1. 协议
    protocol_file = directory / "protocol.json"
    if sha256_file(protocol_file) != entry["sha256"]:
        fail("协议文件在批准后被改动过，需要用户重新批准")
        return write_report([])
    spec = json.loads(protocol_file.read_text(encoding="utf-8"))
    say("通过", "协议已批准，文件和批准时一致")

    # 2. 账本
    records, problems, chains = read_ledgers(args.protocol)
    state_file = directory / ".audit_state.json"
    previous = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
    for name, head in previous.items():
        if head not in chains.get(name, []):
            problems.append(f"{name} 里上次审计时的最后一条记录不见了：审计之后有记录被删除")
    for problem in problems:
        fail(problem)
    if not problems:
        say("通过", f"账本完整：共 {len(records)} 条记录，哈希链没有断开")

    # 3. 越界的正式运行
    experiments = {e["id"]: e for e in spec["experiments"]}
    outside = []
    for r in records:
        if r.get("kind") != "final":
            continue
        exp = experiments.get(r.get("experiment"))
        if exp is None or r.get("arm") not in {a["name"] for a in exp["arms"]} or r.get("seed") not in exp["seeds"]:
            outside.append(f"{r.get('experiment')} / {run_label(r)}")
    if outside:
        fail("有正式运行不在协议规定的实验、组或种子之内：" + "；".join(outside))
    else:
        say("通过", "所有正式运行都在协议规定的实验、组和种子之内")

    # 4. 完整、不重复、同一版代码
    selected = select_final(spec, records, entry["sha256"])
    for exp_id, sel in selected.items():
        if sel["missing"]:
            fail(f"{exp_id}：缺少成功的正式运行：" + "、".join(f"{a} / 种子 {s}" for a, s in sel["missing"]))
        if sel["duplicates"]:
            fail(f"{exp_id}：同一版代码下，同一组同一种子成功了不止一次，可能在挑结果：" +
                 "、".join(f"{a} / 种子 {s}" for a, s in sel["duplicates"]))
        if not sel["missing"] and not sel["duplicates"]:
            say("通过", f"{exp_id}：每个组、每个种子都恰好有一次成功运行，来自同一版代码")
        if sel["superseded"]:
            say("提醒", f"{exp_id}：{len(sel['superseded'])} 次旧版代码的运行已被取代，不计入结果")
        if sel["old_protocol"]:
            say("提醒", f"{exp_id}：{len(sel['old_protocol'])} 次旧版协议下的运行，不计入结果")
        if sel["failed"]:
            say("提醒", f"{exp_id}：当前代码下有 {len(sel['failed'])} 次运行失败或中断，列在报告里")

    # 5. 调参预算
    over_budget = False
    for exp in spec["experiments"]:
        used = {a["name"]: sum(1 for r in records if r.get("kind") == "tune"
                               and r.get("experiment") == exp["id"] and r.get("arm") == a["name"])
                for a in exp["arms"]}
        over = [f"{a['name']} 用了 {used[a['name']]} 次，预算 {a.get('tuning_budget', 0)} 次"
                for a in exp["arms"] if used[a["name"]] > a.get("tuning_budget", 0)]
        if over:
            over_budget = True
            fail(f"{exp['id']}：调参超出预算：" + "；".join(over))
        method_used = max((used[a["name"]] for a in exp["arms"] if a["role"] == "method"), default=0)
        weak = [f"{a['name']} {used[a['name']]} 次" for a in exp["arms"]
                if a["role"] == "baseline" and used[a["name"]] < BASELINE_TUNING_RATIO * method_used]
        if weak:
            say("提醒", f"{exp['id']}：基线的调参次数明显少于本方法（{method_used} 次）：" + "；".join(weak))
    if not over_budget:
        say("通过", "调参次数都在预算之内")

    sections = []
    for exp in spec["experiments"]:
        sections += results_section(exp, selected[exp["id"]], fail)
    code = write_report(sections)
    if not problems:  # 只有账本完整时才记下这次审计看到的最后一条记录
        state_file.write_text(json.dumps({name: chain[-1] for name, chain in chains.items() if chain}, indent=2) + "\n",
                              encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
