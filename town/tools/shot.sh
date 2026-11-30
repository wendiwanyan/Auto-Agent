#!/usr/bin/env bash
# Auto-Agent 小镇：无头 Chrome 截图 + 页面报错检查（整合者）
#
# 用法：
#   town/tools/shot.sh [选项] <网址或参数> <输出.png>
#
#   <网址或参数>：完整网址（http://...），或者只写参数（"?time=2026-11-02T13:00&weather=clear"），
#   或者空字符串 "" 表示不带参数。只写参数时，网址是 http://127.0.0.1:<端口>/<参数>。
#
# 选项：
#   --size WxH         窗口大小，默认 1600x1000；比 500 窄（例如手机 430x932）时见下面的“窄屏”
#   --budget 毫秒      虚拟时间预算（Chrome 的 --virtual-time-budget），默认 12000
#   --port 端口        只写参数时用的端口，默认 8766（town/config.json 的端口；也可以用环境变量 TOWN_PORT）
#   --no-canvas-check  不检查页面里有没有 3D 画布
#
# 做的事：
#   1. 打开页面截图，存到 <输出.png>；
#   2. 再用 --dump-dom 打开一次，取出 <pre id="debug-errors"> 的内容，有报错就打印出来；
#      同时检查页面里有没有小镇的 3D 画布（canvas.tw-gl），没有也算失败。
#   两次都用一个临时的浏览器资料目录（跑完就删），不碰平时用的 Chrome，每次的 localStorage 都是空的。
#   窄屏：Chrome 窗口最窄 500，所以窄于 500 时改用调试协议按 W×H 模拟手机屏幕，在同一个页面里截图、读报错。
#   截图要先启动小镇服务器：python3 town/server.py
#
# 退出码：0 正常；1 页面有报错或 3D 小镇没画出来；2 用法不对；3 Chrome 没跑起来、超时或没生成截图。

set -u

CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
SIZE="1600x1000"
BUDGET=12000
PORT="${TOWN_PORT:-8766}"
CANVAS_CHECK=1

usage() {
  sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-2}"
}

ARGS=()
need_value() { [ "$2" -ge 2 ] || { echo "$1 后面要跟一个值（--help 看用法）" >&2; exit 2; }; }
while [ $# -gt 0 ]; do
  case "$1" in
    --size) need_value "$1" $#; SIZE="$2"; shift 2 ;;
    --size=*) SIZE="${1#*=}"; shift ;;
    --budget) need_value "$1" $#; BUDGET="$2"; shift 2 ;;
    --budget=*) BUDGET="${1#*=}"; shift ;;
    --port) need_value "$1" $#; PORT="$2"; shift 2 ;;
    --port=*) PORT="${1#*=}"; shift ;;
    --no-canvas-check) CANVAS_CHECK=0; shift ;;
    -h|--help) usage 0 ;;
    --) shift; while [ $# -gt 0 ]; do ARGS+=("$1"); shift; done ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
[ "${#ARGS[@]}" -eq 2 ] || { echo "要两个参数：<网址或参数> <输出.png>（--help 看用法）" >&2; exit 2; }
TARGET="${ARGS[0]}"
OUT="${ARGS[1]}"

[[ "$SIZE" =~ ^[0-9]+x[0-9]+$ ]] || { echo "窗口大小要写成 宽x高，比如 1600x1000：$SIZE" >&2; exit 2; }
[[ "$BUDGET" =~ ^[0-9]+$ ]] || { echo "虚拟时间预算要是毫秒数：$BUDGET" >&2; exit 2; }
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "端口要是数字：$PORT" >&2; exit 2; }
[ -x "$CHROME" ] || { echo "找不到 Chrome：${CHROME}（可以用环境变量 CHROME 指定）" >&2; exit 3; }
command -v python3 >/dev/null 2>&1 || { echo "需要 python3 来检查页面报错" >&2; exit 3; }

case "$TARGET" in
  http://*|https://*) URL="$TARGET" ;;
  ""|\?*) URL="http://127.0.0.1:${PORT}/${TARGET}" ;;
  *) URL="http://127.0.0.1:${PORT}/?${TARGET}" ;;
esac

