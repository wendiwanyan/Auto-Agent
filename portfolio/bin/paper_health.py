#!/usr/bin/env python3
"""论文体检（零花费，不编译，不调用模型）。

用法（中台的"论文体检"规则这样调用，在 Auto-Agent 根目录）：
  python3 -I portfolio/bin/paper_health.py --all
  python3 -I portfolio/bin/paper_health.py --paper demo-main

只读登记表里每篇论文目录下已有的东西：main.tex 顺着 \\input 找到的源文件、bib、main.log 和 main.aux。
数 \\pending、VERIFY 和 bib 条目，读页数和正文最后一节的起始页，标出"源文件比构建产物新"。
页数超限、还没构建这类已知情况只写进结果，不算失败；只有读不了文件才打印"[失败] …"并以 1 退出，
免得每天推同一件事。结果写到 portfolio/state/paper_health.json，并在 history/ 每天留一份。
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


def papers_from_registry(guard, store):
    """登记表里所有写了 dir 的论文。登记表坏了就用上一份合法的。返回 (论文列表, 错误)。"""
    registry, error = lib.load_json(guard, guard.portfolio / "registry.json")
    if error or not isinstance(registry, dict):
        fallback = store.read_json("lastgood/registry.json")
        if not isinstance(fallback, dict):
            return None, f"登记表读不了：{error or '格式不对'}"
        registry = fallback
    papers = []
    for project in registry.get("projects", []):
        for paper in ((project or {}).get("outputs") or {}).get("papers", []):
            if isinstance(paper, dict) and paper.get("dir"):
                papers.append(dict(paper, project=project.get("key")))
    return papers, None


def describe(result: dict) -> str:
    parts = []
    if result.get("built"):
        main = result.get("pages_main")
        limit = result.get("page_limit")
        parts.append(f"{result.get('pages_total')} 页" + (f"（正文到约第 {main} 页" + (f"，上限 {limit}" if limit else "") + "）" if main else ""))
    else:
        parts.append(result.get("note") or "还没有构建产物")
    if result.get("pending_lines") is not None:
        parts.append(f"\\pending {result['pending_lines']} 行")
    if result.get("bib_total") is not None:
        parts.append(f"bib {result['bib_total']} 条，VERIFY {result.get('bib_verify')} 处")
    if result.get("undefined_refs") or result.get("undefined_cites"):
        parts.append(f"未定义引用 {result.get('undefined_refs', 0) + result.get('undefined_cites', 0)} 处")
    if result.get("built_at"):
        parts.append(f"构建于 {result['built_at'][5:16].replace('T', ' ')}")
    if result.get("sources_newer_than_build"):
        parts.append("源文件比构建产物新")
    return f"{result.get('id')}：" + "；".join(parts)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="论文体检：只读已有的构建产物，不编译")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="检查登记表里所有有本地目录的论文")
    group.add_argument("--paper", help="只检查这一篇（论文编号）")
    parser.add_argument("--root", help="Auto-Agent 根目录（测试用）")
    parser.add_argument("--now", help="当作现在的本机时间（测试用）")
    parser.add_argument("--no-write", action="store_true", help="只打印，不写 portfolio/state/")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else ROOT
    now = lib.to_local(args.now) if args.now else lib.now_local()
    try:
        guard = lib.Guard(lib.load_probe(root / "portfolio" / "probe.json"), root)
    except lib.ProbeError as exc:
        print(f"[失败] 论文体检不能用：probe.json {exc}")
        return 1
    store = lib.StateStore(guard.state_dir)
    papers, error = papers_from_registry(guard, store)
    if papers is None:
        print(f"[失败] {lib.sanitize_text(error, 200)}")
        return 1
    if args.paper:
        papers = [p for p in papers if p.get("id") == args.paper]
        if not papers:
            print(f"[失败] 登记表里没有写了本地目录的论文 {args.paper}")
            return 1
    results, failures = [], []
    for paper in papers:
        result = lib.paper_health(guard, paper)
        result["project"] = paper.get("project")
        results.append(result)
        if result.get("ok") is False:
            failures.append(f"[失败] {paper.get('id')}：{'；'.join(result.get('errors') or ['读不了'])}")
        else:
            print(lib.sanitize_text(describe(result), 300))
    for line in failures:
        print(lib.sanitize_text(line, 300))
    if not args.no_write:
        doc = lib.sanitize({"version": 1, "at": lib.iso(now), "papers": results})
        store.write_json("paper_health.json", doc)
        store.write_json(f"history/paper_health-{now:%Y-%m-%d}.json", doc)
        store.prune("history", "paper_health-", 45, now.date())
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
