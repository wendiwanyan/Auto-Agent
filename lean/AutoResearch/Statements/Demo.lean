import Mathlib

/-!
# 示例陈述：一维二次函数上的梯度下降

用来自检整条数学闭环的示例，不是研究结果。

f(x) = a/2 · x² 的梯度是 a·x，步长为 η 的一步梯度下降把 x 变成 x - η·(a·x)。
命题：当 0 < η·a < 2 且 x ≠ 0 时，走一步之后 |x| 严格变小。
-/

namespace AutoResearch.Demo

/-- 一维二次函数 f(x) = a/2 · x² 上，步长为 η 的一步梯度下降。 -/
def gdStep (a η x : ℝ) : ℝ := x - η * (a * x)

/-- 主命题：0 < η·a < 2 时，一步梯度下降会严格缩小任何非零点的绝对值。 -/
def GdContracts : Prop :=
  ∀ a η x : ℝ, 0 < η * a → η * a < 2 → x ≠ 0 → |gdStep a η x| < |x|

/-- 假设可满足：存在同时满足主命题全部假设的 a、η、x。 -/
def GdContracts.Satisfiable : Prop :=
  ∃ a η x : ℝ, 0 < η * a ∧ η * a < 2 ∧ x ≠ 0

end AutoResearch.Demo
