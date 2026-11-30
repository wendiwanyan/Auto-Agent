#!/usr/bin/env python3
"""Auto-Agent 小镇的「待办」：把必须由你拍板的事汇成一张清单（GET /api/todo），项目里的事能在小镇里直接回复
（POST /api/todo/reply，走对话亭的 todo 档，见 chat.py）。server.py 挂路由、做令牌和 Origin 检查；这里只汇总。

两组：
- 要你回复的（kind "reply"）：每个项目小镇已经算好的待拍板（portfolio：overview.html、status.json、登记），
  按编号并上那个房间目录里 docs/NOW.md「等你拍板」和 docs/DECISIONS.md「待你确认」的条目（project-docs 的模板写法，
  设计文档 docs/project-docs-design.md §3.4、§3.5）。同一个编号：问题、选项、建议、卡住了以 NOW 为准，等了几天以
  portfolio 为准。HQ- 开头的编号归总体管理（hq），在别的项目里出现也只列一次。
  DECISIONS「有效的决定 / 常设规则 / 不做 / 否决过」里已经有这个编号（或者引用了这件待办的小镇对话）的算已记，
  挪到"最近已记"。只有文档里找得到才算：回答最后一行写了"已记"、文档里却没有的，是"已回复（等入档）"并写明没找到
  （可能没写成功），照样算进角标、还能接着回复。写法像已经做完的（done_like）标"可能已经不用你定"，写明到阶段再定的
  （when）标"到阶段再定"，这两种都不算进角标。
- 要你批的（kind "terminal"）：中台的决策卡片、没批准或批准后被改过的实验协议、没批准的 Lean 陈述审批包、状态写明等你确认的
  研究简报。配对过的浏览器在审批台（desk.py）里看内容、点批准；只有页面令牌的不行（令牌本机任何程序都读得到）。
  也留着复制命令：想在终端里做一样可以。小镇里的 Claude 还是不能批。
- 每个项目有一段专门处理待办的 Claude 终端（chat.py 的 todo_term）：它把每件事为什么要你定、影响、推荐选项写进
  docs/todo-brief.json，这里读出来放到条目的 brief 上；问题改过的标 stale。你点选项，字打进那个终端，回车才发。
- 每条回复的状态来自对话亭的记录（meta 带 todo_key 的那一段对话）：待回复、回复中、已回复（等入档）、已记、
  没入档、出错。
- 驾驶引擎（autopilot/README.md）的两样也在这张清单上：引擎里没答的红线问题（kind "autopilot_ask"）和没签的授权书
  （kind "autopilot_charter"），由 town/autopilot.py 给；在这条待办上直接答、直接签（/api/autopilot/answer、sign），不走项目房间。
  归引擎驾驶的项目（看板上 signed 为真），中台那张“要不要开跑”的旧卡片不再算等你。

只读。项目目录里只读每个房间固定的三份文件 docs/NOW.md、docs/DECISIONS.md、docs/todo-brief.json：解析后的真实路径必须还在房间目录里
（指到外面的符号链接不读），有大小上限，按修改时间缓存。Auto-Agent 目录里读 experiments/*/protocol.json、
experiments/approved_protocols.json、research/*/formal/*-approval.md、lean/approved.json（名字含 secret 的一律不读）。
输出前的清洗由 server.py 传进来的 clean（和 portfolio 的 pf_text 同一套）做。
"""

import datetime
import hashlib
import json
import os
import re
import shlex
import stat
import threading
import unicodedata
from pathlib import Path

import chat as town_chat  # 同一目录下的 chat.py（清洗规则）；chat.py 不导入这里，不会互相导入
import hubtasks  # 同一目录下：中台任务的对象（卡片是哪条协议的）

DOC_MAX_BYTES = 256 * 1024          # 一份 NOW 或 DECISIONS 最多读这么多（硬上限 6,500 字，留足余量）
PACKAGE_MAX_BYTES = 512 * 1024      # Lean 审批包
MAX_REPLY_ITEMS = 300
MAX_TERMINAL_ITEMS = 60
MAX_RECORDED = 30
RECENT_DAYS = 7                     # "最近已记"里，已经从来源里消失、靠回复记录找回来的，只留 7 天
MAX_OPTIONS = 8
PROJECT_ORDER = ("hq", "auto_agent")  # 总体管理与框架排在各具体项目之后

# project-docs 的写法（和 ~/.claude/skills/project-docs/scripts/check_docs.py 一致）
FENCE_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
HEAD_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$")
ITEM_RE = re.compile(r"^[ ]?(?:[-*+]|\d+[.)、])[ \t]+")
ID_TOKEN = r"[A-Z]{1,5}(?:-[A-Z]{0,3})?\d+[a-z]?"
# 条目开头的编号："- A13：…"、"- **HQ-D7** · …"、"- ACL-X1（registry 的编号）：…"、"- BX-1 - …"。
# 编号后面必须跟分隔号（中间可以夹一段括号说明）："- A19 的表写着…"里的 A19 只是提到，不是这一条的编号
LEAD_ID = re.compile(r"^(?:\*\*)?(?P<id>" + ID_TOKEN + r")(?:\*\*)?[ \t]*(?:[（(][^）)\n]{0,40}[）)])?"
                     r"[ \t]*(?:[：:·，,—–]|-(?=[ \t]))[ \t]*")
# DECISIONS 有效条目的编号："- **A13** · 2026-11-04 · …"（加粗的什么都认，含"待编号"）；不加粗的只认编号的写法
ENTRY_BOLD = re.compile(r"^\*\*(?P<id>[^*\s]+)\*\*")
FIELD_RE = re.compile(r"(?:(?<=[。；;，,.、）)？?！!」”\"\s])|^)(?P<label>选项|建议|推荐|卡住了)[ \t]*"
                      r"(?:[（(][^）)\n]{0,30}[）)])?[ \t]*[：:]")
FIELD_NAMES = {"选项": "options", "建议": "recommendation", "推荐": "recommendation", "卡住了": "blocked"}
# 模板里的占位符：<编号>、<问题>、<…>、<YYYY-MM-DD HH:MM 时区>；"a < b 且 c > d" 这种两边带空格的不算
PLACEHOLDER = re.compile(r"<[^<>\s](?:[^<>\n]{0,30}[^<>\s])?>|＜[^＜＞\n]{1,30}＞")
NOTHING = re.compile(r"^[（(]?(?:无|暂无|没有|没有了|无待定|—+|-+|…+|\.{3})[）)]?[。.]?$")
# 「小镇 <对话编号>/<作业前 8 位>」：和 project-docs 的 check_docs.py 一样，小镇后面可以有冒号（全角半角），不分大小写
CITE_RE = re.compile(r"小镇\s*[:：]?\s*(\d{8}-\d{6}-[0-9a-fA-F]{6})")
DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
OPTION_MARK = re.compile(r"(?:^|(?<=\s))[（(]?(?:[A-Ha-h]|[1-9])[)）.、:：][ \t]*")
RECORDED_SECTIONS = ("有效的决定", "常设规则", "不做", "否决过")
CONFIRM_SECTION = "待你确认"
NOW_SECTION = "等你拍板"
BRIEF_FILE = "todo-brief.json"      # 待办终端写的说明（一件事：为什么要你定、影响、推荐选项）
MAX_BRIEF_OPTIONS = 5
SRC_NOW = "docs/NOW.md#等你拍板"
SRC_CONFIRM = "docs/DECISIONS.md#待你确认"
SRC_TOWN = "小镇的待办记录"  # 已经从文档和登记里消失、只剩小镇对话记录的那件待办
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
STATEMENT_ID = re.compile(r"--id[ \t]+([A-Za-z0-9][A-Za-z0-9._-]{0,63})(?![^\s\\])")
# 研究简报的状态写明在等你确认（模板的五种状态"草稿 / 已批准 / 进行中 / 已结题 / 已放弃"里没有这一种，
# 草稿可能还没写完，不算）
BRIEF_AWAIT = re.compile(r"待.{0,2}确认|等你确认|等用户确认|待批准|等你批准|待你批")

