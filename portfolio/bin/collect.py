#!/usr/bin/env python3
"""巡检采集器（第 0、1 阶段：只读本机，不调用模型，不连网络，不 ssh）。

用法（在 Auto-Agent 根目录）：
  python3 -I portfolio/bin/collect.py            采集一次，写 portfolio/state/
  python3 -I portfolio/bin/collect.py --quiet    不打印摘要（巡检服务用）

只读 portfolio/probe.json 白名单里的东西：
- 各项目 overview.html 的待拍板事项、STATUS.md 的修改时间和检查记录、论文的 main.log/main.aux、
  比赛/工程项目的 notes.json、Lean 工程里的 sorry 数、各页面写的"截至"日期；
- 中台数据库（SQLite 只读模式）、本机磁盘余量、最近一次撞到额度上限的时间；
- 桌面版定时任务的 5 个字段；会话共享笔记只看修改时间。
写到 portfolio/state/（别处一概不写）：
- snapshot.json           现状快照，小镇服务器读它
- events/alerts.json      告警，追加式，一条写入后不再改；中台盯这个文件，notify_pending.py 负责推送
- events/alert_index.json 去重用的索引（同一异常只告警一次）
- history/                每天一份快照，保留 45 天；告警超过 300 条时旧的挪到 history/alerts-archive.jsonl
- lastgood/               登记表和各项目 status.json 最后一份合法的副本（文件写坏时沿用）
- seen.json               每件待拍板事项第一次被看到的时间
输出前清洗 IP、user@host、webhook 和 Claude 网页链接。
"""

import argparse
import datetime
import hashlib
import importlib.util
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # 不在 portfolio/bin/ 里留 __pycache__


def _load_lib():
    path = Path(__file__).resolve().parent / "pflib.py"
    spec = importlib.util.spec_from_file_location("portfolio_pflib", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lib = _load_lib()

ROOT = Path(__file__).resolve().parents[2]
STALE_HOURS = 48           # 设计 §2.5：48 小时没有动静算停摆
REALERT_HOURS = 24         # 同一异常消失后又出现，24 小时内不重复告警
MAX_ALERTS = 300           # alerts.json 最多留这么多条，旧的归档
HISTORY_DAYS = 45
INACTIVE_STATES = {"paused", "dormant", "lot", "closed", "done"}
LEVEL_NAMES = {"red": "红", "yellow": "黄", "decision": "拍板"}


class Run:
    """一次采集的上下文：白名单、状态目录、现在时间、上一份快照，以及这一轮的错误。"""

    def __init__(self, guard, store, now, prev):
        self.guard = guard
        self.store = store
        self.now = now
        self.prev = prev or {}
        self.errors = []
        self.conditions = []  # (key, level, project, text)
        self._overview = {}
        self._verify = {}
        self.seen = store.read_json("seen.json", None)
        self.baseline = self.seen is None
        if self.seen is None:
            self.seen = {"since": lib.iso(now), "decisions": {}}

    def error(self, where, message):
        self.errors.append({"where": where, "error": str(message)})

    def flag(self, key, level, project, text):
        self.conditions.append((key, level, project, text))

    def overview(self, path):
        """同一个 overview.html 一轮只解析一次。"""
        if path not in self._overview:
            try:
                self._overview[path] = (lib.parse_overview_decisions(self.guard.read_text(path)), None)
            except (lib.NotAllowed, lib.ParseError, lib.TooLarge, OSError) as exc:
                self._overview[path] = (None, f"{type(exc).__name__}: {exc}")
        return self._overview[path]

    def verify(self, spec, criteria_ref):
        key = (tuple(sorted((k, str(v)) for k, v in spec.items())), criteria_ref)
        if key not in self._verify:
            self._verify[key] = lib.verify_ea(self.guard, spec, criteria_ref)
        return self._verify[key]

    def first_seen(self, ident):
        decisions = self.seen.setdefault("decisions", {})
        if ident not in decisions:
            decisions[ident] = lib.iso(self.now)
        return lib.to_local(decisions[ident])


# ---------- 登记表和现状摘要 ----------

def load_portfolio_json(run, rel, validate):
    """读 portfolio/ 下的 JSON；坏了就沿用 lastgood/ 里上一份合法的。返回 (数据, 状态)。"""
    data, error = lib.load_json(run.guard, run.guard.portfolio / rel)
    if error is None:
        problem = validate(data)
        if problem is None:
            run.store.write_json(f"lastgood/{rel}", data)
            return data, {"ok": True, "from_lastgood": False, "error": None,
                          "sha256": hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]}
        error = problem
    fallback = run.store.read_json(f"lastgood/{rel}")
    run.error(rel, error)
    return fallback, {"ok": False, "from_lastgood": fallback is not None, "error": error}


