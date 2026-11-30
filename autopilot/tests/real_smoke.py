#!/usr/bin/env python3
"""真 CLI 的冒烟：沙盒里用真的 claude 跑一轮主管，确认参数被接受、skill 能加载、回执写得进去、引擎读得懂。

会花一点额度（一轮，强度调到 low，单轮花费封顶 3 美元），所以不进 unittest 的自动发现，要手动跑：
  python3 autopilot/tests/real_smoke.py
沙盒是临时目录，里面是一个空项目；跑完打印结果，沙盒留着方便看日志（路径会打印出来）。
"""

import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sandbox import REPO, Sandbox  # noqa: E402


def main() -> int:
    box = Sandbox(limits={"turn_timeout_min": 12, "budget_usd_per_turn": 3})
    shutil.copytree(REPO / ".claude" / "skills", box.root / ".claude" / "skills")
    shutil.copy2(REPO / "autopilot" / "pipeline.json", box.root / "autopilot" / "pipeline.json")
    shutil.copy2(REPO / "autopilot" / "README.md", box.root / "autopilot" / "README.md")
    box.put("CLAUDE.md", "# 沙盒\n\n这是驾驶引擎的冒烟测试用的空项目。只做交接包和 autopilot skill 要求的事，不要联网，不要起任何作业。\n")
    (box.home / "docs" / "NOW.md").write_text("# NOW\n\n一句话：空项目，什么都还没做。\n\n## 等你拍板\n\n没有。\n", encoding="utf-8")
    (box.home / "docs" / "DECISIONS.md").write_text("# DECISIONS\n\n还没有决定。\n", encoding="utf-8")
    policy = json.loads((box.root / "autopilot" / "policy.json").read_text(encoding="utf-8"))
    policy["defaults"]["effort"] = "low"  # 只验证流程，省额度；模型还是正式用的那个
    box.put("autopilot/policy.json", json.dumps(policy, ensure_ascii=False, indent=1))
    env = {**os.environ, **box.env()}  # 真的 claude 要用登录状态：带上本来的环境（USER、TMPDIR 等）
    env.pop("AUTOPILOT_CLAUDE")  # 用真的 claude
    box.env = lambda: env
    print(f"沙盒：{box.root}\n起一轮真的主管（最多 12 分钟）……", flush=True)
    out = box.once(timeout=900)
    turns = box.rows("select id, kind, reason, status, cost_usd, summary from turns order by id")
    for turn in turns:
        print(f"第 {turn['id']} 轮 {turn['kind']} [{turn['reason']}] {turn['status']}，{turn['cost_usd']} 美元：{(turn['summary'] or '')[:300]}")
    project = box.project()
    print(f"看板：{project['state']} / {project['station']}　{project['headline'][:200]}")
    receipt = box.root / "autopilot" / "state" / "receipts" / "1.json"
    print("回执：" + (receipt.read_text(encoding="utf-8")[:1200] if receipt.is_file() else "没有"))
    stderr = box.root / "autopilot" / "state" / "logs" / "turn-1.stderr.log"
    if stderr.is_file():
        print("stderr：" + stderr.read_text(encoding="utf-8")[-600:])
    ok = bool(turns) and turns[0]["status"] == "done" and receipt.is_file()
    print("\n结果：" + ("通过" if ok else "没通过") + f"\n引擎输出末尾：\n{out[-800:]}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
