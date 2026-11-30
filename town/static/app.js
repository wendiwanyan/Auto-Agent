/**
 * app.js —— Auto-Agent 小镇的入口。
 *
 * 1. 每 5 秒拉一次 /api/state（URL 带 mock=1 时读 ./dev-mock-state.json），
 *    和上一份快照比对，把变化变成 town.emit() 特效（第一次加载不补放）。
 * 2. 用 sky.js 算真实时间、太阳月亮、天气，喂给 town.setEnvironment()。
 * 3. 画 HUD：时间天气卡、中台状态和花费、流水线、检查器、日志字幕、控制条。面板都是悬浮岛（hud/island.js），
 *    收起时胶囊上留一句活的数据；顶部的灵动岛和轨道岛在 hud/tracks.js。
 * 4. 演示模式：在真实数据上叠加合成活动，屏幕顶端一直挂着“演示数据”。
 *
 * 场景 scene.js 用动态 import 加载：它没写完、报错或 CDN 连不上时，HUD 照常工作。
 * 上半部分是纯函数（normalizeState、diffSnapshots、createDemo、mergeDemo 等），node 里可以直接测；
 * 只有在浏览器里、页面上有 #hud 时才会运行 main()。
 */

import {
  createSky, clamp, toNumber, storageGet, storageSet, formatCoord,
  WEATHER_KINDS, WEATHER_LABELS, SEASON_LABELS,
} from './sky.js';

// 悬浮岛的收起和展开（每块面板都能收成一颗小胶囊；开合记在浏览器里）。只依赖 sky.js 的小工具，所以直接导入
import { createIslands } from './hud/island.js';

// 四个项目街区的 HUD（项目页签、截止条、小地图、图层、巡游、自动化清单）、灵动岛和轨道岛、对话亭都在 hud/ 里，
// main() 里动态加载：它出错时老城的 HUD 照常工作，用下面这个什么都不做的替身。
const NO_PROJECT_HUD = {
  update() {}, render() {}, everySecond() {}, sceneReady() {},
  handlePick: () => false, inspectorView: () => null, hoverText: () => null, onKey: () => false, closeTop: () => false,
  panelIds: [],
};

export const POLL_MS = 5000;
const FETCH_TIMEOUT_MS = 8000; // 场景很重时主线程会卡一会儿，超时给宽一点
const DEMO_TICK_MS = 1400;
const MAX_EMITS_PER_DIFF = 40;

// ---------- 名字表 ----------

export const BUILDING_NAMES = {
  'clock-tower': '钟楼',
  'registry-lean': 'Lean 登记处',
  'registry-protocol': '协议登记处',
  router: '分拣中心',
  'approval-gate': '审批闸口',
  mayor: '你的办公室',
  reports: '报告仓库',
  'skip-chute': '跳过滑道',
  'post-office': '邮局',
  'radio-tower': '飞书电台',
  'cost-meter': '电表',
  'planning-office': '规划局',
  'ledger-vault': '账本金库',
  'remote-island': 'GPU 岛',
};

const BUILDING_BLURBS = {
  'clock-tower': '定时任务从这里出发：到点就发一个事件包上传送带。',
  'registry-lean': '盯着 Lean 陈述的批准记录，有新批准就发事件。',
  'registry-protocol': '盯着实验协议的批准记录，有新批准就发事件。',
  router: '中台的心脏：每 30 秒巡检一次，把事件分给对应的规则工厂。',
  'approval-gate': '需要你点头的任务在这里排队，同意后放行。',
  mayor: '等你拍板的卡片都寄到这里。',
  reports: '做完和失败的任务都在这里入库。',
  'skip-chute': '跳过和被拒绝的任务从这里滑走。',
  'post-office': '中台发出的通知（收件箱）。',
  'radio-tower': '有新通知时向飞书发信号。',
  'cost-meter': '指针是最近 24 小时的花费，满格是提醒线。',
  'planning-office': '研究简报的告示板：已批准亮绿灯，草稿亮黄灯。',
  'ledger-vault': '实验账本：正式运行数 / 协议预期数。',
  'remote-island': '远程 GPU 服务器：GPU 利用率、显存归属、最近的任务日志。',
};

const BUILDING_TYPES = {
  inspection: '检验站', observatory: '天文台', forge: 'Lean 锻炉', lab: '实验室', workshop: '技能工坊', factory: '通用工厂',
};

// unknown：中台重启时这个任务还在跑，结果不确定；中台不会自动重跑，等你看过以后用 hub.py resolve 补记
export const STATUS_LABELS = {
  queued: '排队', pending_approval: '等批准', running: '运行中', done: '完成', failed: '失败', skipped: '跳过', rejected: '已拒绝',
  unknown: '结果不确定',
};
const OPEN_STATES = new Set(['queued', 'pending_approval', 'running']);
const FINISHED_STATES = new Set(['done', 'failed', 'skipped', 'rejected', 'unknown']);

const SOURCE_LABELS = { schedule: '定时', lean: 'Lean 陈述批准', experiment: '实验协议批准', manual: '手动' };
const APPROVAL_LABELS = { auto: '自动执行', ask: '先问你' };
const NOTIFY_LABELS = { always: '每次都通知', on_failure: '失败时通知', needed: '需要时通知', never: '不通知' };
const ACCESS_LABELS = { report: '只写报告', prove: '写证明', experiment: '跑实验', skills: '改 skill' };
const OWNER_LABELS = { neighbor: '同机任务', town: '我们的实验', other: '其他' };
const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

export function buildingName(id) {
  if (typeof id === 'string' && id.startsWith('rule:')) return id.slice(5);
  return BUILDING_NAMES[id] || String(id ?? '');
}

export const ruleBuildingId = (name) => `rule:${name}`;

// ---------- 小工具 ----------

const pad2 = (n) => String(n).padStart(2, '0');
export const round2 = (x) => Math.round(x * 100) / 100;

export function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/** 'YYYY-MM-DDTHH:MM[:SS]'（本机本地时间，不带时区）→ 毫秒；认不出来返回 null。 */
export function parseLocalIso(text) {
  if (typeof text !== 'string') return null;
  const m = text.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/);
  if (!m) return null;
  return new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0), +(m[6] || 0)).getTime();
}

