/**
 * 空中群岛（town/static/world/）：scene.js 在 state.portfolio.enabled === true 时动态加载这个模块。
 *
 *   createWorld(kit) → world
 *     world.setPortfolio(portfolio, state)   每次 setData 都调；按签名只重建变了的部分
 *     world.update(dt, time)                 每帧
 *     world.setLayers(layers) / world.setFilter(key)
 *     world.viewBox(name) → {x0,x1,z0,z1,h} | null      setView 用
 *     world.emit(kind, payload)              一次性特效（project-update、gpu-owner-change、result-arrived、
 *                                            deadline-day、decision-raised、decision-lowered、chat）
 *     world.dispose()
 *
 * 数据只来自 state.portfolio（设计文档 §2.6）；登记里没有的字段就不画对应的东西。
 * 输出到画面上的文字一律先清洗：去掉 claude.ai 链接、IP、user@host、webhook。
 */
import * as THREE from 'three';
import {
  C, HEALTH, VBatch, VBld, Atlas, LampSet, MoverSet, makeMats, plaqueAt, hexOf, cssHex, clamp, str, num, arr, obj, isObj, parseMs, dayMs, shortText, TAU, mixHex, certMark, dlShort,
} from './common.js';
import { PLATE_RECTS, PLATE_ORDER, DEFAULT_PLATE, TRACK_STATIONS, STATION_STATES, AVENUE, WORLD_BOX, PAN_MARGIN, PLANT_SITES, OLD_TOWN, plateBox, WALL } from './layout.js';
import { buildPlate } from './district.js';
import { ReactorSet, MistSet, buildPlant, plantSites } from './plants.js';
import { WireSet, powerPlan, buildPower, buildLinks, bridge } from './links.js';
import { buildAvenue, buildWall, buildOldTown, updateOldTownLabel, buildClocks } from './avenue.js';

const L0 = 1, L1 = 2, L2 = 4, L12 = 6;
const DAY = 86400000;
const SEASON = {
  spring: { round: [0x8fd36a, 0x7cc95e, 0xa6dd7a, 0xf4b4cc, 0x9ad66d, 0xf7c8da], pine: [0x4f9a5a, 0x5aa565] },
  summer: { round: [0x4fa84a, 0x5cb85a, 0x3e9a45, 0x6cbf55, 0x58ae4e, 0x49a04c], pine: [0x3f8a4f, 0x458f55] },
  autumn: { round: [0xe8923a, 0xd9622f, 0xf0b43c, 0xc94a2b, 0xa9b84a, 0xe07a35], pine: [0x3f8050, 0x4a8a58] },
  winter: { round: [0xa39383, 0x9a8c7e, 0xb0a294, 0x8d8f7e, 0xa8998a, 0x958676], pine: [0x356b48, 0x3d7550] },
};
const LAYER_KEYS = ['power', 'pipes', 'relations', 'evidence', 'avenue', 'clocks', 'stones'];

/* ---------- 文字清洗：不显示 IP、user@host、webhook、claude.ai 链接（§2.1 第 3 条） ---------- */
function clean(s) {
  let t = str(s);
  if (!t) return '';
  t = t.replace(/https?:\/\/[^\s)）]*claude\.ai[^\s)）]*/gi, '（链接已隐藏）');
  t = t.replace(/\b[\w.-]*claude\.ai\/[^\s)）]*/gi, '（链接已隐藏）');
  t = t.replace(/https?:\/\/[^\s)）]*(hook|webhook|feishu|lark)[^\s)）]*/gi, '（链接已隐藏）');
  t = t.replace(/\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b/g, '（地址已隐藏）');
  t = t.replace(/\b[a-z_][\w.-]*@[a-z0-9][\w.-]*\b/gi, '（账号已隐藏）');
  return t.length > 400 ? t.slice(0, 399) + '…' : t;
}
const safeKey = (v) => { const s = str(v).trim(); return /^[A-Za-z0-9_.:-]{1,48}$/.test(s) ? s : ''; };

/* ================================================================
 * 数据整理
 * ================================================================ */