def _check_registry(data):
    if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
        return "缺少 projects 列表"
    keys = [p.get("key") for p in data["projects"] if isinstance(p, dict)]
    if len(keys) != len(set(keys)) or not all(isinstance(k, str) and k for k in keys):
        return "项目 key 缺失或重复"
    return None


def _check_status(key):
    def check(data):
        if not isinstance(data, dict) or not isinstance(data.get("lines", {}), dict):
            return "缺少 lines 字典"
        if data.get("key") not in (None, key):
            return f"key 写成了 {data.get('key')}"
        return None
    return check


# ---------- 各个来源 ----------

def project_decisions(run, project, prev_project):
    """overview.html 里的待拍板事项（以"已定"开头的算已定），加上登记表里的额外事项。"""
    key = project["key"]
    config = project.get("decisions") or {}
    source = config.get("source") or {}
    notes = config.get("notes") or {}
    result = {"source": None, "pending_overview": 0, "pending_extra": 0, "done_like": 0, "resolved": 0,
              "parsed_at": None, "stale": False, "error": None, "items": [], "extra": []}
    if source.get("file"):
        result["source"] = f"{Path(source['file']).name}#{source.get('key')}"
        parsed, error = run.overview(source["file"])
        rows = parsed.get(source.get("key")) if parsed else None
        if rows is None:
            error = error or f"overview.html 里没有 {source.get('key')}"
            run.error(f"{key} 待拍板", error)
            run.flag(f"source_error:{Path(source['file']).name}", "yellow", None,
                     f"{Path(source['file']).name} 的待拍板事项解析失败，沿用上一份（{error[:60]}）")
            previous = (prev_project or {}).get("decisions")
            if previous:
                return dict(previous, stale=True, error=error)
            result["error"] = error
        else:
            result["parsed_at"] = lib.iso(run.now)
            for row in rows:
                if row["resolved"]:
                    result["resolved"] += 1
                    continue
                first = run.first_seen(f"{key}:{row['id']}")
                result["items"].append({
                    "id": row["id"], "title": row["title"][:80], "head": row["head"], "done_like": row["done_like"],
                    "answer_in": source.get("answer_in") or project.get("chat_title"),
                    "first_seen": lib.iso(first), "wait_days_min": max(0, (run.now - first).days),
                    "note": notes.get(row["id"])})
            result["pending_overview"] = len(result["items"])
            result["done_like"] = sum(1 for item in result["items"] if item["done_like"])
    else:
        result["source"] = "登记"
    for extra in config.get("extra") or []:
        since = lib.to_local(extra.get("since"))
        run.first_seen(f"{key}:{extra.get('id')}")
        result["extra"].append({"id": extra.get("id"), "title": extra.get("title"), "answer_in": extra.get("answer_in"),
                                "since": extra.get("since"), "wait_days": max(0, (run.now - since).days) if since else None,
                                "recurring": bool(extra.get("recurring")), "note": extra.get("note"), "source": "登记"})
    result["pending_extra"] = len(result["extra"])
    result["pending"] = result["pending_overview"] + result["pending_extra"]
    return result


def status_doc(run, source):
    """STATUS.md：修改时间和最近一条检查记录。"""
    item = {"label": source.get("label"), "path": lib.short_path(source["path"]),
            "stale_after_h": source.get("stale_after_h", STALE_HOURS)}
    try:
        mtime = run.guard.mtime(source["path"])
        records = lib.parse_status_records(run.guard.read_text(source["path"]))
    except (OSError, lib.NotAllowed, lib.TooLarge) as exc:
        item["error"] = f"读不了：{exc}"
        run.error(source.get("label") or source["path"], item["error"])
        return item
    item["mtime"] = lib.iso(mtime)
    item["age_h"] = lib.hours_between(run.now, mtime)
    item["stale"] = item["age_h"] is not None and item["age_h"] > item["stale_after_h"]
    item["records"] = len(records)
    if records:
        latest = max(records, key=lambda r: r[0])
        item["last_record_at"] = lib.iso(latest[0])
        item["last_record_title"] = latest[1][:80]
    return item


