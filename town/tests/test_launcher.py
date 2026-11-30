"""桌面图标启动器（town/launcher/launcher.py）的测试：用一个假的小镇服务器，不碰真的 town/state。

覆盖：命令行起、查、停；重复点不会起第二个；别处起的服务器只打开不停；端口被别的程序占着；
服务器一启动就崩；记下的进程号被别的程序复用时绝不误杀；配置里的端口。

运行：python3 -m unittest discover town/tests
"""

import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
LAUNCHER_PY = TESTS_DIR.parent / "launcher" / "launcher.py"
sys.path.insert(0, str(LAUNCHER_PY.parent))

import launcher  # noqa: E402

FAKE_SERVER = """
import http.server, json, os, pathlib, signal, sys, threading
watchdog = threading.Timer(90, os._exit, (0,))  # 测试被 Ctrl-C 打断、来不及收尾时，假服务器到点自己退出
watchdog.daemon = True  # 不然 SIGTERM 之后解释器要等它，停服务器就慢了
watchdog.start()
here = pathlib.Path(__file__).resolve().parent
port = json.loads((here / "config.json").read_text())["port"]


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'<meta name="town-token" content="0123">'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = http.server.HTTPServer(("127.0.0.1", port), Handler)
signal.signal(signal.SIGTERM, lambda *args: sys.exit(0))
print("假的小镇服务器起来了", flush=True)
server.serve_forever()
"""


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def gone(pid, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not launcher._alive(pid):
            return True
        time.sleep(0.05)
    return False


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.town = Path(self.tmp.name) / "研究 目录" / "town"  # 路径里带中文和空格：ps 的输出要对得上
        self.town.mkdir(parents=True)
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/"
        (self.town / "config.json").write_text(json.dumps({"port": self.port}))
        (self.town / "server.py").write_text(FAKE_SERVER)
        self.launcher = launcher.Launcher(self.town, collect=False, ready_timeout=10)
        self.others = []

    def tearDown(self):
        with contextlib.suppress(Exception):
            self.launcher.stop()
        for proc in self.others:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        self.tmp.cleanup()

    def other(self, argv):
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.others.append(proc)
        return proc

    def test_cli_start_status_stop(self):
        # 把启动器拷进临时目录的 town/launcher/，它就把临时目录当成小镇；服务器是孙进程，和真用时一样
        (self.town / "launcher").mkdir()
        shutil.copy(LAUNCHER_PY, self.town / "launcher" / "launcher.py")
        cli = [sys.executable, str(self.town / "launcher" / "launcher.py")]

        def run(action, **env):
            done = subprocess.run(cli + [action], capture_output=True, text=True, timeout=30,
                                  env=dict(os.environ, **env))
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.split()

        self.assertEqual(run("status"), ["down", "0", self.url])
        state, pid, url = run("start", TZ="America/Los_Angeles")
        self.assertEqual((state, url), ("ours", self.url))
        self.assertTrue(launcher.is_town(self.url))
        self.assertEqual(run("start"), ["ours", pid, self.url])  # 再点一次不会起第二个
        self.assertEqual(run("status"), ["ours", pid, self.url])
        self.assertEqual(run("status", TZ="Asia/Shanghai"), ["ours", pid, self.url])  # 出差换了时区也认得出
        self.assertEqual(run("stop"), ["stopped", pid])
        self.assertTrue(gone(int(pid)))
        self.assertFalse(launcher.is_town(self.url))
        self.assertEqual(run("stop"), ["none", "0"])
        self.assertIn("假的小镇服务器起来了", (self.town / "state" / "server.log").read_text())

    def test_start_again_reuses_and_stop_cleans_up(self):
        state, pid, url = self.launcher.start()
        self.assertEqual((state, url), ("ours", self.url))
        self.assertTrue((self.town / "state" / "launcher.json").exists())
        self.assertEqual(self.launcher.start(), ("ours", pid, url))
        self.assertEqual(self.launcher.stop(), ("stopped", pid))
        self.assertTrue(gone(pid))
        self.assertFalse((self.town / "state" / "launcher.json").exists())

    def test_server_started_elsewhere_is_left_alone(self):
        proc = self.other([sys.executable, str(self.town / "server.py")])
        deadline = time.monotonic() + 10
        while not launcher.is_town(self.url) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.launcher.start(), ("external", 0, self.url))
        self.assertEqual(self.launcher.status(), ("external", 0, self.url))
        self.assertEqual(self.launcher.stop(), ("none", 0))
        self.assertIsNone(proc.poll(), "别处起的服务器不该被停")

    def test_port_taken_by_another_program(self):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self.port))
            sock.listen()
            with self.assertRaises(launcher.LaunchError) as ctx:
                self.launcher.start()
        self.assertIn(f"端口 {self.port}", str(ctx.exception))
        self.assertFalse((self.town / "state" / "launcher.json").exists())

    def test_server_that_crashes_reports_its_log(self):
        (self.town / "server.py").write_text('import sys\nprint("配置坏了：缺 hub.db", flush=True)\nsys.exit(3)\n')
        with self.assertRaises(launcher.LaunchError) as ctx:
            self.launcher.start()
        self.assertIn("启动后退出了", str(ctx.exception))
        self.assertIn("配置坏了：缺 hub.db", str(ctx.exception))
        self.assertFalse((self.town / "state" / "launcher.json").exists())

    def test_reused_pid_is_never_killed(self):
        sleeper = self.other(["sleep", "30"])
        started, _ = launcher._proc_info(sleeper.pid)
        state_dir = self.town / "state"
        state_dir.mkdir()
        record = {"pid": sleeper.pid, "started": started, "port": self.port, "server": str(self.town / "server.py")}
        (state_dir / "launcher.json").write_text(json.dumps(record))
        self.assertIsNone(self.launcher.owned())  # 命令行对不上：不是小镇服务器
        self.assertEqual(self.launcher.stop(), ("none", 0))
        self.assertIsNone(sleeper.poll(), "进程号被复用时绝不能误杀")
        state, pid, _ = self.launcher.start()  # 过期的记录不妨碍正常启动
        self.assertEqual(state, "ours")
        self.assertNotEqual(pid, sleeper.pid)

    def test_config_edits_do_not_disturb_a_running_server(self):
        state, pid, url = self.launcher.start()
        (self.town / "config.json").write_text(json.dumps({"port": free_port()}))
        self.assertEqual(self.launcher.status(), ("ours", pid, url))  # 按它实际用的端口，不按改过的配置
        began = time.monotonic()
        self.assertEqual(self.launcher.start(), ("ours", pid, url))
        self.assertLess(time.monotonic() - began, 5)
        (self.town / "config.json").write_text("{改坏了")
        self.assertEqual(self.launcher.status(), ("ours", pid, url))
        self.assertEqual(self.launcher.stop(), ("stopped", pid))

    def test_failure_after_spawn_does_not_leave_an_orphan(self):
        def broken(pid, port):
            raise OSError("磁盘满了")

        self.launcher._save_state = broken
        with self.assertRaises(OSError):
            self.launcher.start()
        self.assertFalse(launcher.port_in_use(self.port), "服务器应该被停掉，不能没人管")
        self.assertFalse((self.town / "state" / "launcher.json").exists())

    def test_port_from_config(self):
        (self.town / "config.json").write_text("{坏的")
        (self.town / "config.example.json").write_text(json.dumps({"port": 8899}))
        self.assertEqual(self.launcher.port(), 8899)
        (self.town / "config.example.json").unlink()
        self.assertEqual(self.launcher.port(), 8765)
        (self.town / "config.json").write_text(json.dumps({"port": True}))
        with self.assertRaises(launcher.LaunchError):
            self.launcher.port()
        (self.town / "config.json").write_text(json.dumps({"remote": {}}))
        self.assertEqual(self.launcher.port(), 8765)


if __name__ == "__main__":
    unittest.main()
