"""项目群岛测试用的假 portfolio/：照设计文档 §3.3、§3.4 的写法造 registry、hosts、automations、
四份 status.json、evidence.jsonl、采集器快照和告警，并故意埋进 IP、邮箱、claude.ai 链接、密钥这些不该出现在输出里的东西。

时间以 NOW（本机洛杉矶时间 2026-11-03 04:15，北京 20:15）为准；测试里把本机时区固定成洛杉矶。
"""

import datetime
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

NOW = datetime.datetime(2026, 11, 3, 4, 15, 0)
LOCAL_TZ = ZoneInfo("America/Los_Angeles")
HOME = str(Path.home())
WY = f"{HOME}/projects"

IP_MARKER = "10.23.45.67"
IPV6_MARKER = "fe80::1ff:fe23:4567:890a"
EMAIL_MARKER = "someone.private@example.org"
USER_HOST_MARKER = "user@gpu-box"
CLAUDE_MARKER = "PF-ARTIFACT-77c1"
CLAUDE_LINK = f"https://claude.ai/public/artifacts/{CLAUDE_MARKER}"
WEBHOOK_MARKER = "PF-HOOK-5d2e"
WEBHOOK = f"https://open.feishu.cn/open-apis/bot/v2/hook/{WEBHOOK_MARKER}"
TOKEN_MARKER = "PFTOKEN998877"
SECRET_FILE_MARKER = "PF-SECRET-FILE-0c3b"
OVERLEAF_MARKER = "PF-OVERLEAF-4411"