def doc_asof(run, source):
    """页面自己写的"截至"日期（例如图谱首页、manager README 的表头）。"""
    item = {"label": source.get("label"), "path": lib.short_path(source["path"]),
            "stale_after_h": source.get("stale_after_h", STALE_HOURS)}
    try:
        mtime = run.guard.mtime(source["path"])
        declared = lib.extract_asof(run.guard.read_text(source["path"]), run.now.date(), source.get("asof_after"))
    except (OSError, lib.NotAllowed, lib.TooLarge) as exc:
        item["error"] = f"读不了：{exc}"
        run.error(source.get("label") or source["path"], item["error"])
        return item
    item["mtime"] = lib.iso(mtime)
    item["declared_asof"] = declared.isoformat() if declared else None
    if declared:
        age = lib.hours_between(run.now, lib.to_local(declared.isoformat()))
        item["age_h"] = age
        item["stale"] = age > item["stale_after_h"] + 24  # 只写了日期，按当天结束算
    return item


def status_json(run, key):
    """各项目的 status.json：合法就记下，坏了沿用上一份；并看它引用的 STATUS 有没有更新。"""
    data, state = load_portfolio_json(run, f"projects/{key}/status.json", _check_status(key))
    if data is None:
        return {"ok": False, "error": state["error"], "from_lastgood": False, "lines": {}}
    result = dict(state)
    result.update({"as_of": data.get("as_of"), "facts_as_of": data.get("facts_as_of"),
                   "headline": data.get("headline"),
                   "lines": {line_id: (line or {}).get("state") for line_id, line in (data.get("lines") or {}).items()},
                   "newer_sources": []})
    for path, seen in (data.get("sources_seen") or {}).items():
        seen_at = lib.to_local(seen)
        try:
            current = run.guard.mtime(path)
        except (OSError, lib.NotAllowed):
            continue
        if seen_at and current > seen_at + datetime.timedelta(hours=1):
            result["newer_sources"].append({"path": lib.short_path(path), "seen": lib.iso(seen_at), "now": lib.iso(current)})
    result["outdated"] = bool(result["newer_sources"])
    return result


def notes_json(run, source, prev_project):
    """比赛/工程项目的 notes.json：只取 competition 里的几项和最后一条日志的日期、名字、结果。坏 JSON 沿用上一份。"""
    data, error = lib.load_json(run.guard, source["path"])
    if error is None and not isinstance(data, dict):
        error = "顶层不是对象"
    if error:
        run.error(source.get("label") or "notes.json", error)
        run.flag(f"source_error:notes:{source['path']}", "yellow", None, f"{source.get('label')}读不了（{error}），沿用上一份")
        previous = (prev_project or {}).get("competition")
        if previous:
            return dict(previous, ok=False, stale=True, error=error)
        return {"ok": False, "stale": False, "error": error}
    competition = data.get("competition") if isinstance(data.get("competition"), dict) else {}
    log = data.get("log") if isinstance(data.get("log"), list) else []
    last = log[-1] if log and isinstance(log[-1], dict) else {}
    used, total = competition.get("submissions_used"), competition.get("submissions_max")
    return {"ok": True, "stale": False, "error": None, "mtime": lib.iso(run.guard.mtime(source["path"])),
            "competition": {k: competition.get(k) for k in lib.NOTES_COMPETITION_FIELDS},
            "submissions_left": (total - used) if isinstance(used, int) and isinstance(total, int) else None,
            "log_entries": len(log), "last_log": {k: last.get(k) for k in ("date", "name", "outcome")},
            "source": "实测"}


def dashboard(run, source):
    item = {"label": source.get("label"), "path": lib.short_path(source["path"]),
            "stale_after_h": source.get("stale_after_h")}
    try:
        mtime = run.guard.mtime(source["path"])
    except (OSError, lib.NotAllowed) as exc:
        item["error"] = f"读不了：{exc}"
        return item
    item["mtime"] = lib.iso(mtime)
    item["age_h"] = lib.hours_between(run.now, mtime)
    if item["stale_after_h"]:
        item["stale"] = item["age_h"] > item["stale_after_h"]
    return item


def lean_items(run, project):
    items = []
    for line in project.get("lines", []):
        lean = line.get("lean") or {}
        if not lean.get("dir"):
            continue
        item = {"line": line.get("id"), "dir": lib.short_path(lean["dir"]), "claimed": lean.get("claimed"),
                "gate_passed": lean.get("gate_passed", 0)}
        try:
            item.update(lib.lean_stats(run.guard, lean["dir"]))
        except (OSError, lib.NotAllowed) as exc:
            item["error"] = f"读不了：{exc}"
            run.error(f"{line.get('id')} Lean", item["error"])
            items.append(item)
            continue
        if item["sorry"] or item["admit"]:
            run.flag(f"lean_sorry:{line.get('id')}", "yellow", project["key"],
                     f"{project.get('short')}：Lean 工程里有 {item['sorry']} 处 sorry、{item['admit']} 处 admit（{line.get('id')}）")
        items.append(item)
    return items


