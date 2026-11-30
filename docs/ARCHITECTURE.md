# 架构（v2，2026-11-10）

这份文件回答：这套框架由哪几块组成、各管什么、一个项目怎么从想法走到论文、哪里由人定。接口细节（字段、命令）在 `autopilot/README.md`，小镇页面的约定在 `town/SPEC.md`。两处冲突时，字段以 `autopilot/README.md` 为准，规矩以 `CLAUDE.md` 为准。

## 为什么设计 v2 驾驶引擎

早期版本只有一个事件中台：事件到来时派发单次模型任务，结果推给用户。实际运行中暴露出两个结构性问题：

- 流程容易在环节之间中断：除了少数固定接力外，大多数任务做完后需要人工开启新会话把接力棒交给下一个 Agent；遇到额度上限或“差一点跑完”的实验也缺乏自动续接和收尾闭环。
- 审批粒度单一：所有项目都按四个强制人工节点流转，即使希望全权托管的探索性项目，也会因为大量例行小事反复打断用户。

因此 v2 架构引入了**驾驶引擎（`autopilot/`）+ 授权书（Charter）+ 双轨制**：每个项目由独立车道与项目主管负责“接下来做什么”，并在授权书中明确哪些关卡由独立审查代批、哪些红线必须由人拍板。

## 两条轨道

每个交给引擎的项目有一份授权书（`autopilot/charters/<项目>.json`），你签一次。轨道写在里面。

| | 全自动 `auto` | 半自动 `semi` | 没有授权书 |
|---|---|---|---|
| 适合 | 你打算全权交出去的项目 | 你设计想法的核心，其余交出去 | 你想自己一步步推的 |
| 研究简报 | 签授权书时一并确认 | **你定**（research-intake 和你一起） | 你定 |
| Lean 陈述 | 代批 | **你批** | 你批 |
| 实验协议 | 代批 | 代批 | 你批 |
| 起作业、续租、补跑、runner、清理 | 自动 | 自动 | 你在会话里推 |
| 投稿和其他对外提交 | **你定** | **你定** | 你定 |
| 谁推着走 | 引擎 + 项目主管 | 引擎 + 项目主管 | 你 |

红线两条轨道一样，都先问你：对外提交；超出授权书（机器、卡、花费线、期限）；放弃、换方向或改简报里冻结的内容；止损条件触发；在服务器上删除或覆盖不是本项目建的东西。

红线以外的事项目主管自己定，记进项目日志（标"AI 自定"），每天的摘要里列出来，你不同意就否决，主管下一轮撤回。

**代批**是什么：先过确定性检查（陈述：位置、依赖、有 `Satisfiable`、能编译；协议：格式、种子数、基线调参预算不少于本方法、host 段不出授权书），再由没参与起草的只读审查逐项检查（陈述两份、协议一份），全部通过才登记。记录写 `approved_by: delegate:<轨道>:<项目>`。它不是你的批准，任何地方都不写成"用户批准"；后面的关卡（`lean_gate`、`audit_runs`）照样逐字核对。

## 五块东西

```
                 你（签授权书、答红线、否决、投稿）
                         │  小镇的悬浮岛 / 终端
        ┌────────────────┴─────────────────┐
        │            驾驶引擎               │  autopilot/engine.py
        │  每个项目一条车道：叫醒 → 一轮 → 回执  │  常驻服务 com.autoagent.autopilot
        └───┬───────────┬───────────────┬───┘
   叫醒它的事件      起一轮（providers/ 宿主）   代批
        │               │               │
┌───────┴───────┐ ┌─────┴─────┐  ┌──────┴──────┐
│  中台 hub/     │ │ 项目主管    │  │ 独立审查      │
│ 零花费：定时检查 │ │ autopilot  │  │ 只读 subagent │
│ 盯进度、通知    │ │ skill + 各  │  │ + delegate.py │
└───────┬───────┘ │ 工位的 skill │  └──────┬──────┘
        │         └─────┬─────┘         │
        └───────────────┴───────────────┘
                确定性关卡（tools/，冻结）
     lean_gate · audit_runs · check_paper · check_refs
```