ALPHA = {
    "key": "alpha", "name": "项目 Alpha（分层记忆）", "short": "Alpha", "chat_title": "管理 · 项目 Alpha",
    "kind": "paper", "plate": "nw", "color": "#2aa198",
    "outputs": {
        "papers": [
            {"id": "alpha-main", "title": "Hierarchical Memory Demo Paper", "venue": "主会长文",
             "dir": f"{WY}/alpha/paper_main", "page_limit": 8,
             "lines": ["alpha.main", "alpha.ablation", "alpha.theory", "alpha.paper", "alpha.scale"], "writer": "Alpha 管理会话"},
            {"id": "alpha-backup", "title": "Adaptive Budget Demo Paper", "venue": "备选投稿",
             "dir": f"{WY}/alpha/paper", "lines": ["alpha.backup"], "writer": "Alpha 根会话",
             "dormant_until": "A13"}],
        "competitions": []},
    "deadlines": [
        {"id": "alpha-submit", "label": "投稿截止", "date": "2027-01-04", "time": "23:59", "tz": "AoE", "kind": "submit",
         "certainty": "estimated", "source": "review_notes.md；官方页仍是 TBA"},
        {"id": "alpha-freeze", "label": "实验冻结", "date": "2026-12-15", "alt": ["2026-12-01"], "tz": "Asia/Shanghai",
         "kind": "freeze", "certainty": "conflict", "source": "MAIN_PLAN §6 写 12-15；章程和图谱写 12-01"},
        {"id": "alpha-gc", "label": "G-C：做不做规模实验", "date": "2026-11-15", "tz": "Asia/Shanghai", "kind": "gate",
         "certainty": "internal", "source": "MAIN_PLAN §4"},
        {"id": "alpha-old", "label": "已经过去的节点", "date": "2026-10-21", "tz": "Asia/Shanghai", "kind": "gate",
         "certainty": "internal"},
        {"id": "bad date", "label": "编号坏了", "date": "2026-13-45"},
    ],
    "lines": [
        {"id": "alpha.main", "name": "主线 1 · 主实验对照（G-B）", "track": "research", "evidence": "legacy",
         "paper": "alpha-main",
         "stations": {"brief": "external", "lit": "external", "math": "external", "protocol": "none", "run": "active",
                      "audit": "verified", "figure": "none", "paper": "active", "submit": "planned"},
         "nodes": {"brief": "missing", "statement": "outside", "protocol": "outside", "submit": "not_reached"},
         "driver": {"type": "session", "ref": "Alpha 管理会话 08218eec"}, "level_target": "L1", "hub_rules": [],
         "hosts": [{"host": "cluster", "gpus": [2, 4, 5], "workdir": "/data/shared/alpha"}],
         "blockers": [{"kind": "result", "text": "基线组 seed 43/44", "eta": "2026-11-03T18:00+08:00"},
                      {"kind": "decision", "ref": "A13"}],
         "gate": "G-B", "outputs": ["paper_main 主表 tab:main"]},
        {"id": "alpha.ablation", "name": "主线 2 · 消融与效率分析", "track": "research",
         "evidence": "legacy", "paper": "alpha-main",
         "stations": {"brief": "external", "lit": "external", "math": "none", "protocol": "none", "run": "active",
                      "audit": "none", "figure": "none", "paper": "planned", "submit": "planned"},
         "driver": {"type": "session", "ref": "Alpha 管理会话"}, "level_target": "L1",
         "hub_rules": ["每晚关卡和审计", "已经删掉的规则"],
         "blockers": [{"kind": "engineering", "text": "E6：eval.py 尚未支持新选项"}]},
        {"id": "alpha.theory", "name": "主线 3 · 理论与 Lean", "track": "theory", "evidence": "legacy",
         "paper": "alpha-main",
         "stations": {"brief": "external", "lit": "external", "counterex": "external", "statement": "external",
                      "prove": "external", "gate": "none", "section": "active"},
         "nodes": {"statement": "outside"}, "driver": {"type": "session", "ref": "理论 fork 4681216f"},
         "level_target": "L3", "hub_rules": ["陈述批准后开始证明"],
         "lean": {"dir": f"{WY}/manager/projects/alpha/math/lean", "theorems": 7}},
        {"id": "alpha.paper", "name": "主线 4 · 主会稿 paper_main", "track": "research", "evidence": "legacy",
         "paper": "alpha-main", "stations": {"paper": "active", "submit": "planned"},
         "driver": {"type": "session", "ref": "Alpha 管理会话"}, "level_target": "L1",
         "blockers": [{"kind": "decision", "ref": "A7"}, {"kind": "decision", "ref": "A15"}]},
        {"id": "alpha.backup", "name": "主线 5 · 备选退路", "track": "research", "evidence": "legacy",
         "paper": "alpha-backup", "state": "dormant", "driver": {"type": "session", "ref": "Alpha 根会话"},
         "level_target": "L0", "blockers": [{"kind": "decision", "ref": "A13"}]},
        {"id": "alpha.scale", "name": "主线 6 · 规模与下游评测 E7", "track": "research", "evidence": "legacy",
         "paper": "alpha-main", "state": "lot", "driver": {"type": "none"}, "level_target": "L0",
         "blockers": [{"kind": "decision", "ref": "A14"}]},
        {"id": "alpha.retired", "name": "归档的旧主线", "track": "research", "archived": True},
        {"id": "alpha.main", "name": "重复的编号（只认第一条）", "track": "research"},
        {"id": "../escape", "name": "坏编号"},
    ],
    "gates": [
        {"id": "G-B", "line": "alpha.main", "decision": "A13", "set_on": "2026-11-02", "set_before_results": True,
         "confirmed_by": "你 11-02 在 Alpha 管理会话的原话",
         "criteria": [{"name": "主预算", "where": "主预算配置（设定 A）", "stat": "三种子均值差", "pass_if": "<= -0.005"},
                      {"name": "深处", "where": "8K–16K", "stat": "三种子均值差", "pass_if": "<= -0.01"}],
         "note": "阈值原写\"暂定\"，建议按原值冻结（§5.3）"}],
    "decisions": {"source": {"file": f"{WY}/manager/overview.html", "key": "alpha"}, "extra": []},
    "negatives": [
        {"text": "等预算对照检验未通过（10-22）", "line": "alpha.backup"},
        {"text": "长序列设定下单预算基线占优（10-31）", "line": "alpha.backup"},
        {"text": "配置 B 比基线差 0.007", "line": "alpha.main"},
        {"text": "免微调直接压缩代价 +0.067", "line": "alpha.ablation"}],
    "artifacts": [
        {"title": "研究推进图谱 · Alpha", "kind": "local", "path": f"{WY}/manager/研究推进图谱.html#alpha",
         "writer": "Alpha 管理会话"},
        {"title": "Alpha 关键技术", "kind": "claude", "state": "retired", "updated": "2026-10-22",
         "ref": CLAUDE_LINK, "url": CLAUDE_LINK, "local": f"{WY}/manager/site/alpha/", "show_link": False},
        {"title": "Overleaf 共享稿", "kind": "link", "path": f"https://www.overleaf.com/{OVERLEAF_MARKER}"}],
    "automations": ["cluster-alpha-queue"],
    "sources": [{"path": f"{WY}/manager/projects/alpha/STATUS.md", "stale_after_h": 48}],
    "house_rules": ["只用本地页面，不放 claude.ai 链接"],
    "user_keeps": ["A13", "A14", "A15", "A7"],
}

