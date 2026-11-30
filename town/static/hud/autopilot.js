/**
 * hud/autopilot.js —— 驾驶引擎的看板（接口约定在 autopilot/README.md）：补齐形状、名字表、演示看板、拼 HTML。
 *
 * 这里全是纯函数：不碰 DOM、不发请求（那些在 hud/tracks.js），node 里可以直接测。
 * - normalizeAutopilot(raw)：/api/state 的 autopilot 字段 → 固定形状；没有这个字段或 enabled 不是 true 时是 {enabled: false}。
 * - pulseModel(board)：顶部灵动岛要显示的东西。
 * - createAutopilotDemo()：演示模式的合成看板（3 条全自动、2 条半自动），每个项目都带 demo: true；
 *   演示里点的按钮只改这份合成数据，不发给引擎。
 * - laneRowHtml / laneDetailHtml / engineStripHtml / digestHtml / charterHtml：拼 HTML。
 *   来自服务器的文字一律先 redact()（隐私）再转义；Markdown 走 renderMarkdown（先整体转义）。
 */

import { esc, icon, arr, obj, str, toNumber, pad2, parseLocalIso, fmtWhen, fmtUsd, fmtDuration, safeColor, redact } from './util.js';
import { renderMarkdown } from './markdown.js';

// ---------- 名字表 ----------

/** 九个工位（和指挥室、流水线矩阵同一套，顺序就是传送带的顺序）。 */
export const STATIONS = [
  { key: 'brief', name: '定题' },
  { key: 'lit', name: '情报' },
  { key: 'math', name: '理论' },
  { key: 'protocol', name: '立约' },
  { key: 'run', name: '生产' },
  { key: 'audit', name: '验收' },
  { key: 'figure', name: '成图' },
  { key: 'paper', name: '成品' },
  { key: 'submit', name: '交付' },
];
const STATION_INDEX = Object.fromEntries(STATIONS.map((s, i) => [s.key, i]));

export const MODES = {
  auto: { label: '全自动', icon: 'bolt', blurb: '陈述和协议由两份独立审查代批；只有红线的事先问你' },
  semi: { label: '半自动', icon: 'hand', blurb: '定题和 Lean 陈述由你批；实验协议代批' },
};

/** 项目的状态 → 一个词，和缺 tone 时用的灯。 */
export const LANE_STATES = {
  running: { label: '在跑', tone: 'live' },
  scheduled: { label: '排着', tone: 'ok' },
  waiting_user: { label: '等你', tone: 'wait' },
  waiting_gate: { label: '代批审查中', tone: 'queue' },
  held: { label: '挂起', tone: 'idle' },
  paused: { label: '已暂停', tone: 'idle' },
  unsigned: { label: '没签', tone: 'idle' },
  failing: { label: '连续没跑成', tone: 'bad' },
  done: { label: '做完了', tone: 'ok' },
  waiting_engine: { label: '等引擎接手', tone: 'idle' }, // 授权书签了，看板上还没有这个项目（引擎没跑，或者还没走到下一拍）
};
const TONES = new Set(['live', 'ok', 'queue', 'wait', 'bad', 'unsure', 'idle']);
export const laneState = (s) => LANE_STATES[s] || { label: str(s) || '不清楚', tone: 'idle' };
/** 引擎推着在走的车道（胶囊上的"进行中"）：这一轮在跑、排着下一轮、代批审查中、额度挂起到点自己续。等你的、连续没跑成的、暂停的、没签的不算。 */
export const MOVING_STATES = new Set(['running', 'scheduled', 'waiting_gate', 'held']);

/** 红线的种类（两条轨道都要先问你）。认不出来的照原样写。 */
export const RED_LINES = {
  submit: '对外提交', charter: '超出授权书', budget: '超出花费线', host: '超出授权的机器和卡', deadline: '超出期限',
  direction: '换方向', abandon: '放弃', insight: '改核心洞察', stop_loss: '止损条件触发', delete: '服务器上删改别人的东西',
};
export const redLineName = (k) => RED_LINES[k] || str(k) || '红线';

export const GATE_KINDS = { statement: 'Lean 陈述', protocol: '实验协议', runner: 'runner', brief: '研究简报' };
// 关卡的状态（引擎写的）：pending 排着、prechecking 确定性检查、reviewing 独立审查、waiting_user 等你批、passed、failed、exhausted（审满几轮没过）
const GATE_STATUS = {
  pending: '排着', prechecking: '确定性检查中', reviewing: '审查中', waiting_user: '等你批', waiting: '等你批',
  passed: '通过了', approved: '批了', failed: '没过', rejected: '没过', exhausted: '审了几轮都没过', abandoned: '放弃了',
};
const GATE_CLOSED = new Set(['passed', 'approved', 'failed', 'rejected', 'exhausted', 'abandoned']);
// 谁来过这道关（policy）：human 你批、delegate 独立审查代批、auto 自动、charter 签授权书时一并确认
const GATE_WHO = { human: '你批', user: '你批', delegate: '代批', auto: '自动', charter: '授权书里确认过' };

/** 一道关卡是不是在等你批：还没结束，而且引擎说等你（status waiting_user）或者这道关归你批（policy human）。 */
export function gateWaitsUser(g) {
  const x = obj(g);
  if (GATE_CLOSED.has(str(x.status))) return false;
  return ['waiting_user', 'waiting'].includes(str(x.status)) || ['human', 'user'].includes(str(x.policy));
}

const TURN_STATUS = {
  progress: '有进展', waiting: '在等', blocked: '卡住了', done: '做完了', nothing: '没事可做',
  running: '在跑', interrupted: '被打断', timeout: '超时', failed: '没跑成', no_receipt: '没写回执',
};
const TURN_TONE = { progress: 'ok', waiting: 'queue', blocked: 'bad', done: 'ok', nothing: 'idle', running: 'live', interrupted: 'unsure', timeout: 'bad', failed: 'bad', no_receipt: 'unsure' };

/** 为什么叫醒（事件）→ 中文。事件带冒号的后半截（协议、编号）跟在后面。 */
const WAKE_REASONS = {
  'charter.signed': '授权书刚签字，做接管对账', 'runs.done': '实验跑完了', 'runs.trouble': '实验出状况',
  'gate.passed': '代批通过', 'gate.failed': '代批没过', approved: '你批了', 'user.answer': '你回答了红线问题',
  'user.veto': '你否决了一条决定', 'user.say': '你留了话', 'checks.failed': '每晚检查有失败', resume: '续上被打断的一轮',
  timer: '主管自己排的', heartbeat: '太久没动静，兜底叫醒', wake: '你点了现在叫醒',
};
export function wakeReason(reason) {
  const r = str(reason);
  if (!r) return '';
  const cut = r.indexOf(':');
  const head = cut < 0 ? r : r.slice(0, cut);
  const tail = cut < 0 ? '' : r.slice(cut + 1);
  const name = WAKE_REASONS[head];
  if (!name) return r;
  return tail ? `${name}（${tail}）` : name;
}

// ---------- 补齐形状 ----------

const EMPTY_ENGINE = {
  alive: false, paused: false, hold_ms: null, hold_reason: '', running: 0, max_parallel: null,
  turns_today: 0, turns_cap: null, cost_today_usd: null, model: '', effort: '', heartbeat_ms: null, migrated: true,
};

/** v2 迁移还没做时到处要说的那句话（做完之前引擎不驾驶任何项目，也签不了授权书）。 */
export const MIGRATE_HINT = '先做迁移：双击 autopilot/migrate.command';

function normProject(raw) {
  const p = obj(raw);
  const st = str(p.state);
  const turn = p.turn && typeof p.turn === 'object' ? obj(p.turn) : null;
  const last = p.last && typeof p.last === 'object' ? obj(p.last) : null;
  const wake = p.next_wake && typeof p.next_wake === 'object' ? obj(p.next_wake) : null;
  const today = obj(p.today);
  return {
    key: str(p.key),
    name: str(p.name || p.short || p.key),
    short: str(p.short || p.name || p.key),
    mode: p.mode === 'semi' ? 'semi' : 'auto',
    priority: toNumber(p.priority),
    signed: p.signed === true,
    charter_problem: p.charter_problem ? str(p.charter_problem) : '',
    state: st,
    tone: TONES.has(p.tone) ? p.tone : laneState(st).tone,
    headline: str(p.headline),
    waiting_on: p.waiting_on ? str(p.waiting_on) : '', // 主管说它在等什么（可以没有）
    station: p.station in STATION_INDEX ? p.station : null,
    turn: turn ? {
      id: turn.id ?? null, kind: str(turn.kind), reason: str(turn.reason),
      started_ms: parseLocalIso(turn.started_at), elapsed_s: toNumber(turn.elapsed_s), timeout_min: toNumber(turn.timeout_min),
    } : null,
    last: last ? {
      id: last.id ?? null, status: str(last.status), summary: str(last.summary),
      ended_ms: parseLocalIso(last.ended_at), cost_usd: toNumber(last.cost_usd),
    } : null,
    next_wake: wake && parseLocalIso(wake.at) != null ? { ms: parseLocalIso(wake.at), reason: str(wake.reason) } : null,
    asks: arr(p.asks).map(obj).filter((a) => a.id != null).map((a) => ({
      id: a.id, red_line: str(a.red_line), question: str(a.question), options: arr(a.options).map(str).filter(Boolean),
      recommend: a.recommend == null ? '' : str(a.recommend), why: str(a.why), created_ms: parseLocalIso(a.created_at),
      blocking: typeof a.blocking === 'boolean' ? a.blocking : null, // 看板没说就不写“挡不挡路”
    })),
    gates: arr(p.gates).map(obj).map((g) => ({
      id: g.id ?? null, kind: str(g.kind), subject: str(g.subject), policy: str(g.policy), status: str(g.status), round: toNumber(g.round),
    })),
    decisions: arr(p.decisions).map(obj).filter((d) => d.id != null).slice(0, 10).map((d) => ({
      id: d.id, at_ms: parseLocalIso(d.at), text: str(d.text), why: str(d.why), undo: str(d.undo), vetoed: d.vetoed === true,
    })),
    today: { turns: toNumber(today.turns) ?? 0, cost_usd: toNumber(today.cost_usd), decisions: toNumber(today.decisions) ?? 0 },
    demo: p.demo === true,
  };
}

