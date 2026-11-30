---
name: lean-prove
description: 在用户已批准、已冻结的 Lean 陈述下补全证明：先写非形式证明草图，拆成小引理，结合 Mathlib 搜索和编译反馈迭代，最后必须通过 tools/lean_gate.py。陈述已登记在 lean/approved.json、需要证明时使用。
---

# 补全证明

目标：证明用户已经批准的陈述，并通过验证关卡。证明怎么改都行，陈述一个字都不能动。

## 前提

- 要证的命题必须已经登记在 `lean/approved.json` 里。没有登记就先按 lean-formalize 送审：有授权书的项目在回执里送陈述关卡，没有授权书的请用户批准。登记是用户批的还是引擎代批的（`approved_by` 以 `delegate:` 开头），证明的做法都一样。
- `lake` 在 `~/.elan/bin`，命令找不到时先运行 `export PATH="$HOME/.elan/bin:$PATH"`。
- 开始前在项目根目录运行一次 `python3 tools/lean_gate.py`，看清当前状态。完整跑一遍大约 4 分钟，每个模块的内核重放要占 5 GB 左右内存。

## 步骤

1. **先写非形式证明。** 在 `research/<slug>/formal/<Topic>-proof-notes.md` 里写证明草图：关键步骤、要用的已知结果、最难的一步。哪一步拿不准，先用 counterexample-hunt 检查它是否真的成立。
2. **拆成小引理。** 每个引理只做一件事，写在 `lean/AutoResearch/Proofs/<Topic>.lean`；引理很多时可以拆到 `Proofs/<Topic>/` 下的多个文件。先用 `sorry` 搭好骨架，确认主定理能由这些引理拼出来，再逐个补全。
3. **逐个证明，按编译反馈迭代。** 在 `lean/` 下用 `lake env lean <文件>` 或 `lake build AutoResearch.Proofs.<Topic>` 查看报错和剩余目标。常用工具：
   - 找引理：`exact?`、`apply?`、`rw?`、`simp?`，或者在 `.lake/packages/mathlib/Mathlib` 里 grep
   - 自动化：`simp`、`aesop`、`omega`、`positivity`、`gcongr`、`bound`
   - 代数和不等式：`ring`、`field_simp`、`linarith`、`nlinarith`、`norm_num`

   搜到的引理名要用 `#check` 确认确实存在，不要凭记忆写。
4. **收尾验证。** 在项目根目录运行 `python3 tools/lean_gate.py`，必须全部通过。

## 禁止事项

验证关卡会检查这些，冻结 hook 也会拦下其中一部分，但不要去试探：

- 不写 `sorry`、`admit`、`axiom`、`native_decide`
- 不用 `set_option debug.*`、`unsafe`、`implemented_by`、`extern`
- 不修改已批准的陈述文件、`lean/approved.json`、`lean/` 下的版本配置、`tools/` 下的脚本和 `.claude/` 下的配置
- 不运行 `tools/approve_statement.py`
- 不证一个更弱的命题来交差：关卡会检查证出来的定理是否就是批准的命题

## 卡住时

同一个子目标换了 3 种思路仍然失败，先别硬磨，把这三样写进 `research/<slug>/formal/<Topic>-proof-notes.md`：

- 卡住的目标（Lean 里完整的 goal 状态）
- 试过的思路，以及各自失败的原因
- 判断：可能是命题本身不成立（附上 counterexample-hunt 的结果），可能缺 Mathlib 引理，也可能需要更强的假设

然后按判断走：

- 缺引理：自己证这条引理，或者换一条绕开它的证明路线。这是你的事，不用问。
- 命题可能不成立：用 counterexample-hunt 查。找到反例是一个要照实记下的结果，不是失败。
- 需要改假设或改陈述：冻结的陈述不能动。写一个新编号的陈述重新送审（见 lean-formalize），在审批包里写明和旧陈述差在哪、为什么。有授权书的项目你自己决定走这条路，记一条"AI 自定"；改动触到研究简报冻结的核心洞察或假设时算红线，问用户。没有授权书的项目写成变更提案交给用户。

## 完成后

- 报告证明了哪些命题、关卡的完整输出、用到的公理。
- 在研究简报第 10 节的变更记录里记一笔：哪个命题已通过验证关卡，证据级别为 L；陈述是引擎代批的，批准人一栏照实写"引擎代批"，不写用户。
