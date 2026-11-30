# portfolio：多项目登记与只读巡检（可选）

本目录用于把多个外部研究项目和算力机器接入天空之城（`town/`）。没有 `registry.json` 时，天空之城仅显示老城与悬浮岛，不影响驾驶引擎核心功能；需要多项目视图时，可参考 `registry.example.json` 和 `hosts.example.json` 创建自己的配置（已加入 `.gitignore`，不会提交到仓库）。

几条原则：

- **不另记一份账。** 能从已有来源读的（overview.html 的待拍板事项、STATUS.md、论文构建产物、比赛/工程项目的 notes.json、Lean 工程、中台数据库）由采集器直接读；登记表只放不常变的结构和别处读不到的东西。
- **登记表只描述，不授权。** 中台能做什么只由 `hub/rules.json` 和已批准的协议决定；采集器能读什么、小镇能实时轮询哪台机器只由 `probe.json` 决定。登记表写错只会画错。
- **每个数都带来源和"截至"时间。** 来源优先级：实时（ssh）> 实测（采集器）> 摘要（status.json）> 登记（registry.json）。有实测就以实测为准。
- **证据级别只看文件和时间戳判定**，模型不能手动升级。

## 文件

| 文件 | 内容 | 谁来写 |
|---|---|---|
| `registry.json` | 项目、主线、九列工位、产出、截止、关卡判据、待拍板、负结果、关联、对话房间 | 会话起草，你过目（改动看 diff） |
| `hosts.json` | 机器、名义分卡、进程归属规则、禁区（只用来显示） | 同上 |
| `probe.json` | 采集器能读的本机目录、能看修改时间的目录、禁读名字、远程项（全部关着） | **第 1 阶段起冻结（H7），只能收紧** |
| `automations.json` | 每个会自己动的东西：在哪、谁管、何时跑、写什么、碰哪些主机、怎么确认活着、怎么停 | 会话起草；桌面版任务的运行时间由采集器实测 |
| `projects/<key>/status.json` | 每条主线的现状摘要，每个数带 `source` 和证据级别 | 第 0 阶段按档案初填；第 2 阶段起每周复盘提建议，你确认 |
| `projects/<key>/evidence.jsonl` | 结论登记，一条一行，按证据四色 | 同上 |
| `bin/collect.py` | 采集器 | **第 1 阶段起冻结** |
| `bin/notify_pending.py` | 把新告警交给中台推送 | **冻结** |
| `bin/paper_health.py` | 论文体检（不编译） | **冻结** |
| `bin/pflib.py` | 三个脚本共用的代码 | **冻结** |
| `tests/` | 测试 | 会话 |
| `state/` | 采集器的输出（已加进 .gitignore） | 只有 `bin/` 下的脚本写 |

每个项目用自定义 `key` 标识（例如 `demo`、`proj_a`），总体管理固定为 `hq`。时间：登记表里带时区，快照里是本机时间、不带时区（和小镇 SPEC 一致）。

## registry.json

顶层：`version`、`as_of`、`facts_as_of`、`vocab`（取值表）、`projects`、`hq`、`chat_rooms`。

每个项目（结构按设计 §3.3）：

- `key`、`name`、`short`、`chat_title`、`kind`（paper / mixed）、`plate`（nw / ne / sw / se）、`color`；
- `outputs.papers[]`：`id`、`title`、`venue`、`dir`（本地论文目录，论文体检读它）、`main`、`page_limit`、`lines`、`writer`、`dormant_until`；`outputs.competitions[]`；
- `deadlines[]`：`id`、`label`、`date`、`time`、`tz`（IANA 名；AoE 写成 `Etc/GMT+12` 并带 `tz_label`；`null` 表示只知道日期）、`kind`（submit / submit_option / freeze / gate / milestone / competition）、`certainty`（official / estimated / internal / conflict / proposed）、`alt`（两说时的另一个日期）、`source`；
- `lines[]`：每条主线
  - `track`：research / competition / theory，决定九列工位的名字（`vocab.stations`）；
  - `stations`：按名字写，没写的列就是 `none`；取值 none / planned / external / active / blocked / paused / done / verified / failed / closed。`external` 表示在 Auto-Agent 流程外做完的依据（简报、文献、项目自证的 Lean）；`verified` 只给过了 lean_gate、audit_runs 或 check_paper 的工位，现在一个都没有；
  - `state`：running / waiting_result / waiting_user / waiting_gpu / blocked / paused / dormant / lot（空地，未开始）/ idle（没人在推，也没卡住）/ done / closed；
  - `nodes`：四个人工节点的情况（missing / outside / pending / not_reached）；
  - `driver`：`{type: session | hub | clock | user | none, ref}`；`level_target`：L0–L3（现在的等级由小镇按 rules.json 算）；`hub_rules`；
  - `hosts`、`blockers[]`（`kind`：result / decision / gpu / engineering / relay / dependency / action / protocol；`ref` 指向待拍板编号或 `hq.actions`）、`gate`、`lean`（`dir` 和"会话自报"的说法；sorry 数由采集器实测）、`outputs`，以及画面要用的计数（`huts`、`seed_bank`、`bars`、`generations` 等）；
  - `negative: true` 和 `stone`：这条线的结论是负的（小镇标"负结论"，不标"完成"）；`unknown: [工位名…]`（加 `unknown_note`）：这些工位做没做待核实，工位先按 `planned` 写，不写 `external` 或 `done`；
