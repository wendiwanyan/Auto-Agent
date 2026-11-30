#!/usr/bin/env python3
"""桌面上 AI小镇 图标的后台：点图标时确保小镇服务器在跑，从程序坞退出图标时停掉它自己起的那个。

用法（AI小镇.app 调用它；在终端里也能直接用）：
  python3 town/launcher/launcher.py start    刷新一次项目数据；服务器没在跑就在后台启动它，等到页面能打开
  python3 town/launcher/launcher.py stop     只停这个启动器起的服务器（记在 town/state/launcher.json），别处起的不碰
  python3 town/launcher/launcher.py status   只看不改
  python3 town/launcher/launcher.py log      用“控制台”打开服务器日志

start 和 status 打印一行“状态 进程号 地址”：
  ours      这个启动器起的服务器在跑，退出图标时会停掉它
  external  别处起的小镇服务器在跑（比如终端里的 python3 town/server.py），图标只打开页面，不会停它
  down      没在跑（只有 status 会打印）
出错时退出码为 1，原因写在标准错误里。服务器的输出写在 town/state/server.log，上一次的留在 server.log.1。
只用标准库。
"""

import argparse
import contextlib
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

TOWN_DIR = Path(__file__).resolve().parent.parent
SIGNATURE = b'name="town-token"'  # 只有小镇服务器发的首页里有这个 meta，用来和占着同一端口的别的程序区分
READY_TIMEOUT = 25.0
STOP_TIMEOUT = 8.0
LOCK_TIMEOUT = 60.0  # 比最坏情况的一次 start（采集 20 秒 + 等页面 25 秒 + 停掉 10 秒）还长
COLLECT_TIMEOUT = 20.0
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 系统代理（比如 Clash）不许插手本机请求


class LaunchError(Exception):
    pass


