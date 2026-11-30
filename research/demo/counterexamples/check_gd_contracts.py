"""示例：用性质测试检查 GdContracts，再检查一个故意放宽假设的错误版本。

GdContracts：0 < η·a < 2 且 x ≠ 0 时，一步梯度下降满足 |x - η·(a·x)| < |x|。
错误版本把 η·a < 2 放宽成 η·a < 3，应该能找到反例。
全部用 Fraction 做精确计算，不会有浮点误差造成的假反例。
"""

from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st


def gd_step(a, eta, x):
    return x - eta * (a * x)


def search(upper):
    """在满足 0 < η·a < upper、x ≠ 0 的参数里找反例；找到就返回 hypothesis 缩小后的最简反例。"""
    nonzero = st.fractions(min_value=-100, max_value=100).filter(lambda v: v != 0)

    @settings(max_examples=5000, deadline=None, database=None, derandomize=True)
    @given(p=st.fractions(min_value=0, max_value=upper).filter(lambda p: 0 < p < upper), a=nonzero, x=nonzero)
    def prop(p, a, x):
        eta = p / a  # 这样构造的参数一定满足 η·a = p
        assert abs(gd_step(a, eta, x)) < abs(x), (a, eta, x)

    try:
        prop()
    except AssertionError as exc:
        return exc.args[0] if exc.args else exc
    return None


for name, upper in [("GdContracts（η·a < 2）", Fraction(2)), ("错误版本（η·a < 3）", Fraction(3))]:
    found = search(upper)
    if found is None:
        print(f"{name}：5000 组样例没有找到反例（证据级别 E，不是证明）")
    else:
        a, eta, x = found
        print(f"{name}：找到反例 a={a}, η={eta}, x={x}，此时 |gd_step|={abs(gd_step(a, eta, x))}，|x|={abs(x)}")
