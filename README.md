# Auto-Agent

把科研想法变成有 Lean 证明、认知科学依据和可审计实验支撑的论文。你定方向，AI 项目主管推着项目往前走：查文献、找反例、写形式化陈述和证明、设计并跑实验、画图、写论文、模拟审稿和修改。每一步都有确定性的关卡把关，哪些事要先问你写在一份你签过字的授权书里。

> 本项目的想法由**卡兹克的 AI Agent** 启发而来。

- 架构和各部分的分工：`docs/ARCHITECTURE.md`
- 从零装起来：`docs/QUICKSTART.md`
- 引擎的接口（授权书、回执、看板、命令）：`autopilot/README.md`
- 模型宿主层（Gemini Antigravity 默认 + Codex / Claude Code 可选）：`providers/README.md`
- 项目约定和不变规则：`CLAUDE.md`
- 开源协议：`LICENSE`（MIT）

## 两条轨道

每个项目交给引擎之前，你签一份授权书（目标、能用的机器和卡、花费线、止损条件），轨道写在里面。

| | 全自动 | 半自动 |
|---|---|---|
| 你做什么 | 签授权书；回答红线问题；决定投稿 | 和 AI 一起定研究简报；批 Lean 陈述；决定投稿 |
| AI 做什么 | 其余全部，包括起草简报 | 实现、实验、成图、论文、模拟审稿和修改 |
| Lean 陈述 | 独立审查代批 | 你批 |
| 实验协议 | 独立审查代批 | 独立审查代批 |

红线两条轨道一样，都先问你：对外提交（投稿、比赛提交、开源、发帖）；超出授权书；放弃、换方向或改简报里冻结的内容；止损条件触发；在服务器上删除或覆盖不是本项目建的东西。其余的事 AI 自己定，记下理由和撤回办法，每天给你一份摘要，你不同意就否决。

没有授权书的项目不归引擎管：你在会话里用各个 skill 一步步推，简报、陈述、协议、投稿都由你定。

## 一个项目怎么走

| 工位 | skill | 做什么 | 过什么关 |
|---|---|---|---|
| 定题 | `research-intake` | 苏格拉底式访谈，把想法理成研究简报，起草授权书 | 你确认简报、签授权书 |
| 情报 | `lit-scan`、`cogsci-scan` | 查撞车风险和最接近的工作；查认知科学的依据和反证 | 每篇引用过 `tools/check_refs.py` |
| 理论 | `counterexample-hunt`、`lean-formalize`、`lean-prove` | 先找反例，再写 Lean 陈述，批准后补全证明 | 陈述批准（按轨道）；`tools/lean_gate.py` |
| 立约 | `experiment-design` | 把审稿人会问的问题写成预注册的实验协议，冒烟跑通 | 协议批准（按轨道） |
| 生产 | `run-experiment` | 按协议起作业，每次运行进带哈希链的账本；失败的诊断、补跑 | 只用冻结的 runner，不出授权书 |
| 验收 | `results-auditor`（只读） | 拉账本、审计，对照实验前的预期 | `tools/audit_runs.py` |
| 成图 | `key-figure` | 从账本画简报定下的关键图 | results-auditor 核对 |
| 成品 | `paper-draft`、`paper-revise`、`mock-reviewer`（只读） | 写初稿，模拟审稿，按意见改到没有必须解决的问题 | `tools/check_paper.py` |
| 交付 | — | 投稿包和一页说明交给你 | 你决定投不投 |

引擎驾驶的项目由项目主管（`autopilot` skill）把这些串起来：一件事发生（实验跑完、审查有了结果、你答了问题），引擎叫醒主管干一轮；主管做完写回执，引擎排下一次叫醒。没人需要当接力棒。

## 你平时要做的

- **看胶囊。** 小镇页面顶部的状态胶囊写着几个项目在跑、有几件事等你。点开是全自动、半自动两栏，每个项目在哪个工位、这一轮跑了多久、下一次什么时候叫醒。
- **答红线问题。** 有事等你时会推通知（飞书、macOS、`inbox/`）。在小镇里点选项，或者终端 `python3 autopilot/engine.py answer <编号> <选项>`。
- **看每日摘要。** 每天一份：每个项目做了什么、AI 自己定了什么、过了哪些关卡、花了多少。不同意哪条就否决（小镇里点，或 `engine.py veto <编号> <说明>`），主管下一轮撤回。
- **半自动：批 Lean 陈述。** 小镇待办的审批台里看审批包、批准。
- **决定投稿。**

