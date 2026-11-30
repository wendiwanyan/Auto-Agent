# autopilot：驾驶引擎

中台（`hub/`）只管零花费的定时检查和通知；所有要调模型的研究工作由这里的引擎驾驶。引擎给每个签过授权书的项目开一条车道，事件来了就叫醒这个项目的主管 Agent 干一轮，干完收回执、排下一次叫醒。架构总览见 `docs/ARCHITECTURE.md`，这份文件是接口约定：文件、字段、命令以这里为准。

## 文件

| 文件 | 用途 | 谁能改 |
|---|---|---|
| `engine.py` | 引擎：车道、叫醒、经 `providers/` 宿主层起模型会话、收回执、重试、看门狗、每日摘要 | 冻结（迁移之后） |
| `policy.json` | 模型默认值、限额、两条轨道的关卡政策、红线、权限档 | 冻结（迁移之后） |
| `pipeline.json` | 九个工位各用哪个 skill、看什么算做完、做完交给谁 | Agent 可改（skill-retro） |
| `charter.py` | 授权书：校验、签字（只能你本人）、查验 | 冻结 |
| `delegate.py` | 代批：陈述、协议、runner。只由引擎调用 | 冻结 |
| `migrate.py` | 一次性迁移：把要改的冻结文件换成 v2（只能你本人运行） | 冻结 |
| `update.py`、`update.command` | 应用更新包：冻结文件以后要改，Claude 写成 `updates/<包名>/`（新版全文、哈希、差异、说明），你在这里核对、应用、退回（apply 和 rollback 只能你本人运行） | 冻结（第一个更新包应用之后） |
| `updates/build.py` | Claude 生成更新包用：抄出现在的文件、改完以后记哈希、出差异 | Agent 可改 |
| `updates/<包名>/` | 一个更新包。个人数据，不进版本库 | Claude 写，你应用 |
| `charters/<key>.json` | 每个项目一份授权书。个人数据，不进版本库 | Agent 起草，你签字；签完再改就失效 |
| `charters/signed.json` | 签字记录（sha256、签字人、时间） | 冻结，只有 `charter.py sign` 写 |
| `charters/example.json` | 授权书模板 | — |
| `state/` | 引擎的数据库、回执、日志、摘要、看板。不进版本库 | 引擎 |

## 两条轨道

| 关卡 | 全自动 `auto` | 半自动 `semi` |
|---|---|---|
| 定题（研究简报） | 签授权书时一并确认 | **你确认** |
| Lean 陈述 | 代批：两份独立审查都通过 + 确定性检查 | **你批准** |
| 实验协议 | 代批：独立审查通过 + 确定性检查 | 代批 |
| runner、起作业、续租、补跑 | 自动，不出授权书写明的机器和卡 | 自动 |
| 项目目录清理 | 自动（只挪不删） | 自动 |
| 对外提交（投稿、比赛正式提交、开源、发帖） | **你决定** | **你决定** |

红线（两条轨道都要先问你）：对外提交；超出授权书（机器、卡、花费线、期限）；放弃、换方向或改核心洞察；止损条件触发；在服务器上删除或覆盖不是本项目建的东西。其余的事主管自己定：记进项目 `docs/LOG.md`（类别"决定"，标题以"AI 自定："开头；`DECISIONS.md` 只放你本人的决定）和回执的 `decisions`，进每日摘要，你可以事后否决。你的否决是你的决定，由主管记进 `DECISIONS.md`。

代批的记录写在原来的批准记录里，`approved_by` 是 `delegate:<轨道>:<项目>`，另带 `delegate{charter_sha256, verdicts[]}`。它不是你的批准，任何地方都不写成"用户批准"。

## 授权书 `charters/<key>.json`