/** /api/state 的 autopilot → 固定形状。known：服务器给没给这个字段（没给多半是小镇还是旧的进程）。 */
export function normalizeAutopilot(raw) {
  const known = !!raw && typeof raw === 'object';
  const a = obj(raw);
  if (a.enabled !== true) {
    return { enabled: false, known, demo: false, stale: false, generated_ms: null, engine: { ...EMPTY_ENGINE }, projects: [], pause: { all: false, keys: [] }, asks_open: 0, digest: null };
  }
  const e = obj(a.engine);
  const projects = arr(a.projects).filter((p) => p && typeof p === 'object' && p.key).map(normProject);
  // 优先级小的在前；一样的保持看板给的顺序
  projects.forEach((p, i) => { p._i = i; });
  projects.sort((x, y) => (x.priority ?? 999) - (y.priority ?? 999) || x._i - y._i);
  const asks = projects.reduce((n, p) => n + p.asks.length, 0);
  const pause = obj(a.pause); // 暂停文件现在的样子：点完马上看得到，不用等引擎下一拍
  return {
    enabled: true,
    known: true,
    demo: a.demo === true,
    stale: a.stale === true, // 看板文件写坏了或读不了：给的是上一份
    pause: { all: pause.all === true, keys: arr(pause.keys).map(str) },
    generated_ms: parseLocalIso(a.generated_at),
    engine: {
      alive: e.alive === true,
      paused: e.paused === true,
      hold_ms: parseLocalIso(e.hold_until),
      hold_reason: str(e.hold_reason),
      running: toNumber(e.running) ?? projects.filter((p) => p.state === 'running').length,
      max_parallel: toNumber(e.max_parallel),
      turns_today: toNumber(e.turns_today) ?? 0,
      turns_cap: toNumber(e.turns_cap),
      cost_today_usd: toNumber(e.cost_today_usd),
      model: str(e.model),
      effort: str(e.effort),
      heartbeat_ms: parseLocalIso(e.heartbeat_at),
      migrated: e.migrated !== false, // 只有明说 false 才算没迁移（老看板没有这个字段）
      demo: e.demo === true,
    },
    projects,
    asks_open: Math.max(toNumber(a.asks_open) ?? 0, asks),
    digest: a.digest && typeof a.digest === 'object' ? { date: str(a.digest.date) } : null,
  };
}

/**
 * GET /api/autopilot 的 charters[]（每份授权书签没签，引擎没跑也有）→ 固定形状。
 * unmigrated：服务器说签不了，原因是 v2 迁移还没做。
 */
export function normalizeCharters(raw) {
  return arr(raw).map(obj).filter((c) => c.key).map((c) => {
    const problem = c.problem ? str(c.problem) : '';
    const unmigrated = c.can_sign === false && /迁移/.test(problem);
    return {
      key: str(c.key), name: str(c.name || c.short || c.key), short: str(c.short || c.name || c.key),
      mode: c.mode === 'semi' ? 'semi' : 'auto', state: str(c.state), signed: c.signed === true,
      signed_ms: parseLocalIso(c.signed_at), sha256: str(c.sha256), problem: unmigrated ? '' : problem,
      can_sign: typeof c.can_sign === 'boolean' ? c.can_sign : null, unmigrated,
    };
  });
}

/**
 * 把“有授权书、看板上还没有”的项目补成车道（没签的写“没签”，签了的写“等引擎接手”），这样引擎没装、没跑的时候
 * 也看得到哪些项目等你签字。看板没说迁移做没做时，按授权书接口的说法补上。真实的看板一条不改。
 */
export function withCharters(board, charters) {
  const list = arr(charters);
  if (!list.length) return board;
  const have = new Set(board.projects.map((p) => p.key));
  const extra = list.filter((c) => !have.has(c.key)).map((c) => normProject({
    key: c.key, name: c.name, short: c.short, mode: c.mode, signed: c.signed, charter_problem: c.problem || null,
    state: c.signed ? 'waiting_engine' : 'unsigned', tone: 'idle',
    headline: c.signed ? '授权书签了，等引擎下一拍给它开车道' : c.unmigrated ? '授权书起草好了；迁移做完才能签' : '授权书起草好了，等你签字',
  }));
  const unmigrated = list.some((c) => c.unmigrated);
  return {
    ...board,
    projects: [...board.projects, ...extra],
    engine: { ...board.engine, migrated: board.enabled ? board.engine.migrated : !unmigrated },
  };
}

/** 登记里有、引擎没管的项目（没有授权书）：[{key, short, name, color}]。 */
export function unassignedProjects(board, pf) {
  const have = new Set(board.projects.map((p) => p.key));
  return arr(obj(pf).projects).filter((p) => p && p.key && !have.has(p.key))
    .map((p) => ({ key: str(p.key), short: str(p.short || p.name || p.key), name: str(p.name || p.short || p.key), color: str(p.color) }));
}