class Launcher:
    def __init__(self, town_dir=TOWN_DIR, state_dir=None, collect=True, ready_timeout=READY_TIMEOUT):
        self.town_dir = Path(town_dir).resolve()  # 和 ps 里看到的真实路径一致（/var → /private/var 这类软链接）
        self.root = self.town_dir.parent
        self.server = self.town_dir / "server.py"
        self.state_dir = Path(state_dir) if state_dir else self.town_dir / "state"
        self.state_file = self.state_dir / "launcher.json"
        self.log = self.state_dir / "server.log"
        self.collect = self.root / "portfolio" / "bin" / "collect.py" if collect else None
        self.ready_timeout = ready_timeout
        self._children = {}  # 这个进程里起的服务器；停的时候用它来等，顺便收掉退出状态

    # ---------- 命令 ----------

    def start(self):
        with self._lock():
            self._refresh_portfolio()
            owned = self.owned()
            if owned:
                # 自己起的服务器按它实际用的端口找：运行中改了配置里的端口（或者改坏了），都不影响它
                pid, url = owned[0], _url(owned[1])
                if self._wait_ready(url, lambda: _alive(pid)):
                    return "ours", pid, url
                raise LaunchError(f"小镇服务器（进程 {pid}）在跑，但 {self.ready_timeout:g} 秒内打不开 {url}。"
                                  f"日志：{self.log}")
            self._clear_state()
            port = self.port()
            url = _url(port)
            if is_town(url):
                return "external", 0, url
            if port_in_use(port):
                raise LaunchError(f"端口 {port} 被别的程序占着{who_listens(port)}，小镇起不来。"
                                  f"可以在 {self.town_dir / 'config.json'} 里换个 port。")
            proc = self._spawn()
            self._children[proc.pid] = proc
            try:
                self._save_state(proc.pid, port)
                ready = self._wait_ready(url, lambda: proc.poll() is None)
            except BaseException:  # 记录没写成就出错：不能留下一个没人管、图标也停不掉的服务器
                _terminate(proc.pid, proc)
                self._children.pop(proc.pid, None)
                self._clear_state()
                raise
            if ready:
                return "ours", proc.pid, url
            died = proc.poll() is not None
            if not died:
                _terminate(proc.pid, proc)
            self._children.pop(proc.pid, None)
            self._clear_state()
            reason = "启动后退出了" if died else f"{self.ready_timeout:g} 秒内没能打开页面"
            raise LaunchError(f"小镇服务器{reason}。日志 {self.log} 最后几行：\n{_tail(self.log)}")

    def stop(self):
        with self._lock():
            owned = self.owned()
            if owned:
                _terminate(owned[0], self._children.pop(owned[0], None))
            self._clear_state()
            return ("stopped", owned[0]) if owned else ("none", 0)

    def status(self):
        owned = self.owned()
        if owned:
            return "ours", owned[0], _url(owned[1])
        url = _url(self.port())
        return ("external" if is_town(url) else "down"), 0, url

    # ---------- 细节 ----------

    def port(self):
        """和 town/server.py 的 load_config 一样：先 config.json，读不了再 config.example.json，都没有就 8765。"""
        for name in ("config.json", "config.example.json"):
            path = self.town_dir / name
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            port = data.get("port")
            if port is None:
                return 8765
            if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
                raise LaunchError(f"{path} 里的 port 要是 1 到 65535 的整数，现在是 {port!r}")
            return port
        return 8765

    def owned(self):
        """(进程号, 端口)：启动器记下的进程还活着，而且确实是同一个小镇服务器（启动时间和命令行都对得上）才算数，
        防止进程号被别的程序复用。没有记录、记录坏了、进程已经不是它，都返回 None；ps 自己出错时抛 LaunchError，记录留着。"""
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
            pid, started, port = int(state["pid"]), state["started"], int(state["port"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        info = _proc_info(pid)
        if info is None or info[0] != started or str(self.server) not in info[1]:
            return None
        return pid, port

    def _spawn(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.log.exists() and self.log.stat().st_size:
            os.replace(self.log, self.log.with_name(self.log.name + ".1"))
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONUTF8="1")
        with open(self.log, "ab") as log:
            # 自成一个会话：图标退出、终端关掉都不会连带它；stop 时先 SIGTERM，让服务器自己收拾还在跑的对话
            return subprocess.Popen([sys.executable, "-u", str(self.server)], cwd=str(self.root), env=env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True, close_fds=True)

    def _save_state(self, pid, port):
        info = _proc_info(pid)
        state = {"pid": pid, "started": info[0] if info else "", "port": port, "server": str(self.server)}
        tmp = self.state_file.with_name(self.state_file.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def _clear_state(self):
        with contextlib.suppress(FileNotFoundError):
            self.state_file.unlink()

    def _wait_ready(self, url, alive):
        deadline = time.monotonic() + self.ready_timeout
        while time.monotonic() < deadline:
            if not alive():
                return False
            if is_town(url):
                return True
            time.sleep(0.15)
        return False

    def _refresh_portfolio(self):
        """顺手跑一次巡检采集器（只读本机，0.2 秒左右），这样每次点图标，项目群岛的数据都是新的。失败不影响启动。"""
        if self.collect is None or not self.collect.is_file():
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with open(self.state_dir / "collect.log", "wb") as log, contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([sys.executable, "-I", str(self.collect), "--quiet"], cwd=str(self.root),
                           stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=COLLECT_TIMEOUT)

    @contextlib.contextmanager
    def _lock(self):
        """两个启动器同时 start/stop 时排队，免得起两个服务器。"""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with open(self.state_dir / "launcher.lock", "w") as fh:
            deadline = time.monotonic() + LOCK_TIMEOUT
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise LaunchError("另一个启动器一直没结束，稍后再试") from None
                    time.sleep(0.1)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def is_town(url, timeout=1.5):
    try:
        with NO_PROXY.open(url, timeout=timeout) as resp:
            return resp.status == 200 and SIGNATURE in resp.read(256 * 1024)
    except (OSError, ValueError):
        return False


def port_in_use(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def who_listens(port):
    try:
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    fields = dict((line[0], line[1:]) for line in out.splitlines() if line[:1] in ("p", "c"))
    return f"（{fields['c']}，进程 {fields['p']}）" if "c" in fields and "p" in fields else ""


def _url(port):
    return f"http://127.0.0.1:{port}/"


def _proc_info(pid):
    """(启动时间, 完整命令行)；进程不存在时返回 None；ps 本身出错时抛 LaunchError（这时不能断定进程没了）。
    启动时间用 C 语言环境和 UTC：格式和时区都固定，出差改了时区也认得出自己的服务器。
    命令行用 UTF-8：C 语言环境下 ps 会把路径里的中文转义成 M-g\\240 这样的字节，就对不上了。"""
    def ps(field, **env):
        try:
            return subprocess.run(["ps", "-ww", "-p", str(pid), "-o", field], capture_output=True, text=True,
                                  env=dict(os.environ, **env), timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            raise LaunchError(f"查不了进程 {pid}：{exc}") from exc

    started = ps("lstart=", LC_ALL="C", TZ="UTC0")
    command = ps("command=", LC_ALL="en_US.UTF-8")
    return (started, command) if started and command else None


def _alive(pid):
    with contextlib.suppress(ChildProcessError, OSError):
        if os.waitpid(pid, os.WNOHANG)[0] == pid:  # 是自己的子进程而且已经退出：顺手收掉，免得僵尸进程看着还活着
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _terminate(pid, proc=None):
    """先 SIGTERM（服务器会停掉还在回答的对话），等不到再对整个进程组 SIGKILL。proc 是自己的子进程时用它来等，免得僵尸进程看着还活着。"""
    def gone(timeout):
        if proc is not None:
            try:
                proc.wait(timeout)
                return True
            except subprocess.TimeoutExpired:
                return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not _alive(pid):
                return True
            time.sleep(0.1)
        return not _alive(pid)

    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)
    if gone(STOP_TIMEOUT):
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if os.getpgid(pid) == pid:  # 自己起的服务器是进程组组长，连组一起杀
            os.killpg(pid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    gone(2.0)


def _tail(path, lines=12):
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]) or "（日志是空的）"
    except OSError:
        return "（没有日志）"


def main(argv=None):
    parser = argparse.ArgumentParser(description="AI小镇桌面图标的后台：启动、停止、查看小镇服务器")
    parser.add_argument("action", choices=["start", "stop", "status", "log"])
    args = parser.parse_args(argv)
    launcher = Launcher()
    try:
        if args.action == "log":
            if not launcher.log.exists():
                raise LaunchError(f"还没有日志：{launcher.log}")
            subprocess.run(["open", "-a", "Console", str(launcher.log)], check=True)
            return 0
        result = getattr(launcher, args.action)()
    except (LaunchError, OSError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(" ".join(str(part) for part in result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