```json
{
  "key": "demo",
  "name": "示例项目",
  "short": "示例",
  "mode": "auto",
  "home": null,
  "library": null,
  "briefs": ["research/briefs/2026-01-01-demo.md"],
  "goal": {"main": "一句话主目标", "side": "副目标，没有写 null"},
  "priority": 1,
  "deadlines": [{"label": "投稿截止", "date": "2027-01-15"}],
  "hosts": [{"alias": "gpu1", "gpus": [0], "gpu_mem_gb": 20, "max_parallel": 2,
             "workdir": "/data/me/demo", "yield_to": [], "notes": ""}],
  "budget": {"turns_per_day": 12, "usd_per_day_alert": 60, "gpu_hours_total": null},
  "stop_loss": ["出现什么结果就停下来找你"],
  "red_lines_extra": [],
  "allow_extra": [],
  "supersedes": [],
  "notes": ""
}
```

- `mode`：`auto` 或 `semi`。
- `home`：项目的家（绝对路径）。写 null 表示项目就在框架里（只有简报）。
- `priority`：数字越小越优先。几个项目抢同一张卡时，优先级低的让。
- `hosts`：这个项目能用的机器和卡。协议的 host 段、runner 配置超出这里的一律拒绝。
- `workdir`：服务器上的绝对路径或 `~/` 开头的路径。要建 runner 的机器必须写绝对路径（runner 的 `remote_root` 要在它下面）。
- `allow_extra`：项目自己的固定脚本，例如 `Bash(bash scripts/train.sh *)`。不收什么都放行的规则，也不能放行批准、签字、密钥相关的命令。
- `deny_extra`（可选）：这个项目另外禁止的命令，例如 `Bash(git checkout*)`。禁止优先于放行。
- `protocols`（可选）：归这个项目的协议编号。一般不用写：协议的 `brief` 指向授权书 `briefs` 里的简报就算它的。
- `supersedes`：签字后作废的旧规矩（项目 DECISIONS 里的编号），主管第一轮照这个对账。

签字：`python3 autopilot/charter.py sign <key>`（必须在终端里由你本人运行，要打项目编号确认），或者在小镇的悬浮岛里点"签授权书"。签字记下文件的 sha256；之后授权书被改过，引擎就停下这个项目并通知你。

## 一轮（turn）

引擎经 `providers/antigravity_host.py` 调用官方 Antigravity CLI（`agy`），默认使用 Gemini 4 Carbon High（`gemini-4-carbon-high` / `high`），并通过 `.agents/hooks.json` + `providers/agy_guard.py` 强制执行冻结文件与白名单权限；`--add-dir` 项目的家和资料库，模型和强度取 `policy.json` 的 `defaults`。提示词里带一份交接包 `state/packets/<轮次>.md`：为什么叫醒（事件和它的内容）、上一轮的回执、还没答的红线问题、今天的额度、资源占用。

主管干完写回执 `state/receipts/<轮次>.json`：

```json
{
  "status": "progress",
  "station": "run",
  "summary": "三句话以内：这一轮做了什么，现在什么状态",
  "next": {"wake_after_min": 120, "wake_on": ["runs.done:my-protocol"], "reason": "等实验跑完"},
  "gates": [{"kind": "protocol", "id": "my-protocol"}],
  "decisions": [{"text": "补跑 3 个 OOM 的运行", "why": "环境原因，代码没变", "undo": "halt 后不计入"}],
  "ask_user": [{"red_line": "submit", "question": "投 ACL 主会还是 Findings？",
                "options": ["主会", "Findings"], "recommend": "主会", "why": "…", "blocking": false}],
  "denied": ["被权限挡住的命令原文"],
  "notify": false
}
```

- `status`：`progress`（做了事，还有下一步）、`waiting`（在等作业、关卡或你）、`blocked`（卡住了，自己解不开）、`done`（项目做完了）、`nothing`（叫醒了但没事可做）。
- `station`：九个工位之一，`brief lit math protocol run audit figure paper submit`。
- `next`：下一次什么时候叫醒。不写的话引擎按 `idle_wake_hours` 兜底，项目不会悄悄停下。
- `gates`：要过的关卡。`kind` 是 `statement`（带 `packet`：审批包路径）、`protocol`、`runner`。
- `ask_user`：只放红线的事。`blocking` 为 false 时主管接着做别的。
- 没写回执：引擎续上同一段会话只要回执；还没有就 30 分钟后叫醒一轮去核对。

## 什么会叫醒主管