const LINE_STATES = new Set(['running', 'waiting_result', 'waiting_user', 'waiting_gpu', 'paused', 'stale', 'blocked', 'dormant', 'lot', 'closed', 'done', 'idle', 'failed', 'planned', 'unknown']);
const TRACKS = new Set(['research', 'competition', 'theory']);
const CERTS = new Set(['official', 'estimated', 'conflict', 'internal', 'proposed', 'unknown']);
/** 服务器给的阻塞种类 → 四种图标：插头 = 等卡，举手 = 等你，沙漏 = 等结果，扳手 = 工程卡住（§2.3） */
const BLOCKER_KIND = {
  gpu: 'gpu', machine: 'gpu', decision: 'decision', user: 'decision', relay: 'decision', action: 'decision',
  // protocol：等协议写好、由你批准（人工节点 3），和服务器一样算“等你”
  result: 'result', dependency: 'result', engineering: 'engineering', protocol: 'decision', other: 'engineering',
};
/** 驾驶员：服务器写 clock（外部定时任务），旧写法 cron 也认 */
const DRIVER_KIND = { session: 'session', hub: 'hub', clock: 'cron', cron: 'cron', user: 'user', none: 'none' };
const EV_CLASSES = new Set(['E-A', 'E-R', 'E-X', 'E-U']);
function normStations(v, track) {
  const ok = (s) => (STATION_STATES.includes(s) ? s : 'none');
  if (Array.isArray(v)) {
    const out = v.slice(0, 9).map((s) => ok(str(s)));
    while (out.length < 9) out.push('none');
    return out;
  }
  if (isObj(v)) {
    const names = TRACK_STATIONS[track] || TRACK_STATIONS.research;
    return names.map((n) => (n ? ok(str(v[n])) : 'none'));
  }
  return new Array(9).fill('none');
}
function normEvidence(v) {
  const o = obj(v);
  return { EA: num(o['E-A'] ?? o.EA, 0), ER: num(o['E-R'] ?? o.ER, 0), EX: num(o['E-X'] ?? o.EX, 0), EU: num(o['E-U'] ?? o.EU, 0) };
}
function shortLine(name) {
  const s = clean(name)
    .replace(/^主线\s*([A-Z])\s*[·:：]\s*/, '$1 · ')
    .replace(/^主线\s*[\d一二三四五六七八九十]+\s*[·:：]\s*/, '')
    .replace(/^第\s*(\d+)\s*步\s*[·:：]\s*/, '$1 · ');
  return shortText(s, 14) || shortText(clean(name), 14);
}
function normalize(p0, nowMs) {
  const p = obj(p0);
  if (p.enabled !== true) return null;
  const m = {
    enabled: true, ok: p.ok !== false, stale: p.stale === true, error: clean(p.error), snapshotAt: parseMs(p.snapshot_at), registryAt: parseMs(p.registry_as_of),
    projects: [], projectByKey: new Map(), hq: { priority: null, decisions: [], actions: [] }, deadlines: [], congestion: [], hosts: [], links: [], automations: [], alerts: [],
    local: {}, totals: {}, rooms: [],
  };
  // 截止（先整理，项目的倒计时要用 at）
  for (const d0 of arr(p.deadlines).slice(0, 40)) {
    const d = obj(d0);
    const id = safeKey(d.id);
    if (!id) continue;
    const at = parseMs(d.at_local) ?? dayMs(d.date);
    // 门楼按登记的日期（截止所在时区的日历日）放；at 是换成本机时间的时刻，只用来倒计时
    const day = dayMs(d.date) ?? (at != null ? startDay(at) : null);
    const days = num(d.days_left) ?? (day != null ? Math.round((day - startDay(nowMs)) / DAY) : null);
    m.deadlines.push({
      id, project: safeKey(d.project), label: clean(d.label) || id, at, day, tz: clean(d.tz), days, cert: CERTS.has(d.certainty) ? d.certainty : 'unknown',
      alt: arr(d.alt).map((a) => dayMs(a) ?? parseMs(a)).filter((x) => x != null).slice(0, 3), source: clean(d.source), note: clean(d.note),
      kind: safeKey(d.kind) || 'other',
    });
  }
  const dlById = new Map(m.deadlines.map((d) => [d.id, d]));
  const used = new Set();
  for (const q0 of arr(p.projects).slice(0, 8)) {
    const q = obj(q0);
    const key = safeKey(q.key);
    if (!key || m.projectByKey.has(key)) continue;
    let plate = PLATE_RECTS[q.plate] && !used.has(q.plate) ? q.plate : DEFAULT_PLATE[key] && !used.has(DEFAULT_PLATE[key]) ? DEFAULT_PLATE[key] : PLATE_ORDER.find((s) => !used.has(s));
    const color = hexOf(q.color, [0x2aa198, 0x8e6bd9, 0xf08a3c, 0xd9468f][m.projects.length % 4]);
    const lines = [];
    arr(q.lines).slice(0, 7).forEach((l0, i) => {
      const l = obj(l0);
      const id = safeKey(l.id) || `line${i + 1}`;
      const track = TRACKS.has(l.track) ? l.track : 'research';
      const drv = isObj(l.driver) ? l.driver : { type: l.driver, ref: l.driver_ref };
      const dtype = DRIVER_KIND[str(drv.type)] || (drv.type ? 'session' : 'none');
      const pausedNote = isObj(l.paused) ? clean(l.paused.note) : typeof l.paused === 'string' ? clean(l.paused) : '';
      // 同一件事登记和摘要各写了一遍时只留一条（按种类 + 编号或前 12 个字去重）
      const seenB = new Set();
      const blockers = [];
      for (const b0 of arr(l.blockers).slice(0, 12)) {
        const b = obj(b0);
        const kind = BLOCKER_KIND[str(b.kind)] || 'engineering';
        const text = clean(b.text), ref = safeKey(b.ref) || clean(b.ref).slice(0, 16);
        const mark = kind + '|' + (ref || text.slice(0, 12));
        if (seenB.has(mark)) continue;
        seenB.add(mark);
        blockers.push({ kind, rawKind: str(b.kind), text, ref, eta: parseMs(b.eta) });
        if (blockers.length >= 6) break;
      }
      const lean = isObj(l.lean) ? { claimed: clean(l.lean.claimed), gatePassed: num(l.lean.gate_passed, 0), sorry: num(l.lean.sorry), migrate: arr(l.lean.migrate).map(clean).filter(Boolean).slice(0, 5) } : null;
      lines.push({
        id, name: clean(l.name) || id, short: shortLine(l.name || id), track, stations: normStations(l.stations, track),
        state: LINE_STATES.has(l.state) ? l.state : 'unknown', driver: { type: dtype, ref: clean(drv.ref || l.driver_ref) },
        levelNow: /^L[0-3]$/.test(str(l.level_now)) ? l.level_now : 'L0', levelTarget: /^L[0-3]$/.test(str(l.level_target)) ? l.level_target : null,
        blockers,
        jobs: arr(l.jobs).slice(0, 40).map((j0) => { const j = obj(j0); return { host: safeKey(j.host), gpu: num(j.gpu), label: clean(j.label), state: str(j.state) || 'running', count: num(j.count) }; }),
        evidence: normEvidence(isObj(l.evidence) ? l.evidence : l.evidence_counts), evidenceTrack: str(l.evidence_track || (typeof l.evidence === 'string' ? l.evidence : '')),
        // 按 E-R 登记、还没经你确认导入的条数（§5.2）：标签上写"待你确认"
        erPending: Math.max(0, num(l.evidence_unconfirmed, 0) || 0),
        nodes: obj(l.nodes), headline: clean(l.headline), paused: pausedNote, gate: safeKey(l.gate), paper: safeKey(l.paper), lean,
        // 负结论的主线（比如 memory 的 A）：标"负结论"、不标"完成"；登记写明"待核实"的工位（列号 0–8）照写待核实
        negative: l.negative === true, stone: clean(l.stone),
        unknown: arr(l.unknown).filter((n) => Number.isInteger(n) && n >= 0 && n < 9),
        // 每个数带证据级别；"暂判"和"未复算"照原样带着，画的时候不能当成通过
        numbers: arr(l.numbers).slice(0, 12).map((n0) => { const n = obj(n0); return { label: clean(n.label), value: typeof n.value === 'number' ? String(n.value) : clean(n.value), cls: EV_CLASSES.has(n.class) ? n.class : null, provisional: n.provisional === true, recomputed: n.recomputed === true }; }).filter((n) => n.label || n.value),
      });
    });
    const nd = obj(q.next_deadline);
    const ndl = dlById.get(safeKey(nd.id));
    const next = nd.label || nd.id ? {
      id: safeKey(nd.id), label: clean(nd.label) || (ndl ? ndl.label : ''), days: num(nd.days_left) ?? (ndl ? ndl.days : null), cert: CERTS.has(nd.certainty) ? nd.certainty : ndl ? ndl.cert : 'unknown',
      at: ndl ? ndl.at : parseMs(nd.at_local), day: ndl ? ndl.day : null, note: ndl ? ndl.note : '', kind: ndl ? ndl.kind : safeKey(nd.kind),
    } : null;
    const own = m.deadlines.filter((d) => d.project === key && d.days != null && d.days >= 0 && (!next || d.id !== next.id)).sort((a, b) => a.days - b.days);
    const dec = obj(q.decisions);
    const items = arr(dec.items).slice(0, 40).map((x0) => { const x = obj(x0); return { id: safeKey(x.id) || clean(x.id).slice(0, 20), title: clean(x.title), answerIn: clean(x.answer_in), waitDays: num(x.wait_days), doneLike: x.done_like === true, doneNote: clean(x.done_note) }; }).filter((x) => x.id);
    const papers = arr(q.papers).slice(0, 3).map((x0, i) => {
      const x = obj(x0);
      const pm = num(x.pages_main), lim = num(x.page_limit);
      return {
        id: safeKey(x.id) || `paper${i + 1}`, title: clean(x.title), venue: clean(x.venue), pagesTotal: num(x.pages_total), pagesMain: pm, limit: lim,
        pending: num(x.pending_lines), bibTotal: num(x.bib_total), bibVerify: num(x.bib_verify), builtAt: parseMs(x.built_at), newer: x.sources_newer_than_build === true,
        over: x.over_limit === true || (pm != null && lim != null && pm > lim), problems: arr(x.problems).map(clean).filter(Boolean).slice(0, 3),
        undefRefs: num(x.undefined_refs), undefCites: num(x.undefined_cites), writer: clean(x.writer),
        dormant: x.dormant === true || !!x.dormant_until, dormantUntil: clean(x.dormant_until).slice(0, 16), source: clean(x.source),
      };
    });
    const props = arr(q.props).slice(0, 6).filter(isObj).map((x) => ({ ...x, label: clean(x.label), note: clean(x.note) }));
    const propsByKind = {};
    for (const x of props) if (x.kind && !propsByKind[x.kind]) propsByKind[x.kind] = x;
    const comps = arr(q.competitions || obj(q.outputs).competitions).slice(0, 2).map((c0) => {
      const c = obj(c0);
      const qu = obj(c.quota), w = obj(c.upload_window);
      return { id: safeKey(c.id), name: clean(c.name), quota: { total: num(qu.total), used: num(qu.used), perDay: num(qu.per_day) }, window: w.from && w.to ? { from: str(w.from), to: str(w.to), tz: str(w.tz) } : null, uploader: clean(c.uploader), ranking: clean(c.ranking), rankNote: clean(c.note), final: clean(c.final) };
    });
    const gates = arr(q.gates).slice(0, 8).map((g0) => {
      const g = obj(g0);
      return { id: safeKey(g.id), line: safeKey(g.line), decision: safeKey(g.decision), criteria: arr(g.criteria).slice(0, 4).map((c0) => { const c = obj(c0); return { name: clean(c.name), passIf: clean(c.pass_if), where: clean(c.where) }; }), before: g.set_before_results === true ? true : g.set_before_results === false ? false : null, setOn: clean(g.set_on), note: clean(g.note), status: str(g.status), verdict: clean(g.verdict), confirmNote: clean(g.confirm_note) };
    }).filter((g) => g.id);
    const P = {
      key, short: clean(q.short) || key, name: clean(q.name) || clean(q.short) || key, color, colorCss: cssHex(color), plate, rect: plate ? PLATE_RECTS[plate] : null, kind: str(q.kind),
      health: HEALTH[q.health] ? q.health : 'unknown', healthIcons: arr(q.health_icons).filter((h) => HEALTH[h]), headline: clean(q.headline),
      // 写现状摘要之后项目的 STATUS 又有新记录（采集器实测）：标签上注明"摘要过期"
      summaryOutdated: arr(q.summary_outdated).length > 0,
      staleHours: num(q.stale_hours), lastActivity: parseMs(q.last_activity_at), next, secondDeadline: own[0] || null,
      decisions: { pending: num(dec.pending, items.filter((x) => !x.doneLike).length), maybeDone: num(dec.maybe_done, items.filter((x) => x.doneLike).length), source: clean(dec.source), items },
      takeover: { hub: num(obj(q.takeover).hub_lines, 0), lines: num(obj(q.takeover).lines, lines.length) },
      lines, papers, lean: obj(q.lean), gates, automationIds: arr(q.automations).map(safeKey).filter(Boolean), source: clean(q.source),
      negatives: arr(q.negatives).slice(0, 40).map((x0) => { const x = obj(x0); return { text: clean(x.text), line: safeKey(x.line), cls: str(x.class || x.cls) }; }).filter((x) => x.text),
      // 广告牌：本地看板和停更的 artifact（只给标题、状态、日期、本地路径，绝不画链接）
      artifacts: arr(q.artifacts).slice(0, 8).map((x0) => { const x = obj(x0); return { title: clean(x.title), kind: str(x.kind), state: str(x.state), updated: dayMs(x.updated) ?? parseMs(x.updated), version: clean(x.version).slice(0, 12), local: clean(x.local), stale: x.stale === true || x.state === 'stale', writer: clean(x.writer), staleAfterH: num(x.stale_after_h) }; }).filter((x) => x.title),
      competitions: comps, props, propsByKind, hubRules: num(q.hub_rules, 0) || lines.filter((l) => l.driver.type === 'hub').length,
    };
    if (P.rect) P.anchorsCenter = new THREE.Vector3((P.rect.x0 + P.rect.x1) / 2, 0, (P.rect.z0 + P.rect.z1) / 2);
    if (plate) used.add(plate);
    m.projects.push(P);
    m.projectByKey.set(key, P);
  }
  const hq = obj(p.hq);
  m.hq.priority = Array.isArray(hq.priority) ? hq.priority.map(safeKey).filter(Boolean) : null;
  const hqd = Array.isArray(hq.decisions) ? hq.decisions : arr(obj(hq.decisions).items);
  m.hq.decisions = hqd.slice(0, 20).map((x0) => { const x = obj(x0); const since = dayMs(x.since); return { id: safeKey(x.id) || clean(x.id).slice(0, 20), title: clean(x.title), answerIn: clean(x.answer_in), waitDays: num(x.wait_days) ?? (since != null ? Math.max(0, Math.round((nowMs - since) / DAY)) : null), doneLike: x.done_like === true, doneNote: clean(x.done_note) }; }).filter((x) => x.id);
  m.hq.actions = arr(hq.actions).slice(0, 12).map((x0) => { const x = obj(x0); return { id: safeKey(x.id), title: clean(x.title), who: clean(x.who), where: clean(x.where), urgent: x.urgent === true }; }).filter((x) => x.title);
  for (const c0 of arr(p.congestion).slice(0, 8)) {
    const c = obj(c0);
    const from = dayMs(c.from), to = dayMs(c.to);
    if (from != null && to != null) m.congestion.push({ from, to, count: num(c.count, 0) });
  }
  for (const h0 of arr(p.hosts).slice(0, 10)) {
    const h = obj(h0);
    const alias = safeKey(h.alias);
    if (!alias) continue;
    const gk = (v) => { const s = safeKey(v); return s || null; };
    const polled = h.polled === true;
    m.hosts.push({
      alias, label: clean(h.label) || alias, polled, ok: h.ok === true ? true : h.ok === false ? false : null, checkedAt: parseMs(h.checked_at), error: clean(h.error),
      managed: h.managed !== false, offlineIsNormal: h.offline_is_normal === true, offlineLabel: clean(h.offline_label), status: clean(h.status), note: clean(h.note),
      gpuCount: num(h.gpu_count),
      gpus: arr(h.gpus).slice(0, 16).map((g0, i) => {
        const g = obj(g0);
        const users = arr(g.users).slice(0, 8).map((u0) => { const u = obj(u0); return { project: gk(u.project), mib: num(u.used_mib) }; }).filter((u) => u.project);
        // 争用：服务器标了 contended，或者同一张卡上有两个以上项目的进程
        const contention = g.contended === true || g.contention === true || new Set(users.map((u) => u.project)).size >= 2;
        return { index: num(g.index, i), assigned: gk(g.assigned), actual: gk(g.actual), util: num(g.util), used: num(g.used_mib), total: num(g.total_mib), contention, users, inUse: g.in_use === true, live: g.live !== false && polled };
      }),
      disk: isObj(h.disk) ? { free: num(h.disk.free_gb), total: num(h.disk.total_gb) } : null,
      watchdog: isObj(h.watchdog) ? { installed: h.watchdog.installed === true, missing: arr(h.watchdog.missing).map(safeKey).filter(Boolean) } : null,
    });
  }
  for (const l0 of arr(p.links).slice(0, 24)) {
    const l = obj(l0);
    const id = safeKey(l.id);
    if (!id) continue;
    const kind = ['relation', 'contention', 'conveyor'].includes(str(l.kind)) ? str(l.kind) : 'pipe';
    m.links.push({ id, kind, from: str(l.from), to: arr(l.to).map(str).slice(0, 5), label: clean(l.label), line: safeKey(l.line) });
  }
  for (const a0 of arr(p.automations).slice(0, 40)) {
    const a = obj(a0);
    const id = safeKey(a.id);
    if (!id) continue;
    m.automations.push({
      id, name: clean(a.name) || id, owner: str(a.owner), where: safeKey(a.where) || clean(a.where).slice(0, 20), whereText: clean(a.where_text), project: safeKey(a.project),
      enabled: a.enabled !== false, status: str(a.status), lastRun: parseMs(a.last_run), nextRun: parseMs(a.next_run), alive: a.alive === true ? true : a.alive === false ? false : null,
      hosts: arr(a.hosts).map(safeKey).filter(Boolean).slice(0, 4), registered: a.registered !== false,
    });
  }
  m.alerts = arr(p.alerts).slice(0, 10).map((x0) => { const x = obj(x0); return { id: safeKey(x.id), level: str(x.level), text: clean(x.text) }; }).filter((x) => x.text);
  const lc = obj(p.local);
  m.local = { diskFree: num(lc.disk_free_gb), limitHitAt: parseMs(lc.claude_limit_hit_at), limitTask: num(lc.claude_limit_task) };
  const tt = obj(p.totals);
  m.totals = { decisions: num(tt.decisions_pending), maybeDone: num(tt.decisions_maybe_done), staleProjects: num(tt.stale_projects), gpusInUse: num(tt.gpus_in_use), gpusTotal: num(tt.gpus_total) };
  const rooms = arr(p.chat_rooms).map((r0) => { const r = obj(r0); return { key: safeKey(r.key), name: clean(r.name), running: r.running === true, waiting: num(r.waiting) || 0 }; }).filter((r) => r.key);
  m.rooms = rooms.length ? rooms : [...m.projects.map((x) => ({ key: x.key, name: x.name })), { key: 'hq', name: '总体管理' }, { key: 'auto_agent', name: 'Auto-Agent 小镇' }];
  // 每个项目：有没有在用卡（实时轮询的实际归属，或主线 jobs 摘要里在跑的作业）
  for (const P of m.projects) {
    let n = 0;
    const seen = new Set();
    for (const h of m.hosts) for (const g of h.gpus) if (h.polled && h.ok !== false && (g.actual === P.key || g.users.some((u) => u.project === P.key))) { n++; seen.add(h.alias + ':' + g.index); }
    for (const L of P.lines) for (const j of L.jobs) if (j.state === 'running' && j.host) { const k = j.host + ':' + (j.gpu ?? 0); if (!seen.has(k)) { seen.add(k); n++; } }
    P.gpusInUse = n;
    P.powered = n > 0;
    // 名义上分给它的卡，以及其中没接入实时轮询的（这些卡在不在用不知道，不能画成"停电"）
    let nominal = 0, unpolled = 0;
    for (const h of m.hosts) for (const g of h.gpus) if (g.assigned === P.key) { nominal++; if (!(h.polled && h.ok !== false)) unpolled++; }
    P.nominalGpus = nominal;
    P.unpolledGpus = unpolled;
    // 夜里亮灯：卡真的在用，或者有主线在跑、24 小时内文件有改动（§2.1 第 1 条：会亮的东西都要对应真实数据）
    P.lit = P.powered || (P.lines.some((l) => l.state === 'running') && P.staleHours != null && P.staleHours < 24);
  }
  return m;
}
function startDay(ms) { const d = new Date(ms); return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(); }

