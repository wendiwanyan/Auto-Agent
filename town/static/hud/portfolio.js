/**
 * hud/portfolio.js —— /api/state 里 portfolio 字段（多项目街区）的纯函数：
 * 词表（健康度、九列工位、十种工位状态、驾驶员、接管等级、证据四色）、补齐字段、流水线矩阵、前后快照比对。
 * 不碰 DOM，node 里可以直接测。
 */

import { arr, obj, str, toNumber, parseLocalIso, shortDate } from './util.js';

export const PROJECT_ORDER = [];

/** 基础视图（动态项目街区视图由 portfolio.projects 自动扩展）。 */
export const VIEWS = ['overview', 'oldtown', 'plants'];
export const VIEW_LABELS = {
  overview: '全景', oldtown: '老城', plants: '电厂',
};
export const VIEW_KEYS = { 0: 'overview', 5: 'plants', h: 'oldtown' };

/** 图层（URL 的 layers=，逗号分隔；all / none 也行）。 */
export const LAYERS = [
  { key: 'power', label: '电力', hint: '电厂到街区的电线' },
  { key: 'pipes', label: '管道', hint: '共用的环境和数据' },
  { key: 'relations', label: '关系', hint: '方法同源、争用资源' },
  { key: 'evidence', label: '证据等级', hint: '金、银、粉笔白、虚线' },
  { key: 'avenue', label: '大道', hint: '截止日期大道和门楼' },
  { key: 'clocks', label: '外部钟', hint: '会自己动的定时任务' },
  { key: 'stones', label: '碑林', hint: '负结果和关闭的支线' },
];
export const DEFAULT_LAYERS = Object.fromEntries(LAYERS.map((l) => [l.key, true]));

/** URL 的 layers= → {power: true, …}；认不出来返回 null。 */
export function parseLayersParam(text) {
  if (typeof text !== 'string' || !text.trim()) return null;
  const t = text.trim().toLowerCase();
  if (t === 'all') return { ...DEFAULT_LAYERS };
  const out = Object.fromEntries(LAYERS.map((l) => [l.key, false]));
  if (t === 'none') return out;
  let any = false;
  for (const part of t.split(/[,\s]+/)) {
    if (part in out) {
      out[part] = true;
      any = true;
    }
  }
  return any ? out : null;
}

export function layersParam(layers) {
  const on = LAYERS.filter((l) => layers[l.key]).map((l) => l.key);
  if (on.length === LAYERS.length) return 'all';
  return on.length ? on.join(',') : 'none';
}

// ---------- 健康度（街区光柱只显示最急的一种） ----------

/** rank 越小越急（§2.5 的光柱优先级）。icon 是形状，不只靠颜色区分。 */
export const HEALTH = {
  blocked: { label: '卡住了', tone: 'red', icon: 'cross', rank: 1, beam: '红' },
  waiting_user: { label: '等你', tone: 'amber', icon: 'hand', rank: 2, beam: '琥珀闪' },
  waiting_gpu: { label: '等卡', tone: 'off', icon: 'plug', rank: 3, beam: '熄灭带插头' },
  stale: { label: '停摆', tone: 'dust', icon: 'dust', rank: 4, beam: '落灰' },
  paused: { label: '你暂停的', tone: 'blue', icon: 'pause', rank: 5, beam: '蓝' },
  waiting_result: { label: '等结果', tone: 'white', icon: 'hourglass', rank: 6, beam: '白色呼吸' },
  running: { label: '在跑', tone: 'green', icon: 'play', rank: 7, beam: '绿' },
  unknown: { label: '不清楚', tone: 'gray', icon: 'question', rank: 8, beam: '灰' },
};
export const healthOf = (h) => HEALTH[h] || HEALTH.unknown;

// ---------- 九列工位（§2.3） ----------