BETA = {
    "key": "beta", "name": "项目 Beta（表征记忆）", "short": "Beta", "kind": "paper", "plate": "ne", "color": "#8e6bd9",
    "outputs": {"papers": [{"id": "beta-conf", "title": "Structured Memory Demo Paper", "venue": "会议投稿"}]},
    "deadlines": [
        {"id": "beta-submit", "label": "会议投稿", "date": "2027-03-01", "tz": "Asia/Shanghai", "kind": "submit",
         "certainty": "estimated"},
        {"id": "beta-freeze", "label": "内部冻结", "date": "2027-01-31", "kind": "freeze", "certainty": "internal"}],
    "lines": [
        {"id": "beta.A", "name": "A 早期探索（负结论）", "track": "research", "evidence": "legacy", "state": "closed",
         "stations": {"run": "closed", "audit": "closed"}},
        {"id": "beta.B", "name": "B 核心机制（主线）", "track": "research", "evidence": "protocol",
         "stations": {"brief": "external", "lit": "external", "math": "external", "protocol": "planned",
                      "run": "blocked", "audit": "verified"},
         "driver": {"type": "session", "ref": "Beta 管理会话"}, "level_target": "L3",
         "blockers": [{"kind": "decision", "ref": "M-min", "text": "最小方案等你批"}, {"kind": "gpu", "text": "0 卡"}]},
        {"id": "beta.C", "name": "C 数学与 Lean", "track": "theory", "evidence": "legacy",
         "stations": {"counterex": "external", "statement": "external", "prove": "external"},
         "lean": {"theorems": 39}},
        {"id": IP_MARKER, "name": "编号写成了地址（编号原样返回，所以整条不要）", "track": "research"},
    ],
    "decisions": {"source": {"file": f"{WY}/manager/overview.html", "key": "beta"}, "extra": []},
    "negatives": [{"text": "标准基准上七个版本都不显著", "line": "beta.A"}],
}

GAMMA = {
    "key": "gamma", "name": "项目 Gamma（长程规划）", "short": "Gamma", "kind": "paper", "plate": "sw",
    "color": "#f08a3c",
    "outputs": {"papers": [{"id": "gamma-paper1", "title": "论文一", "venue": "会议投稿"}]},
    "deadlines": [
        {"id": "gamma-submit", "label": "论文一投稿", "date": "2027-03-01", "tz": "Asia/Shanghai", "kind": "submit",
         "certainty": "estimated"},
        {"id": "gamma-freeze", "label": "12 月中冻结", "date": "2026-12-15", "tz": "Asia/Shanghai", "kind": "freeze",
         "certainty": "internal"}],
    "lines": [
        {"id": "gamma.step1", "name": "1 数据管线对齐", "track": "research", "evidence": "legacy",
         "stations": {"brief": "external", "run": "blocked"}, "driver": {"type": "session", "ref": "Gamma 根会话"},
         "level_target": "L1"},
        {"id": "gamma.step2", "name": "2 指令遵循模块", "track": "research", "evidence": "legacy",
         "stations": {"run": "planned"}},
    ],
    "decisions": {"source": {"file": f"{WY}/manager/overview.html", "key": "gamma"}, "extra": []},
}

