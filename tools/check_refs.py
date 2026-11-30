#!/usr/bin/env python3
"""核实文献是否真实存在：用 OpenAlex 查 DOI、arXiv 编号或标题，并检查是否已撤稿。

用法（在项目根目录）：
  python3 tools/check_refs.py 10.1126/science.aab3050 arXiv:1706.03762 "Judgment under Uncertainty: Heuristics and Biases"
  python3 tools/check_refs.py --file refs.txt     # 每行一条，# 开头的行忽略
  python3 tools/check_refs.py --file refs.txt --bibtex references.bib     # 再把核实通过的文献导出成 BibTeX

只给标题时可能匹配到同名的其他文献（例如同名的书），能用 DOI 就用 DOI。
BibTeX 由 doi.org 按 DOI 生成，引用键统一改成“第一作者的姓 + 年份 + 标题里第一个实词”，例如 lake2015human。
退出码：0 全部核实通过；1 有找不到、只是疑似匹配或已撤稿的条目；2 有条目查询出错
"""

import argparse
import difflib
import json
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.openalex.org"
HEADERS = {"User-Agent": "Auto-Agent-check-refs/0.1"}
DOI_RE = re.compile(r"(10\.\d{4,9}/\S+)", re.I)
ARXIV_RE = re.compile(r"^(?:arxiv:\s*)?(\d{4}\.\d{4,5})(?:v\d+)?$", re.I)
TITLE_MATCH = 0.9  # 标题相似度低于这个值只算“疑似”
STOPWORDS = {"a", "an", "the", "on", "of", "in", "for", "and", "to", "with", "toward", "towards", "is", "are"}


def fetch(url: str) -> dict:
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def lookup_doi(doi: str):
    try:
        return fetch(f"{API}/works/doi:{urllib.parse.quote(doi.lower(), safe='/')}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def similarity(a: str, b: str) -> float:
    def normalize(s):
        return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return difflib.SequenceMatcher(None, normalize(a), normalize(b)).ratio()


def search_title(title: str):
    results = fetch(f"{API}/works?" + urllib.parse.urlencode({"search": title, "per-page": 5}))["results"]
    scored = [(similarity(title, w.get("display_name") or ""), w) for w in results]
    return max(scored, key=lambda pair: pair[0], default=(0.0, None))


def describe(work: dict) -> str:
    authors = [a["author"]["display_name"] for a in work.get("authorships", [])]
    first = (authors[0] + (" 等" if len(authors) > 1 else "")) if authors else "作者不详"
    source = ((work.get("primary_location") or {}).get("source") or {}).get("display_name") or "来源不详"
    doi = (work.get("doi") or "").replace("https://doi.org/", "")
    return (f"  {work.get('display_name')}\n"
            f"  {first} · {work.get('publication_year')} · {source} · 被引 {work.get('cited_by_count', 0)}"
            + (f" · DOI {doi}" if doi else ""))


def check(ref: str) -> tuple:
    """返回 (状态, 说明, OpenAlex 记录)。状态是 找到 / 疑似 / 未找到 / 撤稿 之一。"""
    arxiv = ARXIV_RE.match(ref)
    doi = DOI_RE.search(ref)
    if arxiv:
        work = lookup_doi(f"10.48550/arxiv.{arxiv.group(1)}")
    elif doi:
        work = lookup_doi(doi.group(1).rstrip(".,;"))
    else:
        score, work = search_title(ref)
        if work is not None and score < TITLE_MATCH:
            return "疑似", f"  没有完全匹配的标题，最接近的一篇（相似度 {score:.2f}）是：\n{describe(work)}", work
    if work is None:
        return "未找到", "  OpenAlex 里没有这条文献：可能写错了，也可能是编造的", None
    if work.get("is_retracted"):
        return "撤稿", describe(work), work
    return "找到", describe(work), work


def cite_key(work: dict, used: set) -> str:
    """引用键：第一作者的姓 + 年份 + 标题里第一个实词，例如 lake2015human。重名时依次加 b、c……"""
    authors = work.get("authorships", [])
    surname = authors[0]["author"]["display_name"].split()[-1] if authors else "anon"
    words = [w for w in re.findall(r"[A-Za-z]+", work.get("display_name") or "") if w.lower() not in STOPWORDS]
    raw = f"{surname}{work.get('publication_year') or ''}{words[0] if words else 'paper'}"
    base = re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode().lower())
    key, suffix = base, "b"
    while key in used:
        key, suffix = base + suffix, chr(ord(suffix) + 1)
    used.add(key)
    return key