- `gates[]`：关卡判据原文、是否先于结果写定（`set_before_results`：true / false / null 待核实；写 true 要有 `confirmed_by` 或 `source` 作出处）、谁确认的（`confirmed_by`、`confirm_note`）；判过的写 `status`（`passed_by_rule`：按预设规则判过，既有轨不在 Auto-Agent 账本里，不画绿勾）、`verdict`、`verdict_at`、`verdict_source`；
- `decisions`：`source`（overview.html 和项目键，`answer_in` 是在哪个会话回答）、`extra`（overview 里没有的待拍板事项）、`notes`（按编号补充说明，例如"你 11-03 已按推荐定了 D16，但 overview 还没更新"）、`decided_elsewhere`（按编号写明已经在哪定了，例如 D16 → HQ-D4：小镇照样列出，但不算进"等你定"，标"可能已经不用你定"）；
- `negatives[]`（碑林；和 evidence.jsonl 里同一条结论的写上 `claim_id`，小镇按它去重、用 evidence 里的级别；evidence 里每条负结论都要在这里列到）、`artifacts[]`（本地页面和线上 artifact；线上的一律 `show_link: false`，不存编号也不存链接）、`automations`（指向 automations.json 的编号）、`sources[]`（采集器看的来源：status / doc / doc_asof / page / dashboard / paper / dir / notes_json / notes_dir）、`house_rules`、`user_keeps`、`stop_loss`（§5.3 的止损线，都是建议值）。

`hq`：`decisions`（还开着的跨项目拍板；"到了对应阶段再定"的写 `when`）、`decided`（已定条目及依据）、`actions`（要你本人去做的事）、`links`（电线以外的管道、关系线、传送带）、`sources`。

`chat_rooms`：小镇对话亭用的房间，`cwd` 只能是你放项目的根目录（环境变量 `AUTOAGENT_PROJECTS_ROOT`，默认 `~/projects/`）下或框架自己的目录。

## status.json 和 evidence.jsonl

`status.json`：`key`、`as_of`（写的时间）、`facts_as_of`（依据的档案截至什么时候）、`headline`、`lines.<主线>.{state, headline, since, waiting_on, numbers[], next}`、`sources_seen`（写的时候看到的 STATUS 是哪一版）。`numbers[]` 每项都有 `source`；研究结果带 `class`（E-A/E-R/E-X/E-U），计数类带 `kind`。采集器发现 STATUS 比 `sources_seen` 新时，在快照里标 `status_json.outdated`。

`evidence.jsonl` 一行一条：`claim_id`、`line`、`text`、`values`、`class`、`kind`（result / lean / external）、`criteria_ref`、`preregistered`、`provisional`、`recomputed`、`single_seed`、`motivation_only`、`negative`、`scope`、`sources[]`。既有轨（主线 `evidence: legacy`）的结论一律 `preregistered: false`，哪怕判据先于结果写了（那是 E-R 的事，不是预注册）；只有真走了 Auto-Agent 协议的（`origin: oldtown:<协议>`）才写 true（§4.3）。

证据四色（§5.2）和这里的写法：

| 级别 | 条件 | 这里怎么处理 |
|---|---|---|
| E-A 审计 | audit.md 通过，且协议哈希和批准记录一致 | 必须带 `verify`；**采集器每轮重新核对**，核不上就降为 E-X（有审计文件）或 E-U，并报红色告警 |
| E-R 判据先行 | 有判据原文和"先于结果"的凭据，导入时由你确认一次 | 带 `criteria_ref`；`import_confirmed` 现在都是 false，快照里计入 `pending_confirm`，小镇应标"待你确认"，不能画成通过 |
| E-X 既有 | 能追到结果文件，但没有先行的判据 | 项目自证的 Lean 也记 E-X（粉笔白砖）；单种子、只算动机的都在这一级或更低 |
| E-U 未核 | 只有口述、手抄或作者自报 | 外部论文的数字、你口头转述的线上战绩 |