/* ================================================================
 * 归属：一块地台、一座电厂、大道……各自一套材质、一组网格、一批标签和点选
 * ================================================================ */
class Owner {
  constructor(world, key, o = {}) {
    this.world = world;
    this.kit = world.kit;
    this.key = key;
    this.project = o.project || null;
    this.group = new THREE.Group();
    this.group.name = 'world:' + key;
    world.root.add(this.group);
    this.om = makeMats(world.kit, world.atlas);
    this.recs = [];
    this.picks = [];
    this.meshes = [];
    this.smoke = [];
    this.tickers = [];
    this.info = { lines: [], papers: [], arches: [], congestion: [] };
    this.sig = null;
    this.fade = 1;
    this.visible = true;
  }
  newBatch() { return new VBatch(); }
  building(id, name, x, z, o = {}) {
    const rec = this.kit.addBuilding(id, clean(name), x, z, { ...o, parent: this.group, owner: this.key });
    if (rec) this.recs.push(rec);
    return rec;
  }
  pick(type, id, name, x, y, z, w, h, d, o = {}) {
    const e = this.kit.addPick(type, id, clean(name), x, y, z, w, h, d, o);
    if (e) this.picks.push(e);
    return e;
  }
  lamp(x, y, z, size, hex, mode) { return this.world.lamps.add(x, y, z, size, hex, mode, this.key); }
  clear() {
    for (const m of this.meshes) { m.removeFromParent(); m.geometry.dispose(); }
    this.meshes = [];
    for (const r of this.recs) this.kit.removeBuilding(r);
    this.recs = [];
    for (const e of this.picks) this.kit.removePick(e);
    this.picks = [];
    this.world.lamps.removeOwner(this.key);
    this.world.movers.removeOwner(this.key);
    this.world.reactors.clearOwner(this.key);
    this.world.mist.clearOwner(this.key);
    this.world.pillars.removeOwner(this.key);
    this.smoke = [];
    this.tickers = [];
    this.info = { lines: [], papers: [], arches: [], congestion: [] };
    this.anchors = null;
  }
  setFade(f) {
    this.fade = f;
    this.om.setFade(f);
    for (const r of this.recs) if (r.label) r.label.el.classList.toggle('tw-faded', f < 1);
  }
  setVisible(v, tag = null) {
    if (!tag) {
      this.visible = v;
      this.group.visible = v;
      for (const r of this.recs) this.kit.setBuildingEnabled(r, v);
      for (const e of this.picks) this.kit.setPickEnabled(e, v);
      return;
    }
    for (const m of this.meshes) if (m.userData.tag === tag) m.visible = v;
    for (const r of this.recs) if (r.tag === tag) this.kit.setBuildingEnabled(r, v);
  }
  dispose() {
    this.clear();
    this.om.dispose();
    this.group.removeFromParent();
  }
}

