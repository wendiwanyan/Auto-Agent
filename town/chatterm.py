"""对话亭里嵌的终端：在伪终端（PTY）里跑这个房间的 claude 或 codex，页面用 xterm.js 显示。

用户 11-06 要的：和系统终端一样，看得到实时输出。这个进程不归小镇的 hook 管，走用户终端的权限模式和项目 hook。
只跑这两个，不给裸 shell；退出就结束。输出留最后一段在内存里，页面关了再开能接上；页面关着时它们照样跑。
页面令牌之外还要配对（server.py 的三道检查），和确认卡同一道门。只用标准库。
"""

import fcntl
import os
import pty
import secrets
import select
import signal
import struct
import subprocess
import termios
import threading
import time

BUFFER_BYTES = 512 * 1024   # 重新接上时能补回的输出
MAX_SESSIONS = 12          # 每个项目一段待办终端，再加指挥室里开着的 Agent 窗口
MAX_INPUT_BYTES = 64 * 1024
WRITE_WAIT_S = 3.0
TERM_GRACE_S = 2.0          # SIGHUP 之后等多久再 SIGTERM、SIGKILL
READY_WAIT_S = 20.0         # 刚起的程序：最多等这么久再打字
READY_QUIET_S = 1.5         # 这么久没有新输出，就当界面画好了
EXITED_KEEP_S = 600         # 退出了的留多久（让页面读完最后的输出）


def clamp_size(cols, rows) -> tuple:
    def pick(value, low, high, default):
        return max(low, min(high, value)) if isinstance(value, int) and not isinstance(value, bool) else default
    return pick(cols, 20, 500, 100), pick(rows, 5, 200, 30)


class TermSession:
    def __init__(self, key, argv, cwd, env, cols, rows):
        self.id = secrets.token_hex(8)
        self.key = key
        self.cond = threading.Condition()
        self.buffer = bytearray()
        self.total = 0              # 从开始到现在一共输出了多少字节（页面的续传位置）
        self.exited = False
        self.code = None
        self.exited_at = None
        self._closing = False
        self._write_lock = threading.Lock()
        self.master, slave = pty.openpty()
        try:
            self._set_size(self.master, cols, rows)
            self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave, close_fds=True,
                                         start_new_session=True, preexec_fn=_take_controlling_tty)
        except Exception:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        threading.Thread(target=self._pump, daemon=True, name=f"term-{self.id}").start()

    @staticmethod
    def _set_size(fd, cols, rows) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _pump(self) -> None:
        """读输出直到进程退出（它留下的后台进程占着 PTY 也不等）。"""
        while True:
            try:
                ready, _, _ = select.select([self.master], [], [], 0.25)
                data = os.read(self.master, 65536) if ready else None
            except OSError:  # 另一头全关了：macOS 上是 EIO
                break
            if data == b"":
                break
            if data:
                with self.cond:
                    self.buffer += data
                    self.total += len(data)
                    if len(self.buffer) > BUFFER_BYTES:
                        del self.buffer[:len(self.buffer) - BUFFER_BYTES]
                    self.cond.notify_all()
            elif self.proc.poll() is not None:
                break
        code = self.proc.wait()
        os.close(self.master)
        with self.cond:
            self.exited, self.code, self.exited_at = True, code, time.monotonic()
            self.cond.notify_all()

    def read_after(self, offset, timeout) -> tuple:
        """(数据, 新位置, 退出了没, 退出码)。落后太多就从还留着的最早处接上。"""
        with self.cond:
            if offset >= self.total and not self.exited:
                self.cond.wait(timeout)
            start = self.total - len(self.buffer)
            offset = min(max(offset, start), self.total)
            data = bytes(self.buffer[offset - start:])
            return data, self.total, self.exited and not data, self.code

    def write(self, data: bytes) -> bool:
        """写给 claude。它一直不读（卡住了）就放弃，不把请求线程挂死。"""
        with self._write_lock:
            deadline = time.monotonic() + WRITE_WAIT_S
            while data:
                with self.cond:
                    if self.exited:
                        return False
                    try:
                        ready = select.select([], [self.master], [], 0.05)[1]
                        written = os.write(self.master, data[:4096]) if ready else 0
                    except OSError:
                        return False
                data = data[written:]
                if not written and time.monotonic() > deadline:
                    return False
        return True

    def type_text(self, text, wait_ready=False) -> bool:
        """把一段字打进程序的输入框，不按回车（括号粘贴：换行不会变成回车）。刚起的程序先等它不再输出。"""
        if wait_ready:
            deadline = time.monotonic() + READY_WAIT_S
            seen, quiet_from = -1, time.monotonic()
            while time.monotonic() < deadline and not self.exited:
                if self.total != seen:
                    seen, quiet_from = self.total, time.monotonic()
                elif seen and time.monotonic() - quiet_from >= READY_QUIET_S:
                    break
                time.sleep(0.1)
        return self.write(b"\x1b[200~" + text.encode("utf-8") + b"\x1b[201~")

    def resize(self, cols, rows) -> None:
        with self.cond:
            if not self.exited:
                self._set_size(self.master, cols, rows)

    def close(self) -> None:
        """像关掉终端窗口：先 SIGHUP，不走再升级。不等它，在后台收尾。"""
        with self.cond:
            if self.exited or self._closing:
                return
            self._closing = True
        threading.Thread(target=self._stop, daemon=True).start()

    def _stop(self) -> None:
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                return
            deadline = time.monotonic() + TERM_GRACE_S
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    return
                time.sleep(0.05)