def evidence(run, project):
    """evidence.jsonl：按证据四色计数。E-A 每次都重新核对文件，核不上就降级（模型不能手动升级）。"""
    key = project["key"]
    rows, bad, error = lib.load_jsonl(run.guard, run.guard.portfolio / "projects" / key / "evidence.jsonl")
    result = {"ok": error is None and bad == 0, "error": error, "rows": len(rows), "bad_lines": bad,
              "totals": {c: 0 for c in lib.CLASSES}, "by_line": {}, "pending_confirm": 0, "negatives": 0,
              "verified": [], "downgraded": []}
    if error and error != "文件不存在":
        run.error(f"{key} evidence.jsonl", error)
    for row in rows:
        claimed = row.get("class")
        if claimed not in lib.CLASSES:
            result["bad_lines"] += 1
            continue
        effective = claimed
        if claimed == "E-A":
            ok, reason, audit_exists = run.verify(row.get("verify") or {}, row.get("criteria_ref"))
            if ok:
                result["verified"].append(row.get("claim_id"))
            else:
                effective = "E-X" if audit_exists else "E-U"
                result["downgraded"].append({"claim_id": row.get("claim_id"), "to": effective, "reason": reason})
                run.flag(f"evidence_downgrade:{row.get('claim_id')}", "red", key,
                         f"{project.get('short')}：E-A 证据核对不上，已降为 {effective}（{reason}）")
        if claimed == "E-R" and not row.get("import_confirmed"):
            result["pending_confirm"] += 1
        counts = result["by_line"].setdefault(row.get("line") or "_", {c: 0 for c in lib.CLASSES})
        counts[effective] += 1
        result["totals"][effective] += 1
        result["negatives"] += bool(row.get("negative"))
    return result


def activity(run, project, collected):
    """最近一次动静：登记的各个来源里最新的修改时间（只看元数据）。"""
    marks = []
    for source in project.get("sources", []):
        kind, path, label = source.get("kind"), source.get("path"), source.get("label") or source.get("path")
        try:
            if kind in ("dir", "notes_dir"):
                stamp, _, _ = run.guard.latest_mtime(path, max_depth=2, max_files=800,
                                                     mode="stat" if kind == "notes_dir" else "read")
            elif kind == "paper":
                stamp, _, _ = run.guard.latest_mtime(path, exts=(".tex", ".bib", ".log", ".md"), max_depth=2,
                                                     max_files=800, mode="read")
            else:
                stamp = run.guard.mtime(path)
        except FileNotFoundError:
            run.error(label, "文件不存在")
            continue
        except (OSError, lib.NotAllowed) as exc:
            run.error(label, f"看不了修改时间：{exc}")
            continue
        if stamp:
            marks.append({"label": label, "at": lib.iso(stamp)})
    for item in collected.get("lean", []):
        if item.get("latest_at"):
            marks.append({"label": f"Lean（{item['line']}）", "at": item["latest_at"]})
    marks.sort(key=lambda m: m["at"], reverse=True)
    last = lib.to_local(marks[0]["at"]) if marks else None
    return {"last_activity_at": lib.iso(last), "stale_hours": lib.hours_between(run.now, last),
            "marks": marks[:6]}


def line_states(project, status):
    """每条主线现在的状态：现状摘要里有就用摘要的，没有就用登记表的。"""
    states = {}
    for line in project.get("lines", []):
        states[line["id"]] = (status.get("lines") or {}).get(line["id"]) or line.get("state") or "unknown"
    return states


def health_hint(project, states, act, decisions):
    """只用脚本判定的健康状态（设计 §2.5 的优先级）。服务器可以自己算，这里给一个参考值。"""
    flags = set()
    for line in project.get("lines", []):
        state = states.get(line["id"])
        if state in INACTIVE_STATES:
            if state == "paused":
                flags.add("paused")
            continue
        kinds = {b.get("kind") for b in line.get("blockers", [])}
        if state == "waiting_user" or (state == "blocked" and kinds & {"decision", "relay", "action"}):
            flags.add("waiting_user")
        if state == "waiting_gpu" or "gpu" in kinds:
            flags.add("waiting_gpu")
        if state == "blocked" and "engineering" in kinds:
            flags.add("blocked")
        if state in ("waiting_result", "running"):
            flags.add(state)
    active = any(states.get(line["id"]) not in INACTIVE_STATES for line in project.get("lines", []))
    if active and act.get("stale_hours") is not None and act["stale_hours"] >= STALE_HOURS:
        flags.add("stale")
    order = ["waiting_user", "waiting_gpu", "stale", "blocked", "paused", "waiting_result", "running"]
    health = next((f for f in order if f in flags), "unknown")
    icons = [f for f in order if f in flags and f != health]
    if decisions.get("pending") and "waiting_user" not in icons and health != "waiting_user":
        icons.append("waiting_user")
    return health, icons