/* ---------- 光柱：街区最急的一种状态（实例化，一次绘制） ---------- */
class PillarSet {
  constructor(parent, cap = 8) {
    const geo = new THREE.CylinderGeometry(1, 1, 1, 18, 1, true).translate(0, 0.5, 0);
    this.geo = geo;
    this.mode = new THREE.InstancedBufferAttribute(new Float32Array(cap), 1);
    this.fade = new THREE.InstancedBufferAttribute(new Float32Array(cap).fill(1), 1);
    geo.setAttribute('aMode', this.mode);
    geo.setAttribute('aFade', this.fade);
    this.u = { uTime: { value: 0 } };
    this.mat = new THREE.ShaderMaterial({
      uniforms: this.u,
      vertexShader: `attribute float aMode; attribute float aFade; varying float vH; varying vec3 vC; varying float vM; varying float vF;
        void main(){ vH = position.y; vM = aMode; vF = aFade;
          #ifdef USE_INSTANCING_COLOR
            vC = instanceColor;
          #else
            vC = vec3(1.0);
          #endif
          gl_Position = projectionMatrix * modelViewMatrix * instanceMatrix * vec4( position, 1.0 ); }`,
      // 普通混合（不是叠加）：白天浅蓝的天上也看得出是红、琥珀、绿还是蓝；"等卡"是一根发暗的灰柱（熄灭）
      fragmentShader: `uniform float uTime; varying float vH; varying vec3 vC; varying float vM; varying float vF;
        void main(){
          float a = pow( 1.0 - vH, 1.35 ) * 0.78 + ( 1.0 - smoothstep( 0.0, 0.035, vH ) ) * 0.2;
          float k = 1.0;
          if ( vM > 0.5 && vM < 1.5 ) k = sin( uTime * 5.0 ) > -0.1 ? 1.0 : 0.22;
          else if ( vM > 1.5 && vM < 2.5 ) k = 0.42 + 0.58 * ( 0.5 + 0.5 * sin( uTime * 1.25 ) );
          else if ( vM > 2.5 && vM < 3.5 ) k = 0.42;
          else if ( vM > 3.5 ) k = 0.62;
          vec3 c = vM > 2.5 && vM < 3.5 ? vC * 0.8 : mix( vC, vec3( 1.0 ), 0.12 * ( 1.0 - vH ) );
          gl_FragColor = vec4( c, clamp( a * k * vF, 0.0, 1.0 ) );
          #include <colorspace_fragment>
        }`,
      transparent: true, depthWrite: false, side: THREE.DoubleSide, toneMapped: false,
    });
    this.im = new THREE.InstancedMesh(geo, this.mat, cap);
    this.im.setColorAt(0, new THREE.Color(1, 1, 1));
    this.im.count = 0;
    this.im.frustumCulled = false;
    this.im.renderOrder = 6;
    parent.add(this.im);
    this.cap = cap;
    this.list = [];
  }
  add(owner, x, z, y, col, mode) { this.list.push({ owner, x, z, y, col, mode }); this.dirty = true; }
  removeOwner(owner) { this.list = this.list.filter((p) => p.owner !== owner); this.dirty = true; }
  update(time, fadeOf, zk = 1) {
    this.u.uTime.value = time;
    const m4 = new THREE.Matrix4(), c = new THREE.Color();
    const MODES = { steady: 0, flash: 1, breathe: 2, off: 3, dust: 4 };
    this.list.slice(0, this.cap).forEach((p, i) => {
      if (this.dirty) {
        m4.compose(new THREE.Vector3(p.x, p.y, p.z), new THREE.Quaternion(), new THREE.Vector3(1.7, 46, 1.7));
        this.im.setMatrixAt(i, m4);
        this.im.setColorAt(i, c.setHex(p.col));
        this.mode.setX(i, MODES[p.mode] ?? 0);
      }
      this.fade.setX(i, (fadeOf(p.owner) < 1 ? 0.2 : 1) * zk);
    });
    this.im.count = Math.min(this.cap, this.list.length);
    if (this.dirty) {
      this.im.instanceMatrix.needsUpdate = true;
      if (this.im.instanceColor) this.im.instanceColor.needsUpdate = true;
      this.mode.needsUpdate = true;
      this.dirty = false;
    }
    this.fade.needsUpdate = true;
  }
  dispose() { this.geo.dispose(); this.mat.dispose(); this.im.dispose(); }
}