export const COLUMNS = [
  { n: 1, name: '定题', research: '简报', competition: '赛规与日历', theory: '简报', shape: '告示亭', gate: '闸 1：确认研究简报' },
  { n: 2, name: '情报', research: '文献 / 认知科学', competition: '回放与对手情报', theory: '文献', shape: '天文台 + 书架' },
  { n: 3, name: '理论', research: '反例、Lean', competition: '理论', theory: '反例', shape: '锻炉 + 定理砖墙' },
  { n: 4, name: '立约', research: '预注册', competition: '评测口径和选型规则（公证）', theory: 'Lean 陈述', shape: '盖章台', gate: '闸 2：批准陈述；闸 3：批准协议' },
  { n: 5, name: '生产', research: '实验', competition: '训练与克星', theory: '证明', shape: '厂房' },
  { n: 6, name: '验收', research: '审计', competition: '对战场评测', theory: 'lean_gate', shape: '金库 / 小擂台' },
  { n: 7, name: '成图', research: '关键图', competition: '选型表', theory: '—', shape: '画廊' },
  { n: 8, name: '成品', research: '论文', competition: '提交包', theory: '理论节', shape: '印刷机' },
  { n: 9, name: '交付', research: '投稿', competition: '上传与线上排名', theory: '随论文交付', shape: '站台 / 售票窗', gate: '闸 4：决定投稿（比赛每次上传由你本人做）' },
];

/** 登记表里的工位名 → 列号（1–9）。 */
export const STATION_COLUMN = {
  brief: 1, rules: 1,
  lit: 2, intel: 2,
  math: 3, theory: 3, counterex: 3,
  protocol: 4, rubric: 4, statement: 4,
  run: 5, train: 5, prove: 5,
  audit: 6, arena: 6, gate: 6,
  figure: 7, select: 7,
  paper: 8, package: 8, section: 8,
  submit: 9, upload: 9,
};

export const TRACK_LABELS = { research: '研究线', competition: '比赛线', theory: '理论线' };

export function stationName(track, col) {
  const c = COLUMNS[col - 1];
  if (!c) return '';
  const t = track === 'competition' || track === 'theory' ? track : 'research';
  return c[t];
}

// ---------- 十种工位状态 ----------

export const STATION_STATES = {
  none: { label: '不需要', desc: '这条线不需要这个工位', heat: 0 },
  planned: { label: '计划中', desc: '计划了，还没开工（蓝图线框）', heat: 2 },
  external: { label: '外部', desc: '在 Auto-Agent 流程外做的（粉笔白）', heat: 3 },
  active: { label: '在跑', desc: '有真实活动', heat: 8 },
  blocked: { label: '卡住', desc: '等卡、等你、等结果或工程卡住（琥珀灯）', heat: 9 },
  paused: { label: '暂停', desc: '你叫停的，不算失败（蓝灰篷布）', heat: 7 },
  done: { label: '完成', desc: '做完了（全彩，静止）', heat: 4 },
  verified: { label: '过关', desc: '过了 lean_gate、audit_runs 或 check_paper（金边）', heat: 5 },
  failed: { label: '失败', desc: '红烟', heat: 10 },
  closed: { label: '已关闭', desc: '关闭的支线（石头废墟加碑）', heat: 1 },
};
export const stationState = (s) => (s in STATION_STATES ? s : 'none');

export const BLOCKER_KINDS = {
  gpu: { label: '等卡', icon: 'plug' },
  decision: { label: '等你定', icon: 'hand' },
  user: { label: '等你', icon: 'hand' },
  result: { label: '等结果', icon: 'hourglass' },
  engineering: { label: '工程卡住', icon: 'wrench' },
  dependency: { label: '等上游', icon: 'chevron' },
  relay: { label: '等转达', icon: 'chat' },
  action: { label: '等你去做', icon: 'hand' },
  protocol: { label: '等协议', icon: 'gate' },
};
export const blockerOf = (k) => BLOCKER_KINDS[k] || { label: '在等', icon: 'hourglass' };

