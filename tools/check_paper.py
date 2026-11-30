#!/usr/bin/env python3
r"""论文检查：确认初稿里的引用、Lean 验证标记和图都站得住。

检查：
1. 每个 \cite 的键都在参考文献（.bib）里
2. 参考文献里的每一条都有 DOI，并且在 OpenAlex 里查得到、没有撤稿
3. 每个 \leanverified{定理名} 都是 lean/approved.json 里登记过的证明
4. 每个 \includegraphics 的文件都存在

\leanverified 只核对定理有没有登记；证明是否通过，请另外运行 tools/lean_gate.py。

用法：在项目根目录运行 python3 tools/check_paper.py paper/<slug>/main.tex
退出码：0 全部通过；1 有检查未通过；2 文件读不了或网络出错
"""

import json
import re
import sys
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_refs import check

ROOT = Path(__file__).resolve().parent.parent
LEAN_MANIFEST = ROOT / "lean" / "approved.json"
COMMENT_RE = re.compile(r"(?<!\\)%.*")
INPUT_RE = re.compile(r"\\(?:input|include|subfile)\{([^}]+)\}")
CITE_RE = re.compile(r"\\[a-zA-Z]*cite[a-zA-Z]*\*?(?:\[[^\]]*\]){0,2}\{([^}]*)\}")
BIB_RE = re.compile(r"\\bibliography\{([^}]+)\}|\\addbibresource(?:\[[^\]]*\])?\{([^}]+)\}")
LEAN_RE = re.compile(r"\\leanverified\{([^}]+)\}")
GRAPHICS_RE = re.compile(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}")
ENTRY_RE = re.compile(r"^\s*@(\w+)\s*\{\s*([^,\s]+)\s*,", re.M)
DOI_FIELD_RE = re.compile(r"\bdoi\s*=\s*[{\"]\s*([^}\"]+?)\s*[}\"]", re.I)
GRAPHICS_EXTENSIONS = ("", ".pdf", ".png", ".jpg", ".jpeg", ".eps")


def read_tex(path: Path, seen: set) -> str:
    """读入 .tex 并展开 \\input、\\include，去掉注释。"""
    if path in seen or not path.is_file():
        return ""
    seen.add(path)
    text = "\n".join(COMMENT_RE.sub("", line) for line in path.read_text(encoding="utf-8").splitlines())
    def expand(match):
        child = (path.parent / match.group(1)).resolve()
        return read_tex(child if child.suffix else child.with_suffix(".tex"), seen)
    return INPUT_RE.sub(expand, text)


def bib_entries(path: Path) -> dict:
    """{引用键: 这一条的全文}，跳过 @comment、@string、@preamble。"""
    text = path.read_text(encoding="utf-8")
    matches = list(ENTRY_RE.finditer(text))
    entries = {}
    for i, m in enumerate(matches):
        if m.group(1).lower() in ("comment", "string", "preamble"):
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        entries[m.group(2)] = text[m.start():end]
    return entries


def main() -> int:
    if len(sys.argv) != 2:
        print("用法：python3 tools/check_paper.py paper/<slug>/main.tex")
        return 2
    main_tex = Path(sys.argv[1]).resolve()
    if not main_tex.is_file():
        print(f"找不到 {sys.argv[1]}")
        return 2
    base = main_tex.parent
    tex = read_tex(main_tex, set())
    failed = False

    def say(status: str, message: str):
        nonlocal failed
        failed |= status == "失败"
        print(f"[{status}] {message}")

    # 1. 引用键
    cited = {k.strip() for group in CITE_RE.findall(tex) for k in group.split(",") if k.strip() and k.strip() != "*"}
    bib_files = [(base / name.strip()).with_suffix(".bib") for m in BIB_RE.finditer(tex)
                 for name in (m.group(1) or m.group(2)).split(",")]
    entries = {}
    for bib in bib_files:
        if bib.is_file():
            entries.update(bib_entries(bib))
        else:
            say("失败", f"找不到参考文献文件 {bib.relative_to(ROOT) if ROOT in bib.parents else bib}")
    missing = sorted(cited - entries.keys())
    if missing:
        say("失败", "这些引用键不在参考文献里：" + "、".join(missing))
    else:
        say("通过", f"{len(cited)} 个引用键都在参考文献里")
    unused = sorted(entries.keys() - cited)
    if unused:
        say("提醒", "参考文献里有正文没有引用的条目：" + "、".join(unused))

    # 2. 参考文献逐条核实
    for key, entry in sorted(entries.items()):
        doi = DOI_FIELD_RE.search(entry)
        if doi is None:
            say("失败", f"{key}：没有 DOI，无法核实。参考文献请用 tools/check_refs.py --bibtex 生成")
            continue
        try:
            status, _, _ = check(doi.group(1))
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as exc:
            print(f"[出错] {key}：查询失败：{exc}")
            return 2
        if status == "找到":
            say("通过", f"{key}：已核实")
        else:
            say("失败", f"{key}：{status}（DOI {doi.group(1)}）")

    # 3. Lean 验证标记
    proofs = set()
    if LEAN_MANIFEST.is_file():
        for statement in json.loads(LEAN_MANIFEST.read_text(encoding="utf-8")).get("statements", []):
            proofs |= {o["proof"] for o in statement.get("obligations", [])}
    marked = [name.strip() for name in LEAN_RE.findall(tex)]
    unknown = sorted({name for name in marked if name not in proofs})
    if unknown:
        say("失败", "这些 \\leanverified 的定理没有登记在 lean/approved.json 里：" + "、".join(unknown))
    elif marked:
        say("通过", f"{len(marked)} 个 \\leanverified 标记都对应登记过的证明（是否通过请运行 tools/lean_gate.py）")

    # 4. 图
    absent = [g for g in GRAPHICS_RE.findall(tex)
              if not any((base / (g.strip() + ext)).is_file() for ext in GRAPHICS_EXTENSIONS)]
    if absent:
        say("失败", "找不到这些图：" + "、".join(absent))
    else:
        say("通过", f"{len(GRAPHICS_RE.findall(tex))} 张图的文件都在")

    print("结果：" + ("有检查未通过" if failed else "全部通过"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
