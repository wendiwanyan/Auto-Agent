"""示例实验：二次函数 f(x) = ½ Σ λᵢ xᵢ² 上梯度下降的每步收缩率，理论预测对比实测。

谱固定 μ = 0.1、L = 1，中间的特征值和初始点随种子变化。
理论：每步收缩率 ρ(η) = max(|1 - ημ|, |1 - ηL|)，η·L ≥ 2 时 ρ ≥ 1，不再收敛。
实测：跑 T 步梯度下降，取 (‖x_T‖ / ‖x_0‖)^(1/T)。
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
from runlog import Run, load_protocol

PROTOCOL = "demo-gd-rate"
DIM, STEPS, MU, L = 10, 400, 0.1, 1.0


def spectrum(rng):
    return np.concatenate([[MU], rng.uniform(MU, L, DIM - 2), [L]])


def measured_rate(eta, lam, x0):
    x = x0.copy()
    for _ in range(STEPS):
        x = x - eta * (lam * x)  # 梯度是 λ ⊙ x
    return (np.linalg.norm(x) / np.linalg.norm(x0)) ** (1 / STEPS)


def main():
    spec = load_protocol(PROTOCOL)
    for exp in spec["experiments"]:
        for arm in exp["arms"]:
            eta = arm["params"]["eta_L"] / L
            for seed in exp["seeds"]:
                config = {"dim": DIM, "steps": STEPS, "mu": MU, "L": L, "eta": eta}
                with Run(PROTOCOL, exp["id"], arm["name"], seed, config=config) as run:
                    rng = np.random.default_rng(seed)
                    lam, x0 = spectrum(rng), rng.standard_normal(DIM)
                    theory = max(abs(1 - eta * MU), abs(1 - eta * L))
                    rate = measured_rate(eta, lam, x0)
                    run.metrics.update(rate=rate, theory=theory, rate_error=abs(rate - theory))
    print("运行完成")


if __name__ == "__main__":
    main()