## 常用命令

```bash
python3 autopilot/engine.py status          # 每个项目在做什么、下一次叫醒、等你的事
```

```bash
python3 autopilot/charter.py show <项目>    # 把授权书排成给人看的摘要
```

```bash
python3 autopilot/charter.py sign <项目>    # 签字（必须在终端里由你本人运行）
```

```bash
python3 hub/hub.py status                   # 中台：定时检查和通知
```

```bash
python3 town/server.py                      # 小镇页面，打开它打印的地址
```

三个关卡，任何时候都可以手动跑：

```bash
python3 tools/lean_gate.py
```

```bash
python3 tools/audit_runs.py <协议编号>
```

```bash
python3 tools/check_paper.py paper/<slug>/main.tex
```

急停：`touch autopilot/STOP`（引擎不再起新的一轮）；`bash experiments/<协议编号>/runner/remote.sh halt`（服务器上的 worker 跑完手上这个运行就退出）；`touch portfolio/STOP_ALL`（所有 runner 不再起新作业）。

## 后台有什么在跑

| 服务 | 管什么 | 花钱吗 |
|---|---|---|
| 驾驶引擎 `com.autoagent.autopilot` | 叫醒项目主管、收回执、代批、每日摘要 | 使用默认模型宿主额度（Antigravity `agy`） |
| 中台 `com.autoagent.hub` | 每 5 分钟盯实验进度；每晚拉账本、跑关卡和审计、引擎体检；发通知 | 不花 |
| 中台的三个每周任务 | 周一扫 arXiv 新论文、评审项目目录里该清的旧文件、复盘改进 skill | 花 |
| 小镇 `town/server.py` | 把真实状态画出来；你在页面上签字、答题、否决、批准 | 对话亭里你说话才花 |

模型默认值在 `autopilot/policy.json.defaults`：`provider=antigravity`、`gemini-4-carbon-high`（Gemini 4 Carbon High）、`high`。引擎、独立审查、中台周任务和小镇默认模型都采用它。`providers/antigravity_host.py` 直接通过官方 Antigravity CLI（`agy`）运行默认工作流，`.agents/hooks.json` 与 `providers/agy_guard.py` 强制执行冻结文件、工具/路径/命令边界与单轮调用上限，`.agents/skills.json` 复用 `.claude/skills`；没有自动 Claude/Codex/付费 API 回退。额度按供应商隔离；Antigravity 订阅美元金额记未知。细节见 [模型宿主层说明](providers/README.md)。

自动化一次只开一条引擎车道，主管/正式审查/补回执分别最多40/30/8轮；达到边界保存会话并冷却30分钟后续上。观察到五小时使用率达到80%时，在当前任务结束的安全边界暂停后续自动调用至窗口重置，中台也读取此暂停；这不是运行中硬截断，也不限制用户手动聊天。原来的美元花费只提醒策略保持。自定义审查子任务最多30轮、并发1、嵌套深度1；检查项及正式审查要求不变。配置说明见 `autopilot/README.md`。

无人值守任务经 `providers/` 宿主层运行，权限模式是 `dontAsk`：只能用权限档里列出的工具，禁读密钥、`~/.ssh` 和各处的 `.env`。项目主管能改项目文件、跑代码、ssh 授权书里写明的机器；不能运行批准脚本、签字、回答红线、`git push`。审查只读。

## 验证关卡检查什么

`tools/lean_gate.py`（完整跑一遍约 4 分钟）：

1. 工具链和 Mathlib 版本与批准时一致
2. 已批准的陈述及其依赖的项目模块没有被改动（哈希比对）
3. 没有 `axiom`、`native_decide`、`debug.skipKernelTC` 等禁用写法；已批准命题依赖的模块里没有 `sorry`
4. 证明模块能编译
5. 命题确实定义在已批准的陈述里
6. 证出来的定理正是批准的命题，而且只依赖 `propext`、`Classical.choice`、`Quot.sound` 三个标准公理
7. 用工具链自带的 `leanchecker` 在内核里重放相关模块

