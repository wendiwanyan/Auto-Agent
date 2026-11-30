# 协议 runner 模板

每个要在服务器上跑的协议，各复制一份到 `experiments/<协议编号>/runner/` 并冻结。它取代协议代码目录里那种"什么都能跑"的 `code/remote.sh`。

**v2 之后谁来建：** 有授权书的项目，主管把配置写成 `experiments/<协议编号>/runner.proposed.json`，引擎从这里原样复制两个脚本、配置过 `worker.py` 的校验、`remote_root` 在授权书给的工作目录下才写进去（`autopilot/delegate.py` 的 `setup_runner`）；起作业、续租由主管用下面的固定动作做，不再发卡片。没有授权书的项目还是照第三到第六节，由你复制、你回卡片。下文写"中台的起作业任务""新卡片"的地方，在引擎驾驶的项目里读成"项目主管这一轮""新租约"。

前提：已经打上 `h1`（按对象分流）、`h2`（收回旧权限）、`h3`（起完就退出）、`h4`（每晚拉账本）、`h7`（冻结 `experiments/*/runner/**`）。

## 文件

| 文件 | 用途 | 复制吗 |
|---|---|---|
| `remote.sh` | 本机这一侧，只有固定动作，见下表 | 复制 |
| `worker.py` | 本机和服务器共用，只用标准库。本机用它读配置、做本机检查；sync 之后服务器上也有一份，由 `remote.sh` 经 ssh 调用 | 复制 |
| `runner.example.json` | 复制成 `runner.json` 再填 | 复制并改名 |
| `rules-snippet.json` | 这个协议的两条规则和一份 access，照着写成 `hub/patches/` 下的补丁 | 不复制 |
| `README.md` | 本说明 | 不复制 |

## 固定动作

| 动作 | 谁用 | 做什么 |
|---|---|---|
| `sync` | 中台的起作业任务 | 把 `code/`、`runner/`、协议、批准记录和 `tools/runlog.py` 同步到服务器，核对两边的 sha256。服务器上还有本协议的 worker 在跑、代码又不一致时，拒绝同步代码；只有协议和批准记录变了（你重新批准了协议）时照样同步，在跑的 worker 认领下一个运行前会发现并停下。协议改了但没重新批准时一律不同步 |
| `preflight` | 中台的起作业任务 | 只读检查：本机这边（协议已批准且没改动、有 host 段、驾驶员是 hub、没有 `portfolio/STOP_ALL`）、两边一致，再到服务器上做全部准入检查 |
| `start <作业名> <凭据>` | 中台的起作业任务 | 准入全部通过后，登记或续上租约，在服务器后台起一个 worker，马上返回。作业名不能重复用；凭据写中台的任务号，例如 `task-12` |
| `status` | 中台的起作业任务、你 | 只读：租约、worker、进度、让路状态，打印 JSON。说明文字里的服务器路径和 IP 换成 `<路径>`、`<IP>` |
| `fetch` | 检查规则（每晚 01:30、收尾） | 先在服务器上给账本拍快照（账本的共享锁下复制，不会拉到写了一半的行），再把快照、结果、日志和 `control/` 拉回本机（服务器上的 STOP 和锁文件不拉，停没停以 `status.json` 为准）。本机已有的账本必须原样是快照的开头，否则不覆盖、报 `[失败]`。不删除本机任何文件 |
| `halt` / `unhalt` | 只给你用，不在任何 access 里 | 在服务器上放上 / 拿掉本协议的 STOP。放上以后 worker 跑完当前这个运行就退出，正在跑的不杀 |

参数只收 `^[A-Za-z0-9_.-]{1,64}$`，另外不能以 `.` 或 `-` 开头；`start` 只收这两个参数，多一个少一个都拒绝，其他动作不收参数。拼进远程命令的每个值都再用 `printf %q` 转义。没有"运行任意脚本"的动作；设置只来自 `runner.json` 和协议的 host 段，不读环境变量来改设置。

runner 不核对是谁在调用它。中台的模型任务只能用 access 里放行的几个动作；交互会话里要是有人运行 `start`，Claude Code 会先问你。

## 一、协议里写 host 段

host 段写在 `protocol.json` 里，随协议一起批准、冻结。runner 只用这里写明的机器、卡、显存上限和并行数；没有 host 段时一律不起作业，连 sync 都不做。

```json
"host": {"alias": "gpu1", "device": "cuda", "gpus": [0], "gpu_mem_gb": 3.5, "max_parallel": 3,
         "yield_to": ["other_train"]}
```

