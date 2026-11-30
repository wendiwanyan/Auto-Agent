#!/usr/bin/env python3
"""每周上下文清理（不调用模型，只挪不删）。context-janitor skill 和中台的三条规则都调用它。

用法（在 Auto-Agent 根目录）：
  python3 -I portfolio/bin/janitor.py scan --all             收集证据，写 hub/reports/janitor/<日期>/evidence-<项目>.json
  python3 -I portfolio/bin/janitor.py propose --all          把评审写的 plan-<项目>.json 过一遍硬规则，发中台事件，推卡片
  python3 -I portfolio/bin/janitor.py apply --project <项目>  只有卡片同意后由中台调用：把提案里的东西挪进回收站
  python3 -I portfolio/bin/janitor.py restore --project <项目> --batch <批次> [--path <相对路径>]   挪回原处
  python3 -I portfolio/bin/janitor.py status                 回收站里有什么、有哪些提案

Agent 基本用 Bash 的 grep、find、cat 找文件，.ignore 和 deny 规则都拦不住它们，所以只有挪出项目目录才算清理。
回收站（janitor.json 的 attic）在项目目录外面，和项目在同一个卷上，靠改名挪动。这个脚本没有删除文件的代码。

硬规则（janitor.json）：受保护的路径不挪；项目的活文档、代码和外部页面还在引用的不挪；最近改过的不挪。
apply 还要查中台数据库：这个项目最新的 janitor/proposed 事件有正在运行的任务（你点了同意才会有），
事件摘要（卡片上写的内容）和提案对得上。两样都满足才动手，所以 Agent 自己跑 apply 动不了文件。

发现问题时打印"[失败] …"并以 1 退出，中台据此推送。
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG = Path(__file__).resolve().parent / "janitor.json"
REPORTS = ROOT / "hub" / "reports" / "janitor"           # 证据和评审写的 plan；模型任务能读能写
REVIEW = REPORTS / "review"                              # 这里有文件，中台才起模型评审
STATE_FILE = ROOT / "portfolio" / "state" / "janitor" / "state.json"  # 提案和指纹；模型任务碰不到
HUB_STATE = Path(os.environ.get("HUB_STATE_DIR", ROOT / "hub" / "state"))
DOCS_LOG = Path.home() / ".claude" / "skills" / "project-docs" / "scripts" / "docs_log.py"

SKIP_DIRS = {".git", "__pycache__"}
TEXT_EXT = {".md", ".txt", ".py", ".sh", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".tex", ".bib", ".html", ".htm",
            ".js", ".ts", ".css", ".csv", ".tsv", ".lean", ".log", ".cfg", ".ini", ".rst", ".ipynb", ".svg"}
CODE_EXT = {".py", ".sh", ".json", ".yaml", ".yml", ".toml", ".tex", ".html", ".htm", ".js", ".ts", ".css", ".lean", ".cfg", ".ini"}
DOC_EXT = {".md", ".txt", ".pdf", ".zip", ".gz", ".tgz", ".tar", ".html", ".htm", ".docx", ".pptx", ".log", ".rst", ".bak"}
HARD_DOCS = ("CLAUDE.md", "AGENTS.md", "docs/NOW.md", "docs/DECISIONS.md", "docs/EVIDENCE.md", "docs/PROJECT.md")
NEVER_TRAVERSE = ("docs/MAP.md", "docs/LOG.md")  # 地图和日志什么都提，README 也一样：提到不等于还在用
TOKENS_PER_BYTE = 0.25                      # 估算：4 字节算 1 个 token
GENERIC_NAMES = {"readme.md", "index.html", "main.tex", "main.py", "main.log", "main.aux", "config.json", "__init__.py",
                 "paper", "data", "assets", "scripts", "code", "figures", "archive", "backup", "results", "logs", "docs",
                 "tests", "test", "src", "lib", "build", "dist", "images", "notes", "tools", "utils", "models", "output"}
STALE_NAME = re.compile(r"(?:^|[_\-. ])(old|bak|backup|orig|copy|deprecated)(?:[_\-. ]|\d*$)|副本|旧版|~$", re.IGNORECASE)
VERSION_TOKEN = re.compile(r"[_\-. ]?(?:v\d+(?:\.\d+)*|20\d\d[-_]?\d\d[-_]?\d\d|final\d*|new|latest)(?=$|[_\-. ])", re.IGNORECASE)
ASCII_TOKEN = re.compile(r"[A-Za-z0-9_.\-+/]+")
COMMAND_TOKEN = re.compile(r"[^\s'\"`;|&<>()=,:]+")
TIMESTAMP = re.compile(r'"timestamp"\s*:\s*"([^"]+)"')


class Fail(Exception):
    pass


def load_config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def attic_root(config) -> Path:
    return Path(os.path.expanduser(config["attic"]))


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"fingerprints": {}, "proposals": {}, "plans_done": {}}


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def is_under(rel: str, parent: str) -> bool:
    return rel == parent or rel.startswith(parent + "/")


def protected_reason(rel: str, config: dict, project: dict) -> str | None:
    """路径本身（或它里面固定知道的东西）受保护时返回原因。目录里面还要用 tree_stats 查。"""
    for keep in list(config["protect_paths"]) + list(project.get("protect_paths", [])):
        if is_under(rel, keep):
            return f"受保护：{keep}"
        if keep.startswith(rel + "/"):
            return f"里面有受保护的 {keep}"
    return protected_shape(rel, config)


def protected_shape(rel: str, config: dict) -> str | None:
    parts = rel.split("/")
    for part in parts:
        if part in config["protect_segments"]:
            return f"结果或检查点目录：{part}"
    if any(rel.endswith(suffix) for suffix in config["protect_suffixes"]):
        return f"检查点或模型文件：{parts[-1]}"
    return None


def tree_stats(path: Path, rel: str, config: dict) -> dict:
    """一个文件或目录的大小、最新修改时间、文本量，以及里面有没有受保护的东西。不跟符号链接。"""
    stats = {"files": 0, "size": 0, "newest": 0.0, "text_bytes": 0, "protected": None, "links": 0}

    def add(file_path: Path, file_rel: str):
        st = file_path.lstat()
        stats["files"] += 1
        stats["size"] += st.st_size
        stats["newest"] = max(stats["newest"], st.st_mtime)
        if file_path.suffix.lower() in TEXT_EXT:
            stats["text_bytes"] += st.st_size
        if stats["protected"] is None:
            stats["protected"] = protected_shape(file_rel, config)

    if path.is_symlink():
        stats["links"] += 1
    elif path.is_file():
        add(path, rel)
    else:
        for folder, dirnames, filenames in os.walk(path):
            sub = os.path.relpath(folder, path)
            prefix = rel if sub == "." else f"{rel}/{sub}"
            for name in dirnames:
                if (Path(folder) / name).is_symlink():
                    stats["links"] += 1
            for name in filenames:
                add(Path(folder) / name, f"{prefix}/{name}")
    return stats


def walk_project(root: Path, config: dict) -> tuple:
    """项目里的文件和依赖、缓存区（zones）。依赖区算成一个整体，不往里走。"""
    files, zones = {}, {}
    for folder, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(folder, root)
        rel_dir = "" if rel_dir == "." else rel_dir
        keep = []
        for name in dirnames:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if name in SKIP_DIRS or (Path(folder) / name).is_symlink():
                continue
            if name in config["zone_names"]:
                zones[rel] = tree_stats(root / rel, rel, config)
                continue
            keep.append(name)
        dirnames[:] = keep
        for name in filenames:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            path = Path(folder) / name
            if name == ".DS_Store" or path.is_symlink():
                continue
            st = path.lstat()
            files[rel] = {"size": st.st_size, "mtime": st.st_mtime}
    return files, zones


def distinctive(name: str, is_dir: bool = False) -> bool:
    return name.lower() not in GENERIC_NAMES and len(name) >= (5 if is_dir else 8)


class References:
    """谁还在引用一个路径（knip 的做法：从入口算可达性，走不到的才算死的）。
    入口：活文档、docs/ref、受保护的目录、外部的登记和页面、最近被 Agent 碰过的代码。代码顺着路径继续走；
    别的 md 被活文件提到也算活，但不往下传，否则一份旧文档就能把它提过的旧文件全保住。
    活文件的引用是 hard，有就不能挪。其余的提及（MAP、LOG、README、旧文档）是 soft，只报给评审看。"""

    def __init__(self, root: Path, files: dict, project: dict, config: dict, touched=()):
        self.files = files
        self.name_count = {}
        for rel in files:
            name = rel.rsplit("/", 1)[-1]
            self.name_count[name] = self.name_count.get(name, 0) + 1
        sources, seeds = {}, []
        for rel in files:
            if self._readable(rel):
                text = self._read(root / rel, 1_000_000 if rel.endswith((".json", ".jsonl")) else 5_000_000)
                if text is not None:
                    sources[rel] = text
        keeps = list(project.get("protect_paths", []))
        for rel in sources:
            if not self._traversable(rel):
                continue
            if rel in HARD_DOCS or is_under(rel, "docs/ref") or any(is_under(rel, k) for k in keeps):
                seeds.append(rel)
            elif rel in touched and Path(rel).suffix.lower() in CODE_EXT:
                seeds.append(rel)
        for pattern in project.get("external_refs", []):
            matches = sorted(Path("/").glob(pattern.lstrip("/"))) if "*" in pattern else [Path(pattern)]
            for path in matches:
                text = self._read(path, 5_000_000) if path.is_file() else None
                if text is not None:
                    sources[f"外部:{path}"] = text
                    if path.suffix.lower() != ".md":
                        seeds.append(f"外部:{path}")
        self.live = self._reachable(sources, seeds)
        self.tokens = {"hard": {}, "soft": {}}
        self.blobs = {"hard": [], "soft": []}
        for source, text in sources.items():
            cls = "hard" if source in self.live and self._counts_as_hard(source, keeps) else "soft"
            self.blobs[cls].append((source, text))
            self._index(self.tokens[cls], source, text)

    @staticmethod
    def _traversable(rel: str) -> bool:
        return rel not in NEVER_TRAVERSE and not Path(rel).name.lower().startswith("readme")

    def _counts_as_hard(self, source: str, keeps: list) -> bool:
        if source.startswith("外部:"):
            return True
        if not self._traversable(source):
            return False
        if Path(source).suffix.lower() in CODE_EXT:
            return True
        return source in HARD_DOCS or is_under(source, "docs/ref") or any(is_under(source, k) for k in keeps)

    @staticmethod
    def _readable(rel: str) -> bool:
        return not is_under(rel, "docs/archive") and Path(rel).suffix.lower() in CODE_EXT | {".md", ".txt", ".rst"}

    @staticmethod
    def _read(path: Path, limit: int) -> str | None:
        try:
            return path.read_text(encoding="utf-8", errors="replace") if path.stat().st_size <= limit else None
        except OSError:
            return None

    def _reachable(self, sources: dict, seeds: list) -> set:
        by_tail, foreign = {}, []
        for rel in self.files:
            pieces = rel.split("/")
            name = pieces[-1]
            for start in range(len(pieces)):
                if start < len(pieces) - 1 or (distinctive(name) and self.name_count[name] == 1):
                    by_tail.setdefault("/".join(pieces[start:]), []).append(rel)
            if rel in sources and not name.isascii() and distinctive(name):
                foreign.append((name, rel))
        keeps_going = lambda rel: rel.startswith("外部:") or (self._traversable(rel) and (Path(rel).suffix.lower() in CODE_EXT or rel in seeds))
        live, frontier = set(seeds), list(seeds)
        while frontier:
            text = sources[frontier.pop()]
            found = []
            for token in set(ASCII_TOKEN.findall(text)):
                pieces = [p for p in token.split("/") if p and p != "."]
                for start in range(len(pieces)):
                    hits = by_tail.get("/".join(pieces[start:]))
                    if hits:
                        found += hits
                        break
            found += [rel for name, rel in foreign if rel not in live and name in text]  # 中文文件名切词切不出来
            for rel in found:
                if rel not in live:
                    live.add(rel)
                    if rel in sources and keeps_going(rel):
                        frontier.append(rel)
        return live

    @staticmethod
    def _index(table: dict, source: str, text: str) -> None:
        for token in set(ASCII_TOKEN.findall(text)):
            pieces = [p for p in token.split("/") if p and p != "."]
            for size in range(1, min(len(pieces), 8) + 1):
                for start in range(0, len(pieces) - size + 1):
                    entry = table.setdefault("/".join(pieces[start:start + size]), [])
                    if len(entry) < 16 and source not in entry:
                        entry.append(source)

    def find(self, rel: str, is_dir: bool = False) -> dict:
        name = rel.rsplit("/", 1)[-1]
        needles = [rel] if "/" in rel or distinctive(name, is_dir) else []
        if is_dir and not needles:  # archive、paper 这种通用目录名，只认写成"archive/"的
            needles = [rel + "/"]
        specific = re.search(r"[_\-0-9]", name) or not name.isascii() if is_dir else self.name_count.get(name, 0) == 1
        if specific and distinctive(name, is_dir) and name not in needles:  # analysis、train.py 这种名字到处都有，单独出现不算引用
            needles.append(name)
        out = {}
        for cls in ("hard", "soft"):
            sources = []
            for needle in needles:
                if needle.isascii() and not needle.endswith("/"):
                    sources += self.tokens[cls].get(needle, [])
                else:  # 中文文件名前后常常贴着中文，切词切不出来
                    sources += [source for source, text in self.blobs[cls] if needle in text][:8]
            out[cls] = sorted({s for s in sources if not is_under(s, rel)})[:12]
        return out

    def find_tree(self, rel: str, is_dir: bool) -> dict:
        """目录要连里面的文件一起查：哪个文件还被活文档引用，整个目录就不能挪。特别大的依赖区只查目录本身。"""
        out = self.find(rel, is_dir)
        if is_dir:
            members = [m for m in self.files if m.startswith(rel + "/")]
            for member in members[:5000]:
                hits = [s for s in self.find(member)["hard"] if not is_under(s, rel)]
                if hits:
                    out["hard"] = sorted(set(out["hard"]) | {f"{hits[0]} 引用 {member}"})[:5]
                    if len(out["hard"]) >= 3:
                        break
        return out


class Touches:
    """过去 window_days 天里 Agent 碰过哪些路径：Read、Edit、Write 的路径和 Bash 命令里提到的路径。只留路径和次数。"""

    def __init__(self, root: Path, files: dict, zones: dict, project: dict, config: dict):
        self.root = str(root)
        self.counts, self.last = {}, {}
        self.tops = {rel.split("/")[0] for rel in list(files) + list(zones)}
        self.by_name = {}
        for rel in sorted(files, key=lambda r: (r.count("/"), r)):
            name = rel.rsplit("/", 1)[-1]
            if distinctive(name):
                self.by_name.setdefault(name, rel)  # 同名的只算路径最浅的：服务器上的同名文件、打包的副本不该算到每一份头上
        self.cutoff = (now() - datetime.timedelta(days=config["window_days"])).strftime("%Y-%m-%dT%H:%M:%S")
        cutoff_ts = time.time() - config["window_days"] * 86400
        home = Path.home()
        for name in project.get("transcript_dirs", []):
            folder = home / ".claude" / "projects" / name
            for log in list(folder.glob("*.jsonl")) + list(folder.glob("*/subagents/*.jsonl")):
                if log.stat().st_mtime >= cutoff_ts:
                    self._merge(self._read_own(log))
        for pattern in config.get("shared_logs", []):
            for log in home.glob(pattern):
                if log.stat().st_mtime >= cutoff_ts:
                    self._merge(self._read_shared(log))

    def _merge(self, seen: list) -> None:
        for rel, stamp in seen:
            self.counts[rel] = self.counts.get(rel, 0) + 1
            if stamp > self.last.get(rel, ""):
                self.last[rel] = stamp

    def _mark(self, seen: list, token: str, stamp: str, abs_only: bool = False) -> None:
        token = token.strip()
        if token.startswith(self.root + "/"):
            rel = token[len(self.root) + 1:]
        elif abs_only or token.startswith(("/", "~", "-")):
            return
        else:
            rel = token[2:] if token.startswith("./") else token
        pieces = [p for p in rel.split("/") if p]
        if pieces and pieces[0] in self.tops:
            for size in range(1, len(pieces) + 1):
                seen.append(("/".join(pieces[:size]), stamp))
        elif not abs_only and pieces and pieces[-1] in self.by_name:
            seen.append((self.by_name[pieces[-1]], stamp))

    def _read_own(self, log: Path) -> list:
        seen = []
        with open(log, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"tool_use"' not in line:
                    continue
                stamp_match = TIMESTAMP.search(line)
                stamp = stamp_match.group(1) if stamp_match else ""
                if stamp < self.cutoff:
                    continue
                try:
                    content = (json.loads(line).get("message") or {}).get("content")
                except ValueError:
                    continue
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    args = block.get("input") or {}
                    if block.get("name") in ("Read", "Edit", "Write", "MultiEdit"):
                        self._mark(seen, str(args.get("file_path", "")), stamp)
                    elif block.get("name") == "Bash":
                        for token in COMMAND_TOKEN.findall(str(args.get("command", ""))):
                            self._mark(seen, token, stamp)
        return seen

    def _read_shared(self, log: Path) -> list:
        """别的目录的会话只认项目绝对路径。清理评审自己的会话不算：不然它看一眼，候选就永远算"有人读"。"""
        seen = []
        with open(log, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "context-janitor" in line:
                    return []
                if self.root not in line:
                    continue
                stamp_match = TIMESTAMP.search(line)
                stamp = stamp_match.group(1) if stamp_match else ""
                if stamp < self.cutoff:
                    continue
                for token in COMMAND_TOKEN.findall(line.replace("\\n", " ").replace('\\"', " ")):
                    self._mark(seen, token, stamp, abs_only=True)
        return seen

    def get(self, rel: str) -> dict:
        return {"count": self.counts.get(rel, 0), "last": self.last.get(rel) or None}

    def touched_files(self, files: dict) -> set:
        return {rel for rel in self.counts if rel in files}


def family_key(rel: str) -> str | None:
    path = Path(rel)
    stem, count = VERSION_TOKEN.subn("", path.stem)
    return f"{path.parent}/{stem}{path.suffix}" if count and stem else None


def version_rank(rel: str, mtime: float) -> tuple:
    stem = Path(rel).stem
    date = max(re.findall(r"20\d\d[-_]?\d\d[-_]?\d\d", stem), default="").replace("-", "").replace("_", "")
    version = max((tuple(int(x) for x in v.split(".")) for v in re.findall(r"[vV](\d+(?:\.\d+)*)", stem)), default=())
    return (date, version, mtime)


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def signals_for_files(root: Path, files: dict, config: dict) -> dict:
    """文件名和内容上的旧版本信号：同名不同版本、一模一样的副本、名字写着旧。"""
    signals = {}

    def note(rel, text):
        signals.setdefault(rel, []).append(text)

    families = {}
    for rel, info in files.items():
        key = family_key(rel)
        if key:
            families.setdefault(key, []).append(rel)
        if STALE_NAME.search(Path(rel).stem):
            note(rel, "名字写着旧版或备份")
    for members in families.values():
        if len(members) >= 2:
            newest = max(members, key=lambda r: version_rank(r, files[r]["mtime"]))
            for rel in members:
                if rel != newest:
                    note(rel, f"有更新的版本：{newest}")
    by_size = {}
    for rel, info in files.items():
        if 4096 <= info["size"] <= config["hash_limit_bytes"]:
            by_size.setdefault(info["size"], []).append(rel)
    hashes = {}
    for members in by_size.values():
        if len(members) >= 2:
            for rel in members:
                try:
                    hashes.setdefault(file_hash(root / rel), []).append(rel)
                except OSError:
                    pass
    for members in hashes.values():
        if len(members) >= 2:
            keep = min(members, key=lambda r: (r.count("/"), r))  # 留路径最浅的
            for rel in members:
                if rel != keep:
                    note(rel, f"和 {keep} 内容完全相同")
    return signals


def collect_candidates(root: Path, files: dict, zones: dict, refs: References, touches: Touches, config: dict, project: dict) -> list:
    quiet = time.time() - config["quiet_days"] * 86400
    signals = signals_for_files(root, files, config)
    file_refs = {}

    def refs_of(rel):
        if rel not in file_refs:
            file_refs[rel] = refs.find(rel)
        return file_refs[rel]

    def movable(rel, within=None):
        if files[rel]["mtime"] >= quiet or protected_shape(rel, config):
            return False
        if any(not (within and is_under(source, within)) for source in refs_of(rel)["hard"]):
            return False
        return rel in signals or not touches.get(rel)["count"]

    def cold(rel):
        return movable(rel) and not touches.get(rel)["count"]

    children, dir_files = {}, {}
    for rel in files:
        parts = rel.split("/")
        for size in range(1, len(parts)):
            parent = "/".join(parts[:size])
            dir_files.setdefault(parent, []).append(rel)
            children.setdefault("/".join(parts[:size - 1]), set()).add(parent)

    chosen = []
    keeps = list(config["protect_paths"]) + list(project.get("protect_paths", []))

    def visit(folder: str) -> None:
        reason = protected_reason(folder, config, project)
        if reason and not any(k.startswith(folder + "/") for k in keeps):
            return
        members = dir_files[folder]
        if len(members) >= 2 and not reason and not touches.get(folder)["count"] and not refs.find(folder, True)["hard"] and all(movable(m, folder) for m in members):
            chosen.append((folder, "dir", [f"整个目录没有活引用，过去 {config['window_days']} 天没被碰过"]))
            return
        for child in sorted(children.get(folder, [])):
            visit(child)

    for top in sorted(children.get("", [])):
        visit(top)
    inside = lambda rel: any(is_under(rel, c[0]) for c in chosen)
    for rel in sorted(files):
        if inside(rel) or protected_reason(rel, config, project):
            continue
        if rel in signals:
            chosen.append((rel, "file", signals[rel]))
        elif Path(rel).suffix.lower() in DOC_EXT and cold(rel):
            chosen.append((rel, "file", [f"没有活引用，过去 {config['window_days']} 天没被碰过"]))
    for rel in sorted(zones):
        if not inside(rel) and not protected_reason(rel, config, project):
            chosen.append((rel, "dir", ["依赖或缓存区：grep -r、find 都会扫进去"]))

    # 同一个目录下碎成太多行时并成一行，交给评审判断整个目录
    per_parent = {}
    for row in chosen:
        per_parent.setdefault(str(Path(row[0]).parent), []).append(row)
    for parent, group in sorted(per_parent.items(), key=lambda kv: kv[0].count("/"), reverse=True):
        if parent != "." and len(group) >= config["fold_at"] and not protected_reason(parent, config, project):
            for row in group:
                chosen.remove(row)
            chosen.append((parent, "dir", [f"里面有 {len(group)} 项单独看都像旧东西（比如 {Path(group[0][0]).name}）"]))

    rows = []
    for rel, kind, why in chosen:
        stats = tree_stats(root / rel, rel, config)
        found = refs.find_tree(rel, kind == "dir")
        row = {"path": rel, "kind": kind, "signals": why, "files": stats["files"], "size": stats["size"],
               "text_tokens": int(stats["text_bytes"] * TOKENS_PER_BYTE), "days_since_change": round((time.time() - stats["newest"]) / 86400, 1) if stats["files"] else None,
               "refs": found, "touches": touches.get(rel), "blocked": blocked_reason(stats, found, config)}
        if kind == "file" and Path(rel).suffix.lower() in {".md", ".txt", ".rst"}:
            try:
                row["head"] = (root / rel).read_text(encoding="utf-8", errors="replace")[:500]
            except OSError:
                pass
        rows.append(row)
    rows.sort(key=lambda r: (r["blocked"] is not None, -r["touches"]["count"], -r["text_tokens"], -r["size"]))
    return rows


def blocked_reason(stats: dict, found: dict, config: dict) -> str | None:
    if stats["protected"]:
        return stats["protected"]
    if stats["links"]:
        return "里面有符号链接"
    if found["hard"]:
        return f"还有活引用：{'、'.join(found['hard'][:3])}"
    if stats["newest"] > time.time() - config["quiet_days"] * 86400:
        return f"{config['quiet_days']} 天内改过"
    return None


def build_index(key: str, config: dict) -> tuple:
    project = config["projects"][key]
    root = Path(project["root"])
    files, zones = walk_project(root, config)
    touches = Touches(root, files, zones, project, config)
    refs = References(root, files, project, config, touches.touched_files(files))
    return project, root, files, zones, touches, refs


def token_tree(files: dict, zones: dict) -> list:
    """每个顶层目录有多少文本 token：grep -r 能碰到多少（Repomix 的 token 树）。"""
    tree = {}
    for rel, info in files.items():
        if Path(rel).suffix.lower() in TEXT_EXT:
            top = rel.split("/")[0]
            tree[top] = tree.get(top, 0) + info["size"]
    for rel, stats in zones.items():
        top = rel.split("/")[0]
        tree[top] = tree.get(top, 0) + stats["text_bytes"]
    return [{"path": k, "tokens": int(v * TOKENS_PER_BYTE)} for k, v in sorted(tree.items(), key=lambda kv: -kv[1])[:10]]


def dead_refs(root: Path, files: dict) -> list:
    """活文档里写着、本地已经不存在的路径（context rot）。服务器上的路径也可能被算进来，只当线索。"""
    tops = {rel.split("/")[0] for rel in files}
    out = []
    for doc in HARD_DOCS + ("docs/MAP.md",):
        try:
            text = (root / doc).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for token in sorted(set(ASCII_TOKEN.findall(text))):
            token = token.rstrip(".,-")
            pieces = token.split("/")
            if len(pieces) >= 2 and pieces[0] in tops and pieces[-1] and not (root / token).exists():
                out.append({"doc": doc, "path": token})
    return out[:30]


def scan_project(key: str, config: dict, date: str) -> dict:
    project, root, files, zones, touches, refs = build_index(key, config)
    candidates = collect_candidates(root, files, zones, refs, touches, config, project)
    text_bytes = sum(info["size"] for rel, info in files.items() if Path(rel).suffix.lower() in TEXT_EXT) + sum(z["text_bytes"] for z in zones.values())
    always = sum((root / rel).stat().st_size for rel in ("CLAUDE.md", "docs/NOW.md", "docs/DECISIONS.md") if (root / rel).is_file())
    limit = config["max_candidates"]
    return {"project": key, "root": str(root), "date": date, "window_days": config["window_days"],
            "exposure": {"files": len(files) + sum(z["files"] for z in zones.values()), "text_tokens": int(text_bytes * TOKENS_PER_BYTE),
                         "always_loaded_tokens": int(always * TOKENS_PER_BYTE), "live_files": len([s for s in refs.live if not s.startswith("外部:")]),
                         "by_top_dir": token_tree(files, zones)},
            "dead_refs": dead_refs(root, files),
            "read_first": ["CLAUDE.md", "docs/NOW.md", "docs/DECISIONS.md", "docs/MAP.md"],
            "candidates_total": len(candidates), "candidates": candidates[:limit]}


def fingerprint(evidence: dict) -> str:
    rows = sorted((c["path"], c["blocked"] or "", "|".join(c["signals"])) for c in evidence["candidates"])
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def cmd_scan(args, config) -> int:
    date = datetime.date.today().isoformat()
    keys = list(config["projects"]) if args.all else [args.project]
    state = read_state()
    changed, failures = [], []
    for key in keys:
        try:
            evidence = scan_project(key, config, date)
            last = state["proposals"].get(key)
            evidence["last_proposal"] = {"batch": last["batch"], "status": last["status"], "paths": [i["path"] for i in last["items"]]} if last else None
        except (OSError, KeyError) as exc:
            failures.append(f"[失败] {key} 扫描出错：{exc}")
            continue
        write_json(REPORTS / date / f"evidence-{key}.json", evidence)
        fp = fingerprint(evidence)
        open_count = sum(1 for c in evidence["candidates"] if not c["blocked"])
        exposure = evidence["exposure"]
        print(f"{key}：{evidence['candidates_total']} 个候选（{open_count} 个没被拦），grep 能碰到约 {exposure['text_tokens']:,} token，文件 {exposure['files']} 个")
        if fp != state["fingerprints"].get(key) and open_count:
            changed.append(key)
        state["fingerprints"][key] = fp
    write_json(STATE_FILE, state)
    if REVIEW.is_dir():
        for old in REVIEW.glob("*.json"):
            old.unlink()
    if changed and args.all:  # 候选和上周一样就不再花钱评审；手动跑一个项目时由当前会话自己判断
        write_json(REVIEW / f"{date}.json", {"date": date, "projects": changed})
        print(f"要评审：{'、'.join(changed)}")
    for line in failures:
        print(line)
    return 1 if failures else 0


def human(size: int) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def check_item(rel, root: Path, refs: References, config: dict, project: dict) -> tuple:
    """(统计, 拦下的原因)。提案和动手前各查一次，用同一套规则。"""
    if not isinstance(rel, str) or not rel or rel.startswith(("/", "~")) or ".." in rel.split("/") or rel != rel.strip("/"):
        return None, "路径不合法"
    path = root / rel
    if not path.exists() and not path.is_symlink():
        return None, "不存在"
    if path.is_symlink() or not str(path.resolve()).startswith(str(root.resolve()) + "/"):
        return None, "是符号链接或指到项目外面"
    reason = protected_reason(rel, config, project)
    if reason:
        return None, reason
    stats = tree_stats(path, rel, config)
    reason = blocked_reason(stats, refs.find_tree(rel, path.is_dir()), config)
    return stats, reason


def proposal_summary(key: str, batch: str, items: list, refused: list, exposure: int, attic: Path, doc_notes: list) -> str:
    moved = sum(item["size"] for item in items)
    text = sum(item["text_tokens"] for item in items)
    lines = [f"建议把 {len(items)} 项（{human(moved)}）挪出 {key} 的项目目录，放进 {attic}/{key}/{batch}/。不删除，随时能挪回来。"]
    if exposure:
        lines.append(f"Agent 用 grep 能碰到的文本从约 {exposure:,} token 减到约 {max(exposure - text, 0):,} token（4 字节算 1 token 估的）。")
    lines.append("同意：挪走这些，并记进项目的 MAP 和 LOG。拒绝：什么都不动，同样的候选不再问。")
    lines.append("")
    for item in items:
        read = f"，{item['touches']} 次被读" if item["touches"] else ""
        lines.append(f"- {item['path']}（{human(item['size'])}{read}）：{item['why']}")
    if refused:
        lines += ["", "评审提了、被硬规则拦下的（不会动）："]
        lines += [f"- {path}：{reason}" for path, reason in refused]
    if doc_notes:
        lines += ["", "文档里过时的地方（这张卡不改，要改的话主会话照 project-docs 改）："]
        lines += [f"- {note}" for note in doc_notes]
    return "\n".join(lines)


def cmd_propose(args, config) -> int:
    state = read_state()
    keys = list(config["projects"]) if args.all else [args.project]
    code = 0
    for key in keys:
        plans = sorted(REPORTS.glob(f"*/plan-{key}.json"))
        if not plans:
            continue
        plan_path = plans[-1]
        digest = hashlib.sha256(plan_path.read_bytes()).hexdigest()
        if state["plans_done"].get(key) == digest:
            continue
        if card_open(key):
            print(f"{key}：上一张卡片还没回，这批下次再发")
            continue
        project = config["projects"][key]
        root = Path(project["root"])
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            rows = plan["items"]
            if not isinstance(rows, list):
                raise ValueError("items 不是列表")
        except (ValueError, KeyError) as exc:
            print(f"[失败] {plan_path} 读不了：{exc}")
            code = 1
            continue
        _, _, _, _, _, refs = build_index(key, config)
        evidence_path = plan_path.with_name(f"evidence-{key}.json")
        evidence = json.loads(evidence_path.read_text(encoding="utf-8")) if evidence_path.is_file() else {}
        seen = {c["path"]: c for c in evidence.get("candidates", [])}
        items, refused = [], []
        for row in rows[:config["max_items"]]:
            rel = row.get("path") if isinstance(row, dict) else None
            why = str(row.get("why", "")).strip()[:200] if isinstance(row, dict) else ""
            stats, reason = check_item(rel, root, refs, config, project)
            if reason or not why:
                refused.append((str(rel)[:200], reason or "没写理由"))
                continue
            items.append({"path": rel, "why": why, "size": stats["size"], "text_tokens": int(stats["text_bytes"] * TOKENS_PER_BYTE),
                          "touches": (seen.get(rel) or {}).get("touches", {}).get("count", 0)})
        state["plans_done"][key] = digest
        if not items:
            print(f"{key}：评审没有留下可挪的项（拦下 {len(refused)} 项）")
            write_json(STATE_FILE, state)
            continue
        batch = f"{plan_path.parent.name}-{digest[:8]}"
        subject = f"{key}-{batch}"
        notes = [str(n)[:200] for n in plan.get("doc_notes", [])[:8] if isinstance(n, str)]
        summary = proposal_summary(key, batch, items, refused, evidence.get("exposure", {}).get("text_tokens", 0), attic_root(config), notes)
        state["proposals"][key] = {"batch": batch, "subject": subject, "items": items, "summary": summary, "status": "open"}
        write_json(STATE_FILE, state)
        result = subprocess.run([sys.executable, "-I", str(ROOT / "hub" / "hub.py"), "emit", "janitor", "proposed", subject, "--summary", summary],
                                capture_output=True, text=True)
        if result.returncode:
            print(f"[失败] {key} 的提案发不出去：{result.stderr.strip()[:200]}")
            code = 1
            continue
        print(f"{key}：{len(items)} 项提案已发（{subject}），拦下 {len(refused)} 项")
    return code


def card_open(key: str) -> bool:
    """这个项目最新的清理卡片是不是还在等你回。"""
    try:
        conn = sqlite3.connect(f"file:{HUB_STATE / 'hub.db'}?mode=ro", uri=True, timeout=5)
        row = conn.execute("select count(*) from tasks where status = 'pending_approval' and event_id = "
                           "(select max(id) from events where source = 'janitor' and type = 'proposed' and subject like ?)", (f"{key}-%",)).fetchone()
    except sqlite3.Error:
        return False
    return bool(row and row[0])


def authorized(key: str, proposal: dict) -> str | None:
    """你点了同意，中台才会有这条正在运行的任务。返回 None 表示可以动手，否则返回原因。"""
    try:
        conn = sqlite3.connect(f"file:{HUB_STATE / 'hub.db'}?mode=ro", uri=True, timeout=5)
        event = conn.execute("select id, subject, summary from events where source = 'janitor' and type = 'proposed' "
                             "and subject like ? order by id desc limit 1", (f"{key}-%",)).fetchone()
        if event is None:
            return "中台没有这个项目的清理事件"
        running = conn.execute("select count(*) from tasks where event_id = ? and status = 'running'", (event[0],)).fetchone()[0]
    except sqlite3.Error as exc:
        return f"读不了中台数据库：{exc}"
    if not running:
        return "没有正在运行的中台任务：清理只能由你在待办里点同意之后触发"
    if event[1] != proposal["subject"] or event[2] != proposal["summary"]:
        return "提案和卡片上写的内容对不上"
    return None


def record_map(root: Path, line: str) -> str | None:
    """在 docs/MAP.md 的「迁移记录」一节末尾加一行，同时改最后更新。"""
    path = root / "docs" / "MAP.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return f"读不了 MAP：{exc}"
    lines = text.split("\n")
    start = next((i for i, row in enumerate(lines) if row.startswith("## 迁移记录")), None)
    if start is None:
        return "MAP 里没有「迁移记录」一节"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines.insert(end, line)
    stamp = local_stamp()
    for i, row in enumerate(lines[:5]):
        if row.startswith("最后更新："):
            lines[i] = f"最后更新：{stamp} · 会话 中台清理"
            break
    tmp = path.with_name(path.name + ".janitor-tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)
    return None


def local_stamp() -> str:
    return datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")


def record_log(root: Path, title: str, body: str) -> str | None:
    if not DOCS_LOG.is_file():
        return "找不到 docs_log.py"
    result = subprocess.run([sys.executable, "-I", str(DOCS_LOG), "add", "--root", str(root), "--category", "整理",
                             "--title", title, "--body", body, "--session", "中台清理"], capture_output=True, text=True)
    return None if result.returncode == 0 else f"LOG 没记上：{result.stderr.strip()[:200]}"


def cmd_apply(args, config) -> int:
    key = args.project
    state = read_state()
    proposal = state["proposals"].get(key)
    if not proposal or proposal.get("status") != "open":
        print(f"[失败] {key} 没有待执行的提案")
        return 1
    reason = authorized(key, proposal)
    if reason:
        print(f"[失败] {reason}")
        return 1
    project = config["projects"][key]
    root = Path(project["root"])
    batch_dir = attic_root(config) / key / proposal["batch"]
    target_root = batch_dir / "files"
    target_root.mkdir(parents=True, exist_ok=True)
    if target_root.stat().st_dev != root.stat().st_dev:
        print("[失败] 回收站和项目不在同一个卷上，不做跨卷拷贝")
        return 1
    _, _, _, _, _, refs = build_index(key, config)
    moved, refused = [], []
    for item in proposal["items"]:
        rel = item["path"]
        stats, why = check_item(rel, root, refs, config, project)
        if why:
            refused.append(f"{rel}：{why}")
            continue
        source = root / rel
        entry = {**item, "files": stats["files"], "moved_at": local_stamp()}
        if source.is_file() and stats["size"] <= config["hash_limit_bytes"]:
            entry["sha256"] = file_hash(source)
        target = target_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            refused.append(f"{rel}：回收站里已经有同名的")
            continue
        try:
            os.rename(source, target)
        except OSError as exc:
            refused.append(f"{rel}：挪不动（{exc}）")
            continue
        moved.append(entry)
        write_json(batch_dir / "MANIFEST.json", {"project": key, "root": str(root), "batch": proposal["batch"], "items": moved})
    proposal["status"] = "applied"
    write_json(STATE_FILE, state)
    print(f"挪走 {len(moved)} 项，放在 {target_root}")
    problems = []
    if moved:
        names = "、".join(entry["path"] for entry in moved[:3]) + ("等" if len(moved) > 3 else "")
        size = human(sum(entry["size"] for entry in moved))
        attic_text = str(batch_dir).replace(str(Path.home()), "~")
        problems.append(record_map(root, f"- {len(moved)} 项（{names}）→ {attic_text}/files/ → {local_stamp()[:10]} → 你在待办批的上下文清理；清单 MANIFEST.json，要找回说一声"))
        body = "\n".join([f"挪走 {len(moved)} 项，共 {size}，放进 {attic_text}/files/，没有删除"] + [e["path"] for e in moved[:6]])
        problems.append(record_log(root, f"上下文清理 {proposal['batch']}", body))
    for line in refused:
        print(f"[失败] 没挪：{line}")
    for line in problems:
        if line:
            print(f"[失败] {line}")
    return 1 if refused or any(problems) else 0


def cmd_restore(args, config) -> int:
    key = args.project
    project = config["projects"][key]
    root = Path(project["root"])
    if "/" in args.batch or ".." in args.batch:
        print("[失败] 批次写错了")
        return 1
    batch_dir = attic_root(config) / key / args.batch
    manifest = batch_dir / "MANIFEST.json"
    if not manifest.is_file():
        print(f"[失败] 没有这个批次：{args.batch}")
        return 1
    data = json.loads(manifest.read_text(encoding="utf-8"))
    restored, code = [], 0
    for entry in data["items"]:
        rel = entry["path"]
        if entry.get("restored_at") or (args.path and rel != args.path):
            continue
        source, target = batch_dir / "files" / rel, root / rel
        if target.exists() or target.is_symlink():
            print(f"[失败] 原处已经有东西，不覆盖：{rel}")
            code = 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(source, target)
        entry["restored_at"] = local_stamp()
        restored.append(rel)
    write_json(manifest, data)
    print(f"挪回 {len(restored)} 项：{'、'.join(restored)}")
    if restored:
        attic_text = str(batch_dir).replace(str(Path.home()), "~")
        for line in (record_map(root, f"- {attic_text}/files/ 里的 {'、'.join(restored[:3])} → 原路径 → {local_stamp()[:10]} → 从回收站挪回"),
                     record_log(root, f"上下文清理挪回 {args.batch}", "\n".join(restored[:8]))):
            if line:
                print(f"[失败] {line}")
                code = 1
    return code


def cmd_status(args, config) -> int:
    attic = attic_root(config)
    state = read_state()
    for key in config["projects"]:
        proposal = state["proposals"].get(key)
        print(f"{key}：提案 {proposal['subject'] + ' ' + proposal['status'] if proposal else '无'}")
        folder = attic / key
        for batch in sorted(folder.iterdir()) if folder.is_dir() else []:
            manifest = batch / "MANIFEST.json"
            if manifest.is_file():
                items = json.loads(manifest.read_text(encoding="utf-8"))["items"]
                back = sum(1 for e in items if e.get("restored_at"))
                print(f"  {batch.name}：{len(items)} 项，{human(sum(e['size'] for e in items))}" + (f"，挪回 {back} 项" if back else ""))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="每周上下文清理：只挪不删")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("scan", cmd_scan), ("propose", cmd_propose)):
        one = sub.add_parser(name)
        group = one.add_mutually_exclusive_group(required=True)
        group.add_argument("--all", action="store_true")
        group.add_argument("--project")
        one.set_defaults(handler=handler)
    apply_parser = sub.add_parser("apply")
    apply_parser.add_argument("--project", required=True)
    apply_parser.set_defaults(handler=cmd_apply)
    restore = sub.add_parser("restore")
    restore.add_argument("--project", required=True)
    restore.add_argument("--batch", required=True)
    restore.add_argument("--path")
    restore.set_defaults(handler=cmd_restore)
    status = sub.add_parser("status")
    status.set_defaults(handler=cmd_status)
    args = parser.parse_args()
    config = load_config()
    if getattr(args, "project", None) and args.project not in config["projects"]:
        print(f"[失败] 没有这个项目：{args.project}（有：{'、'.join(config['projects'])}）")
        return 1
    try:
        return args.handler(args, config)
    except (OSError, ValueError, KeyError) as exc:
        print(f"[失败] {type(exc).__name__}：{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