STATE_LABELS = {"pending": "待回复", "replying": "回复中", "answered": "已回复（等入档）", "recorded": "已记",
                "not_recorded": "没入档", "error": "出错"}
COUNTED_STATES = ("pending", "answered", "error")  # 角标只数还要你动手的（回复中、已记、没入档的不数）
GATE_LABELS = {"hub": "中台卡片", "protocol": "实验协议", "statement": "Lean 陈述", "brief": "研究简报",
               "human": "人工节点"}
# 这几类不用模型解释：规矩写死了为什么要你定，定了会怎样也是固定的
GATE_NOTES = {
    "hub": ("中台按 hub/rules.json 把这一步留给你：Agent 不能运行 hub.py decide，也不能放宽规则。",
            "你选之前，这张卡上的事不会往下走；选哪个，中台就按哪个做。"),
    "protocol": ("四个人工节点之一（CLAUDE.md）：实验协议只能你批准，Agent 不运行批准脚本。",
                 "批准后协议冻结，正式实验只能按它跑，要改就得重新批；不批就不能开正式实验。"),
    "statement": ("四个人工节点之一（CLAUDE.md）：Lean 陈述只能你批准，Agent 不运行批准脚本。",
                  "批准后陈述冻结，证明都针对这句话，写错了证明过了也不算数；不批就不能开始证明。"),
    "brief": ("四个人工节点之一（CLAUDE.md）：研究简报只能你确认。",
              "确认后简报就是这个课题的输入和约束（问题、方法、实验、成功标准）；不确认，后面的步骤没有依据。"),
}
# 项目文档里"等你拍板"的事，问的要是四个人工节点之一（确认研究简报、批准 Lean 陈述、批准实验协议、决定投稿），
# 不给回复，挪进终端那组（你 11-04 定的）。宁可多挪：挪错了只是少一个回复按钮，你照样在项目主会话里定。
HUMAN_GATES = (
    ("submit", "决定投稿",  # 投不投、什么时候投、比赛交哪版什么时候交；只问投哪个会、主会还是 Findings 不算
     re.compile(r"投稿|投不投|要不要投|是否投|投出去|(?:什么时候|何时)投(?![入放票影资])|投(?![入放票影资]).{0,4}(?:何时|什么时候)"
                r"|(?:什么时候|何时)交(?![接给流叉互换代])|交哪(?:个|一)?版|上传哪(?:个|一)?版|提交(?:论文|稿件)"
                r"|submi(?:t|ssion)|camera[- ]?ready", re.I)),
    # 评审 L3：英文、改写的问法也判成人工节点（宁可多挪）
    ("brief", "确认研究简报",
     re.compile(r"(?:确认|批准|通过|定稿|敲定).{0,16}简报|简报.{0,16}(?:确认|批准|通过|定稿|敲定)"
                r"|(?:approve|confirm|finali[sz]e|sign[- ]?off|freeze).{0,24}(?:research )?brief"
                r"|(?:research )?brief.{0,16}(?:approv|confirm|finali|sign[- ]?off|freeze)", re.I)),
    ("statement", "批准 Lean 陈述",
     re.compile(r"(?:批准|审批|定稿|敲定|冻结).{0,16}(?:陈述|定理|命题|形式化)|(?:陈述|定理|命题|形式化).{0,16}(?:批准|审批|定稿|敲定|冻结)"
                r"|approve_statement"
                r"|(?:approve|freeze|finali[sz]e|lock|sign[- ]?off).{0,24}(?:lean |theorem |formal )?(?:statement|theorem|proposition|lemma)"
                r"|lean.{0,16}(?:statement|approval)", re.I)),
    ("protocol", "批准实验协议",
     re.compile(r"(?:批准|审批|冻结|定稿|敲定).{0,16}协议|协议.{0,16}(?:批准|审批|冻结|定稿|敲定)|approve_protocol"
                r"|(?:approve|freeze|finali[sz]e|lock|sign[- ]?off).{0,24}(?:experiment(?:al)? )?protocol"
                r"|(?:experiment(?:al)? )?protocol.{0,16}(?:approv|freeze|finali|lock|sign[- ]?off)", re.I)),
)


def human_gate(text):
    """问题属于四个人工节点之一时返回 (类别, 名称)，否则 None。"""
    if not isinstance(text, str):
        return None
    for gate, label, pattern in HUMAN_GATES:
        if pattern.search(text):
            return gate, label
    return None


# ---------- 读 Markdown ----------

def _fence_mask(lines) -> list:
    mask, fence = [], None
    for line in lines:
        m = FENCE_RE.match(line)
        if fence is None:
            mask.append(bool(m))
            if m:
                fence = m.group(1)
        else:
            mask.append(True)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) \
                    and not line.strip()[len(m.group(1)):].strip():
                fence = None
    return mask


def norm_title(text: str) -> str:
    text = text.replace("*", "").replace("`", "").strip()
    text = re.sub(r"^§\s*", "", text)
    text = re.sub(r"^\d+(?:\.\d+)*[.、)）]?\s+", "", text)
    return re.sub(r"\s+", " ", text)


def sections(text: str, prefixes) -> dict:
    """二级标题按前缀归类：{前缀: [正文行, …]}（同一前缀的几节接在一起）；代码块里的不算标题。"""
    lines = str(text or "").splitlines()
    mask = _fence_mask(lines)
    out, current = {}, None
    for i, line in enumerate(lines):
        m = None if mask[i] else HEAD_RE.match(line)
        if m and len(m.group(1)) <= 2:
            current = None
            if len(m.group(1)) == 2:
                title = norm_title(m.group(2))
                current = next((p for p in prefixes if title.startswith(p)), None)
                if current is not None:
                    out.setdefault(current, [])
            continue
        if current is not None:
            out[current].append("" if mask[i] else line)  # 代码块里的行不算条目
    return out


def items(lines) -> list:
    """列表条目（和 check_docs.py 的 items() 一样）：以 "- "、"* "、"1. " 开头的一行起一条，缩进的续行接在后面，
    空行和不缩进的普通行跳过。返回每条的文字（合成一行）。"""
    out = []
    for line in lines:
        if ITEM_RE.match(line):
            out.append([ITEM_RE.sub("", line, count=1).strip()])
        elif out and line.strip() and line[:1] in (" ", "\t"):
            out[-1].append(line.strip())
    return [text for text in (" ".join(p for p in parts if p) for parts in out) if text]


def is_placeholder(text) -> bool:
    return bool(PLACEHOLDER.search(str(text or "")))


def _strip_md(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("**", "").replace("__", "")).strip()


def _tidy(text: str) -> str:
    """字段值去掉首尾空白和收尾的分隔号（问号、感叹号保留）。"""
    return re.sub(r"[\s。；;，,、.]+$", "", re.sub(r"^[\s：:；;，,、]+", "", text or ""))


