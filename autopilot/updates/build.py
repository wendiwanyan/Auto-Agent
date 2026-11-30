#!/usr/bin/env python3
"""给冻结文件做更新包（Claude 写更新时用；用户不用跑）。

冻结的文件 Claude 改不了：改动写成一个包，放在 autopilot/updates/<包名>/，由用户用 autopilot/update.py 应用。
包里有 files/（每个要换的文件的新版全文）、base.json（写包时旧文件和新文件的 sha256）、diff/（给人看的差异）、
README.md（改了什么、放松和收紧了什么）。

用法（在项目根目录）：
  python3 -I autopilot/updates/build.py <包名> --init <文件>…   把现在的文件抄进包的 files/，接着在那里改
  python3 -I autopilot/updates/build.py <包名>                  改完以后：检查语法，记哈希，生成差异
"""

import difflib
import hashlib
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def sha(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    package = HERE / sys.argv[1]
    files = package / "files"
    if len(sys.argv) > 2 and sys.argv[2] == "--init":
        for rel in sys.argv[3:]:
            target = files / rel
            if target.exists():
                print(f"已有 {rel}，不覆盖")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, target)
            print(f"抄了 {rel}")
        return 0
    targets = sorted(str(p.relative_to(files)) for p in files.rglob("*") if p.is_file() and p.name != ".DS_Store")
    if not targets:
        sys.exit(f"{package.name}/files/ 里没有文件")
    base, lines = {}, []
    (package / "diff").mkdir(exist_ok=True)
    for rel in targets:
        old, new = ROOT / rel, files / rel
        text = new.read_text(encoding="utf-8")
        if rel.endswith(".json"):
            json.loads(text)
        if rel.endswith(".py"):
            compile(text, rel, "exec")
        base[rel] = {"old_sha256": sha(old), "new_sha256": sha(new)}
        before = old.read_text(encoding="utf-8").splitlines(keepends=True) if old.is_file() else []
        diff = list(difflib.unified_diff(before, text.splitlines(keepends=True), f"a/{rel}", f"b/{rel}"))
        (package / "diff" / (rel.replace("/", "__") + ".patch")).write_text("".join(diff), encoding="utf-8")
        added = sum(1 for d in diff if d.startswith("+") and not d.startswith("+++"))
        removed = sum(1 for d in diff if d.startswith("-") and not d.startswith("---"))
        lines.append(f"{rel}：+{added} −{removed}" + ("（没有变化）" if base[rel]["old_sha256"] == base[rel]["new_sha256"] else ""))
    (package / "base.json").write_text(json.dumps(base, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