/** 主线自己的状态（比项目的健康度多几种：闲着、休眠、空地、完成、已关闭）。 */
export const LINE_STATES = {
  running: { label: '在跑', tone: 'green' },
  waiting_result: { label: '等结果', tone: 'white' },
  waiting_user: { label: '等你', tone: 'amber' },
  waiting_gpu: { label: '等卡', tone: 'off' },
  blocked: { label: '卡住了', tone: 'red' },
  paused: { label: '你暂停的', tone: 'blue' },
  stale: { label: '停摆', tone: 'dust' },
  idle: { label: '闲着', tone: 'gray' },
  dormant: { label: '休眠', tone: 'gray' },
  lot: { label: '空地 · 还没开工', tone: 'gray' },
  done: { label: '做完了', tone: 'gray' },
  closed: { label: '已关闭', tone: 'gray' },
  unknown: { label: '不清楚', tone: 'gray' },
};
export const lineStateOf = (s) => LINE_STATES[s] || { label: str(s) || '不清楚', tone: 'gray' };

export const DRIVERS = {
  session: { label: '项目会话在推进', figure: '人形' },
  hub: { label: '中台规则在推进', figure: '机器人' },
  timer: { label: '外部定时任务', figure: '钟' },
  cron: { label: '外部定时任务', figure: '钟' },
  user: { label: '你本人', figure: '人形' },
  none: { label: '没人管', figure: '空底座' },
};
export const driverOf = (d) => DRIVERS[d] || DRIVERS.none;

export const LEVELS = {
  L0: { label: '登记', desc: '只在小镇里显示，不做任何探测' },
  L1: { label: '看护', desc: '只读本机和服务器，零花费地检查、复算、推送异常' },
  L2: { label: '起草', desc: '模型读镜像，写建议、草稿和报告' },
  L3: { label: '协议执行', desc: '你批准协议之后，按协议起作业、收尾、审计' },
};

/** 证据四色（§5.2）。“暂判”“单种子”“外部证据”不会画成金边或绿勾。 */
export const EVIDENCE = {
  'E-A': { label: '审计', tone: 'gold', desc: 'audit.md 通过，协议哈希和批准记录一致；可以支撑正文主结论' },
  'E-R': { label: '判据先行', tone: 'silver', desc: '判据先于结果写定，但不在 Auto-Agent 账本里；正文可用要注明' },
  'E-X': { label: '既有 · 未预注册', tone: 'chalk', desc: '能追到结果文件，但没有先行的判据；只用于动机、探索和附录' },
  'E-U': { label: '未核', tone: 'dashed', desc: '只有口述或手抄，追不到结果文件；不进论文' },
};
export const EVIDENCE_ORDER = ['E-A', 'E-R', 'E-X', 'E-U'];

export const SOURCE_RANK = ['实时', '实测', '摘要', '登记', 'AI 整理'];

export const CERTAINTY = {
  official: { label: '官方', dashed: false, q: false, qText: '' },
  estimated: { label: '估计', dashed: true, q: true, qText: '日期待核实' },
  conflict: { label: '两说', dashed: true, q: true, qText: '两份档案说法不一，日期待核实' },
  internal: { label: '内部', dashed: false, q: false, qText: '' },
  proposed: { label: '建议（还没定）', dashed: true, q: true, qText: '只是建议的日子，还没定' },
};
export const certaintyOf = (c) => CERTAINTY[c] || { label: '待核实', dashed: true, q: true, qText: '日期待核实' };

export const DEADLINE_KINDS = {
  submit: '投稿 / 提交', submit_option: '可选的投稿路线', freeze: '实验冻结', gate: '决策门', milestone: '内部节点',
  competition: '比赛', event: '活动', review: '审稿',
};

export const LINK_KINDS = { power: '电线', pipe: '管道', relation: '关系线', bridge: '货运桥', contention: '争用' };

/** 时区的显示名：AoE（Etc/GMT+12）、北京、香港；其他原样。 */
export function tzLabel(tz) {
  const t = str(tz);
  return { 'Etc/GMT+12': 'AoE', AoE: 'AoE', 'Asia/Shanghai': '北京时间', 'Asia/Hong_Kong': '香港时间', 'America/Los_Angeles': '本机时间（太平洋）' }[t] || t;
}