DELTA = {
    "key": "delta", "name": "项目 Delta（仿真竞赛）", "short": "Delta", "kind": "mixed", "plate": "se",
    "color": "#d9468f",
    "outputs": {
        "competitions": [{"id": "arenacup", "name": "仿真控制挑战赛",
                          "quota": {"total": 20, "used": 2, "per_day": 1},
                          "upload_window": {"from": "10:00", "to": "18:00", "tz": "Asia/Shanghai"},
                          "uploader": "你本人", "ranking": "只算 12-03 当天 Elo（每日重置），前 16 晋级",
                          "final": "决赛 BO3"}],
        "papers": [{"id": "delta-operator", "venue": "未定", "lines": ["delta.B"], "writer": "AI 操作员会话"},
                   {"id": "delta-merged", "venue": "未定（只有仿真）", "lines": ["delta.A", "delta.B"],
                    "dormant_until": "2026-12-03"}]},
    "deadlines": [
        {"id": "delta-prelim", "label": "初赛截止", "date": "2026-12-03", "tz": "Asia/Shanghai",
         "kind": "competition", "certainty": "official"},
        {"id": "delta-final", "label": "决赛开始", "date": "2026-12-10", "alt": ["2026-12-04"], "tz": "Asia/Shanghai",
         "kind": "competition", "certainty": "conflict"},
        {"id": "delta-submit", "label": "决赛最终提交", "date": "2027-01-07", "tz": "Asia/Shanghai",
         "kind": "competition", "certainty": "official"}],
    "lines": [
        {"id": "delta.A", "name": "主线 A · 比赛", "track": "competition", "evidence": "legacy",
         "stations": {"rules": "done", "intel": "done", "theory": "external", "rubric": "none", "train": "paused",
                      "arena": "done", "select": "done", "package": "done", "upload": "active"},
         "state": "paused", "paused": {"by": "你", "at": "2026-11-02T21:34+08:00",
                                       "note": "run1/run2/run3 停在 382/205/121 轮（共 800）"},
         "driver": {"type": "session", "ref": "Delta 主会话"}, "level_target": "L1",
         "hosts": [{"host": "gpu1", "workdir": "~/delta-sim"}]},
        {"id": "delta.B", "name": "主线 B · AI 操作员", "track": "research", "evidence": "legacy",
         "stations": {"brief": "external", "run": "active"}, "driver": {"type": "session", "ref": "AI 操作员会话"}},
        {"id": "delta.closed", "name": "已关闭的探索", "track": "research", "state": "closed",
         "stations": {"run": "closed"}},
    ],
    "artifacts": [{"title": "训练看板", "kind": "claude", "ref": "DemoArt1…（置顶）",
                   "publisher": "你在桌面版发布，或定时任务 delta-dashboard-refresh 发布，二选一",
                   "local": f"{WY}/delta/dashboard/delta-dashboard.html", "stale_after_h": 36,
                   "show_link": False}],
    "decisions": {"source": None, "extra": [
        {"id": "DX-1", "title": "何时恢复 gpu1 上的训练", "answer_in": "Delta 主会话", "since": "2026-11-02"},
        {"id": "DX-2", "title": "看板只留哪个发布者", "answer_in": "你本人", "since": "2026-11-02"}]},
    "automations": ["desk-delta-dashboard"],
    "negatives": [{"text": "手工辅助奖励项全部无效", "line": "delta.closed"}],
}

CHAT_ROOMS = [
    {"key": "alpha", "name": "项目 Alpha（分层记忆）", "cwd": f"{WY}/alpha"},
    {"key": "beta", "name": "项目 Beta（表征记忆）", "cwd": f"{WY}/beta"},
    {"key": "gamma", "name": "项目 Gamma（长程规划）", "cwd": f"{WY}/gamma"},
    {"key": "delta", "name": "项目 Delta（仿真竞赛）", "cwd": f"{WY}/delta"},
    {"key": "hq", "name": "总体管理", "cwd": f"{WY}/manager"},
    {"key": "auto_agent", "name": "Auto-Agent 小镇", "cwd": f"{HOME}/Auto-Agent"},
]


def registry() -> dict:
    """每次返回一份新的（测试会改它）。"""
    bad_key = {"key": "../../etc", "name": "路径穿越", "lines": []}
    duplicate = {"key": "alpha", "name": "重复的项目（只认第一个）", "lines": []}
    return json.loads(json.dumps({
        "version": 1, "as_of": "2026-11-03T20:00:00+08:00",
        "projects": [ALPHA, BETA, GAMMA, DELTA, bad_key, duplicate, "不是对象"],
        "hq": {"priority": None,
               "decisions": [{"id": "HQ-1", "title": "四个项目 12 月的优先级", "answer_in": "你本人", "since": "2026-11-03"},
                             {"id": "HQ-2", "title": "gpu1 共用规则（同机任务让路）", "answer_in": "你本人",
                              "since": "2026-11-03"}],
               "links": [{"id": "simbench-env", "kind": "pipe", "from": "plant:cluster", "to": ["beta", "gamma"],
                          "label": "SimBench 环境（Gamma 的，Beta 只读复用）"},
                         {"id": "mechanism-pipe", "kind": "pipe", "from": "oldtown:lab", "to": ["gamma"],
                          "line": "gamma.step2", "label": "机理验证侧"},
                         {"id": "budget-randomization", "kind": "relation", "from": "alpha", "to": ["beta"],
                          "label": f"训练时随机抽记忆预算 {CLAUDE_LINK}"}]},
        "chat_rooms": CHAT_ROOMS,
    }, ensure_ascii=False))


