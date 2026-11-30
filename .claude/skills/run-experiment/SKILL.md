---
name: run-experiment
description: 按已批准的实验协议写实验代码、起作业、处理失败和补跑，用 tools/runlog.py 记下每一次运行（包括失败的），最后通过 tools/audit_runs.py 审计。协议已登记在 experiments/approved_protocols.json、需要跑正式实验、补跑或调参时使用。
---

# 跑实验

目标：严格按批准的协议把实验跑完，每次运行都留下记录，最后通过审计。

## 前提

- 协议已登记在 `experiments/approved_protocols.json`。没有登记时，只能做 `kind="explore"` 的探索运行。
- Python 环境用 `.venv/bin/python`，已装 numpy、scipy、sympy、matplotlib、hypothesis。本机没装 PyTorch，要在本机装之前先问用户；服务器上用授权书或 runner 配置写明的现成环境，不往别人共用的环境里装包。

## 步骤

1. **写代码。** 实验代码放在 `experiments/<协议编号>/code/`。组的参数和种子都从协议里读，不要在代码里另写一套。样例：`experiments/demo-gd-rate/code/run_gd_rate.py`。
2. **每次运行都用 `Run` 记账。** 正式运行和调参运行都必须包在 `with Run(...)` 里：

   ```python
   import sys
   from pathlib import Path
   sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
   from runlog import Run

   with Run(PROTOCOL, experiment_id, arm_name, seed, kind="final", config=config) as run:
       run.metrics["accuracy"] = evaluate()
   ```

   `Run` 会拒绝协议外的实验、组和种子。运行抛出异常时自动记为失败，异常照常抛出。
3. **固定随机性。** 用运行的种子设置所有随机数生成器（Python、NumPy、PyTorch）。能开确定性算法就开；在 GPU 或 Apple MPS 上做不到完全确定时，在 protocol.md 里说明。
4. **调参。** 调参运行用 `kind="tune"`，每个组的调参次数不能超过协议里的预算，基线要用足和本方法一样的预算。
5. **在本机跑。** 小规模实验直接在本机跑（内存有限，别同时起太多）。
6. **在服务器上跑：只经 runner。** 账本用 `RUNLOG_LEDGER=runs-<机器名>.jsonl`，原样拷回协议目录，不要手工合并账本。
   - runner 在 `experiments/<协议编号>/runner/`，从模板原样复制、已冻结。只用它的固定动作：`sync` → `preflight` → `start <作业名> <凭据>` → `status`，以及 `fetch`、`halt`。不自己拼 ssh、rsync 去起正式运行。协议没有 host 段或者没有 runner 时不起作业，先按 experiment-design 第 7、8 步把 runner 建好。
   - 入口脚本按 runner 的约定写：`code/<入口脚本> --experiment <实验> --arm <组> --seed <种子>`，一次只跑一个运行，用 `Run` 记账；跑哪个由 worker 认领，代码里不要自己循环跑全部运行。
   - 显存上限从环境变量 `GPU_MEM_GB` 读，启动前空闲不够就退出；进程里还要按它封顶（PyTorch 用 `torch.cuda.set_per_process_memory_fraction(GPU_MEM_GB / 这张卡的总显存)`），超了就在自己进程里报 OOM，不挤同卡的别人。worker 只在认领前查空闲，守不住运行中的用量。
   - **起完作业就走。** 一张卡一个 worker，连续 `start` 到准入检查不再放行为止，至少起来一个；用 `status` 确认一次，在项目 NOW「在跑」记一行（是什么、怎么查、完了做什么），然后结束这一轮。不在会话里等作业跑完，不 sleep，不反复轮询。中台每 5 分钟盯一次进度：全部跑完、有运行失败、worker 全退了、可能卡住、租约快到期，引擎都会叫醒项目主管。
   - worker 每认领一个新运行前，都查租约、STOP 文件和让路名单；让路名单里的进程在跑时不起新作业。只用协议 host 段写明的机器、卡、显存上限和并行数，host 段不出授权书。在共享服务器上不影响别人的进程。
7. **失败和补跑。** 先看 `status` 里每个 worker 为什么停、失败的运行报了什么错，再决定：
   - 环境原因（显存被占、OOM、机器重启、磁盘满、租约到期）：条件满足后 `start` 一份新租约，同一份租约里失败过的运行会在新租约里重跑。OOM 要先确认是别人挤占还是自己超了上限：自己超的属于代码问题。
   - 代码原因：修代码。代码一改，代码哈希就变了，审计只认最新一版代码的运行：受影响的实验所有组、所有种子重跑一遍。改之前估一下重跑的代价，在授权书的预算里才做。
   - 协议本身跑不了（某个实验在给定的卡上放不下）：改协议（见 experiment-design「批准之后要改协议」），不要硬凑。
   - 有授权书的项目这些你自己定，记一条"AI 自定"；没有授权书的项目把诊断和建议交给用户。
8. **审计。** 在项目根目录运行 `python3 tools/audit_runs.py <协议编号>`，必须全部通过。审计报告写在 `experiments/<协议编号>/audit.md`。引擎驾驶的项目在全部跑完时会先替你拉账本、跑审计，结果在交接包里。

## 禁止事项

- 不改、不删账本（`runs*.jsonl`）、协议文件和 `experiments/approved_protocols.json`
- 不运行 `tools/approve_protocol.py`
- 不在协议之外加组、加种子，不挑种子
- 不删除失败的运行。因为环境问题失败，可以用同一个种子重跑；但同一版代码下，同一组同一种子成功两次，会被审计判为挑结果
- 不手工抄写结果。论文和简报里的实验数字只能来自审计报告
- 不改 `experiments/*/runner/`（已冻结），不绕过 runner 在服务器上起正式运行，不给别人的进程发信号，不运行 `unhalt`（用户按了急停，只有用户能解开）
- 不在会话里看护长作业：不 sleep 等待、不反复轮询；起完作业就结束这一轮

## 完成后

- 报告审计结果、失败的运行及原因，以及和实验前预期不一致的地方。逐条对照 protocol.json 每个实验的 `against` 和简报第 4.5 节的放弃条件：触发了的照实写。放弃条件触发是红线，要问用户。
- 结果和预期冲突时照实上报，不要调整说法去迎合数据。
- 起了作业的那一轮：写清作业名、租约到期时间、用的卡，以及怎么急停（`bash experiments/<协议编号>/runner/remote.sh halt`，或者 `touch portfolio/STOP_ALL` 拦住新作业）。