export const OWNER_LABELS = {
  hub: '中台', desktop: '桌面版', server: '服务器', session: '会话', town: '小镇', patrol: '巡检服务', launchd: '本机服务', user: '你本人',
};

// ---------- 补齐字段 ----------

function normDeadline(d) {
  const x = obj(d);
  return {
    ...x,
    id: str(x.id),
    project: x.project == null ? null : str(x.project),
    label: str(x.label || x.id),
    at_local: typeof x.at_local === 'string' ? x.at_local : null,
    at_ms: parseLocalIso(x.at_local) ?? parseLocalIso(x.date),
    days_left: toNumber(x.days_left),
    certainty: str(x.certainty || 'estimated'),
    alt: arr(x.alt).map((a) => (typeof a === 'string' ? a : str(obj(a).at_local || obj(a).date))).filter(Boolean),
  };
}

function normStations(st) {
  if (Array.isArray(st)) return Array.from({ length: 9 }, (_, i) => stationState(str(st[i] || 'none')));
  const out = Array(9).fill('none');
  for (const [name, state] of Object.entries(obj(st))) {
    const col = STATION_COLUMN[name];
    if (col) out[col - 1] = stationState(str(state));
  }
  return out;
}

function normLine(l) {
  const x = obj(l);
  // §2.6 的例子里 "evidence" 先写了 "legacy" 再写了计数对象；两种写法都认
  const evCounts = obj(x.evidence_counts && typeof x.evidence_counts === 'object' ? x.evidence_counts : (typeof x.evidence === 'object' ? x.evidence : null));
  return {
    ...x,
    id: str(x.id),
    name: str(x.name || x.id),
    track: str(x.track || 'research'),
    stations: normStations(x.stations),
    state: str(x.state || 'unknown'),
    driver: typeof x.driver === 'object' && x.driver ? str(x.driver.type || 'none') : str(x.driver || 'none'),
    driver_ref: x.driver_ref != null ? str(x.driver_ref) : typeof x.driver === 'object' && x.driver ? str(x.driver.ref || '') : '',
    level_now: x.level_now ? str(x.level_now) : null,
    level_target: x.level_target ? str(x.level_target) : null,
    blockers: dedupeBlockers(arr(x.blockers).map((b) => (typeof b === 'string' ? { kind: 'result', text: b } : obj(b)))),
    jobs: arr(x.jobs).map(obj),
    numbers: arr(x.numbers).map(obj).filter((n) => n.label || n.value),
    headline: str(x.headline),
    next: str(x.next),
    paused: x.paused && typeof x.paused === 'object' ? x.paused : null,
    evidence_counts: Object.fromEntries(EVIDENCE_ORDER.map((k) => [k, toNumber(evCounts[k]) ?? 0])),
    evidence_track: typeof x.evidence === 'string' ? x.evidence : str(x.evidence_track || ''),
    source: x.source ? str(x.source) : null,
  };
}

function normProject(p) {
  const x = obj(p);
  const decisions = obj(x.decisions);
  return {
    ...x,
    key: str(x.key),
    short: str(x.short || x.name || x.key),
    name: str(x.name || x.short || x.key),
    color: str(x.color),
    health: str(x.health || 'unknown'),
    health_icons: arr(x.health_icons).map(str),
    headline: str(x.headline),
    last_activity_ms: parseLocalIso(x.last_activity_at),
    stale_hours: toNumber(x.stale_hours),
    next_deadline: x.next_deadline && typeof x.next_deadline === 'object' ? { ...x.next_deadline, days_left: toNumber(x.next_deadline.days_left) } : null,
    decisions: {
      ...decisions,
      pending: toNumber(decisions.pending) ?? arr(decisions.items).length,
      items: arr(decisions.items).map(obj),
      source: decisions.source == null ? null : str(decisions.source),
    },
    takeover: { hub_lines: toNumber(obj(x.takeover).hub_lines) ?? 0, lines: toNumber(obj(x.takeover).lines) ?? arr(x.lines).length },
    lines: arr(x.lines).map(normLine),
    papers: arr(x.papers).map(obj),
    lean: x.lean && typeof x.lean === 'object' ? x.lean : null,
    negatives: arr(x.negatives).map((n) => (typeof n === 'string' ? { text: n } : obj(n))),
    artifacts: arr(x.artifacts).map(obj),
    competitions: arr(x.competitions).map(obj),
  };
}