// 没有登记颜色的项目（演示的、还没进登记的）：按编号挑一个，同一个项目每次都一样
const FALLBACK_COLORS = ['#2a9d8f', '#e76f51', '#7b6fd6', '#d9a21b', '#3d8ee8', '#c7568f', '#5a9e3a', '#8d7355'];
export function laneColor(key, pf) {
  const p = arr(obj(pf).projects).find((x) => x && x.key === key);
  if (p && /^#[0-9a-fA-F]{6}$/.test(str(p.color))) return p.color;
  let h = 0;
  for (const ch of str(key)) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return FALLBACK_COLORS[h % FALLBACK_COLORS.length];
}

// ---------- 灵动岛 ----------

const hhmm = (ms) => {
  const d = new Date(ms);
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
};

/** 引擎灯：off 没装 / unmigrated 迁移没做 / dead 心跳停了 / paused 暂停 / hold 挂起到几点 / alive 活着。 */
export function engineState(board, now = Date.now()) {
  const e = board.engine;
  if (!board.enabled && e.migrated) return { state: 'off', label: '引擎没装', tip: '驾驶引擎还没装：点开看怎么装' };
  if (!e.migrated) return { state: 'unmigrated', label: '先做迁移', tip: `${MIGRATE_HINT}。做完之前引擎不驾驶任何项目，也签不了授权书` };
  if (!e.alive) return { state: 'dead', label: '引擎没在跑', tip: e.heartbeat_ms ? `最后一次心跳 ${fmtWhen(e.heartbeat_ms, now)}` : '没有心跳' };
  if (e.paused || board.pause.all) return { state: 'paused', label: '引擎已暂停', tip: '全部项目不再起新的一轮；在跑的那一轮会跑完' };
  if (e.hold_ms != null && e.hold_ms > now) return { state: 'hold', label: `挂起到 ${hhmm(e.hold_ms)}`, tip: e.hold_reason || '额度用完，到点接着做' };
  return { state: 'alive', label: '引擎运转中', tip: '每条车道有事就叫醒主管干一轮' };
}

/** 顶部胶囊要显示的东西。todoWait：待办里要你批的件数（引擎的红线问题另算）；answered：刚答过、引擎还没读走的问题数。 */
export function pulseModel(board, { todoWait = 0, answered = 0, now = Date.now() } = {}) {
  const eng = engineState(board, now);
  // 原来只数"这一刻有一轮在跑"的：两轮之间、代批审查时都是 0，看着像没开始（11-11 用户看到"全自动 0/3"）
  const count = (mode) => {
    const list = board.projects.filter((p) => p.mode === mode);
    return {
      total: list.length,
      moving: list.filter((p) => MOVING_STATES.has(p.state)).length,
      live: list.filter((p) => p.state === 'running' || p.gates.some((g) => g.status === 'reviewing')).length, // 这一刻有模型在干活：主管的一轮或代批的审查
      lanes: list.map((p) => `${redact(p.short)} ${laneState(p.state).label}`),
    };
  };
  const asks = Math.max(0, (board.enabled ? board.asks_open : 0) - (toNumber(answered) || 0));
  const you = asks + (toNumber(todoWait) || 0);
  return {
    engine: eng,
    auto: count('auto'),
    semi: count('semi'),
    asks,
    todoWait: toNumber(todoWait) || 0,
    you,
    alert: asks > 0 ? 'ask' : eng.state === 'dead' ? 'bad' : eng.state === 'unmigrated' ? 'setup' : null,
    demo: board.demo || board.projects.some((p) => p.demo),
  };
}

// ---------- 一条车道 ----------

const t = (x) => esc(redact(str(x)));
const mmss = (seconds) => {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? `${h}:${pad2(m)}:${pad2(s % 60)}` : `${pad2(m)}:${pad2(s % 60)}`;
};
export const fmtElapsed = mmss;

/** 这一轮已经跑了几秒：有开始时刻按时刻算，否则用看板里的 elapsed_s 加上看板生成以后过去的时间。 */
export function turnElapsed(turn, board, now = Date.now()) {
  if (!turn) return null;
  if (turn.started_ms != null) return Math.max(0, (now - turn.started_ms) / 1000);
  if (turn.elapsed_s == null) return null;
  return turn.elapsed_s + (board.generated_ms != null ? Math.max(0, (now - board.generated_ms) / 1000) : 0);
}

/**
 * 九工位迷你传送带。看板只说“现在在哪个工位”，所以：现在这一站亮（颜色跟状态灯走），它前面的画成走过，后面的空着；
 * 每一站到底做没做完看指挥室。只有 state 是 running 才有货在带子上走（会动的东西对应真在跑的一轮）。
 */
export function beltHtml(p) {
  const at = p.state === 'done' ? STATIONS.length : (p.station ? STATION_INDEX[p.station] : -1);
  const running = p.state === 'running' && at >= 0 && at < STATIONS.length;
  const cells = STATIONS.map((s, i) => {
    const pos = i < at ? 'past' : i === at ? 'now' : 'next';
    return `<span class="ap-st" data-s="${pos}"${pos === 'now' ? ` data-tone="${esc(p.tone)}"` : ''}><i></i><em>${esc(s.name)}</em></span>`;
  }).join('');
  const name = at >= STATIONS.length ? '做完了' : at >= 0 ? STATIONS[at].name : '还没上线';
  const label = at >= STATIONS.length ? '九个工位都走完了' : at >= 0 ? `九个工位，现在在第 ${at + 1} 站：${STATIONS[at].name}` : '九个工位，还不知道在哪一站';
  return `<span class="ap-belt" role="img" aria-label="${esc(label)}" title="${esc(`${label}。前面的画成走过，每一站做没做完看指挥室`)}" data-run="${running ? 1 : 0}" style="--at:${Math.max(0, Math.min(at, STATIONS.length - 1))}">
    <i class="ap-rail" aria-hidden="true"></i>${running ? '<i class="ap-flow" aria-hidden="true"><b></b></i>' : ''}${cells}</span><span class="ap-at" data-tone="${esc(p.tone)}">${esc(name)}</span>`;
}

function timerHtml(p, board, now) {
  if (p.state === 'running' && p.turn) {
    const el = turnElapsed(p.turn, board, now);
    const since = p.turn.started_ms != null ? p.turn.started_ms : (el != null ? now - el * 1000 : null);
    const cap = p.turn.timeout_min ? `上限 ${fmtDuration(p.turn.timeout_min * 60)}` : '';
    const why = wakeReason(p.turn.reason);
    return `<span class="ap-timer" data-tone="live" title="${t([`这一轮已经跑了多久${cap ? `（${cap}）` : ''}`, why ? `为什么叫醒：${why}` : ''].filter(Boolean).join('\n'))}">这一轮 <b${since != null ? ` data-ap-since="${Math.round(since)}"` : ''}>${el == null ? '—' : mmss(el)}</b></span>`;
  }
  if (p.state === 'held' && board.engine.hold_ms != null) {
    return `<span class="ap-timer" title="${t(`额度用完，挂起到 ${fmtWhen(board.engine.hold_ms, now)}，到点续上同一段会话`)}">恢复 <b data-countdown="${board.engine.hold_ms}">${esc(countdown(board.engine.hold_ms, now))}</b></span>`;
  }
  if (p.next_wake && ['scheduled', 'waiting_gate', 'waiting_user', 'failing'].includes(p.state)) {
    return `<span class="ap-timer" title="${t(`下一次叫醒：${fmtWhen(p.next_wake.ms, now)}${p.next_wake.reason ? `\n${p.next_wake.reason}` : ''}`)}">叫醒 <b data-countdown="${p.next_wake.ms}">${esc(countdown(p.next_wake.ms, now))}</b></span>`;
  }
  return '';
}

export const fmtCountdownTo = (ms, now = Date.now()) => countdown(ms, now);

function countdown(ms, now) {
  const s = Math.round((ms - now) / 1000);
  if (s <= 0) return '到点了';
  if (s >= 86400) return fmtDuration(s);
  return `${pad2(Math.floor(s / 3600))}:${pad2(Math.floor((s % 3600) / 60))}:${pad2(s % 60)}`;
}

/** 轨道岛里的一行（收起的样子）。ctx：{board, color, now, open}。 */
export function laneRowHtml(p, { board, color, now = Date.now(), open = false, answered = null } = {}) {
  const st = laneState(p.state);
  const mode = MODES[p.mode];
  const waitGates = p.gates.filter(gateWaitsUser).length;
  const asks = p.asks.filter((a) => !(answered && answered.has(String(a.id)))).length; // 刚答过、引擎还没读走的不再算
  const badges = [
    asks ? `<span class="ap-badge is-ask" title="${esc(`${asks} 个红线问题等你回答`)}">${icon('hand')}等你答 ${asks}</span>` : '',
    waitGates ? `<span class="ap-badge is-ask" title="${esc(`${waitGates} 道关卡等你批`)}">${icon('gate')}等你批 ${waitGates}</span>` : '',
    !p.signed ? `<span class="ap-badge is-sign" title="授权书还没签字，引擎不会动这个项目">${icon('seal')}待签字</span>` : '',
  ].join('');
  const cost = p.today.cost_usd == null ? '' : ` · ${fmtUsd(p.today.cost_usd)}`;
  const headline = p.headline || (p.last && p.last.summary) || '';
  return `<div class="ap-row" role="button" tabindex="0" aria-expanded="${open ? 'true' : 'false'}" data-ap-row="${esc(p.key)}" data-state="${esc(p.state)}" data-tone="${esc(p.tone)}" style="--pc:${safeColor(color)}" aria-label="${t(`${p.name}：${mode.label}，${st.label}`)}">
    <div class="ap-l1">
      <i class="ap-dot" aria-hidden="true"></i><b class="ap-name" title="${t(p.name)}">${t(p.short)}</b>
      <span class="ap-mode" data-mode="${p.mode}" title="${esc(`${mode.label}：${mode.blurb}`)}">${icon(mode.icon)}${esc(mode.label)}</span>${p.demo ? '<span class="demo-tag">演示</span>' : ''}
      <span class="ap-state" data-tone="${esc(p.tone)}"><i class="cr-lamp" data-tone="${esc(p.tone)}" aria-hidden="true"></i>${esc(st.label)}</span>
    </div>
    <div class="ap-l2">${beltHtml(p)}${timerHtml(p, board, now)}</div>
    ${headline ? `<div class="ap-headline" title="${t(headline)}">${t(headline)}</div>` : ''}
    ${p.waiting_on ? `<div class="ap-waiting" title="${t(`主管说它在等：${p.waiting_on}`)}">${icon('hourglass')}<span>在等 ${t(p.waiting_on)}</span></div>` : ''}
    <div class="ap-meta">${p.signed || p.today.turns ? `<span title="今天跑了几轮、花了多少（引擎自己记的）">今天 ${esc(p.today.turns)} 轮${esc(cost)}</span>` : ''}${badges}<span class="ap-chev" aria-hidden="true"></span></div>
  </div>`;
}

// ---------- 点开一行：红线问题、关卡、动作、AI 自定的决定、授权书 ----------

function askHtml(a, p, ui, now) {
  const pending = ui.pendingAsks.get(String(a.id));
  if (pending) {
    return `<div class="ap-ask is-sent" data-ask="${esc(a.id)}">
      <div class="ap-ask-head"><span class="ap-redline">${icon('warn')}红线 · ${t(redLineName(a.red_line))}</span></div>
      <div class="ap-ask-q">${t(a.question)}</div>
      <div class="ap-sent">${icon('check')}<span>已回答“${t(pending.option)}”${pending.note ? `，补充：${t(pending.note)}` : ''}。引擎下一拍叫醒主管，由它记进项目文档并照做。</span></div>
    </div>`;
  }
  const pick = ui.picks.get(String(a.id)) ?? null;
  const note = ui.drafts.get(`note:${a.id}`) || '';
  const opts = a.options.map((o, i) => {
    const rec = a.recommend && o === a.recommend;
    return `<button type="button" class="ap-opt${rec ? ' is-rec' : ''}" role="radio" aria-checked="${pick === o ? 'true' : 'false'}" data-ap-pick="${esc(a.id)}" data-opt="${i}"><span>${t(o)}</span>${rec ? '<em>推荐</em>' : ''}</button>`;
  }).join('');
  const free = !a.options.length;
  const ready = free ? !!note.trim() : pick != null;
  return `<div class="ap-ask${a.blocking ? ' is-blocking' : ''}" data-ask="${esc(a.id)}">
    <div class="ap-ask-head"><span class="ap-redline">${icon('warn')}红线 · ${t(redLineName(a.red_line))}</span>${a.blocking === true ? '<span class="ap-blocking" title="主管卡在这件事上，答了才往下走">挡着路</span>' : a.blocking === false ? '<span class="muted" title="主管先做别的，不耽误">不挡路</span>' : ''}${a.created_ms != null ? `<span class="ap-when">${esc(fmtWhen(a.created_ms, now))} 问的</span>` : ''}</div>
    <div class="ap-ask-q">${t(a.question)}</div>
    ${a.why ? `<div class="ap-ask-why"><b>主管的理由</b>${t(a.why)}</div>` : ''}
    ${opts ? `<div class="ap-opts" role="radiogroup" aria-label="选项">${opts}</div>` : ''}
    <textarea class="ap-input ap-note" rows="1" data-ap-draft="note:${esc(a.id)}" placeholder="${free ? '写下你的决定' : '补充说明（可以不写）'}" aria-label="${free ? '你的决定' : '补充说明'}">${esc(note)}</textarea>
    <div class="ap-ask-foot"><span class="ap-hint">${a.recommend && !free ? '推荐只是主管的建议，定的是你。' : ''}提交后写进引擎的收件箱，下一拍生效。</span><button type="button" class="btn ap-go" data-ap-answer="${esc(a.id)}"${ready ? '' : ' disabled'}>${icon('send')}<span>提交回答</span></button></div>
  </div>`;
}

function gateHtml(g) {
  const wait = gateWaitsUser(g);
  const status = GATE_STATUS[g.status] || g.status || '—';
  const who = GATE_WHO[g.policy] || '';
  const closed = GATE_CLOSED.has(g.status);
  const tone = wait ? 'wait' : closed ? (['passed', 'approved'].includes(g.status) ? 'ok' : 'bad') : 'queue';
  const text = wait ? '等你批' : [who, status].filter(Boolean).join(' · ');
  return `<li class="ap-gate" data-tone="${tone}">
    <span class="ap-gate-kind">${icon('gate')}${t(GATE_KINDS[g.kind] || g.kind || '关卡')}</span>
    ${g.subject ? `<code>${t(g.subject)}</code>` : ''}
    <span class="ap-gate-st">${esc(text)}${g.round != null && !closed && !wait ? ` · 第 ${esc(g.round)} 轮` : ''}</span>
    ${wait ? `<button type="button" class="chip-btn" data-todo-open="" title="在待办的审批台里看内容、点批准（要配对过的浏览器）">${icon('todo')}去审批台</button>` : ''}
  </li>`;
}

function decisionHtml(d, p, ui, now) {
  const vetoed = d.vetoed || ui.pendingVetos.has(String(d.id));
  const opening = ui.vetoOpen === String(d.id) && !vetoed;
  const note = ui.drafts.get(`veto:${d.id}`) || '';
  return `<li class="ap-dec${vetoed ? ' is-vetoed' : ''}" data-dec="${esc(d.id)}">
    <div class="ap-dec-top">
      <span class="ap-when">${d.at_ms != null ? esc(fmtWhen(d.at_ms, now)) : ''}</span>
      <span class="ap-dec-text">${t(d.text)}</span>
      ${vetoed ? `<span class="ap-vetoed">${d.vetoed ? '已否决' : '否决已提交'}</span>` : opening ? '' : `<button type="button" class="chip-btn ap-veto-open" data-ap-veto-open="${esc(d.id)}" title="否决这条 AI 自定的决定（要写一句为什么）">${icon('undo')}否决</button>`}
    </div>
    ${d.why || d.undo ? `<div class="ap-dec-why">${d.why ? `<span><b>为什么</b>${t(d.why)}</span>` : ''}${d.undo ? `<span><b>怎么撤</b>${t(d.undo)}</span>` : ''}</div>` : ''}
    ${opening ? `<div class="ap-veto">
      <input class="ap-input" type="text" maxlength="300" data-ap-draft="veto:${esc(d.id)}" value="${esc(note)}" placeholder="为什么否决（要写一句，主管会照着改）" aria-label="否决的说明">
      <button type="button" class="btn cr-danger" data-ap-veto="${esc(d.id)}"${note.trim() ? '' : ' disabled'}>确认否决</button>
      <button type="button" class="btn ghost" data-ap-veto-cancel>算了</button>
    </div>` : ''}
  </li>`;
}

function charterLineHtml(p, ui, now) {
  const info = ui.charters.get(p.key);
  if (p.signed && !p.charter_problem) {
    const when = info && info.signed_ms != null ? ` · 签于 ${fmtWhen(info.signed_ms, now)}` : '';
    return `<div class="ap-charter-line" data-signed="1">${icon('seal')}<span>授权书<b>已签字</b>${esc(when)}</span><button type="button" class="chip-btn" data-ap-charter="${esc(p.key)}">查看</button></div>`;
  }
  if (ui.migrated === false) { // 迁移没做：签不了，按钮置灰并写明原因；内容还能看
    return `<div class="ap-charter-line" data-signed="0">${icon('seal')}<span>授权书还没签字。<b class="warn-text">${esc(MIGRATE_HINT)}</b>，做完才能签。</span><button type="button" class="chip-btn" data-ap-charter="${esc(p.key)}">先看内容</button><button type="button" class="btn btn-warn" disabled title="${esc(`${MIGRATE_HINT}，做完才能签授权书`)}">${icon('pen')}<span>签字</span></button></div>`;
  }
  return `<div class="ap-charter-line" data-signed="0">${icon('seal')}<span>${p.charter_problem ? `授权书有问题：${t(p.charter_problem)}` : '授权书还没签字：签了引擎才会开这条车道'}</span><button type="button" class="btn btn-warn" data-ap-charter="${esc(p.key)}">${icon('pen')}<span>看授权书并签字</span></button></div>`;
}

/** 点开一行以后的详情。ui：{picks, drafts, pendingAsks, pendingVetos, vetoOpen, charters, pausing, rooms, canView}。 */
export function laneDetailHtml(p, { board, ui, now = Date.now() } = {}) {
  const parts = [];
  if (p.asks.length) {
    parts.push(`<section class="ap-sec ap-sec-asks"><h4 class="ap-sec-title">${icon('hand')}等你回答的红线问题<span class="count" data-hot="1">${p.asks.length}</span></h4>${p.asks.map((a) => askHtml(a, p, ui, now)).join('')}</section>`);
  }
  // 这一轮和上一轮
  const turnBits = [];
  if (p.state === 'running' && p.turn) {
    turnBits.push(`<div class="ap-turnline" data-tone="live"><b>这一轮${p.turn.id != null ? ` #${esc(p.turn.id)}` : ''}</b><span>${p.turn.reason ? `叫醒它的是：${t(wakeReason(p.turn.reason))}` : '在跑'}${p.turn.timeout_min ? ` · 上限 ${esc(fmtDuration(p.turn.timeout_min * 60))}` : ''}</span></div>`);
  }
  if (p.last) {
    const meta = [p.last.ended_ms != null ? fmtWhen(p.last.ended_ms, now) : '', TURN_STATUS[p.last.status] || p.last.status, p.last.cost_usd != null ? fmtUsd(p.last.cost_usd) : ''].filter(Boolean).join(' · ');
    turnBits.push(`<div class="ap-turnline" data-tone="${esc(TURN_TONE[p.last.status] || 'idle')}"><b>上一轮${p.last.id != null ? ` #${esc(p.last.id)}` : ''}</b><span>${esc(meta)}${p.last.summary ? `<br>${t(p.last.summary)}` : ''}</span></div>`);
  }
  if (p.waiting_on) turnBits.push(`<div class="ap-turnline" data-tone="queue"><b>在等</b><span>${t(p.waiting_on)}</span></div>`);
  if (p.next_wake && p.state !== 'running') {
    turnBits.push(`<div class="ap-turnline"><b>下一次</b><span>${esc(fmtWhen(p.next_wake.ms, now))} 叫醒${p.next_wake.reason ? `：${t(p.next_wake.reason)}` : ''}</span></div>`);
  }
  if (turnBits.length) parts.push(`<section class="ap-sec">${turnBits.join('')}</section>`);

  if (p.gates.length) {
    parts.push(`<section class="ap-sec"><h4 class="ap-sec-title">${icon('gate')}关卡<span class="count">${p.gates.length}</span></h4><ul class="ap-gates">${p.gates.map(gateHtml).join('')}</ul></section>`);
  }

  // 你能做的：留话、叫醒、暂停
  const paused = ui.pausing.has(p.key) ? ui.pausing.get(p.key) : (p.state === 'paused' || board.pause.keys.includes(p.key));
  const say = ui.drafts.get(`say:${p.key}`) || '';
  const canDrive = p.signed && !p.charter_problem;
  parts.push(`<section class="ap-sec ap-sec-acts">
    <div class="ap-say">
      <input class="ap-input" type="text" maxlength="500" data-ap-draft="say:${esc(p.key)}" value="${esc(say)}" placeholder="给主管留一句话，比如“先做消融”" aria-label="给主管留话"${canDrive ? '' : ' disabled'}>
      <button type="button" class="btn" data-ap-say="${esc(p.key)}"${canDrive && say.trim() ? '' : ' disabled'} title="写进引擎的收件箱，下一拍叫醒主管">${icon('send')}<span>留话</span></button>
    </div>
    <div class="ap-acts">
      <button type="button" class="chip-btn" data-ap-wake="${esc(p.key)}"${canDrive && p.state !== 'running' ? '' : ' disabled'} title="${p.state === 'running' ? '这一轮正在跑' : '不等定时，现在就叫醒主管干一轮'}">${icon('bell')}现在叫醒</button>
      <button type="button" class="chip-btn ap-pause" role="switch" aria-checked="${paused ? 'true' : 'false'}" data-ap-pause="${esc(p.key)}"${canDrive ? '' : ' disabled'} title="暂停只是不再起新的一轮：在跑的那一轮会跑完，服务器上的作业不归它管">${icon(paused ? 'play' : 'pause')}${paused ? '恢复这条线' : '暂停这条线'}</button>
      ${ui.canView(p.key) ? `<button type="button" class="chip-btn" data-control-open="${esc(p.key)}" title="指挥室：每个工位谁在做、依据是什么">${icon('target')}进指挥室</button>` : ''}
      ${ui.hasRoom(p.key) ? `<button type="button" class="chip-btn" data-chat="${esc(p.key)}" title="在这个项目的对话亭里和 Claude 对话">${icon('chat')}对话</button>` : ''}
      ${ui.canView(p.key) ? `<button type="button" class="chip-btn" data-ap-view="${esc(p.key)}" title="镜头飞到这个项目的街区">${icon('map')}看街区</button>` : ''}
    </div>
  </section>`);

  if (p.decisions.length) {
    parts.push(`<section class="ap-sec"><h4 class="ap-sec-title">${icon('spark')}AI 自定的决定<span class="count">${p.decisions.length}</span><span class="sec-hint">最近 10 条 · 不是你批的，可以事后否决</span></h4><ul class="ap-decs">${p.decisions.map((d) => decisionHtml(d, p, ui, now)).join('')}</ul></section>`);
  } else if (p.signed) {
    parts.push(`<section class="ap-sec"><h4 class="ap-sec-title">${icon('spark')}AI 自定的决定<span class="count">0</span></h4><p class="ap-empty">还没有。红线以外的事主管自己定，定了会列在这里，你可以事后否决。</p></section>`);
  }

  parts.push(`<section class="ap-sec">${charterLineHtml(p, ui, now)}</section>`);
  return parts.join('');
}

// ---------- 灵动岛（顶部主浮岛）：轮播“正在发生的事”、有红线问题时把问题摆上来 ----------

/**
 * 岛上轮播的句子：只用看板和登记里有的东西，一件事一句；没有就照实说引擎没装、没在跑，不编内容。
 * 返回 [{key, tone, demo, html, text}]。html 里的计时带 data-ap-since / data-countdown，hud/tracks.js 每秒改字；text 是给悬停提示的纯文字。
 * - known：服务器的快照到了没有（没到只说“正在读”）。
 * - answered：刚答过、引擎还没读走的问题编号（Set）；skipAsk：这一个问题已经摊在岛上了，不再滚。
 * - deadline：{label, days_left, q, qText}，最近的一个大截止（没有传 null）；todoWait：待办里要你批的件数。
 * 心跳停了的时候不滚“哪条车道在跑”：那是引擎最后写的看板，不是这一刻的事。
 */
export function islandLines(board, { now = Date.now(), known = true, answered = null, skipAsk = null, deadline = null, todoWait = 0 } = {}) {
  const out = [];
  // bits：字符串（服务器来的字，先藏隐私再转义），或者 {html, text}（自己拼的计时）
  const push = (key, tone, who, bits, demo = false) => {
    const list = bits.filter(Boolean).map((b) => (typeof b === 'string' ? { html: t(b), text: redact(b) } : b));
    out.push({
      key, tone, demo: demo === true,
      html: `${who ? `<b class="pn-who">${t(who)}</b>${list.length ? '<i class="pn-sep" aria-hidden="true">·</i>' : ''}` : ''}${list.map((b) => `<span class="pn-bit">${b.html}</span>`).join('<i class="pn-sep" aria-hidden="true">·</i>')}`,
      text: [who ? redact(who) : '', ...list.map((b) => b.text)].filter(Boolean).join(' · '),
    });
  };
  // 岛上写“还有多久”（每秒在走），悬停提示里写“几点”（after 开头那个“后”字去掉）
  const until = (ms, after) => ({ html: `<b data-countdown="${ms}">${esc(countdown(ms, now))}</b>${after ? ` ${esc(after)}` : ''}`, text: `${fmtWhen(ms, now)}${after ? ` ${after.replace(/^后/, '')}` : ''}` });
  if (!known) {
    push('loading', 'idle', '', ['正在读引擎的看板…']);
    return out;
  }
  const e = board.engine;
  const eng = engineState(board, now);
  const demoAll = board.demo === true && e.demo === true;

  // 1) 等你回答的红线问题（挡着路的在前）
  const asks = [];
  for (const p of board.projects) for (const a of p.asks) if (!(answered && answered.has(String(a.id))) && String(a.id) !== String(skipAsk)) asks.push({ p, a });
  asks.sort((x, y) => (y.a.blocking === true) - (x.a.blocking === true));
  for (const { p, a } of asks) push(`ask:${a.id}`, 'wait', p.short, [`红线 · ${redLineName(a.red_line)}`, a.question, '等你回答'], p.demo);

  // 2) 引擎自己不正常：没装、迁移没做、心跳停了、暂停、额度挂起
  if (eng.state === 'off') push('engine', 'idle', '', ['驾驶引擎还没装', '点开看怎么装']);
  else if (eng.state === 'unmigrated') push('engine', 'wait', '', [MIGRATE_HINT, '做完之前引擎不驾驶任何项目']);
  else if (eng.state === 'dead') push('engine', 'bad', '', ['引擎没在跑', e.heartbeat_ms ? `最后一次心跳 ${fmtWhen(e.heartbeat_ms, now)}` : '没有心跳', '下面是它最后写的看板'], demoAll);
  else if (eng.state === 'paused') push('engine', 'idle', '', ['引擎已暂停', '不再起新的一轮，在跑的那一轮会跑完'], demoAll);
  else if (eng.state === 'hold') push('engine', 'wait', '', [e.hold_reason || '额度用完了', '所有车道挂起', until(e.hold_ms, '后续上同一段会话')], demoAll);
  if (board.enabled && board.stale) push('stale', 'unsure', '', ['看板文件这会儿读不了', '显示的是上一份']);

  // 3) 每条车道一句：哪个项目在哪一站、这一轮跑了多久、还有多久叫醒
  const beating = ['alive', 'hold', 'paused'].includes(eng.state);
  const order = { running: 0, waiting_gate: 1, failing: 2, waiting_user: 3, scheduled: 4, held: 5, paused: 6, done: 7 };
  const lanes = beating ? board.projects.filter((p) => p.state in order).sort((x, y) => order[x.state] - order[y.state]) : [];
  for (const p of lanes) {
    const st = p.station ? STATIONS[STATION_INDEX[p.station]].name : '';
    const key = `lane:${p.key}`;
    if (p.state === 'running') {
      const el = turnElapsed(p.turn, board, now);
      const since = p.turn && p.turn.started_ms != null ? p.turn.started_ms : (el != null ? now - el * 1000 : null);
      const lap = `这一轮${p.turn && p.turn.id != null ? ` #${p.turn.id}` : ''}`;
      push(key, 'live', p.short, [st, el == null
        ? `${lap} 在跑`
        : { html: `${esc(lap)} 已跑 <b${since != null ? ` data-ap-since="${Math.round(since)}"` : ''}>${mmss(el)}</b>`, text: `${lap} 已跑 ${mmss(el)}` }, p.headline], p.demo);
    } else if (p.state === 'waiting_gate') {
      const g = p.gates.find((x) => x.status === 'reviewing') || p.gates.find((x) => !GATE_CLOSED.has(x.status));
      push(key, 'queue', p.short, [st, g ? `${GATE_KINDS[g.kind] || g.kind || '关卡'} ${g.status === 'reviewing' ? '代批审查中' : (GATE_STATUS[g.status] || '排着')}${g.round ? `（第 ${g.round} 轮）` : ''}` : '代批审查中'], p.demo);
    } else if (p.state === 'failing') {
      push(key, 'bad', p.short, [st, '连续没跑成', p.next_wake ? until(p.next_wake.ms, '后再试') : '', p.headline], p.demo);
    } else if (p.state === 'waiting_user') {
      const gates = p.gates.filter(gateWaitsUser);
      if (!p.asks.length) push(key, 'wait', p.short, [st, gates.length ? `${GATE_KINDS[gates[0].kind] || '关卡'} 等你批` : '等你', p.headline], p.demo);
    } else if (p.state === 'scheduled') {
      push(key, 'ok', p.short, [st, p.next_wake ? until(p.next_wake.ms, '后叫醒') : '排着下一轮', p.waiting_on ? (/^(在)?等/.test(p.waiting_on) ? p.waiting_on : `在等 ${p.waiting_on}`) : p.headline], p.demo);
    } else if (p.state === 'held') {
      if (eng.state !== 'hold') push(key, 'idle', p.short, [st, '挂起', e.hold_ms != null ? until(e.hold_ms, '后恢复') : ''], p.demo); // 引擎那一句已经说了“所有车道挂起”
    } else if (p.state === 'paused') {
      push(key, 'idle', p.short, [st, '已暂停', '不再起新的一轮'], p.demo);
    } else {
      push(key, 'ok', p.short, ['九个工位都走完了'], p.demo);
    }
  }

  // 4) 没签的授权书（引擎不会动这些项目）
  const unsigned = board.projects.filter((p) => !p.signed);
  if (unsigned.length) push('unsigned', 'idle', '', [`${unsigned.length} 份授权书等你签字`, unsigned.map((p) => p.short).join('、')], unsigned.every((p) => p.demo));

  // 5) 最近的一个大截止；日期没核实的照样带问号
  if (deadline && deadline.days_left != null) {
    const d = toNumber(deadline.days_left);
    const left = d === 0 ? '就是今天' : d === 1 ? '明天' : `还有 ${d} 天`;
    push('deadline', d <= 3 ? 'wait' : 'idle', '', ['最近的截止', deadline.label, `${left}${deadline.q ? '?' : ''}`, deadline.q ? deadline.qText : '']);
  }

  // 6) 待办里要你批的
  if (toNumber(todoWait) > 0) push('todo', 'wait', '', [`待办里 ${toNumber(todoWait)} 件要你批`]);

  // 7) 引擎今天的账（活着才写）
  if (board.enabled && eng.state === 'alive') {
    push('today', lanes.some((p) => p.state === 'running') ? 'live' : 'ok', '', [
      lanes.length ? '' : '引擎运转中，现在没有车道在动',
      `今天 ${e.turns_today}${e.turns_cap ? `/${e.turns_cap}` : ''} 轮`,
      e.cost_today_usd != null ? `花费 ${fmtUsd(e.cost_today_usd)}` : '',
      e.max_parallel ? `同时 ${e.running}/${e.max_parallel}` : '',
    ], demoAll);
  }
  return out;
}

/**
 * 岛上摊开的一个红线问题：红线的种类、哪个项目、问题、主管的理由、选项。选了再点“提交回答”——
 * 和轨道岛点开一行里的是同一份界面状态（ui.picks）、同一个提交动作（tracks.js 的 answer，走 POST /api/autopilot/answer，要配对）。
 * 没有选项的问题要你自己写：岛上不放输入框，按钮带你去那一行写。more：除了这一个还有几个没答。
 */
export function islandAskHtml(a, p, ui, { now = Date.now(), more = 0, pairHtml = '' } = {}) {
  const pick = ui.picks.get(String(a.id)) ?? null;
  const note = str(ui.drafts.get(`note:${a.id}`)).trim();
  const free = !a.options.length;
  const mode = MODES[p.mode];
  const opts = a.options.map((o, i) => {
    const rec = a.recommend && o === a.recommend;
    return `<button type="button" class="ap-opt${rec ? ' is-rec' : ''}" role="radio" aria-checked="${pick === o ? 'true' : 'false'}" data-ap-pick="${esc(a.id)}" data-opt="${i}"><span>${t(o)}</span>${rec ? '<em>推荐</em>' : ''}</button>`;
  }).join('');
  return `<div class="pulse-ask-card${a.blocking ? ' is-blocking' : ''}" data-ask="${esc(a.id)}">
    <div class="ap-ask-head"><span class="ap-redline">${icon('warn')}红线 · ${t(redLineName(a.red_line))}</span><b class="pulse-ask-who" title="${t(p.name)}">${t(p.short)}</b><span class="ap-mode" data-mode="${p.mode}" title="${esc(`${mode.label}：${mode.blurb}`)}">${icon(mode.icon)}${esc(mode.label)}</span>${p.demo ? '<span class="demo-tag">演示</span>' : ''}${a.blocking === true ? '<span class="ap-blocking" title="主管卡在这件事上，答了才往下走">挡着路</span>' : a.blocking === false ? '<span class="muted" title="主管先做别的，不耽误">不挡路</span>' : ''}${a.created_ms != null ? `<span class="ap-when">${esc(fmtWhen(a.created_ms, now))} 问的</span>` : ''}</div>
    <div class="ap-ask-q">${t(a.question)}</div>
    ${a.why ? `<div class="ap-ask-why" title="${t(a.why)}"><b>主管的理由</b>${t(a.why)}</div>` : ''}
    ${opts ? `<div class="ap-opts" role="radiogroup" aria-label="选项">${opts}</div>` : ''}
    ${note && !free ? `<div class="pulse-ask-note"><b>你的补充</b>${t(note)}</div>` : ''}
    ${pairHtml}
    <div class="ap-ask-foot">
      <span class="ap-hint">${a.recommend && !free ? '推荐只是主管的建议，定的是你。' : ''}${free ? '这一题没有选项，要你自己写。' : '提交后写进引擎的收件箱，下一拍生效。'}${more > 0 ? `另有 ${more} 个红线问题等你。` : ''}</span>
      <button type="button" class="btn ghost" data-island-later="${esc(a.id)}" title="先收成一行，问题还在等你：点“待你”或者这条车道随时回来">先收起</button>
      <button type="button" class="btn${free ? ' ap-go' : ' ghost'}" data-island-more="${esc(p.key)}" title="打开轨道大盘里这个项目那一行：补充说明、关卡、最近的决定都在那里">${icon(free ? 'pen' : 'rails')}<span>${free ? '去写回答' : (note ? '改补充说明' : '补充说明')}</span></button>
      ${free ? '' : `<button type="button" class="btn ap-go" data-ap-answer="${esc(a.id)}"${pick != null ? '' : ' disabled'}>${icon('send')}<span>提交回答</span></button>`}
    </div>
  </div>`;
}

// ---------- 轨道岛顶上的引擎一行 ----------

export function engineStripHtml(board, { now = Date.now(), pausingAll = null } = {}) {
  const eng = engineState(board, now);
  const e = board.engine;
  const paused = pausingAll == null ? (e.paused || board.pause.all) : pausingAll;
  const kv = [];
  kv.push(`<span title="今天引擎一共起了几轮 / 一天的上限">今天 <b>${esc(e.turns_today)}</b>${e.turns_cap ? `/${esc(e.turns_cap)}` : ''} 轮</span>`);
  if (e.cost_today_usd != null) kv.push(`<span title="引擎今天的模型花费">花费 <b>${esc(fmtUsd(e.cost_today_usd))}</b></span>`);
  if (e.max_parallel) kv.push(`<span title="同时在跑的轮数 / 上限">同时 <b>${esc(e.running)}</b>/${esc(e.max_parallel)}</span>`);
  if (e.model || e.effort) kv.push(`<span class="ap-engine-model" title="每一轮用的模型和推理强度（autopilot/policy.json）">${t([e.model, e.effort].filter(Boolean).join(' · '))}</span>`);
  const notes = [];
  if (!e.migrated) notes.push(`<div class="ap-engine-note" data-level="setup">${icon('wrench')}<span><b>${esc(MIGRATE_HINT)}</b>。迁移做完之前引擎不驾驶任何项目，也签不了授权书；下面的项目先照看板摆着。</span></div>`);
  if (board.stale) notes.push(`<div class="ap-engine-note">${icon('warn')}<span>看板文件这会儿读不了，下面是上一份。</span></div>`);
  if (eng.state === 'dead' || (!e.alive && !e.migrated)) notes.push(`<div class="ap-engine-note" data-level="bad">${icon('warn')}<span>引擎的心跳停了${e.heartbeat_ms ? `（最后一次 ${esc(fmtWhen(e.heartbeat_ms, now))}）` : ''}。launchd 会把它拉起来；一直不回来，在终端运行 <code>python3 autopilot/engine.py doctor</code>。下面是它最后写的看板。</span></div>`);
  if (eng.state === 'hold') notes.push(`<div class="ap-engine-note">${icon('hourglass')}<span>${t(e.hold_reason || '额度用完了')}：所有车道挂起，<b data-countdown="${e.hold_ms}">${esc(countdown(e.hold_ms, now))}</b> 后续上同一段会话。</span></div>`);
  if (eng.state === 'paused') notes.push(`<div class="ap-engine-note">${icon('pause')}<span>全部暂停着：不再起新的一轮，在跑的那一轮会跑完。服务器上的作业不归它管。</span></div>`);
  const turnsFrac = e.turns_cap ? Math.min(1, e.turns_today / e.turns_cap) : null;
  return `<div class="ap-engine" data-state="${eng.state}">
    <div class="ap-engine-main"><span class="pulse-lamp" data-state="${eng.state}" aria-hidden="true"></span><b class="ap-engine-label">${esc(eng.label)}</b>${e.demo ? '<span class="demo-tag">演示</span>' : ''}<span class="ap-engine-kv">${kv.join('')}</span></div>
    ${turnsFrac == null ? '' : `<div class="bar thin ap-engine-bar" data-level="${turnsFrac >= 1 ? 'bad' : turnsFrac >= 0.8 ? 'warn' : 'ok'}" title="今天的轮次用了 ${Math.round(turnsFrac * 100)}%"><i style="width:${(turnsFrac * 100).toFixed(1)}%"></i></div>`}
    ${notes.join('')}
    <div class="ap-engine-acts">
      <button type="button" class="chip-btn" data-ap-digest title="今天的摘要和最近 30 轮">${icon('receipt')}今日摘要</button>
      <button type="button" class="chip-btn ap-pause" role="switch" aria-checked="${paused ? 'true' : 'false'}" data-ap-pause="all" title="全部暂停：所有项目不再起新的一轮（在跑的跑完）">${icon(paused ? 'play' : 'pause')}${paused ? '全部恢复' : '全部暂停'}</button>
    </div>
  </div>`;
}

/** 引擎没装时轨道岛里的说明。known 为假：服务器根本没给引擎的字段（小镇还是旧的进程）。 */
export function installNoteHtml(board) {
  const cmd = 'python3 autopilot/engine.py install';
  const unmigrated = !board.engine.migrated;
  return `<div class="ap-install"${unmigrated ? ' data-setup="1"' : ''}>
    <div class="ap-install-head"><span class="pulse-lamp" data-state="${unmigrated ? 'unmigrated' : 'off'}" aria-hidden="true"></span><b>${unmigrated ? esc(MIGRATE_HINT) : '驾驶引擎还没装'}</b></div>
    ${unmigrated ? '<p>迁移做完之前签不了授权书，引擎也不驾驶任何项目。做完以后回到这里，给下面的项目签字。</p>' : ''}
    <p>${unmigrated ? '引擎' : ''}装好以后，签过授权书的项目各开一条车道：有事就叫醒主管干一轮，这里看每条线做到哪一步、有没有断、等不等你。</p>
    <p>在终端运行 <code>${esc(cmd)}</code>，或者双击 <code>autopilot/migrate.command</code> 做完迁移。</p>
    <div class="cmd"><code>${esc(cmd)}</code><button type="button" class="copy-btn" data-copy="${esc(cmd)}" title="复制命令">${icon('copy')}<span>复制</span></button></div>
    ${board.known ? '' : '<p class="muted">小镇服务器还没给引擎的数据：装完以后重启一次小镇再看。</p>'}
  </div>`;
}

export function unassignedHtml(list, { rooms = [], canView = () => true } = {}) {
  if (!list.length) return '<p class="ap-empty">登记里的项目都接上引擎了。</p>';
  const hasRoom = (key) => rooms.some((r) => r && r.key === key);
  return `<ul class="ap-off-list">${list.map((p) => `<li style="--pc:${safeColor(p.color)}">
    <i class="ap-dot" aria-hidden="true"></i><b title="${t(`${p.name}：没有授权书，引擎不管它`)}">${t(p.short)}</b>
    ${canView(p.key) ? `<button type="button" class="chip-btn" data-control-open="${esc(p.key)}" title="指挥室里看它做到哪一步">${icon('target')}进度</button>` : ''}
    ${hasRoom(p.key) ? `<button type="button" class="chip-btn" data-chat="${esc(p.key)}">${icon('chat')}对话</button>` : ''}
  </li>`).join('')}</ul>`;
}

// ---------- 今日摘要和最近 30 轮 ----------

export function normalizeTurns(raw) {
  return arr(raw).map(obj).filter((x) => x.id != null).slice(0, 30).map((x) => ({
    id: x.id, project: str(x.project), kind: str(x.kind), reason: str(x.reason), status: str(x.status),
    started_ms: parseLocalIso(x.started_at), ended_ms: parseLocalIso(x.ended_at), cost_usd: toNumber(x.cost_usd), summary: str(x.summary),
    demo: x.demo === true,
  }));
}

const TURN_KINDS = { director: '主管', review: '审查', receipt: '补回执', audit: '审计' };

/** data：{date, text, turns, loading, error, isToday, demo}；names(key) → {short, color}。 */
export function digestHtml(data, { names = () => null, now = Date.now() } = {}) {
  const d = obj(data);
  const turns = arr(d.turns);
  const dateText = d.date ? d.date : '今天';
  const text = str(d.text).trim();
  const left = `<section class="ap-digest-text">
    <div class="ap-digest-nav">
      <button type="button" class="chip-btn" data-ap-day="-1" title="前一天的摘要">前一天</button>
      <b>${esc(dateText)}${d.isToday ? '（今天）' : ''}</b>
      <button type="button" class="chip-btn" data-ap-day="1"${d.isToday ? ' disabled' : ''} title="后一天的摘要">后一天</button>
      ${d.demo ? '<span class="demo-tag">演示</span>' : ''}
    </div>
    ${d.error ? `<div class="todo-err">${icon('warn')}<span>${t(d.error)}</span></div>` : ''}
    ${d.loading && !text ? '<div class="todo-loading"><span class="chat-spinner"></span>正在读摘要…</div>'
    : text ? `<div class="md ap-md">${renderMarkdown(text)}</div>`
    : d.error ? '' : `<p class="ap-empty">${d.isToday ? '今天的摘要还没写出来：引擎每天收工时写，白天有新的一轮结束也会补。' : '这一天没有摘要。'}</p>`}
  </section>`;
  const items = turns.map((x) => {
    const who = names(x.project) || { short: x.project, color: '' };
    const dur = x.started_ms != null && x.ended_ms != null ? `用时 ${fmtDuration((x.ended_ms - x.started_ms) / 1000)}` : (x.started_ms != null && x.ended_ms == null ? '还在跑' : '');
    const st = TURN_STATUS[x.status] || x.status || (x.ended_ms == null ? '在跑' : '—');
    const tone = TURN_TONE[x.status] || (x.ended_ms == null ? 'live' : 'idle');
    return `<li class="ap-turn" data-tone="${esc(tone)}" style="--pc:${safeColor(who.color)}">
      <div class="ap-turn-top">
        <span class="ap-when">${x.started_ms != null ? esc(fmtWhen(x.started_ms, now)) : '—'}</span>
        <span class="todo-proj"><i></i>${t(who.short)}</span>
        ${x.kind ? `<span class="ap-turn-kind">${t(TURN_KINDS[x.kind] || x.kind)}</span>` : ''}
        <span class="ap-turn-status" data-tone="${esc(tone)}">${t(st)}</span>
        ${x.demo ? '<span class="demo-tag">演示</span>' : ''}
        <span class="ap-turn-right">${[dur, x.cost_usd != null ? fmtUsd(x.cost_usd) : ''].filter(Boolean).map(esc).join(' · ')}</span>
      </div>
      ${x.reason ? `<div class="ap-turn-why"><b>为什么叫醒</b>${t(wakeReason(x.reason))}</div>` : ''}
      ${x.summary ? `<div class="ap-turn-sum">${t(x.summary)}</div>` : ''}
    </li>`;
  }).join('');
  const right = `<section class="ap-turns">
    <h3 class="sec-title">${icon('history')}最近 ${turns.length} 轮<span class="sec-hint">谁、为什么被叫醒、结果、花费</span></h3>
    ${turns.length ? `<ol class="ap-turn-list">${items}</ol>` : `<p class="ap-empty">${d.loading ? '正在读…' : '还没有跑过一轮。'}</p>`}
  </section>`;
  return `<div class="ap-digest">${left}${right}</div>`;
}

// ---------- 授权书 ----------

/**
 * data：{key, text, signed, signed_ms, sha256, problem, can_sign, migrated, redacted, loading, error, demo}；draft：确认框里已经输的字。
 * 迁移没做（migrated 为 false）或者服务器说签不了（can_sign 为 false）时，签字按钮置灰并写明原因。
 */
export function charterHtml(data, { draft = '', busy = false, now = Date.now(), pairHtml = '' } = {}) {
  const d = obj(data);
  if (d.loading && !d.text) return '<div class="todo-loading"><span class="chat-spinner"></span>正在读授权书…</div>';
  if (d.error && !d.text) return `<div class="todo-state-card">${icon('warn')}<b>授权书读不到</b><p>${t(d.error)}</p></div>`;
  const signed = d.signed === true && !d.problem;
  const unmigrated = d.migrated === false;
  const status = signed
    ? `<div class="ap-charter-status" data-signed="1">${icon('seal')}<span><b>已签字</b>${d.signed_ms != null ? ` · 签于 ${esc(fmtWhen(d.signed_ms, now))}` : ''}。签完再改这份文件，签字就失效，引擎会停下这个项目并通知你。</span></div>`
    : `<div class="ap-charter-status" data-signed="0">${icon('warn')}<span>${unmigrated ? `<b>现在签不了</b>：${esc(MIGRATE_HINT)}，做完再签。` : d.problem ? `<b>${d.can_sign === false ? '现在签不了' : '要重新签'}</b>：${t(d.problem)}` : '<b>还没签字</b>：签了引擎才会给这个项目开车道。'}</span></div>`;
  const key = str(d.key);
  const ok = draft.trim() === key && !!d.sha256;
  let sign = '';
  if (!signed && (unmigrated || d.can_sign === false)) {
    const why = unmigrated ? `${MIGRATE_HINT}，做完才能签授权书` : '授权书有问题，改好了才能签';
    sign = `<div class="desk-actions-box ap-sign is-off">
      <p class="ap-sign-what">${icon('lock')}${esc(why)}。</p>
      <div class="todo-actions desk-actions"><button type="button" class="btn btn-warn" disabled title="${esc(why)}">${icon('pen')}<span>签字</span></button></div>
    </div>`;
  } else if (!signed) {
    sign = `<div class="desk-actions-box ap-sign">
      <p class="ap-sign-what">签字以后，引擎按这份授权书驾驶这个项目：不超出里面写的机器、卡、花费线和期限；红线的事（对外提交、换方向、止损、删改别人的东西）照样先问你。</p>
      <label class="desk-typed"><span>输入项目编号 <code>${esc(key)}</code> 确认</span><input type="text" data-ap-draft="sign:${esc(key)}" value="${esc(draft)}" autocomplete="off" autocapitalize="off" spellcheck="false" aria-label="输入项目编号确认"${d.demo ? ' placeholder="演示：签了也只改演示数据"' : ''}></label>
      <div class="todo-actions desk-actions"><button type="button" class="btn btn-warn" data-ap-sign="${esc(key)}"${ok && !busy ? '' : ' disabled'}>${icon('pen')}<span>${busy ? '正在签…' : '签字'}</span></button></div>
    </div>`;
  }
  return `<div class="ap-charter">
    ${pairHtml}
    ${status}
    ${d.error ? `<div class="todo-err">${icon('warn')}<span>${t(d.error)}</span></div>` : ''}
    <div class="md ap-md ap-charter-text">${renderMarkdown(str(d.text))}</div>
    ${d.redacted ? '<p class="ap-empty">页面上藏掉了地址、邮箱这类东西；你签的是文件原文，sha256 对的是原文。</p>' : ''}
    <div class="ap-sha" title="这一版授权书文件的 sha256：签字签的就是它">${icon('lock')}<span>sha256</span><code>${esc(str(d.sha256) || '—')}</code>${d.demo ? '<span class="demo-tag">演示</span>' : ''}</div>
    ${sign}
  </div>`;
}

// ---------- 演示看板 ----------

const iso = (ms) => {
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
};

const DEMO_RUN_LINES = [
  ['run', '主实验在跑，62/117；3 个 OOM 的运行补跑了', '补跑 3 个 OOM 的运行', '环境原因，代码没变', 'halt 后不计入'],
  ['audit', '实验跑完，账本拉回来了，审计 9 条都过', '先画主图，消融图放后面', '主图是简报 4.3 节定的那张', '改 figures.json 的顺序'],
  ['figure', '主图画好了，和理论预测差 2.1%', '把误差条换成 95% 置信区间', '审稿人问题 Q2 要的', '换回标准差'],
  ['paper', '方法和理论两节写完，实验节等消融', '相关工作只写核实过的 14 篇', 'check_refs 没过的不引', '补核实以后再加'],
];

/**
 * 演示模式的合成看板：3 条全自动、2 条半自动，在跑、等你答、代批审查、排着、没签都有；第一条会一轮一轮往下走。
 * 全部带 demo: true。act() 处理演示里点的按钮（只改这份数据）。
 */
export function createAutopilotDemo() {
  let s = null;

  function reset() {
    s = null;
  }

  function init(now) {
    s = {
      t0: now, turn: 41, dec: 90, cost: 9.4, turns: 6,
      a: { phase: 'running', since: now - 7_000, line: 0, last: null, decisions: [], today: { turns: 2, cost: 3.1 } },
      b: { answered: null },
      c: { phase: 'reviewing', since: now, round: 1 },
      d: { paused: false },
      e: { signed: false, signedAt: null },
      paused: new Set(),
      pausedAll: false,
      vetoed: new Set(),
      said: [],
      history: [],
    };
    s.a.decisions.push({ id: s.dec++, at: iso(now - 3_600_000), text: '学习率从 3e-4 降到 1e-4 重跑第 2 组', why: '第 2 组三个种子都发散', undo: '改回 protocol 里的 3e-4，整组重跑', vetoed: false });
    s.history.push(
      { id: 39, project: 'demo-arena', kind: 'director', reason: 'runs.done:arena-v3', status: 'waiting', started_at: iso(now - 5_400_000), ended_at: iso(now - 4_900_000), cost_usd: 1.8, summary: '对战场评测跑完，胜率 71%。到了要不要正式提交的地方：这是红线，问你。', demo: true },
      { id: 38, project: 'demo-long', kind: 'review', reason: 'gate.failed', status: 'progress', started_at: iso(now - 7_800_000), ended_at: iso(now - 7_300_000), cost_usd: 0.9, summary: '审查意见：陈述漏了一个非负的假设。改好了，重新送审。', demo: true },
      { id: 37, project: 'demo-memory', kind: 'director', reason: 'timer', status: 'progress', started_at: iso(now - 10_800_000), ended_at: iso(now - 10_100_000), cost_usd: 1.2, summary: '文献扫完 22 篇，没有撞车；Lean 陈述写好了，等你在审批台批。', demo: true },
      { id: 36, project: 'demo-block', kind: 'director', reason: 'runs.trouble:demo-sweep', status: 'progress', started_at: iso(now - 14_400_000), ended_at: iso(now - 13_900_000), cost_usd: 2.1, summary: '3 个运行 OOM：环境原因，续租补跑。', demo: true },
    );
  }

  function endTurnA(now) {
    const line = DEMO_RUN_LINES[s.a.line % DEMO_RUN_LINES.length];
    const cost = 1.4 + (s.turn % 3) * 0.6;
    const id = s.turn++;
    s.a.last = { id, status: 'progress', summary: line[1], ended_at: iso(now), cost_usd: cost };
    s.a.decisions.unshift({ id: s.dec++, at: iso(now), text: line[2], why: line[3], undo: line[4], vetoed: false });
    s.a.decisions = s.a.decisions.slice(0, 10);
    s.a.today.turns += 1;
    s.a.today.cost = Math.round((s.a.today.cost + cost) * 100) / 100;
    s.cost = Math.round((s.cost + cost) * 100) / 100;
    s.turns += 1;
    s.history.unshift({ id, project: 'demo-block', kind: 'director', reason: s.a.line ? 'timer' : 'runs.trouble:demo-sweep', status: 'progress', started_at: iso(s.a.since), ended_at: iso(now), cost_usd: cost, summary: line[1], demo: true });
    s.history = s.history.slice(0, 30);
    s.a.line += 1;
  }

  function step(now = Date.now()) {
    if (!s) init(now);
    const a = s.a;
    const stopped = s.pausedAll || s.paused.has('demo-block');
    if (a.phase === 'running' && now - a.since > 26_000) {
      endTurnA(now);
      a.phase = 'scheduled';
      a.since = now;
    } else if (a.phase === 'scheduled' && now - a.since > 12_000 && !stopped) {
      a.phase = 'running';
      a.since = now;
    }
    const c = s.c;
    if (c.phase === 'reviewing' && now - c.since > 40_000) {
      c.phase = 'failing';
      c.since = now;
    } else if (c.phase === 'failing' && now - c.since > 25_000) {
      c.phase = 'reviewing';
      c.round = c.round >= 3 ? 1 : c.round + 1;
      c.since = now;
    }
  }

  function board(now = Date.now()) {
    if (!s) init(now);
    const a = s.a;
    const line = DEMO_RUN_LINES[a.line % DEMO_RUN_LINES.length];
    const pausedOf = (key) => s.pausedAll || s.paused.has(key);
    const mark = (list) => list.map((d) => ({ ...d, vetoed: d.vetoed || s.vetoed.has(String(d.id)) }));
    const projects = [];

    const aRunning = a.phase === 'running';
    projects.push({
      key: 'demo-alpha', name: '演示 · 长上下文检索', short: '检索', mode: 'auto', priority: 1, signed: true, charter_problem: null,
      state: pausedOf('demo-alpha') && !aRunning ? 'paused' : aRunning ? 'running' : 'scheduled',
      tone: pausedOf('demo-alpha') && !aRunning ? 'idle' : aRunning ? 'live' : 'ok',
      headline: aRunning ? `演示：${line[1]}` : (a.last ? `演示：${a.last.summary}` : '演示：排着下一轮'),
      station: line[0],
      turn: aRunning ? { id: s.turn, kind: 'director', reason: a.line ? 'timer' : 'runs.trouble:demo-sweep', started_at: iso(a.since), elapsed_s: Math.round((now - a.since) / 1000), timeout_min: 120 } : null,
      last: a.last,
      next_wake: aRunning ? null : { at: iso(a.since + 12_000), reason: '等实验再跑一会儿' },
      waiting_on: aRunning ? null : '主实验剩下的 55 个运行',
      asks: [], gates: [{ id: 5, kind: 'protocol', subject: 'demo-sweep', policy: 'delegate', status: 'passed', round: 1 }],
      decisions: mark(a.decisions), today: { turns: a.today.turns, cost_usd: a.today.cost, decisions: a.decisions.length }, demo: true,
    });

    const answered = s.b.answered;
    projects.push({
      key: 'demo-arena', name: '演示 · 策略竞赛', short: '竞赛', mode: 'auto', priority: 2, signed: true, charter_problem: null,
      state: pausedOf('demo-arena') ? 'paused' : answered ? 'scheduled' : 'waiting_user',
      tone: pausedOf('demo-arena') ? 'idle' : answered ? 'ok' : 'wait',
      headline: answered ? `演示：你答了“${answered}”，主管下一轮照做` : '演示：对战场胜率 71%，要不要正式提交等你定',
      station: 'submit', turn: null,
      last: { id: 39, status: 'waiting', summary: '对战场评测跑完，胜率 71%。到了要不要正式提交的地方：这是红线，问你。', ended_at: iso(s.t0 - 4_900_000), cost_usd: 1.8 },
      next_wake: answered ? { at: iso(s.t0 + 600_000 + (s.b.at || 0)), reason: '按你的回答准备提交包' } : null,
      asks: answered ? [] : [{ id: 12, red_line: 'submit', question: '现在用今天的模型做一次正式提交，还是再训一晚？', options: ['现在提交', '再训一晚再交', '这一期不交'], recommend: '再训一晚再交', why: '正式提交每天只有一次；再训一晚预计胜率到 75% 上下，离截止还有 3 天。', created_at: iso(s.t0 - 4_800_000), blocking: true }],
      gates: [],
      decisions: mark([{ id: 81, at: iso(s.t0 - 9_000_000), text: '克星池从 4 个加到 6 个', why: '对 2 号对手胜率偏低', undo: '把 pool.json 改回 4 个', vetoed: false }]),
      today: { turns: 1, cost_usd: 1.8, decisions: 1 }, demo: true,
    });

    const c = s.c;
    projects.push({
      key: 'demo-long', name: '演示 · 长程任务', short: '长程', mode: 'auto', priority: 3, signed: true, charter_problem: null,
      state: pausedOf('demo-long') ? 'paused' : c.phase === 'failing' ? 'failing' : 'waiting_gate',
      tone: pausedOf('demo-long') ? 'idle' : c.phase === 'failing' ? 'bad' : 'queue',
      headline: c.phase === 'failing' ? '演示：连续 3 轮没跑成（ssh 超时），已经通知你一次' : `演示：Lean 陈述在代批审查，第 ${c.round} 轮`,
      station: c.phase === 'failing' ? 'run' : 'protocol', turn: null,
      last: { id: 38, status: c.phase === 'failing' ? 'timeout' : 'progress', summary: c.phase === 'failing' ? '连不上服务器，超时停了。' : '审查意见：陈述漏了一个非负的假设。改好了，重新送审。', ended_at: iso(c.since), cost_usd: 0.9 },
      next_wake: { at: iso(c.since + (c.phase === 'failing' ? 25_000 : 40_000)), reason: c.phase === 'failing' ? '30 分钟后再试一次' : '等审查结果' },
      waiting_on: c.phase === 'failing' ? null : '两份独立审查的结论',
      asks: [],
      gates: c.phase === 'failing' ? [] : [{ id: 7, kind: 'statement', subject: 'demo-bound', policy: 'delegate', status: 'reviewing', round: c.round }],
      decisions: [], today: { turns: 2, cost_usd: 1.7, decisions: 0 }, demo: true,
    });

    projects.push({
      key: 'demo-memory', name: '演示 · 记忆', short: '记忆', mode: 'semi', priority: 4, signed: true, charter_problem: null,
      state: pausedOf('demo-memory') ? 'paused' : 'scheduled', tone: pausedOf('demo-memory') ? 'idle' : 'ok',
      headline: '演示：陈述写好了，等你在审批台批；先接着扫文献',
      station: 'math', turn: null,
      last: { id: 37, status: 'progress', summary: '文献扫完 22 篇，没有撞车；Lean 陈述写好了，等你在审批台批。', ended_at: iso(s.t0 - 10_100_000), cost_usd: 1.2 },
      next_wake: { at: iso(s.t0 + 4_380_000), reason: '定时看一眼你批了没有' },
      asks: [],
      gates: [{ id: 9, kind: 'statement', subject: 'demo-recall-bound', policy: 'human', status: 'waiting_user', round: null }],
      decisions: mark([{ id: 77, at: iso(s.t0 - 10_200_000), text: '文献只扫 2023 年以后的', why: '更早的综述里都有', undo: '把年份下限去掉重扫', vetoed: false }]),
      today: { turns: 1, cost_usd: 1.2, decisions: 1 }, demo: true,
    });

    const e = s.e;
    projects.push({
      key: 'demo-theory', name: '演示 · 理论线', short: '理论', mode: 'semi', priority: 5, signed: e.signed, charter_problem: null,
      state: !e.signed ? 'unsigned' : pausedOf('demo-theory') ? 'paused' : 'scheduled',
      tone: !e.signed ? 'idle' : pausedOf('demo-theory') ? 'idle' : 'ok',
      headline: e.signed ? '演示：授权书签了，第一轮做接管对账' : '演示：授权书起草好了，等你签字',
      station: e.signed ? 'brief' : null, turn: null, last: null,
      next_wake: e.signed ? { at: iso(e.signedAt + 90_000), reason: '授权书刚签字，做接管对账' } : null,
      asks: [], gates: [], decisions: [], today: { turns: 0, cost_usd: 0, decisions: 0 }, demo: true,
    });

    return {
      version: 2, enabled: true, demo: true, generated_at: iso(now),
      engine: {
        alive: true, heartbeat_at: iso(now), pid: null, paused: s.pausedAll, hold_until: null, hold_reason: null,
        running: projects.filter((p) => p.state === 'running').length, max_parallel: 2,
        turns_today: s.turns, turns_cap: 30, cost_today_usd: s.cost, model: '', effort: '', migrated: true, demo: true,
      },
      pause: { all: s.pausedAll, keys: [...s.paused] },
      projects,
      asks_open: projects.reduce((n, p) => n + p.asks.length, 0),
      digest: { date: iso(now).slice(0, 10) },
    };
  }

  function digest(now = Date.now()) {
    if (!s) init(now);
    const b = board(now);
    const lines = [
      '# 演示：今天的摘要',
      '',
      '> 这是演示数据，不是引擎写的。',
      '',
      `今天一共 **${s.turns}** 轮，花费 **$${s.cost.toFixed(2)}**。`,
      '',
      '## 等你的',
      ...(b.asks_open ? ['- 竞赛：要不要正式提交（红线 · 对外提交）'] : ['- 没有红线问题在等你']),
      '- 记忆：Lean 陈述 `demo-recall-bound` 等你批（半自动）',
      ...(s.e.signed ? [] : ['- 理论线：授权书等你签字']),
      '',
      '## AI 自定的',
      ...s.a.decisions.slice(0, 4).map((d) => `- 检索：${d.text}（${d.why}）`),
      '',
      '## 被权限挡住的',
      '- 没有',
    ];
    return { date: iso(now).slice(0, 10), text: lines.join('\n'), turns: s.history.slice(0, 30), demo: true };
  }

  function charter(key, now = Date.now()) {
    if (!s) init(now);
    const p = board(now).projects.find((x) => x.key === key);
    if (!p) return null;
    const text = [
      `# 授权书：${p.name}`,
      '',
      '> 这是演示数据，不是真的授权书。',
      '',
      `- **轨道**：${MODES[p.mode].label}`,
      '- **主目标**：一句话的主目标（演示）',
      '- **能用的机器和卡**：`gpu1` 的 0 号卡，最多同时 2 个作业',
      '- **额度**：每天最多 12 轮；一天花费到 $60 提醒你',
      '- **止损**：主实验三个种子都不超过基线就停下来找你',
      '- **截止**：投稿截止 2027-01-15',
    ].join('\n');
    const signed = key === 'demo-theory' ? s.e.signed : true;
    return { key, text, signed, signed_at: signed ? iso(key === 'demo-theory' ? s.e.signedAt : s.t0 - 86_400_000) : null, sha256: `demo${'0'.repeat(56)}${key.length.toString(16).padStart(4, '0')}`, problem: null, can_sign: !signed, migrated: true, demo: true };
  }

  /** 演示里点的按钮：只改合成数据。返回 {ok, message}。 */
  function act(kind, payload = {}, now = Date.now()) {
    if (!s) init(now);
    const x = obj(payload);
    if (kind === 'answer') {
      s.b.answered = str(x.option);
      s.b.at = now - s.t0;
      return { ok: true, message: '演示：记下了你的回答（没有发给引擎）' };
    }
    if (kind === 'veto') {
      s.vetoed.add(String(x.decision));
      return { ok: true, message: '演示：这条决定标成已否决（没有发给引擎）' };
    }
    if (kind === 'say') {
      s.said.push(str(x.text));
      return { ok: true, message: '演示：留话收到了（没有发给引擎）' };
    }
    if (kind === 'wake') {
      if (x.key === 'demo-block' && s.a.phase === 'scheduled') s.a.since = now - 60_000;
      return { ok: true, message: '演示：叫醒了（没有发给引擎）' };
    }
    if (kind === 'pause') {
      if (x.key === 'all') s.pausedAll = !!x.on;
      else if (x.on) s.paused.add(str(x.key));
      else s.paused.delete(str(x.key));
      return { ok: true, paused: !!x.on, message: x.on ? '演示：暂停了（没有发给引擎）' : '演示：恢复了（没有发给引擎）' };
    }
    if (kind === 'sign') {
      if (x.key === 'demo-theory') {
        s.e.signed = true;
        s.e.signedAt = now;
      }
      return { ok: true, message: '演示：签字只改了演示数据' };
    }
    return { ok: false, message: '演示里没有这个动作' };
  }

  return { reset, step, board, digest, charter, act, active: () => !!s };
}

/** 演示看板叠到真实看板上：真实的项目一条不改，演示的项目排在后面（都带“演示”标）。 */
export function mergeDemoBoard(real, demoBoard) {
  const r = obj(real);
  if (r.enabled !== true) return demoBoard;
  return {
    ...r,
    demo: true,
    projects: [...arr(r.projects), ...arr(demoBoard.projects)],
    asks_open: (toNumber(r.asks_open) || 0) + (toNumber(demoBoard.asks_open) || 0),
  };
}