/* ---------- 标签样式（L0 全景只留 tw-t0 的标签；项目色只用在标签左边那条招牌色上） ---------- */
const CSS_ID = 'tw-world-style-v1';
const CSS = `
.tw-region .tw-label{display:none}
.tw-region .tw-label.tw-t0{display:inline-block}
.tw-region .tw-label.tw-keep:not(.tw-t0){display:none}
.tw-region .tw-label.tw-t0 .tw-s:not(:empty){display:block}
.tw-region .tw-label.tw-t0{font-size:12px;padding:4px 10px 5px}
.tw-label.tw-faded{opacity:.3}
.tw-compact .tw-label.tw-plant .tw-s:not(:empty),.tw-compact .tw-label.tw-wall .tw-s:not(:empty),.tw-compact .tw-label.tw-avenue .tw-s:not(:empty){display:block}
.tw-label.tw-ok .tw-s{color:#b6f5c8}
.tw-label.tw-blue{background:rgba(54,84,132,.9)}
.tw-label.tw-blue .tw-s{color:#dbe8ff}
.tw-label.tw-dust{background:rgba(112,96,74,.9)}
.tw-label.tw-dust .tw-s{color:#f1e3c8}
.tw-label.tw-plate{text-align:left;font-size:12.5px}
.tw-label.tw-plate .tw-n{font-size:14px;font-weight:700}
.tw-label.tw-plate .tw-s{color:#fde3b4;line-height:1.45}
.tw-label.tw-plant{text-align:left}
.tw-label.tw-landmark .tw-s{color:#ffd28a}
.tw-label.tw-arch .tw-s{color:#ffe2a8}
.tw-label.tw-wall{text-align:left}
.tw-label.tw-region-label{font-size:13px}
.tw-label.tw-chat{background:rgba(6,44,58,.9);border-color:rgba(127,246,255,.75);box-shadow:0 0 0 1px rgba(127,246,255,.35),0 3px 12px rgba(63,216,255,.35)}
.tw-label.tw-chat .tw-n::before{content:"";display:inline-block;width:12px;height:9px;margin-right:5px;border-radius:5px 5px 5px 1px;background:#8ff6ff;vertical-align:0}
.tw-label.tw-chat .tw-s{color:#bff8ff}
.tw-label.tw-line{font-size:11.5px;padding:2px 8px 3px;text-align:left}
.tw-label.tw-line .tw-n,.tw-label.tw-line .tw-s{display:inline}
.tw-label.tw-line .tw-s:not(:empty)::before{content:" · ";color:#9aa6bd}
.tw-label.tw-line .tw-x:not(:empty){max-width:300px;white-space:pre-line}
.tw-label.tw-far{opacity:.82}
`;
let cssUsers = 0;
function injectCss() {
  cssUsers++;
  if (typeof document === 'undefined' || document.getElementById(CSS_ID)) return;
  const el = document.createElement('style');
  el.id = CSS_ID;
  el.textContent = CSS;
  document.head.appendChild(el);
}
function releaseCss() {
  cssUsers = Math.max(0, cssUsers - 1);
  if (!cssUsers && typeof document !== 'undefined') { const el = document.getElementById(CSS_ID); if (el) el.remove(); }
}

/* ================================================================
 * 主体
 * ================================================================ */