/** 总体管理：decisions 在登记里是数组，服务器给的是 {pending, items}；两种都认。actions 是要你本人去做的事。 */
function normHq(h) {
  if (!h || typeof h !== 'object') return null;
  const raw = h.decisions;
  const items = (Array.isArray(raw) ? raw : arr(obj(raw).items)).map(obj).filter((d) => d.id != null);
  return {
    ...h,
    priority: h.priority ?? null,
    decisions: { pending: toNumber(obj(raw).pending) ?? items.length, items },
    actions: arr(h.actions).map(obj).filter((a) => a.title || a.id),
  };
}

/** /api/state 的 portfolio → 固定形状；没有这个字段或 enabled 不是 true 时返回 {enabled: false}。 */
export function normalizePortfolio(raw) {
  const p = obj(raw);
  if (p.enabled !== true) return { enabled: false, error: p.error ? str(p.error) : null, projects: [], deadlines: [], hosts: [], automations: [], alerts: [] };
  const projects = arr(p.projects).filter((x) => x && x.key).map(normProject);
  projects.sort((a, b) => {
    const ia = PROJECT_ORDER.indexOf(a.key);
    const ib = PROJECT_ORDER.indexOf(b.key);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });
  const totals = obj(p.totals);
  return {
    ...p,
    enabled: true,
    ok: p.ok !== false,
    error: p.error ? str(p.error) : null,
    stale: p.stale === true,
    projects,
    deadlines: arr(p.deadlines).map(normDeadline).filter((d) => d.id),
    congestion: arr(p.congestion).map(obj),
    hosts: arr(p.hosts).map((h) => ({ ...obj(h), gpus: arr(obj(h).gpus).map(obj) })),
    links: arr(p.links).map(obj),
    automations: arr(p.automations).map(obj),
    alerts: arr(p.alerts).map(obj),
    local: obj(p.local),
    hq: normHq(p.hq),
    totals: {
      decisions_pending: toNumber(totals.decisions_pending),
      stale_projects: toNumber(totals.stale_projects),
      gpus_in_use: toNumber(totals.gpus_in_use),
      gpus_total: toNumber(totals.gpus_total),
    },
  };
}

export const projectByKey = (pf, key) => (pf && pf.enabled ? pf.projects.find((p) => p.key === key) || null : null);

// ---------- 由数据推出来的东西 ----------

/** 项目“在等什么”：一句话。 */
export function waitingText(p) {
  if (p.waiting) return str(p.waiting);
  const bits = [];
  for (const l of p.lines) {
    for (const b of l.blockers) {
      const k = blockerOf(b.kind);
      const what = b.text || (b.ref ? `${b.ref}` : '');
      const t = `${k.label}${what ? `：${what}` : ''}`;
      if (!bits.includes(t)) bits.push(t);
      if (bits.length >= 2) break;
    }
    if (bits.length >= 2) break;
  }
  if (bits.length) return bits.join('；');
  if (p.health === 'paused') return '你暂停的';
  if (p.health === 'stale' && p.stale_hours != null) return `已经 ${Math.round(p.stale_hours / 24)} 天没动静`;
  if (p.decisions.pending) return `等你定 ${p.decisions.pending} 件`;
  return '';
}

export function daysText(n) {
  const d = toNumber(n);
  if (d == null) return '日期待核实';
  if (d < 0) return `已过 ${-d} 天`;
  if (d === 0) return '今天';
  if (d === 1) return '明天';
  return `${d} 天`;
}

