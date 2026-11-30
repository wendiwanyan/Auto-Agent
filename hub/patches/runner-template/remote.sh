#!/usr/bin/env bash
# 协议 runner（本机这一侧）。从 hub/patches/runner-template/ 复制到 experiments/<协议编号>/runner/ 后冻结：
# 打上 h7-freeze-list.patch 以后，tools/protect_frozen.py 不让 Agent 改 experiments/*/runner/ 下的任何文件。
# 只有这些固定动作：
#
#   bash remote.sh sync                   把代码、runner、协议、批准记录和 runlog.py 同步到服务器，核对两边的哈希
#   bash remote.sh preflight              只读检查：本机（协议已批准且没改动、host 段、驾驶员、STOP_ALL）和服务器上的准入条件
#   bash remote.sh start <作业名> <凭据>   准入通过后登记或续上租约，在服务器后台起一个 worker，马上返回
#   bash remote.sh status                 只读：租约、worker、进度、让路状态（JSON）
#   bash remote.sh fetch                  把账本、结果、日志和租约原样拷回本机（不删除本机的任何文件）
#   bash remote.sh halt | unhalt          只给你用：在服务器上放上 / 拿掉本协议的 STOP
#
# 参数只收 ^[A-Za-z0-9_.-]{1,64}$（另外不能以 . 或 - 开头），传到服务器时再用 printf %q 转义。
# 所有设置只来自同目录的 runner.json 和协议的 host 段，不读任何环境变量来改设置。
set -euo pipefail
umask 022

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
PROTO="$(basename "$(dirname "$HERE")")"
PDIR_L="$ROOT/experiments/$PROTO"

usage() { sed -n '4,11p' "$0" >&2; exit 2; }
worker() { python3 -I "$HERE/worker.py" "$@"; }
param() { worker check-param "$1" || exit 2; }
q() { printf '%q' "$1"; }

VARS=$(worker shellvars) || { echo "$VARS" >&2; exit 2; }
IFS=$'\t' read -r HOST RROOT PY LEDGER OUTPUTS <<< "$VARS"
PDIR_R="$RROOT/experiments/$PROTO"
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=15"

on_server() {  # 在服务器上运行一条命令；拼进去的每个值都来自已校验的配置或参数，并用 printf %q 转义过
  # shellcheck disable=SC2086
  ssh $SSH_OPTS -n "$HOST" "$1"
}

worker_cmd() {  # 拼出"在服务器上运行 worker.py 的一个子命令"的命令行
  local cmd a
  cmd="cd $(q "$PDIR_R") && $(q "$PY") -I runner/worker.py"
  for a in "$@"; do cmd="$cmd $(q "$a")"; done
  printf '%s' "$cmd"
}

pull() {  # 从服务器拉一个文件或目录到本机，不删除本机的任何东西；第三个参数起是附加的 rsync 选项
  local src=$1 dst=$2
  shift 2
  rsync -a "$@" -e "ssh $SSH_OPTS" "$HOST:$src" "$dst"
}

push() {  # 把本机的一个文件或目录推到服务器上本协议的目录里
  rsync -a --exclude __pycache__ --exclude .DS_Store -e "ssh $SSH_OPTS" "$1" "$HOST:$2"
}

code_files() {  # 代码这一组（改了会影响正在跑的运行），相对项目根目录 / remote_root，排好序
  { find "experiments/$PROTO/code" "experiments/$PROTO/runner" -type f ! -path '*/__pycache__/*' ! -name .DS_Store
    echo tools/runlog.py; } | LC_ALL=C sort
}

proto_files() {  # 协议这一组：协议和批准记录
  printf '%s\n' "experiments/$PROTO/protocol.json" experiments/approved_protocols.json
}

local_hashes() {  # $1 是 code_files 或 proto_files
  (cd "$ROOT" && "$1" | while IFS= read -r f; do shasum -a 256 "$f"; done)
}

remote_code_hashes() {  # 服务器上代码这一组的哈希；目录还不存在时输出为空，连不上服务器时失败
  on_server "if cd $(q "$RROOT") 2>/dev/null; then { find $(q "experiments/$PROTO/code") $(q "experiments/$PROTO/runner") \
-type f ! -path '*/__pycache__/*' ! -name .DS_Store 2>/dev/null; echo tools/runlog.py; } | LC_ALL=C sort | \
while IFS= read -r f; do [ -f \"\$f\" ] && sha256sum \"\$f\"; done; fi; true"
}

remote_proto_hashes() {
  on_server "if cd $(q "$RROOT") 2>/dev/null; then for f in $(q "experiments/$PROTO/protocol.json") \
experiments/approved_protocols.json; do [ -f \"\$f\" ] && sha256sum \"\$f\"; done; fi; true"
}

remote_alive() {  # 服务器上还活着的本协议 worker 数；还没同步过时是 0
  on_server "if cd $(q "$PDIR_R") 2>/dev/null && [ -f runner/worker.py ]; then $(q "$PY") -I runner/worker.py alive; \
else echo 0; fi"
}

require_synced() {
  local code_l code_r proto_l proto_r
  code_l=$(local_hashes code_files)
  code_r=$(remote_code_hashes)
  proto_l=$(local_hashes proto_files)
  proto_r=$(remote_proto_hashes)
  if [ "$code_l" != "$code_r" ] || [ "$proto_l" != "$proto_r" ]; then
    echo "[失败] 服务器上的代码、runner、协议、批准记录或 runlog.py 和本机不一致：先运行 sync"
    exit 1
  fi
  echo "[通过] 服务器上的代码、runner、协议、批准记录和 runlog.py 和本机一致"
}

