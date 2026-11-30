#!/usr/bin/env python3
"""第一次用：从模板生成你自己的那几份配置和记录，检查环境，告诉你下一步。可以重复运行，已有的文件不动。

用法（在项目根目录）：python3 scripts/setup.py
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COPIES = [  # 模板 → 你自己的一份（不进版本库）
    ("hub/rules.example.json", "hub/rules.json"),
    ("lean/approved.example.json", "lean/approved.json"),
    ("experiments/approved_protocols.example.json", "experiments/approved_protocols.json"),
    ("town/config.example.json", "town/config.json"),
]
STUBS = {
    "docs/NOW.md": "# 现状\n\n最后更新：还没有\n\n## 一句话\n\n刚装好，还没有项目。\n\n## 等你拍板\n\n没有。\n\n## 下一步\n\n1. 用 /research-intake 立第一个项目。\n",
    "docs/DECISIONS.md": "# 决定\n\n提议或提问之前先查这里：定过的不再问，否过的不再提。只写你本人的原话。\n\n## 有效的决定\n\n（还没有）\n\n## 常设规则\n\n（还没有）\n\n## 不做 / 否决过\n\n（还没有）\n",
    "docs/LOG.md": "# 日志\n\n新的在上。\n<!-- 新记录加在这一行下面 -->\n",
    "docs/skills-changelog.md": "# Skill 变更记录\n\n每次改动 skill、subagent 或《Skill 维护约定》，都在表格最上面追加一行。“模型”一栏写做出改动的模型。\n\n| 日期 | 对象 | 改动 | 原因 | 模型 | 批准 |\n|---|---|---|---|---|---|\n",
}
FOLDERS = ["inbox", "research/briefs", "hub/state", "hub/reports", "autopilot/state", "autopilot/charters"]


def found(name: str, extra: Path = None):
    path = shutil.which(name)
    if not path and extra and extra.is_file():
        path = str(extra)
    return path


def main() -> int:
    print("Auto-Agent 初始化\n")
    for source, target in COPIES:
        if (ROOT / target).exists():
            print(f"  已有 {target}")
        elif (ROOT / source).is_file():
            (ROOT / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / source, ROOT / target)
            print(f"  生成 {target}（来自 {source}）")
        else:
            print(f"  缺模板 {source}，跳过")
    for rel, text in STUBS.items():
        if not (ROOT / rel).exists():
            (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
            (ROOT / rel).write_text(text, encoding="utf-8")
            print(f"  生成 {rel}")
    for rel in FOLDERS:
        (ROOT / rel).mkdir(parents=True, exist_ok=True)

    print("\n环境：")
    problems = 0
    if sys.version_info < (3, 10):
        problems += 1
        print(f"  [失败] Python 要 3.10 以上，现在是 {sys.version.split()[0]}")
    else:
        print(f"  [通过] Python {sys.version.split()[0]}")
    agy = found("agy", Path.home() / ".local" / "bin" / "agy")
    if agy:
        version = subprocess.run([agy, "--version"], capture_output=True, text=True).stdout.strip()
        print(f"  [通过] Gemini Antigravity CLI：{version}（默认模型 gemini-4-carbon-high / high）")
    else:
        problems += 1
        print("  [失败] 找不到 agy：安装 ~/.local/bin/agy 并登录后才能运行 Gemini Antigravity 默认工作流")
    claude = found("claude", Path("/opt/homebrew/bin/claude"))
    print(f"  [{'通过' if claude else '提醒'}] 可选旧宿主 Claude Code：{claude or '未安装（仅手动选择旧 Claude 模型时需要）'}")
    lake = found("lake", Path.home() / ".elan" / "bin" / "lake")
    print(f"  [{'通过' if lake else '提醒'}] Lean 的 lake：{lake or '没找到。要做形式化证明时装 elan（https://lean-lang.org），不做可以先不管'}")
    latex = found("latexmk")
    print(f"  [{'通过' if latex else '提醒'}] LaTeX：{latex or '没找到。要写论文时再装'}")
    venv = ROOT / ".venv" / "bin" / "python"
    print(f"  [{'通过' if venv.is_file() else '提醒'}] 实验用的 Python 环境 .venv：" + (str(venv) if venv.is_file() else
          "没有。运行 python3 -m venv .venv && .venv/bin/pip install numpy scipy sympy mpmath hypothesis matplotlib"))
    if sys.platform != "darwin":
        print("  [提醒] 后台服务用的是 macOS 的 launchd。别的系统上先用前台模式：python3 hub/hub.py run 和 python3 autopilot/engine.py run")

    print("\n下一步（细节见 docs/QUICKSTART.md）：\n"
          "  1. 自检一遍示例：python3 tools/lean_gate.py（要 Lean）；python3 tools/audit_runs.py demo-gd-rate\n"
          "  2. 装后台服务：python3 hub/hub.py install；python3 autopilot/engine.py install\n"
          "  3. 打开小镇：python3 town/server.py\n"
          "  4. 在天空之城的 Antigravity 工作流终端里说 /research-intake；访谈最后会起草授权书\n"
          "  5. 签授权书：python3 autopilot/charter.py sign <项目编号>，引擎就开始接手")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