export function createWorld(kit) {
  injectCss();
  const root = new THREE.Group();
  root.name = 'world';
  kit.scene.add(root);
  const world = {
    kit, root, atlas: new Atlas(2048, 2048), owners: new Map(), plates: new Map(), plantAnchors: new Map(), model: null,
    othersNotes: [], kioskLamps: new Map(), layers: Object.fromEntries(LAYER_KEYS.map((k) => [k, true])), filter: null,
  };
  world.lamps = new LampSet(kit, root);
  world.movers = new MoverSet(kit, root);
  world.reactors = new ReactorSet(kit, root);
  world.mist = new MistSet(kit, root);
  world.pillars = new PillarSet(root);
  world.wires = new WireSet(root);
  let enabled = false;
  let lastState = null;
  let tickT = 0;

  const owner = (key, o) => {
    let ow = world.owners.get(key);
    if (!ow) { ow = new Owner(world, key, o); world.owners.set(key, ow); }
    return ow;
  };
  world.ownerIndex = (key) => {
    const P = world.model && world.model.projectByKey.get(key);
    return P && P.plate ? PLATE_ORDER.indexOf(P.plate) + 1 : 0;
  };
  const fadeOf = (key) => { const ow = world.owners.get(key); return ow ? ow.fade : 1; };

  /* ---------- 树（烤进地台的合批；季节色） ---------- */
  world.trees = (batch, list) => {
    const season = SEASON[kit.env.season] || SEASON.autumn;
    const b = new VBld(kit, batch, 0, 0);
    for (const [x, z, pine, s, h] of list) {
      b.cyl(0x8a5a3a, 0.14 * s, 1.05 * s, x, 0, z, 5);
      if (pine) {
        const col = season.pine[Math.floor(h * season.pine.length) % season.pine.length];
        b.cone(col, 0.85 * s, 1.4 * s, x, 0.5 * s, z, 6);
        b.cone(col, 0.62 * s, 1.1 * s, x, 1.4 * s, z, 6);
      } else {
        const col = season.round[Math.floor(h * season.round.length) % season.round.length];
        b.put(kit.G.ico(0), col, x, 1.55 * s, z, 0.9 * s, 0.9 * s, 0.9 * s);
      }
    }
  };

  /* ---------- 对话亭：带发光屏幕的小亭子，头顶一个常亮的对话气泡，底座一圈青色光环 ---------- */
  world.kiosk = (ow, batch, room, name, color, x, z, ry = -0.35) => {
    const k = new VBld(kit, batch, x, z, ry, 1.2);
    k.cyl(C.concrete, 1.8, 0.16, 0, 0, 0, 18);
    k.torus([0x6ff3ff, 'neon'], 1.62, 0.07, 0, 0.19, 0);
    k.box(C.white, 1.9, 2.55, 1.55, 0, 0.16, -0.2);
    k.box(color, 2.0, 0.36, 1.65, 0, 2.71, -0.2);
    k.box(C.white2, 2.25, 0.18, 1.9, 0, 3.07, -0.2);
    k.hemi(C.white2, 0.62, 0, 3.25, -0.2, 0.45);
    // 正面一块大屏
    k.box(C.black, 1.62, 1.42, 0.08, 0, 0.72, 0.6);
    plaqueAt(k, world.atlas, 'led', `对话\n${shortText(clean(name), 6)}`, 'screen', 0, 0.8, 0.65, 1.22, 0, 1.5);
    k.box(C.woodDark, 0.9, 0.1, 0.42, 1.38, 0.66, 0.38);
    k.box(C.woodDark, 0.08, 0.55, 0.08, 1.38, 0.12, 0.38);
    // 气泡：常亮的白色，里面三个项目色的点
    k.cyl(C.iron, 0.05, 1.0, 0, 3.5, -0.2, 6);
    k.put(kit.G.ico(1), [0xffffff, 'neon'], 0, 5.15, -0.2, 1.2, 0.82, 0.42);
    k.put(kit.G.cone(4), [0xffffff, 'neon'], -0.46, 4.36, -0.2, 0.27, 0.52, 0.16, Math.PI, 0, 0.45);
    for (let i = 0; i < 3; i++) k.ball([color, 'neon'], 0.13, -0.38 + i * 0.38, 5.17, 0.2);
    const lamp = ow.lamp(x, 7.1, z, 0.001, 0x7ff6ff, 'off');
    world.kioskLamps.set(room, { lamp, x, z, until: 0 });
    const rec = ow.building(`chat:${room}`, `对话 · ${shortText(clean(name), 10)}`, x, z, { hit: [3.4, 6.8, 3.4], labelY: 7.6, levels: L12, prio: 72, labelCls: 'tw-chat', color: cssHex(color) });
    kit.setLabel(rec, '和 Claude 聊这个项目', '', '点一下打开对话面板（模型、推理强度、权限档在面板里选）');
    return rec;
  };

  /* ---------- 光柱 ---------- */
  world.pillar = (ow, x, z, y, col, mode) => world.pillars.add(ow.key, x, z, y, col, mode);

  /* ---------- 连线的端点 ---------- */
  // 连线的端点：plant:<机器>、oldtown[:<工厂种类>]、<项目>、<项目>:<主线>；auto_agent 是老城本身；别人的（neighbor）没有位置
  world.endpoint = (spec, line) => {
    const s = str(spec);
    if (s.startsWith('plant:')) {
      const pa = world.plantAnchors.get(s.slice(6));
      if (!pa) return null;
      return pa.island ? pa.center.clone().setY(6) : pa.pylons[0] ? pa.pylons[0].clone() : pa.center.clone().setY(6);
    }
    if (s.startsWith('oldtown') || s === 'auto_agent') {
      const what = s.split(':')[1] || '';
      const fa = what ? kit.factoryAnchor(what) : null;
      if (fa) return fa;
      const b = what ? kit.buildingAt(what) : null;
      return b ? new THREE.Vector3(b.x, 4.5, b.z) : new THREE.Vector3(0, 4.5, 0);
    }
    const [key, sub] = s.split(':');
    const plate = world.plates.get(key);
    if (plate && plate.anchors) {
      const ln = sub || line;
      if (ln && plate.anchors.lineStart.get(ln)) return plate.anchors.lineStart.get(ln).clone();
      return plate.anchors.center.clone().setY(4);
    }
    return null;
  };

  /* ================================================================
   * 喂数据
   * ================================================================ */
  function setPortfolio(p, state) {
    lastState = state || null;
    const now = kit.clockNow();
    const m = normalize(p, now);
    if (!m) { disable(); return false; }
    world.model = m;
    if (!enabled) enable();
    const season = kit.env.season || 'autumn';
    // 地台
    const keep = new Set();
    for (const P of m.projects) {
      if (!P.rect) continue;
      const key = P.key;
      keep.add(key);
      const sig = JSON.stringify([obj(arr(obj(p).projects).find((x) => obj(x).key === key)), season, P.competitions.map((c) => c.window ? windowSig(c.window, now) : 0), m.hosts.map((h) => [h.alias, h.polled, h.gpus.map((g) => g.actual)])]);
      const ow = owner(key, { project: key });
      if (ow.sig !== sig) {
        ow.clear();
        try {
          ow.extraBatch = new VBatch();
          const anchors = buildPlate(world, ow, P, P.rect);
          world.plates.set(key, ow);
          ow.anchors = anchors;
          bridgesFor(ow, P);
          const ms = ow.extraBatch.build(ow.group, ow.om.mats);
          ow.meshes.push(...Object.values(ms));
          ow.extraBatch = null;
          ow.sig = sig;
          world.plateEpoch = (world.plateEpoch || 0) + 1;
        } catch (err) {
          kit.report('world.plate.' + key, err);
          ow.clear();
          ow.sig = null;
        }
      }
      plateLabel(ow, P, m);
    }
    for (const [k, ow] of world.owners) {
      if (ow.project && !keep.has(k)) { ow.dispose(); world.owners.delete(k); world.plates.delete(k); }
    }
    // 电厂
    const sites = plantSites(m.hosts);
    const plantSig = JSON.stringify([m.hosts.map((h) => [h.alias, h.label, h.polled, h.ok, h.managed, h.offlineIsNormal, h.note, h.disk && Math.round(h.disk.free || 0), h.watchdog, h.gpus.map((g) => [g.index, g.assigned, h.polled ? g.actual : null, g.contention, h.polled && g.util != null ? Math.round(g.util / 5) : null, h.polled ? g.users.map((u) => [u.project, Math.round(num(u.mib, 0) / 2048)]) : 0])]), m.projects.map((P) => [P.key, P.color, P.plate])]);
    // 所有机器一个归属（签名一样，本来就一起重建）：合批网格少一大截
    const po = owner('plants');
    if (po.sig !== plantSig) {
      po.clear();
      world.plantAnchors.clear();
      try {
        const batch = po.newBatch();
        for (const h of m.hosts) {
          const site = sites.get(h.alias);
          if (!site) continue;
          try {
            const a = buildPlant(world, po, h, site, batch);
            world.plantAnchors.set(h.alias, a);
            if (site.kind !== 'island' && site.kind !== 'far') plantBridge(po, h.alias, site, batch);
          } catch (err) {
            kit.report('world.plant.' + h.alias, err);
          }
        }
        po.meshes.push(...Object.values(batch.build(po.group, po.om.mats)));
        po.sig = plantSig;
      } catch (err) {
        kit.report('world.plants', err);
        po.clear();
      }
    }
    // 电线、管道、关系线
    const plan = powerPlan(m);
    const linkSig = JSON.stringify([plan, m.links, m.projects.map((P) => [P.key, P.plate, P.color, P.lines.map((l) => l.id)]), world.plateEpoch || 0, plantSig]);
    const lo = owner('links');
    if (lo.sig !== linkSig) {
      lo.clear();
      world.othersNotes = [];
      world.mist.clearOwner('others');
      try {
        world.wires.begin();
        for (const ow of world.plates.values()) ow.intakeUsed = new Set();
        const batch = lo.newBatch();
        const pl = buildPower(world, plan, batch);
        for (const x of pl) {
          const mid = x.from.clone().lerp(x.to, 0.5);
          const rec = lo.building(`link:${x.id}`, `${x.host} → ${x.P.short} · ${x.cards} 卡`, mid.x, mid.z, { hit: [2.4, 2.4, 2.4], hitY: mid.y - 3, labelY: mid.y - 1.2, levels: L2, prio: 12, tag: 'power', color: x.P.colorCss });
          kit.setLabel(rec, x.used ? '在用' : x.nominal ? '名义分卡 · 未接入实时轮询' : '分了卡没在用', x.contention ? 'tw-bad' : x.used ? '' : 'tw-off', x.contention ? '有争用' : x.nominal ? '只画登记的名义归属，不知道现在在不在用' : '');
        }
        for (const n of world.othersNotes) plaqueAt(new VBld(kit, batch, n.x, n.z), world.atlas, 'sign', '别人的，不动', 'muted', 0, n.y, 0, 0.62, -0.6);
        buildLinks(world, lo, batch);
        const ms = batch.build(lo.group, lo.om.mats);
        lo.meshes.push(...Object.values(ms));
        world.wires.end();
        lo.sig = linkSig;
      } catch (err) {
        kit.report('world.links', err);
      }
    }
    // 实时利用率（每次都更新，不重建）
    applyLive(m);
    // 大道
    const av = owner('avenue');
    const today = startDay(now);
    const avSig = JSON.stringify([m.deadlines, m.congestion, today, m.projects.map((P) => [P.key, P.color])]);
    if (av.sig !== avSig) {
      av.clear();
      try { buildAvenue(world, av, now); av.sig = avSig; } catch (err) { kit.report('world.avenue', err); av.clear(); }
    }
    // 决策墙
    const wl = owner('wall');
    const wSig = JSON.stringify([m.projects.map((P) => [P.key, P.color, P.short, P.decisions]), m.hq, m.local, m.alerts, m.totals, Math.floor(now / 3600e3)]);
    if (wl.sig !== wSig) {
      wl.clear();
      try { buildWall(world, wl); wl.sig = wSig; } catch (err) { kit.report('world.wall', err); wl.clear(); }
    }
    // 老城里新增的
    const ot = owner('oldtown');
    const oSig = JSON.stringify([m.automations.length, m.automations.filter((a) => a.alive === true).length, m.automations.slice(0, 4).map((a) => [a.name, a.nextRun])]);
    if (ot.sig !== oSig) {
      ot.clear();
      try { buildOldTown(world, ot, state); ot.sig = oSig; } catch (err) { kit.report('world.oldtown', err); ot.clear(); }
    } else updateOldTownLabel(world, ot, state);
    // 自动化清单的钟（放在机器、地台都建好之后）
    const ck = owner('clocks');
    const cSig = JSON.stringify([m.automations, [...world.plates.keys()], [...world.plantAnchors.keys()]]);
    if (ck.sig !== cSig) {
      ck.clear();
      try { buildClocks(world, ck); ck.sig = cSig; } catch (err) { kit.report('world.clocks', err); ck.clear(); }
    }
    world.atlas.flush();
    applyFilter();
    applyLayers();
    return true;
  }
  function windowSig(w, now) {
    const d = new Date(now);
    const mins = ((d.getUTCHours() + 8) % 24) * 60 + d.getUTCMinutes();
    const hm = (s) => { const mm = /^(\d{1,2}):(\d{2})/.exec(str(s)); return mm ? +mm[1] * 60 + +mm[2] : 0; };
    return mins >= hm(w.from) && mins < hm(w.to) ? 1 : 0;
  }
  function applyLive(m) {
    // 反应堆的利用率：签名里只按 5% 取整，这里每次都用真实值
    for (const h of m.hosts) {
      if (!(h.polled && h.ok !== false)) continue;
      const rs = world.reactors.list.filter((r) => r.host === h.alias && !r.warnOnly);
      h.gpus.forEach((g, i) => { if (rs[i]) rs[i].utilT = clamp(num(g.util, 0) / 100, 0, 1); });
    }
  }

  /** 地台的 L0 大标签：一眼回答"在用卡吗、停摆了吗、最近的截止、等你定几件、中台接管了几条、论文差什么"（§2.8） */
  function plateLabel(ow, P, m) {
    const rec = ow.plateRec;
    if (!rec) return;
    const H = HEALTH[P.health] || HEALTH.unknown;
    const staleD = P.staleHours != null && P.staleHours >= 48 ? Math.round(P.staleHours / 24) : null;
    const nd = P.next;
    const icons = P.healthIcons.filter((h) => h !== P.health && HEALTH[h]);
    const why = P.health === 'blocked' ? redReason(P) : '';
    // 第一行：最急的状态（另有的状态挂成小图标）· 停了几天 · 最近的硬截止
    const also = why && icons.length ? `（另有 ${icons.map((h) => HEALTH[h].icon).join('')}）` : '';
    const l1 = `${H.icon} ${H.text}${P.summaryOutdated ? '（摘要过期）' : ''}${also}${staleD ? ` · 停 ${staleD} 天` : ''}${nd ? ` · ${dlShort(nd.label, 10)} ${daysShort(nd.days)}${certMark(nd.cert)}` : ''}`;
    // 卡：有实时数据才说"在用"；只有登记的名义归属时写"名义 n 卡 · 未接入"，不冒充在用
    let gpu;
    if (P.gpusInUse) gpu = `在用 ${P.gpusInUse} 卡`;
    else {
      let nominal = 0, unpolled = 0;
      for (const h of m.hosts) for (const g of h.gpus) if (g.assigned === P.key) { nominal++; if (!(h.polled && h.ok !== false)) unpolled++; }
      gpu = nominal && unpolled === nominal ? `名义 ${nominal} 卡 · 未接入` : nominal ? `0 卡（名义 ${nominal}）` : '0 卡';
    }
    const l2 = `${gpu} · 等你定 ${P.decisions.pending}${P.decisions.maybeDone ? `（另 ${P.decisions.maybeDone} 件可能已定）` : ''} · 中台接管 ${P.takeover.hub}/${P.takeover.lines}`;
    const lines = [l1, l2, paperLine(P)];
    if (why) lines.push(why);
    else if (icons.length) lines.push('也挂着：' + icons.map((h) => `${HEALTH[h].icon}${HEALTH[h].text}`).join(' '));
    kit.setLabel(rec, lines.join('\n'), H.cls, P.headline);
  }
  function daysShort(d) { return d == null ? '' : d < 0 ? `已过 ${-d} 天` : d === 0 ? '今天' : `${d} 天`; }
  /** 红色光柱的原因：第一条卡住的主线和它卡在什么上 */
  function redReason(P) {
    const L = P.lines.find((l) => l.state === 'blocked') || P.lines.find((l) => l.stations.includes('failed'));
    if (!L) return '';
    const b = L.blockers.find((x) => x.kind === 'engineering' || x.kind === 'result') || L.blockers[0];
    return `卡住：${shortText(L.short, 11)}${b ? ' · ' + shortText(b.text || b.ref, 15) : ''}`;
  }
  /** 论文离能投还差什么：有构建产物的写页数、待填、待核引用；没有的照实写"没有构建记录" */
  function paperLine(P) {
    if (!P.papers.length) return '论文：没有登记';
    const live = P.papers.filter((x) => !x.dormant);
    const dorm = P.papers.length - live.length;
    const built = live.find((x) => x.pagesMain != null);
    let s;
    if (built) {
      const bits = [`正文 ${built.pagesMain}${built.limit != null ? '/' + built.limit : ''} 页`];
      if (built.pending) bits.push(`待填 ${built.pending}`);
      if (built.bibVerify) bits.push(`待核引用 ${built.bibVerify}`);
      s = '论文：' + bits.join(' · ');
    } else if (live.length) s = live.length === 1 ? '论文：没有构建记录' : `论文：${live.length} 篇都没有构建记录`;
    else s = '论文：休眠';
    if (built && live.length > 1) s += ` · 另 ${live.length - 1} 篇没构建`;
    if (dorm) s += ` · 休眠 ${dorm}`;
    return s;
  }

  function bridgesFor(ow, P) {
    // 地台 → 老城（北排）/ 大道（南排）的桥，烤进地台自己的合批
    const r = P.rect;
    const mx = (r.x0 + r.x1) / 2;
    const bx = clamp(mx + (mx < 0 ? 8 : -12), OLD_TOWN.x0 + 4, OLD_TOWN.x1 - 30);
    if (r.z1 <= OLD_TOWN.z0) bridge(kit, ow.extraBatch, { x: bx, z: r.z1 - 0.6 }, { x: bx, z: OLD_TOWN.z0 + 0.5 }, 2.4);
    else if (r.z0 >= AVENUE.z1) bridge(kit, ow.extraBatch, { x: bx, z: AVENUE.z1 + 0.5 }, { x: bx, z: r.z0 + 0.6 }, 2.4);
  }
  function plantBridge(ow, alias, site, batch) {
    if (alias === 'target') bridge(kit, batch, { x: (site.x0 + site.x1) / 2, z: site.z1 - 0.5 }, { x: (site.x0 + site.x1) / 2, z: OLD_TOWN.z0 + 0.5 }, 2.2);
    else {
      // 小电站：接到最近的地台
      let best = null, bd = Infinity;
      const cx = (site.x0 + site.x1) / 2, cz = (site.z0 + site.z1) / 2;
      for (const P of world.model.projects) {
        if (!P.rect) continue;
        const px = clamp(cx, P.rect.x0, P.rect.x1), pz = clamp(cz, P.rect.z0, P.rect.z1);
        const d = (px - cx) ** 2 + (pz - cz) ** 2;
        if (d < bd) { bd = d; best = { x: px, z: pz }; }
      }
      if (best && bd < 30 * 30) {
        const ex = clamp(best.x, site.x0, site.x1), ez = clamp(best.z, site.z0, site.z1);
        bridge(kit, batch, { x: ex + Math.sign(best.x - ex) * -0.4, z: ez + Math.sign(best.z - ez) * -0.4 }, { x: best.x, z: best.z }, 2.0);
      }
    }
  }

  function enable() {
    enabled = true;
    root.visible = true;
    kit.worldState({ enabled: true, bounds: { x0: WORLD_BOX.x0 - PAN_MARGIN, x1: WORLD_BOX.x1 + PAN_MARGIN, z0: WORLD_BOX.z0 - PAN_MARGIN, z1: WORLD_BOX.z1 + PAN_MARGIN }, box: WORLD_BOX });
  }
  function disable() {
    if (!enabled && !world.owners.size) return;
    for (const ow of world.owners.values()) ow.dispose();
    world.owners.clear();
    world.plates.clear();
    world.plantAnchors.clear();
    world.wires.begin();
    world.wires.end();
    world.kioskLamps.clear();
    root.visible = false;
    world.model = null;
    enabled = false;
    kit.worldState({ enabled: false });
  }

  /* ---------- 每帧 ---------- */
  function update(dt, time) {
    if (!enabled) return;
    const night = kit.env.lightsOn ?? 0;
    for (const ow of world.owners.values()) {
      // 夜里窗灯：有卡在用（或在跑）的街区才亮，"停电"的整区不亮（§2.4）
      let pw = 1;
      if (ow.project) {
        const P = world.model && world.model.projectByKey.get(ow.project);
        pw = P && P.lit ? 1 : 0;
        if (P && (P.health === 'stale' || (P.staleHours ?? 0) >= 48)) { ow.om.setTint(0xd2c8b6); pw = 0; } else ow.om.setTint(0xffffff);
      }
      ow.om.glowU.value = night * 1.25 * pw;
      // 冒烟：只有真实在跑的工位、失败的工位、在用卡的冷却塔
      if (ow.visible && ow.smoke.length) {
        for (const s of ow.smoke) {
          s.t -= dt;
          if (s.t <= 0) { kit.puff(s.p, s.col, s.size || 0.42, 3.2, 1.0); s.t = s.every * (0.8 + Math.random() * 0.4); }
        }
      }
    }
    world.lamps.update(time, fadeOf);
    world.movers.update(dt, time, fadeOf);
    world.reactors.update(dt, time);
    world.mist.update(night);
    // 光柱是给全景看的：拉近到街区时淡下去，免得挡住地标
    world.pillars.update(time, fadeOf, clamp((1.15 - kit.zoom()) / 0.6, 0.12, 1));
    world.wires.u.uTime.value = time;
    world.wires.u.uNight.value = night;
    // 对话亭：有作业在跑（服务器的 chat_rooms[].running，或 HUD 发来的 'chat' 特效）时头顶亮青色灯闪烁；
    // 完整模式有确认在等你（chat_rooms[].waiting）时举琥珀色的灯（对得上真实数据）
    const busy = world.model ? world.model.rooms.filter((r) => r.running).map((r) => r.key) : [];
    const waiting = world.model ? world.model.rooms.filter((r) => r.waiting > 0).map((r) => r.key) : [];
    for (const [room, k] of world.kioskLamps) {
      const wait = waiting.includes(room);
      const on = wait || k.until > kit.nowMs() || busy.includes(room);
      world.lamps.set(k.lamp, wait ? 0xffb52e : 0x7ff6ff, on ? (wait ? 'pulse' : 'flash') : 'off');
      if (k.lamp) k.lamp.size = on ? 0.3 : 0.001;
      if (k.lamp && k.lamp.wasOn !== on) { k.lamp.wasOn = on; world.lamps.dirtyM = true; }
    }
    tickT -= dt;
    if (tickT <= 0) { tickT = 5; for (const ow of world.owners.values()) for (const f of ow.tickers) try { f(); } catch (e) { /* ignore */ } }
  }

  /* ---------- 筛选、图层 ---------- */
  function applyFilter() {
    const f = world.filter && world.model && world.model.projectByKey.has(world.filter) ? world.filter : null;
    for (const ow of world.owners.values()) {
      const fade = f && ow.project && ow.project !== f ? 0.25 : 1;
      if (Math.abs(ow.fade - fade) > 1e-3 || fade < 1) ow.setFade(fade);
    }
    const arr8 = world.wires.u.uFade.value;
    for (let i = 0; i < 8; i++) arr8[i] = 1;
    if (f && world.model) for (const P of world.model.projects) if (P.key !== f && P.plate) arr8[PLATE_ORDER.indexOf(P.plate) + 1] = 0.22;
  }
  function setFilter(key) {
    world.filter = key ? safeKey(key) || null : null;
    if (enabled) applyFilter();
  }
  function applyLayers() {
    const L = world.layers;
    world.wires.setVisible('power', L.power);
    world.wires.setVisible('relations', L.relations);
    for (const ow of world.owners.values()) {
      ow.setVisible(L.evidence, 'evid');
      ow.setVisible(L.stones, 'stones');
      ow.setVisible(L.pipes, 'pipes');
      ow.setVisible(L.relations, 'relations');
      ow.setVisible(L.power, 'power');
    }
    const av = world.owners.get('avenue');
    if (av) av.setVisible(L.avenue);
    const ck = world.owners.get('clocks');
    if (ck) ck.setVisible(L.clocks);
    world.mist.im.visible = true;
  }
  function setLayers(v) {
    let next = null;
    if (typeof v === 'string') v = v.split(/[,\s]+/).filter(Boolean);
    if (Array.isArray(v)) {
      next = Object.fromEntries(LAYER_KEYS.map((k) => [k, v.includes(k)]));
    } else if (isObj(v)) {
      next = { ...world.layers };
      for (const k of LAYER_KEYS) if (typeof v[k] === 'boolean') next[k] = v[k];
    } else if (v == null) next = Object.fromEntries(LAYER_KEYS.map((k) => [k, true]));
    if (!next) return world.layers;
    world.layers = next;
    if (enabled) applyLayers();
    return world.layers;
  }

  /* ---------- 视图 ---------- */
  function viewBox(name) {
    if (!enabled || !world.model) return null;
    const v = str(name);
    // 全景：西南那块地台的大标签挂在它下面，底下多留一点像素
    if (v === 'overview' || v === 'all' || v === '0') return { ...WORLD_BOX, h: 14, padPx: { top: 0, bottom: 128 } };
    if (v === 'plants' || v === '5') {
      // 电厂视图：优先框住大电厂和主远程 GPU 岛（排除远处未纳入管理的灰色地块）
      const pts = [...world.plantAnchors.entries()]
        .filter(([, anchor]) => anchor && !anchor.info?.far && anchor.center)
        .map(([, anchor]) => anchor.center);
      if (!pts.length) return null;
      let x0 = Infinity, x1 = -Infinity, z0 = Infinity, z1 = -Infinity;
      for (const p of pts) { x0 = Math.min(x0, p.x - 17); x1 = Math.max(x1, p.x + 17); z0 = Math.min(z0, p.z - 15); z1 = Math.max(z1, p.z + 12); }
      return { x0, x1, z0, z1, h: 10 };
    }
    if (v === 'avenue') return { x0: AVENUE.x0 - 4, x1: AVENUE.x1 + 4, z0: AVENUE.z0 - 10, z1: AVENUE.z1 + 4, h: 8 };
    if (v === 'wall' || v === 'decision-wall') return { x0: WALL.x0 - 8, x1: WALL.x1 + 6, z0: 24, z1: 40, h: 6 };
    if (/^[1-4]$/.test(v)) {
      const slot = PLATE_ORDER[+v - 1];
      const P = world.model.projects.find((x) => x.plate === slot);
      return P ? plateBox(P.rect, 3) : null;
    }
    const P = world.model.projectByKey.get(v.replace(/^plate:/, ''));
    if (P && P.rect) return plateBox(P.rect, 3);
    return null;
  }

  /* ---------- 一次性特效 ---------- */
  function emit(kind, p0) {
    if (!enabled || !world.model) return;
    const p = obj(p0);
    const plate = world.plates.get(safeKey(p.project));
    const at = (v) => new THREE.Vector3(v.x, v.y ?? 1, v.z);
    switch (kind) {
      case 'project-update': {
        if (!plate || !plate.anchors) return;
        const c = plate.anchors.center;
        kit.ring(at({ x: c.x, y: 0.4, z: c.z }), (world.model.projectByKey.get(p.project) || {}).color || 0xffffff, { r0: 6, r1: 34, dur: 2.2, alpha: 0.7 });
        return;
      }
      case 'result-arrived': {
        if (!plate || !plate.anchors) return;
        const st = plate.anchors.stationTop.get(`${p.line}:6`) || plate.anchors.lineStart.get(p.line) || plate.anchors.center;
        kit.burst(at({ x: st.x, y: (st.y || 2) + 0.5, z: st.z }), 0xffd56a, 22, 4.5, 0.16);
        kit.ring(at({ x: st.x, y: 0.3, z: st.z }), 0xffd56a, { r0: 1, r1: 6, dur: 1.4 });
        return;
      }
      case 'gpu-owner-change': {
        const pa = world.plantAnchors.get(safeKey(p.host));
        const g = pa && pa.gpus.get(num(p.gpu, 0));
        if (!g) return;
        kit.burst(g.top.clone(), 0xfff3b0, 18, 4, 0.14);
        kit.ring(new THREE.Vector3(g.x, 0.5, g.z), 0xfff3b0, { r0: 1, r1: 6, dur: 1.2 });
        return;
      }
      case 'deadline-day': {
        const av = world.owners.get('avenue');
        const a = av && av.info.arches.find((x) => x.id === safeKey(p.id));
        if (!a) return;
        kit.ring(new THREE.Vector3(a.x, 0.4, (AVENUE.z0 + AVENUE.z1) / 2), 0xff6a5a, { r0: 2, r1: 12, dur: 1.8 });
        kit.burst(new THREE.Vector3(a.x, 6.5, (AVENUE.z0 + AVENUE.z1) / 2), 0xff6a5a, 24, 4, 0.16);
        return;
      }
      case 'decision-raised':
      case 'decision-lowered': {
        const x = (WALL.x0 + WALL.x1) / 2;
        kit.burst(new THREE.Vector3(x, 3, 32.4), kind === 'decision-raised' ? 0xffd36b : 0x7fe3ff, 16, 3.4, 0.14);
        return;
      }
      case 'chat': {
        const k = world.kioskLamps.get(safeKey(p.room));
        if (!k) return;
        const on = p.active === true || p.state === 'running' || p.state === 'start';
        k.until = on ? kit.nowMs() + num(p.ms, 15 * 60e3) : 0;
        if (on) kit.ring(new THREE.Vector3(k.x, 0.3, k.z), 0x7ff6ff, { r0: 0.8, r1: 4.5, dur: 1.2 });
        return;
      }
      default:
    }
  }

  function stats() {
    let meshes = 0;
    root.traverse((o) => { if (o.isMesh && o.visible) meshes++; });
    return {
      enabled, owners: world.owners.size, meshes, lamps: world.lamps.list.length, movers: world.movers.lanes.length, reactors: world.reactors.list.length, mist: world.mist.items.length,
      pillars: world.pillars.list.length, atlasFull: world.atlas.full, filter: world.filter, layers: world.layers,
      instances: world.lamps.list.length + world.movers.im.count + world.reactors.core.count + world.reactors.halo.count + world.reactors.warn.count + world.mist.items.length + world.pillars.im.count,
    };
  }

  function dispose() {
    for (const ow of world.owners.values()) ow.dispose();
    world.owners.clear();
    world.lamps.dispose();
    world.movers.dispose();
    world.reactors.dispose();
    world.mist.dispose();
    world.pillars.dispose();
    world.wires.dispose();
    world.atlas.dispose();
    root.removeFromParent();
    releaseCss();
  }

  return {
    setPortfolio, update, setLayers, setFilter, viewBox, emit, dispose, stats,
    get enabled() { return enabled; },
    get layers() { return { ...world.layers }; },
    get filter() { return world.filter; },
    /** 给 setView 的项目快捷键：1–4 对应哪个项目 */
    projectForSlot(i) { const P = world.model && world.model.projects.find((x) => x.plate === PLATE_ORDER[i - 1]); return P ? P.key : null; },
  };
}