`tools/audit_runs.py`：协议没被改过；账本没被删改；正式运行都在协议规定的组和种子之内；每个组的每个种子恰好成功一次，并且来自同一版代码；调参没有超预算，基线调参不少于本方法。结果按种子给出均值和 95% 置信区间，并做本方法对基线的配对比较。论文里的实验数字只能来自它写的 `audit.md`。

`tools/check_paper.py`：引用键都在参考文献里；每条文献都查得到、没有撤稿；`\leanverified` 的定理都登记过；图文件都在。

代批不绕过这些关卡：陈述是谁批的，证明都要过内核重放；协议是谁批的，账本都要过审计。

## 防护

- 冻结 hook `tools/protect_frozen.py`（配置在 `.claude/settings.json`）拦截 Claude 修改：已批准的陈述和协议、批准记录、授权书的签字记录、Lean 版本配置、`tools/` 下的检查脚本、中台和引擎的代码与规则、各协议的 runner；也不让 Claude 运行批准脚本、签字、回答红线问题。它是第一道防线，挡得住顺手的修改，挡不住刻意绕过。
- 真正的保障是关卡的哈希检查和内核重放，以及引擎每一拍核对授权书的哈希。
- 这些文件要改的话，Claude 只写补丁，由你应用。

## 目录

- `autopilot/`：驾驶引擎、政策、九个工位的地图、授权书。
- `hub/`：中台。`rules.json` 是规则（从 `rules.example.json` 生成），`patches/runner-template/` 是服务器上跑实验用的 runner 模板。
- `tools/`：关卡、批准脚本、冻结 hook、文献核实、实验记账和审计、论文检查。
- `.claude/`：skill 和 subagent。它们会随使用和模型升级持续改进（`skill-retro`），规矩见 `docs/skills-maintenance.md`。
- `town/`：自动化小镇。把中台和引擎的真实状态画成一座会动的低多边形小镇，面板是悬浮岛；设计约定见 `town/SPEC.md`。
- `portfolio/`：多个项目的登记和只读采集器（可选；没有登记时小镇只画老城和悬浮岛）。
- `lean/`：Lean 项目（Lean v4.35.0 + Mathlib v4.35.0）。`Statements/` 放陈述，`Proofs/` 放证明。
- `research/`、`experiments/`、`paper/`：研究简报和检索记录、实验协议和账本、论文。
- `scripts/`：`setup.py` 初始化；`release_check.py` 推仓库前查个人信息。

## 示例

仓库自带一条走通全流程的示例，由 Claude 以“示例自检”的名义登记，不代表任何人的批准：

- `lean/AutoResearch/Statements/Demo.lean`：一维二次函数上的梯度下降，0 < η·a < 2 时走一步 |x| 严格变小。反例搜索在 `research/demo/counterexamples/`。
- `experiments/demo-gd-rate/`：把这个定理推广到 10 维，用实测检验理论收缩率，关键图在 `figures/rate_vs_step.png`。
- `paper/demo/`：一页的示例论文，引用核实过的文献，用 `\leanverified` 标注定理，能通过论文检查并编译。

## 环境

- macOS（后台服务用 launchd；别的系统可以用前台模式 `hub.py run`、`engine.py run`）。
- Python 3.10 以上，核心框架只用标准库；实验环境在 `.venv`（numpy、scipy、sympy、mpmath、hypothesis、matplotlib）。
- 模型宿主 CLI：默认使用 Gemini Antigravity CLI（`~/.local/bin/agy`，与桌面端共享登录）；也兼容 Claude Code / Codex CLI（详见 `providers/README.md`）。
- 可选：Lean（`lake` 在 `~/.elan/bin`，脚本会自己找）；LaTeX（pdflatex、xelatex、latexmk、bibtex）；飞书机器人（复制 `hub/secrets.example.json` 为 `hub/secrets.local.json` 填好，`python3 hub/hub.py test-notify` 试一下）。
- 多项目房间（可选）：默认允许的项目根目录为 `~/projects`（可通过环境变量 `AUTOAGENT_PROJECTS_ROOT` 自定义）；示例配置见 `portfolio/registry.example.json` 与 `portfolio/hosts.example.json`。

## 致谢

- 本项目的想法由**卡兹克的 AI Agent** 启发而来，特此致谢。
- 天空之城 3D 场景使用的材质与天空盒来自 Poly Haven（CC0 1.0），明细见 `town/static/assets/CREDITS.md`；内嵌终端组件使用 xterm.js（MIT）。