/** 截止条：没过期的截止，按日期排。 */
export function upcomingDeadlines(pf) {
  if (!pf || !pf.enabled) return [];
  return pf.deadlines
    .filter((d) => d.days_left == null || d.days_left >= 0)
    .sort((a, b) => (a.at_ms ?? Infinity) - (b.at_ms ?? Infinity) || (a.days_left ?? 9999) - (b.days_left ?? 9999));
}

/** 截止的显示日期：“12-03”，两说的写成“12-01 / 12-15”。 */
export function deadlineDates(d) {
  const main = d.at_local ? shortDate(d.at_local) : '?';
  const alts = d.alt.map(shortDate).filter((x) => x && x !== main);
  return alts.length ? [main, ...alts].sort().join(' / ') : main;
}

/** 4 × 9 流水线矩阵：每格是这一列最“热”的工位状态，外加明细。
 *  休眠的主线（比如只在 G-B 不过时才启动的 Findings 退路）照样列进明细，但不抬高整列的颜色。 */
export function pipelineMatrix(pf) {
  if (!pf || !pf.enabled) return [];
  return pf.projects.map((p) => {
    const cells = COLUMNS.map((c, i) => {
      let best = 'none';
      const lines = [];
      for (const l of p.lines) {
        const s = l.stations[i] || 'none';
        const dormant = l.state === 'dormant';
        const unsure = arr(l.unknown).includes(i);
        if (s !== 'none') lines.push({ id: l.id, name: l.name, state: s, track: l.track, dormant, unsure });
        if (!dormant && STATION_STATES[s].heat > STATION_STATES[best].heat) best = s;
      }
      return { col: c.n, state: best, lines };
    });
    return { key: p.key, short: p.short, color: p.color, health: p.health, cells };
  });
}

/** 把 portfolio 里所有待拍板的事列出来（决策墙用）：[{project, id, title, answer_in, wait_days}] */
export function allDecisions(pf) {
  if (!pf || !pf.enabled) return [];
  const out = [];
  for (const p of pf.projects) {
    for (const d of p.decisions.items) out.push({ ...d, project: p.key, short: p.short, color: p.color });
  }
  for (const d of hqDecisions(pf)) out.push({ ...d, project: 'hq', short: '总体', color: '' });
  return out.sort((a, b) => (toNumber(b.wait_days) ?? 0) - (toNumber(a.wait_days) ?? 0));
}

export const hqDecisions = (pf) => arr(obj(obj(pf && pf.hq).decisions).items);

/**
 * 按 “项目:编号” 找一件待拍板的事。先找登记和 overview.html 里的清单，再找主线阻塞里引用的编号
 * （比如 VV-X1 只写在主线的阻塞里）。找不到返回 null。
 */
export function findDecision(pf, id) {
  const text = str(id);
  const cut = text.indexOf(':');
  if (cut < 0) return null;
  const key = text.slice(0, cut);
  const did = text.slice(cut + 1);
  const listed = allDecisions(pf).find((x) => x.project === key && str(x.id) === did);
  if (listed) return { ...listed, from: 'list' };
  const p = pf && pf.enabled ? pf.projects.find((x) => x.key === key) : null;
  if (!p) return null;
  for (const l of p.lines) {
    const b = l.blockers.find((x) => str(x.ref) === did);
    if (b) {
      const title = str(b.text).replace(new RegExp(`^${did.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*[：:]\\s*`), '');
      return { id: did, title, answer_in: l.driver_ref || null, project: p.key, short: p.short, color: p.color, line: l.id, line_name: l.name, from: 'blocker' };
    }
  }
  return null;
}