只有通过 `tools/audit_runs.py` 且协议哈希与 `experiments/approved_protocols.json` 一致的结论才能记为 `E-A`；若预注册的反对条件成立，应照实标为负结果。

## 采集器

```
python3 -I portfolio/bin/collect.py            # 在 Auto-Agent 根目录，手动跑一次
```

- **只读白名单。** 每次读文件、看修改时间、开数据库都经过 `pflib.Guard`：必须在 `probe.json` 的 `local_roots` 里，或者是 `auto_agent_reads`、`portfolio_reads` 列的文件，或者在 `portfolio/state/` 里；`local_mtime_only` 下只看修改时间、不打开文件。路径里任何一段含 `deny_names`（secret、token、webhook、.ssh、.env、credential 等）的一律跳过；符号链接按真实位置判断。桌面版定时任务只取 `id`、`displayName`、`cronExpression`、`enabled`、`lastRunAt` 五个字段，不读 SKILL.md。中台数据库用 SQLite 只读模式。
- **只写 `portfolio/state/`。** 写入一律先写临时文件再改名。没有任何网络和 ssh 代码，`remote` 和 `town_state` 都关着。
- **输出前清洗** IP、“用户名@主机”、webhook、Claude 网页链接和常见密钥写法（`pflib.sanitize`）。
- **文件写坏时沿用上一份**：登记表、各项目 status.json、automations.json 每次读到合法的就存一份到 `state/lastgood/`；坏了就用那份，并在快照里标 `from_lastgood`。overview.html 解析失败、notes.json 坏了、中台数据库读不了，都沿用上一份快照里的值并标 `stale: true`。
- 一轮约 0.1–0.2 秒。

### state/ 里有什么

| 文件 | 内容 |
|---|---|
| `snapshot.json` | 现状快照，小镇服务器读它（字段见下） |
| `events/alerts.json` | 告警，`{"version": 1, "events": [...]}`，**追加式，条目写入后不再改**；超过 300 条时旧的挪到 `history/alerts-archive.jsonl` |
| `events/alert_index.json` | 去重索引：同一异常只告警一次，消失 24 小时后再出现才重新告警 |
| `events/notified.json` | `notify_pending.py` 记的已推送编号 |
| `paper_health.json` | 论文体检的结果 |
| `history/` | 每天一份快照和体检结果，保留 45 天 |
| `lastgood/` | 登记表、automations.json、各项目 status.json 最后一份合法的副本 |
| `seen.json` | 每件待拍板事项第一次被看到的时间（第一次运行只记下现状，不报"新增"） |

### snapshot.json

```
version, snapshot_at, tz, collector{version, phase, duration_ms, baseline_run, errors[]}, registry{ok, from_lastgood, error, sha256, as_of}
projects.<key>:
  decisions{source, pending, pending_overview, pending_extra, done_like, resolved, parsed_at, stale, error,
            items[{id, title, head, done_like, answer_in, first_seen, wait_days_min, note}], extra[{id, title, answer_in, since, wait_days, recurring, note}]}
  status_docs[{label, path, mtime, age_h, stale, last_record_at, last_record_title, records}]
  status_json{ok, from_lastgood, error, as_of, facts_as_of, headline, lines{<主线>: state}, newer_sources[], outdated}
  papers[{id, ok, errors, built, pages_total, pages_main, pages_main_note, appendix_from, page_limit, over_limit, pending_lines,
          bib_total, bib_verify, bib_verify_mentions, undefined_refs, undefined_cites, built_at, latest_source_at, sources_newer_than_build, source:"实测"}]
  lean[{line, dir, files, sorry, admit, latest_at, claimed, gate_passed}]
  competition{ok, stale, competition{prelim_deadline, finals_start, finals_deadline, results, registered, submissions_used, submissions_max, submission_window}, submissions_left, last_log}   （比赛类项目可选）
  dashboards[{label, path, mtime, age_h, stale}]
  activity{last_activity_at, stale_hours, marks[{label, at}]}
  evidence{totals{E-A,E-R,E-X,E-U}, by_line{<主线>: {...}}, pending_confirm, negatives, verified[], downgraded[]}
  line_states{<主线>: state}, health_hint, health_icons[]
hq{decisions[], actions[], docs[{label, path, mtime, declared_asof, age_h, stale}]}
hub{ok, stale, tasks{状态: 数}, running[], last_failed, limit_hits[{task_id, rule, at}], schedules{名字: last_slot}}
local{disk_free_gb, disk_total_gb, disk_unit, claude_limit_hit_at, claude_limit_task}
automations{ok, error, items[{id, name, owner, project, managed, status, where, place, schedule, cron, source, enabled, last_run, last_status, last_task, next_run, alive}]}
  （中台规则的 last_run / last_status 取任务表里这条规则最近一次任务，跳过、失败照实写，没有任务是 never；
   kv 表的 schedule:<名字> 只是计划时刻，不算运行过。status 为 planned / stopped 这类的不给 next_run、不判 alive）
stale_docs[], status_outdated[], alerts{file, new[], open[]}, totals{decisions_pending, decisions_pending_overview, stale_projects, evidence{}}, changes[]
```