case "$OUT" in
  /*) ;;
  *) OUT="$PWD/$OUT" ;;
esac
mkdir -p "$(dirname "$OUT")" || exit 3

WORK="$(mktemp -d "${TMPDIR:-/tmp}/town-shot.XXXXXX")" || exit 3
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

# 整个 Chrome 进程组最多跑这么久，超时就整组杀掉
LIMIT=$(( BUDGET / 1000 + 60 ))

W="${SIZE%x*}"
H="${SIZE#*x}"
MIN_W=500

# ---------- 窄屏（比如手机 430 宽）----------
# macOS 上的无头 Chrome 窗口最窄 500 像素，再窄的话页面其实还是按 500 宽排版、只是截图被裁掉。
# 所以窄于 500 时改用 Chrome 的调试协议（DevTools Protocol，只用 Python 标准库连接）：
# 按 W×H 模拟手机屏幕打开页面，真实时间等 <虚拟时间预算> 那么久，从同一个页面里读 #debug-errors 并截图。
if [ "$W" -lt "$MIN_W" ]; then
  python3 - "$CHROME" "$URL" "$OUT" "$WORK/profile-cdp" "$W" "$H" "$BUDGET" "$LIMIT" "$CANVAS_CHECK" <<'PY'
import base64
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.request

chrome, url, out_png, profile = sys.argv[1:5]
width, height, budget_ms, limit_s = map(int, sys.argv[5:9])
check_canvas = sys.argv[9] == "1"
deadline = time.monotonic() + limit_s
proc = subprocess.Popen(
    [chrome, "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
     "--hide-scrollbars", "--no-first-run", "--no-default-browser-check", f"--user-data-dir={profile}",
     "--remote-debugging-port=0", f"--window-size=500,{height}", "about:blank"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def stop():
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            return
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass


def fail(code, message):
    print(message, file=sys.stderr)
    stop()
    sys.exit(code)


# 调试端口：Chrome 用 --remote-debugging-port=0 自己挑，写在资料目录的 DevToolsActivePort 里
port = None
while port is None:
    if time.monotonic() > deadline or proc.poll() is not None:
        fail(3, "Chrome 没跑起来（拿不到调试端口）")
    try:
        with open(os.path.join(profile, "DevToolsActivePort"), encoding="utf-8") as handle:
            port = int(handle.readline().strip())
    except (OSError, ValueError):
        time.sleep(0.1)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机地址不走代理
ws_path = None
while ws_path is None:
    if time.monotonic() > deadline:
        fail(3, "Chrome 的调试接口没有页面")
    try:
        with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=3) as response:
            for target in json.load(response):
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    ws_path = "/" + target["webSocketDebuggerUrl"].split("/", 3)[3]
                    break
    except (OSError, ValueError):
        pass
    if ws_path is None:
        time.sleep(0.2)

# 最小的 WebSocket 客户端（RFC 6455：握手、带掩码的文本帧、分片、ping）
sock = socket.create_connection(("127.0.0.1", port), timeout=60)
key = base64.b64encode(os.urandom(16)).decode()
sock.sendall((f"GET {ws_path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
              f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
head = b""
while b"\r\n\r\n" not in head:
    chunk = sock.recv(1)
    if not chunk:
        fail(3, "连不上 Chrome 的调试接口")
    head += chunk
if b" 101 " not in head.split(b"\r\n", 1)[0]:
    fail(3, "Chrome 的调试接口拒绝了连接：" + head.split(b"\r\n", 1)[0].decode("latin-1"))


def read_exact(n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(1 << 20, n - len(buf)))
        if not chunk:
            raise EOFError("调试连接断了")
        buf += chunk
    return bytes(buf)


def send_frame(opcode, payload):
    frame = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        frame.append(0x80 | n)
    elif n < 65536:
        frame += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        frame += bytes([0x80 | 127]) + struct.pack(">Q", n)
    mask = os.urandom(4)
    frame += mask
    sock.sendall(bytes(frame) + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))


def recv_message():
    data = bytearray()
    while True:
        b0, b1 = read_exact(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", read_exact(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", read_exact(8))[0]
        mask = read_exact(4) if b1 & 0x80 else None
        payload = read_exact(n)
        if mask:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        opcode = b0 & 0x0F
        if opcode == 8:
            raise EOFError("Chrome 关掉了调试连接")
        if opcode == 9:
            send_frame(10, payload)
            continue
        if opcode == 10:
            continue
        data += payload
        if b0 & 0x80:
            return json.loads(data.decode("utf-8"))


calls = 0


def call(method, **params):
    global calls
    calls += 1
    send_frame(1, json.dumps({"id": calls, "method": method, "params": params}).encode())
    while True:
        message = recv_message()
        if message.get("id") == calls:
            if "error" in message:
                raise RuntimeError(f"{method}：{message['error'].get('message')}")
            return message.get("result", {})


probe_js = ("JSON.stringify({errors: (document.getElementById('debug-errors') || {}).textContent ?? null, "
            "canvas: !!document.querySelector('canvas.tw-gl'), w: innerWidth, h: innerHeight})")
try:
    call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=True)
    call("Page.navigate", url=url)
    time.sleep(max(0.0, min(budget_ms / 1000, deadline - time.monotonic() - 20)))
    info = json.loads(call("Runtime.evaluate", expression=probe_js, returnByValue=True)["result"]["value"])
    shot = call("Page.captureScreenshot", format="png")
    with open(out_png, "wb") as handle:
        handle.write(base64.b64decode(shot["data"]))
except (OSError, EOFError, RuntimeError, KeyError, ValueError, TypeError) as exc:
    fail(3, f"截图失败：{exc}")
stop()
if (info.get("w"), info.get("h")) != (width, height):
    print(f"注意：页面实际是 {info.get('w')}×{info.get('h')}，不是 {width}×{height}", file=sys.stderr)
if info.get("errors") is None:
    print("页面里找不到 #debug-errors：页面可能没加载出来（服务器开着吗？）", file=sys.stderr)
    sys.exit(1)
if info["errors"].strip():
    print("页面报错（#debug-errors）：", file=sys.stderr)
    print(info["errors"].strip(), file=sys.stderr)
    sys.exit(1)
if check_canvas and not info.get("canvas"):
    print("页面没有报错，但找不到 3D 小镇的画布（canvas.tw-gl）", file=sys.stderr)
    sys.exit(1)
PY
  code=$?
  if [ "$code" -eq 0 ]; then
    echo "截图：${OUT}（${SIZE}，按手机屏幕模拟，真实时间等了 ${BUDGET} 毫秒）；页面没有报错"
  elif [ "$code" -eq 1 ]; then
    echo "截图已存（但页面有问题）：$OUT" >&2
  fi
  exit "$code"
fi

# ---------- 一般窗口：Chrome 命令行截图 + --dump-dom ----------
# run_chrome <窗口宽,高> <日志文件> <标准输出文件> <参数...>
WIN="${W},${H}"
run_chrome() {
  local win="$1" log="$2" out="$3"
  shift 3
  set -m  # 让后台的 Chrome 自成一个进程组，超时时可以连同子进程一起杀
  "$CHROME" --headless=new --use-angle=swiftshader --enable-unsafe-swiftshader --ignore-gpu-blocklist \
    --hide-scrollbars --no-first-run --no-default-browser-check \
    --user-data-dir="$WORK/profile-$RANDOM" --window-size="$win" \
    --virtual-time-budget="$BUDGET" "$@" >"$out" 2>"$log" </dev/null &
  local pid=$!
  set +m
  local waited=0
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$waited" -ge $(( LIMIT * 10 )) ]; then
      kill -TERM -- "-$pid" 2>/dev/null
      sleep 2
      kill -KILL -- "-$pid" 2>/dev/null
      wait "$pid" 2>/dev/null
      echo "Chrome 超过 ${LIMIT} 秒还没结束，已经停掉" >&2
      return 124
    fi
    sleep 0.1
    waited=$(( waited + 1 ))
  done
  wait "$pid"
}

# 1. 截图
rm -f "$OUT"
run_chrome "$WIN" "$WORK/shot.log" "$WORK/shot.out" --screenshot="$OUT" "$URL"
status=$?
if [ ! -s "$OUT" ]; then
  if grep -q "ERR_CONNECTION_REFUSED" "$WORK/shot.log"; then
    echo "连不上 ${URL}：小镇服务器开着吗？（python3 town/server.py）" >&2
  else
    echo "没生成截图（Chrome 退出码 ${status}）：$URL" >&2
    tail -n 5 "$WORK/shot.log" >&2
  fi
  exit 3
fi

# 2. 渲染后的 DOM：查 #debug-errors 和 3D 画布
run_chrome "$WIN" "$WORK/dom.log" "$WORK/dom.html" --dump-dom "$URL"
status=$?
if [ ! -s "$WORK/dom.html" ]; then
  echo "拿不到渲染后的页面（Chrome 退出码 ${status}）：$URL" >&2
  tail -n 5 "$WORK/dom.log" >&2
  exit 3
fi

python3 - "$WORK/dom.html" "$CANVAS_CHECK" <<'PY'
import html
import re
import sys

dom = open(sys.argv[1], encoding="utf-8", errors="replace").read()
check_canvas = sys.argv[2] == "1"
match = re.search(r'<pre\b[^>]*\bid="debug-errors"[^>]*>(.*?)</pre>', dom, re.S)
if not match:
    print("页面里找不到 #debug-errors：页面可能没加载出来（服务器开着吗？）", file=sys.stderr)
    sys.exit(1)
errors = html.unescape(match.group(1)).strip()
if errors:
    print("页面报错（#debug-errors）：", file=sys.stderr)
    print(errors, file=sys.stderr)
    sys.exit(1)
if check_canvas and not re.search(r'<canvas\b[^>]*\bclass="[^"]*\btw-gl\b', dom):
    print("页面没有报错，但找不到 3D 小镇的画布（canvas.tw-gl）", file=sys.stderr)
    sys.exit(1)
PY
check=$?
if [ "$check" -ne 0 ]; then
  echo "截图已存（但页面有问题）：$OUT" >&2
  exit 1
fi
echo "截图：${OUT}（${SIZE}，虚拟时间 ${BUDGET} 毫秒）；页面没有报错"