| 块 | 在哪 | 管什么 | 不管什么 |
|---|---|---|---|
| 驾驶引擎 | `autopilot/` | 决定什么时候叫醒哪个项目、起一轮、收回执、排下一次；额度用完挂起再续；超时重试；代批的流程；每日摘要；看板 | 研究内容本身（那是主管的事） |
| 项目主管 | `.claude/skills/autopilot/` | 一轮里：对账现实、办叫醒它的事、挑下一步做完、记文档、写回执。授权书范围内自己定 | 红线；批准；签字 |
| 各工位的 skill | `.claude/skills/` | 九个工位各自怎么做：research-intake、lit-scan、cogsci-scan、counterexample-hunt、lean-formalize、lean-prove、experiment-design、run-experiment、key-figure、paper-draft、paper-revise | — |
| 独立审查 | `.claude/agents/` | 只读挑毛病：statement-reviewer、protocol-reviewer、results-auditor、mock-reviewer | 改文件 |
| 中台 | `hub/` | 不调模型的定时活：每 5 分钟盯实验进度、每晚拉账本、跑关卡和审计、论文体检、引擎体检、发通知。另有三个每周的模型任务（扫 arXiv、清理评审、复盘 skill） | 研究工作 |
| 关卡 | `tools/` | 确定性的检查，冻结：Lean 内核重放和哈希、账本哈希链和审计、论文检查、文献核实 | — |
| 小镇 | `town/` | 把上面的真实状态画出来；你在页面上签授权书、答红线、否决、留话、批陈述 | 替你做决定 |

## 一轮是怎么转的

1. 有事发生：授权书签了字；实验跑完或出问题（中台盯进度发现的）；代批有了结果；你答了问题、否决了决定、留了话；夜检失败；上一轮被打断；主管自己排的时间到了；或者太久没动静（兜底）。
2. 引擎给这个项目起一轮：写一份交接包（为什么叫醒、上一轮的回执、红线问题的答复、关卡结果、额度和资源），经 `providers/` 模型宿主起项目主管。实验跑完的那种，引擎先自己拉账本、跑审计（不调模型），结果放进交接包。
3. 主管干活，按 project-docs 的规矩记进项目的 `docs/`，最后写回执：做了什么、现在在哪个工位、下一次什么时候叫醒、要过哪个关卡、自己定了什么、哪些红线的事要问你。
4. 引擎照回执办：登记关卡并走代批，把红线问题推给你（小镇待办里点，或终端），记下"AI 自定"的决定，排下一次叫醒。没写回执就续上会话要；什么都没排就兜底。

同一个项目一次只跑一轮；全部项目同时最多两轮（`policy.json`）；每个项目、全部项目每天的轮次都有上限。优先级高的项目先起。

九个工位（定题、情报、理论、立约、生产、验收、成图、成品、交付）是地图不是铁轨，见 `autopilot/pipeline.json`。比赛、工程迭代这类项目不必每站都走，主管按授权书的目标判断。

## 出了事怎么办

完整的表在 `autopilot/README.md` 的"故障表"，每一行都有测试守着（`autopilot/tests/test_engine.py`，测试名就是它防的失败方式）。最要紧的几条：

- 撞额度：挂起，到点续上同一段会话，不通知。
- 超时、崩溃：重试，重试用完通知你一次，之后拉长间隔再试。
- 实验有失败、worker 全退：叫醒主管诊断、补跑，不是只推一条通知。
- 审查没过：意见交回主管改，再审；三轮没过，主管决定这条怎么办。
- 授权书签后被改：这个项目立刻停下。

急停：`touch autopilot/STOP`（全部项目不再起新的一轮）；小镇里每个项目有暂停开关；服务器上的作业用 runner 的 `halt` 和 `portfolio/STOP_ALL`。

## 靠什么保证不走偏