def _take_controlling_tty() -> None:
    """子进程里、setsid 之后：把标准输入（PTY）设成控制终端，Ctrl-C、窗口大小变化才到得了 claude。
    小镇服务器要是从后台起的，SIGINT、SIGQUIT 是忽略的，会传给子进程，Ctrl-C 就没用了：换回默认。"""
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    for sig in (signal.SIGINT, signal.SIGQUIT):
        signal.signal(sig, signal.SIG_DFL)


class TermHost:
    """所有终端。同一个 key（房间 + 工具 + 会话）只开一个，再开就接上原来的。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}

    def _purge(self) -> None:
        now = time.monotonic()
        for term_id, term in list(self.sessions.items()):
            if term.exited and now - term.exited_at > EXITED_KEEP_S:
                del self.sessions[term_id]

    def open(self, key, spawn, check=None) -> tuple:
        """(终端, 是不是接上原来的)。spawn(新 key) 起进程；check 在真要起新进程前调（可以抛错拒绝）。"""
        with self.lock:
            self._purge()
            for term_id, term in list(self.sessions.items()):
                if term.key == key:
                    if not term.exited:
                        return term, True
                    del self.sessions[term_id]
            if check:
                check()
            if sum(1 for term in self.sessions.values() if not term.exited) >= MAX_SESSIONS:  # 退出了的只是留着让页面读完，不占名额
                raise OverflowError(MAX_SESSIONS)
            term = spawn(key)
            self.sessions[term.id] = term
            return term, False

    def get(self, term_id):
        with self.lock:
            return self.sessions.get(term_id)

    def close_all(self) -> None:
        with self.lock:
            terms = list(self.sessions.values())
        for term in terms:
            term.close()

    def session_alive(self, session) -> bool:
        """这段 Claude 会话现在开在哪个嵌入的终端里（key 的最后一项是会话编号）。"""
        with self.lock:
            return any(not term.exited and isinstance(term.key, tuple) and term.key[-1] == session for term in self.sessions.values())

    def find_alive(self, room, tag):
        """这个房间、这个用途（比如 agent:lit-scan）开着的终端，没有返回 None。"""
        with self.lock:
            return next((term for term in self.sessions.values() if not term.exited and isinstance(term.key, tuple) and term.key[:2] == (room, tag)), None)

    def key_alive(self, room, tag) -> bool:
        return self.find_alive(room, tag) is not None

    def any_alive(self) -> bool:
        with self.lock:
            return any(not term.exited for term in self.sessions.values())

    def wait_all(self, timeout) -> None:
        deadline = time.monotonic() + timeout
        while self.any_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
