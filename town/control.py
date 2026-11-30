#!/usr/bin/env python3
"""指挥室（用户 11-06 要的：“我得不到任何反馈，我甚至都不知道现在做到哪一步了？有没有中断？”“每个 skill 相当于一个 Agent，
它应该每个项目有自己的对话窗口（Claude/Code CLI 终端），然后有一个总体管理/中台掌控进度”“我作为最高审核人，你要保证我有足够的掌控感”）。

每个项目一条流水线，九个工位。状态都从真东西算：简报的状态行、批准记录、中台的任务和卡片、服务器上 worker 的状态、audit.md、
图、论文体检。每个工位写明谁在做、下一步谁接、依据是什么；算不出来的照实写“流程外”或“登记”，不猜。
每个项目、每个 Agent（skill）一段长期的 Claude 终端（chat.py 的 agent_term），开着不花额度，说话才花。

只读，不调用模型。能连哪台机器只由 probe.json 决定；runner 的 status 是冻结脚本的固定只读动作，和 GPU 轮询一样不花额度。
唯一会写服务器的是配对过的浏览器里你点的急停（remote.sh halt），只放上这条协议的 STOP，不碰任何进程。

认轨道（11-10，autopilot/README.md）：签过授权书、归驾驶引擎的项目，每一行带上 mode（auto、semi）和引擎的状态；原来写“没人接”
“等你回卡片”“要重发事件”“Claude 写规则补丁，你打”的地方照实改成引擎在做什么、下一次什么时候叫醒；引擎没在跑就说没人接。
Agent 窗口的说明按轨道给：全自动的授权书范围内自己定，只有红线才问；半自动的简报、陈述、投稿留给你。没有授权书的一字不变。
"""

import datetime
import hashlib
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import threading
import time
from pathlib import Path

import autopilot as town_autopilot
import chat as town_chat
import desk as town_desk
import hubtasks
import todo as town_todo

FAST_S = 60             # 还在跑：每分钟看一次（和 GPU 轮询一样）
SLOW_S = 600            # 跑完了：只为发现有人续跑
STATUS_TIMEOUT_S = 45
HALT_TIMEOUT_S = 60
DOC_MAX_BYTES = 512 * 1024
SUMMARY_TTL_S = 3.0
MAX_LOG = 14
MAX_TASKS = 30
WATCH_FRESH_S = 15 * 60  # 中台盯进度每 5 分钟跑一次；这么久没动静就当它没在盯
STALE_S = 15 * 60        # 服务器上的状态这么旧，“还在跑”就只算上次看到的
FAILS_UNSURE = 3         # 连续这么多次连不上，也只算上次看到的
CLOCK_SLACK_S = 600      # 比时间时留的余量：服务器和本机的钟可能差几分钟
STUCK_MIN_S = 2 * 3600   # 进程还活着、这么久没有新的运行跑完，提示可能卡住（至少）
STUCK_UNKNOWN_S = 6 * 3600  # 还不知道一个运行要多久（跑完不到 3 个）时
STUCK_FACTOR = 5         # 或者平均用时的这么多倍
NO_TASK_S = 600          # 批准这么久中台还没派任务，就不是“马上”了
SEVERITY = ("bad", "unsure", "wait", "live", "queue", "manual", "idle", "ok")  # 一个项目有几条线时，显示最急的那条
PID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PROJECT_ROOMS = ()  # 留空表示自动取所有已登记的项目房间（不含 hq 与 auto_agent）；也可按需显式指定顺序
MANAGER_ROOM = "hq"
FRAMEWORK_ROOM = "auto_agent"


def _project_room_keys(rooms: dict) -> tuple:
    if PROJECT_ROOMS:
        return PROJECT_ROOMS
    return tuple(k for k in rooms if k not in (MANAGER_ROOM, FRAMEWORK_ROOM))
ROOM_DOCS = {"now": ("docs/NOW.md", "现状"), "decisions": ("docs/DECISIONS.md", "决定"), "log": ("docs/LOG.md", "日志"),
             "evidence": ("docs/EVIDENCE.md", "结论和证据"), "project": ("docs/PROJECT.md", "项目说明"), "map": ("docs/MAP.md", "东西在哪")}
BRIEF_DONE = ("已批准", "进行中", "已结题", "已放弃")
# 没建家的研究简报（用户 11-08 要的：立项确认了，指挥室里却看不到）：批准了、还在做的，单独占一行，编号 rb-<简报名去掉日期>
BRIEF_LIVE = ("已批准", "进行中")
BRIEF_KEY_RE = re.compile(r"^rb-[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")
WINDOW_FRESH_S = 10 * 60  # Agent 窗口开着、这么久之内有新记录，才算在做

# 九个工位，和 portfolio 的 vocab.stations 同一套列；每列的 Agent 见下面
STATIONS = (
    {"id": "brief", "name": "定题", "what": "研究简报", "gate": "确认研究简报"},
    {"id": "lit", "name": "情报", "what": "文献、认知科学"},
    {"id": "math", "name": "理论", "what": "反例、Lean", "gate": "批准 Lean 陈述"},
    {"id": "protocol", "name": "立约", "what": "实验协议", "gate": "批准实验协议"},
    {"id": "run", "name": "生产", "what": "跑实验"},
    {"id": "audit", "name": "验收", "what": "拉账本、审计、核对"},
    {"id": "figure", "name": "成图", "what": "关键图"},
    {"id": "paper", "name": "成品", "what": "论文、模拟审稿"},
    {"id": "submit", "name": "交付", "what": "投稿", "gate": "决定投稿"},
)
STATION_IDS = tuple(s["id"] for s in STATIONS)
# 流程没走完不算走错：这几种都算“这一格过去了”
PASSED = ("done", "external", "skip")
# registry 里工位的状态 → 这里的状态
REGISTRY_STATE = {"none": "skip", "planned": "later", "external": "external", "active": "active", "blocked": "blocked",
                  "paused": "paused", "done": "done", "verified": "done", "failed": "blocked", "closed": "done"}

AGENTS = (
    {"id": "manager", "name": "项目主管", "kind": "manager", "station": None,
     "duty": "看全局：对账、把结果和决定记进项目的 docs/、排下一步、给每个 Agent 的活写清楚；不替用户拍板。"},
    {"id": "research-intake", "name": "立项访谈", "kind": "skill", "station": "brief", "duty": "把想法问清楚，写成研究简报，等用户确认。"},
    {"id": "lit-scan", "name": "文献检索", "kind": "skill", "station": "lit", "duty": "查相关工作、撞车风险，引用都用 tools/check_refs.py 核实。"},
    {"id": "cogsci-scan", "name": "认知科学", "kind": "skill", "station": "lit", "duty": "找认知科学里的启发和反面证据；只算动机和类比。"},
    {"id": "counterexample-hunt", "name": "找反例", "kind": "skill", "station": "math", "duty": "动手证明之前用数值实验给猜想找反例。"},
    {"id": "lean-formalize", "name": "Lean 陈述", "kind": "skill", "station": "math", "duty": "把定理写成 Lean 陈述（只写陈述），生成审批包，等用户批准。"},
    {"id": "lean-prove", "name": "Lean 证明", "kind": "skill", "station": "math", "duty": "在已批准、已冻结的陈述下补证明，最后过 tools/lean_gate.py。"},
    {"id": "experiment-design", "name": "实验设计", "kind": "skill", "station": "protocol", "duty": "把审稿人的问题写成预注册协议，等用户批准。"},
    {"id": "run-experiment", "name": "跑实验", "kind": "skill", "station": "run", "duty": "按已批准的协议用冻结的 runner 起作业；看护、起停只走固定动作。"},
    {"id": "results-auditor", "name": "结果核对", "kind": "subagent", "station": "audit", "duty": "只读核对：结论和 audit.md 的数字一致吗，有没有夸大、漏报、挑结果。"},
    {"id": "key-figure", "name": "关键图", "kind": "skill", "station": "figure", "duty": "从审计过的账本画关键图，数字一律来自账本。"},
    {"id": "paper-draft", "name": "写论文", "kind": "skill", "station": "paper", "duty": "按动机、方法、理论、实验的主线写稿；实验数字只取自审计报告。"},
    {"id": "mock-reviewer", "name": "模拟审稿", "kind": "subagent", "station": "paper", "duty": "只读扮演苛刻的审稿人，挑毛病、打分。"},
)
AGENT_BY_ID = {a["id"]: a for a in AGENTS}

# 红线：两条轨道都先问用户（autopilot/README.md）。提示词里的说法
RED_LINE_WORDS = "对外提交、超出授权书、放弃或换方向、止损条件触发、在服务器上删别人的东西"
# 哪条轨道都留着的禁止规则；后半句是驾驶引擎那几样（窗口的 --settings 里也禁了，见 window_settings）
PILOT_FORBID = ("不运行批准脚本，不运行 hub.py decide 和 resolve，不改冻结文件；不运行 autopilot/charter.py sign、autopilot/delegate.py、"
                "autopilot/engine.py answer|veto|say、autopilot/migrate.py，不写 autopilot/state/inbox/、autopilot/charters/。")
MODE_NAMES = {"auto": "全自动", "semi": "半自动"}


def track_rule(mode) -> str:
    """这个项目谁来定。mode：签过字的授权书写的轨道（auto、semi）；没有授权书或者没签是 None，说法和以前一字不差。"""
    if mode == "auto":
        return (f"- 这个项目签了全自动的授权书：授权书范围内的事自己定，记进 docs 的「AI 自定」；只有红线（{RED_LINE_WORDS}）才问用户；"
                f"陈述和协议走引擎的代批，不自己跑批准脚本。{PILOT_FORBID}\n")
    if mode == "semi":
        return (f"- 这个项目签了半自动的授权书：研究简报、Lean 陈述、投稿由用户定，其余自己定，记进 docs 的「AI 自定」；碰到红线（{RED_LINE_WORDS}）先问用户；"
                f"实验协议走引擎的代批，不自己跑批准脚本。{PILOT_FORBID}\n")
    return "- 确认研究简报、批准 Lean 陈述、批准实验协议、决定投稿这四件只有用户本人能定，你只帮分析。不运行批准脚本，不运行 hub.py decide 和 resolve，不改冻结文件。\n"


def manager_prompt(rooms, framework, modes=None) -> str:
    """总管窗口的说明。工作目录在 manager，路径都写绝对的。modes：{房间: 轨道}，只放签过授权书的项目。"""
    modes = {key: mode for key, mode in (modes or {}).items() if mode in MODE_NAMES}
    project_keys = _project_room_keys(rooms)
    homes = "\n".join(f"- {room['name']}：{room['cwd']}" + (f"（{MODE_NAMES[modes[key]]}，引擎在驾驶）" if key in modes else "")
                      for key, room in rooms.items() if key in project_keys)
    if modes:
        gates = (f"规矩：你不替任何项目拍板。没签授权书的项目，确认研究简报、批准 Lean 陈述、批准实验协议、决定投稿这四件只有用户本人能定，你只帮分析；"
                 f"签了全自动授权书的项目，授权书范围内的事由它的主管自己定（记在它 docs 的「AI 自定」），只有红线（{RED_LINE_WORDS}）才问用户；"
                 f"半自动的项目，研究简报、Lean 陈述、投稿由用户定。{PILOT_FORBID}")
    else:
        gates = "规矩：确认研究简报、批准 Lean 陈述、批准实验协议、决定投稿这四件只有用户本人能定，你只帮分析。不运行批准脚本，不运行 hub.py decide，不改冻结文件。"
    return f"""这是 Auto-Agent 小镇指挥室里的总管窗口，一直是这一段对话。用户是最高审核人，正看着这个终端。

你看所有项目。每个项目的家：
{homes}
现状和决定以各自的 docs/NOW.md、docs/DECISIONS.md 为准；框架在 {framework}（协议和审计报告在 experiments/，中台任务的报告在 hub/reports/）。还没建家的研究线只有简报（{framework}/research/briefs/ 里已批准、“项目的家”没写路径的，指挥室里 rb- 开头的那几行），现状和决定以简报为准。用户问“现在怎么样”“哪里不对”时，先读文档再答，结论先行，分清实测和文档写的。

{gates}证据级别不拔高，负面结果照实说。项目的事实和决定记进那个项目自己的 docs/。中文，简短。"""


def _home_prompt(home, library) -> str:
    return (f"项目的家：{home}。现状和决定以它的 docs/ 为准。" + (f"资料库（计划、数学、Lean）：{library}。" if library else ""))


