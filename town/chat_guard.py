#!/usr/bin/env python3
"""对话亭的看门进程：替小镇服务器看着一次 claude 调用，服务器没了就把它停掉。

由 chat.py 启动（参数列表直接交给 subprocess，不经过 shell）：
    python3 -I -S chat_guard.py <生命线 fd> <最长秒数> [<宽限秒数>] -- <claude 的完整参数…>

- 服务器给看门进程开了一个新会话；claude 是看门进程的子进程，在同一个进程组里。
- 生命线是一根管道的读端，写端只在服务器手里。服务器不管怎么退出（正常退出、关掉终端的 SIGHUP、kill -9），
  内核都会关掉写端；看门进程读到 EOF，就先对整个进程组发 SIGTERM，等一会儿再发 SIGKILL。
  这样 claude 不会变成没人管的孤儿，在服务器之外继续跑、继续花钱。
- 自己也计时：超过最长秒数（服务器的超时再加一点余量）还没结束，同样停掉整个进程组。
- claude 正常结束时，看门进程用 claude 的退出码退出，什么也不杀（进程组里剩下的由服务器清理）。
- 标准输入输出原样交给 claude（看门进程自己不读不写）；只用标准库。
"""

import os
import signal
import subprocess
import sys
import threading

GRACE_S = 3.0
MAX_GRACE_S = 60.0


def stop_group(child, grace=GRACE_S) -> None:
    """先 SIGTERM 整个进程组，等 claude 退出（最多 grace 秒），再 SIGKILL 整个进程组（连看门进程自己）。
    完整模式的作业给 12 秒：claude 收到 SIGTERM 会自己停掉后台运行的命令（它们在自己的会话里，killpg 够不着；
    实测直接 SIGKILL 会让它们变成孤儿）。"""
    try:
        os.killpg(0, signal.SIGTERM)
    except OSError:
        pass
    try:
        child.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(0, signal.SIGKILL)
    except OSError:
        pass
    os._exit(137)


def main(argv) -> int:
    grace = GRACE_S
    if len(argv) >= 5 and argv[3] == "--":  # chat_guard.py <生命线 fd> <最长秒数> <宽限秒数> -- <命令…>
        try:
            grace = min(MAX_GRACE_S, max(0.0, float(argv[2])))
        except ValueError:
            print("宽限秒数要是数字", file=sys.stderr)
            return 2
        argv = argv[:2] + argv[3:]
    if len(argv) < 4 or argv[2] != "--":
        print("用法：chat_guard.py <生命线 fd> <最长秒数> [<宽限秒数>] -- <命令…>", file=sys.stderr)
        return 2
    try:
        lifeline, limit = int(argv[0]), float(argv[1])
    except ValueError:
        print("生命线 fd 和最长秒数要是数字", file=sys.stderr)
        return 2
    command = argv[3:]
    if not os.path.isabs(command[0]):
        print("命令要写绝对路径", file=sys.stderr)
        return 2
    # 服务器停作业时会对整个进程组发 SIGTERM：看门进程自己不死，等 claude 退出后跟着退出（退出码照传）。
    # 用函数而不是 SIG_IGN：函数式的处理在 exec 时会恢复成默认，claude 收到 SIGTERM 照常退出
    signal.signal(signal.SIGTERM, lambda signum, frame: None)
    signal.signal(signal.SIGHUP, lambda signum, frame: None)
    try:
        child = subprocess.Popen(command, close_fds=True, shell=False)  # 生命线不传给 claude
    except OSError as exc:
        print(f"启动失败：{exc.strerror or exc}", file=sys.stderr)
        return 127

    def watch_lifeline():
        try:
            while os.read(lifeline, 64):  # 服务器从不往里写；读到 EOF（或出错）就是服务器没了
                pass
        except OSError:
            pass
        if child.poll() is None:
            stop_group(child, grace)

    threading.Thread(target=watch_lifeline, daemon=True).start()
    try:
        code = child.wait(timeout=limit if limit > 0 else None)
    except subprocess.TimeoutExpired:
        stop_group(child, grace)
        return 137
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