def split_options(text: str) -> list:
    """「选项：…」拆成一个个选项：①② 编号、分号、斜杠和竖线、A. B. 这种字母或数字编号、顿号、逗号、"或/还是"。
    拆不出 2–8 个就返回空列表（前端照原文显示，不给按钮）。"""
    text = _tidy(_strip_md(text))
    if not text:
        return []

    def done(parts):
        parts = [_tidy(p) for p in parts]
        parts = [p for p in parts if p]
        return parts if 2 <= len(parts) <= MAX_OPTIONS and len(set(parts)) == len(parts) else []

    if sum(ch in CIRCLED for ch in text) >= 2:
        return done(re.split(f"[{CIRCLED}]", text))
    # 半角的 / 和 | 两边要有空格才算分隔（"RMBench/LIBERO" 是一个选项）
    for sep in (r"\s*[；;]\s*", r"\s+[/|]\s+|\s*[／｜]\s*"):
        parts = re.split(sep, text)
        if len(parts) >= 2:
            return done(parts)
    marks = list(OPTION_MARK.finditer(text))
    if len(marks) >= 2 and marks[0].start() == 0:
        cuts = [m.start() for m in marks] + [len(text)]
        return done([text[cuts[i]:cuts[i + 1]] for i in range(len(marks))])
    for sep in (r"\s*、\s*", r"\s*[，,]\s*", r"\s+或\s+|\s*或者\s*|\s*还是\s*|\s+or\s+"):
        parts = re.split(sep, text)
        if len(parts) >= 2:
            return done(parts)
    return []


def parse_bullet(text: str) -> dict:
    """一条「- <编号>：<问题>。选项：<…>；建议：<…>；卡住了：<…>」。全角半角的冒号、分号、句号都认；编号可以加粗。"""
    text = _strip_md(text)
    m = LEAD_ID.match(text)
    ident, rest = (m.group("id"), text[m.end():]) if m else (None, text)
    fields = list(FIELD_RE.finditer(rest))
    question = _tidy(rest[:fields[0].start()] if fields else rest)
    out = {"id": ident, "question": question, "options_text": None, "recommendation": None, "blocked": None}
    for k, field in enumerate(fields):
        stop = fields[k + 1].start() if k + 1 < len(fields) else len(rest)
        value = _tidy(rest[field.end():stop])
        name = FIELD_NAMES[field.group("label")]
        key = "options_text" if name == "options" else name
        if value and not out.get(key):
            out[key] = value
    out["options"] = split_options(out["options_text"]) if out["options_text"] else []
    return out


def skip_bullet(parsed: dict) -> bool:
    """模板占位符、"无"这类空条目不算待办。"""
    question = parsed.get("question") or ""
    if not question or NOTHING.match(question):
        return True
    return is_placeholder(parsed.get("id")) or is_placeholder(question)


def parse_now(text: str) -> dict:
    """docs/NOW.md：「## 等你拍板（…）」下面的条目。"""
    body = sections(text, (NOW_SECTION,)).get(NOW_SECTION)
    pending = []
    for raw in items(body or []):
        parsed = parse_bullet(raw)
        if not skip_bullet(parsed):
            pending.append(parsed)
    return {"has_section": body is not None, "pending": pending}


def parse_brief(text: str) -> dict:
    """docs/todo-brief.json（待办终端写的）→ {条目 key: 说明}。结构不对的条目跳过，整个文件不对就抛错（读成 bad）。"""
    data = json.loads(text)
    rows = data.get("items") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("没有 items")
    out = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("key"), str):
            continue
        options = [o for o in row.get("options") or [] if isinstance(o, dict) and isinstance(o.get("label"), str)]
        out[row["key"]] = {"q": row.get("q"), "why_you": row.get("why_you"), "impact": row.get("impact"),
                           "recommend_reason": row.get("recommend_reason"), "options": options[:MAX_BRIEF_OPTIONS]}
    return out


def parse_decisions(text: str) -> dict:
    """docs/DECISIONS.md：已记的编号（有效的决定 / 常设规则 / 不做 / 否决过）、引用过的小镇对话、「待你确认」的条目。"""
    found = sections(text, RECORDED_SECTIONS + (CONFIRM_SECTION,))
    recorded, cited = {}, set()
    for name in RECORDED_SECTIONS:
        for raw in items(found.get(name) or []):
            cited.update(c.lower() for c in CITE_RE.findall(raw))
            bold = ENTRY_BOLD.match(raw)
            plain = LEAD_ID.match(raw)
            ident = bold.group("id") if bold else (plain.group("id") if plain else None)
            # 模板的示例行（编号、日期是 <…> 占位符）不算；真条目后面的引用写得不全也照样算已记
            if not ident or ident == "待编号" or is_placeholder(ident) or is_placeholder(raw[:40]):
                continue
            date = DATE_RE.search(raw)
            recorded.setdefault(ident, {"section": name, "date": date.group(1) if date else None})
    confirm = []
    for raw in items(found.get(CONFIRM_SECTION) or []):
        text = _strip_md(raw)
        m = LEAD_ID.match(text)
        ident, rest = (m.group("id"), text[m.end():]) if m else (None, text)
        cut = rest.find("〔")
        content, relay = (rest[:cut], rest[cut:]) if cut >= 0 else (rest, "")
        content = _tidy(content.strip(" ·"))
        entry = {"id": ident, "question": content, "relay": _tidy(relay)}
        if not content or NOTHING.match(content) or is_placeholder(ident) or is_placeholder(content):
            continue
        confirm.append(entry)
    return {"recorded": recorded, "cited": cited, "confirm": confirm,
            "sections": sorted(n for n in found if n in RECORDED_SECTIONS)}


# ---------- 安全地读房间目录里的两份文档 ----------

class DocsReader:
    """只读 <房间目录>/docs/ 下固定的三份文件（NAMES）：真实路径必须还在房间目录里、是普通文件、不超过大小上限；
    按修改时间缓存解析结果。返回 (解析结果或 None, 状态)，状态是 ok、missing、refused、too_big、bad。"""

    NAMES = {"NOW.md": parse_now, "DECISIONS.md": parse_decisions, BRIEF_FILE: parse_brief}

    def __init__(self, max_bytes=DOC_MAX_BYTES):
        self.max_bytes = max_bytes
        self._cache = {}
        self._lock = threading.Lock()

    def read(self, root, name):
        parse = self.NAMES.get(name)
        if parse is None:
            return None, "refused"
        try:
            base = Path(os.path.realpath(root))
            real = Path(os.path.realpath(base / "docs" / name))
        except (OSError, ValueError):
            return None, "bad"
        if not real.is_relative_to(base) or "secret" in str(real.relative_to(base)).lower():
            return None, "refused"  # 指到房间目录外面的符号链接，或者名字里带 secret
        try:
            info = os.stat(real)
        except OSError:
            return None, "missing"
        if not stat.S_ISREG(info.st_mode):
            return None, "missing"
        if info.st_size > self.max_bytes:
            return None, "too_big"
        key = (info.st_mtime_ns, info.st_size, info.st_ino)
        with self._lock:
            hit = self._cache.get(real)
        if hit is not None and hit[0] == key:
            return hit[1], "ok"
        try:
            # O_NONBLOCK：上面 stat 之后、打开之前文件被换成 FIFO 时，不会卡住服务器的线程（打开后再确认是普通文件）
            fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    return None, "missing"
                data = handle.read(self.max_bytes + 1)
        except OSError:
            return None, "missing"
        if len(data) > self.max_bytes:
            return None, "too_big"
        try:
            value = parse(data.decode("utf-8", errors="replace"))
        except Exception:  # 写坏了的文档当作没有
            return None, "bad"
        with self._lock:
            self._cache[real] = (key, value)
        return value, "ok"


# ---------- 小工具 ----------

def _dicts(value) -> list:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _choices(values) -> list:
    """可以点选的选项：清洗过的字再把冒充分隔标记的括号换成［］（town_chat.defang_markers）。这样页面显示的、存档的
    choice 和发给 Claude 的【你点选】是同一串字，〔点选·已核〕照抄过去核得上。换完不到 2 个或者有重复的就不给按钮。"""
    out = [town_chat.defang_markers(v) for v in values if v]
    return out if 2 <= len(out) <= MAX_OPTIONS and len(set(out)) == len(out) else []