HOSTS = {"hosts": {
    "cluster": {"label": f"cluster · 8×A800 80GB（共享集群，共用账号 {USER_HOST_MARKER}）", "ssh": "cluster",
               "tz": "Asia/Shanghai", "managed": True,
               "nominal": {"gpus": {"2": "alpha", "4": "alpha", "5": "alpha"},
                           "policy": f"11-02 起 Beta 评测完后的空闲卡归 Alpha（登录 {IP_MARKER}）",
                           "source": f"{WY}/manager/CLAUDE.md 算力分工表"},
               "owners": [{"match": "/data/shared/alpha", "project": "alpha"},
                          {"match": "/data/shared/beta", "project": "beta"}],
               "watchdog": {"installed": True, "configs": ["beta", "gamma"], "missing": ["alpha"]}},
    "gpu1": {"label": "gpu1 · 单卡 48GB · 主机内存 62GB", "ssh": "gpu1", "tz": "Asia/Shanghai", "managed": True,
             "nominal": {"owner": "gamma", "since": "2026-10-27"},
             "owners": [{"match": "delta-sim", "project": "delta"}, {"match": "/user/gamma", "project": "gamma"},
                        {"match": "your-project", "project": "auto_agent"},
                        {"match": "neighbor", "project": "neighbor"}],
             "never_touch": ["run_hardware.py", "gnome-shell"]},
    "laptop": {"label": "laptop 笔记本 · 8GB 显存 · 15GB 内存", "ssh": "laptop", "tz": "Asia/Hong_Kong", "managed": True,
             "nominal": {"owner": "delta", "since": "2026-11-02"}, "offline_is_normal": True, "gpu_count": 1},
    "workstation": {"ssh": "ws1", "managed": False, "note": "留给数据收集（未纳入管理），别名和机器的对应待核实"},
    "cluster2": {"ssh": "cluster2", "managed": False, "note": "备用集群，未分配"},
}}

AUTOMATIONS = {"automations": [
    {"id": "desk-delta-dashboard", "name": "训练看板刷新", "where": "桌面版", "owner": "desktop",
     "project": "delta", "schedule": "0 17 * * *（本机，约北京 09:00）",
     "writes": ["本地看板 HTML", "置顶 artifact", "gpu1 主树"],
     "hosts": ["gpu1"], "alive_check": "scheduled-tasks.json 的 lastRunAt", "stop": "在桌面版里停用这个定时任务"},
    {"id": "cluster-alpha-queue", "name": "Alpha 排队脚本", "owner": "server", "schedule": "*/10 * * * *",
     "tz": "Asia/Shanghai", "hosts": ["cluster"], "writes": ["/data/shared/alpha/queue"], "enabled": True},
    {"id": "hub-nightly", "name": "每晚关卡和审计", "owner": "hub", "schedule": "0 2 * * *", "enabled": True,
     "writes": [f"推送到 {WEBHOOK}"]},
    {"id": "weird", "name": "认不出的时间", "schedule": "每隔一阵子"},
]}

STATUS = {
    "alpha": {"key": "alpha", "as_of": "2026-11-03T20:00:00+08:00",
            "headline": "G-B 暂判过线，等基线剩余种子终判",
            "lines": {
                "alpha.main": {"state": "waiting_result", "headline": "三个种子均值比基线低 0.010，暂判过线",
                           "since": "2026-11-03T11:00+08:00",
                           "numbers": [{"label": "seed 42", "value": 3.5259, "class": "E-R", "source": "summary.json"},
                                       {"label": "阈值", "value": "≤ −0.005", "class": "E-R"}],
                           "next": "等基线两个种子"},
                "alpha.ablation": {"state": "running", "headline": "54 个评测和续排的训练同卡在跑",
                                 "jobs": [{"host": "cluster", "gpu": 2, "label": "base_s43", "state": "running"}]},
                "alpha.theory": {"state": "running"},
                "alpha.paper": {"state": "running", "headline": "正文约 12 页，要压到 8 页"}}},
    "beta": {"key": "beta", "as_of": "2026-11-03T20:00:00+08:00",
                   "last_activity_at": "2026-11-02T18:00:00+08:00",
                   "lines": {"beta.B": {"state": "waiting_user", "headline": "最小方案（约 25 GPU·天）等你批"}}},
    "gamma": {"key": "gamma", "as_of": "2026-11-03T20:00:00+08:00",
                "last_activity_at": "2026-10-30T15:26:00+08:00",
                "lines": {"gamma.step1": {"state": "blocked",
                                           "headline": "SimBench 原型已过，正式采集在等两件事：机器、渲染配置",
                                           "since": "2026-10-30T15:26+08:00",
                                           "waiting_on": [{"kind": "decision", "ref": "采集机器"},
                                                          {"kind": "decision", "ref": "渲染配置"}],
                                           "next": "两版各录 9×50 条正式数据"}}},
    "delta": {"key": "delta", "as_of": "2026-11-03T20:00:00+08:00",
               "last_activity_at": "2026-11-03T17:44:00+08:00",
               "lines": {"delta.B": {"state": "running", "headline": "P2 第二阶段在 laptop 上跑"}}},
}