def collect_project(run, project, prev_project):
    key = project["key"]
    out = {"key": key, "short": project.get("short"), "name": project.get("name")}
    out["decisions"] = project_decisions(run, project, prev_project)
    out["status_docs"] = [status_doc(run, s) for s in project.get("sources", []) if s.get("kind") == "status"]
    out["status_json"] = status_json(run, key)
    out["papers"] = []
    for paper in (project.get("outputs") or {}).get("papers", []):
        if paper.get("dir"):
            result = lib.paper_health(run.guard, paper)
            if result.get("ok") is False:
                run.error(f"论文 {paper.get('id')}", "；".join(result.get("errors", [])))
            out["papers"].append(result)
    out["lean"] = lean_items(run, project)
    for source in project.get("sources", []):
        if source.get("kind") == "notes_json":
            out["competition"] = notes_json(run, source, prev_project)
    out["dashboards"] = [dashboard(run, s) for s in project.get("sources", []) if s.get("kind") == "dashboard"]
    out["activity"] = activity(run, project, out)
    out["evidence"] = evidence(run, project)
    states = line_states(project, out["status_json"])
    out["line_states"] = states
    out["health_hint"], out["health_icons"] = health_hint(project, states, out["activity"], out["decisions"])
    stale_hours = out["activity"].get("stale_hours")
    active = [line for line in project.get("lines", []) if states.get(line["id"]) not in INACTIVE_STATES]
    if active and stale_hours is not None and stale_hours >= STALE_HOURS:
        titles = {x.get("id"): x.get("title") for x in (project.get("decisions") or {}).get("extra") or []}
        waits = []
        for line in active:
            for blocker in line.get("blockers", []):
                ref = blocker.get("ref")
                text = blocker.get("text") or (f"{ref}（{titles[ref][:16]}…）" if ref in titles and titles[ref] else ref)
                if text and text not in waits:
                    waits.append(text)
        last = lib.to_local(out["activity"]["last_activity_at"])
        run.flag(f"stale_activity:{key}", "yellow", key,
                 f"{project.get('short')}：{int(stale_hours // 24)} 天没有新动静（最后一次 {last:%m-%d %H:%M}）"
                 + (f"；在等：{'、'.join(waits[:3])}" if waits else ""))
    return out


def collect_hub(run):
    try:
        hub = lib.read_hub(run.guard, run.guard.aa_root / "hub" / "state" / "hub.db")
    except (lib.NotAllowed, OSError, sqlite3.Error) as exc:
        error = f"{type(exc).__name__}: {exc}"
        run.error("中台数据库", error)
        previous = run.prev.get("hub")
        return dict(previous, ok=False, stale=True, error=error) if previous else {"ok": False, "error": error}
    hub["stale"] = False
    return hub


def collect_local(run, hub):
    local = {}
    try:
        disk = run.guard.disk_free()
        local["disk_free_gb"] = disk["free_gib"]
        local["disk_total_gb"] = disk["total_gib"]
        local["disk_unit"] = "GiB（和 df -h 一致）"
    except OSError as exc:
        run.error("本机磁盘", str(exc))
    hits = hub.get("limit_hits") or []
    local["claude_limit_hit_at"] = hits[-1]["at"] if hits else None
    local["claude_limit_task"] = hits[-1]["task_id"] if hits else None
    free = local.get("disk_free_gb")
    if free is not None and free < 10:
        run.flag("disk_low", "red", None, f"本机磁盘只剩 {free} GiB")
    elif free is not None and free < 20:
        run.flag("disk_low", "yellow", None, f"本机磁盘只剩 {free} GiB")
    return local