def _hash(text: str) -> str:
    core = re.sub(r"[\s，,。.；;：:、“”\"'‘’！!？?（）()—–-]", "", str(text or "")).lower()
    return hashlib.sha1(core.encode("utf-8")).hexdigest()[:10]


def tty_text(text) -> str:
    """要打进终端的一段字：去掉控制字符和格式字符（比如结束括号粘贴的 ESC），打不出按键。"""
    return "".join(ch for ch in str(text or "") if not _unsafe_char(ch)).strip()


def _item_label(item: dict) -> str:
    return tty_text(item.get("id") or item.get("ref") or item["key"])


def _item_question(item: dict) -> str:
    return tty_text(item.get("question") or item.get("title"))


def brief_message(items) -> str:
    """让待办终端整理这几件。key 和 q 是服务器算的，它照抄进 todo-brief.json，这边才对得上。"""
    lines = [f"【整理待办】下面是小镇现在列的 {len(items)} 件，按系统说明写进 docs/{BRIEF_FILE}，再告诉我最急的几件怎么定。"]
    lines += [f"- key={tty_text(x['key'])} q={_hash(_item_question(x))} {_item_label(x)}：{_item_question(x)}" for x in items]
    return "\n".join(lines)


def decide_message(item, choice) -> str:
    return f"【待办 {_item_label(item)}】我选：{tty_text(choice)}（问题：{_item_question(item)}）"


def discuss_message(item) -> str:
    return f"【待办 {_item_label(item)}】先别记。给我讲讲这件事：{_item_question(item)}。各个选项的取舍是什么，你推荐哪个、为什么？"


def needs_brief(item) -> bool:
    return not item.get("brief") or item["brief"]["stale"]


def _unsafe_char(ch: str) -> bool:
    """贴进终端不安全的字：控制字符（换行、回车、ESC、DEL…，没开括号粘贴的终端会把它们当成按键）、格式字符
    （U+202E 这类双向文字控制符会让命令显示得和实际复制的不一样）、行和段落分隔符。"""
    category = unicodedata.category(ch)
    return category[0] == "C" or category in ("Zl", "Zp")


def shell_word(text: str):
    """命令里的一个参数：普通的字（中英文、数字、点、横线）原样写，别的用 shlex 加引号；以 - 开头的不给（会被当成参数），
    带控制字符、格式字符的也不给（见 _unsafe_char）。"""
    if not isinstance(text, str) or not text or text.startswith("-") or any(_unsafe_char(ch) for ch in text):
        return None
    return text if re.fullmatch(r"[\w.\-]+", text) else shlex.quote(text)


def _days_since(moment: datetime.datetime, now: datetime.datetime):
    if moment is None:
        return None
    return max(0, (now.date() - moment.date()).days)