| 事件 | 来源 |
|---|---|
| `charter.signed` | 授权书刚签字：第一轮做接管对账 |
| `runs.done:<协议>` | 中台盯进度发现跑完。引擎先拉账本、跑审计，再把审计结果交给主管 |
| `runs.trouble:<协议>` | 盯进度发现有运行失败、worker 全退了、可能卡住、租约快到期 |
| `gate.passed` / `gate.failed` | 代批的结果（附审查意见） |
| `approved:<编号>` | 你批了陈述或协议（半自动） |
| `user.answer` / `user.veto` / `user.say` | 你回答了红线问题、否决了一条 AI 自定的决定、给主管留了话 |
| `checks.failed` | 每晚关卡或审计里和这个项目有关的失败 |
| `resume` | 上一轮被额度、超时或崩溃打断：额度恢复后续上同一段会话 |
| `timer` | 主管自己排的 |
| `heartbeat` | 兜底：太久没有任何一轮 |

## 看板 `state/board.json`

引擎每一拍重写一次，小镇只读它（`/api/state` 的 `autopilot` 字段就是这份文件，加上按心跳算的 `engine.alive`）。

```json
{
  "version": 2,
  "generated_at": "2026-11-10T09:00:00",
  "engine": {"heartbeat_at": "2026-11-10T09:00:00", "pid": 123, "paused": false,
             "hold_until": null, "hold_reason": null, "running": 1, "max_parallel": 2,
             "turns_today": 5, "turns_cap": 30, "cost_today_usd": 12.3,
             "provider": "antigravity", "model": "gemini-4-carbon-high", "effort": "high",
             "primary_model": "gemini-4-carbon-high", "fallback_model": null, "on_fallback": false,
             "fallback_until": null, "fallback_reason": null, "migrated": true},
  "projects": [{
    "key": "demo", "name": "示例项目", "short": "示例", "mode": "auto", "priority": 1,
    "signed": true, "charter_problem": null,
    "state": "running", "tone": "live", "headline": "在跑主实验，62/117",
    "station": "run",
    "turn": {"id": 31, "kind": "director", "reason": "runs.trouble:my-protocol",
             "started_at": "2026-11-10T08:53:00", "elapsed_s": 420, "timeout_min": 120},
    "last": {"id": 30, "status": "progress", "summary": "…", "ended_at": "2026-11-10T07:10:00", "cost_usd": 2.1},
    "next_wake": {"at": "2026-11-10T11:00:00", "reason": "等实验跑完"},
    "asks": [{"id": 12, "red_line": "submit", "question": "…", "options": ["主会", "Findings"],
              "recommend": "主会", "why": "…", "created_at": "2026-11-10T06:00:00"}],
    "gates": [{"id": 5, "kind": "statement", "subject": "demo-bound", "policy": "delegate",
               "status": "reviewing", "round": 1}],
    "decisions": [{"id": 88, "at": "2026-11-10T07:09:00", "text": "…", "why": "…", "undo": "…", "vetoed": false}],
    "today": {"turns": 3, "cost_usd": 4.2, "decisions": 4}
  }],
  "asks_open": 1,
  "digest": {"date": "2026-11-10", "file": "autopilot/state/digest/2026-11-10.md"}
}
```

- 项目的 `state`：`running`（这一轮在跑）、`scheduled`（排了下一次叫醒）、`waiting_user`（有挡路的红线问题或等你批）、`waiting_gate`（代批审查中）、`held`（额度用完，等恢复）、`paused`（你暂停了）、`unsigned`（授权书没签或签后被改）、`failing`（连续几轮没跑成）、`done`。
- `engine.model`、`effort` 是这一刻实际在用的；`on_fallback` 为真表示主模型（`primary_model`）的额度用完了、在用 `fallback_model`，`fallback_until` 是再试主模型的时间（2026-11-11 的更新包加的，见 `docs/ARCHITECTURE.md`「模型」）。
- `tone` 和小镇指挥室同一套：`live ok queue wait bad unsure idle`。
- `decisions` 只给最近 10 条；`gates` 只给没结束的和最近 3 条。

## 你给引擎的话 `state/inbox/`

小镇（配对过的浏览器）和命令行都往这里写一个 JSON，引擎下一拍读走。Agent 的权限档里禁止写这个目录。

