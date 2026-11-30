#!/usr/bin/env python3
"""推到 GitHub 之前跑一遍：看看要提交的文件里有没有你的个人信息、没发表的研究内容和密钥。

只检查 git 会提交的文件（已跟踪的加上没被 .gitignore 挡住的）。发现问题只报告，不改任何文件。

用法（在项目根目录，先 git init）：python3 scripts/release_check.py
"""

import getpass
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARY = {".png", ".jpg", ".jpeg", ".pdf", ".icns", ".ico", ".gif", ".woff", ".woff2", ".tgz", ".zip", ".db"}
MUST_NOT_SHIP = [  # 这些路径出现在要提交的文件里，说明 .gitignore 漏了
    r"^inbox/", r"^hub/state/", r"^hub/secrets\.local\.json$", r"^hub/rules\.json$", r"^portfolio/registry\.json$",
    r"^portfolio/hosts\.json$", r"^autopilot/state/", r"^autopilot/preparations/", r"^autopilot/migration/",
    r"^autopilot/charters/(?!example\.json$)", r"^town/state/", r"^town/config\.json$",
    r"^research/(?!demo/|briefs/\.gitkeep$)", r"^experiments/(?!demo-gd-rate/|approved_protocols\.example\.json$)",
    r"^docs/(?:NOW|DECISIONS|LOG)\.md$", r"^lean/approved\.json$",
]


def tracked() -> list:
    done = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True)
    if done.returncode != 0:
        sys.exit("这里还不是 git 仓库。先运行 git init（不用提交），再跑这个检查。")
    return [line for line in done.stdout.splitlines() if line]


def main() -> int:
    user = getpass.getuser()
    home = str(Path.home())
    patterns = {
        "你的家目录或用户名": re.compile(re.escape(home) + r"|/Users/" + re.escape(user) + r"\b|/home/" + re.escape(user) + r"\b"),
        "IP 地址": re.compile(r"\b(?!127\.0\.0\.[01]\b)(?!0\.0\.0\.0\b)(?:\d{1,3}\.){3}\d{1,3}\b"),
        "邮箱": re.compile(r"\b[\w.+-]+@(?!anthropic\.com\b)(?!\d+\.)[\w-]+\.[\w.]+\b"),
        "像密钥的字符串": re.compile(r"(?i)(?:api[_-]?key|secret|token|webhook)\s*[\"':=]+\s*[\"']?[A-Za-z0-9_\-/+=]{24,}"),
        "飞书 webhook": re.compile(r"open\.feishu\.cn/open-apis/bot/v2/hook/[0-9a-f-]{20,}"),
        "claude.ai 会话链接": re.compile(r"claude\.ai/(?:chat|code)/[0-9a-f-]{16,}"),
        "服务器上的个人路径": re.compile(r"/(?:media|mnt|data)/[\w.-]+/[\w./-]*" + re.escape(user)),
    }
    files = tracked()
    leaked = [f for f in files if any(re.search(p, f) for p in MUST_NOT_SHIP)]
    hits = {}
    for rel in files:
        path = ROOT / rel
        if path.suffix.lower() in BINARY or not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        in_tests = "/tests/" in f"/{rel}"  # 测试里故意放了假的 IP、邮箱和密钥当样例：只查真的个人路径
        for number, line in enumerate(text.splitlines(), 1):
            for name, pattern in patterns.items():
                if in_tests and name in ("IP 地址", "邮箱", "像密钥的字符串", "飞书 webhook", "claude.ai 会话链接"):
                    continue
                if pattern.search(line):
                    hits.setdefault(name, []).append(f"{rel}:{number}: {line.strip()[:120]}")
    print(f"要提交的文件：{len(files)} 个\n")
    if leaked:
        print(f"[失败] 这些是个人数据，不该进仓库（检查 .gitignore）：{len(leaked)} 个")
        for rel in leaked[:30]:
            print(f"    {rel}")
    for name, lines in hits.items():
        print(f"[{'失败' if name != '邮箱' else '提醒'}] {name}：{len(lines)} 处")
        for line in lines[:12]:
            print(f"    {line}")
        if len(lines) > 12:
            print(f"    …另有 {len(lines) - 12} 处")
    if not leaked and not hits:
        print("[通过] 没发现个人信息。")
    print("\n这个检查只认得出固定的几种写法。推之前自己再翻一遍：项目名、机器别名、论文题目、没发表的想法。")
    return 1 if leaked or any(name != "邮箱" for name in hits) else 0


if __name__ == "__main__":
    sys.exit(main())