/** 去掉空白、标点和括号里的补充，只留能比较的字。 */
const blockerCore = (text) => str(text).replace(/[（(][^）)]*[）)]/g, '').replace(/[\s，,。.；;：:、“”"'‘’！!？?—–-]/g, '').toLowerCase();

/**
 * 同一条线上几乎一样的阻塞（登记和现状各写了一遍）只留一条，留字多的那条：
 * 同类并且编号相同；或者同类、去掉标点后一条的字包含另一条（至少 6 个字）。只改显示，不改数据。
 */
export function dedupeBlockers(list) {
  const out = [];
  for (const b of list) {
    const core = blockerCore(b.text);
    const dup = out.find((k) => str(k.kind) === str(b.kind) && (
      (b.ref && k.ref && str(b.ref) === str(k.ref)) ||
      (!(b.ref && k.ref) && core.length >= 6 && blockerCore(k.text).length >= 6 && (blockerCore(k.text).includes(core) || core.includes(blockerCore(k.text))))
    ));
    if (!dup) {
      out.push({ ...b });
      continue;
    }
    if (str(b.text).length > str(dup.text).length) dup.text = b.text;
    if (!dup.eta && b.eta) dup.eta = b.eta;
    if (!dup.ref && b.ref) dup.ref = b.ref;
  }
  return out;
}

// ---------- 前后快照比对 → 一次性特效 ----------

const gpuKey = (h, g) => `${str(h.alias)}:${str(g.index)}`;

/**
 * 比对两份（补齐过的）portfolio，返回 [{kind, payload, feed: {tone, text} | null}]。
 * kind 是 project-update / gpu-owner-change / result-arrived / deadline-day / decision-raised / decision-lowered；
 * 另外新出现的告警只进顶部动态（kind 为 null）。prev 为空（第一次加载）时什么都不放。
 */
export function diffPortfolio(prev, next) {
  const out = [];
  if (!prev || !next || !prev.enabled || !next.enabled) return out;
  const before = new Map(prev.projects.map((p) => [p.key, p]));
  for (const p of next.projects) {
    const b = before.get(p.key);
    if (!b) continue;
    if (p.last_activity_ms != null && b.last_activity_ms != null && p.last_activity_ms > b.last_activity_ms) {
      out.push({ kind: 'project-update', payload: { project: p.key }, feed: { tone: 'info', text: `${p.short} 有新动静` } });
    }
    // 等的结果到了：某条线上“等结果”的阻塞消失了
    const lines = new Map(b.lines.map((l) => [l.id, l]));
    for (const l of p.lines) {
      const old = lines.get(l.id);
      if (!old) continue;
      const waited = old.blockers.filter((x) => x.kind === 'result');
      const still = new Set(l.blockers.filter((x) => x.kind === 'result').map((x) => str(x.text || x.ref)));
      const arrived = waited.filter((x) => !still.has(str(x.text || x.ref)));
      if (arrived.length || (old.state === 'waiting_result' && l.state !== 'waiting_result' && l.state !== 'unknown')) {
        const what = arrived.map((x) => x.text || x.ref).filter(Boolean).join('、');
        out.push({ kind: 'result-arrived', payload: { project: p.key, line: l.id }, feed: { tone: 'ok', text: `${p.short}：等的结果到了${what ? `（${what}）` : ''}` } });
      }
    }
    const d0 = b.decisions.pending || 0;
    const d1 = p.decisions.pending || 0;
    const ids0 = new Set(b.decisions.items.map((d) => str(d.id)));
    const ids1 = new Set(p.decisions.items.map((d) => str(d.id)));
    const added = [...ids1].filter((id) => !ids0.has(id));
    const removed = [...ids0].filter((id) => !ids1.has(id));
    if (d1 > d0 || added.length) {
      out.push({ kind: 'decision-raised', payload: { project: p.key, ids: added, count: d1 }, feed: { tone: 'pending', text: `${p.short} 多了 ${Math.max(d1 - d0, added.length)} 件等你定的事${added.length ? `（${added.slice(0, 3).join('、')}）` : ''}` } });
    } else if (d1 < d0 || removed.length) {
      out.push({ kind: 'decision-lowered', payload: { project: p.key, ids: removed, count: d1 }, feed: { tone: 'ok', text: `${p.short} 少了 ${Math.max(d0 - d1, removed.length)} 件等你定的事` } });
    }
  }
  // 总体管理的待拍板（HQ-1 这些）
  {
    const ids0 = new Set(hqDecisions(prev).map((d) => str(d.id)));
    const ids1 = new Set(hqDecisions(next).map((d) => str(d.id)));
    const added = [...ids1].filter((id) => !ids0.has(id));
    const removed = [...ids0].filter((id) => !ids1.has(id));
    if (added.length) out.push({ kind: 'decision-raised', payload: { project: 'hq', ids: added, count: ids1.size }, feed: { tone: 'pending', text: `总体管理多了 ${added.length} 件等你定的事（${added.slice(0, 3).join('、')}）` } });
    else if (removed.length) out.push({ kind: 'decision-lowered', payload: { project: 'hq', ids: removed, count: ids1.size }, feed: { tone: 'ok', text: `总体管理少了 ${removed.length} 件等你定的事` } });
  }
  // GPU 换了主人（实时轮询看到的实际归属）
  const gpus = new Map();
  for (const h of prev.hosts) for (const g of h.gpus) gpus.set(gpuKey(h, g), g);
  for (const h of next.hosts) {
    for (const g of h.gpus) {
      const old = gpus.get(gpuKey(h, g));
      if (!old) continue;
      const a = old.actual ?? null;
      const c = g.actual ?? null;
      if (a !== c && !(a == null && c == null)) {
        const name = (k) => (k == null ? '空闲' : k === 'neighbor' || k === 'other' ? '别人' : k === 'data_collection' ? '数据收集' : (next.projects.find((p) => p.key === k)?.short || str(k)));
        out.push({ kind: 'gpu-owner-change', payload: { host: str(h.alias), gpu: g.index, from: a, to: c }, feed: { tone: 'info', text: `${str(h.alias)} ${str(g.index)} 号卡：${name(a)} → ${name(c)}` } });
      }
    }
  }
  // 截止：过了一天（大道上的“今天电车”前进一格）
  const dl = new Map(prev.deadlines.map((d) => [d.id, d]));
  for (const d of next.deadlines) {
    const old = dl.get(d.id);
    if (!old || old.days_left == null || d.days_left == null || d.days_left >= old.days_left) continue;
    const milestone = [30, 14, 7, 3, 1, 0].includes(d.days_left);
    out.push({ kind: 'deadline-day', payload: { id: d.id, project: d.project, days_left: d.days_left }, feed: milestone ? { tone: d.days_left <= 3 ? 'pending' : 'info', text: `${d.label}：${d.days_left === 0 ? '就是今天' : `还剩 ${d.days_left} 天`}${certaintyOf(d.certainty).q ? `（${certaintyOf(d.certainty).qText}）` : ''}` } : null });
  }
  // 新告警（只进顶部动态）
  const alerts = new Set(prev.alerts.map((a) => str(a.id)));
  for (const a of next.alerts) {
    if (a.id && !alerts.has(str(a.id))) out.push({ kind: null, payload: null, feed: { tone: a.level === 'red' ? 'bad' : 'pending', text: `告警：${str(a.text)}` } });
  }
  return out.slice(0, 30);
}

// ---------- 巡游：闲置时依次飞到有事的地方 ----------

export function tourStops(pf, state) {
  const stops = [];
  if (pf && pf.enabled) {
    const busy = pf.projects.filter((p) => p.health !== 'running' && p.health !== 'unknown').sort((a, b) => healthOf(a.health).rank - healthOf(b.health).rank);
    for (const p of busy) stops.push({ view: p.key, label: `${p.short} · ${healthOf(p.health).label}` });
    for (const p of pf.projects.filter((x) => x.health === 'running')) stops.push({ view: p.key, label: `${p.short} · 在跑` });
    if (allDecisions(pf).length) stops.push({ building: 'decision-wall', label: '决策墙' });
    const soon = upcomingDeadlines(pf)[0];
    if (soon) stops.push({ building: `arch:${soon.id}`, label: `截止 · ${soon.label}` });
    if (pf.hosts.length) stops.push({ view: 'plants', label: '电厂' });
  }
  const s = obj(state);
  if (arr(s.tasks).some((t) => t.status === 'running')) stops.push({ view: 'oldtown', label: '老城 · 有任务在跑' });
  else stops.push({ view: 'oldtown', label: '老城' });
  return stops;
}