```json
{"kind": "answer", "project": "demo", "ask": 12, "option": "主会", "note": "", "via": "town", "at": "…"}
{"kind": "veto", "project": "demo", "decision": 88, "note": "别补跑", "via": "cli", "at": "…"}
{"kind": "say", "project": "demo", "text": "先做消融", "via": "town", "at": "…"}
```

暂停和急停是文件：`autopilot/STOP`（全部项目不再起新的一轮，在跑的那一轮跑完）、`autopilot/state/pause/<key>`（只停一个项目）。服务器上的作业不归它管，急停作业还是用 runner 的 `halt` 和 `portfolio/STOP_ALL`。

## 小镇的接口（`town/autopilot.py`）

读的接口过小镇原有的三道检查（令牌、Origin、Sec-Fetch-Site）；写的接口另要配对过的浏览器，只收 JSON。小镇不调引擎的代码，只读 `state/` 里的文件、往 `state/inbox/` 写 JSON；签字跑 `charter.py sign`（伪终端，和审批台批协议同一个办法）。

| 方法 | 路径 | 请求 | 返回 |
|---|---|---|---|
| GET | `/api/state` | — | 多一个 `autopilot` 字段：上面的看板，加 `engine.alive`（心跳 90 秒内为真；没有看板文件时整个字段是 `{"enabled": false}`），有看板时带 `"enabled": true` |
| GET | `/api/autopilot` | — | `{board, turns[], digest{date, text}}`，`turns` 是最近 30 轮：`{id, project, kind, reason, status, started_at, ended_at, cost_usd, summary}` |
| GET | `/api/autopilot/charter?key=` | — | `{key, charter{…}, text（给人看的摘要）, signed, signed_at, sha256, problem}` |
| GET | `/api/autopilot/digest?date=` | — | `{date, text}`（Markdown，过清洗） |
| POST | `/api/autopilot/answer` | `{ask, option, note?}` | `{ok, message}`：写一条 `answer` 进 inbox |
| POST | `/api/autopilot/veto` | `{decision, note?}` | `{ok, message}` |
| POST | `/api/autopilot/say` | `{key, text}` | `{ok, message}` |
| POST | `/api/autopilot/pause` | `{key 或 "all", on}` | `{ok, paused}`：建或删暂停文件 |
| POST | `/api/autopilot/sign` | `{key, confirm, sha256}` | `{ok, message}`：`confirm` 必须等于项目编号，`sha256` 是页面上显示的那一版 |
| POST | `/api/autopilot/wake` | `{key, reason?}` | `{ok}`：写一条 `wake` 进 inbox |

## 命令

```bash
python3 autopilot/engine.py status            # 每个项目在做什么、下一次叫醒、等你的事
python3 autopilot/engine.py doctor            # 自检：配置、授权书、迁移打没打、claude 找不找得到
python3 autopilot/engine.py run               # 前台常驻（后台服务用的就是它）
python3 autopilot/engine.py once              # 只走一拍，测试用
python3 autopilot/engine.py install           # 装成登录后自动运行的后台服务 com.autoagent.autopilot
python3 autopilot/engine.py uninstall
python3 autopilot/engine.py wake <key> [原因]  # 现在就叫醒一轮
python3 autopilot/engine.py answer <问题编号> <选项>   # 回答红线问题（终端里由你本人运行）
python3 autopilot/engine.py veto <决定编号> [说明]     # 否决一条 AI 自定的决定（同上）
python3 autopilot/engine.py say <key> <一句话>         # 给主管留话（同上）
python3 autopilot/engine.py digest [日期]              # 看某天的摘要
python3 autopilot/charter.py check [key]      # 校验授权书
python3 autopilot/charter.py sign <key>       # 签字（终端里由你本人运行）
```

## 故障表

每一行都要是今天成立的；不成立的就是待办。