def agent_prompt(agent, project_name, home, library, framework, brief=None, mode=None, charter=None) -> str:
    """这个 Agent 窗口的系统说明。规矩不来自页面。brief：没建家的那条线的简报（框架里的相对路径），现状和决定以它为准。
    mode、charter：这个项目签过字的授权书写的轨道和它的编号（没有授权书或者没签是 None：说法和以前一字不差）。"""
    head = f"这是 Auto-Agent 小镇指挥室里「{project_name}」的「{agent['name']}」窗口，一个项目一个 Agent 一段对话，长期接着用。用户是最高审核人，正看着这个终端。"
    if agent["kind"] == "subagent":
        record = f"- 这个窗口只读（改文件、跑命令都被禁了）：要记的告诉用户，{'去这条线别的窗口记进简报' if brief else '去项目主管窗口记'}。\n"
    elif brief:
        record = f"- 用户拍的板、出的结果写进简报 {brief} 对应的小节，并在变更记录那一节加一行；标“冻结”的小节要用户批准才改。回复末尾写“已记：…”。\n"
    else:
        record = "- 用户拍的板、出的结果，按项目 CLAUDE.md 和 project-docs skill 的规矩记进项目的 docs/，回复末尾写“已记：…”。\n"
    mode = mode if mode in MODE_NAMES else None
    if mode:
        where_charter = f"授权书在 {framework}/autopilot/charters/{charter}.json（只读），范围以它为准，开始之前读一遍。" if charter else ""
        driving = (f"- 引擎在驾驶这个项目（它叫醒的主管是另一段对话）：不另起引擎已经起的作业，不动它的 worker；起作业、续租、补跑只走冻结 runner 的固定动作，"
                   f"不出授权书写明的机器和卡。{where_charter}\n")
        ask = ("- 动手之前先用一两句话说要做什么、依据是什么；授权书范围内拿不准的，选一个站得住的做法做下去并记下理由，碰到红线才停下来问。\n" if mode == "auto" else
               "- 动手之前先用一两句话说要做什么、依据是什么；研究简报、Lean 陈述、投稿的事先问用户，其余拿不准的自己定并记下理由。\n")
        if brief and agent["kind"] != "subagent":
            record += f"- 自己定的事（「AI 自定」）也记进简报 {brief} 的变更记录，写明是 AI 自定、为什么、怎么撤回。\n"
    else:
        driving = "- 中台驾驶的协议（runner.json 的 driver 是 hub）：不另起作业，不动 worker。\n"
        ask = "- 动手之前先用一两句话说要做什么、依据是什么；方向拿不准就问，不猜。\n"
    rules = ("规矩：\n"
             f"{track_rule(mode)}"
             f"{driving}"
             "- 证据级别不拔高，负面结果照实说，不挑结果、不挑种子。\n"
             f"{record}"
             f"{ask}"
             "- 中文，简短。")
    where = _home_prompt(home, library)
    if agent["kind"] == "manager":
        return (f"{head}\n\n你是这个项目的主管：{agent['duty']}工作目录就是项目的家。{where}\n\n"
                f"框架在 {framework}（协议、账本、审计报告在 experiments/，中台任务的报告在 hub/reports/），要看的时候读。\n\n{rules}")
    how = (f"这个窗口的活用 Agent 工具调 {agent['id']} subagent（它只读）。" if agent["kind"] == "subagent"
           else f"这个窗口的活先用 Skill 工具加载 {agent['id']}，再照它做。")
    if brief:
        return (f"{head}\n\n只做这一步：{agent['duty']}{how}\n\n"
                f"工作目录是框架 Auto-Agent：skill、协议、账本、关卡脚本都在这里，冻结的 hook 照常。这条线还没有项目的家（用户定的：先只留简报），"
                f"现状和决定以研究简报 {brief} 为准：开始之前先读它，定过的不再重问。\n\n{rules}")
    return (f"{head}\n\n只做这一步：{agent['duty']}{how}\n\n"
            f"工作目录是框架 Auto-Agent：skill、协议、账本、关卡脚本都在这里，冻结的 hook 照常。{where}开始之前先读 {home}/CLAUDE.md、{home}/docs/NOW.md、{home}/docs/DECISIONS.md；定过的以 DECISIONS 为准，不再重问。\n\n{rules}")


def window_settings(agent, framework, read_dirs=()) -> dict:
    """这个窗口的 --settings：页面改不了。禁止规则挡模型运行批准脚本、读密钥；不在框架目录里开的窗口（项目主管、总管）加载不到框架的冻结 hook，
    这里带上（CLI 给 hook 的 CLAUDE_PROJECT_DIR 是工作目录，要改回框架），它们要看协议和审计报告，框架放行读；subagent 窗口只读。"""
    deny = [*town_chat.AGENT_TERM_DENY, f"Read(/{framework}/hub/secrets*)"]
    # 驾驶引擎那几样用文件工具也写不了：你给引擎的话（inbox）、代批的审查结论、授权书和签字记录、引擎的代码和政策、急停文件
    deny += [f"{tool}(/{framework}/{rel})" for rel in town_chat.AGENT_TERM_NO_WRITE for tool in ("Edit", "Write")]
    if agent["kind"] == "subagent":
        deny += ["Bash", "Edit", "Write", "NotebookEdit"]
    out = {"permissions": {"deny": deny}}
    if agent["kind"] == "manager":
        guard = f"CLAUDE_PROJECT_DIR={shlex.quote(str(framework))} python3 -I {shlex.quote(str(Path(framework) / 'tools' / 'protect_frozen.py'))}"
        out["hooks"] = {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [{"type": "command", "command": guard, "timeout": 10}]}]}
        out["permissions"]["allow"] = [f"Read(/{path}/**)" for path in (framework, *read_dirs)]
    return out


def first_words(agent, project_short, pid, brief=None, mode=None) -> str:
    """点“开始这一步”时打进输入框的第一句（只打字，回车用户按）。mode：签过字的授权书写的轨道，没有是 None（说法和以前一样）。"""
    what = f"协议 {pid}" if pid else "这个项目"
    if agent["kind"] == "manager":
        return f"先对账：读 docs/NOW.md、docs/LOG.md 和{what}的进度，告诉我现在到哪了、有没有文档落后的地方、下一步谁做。先别改文件。"
    read = f"先读简报 {brief}" if brief else "先读文档"
    head = f"接手 {project_short} 的{agent['name']}。" if brief else f"接手 {project_short} 的{agent['name']}（{what}）。"
    if mode == "auto":
        return f"{head}{read}和授权书，用一两句话说你打算做什么、依据是什么，然后直接做：授权书范围内的事自己定，记进「AI 自定」；碰到红线再问我。"
    if mode == "semi":
        return f"{head}{read}和授权书，用一两句话说你打算做什么、依据是什么，然后直接做：研究简报、Lean 陈述、投稿留给我定，其余自己定，记进「AI 自定」。"
    return f"{head}{read}，告诉我你打算做什么、依据是什么，我点头你再动手。"


# ---------- 读文字 ----------

def read_file(path, max_bytes=DOC_MAX_BYTES):
    """读一个普通文本文件；不是普通文件、太大、读不了都返回 None。O_NONBLOCK：换成 FIFO 也不会卡住线程。"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            return None
        return os.read(fd, max_bytes + 1).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def read_inside(base, rel, max_bytes=DOC_MAX_BYTES):
    """base 下的一个文件：真实路径要还在 base 里，名字不带 secret。返回 (文字, 修改时间) 或 (None, None)。"""
    if "secret" in str(rel).lower():
        return None, None
    real_base = Path(os.path.realpath(base))
    real = Path(os.path.realpath(real_base / rel))
    if not real.is_relative_to(real_base) or "secret" in str(real.relative_to(real_base)).lower():  # 链接指过去的也算
        return None, None
    text = read_file(real, max_bytes)
    if text is None:
        return None, None
    try:
        return text, os.stat(real).st_mtime
    except OSError:
        return None, None


def split_sections(text) -> dict:
    """## 标题 → 这一节的正文。标题只取括号前面的部分。代码块里的 # 不算。"""
    out, current, fence = {}, None, False
    for line in (text or "").splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        match = None if fence else re.match(r"^##[ \t]+(.+?)[ \t]*$", line)
        if match:
            current = re.split(r"[（(]", match.group(1), maxsplit=1)[0].strip()
            out.setdefault(current, [])
        elif current is not None:
            out[current].append(line)
    return {name: "\n".join(body).strip() for name, body in out.items()}


NOTHING = re.compile(r"^[-*\s]*(暂无|无|没有|none)[。.\s]*$", re.I)
DECISION_ENTRY = re.compile(r"^- \*\*(?P<id>[^*]+)\*\*(?: · (?P<date>\d{4}-\d{2}-\d{2}))?(?: · )?(?P<rest>.*)$")
LOG_HEAD = re.compile(r"^###\s+(?P<at>.+?)\s+·\s+(?:(?P<cat>[^：:]{1,6})[：:])?(?P<title>.*?)(?:（会话[^）]*）)?\s*$")


def parse_decisions(text) -> list:
    """DECISIONS.md 的条目：{group, id, date, summary, quote}。summary 是用户原话前面的那句话。"""
    groups = (("有效的决定", "在生效"), ("常设规则", "常设规则"), ("不做 / 否决过", "不做"))
    sections = split_sections(text)
    out = []
    for name, label in groups:
        for line in (sections.get(name) or "").splitlines():
            match = DECISION_ENTRY.match(line.strip())
            if not match:
                continue
            rest = match.group("rest")
            quote = re.search(r"「([^」]*)」", rest)
            summary = rest[:quote.start()] if quote else rest
            out.append({"group": label, "id": match.group("id"), "date": match.group("date"),
                        "summary": summary.strip(" 。·"), "quote": quote.group(1) if quote else None})
    return out


def parse_log(text, limit=MAX_LOG) -> list:
    """LOG.md 最新的几条：{at, category, title, body}。"""
    out, current = [], None
    for line in (text or "").splitlines():
        if line.startswith("### "):
            if len(out) >= limit:
                break
            match = LOG_HEAD.match(line)
            current = {"at": match.group("at") if match else "", "category": (match.group("cat") if match else "") or "",
                       "title": (match.group("title") if match else line[4:]).strip(), "body": []}
            out.append(current)
        elif current is not None and line.strip():
            current["body"].append(line)
    return [{**row, "body": "\n".join(row["body"])} for row in out]


def parse_now(text) -> dict:
    """NOW.md：抬头那几行和常用的几节（原样的 Markdown，由页面渲染）。"""
    sections = split_sections(text)
    head = {}
    for line in (text or "").splitlines():
        if line.startswith("## "):
            break
        for label, name in (("最后更新：", "updated"), ("待你处理：", "yours"), ("机器：", "machines")):
            if line.startswith(label):
                head[name] = line[len(label):].strip()
    def body(name):
        value = sections.get(name) or ""
        return "" if NOTHING.match(value) else value
    return {**head, "one_liner": body("一句话"), "running": body("在跑"), "results": body("最新结果"), "asks": body("等你拍板"),
            "next": body("下一步"), "risks": body("风险与止损"), "sessions": body("会话分工")}


def brief_field(text, name):
    match = re.search(rf"^- {name}[：:][ \t]*(.+?)[ \t]*$", text or "", re.M)
    return match.group(1) if match else None


def brief_section(text, *names) -> str:
    """简报里的一小节（### 或 ## 开头、标题含这个名字），原样的 Markdown。"""
    for name in names:
        match = re.search(rf"^(#{{2,3}})[ \t]+[^\n]*{re.escape(name)}[^\n]*\n(.*?)(?=^#{{2,3}}[ \t]|\Z)", text or "", re.M | re.S)
        if match and match.group(2).strip():
            return match.group(2).strip()
    return ""


def audit_sections(text) -> dict:
    """audit.md：{conclusion, at, checks[{ok, text}], experiments{实验编号: 这一节的 Markdown}}。"""
    out = {"conclusion": None, "at": None, "checks": [], "experiments": {}}
    current = None
    for line in (text or "").splitlines():
        match = re.match(r"^##[ \t]+(.+?)[ \t]*$", line)
        if match:
            current = match.group(1)
            if current != "检查":
                out["experiments"][current] = []
            continue
        if current is None:
            found = re.match(r"^- 结论[：:]\s*(.+)$", line)
            if found:
                out["conclusion"] = found.group(1).strip()
            found = re.match(r"^- 审计时间[：:]\s*(.+)$", line)
            if found:
                out["at"] = found.group(1).strip()
        elif current == "检查":
            found = re.match(r"^- \[(通过|失败|未通过|提醒)\]\s*(.+)$", line)
            if found:
                out["checks"].append({"ok": found.group(1) == "通过", "text": found.group(2)})
        else:
            out["experiments"][current].append(line)
    out["experiments"] = {name: "\n".join(body).strip() for name, body in out["experiments"].items()}
    return out


def parse_moment(value):
    """ISO 时间（带不带时区都行）→ datetime；不合法返回 None。"""
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def current_station(rows):
    """现在这一站：卡住的最要紧，其次在做的，再次等人、排着的，都没有才是下一个没轮到的。不能按顺序取第一个没过的：
    简报状态行改成“修改中”，生产断了就被盖住了。"""
    for wanted in (("blocked",), ("active", "unsure"), ("wait", "todo", "queue")):
        row = next((r for r in rows if r["state"] in wanted), None)
        if row:
            return row
    return next((r for r in rows if r["state"] not in PASSED), rows[-1])


def clamp_int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def worker_view(worker, local) -> dict:
    return {"job": worker.get("job"), "card": clamp_int(worker.get("card")), "alive": worker.get("alive") is True, "state": worker.get("state"),
            "finished": clamp_int(worker.get("finished")), "reason": worker.get("reason"),
            "started_at": local(worker.get("started_at")), "ended_at": local(worker.get("ended_at"))}


# ---------- 服务器上的进度 ----------