def collect_automations(run, hub):
    data, state = load_portfolio_json(run, "automations.json",
                                      lambda d: None if isinstance(d, dict) and isinstance(d.get("automations"), list)
                                      else "缺少 automations 列表")
    measured, errors = run.guard.desktop_tasks()
    for error in errors:
        run.error("桌面版定时任务", error)
    by_id = {t.get("id"): t for t in measured if t.get("id")}
    used, items = set(), []
    for auto in (data or {}).get("automations", []):
        item = {k: auto.get(k) for k in ("id", "name", "owner", "project", "managed", "status", "where", "place",
                                         "schedule", "cron", "hosts", "writes")}
        item["source"] = "登记"
        item["last_run"] = item["next_run"] = item["alive"] = None
        cron = auto.get("cron")
        # 计划中（还没装）、已停的：不会自己跑，不算下次运行时间，也不判活没活着
        inactive = auto.get("status") in INACTIVE_AUTOMATION_STATES
        if auto.get("owner") == "desktop" and auto.get("desktop_id") in by_id:
            task = by_id[auto["desktop_id"]]
            used.add(auto["desktop_id"])
            last = lib.to_local(task.get("lastRunAt"))
            item.update(source="实测", enabled=task.get("enabled"), last_run=lib.iso(last), cron=task.get("cronExpression") or cron)
            if task.get("enabled") and not inactive:
                item["next_run"] = lib.iso(lib.cron_next(item["cron"], run.now))
                period = lib.cron_period_hours(item["cron"], run.now)
                if period and last:
                    item["alive"] = lib.hours_between(run.now, last) <= period * 1.5 + 1
            if auto.get("managed") and task.get("enabled") and item["alive"] is False:
                run.flag(f"automation_stale:{auto['id']}", "yellow", auto.get("project"),
                         f"{auto.get('name')}：上次运行是 {last:%m-%d %H:%M}，超过预期没再跑" if last else
                         f"{auto.get('name')}：没有运行记录")
        elif auto.get("owner") == "hub" and auto.get("rule") and isinstance(hub.get("last_tasks"), dict):
            # "上次运行"取任务表里这条规则最近一次任务（跳过、失败照实写）；没有任务就是还没跑过。
            # 不用 kv 表的 schedule:<名字>：那只是计划时刻（第一次启动只记下时间、不补跑），不代表跑过
            last = hub["last_tasks"].get(auto["rule"])
            item.update(source="实测", last_run=last["at"] if last else None,
                        last_status=last["status"] if last else "never", last_task=last["task_id"] if last else None)
        if cron and auto.get("owner") in ("hub",) and auto.get("status") == "active":
            item["next_run"] = lib.iso(lib.cron_next(cron, run.now))
        items.append(item)
    for task_id, task in by_id.items():
        if task_id not in used:
            items.append({"id": f"desk:{task_id}", "name": task.get("displayName"), "owner": "desktop", "registered": False,
                          "enabled": task.get("enabled"), "cron": task.get("cronExpression"),
                          "last_run": lib.iso(lib.to_local(task.get("lastRunAt"))), "source": "实测"})
    return {"ok": state["ok"], "error": state["error"], "items": items}


INACTIVE_AUTOMATION_STATES = ("planned", "stopped", "paused", "disabled", "retired")


# ---------- 告警 ----------

def update_alerts(run):
    """把这一轮成立的异常写成告警。同一异常只告警一次；消失 24 小时后再出现才重新告警。条目写入后不再改。"""
    index = run.store.read_json("events/alert_index.json", None) or {"keys": {}}
    keys = index.setdefault("keys", {})
    current = {}
    for key, level, project, text in run.conditions:
        current.setdefault(key, (level, project, text))
    new_alerts = []
    for key, (level, project, text) in current.items():
        entry = keys.get(key) or {}
        if entry.get("active"):
            entry["last_seen"] = lib.iso(run.now)
            continue
        last_alert = lib.to_local(entry.get("last_alert_at"))
        entry.update(active=True, last_seen=lib.iso(run.now))
        if last_alert and lib.hours_between(run.now, last_alert) < REALERT_HOURS:
            keys[key] = entry
            continue
        stamp = run.now.strftime("%Y%m%d-%H%M%S")
        alert = {"id": f"a-{stamp}-{hashlib.sha1(key.encode()).hexdigest()[:6]}", "key": key, "level": level,
                 "project": project, "text": lib.sanitize_text(text, 300), "at": lib.iso(run.now), "source": "collect"}
        new_alerts.append(alert)
        entry.update(last_alert_at=lib.iso(run.now), alert_id=alert["id"])
        keys[key] = entry
    for key, entry in keys.items():
        if entry.get("active") and key not in current:
            entry.update(active=False, cleared_at=lib.iso(run.now))
    doc = run.store.read_json("events/alerts.json", None)
    if not isinstance(doc, dict) or not isinstance(doc.get("events"), list):
        doc = {"version": 1, "events": []}
    events = [e for e in doc["events"] if isinstance(e, dict) and e.get("id")]
    if new_alerts:
        events.extend(new_alerts)
        if len(events) > MAX_ALERTS:
            run.store.append_jsonl("history/alerts-archive.jsonl", events[:-MAX_ALERTS])
            events = events[-MAX_ALERTS:]
        run.store.write_json("events/alerts.json", {"version": 1, "about": "巡检告警。追加式，条目写入后不再改；中台盯这个文件。",
                                                    "events": events})
    elif not run.store.path("events/alerts.json").exists():
        run.store.write_json("events/alerts.json", {"version": 1, "about": "巡检告警。追加式，条目写入后不再改；中台盯这个文件。",
                                                    "events": []})
    run.store.write_json("events/alert_index.json", index)
    open_alerts = [e for e in events if (keys.get(e.get("key")) or {}).get("active")
                   and (keys.get(e.get("key")) or {}).get("alert_id") == e.get("id")]
    return new_alerts, open_alerts