| 字段 | 含义 |
|---|---|
| `alias` | ssh 别名，要和 `runner.json` 的 `host` 一样 |
| `device` | `cuda` 或 `cpu` |
| `gpus` | 能用哪几张卡；按顺序选第一张满足准入的 |
| `gpu_mem_gb` | 每个进程的显存上限，传给运行的 `GPU_MEM_GB` 环境变量 |
| `max_parallel` | 同一份租约下最多几个 worker |
| `yield_to` | 让路名单：命令行里带这些关键字的进程在时，不起作业、不认领新运行（和 `runner.json` 的合并） |
| `gpu_headroom_gb`、`others_max_gb`、`host_mem_min_gb` | 可选，只能比默认的更严：起作业后这张卡至少还空 6 GiB、卡上别人的占用不超过 12 GiB、主机可用内存不少于 16 GiB |

现在的 `experiment-design` skill 还不会写 host 段，要另外补（见 `hub/patches/README.md` 的"后续"）。

## 二、代码的入口

worker 每次认领一个（实验、组、种子），在 `code/` 目录下运行：

```bash
<python> code/<entry> --experiment <实验> --arm <组> --seed <种子>
```

入口脚本要做的：

- 一次只跑这一个运行，用 `tools/runlog.py` 的 `Run(..., kind="final")` 记账。不要在代码里自己循环跑全部运行。
- 显存上限从环境变量 `GPU_MEM_GB` 读，启动前空闲不够就退出。worker 只在认领前查空闲显存，守不住运行中的用量。
- 结果写到协议目录下 `runner.json` 的 `outputs` 列出的目录里，例如 `../episodes/`；不要往 `code/` 里写东西（会改变代码哈希）。
- 自己控制单个运行的时长。worker 不杀任何进程，包括卡住的运行。
- 建议再收一个可选参数 `--kind explore`（默认 `final`），交接前的冒烟测试用它，记为探索、不计入结果。worker 自己从不传这个参数。

worker 给每个运行设好这些环境变量：`CUDA_VISIBLE_DEVICES`、`GPU_MEM_GB`、`RUNLOG_LEDGER`、`HUB_LEASE_ID`、`HUB_JOB`，缓存和临时目录（`TMPDIR`、`XDG_CACHE_HOME`、`XDG_CONFIG_HOME`、`MPLCONFIGDIR`）都放在服务器上本协议的 `cache/` 下，再加上 `runner.json` 的 `env`；ssh 会话带进来的 `SSH_CONNECTION` 这类变量去掉。运行用 `nice -n 19`；服务器上有 `ionice` 时再加 `ionice -c 3`。

哪些运行算做完了，由账本决定：当前批准的协议、当前这版代码（代码哈希用 `runlog.py` 自己的算法算）下已经成功的正式运行不再跑。代码一改，全部运行按新代码重跑，和"修了 bug 就整组重跑"的规矩一致。认领记录按（租约、代码版本）分开，同一份租约、同一版代码里，一个运行只会被一个 worker 认领一次；认领过又失败的运行，要等下一份租约（新卡片）才会重跑。

## 三、复制模板（你本人来做）

打上 `h7` 以后，Agent 不能在 `experiments/*/runner/` 下新建或修改文件，所以这一步只能由你来做。在 `hub/patches/onboarding.json` 里写一条流程的话，小镇待办的「接入流程」里点一下就行（配置放 `hub/patches/<协议编号>-runner.json`，先过校验再写），不用下面的命令：

```bash
cd <Auto-Agent 的根目录>
mkdir -p experiments/<协议编号>/runner
cp hub/patches/runner-template/remote.sh hub/patches/runner-template/worker.py experiments/<协议编号>/runner/
cp hub/patches/runner-template/runner.example.json experiments/<协议编号>/runner/runner.json
```

只复制这三个文件。然后编辑 `runner.json`：

