# 模型宿主层（Gemini Antigravity 默认 + Codex 兼容保留）

默认值来自 `autopilot/policy.json.defaults`：`provider = "antigravity"`、`model = "gemini-4-carbon-high"`（Gemini 4 Carbon High）、`effort = "high"`、`ultracode = false`。

引擎主管、补回执、独立审查、中台三个周任务、天空之城网页对话（只读/可改/待办）和工作流终端都经 `providers/dispatch.py` 路由至 `providers/antigravity_host.py`。旧模型（GPT-6.2-Astra、Fable、Opus 等）仍可在界面显式手动选择；后台没有任何静默回退到 Claude、Codex 或付费 API Key 的路径。原有的 `providers/codex_host.py` 和 `providers/codex_rpc.py` 保留，供需要时按包回退或回归测试。

## Antigravity 原生架构

- **执行宿主 (`providers/antigravity_host.py`)**：直接调用本机官方 Antigravity CLI（`~/.local/bin/agy`，与桌面 Antigravity 共享 macOS Keychain 登录态），剥离 `GEMINI_API_KEY`/`GOOGLE_API_KEY`/`ANTHROPIC_API_KEY`/`OPENAI_API_KEY` 防止误走付费 API。
- **事件流适配**：将 `agy --output-format stream-json`（`init` / `step_update` / `result`）实时翻译为 Auto-Agent `StreamLog` JSONL，核对 `init.model` 与请求的 Gemini 模型一致（不匹配即拒绝执行），并将 `total_cost_usd` 设为 `null`、`cost_status` 设为 `"unknown"`。
- **权限与冻结门卫 (`.agents/hooks.json` + `providers/agy_guard.py`)**：
  - `PreToolUse` 始终调用 `tools/protect_frozen.py` 保护全部冻结文件、冻结目录、`.agents/hooks.json`、`.agents/skills.json`、`~/.gemini/**` 及用户专属命令（即使在交互式 `agy` 终端里也生效）。
  - 无人值守轮次写入 `0600` 临时策略文件（`AUTOAGENT_AGY_POLICY`），在 `--settings '{"toolPermission":"request-review","agentMode":""}'` 下由 `agy_guard.py` 逐次裁决每个工具调用：禁止浏览器/MCP/定时任务/swarm/交互提问等非授权工具，强制执行 `--tools`、`--allowedTools`、`--disallowedTools`（拒绝优先于放行）、符号链接双路径校验、只读审查隔离及命令白名单。
  - `PreInvocation` 在 `invocationNum >= max_turns` 时返回 `AUTOAGENT_MAX_TURNS_REACHED` 并终止本轮，宿主将其映射为 `subtype: "error_max_turns"` 检查点（保留 `session_id` 冷却后续接）。
  - 当工作目录位于兄弟项目房间（如 `~/projects/my-project`）而非 Auto-Agent 根目录时，宿主通过独立 `0700` 临时 `--add-dir` 挂载 hook，同时禁止模型读取或修改该临时目录本身。
- **Skills 与只读审查员**：`.agents/skills.json` 直接指向 `.claude/skills`，零复制复用全部 14 个 skill 且与 `skill-retro` 同步；`.agents/agents/` 同步 4 个只读审查员（`statement-reviewer`、`protocol-reviewer`、`mock-reviewer`、`results-auditor`）。

## 保留的不变规则

- 全自动/半自动轨道、授权书签字、人工节点、红线、两份陈述/一份协议独立审查与 `delegate.py` 哈希校验不变。
- `policy.json` 原有 `limits`、`cost_alerts`、`modes`、`red_lines`、`reviews`、`director.allow` 和 `reviewer` 一字不动；`director.deny` 与 `protect_frozen.py` 仅收紧增加 `.agents/hooks.json`、`.agents/skills.json` 与 `~/.gemini/**`。
- 新旧供应商额度 KV 按 `provider:antigravity:*` 与 `provider:codex:*` 隔离。切换至 Antigravity 时仅一次性释放旧供应商导致的 `held` 额度等待和旧供应商连续失败标记 `failing:<project>`，不动用户暂停、`STOP`、检查点、定时叫醒、签字和审查裁决。
- 跨供应商不续接异构会话 UUID（如旧 Claude/Codex 会话），避免污染 Antigravity 会话库。
- 自动轮次（带 `--max-turns`）在调用前查 `agy -p "/usage" --output-format json`，任一 Gemini 窗口（5h / weekly）已用达到 `usage_pause_threshold`（80%）即按原重置时间挂起而不消耗新轮次。
- 订阅美元账单未知时绝不写成 `$0.00`；存在无法验证的 `--max-budget-usd` 硬上限或不支持的 `--permission-prompt-tool stdio` 时明确报错拒绝，不回退。

## 运行与验证

需要已安装并登录的官方 `agy` CLI（本机默认 `~/.local/bin/agy`）。

手动启动 Antigravity 工作流终端：

```sh
agy --model gemini-4-carbon-high --effort high
```

离线测试：

```sh
.venv/bin/python -m unittest discover -s providers
```

## 已知限制

- 天空之城网页版的“完整模式”（`--permission-prompt-tool stdio`）依赖 Claude Code 专属 stdio 交互确认协议，`agy` CLI 未实现该协议。若在完整模式下选择 Gemini 模型，宿主会明确报错提示改用只读/可改/待办/终端模式或手动切换旧 Claude 模型，不会静默回退。
- `agy` 订阅模式不提供逐次美元账单，看板与摘要中记为金额未知（`null` / `unknown`），token 统计照实记录。
- 与原宿主一样，允许主管运行本地 Python/Shell 的权限档下，hook 挡得住顺手误改、挡不住刻意绕过；最终科研可信度仍由冻结的确定性关卡（`lean_gate.py`、`audit_runs.py`、`check_paper.py`）和人工节点把关。