# ---------- 变化（给小镇放一次性特效） ----------

def changes(prev, snapshot):
    if not prev.get("projects"):
        return []
    out = []
    for key, project in snapshot["projects"].items():
        before = prev["projects"].get(key) or {}
        old_ids = {i["id"] for i in (before.get("decisions") or {}).get("items", [])}
        new_ids = {i["id"] for i in project["decisions"].get("items", [])}
        out += [{"kind": "decision-raised", "project": key, "id": i} for i in sorted(new_ids - old_ids)]
        out += [{"kind": "decision-lowered", "project": key, "id": i} for i in sorted(old_ids - new_ids)]
        old_docs = {d.get("label"): d.get("last_record_at") for d in before.get("status_docs", [])}
        for doc in project.get("status_docs", []):
            if doc.get("last_record_at") and old_docs.get(doc.get("label")) not in (None, doc["last_record_at"]):
                out.append({"kind": "project-update", "project": key, "title": doc.get("last_record_title")})
        old_built = {p.get("id"): p.get("built_at") for p in before.get("papers", [])}
        for paper in project.get("papers", []):
            if paper.get("built_at") and old_built.get(paper["id"]) not in (None, paper["built_at"]):
                out.append({"kind": "paper-rebuilt", "project": key, "id": paper["id"]})
    return out


# ---------- 主流程 ----------