EVIDENCE = {
    "alpha": [
        {"claim_id": "alpha.main.k2", "text": "设定 A 三种子均值比基线低 0.010", "class": "E-R", "provisional": True},
        {"claim_id": "alpha.main.deep", "text": "8K–16K 深处低 0.014", "class": "E-X"},
        {"claim_id": "alpha.main.audited", "text": "自称审计过但没有协议", "class": "E-A"},
        {"claim_id": "alpha.ablation.a1", "text": "A1 消融", "class": "E-X"},
        {"claim_id": "alpha.main.k8", "text": "配置 B 反而差 0.007（证据文件里的负结果）", "class": "E-X", "negative": True},
        {"claim_id": "alpha.unknown.x", "text": "对不上主线", "class": "E-X"},
        {"claim_id": "alpha.main.weird", "class": "E-Z"},
    ],
    "beta": [
        {"claim_id": "beta.B.audited", "text": "审计通过的协议结果", "class": "E-A", "protocol": "demo-gd-rate"},
        {"claim_id": "beta.B.fake", "text": "没批准的协议", "class": "E-A", "protocol": "unapproved-exp"},
        # 采集器写法：没有 protocol 字段，靠 criteria_ref "<协议>/<实验>" 或 origin "oldtown:<协议>" 对到协议
        {"claim_id": "beta.B.ref", "text": "判据指向审计通过的协议", "class": "E-A", "criteria_ref": "demo-gd-rate/main"},
        {"claim_id": "beta.B.origin", "text": "来自没批准的协议", "class": "E-A", "origin": "oldtown:unapproved-exp"},
    ],
}

HQ_STATUS = {
    "key": "hq", "as_of": "2026-11-03T21:30:00+08:00",
    "headline": "算力争用最严重，12 月到次年 3 月截止扎堆；你还没给四个项目排优先级",
    "items": {
        "compute": {"headline": f"cluster 只给 Alpha；gpu1 名义归 Gamma（登录 {USER_HOST_MARKER}）", "source": "总体管理档案"},
        "security": {"headline": f"飞书 webhook 曾被贴进对话：{WEBHOOK}", "source": "总体管理档案"},
        "empty": {"source": "没有 headline 的不显示"},
    },
}

ALERTS = {"version": 1, "events": [
    {"id": "a-20261101-0900-old", "level": "red", "project": "alpha", "text": "已经消失的老告警（不在 open 里）",
     "at": "2026-11-01T09:00:00"},
    {"id": "a-20261103-0210-orphan", "level": "red", "project": "auto_agent",
     "text": "中台任务已结束，gpu1 上仍有本协议的进程（无人看管）", "at": "2026-11-03T02:10:00"},
    {"id": "a-20261103-0300-stale", "level": "yellow", "project": "gamma",
     "text": f"Gamma 的 STATUS 停在 10-30（来自 {IP_MARKER}，联系 {EMAIL_MARKER}）", "at": "2026-11-03T03:00:00"},
    {"id": "a-bad", "level": "decision", "text": f"token={TOKEN_MARKER} 泄露测试 {IPV6_MARKER}"},
    {"no_text": True},
]}