def fetch_bibtex(doi: str, key: str) -> str:
    """从 doi.org 取 BibTeX，并把引用键换成 key。"""
    request = urllib.request.Request(f"https://doi.org/{urllib.parse.quote(doi, safe='/')}",
                                     headers={**HEADERS, "Accept": "application/x-bibtex"})
    with urllib.request.urlopen(request, timeout=30) as response:
        bib = response.read().decode("utf-8").strip()
    if not bib.startswith("@"):
        raise ValueError(f"doi.org 没有返回 BibTeX：{bib[:80]}")
    return re.sub(r"^(@\w+\s*\{)[^,]*,", lambda m: m.group(1) + key + ",", bib, count=1)


def main() -> int:
    parser = argparse.ArgumentParser(description="用 OpenAlex 核实文献是否真实存在、是否已撤稿")
    parser.add_argument("refs", nargs="*", help="DOI、arXiv 编号（如 arXiv:1706.03762）或论文标题")
    parser.add_argument("--file", help="从文件读取，每行一条，# 开头的行忽略")
    parser.add_argument("--bibtex", metavar="文件", help="把核实通过的文献导出成 BibTeX，写到这个文件")
    args = parser.parse_args()
    refs = [r.strip() for r in args.refs if r.strip()]
    if args.file:
        with open(args.file, encoding="utf-8") as fh:
            refs += [line.strip() for line in fh if line.strip() and not line.lstrip().startswith("#")]
    if not refs:
        parser.error("至少给一条文献")
    paper_dir = Path(__file__).resolve().parent.parent / "paper"
    if args.bibtex and (not args.bibtex.endswith(".bib") or paper_dir not in Path(args.bibtex).resolve().parents):
        parser.error("--bibtex 只能写到 paper/ 下的 .bib 文件")

    problems = errors = 0
    found = []
    for ref in refs:
        try:
            status, detail, work = check(ref)
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as exc:
            errors += 1
            print(f"[出错] {ref}\n  查询失败：{exc}")
            continue
        problems += status != "找到"
        print(f"[{status}] {ref}\n{detail}")
        if status == "找到":
            found.append(work)

    passed = len(refs) - problems - errors
    print(f"共 {len(refs)} 条：{passed} 条核实通过" + (f"，{problems} 条有问题" if problems else "")
          + (f"，{errors} 条查询出错" if errors else ""))

    if args.bibtex:
        used, seen, entries = set(), set(), []
        for work in found:
            doi = (work.get("doi") or "").replace("https://doi.org/", "").lower()
            if not doi:
                print(f"[跳过] {work.get('display_name')}：没有 DOI，导不出 BibTeX")
                continue
            if doi in seen:
                continue
            seen.add(doi)
            key = cite_key(work, used)
            try:
                entries.append(fetch_bibtex(doi, key))
                print(f"[BibTeX] {key}：{work.get('display_name')}")
            except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                errors += 1
                print(f"[出错] {doi} 导出 BibTeX 失败：{exc}")
        Path(args.bibtex).write_text("% 由 tools/check_refs.py 根据核实通过的文献生成，不要手写\n\n"
                                     + "\n\n".join(entries) + "\n", encoding="utf-8")
        print(f"已写入 {args.bibtex}，共 {len(entries)} 条")

    return 2 if errors else 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