| 字段 | 填什么 |
|---|---|
| `protocol` | 协议编号，和目录名一样 |
| `driver` | `hub` 表示这条线交给中台；`session` 或 `user` 时 runner 拒绝起作业（单一驾驶员） |
| `active` | `true` 时，每晚 01:30 的规则会拉它的账本；跑完以后改成 `false` |
| `host` | ssh 别名，和协议 host 段的 `alias` 一样 |
| `remote_root` | 服务器上 `<工作区>/hub/<协议编号>` 的绝对路径。runner 只写这个目录；全服务器的急停文件放在它的上一级：`<工作区>/hub/STOP_ALL` |
| `python` | 服务器上已有环境的 python 绝对路径（3.8 及以上）。runner 不装任何包 |
| `entry` | `code/` 下的入口脚本名 |
| `ledger` | `runs-<机器名>.jsonl` |
| `outputs` | 结果目录名的列表，fetch 会拉回 |
| `lease_hours` | 每张卡片批准的租约时长，最长 72 小时 |
| `yield_to` | 让路名单，例如 `["other_train"]` |
| `stop_files` | 项目自己的停止开关，服务器上的绝对路径，例如 ACL 的 `queue/STOP`；任何一个存在就不起作业、不认领新运行 |
| `env` | 运行时额外的环境变量 |
| `wrapper` | 运行命令的前缀。例如 target 上的 SAPIEN 进程要套 `gpu_ns_exec.sh`；内存上限用 `systemd-run --user` 还是 `prlimit` 待核实，核实以后也写在这里 |

## 四、这个协议的规则补丁

照 `rules-snippet.json` 把 `<协议编号>` 换掉，写成 `hub/patches/<协议编号>-rules.patch`，由你应用：

- "起作业"：`protocol.approved` 加 `subjects`，approval 是 ask，时限 90 分钟，access 只放行 `sync`、`preflight`、`start *`、`status` 和这个协议的审计。这条规则要排在通用的"协议批准后跑实验"前面，第一条匹配的规则生效。
- "收尾"：`portfolio` 的 `runs.done` 事件触发，只做 fetch 和审计，不调用模型。
- access 默认不给改 `code/` 的权限：按交接清单，代码在交给中台之前已经写好、干跑过。设计文档 §4.5 的 D16 例子里有 `Edit(experiments/<协议编号>/code/**)`；加上它，中台的任务就能在服务器上跑自己刚写的代码，要不要加由你定。

## 五、交接清单（设计文档 §4.2）

一条线升到 L3 之前，五项都要打勾：

1. 协议已批准，协议里有 host 段。
2. 这个协议的规则补丁已应用，runner 已复制、填好，`h7` 已打（runner 已冻结）。
3. 你本人告诉原来的会话"这条线交给小镇了，你别再起作业"。中台不替你说这句话；接入流程里你点"记下交接"，或者把这句话打进那段会话、回车你按。
4. 干跑通过：`sync` 后 `preflight` 全部 `[通过]`；冒烟测试由你或交互会话在服务器上手动跑一次入口脚本（带 `--kind explore`），不经 worker，不计入结果。
5. 急停实测过：`touch portfolio/STOP_ALL` 以后 `start` 确实起不来；`halt` 以后 worker 确实不再认领新运行。

## 六、运行中

- 起作业：协议批准以后，中台推卡片；你回复同意（小镇待办里点，或者终端），模型任务依次运行 `sync`、`preflight`、连续 `start`（一张卡一个 worker，每个 worker 按显存上限预留，准入检查的显卡一项不过了就停）、`status`，写报告退出。
- 续租：租约到期后 worker 跑完当前运行就停。要接着跑，重发一次事件，中台会再推一张卡片：`python3 hub/hub.py emit experiment protocol.approved <协议编号> --summary 续租`。
- 看护：每晚 01:30 拉账本，02:00 审计。拉账本的输出里会写进度；全部跑完时它会打印收尾命令 `python3 hub/hub.py emit portfolio runs.done <协议编号>`，由你发（以后巡检能识别"全部跑完"了再改成自动发）。
- 重新批准协议：照常 `sync`，在跑的 worker 认领下一个运行前发现协议版本变了就停；旧版协议下的运行审计时单列，不计入结果。之后要一张新卡片重新起作业。
- 急停（从轻到重）：
  - `touch portfolio/STOP_ALL`：本机所有 runner 都不再起新作业，正在跑的不动；
  - `bash experiments/<协议编号>/runner/remote.sh halt`：worker 跑完当前这个运行后退出，`unhalt` 拿掉；
  - 服务器上的 `<工作区>/hub/STOP_ALL`：这台服务器上本框架的所有 worker 都不再认领；
  - 机器重启：租约自动作废，不会自动重起。

### 准入（`preflight` 和 `start` 在服务器上查，全部满足才起）

