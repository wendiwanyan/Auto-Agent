# 从零装起来

写给第一次用的人。走完大约半小时，不算装 Lean 和 Mathlib 的时间。

## 0. 先装好这些

- macOS，Python 3.10 以上
- Gemini Antigravity CLI（`~/.local/bin/agy`，与 Antigravity 桌面端共享登录）；模型默认 Gemini 4 Carbon High（`gemini-4-carbon-high` / `high`）
- 可选：Claude Code CLI（仅在手动选择旧 Claude 模型时需要）
- 可选：Lean（装 elan，见 https://lean-lang.org ；第一次编译 Mathlib 要很久）、LaTeX

## 1. 初始化

```bash
python3 scripts/setup.py
```

它从模板生成你自己的中台规则、批准记录和小镇配置，建好目录，检查环境，已有的文件不动。

实验用的 Python 环境：

```bash
python3 -m venv .venv && .venv/bin/pip install numpy scipy sympy mpmath hypothesis matplotlib
```

## 2. 用示例自检

```bash
python3 tools/audit_runs.py demo-gd-rate
```

```bash
python3 tools/check_paper.py paper/demo/main.tex
```

装了 Lean 的话再跑（约 4 分钟）：

```bash
python3 tools/lean_gate.py
```

三个都应该全部通过。

## 3. 装后台服务，打开小镇

```bash
python3 hub/hub.py install
```

```bash
python3 autopilot/engine.py install
```

```bash
python3 town/server.py
```

打开它打印的地址。顶部的胶囊这时写着没有项目。引擎在没有签过字的授权书时什么都不做，不花钱。

想收飞书通知：复制 `hub/secrets.example.json` 为 `hub/secrets.local.json`，填机器人的 Webhook 和签名密钥，运行 `python3 hub/hub.py test-notify`。

## 4. 立第一个项目

在项目根目录启动模型终端（默认 `agy --model gemini-4-carbon-high --effort high`，或在天空之城里打开“Antigravity 工作流”；如使用 Claude Code 亦可直接运行 `claude`），输入：

```
/research-intake
```

它用提问帮你把想法理成一份研究简报（快速版 13 个问题）。访谈里会问你走哪条轨道：

- **半自动**（建议第一次用这个）：你定这份简报和之后的 Lean 陈述、决定投稿，其余交给 AI 项目主管。
- **全自动**：你只签授权书，只有红线才找你。

访谈最后它会起草一份授权书 `autopilot/charters/<项目编号>.json`：目标、能用的机器和卡、每天最多几轮、止损条件。看一遍：

```bash
python3 autopilot/charter.py show <项目编号>
```

机器那一栏写的是 ssh 别名，要先在 `~/.ssh/config` 里配好、能免密登录；多人共用的机器，把别人的训练进程名写进 `yield_to`，引擎会让路。只在本机做的项目，`hosts` 留空。

## 5. 签字，交给引擎

```bash
python3 autopilot/charter.py sign <项目编号>
```

要输入项目编号确认（也可以在小镇里点"签授权书"）。签完引擎的下一拍（20 秒内）就叫醒项目主管，第一轮做接管对账，之后按简报往下走。

```bash
python3 autopilot/engine.py status
```

## 之后

- 有红线的事会通知你：小镇里点选项，或者 `python3 autopilot/engine.py answer <编号> <选项>`。
- 每天一份摘要（时间在 `autopilot/policy.json` 的 `digest_at`，本机时间）。不同意哪条"AI 自定"的决定：`python3 autopilot/engine.py veto <编号> <为什么>`。
- 想说句话：`python3 autopilot/engine.py say <项目编号> 先做消融`。
- 想停：`touch autopilot/STOP`；继续就删掉它。改授权书（换机器、调预算）之后要重新签字，没签之前引擎不动这个项目。

## 花费怎么控制

每一轮通过 `providers/antigravity_host.py` 直接调用官方 `agy` CLI（默认 `gemini-4-carbon-high` / `high`），由 `.agents/hooks.json` 与 `providers/agy_guard.py` 执行冻结保护和白名单权限检查。新开手动工作流终端可运行 `agy --model gemini-4-carbon-high --effort high`，或在天空之城里打开“Antigravity 工作流”。三个旋钮：授权书的 `budget.turns_per_day`（这个项目每天最多几轮）；`autopilot/policy.json` 的 `limits.turns_per_day_total` 和 `max_parallel_turns`；`defaults.effort`（推理强度）。撞到会话额度或达到 80% 预留线时引擎自动挂起，恢复后续上会话和回执。订阅金额未知时不报零成本；原调用上限、人工节点和科学关卡不减少。`policy.json` 是冻结文件，要改的话你自己在编辑器里改，不通过 Agent。

## 常见问题

- **胶囊写"引擎没在跑"**：`python3 autopilot/engine.py doctor` 看哪一项没过。
- **项目一直是 unsigned**：授权书校验没过或者签完又被改了，`python3 autopilot/charter.py check` 会说原因。
- **主管说命令被权限挡住**：摘要里会列出来。确实需要的，把规则加进授权书的 `allow_extra`（例如 `Bash(bash scripts/train.sh *)`），重新签字。
- **推到自己的仓库之前**：`python3 scripts/release_check.py`，看有没有把简报、机器信息带上去。