def collect(guard, store, now):
    started = time.monotonic()
    prev = store.read_json("snapshot.json", {}) or {}
    run = Run(guard, store, now, prev)
    registry, registry_state = load_portfolio_json(run, "registry.json", _check_registry)
    registry = registry or {"projects": []}
    projects = {}
    for project in registry.get("projects", []):
        if not (isinstance(project, dict) and project.get("key")):
            continue
        previous = (prev.get("projects") or {}).get(project["key"])
        try:
            projects[project["key"]] = collect_project(run, project, previous)
        except Exception as exc:  # noqa: BLE001 一个项目出意外，不影响其他项目；沿用上一份
            run.error(f"项目 {project['key']}", f"{type(exc).__name__}: {exc}")
            projects[project["key"]] = dict(previous, stale=True) if previous else {
                "key": project["key"], "short": project.get("short"), "name": project.get("name"), "stale": True,
                "decisions": {"pending": 0, "pending_overview": 0, "items": [], "extra": []}, "status_docs": [],
                "status_json": {"ok": False, "lines": {}}, "papers": [], "lean": [], "dashboards": [],
                "activity": {"last_activity_at": None, "stale_hours": None, "marks": []},
                "evidence": {"totals": {c: 0 for c in lib.CLASSES}, "by_line": {}}, "line_states": {},
                "health_hint": "unknown", "health_icons": []}
    hq = registry.get("hq") or {}
    hq_out = {"decisions": [{"id": d.get("id"), "title": d.get("title"), "answer_in": d.get("answer_in"),
                             "since": d.get("since")} for d in hq.get("decisions", [])],
              "actions": [{"id": a.get("id"), "title": a.get("title"), "urgent": bool(a.get("urgent"))}
                          for a in hq.get("actions", [])],
              "docs": [doc_asof(run, s) for s in hq.get("sources", []) if s.get("kind") == "doc_asof"]}
    hub = collect_hub(run)
    local = collect_local(run, hub)
    automations = collect_automations(run, hub)

    if not run.baseline:  # 第一次运行只记下现状，不把已有的事当成新的
        for key, project in projects.items():
            for item in project["decisions"].get("items", []):
                if item.get("first_seen") == lib.iso(now):
                    run.flag(f"decision_new:{key}:{item['id']}", "decision", key,
                             f"{project.get('short')} 新增待拍板 {item['id']}：{item['title']}（在{item.get('answer_in') or '项目会话'}里回答）")

    stale_docs = []
    for key, project in projects.items():
        for doc in project["status_docs"]:
            if doc.get("stale"):
                stale_docs.append({"project": key, "label": doc.get("label"), "path": doc.get("path"),
                                   "mtime": doc.get("mtime"), "kind": "status"})
    for doc in hq_out["docs"]:
        if doc.get("stale"):
            stale_docs.append({"project": "hq", "label": doc.get("label"), "path": doc.get("path"),
                               "declared_asof": doc.get("declared_asof"), "kind": "asof"})
    totals = {
        "decisions_pending": sum(p["decisions"].get("pending", 0) for p in projects.values()) + len(hq_out["decisions"]),
        "decisions_pending_overview": sum(p["decisions"].get("pending_overview", 0) for p in projects.values()),
        "stale_projects": sum(1 for p in projects.values() if p.get("health_hint") == "stale" or "stale" in p.get("health_icons", [])),
        "evidence": {c: sum(p["evidence"]["totals"][c] for p in projects.values()) for c in lib.CLASSES},
    }
    new_alerts, open_alerts = update_alerts(run)
    store.write_json("seen.json", run.seen)
    snapshot = {
        "version": 1,
        "snapshot_at": lib.iso(now),
        "tz": "America/Los_Angeles",
        "collector": {"version": lib.VERSION, "phase": 0, "duration_ms": None, "baseline_run": run.baseline,
                      "errors": run.errors[:60], "remote": "第 0 阶段不连任何服务器"},
        "registry": dict(registry_state, as_of=registry.get("as_of")),
        "projects": projects,
        "hq": hq_out,
        "hub": hub,
        "local": local,
        "automations": automations,
        "stale_docs": stale_docs,
        "status_outdated": [{"project": k, "newer_sources": p["status_json"].get("newer_sources")}
                            for k, p in projects.items() if p["status_json"].get("outdated")],
        "alerts": {"file": "portfolio/state/events/alerts.json", "new": new_alerts, "open": open_alerts[-20:]},
        "totals": totals,
    }
    snapshot["changes"] = changes(prev, snapshot)
    snapshot["collector"]["duration_ms"] = int((time.monotonic() - started) * 1000)
    snapshot = lib.sanitize(snapshot)
    store.write_json("snapshot.json", snapshot)
    store.write_json(f"history/snapshot-{now:%Y-%m-%d}.json", snapshot)
    store.prune("history", "snapshot-", HISTORY_DAYS, now.date())
    return snapshot


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="巡检采集器：只读本机白名单，写 portfolio/state/")
    parser.add_argument("--root", help="Auto-Agent 根目录（测试用，默认是本文件往上两级）")
    parser.add_argument("--home", help="把 ~ 展开成这个目录（测试用）")
    parser.add_argument("--now", help="当作现在的本机时间，ISO 格式（测试用）")
    parser.add_argument("--quiet", action="store_true", help="不打印摘要")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else ROOT
    now = lib.to_local(args.now) if args.now else lib.now_local()
    try:
        probe = lib.load_probe(root / "portfolio" / "probe.json")
        guard = lib.Guard(probe, root, home=args.home)
    except lib.ProbeError as exc:
        print(f"[失败] probe.json 不能用：{exc}")
        return 2
    store = lib.StateStore(guard.state_dir)
    try:
        with store.lock("collect.lock"):
            snapshot = collect(guard, store, now)
    except lib.Busy:
        print("另一个采集器正在运行，这次跳过")
        return 0
    if not args.quiet:
        totals = snapshot["totals"]
        print(f"快照已写入 portfolio/state/snapshot.json（{snapshot['collector']['duration_ms']} 毫秒）")
        print(f"项目 {len(snapshot['projects'])} 个；待拍板 {totals['decisions_pending']} 件"
              f"（overview 解析出 {totals['decisions_pending_overview']} 件）；停摆 {totals['stale_projects']} 个；"
              f"新告警 {len(snapshot['alerts']['new'])} 条；错误 {len(snapshot['collector']['errors'])} 条")
        for alert in snapshot["alerts"]["new"]:
            print(f"  新告警［{LEVEL_NAMES.get(alert['level'], alert['level'])}］{alert['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
