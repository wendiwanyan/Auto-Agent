---
name: lean-formalize
description: 把研究简报里的非形式定理写成 Lean 4 + Mathlib 的形式化陈述（只写陈述，不写证明），自检后生成交给用户批准的审批包。简报第 3.3 节的核心定理确定后，或者需要把某个子命题形式化时使用。
---

# 形式化陈述

目标：把自然语言的定理忠实地翻译成 Lean 陈述，让用户能放心批准。这一步只写陈述，不写证明。陈述一旦批准就会冻结，之后的证明都必须证明这个陈述，所以每个细节都要经得起审查。

## 项目约定

- Lean 项目在 `lean/`，库名 `AutoResearch`，依赖 Mathlib v4.35.0。`lake` 在 `~/.elan/bin`，命令找不到时先运行 `export PATH="$HOME/.elan/bin:$PATH"`。
- 陈述放在 `lean/AutoResearch/Statements/<Topic>.lean`，只能导入 Mathlib 或其他 `AutoResearch.Statements.*` 模块。
- 每个命题写成一个 `Prop` 定义，而不是 `theorem`：

  ```lean
  def MainClaim : Prop := ∀ ..., 假设1 → 假设2 → 结论
  def MainClaim.Satisfiable : Prop := ∃ ..., 假设1 ∧ 假设2
  ```

  `Satisfiable` 必须恰好包含主命题的全部假设，用来证明这些假设不自相矛盾。
- 证明放在 `lean/AutoResearch/Proofs/<Topic>.lean`，由 lean-prove 负责。本 skill 只在那里放 `sorry` 占位，用来确认陈述能通过类型检查。
- 现成的样例：`lean/AutoResearch/Statements/Demo.lean` 和 `lean/AutoResearch/Proofs/Demo.lean`。
- 项目关闭了 `autoImplicit`，拼错的变量名会直接报错，不会悄悄变成一个新的全称量词。

## 步骤

1. **读简报。** 读第 3.3 节的核心定理、假设表和“只能相信 AI 的部分”，以及第 3.4 节的组件对应。
2. **先找 Mathlib 里现成的定义。** 能用 Mathlib 的就不自己定义。可以在 `lean/.lake/packages/mathlib/Mathlib` 里 grep，或者在 Lean 文件里用 `#check`、`exact?` 确认名字。必须自定义的概念要尽量小，并写 docstring 说明含义。
3. **写陈述文件。** 每个假设单独作为一条前提，docstring 注明对应简报里的哪一条（A1…An）。
4. **放证明占位。** 在证明文件里写 `theorem mainClaim : MainClaim := by sorry` 和 `theorem mainClaim_satisfiable : MainClaim.Satisfiable := by sorry`，然后在 `lean/` 下运行 `lake build AutoResearch.Proofs.<Topic>`，确认能编译。出现 `sorry` 警告是正常的；导入整个 Mathlib 时，每个模块要编译一分钟左右。
5. **自检。**
   - 在具体数值上用 `#eval` 或 `norm_num` 检查自定义函数，确认它算出来的东西符合本意。
   - 试着用 `simp`、`aesop`、`linarith` 直接证明主命题。如果轻易就证出来了，命题可能是平凡的，或者假设之间有矛盾，要在审批包里写明。
   - 给出具体的见证，证明 `Satisfiable`。证不出来要立刻上报。
   - 逐条排查下面的“Lean 约定陷阱”。
6. **写审批包**，保存为 `research/<slug>/formal/<Topic>-approval.md`，内容见下文。
7. **送审。** 调用 `statement-reviewer` subagent 独立审查，照它的意见改到没有严重问题，把最后一轮的意见附在审批包末尾。然后看项目的轨道（`autopilot/README.md`）：
   - 全自动：在回执的 `gates` 里列 `{"kind": "statement", "packet": "<审批包路径>"}`。引擎先做确定性检查（位置、依赖、有 `Satisfiable`、能编译），再起两份互相独立的审查，都通过才登记。登记的是代批，不是用户批准。
   - 半自动：同样在回执里送这个关卡；引擎通知用户，用户在小镇审批台看审批包、批准。
   - 没有授权书的项目：请用户批准（小镇审批台，或者审批包里的命令）。

## Lean 约定陷阱

为了让函数处处有定义，Lean 和 Mathlib 会给“没有意义”的输入返回一个约定值。陈述里如果没有排除这些情况，命题可能空洞地成立，或者意思完全变了：

- `x / 0 = 0`，`0⁻¹ = 0`
- 自然数减法会截断，ℕ 上 `2 - 5 = 0`
- 负数的 `Real.sqrt` 是 0；`Real.log 0 = 0`，负数的 `Real.log` 按绝对值算
- 函数不可导时 `deriv f x = 0`；函数不可积时积分等于 0
- 无上界集合的 `sSup`、`iSup` 在 ℝ 上等于 0
- 空求和等于 0，空乘积等于 1
- 自然数和整数上的 `/` 是取整除法

涉及导数、积分、期望、上确界、对数、除法时，要显式写出可导、可积、有界、分母非零等前提。

## 审批包内容

1. 自然语言命题（摘自简报）和 Lean 陈述，并排对照。
2. 每条假设：Lean 原文、白话含义、对应简报的哪一条、比原意更强还是更弱。
3. 和非形式命题之间的所有差异，例如只在 ℝ 上而不是 ℝⁿ 上、只考虑有限情形。每一条都要说明原因。
4. 新引入的定义，以及为什么不用 Mathlib 现成的。
5. 用户在简报里说“只能相信 AI”的部分，单独列出，提醒重点看。
6. `Satisfiable` 的见证，以及第 5 步自检的结果。
7. statement-reviewer 的审查意见。
8. 批准命令。Agent 不运行它：小镇审批台和引擎的代批都从这一节读参数（只认 `--id`、`--statement`、`--proof-module`、`--obligation`、`--note`），所以这一段必须有，而且要写全。用户本人也可以在项目根目录运行：

   ```bash
   python3 tools/approve_statement.py --id <编号> \
     --statement lean/AutoResearch/Statements/<Topic>.lean \
     --proof-module AutoResearch.Proofs.<Topic> \
     --obligation AutoResearch.<命名空间>.MainClaim=AutoResearch.<命名空间>.mainClaim \
     --obligation AutoResearch.<命名空间>.MainClaim.Satisfiable=AutoResearch.<命名空间>.mainClaim_satisfiable
   ```

## 规则

- 不替人批准，不运行 `tools/approve_statement.py`。
- 已批准的陈述受冻结 hook 和验证关卡保护，不要尝试修改。需要改时写一个新编号的陈述（新文件、新审批包），重新送审，旧的照实留着；改动触到研究简报冻结的核心洞察或假设时算红线，先问用户。
- 自然语言命题有歧义时：半自动和没有授权书的项目，列出几种理解请用户选；全自动的项目，选最贴近简报原话和主线的那种理解，在审批包第 3 项里写明另外几种理解和没选它们的理由，让审查能看到。