do_sync() {
  local code_l code_r proto_l proto_r live spaced
  worker local-check sync
  spaced=$(cd "$ROOT" && code_files | grep '[[:space:]]' || true)
  if [ -n "$spaced" ]; then
    echo "这些文件名带空白字符，不同步：$spaced" >&2
    exit 1
  fi
  code_l=$(local_hashes code_files)
  code_r=$(remote_code_hashes)
  proto_l=$(local_hashes proto_files)
  proto_r=$(remote_proto_hashes)
  if [ "$code_l" = "$code_r" ] && [ "$proto_l" = "$proto_r" ]; then
    echo "服务器上已经是同一版，不用同步"
    return 0
  fi
  live=$(remote_alive)
  if [ "$code_l" != "$code_r" ] && [ "$live" != 0 ]; then
    # 改代码会让正在跑的运行记账时的代码哈希和它实际运行的对不上，所以有 worker 在跑时不同步代码
    echo "服务器上还有 $live 个本协议的 worker 在跑，本机的代码、runner 或 runlog.py 和服务器上的不一致，不同步" >&2
    exit 1
  fi
  on_server "mkdir -p $(q "$RROOT/tools") $(q "$PDIR_R/code") $(q "$PDIR_R/runner")"
  if [ "$code_l" != "$code_r" ]; then
    push "$ROOT/tools/runlog.py" "$RROOT/tools/runlog.py"
    push "$PDIR_L/code/" "$PDIR_R/code/"
    push "$PDIR_L/runner/" "$PDIR_R/runner/"
  fi
  # 协议和批准记录：正式运行时 runlog.py 要在服务器上核对协议已批准、文件和批准时一致，所以批准记录也原样拷过去
  push "$ROOT/experiments/approved_protocols.json" "$RROOT/experiments/approved_protocols.json"
  push "$PDIR_L/protocol.json" "$PDIR_R/protocol.json"
  code_r=$(remote_code_hashes)
  proto_r=$(remote_proto_hashes)
  if [ "$code_l" != "$code_r" ] || [ "$proto_l" != "$proto_r" ]; then
    echo "同步以后两边还是不一致（服务器上可能有本机已经删掉的旧文件），停下：" >&2
    diff <(printf '%s\n%s\n' "$code_l" "$proto_l") <(printf '%s\n%s\n' "$code_r" "$proto_r") >&2 || true
    exit 1
  fi
  if [ "$live" != 0 ]; then
    echo "已同步协议和批准记录（代码没变）；在跑的 $live 个 worker 认领下一个运行前会核对，协议重新批准过就停下"
  else
    echo "已同步：代码、runner、协议、批准记录和 runlog.py 两边一致"
  fi
}

do_fetch() {
  local present item wanted ok=0
  # 先在服务器上给账本拍一份快照（共享锁下复制，不会拉到写了一半的行），再列出能拉回的目录
  present=$(on_server "if cd $(q "$PDIR_R") 2>/dev/null && [ -f runner/worker.py ]; then \
$(q "$PY") -I runner/worker.py snapshot >&2 && $(q "$PY") -I runner/worker.py present; fi")
  if [ -z "$present" ]; then
    echo "服务器上还没有本协议的目录（还没 sync 过），没有可拉的东西"
    return 0
  fi
  mkdir -p "$PDIR_L/control" "$PDIR_L/logs"
  wanted=" ${OUTPUTS//,/ } logs control "
  while IFS= read -r item; do
    case "$wanted" in *" $item "*) ;; *) echo "跳过服务器给出的意外名字：$(q "$item")" >&2; continue ;; esac
    if [ "$item" = control ]; then
      # 服务器上的 STOP 和锁文件不拉：本机留一份旧的只会误导；停没停以 status.json 为准
      pull "$PDIR_R/control/" "$PDIR_L/control/" --exclude STOP --exclude .lock --exclude '.*.tmp' || ok=1
    else
      pull "$PDIR_R/$item/" "$PDIR_L/$item/" || ok=1
    fi
  done <<< "$present"
  # 账本原样拷回（不改名、不合并）；本机已有的记录必须原样在快照开头，否则不覆盖
  worker adopt-snapshot || ok=1
  if on_server "$(worker_cmd status)" > "$PDIR_L/control/.status.json.tmp"; then
    mv "$PDIR_L/control/.status.json.tmp" "$PDIR_L/control/status.json"
  else
    ok=1
  fi
  if [ "$ok" != 0 ]; then
    echo "[失败] 有东西没拉回来，见上面的报错"
    exit 1
  fi
  echo "已拉回：$(echo $present)；状态写在 experiments/$PROTO/control/status.json"
}

action="${1:-}"
[ $# -gt 0 ] && shift
case "$action" in
  sync)
    [ $# -eq 0 ] || usage
    do_sync
    ;;
  preflight)
    [ $# -eq 0 ] || usage
    worker local-check preflight
    require_synced
    on_server "$(worker_cmd admit)"
    ;;
  start)
    [ $# -eq 2 ] || usage
    param "$1"
    param "$2"
    worker local-check start
    require_synced
    on_server "$(worker_cmd start "$1" "$2")"
    ;;
  status)
    [ $# -eq 0 ] || usage
    on_server "$(worker_cmd status)"
    ;;
  fetch)
    [ $# -eq 0 ] || usage
    do_fetch
    ;;
  halt|unhalt)
    [ $# -eq 0 ] || usage
    on_server "$(worker_cmd "$action")"
    ;;
  *)
    usage
    ;;
esac