export function isoLocal(ms) {
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

/** 秒 → “45 秒”“10 分钟”“3 小时 16 分”“6 天 10 小时”。 */
export function fmtDuration(seconds) {
  const s = toNumber(seconds);
  if (s == null) return '—';
  const t = Math.max(0, Math.round(s));
  if (t < 60) return `${t} 秒`;
  if (t < 3600) return `${Math.floor(t / 60)} 分钟`;
  if (t < 86400) {
    const h = Math.floor(t / 3600);
    const m = Math.floor((t % 3600) / 60);
    return m ? `${h} 小时 ${m} 分` : `${h} 小时`;
  }
  const d = Math.floor(t / 86400);
  const h = Math.floor((t % 86400) / 3600);
  return h ? `${d} 天 ${h} 小时` : `${d} 天`;
}

/** 倒计时：一天以内显示 03:16:43，再远显示“6 天 10 小时”。 */
export function fmtCountdown(seconds) {
  const s = toNumber(seconds);
  if (s == null) return '—';
  if (s <= 0) return '到点了';
  const t = Math.round(s);
  if (t >= 86400) return fmtDuration(t);
  return `${pad2(Math.floor(t / 3600))}:${pad2(Math.floor((t % 3600) / 60))}:${pad2(t % 60)}`;
}

export function fmtAgo(ms, now = Date.now()) {
  if (ms == null) return '—';
  const s = Math.round((now - ms) / 1000);
  if (s < 5) return '刚刚';
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  return `${Math.floor(s / 86400)} 天前`;
}

const dayIndex = (ms) => {
  const d = new Date(ms);
  return Math.round(new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 86_400_000);
};

/** 本机时间的某一刻 → “今天 22:33”“昨天 07:30”“明天 02:00”“周一 09:00”“11月1日 09:00”。 */
export function fmtWhen(ms, now = Date.now()) {
  if (ms == null) return '—';
  const d = new Date(ms);
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  const diff = dayIndex(ms) - dayIndex(now);
  if (diff === 0) return `今天 ${hm}`;
  if (diff === -1) return `昨天 ${hm}`;
  if (diff === 1) return `明天 ${hm}`;
  if (diff > 1 && diff < 7) return `${WEEKDAYS[d.getDay()]} ${hm}`;
  return `${d.getMonth() + 1}月${d.getDate()}日 ${hm}`;
}

export function fmtUsd(x) {
  const v = toNumber(x);
  if (v == null) return '—';
  return `$${v.toFixed(2)}`;
}

const fmtGB = (mib) => (toNumber(mib) == null ? '—' : `${(mib / 1024).toFixed(1)} GB`);

function windName(dir) {
  const d = toNumber(dir);
  if (d == null) return '';
  return ['北风', '东北风', '东风', '东南风', '南风', '西南风', '西风', '西北风'][Math.round((((d % 360) + 360) % 360) / 45) % 8];
}

/** 中台日志里的英文状态词换成中文（只改显示）。 */
export function localizeLogText(text) {
  return String(text ?? '').replace(/\b(queued|pending_approval|running|done|failed|skipped|rejected)\b/g, (s) => STATUS_LABELS[s] || s);
}

// ---------- 快照：补齐字段 ----------

const arr = (x) => (Array.isArray(x) ? x : []);
const obj = (x) => (x && typeof x === 'object' && !Array.isArray(x) ? x : {});

/** 把 /api/state 的快照补齐成固定形状，缺的字段给空值，后面的代码就不用到处判空。 */
export function normalizeState(raw) {
  const s = obj(raw);
  const hub = obj(s.hub);
  const decisions = obj(s.decisions);
  const costs = obj(s.costs);
  const money = (x) => ({ usd: toNumber(obj(x).usd) ?? 0, tasks: toNumber(obj(x).tasks) ?? 0 });
  const remote = s.remote && typeof s.remote === 'object' ? s.remote : null;
  return {
    ...s,
    generated_at: typeof s.generated_at === 'string' ? s.generated_at : null,
    stale: s.stale === true,
    demo: s.demo === true,
    hub: {
      ...hub,
      alive: hub.alive === true ? true : hub.alive === false ? false : null,
      pid: hub.pid ?? null,
      tick_seconds: toNumber(hub.tick_seconds) || 30,
      log_tail: arr(hub.log_tail).filter((l) => l && typeof l === 'object'),
    },
    rules: arr(s.rules).filter((r) => r && typeof r.name === 'string'),
    schedules: arr(s.schedules).filter((x) => x && typeof x === 'object'),
    watches: arr(s.watches).filter((x) => x && typeof x === 'object'),
    events: arr(s.events).filter((e) => e && e.id != null),
    tasks: arr(s.tasks).filter((t) => t && t.id != null),
    decisions: { open: arr(decisions.open).filter((d) => d && d.id != null), recent: arr(decisions.recent).filter((d) => d && d.id != null) },
    costs: {
      day: money(costs.day), week: money(costs.week), month: money(costs.month),
      alerts: obj(costs.alerts), running_tasks: toNumber(costs.running_tasks) ?? 0,
    },
    inbox: arr(s.inbox).filter((x) => x && typeof x === 'object'),
    research: { ...obj(s.research), briefs: arr(obj(s.research).briefs) },
    experiments: arr(s.experiments).filter((x) => x && typeof x === 'object'),
    lean: { ...obj(s.lean), approved_statements: arr(obj(s.lean).approved_statements) },
    skills: {
      skills: arr(obj(s.skills).skills), agents: arr(obj(s.skills).agents),
      changelog_entries: toNumber(obj(s.skills).changelog_entries) ?? 0,
    },
    remote: remote ? { ...remote, processes: arr(remote.processes), jobs: arr(remote.jobs) } : null,
  };
}

// ---------- 前后快照比对 → emit 特效 ----------

/**
 * 比对两份（补齐过的）快照，返回要放的特效 [{kind, payload}]。
 * prev 为空（第一次加载）时什么都不放。
 */
export function diffSnapshots(prev, next) {
  const out = [];
  if (!prev || !next) return out;

  const prevEvents = new Set(arr(prev.events).map((e) => e.id));
  for (const e of arr(next.events)) {
    if (!prevEvents.has(e.id)) {
      out.push({ kind: 'event', payload: { id: e.id, source: e.source ?? null, type: e.type ?? null, ruleName: e.rule ?? null, subject: e.subject ?? null, status: e.status ?? null, demo: !!e.demo } });
    }
  }

  const prevTasks = new Map(arr(prev.tasks).map((t) => [t.id, t]));
  for (const t of arr(next.tasks)) {
    const before = prevTasks.get(t.id);
    if (!before || before.status !== t.status) {
      out.push({ kind: 'task-status', payload: { taskId: t.id, rule: t.rule ?? null, from: before ? before.status : null, to: t.status, demo: !!t.demo } });
    }
  }

  const prevOpen = new Set(arr(prev.decisions?.open).map((d) => d.id));
  for (const d of arr(next.decisions?.open)) {
    if (!prevOpen.has(d.id)) out.push({ kind: 'decision-opened', payload: { id: d.id, taskId: d.task_id ?? null, title: d.title ?? '', demo: !!d.demo } });
  }
  const prevRecent = new Set(arr(prev.decisions?.recent).map((d) => d.id));
  for (const d of arr(next.decisions?.recent)) {
    if (!prevRecent.has(d.id)) out.push({ kind: 'decision-answered', payload: { id: d.id, taskId: d.task_id ?? null, answer: d.answer ?? null, title: d.title ?? '', demo: !!d.demo } });
  }

  const prevInbox = new Set(arr(prev.inbox).map((n) => n.file));
  let notes = 0;
  for (const n of arr(next.inbox)) {
    if (!prevInbox.has(n.file) && notes < 5) {
      notes++;
      out.push({ kind: 'notification', payload: { file: n.file, title: n.title ?? '', time: n.time ?? null, demo: !!n.demo } });
    }
  }

  const pr = prev.remote;
  const nr = next.remote;
  if (nr && nr.checked_at && (!pr || pr.checked_at !== nr.checked_at)) {
    out.push({ kind: 'remote-poll', payload: { ok: nr.ok === true, checkedAt: nr.checked_at, util: nr.gpu?.util ?? null } });
  }
  return out.slice(0, MAX_EMITS_PER_DIFF);
}

// ---------- 演示模式：合成活动 ----------

const DEMO_RULES = [
  { name: '每晚关卡和审计', kind: 'checks', skill: null, trigger: { source: 'schedule', types: ['nightly.checks'] }, approval: 'auto', timeout_min: 60, building: 'inspection' },
  { name: '每天扫 arXiv', kind: 'claude', skill: 'lit-scan', trigger: { source: 'schedule', types: ['daily.arxiv'] }, approval: 'auto', timeout_min: 40, building: 'observatory' },
  { name: '陈述批准后开始证明', kind: 'claude', skill: 'lean-prove', trigger: { source: 'lean', types: ['statement.approved'] }, approval: 'ask', timeout_min: 180, building: 'forge' },
  { name: '协议批准后跑实验', kind: 'claude', skill: 'run-experiment', trigger: { source: 'experiment', types: ['protocol.approved'] }, approval: 'ask', timeout_min: 600, building: 'lab' },
  { name: '每周复盘 skill', kind: 'claude', skill: 'skill-retro', trigger: { source: 'schedule', types: ['weekly.retro'] }, approval: 'auto', timeout_min: 60, building: 'workshop' },
];

const EMPTY_STATS = { total: 0, done: 0, failed: 0, skipped: 0, running: 0, pending_approval: 0, queued: 0, rejected: 0, unknown: 0, cost_usd: 0, last_task_id: null };

const DEMO_SUMMARIES = {
  inspection: ['演示：关卡和审计全部通过', '演示：有一项审计没通过'],
  observatory: ['演示：扫了 30 多篇新论文，没有撞车风险', '演示：arXiv 暂时连不上'],
  forge: ['演示：证明补完，lean_gate 通过', '演示：有个引理卡住了'],
  lab: ['演示：跑完一批运行，账本已拷回', '演示：远程运行中断'],
  workshop: ['演示：改进了 2 个 skill', '演示：复盘报告没写完'],
  factory: ['演示：完成', '演示：出错了'],
};

/**
 * 合成活动生成器。只造新的演示任务（编号从 9001 起、带 demo: true），绝不改真实任务。
 * step(real, nowMs) 推进一步，snapshot() 拿当前的合成数据。
 */
export function createDemo({ random = Math.random } = {}) {
  let seq;
  let tasks;
  let events;
  let open;
  let recent;
  let inbox;
  let log;
  let plans;
  let cost;
  let costTasks;
  let nextSpawnAt;

  function reset() {
    seq = { task: 9001, event: 9001, decision: 901, subject: 1 };
    tasks = [];
    events = [];
    open = [];
    recent = [];
    inbox = [];
    log = [];
    plans = new Map();
    cost = 0;
    costTasks = 0;
    nextSpawnAt = 0;
  }
  reset();

  const between = (a, b) => a + random() * (b - a);
  const pick = (list) => list[Math.min(list.length - 1, Math.floor(random() * list.length))];
  const note = (ms, text) => {
    log.push({ time: isoLocal(ms), text: `演示 · ${text}`, demo: true });
    if (log.length > 24) log.shift();
  };

  function spawn(rule, now) {
    const source = rule.trigger?.source || 'manual';
    const type = (rule.trigger?.types || [])[0] || 'demo';
    const n = seq.subject++;
    const subject = source === 'schedule' ? `${type.split('.').pop()}#${n}` : source === 'lean' ? `demo-lemma-${n}` : source === 'experiment' ? `demo-sweep-${n}` : `demo-${n}`;
    const event = { id: seq.event++, source, type, subject, summary: '演示事件', status: 'routed', rule: rule.name, created_at: isoLocal(now), demo: true };
    events.push(event);
    note(now, `事件 #${event.id}：${source}:${type}:${subject}`);
    const task = {
      id: seq.task++, event_id: event.id, rule: rule.name, status: 'queued', created_at: isoLocal(now),
      started_at: null, ended_at: null, cost_usd: null, summary: null, elapsed_s: null,
      timeout_min: toNumber(rule.timeout_min) || 60, demo: true,
    };
    if (random() < 0.07) {
      task.status = 'skipped';
      task.summary = '演示：前提条件不满足，跳过';
    } else if (rule.approval === 'ask') {
      task.status = 'pending_approval';
      open.push({ id: seq.decision++, task_id: task.id, title: `要执行「${rule.name}」吗？`, created_at: isoLocal(now), options: ['同意', '拒绝'], demo: true });
    }
    tasks.push(task);
    plans.set(task.id, { next: now + between(2200, 5000), building: rule.building || 'factory' });
    note(now, `任务 #${task.id}（${rule.name}）：${task.status}`);
  }

  function advance(task, now) {
    const plan = plans.get(task.id);
    if (!plan) return;
    if (task.status === 'running') task.elapsed_s = Math.round(((now - plan.startedMs) / 1000) * plan.speed);
    if (now < plan.next) return;
    if (task.status === 'pending_approval') {
      const agree = random() < 0.85;
      const card = open.find((d) => d.task_id === task.id);
      if (card) {
        open = open.filter((d) => d !== card);
        recent.unshift({ id: card.id, task_id: task.id, title: card.title, answer: agree ? '同意' : '拒绝', answered_at: isoLocal(now), demo: true });
        recent = recent.slice(0, 8);
      }
      if (agree) {
        task.status = 'queued';
        plan.next = now + between(1200, 3000);
      } else {
        task.status = 'rejected';
        task.ended_at = isoLocal(now);
        task.summary = '演示：你拒绝了这个任务';
        plans.delete(task.id);
      }
      note(now, `卡片 #${card ? card.id : '?'}：${agree ? '同意' : '拒绝'}`);
    } else if (task.status === 'queued') {
      task.status = 'running';
      task.started_at = isoLocal(now);
      task.elapsed_s = 0;
      plan.startedMs = now;
      const realMs = between(9000, 24000);
      plan.speed = (task.timeout_min * 60 * between(0.2, 0.8)) / (realMs / 1000); // 进度条看得出在走
      plan.next = now + realMs;
      note(now, `开始任务 #${task.id}（${task.rule}）`);
    } else if (task.status === 'running') {
      const ok = random() < 0.85;
      task.status = ok ? 'done' : 'failed';
      task.ended_at = isoLocal(now);
      task.elapsed_s = Math.round(((now - plan.startedMs) / 1000) * plan.speed);
      task.cost_usd = round2(ok ? between(0.2, 3.5) : between(0.05, 1));
      const lines = DEMO_SUMMARIES[plan.building] || DEMO_SUMMARIES.factory;
      task.summary = ok ? lines[0] : lines[1];
      cost = round2(cost + task.cost_usd);
      costTasks++;
      plans.delete(task.id);
      if (!ok || random() < 0.5) {
        inbox.unshift({ file: `demo-${task.id}.md`, title: ok ? `演示：「${task.rule}」做完了` : `演示：「${task.rule}」失败了`, time: isoLocal(now), demo: true });
        inbox = inbox.slice(0, 8);
      }
      note(now, `任务 #${task.id}（${task.rule}）：${task.status}`);
    }
  }

  function step(real, now = Date.now()) {
    const rules = real && arr(real.rules).length ? real.rules : DEMO_RULES;
    const active = tasks.filter((t) => OPEN_STATES.has(t.status)).length;
    if (now >= nextSpawnAt && active < 8) {
      spawn(pick(rules), now);
      nextSpawnAt = now + between(2500, 6500);
    }
    for (const t of tasks) advance(t, now);
    // 只留最近的已结束演示任务
    const finished = tasks.filter((t) => FINISHED_STATES.has(t.status));
    if (finished.length > 24) {
      const drop = new Set(finished.slice(0, finished.length - 24).map((t) => t.id));
      tasks = tasks.filter((t) => !drop.has(t.id));
    }
    if (events.length > 40) events = events.slice(-40);
  }

  function snapshot() {
    return {
      tasks: tasks.map((t) => ({ ...t })),
      events: events.map((e) => ({ ...e })),
      decisions: { open: open.map((d) => ({ ...d })), recent: recent.map((d) => ({ ...d })) },
      inbox: inbox.map((n) => ({ ...n })),
      log: log.map((l) => ({ ...l })),
      cost,
      costTasks,
    };
  }

  return { step, snapshot, reset };
}

/** 只含合成数据的快照，用来单独比对演示活动（不把真实数据当成新出现的）。 */
export function demoOnlyState(snap) {
  return normalizeState({ events: snap.events, tasks: snap.tasks, decisions: snap.decisions, inbox: snap.inbox });
}

function fullRule(r) {
  return {
    notify: 'always', model: null, effort: null, ultracode: false, budget_usd: null, access: null, requires: null,
    schedule: null, watch: null, stats: { ...EMPTY_STATS }, ...r,
  };
}

/** 把合成数据叠加到真实快照上（真实数据一条不改），并把整份快照标成 demo: true。 */
export function mergeDemo(real, snap) {
  const base = normalizeState(real || { rules: DEMO_RULES.map(fullRule) });
  const rules = (base.rules.length ? base.rules : DEMO_RULES.map(fullRule)).map((r) => {
    const mine = snap.tasks.filter((t) => t.rule === r.name);
    if (!mine.length) return r;
    const stats = { ...EMPTY_STATS, ...obj(r.stats) };
    for (const t of mine) {
      stats.total = (stats.total || 0) + 1;
      if (t.status in stats) stats[t.status] = (stats[t.status] || 0) + 1;
      stats.cost_usd = round2((stats.cost_usd || 0) + (toNumber(t.cost_usd) || 0));
      stats.last_task_id = Math.max(stats.last_task_id || 0, t.id);
    }
    return { ...r, stats };
  });
  const running = snap.tasks.filter((t) => t.status === 'running').length;
  const add = (m) => ({ usd: round2(m.usd + snap.cost), tasks: m.tasks + snap.costTasks });
  const log = [...base.hub.log_tail, ...snap.log].sort((a, b) => String(a.time).localeCompare(String(b.time))).slice(-40);
  return {
    ...base,
    demo: true,
    hub: { ...base.hub, log_tail: log },
    rules,
    events: [...base.events, ...snap.events],
    tasks: [...base.tasks, ...snap.tasks],
    decisions: { open: [...base.decisions.open, ...snap.decisions.open], recent: [...snap.decisions.recent, ...base.decisions.recent] },
    inbox: [...snap.inbox, ...base.inbox].slice(0, 20),
    costs: { ...base.costs, day: add(base.costs.day), week: add(base.costs.week), month: add(base.costs.month), running_tasks: base.costs.running_tasks + running },
  };
}

// ---------- 由快照推出来的东西（HUD 和小牌共用） ----------

const taskTime = (t) => parseLocalIso(t.ended_at) ?? parseLocalIso(t.started_at) ?? parseLocalIso(t.created_at) ?? 0;
const byRecent = (a, b) => taskTime(b) - taskTime(a) || (b.id > a.id ? 1 : -1);

/** 运行中任务的已用秒数：快照里的 elapsed_s 加上拿到快照之后过去的时间。 */
function liveElapsed(task, fetchedAt, now = Date.now()) {
  const base = toNumber(task.elapsed_s);
  if (base != null) return base + (task.status === 'running' && !task.demo ? Math.max(0, (now - fetchedAt) / 1000) : 0);
  const started = parseLocalIso(task.started_at);
  if (started == null) return null;
  // 只有还在跑的任务算到现在；结果不确定的任务不知道什么时候停的，没有用时
  const end = parseLocalIso(task.ended_at) ?? (task.status === 'running' ? now : null);
  if (end == null) return null;
  return Math.max(0, (end - started) / 1000);
}

function scheduleNextMs(sch, fetchedAt) {
  const next = parseLocalIso(sch.next_run);
  if (next != null) return next;
  const s = toNumber(sch.seconds_to_next);
  return s == null ? null : fetchedAt + s * 1000;
}

function remoteBreakdown(remote) {
  const gpu = obj(remote?.gpu);
  const total = toNumber(gpu.total_mib);
  const used = toNumber(gpu.used_mib);
  const sums = { neighbor: 0, town: 0, other: 0 };
  for (const p of arr(remote?.processes)) {
    const k = p.owner === 'neighbor' || p.owner === 'town' ? p.owner : 'other';
    sums[k] += toNumber(p.used_mib) || 0;
  }
  const attributed = sums.neighbor + sums.town + sums.other;
  if (used != null && used > attributed) sums.other += used - attributed; // 没列出的占用（驱动、别人的进程）算“其他”
  const free = total != null && used != null ? Math.max(0, total - used) : null;
  return { total, used, free, sums };
}

// ---------- 图标（原创的简单线条图标） ----------

const ICONS = {
  cloud: '<path d="M7 18.5h10.5a4 4 0 0 0 .5-7.97A5.5 5.5 0 0 0 7.4 9.8 4.35 4.35 0 0 0 7 18.5z"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  pin: '<path d="M12 21s-6.5-5.6-6.5-11a6.5 6.5 0 0 1 13 0c0 5.4-6.5 11-6.5 11z"/><circle cx="12" cy="10" r="2.4"/>',
  gem: '<path d="M7 4.5h10l3.5 5L12 20 3.5 9.5z"/><path d="M3.5 9.5h17M12 20l-3-10.5 3-5 3 5z"/>',
  tag: '<path d="M3.5 12.2V4.5a1 1 0 0 1 1-1h7.7l8.3 8.3-8.7 8.7z"/><circle cx="8" cy="8" r="1.5"/>',
  eye: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/>',
  expand: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  shrink: '<path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/>',
  close: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  target: '<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.2"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3"/>',
  copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15.5 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
  locate: '<circle cx="12" cy="12" r="6.5"/><circle cx="12" cy="12" r="2"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3"/>',
  live: '<circle cx="12" cy="12" r="3"/><path d="M7.2 7.2a6.8 6.8 0 0 0 0 9.6M16.8 7.2a6.8 6.8 0 0 1 0 9.6M4.4 4.4a10.7 10.7 0 0 0 0 15.2M19.6 4.4a10.7 10.7 0 0 1 0 15.2"/>',
};

function icon(name, cls = '') {
  return `<svg class="ico ${cls}" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[name] || ''}</svg>`;
}

const CLOUD_PATH = 'M7 18.5h10.5a4 4 0 0 0 .5-7.97A5.5 5.5 0 0 0 7.4 9.8 4.35 4.35 0 0 0 7 18.5z';
const SUN_SVG = '<g class="wi-sun"><circle cx="12" cy="12" r="4.3"/><path d="M12 3.2v2M12 18.8v2M3.2 12h2M18.8 12h2M5.8 5.8l1.4 1.4M16.8 16.8l1.4 1.4M5.8 18.2l1.4-1.4M16.8 7.2l1.4-1.4"/></g>';
const MOON_SVG = '<path class="wi-moon" d="M19.2 14.8A7.6 7.6 0 0 1 9.2 4.8a7.6 7.6 0 1 0 10 10z"/>';

/** 天气图标（原创几何图形）：kind 是 WEATHER_KINDS 之一，night 时晴天画月亮。 */
export function weatherIcon(kind, night = false) {
  const body = night ? MOON_SVG : SUN_SVG;
  const cloud = (dx, dy, s = 1, cls = 'wi-cloud') => `<path class="${cls}" transform="translate(${dx} ${dy}) scale(${s})" d="${CLOUD_PATH}"/>`;
  let inner;
  switch (kind) {
    case 'clear': inner = body; break;
    case 'partly': inner = `<g transform="translate(-2.6 -3) scale(0.82)">${body}</g>${cloud(1.5, 1.5, 0.92)}`; break;
    case 'cloudy': inner = `${cloud(-3.2, -3.4, 0.82, 'wi-cloud wi-back')}${cloud(1, 0.8, 0.95)}`; break;
    case 'fog': inner = `${cloud(0, -4.5)}<path class="wi-fog" d="M4 17.5h16M6.5 21h11"/>`; break;
    case 'drizzle': inner = `${cloud(0, -4.5)}<g class="wi-drop-dot"><circle cx="8.5" cy="18" r="1"/><circle cx="12.5" cy="20.5" r="1"/><circle cx="16" cy="17.8" r="1"/></g>`; break;
    case 'rain': inner = `${cloud(0, -4.5)}<path class="wi-drop" d="M8.6 16.2l-1.3 3.4M12.6 16.2l-1.3 3.4M16.6 16.2l-1.3 3.4"/>`; break;
    case 'heavy_rain': inner = `${cloud(0, -5)}<path class="wi-drop" d="M6.8 15.2l-1.5 4M10.3 15.2l-1.5 4M13.8 15.2l-1.5 4M17.3 15.2l-1.5 4M8.6 20.2l-.8 2M12.1 20.2l-.8 2M15.6 20.2l-.8 2"/>`; break;
    case 'snow': inner = `${cloud(0, -4.5)}<g class="wi-flake"><circle cx="8.5" cy="18" r="1.3"/><circle cx="12.5" cy="20.6" r="1.3"/><circle cx="16.3" cy="17.8" r="1.3"/></g>`; break;
    case 'heavy_snow': inner = `${cloud(0, -5)}<g class="wi-flake"><circle cx="6.8" cy="17" r="1.2"/><circle cx="10.4" cy="19" r="1.2"/><circle cx="14" cy="17" r="1.2"/><circle cx="17.6" cy="19" r="1.2"/><circle cx="8.6" cy="21.6" r="1.1"/><circle cx="15.8" cy="21.6" r="1.1"/><circle cx="12.2" cy="22.4" r="1"/></g>`; break;
    case 'thunder': inner = `${cloud(0, -5, 1, 'wi-cloud wi-dark')}<path class="wi-bolt" d="M12.8 12.6l-3.4 5.2h3l-1.4 4.6 4.6-6.4h-3l1.6-3.4z"/>`; break;
    default: inner = body;
  }
  return `<svg class="wi" viewBox="0 0 24 24" aria-hidden="true" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${inner}</svg>`;
}

// ===================================================================
// 以下只在浏览器里运行
// ===================================================================

async function main() {
  const $ = (id) => document.getElementById(id);
  const root = document.documentElement;
  const params = new URLSearchParams(location.search);
  const debug = (label, err) => {
    try {
      if (typeof window.__townDebug === 'function') window.__townDebug(label, err);
    } catch { /* 报错通道本身出问题时不再抛 */ }
    console.error(`[${label}]`, err);
  };

  const flags = {
    mock: params.get('mock') === '1',
    hud: params.get('hud') !== '0',
  };
  const urlQuality = params.get('quality');
  let quality = urlQuality === 'low' || urlQuality === 'high' ? urlQuality : (storageGet('quality', 'high') === 'low' ? 'low' : 'high');
  // 小牌默认关：场景自己的建筑标签已经写着同样的状态（运行中 %、倒计时、GPU），两份叠在一起反而乱。
  // 点“小牌”还能打开，选择会记住。
  let chipsOn = storageGet('chips', false) === true;
  let demoOn = params.get('demo') === '1';

  // ---------- 状态 ----------
  let town = null;
  let sceneReady = false;
  let lastReal = null; // 最近一次拿到的真实快照（补齐过）
  let lastRealAt = 0; // 拿到它的本机时刻
  let current = null; // 最近一次交给场景和 HUD 的快照（可能叠加了演示数据）
  // 真实数据和演示数据分开比对：各自第一次出现时都不补放特效
  let prevRealForDiff = null;
  let prevDemoForDiff = null;
  let connected = null; // null 还没连过，true / false
  let lastError = null;
  let failStreak = 0; // 连续失败两次才算断开，偶尔一次慢请求不闪“断开”
  let pollTimer = null;
  let demoTimer = null;
  let lastHubTick = Date.now() - 27_000; // 开场 3 秒后来第一次心跳
  let lastDemoRemotePoll = 0;
  let selection = null; // {type: 'building'|'task', id}
  let hoverInfo = null;
  let pointer = { x: 0, y: 0 };
  let chipSpecs = [];
  let phud = NO_PROJECT_HUD; // 项目街区 HUD 和对话亭（hud/index.js），开场时加载
  const demo = createDemo();

  const sky = createSky({ params });
  // 悬浮岛：开合一变，场景要重新让位；日志字幕展开时重新量一遍宽度再滚
  const islands = createIslands({
    params,
    onChange: (id) => {
      if (id === 'ticker') {
        tickerKey = null;
        renderTicker();
      }
      requestAnimationFrame(pushViewInsets);
    },
  });

  // ---------- 场景调用（全部包 try/catch，场景出错不拖垮 HUD） ----------
  function sceneCall(name, ...args) {
    if (!town || typeof town[name] !== 'function') return undefined;
    try {
      return town[name](...args);
    } catch (err) {
      debug(`scene.${name}`, err);
      return undefined;
    }
  }

  async function loadScene() {
    const container = $('town');
    try {
      const mod = await import('./scene.js');
      if (typeof mod.createTown !== 'function') throw new Error('scene.js 没有导出 createTown');
      town = mod.createTown(container, { onPick: handlePick, onHover: handleHover, quality });
      if (!town || typeof town !== 'object') throw new Error('createTown 没有返回小镇对象');
      sceneReady = true;
      document.body.classList.add('has-scene');
      sceneCall('setQuality', quality);
      pushViewInsets();
      pushEnvironment();
      if (current) sceneCall('setData', current);
      phud.sceneReady();
      renderSceneNote();
    } catch (err) {
      town = null;
      sceneReady = false;
      debug('scene', err);
      renderSceneNote(err);
    }
  }

  function renderSceneNote(err) {
    const el = $('scene-note');
    if (!err) {
      el.hidden = true;
      return;
    }
    const msg = String((err && err.message) || err).split('\n')[0].slice(0, 140);
    el.innerHTML = `<b>3D 小镇没加载出来</b><span>${esc(msg)}</span><span class="muted">面板照常更新，刷新页面可以重试。</span>`;
    el.hidden = false;
  }

  // ---------- 拉数据 ----------
  let polling = false;
  async function poll() {
    if (polling) return; // 已经有请求在路上（比如切回页面时），不再叠一个
    polling = true;
    clearTimeout(pollTimer);
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), FETCH_TIMEOUT_MS);
    try {
      const url = flags.mock ? new URL('./dev-mock-state.json', import.meta.url) : '/api/state';
      const res = await fetch(url, { cache: 'no-store', signal: ctrl.signal });
      if (!res.ok) throw new Error(`服务器返回 ${res.status}`);
      const data = await res.json();
      if (!data || typeof data !== 'object') throw new Error('数据格式不对');
      lastReal = normalizeState(data);
      lastRealAt = Date.now();
      connected = true;
      lastError = null;
      failStreak = 0;
      publish();
    } catch (err) {
      failStreak++;
      lastError = err && err.name === 'AbortError' ? '请求超时' : String((err && err.message) || err);
      if (failStreak < 2) return; // finally 里照常排下一次
      connected = false;
      renderBanner();
      renderHubCard();
      renderTickerState();
      if (!current) renderPipeline();
      if (demoOn && !lastReal) publish(); // 连不上也让演示数据转起来
    } finally {
      clearTimeout(timer);
      polling = false;
      clearTimeout(pollTimer); // 任何时候最多只有一个排着的下一次
      pollTimer = setTimeout(poll, POLL_MS);
    }
  }

  /** 合并演示数据 → 比对 → 交给场景和 HUD。 */
  function publish() {
    const snap = demoOn ? demo.snapshot() : null;
    const merged = snap ? mergeDemo(lastReal, snap) : lastReal;
    if (!merged) {
      // 关掉演示时还没拿到过真实数据：清掉合成的东西，不能让演示数据没了标记还留在屏幕上
      if (current && current.demo) sceneCall('setData', normalizeState({}));
      current = null;
      prevDemoForDiff = null;
      renderAll();
      return;
    }
    const emits = [];
    const realChanged = !!lastReal && lastReal !== prevRealForDiff;
    if (realChanged) {
      emits.push(...diffSnapshots(prevRealForDiff, lastReal));
      prevRealForDiff = lastReal;
    }
    if (snap) {
      const demoState = demoOnlyState(snap);
      emits.push(...diffSnapshots(prevDemoForDiff, demoState));
      prevDemoForDiff = demoState;
    } else {
      prevDemoForDiff = null;
    }
    current = merged;
    sceneCall('setData', merged);
    for (const e of emits) sceneCall('emit', e.kind, e.payload);
    try {
      phud.update(merged, { real: lastReal, realChanged }); // 项目街区：比对 portfolio、放一次性特效、画面板
    } catch (err) {
      debug('hud.update', err);
    }
    renderAll();
    for (const e of emits.slice(0, 6)) pushFeed(e);
  }

  // ---------- 顶部动态：每个真实变化（演示时也包括合成的）弹一条，几秒后消失 ----------
  function feedSpec(e) {
    const p = e.payload || {};
    const st = (x) => STATUS_LABELS[x] || x;
    switch (e.kind) {
      case 'event':
        return { tone: 'info', ttl: 6000, text: `新事件 · ${SOURCE_LABELS[p.source] || p.source || ''} → ${p.ruleName || '待分拣'}` };
      case 'task-status': {
        const tone = { done: 'ok', failed: 'bad', running: 'running', pending_approval: 'pending', queued: 'info', unknown: 'unknown' }[p.to] || 'muted';
        const text = p.from ? `#${p.taskId} ${p.rule || ''}：${st(p.from)} → ${st(p.to)}` : `新任务 #${p.taskId} ${p.rule || ''}：${st(p.to)}`;
        return { tone, ttl: p.to === 'failed' || p.to === 'unknown' ? 10000 : 6000, text };
      }
      case 'decision-opened':
        return { tone: 'pending', ttl: 12000, text: `等你拍板 · 卡片 #${p.id} ${p.title || ''}` };
      case 'decision-answered':
        return { tone: p.answer === '同意' ? 'ok' : 'muted', ttl: 6000, text: `卡片 #${p.id} 已回复：${p.answer || ''}` };
      case 'notification':
        return { tone: 'info', ttl: 7000, text: `新通知 · ${p.title || p.file || ''}` };
      default:
        return null;
    }
  }

  function pushFeed(e) {
    const spec = feedSpec(e);
    if (spec) showFeed(spec, !!(e.payload && e.payload.demo));
  }

  /** 顶部动态的一条：{tone, ttl, text}。项目街区的特效也走这里。 */
  function showFeed(spec, isDemo = false) {
    if (!spec || !spec.text) return;
    const box = $('feed');
    const el = document.createElement('div');
    el.className = 'feed-item';
    el.dataset.tone = spec.tone || 'info';
    el.innerHTML = `<i aria-hidden="true"></i><span>${esc(spec.text)}</span>${isDemo ? '<b class="demo-tag">演示</b>' : ''}`;
    box.prepend(el);
    while (box.children.length > 3) box.lastElementChild.remove();
    setTimeout(() => {
      el.classList.add('out');
      setTimeout(() => el.remove(), 450);
    }, spec.ttl || 6000);
  }

  // ---------- 环境（时间、太阳、天气） ----------
  let lastEnvAt = 0;
  let lastWeatherKind = null;
  function pushEnvironment() {
    const env = sky.environment();
    lastEnvAt = performance.now();
    applyTone(env);
    applySkyBackdrop(env);
    sceneCall('setEnvironment', env);
    if (env.weather === 'thunder' && lastWeatherKind !== null && lastWeatherKind !== 'thunder') sceneCall('emit', 'lightning', { strength: 1 });
    lastWeatherKind = env.weather;
    return env;
  }

  function applyTone(env) {
    const dim = { thunder: 0.55, heavy_rain: 0.7, rain: 0.8, heavy_snow: 0.85, cloudy: 0.85, fog: 0.85, drizzle: 0.85 }[env.weather] ?? 1;
    const b = env.daylight * dim;
    const tone = root.dataset.tone === 'day' ? (b < 0.38 ? 'night' : 'day') : (b > 0.48 ? 'day' : 'night');
    if (root.dataset.tone !== tone) root.dataset.tone = tone;
  }

  // 场景没加载出来时，页面背景也跟着天色走
  const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
  function applySkyBackdrop(env) {
    const night = [[11, 17, 36], [27, 35, 62]];
    const dusk = [[52, 66, 110], [226, 150, 104]];
    const day = [[122, 178, 226], [240, 228, 202]];
    const d = env.daylight;
    let top;
    let bottom;
    if (d < 0.35) {
      top = mix(night[0], dusk[0], d / 0.35);
      bottom = mix(night[1], dusk[1], d / 0.35);
    } else {
      top = mix(dusk[0], day[0], (d - 0.35) / 0.65);
      bottom = mix(dusk[1], day[1], (d - 0.35) / 0.65);
    }
    const gray = { thunder: 0.6, heavy_rain: 0.5, rain: 0.4, heavy_snow: 0.45, snow: 0.3, cloudy: 0.35, fog: 0.45, drizzle: 0.3, partly: 0.1 }[env.weather] ?? 0;
    const g = gray * clamp(env.intensity + 0.3);
    const toGray = (c) => mix(c, [Math.round((c[0] + c[1] + c[2]) / 3), Math.round((c[0] + c[1] + c[2]) / 3), Math.round((c[0] + c[1] + c[2]) / 3)], g);
    root.style.setProperty('--sky-top', `rgb(${toGray(top).join(',')})`);
    root.style.setProperty('--sky-bottom', `rgb(${toGray(bottom).join(',')})`);
  }

  // ---------- 点选和悬停 ----------
  function handlePick(info) {
    if (!info || info.id == null) {
      closeInspector();
      return;
    }
    if (phud.handlePick(info)) return; // 对话亭、自动化清单、工位 / 待拍板 / 显卡 / 截止
    openInspector({ type: info.type === 'task' ? 'task' : 'building', id: info.type === 'task' ? normalizeTaskId(info.id) : String(info.id) });
  }

  function normalizeTaskId(id) {
    const n = Number(id);
    return Number.isFinite(n) ? n : id;
  }

  function handleHover(info) {
    const known = ['task', 'building', 'station', 'decision', 'gpu', 'deadline'];
    hoverInfo = info && info.id != null ? { type: known.includes(info.type) ? info.type : 'building', id: info.type === 'task' ? normalizeTaskId(info.id) : String(info.id) } : null;
    renderTooltip();
  }

  window.addEventListener('pointermove', (e) => {
    pointer = { x: e.clientX, y: e.clientY };
    if (hoverInfo) positionTooltip();
  }, { passive: true });

  function focusBuilding(id) {
    if (id) sceneCall('focus', id);
  }

  // ---------- 给 HUD 让位：告诉场景哪几边被面板挡住，场景把画面中心挪到空地上 ----------
  function viewInsets() {
    const none = { left: 0, right: 0, top: 0, bottom: 0 };
    if (!flags.hud || document.body.classList.contains('hud-hidden')) return none;
    const box = (id) => {
      const el = $(id);
      if (!el || el.hidden) return null;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 ? r : null;
    };
    const ctl = box('controls');
    const ticker = box('ticker');
    const hub = box('card-hub');
    const pulse = box('pulse'); // 顶部中间的灵动岛
    const tracksEl = $('tracks');
    // 左右两摞的岛（收成胶囊的也算，只是窄得多）、顶部中间的截止条。轨道岛飞到中间当大盘时不算左边的
    const ids = ['card-time', 'pipeline', 'card-hub', 'tracks', ...phud.panelIds].filter((id) => !(id === 'tracks' && tracksEl && tracksEl.dataset.mode === 'board'));
    const boxes = [...new Set(ids)].map(box).filter(Boolean);
    if (window.innerWidth <= 720) {
      // 窄屏：上面是胶囊、一排收起的岛、展开的那一座，下面是控制条
      const top = Math.max(pulse ? pulse.bottom : 0, ...boxes.filter((r) => r.top < window.innerHeight / 2).map((r) => r.bottom));
      return { ...none, top, bottom: ctl ? Math.max(0, window.innerHeight - ctl.top) : 0 };
    }
    // 宽屏：左边一摞（时间、轨道、项目、流水线）整列让开；右上角的中台只占一角，画面往下挪一点；
    // 顶部中间的胶囊和截止条也算进“上边”。avoid 告诉场景中台和底部控制条在哪：
    // 场景会让东边海上的 GPU 岛和它的标签露在卡片下面
    const mid = window.innerWidth / 2;
    const left = Math.max(0, ...boxes.filter((r) => r.right < mid).map((r) => r.right));
    const topMid = Math.max(pulse ? pulse.bottom : 0, ...boxes.filter((r) => r.left < mid && r.right > mid && r.bottom < window.innerHeight / 3).map((r) => r.bottom));
    const floor = Math.min(ctl ? ctl.top : window.innerHeight, ticker ? ticker.top : window.innerHeight);
    const chat = box('chat'); // 对话亭开着时，画面中心挪到它左边的空地上
    return {
      ...none, left, top: Math.max(hub ? hub.bottom / 2 : 0, topMid / 2),
      right: chat ? Math.max(0, window.innerWidth - chat.left) : 0,
      avoid: hub && !chat ? { left: hub.left, bottom: hub.bottom, floor } : null,
    };
  }

  let lastInsetsKey = '';
  function pushViewInsets() {
    if (!sceneReady) return;
    const v = viewInsets();
    const a = v.avoid || {};
    const key = [v.left, v.right, v.top, v.bottom, a.left, a.bottom, a.floor].map((x) => Math.round(x ?? -1)).join(',');
    if (key === lastInsetsKey) return;
    lastInsetsKey = key;
    sceneCall('setViewInsets', v);
  }

  // ---------- HUD：总入口 ----------
  function renderAll() {
    renderHubCard();
    renderPipeline();
    renderTicker();
    renderInspector();
    renderBanner();
    computeChips();
    renderDemoBadge();
    if (hoverInfo) renderTooltip();
  }

  // ---------- 左上：时间天气 ----------
  function renderTimeCard() {
    const info = sky.info();
    const w = info.wall;
    const colon = '<span class="colon">:</span>';
    $('clock').innerHTML = `${pad2(w.hour)}${colon}${pad2(w.minute)}<span class="clock-sec">${pad2(w.second)}</span>`;
    $('date').textContent = `${w.month}月${w.day}日 ${WEEKDAYS[w.weekday]}`;
    const mt = $('machine-time');
    if (!info.sameZoneAsMachine) {
      mt.hidden = false;
      mt.textContent = `本机 ${pad2(info.machine.hour)}:${pad2(info.machine.minute)}`;
    } else {
      mt.hidden = true;
    }
    const tag = $('time-tag');
    const mode = info.time.mode;
    tag.textContent = mode === 'custom' ? '自选时刻' : mode === 'fast' ? `加速 ${info.time.speed}×` : '实时';
    tag.dataset.on = mode === 'live' ? '0' : '1';

    const wx = info.weather;
    const night = info.daylight < 0.25;
    $('wx-icon').innerHTML = weatherIcon(wx.weather, night);
    $('temp').textContent = wx.temperature == null ? '--°' : `${Math.round(wx.temperature)}°`;
    let label;
    if (wx.manual) label = WEATHER_LABELS[wx.weather];
    else if (info.live) label = info.live.label || WEATHER_LABELS[info.live.weather];
    else label = info.weatherError ? '天气暂时取不到' : '天气加载中';
    $('wx-label').textContent = label;
    $('wx-city').textContent = info.location.name;
    const wxTag = $('wx-tag');
    wxTag.textContent = wx.manual ? '手动' : '实时';
    wxTag.dataset.on = wx.manual ? '1' : '0';

    const bits = [];
    const st = info.sunTimes;
    if (st.polar === 'night') bits.push('极夜');
    else if (st.polar === 'day') bits.push('极昼');
    else {
      if (st.sunrise) bits.push(`日出 ${pad2(st.sunrise.hour)}:${pad2(st.sunrise.minute)}`);
      if (st.sunset) bits.push(`日落 ${pad2(st.sunset.hour)}:${pad2(st.sunset.minute)}`);
    }
    bits.push(info.moon.name);
    if (wx.wind && toNumber(wx.wind.speed) != null && (info.live || wx.manual)) bits.push(`${windName(wx.wind.dir)} ${Math.round(wx.wind.speed)} m/s`);
    bits.push(`${SEASON_LABELS[info.season]}天`);
    $('sky-row').innerHTML = bits.map((b) => `<span>${esc(b)}</span>`).join('<i aria-hidden="true"> · </i>');

    islands.summary('card-time', `${weatherIcon(wx.weather, night)}<b>${pad2(w.hour)}:${pad2(w.minute)}</b><span>${wx.temperature == null ? '' : `${Math.round(wx.temperature)}° `}${esc(label)}</span>`);

    const note = $('wx-note');
    if (info.weatherError && !wx.manual) {
      note.hidden = false;
      note.textContent = info.live ? `天气暂时取不到，显示的是 ${fmtAgo(info.live.fetchedAt)} 的天气` : '天气暂时取不到';
    } else if (info.weatherError && wx.manual) {
      note.hidden = false;
      note.textContent = '实时天气暂时取不到（现在是手动天气）';
    } else {
      note.hidden = true;
    }
  }

  // ---------- 右上：中台状态和花费 ----------
  function renderHubCard() {
    const lamp = $('hub-lamp');
    const label = $('hub-label');
    const sub = $('hub-sub');
    const s = current;
    let state = 'unknown';
    let text = '连接中…';
    const subBits = [];
    if (connected === false && !s) {
      state = 'unknown';
      text = '连不上小镇服务器';
      subBits.push(lastError ? esc(lastError) : '正在重连');
    } else if (s) {
      const alive = s.hub.alive;
      if (alive === true) {
        state = 'on';
        text = '中台运转中';
        subBits.push(`PID ${esc(s.hub.pid ?? '—')} · 每 ${esc(s.hub.tick_seconds)} 秒巡检`);
      } else if (alive === false) {
        state = 'off';
        text = '中台停了';
        subBits.push('launchd 里没有它的进程');
      } else {
        state = 'unknown';
        text = '中台状态不确定';
        subBits.push('拿不到 launchd 状态');
      }
      if (s.stale) subBits.push('<span class="warn-text">数据库忙，显示的是上一次的数据</span>');
      if (connected === false) subBits.push('<span class="warn-text">和服务器断开</span>');
    }
    lamp.dataset.state = state;
    label.textContent = text;
    $('card-hub').dataset.state = state;
    sub.innerHTML = subBits.join('<br>');

    // 花费小表：24 小时花费 / 每日提醒线
    const costs = s ? s.costs : null;
    const day = costs ? costs.day.usd : 0;
    const limit = toNumber(costs?.alerts?.daily_usd);
    const ratio = limit ? clamp(day / limit) : 0;
    const fill = $('gauge-fill');
    fill.style.strokeDasharray = `${(ratio * 100).toFixed(1)} 100`;
    fill.style.opacity = ratio > 0 ? '1' : '0';
    const severity = ratio >= 1 ? 'bad' : ratio >= 0.7 ? 'warn' : 'ok';
    $('cost-gauge').dataset.level = severity;
    $('gauge-needle').style.transform = `rotate(${(-90 + 180 * ratio).toFixed(1)}deg)`;
    $('cost-value').textContent = s ? fmtUsd(day) : '—';
    const over = limit && day >= limit;
    $('cost-sub').textContent = limit ? (over ? `24 小时 · 超过提醒线 ${fmtUsd(limit)}` : `24 小时 · 提醒线 ${fmtUsd(limit)}`) : '24 小时花费';
    $('cost-sub').classList.toggle('warn-text', !!over);
    const meta = [];
    if (costs) {
      const wk = toNumber(costs.alerts?.weekly_usd);
      meta.push(`7 天 ${fmtUsd(costs.week.usd)}${wk ? ` / ${fmtUsd(wk)}` : ''}`);
      meta.push(`30 天 ${fmtUsd(costs.month.usd)}`);
      if (s.demo) meta.push('含演示');
    }
    renderRemoteRow(s);
    const age = lastRealAt ? `<span data-ago="${lastRealAt}">${fmtAgo(lastRealAt)}</span>更新` : '';
    $('hub-meta').innerHTML = `${esc(meta.join(' · '))}${meta.length && age ? '<br>' : ''}${flags.mock ? '<span class="mock-tag">开发用假数据</span> ' : ''}${age}`;
    // 收成胶囊时：灯、一句话、24 小时花费
    islands.summary('card-hub', `<span class="lamp" data-state="${state}" aria-hidden="true"></span><b>${esc(text)}</b>${s ? `<span class="${over ? 'warn-text' : ''}">${esc(fmtUsd(day))}</span>` : ''}`);
  }

  /** 中台卡片里的远程 GPU 一行：GPU 利用率 + 显存小条（按归属分色）。 */
  function renderRemoteRow(s) {
    const row = $('remote-row');
    const r = s && s.remote;
    if (!r || r.enabled === false) {
      row.hidden = true;
      return;
    }
    row.hidden = false;
    const nameEl = row.querySelector('.remote-name');
    if (nameEl) nameEl.textContent = r.host || 'GPU';
    const text = $('remote-text');
    const mini = $('remote-mini');
    if (!r.ok) {
      row.dataset.state = 'bad';
      text.textContent = r.checked_at || r.error ? '连不上' : '还没查过';
      mini.innerHTML = '';
      return;
    }
    row.dataset.state = 'ok';
    const g = obj(r.gpu);
    const b = remoteBreakdown(r);
    text.innerHTML = `GPU ${esc(g.util ?? '—')}%<span class="remote-mem"> · ${esc(fmtGB(b.used).replace(' GB', ''))}/${esc(fmtGB(b.total))}</span>`;
    if (b.total) {
      const seg = (k, v) => (v > 0 ? `<i class="seg seg-${k}" style="flex-grow:${v}"></i>` : '');
      mini.innerHTML = `${seg('neighbor', b.sums.neighbor)}${seg('town', b.sums.town)}${seg('other', b.sums.other)}${b.free ? `<i class="seg seg-free" style="flex-grow:${b.free}"></i>` : ''}`;
    } else {
      mini.innerHTML = '';
    }
  }

  function pulseHeart() {
    const card = $('card-hub');
    card.classList.remove('beat-now');
    void card.offsetWidth; // 重启动画
    card.classList.add('beat-now');
  }

  // ---------- 左侧：流水线 ----------
  function rowTask(t, extra = '') {
    const focus = ruleBuildingId(t.rule);
    return `<li class="row" data-task="${esc(t.id)}" data-focus="${esc(focus)}" tabindex="0">
      <div class="row-main">${taskChip(t)}<span class="row-id">#${esc(t.id)}</span><span class="row-name">${esc(t.rule)}</span>${t.demo ? '<span class="demo-tag">演示</span>' : ''}${extra}</div>
    </li>`;
  }

  function statusChip(status) {
    return `<span class="st st-${esc(status)}">${esc(STATUS_LABELS[status] || status)}</span>`;
  }

  // 失败或结果不确定、后来用 hub.py resolve 补记过的任务：状态不变，换成"已收尾"的颜色，悬停看说明
  function isResolved(t) {
    return (t.status === 'failed' || t.status === 'unknown') && !!t.resolved_at;
  }

  function taskChip(t) {
    if (!isResolved(t)) return statusChip(t.status);
    return `<span class="st st-resolved" title="${esc(`${STATUS_LABELS[t.status]}，已收尾：${t.resolved_note || ''}`)}">已收尾</span>`;
  }

  function progressBar(t) {
    const total = (toNumber(t.timeout_min) || 0) * 60;
    const el = liveElapsed(t, lastRealAt);
    const frac = total && el != null ? clamp(el / total) : 0;
    const level = frac >= 0.95 ? 'bad' : frac >= 0.8 ? 'warn' : 'ok';
    return `<div class="bar" data-level="${level}" data-progress-task="${esc(t.id)}"><i style="width:${(frac * 100).toFixed(2)}%"></i></div>`;
  }

  function elapsedText(t) {
    const el = liveElapsed(t, lastRealAt);
    const total = toNumber(t.timeout_min);
    return `已跑 ${fmtDuration(el)}${total ? ` / 上限 ${fmtDuration(total * 60)}` : ''}`;
  }

  function decideBlock(d) {
    // 演示卡片不给命令：编号是编的（从 901 起），真卡片以后也可能用到同一个编号，复制去运行会误批真任务
    if (d.demo) return '<div class="cmd-alt">演示卡片，不用回复，也没有对应的命令。</div>';
    const yes = `python3 hub/hub.py decide ${d.id} 同意`;
    const no = `python3 hub/hub.py decide ${d.id} 拒绝`;
    return `<div class="cmd">
        <code>${esc(yes)}</code>
        <button type="button" class="copy-btn" data-copy="${esc(yes)}" title="复制命令">${icon('copy')}<span>复制</span></button>
      </div>
      <div class="cmd-alt">在终端里运行。不同意：<button type="button" class="link-btn" data-copy="${esc(no)}">复制“拒绝”命令</button></div>`;
  }

  let lastCounts = null;
  function renderPipeline() {
    const s = current;
    const body = $('pipeline-body');
    const counts = $('pipeline-counts');
    if (!s) {
      body.innerHTML = `<p class="empty">${connected === false ? '连不上小镇服务器，等它回来…' : '正在读取中台状态…'}</p>`;
      counts.textContent = '';
      return;
    }
    const running = s.tasks.filter((t) => t.status === 'running').sort(byRecent);
    const queued = s.tasks.filter((t) => t.status === 'queued').sort((a, b) => (a.id > b.id ? 1 : -1));
    const waiting = s.tasks.filter((t) => t.status === 'pending_approval');
    const open = s.decisions.open;
    const finished = s.tasks.filter((t) => FINISHED_STATES.has(t.status)).sort(byRecent).slice(0, 6);
    const nowCounts = [running.length, open.length, queued.length];
    const bump = (i) => (lastCounts && lastCounts[i] !== nowCounts[i] ? ' bump' : '');
    counts.innerHTML = `<span class="pc pc-run${bump(0)}">运行 <b>${running.length}</b></span><span class="pc pc-wait${bump(1)}" data-hot="${open.length ? 1 : 0}">等你 <b>${open.length}</b></span><span class="pc${bump(2)}">排队 <b>${queued.length}</b></span>`;
    lastCounts = nowCounts;

    const parts = [];
    // 运行中 + 排队
    parts.push(`<section class="sec"><h3 class="sec-title">运行中<span class="count">${running.length}</span></h3>`);
    if (!running.length && !queued.length) parts.push('<p class="empty">现在没有任务在跑</p>');
    parts.push('<ul class="rows">');
    for (const t of running) {
      parts.push(`<li class="row run-row" data-task="${esc(t.id)}" data-focus="${esc(ruleBuildingId(t.rule))}" tabindex="0">
        <div class="row-main">${statusChip('running')}<span class="row-id">#${esc(t.id)}</span><span class="row-name">${esc(t.rule)}</span>${t.demo ? '<span class="demo-tag">演示</span>' : ''}</div>
        ${progressBar(t)}
        <div class="row-sub" data-elapsed-task="${esc(t.id)}">${esc(elapsedText(t))}</div>
      </li>`);
    }
    for (const t of queued.slice(0, 4)) parts.push(rowTask(t, `<span class="row-meta">${esc(fmtWhen(parseLocalIso(t.created_at)))}</span>`));
    if (queued.length > 4) parts.push(`<li class="more">还有 ${queued.length - 4} 个在排队</li>`);
    parts.push('</ul></section>');

    // 等你拍板
    parts.push(`<section class="sec sec-decide" data-hot="${open.length ? 1 : 0}"><h3 class="sec-title">等你拍板<span class="count">${open.length}</span></h3>`);
    if (!open.length) {
      parts.push(`<p class="empty">没有等你拍板的卡片${waiting.length ? `（${waiting.length} 个任务等批准）` : ''}</p>`);
    } else {
      parts.push('<ul class="rows">');
      for (const d of open.slice(0, 4)) {
        parts.push(`<li class="row decide-row" data-building="mayor" data-focus="mayor">
          <div class="row-main">${statusChip('pending_approval')}<span class="row-id">卡片 #${esc(d.id)}</span>${d.demo ? '<span class="demo-tag">演示</span>' : ''}<span class="row-meta">${esc(fmtWhen(parseLocalIso(d.created_at)))}</span></div>
          <div class="row-title">${esc(d.title)}</div>
          ${decideBlock(d)}
        </li>`);
      }
      if (open.length > 4) parts.push(`<li class="more">还有 ${open.length - 4} 张卡片，点“你的办公室”看全部</li>`);
      parts.push('</ul>');
    }
    parts.push('</section>');

    // 定时任务
    const schedules = s.schedules.map((x) => ({ ...x, nextMs: scheduleNextMs(x, lastRealAt), lastMs: parseLocalIso(x.last_slot) }))
      .sort((a, b) => (a.nextMs ?? Infinity) - (b.nextMs ?? Infinity));
    parts.push(`<section class="sec"><h3 class="sec-title">定时任务<span class="count">${schedules.length}</span></h3>`);
    if (!schedules.length) parts.push('<p class="empty">没有定时任务</p>');
    parts.push('<ul class="rows">');
    for (const x of schedules) {
      const period = x.nextMs != null && x.lastMs != null ? x.nextMs - x.lastMs : null;
      const frac = period ? clamp((Date.now() - x.lastMs) / period) : 0;
      const when = x.weekday ? `每${WEEKDAYS[x.weekday % 7]} ${x.at}` : `每天 ${x.at}`;
      parts.push(`<li class="row sched-row" data-building="clock-tower" data-focus="clock-tower" tabindex="0">
        <div class="row-main"><span class="row-name">${esc(x.name)}</span><span class="row-meta">${esc(when)}</span></div>
        <div class="sched-line"><span class="countdown" data-countdown="${x.nextMs ?? ''}">${esc(fmtCountdown(x.nextMs == null ? null : (x.nextMs - Date.now()) / 1000))}</span><span class="row-meta">${esc(fmtWhen(x.nextMs))}</span></div>
        <div class="bar thin" data-sched-from="${x.lastMs ?? ''}" data-sched-to="${x.nextMs ?? ''}"><i style="width:${(frac * 100).toFixed(2)}%"></i></div>
      </li>`);
    }
    parts.push('</ul></section>');

    // 最近完成/失败/跳过
    parts.push(`<section class="sec"><h3 class="sec-title">最近结束<span class="count">${finished.length}</span></h3>`);
    if (!finished.length) parts.push('<p class="empty">还没有结束的任务</p>');
    parts.push('<ul class="rows">');
    for (const t of finished) {
      const cost = toNumber(t.cost_usd) != null ? ` · ${fmtUsd(t.cost_usd)}` : '';
      parts.push(`<li class="row recent-row" data-task="${esc(t.id)}" data-focus="${esc(t.status === 'skipped' || t.status === 'rejected' ? 'skip-chute' : 'reports')}" tabindex="0">
        <div class="row-main">${statusChip(t.status)}<span class="row-id">#${esc(t.id)}</span><span class="row-name">${esc(t.rule)}</span>${t.demo ? '<span class="demo-tag">演示</span>' : ''}<span class="row-meta">${esc(fmtWhen(taskTime(t)))}${esc(cost)}</span></div>
        ${t.summary ? `<div class="row-sub" title="${esc(t.summary)}">${esc(String(t.summary).split('\n')[0])}</div>` : ''}
      </li>`);
    }
    parts.push('</ul></section>');

    // 底部一行概况
    const approvedBriefs = s.research.briefs.filter((b) => b.status === '已批准').length;
    parts.push(`<footer class="sec-foot">盯着 ${s.watches.length} 个批准文件 · 简报 ${s.research.briefs.length} 份${approvedBriefs ? `（已批准 ${approvedBriefs}）` : ''} · 实验 ${s.experiments.length} 个 · Lean 陈述 ${s.lean.approved_statements.length} 条</footer>`);
    setHtmlKeepScroll(body, parts.join(''));
  }

  /** 换内容但保留滚动位置；内容没变就不动（免得打断选中文字）。 */
  function setHtmlKeepScroll(el, html) {
    if (el._html === html) return;
    const top = el.scrollTop;
    el.innerHTML = html;
    el._html = html;
    el.scrollTop = top;
  }

  // ---------- 底部：日志字幕 ----------
  let tickerKey = null;
  let tickerNewest = null;
  /** 字幕前面的小灯：中台活着且连得上是绿的，否则灰。 */
  function renderTickerState() {
    $('ticker').dataset.state = connected !== false && current && current.hub.alive === true ? 'on' : 'off';
  }

  function renderTicker() {
    renderTickerState();
    const lines = current ? current.hub.log_tail.slice(-10) : [];
    const key = lines.map((l) => `${l.time}|${l.text}`).join('\n');
    if (key === tickerKey) return;
    tickerKey = key;
    const reel = $('ticker-reel');
    if (!lines.length) {
      reel.innerHTML = '<span class="tick-item muted">中台日志还是空的</span>';
      reel.style.animation = 'none';
      islands.summary('ticker', '');
      return;
    }
    const newest = lines[lines.length - 1];
    { // 收成胶囊时：最新的一条
      const ms = parseLocalIso(newest.time);
      const at = ms == null ? '' : `${pad2(new Date(ms).getHours())}:${pad2(new Date(ms).getMinutes())}`;
      islands.summary('ticker', `<b>${esc(at)}</b><span class="isl-clip${newest.demo ? ' is-demo' : ''}">${esc(localizeLogText(newest.text))}</span>`);
    }
    const newestKey = `${newest.time}|${newest.text}`;
    const fresh = tickerNewest !== null && tickerNewest !== newestKey;
    tickerNewest = newestKey;
    const items = lines.slice().reverse().map((l, i) => {
      const ms = parseLocalIso(l.time);
      const t = ms == null ? '' : `${pad2(new Date(ms).getHours())}:${pad2(new Date(ms).getMinutes())}`;
      return `<span class="tick-item${l.demo ? ' is-demo' : ''}${i === 0 && fresh ? ' is-new' : ''}"><b>${esc(t)}</b>${esc(localizeLogText(l.text))}</span>`;
    }).join('<span class="tick-sep" aria-hidden="true">◆</span>');
    reel.innerHTML = `<span class="tick-run">${items}</span><span class="tick-run" aria-hidden="true">${items}</span>`;
    requestAnimationFrame(() => {
      const run = reel.querySelector('.tick-run');
      const w = run ? run.getBoundingClientRect().width : 0;
      reel.style.animation = 'none';
      void reel.offsetWidth;
      reel.style.animation = w ? `ticker ${Math.max(18, w / 45).toFixed(1)}s linear infinite` : 'none';
    });
  }

  // ---------- 右侧：检查器 ----------
  function openInspector(sel) {
    selection = sel;
    $('inspector').hidden = false;
    document.body.classList.add('inspecting');
    renderInspector();
  }

  function closeInspector() {
    selection = null;
    $('inspector').hidden = true;
    document.body.classList.remove('inspecting');
  }

  function renderInspector() {
    if (!selection) return;
    const s = current ? current : normalizeState({});
    let view;
    try {
      view = phud.inspectorView(s, selection) || (selection.type === 'task' ? taskView(s, selection.id) : buildingView(s, selection.id));
    } catch (err) {
      debug('inspector', err);
      view = { kind: '详情', title: '出错了', body: `<p class="empty">${esc(err.message)}</p>` };
    }
    $('insp-kind').textContent = view.kind;
    $('insp-title').textContent = view.title;
    setHtmlKeepScroll($('insp-body'), view.body);
    const f = $('insp-focus');
    f.dataset.focus = view.focus || '';
    f.hidden = !view.focus || !sceneReady;
  }

  function kv(rows) {
    return `<dl class="kv">${rows.filter(Boolean).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;
  }

  function taskList(tasks, empty = '没有') {
    if (!tasks.length) return `<p class="empty">${esc(empty)}</p>`;
    return `<ul class="rows compact">${tasks.map((t) => {
      const dur = t.status === 'running' ? `已跑 ${fmtDuration(liveElapsed(t, lastRealAt))}` : (liveElapsed(t, lastRealAt) != null && t.started_at ? `用时 ${fmtDuration(liveElapsed(t, lastRealAt))}` : '');
      const bits = [fmtWhen(taskTime(t)), dur, toNumber(t.cost_usd) != null ? fmtUsd(t.cost_usd) : ''].filter(Boolean).join(' · ');
      return `<li class="row" data-task="${esc(t.id)}" tabindex="0">
        <div class="row-main">${taskChip(t)}<span class="row-id">#${esc(t.id)}</span><span class="row-name">${esc(t.rule)}</span>${t.demo ? '<span class="demo-tag">演示</span>' : ''}</div>
        <div class="row-sub">${esc(bits)}${isResolved(t) ? ` · 已收尾：${esc(t.resolved_note || '')}` : ''}${t.summary ? ` · ${isResolved(t) ? '原因：' : ''}${esc(String(t.summary).split('\n')[0])}` : ''}</div>
      </li>`;
    }).join('')}</ul>`;
  }

  function triggerText(s, rule) {
    const src = rule.trigger?.source;
    const types = arr(rule.trigger?.types);
    if (src === 'schedule') {
      const sch = rule.schedule || s.schedules.find((x) => x.rule === rule.name || types.includes(x.event_type));
      if (sch) {
        const when = sch.weekday ? `每${WEEKDAYS[sch.weekday % 7]} ${sch.at}` : `每天 ${sch.at}`;
        const next = scheduleNextMs(sch, lastRealAt);
        return `定时 · ${esc(when)}<br><span class="muted">下次 ${esc(fmtWhen(next))}，还有 <span data-countdown="${next ?? ''}">${esc(fmtCountdown(next == null ? null : (next - Date.now()) / 1000))}</span></span>`;
      }
      return `定时 · ${esc(types.join('、'))}`;
    }
    const watch = rule.watch || s.watches.find((w) => w.rule === rule.name);
    const label = SOURCE_LABELS[src] || `${src || '—'} / ${types.join('、')}`;
    return `${esc(label)}后${watch ? `<br><span class="muted">盯着 ${esc(watch.file)}（已批准 ${arr(watch.entries).length} 条）</span>` : ''}`;
  }

  function ruleView(s, name) {
    const rule = s.rules.find((r) => r.name === name);
    const id = ruleBuildingId(name);
    if (!rule) return { kind: '规则工厂', title: name, focus: id, body: '<p class="empty">这条规则已经不在 rules.json 里了</p>' };
    const tasks = s.tasks.filter((t) => t.rule === name).sort(byRecent);
    const running = tasks.filter((t) => t.status === 'running');
    const stats = { ...EMPTY_STATS, ...obj(rule.stats) };
    const model = rule.kind === 'checks' ? '不用模型，只跑检查脚本'
      : [rule.model || '默认模型', rule.effort ? `推理 ${rule.effort}` : '', rule.ultracode ? 'ultracode' : ''].filter(Boolean).join(' · ');
    const status = running.length
      ? `<div class="hero-status is-running">${statusChip('running')}<span>${esc(elapsedText(running[0]))}</span></div>${progressBar(running[0])}`
      : tasks.length ? `<div class="hero-status">上一次：${statusChip(tasks[0].status)}<span class="muted">${esc(fmtWhen(taskTime(tasks[0])))}</span></div>`
        : '<div class="hero-status muted">还没有跑过</div>';
    const body = `${status}
      ${kv([
        ['触发', triggerText(s, rule)],
        ['模型', esc(model)],
        rule.skill ? ['技能', `<code>${esc(rule.skill)}</code>`] : null,
        ['审批', esc(APPROVAL_LABELS[rule.approval] || rule.approval || '—')],
        ['通知', esc(NOTIFY_LABELS[rule.notify] || rule.notify || '—')],
        ['时间上限', esc(rule.timeout_min ? `${rule.timeout_min} 分钟` : '—')],
        ['花费上限', esc(toNumber(rule.budget_usd) == null ? '不设上限' : fmtUsd(rule.budget_usd))],
        ['权限', esc(rule.access ? `${ACCESS_LABELS[rule.access] || rule.access}（${rule.access}）` : '只运行检查脚本')],
        rule.requires ? ['前提', `要有 <code>${esc(rule.requires)}</code>`] : null,
      ])}
      <div class="stat-strip">
        <span><b>${esc(stats.total)}</b>总数</span><span><b>${esc(stats.done)}</b>完成</span><span><b>${esc(stats.failed)}</b>失败</span>
        ${toNumber(stats.unknown) ? `<span><b>${esc(stats.unknown)}</b>结果不确定</span>` : ''}
        <span><b>${esc((stats.skipped || 0) + (stats.rejected || 0))}</b>跳过</span><span><b>${esc(fmtUsd(stats.cost_usd || 0))}</b>花费</span>
      </div>
      ${watchButton(s, tasks[0])}
      <h4>最近 5 次任务</h4>
      ${taskList(tasks.slice(0, 5), '还没有任务')}`;
    return { kind: `${BUILDING_TYPES[rule.building] || '规则工厂'} · 规则工厂`, title: name, focus: id, body };
  }

  /** 模型任务的对话口：在对话亭里看 Claude 在做什么（只能看）。检查脚本的任务没有这个。 */
  function watchButton(s, t) {
    if (!t || t.demo || !t.started_at || !s.rules.some((r) => r.name === t.rule && r.kind === 'claude')) return '';
    return `<p class="insp-actions"><button type="button" class="btn" data-hub-open="${esc(t.id)}">${t.status === 'running' ? '看 Claude 在做什么' : `看 #${esc(t.id)} 这次 Claude 做了什么`}</button></p>`;
  }

  function taskView(s, id) {
    const t = s.tasks.find((x) => String(x.id) === String(id));
    if (!t) return { kind: '任务', title: `#${id}`, body: '<p class="empty">这个任务已经不在快照里了</p>' };
    const ev = s.events.find((e) => e.id === t.event_id);
    const card = [...s.decisions.open].find((d) => d.task_id === t.id);
    const answered = s.decisions.recent.find((d) => d.task_id === t.id);
    const el = liveElapsed(t, lastRealAt);
    const isRunning = t.status === 'running';
    const body = `<div class="hero-status${isRunning ? ' is-running' : ''}">${statusChip(t.status)}${t.demo ? '<span class="demo-tag">演示</span>' : ''}<span>${esc(isRunning ? elapsedText(t) : (el != null && t.started_at ? `用时 ${fmtDuration(el)}` : ''))}</span></div>
      ${isRunning ? progressBar(t) : ''}
      ${watchButton(s, t)}
      ${card ? `<h4>等你拍板</h4>${decideBlock(card)}` : ''}
      ${kv([
        ['规则', `<button type="button" class="link-btn" data-building="${esc(ruleBuildingId(t.rule))}">${esc(t.rule)}</button>`],
        ev ? ['触发事件', `#${esc(ev.id)} ${esc(SOURCE_LABELS[ev.source] || ev.source)} · <code>${esc(ev.type)}</code><br><span class="muted">${esc(ev.subject || '')}</span>`] : null,
        ['创建', esc(fmtWhen(parseLocalIso(t.created_at)))],
        ['开始', esc(t.started_at ? fmtWhen(parseLocalIso(t.started_at)) : '—')],
        ['结束', esc(t.ended_at ? fmtWhen(parseLocalIso(t.ended_at)) : '—')],
        ['时间上限', esc(t.timeout_min ? `${t.timeout_min} 分钟` : '—')],
        ['花费', esc(toNumber(t.cost_usd) == null ? (isRunning ? '跑完才知道' : t.status === 'unknown' ? '不知道（中台没拿到结果）' : '—') : fmtUsd(t.cost_usd))],
        answered ? ['你的回复', `${esc(answered.answer)} <span class="muted">${esc(fmtWhen(parseLocalIso(answered.answered_at)))}</span>`] : null,
      ])}
      <h4>摘要</h4>
      <p class="summary">${t.summary ? esc(t.summary) : (isRunning ? '还在跑，跑完会写摘要。' : '没有摘要。')}</p>`;
    return { kind: '任务', title: `#${t.id} ${t.rule}`, focus: ruleBuildingId(t.rule), body };
  }

  function remoteView(s) {
    const r = s.remote;
    if (!r) return '<p class="empty">远程轮询没打开（config.json 里 remote.enabled 是 false）</p>';
    if (r.enabled === false) return '<p class="empty">远程轮询没打开</p>';
    const checked = parseLocalIso(r.checked_at);
    const status = r.ok
      ? `<div class="hero-status"><span class="st st-done">连得上</span><span class="muted">${checked ? `<span data-ago="${checked}">${esc(fmtAgo(checked))}</span>查过` : '还没查过'}</span></div>`
      : `<div class="hero-status"><span class="st st-failed">连不上</span><span class="muted">${esc(r.error || '还没查过')}</span></div>`;
    const gpu = obj(r.gpu);
    const b = remoteBreakdown(r);
    const util = toNumber(gpu.util);
    let mem = '<p class="empty">没有显存数据</p>';
    if (b.total) {
      const seg = (k, v) => (v > 0 ? `<i class="seg seg-${k}" style="flex-grow:${v}" title="${esc(OWNER_LABELS[k] || '空闲')} ${esc(fmtGB(v))}"></i>` : '');
      mem = `<div class="stack" role="img" aria-label="显存分配">${seg('neighbor', b.sums.neighbor)}${seg('town', b.sums.town)}${seg('other', b.sums.other)}${b.free ? `<i class="seg seg-free" style="flex-grow:${b.free}"></i>` : ''}</div>
        <ul class="legend">
          <li><i class="sw sw-neighbor"></i>同机任务<b>${esc(fmtGB(b.sums.neighbor))}</b></li>
          <li><i class="sw sw-town"></i>我们的实验<b>${esc(fmtGB(b.sums.town))}</b></li>
          <li><i class="sw sw-other"></i>其他<b>${esc(fmtGB(b.sums.other))}</b></li>
          <li><i class="sw sw-free"></i>空闲<b>${esc(fmtGB(b.free))}</b></li>
        </ul>`;
    }
    const procs = arr(r.processes);
    const procRows = procs.length ? `<table class="tbl"><thead><tr><th>PID</th><th>归属</th><th class="num">显存</th><th>命令</th></tr></thead><tbody>${procs.map((p) => `<tr><td>${esc(p.pid)}</td><td><i class="sw sw-${esc(p.owner === 'neighbor' || p.owner === 'town' ? p.owner : 'other')}"></i>${esc(OWNER_LABELS[p.owner] || p.owner || '其他')}</td><td class="num">${esc(fmtGB(p.used_mib))}</td><td class="cmdline" title="${esc(p.label)}">${esc(p.label || '')}</td></tr>`).join('')}</tbody></table>` : '<p class="empty">GPU 上没有进程</p>';
    const jobs = arr(r.jobs);
    return `${status}
      ${kv([
        ['服务器', esc(r.host || '—')],
        ['显卡', esc(gpu.name || '—')],
      ])}
      <h4>GPU 利用率 <span class="h4-val">${util == null ? '—' : `${esc(util)}%`}</span></h4>
      <div class="bar meter-util"><i style="width:${util == null ? 0 : clamp(util / 100) * 100}%"></i></div>
      <h4>显存 <span class="h4-val">${esc(fmtGB(b.used))} / ${esc(fmtGB(b.total))}</span></h4>
      ${mem}
      <h4>GPU 上的进程</h4>
      ${procRows}
      <h4>最近的任务日志</h4>
      ${jobs.length ? `<ul class="plain">${jobs.slice(0, 8).map((j) => `<li><code>${esc(j.name)}</code><span class="muted">${esc(fmtWhen(parseLocalIso(j.mtime)))}</span></li>`).join('')}</ul>` : '<p class="empty">没有</p>'}
      ${kv([['正式运行账本', esc(r.ledger_final_lines == null ? '—' : `${r.ledger_final_lines} 条`)]])}`;
  }

  function experimentsView(s) {
    if (!s.experiments.length) return '<p class="empty">还没有实验协议</p>';
    return s.experiments.map((x) => {
      const L = obj(x.ledger);
      const fin = obj(L.final);
      const exp = obj(L.explore);
      const tune = obj(L.tune);
      const expected = toNumber(x.expected_final_runs);
      const done = toNumber(fin.success) || 0;
      const frac = expected ? clamp(done / expected) : 0;
      const audit = !x.audit?.exists ? '还没审计' : x.audit.passed === true ? '审计通过' : x.audit.passed === false ? '审计没通过' : '有审计报告';
      return `<div class="exp">
        <div class="exp-title">${esc(x.title || x.id)}</div>
        <div class="muted"><code>${esc(x.id)}</code> · ${x.approved ? `已批准 ${esc(x.approved_at || '')}` : '未批准'} · ${esc(audit)}</div>
        <div class="exp-count"><b>${esc(done)}</b> / ${esc(expected ?? '—')} 次正式运行${toNumber(fin.failed) ? ` · 失败 ${esc(fin.failed)}` : ''}${toNumber(fin.interrupted) ? ` · 中断 ${esc(fin.interrupted)}` : ''}</div>
        <div class="bar"><i style="width:${(frac * 100).toFixed(1)}%"></i></div>
        <div class="row-sub">探索 ${esc(exp.success || 0)} 成功 · ${esc(exp.failed || 0)} 失败${toNumber(exp.interrupted) ? ` · ${esc(exp.interrupted)} 中断` : ''}；调参 ${esc((tune.success || 0) + (tune.failed || 0) + (tune.interrupted || 0))} 次</div>
      </div>`;
    }).join('');
  }

  function buildingView(s, id) {
    if (id.startsWith('rule:')) return ruleView(s, id.slice(5));
    const name = buildingName(id);
    const blurb = BUILDING_BLURBS[id] ? `<p class="blurb">${esc(BUILDING_BLURBS[id])}</p>` : '';
    let body;
    switch (id) {
      case 'router': {
        const h = s.hub;
        const events = s.events.slice().sort((a, b) => (b.id > a.id ? 1 : -1)).slice(0, 8);
        body = kv([
          ['状态', esc(h.alive === true ? '运转中' : h.alive === false ? '停了' : '不确定')],
          ['进程', esc(h.pid ?? '—')],
          ['巡检间隔', esc(`${h.tick_seconds} 秒`)],
        ]) + `<h4>最近的事件</h4>${events.length ? `<ul class="rows compact">${events.map((e) => `<li class="row"><div class="row-main"><span class="row-id">#${esc(e.id)}</span><span class="row-name">${esc(SOURCE_LABELS[e.source] || e.source)} · ${esc(e.type)}</span>${e.demo ? '<span class="demo-tag">演示</span>' : ''}<span class="row-meta">${esc(fmtWhen(parseLocalIso(e.created_at)))}</span></div><div class="row-sub">${esc(e.subject || '')} → ${esc(e.rule || (e.status === 'unmatched' ? '没有匹配的规则' : '待分拣'))}</div></li>`).join('')}</ul>` : '<p class="empty">还没有事件</p>'}
          <h4>中台日志</h4><ul class="log">${h.log_tail.slice(-8).reverse().map((l) => `<li><b>${esc(String(l.time || '').slice(11, 16))}</b>${esc(localizeLogText(l.text))}</li>`).join('') || '<li class="muted">空</li>'}</ul>`;
        break;
      }
      case 'clock-tower': {
        const list = s.schedules.map((x) => ({ ...x, nextMs: scheduleNextMs(x, lastRealAt) })).sort((a, b) => (a.nextMs ?? Infinity) - (b.nextMs ?? Infinity));
        body = list.length ? `<ul class="rows compact">${list.map((x) => `<li class="row" data-building="${esc(ruleBuildingId(x.rule || x.name))}" tabindex="0">
          <div class="row-main"><span class="row-name">${esc(x.name)}</span><span class="row-meta">${esc(x.weekday ? `每${WEEKDAYS[x.weekday % 7]}` : '每天')} ${esc(x.at)}</span></div>
          <div class="sched-line"><span class="countdown" data-countdown="${x.nextMs ?? ''}">${esc(fmtCountdown(x.nextMs == null ? null : (x.nextMs - Date.now()) / 1000))}</span><span class="row-meta">下次 ${esc(fmtWhen(x.nextMs))} · 上次 ${esc(fmtWhen(parseLocalIso(x.last_slot)))}</span></div>
        </li>`).join('')}</ul>` : '<p class="empty">没有定时任务</p>';
        break;
      }
      case 'registry-lean':
      case 'registry-protocol': {
        const src = id === 'registry-lean' ? 'lean' : 'experiment';
        const w = s.watches.find((x) => x.source === src);
        body = w ? kv([
          ['盯着', `<code>${esc(w.file)}</code>`],
          ['触发规则', `<button type="button" class="link-btn" data-building="${esc(ruleBuildingId(w.rule))}">${esc(w.rule || '—')}</button>`],
          ['已批准', arr(w.entries).length ? arr(w.entries).map((e) => `<code>${esc(e)}</code>`).join('<br>') : '还没有'],
        ]) : '<p class="empty">rules.json 里没有盯这个文件</p>';
        break;
      }
      case 'approval-gate': {
        const waiting = s.tasks.filter((t) => t.status === 'pending_approval');
        body = waiting.length ? waiting.map((t) => {
          const card = s.decisions.open.find((d) => d.task_id === t.id);
          return `<div class="gate-item">${rowTaskInline(t)}${card ? decideBlock(card) : ''}</div>`;
        }).join('') : '<p class="empty">没有等你批准的任务，闸门是绿灯</p>';
        break;
      }
      case 'mayor': {
        const open = s.decisions.open;
        const recent = s.decisions.recent.slice(0, 6);
        body = `<h4>等你拍板</h4>${open.length ? open.map((d) => `<div class="gate-item"><div class="row-main"><span class="row-id">卡片 #${esc(d.id)}</span>${d.demo ? '<span class="demo-tag">演示</span>' : ''}<span class="row-meta">${esc(fmtWhen(parseLocalIso(d.created_at)))}</span></div><div class="row-title">${esc(d.title)}</div>${decideBlock(d)}</div>`).join('') : '<p class="empty">没有等你拍板的卡片</p>'}
          <h4>最近回复过的</h4>${recent.length ? `<ul class="rows compact">${recent.map((d) => `<li class="row" data-task="${esc(d.task_id)}" tabindex="0"><div class="row-main"><span class="row-id">卡片 #${esc(d.id)}</span><span class="row-name">${esc(d.title)}</span></div><div class="row-sub">${esc(d.answer)} · ${esc(fmtWhen(parseLocalIso(d.answered_at)))}</div></li>`).join('')}</ul>` : '<p class="empty">没有</p>'}`;
        break;
      }
      case 'reports': {
        const done = s.tasks.filter((t) => t.status === 'done' || t.status === 'failed' || t.status === 'unknown').sort(byRecent);
        const n = (status) => done.filter((t) => t.status === status).length;
        body = `<div class="stat-strip"><span><b>${n('done')}</b>完成</span><span><b>${n('failed')}</b>失败</span>${n('unknown') ? `<span><b>${n('unknown')}</b>结果不确定</span>` : ''}</div>${taskList(done.slice(0, 8), '仓库还是空的')}`;
        break;
      }
      case 'skip-chute': {
        const list = s.tasks.filter((t) => t.status === 'skipped' || t.status === 'rejected').sort(byRecent);
        body = taskList(list.slice(0, 8), '没有跳过或被拒绝的任务');
        break;
      }
      case 'post-office':
      case 'radio-tower': {
        const inbox = s.inbox.slice(0, 10);
        body = inbox.length ? `<ul class="rows compact">${inbox.map((n) => `<li class="row"><div class="row-main"><span class="row-name">${esc(n.title || n.file)}</span>${n.demo ? '<span class="demo-tag">演示</span>' : ''}</div><div class="row-sub">${esc(fmtWhen(parseLocalIso(n.time)))} · <code>${esc(n.file)}</code></div></li>`).join('')}</ul>` : '<p class="empty">收件箱是空的</p>';
        break;
      }
      case 'cost-meter': {
        const c = s.costs;
        const a = obj(c.alerts);
        body = `${kv([
          ['最近 24 小时', `${esc(fmtUsd(c.day.usd))} · ${esc(c.day.tasks)} 个任务${toNumber(a.daily_usd) ? ` <span class="muted">（提醒线 ${esc(fmtUsd(a.daily_usd))}）</span>` : ''}`],
          ['最近 7 天', `${esc(fmtUsd(c.week.usd))} · ${esc(c.week.tasks)} 个任务${toNumber(a.weekly_usd) ? ` <span class="muted">（提醒线 ${esc(fmtUsd(a.weekly_usd))}）</span>` : ''}`],
          ['最近 30 天', `${esc(fmtUsd(c.month.usd))} · ${esc(c.month.tasks)} 个任务`],
          ['单个任务提醒线', esc(toNumber(a.per_task_usd) ? fmtUsd(a.per_task_usd) : '—')],
          ['正在跑的任务', esc(c.running_tasks)],
        ])}${s.demo ? '<p class="muted">含演示任务的花费。</p>' : ''}<p class="muted">按任务结束时间统计；跑完才计入。</p>`;
        break;
      }
      case 'planning-office': {
        const briefs = s.research.briefs;
        body = briefs.length ? `<ul class="rows compact">${briefs.map((b) => `<li class="row"><div class="row-main"><span class="lamp-dot" data-ok="${b.status === '已批准' ? 1 : 0}"></span><span class="row-name">${esc(b.title || b.file)}</span></div><div class="row-sub">${esc(b.status || '—')} · ${esc(b.created || '')} · <code>${esc(b.file)}</code></div></li>`).join('')}</ul>` : '<p class="empty">还没有研究简报</p>';
        break;
      }
      case 'ledger-vault': {
        body = experimentsView(s);
        const r = s.remote;
        const far = r && r.enabled !== false && r.ok ? toNumber(r.ledger_final_lines) : null;
        if (far != null) body += `<p class="muted">远程服务器上的账本已记录 ${esc(far)} 次正式运行；拷回本地账本后才计入上面的数。</p>`;
        break;
      }
      case 'remote-island':
        body = remoteView(s);
        break;
      default:
        body = '<p class="empty">这里还没有详情</p>';
    }
    return { kind: '建筑', title: name, focus: id, body: blurb + body };
  }

  function rowTaskInline(t) {
    return `<div class="row-main" data-task="${esc(t.id)}">${statusChip(t.status)}<span class="row-id">#${esc(t.id)}</span><span class="row-name">${esc(t.rule)}</span>${t.demo ? '<span class="demo-tag">演示</span>' : ''}<span class="row-meta">${esc(fmtWhen(parseLocalIso(t.created_at)))}</span></div>`;
  }

  // ---------- 悬停提示 ----------
  function hoverText(info) {
    const s = current;
    if (!info) return null;
    const projectTip = phud.hoverText(s, info); // 项目街区、电厂、截止、对话亭
    if (projectTip) return projectTip;
    if (info.type === 'task') {
      const t = s && s.tasks.find((x) => String(x.id) === String(info.id));
      return t ? { title: `#${t.id} ${t.rule}`, sub: `${STATUS_LABELS[t.status] || t.status}${t.status === 'running' ? ` · ${elapsedText(t)}` : ''}` } : { title: `任务 #${info.id}`, sub: '' };
    }
    const id = info.id;
    const title = buildingName(id);
    let sub = '';
    if (s) {
      if (id.startsWith('rule:')) {
        const rule = s.rules.find((r) => r.name === id.slice(5));
        const run = s.tasks.find((t) => t.rule === id.slice(5) && t.status === 'running');
        sub = run ? `运行中 · ${elapsedText(run)}` : rule ? `${BUILDING_TYPES[rule.building] || '规则工厂'} · ${APPROVAL_LABELS[rule.approval] || ''}` : '';
      } else if (id === 'router') sub = s.hub.alive === true ? '中台运转中' : s.hub.alive === false ? '中台停了' : '状态不确定';
      else if (id === 'remote-island' && s.remote) sub = s.remote.ok ? `GPU ${s.remote.gpu?.util ?? '—'}% · 显存 ${fmtGB(s.remote.gpu?.used_mib)} / ${fmtGB(s.remote.gpu?.total_mib)}` : '连不上';
      else if (id === 'approval-gate') sub = `${s.tasks.filter((t) => t.status === 'pending_approval').length} 个任务等批准`;
      else if (id === 'mayor') sub = `${s.decisions.open.length} 张卡片等你拍板`;
      else if (id === 'cost-meter') sub = `24 小时 ${fmtUsd(s.costs.day.usd)}`;
      else if (id === 'clock-tower') sub = `${s.schedules.length} 个定时任务`;
      else if (id === 'ledger-vault') sub = `${s.experiments.length} 个实验`;
      else if (BUILDING_BLURBS[id]) sub = BUILDING_BLURBS[id];
    }
    return { title, sub };
  }

  function renderTooltip() {
    const tip = $('tooltip');
    const t = hoverText(hoverInfo);
    if (!t) {
      tip.hidden = true;
      return;
    }
    tip.innerHTML = `<b>${esc(t.title)}</b>${t.sub ? `<span>${esc(t.sub)}</span>` : ''}<em>点一下看详情</em>`;
    tip.hidden = false;
    positionTooltip();
  }

  function positionTooltip() {
    const tip = $('tooltip');
    if (tip.hidden) return;
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    const x = Math.min(window.innerWidth - w - 8, pointer.x + 16);
    const y = pointer.y + h + 24 > window.innerHeight ? pointer.y - h - 12 : pointer.y + 18;
    tip.style.transform = `translate(${Math.max(8, x)}px, ${Math.max(8, y)}px)`;
  }

  // ---------- 建筑头顶的小牌 ----------
  function computeChips() {
    const s = current;
    chipSpecs = [];
    if (!s) return;
    const byRule = new Map();
    for (const t of s.tasks) {
      if (t.status !== 'running') continue;
      const list = byRule.get(t.rule) || [];
      list.push(t);
      byRule.set(t.rule, list);
    }
    for (const [rule, list] of byRule) {
      const t = list[0];
      chipSpecs.push({ id: ruleBuildingId(rule), tone: 'running', taskId: t.id, text: list.length > 1 ? `运行中 ×${list.length}` : null });
    }
    for (const r of s.rules) {
      if (byRule.has(r.name)) continue;
      const last = r.stats?.last_task_id != null ? s.tasks.find((t) => t.id === r.stats.last_task_id) : null;
      if (last && last.status === 'failed' && !isResolved(last)) chipSpecs.push({ id: ruleBuildingId(r.name), tone: 'bad', text: '上次失败' });
      if (last && last.status === 'unknown' && !isResolved(last)) chipSpecs.push({ id: ruleBuildingId(r.name), tone: 'unknown', text: '上次结果不确定' });
    }
    const waiting = s.tasks.filter((t) => t.status === 'pending_approval').length;
    if (waiting) chipSpecs.push({ id: 'approval-gate', tone: 'pending', text: `等批准 ${waiting}` });
    if (s.decisions.open.length) chipSpecs.push({ id: 'mayor', tone: 'pending', text: `${s.decisions.open.length} 张待拍板` });
    if (s.hub.alive === false) chipSpecs.push({ id: 'router', tone: 'bad', text: '中台停了' });
    if (s.remote && s.remote.enabled !== false) {
      if (s.remote.ok) {
        const g = obj(s.remote.gpu);
        chipSpecs.push({ id: 'remote-island', tone: 'info', text: `GPU ${g.util ?? '—'}% · ${fmtGB(g.used_mib).replace(' GB', '')}/${fmtGB(g.total_mib)}` });
      } else if (s.remote.checked_at || s.remote.error) {
        chipSpecs.push({ id: 'remote-island', tone: 'bad', text: '连不上' });
      }
    }
    const next = s.schedules.map((x) => scheduleNextMs(x, lastRealAt)).filter((x) => x != null).sort((a, b) => a - b)[0];
    if (next != null) chipSpecs.push({ id: 'clock-tower', tone: 'muted', countdown: next });
    for (const x of s.experiments) {
      const expected = toNumber(x.expected_final_runs);
      const done = toNumber(x.ledger?.final?.success) || 0;
      if (x.approved && expected && done < expected) {
        chipSpecs.push({ id: 'ledger-vault', tone: 'muted', text: `正式运行 ${done}/${expected}` });
        break;
      }
    }
    buildChipElements();
  }

  const chipEls = new Map();
  function chipText(spec) {
    if (spec.countdown != null) return `下一班 ${fmtCountdown((spec.countdown - Date.now()) / 1000)}`;
    if (spec.tone === 'running' && !spec.text) {
      const t = current && current.tasks.find((x) => x.id === spec.taskId);
      if (t) {
        const total = (toNumber(t.timeout_min) || 0) * 60;
        const el = liveElapsed(t, lastRealAt);
        return total && el != null ? `运行中 ${Math.floor(clamp(el / total) * 100)}%` : '运行中';
      }
      return '运行中';
    }
    return spec.text || '';
  }

  function buildChipElements() {
    const layer = $('chips');
    const keep = new Set();
    for (const spec of chipSpecs) {
      const key = `${spec.id}|${spec.tone}`;
      keep.add(key);
      let el = chipEls.get(key);
      if (!el) {
        el = document.createElement('div');
        el.className = 'chip';
        el.hidden = true;
        layer.appendChild(el);
        chipEls.set(key, el);
      }
      el.dataset.tone = spec.tone;
      el.dataset.building = spec.id;
      el.textContent = chipText(spec);
      el._spec = spec;
    }
    for (const [key, el] of chipEls) {
      if (!keep.has(key)) {
        el.remove();
        chipEls.delete(key);
      }
    }
  }

  function placeChips() {
    if (!sceneReady || !chipsOn || !flags.hud || !chipEls.size || document.body.classList.contains('hud-hidden')) return;
    const list = sceneCall('buildings');
    if (!Array.isArray(list)) return;
    const pos = new Map();
    for (const b of list) if (b && b.id != null) pos.set(String(b.id), b);
    const stack = new Map();
    for (const el of chipEls.values()) {
      const b = pos.get(el.dataset.building);
      const sx = toNumber(b?.screen?.x);
      const sy = toNumber(b?.screen?.y);
      if (!b || b.visible === false || sx == null || sy == null) {
        el.hidden = true;
        continue;
      }
      const n = stack.get(el.dataset.building) || 0;
      stack.set(el.dataset.building, n + 1);
      el.hidden = false;
      // screen 指向场景自己名字标签的上沿：小牌紧贴在标签上方，读起来像“状态 / 名字”两行
      el.style.transform = `translate(${sx.toFixed(1)}px, ${(sy - 4 - n * 25).toFixed(1)}px) translate(-50%, -100%)`;
    }
  }

  // ---------- 横幅、演示标记 ----------
  function renderBanner() {
    const el = $('banner');
    if (connected === false) {
      el.hidden = false;
      el.innerHTML = `<b>和小镇服务器断开</b><span>${lastRealAt ? `场景停在 ${esc(fmtWhen(lastRealAt))} 的状态，` : ''}正在重连…</span>`;
    } else {
      el.hidden = true;
    }
  }

  function renderDemoBadge() {
    const el = $('demo-badge');
    el.hidden = !demoOn;
    document.body.classList.toggle('demo-on', demoOn);
    const btn = $('ctl-demo');
    btn.setAttribute('aria-pressed', demoOn ? 'true' : 'false');
  }

  // ---------- 每秒刷新的小东西（倒计时、已跑时间、进度条、“几秒前”） ----------
  function refreshLiveBits() {
    const now = Date.now();
    for (const el of document.querySelectorAll('[data-countdown]')) {
      const t = toNumber(el.dataset.countdown);
      el.textContent = fmtCountdown(t == null ? null : (t - now) / 1000);
    }
    for (const el of document.querySelectorAll('[data-ago]')) {
      const t = toNumber(el.dataset.ago);
      if (t != null) el.textContent = fmtAgo(t, now);
    }
    if (current) {
      const tasks = new Map(current.tasks.map((t) => [String(t.id), t]));
      for (const el of document.querySelectorAll('[data-progress-task]')) {
        const t = tasks.get(el.dataset.progressTask);
        if (!t) continue;
        const total = (toNumber(t.timeout_min) || 0) * 60;
        const e = liveElapsed(t, lastRealAt, now);
        const frac = total && e != null ? clamp(e / total) : 0;
        el.firstElementChild.style.width = `${(frac * 100).toFixed(2)}%`;
        el.dataset.level = frac >= 0.95 ? 'bad' : frac >= 0.8 ? 'warn' : 'ok';
      }
      for (const el of document.querySelectorAll('[data-elapsed-task]')) {
        const t = tasks.get(el.dataset.elapsedTask);
        if (t) el.textContent = elapsedText(t);
      }
    }
    for (const el of document.querySelectorAll('[data-sched-from]')) {
      const a = toNumber(el.dataset.schedFrom);
      const b = toNumber(el.dataset.schedTo);
      if (a != null && b != null && b > a) el.firstElementChild.style.width = `${(clamp((now - a) / (b - a)) * 100).toFixed(2)}%`;
    }
    for (const el of chipEls.values()) if (el._spec && (el._spec.countdown != null || el._spec.tone === 'running')) el.textContent = chipText(el._spec);
  }

  // ---------- 控制条和弹出面板 ----------
  function setupControls() {
    for (const el of document.querySelectorAll('[data-icon]')) el.innerHTML = icon(el.dataset.icon);
    $('insp-close').innerHTML = icon('close');
    $('insp-focus').innerHTML = icon('target');

    // 天气面板
    $('pop-weather').innerHTML = `<div class="pop-head">${icon('cloud')}<span>天气</span></div>
      <div class="wx-grid" role="radiogroup" aria-label="天气">
        <button type="button" class="wx-opt" data-weather="live" role="radio">${icon('live')}<span>实时</span></button>
        ${WEATHER_KINDS.map((k) => `<button type="button" class="wx-opt" data-weather="${k}" role="radio">${weatherIcon(k)}<span>${WEATHER_LABELS[k]}</span></button>`).join('')}
      </div>
      <label class="slider-row"><span>强度</span><input type="range" id="wx-intensity" min="0" max="100" step="1"><output id="wx-intensity-out"></output></label>
      <p class="pop-note" id="wx-status"></p>`;

    // 时间面板
    $('pop-time').innerHTML = `<div class="pop-head">${icon('clock')}<span>时间</span></div>
      <div class="segctl" role="radiogroup" aria-label="时间模式">
        <button type="button" data-time-mode="live" role="radio">实时</button>
        <button type="button" data-time-mode="custom" role="radio">自选时刻</button>
        <button type="button" data-time-mode="fast" role="radio">加速</button>
      </div>
      <div class="time-big"><span id="tp-clock">--:--</span><small id="tp-date"></small></div>
      <div class="time-slider">
        <input type="range" id="time-slider" min="0" max="1439" step="1" aria-label="一天里的时刻">
        <div class="time-ticks" aria-hidden="true"><span>0:00</span><span>6:00</span><span>12:00</span><span>18:00</span><span>24:00</span></div>
        <div class="sun-marks" id="sun-marks" aria-hidden="true"></div>
      </div>
      <div class="segctl speeds" role="radiogroup" aria-label="加速倍数">
        <button type="button" data-speed="1" role="radio">1×</button>
        <button type="button" data-speed="60" role="radio">60×</button>
        <button type="button" data-speed="600" role="radio">600×</button>
      </div>
      <p class="pop-note">只影响天色和钟面；倒计时和任务进度始终按真实时间算。</p>`;

    // 位置面板
    $('pop-place').innerHTML = `<div class="pop-head">${icon('pin')}<span>位置</span></div>
      <div class="place-now" id="place-now"></div>
      <form class="place-form" id="place-form" autocomplete="off">
        <input type="search" id="place-q" placeholder="搜城市，比如 哈利法克斯" aria-label="搜城市">
        <button type="submit" class="btn">${icon('search')}<span>搜索</span></button>
      </form>
      <ul class="place-results" id="place-results"></ul>
      <div class="place-actions">
        <button type="button" class="btn" id="place-locate">${icon('locate')}<span>用浏览器定位</span></button>
        <button type="button" class="btn ghost" id="place-reset">按时区默认</button>
      </div>
      <p class="pop-note">坐标只保留两位小数，存在这台电脑的浏览器里。</p>`;

    // 打开 / 关闭弹出面板
    document.addEventListener('click', (e) => {
      const opener = e.target.closest('[data-pop]');
      if (opener) {
        togglePop(opener.dataset.pop, opener);
        return;
      }
      if (!e.target.closest('.popover')) closePops();
    });

    // 天气
    $('pop-weather').addEventListener('click', (e) => {
      const b = e.target.closest('[data-weather]');
      if (b) sky.setWeather(b.dataset.weather);
    });
    $('wx-intensity').addEventListener('input', (e) => {
      sky.setIntensity(Number(e.target.value) / 100);
    });

    // 时间
    $('pop-time').addEventListener('click', (e) => {
      const m = e.target.closest('[data-time-mode]');
      if (m) sky.setTimeMode(m.dataset.timeMode);
      const sp = e.target.closest('[data-speed]');
      if (sp) sky.setSpeed(Number(sp.dataset.speed));
    });
    let dragging = false;
    const slider = $('time-slider');
    slider.addEventListener('pointerdown', () => { dragging = true; });
    window.addEventListener('pointerup', () => { dragging = false; });
    slider.addEventListener('input', () => sky.setTimeOfDay(Number(slider.value)));
    slider._isDragging = () => dragging;

    // 位置
    $('place-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const q = $('place-q').value.trim();
      const list = $('place-results');
      if (!q) return;
      list.innerHTML = '<li class="muted">搜索中…</li>';
      try {
        const results = await sky.search(q);
        if (!results.length) {
          list.innerHTML = '<li class="muted">搜不到，换个写法试试</li>';
          return;
        }
        list.innerHTML = results.map((r, i) => `<li><button type="button" class="place-opt" data-i="${i}"><b>${esc(r.name)}</b><span>${esc([r.admin1, r.country].filter(Boolean).join('，'))} · ${esc(formatCoord(r.lat, r.lon))}</span></button></li>`).join('');
        list._results = results;
      } catch (err) {
        list.innerHTML = `<li class="muted">网络不通，搜不了（${esc(err.message)}）</li>`;
      }
    });
    $('place-results').addEventListener('click', (e) => {
      const b = e.target.closest('.place-opt');
      const results = $('place-results')._results;
      if (!b || !results) return;
      const r = results[Number(b.dataset.i)];
      sky.setLocation({ name: r.name, lat: r.lat, lon: r.lon, tz: r.tz, source: 'search' });
      $('place-results').innerHTML = '';
      $('place-q').value = '';
      toast(`小镇搬到了 ${r.name}`);
      closePops();
    });
    $('place-locate').addEventListener('click', async () => {
      const b = $('place-locate');
      b.disabled = true;
      try {
        await sky.locate();
        toast('已按浏览器定位');
        closePops();
      } catch (err) {
        toast(err.message);
      } finally {
        b.disabled = false;
      }
    });
    $('place-reset').addEventListener('click', () => {
      const loc = sky.resetLocation();
      toast(`回到默认城市 ${loc.name}`);
    });

    // 演示、画质、小牌、隐藏、全屏
    $('ctl-demo').addEventListener('click', () => setDemo(!demoOn));
    $('ctl-quality').addEventListener('click', () => {
      quality = quality === 'high' ? 'low' : 'high';
      storageSet('quality', quality);
      sceneCall('setQuality', quality);
      document.body.classList.toggle('q-low', quality === 'low');
      syncControls();
    });
    $('ctl-labels').addEventListener('click', () => {
      chipsOn = !chipsOn;
      storageSet('chips', chipsOn);
      document.body.classList.toggle('chips-off', !chipsOn);
      syncControls();
    });
    $('ctl-hide').addEventListener('click', () => setHudHidden(true));
    $('hud-restore').addEventListener('click', () => setHudHidden(false));
    $('ctl-full').addEventListener('click', toggleFullscreen);
    document.addEventListener('fullscreenchange', syncControls);

    // 检查器
    $('insp-close').addEventListener('click', closeInspector);
    $('insp-focus').addEventListener('click', (e) => focusBuilding(e.currentTarget.dataset.focus));

    // HUD 里的点击：复制命令、点任务、点建筑
    $('hud').addEventListener('click', (e) => {
      const copy = e.target.closest('[data-copy]');
      if (copy) {
        copyText(copy.dataset.copy, copy);
        return;
      }
      if (e.target.closest('.cmd, .cmd-alt')) return; // 在命令上点一下是为了选中文字，不跳转
      const bld = e.target.closest('[data-building]');
      if (bld && !bld.closest('.chip')) {
        openInspector({ type: 'building', id: bld.dataset.building });
        focusBuilding(bld.dataset.building);
        return;
      }
      const task = e.target.closest('[data-task]');
      if (task) {
        openInspector({ type: 'task', id: normalizeTaskId(task.dataset.task) });
        focusBuilding(task.dataset.focus || (current && ruleBuildingId(current.tasks.find((t) => String(t.id) === task.dataset.task)?.rule)));
        return;
      }
      const focus = e.target.closest('[data-focus]');
      if (focus && !focus.closest('#inspector') && !focus.closest('.popover')) {
        openInspector({ type: 'building', id: focus.dataset.focus });
        focusBuilding(focus.dataset.focus);
      }
    });
    $('hud').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.matches('.row[tabindex]')) e.target.click();
    });

    // 键盘：Esc 关面板；0 全景、1–4 四个街区、5 电厂、H 老城（hud/ 处理）；Shift+H 隐藏 HUD
    window.addEventListener('keydown', (e) => {
      if (e.target.closest && e.target.closest('input, textarea, select, [contenteditable]')) {
        if (e.key === 'Escape') e.target.blur();
        return;
      }
      if (e.key === 'Escape') {
        if (!closePops() && !phud.closeTop()) closeInspector();
      } else if ((e.key === 'h' || e.key === 'H') && e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
        setHudHidden(!document.body.classList.contains('hud-hidden'));
      } else if (phud.onKey(e)) {
        e.preventDefault();
      }
    });

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') poll();
    });
    // 真正离开页面时释放场景（进前进后退缓存时不释放，回来还能接着用）
    window.addEventListener('pagehide', (e) => {
      if (!e.persisted) sceneCall('dispose');
    });
  }

  function togglePop(name, opener) {
    const el = $(`pop-${name}`);
    if (!el) return;
    const willOpen = el.hidden;
    closePops();
    if (willOpen) {
      el.hidden = false;
      for (const b of document.querySelectorAll(`[data-pop="${name}"]`)) b.setAttribute('aria-expanded', 'true');
      syncControls();
      const first = el.querySelector('input[type=search]');
      if (first && opener && opener.id === 'ctl-place') setTimeout(() => first.focus(), 30);
    }
  }

  function closePops() {
    let any = false;
    for (const el of document.querySelectorAll('.popover')) {
      if (!el.hidden) any = true;
      el.hidden = true;
    }
    for (const b of document.querySelectorAll('[data-pop]')) b.setAttribute('aria-expanded', 'false');
    return any;
  }

  function setDemo(on) {
    demoOn = !!on;
    clearInterval(demoTimer);
    demo.reset();
    if (demoOn) {
      demo.step(lastReal, Date.now());
      demoTimer = setInterval(() => {
        demo.step(lastReal, Date.now());
        publish();
        if (Date.now() - lastDemoRemotePoll > 20_000 && current?.remote?.ok) {
          lastDemoRemotePoll = Date.now();
          sceneCall('emit', 'remote-poll', { ok: true, checkedAt: current.remote.checked_at, util: current.remote.gpu?.util ?? null, demo: true });
        }
      }, DEMO_TICK_MS);
    }
    publish();
    renderDemoBadge();
    renderHubCard();
  }

  function setHudHidden(hidden) {
    document.body.classList.toggle('hud-hidden', hidden);
    $('hud-restore').hidden = !hidden || !flags.hud;
    if (hidden) {
      closePops();
      for (const el of chipEls.values()) el.hidden = true;
    }
    pushViewInsets();
  }

  async function toggleFullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    } catch (err) {
      toast('这个浏览器不让全屏');
    }
  }

  function syncControls() {
    const info = sky.info();
    // 控制条上的按钮
    $('ctl-weather').querySelector('.ctl-text').textContent = info.weather.manual ? WEATHER_LABELS[info.weather.weather] : '实时天气';
    $('ctl-weather').querySelector('.ctl-icon').innerHTML = weatherIcon(info.weather.weather, info.daylight < 0.25);
    $('ctl-time').querySelector('.ctl-text').textContent = info.time.mode === 'live' ? '实时' : info.time.mode === 'custom' ? '自选时刻' : `加速 ${info.time.speed}×`;
    $('ctl-time').dataset.on = info.time.mode === 'live' ? '0' : '1';
    $('ctl-weather').dataset.on = info.weather.manual ? '1' : '0';
    $('ctl-place').querySelector('.ctl-text').textContent = info.location.name;
    $('ctl-quality').querySelector('.ctl-text').textContent = quality === 'high' ? '画质 高' : '画质 低';
    $('ctl-labels').setAttribute('aria-pressed', chipsOn ? 'true' : 'false');
    $('ctl-full').querySelector('.ctl-icon').innerHTML = icon(document.fullscreenElement ? 'shrink' : 'expand');
    $('ctl-full').title = document.fullscreenElement ? '退出全屏' : '全屏';

    // 天气面板
    const kind = info.override.weather;
    for (const b of document.querySelectorAll('#pop-weather [data-weather]')) {
      const on = b.dataset.weather === kind;
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    }
    const range = $('wx-intensity');
    const manual = kind !== 'live';
    range.disabled = !manual;
    const shown = manual ? info.override.intensity : (info.live ? info.live.intensity : 0);
    if (document.activeElement !== range) range.value = String(Math.round(shown * 100));
    $('wx-intensity-out').textContent = `${Math.round(shown * 100)}%`;
    const live = info.live;
    let st;
    if (live) {
      st = `实时：${live.label || WEATHER_LABELS[live.weather]}${live.temperature != null ? ` · ${Math.round(live.temperature)}°C` : ''}${live.wind ? ` · ${windName(live.wind.dir)} ${Math.round(live.wind.speed)} m/s` : ''} · ${fmtAgo(live.fetchedAt)}更新`;
      if (info.weatherError) st += `（最近一次没取到：${info.weatherError}）`;
    } else {
      st = info.weatherError ? `天气暂时取不到：${info.weatherError}` : '正在取实时天气…';
    }
    $('wx-status').textContent = `${st}${manual ? '。现在是手动天气，选“实时”回到真实天气。' : ''}`;

    // 时间面板
    for (const b of document.querySelectorAll('#pop-time [data-time-mode]')) {
      const on = b.dataset.timeMode === info.time.mode;
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    }
    for (const b of document.querySelectorAll('#pop-time [data-speed]')) {
      const on = info.time.mode === 'fast' && Number(b.dataset.speed) === info.time.speed;
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    }
    const w = info.wall;
    $('tp-clock').textContent = `${pad2(w.hour)}:${pad2(w.minute)}`;
    $('tp-date').textContent = `${w.month}月${w.day}日 ${WEEKDAYS[w.weekday]} · ${info.location.name}`;
    const slider = $('time-slider');
    if (!(slider._isDragging && slider._isDragging())) slider.value = String(w.hour * 60 + w.minute);
    const marks = [];
    if (info.sunTimes.sunrise) marks.push(`<i class="mk mk-rise" style="left:${((info.sunTimes.sunrise.hour * 60 + info.sunTimes.sunrise.minute) / 1440 * 100).toFixed(2)}%" title="日出"></i>`);
    if (info.sunTimes.sunset) marks.push(`<i class="mk mk-set" style="left:${((info.sunTimes.sunset.hour * 60 + info.sunTimes.sunset.minute) / 1440 * 100).toFixed(2)}%" title="日落"></i>`);
    $('sun-marks').innerHTML = marks.join('');

    // 位置面板
    const loc = info.location;
    const src = { default: '按时区猜的', saved: '你选的', search: '你选的', geo: '浏览器定位', url: '网址参数' }[loc.source] || '';
    $('place-now').innerHTML = `<b>${esc(loc.name)}</b><span>${esc(formatCoord(loc.lat, loc.lon))} · ${esc(info.zoneName)}${src ? ` · ${esc(src)}` : ''}</span>`;
  }

  // ---------- 复制和提示 ----------
  async function copyText(text, btn) {
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch { /* 走下面的旧办法 */ }
    if (!ok) {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try {
        ok = document.execCommand('copy');
      } catch {
        ok = false;
      }
      ta.remove();
    }
    if (ok) {
      toast('已复制，到终端里粘贴运行');
      if (btn && btn.classList.contains('copy-btn')) {
        btn.classList.add('done');
        btn.innerHTML = `${icon('check')}<span>已复制</span>`;
        setTimeout(() => {
          btn.classList.remove('done');
          btn.innerHTML = `${icon('copy')}<span>复制</span>`;
        }, 1800);
      }
    } else {
      toast('复制不了，请手动选中命令');
    }
  }

  let toastTimer = null;
  function toast(text) {
    const el = $('toast');
    el.textContent = text;
    el.hidden = false;
    el.classList.remove('show');
    void el.offsetWidth;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 2600);
  }

  // ---------- 循环 ----------
  function everySecond() {
    renderTimeCard();
    refreshLiveBits();
    phud.everySecond();
    if (performance.now() - lastEnvAt > 900) pushEnvironment();
    if (!$('pop-time').hidden || !$('pop-weather').hidden) syncControls();
    // 中台心跳：活着时每 tick_seconds 秒一次
    if (current && connected && current.hub.alive === true) {
      const period = (current.hub.tick_seconds || 30) * 1000;
      if (Date.now() - lastHubTick >= period) {
        lastHubTick = Date.now();
        sceneCall('emit', 'hub-tick', { alive: true, tickSeconds: current.hub.tick_seconds });
        pulseHeart();
      }
    }
  }

  function frame() {
    if (lastTimeMode === 'fast' && performance.now() - lastEnvAt > 50) pushEnvironment();
    placeChips();
    requestAnimationFrame(frame);
  }

  let lastTimeMode = 'live';
  sky.onChange((what) => {
    lastTimeMode = sky.info().time.mode;
    renderTimeCard();
    syncControls();
    pushEnvironment();
  });

  // ---------- 开场 ----------
  if (!flags.hud) document.body.classList.add('hud-off');
  document.body.classList.toggle('q-low', quality === 'low');
  if (!chipsOn) document.body.classList.add('chips-off');
  setupControls();
  try {
    const mod = await import('./hud/index.js');
    phud = mod.createProjectHud({
      params, sceneCall, sceneHas: (name) => !!town && typeof town[name] === 'function',
      openInspector, closeInspector, showFeed, toast, debug, getState: () => current, islands, closePops,
      getNow: () => {
        const i = sky.info();
        return { date: i.instant, live: i.time.mode === 'live' };
      },
    });
  } catch (err) {
    phud = NO_PROJECT_HUD;
    debug('hud', err);
  }
  // 面板大小一变（换窗口大小、字体加载完、窄屏上流水线展开收起），就重新告诉场景要让出多少位置
  if (typeof ResizeObserver === 'function') {
    const ro = new ResizeObserver(() => pushViewInsets());
    for (const id of new Set(['card-time', 'card-hub', 'pipeline', 'controls', 'chat', 'pulse', 'tracks', 'ticker', ...phud.panelIds])) if ($(id)) ro.observe($(id));
  }
  window.addEventListener('resize', pushViewInsets);
  lastTimeMode = sky.info().time.mode;
  renderTimeCard();
  syncControls();
  renderHubCard();
  renderPipeline();
  renderTicker();
  renderDemoBadge();
  pushEnvironment();
  sky.start();
  if (demoOn) setDemo(true);
  poll();
  setInterval(everySecond, 1000);
  requestAnimationFrame(frame);
  loadScene();
}

if (typeof window !== 'undefined' && typeof document !== 'undefined' && document.getElementById('hud')) {
  main().catch((err) => {
    if (typeof window.__townDebug === 'function') window.__townDebug('app', err);
    console.error('[app]', err);
  });
}