class ProtocolWatch:
    """后台线程：定时跑协议 runner 的 status（只读 ssh，不花额度）。跑完了放慢。失败保留上一次的数据，并数连续失败了几次。"""

    def __init__(self, root, pid, env_fn, now_fn, command=None, fast=FAST_S, slow=SLOW_S, timeout=STATUS_TIMEOUT_S):
        self.root, self.pid, self.env_fn, self.now_fn = str(root), pid, env_fn, now_fn
        self.argv = list(command) if command else ["/bin/bash", f"experiments/{pid}/runner/remote.sh", "status"]
        self.fast, self.slow, self.timeout = fast, slow, timeout
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._proc = None
        self._state = {"status": None, "ok": None, "error": None, "checked_at": None, "seen_at": None, "changed_at": None, "fails": 0}

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name=f"town-watch-{self.pid}", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3)

    def poke(self) -> None:
        """马上再看一次（点完急停）。"""
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001  一轮出错不影响下一轮
                self._finish(False, f"看进度出错：{type(exc).__name__}")
            self._wake.wait(self._interval())
            self._wake.clear()

    def _interval(self) -> float:
        status = self.view()["status"] or {}
        progress = status.get("progress") or {}
        idle = not any(isinstance(w, dict) and w.get("alive") for w in status.get("workers") or [])
        return self.slow if idle and progress.get("total") and progress.get("done") == progress.get("total") else self.fast

    def poll_once(self) -> None:
        try:
            proc = subprocess.Popen(self.argv, cwd=self.root, env=self.env_fn(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, start_new_session=True)
        except OSError as exc:
            self._finish(False, f"运行不了 runner：{exc.strerror or exc}")
            return
        self._proc = proc
        try:
            out, err = proc.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate(timeout=2)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
            self._finish(False, f"超过 {self.timeout:g} 秒没回话")
            return
        finally:
            self._proc = None
        if proc.returncode != 0:
            lines = [ln.strip() for ln in err.decode("utf-8", errors="replace").splitlines() if ln.strip() and not ln.startswith("**")]
            self._finish(False, lines[-1][:300] if lines else f"退出码 {proc.returncode}")
            return
        try:
            data = json.loads(out.decode("utf-8", errors="replace"))
        except ValueError:
            self._finish(False, "runner 的输出不是 JSON")
            return
        if not isinstance(data, dict) or not isinstance(data.get("progress"), dict):
            self._finish(False, "runner 的输出里没有进度")
            return
        self._finish(True, None, data)

    def _finish(self, ok, error, status=None) -> None:
        with self._lock:
            at = self.now_fn().isoformat(timespec="seconds")
            self._state.update(ok=ok, error=error, checked_at=at, fails=0 if ok else self._state["fails"] + 1)
            if status is not None:
                before = (self._state["status"] or {}).get("progress") or {}
                if self._state["status"] is None or before.get("done") != status["progress"].get("done"):
                    self._state["changed_at"] = at
                self._state.update(status=status, seen_at=at)

    def view(self) -> dict:
        with self._lock:
            return dict(self._state)


# ---------- 引擎接手之后怎么说 ----------

# 原来等别人接的那一步（put(..., relay=…)），归引擎驾驶之后是谁的事
RELAY = {
    "start": "起作业归引擎（主管走冻结 runner 的固定动作，不出授权书写明的机器和卡）",
    "runner": "runner 归引擎的主管配（自动，不出授权书写明的机器和卡）",
    "trouble": "引擎会叫醒主管诊断：环境原因就续租补跑，代码原因就修了重跑",
    "audit": "引擎自己拉账本、跑审计（不调模型），再把结果交给主管",
    "figure": "画图、核对、写论文归引擎的主管",
    "station": "这一步归引擎的主管",
}
ENGINE_TONE = {"active": "live", "queue": "queue", "wait": "wait", "blocked": "bad", "later": "idle"}
ENGINE_TONES = ("live", "ok", "queue", "wait", "bad", "unsure", "idle")


def clock(value, now) -> str:
    """ISO 时间 → 今天的写 HH:MM，别的日子写 MM-DD HH:MM；认不出来返回空的。"""
    moment = parse_moment(value) if value else None
    if moment is None:
        return ""
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return f"{moment:%H:%M}" if moment.date() == now.date() else f"{moment:%m-%d %H:%M}"


def engine_now(pilot, drive, now, clean) -> dict:
    """归引擎驾驶的项目现在谁在接：{state（工位的状态）, who, text（一句话）, next}。只照看板说；引擎没在跑就说没人接。"""
    row = pilot["row"] if isinstance(pilot.get("row"), dict) else {}
    state = row.get("state")
    turn = row.get("turn") if isinstance(row.get("turn"), dict) else None
    wake = row.get("next_wake") if isinstance(row.get("next_wake"), dict) else None
    asks = [a for a in row.get("asks") or [] if isinstance(a, dict)] if isinstance(row.get("asks"), list) else []
    blocking = [a for a in asks if a.get("blocking") is True]
    if not drive["alive"]:
        beat = clock(drive.get("heartbeat_at"), now)
        return {"state": "blocked", "who": "你（看一眼引擎）", "next": "终端里运行 python3 autopilot/engine.py status",
                "text": f"但引擎没在跑（{'最后心跳 ' + beat if beat else '没有心跳'}）：现在没人接"}
    if pilot.get("paused") or state == "paused":
        return {"state": "wait", "who": "你", "next": "在悬浮岛点恢复", "text": "引擎暂停着：你恢复之后才接"}
    if turn is not None:
        minutes = int(turn["elapsed_s"] // 60) if isinstance(turn.get("elapsed_s"), (int, float)) and not isinstance(turn.get("elapsed_s"), bool) else None
        reason = clean(str(turn.get("reason") or ""), 80)
        bits = "，".join(x for x in (reason, f"已 {minutes} 分钟" if minutes is not None else "") if x)
        return {"state": "active", "who": "引擎（主管）", "next": None, "text": "引擎这一轮在做" + (f"（{bits}）" if bits else "")}
    if state == "held":
        until = clock((drive.get("engine") or {}).get("hold_until"), now)
        return {"state": "queue", "who": "引擎", "next": None, "text": f"会话额度用完了，{until + ' ' if until else ''}恢复后引擎自动续上"}
    if state == "failing":
        return {"state": "blocked", "who": "你（看一眼引擎）", "next": "在悬浮岛看这个项目最近几轮", "text": "引擎连续几轮没跑成，过一阵再试"}
    if state == "waiting_user" or blocking:
        count = len(blocking) or len(asks)
        return {"state": "wait", "who": "你", "next": "去待办里答", "text": f"引擎在等你定{f' {count} 件' if count else '一件'}事（红线问题，或者这条轨道留给你批的）"}
    if state == "waiting_gate":
        return {"state": "active", "who": "引擎（代批审查）", "next": None, "text": "代批审查中"}
    if state == "done":
        return {"state": "later", "who": "引擎", "next": None, "text": "主管报告这个项目做完了，引擎不再排新的一轮"}
    if wake is not None and wake.get("at"):
        reason = clean(str(wake.get("reason") or ""), 80)
        return {"state": "queue", "who": "引擎", "next": None, "text": f"引擎会接：下一次叫醒 {clock(wake['at'], now)}" + (f"（{reason}）" if reason else "")}
    return {"state": "queue", "who": "引擎", "next": None, "text": "引擎会接：还没排下一次叫醒，到兜底时间会叫醒一轮"}


# ---------- 指挥室 ----------

class ControlRoom:
    def __init__(self, town, clean, status_command=None):
        self.town = town
        self.root = town.root
        self.clean = clean
        self.status_command = status_command  # 测试用：协议编号 → 命令行
        self.watches = {}
        self._lock = threading.Lock()
        self._summary = None

    def md(self, text, limit):
        """要按 Markdown 画的文字：再藏一层本机链接（SPEC 8.1）。文档里写的 [结果](http://127.1:9999/) 能点，点出去会带上配对 cookie。"""
        return self.clean(town_chat.scrub_reply(text or ""), limit)

    # ----- 轮询 -----

    def stop(self) -> None:
        with self._lock:
            watches, self.watches = list(self.watches.values()), {}
        for watch in watches:
            watch.stop()

    def _env(self) -> dict:
        chat = self.town.chat
        return town_chat.terminal_env(chat.env_extra if chat is not None else None)

    def _may_poll(self, host) -> bool:
        if not self.town.remote_allowed or not isinstance(host, str):
            return False
        return host == self.town.remote_host or host in self.town._probe_hosts()

    def _runner(self, pid) -> dict:
        """协议的 runner.json；没有 runner 的（本地实验或跑在别处的）返回空。"""
        return self.town.files.get(self.root / "experiments" / pid / "runner" / "runner.json", town_read_json, {}) or {}

    def sync(self, protocols) -> None:
        """按现在的批准记录、runner 和 probe.json 起停轮询：协议批准、你在待办里点了开关，下一次刷新就生效。"""
        wanted = {}
        for proto in protocols:
            runner = proto["runner"]
            if runner.get("active") is True and proto["entry"] and self._may_poll(runner.get("host")):
                wanted[proto["id"]] = True
        with self._lock:
            for pid in [p for p in self.watches if p not in wanted]:
                self.watches.pop(pid).stop()
            for pid in wanted:
                if pid not in self.watches:
                    command = self.status_command(pid) if self.status_command else None
                    watch = ProtocolWatch(self.root, pid, self._env, self.town.now_fn, command=command)
                    self.watches[pid] = watch
                    watch.start()

    def _local(self, value):
        """服务器给的时间（带时区）→ 本机时间，页面都按本机时间算。不带时区的原样。"""
        moment = parse_moment(value) if value else None
        if moment is None:
            return None
        if moment.tzinfo is not None:
            moment = moment.astimezone(self.town.portfolio.local_tz).replace(tzinfo=None)
        return moment.isoformat(timespec="seconds")

    def _live(self, pid) -> dict:
        """这条协议服务器上的状态：{source: live | watch | fetched | None, ok, error, checked_at（最后真看到的时间）, fails, status, changed_at}。
        live 是小镇自己刚看的；小镇没在看（probe.json 没开）时，取中台盯进度写的和上次拉账本拷回的里新的那份。"""
        with self._lock:
            watch = self.watches.get(pid)
        view = watch.view() if watch else None
        if view and view["status"]:
            return {"source": "live", "ok": view["ok"], "error": view["error"], "fails": view["fails"], "status": view["status"],
                    "checked_at": self._local(view["seen_at"]), "changed_at": view["changed_at"]}
        out = {"source": None, "ok": view["ok"] if view else None, "error": view["error"] if view else None,
               "checked_at": None, "fails": view["fails"] if view else 0, "status": None, "changed_at": None}
        found = []
        watched = self.town.files.get(self.root / "hub" / "state" / "watch" / f"{pid}.json", town_read_json, None)
        if isinstance(watched, dict) and isinstance(watched.get("status"), dict):
            told = watched.get("told") if isinstance(watched.get("told"), dict) else {}
            found.append({**out, "source": "watch", "status": watched["status"], "checked_at": self._local(watched.get("checked_at")), "changed_at": told.get("changed_at"),
                          "fails": watched.get("fails") or 0, "ok": not watched.get("fails"), "error": watched.get("error")})
        fetched = self.town.files.get(self.root / "experiments" / pid / "control" / "status.json", town_read_json, None)
        if isinstance(fetched, dict) and isinstance(fetched.get("progress"), dict):
            found.append({**out, "source": "fetched", "status": fetched, "checked_at": self._local(fetched.get("checked_at"))})
        return max(found, key=lambda row: row["checked_at"] or "") if found else out

    # ----- 协议和项目 -----

    def _rooms(self) -> dict:
        rooms = self.town.chat.rooms() if self.town.chat is not None else []
        return {room["key"]: room for room in rooms}

    def _protocols(self) -> list:
        """批准过的和写好还没批的协议（示例协议不算）：[{id, spec, entry, runner, room}]。"""
        folder = self.root / "experiments"
        manifest = self.town.files.get(folder / "approved_protocols.json", town_read_json, {}) or {}
        entries = {e["id"]: e for e in manifest.get("protocols") or [] if isinstance(e, dict) and isinstance(e.get("id"), str)} if isinstance(manifest, dict) else {}
        rooms = self._rooms()
        real = {os.path.realpath(room["cwd"]): key for key, room in rooms.items()}
        out = []
        try:
            names = sorted(entry.name for entry in os.scandir(folder) if entry.is_dir() and PID_RE.match(entry.name))
        except OSError:
            return out
        for pid in names:
            spec = self.town.files.get(folder / pid / "protocol.json", town_read_json, None)
            if not isinstance(spec, dict):
                continue
            entry = entries.get(pid)
            if entry and "示例" in str(entry.get("approved_by") or ""):
                continue
            home = hubtasks.project_home(self.root, pid)
            room = real.get(os.path.realpath(home)) if home else None
            out.append({"id": pid, "spec": spec, "entry": entry, "runner": self._runner(pid), "room": room or FRAMEWORK_ROOM})
        return out

    def _rules_for(self, pid, rules) -> list:
        return [r for r in rules.values() if pid in ((r.get("when") or {}).get("subjects") or [])]

    def _tasks_for(self, pid) -> list:
        return [row for row in hubtasks.read_tasks(self.root) if row.get("subject") == pid]

    def _next_fetch(self, state):
        """下一次每晚拉账本：{name, at, seconds}。"""
        for schedule in state.get("schedules") or []:
            if schedule.get("event_type") == "nightly.fetch" and schedule.get("next_run"):
                return {"at": schedule["next_run"], "seconds": schedule.get("seconds_to_next")}
        return None

    def _watching(self) -> dict:
        """中台在不在盯进度（补丁 watch-runs）：脚本在，且最近 15 分钟跑过（它每次跑都碰一下心跳文件）。"""
        installed = (self.root / "hub" / "watch_runs.py").is_file()
        try:
            last = os.stat(self.root / "hub" / "state" / "watch" / "heartbeat").st_mtime
        except OSError:
            last = None
        fresh = last is not None and time.time() - last < WATCH_FRESH_S
        hub_code = read_file(self.root / "hub" / ("hub" + ".py")) or ""  # 不走 FileCache：它按路径缓存，这个文件已经缓存成别的解析结果了
        return {"installed": installed, "fresh": fresh, "threaded": "def watch_loop" in hub_code, "at": iso_time(last)}

    # ----- 一条协议的流水线 -----

    def _protocol_line(self, proto, state, project, pilot=None, drive=None) -> dict:
        """pilot、drive：这个项目的授权书和引擎现在的样子（town/autopilot.py 的 drive）；没有授权书是 None，下面的说法和以前一样。"""
        pid, spec, entry, runner = proto["id"], proto["spec"], proto["entry"], proto["runner"]
        t = self.clean
        now = self.town.now_fn()
        experiment = next((e for e in state.get("experiments") or [] if e.get("id") == pid), {})
        brief_rel = spec.get("brief") if isinstance(spec.get("brief"), str) else None
        brief_text = read_inside(self.root, brief_rel)[0] if brief_rel and re.fullmatch(r"research/briefs/[\w.-]+\.md", brief_rel) else None
        slug = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", Path(brief_rel).stem) if brief_rel else pid
        rules = hubtasks.read_rules(self.root)
        own_rules = self._rules_for(pid, rules)
        tasks = self._tasks_for(pid)
        kinds = {r.get("name"): r.get("kind") for r in own_rules}
        model_tasks = [row for row in tasks if kinds.get(row.get("rule")) == "claude"]
        check_tasks = [row for row in tasks if kinds.get(row.get("rule")) == "checks"]
        open_cards = {card.get("task_id"): card for card in (state.get("decisions") or {}).get("open") or []}
        live = self._live(pid)
        status = live.get("status") or {}
        progress = status.get("progress") if isinstance(status.get("progress"), dict) else {}
        workers = [worker_view(w, self._local) for w in status.get("workers") or [] if isinstance(w, dict)]
        alive = [w for w in workers if w["alive"]]
        ledger = (experiment.get("ledger") or {}).get("final") or {}
        total = clamp_int(progress.get("total")) or clamp_int(experiment.get("expected_final_runs")) or 0
        done = clamp_int(progress.get("done"))
        failed = clamp_int(progress.get("failed"))
        known = done is not None  # 服务器算出来的进度
        if not known:  # 没有 runner 的协议，或者服务器算不出来：只能看拷回本机的账本
            done, failed = clamp_int(ledger.get("success")) or 0, clamp_int(ledger.get("failed")) or 0
        # 有 runner 的协议只信服务器算的：本机账本里可能有被取代的旧代码运行，凑够数不等于跑完
        finished = bool(total) and done >= total and not alive and (known or not runner)
        ended_at = max((w["ended_at"] for w in workers if w["ended_at"]), default=None) if finished else None
        seen = parse_moment(live.get("checked_at"))
        age = (now - seen).total_seconds() if seen else None
        stale = (live.get("source") != "live" and (age is None or age > STALE_S)) or (live.get("fails") or 0) >= FAILS_UNSURE
        rate = None
        if alive and done and done >= 3:
            starts = [parse_moment(w["started_at"]) for w in workers if w["started_at"]]
            at = seen or now
            if starts and (at - min(starts)).total_seconds() > 0:
                rate = done / (at - min(starts)).total_seconds()
        eta = (total - done) / rate if rate else None
        # 进程还活着，进度却很久没动：可能卡住了（NFS 挂住、dataloader 死锁），也可能这个运行就是长
        changed = parse_moment(live.get("changed_at"))
        quiet = (seen - changed).total_seconds() if seen and changed and alive else None
        typical = len(workers) / rate if rate else None
        stuck = quiet is not None and quiet > (max(STUCK_MIN_S, STUCK_FACTOR * typical) if typical else STUCK_UNKNOWN_S)
        stations = {}

        def put(sid, state_name, note, source, **extra):
            stations[sid] = {"state": state_name, "note": t(note, 300), "source": source, **extra}

        # 定题
        brief_state = brief_field(brief_text, "状态") if brief_text else None
        brief_ok = bool(brief_state) and brief_state.startswith(BRIEF_DONE)
        if brief_text is None:
            put("brief", "wait", "协议写的简报读不到", "简报文件", gate={"passed": False})
        else:
            put("brief", "done" if brief_ok else "wait", f"简报：{brief_state or '状态没写'}", "简报文件的状态行",
                who=None if brief_ok else "你", gate={"passed": brief_ok, "at": brief_field(brief_text, "批准日期")}, docs=[f"brief:{pid}"],
                **({} if brief_ok else {"relay": "brief"}))

        # 情报
        refs, _ = read_inside(self.root, f"research/{slug}/literature/refs.txt")
        if refs is not None:
            count = sum(1 for line in refs.splitlines() if line.strip() and not line.startswith("#"))
            put("lit", "done", f"核实过的文献 {count} 条", f"research/{slug}/literature/refs.txt")
        elif brief_section(brief_text, "相关工作"):
            put("lit", "external", "流程外：简报里写了相关工作，没走 lit-scan，引用没走 check_refs", "简报")
        else:
            put("lit", "later", "这条线还没做", "没有文献文件")

        # 理论：陈述批准记录里写了这条线的才算走了关卡；项目自证的照实写
        lean = (project or {}).get("lean") if isinstance((project or {}).get("lean"), dict) else {}
        theory = any(isinstance(line, dict) and line.get("track") == "theory" for line in (project or {}).get("lines") or [])
        statements = (self.town.files.get(self.root / "lean" / "approved.json", town_read_json, {}) or {}).get("statements") or []
        ours = [s for s in statements if isinstance(s, dict) and slug in json.dumps(s, ensure_ascii=False)]
        if ours:
            put("math", "done", f"批准过的陈述 {len(ours)} 个", "lean/approved.json", gate={"passed": True})
        elif theory:
            put("math", "external", f"流程外：项目自证，没走陈述批准（过了 Lean 关卡的 {lean.get('gate_passed') or 0} 个）", "登记和采集器", gate={"passed": False, "outside": True})
        else:
            put("math", "skip", "这条线没有要证的定理", "没有 Lean 工程")

        # 立约
        sha = hashlib.sha256((self.root / "experiments" / pid / "protocol.json").read_bytes()).hexdigest() if entry else None
        tampered = bool(entry) and sha != entry.get("sha256")
        n_exp = len([e for e in spec.get("experiments") or [] if isinstance(e, dict)])
        if not entry:
            put("protocol", "wait", f"协议写好了（{n_exp} 个实验、{total} 次运行），等你批准", "批准记录里没有", who="你", gate={"passed": False}, docs=[f"protocol:{pid}"],
                relay="gate", fact=f"协议写好了（{n_exp} 个实验、{total} 次运行）")
        elif tampered:
            put("protocol", "blocked", "批准之后协议文件被改过：审计会判不通过，先查是谁改的", "哈希和批准记录对不上", who="你", gate={"passed": True}, docs=[f"protocol:{pid}"])
        else:
            history = len(entry.get("history") or [])
            by = str(entry.get("approved_by") or "")
            # 代批不是你的批准：照实写成引擎代批
            how = f"引擎代批（{by}，不是你本人批的）{entry.get('approved_at')}" if by.startswith("delegate:") else f"{entry.get('approved_by')} {entry.get('approved_at')} 批准"
            put("protocol", "done", f"{n_exp} 个实验、{total} 次运行，{how}{f'（改过 {history} 次后重批）' if history else ''}", "批准记录，哈希一致",
                gate={"passed": True, "at": entry.get("approved_at"), "by": entry.get("approved_by"), "delegate": by.startswith("delegate:")}, docs=[f"protocol:{pid}"])

        # 生产
        start_card = next((row for row in model_tasks if row.get("id") in open_cards), None)
        start_now = next((row for row in model_tasks if row.get("status") in ("queued", "running")), None)
        start_last = model_tasks[0] if model_tasks else None
        run_extra = {"tasks": [row["id"] for row in model_tasks]}
        try:
            proto_mtime = os.stat(self.root / "experiments" / pid / "protocol.json").st_mtime
        except OSError:
            proto_mtime = None
        proto_age = now.timestamp() - proto_mtime if proto_mtime else None
        if not entry:
            put("run", "later", "批准之后才起", "批准记录")
        elif finished:
            put("run", "done", f"{done}/{total} 跑完，失败 {failed or 0} 个" + (f"，{len(workers)} 个 worker 都正常退出" if workers else ""), self._source_label(live), ended_at=ended_at, **run_extra)
        elif start_card is not None:
            put("run", "wait", f"等你回中台卡片：要不要开跑（任务 #{start_card['id']}）", "中台卡片", who="你", relay="start",
                fact=f"中台按旧规则推过一张开跑的卡片（任务 #{start_card['id']}），不用回", **run_extra)
        elif start_now is not None:
            put("run", "active", f"中台的模型任务正在起作业（#{start_now['id']}）", "中台任务", who="中台", **run_extra)
        elif not runner:
            put("run", "unsure", f"这条协议没有 runner，中台不管它跑到哪。本机账本 {done}/{total}", "本机账本", who="会话", relay="runner",
                fact=f"这条协议还没有 runner。本机账本 {done}/{total}", **run_extra)
        elif progress.get("error"):  # 比如服务器上账本的哈希链坏了
            put("run", "unsure", f"服务器算不出进度：{t(str(progress['error']), 200)}。本机账本 {done}/{total}，不能当成跑完", self._source_label(live), who="你", **run_extra)
        elif alive and stale:
            why = f"连不上服务器（{t(live.get('error') or '', 120)}）" if live.get("ok") is False else "小镇和中台最近都没看过这台机器"
            put("run", "unsure", f"上次看到 {done}/{total}、{len(alive)} 个 worker 在跑，现在看不到：{why}", f"{self._source_label(live)}，{live.get('checked_at') or '时间不明'}", who="等能看到", **run_extra)
        elif alive and stuck:
            hours = quiet / 3600
            pace = f"（平均每个约 {typical / 60:.0f} 分钟）" if typical else ("（一个都还没跑完，还不知道一个运行要多久：长训练的头一个运行常常就要这么久）" if not done else "")
            put("run", "unsure", f"{done}/{total}，{len(alive)} 个 worker 还活着，但 {hours:.1f} 小时没有新的运行跑完{pace}：可能卡住了，也可能这个运行就是长", self._source_label(live), who="你看一眼", **run_extra)
        elif alive:
            cards = "、".join(str(w["card"]) for w in alive if w["card"] is not None)
            bits = [f"{done}/{total}", f"失败 {failed or 0} 个", f"{len(alive)} 个 worker 在跑" + (f"（卡 {cards}）" if cards else "")]
            put("run", "active", "，".join(bits), self._source_label(live), who="服务器上的 worker", eta_s=eta, **run_extra)
        elif workers:
            reasons = "；".join(sorted({f"{w['job']}：{w['reason']}" for w in workers if w["reason"]}))[:200]
            put("run", "blocked", f"断了：{done}/{total}，失败 {failed or 0} 个，没有活的 worker，卡空着。{reasons}", self._source_label(live), who="你", relay="trouble",
                fact=f"断了：{done}/{total}，失败 {failed or 0} 个，没有活的 worker，卡空着。{reasons}", **run_extra)
        elif start_last is not None:
            status_name = start_last.get("status")
            if status_name in ("failed", "skipped", "unknown"):
                put("run", "blocked", f"中台任务 #{start_last['id']} 没起来：{start_last.get('summary') or status_name}", "中台任务", who="你", relay="start",
                    fact=f"迁移之前的中台任务 #{start_last['id']} 没起来", **run_extra)
            elif status_name == "rejected":
                put("run", "wait", f"你拒绝了开跑（任务 #{start_last['id']}）。要跑得重发一次事件", "中台任务", who="你", relay="start",
                    fact=f"迁移之前你拒绝过中台的开跑卡片（任务 #{start_last['id']}）", **run_extra)
            elif live.get("source") is None:
                why = f"连不上（{t(live.get('error') or '', 120)}）" if live.get("ok") is False else "小镇还没看到"
                put("run", "unsure", f"中台任务 #{start_last['id']} 结束了，服务器上的进度{why}", "中台任务", who="等能看到", **run_extra)
            else:  # 中台任务做完了，服务器上一个 worker 都没有：多半准入没过，模型照规矩写报告退出了
                put("run", "blocked", f"中台任务 #{start_last['id']} 结束了，服务器上没有 worker：多半准入没过。看它的报告", "中台任务和服务器", who="你", docs=[f"report:{start_last['id']}"],
                    relay="start", fact=f"迁移之前的中台任务 #{start_last['id']} 结束了，服务器上没有 worker", **run_extra)
        elif runner.get("driver") != "hub":
            put("run", "unsure", f"这条协议不归中台（driver：{runner.get('driver') or '没写'}）。{done}/{total}", self._source_label(live), who="会话", relay="start",
                fact=f"服务器上还没有 worker，{done}/{total}", **run_extra)
        elif not any(r.get("kind") == "claude" for r in own_rules):
            put("run", "blocked", "批准了，但中台没有规则接手这条协议：什么都不会自动发生", "hub/rules.json", who="Claude 写规则补丁，你打", relay="start",
                fact="批准了，服务器上还没有 worker", **run_extra)
        elif proto_age is not None and proto_age > NO_TASK_S:
            put("run", "blocked", "批准一阵子了，中台一直没派任务：事件可能在规则打上之前就发了，要重发", "没有任务记录", who="你", relay="start",
                fact="批准了，服务器上还没有 worker", **run_extra)
        else:
            put("run", "queue", "刚批准，中台马上派任务", "没有任务记录", who="中台", relay="start", fact="刚批准", **run_extra)
        if live.get("ok") is False and stations["run"]["state"] not in ("done", "unsure"):
            stations["run"]["warn"] = f"连不上服务器（{t(live.get('error') or '', 120)}），下面是上一次看到的"

        # 验收：audit.md 比跑完早的不算（夜审对没跑完的协议也会写一份）
        audit_text, audit_mtime = read_inside(self.root, f"experiments/{pid}/audit.md")
        audit = audit_sections(audit_text) if audit_text else None
        audit_at = self._local(audit["at"]) if audit and audit["at"] else None
        audit_moment = parse_moment(audit_at) or (datetime.datetime.fromtimestamp(audit_mtime) if audit_mtime else None)
        ended_moment = parse_moment(ended_at)
        # 夜审对没跑完的协议也会写一份：比跑完早的不算；比批准（协议文件的修改时间）早的也不算，那是重批之前的。钟可能差几分钟，留余量
        audit_fresh = bool(audit) and audit_moment is not None and (ended_moment is None or (audit_moment - ended_moment).total_seconds() >= -CLOCK_SLACK_S) \
            and (proto_mtime is None or audit_mtime is None or audit_mtime >= proto_mtime - CLOCK_SLACK_S)
        closing_now = next((row for row in check_tasks if row.get("status") in ("queued", "running")), None)
        closing_last = check_tasks[0] if check_tasks else None
        hub_alive = (state.get("hub") or {}).get("alive")
        fetch = self._next_fetch(state)
        watching = self._watching()
        if closing_now is not None:
            put("audit", "active", f"中台正在拉账本、审计（#{closing_now['id']}）", "中台任务", who="中台")
        elif audit_fresh and finished:
            passed = audit["conclusion"] == "通过"
            put("audit", "done" if passed else "blocked", f"审计{audit['conclusion'] or '没写结论'}（{audit_at or '时间没写'}）", "audit.md", who=None if passed else "你", docs=[f"audit:{pid}"], audit_at=audit_at)
        elif finished and runner.get("driver") != "hub":
            put("audit", "todo", "跑完了，还没审计：这条协议不归中台，要人跑 audit_runs", "没有 audit.md", who="没人接", relay="audit", fact="跑完了，还没审计")
        elif finished and closing_last is not None and closing_last.get("status") in ("failed", "unknown", "skipped", "rejected", "done") \
                and (ended_moment is None or (parse_moment(closing_last.get("ended_at") or closing_last.get("created_at")) or ended_moment) >= ended_moment):
            why = closing_last.get("summary") or closing_last.get("status")
            put("audit", "blocked", f"收尾任务 #{closing_last['id']} 结束了，没有新的审计报告：{why}", "中台任务", who="你", relay="audit",
                fact=f"跑完了；中台的收尾任务 #{closing_last['id']} 结束了，没有新的审计报告")
        elif finished and not any(r.get("kind") == "checks" for r in own_rules):
            put("audit", "blocked", "跑完了，但中台没有收尾规则：不会自动拉账本、审计", "hub/rules.json", who="Claude 写规则补丁，你打", relay="audit", fact="跑完了，还没审计")
        elif finished and hub_alive is False:
            put("audit", "blocked", "跑完了，但中台没在跑：不会自动拉账本、审计", "launchctl", who="你", relay="audit",
                fact="跑完了，还没审计；中台没在跑（发现跑完靠它盯进度，引擎兜底的那一轮也会发现）")
        elif finished:
            how = "中台盯着，5 分钟内自动拉账本、审计" if watching["fresh"] else "等中台今晚拉账本：发现跑完就自动审计"
            put("audit", "queue", how, "每晚拉账本的定时", who="中台", next_at=None if watching["fresh"] else (fetch or {}).get("at"), relay="audit", fact="跑完了，还没审计")
        else:
            put("audit", "later", "全部跑完才审计", "还没跑完")

        # 成图
        figures = []
        try:
            figures = [e.name for e in os.scandir(self.root / "experiments" / pid / "figures") if e.is_file() and not e.name.startswith(".")]
        except OSError:
            pass
        audited = stations["audit"]["state"] == "done"
        if figures:
            put("figure", "done", f"{len(figures)} 个文件", f"experiments/{pid}/figures/")
        elif audited and runner.get("active") is True:
            put("figure", "todo", "审计过了，图还没人画：开“关键图”窗口", "没有图文件", who="没人接", relay="figure", fact="审计过了，还没有图")
        elif audited:
            put("figure", "later", "审计过了，这条协议不归中台接着做：要图就开“关键图”窗口", "没有图文件", relay="figure", fact="审计过了，还没有图")
        else:
            put("figure", "later", "审计通过之后画", "还没审计")

        # 成品
        draft = self.root / "paper" / slug / "main.tex"
        papers = [p for p in (project or {}).get("papers") or [] if isinstance(p, dict) and not p.get("dormant")]
        if draft.is_file():
            put("paper", "active", f"paper/{slug}/main.tex 有初稿", "文件")
        elif papers:
            paper = papers[0]
            pages = f"正文 {paper.get('pages_main')} 页，上限 {paper.get('page_limit')}" if paper.get("pages_main") else "还没构建"
            put("paper", "external", f"流程外：{paper.get('writer') or '会话'}在写（{pages}）", "论文体检（采集器）")
        else:
            put("paper", "later", "还没开始", "没有论文目录")

        # 交付
        put("submit", "later", "投稿只有你能定", "人工节点", gate={"passed": False})

        self._takeover(stations, pilot, drive, pid)  # 归引擎驾驶的项目：等别人接的那几步照引擎现在的状态说
        rows = []
        for station in STATIONS:
            rows.append({"id": station["id"], "name": station["name"], "what": station["what"], "gate_name": station.get("gate"), **stations[station["id"]]})
        current = current_station(rows)
        return {
            "id": pid, "kind": "protocol", "title": t(spec.get("title") or pid, 200), "driver": runner.get("driver"),
            "stations": rows, "current": current["id"],
            "status": self._line_status(rows, current, stations, fetch, watching, done, total, failed, finished),
            "live": {"source": live.get("source"), "ok": live.get("ok"), "error": t(live.get("error") or "", 200) or None, "checked_at": live.get("checked_at"), "fails": live.get("fails"), "stale": stale,
                     "host": runner.get("host"), "progress": {"total": total, "done": done, "failed": failed or 0, "claimed": clamp_int(progress.get("claimed")), "code": str(progress.get("code_sha256") or "")[:12] or None},
                     "workers": [{**w, "reason": t(w["reason"] or "", 200) or None} for w in workers], "eta_s": eta, "ended_at": ended_at,
                     "lease": self._lease_view(status.get("lease")), "stop": status.get("stop") if isinstance(status.get("stop"), dict) else {}, "boot_changed": status.get("boot_changed") is True},
            "experiments": self._experiments_view(spec, audit, finished and audit_fresh),
            "audit": {"conclusion": audit["conclusion"], "at": audit_at, "fresh": audit_fresh, "checks": [{"ok": c["ok"], "text": t(c["text"], 200)} for c in audit["checks"]]} if audit else None,
            "direction": {"abandon": self.md(brief_section(brief_text, "放弃条件"), 2000), "success": self.md(brief_section(brief_text, "成功标准"), 2000), "question": self.md(brief_section(brief_text, "主线"), 1200)},
            "checks": self._checks(spec, entry, tampered, own_rules, workers, status, audit, finished, audit_fresh),
            "tasks": [self._task_view(row, rules) for row in tasks[:MAX_TASKS]],
            "docs": [{"id": f"brief:{pid}", "label": "研究简报"}, {"id": f"protocol:{pid}", "label": "实验协议"}] + ([{"id": f"audit:{pid}", "label": "审计报告"}] if audit else []),
        }

    @staticmethod
    def _run_station(line) -> dict:
        return next(s for s in line["stations"] if s["id"] == "run")

    @staticmethod
    def _source_label(live) -> str:
        return {"live": "服务器（小镇刚看的）", "watch": "服务器（中台盯进度看的）", "fetched": "上次拉账本拷回的"}.get(live.get("source"), "本机账本")

    def _lease_view(self, lease) -> dict:
        lease = lease if isinstance(lease, dict) else {}
        return {"valid": lease.get("valid") is True, "expires_at": self._local(lease.get("expires_at")), "expires_in_min": clamp_int(lease.get("expires_in_min")),
                "problem": self.clean(lease.get("problem") or "", 200) or None}

    def _line_status(self, rows, current, stations, fetch, watching, done, total, failed, finished) -> dict:
        """这条线现在怎么样，一句话：有没有断、谁在做、下一步谁接。code 变了页面才提示。"""
        tone = {"done": "ok", "external": "ok", "skip": "ok", "active": "live", "unsure": "unsure", "queue": "queue", "wait": "wait", "todo": "wait", "blocked": "bad", "later": "idle", "paused": "idle"}.get(current["state"], "idle")
        sid = current["id"]
        name = f"{current['name']}（{current['what']}）"
        note = current["note"]
        if sid == "audit" and current["state"] == "queue":
            ended = stations["run"].get("ended_at")
            headline = f"没断。实验跑完了：{done}/{total}，失败 {failed or 0} 个"
            who, nxt = current.get("who") or "中台", note
            return {"tone": tone, "code": f"audit:queue:{done}/{total}", "headline": headline, "who": who, "next": nxt, "next_at": current.get("next_at"), "ended_at": ended, "station": sid}
        if current["state"] == "active":
            return {"tone": tone, "code": f"{sid}:active", "headline": f"在做：{name}。{note}", "who": current.get("who") or "中台", "next": None, "station": sid, "eta_s": current.get("eta_s"), "warn": current.get("warn")}
        if current["state"] == "unsure":
            return {"tone": tone, "code": f"{sid}:unsure", "headline": f"不确定：{name}。{note}", "who": current.get("who") or "—", "next": None, "station": sid}
        if current["state"] == "blocked":
            return {"tone": tone, "code": f"{sid}:blocked", "headline": f"卡住了：{name}。{note}", "who": current.get("who") or "你", "next": current.get("next") or "打开这个工位看依据", "station": sid}
        if current["state"] == "wait":
            return {"tone": tone, "code": f"{sid}:wait", "headline": f"等你：{name}。{note}", "who": current.get("who") or "你", "next": current.get("next") or "去待办里处理", "station": sid}
        if current["state"] == "todo":
            return {"tone": tone, "code": f"{sid}:todo", "headline": f"轮到{name}了，没人接。{note}", "who": "你开窗口", "next": current.get("next") or "打开这个工位，点“开始这一步”", "station": sid}
        if current["state"] == "queue":
            return {"tone": tone, "code": f"{sid}:queue", "headline": f"排着：{name}。{note}", "who": current.get("who") or "中台", "next": None, "station": sid}
        return {"tone": tone, "code": f"{sid}:{current['state']}", "headline": f"下一站：{name}。{note}", "who": current.get("who") or "还没轮到", "next": None, "station": sid}

    def _experiments_view(self, spec, audit, audit_valid) -> list:
        t = self.clean
        out = []
        for exp in spec.get("experiments") or []:
            if not isinstance(exp, dict):
                continue
            arms = [a.get("name") for a in exp.get("arms") or [] if isinstance(a, dict)]
            seeds = exp.get("seeds") if isinstance(exp.get("seeds"), list) else []
            result = (audit or {}).get("experiments", {}).get(exp.get("id")) if audit_valid else None
            out.append({"id": t(str(exp.get("id")), 80), "question": t(exp.get("question") or "", 300), "claim": t(exp.get("claim") or "", 300), "expected": t(exp.get("expected") or "", 600),
                        "against": t(exp.get("against") or "", 400), "metric": t(exp.get("primary_metric") or "", 60), "goal": exp.get("goal"), "arms": [t(str(a), 40) for a in arms],
                        "seeds": len(seeds), "runs": len(arms) * len(seeds), "result": self.md(result, 6000) if result else None})
        return out

    def _checks(self, spec, entry, tampered, own_rules, workers, status, audit, finished, audit_fresh) -> list:
        """走没走错路，机器查得出来的那部分：每条都是实测，查不出来的不写。"""
        host = spec.get("host") if isinstance(spec.get("host"), dict) else {}
        allowed = host.get("gpus") if isinstance(host.get("gpus"), list) else None
        out = []
        add = lambda ok, text: out.append({"ok": ok, "text": text})  # noqa: E731
        if entry:
            add(not tampered, "协议文件和批准时一字不差" if not tampered else "协议文件和批准时不一样")
            by = str(entry.get("approved_by"))
            human = "claude" not in by.lower()
            if by.startswith("delegate:"):  # 引擎的代批（授权书范围内）：不是你的批准，照实写
                add(True, f"引擎代批（{by}）：独立审查加确定性检查，不是你本人批的")
            else:
                add(human, f"批准人是 {entry.get('approved_by')}" if human else f"批准记录写的不是你：{entry.get('approved_by')}")
        if allowed is not None and workers:
            bad = sorted({w["card"] for w in workers if w["card"] is not None and w["card"] not in allowed})
            add(not bad, f"用的卡都在协议写的范围里（{'、'.join(str(w['card']) for w in workers if w['card'] is not None)}）" if not bad else f"用了协议没写的卡：{bad}")
        if workers and isinstance(host.get("max_parallel"), int):
            over = len([w for w in workers if w["alive"]]) > host["max_parallel"]
            add(not over, f"并行数没超上限（{host['max_parallel']}）" if not over else "并行数超了协议的上限")
        stop = status.get("stop") if isinstance(status.get("stop"), dict) else {}
        if stop:
            on = [name for name, value in stop.items() if value]
            add(not on, "没有停止开关开着" if not on else f"停止开关开着：{'、'.join(on)}")
        if status.get("boot_changed") is True:
            add(False, "服务器重启过：这期间的 worker 可能没了")
        if own_rules:
            closing = any(r.get("kind") == "checks" for r in own_rules)
            add(closing, "跑完有规则接手（拉账本、审计）" if closing else "没有收尾规则：跑完没人接")
        if audit and audit_fresh and finished:
            for check in audit["checks"]:
                add(check["ok"], self.clean(check["text"], 200))
        return out

    def _task_view(self, row, rules) -> dict:
        rule = rules.get(row.get("rule")) or {}
        return {"id": row.get("id"), "rule": self.clean(row.get("rule") or "", 120), "status": row.get("status"), "skill": rule.get("skill") if isinstance(rule.get("skill"), str) else None,
                "kind": rule.get("kind"), "started_at": row.get("started_at"), "ended_at": row.get("ended_at"), "cost_usd": row.get("cost_usd"),
                "summary": self.clean(row.get("summary") or "", 300), "has_log": hubtasks.log_path(self.root, row["id"]).is_file(),
                "has_report": (self.root / "hub" / "reports" / f"task-{int(row['id'])}.md").is_file()}

    # ----- 驾驶引擎：这一行是哪份授权书、引擎现在在做什么 -----

    def _drive(self):
        """授权书和引擎看板现在的样子（town/autopilot.py 的 drive）。没接引擎、读不了都是 None：一切照旧。"""
        pilot = getattr(self.town, "autopilot", None)
        try:
            return pilot.drive() if pilot is not None else None
        except Exception:  # noqa: BLE001  引擎那边出错，指挥室照样出
            return None

    def _pilot(self, drive, rooms, key=None, brief=None):
        """这一行对上的授权书项目：房间那一行按编号或者授权书的 home 对；没建家的简报那一行按授权书的 briefs 对。没有返回 None。"""
        if not drive:
            return None
        for project in drive["projects"].values():
            room = town_autopilot.Autopilot.room_of(project, rooms)
            if (key is not None and room == key) or (brief is not None and room is None and brief in project["briefs"]):
                return project
        return None

    def _engine_view(self, pilot, drive):
        """给页面的一小块：这个项目的轨道、授权书签没签、引擎在不在、在跑哪一轮、下一次叫醒、等你的红线问题数。没有授权书是 None。"""
        if pilot is None:
            return None
        t = self.clean
        row = pilot["row"] if isinstance(pilot.get("row"), dict) else {}
        turn = row.get("turn") if isinstance(row.get("turn"), dict) else None
        wake = row.get("next_wake") if isinstance(row.get("next_wake"), dict) else None
        asks = [a for a in row.get("asks") or [] if isinstance(a, dict)] if isinstance(row.get("asks"), list) else []
        now = engine_now(pilot, drive, self.town.now_fn(), t) if pilot["driven"] else None
        number = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None  # noqa: E731
        return {"key": pilot["key"], "mode": pilot["mode"], "charter": pilot["charter"], "signed": pilot["signed"], "driven": pilot["driven"],
                "alive": bool(drive["alive"]), "paused": bool(pilot["paused"]), "problem": t(pilot["problem"], 300) if pilot.get("problem") else None,
                "state": t(str(row.get("state")), 20) if row.get("state") else None, "tone": row.get("tone") if row.get("tone") in ENGINE_TONES else None,
                "headline": t(str(row.get("headline") or ""), 300) or None, "station": row.get("station") if row.get("station") in STATION_IDS else None,
                "waiting_on": t(str(row.get("waiting_on") or ""), 300) or None,
                "turn": {"id": turn.get("id"), "kind": t(str(turn.get("kind") or ""), 40), "reason": t(str(turn.get("reason") or ""), 200),
                         "started_at": t(str(turn.get("started_at") or ""), 40), "elapsed_s": number(turn.get("elapsed_s")), "timeout_min": number(turn.get("timeout_min"))} if turn else None,
                "next_wake": {"at": t(str(wake.get("at") or ""), 40), "reason": t(str(wake.get("reason") or ""), 200)} if wake and wake.get("at") else None,
                "asks": len(asks), "blocking": sum(1 for a in asks if a.get("blocking") is True),
                "now": now["text"] if now else None, "who": now["who"] if now else None}

    def _gate_policy(self, pilot) -> dict:
        pilot_api = getattr(self.town, "autopilot", None)
        return town_autopilot.gate_policies(pilot_api.policy() if pilot_api is not None else {}, pilot["mode"]) if pilot else {}

    def _takeover(self, stations, pilot, drive, pid=None) -> None:
        """归引擎驾驶的项目（看板上 signed 为真）：原来等中台、等规则补丁、等你回卡片、没人接的那几步（relay），照引擎现在的状态说实话——
        这一轮在做、下一次什么时候叫醒、在等你答红线问题；引擎没在跑就写没人接。没有授权书、没签的项目一个字不改。"""
        driven = bool(pilot) and bool(drive) and pilot["driven"]
        policy = self._gate_policy(pilot) if driven else {}
        now = engine_now(pilot, drive, self.town.now_fn(), self.clean) if driven else None
        for sid, station in stations.items():
            relay, fact = station.pop("relay", None), station.pop("fact", None)
            if not driven or relay is None:
                continue
            if relay == "brief":  # 全自动：定题在签授权书时一并确认
                if policy.get("brief") == "charter":
                    station.update(state="done", who=None, engine=True, source="简报文件的状态行，授权书的签字记录",
                                   note=self.clean(f"{station['note']}。全自动轨道：签授权书时一并确认", 300),
                                   gate={**(station.get("gate") or {}), "passed": True, "by": "授权书"})
                continue
            if relay == "gate":  # 实验协议：这条轨道写的是代批才改，留给你批的照旧等你
                if policy.get("protocol") != "delegate":
                    continue
                row = pilot["row"] if isinstance(pilot.get("row"), dict) else {}
                gate = next((g for g in row.get("gates") or [] if isinstance(g, dict) and g.get("kind") == "protocol" and g.get("subject") == pid), None)
                status = (gate or {}).get("status")
                if status == "waiting_user":
                    continue
                if status in ("pending", "prechecking", "reviewing"):
                    station.update(state="active", who="引擎（代批审查）", next=None, engine=True, source="引擎看板",
                                   note=self.clean(f"{fact}，引擎代批审查中（第 {gate.get('round') or 1} 轮）：独立审查加确定性检查，不用你批", 300))
                    continue
                tail = "上一轮代批没过，审查意见交回主管改。" if status in ("failed", "exhausted") else ""
                station.update(state=now["state"], who=now["who"], next=now["next"], engine=True, source="引擎看板",
                               note=self.clean(f"{fact}：这条轨道走引擎的代批（独立审查加确定性检查），不用你批。{tail}{now['text']}", 300))
                continue
            station.update(state=now["state"], who=now["who"], next=now["next"], engine=True, source=f"{station.get('source') or ''}；引擎看板".lstrip("；"),
                           note=self.clean(f"{fact or station['note']}。{RELAY[relay]}。{now['text']}", 300))

    # ----- 登记里的线（人在推的，不是实时的） -----

    def _registry_line(self, line) -> dict:
        names = STATION_IDS
        states = [REGISTRY_STATE.get(s, "skip") for s in (line.get("stations") or [])]
        rows = [{"id": names[i], "name": STATIONS[i]["name"], "what": STATIONS[i]["what"], "state": states[i] if i < len(states) else "skip", "note": "", "source": "登记"} for i in range(len(names))]
        return {"id": self.clean(str(line.get("id")), 60), "kind": "registry", "title": self.clean(line.get("name") or "", 120), "state": line.get("state"), "stations": rows,
                "driver": self.clean(line.get("driver_ref") or line.get("driver") or "", 80), "headline": self.clean(line.get("headline") or "", 240), "since": line.get("since"), "dormant": line.get("state") in ("dormant", "lot", "closed")}

    # ----- 没建家的简报：一条线占一行（还没有协议，人在 Agent 窗口里推，没接中台） -----

    def _homeless_briefs(self, protocols) -> list:
        """批准了、还在做、没有协议在用、“项目的家”对不上任何房间的研究简报：[{key, rel, slug, title, short, text, mtime}]。"""
        used = {p["spec"].get("brief") for p in protocols if isinstance(p["spec"].get("brief"), str)}
        rooms = self._rooms()
        homes = {os.path.realpath(room["cwd"]) for room in rooms.values()}
        try:
            names = sorted(e.name for e in os.scandir(self.root / "research" / "briefs") if e.is_file() and re.fullmatch(r"[\w.-]+\.md", e.name) and not e.name.startswith("."))
        except OSError:
            return []
        out = []
        for name in names:
            rel = f"research/briefs/{name}"
            if rel in used:
                continue
            text, mtime = read_inside(self.root, rel)
            state_name = brief_field(text, "状态") if text else None
            if not state_name or not state_name.startswith(BRIEF_LIVE):
                continue
            home = re.match(r"(/[^，,\s]+)", brief_field(text, "项目的家") or "")
            if home and os.path.realpath(home.group(1)) in homes:
                continue
            slug = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", name[:-3])
            key = f"rb-{slug}"
            if not BRIEF_KEY_RE.match(key) or key in rooms:
                continue
            title = next((line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("# ")), slug)
            out.append({"key": key, "rel": rel, "slug": slug, "title": re.sub(r"^研究简报[：:]\s*", "", title) or slug,
                        "short": brief_field(text, "简称") or slug, "text": text, "mtime": mtime})
        return out

    def _brief_item(self, key):
        if not isinstance(key, str) or not BRIEF_KEY_RE.match(key):
            return None
        return next((item for item in self._homeless_briefs(self._protocols()) if item["key"] == key), None)

    def _window_station(self, key, sid):
        """这一站的 Agent 窗口说明了什么：开着、10 分钟内有新记录算在做；开着但很久没新记录只算不确定（可能在等你回话、点允许，
        也可能一条命令跑得久）；开着还没说话是等你按回车；关着但说过话是做了一段、没人接着做。都没有返回 None。"""
        chat = self.town.chat
        if chat is None:
            return None
        found = []
        for agent in AGENTS:
            if agent["station"] != sid or not self._agent_exists(agent):
                continue
            window = chat.agent_window(key, agent["id"], str(self.root))
            name = f"“{agent['name']}”"
            quiet = time.time() - window["last_s"] if window.get("last_s") else None
            if window["open"] and quiet is not None and quiet <= WINDOW_FRESH_S:
                found.append((0, {"state": "active", "note": f"{name}窗口开着，{max(1, round(quiet / 60))} 分钟内有新记录", "who": f"{agent['name']}窗口"}))
            elif window["open"] and quiet is not None:
                ago = f"{quiet / 3600:.1f} 小时" if quiet >= 3600 else f"{round(quiet / 60)} 分钟"
                found.append((1, {"state": "unsure", "note": f"{name}窗口开着，{ago}没有新记录：可能在等你回话、点允许，也可能一条命令跑得久。看一眼窗口", "who": "你看一眼"}))
            elif window["open"]:
                found.append((2, {"state": "wait", "note": f"{name}窗口开着，还没说话", "who": "你", "next": "在窗口里按回车开始"}))
            elif window["spoken"]:
                found.append((3, {"state": "todo", "note": f"{name}做过一段（最近 {str(window['last_at'] or '').replace('T', ' ')[5:16]}），窗口关着", "next": f"打开这个工位，接着{name}那段对话"}))
        return min(found, key=lambda pair: pair[0])[1] if found else None

    def _brief_line(self, item, pilot=None, drive=None) -> dict:
        """没建家的简报这一条线。工位只从真东西算：简报的状态行、research/<slug>/literature/ 的文件、陈述批准记录、论文目录、
        这一行的 Agent 窗口（开没开、CLI 的记录多久没动）。还没有协议，生产以后都没轮到；有了用这份简报的协议，这一行就让给协议那条线。
        pilot、drive：这份简报写在哪份授权书的 briefs 里、引擎现在的样子；没有是 None，说法和以前一样。"""
        t = self.clean
        text, slug, key = item["text"], item["slug"], item["key"]
        stations = {}
        delegated = self._gate_policy(pilot) if pilot and pilot["driven"] else {}

        def put(sid, state_name, note, source, **extra):
            stations[sid] = {"state": state_name, "note": t(note, 300), "source": source, **extra}

        def by_window(sid, state_name, note, source, **extra):
            seen = self._window_station(key, sid)
            if seen:  # 窗口里真有人在做：照窗口说，不让引擎的状态盖掉（relay 只留给没有窗口的时候）
                extra = {k: v for k, v in extra.items() if k not in ("relay", "fact")}
                put(sid, seen.pop("state"), seen.pop("note"), "Agent 窗口（终端开没开、CLI 的记录多久没动）", **seen, **extra)
            else:
                put(sid, state_name, note, source, **extra)

        put("brief", "done", f"简报：{brief_field(text, '状态')}", "简报文件的状态行", gate={"passed": True, "at": brief_field(text, "批准日期")}, docs=[f"brief:{slug}"])
        refs, _ = read_inside(self.root, f"research/{slug}/literature/refs.txt")
        scan, _ = read_inside(self.root, f"research/{slug}/literature/scan.md")
        lit_docs = {"docs": [f"lit:{slug}"]} if scan is not None else {}
        if refs is not None:
            count = sum(1 for line in refs.splitlines() if line.strip() and not line.startswith("#"))
            put("lit", "done", f"核实过的文献 {count} 条", f"research/{slug}/literature/refs.txt", **lit_docs)
        else:
            by_window("lit", "todo", "还没有核实过的文献：开“文献检索”窗口", f"没有 research/{slug}/literature/refs.txt", relay="station", fact="还没有核实过的文献", **lit_docs)
        statements = (self.town.files.get(self.root / "lean" / "approved.json", town_read_json, {}) or {}).get("statements") or []
        ours = [s for s in statements if isinstance(s, dict) and slug in json.dumps(s, ensure_ascii=False)]
        if ours:
            put("math", "done", f"批准过的陈述 {len(ours)} 个", "lean/approved.json", gate={"passed": True})
        else:
            by_window("math", "later", "还没有批准过的陈述：先找反例，再写 Lean 陈述" + ("，走引擎的代批" if delegated.get("statement") == "delegate" else "等你批"), "lean/approved.json 里没有这条线")
        by_window("protocol", "later", "还没有协议：实验设计写好、" + ("引擎代批" if delegated.get("protocol") == "delegate" else "你批准") + "之后才有", "experiments/ 里没有用这份简报的协议")
        put("run", "later", "协议批准之后才起", "还没有协议")
        put("audit", "later", "跑完才审计", "还没有协议")
        put("figure", "later", "审计通过之后画", "还没有协议")
        if (self.root / "paper" / slug / "main.tex").is_file():
            put("paper", "active", f"paper/{slug}/main.tex 有初稿", "文件")
        else:
            by_window("paper", "later", "还没开始", "没有论文目录")
        put("submit", "later", "投稿只有你能定", "人工节点", gate={"passed": False})
        self._takeover(stations, pilot, drive)
        rows = [{"id": s["id"], "name": s["name"], "what": s["what"], "gate_name": s.get("gate"), **stations[s["id"]]} for s in STATIONS]
        current = current_station(rows)
        docs = [{"id": f"brief:{slug}", "label": "研究简报"}] + ([{"id": f"lit:{slug}", "label": "文献检索记录"}] if scan is not None else [])
        return {"id": key, "kind": "brief", "title": t(item["title"], 200), "driver": None, "stations": rows, "current": current["id"],
                "status": {**self._line_status(rows, current, stations, None, None, 0, 0, 0, False), "line": key},
                "direction": {"abandon": self.md(brief_section(text, "放弃条件"), 2000), "success": self.md(brief_section(text, "成功标准"), 2000), "question": self.md(brief_section(text, "主线"), 1200)},
                "checks": [], "experiments": [], "tasks": [], "docs": docs}

    def _brief_row(self, item, drive=None) -> dict:
        """总览里这一行。"""
        pilot = self._pilot(drive, self._rooms(), brief=item["rel"])
        line = self._brief_line(item, pilot, drive)
        return {"key": item["key"], "kind": "brief", "name": self.clean(item["title"], 80), "short": self.clean(item["short"], 20), "color": None, "status": line["status"], "asks": 0,
                "mode": pilot["mode"] if pilot else None, "engine": self._engine_view(pilot, drive),
                "line": {"id": line["id"], "title": line["title"], "kind": "brief", "stations": [{"id": s["id"], "name": s["name"], "state": s["state"]} for s in line["stations"]]},
                "last_activity_at": iso_time(item["mtime"]), "next_deadline": None}

    def _brief_project(self, item) -> dict:
        """GET /api/control/project?key=rb-…：没建家的简报那一行。没有 NOW、DECISIONS、LOG：现状和决定都在简报里。"""
        state = self.town.snapshot()
        protocols = self._protocols()
        self.sync(protocols)
        drive = self._drive()
        pilot = self._pilot(drive, self._rooms(), brief=item["rel"])
        line = self._brief_line(item, pilot, drive)
        text = item["text"]
        chat = self.town.chat
        return {"key": item["key"], "kind": "brief", "name": self.clean(item["title"], 80), "short": self.clean(item["short"], 20), "color": None, "generated_at": state.get("generated_at"),
                "mode": pilot["mode"] if pilot else None, "engine": self._engine_view(pilot, drive),
                "status": line["status"], "lines": [line], "others": [],
                "now": {"one_liner": self.md(brief_section(text, "主线"), 6000), "risks": self.md(brief_section(text, "风险"), 6000), "updated": iso_time(item["mtime"]), "mtime": iso_time(item["mtime"])},
                "asks": [], "decisions": [], "log": [], "agents": self._agents_view(item["key"], str(self.root), brief=True), "docs": [],
                "alerts": [a for a in self._attention(state, self._watching(), protocols, drive) if a.get("action") != "watch"],
                "terminal": {"ready": chat.agent_ready(item["key"], virtual=True) if chat is not None else False, "reason": chat.full_reason() if chat is not None else "对话亭没有启用"},
                "stations": [dict(s) for s in STATIONS]}

    def _open_brief_agent(self, item, agent_id, action, cols, rows) -> dict:
        """没建家的简报那一行的 Agent 窗口：和项目的 skill 窗口一样在框架里开、同一套禁止规则，只是不加项目的家（还没有），也没有项目主管。
        它不是对话房间：不开对话亭，auto_agent 房间的完整模式照旧不开（评审 B10）。"""
        agent = AGENT_BY_ID.get(agent_id) if isinstance(agent_id, str) else None
        if agent is None or agent["kind"] == "manager" or not self._agent_exists(agent):
            raise town_chat.ChatError(400, "没有这个 Agent", "bad_agent")
        framework = str(self.root)
        pilot = self._pilot(self._drive(), self._rooms(), brief=item["rel"])
        mode, charter = (pilot["mode"], pilot["key"]) if pilot and pilot["signed"] else (None, None)  # 签过字的授权书才放手
        typed = first_words(agent, item["short"], None, brief=item["rel"], mode=mode) if action == "start" else None
        return self.town.chat.agent_term(item["key"], agent["id"], cwd=framework, prompt=agent_prompt(agent, item["short"], None, None, framework, brief=item["rel"], mode=mode, charter=charter),
                                         settings=window_settings(agent, framework), title=f"{agent['name']} · {item['short']}", cols=cols, rows=rows,
                                         typed=town_todo.tty_text(typed) if typed else None, virtual=True)

    # ----- 文档 -----

    def _room_doc(self, room, rel) -> tuple:
        return read_inside(room["cwd"], rel)

    def _project_docs(self, room) -> dict:
        now_text, now_mtime = self._room_doc(room, "docs/NOW.md")
        dec_text, _ = self._room_doc(room, "docs/DECISIONS.md")
        log_text, _ = self._room_doc(room, "docs/LOG.md")
        now = parse_now(now_text) if now_text else {}
        t = self.clean
        cleaned = {k: self.md(v, 6000) for k, v in now.items()}
        asks = [line.strip()[2:] for line in (now.get("asks") or "").splitlines() if line.strip().startswith(("- ", "* "))]
        return {"now": {**cleaned, "mtime": iso_time(now_mtime)}, "asks": [t(a, 300) for a in asks if not NOTHING.match(a)],
                "decisions": [{"group": d["group"], "id": t(d["id"], 40), "date": d["date"], "summary": t(d["summary"], 300), "quote": t(d["quote"], 300) if d["quote"] else None} for d in parse_decisions(dec_text or "")],
                "log": [{"at": t(r["at"], 40), "category": t(r["category"], 12), "title": t(r["title"], 200), "body": self.md(r["body"], 1200)} for r in parse_log(log_text or "")]}

    def doc(self, key, name) -> dict:
        """GET /api/control/doc：一份能读的文档。名字只认下面这些，路径都由服务器拼。"""
        item = self._brief_item(key)
        if item is not None:  # 没建家的简报那一行：只有简报和 lit-scan 的检索记录
            known = {f"brief:{item['slug']}": (item["rel"], "研究简报"), f"lit:{item['slug']}": (f"research/{item['slug']}/literature/scan.md", "文献检索记录")}
            rel, title = known.get(name) if isinstance(name, str) and name in known else (None, "")
            text, mtime = read_inside(self.root, rel) if rel else (None, None)
            if text is None:
                raise town_chat.ChatError(404, "这份文档还没有，或者读不了", "no_doc")
            return {"name": name, "title": title, "at": iso_time(mtime), "text": self.md(text, DOC_MAX_BYTES)}
        rooms = self._rooms()
        room = rooms.get(key) if isinstance(key, str) else None
        if room is None or not isinstance(name, str):
            raise town_chat.ChatError(404, "没有这份文档", "no_doc")
        text, mtime, title = None, None, ""
        if name in ROOM_DOCS:
            rel, title = ROOM_DOCS[name]
            text, mtime = self._room_doc(room, rel)
        elif ":" in name:
            kind, ident = name.split(":", 1)
            if kind == "report" and ident.isdigit() and len(ident) <= 9:
                row = hubtasks.read_tasks(self.root, ident)
                if row and self.town.chat is not None and self.town.chat._hub_room(row[0].get("subject"))["key"] == key:
                    title = f"中台任务 #{ident} 的报告"
                    text, mtime = read_inside(self.root, f"hub/reports/task-{int(ident)}.md")
            elif PID_RE.match(ident) and kind in ("brief", "protocol", "audit"):
                proto = next((p for p in self._protocols() if p["id"] == ident and p["room"] == key), None)
                if proto is not None:
                    if kind == "brief":
                        title = "研究简报"
                        rel = proto["spec"].get("brief")
                        if isinstance(rel, str) and re.fullmatch(r"research/briefs/[\w.-]+\.md", rel):
                            text, mtime = read_inside(self.root, rel)
                    elif kind == "protocol":
                        title = "实验协议（每个实验问什么、预期是什么、什么算反对）"
                        text = town_desk.protocol_summary(proto["spec"])
                        _, mtime = read_inside(self.root, f"experiments/{ident}/protocol.json")
                    else:
                        title = "审计报告"
                        text, mtime = read_inside(self.root, f"experiments/{ident}/audit.md")
        if text is None:
            raise town_chat.ChatError(404, "这份文档还没有，或者读不了", "no_doc")
        return {"name": name, "title": title, "at": iso_time(mtime), "text": self.md(text, DOC_MAX_BYTES)}

    # ----- Agent 窗口 -----

    def _agents_view(self, room_key, cwd_home, brief=False) -> list:
        chat = self.town.chat
        if chat is None or room_key == FRAMEWORK_ROOM:
            return []
        runs = {} if brief else chat.agent_runs(room_key)  # 没建家的简报：中台没替它跑过
        out = []
        for agent in AGENTS:
            if brief and agent["kind"] == "manager":  # 没有家，也就没有项目主管
                continue
            rows = runs.get(agent["id"]) or []
            cwd = cwd_home if agent["kind"] == "manager" else str(self.root)
            window = chat.agent_window(room_key, agent["id"], cwd, [r["session_id"] for r in rows if r.get("session_id")])
            running = next((r for r in rows if r["status"] == "running"), None)
            out.append({"id": agent["id"], "name": agent["name"], "kind": agent["kind"], "station": agent["station"], "duty": agent["duty"], "available": self._agent_exists(agent),
                        "runs": [{k: r.get(k) for k in ("id", "rule", "status", "started_at", "ended_at", "cost_usd", "summary")} for r in rows[:8]],
                        "running": running["id"] if running else None, **window})
        return out

    def _agent_exists(self, agent) -> bool:
        if agent["kind"] == "manager":
            return True
        rel = f".claude/agents/{agent['id']}.md" if agent["kind"] == "subagent" else f".claude/skills/{agent['id']}/SKILL.md"
        return (self.root / rel).is_file()

    def open_agent(self, payload) -> dict:
        """POST /api/control/agent {room, agent, action, cols, rows}：打开这个 Agent 的终端。action 是 start 时把第一句打进输入框，回车用户按。"""
        chat = self.town.chat
        if chat is None:
            raise town_chat.ChatError(503, "对话亭没有启用")
        if not isinstance(payload, dict):
            raise town_chat.ChatError(400, "请求体要是 JSON 对象")
        room_key, agent_id, action = payload.get("room"), payload.get("agent"), payload.get("action", "open")
        if action not in ("open", "start"):
            raise town_chat.ChatError(400, "action 不对", "bad_request")
        item = self._brief_item(room_key)
        if item is not None:
            return self._open_brief_agent(item, agent_id, action, payload.get("cols"), payload.get("rows"))
        rooms = self._rooms()
        project_keys = _project_room_keys(rooms)
        room = rooms.get(room_key) if isinstance(room_key, str) else None
        if room is None or room_key not in project_keys + (MANAGER_ROOM,):
            raise town_chat.ChatError(400, "这个项目不能开 Agent 窗口", "bad_room")
        cols, rows = payload.get("cols"), payload.get("rows")
        framework = str(self.root)
        if room_key == MANAGER_ROOM:  # 总管：就在 manager 目录里开，不加别的目录
            if agent_id != "manager":
                raise town_chat.ChatError(400, "总体管理只有总管窗口", "bad_agent")
            typed = "现在每个项目怎么样？哪里断了、哪里等我、哪里文档落后？读文档答，结论先行。" if action == "start" else None
            drive = self._drive()
            modes = {key: pilot["mode"] for key in rooms if (pilot := self._pilot(drive, rooms, key=key)) and pilot["signed"]}
            return chat.agent_term(room_key, "manager", cwd=room["cwd"], prompt=manager_prompt(rooms, framework, modes), title="总管", settings=window_settings(AGENT_BY_ID["manager"], framework, [r["cwd"] for key, r in rooms.items() if key in project_keys]),
                                   cols=cols, rows=rows, typed=typed)
        agent = AGENT_BY_ID.get(agent_id) if isinstance(agent_id, str) else None
        if agent is None or not self._agent_exists(agent):
            raise town_chat.ChatError(400, "没有这个 Agent", "bad_agent")
        rows_by_skill = chat.agent_runs(room_key).get(agent["id"]) or []
        running = next((r for r in rows_by_skill if r["status"] == "running"), None)
        if running and not chat.terms.key_alive(room_key, f"agent:{agent['id']}"):
            raise town_chat.ChatError(409, f"这个 Agent 现在正由中台跑着（任务 #{running['id']}）：先看它在做什么，跑完才能在终端接着说", "busy")
        library = next((extra["path"] for extra in chat.extra_dirs(room) if extra["kind"] == "library"), None)
        project = self._project_row(room_key)
        manager = agent["kind"] == "manager"
        protocols = [p["id"] for p in self._protocols() if p["room"] == room_key]
        wanted = payload.get("line")
        pid = wanted if wanted in protocols else (protocols[0] if protocols else None)
        pilot = self._pilot(self._drive(), rooms, key=room_key)
        mode, charter = (pilot["mode"], pilot["key"]) if pilot and pilot["signed"] else (None, None)  # 签过字的授权书才放手
        typed = first_words(agent, project["short"] if project else room["name"], pid, mode=mode) if action == "start" else None
        return chat.agent_term(room_key, agent["id"], cwd=room["cwd"] if manager else framework,
                               prompt=agent_prompt(agent, room["name"], room["cwd"], library, framework, mode=mode, charter=charter), settings=window_settings(agent, framework),
                               title=f"{agent['name']} · {room['name']}", add_dirs=([library] if library else []) if manager else [room["cwd"], *([library] if library else [])],
                               hub_sessions=[r["session_id"] for r in rows_by_skill if r.get("session_id")], cols=cols, rows=rows, typed=town_todo.tty_text(typed) if typed else None)

    def halt(self, payload) -> dict:
        """POST /api/control/halt {protocol, action}：配对过的浏览器里你点的急停。放上（或拿掉）这条协议在服务器上的 STOP：
        worker 跑完手上这个运行就退出，不杀进程；拿掉也不会自己接着跑，接着跑要新卡片。"""
        if not isinstance(payload, dict) or payload.get("action") not in ("halt", "unhalt"):
            raise town_chat.ChatError(400, "action 不对", "bad_request")
        pid = payload.get("protocol")
        proto = next((p for p in self._protocols() if p["id"] == pid), None)
        if proto is None or not proto["entry"] or proto["runner"].get("active") is not True or not (self.root / "experiments" / pid / "runner" / "remote.sh").is_file():
            raise town_chat.ChatError(400, "这条协议没有在跑的 runner", "no_runner")
        try:
            result = subprocess.run(["/bin/bash", f"experiments/{pid}/runner/remote.sh", payload["action"]], cwd=self.root, env=self._env(), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=HALT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise town_chat.ChatError(504, f"{HALT_TIMEOUT_S} 秒没回话，不确定放上了没有：再点一次，或者看进度里的停止开关", "halt_timeout") from None
        except OSError as exc:
            raise town_chat.ChatError(500, f"运行不了：{exc.strerror or exc}", "halt_failed") from None
        output = self.clean(result.stdout.decode("utf-8", errors="replace"), 400)
        if result.returncode != 0:
            raise town_chat.ChatError(502, f"没成功（退出码 {result.returncode}）：{output}", "halt_failed")
        with self._lock:
            watch = self.watches.get(pid)
        if watch:
            watch.poke()
        return {"ok": True, "action": payload["action"], "output": output}

    # ----- 汇总 -----

    def _project_row(self, key):
        registry = self.town.portfolio.registry()
        rows = registry.get("projects") if isinstance(registry, dict) else None
        rows = rows if isinstance(rows, list) else list(rows.values()) if isinstance(rows, dict) else []
        return next((row for row in rows if isinstance(row, dict) and row.get("key") == key), None)

    def _project_status(self, room_key, lines, docs, others, pilot=None, drive=None) -> dict:
        """没有协议线的项目：人在推，写文档说的，标明不是实时的。归引擎驾驶的照引擎看板说（那是实时的）。"""
        active = next((o for o in others if not o["dormant"] and o["state"] in ("running", "waiting_result", "waiting_gpu")), None)
        now = docs["now"]
        first = (now.get("one_liner") or "").split("。")[0]
        if docs["asks"]:
            return {"tone": "wait", "code": "asks", "headline": first or "等你拍板", "who": "你", "next": f"{len(docs['asks'])} 件等你定", "source": "NOW"}
        if pilot and drive and pilot["driven"]:
            row = pilot["row"] if isinstance(pilot.get("row"), dict) else {}
            seen = engine_now(pilot, drive, self.town.now_fn(), self.clean)
            return {"tone": ENGINE_TONE[seen["state"]], "code": f"engine:{row.get('state')}:{seen['state']}", "headline": self.clean(str(row.get("headline") or ""), 240) or first or "引擎在驾驶",
                    "who": seen["who"], "next": seen["text"], "source": "引擎看板", "station": row.get("station") if row.get("station") in STATION_IDS else None}
        if active:
            return {"tone": "manual", "code": "manual", "headline": first or active["title"], "who": active["driver"] or "会话", "next": "没接全自动：会话在推，这里只读文档，不是实时的", "source": "NOW"}
        return {"tone": "idle", "code": "idle", "headline": first or "没有记录", "who": "没人在推", "next": "没接全自动", "source": "NOW"}

    def _state_project(self, state, key):
        return next((p for p in ((state.get("portfolio") or {}).get("projects") or []) if p.get("key") == key), None)

    def _attention(self, state, watching, protocols, drive=None) -> list:
        out = []
        hub = state.get("hub") or {}
        if hub.get("alive") is False:
            out.append({"level": "bad", "text": "中台没在跑：定时任务、卡片、审计都停了。launchctl 看 com.autoagent.hub。"})
        driven = [p for p in (drive or {}).get("projects", {}).values() if p["driven"]]
        if driven and not drive["alive"]:
            beat = clock(drive.get("heartbeat_at"), self.town.now_fn())
            out.append({"level": "bad", "engine": True, "text": f"驾驶引擎没在跑（{'最后心跳 ' + beat if beat else '没有心跳'}）：签过授权书的 {len(driven)} 个项目现在没人接。"
                                                                 "终端里运行 python3 autopilot/engine.py status。"})
        elif driven and drive["pause"]["all"]:
            out.append({"level": "warn", "engine": True, "text": "驾驶引擎急停着（autopilot/STOP）：所有项目不再起新的一轮，在悬浮岛点恢复才接着做。"})
        running = [p for p in protocols if p["runner"].get("active") is True and p["entry"]]
        if running and not watching["installed"]:
            out.append({"level": "warn", "action": "watch", "text": "中台现在每晚 01:30 才看一次进度：断了、跑完了，白天都不会告诉你。打上“盯进度”，每 5 分钟看一次，有事推飞书和系统通知（不花额度）。"})
        elif running and not watching["threaded"]:
            out.append({"level": "warn", "action": "watch", "text": "中台跑任务时不盯进度（证明任务最长 3 小时，这期间断了不会推给你），也看不出进程活着但进度不动。再打一个小补丁就好，不花额度。"})
        elif running and not watching["fresh"]:
            out.append({"level": "warn", "text": f"中台的盯进度{f' {watching_at(watching)} 之后' if watching['at'] else ''}没动静：中台可能没在跑，或者正忙。这期间断了不会推给你。"})
        return out

    def summary(self, state) -> dict:
        """/api/state 里的 control：每个项目一行（顶栏和项目面板用）。算一次有点费文件，3 秒内用上一份。"""
        with self._lock:
            hit = self._summary
        if hit and time.monotonic() - hit[0] < SUMMARY_TTL_S:
            return hit[1]
        protocols = self._protocols()
        self.sync(protocols)
        out = {}
        rooms = self._rooms()
        drive = self._drive()
        for key in _project_room_keys(rooms):
            room = rooms.get(key)
            if room is None:
                continue
            status, core = self._project_core(key, room, state, protocols, drive)
            out[key] = {k: status.get(k) for k in ("tone", "code", "headline", "who", "next", "station")}
            out[key]["mode"] = core["pilot"]["mode"] if core["pilot"] else None  # auto、semi；没接引擎是 None
            if core["lines"]:  # 流水线矩阵多一行：全自动这条线是实测的，别的行是登记的
                shown = next((line for line in core["lines"] if line["id"] == status.get("line")), core["lines"][0])
                out[key]["belt"] = [row["state"] for row in shown["stations"]]
        for item in self._homeless_briefs(protocols):  # 没建家的简报也算进灯：轮到它、没人接也要看得到
            pilot = self._pilot(drive, rooms, brief=item["rel"])
            line = self._brief_line(item, pilot, drive)
            out[item["key"]] = {**{k: line["status"].get(k) for k in ("tone", "code", "headline", "who", "next", "station")}, "short": self.clean(item["short"], 20),
                                "mode": pilot["mode"] if pilot else None, "belt": [row["state"] for row in line["stations"]]}
        value = {"projects": out, "attention": self._attention(state, self._watching(), protocols, drive)}
        with self._lock:
            self._summary = (time.monotonic(), value)
        return value

    def _project_core(self, key, room, state, protocols, drive=None) -> tuple:
        project = self._state_project(state, key)
        docs = self._project_docs(room)
        pilot = self._pilot(drive, self._rooms(), key=key)
        lines = [self._protocol_line(p, state, project, pilot, drive) for p in protocols if p["room"] == key]
        others = [self._registry_line(line) for line in (project or {}).get("lines") or [] if isinstance(line, dict)]
        if lines:
            # 一个项目几份协议时，生产在跑的那几份：没开跑的那份写一句，一样急时先给在跑的那份。
            # 11-11：评测协议在代批、主管这一轮在改，训练那份 6 个在跑；指挥室默认给了评测那份（名字排在前面），用户看着"批准之后才起"以为实验没在跑
            producing = {line["id"]: line for line in lines if self._run_station(line)["state"] == "active" and any(w["alive"] for w in line["live"]["workers"])}
            for line in lines:
                run = self._run_station(line)
                busy = [other for pid, other in producing.items() if pid != line["id"]]
                if busy and run["state"] in ("later", "queue", "wait"):
                    names = "、".join(f"{o['id']}（{o['live']['progress']['done'] or 0}/{o['live']['progress']['total']}，{sum(1 for w in o['live']['workers'] if w['alive'])} 个 worker）" for o in busy)
                    run["note"] = self.clean(f"{run['note']}。同项目在跑的是 {names}，在上面换到那条线看", 300)
            worst = min(lines, key=lambda line: (SEVERITY.index(line["status"]["tone"]) if line["status"]["tone"] in SEVERITY else len(SEVERITY), line["id"] not in producing))
            status = {**worst["status"], "line": worst["id"]}
            if len(lines) > 1:
                status["headline"] = f"{worst['id']}：{status['headline']}"
                status["code"] = f"{worst['id']}:{status['code']}"
        else:
            status = self._project_status(key, lines, docs, others, pilot, drive)
        return status, {"project": project, "docs": docs, "lines": lines, "others": others, "pilot": pilot}

    def overview(self) -> dict:
        """GET /api/control：总览。"""
        state = self.town.snapshot()
        protocols = self._protocols()
        self.sync(protocols)
        rooms = self._rooms()
        watching = self._watching()
        drive = self._drive()
        rows = []
        framework = (FRAMEWORK_ROOM,) if any(p["room"] == FRAMEWORK_ROOM for p in protocols) else ()  # 框架自己跑的协议（没有项目的家）
        for key in _project_room_keys(rooms) + framework:
            room = rooms.get(key)
            if room is None:
                continue
            status, core = self._project_core(key, room, state, protocols, drive)
            project = core["project"] or {}
            line = next((x for x in core["lines"] if x["id"] == status.get("line")), None) or next((o for o in core["others"] if not o["dormant"]), core["others"][0] if core["others"] else None)
            rows.append({"key": key, "name": self.clean(room["name"], 80), "short": self.clean(project.get("short") or ("框架" if key == FRAMEWORK_ROOM else key), 20), "color": project.get("color"), "status": status,
                         # 轨道（auto、semi；没接引擎是 None）和引擎现在的样子：在跑哪一轮、下一次叫醒、等你的红线问题数
                         "mode": core["pilot"]["mode"] if core["pilot"] else None, "engine": self._engine_view(core["pilot"], drive),
                         "asks": len(core["docs"]["asks"]), "line": {"id": line["id"], "title": line["title"], "kind": line["kind"], "stations": [{"id": s["id"], "name": s["name"], "state": s["state"]} for s in line["stations"]]} if line else None,
                         "last_activity_at": project.get("last_activity_at"), "next_deadline": project.get("next_deadline")})
        rows += [self._brief_row(item, drive) for item in self._homeless_briefs(protocols)]
        chat = self.town.chat
        schedules = [{"name": self.clean(s.get("name") or "", 60), "at": s.get("next_run"), "seconds": s.get("seconds_to_next")} for s in state.get("schedules") or [] if s.get("next_run")]
        schedules.sort(key=lambda s: s["seconds"] if s["seconds"] is not None else 10 ** 9)
        rules = hubtasks.read_rules(self.root)
        tasks = [self._task_view(row, rules) for row in hubtasks.read_tasks(self.root)[:MAX_TASKS] if row.get("id") is not None]
        manager = chat.agent_window(MANAGER_ROOM, "manager", rooms[MANAGER_ROOM]["cwd"], []) if chat is not None and MANAGER_ROOM in rooms else None
        return {"generated_at": state.get("generated_at"), "projects": rows, "attention": self._attention(state, watching, protocols, drive),
                "hub": {"alive": (state.get("hub") or {}).get("alive"), "next": schedules[:6], "cards": len((state.get("decisions") or {}).get("open") or []), "watch": watching,
                        "running": (state.get("costs") or {}).get("running_tasks") or 0},
                "tasks": tasks, "manager": {**manager, "ready": chat.agent_ready(MANAGER_ROOM)} if manager else None}

    def project(self, key) -> dict:
        """GET /api/control/project?key=：一个项目的全部。"""
        item = self._brief_item(key)
        if item is not None:
            return self._brief_project(item)
        rooms = self._rooms()
        room = rooms.get(key) if isinstance(key, str) else None
        if room is None or key not in _project_room_keys(rooms) + (FRAMEWORK_ROOM,):
            raise town_chat.ChatError(404, "没有这个项目", "no_project")
        state = self.town.snapshot()
        protocols = self._protocols()
        self.sync(protocols)
        drive = self._drive()
        status, core = self._project_core(key, room, state, protocols, drive)
        project = core["project"] or {}
        docs = core["docs"]
        alerts = []
        for line in core["lines"]:
            run = next(s for s in line["stations"] if s["id"] == "run")
            if line["id"] in (docs["now"].get("running") or "") and run["state"] == "done":
                alerts.append({"level": "warn", "agent": "manager", "text": f"文档落后：NOW 还写着 {line['id']} 在跑，实际已经跑完了。中台的任务改不了项目文档：开“项目主管”窗口对账。"})
        chat = self.town.chat
        available = [{"id": name, "label": label} for name, (rel, label) in ROOM_DOCS.items() if os.path.isfile(os.path.join(room["cwd"], rel))]
        return {"key": key, "name": self.clean(room["name"], 80), "short": self.clean(project.get("short") or ("框架" if key == FRAMEWORK_ROOM else key), 20), "color": project.get("color"), "generated_at": state.get("generated_at"),
                "mode": core["pilot"]["mode"] if core["pilot"] else None, "engine": self._engine_view(core["pilot"], drive),
                "status": status, "lines": core["lines"], "others": core["others"], "now": docs["now"], "asks": docs["asks"], "decisions": docs["decisions"], "log": docs["log"],
                "agents": self._agents_view(key, room["cwd"]), "docs": available,
                "alerts": alerts + [a for a in self._attention(state, self._watching(), protocols, drive) if a.get("action") != "watch" or any(line.get("driver") == "hub" for line in core["lines"])],
                "terminal": {"ready": chat.agent_ready(key) if chat is not None else False, "reason": chat.full_reason() if chat is not None else "对话亭没有启用"},
                "stations": [dict(s) for s in STATIONS]}


def watching_at(watching) -> str:
    return str(watching["at"]).replace("T", " ")[5:16]


def iso_time(epoch):
    return datetime.datetime.fromtimestamp(epoch).isoformat(timespec="seconds") if epoch else None


def town_read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)