1. 协议已批准，文件和批准时一致，有 host 段；`runner.json` 的位置和 `remote_root` 一致；驾驶员是 hub。
2. 没有本协议的 STOP、服务器上的 STOP_ALL，也没有 `stop_files` 里的任何文件。
3. 机器开机至少 10 分钟。
4. 没有让路名单里的进程。只数个数，不记录别人的命令行。
5. 主机可用内存不少于 16 GiB。
6. 有一张 host 段写明的卡满足：空闲显存不少于上限加 6 GiB，卡上别人的占用不超过 12 GiB。
7. 同一份租约下在跑的 worker 不到 `max_parallel` 个；租约失效时，上一份租约的 worker 要全部退出。
8. 账本的哈希链完好，并且当前代码下还有没跑完的运行。

### worker 每次认领新运行前

查租约（到期、换过、协议重新批准过、机器重启过都算失效）、三种停止开关、让路名单、主机内存和这张卡的显存。任何一项不满足，worker 就在当前运行结束后退出，原因写进 `control/workers/<作业名>.json`，`status` 能看到。worker 不给任何进程发信号：查活只读 `/proc`，`os.kill(pid, 0)` 只是探测。

### 服务器上的目录

```
<工作区>/hub/STOP_ALL                      （可选）全服务器急停
<工作区>/hub/<协议编号>/                    remote_root：runner 只写这里
  tools/runlog.py
  experiments/approved_protocols.json
  experiments/<协议编号>/
    protocol.json  code/  runner/          sync 来的，两边哈希一致
    runs-<机器名>.jsonl                     账本，由运行用 Run 追加
    <outputs>/  logs/  cache/
    control/lease.json  STOP  claims/  workers/  ledger-snapshot.jsonl
```

## 验证过什么

在本机用假的 ssh（只认别名 `fakehost`，在本机执行"远程"命令）、假的 `/proc` 和假的 `nvidia-smi` 做了端到端测试，101 项全过（测试脚本原来在本机临时目录，11-03 归档到了 `hub/patches/verification-v2/tests/test_runner_e2e.py`；里面还写着原来的临时路径，重跑前要先改）。覆盖：

- 参数注入（`;`、`$(...)`、反引号、换行、`..`、`-rf`、超长、多一个少一个参数）全部以退出码 2 拒绝，服务器上什么都没写；
- `runner.json` 写错（路径带 `..`、host 以 `-` 开头、相对路径的 python 或停止文件、小写环境变量名、租约 1000 小时、输出目录叫 `code`）在连 ssh 之前就被拒绝；
- 没有 host 段的协议：preflight 和 sync 都被拒绝；
- 同步和哈希核对；worker 在跑、代码又不一致时拒绝同步；改过但没重新批准的协议不同步；重新批准后只同步协议，在跑的 worker 跑完当前运行就停；
- 本机 STOP_ALL、服务器 STOP_ALL、项目停止文件、让路进程、显存不够、别人占用超过 12 GiB、刚重启、主机内存不够、驾驶员不是 hub，每一项都会拦下准入；让路的检查结果里不出现别人的命令行；
- 两个 worker 并行时第三个被拒绝，每个运行恰好跑一次；运行拿到了 host 段的卡和显存上限，没有继承 `SSH_CONNECTION`；
- 改代码以后按新代码重跑；重新批准协议后，旧版协议下的运行在审计里单列；
- halt、让路进程出现、项目停止文件出现、租约到期、协议重新批准、机器重启时，worker 都在当前运行结束后停下；
- fetch 拉回的账本和服务器上逐字节一致，本机审计通过；本机账本对不上时 fetch 拒绝覆盖；服务器上的 STOP 和锁文件不拉回；
- `status` 的输出里没有服务器路径、python 路径和 IP；
- 每晚拉账本的脚本：进行中的拉了、不进行的跳过、全部跑完时打印收尾命令；ssh 失败时每个协议只推一行 `[失败]`；`runner.json` 坏了算失败；卡住的拉取到时限就停下，不留下进程。

没有验证过：

- 没有连过任何真实服务器。
- 服务器上 `python` 的版本待核实：`worker.py` 按 Python 3.8 及以上写，在本机用 3.9 和 3.13 编译过，并按 3.8 的语法检查过。
- 本机的 openrsync 和服务器上的 rsync 配合，沿用旧 `remote.sh` 的用法，没有单独测；测试里两端都是本机的 openrsync。
- 远端登录 shell 如果在非交互模式下也往标准输出打印东西（比如 `.bashrc` 里的 echo），`status` 的 JSON 和哈希比对会被打乱：哈希对不上时 runner 只会拒绝，不会误判为一致。