# 和 portfolio/bin/collect.py 写出来的快照同一个样子（时间是本机时间、不带时区）
SNAPSHOT = {
    "version": 1, "snapshot_at": "2026-11-03T04:10:00", "tz": "America/Los_Angeles",
    "projects": {
        "alpha": {
            "key": "alpha",
            "decisions": {"source": "overview.html#alpha", "pending_overview": 4, "pending_extra": 0, "resolved": 1,
                          "stale": False, "pending": 4, "extra": [], "items": [
                              {"id": "A13", "title": "G-B 不过时是否退回备选", "answer_in": "Alpha 管理会话",
                               "first_seen": "2026-11-02T04:00:00", "wait_days_min": 1},
                              {"id": "A14", "title": "规模实验 E7 做不做", "answer_in": "Alpha 管理会话", "wait_days_min": 1},
                              {"id": "A15", "title": "引用核实怎么做", "answer_in": "Alpha 管理会话", "done_like": True},
                              {"id": "A7", "title": "在 Overleaf 定版", "answer_in": "Alpha 管理会话"}]},
            "papers": [{"id": "alpha-main", "ok": True, "pages_total": 17, "pages_main": 12, "page_limit": 8,
                        "over_limit": True, "pending_lines": 40, "bib_total": 47, "bib_verify": 7,
                        "undefined_refs": 0, "built_at": "2026-11-02T04:32:00", "sources_newer_than_build": True,
                        "source": "实测"},
                       {"id": "alpha-backup", "ok": False, "errors": ["论文目录不存在"], "source": "实测"}],
            "lean": [{"line": "alpha.theory", "dir": "~/projects/manager/projects/alpha/math/lean", "gate_passed": 0,
                      "sorry": 0, "admit": 0, "files": 12, "latest_at": "2026-11-01T10:00:00"}],
            "activity": {"last_activity_at": "2026-11-02T20:46:00", "stale_hours": 7,
                         "marks": [{"label": "Alpha STATUS.md", "at": "2026-11-02T20:46:00"},
                                   {"label": "paper_main", "at": "2026-11-02T10:00:00"}]},
            "evidence": {"verified": [], "downgraded": [{"claim_id": "alpha.main.audited", "to": "E-U",
                                                         "reason": "没有审计报告"}]},
        },
        "beta": {"decisions": {"source": "overview.html#beta", "pending_overview": 16, "extra": [],
                                     "pending": 16, "items": [{"id": f"M{i}", "title": f"Beta 待定事项 {i}"}
                                                              for i in range(1, 17)]}},
        "gamma": {"decisions": [{"id": f"D{i}", "title": f"Gamma 待定 {i}"} for i in range(1, 9)]
                    + [{"id": "D99", "title": "已定：先训好执行器"}]},
        "delta": {"decisions": {"source": "登记", "pending_overview": 0, "items": [], "pending": 2, "extra": [
            {"id": "DX-1", "title": "何时恢复 gpu1 上的训练", "answer_in": "Delta 主会话", "since": "2026-11-02",
             "wait_days": 1, "source": "登记"},
            {"id": "DX-2", "title": "看板只留哪个发布者", "answer_in": "你本人", "since": "2026-11-02", "wait_days": 1,
             "source": "登记"}]}},
    },
    "automations": {"ok": True, "error": None, "items": [
        {"id": "desk-delta-dashboard", "source": "实测", "enabled": True, "last_run": "2026-11-02T17:04:57",
         "next_run": "2026-11-03T17:00:00", "alive": True, "cron": "0 17 * * *"},
        {"id": "desk:demo-board", "name": "Demo 看板", "owner": "desktop", "registered": False,
         "enabled": True, "cron": "0 9 * * *", "last_run": "2026-11-02T09:00:10", "source": "实测"}]},
    "local": {"disk_free_gb": 135, "disk_total_gb": 460, "claude_limit_hit_at": None, "claude_limit_task": None},
    "alerts": {"file": "portfolio/state/events/alerts.json", "new": [], "open": ALERTS["events"][1:]},
}

# 设计文档 §2.6 那种更简单的写法：服务器也要能读
SNAPSHOT_SIMPLE = {
    "generated_at": "2026-11-03T04:12:00-08:00",
    "projects": {
        "alpha": {"sources": [{"path": f"{WY}/manager/projects/alpha/STATUS.md", "mtime": "2026-11-02T20:46:00-08:00"}],
                "decisions": {"pending": 5, "items": [
                    {"id": "A13", "title": "G-B 不过时是否退回备选", "since": "2026-11-02"},
                    {"id": "A3", "title": "已定：聚焦主线冲主会"}]},
                "lean": {"gate_passed": 0, "sorry": 2, "theorems": 7}},
    },
    "automations": {"desk-delta-dashboard": {"last_run": "2026-11-02T17:04:57-08:00", "enabled": True,
                                              "alive": True}},
    "local": {"disk_free_gb": 99},
}

