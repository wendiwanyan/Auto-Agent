import AutoResearch.Statements.Demo

namespace AutoResearch.Demo

theorem gdContracts : GdContracts := by
  intro a η x hpos hlt hx
  have hstep : gdStep a η x = (1 - η * a) * x := by
    unfold gdStep
    ring
  have hfactor : |1 - η * a| < 1 := by
    rw [abs_lt]
    constructor <;> linarith
  rw [hstep, abs_mul]
  calc |1 - η * a| * |x| < 1 * |x| := mul_lt_mul_of_pos_right hfactor (abs_pos.mpr hx)
    _ = |x| := one_mul _

theorem gdContracts_satisfiable : GdContracts.Satisfiable :=
  ⟨1, 1, 1, by norm_num, by norm_num, by norm_num⟩

end AutoResearch.Demo