- `decisions.pending_overview` 按设计 §3.1 的规则数：以"已定"开头的算已定。以"已做完"开头的不算已定，但标了 `done_like`（可能已经不用你定了，待核实）。
- `health_hint` 是按 §2.5 优先级的参考值（等你 > 等卡 > 停摆 > 工程卡住 > 你暂停 > 等结果 > 在跑），小镇服务器可以自己算。
- `wait_days_min` 从采集器第一次看到这件事算起，是下限。
- `changes` 给小镇放一次性特效：`decision-raised`、`decision-lowered`、`project-update`、`paper-rebuilt`。第一次运行为空。
- 磁盘单位是 GiB，和 `df -h` 一致。

## 告警和推送

采集器这一轮发现的异常会写成告警（同一异常只一条）：

| 键 | 级别 | 什么时候 |
|---|---|---|
| `stale_activity:<项目>` | 黄 | 还有在推的主线，但 48 小时没有任何来源更新；正文带上"在等什么" |
| `decision_new:<项目>:<编号>` | 拍板 | overview.html 里出现新的待拍板事项（第一次运行不报） |
| `evidence_downgrade:<结论>` | 红 | E-A 核对不上 |
| `lean_sorry:<主线>` | 黄 | 项目自称没有 sorry 的 Lean 工程里出现 sorry 或 admit |
| `automation_stale:<编号>` | 黄 | 登记为管理中的桌面版定时任务超过 1.5 个周期没跑 |
| `source_error:<文件>` | 黄 | overview.html 解析失败、notes.json 坏了等，正在沿用上一份 |
| `disk_low` | 红 / 黄 | 本机磁盘小于 10 / 20 GiB |

文档过期（例如项目 STATUS 或页面头部的“截至”日期过旧）只写进快照的 `stale_docs`，不推送。

推送走中台，按设计 §4.5 第 1 阶段：中台盯 `portfolio/state/events/alerts.json`，有新条目就跑 `python3 -I portfolio/bin/notify_pending.py`。脚本把没推过的告警每条打印一行 `[失败] 级别｜正文` 并以 1 退出（中台据此推到飞书、macOS 和收件箱），一次最多 5 行；没有新告警以 0 退出。每条只推一次；超过 24 小时还没推的旧告警只记下不推。打上 H8 后加 `--prefix 通知`。规则补丁（§4.5 第 1 阶段的 1 个 watch 加 2 条零花费规则）由你审过后应用，这里不改中台。

注意：中台的 `scan_watches` 读这个文件时，如果它不是合法 JSON，整轮 tick 都会出错。所以只有采集器写它，而且一律原子写入；不要手改。

## 论文体检

```
python3 -I portfolio/bin/paper_health.py --all
```

只读登记表里每篇论文目录下已有的东西：顺着 `\input` 找到的源文件、bib、`main.log`、`main.aux`。数 `\pending`（不算注释和定义宏的行）、VERIFY（紧挨在条目上方的注释里写着 VERIFY 的条目数；`bib_verify_mentions` 是含 VERIFY 的注释行总数）、bib 条目，读总页数和正文最后一节的起始页，标出"源文件比构建产物新"。**不编译。** 页数超限、还没构建只写进结果，不算失败；只有读不了文件（目录不存在、不在白名单、`\input` 的文件缺了）才打印 `[失败]` 并以 1 退出。

## 测试

```
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s portfolio/tests -t portfolio/tests
```

覆盖：白名单之外不读（含逃出白名单的符号链接，用打开文件的记录验证）、名字含 secret/token/webhook 的文件跳过、清洗、坏 JSON 沿用上一份、告警只推一次（异常持续时不重复、条目不改、过期不推、超过 5 条合并）、论文体检只在读不了文件时失败、E-A 核不上就降级、只写 `portfolio/state/`。

## 冻结

`probe.json` 和 `bin/` 默认冻结，只能由用户本人修改。本目录脚本不包含 ssh 或网络代码，仅在白名单内做本机只读采集。