def _parse_local(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo is not None else parsed


def _visible(name: str) -> bool:
    return not name.startswith(".") and "secret" not in name.lower()


def _scan(folder) -> list:
    try:
        with os.scandir(folder) as entries:
            return sorted(entries, key=lambda e: e.name)
    except OSError:
        return []


def _read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _read_head(path):
    with open(path, "rb") as handle:
        data = handle.read(PACKAGE_MAX_BYTES + 1)
    if len(data) > PACKAGE_MAX_BYTES:
        raise ValueError("审批包太大")
    return data.decode("utf-8", errors="replace")


# ---------- 汇总 ----------

class TodoBuilder:
    """GET /api/todo 的内容。state 是 Town.snapshot() 的真实快照（不含演示数据），chat 是 ChatManager。"""

    def __init__(self, root, *, files, clean, clean_id, docs=None, autopilot=None):
        self.root = Path(root)
        self.files = files        # server.FileCache：按修改时间缓存，不读 secrets
        self.clean = clean        # server.pf_text：去链接、IP、user@host、密钥，家目录写成 ~
        self.clean_id = clean_id  # server.pf_id
        self.docs = docs or DocsReader()
        self.autopilot = autopilot  # town/autopilot.py 的 Autopilot：红线问题、没签的授权书、哪些项目归引擎驾驶；没有就是 None

    def _text(self, value, limit=600):
        return self.clean(value, limit) if isinstance(value, str) and value.strip() else None

    # ----- 主流程 -----

    def build(self, state: dict, chat, now: datetime.datetime, registry=None, include_asks=True) -> dict:
        # include_asks=False：这个浏览器没配对（评审 L1、e2e 问题 6）——不给"对话亭在等你确认"的条目，只在角标里留个数
        state = state if isinstance(state, dict) else {}
        rooms = {room["key"]: room for room in (chat.rooms() if chat is not None else [])}
        pf = state.get("portfolio") if isinstance(state.get("portfolio"), dict) else {}
        info = self._projects(pf, rooms)
        lists = self._portfolio_lists(pf, registry)
        docs, docs_status = {}, {}
        for key, room in rooms.items():
            now_doc, now_status = self.docs.read(room["cwd"], "NOW.md")
            dec_doc, dec_status = self.docs.read(room["cwd"], "DECISIONS.md")
            docs[key] = {"now": now_doc if now_status == "ok" else None, "decisions": dec_doc if dec_status == "ok" else None}
            docs_status[key] = {"now": now_status, "decisions": dec_status}
        merged = {}  # (归属项目, 编号或问题的散列) → 条目
        for project in list(lists) + [k for k in rooms if k not in lists]:
            for item in self._project_items(project, lists.get(project, []), docs.get(project)):
                owner = "hq" if item["id"] and item["id"].upper().startswith("HQ-") else project
                self._put(merged, owner, item)
        briefs, brief_status = {}, {}
        for key, room in rooms.items():
            value, brief_status[key] = self.docs.read(room["cwd"], BRIEF_FILE)
            briefs[key] = value or {}
        convs = chat.todo_conversations() if chat is not None else {}
        reply_ok, reply_reason = chat.reply_status() if chat is not None else (False, "对话亭没有启用")
        pending, recorded = [], []
        listed_keys = set()
        for (owner, _), item in merged.items():
            out = self._finish(owner, item, rooms, info, docs, docs_status, convs)
            listed_keys.add(out["key"])
            (recorded if out["recorded"] else pending).append(out)
        gone_recorded, gone_lost = self._from_chats(convs, listed_keys, rooms, info, docs, docs_status, now)
        recorded += gone_recorded
        pending += gone_lost
        for item in pending:
            self._attach_brief(item, briefs)
        pending.sort(key=self._order)
        recorded.sort(key=lambda x: (x.get("at") or "", x["key"]), reverse=True)
        pilot = self._pilot_items(info, rooms, now)  # 驾驶引擎：没答的红线问题、没签的授权书
        terminal = self._terminal(state, now, rooms)
        human = [self._human_item(x, *hit) for x in pending if (hit := human_gate(x["question"]))]
        if human:  # 问的是四个人工节点之一：不在小镇里回复
            moved = {x["key"] for x in human}
            pending = [x for x in pending if x["key"] not in moved]
            terminal = human + terminal
        counted = [x for x in pending if x["counted"]]
        shown = terminal[:MAX_TERMINAL_ITEMS]
        all_asks = self._chat_asks(chat, info)
        asks = all_asks if include_asks else []  # 没配对的浏览器：条目不给，只在角标里留个数
        room_items = pending + human
        return {
            "generated_at": now.isoformat(timespec="seconds"),
            "items": asks + pilot + pending[:MAX_REPLY_ITEMS] + shown,
            "recorded_recent": recorded[:MAX_RECORDED],
            "counts": {"badge": len(all_asks) + sum(1 for x in pilot if x["counted"]) + len(counted) + sum(1 for x in shown if x["counted"]),
                       "chat_ask": len(all_asks),
                       "autopilot_ask": sum(1 for x in pilot if x["kind"] == "autopilot_ask"),
                       "autopilot_charter": sum(1 for x in pilot if x["kind"] == "autopilot_charter"),
                       "reply": len(counted), "reply_listed": len(pending),
                       "replying": sum(1 for x in pending if x["state"] == "replying"),
                       "maybe_done": sum(1 for x in pending if x["bucket"] == "maybe_done"),
                       "deferred": sum(1 for x in pending if x["bucket"] == "deferred"),
                       "terminal": len(shown), "recorded_recent": len(recorded[:MAX_RECORDED])},
            "reply_enabled": reply_ok, "reply_reason": reply_reason,
            "docs": docs_status,
            # 这个浏览器能开待办终端的房间；每个房间还有几件没整理
            "term_rooms": chat.todo_term_rooms() if include_asks and hasattr(chat, "todo_term_rooms") else [],
            "briefs": {key: {"status": brief_status[key],
                             "items": sum(1 for x in room_items if x["room"] == key),
                             "missing": sum(1 for x in room_items if x["room"] == key and needs_brief(x))}
                       for key in rooms},
        }

    def _pilot_items(self, info, rooms, now) -> list:
        """驾驶引擎的两个来源（town/autopilot.py 算好、清洗过）：没答的红线问题、没签的授权书。引擎那边出错，待办照样出。"""
        if self.autopilot is None:
            return []
        try:
            return self.autopilot.todo_items(info=info, rooms=rooms, now=now)
        except Exception:  # noqa: BLE001
            return []

    def _card_driver(self, card, drive, rooms):
        """这张中台卡片是不是归引擎驾驶的项目的（卡片的任务 → 事件的对象 → 协议 → 授权书）。是就返回那个项目的看板信息，不是返回 None。"""
        task_id = _int(card.get("task_id"))
        if task_id is None or not any(p["driven"] for p in drive["projects"].values()):
            return None
        rows = hubtasks.read_tasks(self.root, task_id)
        key = self.autopilot.subject_owner(rows[0].get("subject"), drive, rooms) if rows else None
        project = drive["projects"].get(key) if key else None
        return project if project and project["driven"] else None

    @staticmethod
    def _chat_asks(chat, info) -> list:
        """对话亭完整模式里在等你确认的（kind "chat_ask"）：只给清洗过的一句话，完整内容只在对话面板的确认卡里。"""
        try:
            view = chat.pending_view() if chat is not None and hasattr(chat, "pending_view") else None
        except Exception:  # noqa: BLE001  待办照样出
            view = None
        out = []
        for item in (view or {}).get("items") or []:
            meta = info.get(item["room"], {})
            out.append({"key": f"ask:{item['ask_id']}", "kind": "chat_ask", "project": item["room"],
                        "short": meta.get("short") or item["room"], "project_name": meta.get("name") or item["room"],
                        "color": meta.get("color"), "room": item["room"], "conversation_id": item["conversation_id"],
                        "job_id": item["job_id"], "ask_id": item["ask_id"], "ask_kind": item["kind"],
                        "title": item["title"], "since": item["since"], "deadline_at": item["deadline_at"],
                        "wait_left_s": item.get("wait_left_s"), "counted": True})
        return out

    # ----- 项目和 portfolio -----

    @staticmethod
    def _projects(pf, rooms) -> dict:
        out = {}
        for p in _dicts(pf.get("projects")):
            if isinstance(p.get("key"), str):
                out[p["key"]] = {"short": p.get("short") or p["key"], "name": p.get("name") or p["key"],
                                 "color": p.get("color")}
        out.setdefault("hq", {"short": "总体", "name": "总体管理", "color": None})
        for key, room in rooms.items():
            out.setdefault(key, {"short": room["name"], "name": room["name"], "color": None})
        return out

    def _portfolio_lists(self, pf, registry) -> dict:
        """portfolio 里每个项目（和 hq）的待拍板，带上每条的来源（overview.html#…、status.json、registry.json）。"""
        extra_ids = {}
        for raw in _dicts((registry or {}).get("projects") if isinstance(registry, dict) else None):
            spec = raw.get("decisions") if isinstance(raw.get("decisions"), dict) else {}
            if isinstance(raw.get("key"), str):
                extra_ids[raw["key"]] = {x.get("id") for x in _dicts(spec.get("extra"))}
        out = {}
        for p in _dicts(pf.get("projects")):
            key = p.get("key")
            block = p.get("decisions") if isinstance(p.get("decisions"), dict) else {}
            source = block.get("source") if isinstance(block.get("source"), str) else None
            base = {"摘要": "status.json", "登记": "registry.json", "实测": "采集器快照", None: "registry.json"}.get(source, source)
            rows = []
            for item in _dicts(block.get("items")):
                origin = "registry.json" if item.get("id") in extra_ids.get(key, set()) else base
                rows.append(dict(item, origin=origin))
            out[key] = rows
        hq = pf.get("hq") if isinstance(pf.get("hq"), dict) else {}
        block = hq.get("decisions") if isinstance(hq.get("decisions"), dict) else {}
        out["hq"] = [dict(item, origin="registry.json#hq") for item in _dicts(block.get("items"))]
        return out

    def _attach_brief(self, item, briefs) -> None:
        """把待办终端写的说明放到条目上。问题改过了（散列对不上）标 stale；这件事自己没有选项的，说明里的选项也能点。"""
        entry = (briefs.get(item["room"]) or {}).get(item["key"])
        item["brief"] = None
        if not entry:
            return
        options = []
        rows = [(self._text(o["label"], 80), o) for o in entry["options"]]
        rows = [(label, o) for label, o in rows if label]
        labels = _choices(label for label, _ in rows)
        for label, (_, row) in zip(labels, rows):
            options.append({"label": label, "effect": self._text(row.get("effect"), 240),
                            "recommended": row.get("recommended") is True})
        options.sort(key=lambda o: not o["recommended"])
        stale = entry["q"] != _hash(_item_question(item))
        item["brief"] = {"why_you": self._text(entry["why_you"], 400), "impact": self._text(entry["impact"], 400),
                         "recommend_reason": self._text(entry["recommend_reason"], 400), "options": options, "stale": stale}
        if options and not stale and not item["options"]:
            item["options"] = [o["label"] for o in options]
            item["options_text"] = None

    def _project_items(self, project, rows, doc) -> list:
        """一个项目的条目：portfolio 的 + NOW「等你拍板」+ DECISIONS「待你确认」，按编号合并（没有编号的按问题合并）。"""
        out, by_key = [], {}

        def put(item):
            key = item["id"] or "h:" + _hash(item["question"])
            old = by_key.get(key)
            if old is None:
                by_key[key] = item
                out.append(item)
            else:
                _merge(old, item)

        for row in rows:
            ident = self.clean_id(row.get("id")) if isinstance(row.get("id"), str) else None
            question = self._text(row.get("title"), 300) or ident
            if not question:
                continue
            put({"id": ident, "question": question, "options": [], "options_text": None, "recommendation": None,
                 "blocked": None, "answer_in": self._text(row.get("answer_in"), 60), "wait_days": _int(row.get("wait_days")),
                 "when": self._text(row.get("when"), 40), "done_like": row.get("done_like") is True,
                 "done_note": self._text(row.get("done_note"), 160), "sources": [row.get("origin") or "登记"],
                 "confirm_text": None, "from_now": False, "origins": {project}})
        now_doc = (doc or {}).get("now") or {}
        for bullet in now_doc.get("pending") or []:
            ident = self.clean_id(bullet.get("id")) if bullet.get("id") else None
            question = self._text(bullet.get("question"), 600)
            if not question:
                continue
            options = _choices(self._text(x, 160) for x in bullet.get("options") or [])
            put({"id": ident, "question": question, "options": options,
                 "options_text": self._text(bullet.get("options_text"), 600),
                 "recommendation": self._text(bullet.get("recommendation"), 400),
                 "blocked": self._text(bullet.get("blocked"), 400), "answer_in": None, "wait_days": None,
                 "when": None, "done_like": False, "done_note": None, "sources": [SRC_NOW], "confirm_text": None,
                 "from_now": True, "origins": {project}})
        dec_doc = (doc or {}).get("decisions") or {}
        for entry in dec_doc.get("confirm") or []:
            ident = self.clean_id(entry.get("id")) if entry.get("id") else None
            question = self._text(entry.get("question"), 600)
            if not question:
                continue
            put({"id": ident, "question": question, "options": [], "options_text": None, "recommendation": None,
                 "blocked": None, "answer_in": None, "wait_days": None, "when": None, "done_like": False,
                 "done_note": None, "sources": [SRC_CONFIRM],
                 "confirm_text": self._text(" ".join(x for x in (entry.get("question"), entry.get("relay")) if x), 600),
                 "from_now": False, "origins": {project}, "confirm": True})
        return out

    @staticmethod
    def _put(merged, owner, item) -> None:
        key = (owner, item["id"] or "h:" + _hash(item["question"]))
        old = merged.get(key)
        if old is None:
            merged[key] = item
        else:
            _merge(old, item)

    # ----- 一条的状态 -----

    @staticmethod
    def _where(owner, item, docs, conv):
        """已记的证据：归属项目（以及出现过的项目）的 DECISIONS 里有这个编号，或者引用了这件待办的小镇对话。没有返回 None。"""
        for project in [owner] + sorted(set(item.get("origins") or ()) - {owner}):
            dec = (docs.get(project) or {}).get("decisions") or {}
            hit = (dec.get("recorded") or {}).get(item["id"]) if item["id"] else None
            if hit and not item.get("confirm"):
                return {"file": "docs/DECISIONS.md", "section": hit["section"], "date": hit["date"], "project": project}
            if conv and conv["conversation_id"].lower() in (dec.get("cited") or set()):
                return {"file": "docs/DECISIONS.md", "section": "引用了这段小镇对话", "date": None, "project": project}
        return None

    @staticmethod
    def _unverified(owner, item, conv, docs_status) -> str:
        """回答说"已记"、文档里却找不到时的说明。"""
        status = (docs_status.get(owner) or {}).get("decisions")
        what = f"编号 {item['id']}" if item["id"] else "这一条"
        cite = f"，也没有引用「小镇 {conv['conversation_id']}」" if conv else ""
        where = (f"{owner} 的 docs/DECISIONS.md 里没找到{what}{cite}" if status == "ok"
                 else f"{owner} 的 docs/DECISIONS.md 读不出来（{status or '没有房间'}），核实不了")
        return f"回答说已记，但{where}：可能没写成功，看一眼对话；可以再回复一次，或者让项目主会话补记"

    def _finish(self, owner, item, rooms, info, docs, docs_status, convs, key=None) -> dict:
        room = rooms.get(owner)
        key = key or (f"{owner}:{item['id']}" if item["id"] else f"{owner}:h:{_hash(item['question'])}")
        conv = convs.get(key)
        where = self._where(owner, item, docs, conv)
        state, note = _chat_state(conv)
        if state == "recorded" and not where:
            # 只信文档：回答写了"已记"，DECISIONS 里却没有（没写成功、写错了地方，或者模型说错了），照样要你看
            state, note = "answered", self._unverified(owner, item, conv, docs_status)
        recorded = bool(where)
        notes = list(item.get("extra_notes") or [])
        if recorded:
            if any("overview.html" in s for s in item["sources"]):
                notes.append("overview.html 还没同步（由管理会话改）")
            if SRC_NOW in item["sources"]:
                notes.append("NOW「等你拍板」还挂着它")
        bucket = "deferred" if item["when"] else ("maybe_done" if item["done_like"] else "pending")
        # 已经建档：NOW 和 DECISIONS 都读得出来（决定要记进 DECISIONS；真正给哪几条写规则，起作业前由 chat.todo_doc_files 再定）
        status = docs_status.get(owner) or {}
        docs_ok = room is not None and status.get("now") == "ok" and status.get("decisions") == "ok"
        summary = conv["summary"] if conv else {}
        last = summary.get("last_turn_todo") or {}
        project_info = info.get(owner) or {"short": owner, "name": owner, "color": None}
        out = {
            "key": key, "kind": "reply", "project": owner, "short": project_info["short"], "project_name": project_info["name"],
            "color": project_info["color"], "room": room["key"] if room else None,
            "room_label": room["cwd_label"] if room else None,
            "id": item["id"], "question": item["question"], "options": item["options"],
            "options_text": item["options_text"] if not item["options"] else None,
            "recommendation": item["recommendation"], "blocked": item["blocked"], "answer_in": item["answer_in"],
            "wait_days": item["wait_days"], "when": item["when"], "done_like": item["done_like"],
            "done_note": item["done_note"], "confirm_text": item["confirm_text"],
            "source": item["sources"][0] if item["sources"] else None, "sources": item["sources"],
            "bucket": bucket, "state": "replying" if conv and conv.get("running_job") else (
                "recorded" if recorded else state),
            "state_note": note, "notes": notes, "recorded": recorded, "where": where,
            "docs": docs_ok, "can_reply": room is not None,
            "reply_note": None if room else "这个项目没有可用的对话房间，回复不了",
            "conversation_id": conv["conversation_id"] if conv else None,
            "running_job": conv.get("running_job") if conv else None,
            # 读出来再清洗一遍（和对话亭的 message_view 一样）：旧记录也不会把地址、邮箱、密钥给网页
            "last_reply": {"at": summary.get("last_turn_at"),
                           "choice": self._text(last.get("choice"), 200) if isinstance(last.get("choice"), str) else None,
                           "words": town_chat.scrub_reply(last.get("words")) if isinstance(last.get("words"), str) else "",
                           "tail": summary.get("last_reply_tail") or ""}
            if conv else None,
            "at": summary.get("last_reply_at") or (where or {}).get("date"),
        }
        out["state_label"] = STATE_LABELS[out["state"]]
        out["counted"] = not recorded and bucket == "pending" and out["state"] in COUNTED_STATES
        return out

    def _from_chats(self, convs, listed_keys, rooms, info, docs, docs_status, now) -> tuple:
        """已经从来源里消失、但这几天在小镇里回复过并且回复写了"已记"的待办：DECISIONS 里找得到的留在"最近已记"；
        找不到的（NOW 里删掉了、决定却没记进去）放回要你回复的那组，写明没找到，免得这个决定悄悄丢了。
        返回 (最近已记, 放回去的)。"""
        recorded, lost = [], []
        for key, conv in convs.items():
            if key in listed_keys:
                continue
            state, note = _chat_state(conv)
            summary = conv["summary"]
            at = _parse_local(summary.get("last_reply_at"))
            if state != "recorded" or at is None or (now - at).days > RECENT_DAYS:
                continue
            last = summary.get("last_todo") or summary.get("last_turn_todo") or {}
            owner = conv["room"]
            ident = self.clean_id(last.get("id")) if isinstance(last.get("id"), str) else None
            question = self._text(last.get("question"), 600) or summary.get("title")
            item = {"id": ident, "question": question or key, "origins": {owner}}
            where = self._where(owner, item, docs, conv)
            if where is None:
                options = _choices(self._text(x, 160) for x in last.get("options") or [] if isinstance(x, str))
                source = self._text(last.get("source"), 80)
                item.update({"options": options, "options_text": None,
                             "recommendation": self._text(last.get("recommendation"), 400), "blocked": None,
                             "answer_in": None, "wait_days": None, "when": None, "done_like": False, "done_note": None,
                             "sources": [SRC_TOWN], "confirm_text": None, "from_now": False,
                             "extra_notes": [f"原来在 {source or '项目文档或登记'}，现在已经不在了，决定却没在 DECISIONS 里找到"]})
                lost.append(self._finish(owner, item, rooms, info, docs, docs_status, convs, key=key))
                continue
            project_info = info.get(owner) or {"short": owner, "name": owner, "color": None}
            recorded.append({
                "key": key, "kind": "reply", "project": owner, "short": project_info["short"],
                "project_name": project_info["name"], "color": project_info["color"], "room": owner,
                "id": ident, "question": question,
                "state": "recorded", "state_label": STATE_LABELS["recorded"],
                "state_note": note, "notes": [], "recorded": True, "where": where,
                "tail": summary.get("last_reply_tail") or "", "conversation_id": conv["conversation_id"],
                "running_job": None, "at": summary.get("last_reply_at"),
            })
        return recorded, lost

    @staticmethod
    def _order(item):
        bucket = {"pending": 0, "maybe_done": 1, "deferred": 2}[item["bucket"]]
        wait = item["wait_days"] if item["wait_days"] is not None else -1
        project = (1 + PROJECT_ORDER.index(item["project"]), "") if item["project"] in PROJECT_ORDER else (0, item["project"])
        return (bucket, 0 if item["counted"] else 1, -wait, project, item["key"])

    # ----- 只能在终端定的 -----

    def _terminal(self, state, now, rooms) -> list:
        ask_room = "auto_agent" if "auto_agent" in rooms else None
        out = []
        decisions = state.get("decisions") if isinstance(state.get("decisions"), dict) else {}
        try:
            drive = self.autopilot.drive() if self.autopilot is not None else None
        except Exception:  # noqa: BLE001
            drive = None
        for card in _dicts(decisions.get("open")):
            ident = _int(card.get("id"))
            if ident is None or ident < 0:
                continue
            driver = self._card_driver(card, drive, rooms) if drive else None
            if driver is not None:
                # 归引擎驾驶的项目：起作业、收尾都由引擎接，这张旧卡片不算等你，也不给回卡片的命令（回了“同意”中台会另起一个任务，和引擎撞车）
                name = self._text(driver["name"], 80) or driver["key"]
                item = self._gate("hub", f"hub:{ident}", self._text(card.get("title"), 300) or f"卡片 #{ident}",
                                  f"中台的决策卡片 #{ident}（旧）", [], _days_since(_parse_local(card.get("created_at")), now), ask_room,
                                  how="不用处理", ref=str(ident),
                                  note=f"{name} 归引擎驾驶（签过授权书）：这一步由引擎接，这张旧卡片不用回。v2 迁移之后中台不再推这类卡片。")
                item.update({"counted": False, "engine": driver["key"], "why_you": "这张卡片是迁移之前中台按旧规则推的。",
                             "impact": "不用回：引擎按授权书接着做。回“同意”的话中台会另起一个任务，和引擎撞车。"})
                out.append(item)
                continue
            options = [o for o in card.get("options") or [] if isinstance(o, str) and o.strip()] or ["同意", "拒绝"]
            commands, skipped = [], []
            for option in options[:6]:
                label = self._text(option, 200)
                word = shell_word(option)
                if word is None or label != option:  # 选项文字被清洗改过（像地址、密钥）或者以 - 开头：不拼命令
                    skipped.append(label or "?")
                    continue
                commands.append({"label": option, "command": f"python3 hub/hub.py decide {ident} {word}"})
            out.append(self._gate("hub", f"hub:{ident}", self._text(card.get("title"), 300) or f"卡片 #{ident}",
                                  f"中台的决策卡片 #{ident}" + (f"（任务 #{card['task_id']}）" if _int(card.get("task_id"))
                                                                  is not None else ""),
                                  commands, _days_since(_parse_local(card.get("created_at")), now), ask_room,
                                  note="这些选项要你自己在终端里输入：" + "、".join(skipped) if skipped else None,
                                  ref=str(ident)))
        out += [self._handed_over(item, drive, rooms) for item in self._protocols(now, ask_room) + self._statements(now, ask_room)]
        research = state.get("research") if isinstance(state.get("research"), dict) else {}
        for brief in _dicts(research.get("briefs")):
            status, name = brief.get("status"), brief.get("file")
            if not isinstance(status, str) or not BRIEF_AWAIT.search(status) or not isinstance(name, str) \
                    or not _visible(name):
                continue
            created = _parse_local(brief.get("created")) if isinstance(brief.get("created"), str) else None
            out.append(self._gate("brief", f"gate:brief:{name}", self._text(brief.get("title"), 300) or name,
                                  f"研究简报 research/briefs/{name} 的状态是「{self._text(status, 40)}」",
                                  [], _days_since(created, now), ask_room,
                                  how="在 Auto-Agent 的会话里逐节确认（确认后状态改成“已批准”）", ref=name))
        return out

    def _handed_over(self, item, drive, rooms) -> dict:
        """待批的协议或陈述属于引擎驾驶的项目、而且它的轨道把这一关交给了代批：不算等你，也不给批准命令
        （你批了反而和代批撞上）。别的照旧。"""
        if not drive or self.autopilot is None:
            return item
        try:
            if item["gate"] == "protocol":
                key = self.autopilot.subject_owner(item.get("ref"), drive, rooms)
            else:  # 审批包在 research/<课题>/formal/ 下：课题名对上授权书里某份简报的文件名
                rel = next((c.get("command") for c in item.get("commands") or [] if c.get("kind") == "path"), "") or ""
                topic = rel.split("/")[1] if rel.count("/") >= 2 else ""
                key = next((k for k, p in drive["projects"].items()
                            if topic and any(Path(b).stem.endswith(topic) for b in p.get("briefs") or [])), None)
            project = drive["projects"].get(key) if key else None
            if not project or not project.get("driven"):
                return item
            modes = self.autopilot.policy().get("modes") or {}
            how = ((modes.get(project.get("mode")) or {}).get("gates") or {}).get(item["gate"])
        except Exception:  # noqa: BLE001  引擎那边读不了：照旧当成等你批，不能悄悄少算一件
            return item
        if how != "delegate":
            return item
        name = self._text(project.get("name"), 80) or key
        item.update({"counted": False, "engine": key, "commands": [], "how": "不用处理",
                     "note": f"{name} 归引擎驾驶：这一关由独立审查代批，通过了记录里会写明是代批、不是你批的；没过会交回主管改。",
                     "why_you": "这个项目的授权书把这一关交给了代批。", "impact": "不用批。你想自己把关，就把授权书改成半自动再签一次。"})
        return item

    def _gate(self, gate, key, title, detail, commands, wait_days, ask_room, how=None, note=None, ref=None) -> dict:
        why_you, impact = GATE_NOTES[gate]
        return {"key": key, "kind": "terminal", "gate": gate, "gate_label": GATE_LABELS[gate], "ref": ref, "why_you": why_you, "impact": impact,
                "title": title, "detail": self._text(detail, 300), "commands": commands, "wait_days": wait_days,
                "how": how or "在这里看内容、点批准，或者复制命令到终端里运行；只能你本人做，Claude 不代答",
                "note": note, "project": "auto_agent", "room": ask_room, "counted": True}

    def _human_item(self, item, gate, label) -> dict:
        """项目文档里问到四个人工节点之一的待办，照终端那组的样子：没有回复和命令，"问 Claude"开这个项目的房间。
        角标照原来的算法（到阶段再定、可能已经不用定的不数）。"""
        bits = [f"{item['short']} · {item['source'] or '项目文档'}"]
        if item["options"]:
            bits.append("选项：" + " / ".join(item["options"]))
        if item["recommendation"]:
            bits.append(f"建议：{item['recommendation']}")
        return {"key": item["key"], "kind": "terminal", "gate": "human", "gate_label": f"人工节点·{label}",
                "human_gate": gate, "ref": item["id"], "title": item["question"], "detail": self._text("；".join(bits), 300),
                "brief": item.get("brief"), "why_you": f"{label}是四个人工节点之一（CLAUDE.md），只能你本人定，Agent 不代答。",
                "commands": [], "wait_days": item["wait_days"], "options": item["options"],
                "how": f"{label}是四个人工节点之一，要你本人定：在这里定，或者在这个项目的主会话里说；Claude 不代答",
                "note": None, "project": item["project"], "short": item["short"], "room": item["room"],
                "counted": item["counted"]}

    def _inside(self, path: Path) -> bool:
        try:
            return Path(os.path.realpath(path)).is_relative_to(Path(os.path.realpath(self.root)))
        except (OSError, ValueError):
            return False

    def _mtime_days(self, path: Path, now):
        try:
            return _days_since(datetime.datetime.fromtimestamp(os.stat(path).st_mtime), now)
        except OSError:
            return None

    def _protocols(self, now, ask_room) -> list:
        """experiments/<编号>/protocol.json 里写的 id 和目录名一致、不在 approved_protocols.json 里的协议。
        批准脚本要求协议就放在 experiments/<id>/protocol.json，所以目录名就是命令里的参数（只认安全的写法）。"""
        folder = self.root / "experiments"
        manifest = self.files.get(folder / "approved_protocols.json", _read_json, {})
        approved = {x.get("id"): x for x in _dicts(manifest.get("protocols") if isinstance(manifest, dict) else None)}
        out = []
        for entry in _scan(folder):
            name = entry.name
            if not _visible(name) or not SAFE_NAME.match(name):
                continue
            path = folder / name / "protocol.json"
            if not self._inside(path) or not path.is_file():
                continue
            changed = False
            if name in approved:  # 批准后被改过的也要重批（11-06 的事故：改了没人知道，要等夜检才报红）
                recorded = approved[name].get("sha256")
                try:
                    changed = bool(recorded) and hashlib.sha256(path.read_bytes()).hexdigest() != recorded
                except OSError:
                    continue
                if not changed:
                    continue
            spec = self.files.get(path, _read_json, None)
            if not isinstance(spec, dict) or spec.get("id") != name:
                continue  # 写坏了，或者 id 和目录名对不上：批准脚本本来就会拒绝，先不列
            readme = folder / name / "protocol.md"
            out.append(self._gate("protocol", f"gate:protocol:{name}", self._text(spec.get("title"), 300) or name,
                                  f"实验协议 experiments/{name}/protocol.json "
                                  + ("批准后被改过，要重批" if changed else "还没批准")
                                  + ("，先看 protocol.md" if readme.is_file() else ""),
                                  [{"label": "批准（终端里要你输入协议编号确认）",
                                    "command": f"python3 tools/approve_protocol.py experiments/{name}/protocol.json"}],
                                  self._mtime_days(path, now), ask_room, ref=name))
        return out

    def _statements(self, now, ask_room) -> list:
        """research/<课题>/formal/*-approval.md 审批包里批准命令的 --id 不在 lean/approved.json 里的。
        小镇不拼批准命令：完整命令在审批包最后一节，先读审批包再在终端运行；这里只给审批包的路径。"""
        manifest = self.files.get(self.root / "lean" / "approved.json", _read_json, {})
        approved = {x.get("id") for x in _dicts(manifest.get("statements") if isinstance(manifest, dict) else None)}
        out = []
        for topic in _scan(self.root / "research"):
            if not _visible(topic.name) or not SAFE_NAME.match(topic.name):
                continue
            formal = self.root / "research" / topic.name / "formal"
            for entry in _scan(formal):
                name = entry.name
                if not name.endswith("-approval.md") or not _visible(name) or not SAFE_NAME.match(name):
                    continue
                path = formal / name
                if not self._inside(path) or not path.is_file():
                    continue
                text = self.files.get(path, _read_head, None)
                if not isinstance(text, str):
                    continue
                start = text.find("approve_statement.py")
                found = STATEMENT_ID.search(text, start, start + 600) if start >= 0 else None
                if found is None or found.group(1) in approved:
                    continue  # 读不出编号就不列（不确定的不当成待批准）
                rel = f"research/{topic.name}/formal/{name}"
                title = next((line.lstrip("#").strip() for line in text.splitlines() if line.startswith("#")), None)
                out.append(self._gate("statement", f"gate:statement:{found.group(1)}",
                                      self._text(title, 300) or found.group(1),
                                      f"Lean 陈述 {found.group(1)} 还没批准；审批包 {rel}",
                                      [{"label": "审批包的路径：批准命令在包的最后一节", "command": rel, "kind": "path"}],
                                      self._mtime_days(path, now), ask_room,
                                      how="先读审批包，再在终端里运行包里最后一节的批准命令（只能你本人运行）",
                                      ref=found.group(1)))
        return out


def _merge(old: dict, new: dict) -> None:
    """同一件事的两份：NOW 的问题、选项、建议、卡住了优先；等了几天取大的；来源合在一起（NOW 排最前）。"""
    if new.get("from_now") and not old.get("from_now"):
        for name in ("question", "options", "options_text", "recommendation", "blocked"):
            if new.get(name):
                old[name] = new[name]
        old["from_now"] = True
    else:
        for name in ("question", "options", "options_text", "recommendation", "blocked"):
            if not old.get(name) and new.get(name):
                old[name] = new[name]
    for name in ("answer_in", "when", "done_note", "confirm_text"):
        if not old.get(name) and new.get(name):
            old[name] = new[name]
    if new.get("done_like"):
        old["done_like"] = True
    if new.get("confirm"):
        old["confirm"] = True
    waits = [w for w in (old.get("wait_days"), new.get("wait_days")) if w is not None]
    old["wait_days"] = max(waits) if waits else None
    sources = old["sources"] + [s for s in new["sources"] if s not in old["sources"]]
    old["sources"] = sorted(sources, key=lambda s: (s != SRC_NOW, s != SRC_CONFIRM))
    old["origins"] = set(old.get("origins") or ()) | set(new.get("origins") or ())


def _chat_state(conv):
    """对话亭记录 → (状态, 说明)。没有对话是待回复；在跑是回复中；最后一行"已记："是已记，
    "没有改文档："是没入档；出错、超时、没答完（服务器中途重启）是出错；其余是已回复（等入档）。"""
    if not conv:
        return "pending", None
    if conv.get("running_job"):
        return "replying", None
    summary = conv["summary"]
    if not summary.get("last_turn_job"):
        return "pending", None
    if not summary.get("last_turn_answered"):
        return "error", "上一轮没有答完（小镇服务器可能中途重启过），可以重试"
    status = summary.get("last_reply_status")
    if status == "timeout":
        return "error", "上一轮超时停了，可以重试"
    if status == "error":
        return "error", "上一轮出错了，可以重试"
    if status == "cancelled":
        return "pending", "上一轮你停掉了"
    tail = summary.get("last_reply_tail") or ""
    if re.match(r"^已记\s*[：:]", tail):
        if "待你确认" in tail:
            return "answered", "Claude 把它写进了「待你确认」，还要你确认"
        return "recorded", tail
    if re.match(r"^没有改文档\s*[：:]", tail):
        return "not_recorded", tail
    return "answered", "回答最后一行没写“已记”或“没有改文档”，看一眼对话"
