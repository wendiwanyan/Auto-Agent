/**
 * 空中群岛的布局（设计文档 §2.2）：纯数据和换算，不依赖 three。
 *
 * 坐标：x 向东，z 向南（北是 -z），地面 y = 0。老城（LAND x −46..38、z −30..30，东海到 x 66）不动。
 * 默认相机从西南往东北看：东北角在画面最上方，西南角最下方；高的东西尽量放在每块地台的北边和东边，免得挡住工位。
 */

export const OLD_TOWN = { x0: -46, x1: 66, z0: -30, z1: 30 };

/** 四块项目地台（§2.2）。plate 字段是 nw / ne / sw / se */
export const PLATE_RECTS = {
  nw: { x0: -70, x1: -18, z0: -100, z1: -48 },
  ne: { x0: 26, x1: 78, z0: -100, z1: -48 },
  sw: { x0: -70, x1: -18, z0: 48, z1: 100 },
  se: { x0: 26, x1: 78, z0: 48, z1: 100 },
};
export const PLATE_ORDER = ['nw', 'ne', 'sw', 'se'];
/** 登记里没写 plate 时的默认位置（空表，按 PLATE_ORDER 依次分配 nw / ne / sw / se） */
export const DEFAULT_PLATE = {};

/** 电厂和远处的灰色地块。主远程 GPU 机沿用老城东海上的现有小岛 */
export const PLANT_SITES = {
  primary: { x0: -12, x1: 20, z0: -90, z1: -60, kind: 'big' },
  workstation: { x0: 84, x1: 96, z0: 66, z1: 78, kind: 'small' },
  island: { x: 54, z: 2.5, kind: 'island' },
  remote1: { x0: 106, x1: 122, z0: -42, z1: -28, kind: 'far' },
  remote2: { x0: -104, x1: -88, z0: 2, z1: 16, kind: 'far' },
};
/** 没写位置的其他机器（未纳入管理的）依次放在这些灰色空位上。天池东岸（x 68–112、z −30–22）现在是主堡，东边的两个空位挪到了东南 */
export const SPARE_FAR = [
  { x0: 106, x1: 120, z0: 46, z1: 58 },
  { x0: -102, x1: -90, z0: -30, z1: -18 },
  { x0: 106, x1: 118, z0: 80, z1: 92 },
  { x0: -102, x1: -90, z0: 24, z1: 34 },
];

/** 截止大道：紧贴老城南沿，x −70 到 106，约 1.17 格一天，从当月 1 日起铺 150 天 */
export const AVENUE = { x0: -70, x1: 106, z0: 36, z1: 42, days: 150 };

/** 决策墙（你的办公室南边，正对大道）和对话亭的位置 */
export const WALL = { x0: -9.5, x1: 7.5, z: 27.6 };
export const HQ_KIOSK = { x: 10.6, z: 27.2 };

/** 整个群岛的外包框（不含平移余量） */
export const WORLD_BOX = { x0: -104, x1: 122, z0: -100, z1: 100 };
export const PAN_MARGIN = 10;

/* ---------- 地台内部：九列工位 ---------- */
/** 地台内的局部坐标：u = x − x0（向东），v = z − z0（向南） */
export const PLATE_W = 52;
export const DRIVER_U = 4.6;
export const COL_U0 = 10.2;
export const COL_PITCH = 4.55;
export const STATION = 3.3; // 工位边长
export const ROWS_V0 = 15.2; // 第一排中心
export const ROWS_SPAN = 28.6; // 排的总进深
export const ROW_PITCH_MAX = 5.1;
export const FRONT_V = 46.5; // 前沿（碑林、空地、对话亭）

export function colU(c) { return COL_U0 + (c - 1) * COL_PITCH; } // c = 1..9
export function rowPitch(n) { return Math.min(ROW_PITCH_MAX, ROWS_SPAN / Math.max(1, n)); }
export function rowV(i, n) { return ROWS_V0 + i * rowPitch(n); }

/** §2.3：三种主线各自的工位名（按九列的顺序） */
export const TRACK_STATIONS = {
  research: ['brief', 'lit', 'math', 'protocol', 'run', 'audit', 'figure', 'paper', 'submit'],
  competition: ['rules', 'intel', 'theory', 'rubric', 'train', 'arena', 'select', 'package', 'upload'],
  theory: ['brief', 'lit', 'counterex', 'statement', 'prove', 'gate', null, 'section', null],
};
export const COL_NAMES = ['定题', '情报', '理论', '立约', '生产', '验收', '成图', '成品', '交付'];
export const STATION_LABELS = {
  brief: '简报', lit: '文献', math: '反例与 Lean', protocol: '预注册', run: '实验', audit: '审计', figure: '关键图', paper: '论文', submit: '投稿',
  rules: '赛规与日历', intel: '回放与情报', theory: '理论', rubric: '评测口径', train: '训练与克星', arena: '对战场评测', select: '选型表', package: '提交包', upload: '上传与排名',
  counterex: '反例', statement: 'Lean 陈述', prove: '证明', gate: 'lean_gate', section: '理论节',
};
export const STATION_STATES = ['none', 'planned', 'external', 'active', 'blocked', 'paused', 'done', 'verified', 'failed', 'closed'];
export const STATE_TEXT = {
  none: '不需要', planned: '计划', external: '外部做的', active: '在跑', blocked: '卡住', paused: '你暂停', done: '完成', verified: '过关卡', failed: '失败', closed: '已关闭',
};
/** 四道闸（人工节点）所在的列：闸 1 在第 1 列前，闸 2·3 在第 4 列前，闸 4 在第 9 列前 */
export const GATE_COLS = [1, 4, 9];

/* ---------- 截止大道：日期 ↔ x ---------- */
const DAY = 86400000;
export function avenueStart(nowMs) {
  const d = new Date(nowMs);
  return new Date(d.getFullYear(), d.getMonth(), 1).getTime();
}
export function avenueX(ms, startMs) {
  const days = (ms - startMs) / DAY;
  return AVENUE.x0 + (days / AVENUE.days) * (AVENUE.x1 - AVENUE.x0);
}
export function avenueDays() { return AVENUE.days; }
export const DAY_MS = DAY;

/** 每格多少世界单位 */
export function avenueScale() { return (AVENUE.x1 - AVENUE.x0) / AVENUE.days; }

/* ---------- 视图 ---------- */
export function plateBox(r, pad = 4) {
  return { x0: r.x0 - pad, x1: r.x1 + pad, z0: r.z0 - pad, z1: r.z1 + pad, h: 14 };
}