| 规矩 | 靠什么执行 |
|---|---|
| 没签授权书不驾驶；签后被改就停 | 引擎每一拍核对 sha256（测试：SignatureTests） |
| 迁移之前不驾驶 | 引擎看冻结 hook 有没有护住签字记录（NotMigratedTests） |
| Agent 不能签字、答红线、否决、批准 | 脚本查终端；冻结 hook 拦命令；权限档的 deny 规则（ToolTests） |
| 代批必须过检查和独立审查，审的和登记的是同一版 | `delegate.py` 比对哈希（GateTests） |
| 半自动的陈述必须你批 | 轨道的关卡政策（SemiTests） |
| 协议、runner 不出授权书 | `delegate.py` 的确定性检查（GateTests） |
| 证明对的是批准的陈述；实验数字来自没被动过的账本 | `tools/lean_gate.py`、`tools/audit_runs.py`（冻结，v2 没动） |
| 审查只读 | 审查的那一轮只给 Read、Grep、Glob（GateTests） |

已知的安全边界：主管能跑本机代码，所以 hook 和 deny 规则挡得住顺手的、挡不住刻意绕过，真正的保障是确定性关卡与哈希校验；审查和起草是同一个模型的不同会话，不等于人看过。

## 模型

默认后端为 Gemini Antigravity CLI（`agy`），模型 `gemini-4-carbon-high`（Gemini 4 Carbon High）、`high`。唯一默认源仍是 `autopilot/policy.json.defaults`，中台三个周任务与天空之城同步相同参数。手动模型选择仍保留，后台没有自动 Claude/Codex/付费 API 回退。

`providers/dispatch.py` 按 `policy.json.defaults.provider` 路由模型命令（同时保留原 `codex` 兼容层供回退）。在 `antigravity` 模式下，`providers/antigravity_host.py` 直接调用官方 `agy` CLI（共享桌面 Antigravity 登录态，不读取付费 API key），将 `agy --output-format stream-json` 翻译为 Auto-Agent `StreamLog` 事件流，并通过 `.agents/hooks.json` 与 `providers/agy_guard.py` 强制执行 `tools/protect_frozen.py` 冻结规则、白名单工具/路径/命令、只读审查隔离及 40/30/8 轮 `PreInvocation` 调用上限。`.agents/skills.json` 直接挂载 `.claude/skills`，`.agents/agents/` 同步 4 个只读审查员定义。新旧供应商会话与额度 KV 按 `provider:<name>:*` 隔离，切流不续接异构宿主 UUID，不伪造零美元账单，也不放宽任何人工节点、代批哈希校验或确定性科研关卡。实现、限制和验证见 `providers/README.md`。

## 目录

| 目录 | 是什么 | 进仓库吗 |
|---|---|---|
| `autopilot/` | 驾驶引擎、政策、工位地图、授权书、迁移 | 代码进；`charters/*.json`（除了 example）和 `state/` 不进 |
| `hub/` | 中台、规则、runner 模板、补丁 | 代码和模板进；`rules.json`、`state/`、`reports/`、你的补丁不进（有 `rules.example.json`） |
| `tools/` | 关卡、批准脚本、冻结 hook | 进 |
| `.claude/` | skill、subagent、hook 配置 | 进 |
| `town/` | 小镇网页 | 代码进；`config.json`、`state/` 不进 |
| `portfolio/` | 项目登记、机器清单、只读采集器 | 代码进；你的登记和机器清单不进（有 example） |
| `lean/` | Lean 项目 | 示例进；你的陈述、证明和批准记录不进 |
| `research/`、`experiments/`、`paper/` | 简报、协议和账本、论文 | 只有 demo 和模板进 |
| `inbox/` | 通知 | 不进 |
| `docs/` | 架构、决定、日志、skill 维护约定 | 架构和约定进；你的 NOW、DECISIONS、LOG 和带个人内容的设计文档不进 |

怎么从零装起来见 `docs/QUICKSTART.md`。