| 出了什么事 | 引擎怎么办 |
|---|---|
| 默认模型宿主额度或保留线触发 | 暂停，按可信窗口重置时间续接宿主会话；不自动转到其他供应商或付费 API |
| 共享五小时/全模型周额度耗尽，或额度类型不明 | 不先试备用，直接暂停自动调用并保留会话；共享窗口恢复后仍尊重模型周额度冷却 |
| 一轮超时 | 停掉整个进程组，续上同一段会话重试，最多 `max_retries` 次；再不行标 `failing`，通知你一次 |
| 一轮结束没写回执 | 续上会话只要回执；还没有就 30 分钟后叫醒一轮核对 |
| 主管没排下一次叫醒 | 按 `idle_wake_hours` 兜底叫醒 |
| 实验有运行失败、worker 全退 | `runs.trouble` 叫醒主管诊断：环境原因就续租补跑，代码原因就修了整组重跑，都记进「AI 自定」 |
| 实验全部跑完 | 引擎自己拉账本、跑审计（不调模型），把结果交给主管接着画图、核对、写论文 |
| 代批审查没过 | 审查意见交回主管改，重审；同一个关卡 3 轮没过，主管决定放弃这条或换做法，触到红线才问你 |
| 你在待办里答了红线问题 | 写进 inbox，下一拍叫醒主管，由它记进项目 docs 并照做 |
| 授权书签后被改 | 这个项目停下，通知你重新签 |
| 命令被权限挡住 | 主管写进回执的 `denied`，接着做别的；摘要里汇总，由你决定要不要放宽权限档 |
| 今天的轮次用完 | 排到明天，摘要里写一句。不通知 |
| 引擎自己挂了 | launchd 拉起来；启动时把上次没跑完的轮次标成被打断，续上会话核对后接着做 |
| 中台每晚检查发现引擎心跳超过 15 分钟没更新 | 通知你 |

## 控制自动化消耗

`policy.json` 的 `limits` 控制一次工作有多长，不改实验协议、批准权限或正式审查判据：

| 配置 | 默认 | 行为 |
|---|---:|---|
| `max_parallel_turns` | 1 | 引擎一次只跑一个主管或审查车道 |
| `director_max_turns` / `review_max_turns` / `receipt_max_turns` | 40 / 30 / 8 | CLI 顶层模型轮次上限；部分工作不能当成完成或通过 |
| `max_turns_cooldown_min` | 30 | 单轮达到边界后保留会话、冷却再续，不立即循环 |
| `subagent_max_parallel` / `subagent_max_depth` | 1 / 1 | 只限制自动化子进程的子任务并发和嵌套层数 |
| `usage_pause_threshold` | 0.8 | 已观察五小时窗口用到80%，自然结束后暂停新自动调用至重置 |
| `budget_usd_per_turn` / `review_budget_usd_per_turn` | null / null | 仍不设美元硬上限；若后来配置，主管和独立审查都传给 CLI |
| `transient_retry_backoff_min` | 5 | 网络、服务暂不可用等错误退避，不当成模型额度耗尽 |
| `gate_retry_cooldown_min` | 30 | 关卡累计超过原三轮后的新材料重试先冷却；相同材料不反复重审，累计次数不清零 |

保留线依据 CLI 的账户窗口事件，同一窗口跨子任务/跨轮只取使用率最高值，不把缓存 token 总数换算成订阅额度。正在进行的请求、子任务以及用户另开的会话仍可能使使用率越过80%；该线不是token硬预算。中台读取引擎的共享暂停，小镇手动聊天不强制受保留线限制。

自定义只读审查 Agent 仍配 `maxTurns: 30` 和原缓存设置；停止时可以续上宿主中的部分结果。Codex 的实际缓存策略不等同于 Claude 的一小时缓存，尚未证明真实省额度效果。原生参数依据 [Claude Code 子任务文档](https://code.claude.com/docs/en/sub-agents#frontmatter-reference)。一小时缓存首次写入较贵，目的是减少本次审计发现的长检查中缓存过期重建；使用额外付费额度时 CLI 可能忽略它。

预审进度用 `python3 autopilot/review_progress.py --help` 查看。主管保存材料哈希、检查项、发现和子 Agent ID；材料变化后旧进度明确标陈旧，不能记成已查。只读审查子任务不增加写权限，由主管代存。检查点只恢复工作，不是批准记录，正式代批仍须完整独立审查和确定性检查。