# gpu1 上混着四方的进程：Delta、Gamma、本框架实验、同机邻居任务
SSH_MIXED = """##GPU
NVIDIA GPU (Test), 40100, 49140, 91
##APPS
700001, 9000
700002, 12000
700003, 3500
700004, 8000
700005, 600
##GPUIDX
0, GPU-aaaa-1111
##APPGPU
700001, GPU-aaaa-1111
700002, GPU-aaaa-1111
700003, GPU-aaaa-1111
700004, GPU-aaaa-1111
700005, GPU-aaaa-1111
##PS
 700001 python train_sim.py --gen r42
 700002 python -m neighbor.training.train
 700003 python run_eval.py --seed 1
 700004 python /home/u/user/gamma/record.py
 700005 jupyter-lab
##CWD
700001 /home/u/delta-sim
700002 /home/u/neighbor
700003 /data/x/user/your-project/experiments/demo-exp-repro/code
700004 /home/u/user/gamma
700005 /home/u
##LEDGER
29
##JOBS
##END
"""

# 8 张卡的机器：老的解析只取第一张
SSH_EIGHT = "##GPU\n" + "".join(f"NVIDIA A800-SXM4-80GB, {1000 * i}, 81920, {10 * i}\n" for i in range(8)) + \
    "##APPS\n12, 30000\n13, 20000\n##GPUIDX\n" + "".join(f"{i}, GPU-{i:04d}\n" for i in range(8)) + \
    "##APPGPU\n12, GPU-0002\n13, GPU-0005\n##PS\n 12 python /data/shared/alpha/train.py\n" \
    " 13 python /data/shared/beta/eval.py\n##CWD\n12 /data/shared/alpha\n13 /data/shared/beta\n##LEDGER\n##JOBS\n##END\n"


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path: Path, data) -> Path:
    return write(path, json.dumps(data, ensure_ascii=False, indent=1))


def build_portfolio(root: Path, *, snapshot=True, alerts=True) -> Path:
    """在项目根目录下造 portfolio/。返回 portfolio 目录。"""
    base = Path(root) / "portfolio"
    write_json(base / "registry.json", registry())
    write_json(base / "hosts.json", HOSTS)
    write_json(base / "automations.json", AUTOMATIONS)
    for key, doc in STATUS.items():
        write_json(base / "projects" / key / "status.json", doc)
    write_json(base / "projects" / "hq" / "status.json", HQ_STATUS)
    for key, records in EVIDENCE.items():
        lines = [json.dumps(r, ensure_ascii=False) for r in records] + ["not json", "[1, 2]"]
        write(base / "projects" / key / "evidence.jsonl", "\n".join(lines) + "\n")
    write(base / "projects" / "alpha" / "secret-notes.json", json.dumps({"x": SECRET_FILE_MARKER}))
    write(base / "README.md", f"字段说明 {SECRET_FILE_MARKER}\n")
    if snapshot:
        write_json(base / "state" / "snapshot.json", SNAPSHOT)
    if alerts:
        write_json(base / "state" / "events" / "alerts.json", ALERTS)
    return base


def big_registry(target_bytes: int = 300_000) -> dict:
    """性能测试用：把登记撑到约 300 KB（很多主线、截止和负结果）。"""
    data = registry()
    alpha = data["projects"][0]
    i = 0
    while len(json.dumps(data, ensure_ascii=False).encode("utf-8")) < target_bytes:
        alpha["lines"].append({"id": f"alpha.extra{i}", "name": f"附加主线 {i} " + "说明" * 20, "track": "research",
                             "evidence": "legacy",
                             "stations": {"brief": "external", "run": "active", "paper": "planned"},
                             "blockers": [{"kind": "result", "text": f"等结果 {i}"}]})
        alpha["negatives"].append({"text": f"负结果 {i} " + "细节" * 30, "line": f"alpha.extra{i}"})
        alpha["deadlines"].append({"id": f"alpha-extra-{i}", "label": f"节点 {i}",
                                 "date": (datetime.date(2026, 11, 4) + datetime.timedelta(days=i % 150)).isoformat()})
        i += 1
    return data


def symlink(target, link: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.exists() or link.is_symlink():
        link.unlink()
    os.symlink(target, link)
