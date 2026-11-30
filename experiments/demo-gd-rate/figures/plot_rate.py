"""示例关键图：每步收缩率随步长的变化，理论曲线对比实测。

实测点是各种子的均值和 95% 置信区间。数据只从账本读取，挑选规则和 tools/audit_runs.py 相同。
"""

import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from runlog import approved_entry, load_protocol, read_ledgers, select_final, summarize

PROTOCOL = "demo-gd-rate"
OUT = Path(__file__).resolve().parent / "rate_vs_step"
BLUE, VERMILION, GRAY = "#0072B2", "#D55E00", "0.45"  # Okabe-Ito 配色，对色盲友好


def main():
    spec = load_protocol(PROTOCOL)
    records, problems, _ = read_ledgers(PROTOCOL)
    if problems:
        sys.exit("账本有问题，先运行 tools/audit_runs.py 查看：\n" + "\n".join(problems))
    exp = spec["experiments"][0]
    sel = select_final(spec, records, approved_entry(PROTOCOL)["sha256"])[exp["id"]]
    if sel["missing"] or sel["duplicates"]:
        sys.exit("还有缺失或重复的运行，先运行 tools/audit_runs.py 查看")

    config = next(iter(sel["runs"].values()))["config"]
    mu, lip, steps = config["mu"], config["L"], config["steps"]
    xs, stats = [], []
    for arm in exp["arms"]:
        xs.append(arm["params"]["eta_L"])
        stats.append(summarize([r["metrics"]["rate"] for (name, _), r in sel["runs"].items() if name == arm["name"]]))
    means = np.array([s["mean"] for s in stats])
    err = np.array([[s["mean"] - s["low"] for s in stats], [s["high"] - s["mean"] for s in stats]])

    grid = np.linspace(0, 2.4, 481)
    theory = np.maximum(np.abs(1 - grid * mu / lip), np.abs(1 - grid))
    best = 2 * lip / (mu + lip)  # 最优步长 2/(μ+L)，换算成 η·L

    fig, ax = plt.subplots(figsize=(4.8, 3.3))
    ax.axvspan(2.0, 2.4, color="0.92", lw=0)
    ax.text(2.2, 0.77, "no\nconvergence", ha="center", va="bottom", fontsize=8, color=GRAY)
    ax.axhline(1.0, color=GRAY, lw=0.8, ls="--")
    ax.axvline(best, color=GRAY, lw=0.8, ls=":")
    ax.text(best - 0.03, 0.77, r"$\eta = 2/(\mu+L)$", ha="right", va="bottom", fontsize=8, color=GRAY)
    ax.plot(grid, theory, color=BLUE, lw=1.6, label=r"theory: $\max(|1-\eta\mu|,\ |1-\eta L|)$")
    ax.errorbar(xs, means, yerr=err, fmt="o", ms=4, color=VERMILION, capsize=2,
                label=f"measured: mean and 95% CI, n = {len(exp['seeds'])} seeds")
    ax.set_xlim(0, 2.4)
    ax.set_ylim(0.75, 1.35)
    ax.set_xlabel(r"step size $\eta L$")
    ax.set_ylabel("per-step contraction rate")
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    fig.savefig(OUT.with_suffix(".pdf"))
    fig.savefig(OUT.with_suffix(".png"), dpi=200)

    OUT.with_suffix(".md").write_text(
        "Per-step contraction rate of gradient descent on a quadratic with spectrum in "
        f"[mu, L] = [{mu}, {lip}]. Line: theoretical rate max(|1 - eta*mu|, |1 - eta*L|). "
        f"Points: measured rate (||x_T|| / ||x_0||)^(1/T) with T = {steps}, mean and 95% CI over "
        f"{len(exp['seeds'])} seeds. Dotted line: optimal step size 2/(mu + L). "
        "Shaded region: eta*L >= 2, where the theory predicts no convergence.\n",
        encoding="utf-8")
    print(f"已保存 {OUT.name}.pdf、{OUT.name}.png 和图注 {OUT.name}.md")


if __name__ == "__main__":
    main()
