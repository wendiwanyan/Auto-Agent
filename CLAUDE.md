# Auto-Agent 项目约定

这是一个 Auto-Research 框架：把科研想法变成有 Lean 证明、认知科学依据和可审计实验支撑的论文。流程和命令见 README.md，架构见 docs/ARCHITECTURE.md，定过的事见 docs/DECISIONS.md。

## 两条轨道

项目交给驾驶引擎（`autopilot/`）之前，用户签一份授权书（`autopilot/charters/<项目>.json`），轨道写在里面：

- 全自动：用户只签授权书，之后只有红线才找他。Lean 陈述和实验协议由独立审查代批。
- 半自动：用户定研究简报和 Lean 陈述、决定投稿；实验协议由独立审查代批；实现、实验、成图、论文、模拟审稿都不打扰他。
- 没有授权书的项目：研究简报、Lean 陈述、实验协议、投稿四个节点都由用户定。

红线（两条轨道都要先问用户）：对外提交（投稿、比赛正式提交、开源、发帖）；超出授权书（机器、卡、花费线、期限）；放弃、换方向或改研究简报里冻结的内容；止损条件触发；在服务器上删除或覆盖不是本项目建的东西。其余的事项目主管自己定，记进项目日志（标"AI 自定"），用户在每日摘要里看，可以事后否决。

## 不变规则

研究可信度靠下面这些底线保证。它们只能变严，不能变松；任何放松都要先经用户批准：

- 人来定的事只有人能定：签授权书、红线、半自动的研究简报和 Lean 陈述、没有授权书的项目的四个节点。Agent 不运行批准脚本（`tools/approve_statement.py`、`tools/approve_protocol.py`），不签授权书（`autopilot/charter.py sign`），不替用户回答（`autopilot/engine.py answer`、`veto`、`say`，`hub/hub.py decide`、`resolve`），不运行 `autopilot/migrate.py`。
- 代批只由引擎做（`autopilot/delegate.py`）：确定性检查和独立的只读审查都通过才登记，记录里写明 `delegate`。代批不是用户批准，任何文档、论文、摘要里都不写成"用户批准"。
- 冻结的内容不自行修改：已批准的陈述和实验协议、批准记录、授权书的签字记录、Lean 版本配置、`tools/` 下的检查脚本、`.claude/settings.json`、引擎的代码和政策（`autopilot/engine.py`、`charter.py`、`delegate.py`、`migrate.py`、`policy.json`）。授权书签字后被改就失效。
- 关卡必须通过：`tools/lean_gate.py`、`tools/audit_runs.py`、`tools/check_paper.py`。不为了通过关卡去改关卡；代批不绕过关卡。
- 诚实：证据级别不拔高；负面结果照实上报；不挑结果、不挑种子；引用必须通过 `tools/check_refs.py` 核实；认知科学证据只算动机和类比。
- 自动化：`hub/rules.json` 和 `autopilot/policy.json` 里的权限、审批方式、限额和花费提醒线只能收紧；Agent 不修改 `hub/hub.py`。

## Skill 会持续改进

skill 和 subagent 不是一成不变的。使用中发现不合适，或者模型升级之后，直接改进它们（用 skill-retro）。规则见 `docs/skills-maintenance.md`，每次改动都记进 `docs/skills-changelog.md`。改进不能触碰上面的不变规则。

## 交接文档

@docs/NOW.md
@docs/DECISIONS.md

- 新对话：NOW 和 DECISIONS 已自动载入（没有就先读）；docs/LOG.md 最上面一条比 NOW 表头"已对到"的那条新，才读新的那几条。
- 每轮收尾自问：用户定了或否了什么？出了结果、作业起停？东西换了地方、学到了教训？有就按 project-docs skill 记（先 LOG 后 NOW），没有就不动。
- DECISIONS 只写用户原话，我的建议不算决定；DECISIONS 改了，回复末尾加一行"已记：…"。

## 环境

- `lake` 在 `~/.elan/bin`，不在默认 PATH 里：`export PATH="$HOME/.elan/bin:$PATH"`
- Python 用 `.venv/bin/python`（numpy、scipy、sympy、matplotlib、hypothesis）。没有装 PyTorch，装之前先问用户。
- LaTeX 可用：pdflatex、xelatex、latexmk、bibtex
- 模型默认值只在 `autopilot/policy.json` 的 `defaults` 一处定：provider `antigravity`、`gemini-4-carbon-high`（Gemini 4 Carbon High）、`high`，不开 ultracode；小镇和引擎都读它，中台三个周任务也用同一模型/档位。换模型由用户定。
- Antigravity 宿主层在 `providers/`（冻结），并配 `.agents/hooks.json`（冻结）与 `.agents/skills.json`（指向 `.claude/skills`）：所有默认模型请求由 `providers/antigravity_host.py` 直接调用官方 `agy` CLI（登录态与桌面 Antigravity 共享），`providers/agy_guard.py` 强制执行冻结文件、白名单工具/路径/命令与调用上限；后台不自动换回 Claude、Codex 或付费 API。保留原批准/签字/只读审查、调用边界、权限规则与关卡；额度不足保留会话等待重置。Antigravity 订阅美元成本记未知，不能把估价当账单。
- 自动化中台以 launchd 服务 `com.autoagent.hub` 运行（`python3 hub/hub.py status`），只做零花费的定时检查和通知；驾驶引擎以 `com.autoagent.autopilot` 运行（`python3 autopilot/engine.py status`），所有调模型的研究工作归它。
- 用户用中文交流；论文用英文写
