/**
 * Auto-Agent 小镇 · 三维场景（scene.js，开发者 B）
 *
 * createTown(container, { onPick, onHover, quality }) → town
 *   town.setData(state)          完整的 /api/state 快照；场景自己对账（增删工厂、排队箱子、进度环、计数）
 *   town.setEnvironment(env)     时间、太阳月亮、天气、风、季节；场景内部平滑过渡
 *   town.emit(kind, payload)     一次性特效：event / task-status / decision-opened / decision-answered /
 *                                notification / hub-tick / remote-poll / lightning
 *   town.focus(buildingId)       镜头平滑飞过去
 *   town.buildings()             [{id, name, screen: {x, y}, visible}]（screen 是容器内像素，指向本场景标签的上沿）
 *   town.setQuality('high'|'low')
 *   town.setViewInsets({left, right, top, bottom, avoid})  HUD 挡住的四边（像素），画面中心挪到空地上；
 *                                avoid 是右上角卡片和底部控制条的位置，默认视角下 GPU 岛的标签会露在卡片下面
 *   town.setView(name, {instant})  镜头飞到：'overview' 全景 · 'oldtown' 老城（= 现在的默认构图）· 任意项目 key
 *                                · 'plants' 电厂 · 'avenue' 截止大道 · '0'–'5' · 'H'；
 *                                也可以直接给建筑编号。群岛还没加载时先记下，加载好再飞。返回是否认得这个名字
 *   town.setLayers(layers)       图层开关：{power, pipes, relations, evidence, avenue, clocks, stones}，或数组 / 逗号分隔的字符串
 *                                （只列出要开的）；不传 = 全开
 *   town.setFilter(projectKey|null)  只看一个项目：其他街区降到 25% 不透明度
 *   town.dispose()
 *
 * 空中群岛：state.portfolio.enabled === true 时才动态加载 ./world/index.js，
 * 老城不动；enabled 不是 true（或没有这个字段）时只画老城。新的建筑编号另有对话亭 chat:<room>。
 * 点选回调新增 {type:'station'|'decision'|'gpu'|'deadline', id}（例：'p:proj:line:main:5'、'proj:D1'、'gpu1:0'、'proj-ddl'）；
 * buildings() 里同时列出这些点选目标（带 type 字段），以及每条负结果（type 'negative'）和每个自动化钟（type 'automation'）。
 *
 * 美术：3D 天空之城——云海上的浮空岩岛、环形石城、巨树、瀑布、飞艇。造型全部用 Three.js 基本几何体程序化生成
 * （天、云、岩、主堡在 ./skycity.js），不加载第三方模型；只叠几张 CC0 的细节贴图和一张 CC0 的天空 HDRI（assets/CREDITS.md），加载不到就退回纯色。
 * 相机是透视相机，"缩放"是沿用原来正交相机数值的虚拟量（见 4.1）。
 * 只从 'three' 和 'three/addons/...' 导入（three@0.160.0，经 import map）。
 * 接口和建筑编号以 town/SPEC.md 为准。
 */
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { CSS2DRenderer, CSS2DObject } from 'three/addons/renderers/CSS2DRenderer.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { createSky, createCloudSea, createWaterfalls, rockGeometry, rootsGeometry, debrisAround, buildCitadel, createAirships, createBirds, CITADEL } from './skycity.js';

/* ================================================================
 * 0. 常量、布局
 * ================================================================ */
const TAU = Math.PI * 2;
const DEG = Math.PI / 180;
const BELT_SPEED = 2.2; // 传送带速度（格/秒）
const BELT_TILE = 1.0; // 传送带纹理一节的长度
const BY = 0.36; // 地面传送带顶面高度
const HY = 2.7; // 高架传送带顶面高度
const DOCK_TOP = 0.64; // 工厂卸货台顶面（未缩放）
const CAM_DIST = 220; // 老的正交相机距离：只留给 world/ 模块做参考值
const CAM_FOV = 30; // 透视相机的竖直视角（度）
const MAX_FACTORIES = 14;

const CAP = { boxes: 420, dots: 1500, sparks: 240, smoke: 340, rings: 28, snow: 8000, rain: 4000 };
const LOW_CAP = { snow: 2500, rain: 1400 };

const LAND = { x0: -46, x1: 38, z0: -30, z1: 30 };
const SEA = { x0: 36.4, x1: 66 };
const SEA_Y = -0.34;
const BASE_Y = -5.2;

const SITE = {
  router: { x: 0, z: 0, name: '分拣中心' },
  'clock-tower': { x: -33, z: 0, name: '钟楼' },
  'registry-lean': { x: -36, z: -17, name: 'Lean 登记处' },
  'registry-protocol': { x: -26, z: -21, name: '协议登记处' },
  'approval-gate': { x: 9.5, z: -7, name: '审批闸口' },
  mayor: { x: -1, z: 20, name: '你的办公室' },
  reports: { x: 33, z: -21.5, name: '报告仓库' },
  'skip-chute': { x: 33.2, z: 20.6, name: '跳过滑道' },
  'post-office': { x: -14, z: 20, name: '邮局' },
  'radio-tower': { x: -24.5, z: 23.4, name: '飞书电台' },
  'cost-meter': { x: 9, z: 19.6, name: '电表' },
  'planning-office': { x: -36, z: 18.5, name: '规划局' },
  'ledger-vault': { x: 33.2, z: 2.5, name: '账本金库' },
  'remote-island': { x: 54, z: 2.5, name: 'GPU 岛' },
};
const FAC_X = 23.5;
const AUTO_BUS_X = 13.5;
const ASK_BUS_X = 16;
const DONE_BUS_X = 28.6;
const SKIP_BUS_X = 30.2;
const FZ_CENTER = -2;
const FZ_SPAN = 38;
const REP_Z = -21.5;
const REP_YARD_X0 = 29.7;
const CHUTE = { topX: 31.2, topZ: 18.6, binX: 34.7, binZ: 22.3 };
const MAIL = { x: 37.25, z: 26.8, y: 3.6 };
const BRIDGE = { x0: 36.6, x1: 48.7, z: 2.5, y: 0.55 };
const GATE_X = 9.5;
const GATE_Z = -7;
const ROAD = { westX: -19, southZ: 12, w: 2.4 };

const BTYPE = { inspection: '检验站', observatory: '天文台', forge: 'Lean 锻炉', lab: '实验室', workshop: '技能工坊', factory: '通用工厂' };
// unknown：中台重启时这个任务还在跑，结果不确定（不会自动重跑），箱子是紫色，进报告仓库
const STATUS_TEXT = { queued: '排队', pending_approval: '等批准', running: '运行中', done: '完成', failed: '失败', skipped: '跳过', rejected: '拒绝', unknown: '结果不确定' };
// resolved：失败或结果不确定、后来用 hub.py resolve 补记过"已收尾"的任务，状态不变，只换颜色
// other：中台以后才有的、小镇还不认识的状态，停在分拣中心旁边
const STATUS_HEX = { queued: 0x4f8dff, pending_approval: 0xffb52e, running: 0xffffff, done: 0x3ccb6c, failed: 0xff4d4d, resolved: 0xc9a46a, skipped: 0x9aa1aa, rejected: 0x7c828b, unknown: 0x8f6ae8, other: 0xc9b8ff, packet: 0xd9f3ff, letter: 0xfff6e2, capsule: 0x9fe8ff };

const PAL = {
  grass: 0x8cc063, grass2: 0x7bb356, grass3: 0xa3d074, sand: 0xe6dcb8, soil: 0x9b8468, soil2: 0x7d6a58, rock: 0x6e625a, deep: 0x4b4541,
  road: 0x9c9585, roadLine: 0xd6cdb4, paving: 0xd9d0ba, paving2: 0xc7bea7, concrete: 0xbab5a7, curb: 0xe6e0cf,
  cream: 0xefe7d2, cream2: 0xe3d9c0, peach: 0xe8cfae, white: 0xf4f0e6, white2: 0xe9ecea, brick: 0xb9755c, brick2: 0x9a5f4b,
  stone: 0xb9b1a0, stone2: 0x9f978a, teal: 0x3f9d98, mustard: 0xe7b64c, coral: 0xe9785b, navy: 0x3b4a6b, slate: 0x5b6475,
  roofRed: 0xc4654b, roofTeal: 0x4fa394, roofSlate: 0x566684, roofBrown: 0x8f5d40, roofPurple: 0x7868b8, roofBlue: 0x4f7fb6, roofOrange: 0xcf8440,
  metal: 0xb9c0ca, metalDark: 0x5a616e, iron: 0x3f434d, gold: 0xd9b04c, wood: 0x9b6b43, woodDark: 0x6d4a30,
  beltBed: 0x4a4e5c, beltRail: 0xd9a441, beltLeg: 0xb0a996, inspect: 0xd5dee8, lavender: 0xe9e1fb, mint: 0xdff1ea,
};

const SEASON_COLORS = {
  spring: { round: [0x8fd36a, 0x7cc95e, 0xa6dd7a, 0xf4b4cc, 0x9ad66d, 0xf7c8da], pine: [0x4f9a5a, 0x5aa565] },
  summer: { round: [0x4fa84a, 0x5cb85a, 0x3e9a45, 0x6cbf55, 0x58ae4e, 0x49a04c], pine: [0x3f8a4f, 0x458f55] },
  autumn: { round: [0xe8923a, 0xd9622f, 0xf0b43c, 0xc94a2b, 0xa9b84a, 0xe07a35], pine: [0x3f8050, 0x4a8a58] },
  winter: { round: [0xa39383, 0x9a8c7e, 0xb0a294, 0x8d8f7e, 0xa8998a, 0x958676], pine: [0x356b48, 0x3d7550] },
};

const WEATHER = {
  clear: { cloud: 0.05, rain: 0, snow: 0, fog: 0, storm: 0, cov: 0.07, str: 0.3, puffs: 3 },
  partly: { cloud: 0.35, rain: 0, snow: 0, fog: 0, storm: 0, cov: 0.38, str: 0.32, puffs: 7 },
  cloudy: { cloud: 0.82, rain: 0, snow: 0, fog: 0.12, storm: 0, cov: 0.62, str: 0.09, puffs: 12 },
  fog: { cloud: 0.6, rain: 0, snow: 0, fog: 1, storm: 0, cov: 0.5, str: 0.06, puffs: 4 },
  drizzle: { cloud: 0.75, rain: 0.28, snow: 0, fog: 0.15, storm: 0, cov: 0.6, str: 0.1, puffs: 11 },
  rain: { cloud: 0.86, rain: 0.62, snow: 0, fog: 0.2, storm: 0, cov: 0.6, str: 0.08, puffs: 12 },
  heavy_rain: { cloud: 0.95, rain: 1, snow: 0, fog: 0.32, storm: 0.15, cov: 0.6, str: 0.06, puffs: 12 },
  snow: { cloud: 0.78, rain: 0, snow: 0.58, fog: 0.15, storm: 0, cov: 0.6, str: 0.08, puffs: 11 },
  heavy_snow: { cloud: 0.93, rain: 0, snow: 1, fog: 0.35, storm: 0, cov: 0.6, str: 0.05, puffs: 12 },
  thunder: { cloud: 1, rain: 0.92, snow: 0, fog: 0.22, storm: 1, cov: 0.6, str: 0.06, puffs: 12 },
};
const WEATHER_KEYS = ['cloud', 'rain', 'snow', 'fog', 'storm', 'cov', 'str'];

/* ================================================================
 * 1. 小工具
 * ================================================================ */
const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const arr = (v) => (Array.isArray(v) ? v : []);
const obj = (v) => (isObj(v) ? v : {});
const num = (v, d = null) => (typeof v === 'number' && Number.isFinite(v) ? v : d);
const str = (v, d = '') => (typeof v === 'string' ? v : v == null ? d : String(v));
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const lerp = (a, b, t) => a + (b - a) * t;
const smoothstep = (a, b, x) => {
  const t = clamp((x - a) / (b - a), 0, 1);
  return t * t * (3 - 2 * t);
};
const approach = (cur, target, dt, tau) => cur + (target - cur) * (1 - Math.exp(-dt / Math.max(1e-3, tau)));
const easeInOut = (t) => (t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2);
const wrapPi = (a) => {
  let x = (a + Math.PI) % TAU;
  if (x < 0) x += TAU;
  return x - Math.PI;
};
function makeRng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function hashStr(s) {
  let h = 2166136261 >>> 0;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return h;
}
function parseMs(v) {
  if (v instanceof Date) return Number.isFinite(v.getTime()) ? v.getTime() : null;
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  if (typeof v === 'string' && v) {
    const t = Date.parse(v);
    return Number.isFinite(t) ? t : null;
  }
  return null;
}
function fmtDur(sec) {
  if (sec == null || !Number.isFinite(sec)) return '—';
  const s0 = Math.max(0, Math.round(sec));
  const d = Math.floor(s0 / 86400);
  const h = Math.floor((s0 % 86400) / 3600);
  const m = Math.floor((s0 % 3600) / 60);
  const s = s0 % 60;
  if (d > 0) return `${d} 天 ${h} 小时`;
  if (h > 0) return `${h} 小时 ${m} 分`;
  if (m > 0) return `${m} 分 ${String(s).padStart(2, '0')} 秒`;
  return `${s} 秒`;
}
function fmtUsd(v) {
  if (v == null || !Number.isFinite(v)) return '—';
  return '$' + (Math.abs(v) < 100 ? v.toFixed(2) : v.toFixed(0));
}
function fmtWhenShort(ms) {
  if (ms == null) return '—';
  const d = new Date(ms), now = new Date();
  const p = (n) => String(n).padStart(2, '0');
  const hm = `${p(d.getHours())}:${p(d.getMinutes())}`;
  return d.toDateString() === now.toDateString() ? hm : `${d.getMonth() + 1}月${d.getDate()}日 ${hm}`;
}
function shortText(s, n) {
  const t = str(s);
  return t.length > n ? t.slice(0, n - 1) + '…' : t;
}
/** 场景内部接住的错误：打到控制台，同时交给页面的报错收集（index.html 的 #debug-errors，无头检查靠它；同样的报错只记一次） */
function report(label, err) {
  console.error(`[town] ${label}`, err);
  try {
    if (typeof window !== 'undefined' && typeof window.__townDebug === 'function') window.__townDebug(`town.${label}`, err);
  } catch (e) { /* 报错通道本身出问题时不再抛 */ }
}
function inferBuilding(r) {
  if (str(r.kind) === 'checks') return 'inspection';
  const sk = str(r.skill);
  if (sk === 'lit-scan') return 'observatory';
  if (sk === 'lean-prove') return 'forge';
  if (sk === 'run-experiment') return 'lab';
  if (sk === 'skill-retro') return 'workshop';
  return 'factory';
}

/* ---------- 几何体工具 ---------- */
function prep(g, keepColor = false) {
  let out = g;
  if (g.index) {
    out = g.toNonIndexed();
    g.dispose();
  }
  for (const k of Object.keys(out.attributes)) {
    if (k === 'position' || k === 'normal' || (keepColor && k === 'color')) continue;
    out.deleteAttribute(k);
  }
  if (!out.attributes.normal) out.computeVertexNormals();
  return out;
}
function triOut(out, a, b, c, ox, oy, oz) {
  const ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
  const vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
  const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
  if (nx * ox + ny * oy + nz * oz < 0) out.push(a[0], a[1], a[2], c[0], c[1], c[2], b[0], b[1], b[2]);
  else out.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
}
function quadOut(out, a, b, c, d, ox, oy, oz) {
  triOut(out, a, b, c, ox, oy, oz);
  triOut(out, a, c, d, ox, oy, oz);
}
function geoFromPositions(pos) {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.computeVertexNormals();
  return g;
}
/** 凸多面体：自动按质心修正三角形朝向 */
function convexGeo(tris) {
  let cx = 0, cy = 0, cz = 0, n = 0;
  for (const t of tris) for (const p of t) { cx += p[0]; cy += p[1]; cz += p[2]; n++; }
  cx /= n; cy /= n; cz /= n;
  const pos = [];
  for (const [a, b, c] of tris) triOut(pos, a, b, c, (a[0] + b[0] + c[0]) / 3 - cx, (a[1] + b[1] + c[1]) / 3 - cy, (a[2] + b[2] + c[2]) / 3 - cz);
  return geoFromPositions(pos);
}
function prismGeo() {
  const A0 = [-0.5, 0, 0.5], B0 = [0.5, 0, 0.5], C0 = [0, 1, 0.5];
  const A1 = [-0.5, 0, -0.5], B1 = [0.5, 0, -0.5], C1 = [0, 1, -0.5];
  return convexGeo([[A0, B0, C0], [A1, C1, B1], [A0, A1, B1], [A0, B1, B0], [B0, B1, C1], [B0, C1, C0], [C0, C1, A1], [C0, A1, A0]]);
}
/** 沿折线挤出一个凸截面：prof = [[横向, 竖向], ...]，lats = 每个点的横向单位向量（XZ 平面） */
function extrude(out, pts, lats, prof, caps = true) {
  const n = pts.length, m = prof.length;
  if (n < 2) return;
  let pcx = 0, pcy = 0;
  for (const p of prof) { pcx += p[0]; pcy += p[1]; }
  pcx /= m; pcy /= m;
  const P = (i, j) => {
    const p = pts[i], l = lats[i], q = prof[j];
    return [p.x + l.x * q[0], p.y + q[1], p.z + l.y * q[0]];
  };
  for (let i = 0; i < n - 1; i++) {
    const l = lats[i];
    for (let j = 0; j < m; j++) {
      const j2 = (j + 1) % m;
      const ox = (prof[j][0] + prof[j2][0]) * 0.5 - pcx, oy = (prof[j][1] + prof[j2][1]) * 0.5 - pcy;
      quadOut(out, P(i, j), P(i, j2), P(i + 1, j2), P(i + 1, j), l.x * ox, oy, l.y * ox);
    }
  }
  if (caps) {
    const d0 = new THREE.Vector3().subVectors(pts[1], pts[0]).normalize();
    const d1 = new THREE.Vector3().subVectors(pts[n - 1], pts[n - 2]).normalize();
    for (let j = 1; j < m - 1; j++) {
      triOut(out, P(0, 0), P(0, j), P(0, j + 1), -d0.x, -d0.y, -d0.z);
      triOut(out, P(n - 1, 0), P(n - 1, j), P(n - 1, j + 1), d1.x, d1.y, d1.z);
    }
  }
}
function lateralsOf(pts) {
  const n = pts.length;
  return pts.map((p, i) => {
    const a = pts[Math.max(0, i - 1)], b = pts[Math.min(n - 1, i + 1)];
    const dx = b.x - a.x, dz = b.z - a.z;
    const l = Math.hypot(dx, dz) || 1;
    return new THREE.Vector2(-dz / l, dx / l);
  });
}

/* ---------- 折线路径 ---------- */
class Path {
  constructor(points) {
    const pts = [];
    for (const p of points) if (!pts.length || pts[pts.length - 1].distanceToSquared(p) > 1e-8) pts.push(p);
    if (pts.length === 1) pts.push(pts[0].clone().add(new THREE.Vector3(0.01, 0, 0)));
    this.pts = pts;
    this.cum = new Float32Array(pts.length);
    let L = 0;
    for (let i = 1; i < pts.length; i++) {
      L += pts[i].distanceTo(pts[i - 1]);
      this.cum[i] = L;
    }
    this.length = L;
  }
  seg(s) {
    const c = this.cum;
    if (s <= 0) return 0;
    if (s >= this.length) return Math.max(0, c.length - 2);
    let lo = 0, hi = c.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (c[mid] <= s) lo = mid;
      else hi = mid;
    }
    return lo;
  }
  at(s, out = new THREE.Vector3()) {
    const n = this.pts.length;
    if (n === 0) return out.set(0, 0, 0);
    s = clamp(s, 0, this.length);
    const i = this.seg(s);
    const a = this.pts[i], b = this.pts[Math.min(n - 1, i + 1)];
    const L = this.cum[Math.min(n - 1, i + 1)] - this.cum[i];
    return out.lerpVectors(a, b, L > 1e-6 ? (s - this.cum[i]) / L : 0);
  }
  dir(s, out = new THREE.Vector3()) {
    const i = this.seg(clamp(s, 0, this.length));
    const a = this.pts[i], b = this.pts[Math.min(this.pts.length - 1, i + 1)];
    out.subVectors(b, a);
    if (out.lengthSq() < 1e-10) out.set(1, 0, 0);
    return out.normalize();
  }
  /** 离点 p 最近的弧长（粗略） */
  nearest(p) {
    let best = 0, bd = Infinity;
    const a = new THREE.Vector3();
    const steps = Math.max(8, Math.ceil(this.length / 0.5));
    for (let k = 0; k <= steps; k++) {
      const s = (this.length * k) / steps;
      const d = this.at(s, a).distanceToSquared(p);
      if (d < bd) { bd = d; best = s; }
    }
    return best;
  }
  slicePts(s0, s1) {
    s0 = clamp(s0, 0, this.length);
    s1 = clamp(s1, 0, this.length);
    if (s1 <= s0 + 1e-4) return [this.at(s0), this.at(Math.min(this.length, s0 + 1e-3))];
    const out = [this.at(s0)];
    for (let i = 0; i < this.pts.length; i++) if (this.cum[i] > s0 && this.cum[i] < s1) out.push(this.pts[i].clone());
    out.push(this.at(s1));
    return out;
  }
}
const V3 = (p) => new THREE.Vector3(p[0], p[1], p[2]);
function roundCorners(pts, radius = 1.25, segs = 5) {
  if (pts.length < 3) return pts.map((p) => p.clone());
  const out = [pts[0].clone()];
  const a = new THREE.Vector3(), c = new THREE.Vector3();
  for (let i = 1; i < pts.length - 1; i++) {
    const P = pts[i];
    a.subVectors(pts[i - 1], P);
    c.subVectors(pts[i + 1], P);
    const la = a.length(), lc = c.length();
    if (la < 1e-4 || lc < 1e-4) { out.push(P.clone()); continue; }
    a.divideScalar(la);
    c.divideScalar(lc);
    if (a.dot(c) < -0.9995) { out.push(P.clone()); continue; }
    const r = Math.min(radius, la * 0.48, lc * 0.48);
    const p1 = P.clone().addScaledVector(a, r), p2 = P.clone().addScaledVector(c, r);
    for (let k = 0; k <= segs; k++) {
      const t = k / segs, u = 1 - t;
      out.push(new THREE.Vector3(
        u * u * p1.x + 2 * u * t * P.x + t * t * p2.x,
        u * u * p1.y + 2 * u * t * P.y + t * t * p2.y,
        u * u * p1.z + 2 * u * t * P.z + t * t * p2.z,
      ));
    }
  }
  out.push(pts[pts.length - 1].clone());
  return out;
}
function perpXZ(a, b) {
  const dx = b[0] - a[0], dz = b[2] - a[2];
  const l = Math.hypot(dx, dz);
  return l < 1e-6 ? [0, 0] : [-dz / l, dx / l];
}
function offsetCtrl(ctrl, d) {
  if (!d) return ctrl.map((p) => p.slice());
  const n = ctrl.length, out = [];
  for (let i = 0; i < n; i++) {
    const p = ctrl[i];
    const n1 = i > 0 ? perpXZ(ctrl[i - 1], p) : perpXZ(p, ctrl[i + 1]);
    const n2 = i < n - 1 ? perpXZ(p, ctrl[i + 1]) : n1;
    let mx = n1[0] + n2[0], mz = n1[1] + n2[1];
    const ml = Math.hypot(mx, mz);
    if (ml < 1e-6) { mx = n1[0]; mz = n1[1]; } else { mx /= ml; mz /= ml; }
    const cs = mx * n1[0] + mz * n1[1];
    const k = d / Math.max(0.35, cs);
    out.push([p[0] + mx * k, p[1], p[2] + mz * k]);
  }
  return out;
}
function catenary(a, b, sag, n = 16) {
  const out = [];
  for (let i = 0; i <= n; i++) {
    const t = i / n;
    out.push(new THREE.Vector3(lerp(a.x, b.x, t), lerp(a.y, b.y, t) - sag * 4 * t * (1 - t), lerp(a.z, b.z, t)));
  }
  return out;
}

/* ================================================================
 * 2. 样式（标签只依赖这里注入的 <style>，类名前缀 tw-）
 * ================================================================ */
const STYLE_ID = 'tw-style-v2';
const STYLE_TEXT = `
.tw-root{position:absolute;inset:0;overflow:hidden;background:#9fc6ea;touch-action:none;-webkit-user-select:none;user-select:none;-webkit-tap-highlight-color:transparent}
.tw-root canvas.tw-gl{position:absolute;left:0;top:0;width:100%;height:100%;display:block;outline:none;cursor:grab}
.tw-root canvas.tw-gl.tw-pointing{cursor:pointer}
.tw-root canvas.tw-gl:active{cursor:grabbing}
.tw-labels{position:absolute;left:0;top:0;pointer-events:none;overflow:hidden;font-family:system-ui,-apple-system,"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC","Microsoft YaHei",sans-serif}
.tw-lw{pointer-events:none}
.tw-ls{will-change:transform}
.tw-inline .tw-n,.tw-inline .tw-s{display:inline}
.tw-inline .tw-s:not(:empty)::before{content:" · ";color:#9aa6bd}
.tw-label{pointer-events:auto;cursor:pointer;display:inline-block;margin-bottom:5px;padding:3px 9px 4px;border-radius:10px;background:rgba(17,27,48,.78);color:#fff;font-size:12px;font-weight:600;line-height:1.3;text-align:center;white-space:nowrap;border:1px solid rgba(222,190,124,.42);box-shadow:0 3px 10px rgba(12,22,44,.3);transform-origin:50% 100%;transition:transform .18s ease,background-color .25s ease,box-shadow .18s ease,opacity .25s ease}
.tw-label .tw-s{font-size:11px;font-weight:500;color:#f6dfa6;margin-top:1px;white-space:pre-line}
.tw-label .tw-s:empty{display:none}
.tw-label .tw-x{display:none;font-size:11px;font-weight:500;color:#cfe3ff;margin-top:1px;white-space:pre-line}
.tw-detail .tw-label .tw-x:not(:empty){display:block}
.tw-label.tw-run{border-color:rgba(255,255,255,.6);box-shadow:0 0 0 1px rgba(255,255,255,.25),0 3px 12px rgba(120,220,255,.35)}
.tw-label.tw-wait{background:rgba(176,108,8,.9)}
.tw-label.tw-wait .tw-s,.tw-label.tw-wait .tw-x{color:#fff1c9}
.tw-label.tw-bad{background:rgba(170,38,38,.9)}
.tw-label.tw-bad .tw-s{color:#ffd9d2}
.tw-label.tw-unknown{background:rgba(98,66,188,.9)}
.tw-label.tw-unknown .tw-s{color:#e6dcff}
.tw-label.tw-off{background:rgba(64,68,80,.86);color:#d9dde4}
.tw-label.tw-off .tw-s{color:#c2c7d0}
.tw-label.tw-hot{transform:scale(1.08);background:rgba(255,196,84,.96);color:#2a1c04;box-shadow:0 0 0 2px rgba(255,255,255,.92),0 6px 16px rgba(0,0,0,.35)}
.tw-label.tw-hot .tw-s,.tw-label.tw-hot .tw-x{color:#4a3208}
.tw-label.tw-sel{box-shadow:0 0 0 2px #7fe3ff,0 6px 16px rgba(0,0,0,.35)}
.tw-compact .tw-label .tw-s,.tw-compact .tw-label .tw-x{display:none}
.tw-compact .tw-label{font-size:11px;padding:2px 7px}
.tw-tiny .tw-label{display:none}
.tw-tiny .tw-label.tw-keep{display:inline-block}
.tw-badge{pointer-events:none;min-width:22px;height:22px;padding:0 6px;border-radius:11px;background:#e5484d;color:#fff;font:700 13px/22px system-ui,-apple-system,sans-serif;text-align:center;box-shadow:0 0 0 2px #fff,0 4px 10px rgba(0,0,0,.3);animation:tw-bob 1.4s ease-in-out infinite}
.tw-alert{pointer-events:none;padding:4px 10px;border-radius:8px;background:#d92d2d;color:#fff;font:700 13px/1.2 system-ui,-apple-system,"PingFang SC",sans-serif;box-shadow:0 0 0 2px rgba(255,255,255,.85),0 6px 16px rgba(0,0,0,.35);animation:tw-blink 1.2s ease-in-out infinite}
.tw-hidden{display:none !important}
.tw-demo{position:absolute;left:50%;top:10px;transform:translateX(-50%);padding:4px 12px;border-radius:8px;background:#ff8a00;color:#1d1300;font:700 13px system-ui,-apple-system,"PingFang SC",sans-serif;pointer-events:none;z-index:5;box-shadow:0 4px 12px rgba(0,0,0,.3)}
@keyframes tw-bob{0%,100%{transform:translateY(0)}50%{transform:translateY(-4px)}}
@keyframes tw-blink{0%,100%{opacity:1}50%{opacity:.45}}
`;
let styleUsers = 0;
function injectStyle() {
  styleUsers++;
  if (document.getElementById(STYLE_ID)) return;
  const s = document.createElement('style');
  s.id = STYLE_ID;
  s.textContent = STYLE_TEXT;
  document.head.appendChild(s);
}
function releaseStyle() {
  styleUsers = Math.max(0, styleUsers - 1);
  if (!styleUsers) {
    const s = document.getElementById(STYLE_ID);
    if (s) s.remove();
  }
}

/* ================================================================
 * 3. 着色器片段：积雪、湿地、云影、树摇
 * ================================================================ */
const PATCH_VERT_PARS = `
varying vec3 vTwW;
uniform float uTwTime;
uniform vec2 uTwWind;
uniform float uTwSway;
`;
const PATCH_VERT_WORLD = `
{
  vec4 twW = vec4( transformed, 1.0 );
  #ifdef USE_INSTANCING
    twW = instanceMatrix * twW;
  #endif
  vTwW = ( modelMatrix * twW ).xyz;
}
`;
const PATCH_SWAY_PROJECT = `
vec4 twP = vec4( transformed, 1.0 );
#ifdef USE_INSTANCING
  twP = instanceMatrix * twP;
  float twPh = instanceMatrix[3].x * 0.37 + instanceMatrix[3].z * 0.61;
#else
  float twPh = 0.0;
#endif
float twH = max( transformed.y, 0.0 );
twP.xz += uTwWind * ( twH * twH ) * uTwSway * ( 0.62 + 0.38 * sin( uTwTime * 2.3 + twPh ) );
vec4 mvPosition = modelViewMatrix * twP;
gl_Position = projectionMatrix * mvPosition;
vTwW = ( modelMatrix * twP ).xyz;
`;
const PATCH_FRAG_PARS = `
varying vec3 vTwW;
uniform float uTwSnow;
uniform float uTwWet;
uniform float uTwCov;
uniform float uTwStr;
uniform vec2 uTwCloudOff;
#ifdef TW_DETAIL
uniform sampler2D uTwDet;
uniform vec3 uTwDetP; // x 尺度 · y 强度 · z 贴图平均亮度的倒数
#endif
float twHash( vec2 p ) { return fract( sin( dot( p, vec2( 127.1, 311.7 ) ) ) * 43758.5453 ); }
float twNoise( vec2 p ) {
  vec2 i = floor( p ); vec2 f = fract( p ); vec2 u = f * f * ( 3.0 - 2.0 * f );
  return mix( mix( twHash( i ), twHash( i + vec2( 1.0, 0.0 ) ), u.x ), mix( twHash( i + vec2( 0.0, 1.0 ) ), twHash( i + vec2( 1.0, 1.0 ) ), u.x ), u.y );
}
`;
const PATCH_FRAG_MAIN = `
{
  vec3 twN = inverseTransformDirection( normal, viewMatrix );
  float twUp = clamp( twN.y, 0.0, 1.0 );
  #ifdef TW_DETAIL
  {
    // 细节贴图：按世界坐标从三个方向投上去，只给顶点色添纹理，不改色调
    vec3 twB = abs( twN ); twB *= twB; twB /= ( twB.x + twB.y + twB.z );
    vec3 twD = texture2D( uTwDet, vTwW.zy * uTwDetP.x ).rgb * twB.x + texture2D( uTwDet, vTwW.xz * uTwDetP.x ).rgb * twB.y + texture2D( uTwDet, vTwW.xy * uTwDetP.x ).rgb * twB.z;
    diffuseColor.rgb *= mix( vec3( 1.0 ), twD * uTwDetP.z, uTwDetP.y );
  }
  #endif
  float twCover = 0.0;
  #ifndef TW_NOSNOW
    float twN1 = twNoise( vTwW.xz * 0.55 ) * 0.62 + twNoise( vTwW.xz * 2.7 ) * 0.38;
    twCover = smoothstep( 0.42, 0.78, twUp ) * smoothstep( twN1 * 0.75, twN1 * 0.75 + 0.2, uTwSnow * 1.08 );
    diffuseColor.rgb = mix( diffuseColor.rgb, vec3( 0.93, 0.955, 1.0 ), twCover );
    roughnessFactor = mix( roughnessFactor, 0.92, twCover );
  #endif
  float twWet = uTwWet * smoothstep( 0.45, 0.95, twUp ) * ( 1.0 - twCover );
  diffuseColor.rgb *= 1.0 - 0.34 * twWet;
  roughnessFactor = mix( roughnessFactor, 0.14, twWet * 0.9 );
  float twC = clamp( ( twNoise( vTwW.xz * 0.05 + uTwCloudOff ) * 0.68 + twNoise( vTwW.xz * 0.13 - uTwCloudOff * 1.3 ) * 0.32 - 0.5 ) * 2.1 + 0.5, 0.0, 1.0 );
  float twShade = smoothstep( 1.0 - uTwCov - 0.07, 1.0 - uTwCov + 0.07, twC );
  diffuseColor.rgb *= 1.0 - uTwStr * twShade;
}
`;

/* ================================================================
 * 4. 主入口
 * ================================================================ */
export function createTown(container, opts = {}) {
  if (!container || typeof container.appendChild !== 'function') throw new Error('createTown 需要一个容器元素');
  const onPick = typeof opts.onPick === 'function' ? opts.onPick : null;
  const onHover = typeof opts.onHover === 'function' ? opts.onHover : null;
  let quality = opts.quality === 'low' ? 'low' : 'high';
  const demoBadge = opts.demoBadge === true;

  let simOffset = 0; // 调试用的 _advance() 会把内部时钟往前拨
  const nowMs = () => performance.now() + simOffset;
  const disposables = new Set();
  const track = (x) => {
    if (x) disposables.add(x);
    return x;
  };

  /* ---------- 4.1 DOM、渲染器、相机 ---------- */
  injectStyle();
  try {
    if (getComputedStyle(container).position === 'static') container.style.position = 'relative';
  } catch (e) { /* 容器还没挂到文档上也没关系 */ }
  const rootEl = document.createElement('div');
  rootEl.className = 'tw-root';
  container.appendChild(rootEl);

  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
  } catch (err) {
    rootEl.remove();
    releaseStyle();
    throw new Error('浏览器不支持 WebGL，3D 小镇画不出来');
  }
  renderer.domElement.className = 'tw-gl';
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.setPixelRatio(pixelRatioFor(quality));
  rootEl.appendChild(renderer.domElement);

  const labelRenderer = new CSS2DRenderer();
  labelRenderer.domElement.className = 'tw-labels';
  rootEl.appendChild(labelRenderer.domElement);

  let demoEl = null;
  if (demoBadge) {
    demoEl = document.createElement('div');
    demoEl.className = 'tw-demo tw-hidden';
    demoEl.textContent = '演示数据';
    rootEl.appendChild(demoEl);
  }

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(0xbfd8ea, 400, 2400);
  // 天空之城：透视相机。"缩放"是个虚拟量（和原来正交相机的 zoom 同一套数值）：缩放 1 时镜头目标点所在的平面上
  // 看得到 VIEW.h 格高；缩放越大镜头离目标越近。标签分档、取景、阴影范围都还按这个缩放算。
  const camera = new THREE.PerspectiveCamera(CAM_FOV, 1.6, 2, 6000);
  const VIEW = { w: 120, h: 76 };
  const ZOOM = { min: 0.62, max: 5.5 };
  const CAM_TAN = Math.tan((CAM_FOV * DEG) / 2);
  // 透视下近处显得大：同样的缩放，镜头再退 PERSP_FIT 倍，取景和原来的正交构图差不多
  const PERSP_FIT = 1.16;
  const distFor = (z) => (VIEW.h * PERSP_FIT) / (2 * CAM_TAN * Math.max(1e-3, z));
  // 默认视角：老城、天池和主堡一起入画，比原来略低一点，看得到岩底和云海
  const HOME = { target: new THREE.Vector3(28, 0, -4), az: -0.6, polar: 1.0, zoom: 0.68 };
  function placeCamera(target, az, polar) {
    const d = distFor(HOME.zoom);
    camera.position.set(
      target.x + d * Math.sin(polar) * Math.sin(az),
      target.y + d * Math.cos(polar),
      target.z + d * Math.sin(polar) * Math.cos(az),
    );
    camera.lookAt(target);
  }
  placeCamera(HOME.target, HOME.az, HOME.polar);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.copy(HOME.target);
  controls.enableDamping = true;
  controls.dampingFactor = 0.09;
  controls.screenSpacePanning = false;
  controls.minPolarAngle = 0.38;
  controls.maxPolarAngle = 1.46; // 可以压到接近平视：看得到地平线、云海和岛底
  controls.minDistance = distFor(ZOOM.max);
  controls.maxDistance = distFor(ZOOM.min);
  controls.zoomSpeed = 1.1;
  controls.rotateSpeed = 0.55;
  controls.zoomToCursor = true;
  controls.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.ROTATE };
  controls.touches = { ONE: THREE.TOUCH.PAN, TWO: THREE.TOUCH.DOLLY_ROTATE };
  controls.update();
  /** 现在的缩放（由镜头到目标点的距离换算） */
  function camZoom() { return (VIEW.h * PERSP_FIT) / (2 * CAM_TAN * Math.max(1e-3, camera.position.distanceTo(controls.target))); }
  /** 按缩放把镜头沿视线推近或拉远，方向不变 */
  function setCamZoom(z) {
    _v3.subVectors(camera.position, controls.target);
    if (_v3.lengthSq() < 1e-6) _v3.set(0, 1, 0);
    camera.position.copy(controls.target).add(_v3.setLength(distFor(clamp(z, ZOOM.min, ZOOM.max))));
  }
  function setZoomRange(min, max) {
    ZOOM.min = min;
    ZOOM.max = max;
    controls.minDistance = distFor(max);
    controls.maxDistance = distFor(min);
  }

  /* ---------- 4.2 共享 uniform 和材质 ---------- */
  const U = {
    time: { value: 0 }, snow: { value: 0 }, wet: { value: 0 }, cov: { value: 0.07 }, str: { value: 0.3 },
    cloudOff: { value: new THREE.Vector2(0, 0) }, wind: { value: new THREE.Vector2(0.4, 0) }, sway: { value: 0.03 },
  };
  // 细节贴图（Poly Haven，CC0，见 assets/CREDITS.md）：加载到之前是 1×1 的白图，等于不叠；加载失败就一直不叠
  const DETAIL = {
    rock: { file: 'rock_face_03_diff.jpg', scale: 0.055, k: 0.8 },
    wall: { file: 'castle_wall_slates_diff.jpg', scale: 0.2, k: 0.62 },
    tile: { file: 'stone_tiles_02_diff.jpg', scale: 0.3, k: 0.6 },
    grass: { file: 'aerial_grass_rock_diff.jpg', scale: 0.04, k: 0.42 },
    moss: { file: 'mossy_rock_diff.jpg', scale: 0.09, k: 0.6 },
  };
  const whiteTex = track(new THREE.DataTexture(new Uint8Array([255, 255, 255, 255]), 1, 1));
  whiteTex.needsUpdate = true;
  const ASSET_BASE = new URL('./assets/', import.meta.url);
  function detailOf(name) {
    const d = DETAIL[name];
    if (!d) return null;
    if (d.u) return d;
    d.u = { value: whiteTex };
    d.p = { value: new THREE.Vector3(d.scale, 0, 1) };
    try {
      new THREE.TextureLoader().load(new URL('textures/' + d.file, ASSET_BASE).href, (tex) => {
        if (disposed) { tex.dispose(); return; }
        tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
        tex.colorSpace = THREE.SRGBColorSpace;
        tex.anisotropy = 4;
        // 贴图的平均亮度（线性空间）：叠上去以后整体亮度不变
        let mean = 0.25;
        try {
          const cv = document.createElement('canvas');
          cv.width = cv.height = 16;
          const cx = cv.getContext('2d', { willReadFrequently: true });
          cx.drawImage(tex.image, 0, 0, 16, 16);
          const px = cx.getImageData(0, 0, 16, 16).data;
          let sum = 0;
          for (let i = 0; i < px.length; i += 4) sum += Math.pow((px[i] * 0.3 + px[i + 1] * 0.55 + px[i + 2] * 0.15) / 255, 2.2);
          mean = clamp(sum / (px.length / 4), 0.04, 0.9);
        } catch (e) { /* 读不到像素就用默认值 */ }
        d.u.value = track(tex);
        d.p.value.set(d.scale, d.k, 1 / mean);
      }, undefined, () => { /* 没有这张贴图：照旧用纯色 */ });
    } catch (e) { /* ignore */ }
    return d;
  }
  function patchMat(m, { sway = false, nosnow = false, det = null } = {}) {
    const D = det ? detailOf(det) : null;
    m.onBeforeCompile = (sh) => {
      if (D) { sh.uniforms.uTwDet = D.u; sh.uniforms.uTwDetP = D.p; }
      sh.uniforms.uTwTime = U.time;
      sh.uniforms.uTwWind = U.wind;
      sh.uniforms.uTwSway = U.sway;
      sh.uniforms.uTwSnow = U.snow;
      sh.uniforms.uTwWet = U.wet;
      sh.uniforms.uTwCov = U.cov;
      sh.uniforms.uTwStr = U.str;
      sh.uniforms.uTwCloudOff = U.cloudOff;
      let vs = sh.vertexShader.replace('#include <common>', '#include <common>\n' + PATCH_VERT_PARS);
      vs = sway ? vs.replace('#include <project_vertex>', PATCH_SWAY_PROJECT) : vs.replace('#include <project_vertex>', '#include <project_vertex>\n' + PATCH_VERT_WORLD);
      sh.vertexShader = vs;
      sh.fragmentShader = sh.fragmentShader
        .replace('#include <common>', '#include <common>\n' + (nosnow ? '#define TW_NOSNOW\n' : '') + (D ? '#define TW_DETAIL\n' : '') + PATCH_FRAG_PARS)
        .replace('#include <normal_fragment_maps>', '#include <normal_fragment_maps>\n' + PATCH_FRAG_MAIN);
    };
    m.customProgramCacheKey = () => 'tw2' + (sway ? 's' : '') + (nosnow ? 'n' : '') + (D ? 'd' : '');
    return m;
  }
  const matCache = new Map();
  function mat(color, o = {}) {
    const key = [color, o.r ?? 0.86, o.m ?? 0, o.e ?? 0, o.ei ?? 1, o.op ?? 1, o.sway ? 1 : 0, o.nosnow ? 1 : 0, o.vc ? 1 : 0, o.ds ? 1 : 0, o.det || ''].join('|');
    let m = matCache.get(key);
    if (m) return m;
    m = new THREE.MeshStandardMaterial({ color, roughness: o.r ?? 0.86, metalness: o.m ?? 0, flatShading: true, vertexColors: !!o.vc });
    if (o.e) { m.emissive.setHex(o.e); m.emissiveIntensity = o.ei ?? 1; }
    if ((o.op ?? 1) < 1) { m.transparent = true; m.opacity = o.op; m.depthWrite = false; }
    if (o.ds) m.side = THREE.DoubleSide;
    patchMat(m, { sway: !!o.sway, nosnow: !!o.nosnow, det: o.det || null });
    matCache.set(key, m);
    return track(m);
  }
  /** 会被逐帧改动的材质（不共享缓存） */
  function dynMat(color, o = {}) {
    const m = new THREE.MeshStandardMaterial({ color, roughness: o.r ?? 0.55, metalness: o.m ?? 0, flatShading: true });
    if (o.e != null) { m.emissive.setHex(o.e); m.emissiveIntensity = o.ei ?? 1; }
    if ((o.op ?? 1) < 1) { m.transparent = true; m.opacity = o.op; m.depthWrite = false; }
    if (o.patch) patchMat(m, { nosnow: true });
    return track(m);
  }
  function basicMat(color, o = {}) {
    const m = new THREE.MeshBasicMaterial({ color, toneMapped: false, transparent: !!o.transparent, opacity: o.opacity ?? 1, depthWrite: o.depthWrite ?? !o.transparent, side: o.side ?? THREE.FrontSide });
    if (o.additive) m.blending = THREE.AdditiveBlending;
    if (o.map) m.map = o.map;
    return track(m);
  }

  const M = {
    paving: mat(PAL.paving, { det: 'tile' }), paving2: mat(PAL.paving2, { det: 'tile' }), concrete: mat(PAL.concrete), curb: mat(PAL.curb),
    road: mat(PAL.road, { r: 0.95, det: 'tile' }), roadLine: mat(PAL.roadLine), sand: mat(PAL.sand), soil: mat(PAL.soil), soil2: mat(PAL.soil2),
    rock: mat(PAL.rock), deep: mat(PAL.deep), grassEdge: mat(0x6fa24c),
    cream: mat(PAL.cream), cream2: mat(PAL.cream2), peach: mat(PAL.peach), white: mat(PAL.white), white2: mat(PAL.white2),
    brick: mat(PAL.brick), brick2: mat(PAL.brick2), stone: mat(PAL.stone, { det: 'wall' }), stone2: mat(PAL.stone2, { det: 'wall' }), teal: mat(PAL.teal),
    mustard: mat(PAL.mustard), coral: mat(PAL.coral), navy: mat(PAL.navy), slate: mat(PAL.slate), inspect: mat(PAL.inspect),
    lavender: mat(PAL.lavender), mint: mat(PAL.mint),
    roofRed: mat(PAL.roofRed), roofTeal: mat(PAL.roofTeal), roofSlate: mat(PAL.roofSlate), roofBrown: mat(PAL.roofBrown),
    roofPurple: mat(PAL.roofPurple), roofBlue: mat(PAL.roofBlue), roofOrange: mat(PAL.roofOrange),
    metal: mat(PAL.metal, { r: 0.42, m: 0.55 }), metalDark: mat(PAL.metalDark, { r: 0.5, m: 0.45 }), iron: mat(PAL.iron, { r: 0.6, m: 0.35 }),
    gold: mat(PAL.gold, { r: 0.32, m: 0.75 }), wood: mat(PAL.wood), woodDark: mat(PAL.woodDark), black: mat(0x24262c, { r: 0.7 }),
    glass: mat(0xa9dcf2, { r: 0.08, m: 0.1, op: 0.55, nosnow: true }),
    beltBed: mat(PAL.beltBed, { r: 0.7, nosnow: true }), beltRail: mat(PAL.beltRail, { r: 0.55, nosnow: true }), beltLeg: mat(PAL.beltLeg),
    hazard: mat(0xf1c232), redPaint: mat(0xd94a3d), whitePaint: mat(0xf4f1ea),
    pipeA: mat(0x5aa6c8, { r: 0.4, m: 0.3 }), pipeB: mat(0xe48a4b, { r: 0.4, m: 0.3 }), pipeC: mat(0x9aa3ad, { r: 0.4, m: 0.4 }),
    trunk: mat(0x8a5a3a), rockGray: mat(0x9a9590), seabed: mat(0xa99a72),
    rockV: mat(0xffffff, { vc: true, r: 0.94, det: 'rock' }), // 浮空岩：岩层颜色写在顶点色里
  };
  // 夜里会亮的材质
  M.win = dynMat(0x9fc7da, { e: 0xffc877, ei: 0, r: 0.25 });
  M.winCool = dynMat(0xa8d6e6, { e: 0x9fe6ff, ei: 0, r: 0.25 });
  M.lampBulb = dynMat(0xfff2cf, { e: 0xffcf7a, ei: 0.2, r: 0.3 });
  M.blink = dynMat(0x2b2f36, { e: 0x7dff9a, ei: 1.4 });
  M.blinkRed = dynMat(0x3a1d1d, { e: 0xff4040, ei: 1.5 });

  // 天空的 HDRI（Poly Haven，CC0）只给会反光的材质（水面、黄铜、金属、玻璃、水晶）做环境反射，亮度跟着天色走；
  // 加载不到就没有反射，别的不受影响
  const envMats = [];
  let envTex = null;
  function envMat(m, k = 1) {
    if (!m) return m;
    envMats.push({ m, k });
    if (envTex) { m.envMap = envTex; m.needsUpdate = true; }
    return m;
  }
  envMat(M.gold, 1.1); envMat(M.metal, 0.8); envMat(M.metalDark, 0.5); envMat(M.glass, 1.2); envMat(M.win, 0.5); envMat(M.winCool, 0.5);
  import('three/addons/loaders/RGBELoader.js').then(({ RGBELoader }) => {
    new RGBELoader().load(new URL('hdri/kloofendal_48d_partly_cloudy_puresky_1k.hdr', ASSET_BASE).href, (hdr) => {
      if (disposed) { hdr.dispose(); return; }
      const pm = new THREE.PMREMGenerator(renderer);
      envTex = track(pm.fromEquirectangular(hdr).texture);
      hdr.dispose();
      pm.dispose();
      for (const e of envMats) { e.m.envMap = envTex; e.m.needsUpdate = true; }
    }, undefined, () => { /* 没有 HDRI：不做环境反射 */ });
  }).catch(() => { /* CDN 上没有加载器：不做环境反射 */ });

  /* ---------- 4.3 单位几何体 ---------- */
  const geoCache = new Map();
  function ug(key, make, keepColor = false) {
    let g = geoCache.get(key);
    if (!g) {
      g = prep(make(), keepColor);
      geoCache.set(key, g);
      track(g);
    }
    return g;
  }
  const G = {
    box: () => ug('box', () => new THREE.BoxGeometry(1, 1, 1).translate(0, 0.5, 0)),
    boxC: () => ug('boxC', () => new THREE.BoxGeometry(1, 1, 1)),
    cyl: (seg = 10) => ug('cyl' + seg, () => new THREE.CylinderGeometry(1, 1, 1, seg).translate(0, 0.5, 0)),
    cylC: (seg = 10) => ug('cylC' + seg, () => new THREE.CylinderGeometry(1, 1, 1, seg)),
    fr: (ratio, seg = 10) => ug('fr' + ratio.toFixed(3) + '_' + seg, () => new THREE.CylinderGeometry(ratio, 1, 1, seg).translate(0, 0.5, 0)),
    cone: (seg = 6) => ug('cone' + seg, () => new THREE.ConeGeometry(1, 1, seg).translate(0, 0.5, 0)),
    pyr: () => ug('pyr', () => new THREE.ConeGeometry(Math.SQRT1_2, 1, 4).rotateY(Math.PI / 4).translate(0, 0.5, 0)),
    ico: (d = 0) => ug('ico' + d, () => new THREE.IcosahedronGeometry(1, d)),
    oct: () => ug('oct', () => new THREE.OctahedronGeometry(1, 0)),
    hemi: (seg = 12) => ug('hemi' + seg, () => new THREE.SphereGeometry(1, seg, Math.max(3, seg >> 1), 0, TAU, 0, Math.PI / 2)),
    halfCyl: (seg = 9) => ug('half' + seg, () => new THREE.CylinderGeometry(1, 1, 1, seg, 1, false, -Math.PI / 2, Math.PI).rotateX(-Math.PI / 2)),
    torus: (r, t, rs = 6, ts = 24) => ug(`tor${r}_${t}_${rs}_${ts}`, () => new THREE.TorusGeometry(r, t, rs, ts)),
    prism: () => ug('prism', () => prismGeo()),
    disc: (seg = 24) => ug('disc' + seg, () => new THREE.CylinderGeometry(1, 1, 1, seg).translate(0, 0.5, 0)),
  };
  const hitGeo = track(new THREE.BoxGeometry(1, 1, 1).translate(0, 0.5, 0));
  const hitMat = track(new THREE.MeshBasicMaterial({ visible: false }));

  /* ---------- 4.4 合批：静态部件按材质合成少量网格 ---------- */
  const _m = new THREE.Matrix4(), _m2 = new THREE.Matrix4(), _q = new THREE.Quaternion(), _e = new THREE.Euler();
  const _v = new THREE.Vector3(), _v2 = new THREE.Vector3(), _v3 = new THREE.Vector3(), _s = new THREE.Vector3();
  const _c = new THREE.Color(), _c2 = new THREE.Color();
  class Batch {
    constructor() { this.map = new Map(); }
    add(geo, material, matrix) {
      let l = this.map.get(material);
      if (!l) { l = []; this.map.set(material, l); }
      const g = geo.clone();
      g.applyMatrix4(matrix);
      l.push(g);
    }
    addGeo(g, material) {
      let l = this.map.get(material);
      if (!l) { l = []; this.map.set(material, l); }
      l.push(g);
    }
    build(parent, { cast = true, receive = true } = {}) {
      const meshes = [];
      for (const [m, list] of this.map) {
        if (!list.length) continue;
        let merged = null;
        try {
          merged = list.length === 1 ? list[0] : mergeGeometries(list, false);
        } catch (e) { merged = null; }
        if (list.length > 1) list.forEach((g) => g.dispose());
        if (!merged) continue;
        merged.computeBoundingSphere();
        const mesh = new THREE.Mesh(merged, m);
        mesh.castShadow = cast && !m.transparent;
        mesh.receiveShadow = receive;
        mesh.matrixAutoUpdate = false;
        mesh.updateMatrix();
        parent.add(mesh);
        meshes.push(mesh);
        track(merged);
      }
      this.map.clear();
      return meshes;
    }
  }
  /** 局部坐标系里摆零件（y 是底面高度） */
  class Bld {
    constructor(batch, x, z, ry = 0, sc = 1, y = 0) {
      this.batch = batch;
      this.base = new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), ry), new THREE.Vector3(sc, sc, sc));
    }
    put(geo, m, x, y, z, sx, sy, sz, rx = 0, ry = 0, rz = 0) {
      _e.set(rx, ry, rz);
      _q.setFromEuler(_e);
      _m.compose(_v.set(x, y, z), _q, _s.set(sx, sy, sz));
      _m2.multiplyMatrices(this.base, _m);
      this.batch.add(geo, m, _m2);
      return this;
    }
    box(m, w, h, d, x = 0, y = 0, z = 0, ry = 0) { return this.put(G.box(), m, x, y, z, w, h, d, 0, ry, 0); }
    cyl(m, r, h, x = 0, y = 0, z = 0, seg = 10) { return this.put(G.cyl(seg), m, x, y, z, r, h, r); }
    fr(m, rTop, rBot, h, x = 0, y = 0, z = 0, seg = 10) { return this.put(G.fr(rTop / rBot, seg), m, x, y, z, rBot, h, rBot); }
    cone(m, r, h, x = 0, y = 0, z = 0, seg = 6, ry = 0) { return this.put(G.cone(seg), m, x, y, z, r, h, r, 0, ry, 0); }
    pyr(m, w, h, d, x = 0, y = 0, z = 0, ry = 0) { return this.put(G.pyr(), m, x, y, z, w, h, d, 0, ry, 0); }
    roof(m, w, h, d, x = 0, y = 0, z = 0, ry = 0) { return this.put(G.prism(), m, x, y, z, w, h, d, 0, ry, 0); }
    arch(m, w, h, d, x = 0, y = 0, z = 0, ry = 0) { return this.put(G.halfCyl(), m, x, y, z, w / 2, h, d, 0, ry, 0); }
    ball(m, r, x = 0, y = 0, z = 0, d = 0) { return this.put(G.ico(d), m, x, y, z, r, r, r); }
    /** 一排窗户：沿局部 x 方向（face='z' 时贴在 z=at 的墙上）或沿 z 方向（face='x'） */
    windows(m, face, at, from, to, y, count, w = 0.5, h = 0.6) {
      for (let i = 0; i < count; i++) {
        const t = count === 1 ? 0.5 : i / (count - 1);
        const p = lerp(from, to, t);
        if (face === 'z') this.box(m, w, h, 0.08, p, y, at);
        else this.box(m, 0.08, h, w, at, y, p);
      }
      return this;
    }
  }
  function mesh(geo, m, parent, x = 0, y = 0, z = 0, sx = 1, sy = 1, sz = 1) {
    const o = new THREE.Mesh(geo, m);
    o.position.set(x, y, z);
    o.scale.set(sx, sy, sz);
    o.castShadow = true;
    o.receiveShadow = true;
    if (parent) parent.add(o);
    return o;
  }

  /* ---------- 4.5 场景图 ---------- */
  const world = new THREE.Group(); // 静态世界
  const dynRoot = new THREE.Group(); // 规则工厂及其传送带（规则变化时重建）
  const labelRoot = new THREE.Group();
  scene.add(world, dynRoot, labelRoot);
  // 天穹按视线方向画（透视相机转到哪儿，太阳、月亮、星星、地平线上的积云墙就在哪儿）；脚下是三层云海
  const sky = createSky(scene, camera, track);
  const cloudSea = createCloudSea(scene, track);
  cloudSea.setQuality(quality);
  const falls = createWaterfalls(scene, track);

  const staticBatch = new Batch();
  const beltBatch = new Batch();
  const ribbonParts = [];

  /* ---------- 4.6 占地网格（摆树和房子时避开） ---------- */
  const OCC = { x0: -47, z0: -31, w: 115, h: 63 };
  const occ = new Uint8Array(OCC.w * OCC.h);
  function occRect(x0, z0, x1, z1) {
    const a = Math.floor(Math.min(x0, x1) - OCC.x0), b = Math.ceil(Math.max(x0, x1) - OCC.x0);
    const c = Math.floor(Math.min(z0, z1) - OCC.z0), d = Math.ceil(Math.max(z0, z1) - OCC.z0);
    for (let i = Math.max(0, a); i < Math.min(OCC.w, b); i++) for (let j = Math.max(0, c); j < Math.min(OCC.h, d); j++) occ[j * OCC.w + i] = 1;
  }
  function occAround(x, z, r) { occRect(x - r, z - r, x + r, z + r); }
  function occFree(x, z, r) {
    const a = Math.floor(x - r - OCC.x0), b = Math.ceil(x + r - OCC.x0);
    const c = Math.floor(z - r - OCC.z0), d = Math.ceil(z + r - OCC.z0);
    if (a < 0 || c < 0 || b > OCC.w || d > OCC.h) return false;
    for (let i = a; i < b; i++) for (let j = c; j < d; j++) if (occ[j * OCC.w + i]) return false;
    return true;
  }
  function occPath(path, r) {
    const p = new THREE.Vector3();
    for (let s = 0; s <= path.length; s += 0.7) {
      path.at(s, p);
      occAround(p.x, p.z, r);
    }
  }

  /* ---------- 4.7 传送带 ---------- */
  const beltTex = track(makeBeltTexture());
  M.beltTop = track(new THREE.MeshStandardMaterial({ map: beltTex, roughness: 0.72, metalness: 0.05 }));
  patchMat(M.beltTop, { nosnow: true });
  M.tube = mat(0x8fd8ff, { r: 0.05, m: 0.1, op: 0.58, nosnow: true });

  const DOT_WARM = new THREE.Color(0xffe2a0);
  const DOT_HEART = new THREE.Color(0x7ff6ff);
  const DOT_POLL = new THREE.Color(0xd9b0ff);
  const DOT_MAIL = new THREE.Color(0xfff1d0);
  const DOT_RUN = new THREE.Color(0xd8fbff);

  function makeLane(ctrl, o = {}) {
    const pts = roundCorners(ctrl.map(V3), o.r ?? 1.25);
    return { path: new Path(pts), w: o.w ?? 0.84, flow: o.flow ?? 'side', color: o.color ?? DOT_WARM, gap: o.gap ?? (o.flow === 'main' ? 6.5 : 2.3), style: o.style ?? 'belt', dead: false };
  }
  function bundle(list, ctrl, offs, o = {}) {
    return offs.map((d, i) => {
      const L = makeLane(offsetCtrl(ctrl, d), { ...o, flow: i === 0 ? o.mainFlow ?? 'main' : o.sideFlow ?? 'side' });
      list.push(L);
      return L;
    });
  }
  function mpath(ctrl, r = 1.25) {
    return new Path(roundCorners(ctrl.map(V3), r));
  }
  /** 把一条传送带的几何体加进合批 */
  function laneGeometry(lane, batch, ribbons) {
    const pts = lane.path.pts, n = pts.length;
    if (n < 2) return;
    const w = lane.w;
    const lats = lateralsOf(pts);
    if (lane.style === 'tube') {
      const r = 0.34, prof = [];
      for (let k = 0; k < 8; k++) prof.push([Math.cos((k / 8) * TAU) * r, Math.sin((k / 8) * TAU) * r]);
      const pos = [];
      extrude(pos, pts, lats, prof);
      batch.addGeo(geoFromPositions(pos), M.tube);
      const p = new THREE.Vector3(), d = new THREE.Vector3();
      for (let s = 0.4; s < lane.path.length; s += 3.4) {
        lane.path.at(s, p);
        lane.path.dir(s, d);
        const yaw = Math.atan2(d.x, d.z);
        _e.set(0, yaw, 0); _q.setFromEuler(_e);
        _m.compose(_v.set(p.x, p.y - 0.4, p.z), _q, _s.set(0.86, 0.86, 0.16));
        batch.add(G.boxC(), M.metalDark, _m);
        if (p.y > 1.2) {
          _m.compose(_v.set(p.x, -0.2, p.z), _q, _s.set(0.18, p.y - 0.2, 0.18));
          batch.add(G.box(), M.metalDark, _m);
        }
      }
      return;
    }
    if (lane.style === 'cable') {
      const pos = [];
      extrude(pos, pts, lats, [[-0.06, -0.06], [0.06, -0.06], [0.06, 0.06], [-0.06, 0.06]]);
      batch.addGeo(geoFromPositions(pos), M.iron);
      return;
    }
    const bed = [], rail = [];
    extrude(bed, pts, lats, [[-w / 2, -0.26], [w / 2, -0.26], [w / 2, -0.035], [-w / 2, -0.035]]);
    extrude(rail, pts, lats, [[-w / 2 - 0.08, -0.17], [-w / 2 + 0.03, -0.17], [-w / 2 + 0.03, 0.09], [-w / 2 - 0.08, 0.09]]);
    extrude(rail, pts, lats, [[w / 2 - 0.03, -0.17], [w / 2 + 0.08, -0.17], [w / 2 + 0.08, 0.09], [w / 2 - 0.03, 0.09]]);
    batch.addGeo(geoFromPositions(bed), M.beltBed);
    batch.addGeo(geoFromPositions(rail), M.beltRail);
    // 顶面：带滚动纹理的条带
    const pos = [], uv = [];
    const hw = w / 2 - 0.02;
    for (let i = 0; i < n - 1; i++) {
      const a = pts[i], b = pts[i + 1], la = lats[i], lb = lats[i + 1];
      const u0 = lane.path.cum[i] / BELT_TILE, u1 = lane.path.cum[i + 1] / BELT_TILE;
      const aL = [a.x + la.x * hw, a.y - 0.03, a.z + la.y * hw], aR = [a.x - la.x * hw, a.y - 0.03, a.z - la.y * hw];
      const bL = [b.x + lb.x * hw, b.y - 0.03, b.z + lb.y * hw], bR = [b.x - lb.x * hw, b.y - 0.03, b.z - lb.y * hw];
      pushUpTri(pos, uv, aL, bL, bR, [u0, 1], [u1, 1], [u1, 0]);
      pushUpTri(pos, uv, aL, bR, aR, [u0, 1], [u1, 0], [u0, 0]);
    }
    if (pos.length) {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
      g.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
      g.computeVertexNormals();
      ribbons.push(g);
    }
    // 高架部分的支腿
    const p = new THREE.Vector3(), d = new THREE.Vector3();
    const L = lane.path.length;
    for (let s = 0.9; s < L - 0.3; s += 2.4) {
      lane.path.at(s, p);
      if (p.y < 1.0) continue;
      lane.path.dir(s, d);
      const yaw = Math.atan2(d.x, d.z);
      _e.set(0, yaw, 0); _q.setFromEuler(_e);
      _m.compose(_v.set(p.x, -0.6, p.z), _q, _s.set(0.26, p.y + 0.6 - 0.28, 0.26));
      batch.add(G.box(), M.beltLeg, _m);
      _m.compose(_v.set(p.x, p.y - 0.46, p.z), _q, _s.set(w + 0.36, 0.18, 0.3));
      batch.add(G.box(), M.beltLeg, _m);
    }
  }
  function pushUpTri(pos, uv, a, b, c, ua, ub, uc) {
    const ux = b[0] - a[0], uz = b[2] - a[2], vx = c[0] - a[0], vz = c[2] - a[2];
    const ny = uz * vx - ux * vz;
    if (ny < 0) { pos.push(...a, ...c, ...b); uv.push(...ua, ...uc, ...ub); }
    else { pos.push(...a, ...b, ...c); uv.push(...ua, ...ub, ...uc); }
  }
  function buildLanes(lanes, parent) {
    const batch = new Batch();
    const ribbons = [];
    for (const L of lanes) laneGeometry(L, batch, ribbons);
    const meshes = batch.build(parent);
    if (ribbons.length) {
      const g = ribbons.length === 1 ? ribbons[0] : mergeGeometries(ribbons, false);
      if (ribbons.length > 1) ribbons.forEach((r) => r.dispose());
      if (g) {
        track(g);
        const m = new THREE.Mesh(g, M.beltTop);
        m.receiveShadow = true;
        m.matrixAutoUpdate = false;
        parent.add(m);
        meshes.push(m);
      }
    }
    return meshes;
  }
  /** 分岔/汇流处的小机器 */
  function junction(b, x, y, z, s = 1.6, ry = 0) {
    const bb = new Bld(b, x, z, ry);
    if (y > 1) {
      bb.box(M.beltLeg, 0.3, y - 0.2, 0.3, -s * 0.32, -0.6, -s * 0.32);
      bb.box(M.beltLeg, 0.3, y - 0.2, 0.3, s * 0.32, -0.6, s * 0.32);
      bb.box(M.beltLeg, 0.3, y - 0.2, 0.3, -s * 0.32, -0.6, s * 0.32);
      bb.box(M.beltLeg, 0.3, y - 0.2, 0.3, s * 0.32, -0.6, -s * 0.32);
    }
    bb.box(M.metalDark, s, 0.7, s, 0, y - 0.45, 0);
    bb.box(M.mustard, s * 0.92, 0.12, s * 0.92, 0, y + 0.25, 0);
    bb.box(M.iron, s * 0.4, 0.28, s * 0.4, 0, y + 0.37, 0);
    bb.ball(M.blink, 0.11, s * 0.3, y + 0.46, s * 0.3);
  }

  /* ---------- 4.8 建筑登记 ---------- */
  const buildings = new Map(); // id → rec
  const pickables = [];
  const picks = new Map(); // 'type|id' → 群岛的点选目标（工位、旗、反应堆、门楼……），见 14.6a
  // 群岛（world/）的运行状态：portfolio.enabled 为真时才加载模块；没加载时这里的东西全都不起作用
  const W = { api: null, loading: false, failed: false, portfolio: undefined, state: null, enabled: false, bounds: null, box: null, pendingView: null, layers: null, filter: null, cloudOrig: null, viewName: null };
  function addBuilding(id, name, x, z, o = {}) {
    const rec = {
      id, name, x, z, ry: o.ry ?? 0, sc: o.sc ?? 1, group: new THREE.Group(), labelY: o.labelY ?? 6,
      hit: null, label: null, update: null, kind: o.kind ?? 'static', hitR: 3, alert: null, badge: null,
      levels: o.levels ?? null, prio: o.prio ?? 50, tag: o.tag ?? null, pick: o.pick ?? null, disabled: false,
    };
    rec.group.position.set(x, 0, z);
    rec.group.rotation.y = rec.ry;
    rec.group.scale.setScalar(rec.sc);
    (o.parent || world).add(rec.group);
    const hit = o.hit || [6, 4, 6];
    const off = o.hitOff || [0, 0];
    if (hit[0] > 0 && hit[1] > 0 && hit[2] > 0) {
      const hm = new THREE.Mesh(hitGeo, hitMat);
      hm.position.set(x + off[0], o.hitY ?? 0, z + off[1]);
      hm.rotation.y = rec.ry;
      hm.scale.set(hit[0] * rec.sc, hit[1] * rec.sc, hit[2] * rec.sc);
      hm.userData = o.pick ? { type: o.pick.type, id: o.pick.id, prio: o.pickPrio ?? 2 } : o.pickPrio != null ? { type: 'building', id, prio: o.pickPrio } : { type: 'building', id };
      hm.visible = false;
      scene.add(hm);
      hm.updateMatrixWorld(true);
      pickables.push(hm);
      rec.hit = hm;
    }
    rec.hitR = Math.max(hit[0], hit[2], 2) * rec.sc * 0.62;
    rec.center = new THREE.Vector3(x + off[0], 0, z + off[1]);
    makeLabel(rec, o.labelY ?? 6, o.labelX ?? 0, o.labelZ ?? 0, o.keep);
    if (rec.label && o.labelBelow) {
      // 挂在锚点下面（群岛最靠下的那块地台：标签不压住地台本身）
      rec.label.below = true;
      rec.label.obj.center.set(0.5, 0);
      rec.label.el.style.marginBottom = '0';
      rec.label.el.style.marginTop = '5px';
    }
    if (rec.label && (o.labelCls || o.levels != null || o.color)) {
      if (o.labelCls) for (const c of String(o.labelCls).split(/\s+/)) if (c) rec.label.el.classList.add(c);
      if (o.levels != null && o.levels & 1) rec.label.el.classList.add('tw-t0');
      if (o.color) rec.label.el.style.borderLeft = `4px solid ${o.color}`;
    }
    if (rec.pick) picks.set(rec.pick.type + '|' + rec.pick.id, { type: rec.pick.type, id: String(rec.pick.id), name, center: rec.center, r: rec.hitR, top: rec.label ? rec.label.obj.position : new THREE.Vector3(x, rec.labelY, z), rec, hit: rec.hit });
    buildings.set(id, rec);
    return rec;
  }
  function removeBuilding(rec) {
    if (!rec) return;
    if (buildings.get(rec.id) === rec) buildings.delete(rec.id);
    if (rec.pick) { const k = rec.pick.type + '|' + rec.pick.id; const e = picks.get(k); if (e && e.rec === rec) picks.delete(k); }
    if (rec.hit) {
      const i = pickables.indexOf(rec.hit);
      if (i >= 0) pickables.splice(i, 1);
      scene.remove(rec.hit);
    }
    if (rec.label) labelRoot.remove(rec.label.obj);
    if (rec.badge) labelRoot.remove(rec.badge.obj);
    if (rec.alert) labelRoot.remove(rec.alert.obj);
    if (rec.group.parent) rec.group.parent.remove(rec.group);
  }

  /* ---------- 4.9 标签 ---------- */
  // 标签的状态色：老城用前四种和 tw-unknown（上次结果不确定）；群岛另有在跑（绿）、你暂停（蓝灰）、停摆（落灰）
  const LABEL_STATE_CLS = ['tw-run', 'tw-wait', 'tw-bad', 'tw-off', 'tw-unknown', 'tw-ok', 'tw-blue', 'tw-dust'];
  function forwardWheel(ev) {
    ev.preventDefault();
    try {
      renderer.domElement.dispatchEvent(new WheelEvent('wheel', ev));
    } catch (e) { /* ignore */ }
  }
  function makeLabel(rec, y, dx, dz, keep) {
    const wrap = document.createElement('div');
    wrap.className = 'tw-lw';
    const el = document.createElement('div');
    el.className = 'tw-label' + (keep ? ' tw-keep' : '');
    el.dataset.id = rec.id;
    const n = document.createElement('div');
    n.className = 'tw-n';
    n.textContent = rec.name;
    const s = document.createElement('div');
    s.className = 'tw-s';
    const x = document.createElement('div');
    x.className = 'tw-x';
    el.append(n, s, x);
    const shift = document.createElement('div');
    shift.className = 'tw-ls';
    shift.append(el);
    wrap.append(shift);
    const o = new CSS2DObject(wrap);
    o.center.set(0.5, 1);
    o.position.set(rec.x + dx, y * rec.sc, rec.z + dz);
    labelRoot.add(o);
    el.addEventListener('click', (ev) => {
      ev.stopPropagation();
      selectTarget(rec.pick ? { type: rec.pick.type, id: rec.pick.id } : { type: 'building', id: rec.id }, true);
    });
    el.addEventListener('dblclick', (ev) => {
      ev.stopPropagation();
      focus(rec.id);
    });
    el.addEventListener('pointerenter', () => { labelHover = rec.id; });
    el.addEventListener('pointerleave', () => { if (labelHover === rec.id) labelHover = null; });
    el.addEventListener('wheel', forwardWheel, { passive: false });
    rec.label = { obj: o, el, n, s, x, shiftEl: shift, shift: 0, sub: '', extra: '', name: rec.name, cls: '', w: 100, h: 38, dirty: true };
  }
  function setLabel(rec, sub, cls = '', extra = '') {
    const L = rec && rec.label;
    if (!L) return;
    if (L.sub !== sub) {
      L.sub = sub;
      L.s.textContent = sub;
      L.dirty = true;
    }
    if (L.extra !== extra) {
      L.extra = extra;
      L.x.textContent = extra;
      L.dirty = true;
    }
    if (L.cls !== cls) {
      for (const c of LABEL_STATE_CLS) L.el.classList.toggle(c, c === cls);
      L.cls = cls;
    }
  }
  function setLabelName(rec, name) {
    const L = rec && rec.label;
    if (!L || L.name === name) return;
    L.name = name;
    L.n.textContent = name;
    L.dirty = true;
  }
  function makeFloat(rec, cls, text, x, y, z) {
    const el = document.createElement('div');
    el.className = cls + ' tw-hidden';
    el.textContent = text;
    const wrap = document.createElement('div');
    wrap.className = 'tw-lw';
    wrap.append(el);
    const o = new CSS2DObject(wrap);
    o.center.set(0.5, 1);
    o.position.set(x, y, z);
    labelRoot.add(o);
    return { obj: o, el, text, shown: false };
  }
  function setFloat(f, shown, text) {
    if (!f) return;
    if (text != null && f.text !== text) {
      f.text = text;
      f.el.textContent = text;
    }
    if (f.shown !== shown) {
      f.shown = shown;
      f.el.classList.toggle('tw-hidden', !shown);
    }
  }

  /* ================================================================
   * 5. 地形：漂浮的小岛底座、草地、海、沙滩、道路
   * ================================================================ */
  const rnd = makeRng(20261102);
  buildGround();
  function buildGround() {
    // 草地（顶点色，轻微斑驳）
    const W = LAND.x1 - LAND.x0, D = LAND.z1 - LAND.z0;
    const g = new THREE.PlaneGeometry(W, D, Math.round(W / 1.5), Math.round(D / 1.5));
    g.rotateX(-Math.PI / 2);
    g.translate((LAND.x0 + LAND.x1) / 2, 0, (LAND.z0 + LAND.z1) / 2);
    const pos = g.attributes.position;
    const col = new Float32Array(pos.count * 3);
    const cA = new THREE.Color(PAL.grass), cB = new THREE.Color(PAL.grass2), cC = new THREE.Color(PAL.grass3), cS = new THREE.Color(PAL.sand);
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i), z = pos.getZ(i);
      const n1 = Math.sin(x * 0.21 + Math.cos(z * 0.17) * 2) * 0.5 + 0.5;
      const n2 = Math.sin(z * 0.31 + x * 0.07) * 0.5 + 0.5;
      _c.copy(cA).lerp(cB, n1 * 0.6).lerp(cC, n2 * 0.35 * (1 - n1));
      const beach = smoothstep(35.0, 36.6, x);
      _c.lerp(cS, beach);
      if (x > 36.4) pos.setY(i, -0.62 * smoothstep(36.4, 38, x));
      col[i * 3] = _c.r; col[i * 3 + 1] = _c.g; col[i * 3 + 2] = _c.b;
    }
    g.setAttribute('color', new THREE.BufferAttribute(col, 3));
    g.computeVertexNormals();
    const gm = track(new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.95, flatShading: true }));
    patchMat(gm, { det: 'grass' });
    const ground = new THREE.Mesh(track(g), gm);
    ground.receiveShadow = true;
    world.add(ground);
    // 底座：草皮边下面是一整块浮空岩（老城和天池共用），岩底垂着树根，四周漂着碎石
    const b = new Bld(staticBatch, 0, 0);
    const lx0 = LAND.x0, lx1 = SEA.x0, cx = (lx0 + lx1) / 2, w = lx1 - lx0, d = D;
    b.box(M.grassEdge, w, 0.5, d, cx, -0.52, 0);
    const isleRect = { x0: LAND.x0, x1: SEA.x1, z0: LAND.z0, z1: LAND.z1 };
    staticBatch.addGeo(rockGeometry(isleRect, { top: -0.95, depth: 44, seed: 2026, round: 3 }), M.rockV);
    staticBatch.addGeo(rootsGeometry(isleRect, { top: -1.6, count: 34, len: 12, seed: 11 }), M.rockV);
    for (const r of debrisAround(isleRect, { count: 11, seed: 3 })) b.put(G.ico(0), r.s > 1.6 ? M.rock : M.rockGray, r.x, r.y, r.z, r.s, r.s * 0.72, r.s * 0.9, r.tilt, r.ry, 0);
    // 沙滩下面
    b.box(M.soil, LAND.x1 - SEA.x0, 0.6, d, (SEA.x0 + LAND.x1) / 2, -1.25, 0);
    // 天池（原来的东海）：池底 + 三面石沿，水从石沿的豁口落进云海
    const sx = (SEA.x0 + SEA.x1) / 2, sw = SEA.x1 - SEA.x0;
    b.box(M.seabed, sw, 0.5, d, sx, -2.75, 0);
    // 海床上的石头和海草
    const r2 = makeRng(77);
    for (let i = 0; i < 26; i++) {
      const x = SEA.x0 + 2 + r2() * (sw - 4), z = LAND.z0 + 2 + r2() * (d - 4);
      if (Math.hypot(x - SITE['remote-island'].x, z - SITE['remote-island'].z) < 8) continue;
      if (Math.abs(z - BRIDGE.z) < 1.5 && x < BRIDGE.x1 + 1) continue;
      b.ball(r2() < 0.6 ? M.rockGray : M.teal, 0.3 + r2() * 0.5, x, -2.3, z);
    }
    // 水面
    const wg = new THREE.PlaneGeometry(sw, d, Math.round(sw / 1.4), Math.round(d / 1.4));
    wg.rotateX(-Math.PI / 2);
    wg.translate(sx, SEA_Y, 0);
    const wm = track(new THREE.MeshStandardMaterial({ color: 0x2f9dc4, roughness: 0.16, metalness: 0.05, transparent: true, opacity: 0.9, flatShading: true }));
    wm.onBeforeCompile = (sh) => {
      sh.uniforms.uTwTime = U.time;
      sh.vertexShader = sh.vertexShader
        .replace('#include <common>', '#include <common>\nuniform float uTwTime;')
        .replace('#include <begin_vertex>', `#include <begin_vertex>
          transformed.y += sin( position.x * 0.9 + uTwTime * 1.3 ) * 0.07 + cos( position.z * 0.75 + uTwTime * 1.05 ) * 0.06 + sin( ( position.x + position.z ) * 0.45 + uTwTime * 0.7 ) * 0.05;`);
    };
    wm.customProgramCacheKey = () => 'tw-water';
    M.water = envMat(wm, 0.38);
    const water = new THREE.Mesh(track(wg), wm);
    water.receiveShadow = true;
    water.renderOrder = 2;
    world.add(water);
    // 天池的石沿：一段段压顶石，中间留豁口放水
    const RIM_Y = -1.2, RIM_H = 1.2 + SEA_Y + 0.22;
    const spill = [];
    const rimRun = (ax, az, bx2, bz2, gaps) => {
      const len = Math.hypot(bx2 - ax, bz2 - az), horiz = Math.abs(bz2 - az) < 1e-3;
      const n = Math.round(len / 2.4);
      for (let i = 0; i < n; i++) {
        const t0 = i / n, t1 = (i + 1) / n, tm = (t0 + t1) / 2;
        const px = lerp(ax, bx2, tm), pz = lerp(az, bz2, tm);
        if (gaps.some((g) => Math.abs(tm - g) < 1.3 / len)) { spill.push({ x: px, z: pz, horiz }); continue; }
        const L = len / n - 0.08, hh = RIM_H + (i % 3 === 0 ? 0.16 : 0);
        b.box(i % 2 ? M.stone : M.stone2, horiz ? L : 0.7, hh, horiz ? 0.7 : L, px, RIM_Y, pz);
      }
    };
    rimRun(SEA.x0 + 1.5, LAND.z1 - 0.35, SEA.x1, LAND.z1 - 0.35, [0.55]);
    rimRun(SEA.x0 + 1.5, LAND.z0 + 0.35, SEA.x1, LAND.z0 + 0.35, [0.7]);
    rimRun(SEA.x1 - 0.35, LAND.z0, SEA.x1 - 0.35, LAND.z1, [0.24, 0.78]);
    // 岛沿的石堡：四角各一座圆塔，铜绿尖顶
    const bastion = (x, z, r = 1.5, h = 4.4) => {
      b.cyl(M.stone, r, h, x, -0.6, z, 10);
      b.cyl(M.stone2, r + 0.16, 0.7, x, -0.6, z, 10);
      b.cyl(M.cream2, r + 0.26, 0.5, x, h - 1.0, z, 10);
      for (let k = 0; k < 6; k++) { const a = (k / 6) * TAU; b.box(M.cream2, 0.5, 0.45, 0.5, x + Math.sin(a) * (r + 0.02), h - 0.5, z + Math.cos(a) * (r + 0.02), a); }
      b.cone(M.roofTeal, r + 0.1, r * 1.9, x, h - 0.5, z, 10);
      b.cyl(M.gold, 0.06, 0.8, x, h - 0.5 + r * 1.85, z, 6);
      b.box(M.win, 0.3, 0.6, 0.12, x - r + 0.02, h * 0.45, z, Math.PI / 2);
      b.box(M.win, 0.3, 0.6, 0.12, x, h * 0.45, z + r - 0.02, 0);
      occAround(x, z, r + 0.6);
    };
    bastion(LAND.x0 + 1.2, LAND.z0 + 1.2);
    bastion(LAND.x0 + 1.2, LAND.z1 - 1.2);
    bastion(SEA.x0 - 0.6, LAND.z0 + 1.2, 1.3, 3.8);
    bastion(SEA.x0 - 0.6, LAND.z1 - 1.2, 1.3, 3.8);
    for (const sp of spill) {
      const dir = sp.horiz ? (sp.z > 0 ? Math.PI / 2 : -Math.PI / 2) : 0;
      falls.add({ x: sp.x + (sp.horiz ? 0 : 0.3), z: sp.z + (sp.horiz ? (sp.z > 0 ? 0.3 : -0.3) : 0), y0: SEA_Y + 0.05, y1: -64, w: 2.3, dir, out: 2.6 });
    }
    // 道路
    road(ROAD.westX, -29.6, ROAD.westX, ROAD.southZ + ROAD.w / 2, ROAD.w);
    road(LAND.x0 + 0.4, ROAD.southZ, 12.6, ROAD.southZ, ROAD.w);
    road(-11.2, ROAD.southZ, -11.2, 16.4, 1.6); // 邮局车道
    road(1.8, ROAD.southZ, 1.8, 16.2, 1.4); // 办公室车道
    // 十字路口的斑马线
    for (let i = 0; i < 6; i++) {
      b.box(M.roadLine, 0.32, 0.03, 1.5, ROAD.westX - 1.3 + i * 0.52, 0.06, ROAD.southZ - 2.4);
    }
  }
  function road(x0, z0, x1, z1, w) {
    const b = new Bld(staticBatch, 0, 0);
    const horiz = Math.abs(z1 - z0) < 1e-3;
    const len = horiz ? Math.abs(x1 - x0) : Math.abs(z1 - z0);
    const cx = (x0 + x1) / 2, cz = (z0 + z1) / 2;
    if (horiz) {
      b.box(M.road, len, 0.06, w, cx, 0, cz);
      b.box(M.curb, len, 0.1, 0.22, cx, 0, cz - w / 2 - 0.11);
      b.box(M.curb, len, 0.1, 0.22, cx, 0, cz + w / 2 + 0.11);
      if (w > 2) for (let x = Math.min(x0, x1) + 1; x < Math.max(x0, x1) - 0.5; x += 2.2) b.box(M.roadLine, 1.0, 0.025, 0.13, x, 0.06, cz);
      occRect(Math.min(x0, x1), cz - w / 2 - 0.5, Math.max(x0, x1), cz + w / 2 + 0.5);
    } else {
      b.box(M.road, w, 0.06, len, cx, 0, cz);
      b.box(M.curb, 0.22, 0.1, len, cx - w / 2 - 0.11, 0, cz);
      b.box(M.curb, 0.22, 0.1, len, cx + w / 2 + 0.11, 0, cz);
      if (w > 2) for (let z = Math.min(z0, z1) + 1; z < Math.max(z0, z1) - 0.5; z += 2.2) b.box(M.roadLine, 0.13, 0.025, 1.0, cx, 0.06, z);
      occRect(cx - w / 2 - 0.5, Math.min(z0, z1), cx + w / 2 + 0.5, Math.max(z0, z1));
    }
  }

  /* ================================================================
   * 6. 固定建筑
   * ================================================================ */
  const B = {}; // 各建筑的动态部件
  const clockFaceGeo = {
    hour: track(new THREE.BoxGeometry(0.17, 0.82, 0.06).translate(0, 0.3, 0)),
    minute: track(new THREE.BoxGeometry(0.11, 1.18, 0.05).translate(0, 0.48, 0)),
    second: track(new THREE.BoxGeometry(0.045, 1.28, 0.04).translate(0, 0.5, 0)),
  };
  function arcRingMaterial(color, base, ticks, inner, outer) {
    return track(new THREE.ShaderMaterial({
      uniforms: {
        uColor: { value: new THREE.Color(color) }, uBase: { value: new THREE.Color(base) }, uStart: { value: 0 }, uProg: { value: 0 },
        uTicks: { value: ticks }, uFlash: { value: 0 }, uInner: { value: inner }, uOuter: { value: outer }, uAlpha: { value: 0.9 }, uSpin: { value: -1 }, uBaseA: { value: 0.55 },
      },
      vertexShader: `varying vec2 vP; void main(){ vP = vec2( position.x, -position.z ); gl_Position = projectionMatrix * modelViewMatrix * vec4( position, 1.0 ); }`,
      fragmentShader: `
        uniform vec3 uColor; uniform vec3 uBase; uniform float uStart; uniform float uProg; uniform float uTicks; uniform float uFlash;
        uniform float uInner; uniform float uOuter; uniform float uAlpha; uniform float uSpin; uniform float uBaseA;
        varying vec2 vP;
        void main(){
          float a = atan( vP.x, vP.y ); if ( a < 0.0 ) a += 6.2831853;
          float r = length( vP ); float rr = ( r - uInner ) / max( 1e-4, uOuter - uInner );
          float rel = mod( a - uStart + 12.5663706, 6.2831853 ) / 6.2831853;
          float filled = step( rel, uProg );
          if ( uSpin >= 0.0 ) { float d = mod( rel - uSpin + 1.0, 1.0 ); filled = step( d, 0.22 ); }
          vec3 col = mix( uBase, uColor, filled );
          float tk = fract( a / 6.2831853 * uTicks );
          float tick = ( 1.0 - smoothstep( 0.0, 0.05, min( tk, 1.0 - tk ) ) ) * step( 0.5, rr );
          col = mix( col, vec3( 1.0 ), tick * 0.7 );
          float edge = ( 1.0 - smoothstep( 0.0, 0.025, abs( rel - uProg ) ) ) * step( 0.001, uProg ) * step( uSpin, -0.5 );
          col += uColor * edge * 0.9 + uColor * uFlash * 1.5;
          float border = smoothstep( 0.0, 0.1, rr ) * ( 1.0 - smoothstep( 0.9, 1.0, rr ) );
          gl_FragColor = vec4( col, uAlpha * clamp( mix( uBaseA, 1.0, filled ) + tick * 0.6 + uFlash * 0.4, 0.0, 1.0 ) * border );
          #include <colorspace_fragment>
        }`,
      transparent: true, depthWrite: false, side: THREE.DoubleSide, toneMapped: false,
    }));
  }
  function arcRing(parent, x, y, z, inner, outer, color, base, ticks) {
    const m = arcRingMaterial(color, base, ticks, inner, outer);
    const g = track(new THREE.RingGeometry(inner, outer, 96, 1).rotateX(-Math.PI / 2));
    const o = new THREE.Mesh(g, m);
    o.position.set(x, y, z);
    o.renderOrder = 3;
    parent.add(o);
    return o;
  }

  /* ---------- 6.1 分拣中心 ---------- */
  buildRouter();
  function buildRouter() {
    const s = SITE.router;
    const rec = addBuilding('router', s.name, s.x, s.z, { hit: [8, 5.2, 8], labelY: 6.4, keep: true });
    const b = new Bld(staticBatch, s.x, s.z);
    b.cyl(M.paving, 6.4, 0.1, 0, 0, 0, 28);
    b.cyl(M.paving2, 6.6, 0.06, 0, 0, 0, 28);
    b.cyl(M.stone, 3.95, 0.55, 0, 0.1, 0, 18);
    b.cyl(M.cream, 3.55, 2.2, 0, 0.6, 0, 18);
    b.cyl(M.roofTeal, 3.95, 0.35, 0, 2.8, 0, 18);
    b.cyl(M.teal, 3.3, 0.25, 0, 3.12, 0, 18);
    // 出入口
    for (let k = 0; k < 8; k++) {
      const a = (k / 8) * TAU;
      b.put(G.box(), M.iron, Math.sin(a) * 3.75, 0.1, Math.cos(a) * 3.75, 1.15, 1.0, 0.75, 0, a, 0);
      b.put(G.box(), M.mustard, Math.sin(a) * 3.8, 1.1, Math.cos(a) * 3.8, 1.25, 0.14, 0.85, 0, a, 0);
    }
    const g = rec.group;
    const winM = dynMat(0x9fc7da, { e: 0x9ff3ff, ei: 0.6, r: 0.25 });
    const band = mesh(G.cyl(18), winM, g, 0, 1.25, 0, 3.58, 0.55, 3.58);
    band.castShadow = false;
    const turn = new THREE.Group();
    turn.position.set(0, 3.37, 0);
    g.add(turn);
    mesh(G.cyl(20), M.iron, turn, 0, 0, 0, 3.05, 0.22, 3.05);
    const parcelCols = [0xf2c59c, 0x9fd0e6, 0xb7e0a3, 0xf4b4cc, 0xe7b64c, 0xc9b8ff];
    for (let k = 0; k < 6; k++) {
      const a = (k / 6) * TAU;
      const arm = mesh(G.box(), M.mustard, turn, Math.sin(a) * 1.35, 0.22, Math.cos(a) * 1.35, 0.32, 0.22, 2.5);
      arm.rotation.y = a;
      const p = mesh(G.box(), mat(parcelCols[k]), turn, Math.sin(a + 0.5) * 2.3, 0.22, Math.cos(a + 0.5) * 2.3, 0.5, 0.42, 0.5);
      p.rotation.y = a;
    }
    mesh(G.cyl(10), M.metal, turn, 0, 0.2, 0, 0.55, 1.0, 0.55);
    const beaconM = dynMat(0x2e3b2e, { e: 0x5dff8a, ei: 2.0 });
    const beacon = mesh(G.ico(1), beaconM, g, 0, 4.75, 0, 0.36, 0.36, 0.36);
    beacon.castShadow = false;
    rec.alert = makeFloat(rec, 'tw-alert', '⚡ 停电', s.x, 8.6, s.z);
    B.router = { rec, turn, winM, beaconM, spin: 0.7, power: 1, pulse: 0 };
    occAround(s.x, s.z, 6.8);
  }

  /* ---------- 6.2 钟楼 ---------- */
  buildClock();
  function buildClock() {
    const s = SITE['clock-tower'];
    const rec = addBuilding('clock-tower', s.name, s.x, s.z, { hit: [6, 17.5, 6], labelY: 19.6, keep: true });
    const b = new Bld(staticBatch, s.x, s.z);
    b.box(M.paving, 10, 0.1, 10);
    b.box(M.paving2, 10.4, 0.06, 10.4);
    b.box(M.stone, 5.2, 0.8, 5.2, 0, 0.1);
    b.box(M.cream, 3.8, 9.4, 3.8, 0, 0.9);
    for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) b.box(M.brick, 0.62, 9.6, 0.62, px * 1.9, 0.9, pz * 1.9);
    b.box(M.brick, 4.3, 0.4, 4.3, 0, 5.4);
    b.box(M.cream2, 4.6, 3.0, 4.6, 0, 10.2);
    b.box(M.brick, 5.0, 0.36, 5.0, 0, 13.2);
    b.pyr(M.roofTeal, 5.0, 4.4, 5.0, 0, 13.56);
    b.cyl(M.gold, 0.09, 1.4, 0, 17.9, 0, 6);
    b.ball(M.gold, 0.26, 0, 19.4, 0, 1);
    b.box(M.woodDark, 1.3, 2.0, 0.12, 0, 0.9, 1.92);
    b.windows(M.win, 'z', 1.92, -0.9, 0.9, 3.3, 2, 0.5, 1.1);
    b.windows(M.win, 'z', 1.92, -0.9, 0.9, 7.0, 2, 0.5, 1.1);
    b.windows(M.win, 'x', -1.92, -0.9, 0.9, 3.3, 2, 0.5, 1.1);
    b.windows(M.win, 'x', -1.92, -0.9, 0.9, 7.0, 2, 0.5, 1.1);
    // 东侧装货口（高架带从这里出发）
    b.box(M.iron, 1.3, 1.2, 3.2, 2.45, HY - 0.75, 0);
    b.box(M.mustard, 1.4, 0.14, 3.3, 2.45, HY + 0.45, 0);
    // 刻度环的支柱
    for (let k = 0; k < 4; k++) {
      const a = Math.PI / 4 + (k / 4) * TAU;
      b.box(M.metalDark, 0.16, 7.4, 0.16, Math.sin(a) * 4.32, 0.9, Math.cos(a) * 4.32);
    }
    // 四面钟
    const g = rec.group;
    const faces = [];
    const faceM = mat(0xfbf6ea, { r: 0.6, nosnow: true });
    for (let k = 0; k < 4; k++) {
      const ry = (k / 4) * TAU;
      const fb = new Bld(staticBatch, s.x, s.z, ry);
      fb.put(G.cyl(24), M.iron, 0, 11.7, 2.3, 1.78, 0.1, 1.78, Math.PI / 2, 0, 0);
      fb.put(G.cyl(24), faceM, 0, 11.7, 2.36, 1.56, 0.08, 1.56, Math.PI / 2, 0, 0);
      for (let h = 0; h < 12; h++) {
        const a = (h / 12) * TAU;
        const big = h % 3 === 0;
        fb.put(G.boxC(), M.iron, Math.sin(a) * 1.28, 11.7 + Math.cos(a) * 1.28, 2.46, big ? 0.13 : 0.08, big ? 0.34 : 0.2, 0.04, 0, 0, -a);
      }
      const fg = new THREE.Group();
      fg.rotation.y = ry;
      g.add(fg);
      const hour = mesh(clockFaceGeo.hour, M.iron, fg, 0, 11.7, 2.5);
      const minute = mesh(clockFaceGeo.minute, M.iron, fg, 0, 11.7, 2.55);
      const second = mesh(clockFaceGeo.second, M.redPaint, fg, 0, 11.7, 2.6);
      for (const h of [hour, minute, second]) h.castShadow = false;
      faces.push({ hour, minute, second });
    }
    B.clock = { rec, faces, rings: [], ringRoot: new THREE.Group(), schedules: [], flash: new Map() };
    g.add(B.clock.ringRoot);
    occAround(s.x, s.z, 5.2);
  }

  /* ---------- 6.3 两个登记处 ---------- */
  buildRegistry('registry-lean', M.lavender, M.roofPurple, 0xb9a6ff);
  buildRegistry('registry-protocol', M.mint, M.roofTeal, 0x7ff0d8);
  function buildRegistry(id, wallM, roofM, glow) {
    const s = SITE[id];
    const rec = addBuilding(id, s.name, s.x, s.z, { hit: [9, 6.5, 6.5], hitOff: [1.2, 0], labelY: 7.6 });
    const b = new Bld(staticBatch, s.x, s.z);
    b.box(M.paving, 10, 0.1, 7.6, 0.8, 0, 0);
    b.box(wallM, 5.2, 3.0, 4.0, -0.6, 0.1, -0.2);
    for (let i = 0; i < 4; i++) b.cyl(M.white, 0.22, 2.7, -2.5 + i * 1.27, 0.1, 2.25, 8);
    b.box(M.white, 5.6, 0.32, 1.5, -0.6, 2.8, 2.05);
    b.roof(roofM, 5.7, 1.6, 4.6, -0.6, 3.1, -0.2, Math.PI / 2);
    b.box(M.woodDark, 1.0, 1.7, 0.1, -0.6, 0.1, 1.82);
    b.windows(M.win, 'z', 1.82, -2.3, 1.1, 1.3, 2, 0.6, 0.8);
    b.windows(M.win, 'x', -3.22, -1.4, 1.0, 1.3, 2, 0.6, 0.8);
    // 雷达塔（传送带从塔上出发）
    b.box(M.stone2, 1.6, HY + 0.4, 1.6, 3.0, 0.1, 0);
    b.box(M.metalDark, 1.8, 0.2, 1.8, 3.0, HY + 0.5, 0);
    b.box(M.iron, 0.4, 2.2, 0.4, 3.0, HY + 0.7, 0);
    const g = rec.group;
    const radar = new THREE.Group();
    radar.position.set(3.0, HY + 2.9, 0);
    g.add(radar);
    mesh(G.cyl(8), M.metal, radar, 0, -0.1, 0, 0.36, 0.3, 0.36);
    const dishM = dynMat(0xe9eef4, { e: glow, ei: 0, r: 0.4 });
    const dish = mesh(G.hemi(12), dishM, radar, 0, 0.6, 0.15, 1.15, 0.48, 1.15);
    dish.rotation.x = -1.15;
    mesh(G.cyl(6), M.iron, radar, 0, 0.6, 0.1, 0.05, 0.9, 0.05).rotation.x = -1.15;
    const tipM = dynMat(0x333333, { e: glow, ei: 1.2 });
    mesh(G.ico(0), tipM, radar, 0, 1.25, 0.55, 0.13, 0.13, 0.13);
    // 档案灯：每条已登记的条目一盏
    const lamps = [];
    for (let i = 0; i < 10; i++) {
      const l = mesh(G.boxC(), dynMat(0x3a3a44, { e: glow, ei: 0 }), g, -2.9 + (i % 5) * 0.58, 0.55 + Math.floor(i / 5) * 0.42, 3.15, 0.36, 0.3, 0.08);
      l.castShadow = false;
      lamps.push(l);
    }
    b.box(M.woodDark, 3.2, 1.2, 0.12, -1.74, 0.1, 3.06);
    B[id] = { rec, radar, dishM, tipM, lamps, pulse: 0, count: 0 };
    occRect(s.x - 4.5, s.z - 4, s.x + 6, s.z + 4);
  }

  /* ---------- 6.4 审批闸口 ---------- */
  buildGate();
  function buildGate() {
    const s = SITE['approval-gate'];
    const rec = addBuilding('approval-gate', s.name, s.x, s.z, { hit: [5, 5, 6.5], hitOff: [0.4, 0.6], labelY: 5.6 });
    const b = new Bld(staticBatch, s.x, s.z);
    b.box(M.paving2, 6.4, 0.08, 6.4, 0.5, 0, 0.4);
    for (const zz of [-1.45, 1.45]) {
      for (let k = 0; k < 6; k++) b.box(k % 2 ? M.whitePaint : M.redPaint, 0.62, 0.55, 0.62, 0, 0.08 + k * 0.55, zz);
    }
    b.box(M.redPaint, 0.9, 0.7, 3.7, 0, 3.38, 0);
    b.box(M.mustard, 0.12, 0.5, 2.2, -0.48, 3.48, 0);
    // 岗亭
    b.box(M.cream, 1.7, 2.0, 1.7, 1.7, 0.08, 2.75);
    b.box(M.roofRed, 2.0, 0.22, 2.0, 1.7, 2.08, 2.75);
    b.windows(M.win, 'x', 0.84, 2.3, 3.2, 1.0, 2, 0.5, 0.7);
    // 红绿灯
    b.box(M.iron, 0.14, 3.0, 0.14, -1.15, 0.08, 2.2);
    b.box(M.iron, 0.46, 1.2, 0.44, -1.15, 3.0, 2.2);
    const g = rec.group;
    const redM = dynMat(0x3a1414, { e: 0xff3b30, ei: 0 });
    const greenM = dynMat(0x143a1d, { e: 0x34ff6a, ei: 0 });
    mesh(G.ico(1), redM, g, -1.42, 3.85, 2.2, 0.17, 0.17, 0.17).castShadow = false;
    mesh(G.ico(1), greenM, g, -1.42, 3.38, 2.2, 0.17, 0.17, 0.17).castShadow = false;
    // 栏杆（绕 x 轴抬起）
    const arm = new THREE.Group();
    arm.position.set(-0.45, 1.25, -1.45);
    g.add(arm);
    for (let k = 0; k < 6; k++) mesh(G.box(), k % 2 ? M.whitePaint : M.redPaint, arm, 0, -0.08, 0.15 + k * 0.48, 0.14, 0.16, 0.48);
    B.gate = { rec, arm, redM, greenM, open: 1, openTarget: 1, greenUntil: 0, pending: 0 };
    occRect(s.x - 2.5, s.z - 3, s.x + 3, s.z + 4.2);
  }

  /* ---------- 6.5 你的办公室 ---------- */
  buildMayor();
  function buildMayor() {
    const s = SITE.mayor;
    const rec = addBuilding('mayor', s.name, s.x, s.z, { hit: [7.5, 6.5, 6.5], labelY: 7.2, keep: true });
    const b = new Bld(staticBatch, s.x, s.z);
    b.box(M.paving, 9.6, 0.08, 7.4, 0, 0, 0);
    b.box(M.peach, 5.2, 3.6, 3.9, -0.4, 0.08, 0.3);
    b.box(M.white, 5.4, 0.2, 4.1, -0.4, 1.86, 0.3);
    b.roof(M.roofRed, 5.8, 1.8, 4.4, -0.4, 3.68, 0.3, Math.PI / 2);
    b.box(M.brick, 0.6, 1.6, 0.6, 0.9, 4.2, 0.9);
    b.box(M.woodDark, 1.0, 1.8, 0.1, -0.4, 0.08, -1.66);
    b.box(M.white, 1.5, 0.15, 0.9, -0.4, 1.95, -2.0);
    b.windows(M.win, 'z', -1.66, -2.4, 1.6, 0.9, 2, 0.7, 0.8);
    b.windows(M.win, 'z', -1.66, -2.4, 1.6, 2.4, 3, 0.6, 0.8);
    b.windows(M.win, 'z', 2.26, -2.4, 1.6, 0.9, 3, 0.6, 0.8);
    b.windows(M.win, 'z', 2.26, -2.4, 1.6, 2.4, 3, 0.6, 0.8);
    b.windows(M.win, 'x', -3.02, -0.6, 1.2, 0.9, 2, 0.6, 0.8);
    b.windows(M.win, 'x', -3.02, -0.6, 1.2, 2.4, 2, 0.6, 0.8);
    // 收件筒（气动管道终点）
    b.box(M.metalDark, 0.9, 2.6, 0.9, 2.6, 0.08, -2.3);
    b.box(M.mustard, 1.0, 0.16, 1.0, 2.6, 2.68, -2.3);
    // 花园和篱笆
    for (let i = 0; i < 9; i++) b.box(M.white, 0.12, 0.55, 0.12, -4.6 + i * 1.15, 0.08, 3.5);
    b.box(M.white, 9.3, 0.1, 0.08, 0, 0.45, 3.5);
    // 邮箱 + 小旗
    const g = rec.group;
    b.box(M.wood, 0.14, 1.05, 0.14, -3.6, 0.08, -2.7);
    b.box(M.navy, 0.62, 0.48, 0.9, -3.6, 1.1, -2.7);
    b.put(G.halfCyl(8), M.navy, -3.6, 1.58, -2.7, 0.31, 0.22, 0.9);
    const flag = new THREE.Group();
    flag.position.set(-3.25, 1.3, -2.45);
    g.add(flag);
    mesh(G.box(), M.iron, flag, 0, 0, 0, 0.05, 0.75, 0.05);
    mesh(G.box(), M.redPaint, flag, 0, 0.5, 0.17, 0.04, 0.26, 0.34);
    rec.badge = makeFloat(rec, 'tw-badge', '0', s.x - 3.6, 3.0, s.z - 2.7);
    B.mayor = { rec, flag, up: 0, target: 0, count: 0 };
    occRect(s.x - 5, s.z - 4, s.x + 5, s.z + 4);
  }

  /* ---------- 6.6 报告仓库 ---------- */
  buildReports();
  function buildReports() {
    const s = SITE.reports;
    const rec = addBuilding('reports', s.name, s.x, s.z, { hit: [9, 5.5, 8], hitOff: [0.6, 0], labelY: 6.4 });
    const b = new Bld(staticBatch, s.x, s.z);
    b.box(M.concrete, 9.4, 0.12, 8.0, 0.4, 0, 0);
    for (let i = 0; i < 6; i++) b.box(M.hazard, 0.5, 0.02, 0.18, -3.9 + i * 0.75, 0.12, -3.85);
    b.box(M.cream2, 3.6, 3.2, 7.2, 2.9, 0.12, 0);
    b.arch(M.roofTeal, 3.9, 1.5, 7.5, 2.9, 3.32, 0);
    b.box(M.iron, 0.12, 2.4, 3.4, 1.06, 0.12, 0.6);
    b.windows(M.win, 'z', 3.62, 1.8, 4.0, 1.9, 2, 0.6, 0.7);
    // 码垛场的地标线
    b.box(M.white, 0.08, 0.02, 6.8, -3.4, 0.12, 0);
    b.box(M.white, 0.08, 0.02, 6.8, 0.6, 0.12, 0);
    // 装车口（邮件单轨的起点）
    b.box(M.metalDark, 0.8, MAIL.y - 0.5, 1.4, 4.75, 0.12, 2.0);
    b.box(M.mustard, 0.9, 0.12, 1.5, 4.75, MAIL.y - 0.38, 2.0);
    B.reports = { rec, done: 0, failed: 0 };
    occRect(s.x - 4.5, s.z - 4.2, s.x + 5.2, s.z + 4.2);
  }

  /* ---------- 6.7 跳过滑道 ---------- */
  buildChute();
  function buildChute() {
    const s = SITE['skip-chute'];
    const rec = addBuilding('skip-chute', s.name, s.x, s.z, { hit: [7.5, 4.6, 7], hitOff: [0, 0.2], labelY: 5.6 });
    const b = new Bld(staticBatch, 0, 0);
    b.box(M.concrete, 7.6, 0.1, 7.2, s.x, 0, s.z + 0.2);
    // 塔
    b.box(M.metalDark, 1.9, HY + 0.15, 1.9, CHUTE.topX + 0.5, 0.1, CHUTE.topZ);
    b.box(M.mustard, 2.1, 0.16, 2.1, CHUTE.topX + 0.5, HY + 0.2, CHUTE.topZ);
    // 斜滑道
    const a = new THREE.Vector3(CHUTE.topX + 0.9, HY - 0.05, CHUTE.topZ + 0.4);
    const c = new THREE.Vector3(CHUTE.binX - 0.6, 1.0, CHUTE.binZ - 0.6);
    const mid = a.clone().add(c).multiplyScalar(0.5);
    const len = a.distanceTo(c);
    const dir = c.clone().sub(a).normalize();
    _q.setFromUnitVectors(new THREE.Vector3(0, 0, 1), dir);
    _m.compose(mid, _q, _s.set(1.1, 0.14, len + 0.4));
    staticBatch.add(G.boxC(), M.metal, _m);
    const side = new THREE.Vector3(0, 1, 0).cross(dir).normalize();
    for (const k of [-1, 1]) {
      _m.compose(mid.clone().addScaledVector(side, 0.58 * k).add(new THREE.Vector3(0, 0.16, 0)), _q, _s.set(0.08, 0.3, len + 0.4));
      staticBatch.add(G.boxC(), M.beltRail, _m);
    }
    _m.compose(_v.set(mid.x, 0, mid.z), _q.identity(), _s.set(0.22, mid.y - 0.1, 0.22));
    staticBatch.add(G.box(), M.beltLeg, _m);
    // 料箱
    const bx = CHUTE.binX, bz = CHUTE.binZ;
    b.box(M.slate, 3.4, 0.14, 3.4, bx, 0.1, bz);
    b.box(M.slate, 3.4, 1.0, 0.16, bx, 0.1, bz - 1.62);
    b.box(M.slate, 3.4, 0.5, 0.16, bx, 0.1, bz + 1.62);
    b.box(M.slate, 0.16, 0.5, 3.4, bx - 1.62, 0.1, bz);
    b.box(M.slate, 0.16, 1.0, 3.4, bx + 1.62, 0.1, bz);
    for (let i = 0; i < 4; i++) b.box(M.hazard, 0.4, 0.1, 0.18, bx - 1.2 + i * 0.8, 0.6, bz + 1.64);
    B.chute = { rec, slide: new Path([a.clone().add(new THREE.Vector3(0, 0.35, 0)), c.clone().add(new THREE.Vector3(0, 0.35, 0))]) };
    occRect(s.x - 3.8, s.z - 3.4, s.x + 3.8, s.z + 3.8);
  }

  /* ---------- 6.8 邮局和邮车 ---------- */
  buildPost();
  function buildPost() {
    const s = SITE['post-office'];
    const rec = addBuilding('post-office', s.name, s.x, s.z, { hit: [8, 5, 6.5], hitOff: [0.6, 0.4], labelY: 6.2 });
    const b = new Bld(staticBatch, s.x, s.z);
    b.box(M.paving, 9.8, 0.08, 7.2, 0.6, 0, 0.4);
    b.box(M.mustard, 5.6, 3.0, 4.2, -0.6, 0.08, 0.2);
    b.box(M.white, 5.8, 0.25, 4.4, -0.6, 3.08, 0.2);
    b.roof(M.roofBlue, 6.0, 1.5, 4.6, -0.6, 3.33, 0.2, Math.PI / 2);
    b.box(M.woodDark, 1.2, 1.9, 0.1, -0.6, 0.08, -1.92);
    b.box(M.roofBlue, 1.8, 0.14, 0.9, -0.6, 2.2, -2.2);
    b.windows(M.win, 'z', -1.92, -2.8, 1.6, 1.2, 2, 0.8, 0.9);
    b.windows(M.win, 'x', -3.42, -1.0, 1.4, 1.2, 2, 0.7, 0.9);
    // 车库
    b.box(M.cream, 3.0, 2.2, 3.4, 3.6, 0.08, 0.6);
    b.box(M.roofBlue, 3.2, 0.2, 3.6, 3.6, 2.28, 0.6);
    b.box(M.black, 2.4, 1.7, 0.08, 3.6, 0.08, -1.12);
    // 收件塔（单轨终点）
    b.box(M.metalDark, 1.5, MAIL.y - 0.4, 1.5, 0, 0.08, 3.4);
    b.box(M.mustard, 1.7, 0.14, 1.7, 0, MAIL.y - 0.32, 3.4);
    // 邮筒
    b.cyl(M.redPaint, 0.32, 1.1, -3.9, 0.08, -2.3, 10);
    b.put(G.hemi(10), M.redPaint, -3.9, 1.18, -2.3, 0.32, 0.25, 0.32);
    // 邮车
    const truck = new THREE.Group();
    world.add(truck);
    const body = new THREE.Group();
    truck.add(body);
    mesh(G.box(), M.redPaint, body, 0, 0.32, -0.25, 1.15, 1.0, 1.55);
    mesh(G.box(), M.white, body, 0, 0.32, 0.86, 1.1, 0.78, 0.7);
    mesh(G.box(), M.winCool, body, 0, 0.72, 1.22, 0.95, 0.32, 0.04);
    mesh(G.box(), M.mustard, body, 0, 1.32, -0.25, 1.0, 0.08, 1.2);
    for (const [wx, wz] of [[-0.56, -0.6], [0.56, -0.6], [-0.56, 0.75], [0.56, 0.75]]) {
      const w = mesh(G.cylC(10), M.iron, body, wx, 0.25, wz, 0.25, 0.18, 0.25);
      w.rotation.z = Math.PI / 2;
    }
    const lightM = dynMat(0xfff3c4, { e: 0xffd27a, ei: 0 });
    mesh(G.box(), lightM, body, -0.38, 0.45, 1.22, 0.18, 0.14, 0.04).castShadow = false;
    mesh(G.box(), lightM, body, 0.38, 0.45, 1.22, 0.18, 0.14, 0.04).castShadow = false;
    const park = new THREE.Vector3(s.x + 3.6, 0.06, s.z - 0.2);
    truck.position.copy(park);
    truck.rotation.y = Math.PI;
    const route = mpath([
      [s.x + 3.6, 0.06, s.z - 0.2], [s.x + 3.6, 0.06, s.z - 2.6], [-11.2, 0.06, 15.4], [-11.2, 0.06, ROAD.southZ + 0.6],
      [11.0, 0.06, ROAD.southZ + 0.6], [11.9, 0.06, ROAD.southZ], [11.0, 0.06, ROAD.southZ - 0.6], [-20.0, 0.06, ROAD.southZ - 0.6],
      [-20.6, 0.06, ROAD.southZ], [-20.0, 0.06, ROAD.southZ + 0.6], [-11.2, 0.06, ROAD.southZ + 0.6], [-11.2, 0.06, 15.4],
      [s.x + 3.6, 0.06, s.z - 2.6], [s.x + 3.6, 0.06, s.z - 0.2],
    ], 0.9);
    B.post = { rec, truck, lightM, route, s: -1, wait: 0, count: 0, latest: '' };
    occRect(s.x - 4.4, s.z - 3.4, s.x + 5.6, s.z + 4.6);
  }

  /* ---------- 6.9 飞书电台 ---------- */
  buildRadio();
  function buildRadio() {
    const s = SITE['radio-tower'];
    const rec = addBuilding('radio-tower', s.name, s.x, s.z, { hit: [5, 15, 5], labelY: 16.6 });
    const b = new Bld(staticBatch, s.x, s.z);
    b.box(M.paving2, 6, 0.08, 6);
    b.box(M.cream, 2.2, 1.8, 1.8, 2.0, 0.08, 1.6);
    b.box(M.roofSlate, 2.4, 0.2, 2.0, 2.0, 1.88, 1.6);
    const H = 13;
    for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) {
      const bot = new THREE.Vector3(px * 1.3, 0, pz * 1.3), top = new THREE.Vector3(px * 0.28, H, pz * 0.28);
      const mid = bot.clone().add(top).multiplyScalar(0.5);
      _q.setFromUnitVectors(new THREE.Vector3(0, 1, 0), top.clone().sub(bot).normalize());
      _m.compose(mid.add(new THREE.Vector3(s.x, 0, s.z)), _q, _s.set(0.16, bot.distanceTo(top), 0.16));
      staticBatch.add(G.boxC(), M.redPaint, _m);
    }
    for (let k = 1; k < 7; k++) {
      const y = (k / 7) * H, w = lerp(2.6, 0.56, y / H);
      b.box(k % 2 ? M.whitePaint : M.redPaint, w, 0.1, 0.1, 0, y, w / 2);
      b.box(k % 2 ? M.whitePaint : M.redPaint, w, 0.1, 0.1, 0, y, -w / 2);
      b.box(k % 2 ? M.whitePaint : M.redPaint, 0.1, 0.1, w, w / 2, y, 0);
      b.box(k % 2 ? M.whitePaint : M.redPaint, 0.1, 0.1, w, -w / 2, y, 0);
    }
    b.box(M.metalDark, 1.0, 0.2, 1.0, 0, H, 0);
    b.cyl(M.iron, 0.06, 2.4, 0, H + 0.2, 0, 6);
    b.put(G.hemi(10), M.white, 0.55, H * 0.66, 0, 0.75, 0.32, 0.75, 0, 0, -Math.PI / 2);
    const g = rec.group;
    const beaconM = dynMat(0x3a1010, { e: 0xff3030, ei: 2 });
    mesh(G.ico(1), beaconM, g, 0, H + 2.7, 0, 0.24, 0.24, 0.24).castShadow = false;
    B.radio = { rec, beaconM, top: new THREE.Vector3(s.x, H + 2.6, s.z), pending: 0 };
    occAround(s.x, s.z, 3.2);
  }

  /* ---------- 6.10 电表 ---------- */
  buildMeter();
  function buildMeter() {
    const s = SITE['cost-meter'];
    const ry = -0.55;
    const rec = addBuilding('cost-meter', s.name, s.x, s.z, { ry, hit: [5, 5.4, 3.4], labelY: 5.8 });
    const b = new Bld(staticBatch, s.x, s.z, ry);
    b.box(M.paving2, 5.2, 0.08, 4.0);
    b.box(M.iron, 1.2, 1.4, 0.8, 0, 0.08, 0);
    b.box(M.metalDark, 3.9, 3.0, 0.7, 0, 1.4, 0);
    b.put(G.cyl(28), M.white, 0, 3.0, 0.36, 1.6, 0.08, 1.6, Math.PI / 2, 0, 0);
    // 色带：绿、黄、红
    const bands = [[0, 0.6, 0x48c774], [0.6, 0.85, 0xf2c94c], [0.85, 1.0, 0xeb5757]];
    for (const [a0, a1, col] of bands) {
      const steps = Math.max(2, Math.round((a1 - a0) * 18));
      for (let k = 0; k < steps; k++) {
        const t = a0 + ((a1 - a0) * (k + 0.5)) / steps;
        const ang = lerp(-2.1, 2.1, t);
        b.put(G.boxC(), mat(col, { nosnow: true }), Math.sin(ang) * 1.3, 3.0 + Math.cos(ang) * 1.3, 0.44, ((a1 - a0) * 4.2 * 1.3) / steps + 0.02, 0.22, 0.03, 0, 0, -ang);
      }
    }
    for (let k = 0; k <= 10; k++) {
      const ang = lerp(-2.1, 2.1, k / 10);
      b.put(G.boxC(), M.iron, Math.sin(ang) * 1.05, 3.0 + Math.cos(ang) * 1.05, 0.44, 0.05, k % 5 ? 0.14 : 0.24, 0.03, 0, 0, -ang);
    }
    b.box(M.iron, 3.9, 0.2, 0.8, 0, 4.4, 0);
    const g = rec.group;
    const needle = new THREE.Group();
    needle.position.set(0, 3.0, 0.5);
    g.add(needle);
    mesh(G.box(), M.redPaint, needle, 0, -0.1, 0, 0.07, 1.25, 0.04);
    mesh(G.cylC(10), M.iron, needle, 0, 0, 0.02, 0.13, 0.06, 0.13).rotation.x = Math.PI / 2;
    B.meter = { rec, needle, angle: -2.1, target: -2.1 };
    occRect(s.x - 3, s.z - 2.4, s.x + 3, s.z + 2.4);
  }

  /* ---------- 6.11 规划局 ---------- */
  buildPlanning();
  function buildPlanning() {
    const s = SITE['planning-office'];
    const rec = addBuilding('planning-office', s.name, s.x, s.z, { hit: [9, 5.4, 8], labelY: 6.6 });
    const b = new Bld(staticBatch, s.x, s.z);
    b.box(M.paving, 10.4, 0.08, 8.4);
    b.box(M.cream, 6.0, 3.0, 4.0, 0, 0.08, -1.4);
    b.box(M.white, 6.2, 0.25, 4.2, 0, 3.08, -1.4);
    b.roof(M.roofSlate, 6.4, 1.4, 4.4, 0, 3.33, -1.4, Math.PI / 2);
    b.box(M.woodDark, 1.1, 1.9, 0.1, 1.6, 0.08, 0.62);
    b.windows(M.win, 'z', 0.62, -2.4, 0.2, 1.3, 3, 0.6, 0.9);
    b.windows(M.win, 'x', -3.02, -2.6, -0.2, 1.3, 2, 0.6, 0.9);
    // 告示板
    b.box(M.woodDark, 0.2, 2.6, 0.2, -2.3, 0.08, 2.6);
    b.box(M.woodDark, 0.2, 2.6, 0.2, 2.3, 0.08, 2.6);
    b.box(M.wood, 4.9, 2.0, 0.16, 0, 0.75, 2.6);
    b.box(M.roofSlate, 5.3, 0.16, 0.5, 0, 2.75, 2.6);
    const g = rec.group;
    const lampOn = { green: dynMat(0x1d3a24, { e: 0x4dff7c, ei: 1.6 }), yellow: dynMat(0x3a3214, { e: 0xffd23f, ei: 1.6 }), gray: dynMat(0x8a8f99, { e: 0x000000, ei: 0 }), off: mat(0x4a4038) };
    const lamps = [];
    for (let i = 0; i < 12; i++) {
      const lx = -1.8 + (i % 6) * 0.72, ly = 1.25 + Math.floor(i / 6) * 0.85;
      mesh(G.box(), M.cream, g, lx, ly - 0.22, 2.69, 0.5, 0.36, 0.04).castShadow = false;
      const l = mesh(G.ico(1), lampOn.off, g, lx, ly + 0.3, 2.78, 0.2, 0.2, 0.12);
      l.castShadow = false;
      lamps.push(l);
    }
    B.planning = { rec, lamps, lampOn };
    occRect(s.x - 5.2, s.z - 4.2, s.x + 5.2, s.z + 4.2);
  }

  /* ---------- 6.12 账本金库 ---------- */
  buildVault();
  function buildVault() {
    const s = SITE['ledger-vault'];
    const ry = -Math.PI / 2; // 正面朝西
    const rec = addBuilding('ledger-vault', s.name, s.x, s.z, { ry, hit: [6, 5, 5.4], labelY: 6.0 });
    const b = new Bld(staticBatch, s.x, s.z, ry);
    b.box(M.paving, 6.2, 0.08, 6.4);
    b.box(M.stone, 4.6, 0.4, 4.0, 0, 0.08, -0.4);
    b.box(M.white, 4.2, 2.8, 3.4, 0, 0.48, -0.6);
    for (let i = 0; i < 4; i++) b.cyl(M.white, 0.22, 2.6, -1.6 + i * 1.07, 0.48, 1.35, 8);
    b.box(M.white, 4.5, 0.3, 1.0, 0, 3.08, 1.1);
    b.roof(M.stone, 4.6, 1.1, 4.4, 0, 3.28, -0.3, Math.PI / 2);
    b.box(M.gold, 2.0, 0.3, 0.05, 0, 3.55, 1.62);
    // 金库门（侧面）
    b.put(G.cyl(20), M.iron, 2.12, 1.7, -0.6, 1.0, 0.1, 1.0, 0, 0, Math.PI / 2);
    const g = rec.group;
    const wheel = new THREE.Group();
    wheel.position.set(2.2, 1.7, -0.6);
    g.add(wheel);
    mesh(G.cylC(20), M.gold, wheel, 0, 0, 0, 0.82, 0.12, 0.82).rotation.z = Math.PI / 2;
    for (let k = 0; k < 3; k++) {
      const sp = mesh(G.boxC(), M.gold, wheel, 0.1, 0, 0, 0.08, 1.4, 0.1);
      sp.rotation.x = (k / 3) * Math.PI;
    }
    mesh(G.cylC(10), M.iron, wheel, 0.12, 0, 0, 0.22, 0.14, 0.22).rotation.z = Math.PI / 2;
    // 进度管
    b.cyl(M.metalDark, 0.42, 0.25, -2.75, 0.08, 1.2, 10);
    b.cyl(M.glass, 0.36, 3.2, -2.75, 0.33, 1.2, 10);
    b.cyl(M.metalDark, 0.42, 0.2, -2.75, 3.53, 1.2, 10);
    const fillM = dynMat(0xe9b949, { e: 0xffb82e, ei: 0.4, r: 0.3, m: 0.6 });
    const fill = mesh(G.cyl(10), fillM, g, -2.75, 0.33, 1.2, 0.3, 0.01, 0.3);
    fill.castShadow = false;
    // 门上的计数器：小 LED 屏（画布贴图，数字变了才重画）
    const cv = document.createElement('canvas');
    cv.width = 256;
    cv.height = 96;
    const tex = track(new THREE.CanvasTexture(cv));
    tex.colorSpace = THREE.SRGBColorSpace;
    const ledM = track(new THREE.MeshBasicMaterial({ map: tex, toneMapped: false }));
    const led = new THREE.Mesh(track(new THREE.PlaneGeometry(1.9, 0.72)), ledM);
    led.position.set(2.24, 3.05, -0.6);
    led.rotation.y = Math.PI / 2;
    g.add(led);
    b.box(M.iron, 0.1, 0.9, 2.1, 2.16, 2.6, -0.6);
    B.vault = { rec, wheel, fill, fillM, frac: 0, target: 0, spin: 0, lastFinal: null, led: { cv, tex, text: null } };
    drawLed(B.vault.led, '— / —');
    occRect(s.x - 3.4, s.z - 3.4, s.x + 3.4, s.z + 3.4);
  }

  function drawLed(L, text) {
    if (L.text === text) return;
    L.text = text;
    const g = L.cv.getContext('2d');
    g.fillStyle = '#14100a';
    g.fillRect(0, 0, L.cv.width, L.cv.height);
    g.fillStyle = 'rgba(255,184,46,0.12)';
    for (let x = 4; x < L.cv.width; x += 8) for (let y = 4; y < L.cv.height; y += 8) g.fillRect(x, y, 3, 3);
    g.fillStyle = '#ffbe3a';
    g.shadowColor = '#ff9a00';
    g.shadowBlur = 10;
    g.font = 'bold 54px ui-monospace, Menlo, Consolas, monospace';
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    g.fillText(text, L.cv.width / 2, L.cv.height / 2 + 3);
    L.tex.needsUpdate = true;
  }

  /* ---------- 6.13 远程 GPU 岛和桥 ---------- */
  buildIsland();
  function buildIsland() {
    const s = SITE['remote-island'];
    const rec = addBuilding('remote-island', s.name, s.x, s.z, { hit: [11, 7, 11], labelY: 8.6, keep: true });
    // 不规则的小岛
    const ig = new THREE.CylinderGeometry(5.6, 6.6, 2.4, 11, 1);
    const ipos = ig.attributes.position;
    const r3 = makeRng(4091);
    const jit = [];
    for (let k = 0; k < 12; k++) jit.push(0.82 + r3() * 0.32);
    for (let i = 0; i < ipos.count; i++) {
      const x = ipos.getX(i), z = ipos.getZ(i);
      const a = Math.atan2(x, z);
      const k = Math.round(((a + Math.PI) / TAU) * 11) % 11;
      ipos.setX(i, x * jit[k]);
      ipos.setZ(i, z * jit[k]);
    }
    ig.translate(s.x, -1.0, s.z);
    staticBatch.addGeo(prep(ig), M.sand);
    const gg = new THREE.CylinderGeometry(4.4, 5.0, 0.4, 11, 1);
    const gpos = gg.attributes.position;
    for (let i = 0; i < gpos.count; i++) {
      const x = gpos.getX(i), z = gpos.getZ(i);
      const a = Math.atan2(x, z);
      const k = Math.round(((a + Math.PI) / TAU) * 11) % 11;
      gpos.setX(i, x * jit[k]);
      gpos.setZ(i, z * jit[k]);
    }
    gg.translate(s.x, 0.35, s.z);
    staticBatch.addGeo(prep(gg), M.grassEdge);
    const b = new Bld(staticBatch, s.x, s.z);
    for (let k = 0; k < 7; k++) {
      const a = (k / 7) * TAU + 0.4;
      b.ball(M.rockGray, 0.45 + r3() * 0.4, Math.sin(a) * 5.6, -0.1, Math.cos(a) * 5.6);
    }
    // 反应堆
    b.cyl(M.metalDark, 2.4, 0.5, 0, 0.5, 0, 6);
    b.cyl(M.iron, 1.6, 0.3, 0, 1.0, 0, 6);
    b.cyl(M.metalDark, 1.15, 0.5, 0, 4.7, 0, 10);
    b.cone(M.metal, 0.9, 0.7, 0, 5.2, 0, 10);
    const g = rec.group;
    const coreM = dynMat(0x2a1a4a, { e: 0xb37bff, ei: 1.2, r: 0.2 });
    const core = mesh(G.cyl(10), coreM, g, 0, 1.3, 0, 0.82, 3.4, 0.82);
    core.castShadow = false;
    const haloM = basicMat(0xc6a0ff, { transparent: true, opacity: 0.8, additive: true, depthWrite: false });
    const halo1 = mesh(G.torus(1.9, 0.11, 6, 40), haloM, g, 0, 3.0, 0);
    const halo2 = mesh(G.torus(2.35, 0.08, 6, 40), haloM, g, 0, 3.0, 0);
    halo1.castShadow = halo2.castShadow = false;
    // 机柜和指示灯
    for (const zz of [-1.6, 0.0]) {
      b.box(M.iron, 0.9, 2.0, 0.8, -3.3, 0.55, zz);
      for (let k = 0; k < 4; k++) b.box(M.blink, 0.04, 0.08, 0.5, -2.84, 0.85 + k * 0.4, zz);
    }
    // 显存柱：按进程归属分色
    const tank = new THREE.Group();
    tank.position.set(3.2, 0.55, 1.4);
    g.add(tank);
    b.box(M.metalDark, 1.4, 0.2, 1.4, 3.2, 0.55, 1.4);
    b.box(M.metalDark, 1.4, 0.18, 1.4, 3.2, 5.0, 1.4);
    for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) b.box(M.metalDark, 0.12, 4.3, 0.12, 3.2 + px * 0.64, 0.75, 1.4 + pz * 0.64);
    const segCols = { neighbor: 0xa978ff, town: 0x4fe0b0, other: 0xf2a65a, free: 0x2a3150 };
    const segs = {};
    for (const k of ['neighbor', 'town', 'other', 'free']) {
      const m = k === 'free' ? mat(segCols.free, { op: 0.55, nosnow: true }) : dynMat(segCols[k], { e: segCols[k], ei: 0.35, r: 0.4 });
      segs[k] = mesh(G.box(), m, tank, 0, 0.2, 0, 1.05, 0.01, 1.05);
      segs[k].castShadow = false;
    }
    // 桥
    const bb = new Bld(staticBatch, 0, 0);
    const bl = BRIDGE.x1 - BRIDGE.x0, bcx = (BRIDGE.x0 + BRIDGE.x1) / 2;
    bb.box(M.wood, bl, 0.22, 1.9, bcx, BRIDGE.y - 0.22, BRIDGE.z);
    bb.box(M.woodDark, bl, 0.14, 0.12, bcx, BRIDGE.y + 0.5, BRIDGE.z - 0.92);
    bb.box(M.woodDark, bl, 0.14, 0.12, bcx, BRIDGE.y + 0.5, BRIDGE.z + 0.92);
    for (let x = BRIDGE.x0 + 0.6; x < BRIDGE.x1; x += 2.0) {
      bb.cyl(M.woodDark, 0.18, BRIDGE.y + 2.4, x, -2.4, BRIDGE.z - 0.8, 6);
      bb.cyl(M.woodDark, 0.18, BRIDGE.y + 2.4, x, -2.4, BRIDGE.z + 0.8, 6);
      bb.box(M.woodDark, 0.1, 0.5, 0.1, x, BRIDGE.y, BRIDGE.z - 0.92);
      bb.box(M.woodDark, 0.1, 0.5, 0.1, x, BRIDGE.y, BRIDGE.z + 0.92);
    }
    const bridgeLampM = dynMat(0x4a4436, { e: 0xffd27a, ei: 0 });
    let side = 1;
    for (let x = BRIDGE.x0 + 1.4; x < BRIDGE.x1; x += 3.0) {
      bb.box(M.iron, 0.09, 1.5, 0.09, x, BRIDGE.y, BRIDGE.z + side * 1.0);
      const l = mesh(G.ico(1), bridgeLampM, world, x, BRIDGE.y + 1.6, BRIDGE.z + side * 1.0, 0.16, 0.16, 0.16);
      l.castShadow = false;
      side = -side;
    }
    // 岛上的电缆塔（实验室电缆的终点）
    b.box(M.metalDark, 0.5, 6.2, 0.5, -1.6, 0.5, 3.2);
    b.box(M.metalDark, 1.6, 0.16, 0.2, -1.6, 6.5, 3.2);
    // 桥头电缆塔
    bb.box(M.metalDark, 0.5, 6.8, 0.5, BRIDGE.x0 - 0.2, -0.3, BRIDGE.z - 1.6);
    bb.box(M.metalDark, 1.6, 0.16, 0.2, BRIDGE.x0 - 0.2, 6.5, BRIDGE.z - 1.6);
    const foam = new THREE.Mesh(track(new THREE.RingGeometry(6.2, 7.6, 40).rotateX(-Math.PI / 2)), basicMat(0xffffff, { transparent: true, opacity: 0.35, depthWrite: false }));
    foam.position.set(s.x, SEA_Y + 0.08, s.z);
    world.add(foam);
    B.island = {
      rec, core, coreM, halo1, halo2, haloM, segs, bridgeLampM, foam, util: 0, utilTarget: 0, lamp: 0, lampTarget: 0, enabled: true,
      cableTop: new THREE.Vector3(s.x - 1.6, 6.6, s.z + 3.2), headTop: new THREE.Vector3(BRIDGE.x0 - 0.2, 6.6, BRIDGE.z - 1.6),
      mem: { neighbor: 0, town: 0, other: 0, free: 1 }, memTarget: { neighbor: 0, town: 0, other: 0, free: 1 }, pingT: 0,
    };
  }

  /* ---------- 6.14 静态传送带网络（来源 → 分拣中心；仓库 → 邮局；闸口 → 办公室） ---------- */
  const staticLanes = [];
  const SRC_PATHS = {};
  const ROUTER_C = [0, BY + 0.05, 0];
  buildStaticBelts();
  function buildStaticBelts() {
    const clk = SITE['clock-tower'], lean = SITE['registry-lean'], prot = SITE['registry-protocol'];
    const c1 = [[clk.x + 3.1, HY, 0], [-16, HY, 0], [-12, BY, 0], [-3.95, BY, 0]];
    bundle(staticLanes, c1, [0, -1.02, 1.02]);
    SRC_PATHS.schedule = mpath([...c1, ROUTER_C]);
    const c2 = [[lean.x + 3.8, HY, lean.z], [-15, HY, lean.z], [-11, BY, lean.z], [-8, BY, lean.z], [-8, BY, -6.2], [-2.8, BY, -2.8]];
    bundle(staticLanes, c2, [0, 1.02]);
    SRC_PATHS.lean = mpath([...c2, ROUTER_C]);
    const c3 = [[prot.x + 3.8, HY, prot.z], [-14, HY, prot.z], [-10, BY, prot.z], [0, BY, prot.z], [0, BY, -3.95]];
    bundle(staticLanes, c3, [0, -1.02]);
    SRC_PATHS.experiment = mpath([...c3, ROUTER_C]);
    // 闸口支线：分拣中心 → 闸口 → 需要批准的总线（总线本身随规则重建）
    const cg = [[2.8, BY, -2.8], [7, BY, GATE_Z], [ASK_BUS_X, BY, GATE_Z]];
    bundle(staticLanes, cg, [0, 1.02]);
    // 主干：分拣中心 → 自动总线（高架）
    const ct = [[3.95, BY, 0], [8, BY, 0], [12, HY, 0], [AUTO_BUS_X, HY, 0]];
    bundle(staticLanes, ct, [0, -1.02, 1.02]);
    junction(staticBatch, AUTO_BUS_X, HY, 0, 2.7);
    junction(staticBatch, ASK_BUS_X, BY, GATE_Z, 1.9);
    // 邮件单轨：报告仓库 → 沿海岸 → 南边 → 邮局
    const post = SITE['post-office'];
    const cm = [[MAIL.x, MAIL.y, SITE.reports.z + 2.0], [MAIL.x, MAIL.y, MAIL.z], [post.x, MAIL.y, MAIL.z], [post.x, MAIL.y, post.z + 3.4]];
    const mailLane = makeLane(cm, { w: 0.7, flow: 'side', gap: 5.5, color: DOT_MAIL, r: 1.6 });
    staticLanes.push(mailLane);
    B.mailPath = mailLane.path;
    // 气动管道：闸口岗亭 → 你的办公室
    const gate = SITE['approval-gate'], mayor = SITE.mayor;
    const tube = makeLane([[gate.x + 1.7, 2.2, gate.z + 2.75], [gate.x + 1.7, 4.3, gate.z + 4.4], [gate.x + 1.7, 4.3, 15.6], [mayor.x + 3.6, 4.3, 15.6], [mayor.x + 3.6, 2.9, mayor.z - 2.3]], { style: 'tube', flow: 'none', r: 1.4 });
    staticLanes.push(tube);
    B.tubePath = tube.path;
    for (const L of staticLanes) occPath(L.path, L.style === 'tube' ? 0.9 : 1.0);
    buildLanes(staticLanes, world);
  }

  /* ---------- 6.15 路灯、树、房子 ---------- */
  const lampSpots = [];
  const treeList = [];
  buildDecor();
  // 主堡（天池东岸）：三层环城和巨树是布景；两颗水晶跟中台走——中台活着才亮、才转（真实数据）
  B.citadel = buildCitadel({ Bld, batch: staticBatch, G, M, mat, dynMat, falls });
  scene.add(B.citadel.crystal, B.citadel.core, ...B.citadel.rings);
  envMat(B.citadel.crystalM, 1.4);
  // 飞艇：中台有任务在跑（或 HUD 报来引擎有项目在跑一轮）才离港巡航，没有就系在主堡边上；飞鸟是布景，白天才出来
  const airships = createAirships({ Bld, Batch, G, M, mat, scene });
  const birds = createBirds(scene, track);
  const fleet = { engine: 0 };
  /** 储罐区（纯装饰，让东边沿海更有工厂感） */
  function tankFarm(cx, cz, tint) {
    if (!occFree(cx, cz, 2.4)) return;
    const b = new Bld(staticBatch, cx, cz);
    b.box(M.concrete, 5.4, 0.1, 5.0);
    for (let i = 0; i < 6; i++) b.box(M.hazard, 0.4, 0.02, 0.14, -2.2 + i * 0.85, 0.1, 2.45);
    const pos = [[-1.3, -1.0, 1.0], [1.35, -0.85, 0.9], [0.0, 1.25, 0.8]];
    for (const [x, z, r] of pos) {
      b.cyl(tint, r, 2.5, x, 0.1, z, 12);
      b.cyl(M.metalDark, r + 0.05, 0.12, x, 1.2, z, 12);
      b.put(G.hemi(10), tint, x, 2.6, z, r, 0.32, r);
      b.box(M.mustard, 0.07, 2.6, 0.07, x + r, 0.1, z);
    }
    b.box(M.pipeB, 2.7, 0.2, 0.2, 0.0, 1.6, -0.95);
    b.box(M.pipeA, 0.2, 0.2, 2.2, -0.65, 0.7, 0.1);
    b.box(M.pipeC, 0.2, 0.2, 2.1, 0.7, 2.0, 0.2);
    b.box(M.metalDark, 3.2, 0.1, 0.5, 0.0, 2.65, 0.15);
    for (const x of [-1.5, 1.5]) b.box(M.beltLeg, 0.12, 2.6, 0.12, x, 0.05, 0.15);
    b.cyl(M.redPaint, 0.16, 0.7, 2.2, 0.1, 1.9, 8);
    occAround(cx, cz, 2.8);
  }
  function buildDecor() {
    tankFarm(33.6, -9.6, M.white);
    tankFarm(33.6, 11.6, mat(0xd7e4ea));
    // 路灯
    let side = 1;
    for (let z = -27.5; z < ROAD.southZ - 2; z += 4.6) {
      lampSpots.push([ROAD.westX + side * 1.75, z]);
      side = -side;
    }
    side = 1;
    for (let x = LAND.x0 + 2.5; x < 11.5; x += 4.6) {
      if (Math.abs(x - ROAD.westX) < 2.2) continue;
      lampSpots.push([x, ROAD.southZ + side * 1.75]);
      side = -side;
    }
    for (const [cx, cz, r] of [[0, 0, 6.1], [SITE['clock-tower'].x, 0, 5.6]]) {
      for (let k = 0; k < 4; k++) {
        const a = Math.PI / 4 + (k / 4) * TAU;
        lampSpots.push([cx + Math.sin(a) * r, cz + Math.cos(a) * r]);
      }
    }
    // 东区（工厂区外围、沿海）也来几盏
    for (const [x, z] of [[27.2, -9.2], [27.2, 9.8], [35.6, -12], [35.6, -4.5], [35.6, 9], [35.6, 15.5], [11.4, 6.4], [11.4, -12.6], [18.2, -24.8], [24, -24.8], [5.5, -9.6], [6.4, 8.8]]) lampSpots.push([x, z]);
    for (const [x, z] of lampSpots) occAround(x, z, 0.6);
    const n = lampSpots.length;
    const poleM = M.iron;
    const poles = new THREE.InstancedMesh(G.box(), poleM, n);
    const heads = new THREE.InstancedMesh(G.box(), M.metalDark, n);
    const bulbs = new THREE.InstancedMesh(G.ico(1), M.lampBulb, n);
    lampSpots.forEach(([x, z], i) => {
      _m.compose(_v.set(x, 0, z), _q.identity(), _s.set(0.1, 2.5, 0.1));
      poles.setMatrixAt(i, _m);
      _m.compose(_v.set(x, 2.45, z), _q.identity(), _s.set(0.36, 0.14, 0.36));
      heads.setMatrixAt(i, _m);
      _m.compose(_v.set(x, 2.38, z), _q.identity(), _s.set(0.15, 0.12, 0.15));
      bulbs.setMatrixAt(i, _m);
    });
    poles.castShadow = heads.castShadow = true;
    bulbs.castShadow = false;
    world.add(poles, heads, bulbs);
    // 路灯下的光池（夜里亮）
    const poolTex = track(makeRadialTexture());
    M.pool = basicMat(0xffc26b, { transparent: true, opacity: 0, additive: true, depthWrite: false, map: poolTex });
    const pools = new THREE.InstancedMesh(track(new THREE.PlaneGeometry(1, 1).rotateX(-Math.PI / 2)), M.pool, n);
    lampSpots.forEach(([x, z], i) => {
      _m.compose(_v.set(x, 0.08, z), _q.identity(), _s.set(5.2, 1, 5.2));
      pools.setMatrixAt(i, _m);
    });
    pools.renderOrder = 4;
    world.add(pools);

    // 房子：沿南大街北侧、西大街两侧、北边一排
    const houseRows = [];
    for (let x = LAND.x0 + 2.2; x < 9; x += 3.3) houseRows.push([x, ROAD.southZ - 3.3, Math.PI]);
    for (let z = -26; z < 9; z += 3.3) { houseRows.push([ROAD.westX - 3.4, z, -Math.PI / 2]); houseRows.push([ROAD.westX + 3.4, z, Math.PI / 2]); }
    for (let x = LAND.x0 + 2.2; x < 27; x += 3.3) houseRows.push([x, LAND.z0 + 2.6, 0]);
    for (let x = LAND.x0 + 2.2; x < -26; x += 3.3) houseRows.push([x, LAND.z1 - 2.4, Math.PI]);
    for (let z = -22; z < 26; z += 3.3) houseRows.push([LAND.x0 + 2.2, z, -Math.PI / 2]);
    const r4 = makeRng(1234);
    const bodyCols = [M.cream, M.peach, M.white, mat(0xf6d6c8), mat(0xdfe9d0), mat(0xf0e0a8), mat(0xe8d4f0)];
    const roofCols = [M.roofRed, M.roofTeal, M.roofBrown, M.roofSlate, mat(0xc96e4a), M.roofBlue];
    B.chimneys = [];
    for (const [x, z, ry] of houseRows) {
      if (r4() < 0.18) continue;
      if (!occFree(x, z, 1.7)) continue;
      const w = 2.0 + r4() * 0.7, d = 1.9 + r4() * 0.5, h = 1.3 + r4() * 0.7;
      const hb = new Bld(staticBatch, x, z, ry + (r4() < 0.5 ? 0 : 0));
      const body = bodyCols[Math.floor(r4() * bodyCols.length)];
      hb.box(body, w, h, d, 0, 0, 0);
      hb.roof(roofCols[Math.floor(r4() * roofCols.length)], w + 0.35, 0.8 + r4() * 0.5, d + 0.3, 0, h, 0, Math.PI / 2);
      hb.box(M.woodDark, 0.5, 0.95, 0.08, w * 0.18, 0, d / 2 + 0.01);
      hb.box(M.win, 0.45, 0.45, 0.08, -w * 0.22, h * 0.45, d / 2 + 0.01);
      hb.box(M.win, 0.45, 0.45, 0.08, w * 0.3, h * 0.45, -d / 2 - 0.01);
      hb.box(M.win, 0.08, 0.45, 0.45, w / 2 + 0.01, h * 0.45, 0);
      hb.box(M.win, 0.08, 0.45, 0.45, -w / 2 - 0.01, h * 0.45, 0);
      if (r4() < 0.55) {
        hb.box(M.brick, 0.32, 0.9, 0.32, w * 0.28, h + 0.2, -d * 0.18);
        const p = new THREE.Vector3(w * 0.28, h + 1.15, -d * 0.18).applyAxisAngle(new THREE.Vector3(0, 1, 0), ry).add(new THREE.Vector3(x, 0, z));
        B.chimneys.push(p);
      }
      occAround(x, z, 1.6);
    }

    // 树：先在空地上撒一些树丛中心，再在周围长树
    const r5 = makeRng(99);
    const industrial = (x, z) => x > 10.5 && x < 37.5 && z > -26 && z < 25;
    const tryTree = (x, z) => {
      if (x < LAND.x0 + 0.8 || x > 35.6 || z < LAND.z0 + 0.8 || z > LAND.z1 - 0.8) return;
      if (industrial(x, z) && r5() < 0.85) return;
      if (!occFree(x, z, 0.75)) return;
      treeList.push({ x, z, pine: r5() < 0.38, s: 0.75 + r5() * 0.55, h: r5(), rot: r5() * TAU });
      occAround(x, z, 0.75);
    };
    for (let k = 0; k < 70; k++) {
      const cx = LAND.x0 + 2 + r5() * (LAND.x1 - LAND.x0 - 4), cz = LAND.z0 + 2 + r5() * (LAND.z1 - LAND.z0 - 4);
      const cnt = 4 + Math.floor(r5() * 8);
      for (let i = 0; i < cnt; i++) tryTree(cx + (r5() - 0.5) * 6, cz + (r5() - 0.5) * 6);
    }
    for (let k = 0; k < 900 && treeList.length < 330; k++) tryTree(LAND.x0 + 1 + r5() * (LAND.x1 - LAND.x0 - 3), LAND.z0 + 1 + r5() * (LAND.z1 - LAND.z0 - 2));
    // 岛上两棵
    const isl = SITE['remote-island'];
    treeList.push({ x: isl.x - 2.6, z: isl.z - 3.0, pine: false, s: 0.8, h: 0.3, rot: 0 });
    treeList.push({ x: isl.x + 1.2, z: isl.z - 3.8, pine: true, s: 0.75, h: 0.6, rot: 1 });
    buildTrees();
  }
  function buildTrees() {
    const trunkG = track(prep(new THREE.CylinderGeometry(0.11, 0.16, 1, 5).translate(0, 0.5, 0)));
    const roundG = track(prep(new THREE.IcosahedronGeometry(0.9, 0).translate(0, 1.55, 0)));
    const pineParts = [new THREE.ConeGeometry(0.85, 1.4, 6).translate(0, 1.2, 0), new THREE.ConeGeometry(0.62, 1.1, 6).translate(0, 1.95, 0)].map((g) => prep(g));
    const pineG = track(mergeGeometries(pineParts, false));
    pineParts.forEach((g) => g.dispose());
    const nRound = treeList.filter((t) => !t.pine).length, nPine = treeList.length - nRound;
    const trunks = new THREE.InstancedMesh(trunkG, M.trunk, treeList.length);
    const leafM = mat(0xffffff, { sway: true });
    const rounds = new THREE.InstancedMesh(roundG, leafM, Math.max(1, nRound));
    const pines = new THREE.InstancedMesh(pineG, leafM, Math.max(1, nPine));
    let ir = 0, ip = 0;
    treeList.forEach((t, i) => {
      _m.compose(_v.set(t.x, 0, t.z), _q.setFromAxisAngle(_v2.set(0, 1, 0), t.rot), _s.set(t.s, t.s * (t.pine ? 0.9 : 1.0), t.s));
      trunks.setMatrixAt(i, _m);
      if (t.pine) { t.slot = ip; pines.setMatrixAt(ip++, _m); } else { t.slot = ir; rounds.setMatrixAt(ir++, _m); }
    });
    rounds.count = ir;
    pines.count = ip;
    for (const im of [trunks, rounds, pines]) { im.castShadow = true; im.receiveShadow = true; world.add(im); }
    B.trees = { rounds, pines, season: null, from: null, t: 1 };
    applySeasonColors('autumn', true);
  }
  function seasonColorFor(t, season) {
    const pal = SEASON_COLORS[season] || SEASON_COLORS.summer;
    const list = t.pine ? pal.pine : pal.round;
    return list[Math.floor(t.h * list.length) % list.length];
  }
  function applySeasonColors(season, instant) {
    const T = B.trees;
    if (!T || T.season === season) return;
    T.prev = T.season;
    T.season = season;
    T.t = instant ? 1 : 0;
    for (const t of treeList) {
      t.c0 = t.c1 != null ? t.c1 : seasonColorFor(t, season);
      t.c1 = seasonColorFor(t, season);
    }
    writeTreeColors(T.t);
  }
  function writeTreeColors(k) {
    const T = B.trees;
    for (const t of treeList) {
      _c.setHex(t.c0);
      _c2.setHex(t.c1);
      _c.lerp(_c2, k);
      (t.pine ? T.pines : T.rounds).setColorAt(t.slot, _c);
    }
    if (T.rounds.instanceColor) T.rounds.instanceColor.needsUpdate = true;
    if (T.pines.instanceColor) T.pines.instanceColor.needsUpdate = true;
  }

  staticBatch.build(world);

  /* ================================================================
   * 7. 规则工厂（按规则数量重建）
   * ================================================================ */
  let factories = []; // [{rec, rule, ...}]
  let factoryKey = null;
  let dynLanes = [];
  let dynMeshes = [];
  const factoryByName = new Map();
  const GATE_PATH = mpath([ROUTER_C, [2.8, BY, -2.8], [7, BY, GATE_Z], [GATE_X + 0.2, BY, GATE_Z]]);
  const GATE_S = GATE_PATH.length - 1.35; // 闸口前第一个排队位
  const HOLD = new THREE.Vector3(4.6, 0.12, 5.4); // 未知规则任务的暂存处

  function buildFactories(rules) {
    for (const f of factories) {
      removeBuilding(f.rec);
      for (const m of f.mats) { m.dispose(); disposables.delete(m); }
      if (f.progRing) { f.progRing.geometry.dispose(); disposables.delete(f.progRing.geometry); }
    }
    factories = [];
    factoryByName.clear();
    for (const L of dynLanes) L.dead = true;
    for (const m of dynMeshes) {
      if (m.parent) m.parent.remove(m);
      m.geometry.dispose();
      disposables.delete(m.geometry);
    }
    dynMeshes = [];
    dynLanes = [];
    dots.streams = dots.streams.filter((st) => !st.lane.dead);

    const list = rules.slice(0, MAX_FACTORIES);
    const n = list.length;
    if (!n) return;
    const spacing = n <= 5 ? 8 : Math.max(2.7, FZ_SPAN / n);
    const sc = clamp(spacing / 8, 0.34, 1);
    const batch = new Batch();
    list.forEach((rule, i) => {
      const fz = FZ_CENTER + (i - (n - 1) / 2) * spacing;
      const f = buildFactory(rule, FAC_X, fz, sc, batch);
      factories.push(f);
      factoryByName.set(rule.rawName, f);
      if (!factoryByName.has(rule.name)) factoryByName.set(rule.name, f);
    });
    // 传送带
    const lanes = [];
    const west = FAC_X - 3.25 * sc, east = FAC_X + 3.4 * sc;
    const asks = factories.filter((f) => f.rule.ask), autos = factories.filter((f) => !f.rule.ask);
    if (autos.length) {
      const zs = autos.map((f) => f.z + 0.9 * sc);
      const zn = Math.min(0, ...zs), zsMax = Math.max(0, ...zs);
      if (zn < -0.5) lanes.push(makeLane([[AUTO_BUS_X, HY, 0], [AUTO_BUS_X, HY, zn - 0.3]], { flow: 'side', gap: 3 }));
      if (zsMax > 0.5) lanes.push(makeLane([[AUTO_BUS_X, HY, 0], [AUTO_BUS_X, HY, zsMax + 0.3]], { flow: 'side', gap: 3 }));
      for (const f of autos) {
        const z = f.z + 0.9 * sc;
        lanes.push(makeLane([[AUTO_BUS_X, HY, z], [ASK_BUS_X + 0.9, HY, z], [west - 0.1, BY, z]], { flow: 'side', gap: 3.2 }));
        f.inPath = mpath([ROUTER_C, [3.95, BY, 0], [8, BY, 0], [12, HY, 0], [AUTO_BUS_X, HY, 0], [AUTO_BUS_X, HY, z], [ASK_BUS_X + 0.9, HY, z], [west - 0.1, BY, z], [f.dock.x, f.dock.y, f.z]]);
      }
    }
    if (asks.length) {
      const zs = asks.map((f) => f.z - 0.9 * sc);
      const zn = Math.min(GATE_Z, ...zs), zsMax = Math.max(GATE_Z, ...zs);
      if (zn < GATE_Z - 0.5) lanes.push(makeLane([[ASK_BUS_X, BY, GATE_Z], [ASK_BUS_X, BY, zn - 0.3]], { flow: 'side', gap: 3 }));
      if (zsMax > GATE_Z + 0.5) lanes.push(makeLane([[ASK_BUS_X, BY, GATE_Z], [ASK_BUS_X, BY, zsMax + 0.3]], { flow: 'side', gap: 3 }));
      for (const f of asks) {
        const z = f.z - 0.9 * sc;
        lanes.push(makeLane([[ASK_BUS_X, BY, z], [west - 0.1, BY, z]], { flow: 'side', gap: 3.2 }));
        f.inPath = mpath([ROUTER_C, [2.8, BY, -2.8], [7, BY, GATE_Z], [ASK_BUS_X, BY, GATE_Z], [ASK_BUS_X, BY, z], [west - 0.1, BY, z], [f.dock.x, f.dock.y, f.z]]);
        f.gateS = f.inPath.nearest(new THREE.Vector3(GATE_X - 1.35, BY, GATE_Z));
      }
    }
    // 出口：完成 → 报告仓库；跳过 → 滑道
    const zDone = factories.map((f) => f.z - 0.8 * sc), zSkip = factories.map((f) => f.z + 0.8 * sc);
    const doneSouth = Math.max(...zDone), skipNorth = Math.min(...zSkip);
    lanes.push(makeLane([[DONE_BUS_X, BY, doneSouth + 0.3], [DONE_BUS_X, BY, REP_Z], [REP_YARD_X0, BY, REP_Z]], { flow: 'side', gap: 3.4 }));
    lanes.push(makeLane([[SKIP_BUS_X, HY, skipNorth - 0.3], [SKIP_BUS_X, HY, CHUTE.topZ], [CHUTE.topX - 0.3, HY, CHUTE.topZ]], { flow: 'side', gap: 3.4 }));
    for (const f of factories) {
      const zd = f.z - 0.8 * sc, zs = f.z + 0.8 * sc;
      lanes.push(makeLane([[east, BY, zd], [DONE_BUS_X, BY, zd]], { flow: 'none' }));
      lanes.push(makeLane([[east, 2.25 * sc, zs], [DONE_BUS_X - 0.55, HY, zs], [SKIP_BUS_X, HY, zs]], { flow: 'none' }));
      const inside = [FAC_X + 0.8 * sc, BY + 0.2, f.z];
      f.donePath = mpath([[f.dock.x, f.dock.y, f.z], inside, [east, BY, zd], [DONE_BUS_X, BY, zd], [DONE_BUS_X, BY, REP_Z], [REP_YARD_X0 + 0.3, BY, REP_Z]]);
      f.skipPath = mpath([[f.dock.x, f.dock.y, f.z], inside, [east, 2.25 * sc, zs], [DONE_BUS_X - 0.55, HY, zs], [SKIP_BUS_X, HY, zs], [SKIP_BUS_X, HY, CHUTE.topZ], [CHUTE.topX, HY + 0.05, CHUTE.topZ]]);
      if (!f.inPath) f.inPath = mpath([ROUTER_C, [3.95, BY, 0], [f.dock.x, f.dock.y, f.z]]);
      if (f.rule.building === 'lab') {
        const I = B.island;
        const from = new THREE.Vector3(f.antenna.x, f.antenna.y, f.antenna.z);
        const pts = [...catenary(from, I.headTop, 1.6, 18), ...catenary(I.headTop, I.cableTop, 1.2, 18).slice(1)];
        const cable = { path: new Path(pts), w: 0.1, flow: 'none', color: DOT_POLL, gap: 9, style: 'cable', dead: false };
        lanes.push(cable);
        f.cable = cable.path;
      }
    }
    dynLanes = lanes;
    dynMeshes = [...batch.build(dynRoot), ...buildLanes(lanes, dynRoot)];
    seedStreams(lanes);
  }

  function buildFactory(rule, x, z, sc, batch) {
    const type = BTYPE[rule.building] ? rule.building : 'factory';
    const rec = addBuilding(rule.id, rule.name, x, z, { sc, parent: dynRoot, hit: [7.2, 5.5, 7.2], labelY: 6.6 });
    if (sc < 0.86) rec.label.el.classList.add('tw-inline');
    const b = new Bld(batch, x, z, 0, sc);
    const g = rec.group;
    const mats = [];
    const own = (m) => { mats.push(m); return m; };
    const f = { rec, rule, type, z, x, sc, mats, dock: new THREE.Vector3(x - 2.3 * sc, (DOCK_TOP + 0.02) * sc, z), anim: null, smokeAt: new THREE.Vector3(), smokeT: 0, running: 0, runList: [], prog: null, progRing: null, failedRecent: false, unknownRecent: false, pending: 0, queued: 0, beaconM: null, labTanks: null, antenna: null };
    // 地块
    b.box(M.concrete, 7.2, 0.12, 7.2, 0, 0, 0);
    for (let i = 0; i < 7; i++) b.box(M.hazard, 0.45, 0.02, 0.16, -3.0 + i * 1.0, 0.12, 3.45);
    b.box(M.iron, 1.6, 0.5, 2.9, -2.3, 0.12, 0);
    b.box(M.mustard, 1.7, 0.06, 3.0, -2.3, DOCK_TOP - 0.02, 0);
    b.box(M.iron, 0.5, 0.62, 1.15, 3.2, 0.1, -0.8);
    b.box(M.iron, 0.5, 0.75, 1.15, 3.2, 1.75, 0.8);
    f.beaconM = own(dynMat(0x2a2f36, { e: 0x7dff9a, ei: 0.4 }));
    const beacon = (bx, by, bz) => { mesh(G.ico(1), f.beaconM, g, bx, by, bz, 0.22, 0.22, 0.22).castShadow = false; };
    if (type === 'inspection') {
      b.box(M.inspect, 4.4, 2.4, 5.0, 1.0, 0.12, 0);
      b.box(M.teal, 4.6, 0.25, 5.2, 1.0, 2.5, 0);
      b.windows(M.win, 'x', -1.22, -1.7, 1.7, 1.1, 3, 0.7, 0.75);
      b.windows(M.win, 'z', 2.52, -0.4, 2.4, 1.1, 2, 0.7, 0.75);
      b.box(M.metalDark, 0.3, 2.8, 0.3, -2.3, 0.12, -1.7);
      b.box(M.metalDark, 0.3, 2.8, 0.3, -2.3, 0.12, 1.7);
      b.box(M.metalDark, 0.45, 0.36, 3.8, -2.3, 2.9, 0);
      b.put(G.torus(0.62, 0.13, 6, 18), M.mustard, 1.4, 3.75, 0.4, 1, 1, 1, 0, -Math.PI / 4, 0);
      b.put(G.boxC(), M.woodDark, 1.4 + 0.45 * Math.cos(Math.PI / 4), 3.0, 0.4 + 0.45 * Math.sin(Math.PI / 4), 0.18, 0.9, 0.18, 0, -Math.PI / 4, 0.6);
      b.box(M.metalDark, 0.6, 0.5, 0.6, 2.6, 2.75, -1.6);
      const scanM = own(dynMat(0x0d3340, { e: 0x5ff2ff, ei: 0.3 }));
      const bar = mesh(G.boxC(), scanM, g, -2.3, 2.6, 0, 0.16, 0.16, 3.2);
      bar.castShadow = false;
      f.smokeAt.set(2.6, 3.3, -1.6);
      beacon(-0.7, 2.85, -2.0);
      f.anim = (dt, t, on) => {
        bar.position.y = on ? 0.9 + (Math.sin(t * 3.2) * 0.5 + 0.5) * 1.75 : 2.6;
        scanM.emissiveIntensity = on ? 1.8 + Math.sin(t * 12) * 0.4 : 0.25;
      };
    } else if (type === 'observatory') {
      b.cyl(M.white, 2.0, 2.4, 1.0, 0.12, 0, 14);
      b.cyl(M.metalDark, 2.1, 0.2, 1.0, 2.5, 0, 14);
      b.box(M.cream, 1.6, 1.6, 2.0, -0.6, 0.12, -1.9);
      b.box(M.roofSlate, 1.8, 0.16, 2.2, -0.6, 1.72, -1.9);
      b.box(M.brick, 0.4, 1.0, 0.4, -0.9, 1.7, -2.4);
      b.windows(M.win, 'z', 2.0, 0.2, 1.8, 1.2, 2, 0.5, 0.7);
      const dome = new THREE.Group();
      dome.position.set(1.0, 2.68, 0);
      g.add(dome);
      mesh(G.hemi(14), M.white2, dome, 0, 0, 0, 2.0, 2.0, 2.0);
      const slit = mesh(G.boxC(), M.iron, dome, 0, 1.35, 1.35, 0.7, 0.12, 1.5);
      slit.rotation.x = -Math.PI / 4;
      const scope = new THREE.Group();
      scope.position.set(0, 1.0, 0.6);
      dome.add(scope);
      const tube = mesh(G.cylC(10), M.metalDark, scope, 0, 0.9, 0, 0.3, 2.3, 0.3);
      tube.position.set(0, 0.9, 0);
      mesh(G.cylC(10), M.mustard, scope, 0, 2.0, 0, 0.36, 0.2, 0.36);
      scope.rotation.x = 0.75;
      f.smokeAt.set(-0.9, 2.8, -2.4);
      beacon(1.0, 4.9, 0);
      f.anim = (dt, t, on) => {
        if (on) dome.rotation.y += dt * 0.35;
        scope.rotation.x = on ? 0.62 + Math.sin(t * 0.7) * 0.22 : approach(scope.rotation.x, 0.75, dt, 1);
      };
    } else if (type === 'forge') {
      b.box(M.stone, 4.4, 2.6, 5.0, 1.0, 0.12, 0);
      b.roof(M.roofSlate, 4.6, 1.2, 5.2, 1.0, 2.72, 0);
      b.box(M.brick, 1.0, 5.8, 1.0, 2.4, 0.12, -1.6);
      b.box(M.brick2, 1.2, 0.32, 1.2, 2.4, 5.92, -1.6);
      b.box(M.brick2, 0.32, 2.0, 2.4, -1.25, 0.12, 0);
      b.windows(M.win, 'z', 2.52, 0.0, 2.2, 1.2, 2, 0.6, 0.7);
      // Lean 的 λ 招牌（用两根斜杆拼）
      b.put(G.boxC(), M.gold, -1.5, 3.25, 1.6, 0.14, 1.0, 0.1, 0, -Math.PI / 2, 0.45);
      b.put(G.boxC(), M.gold, -1.5, 3.05, 1.42, 0.14, 0.55, 0.1, 0, -Math.PI / 2, -0.55);
      const fireM = own(dynMat(0x401500, { e: 0xff7a1a, ei: 0.3 }));
      const fire = mesh(G.box(), fireM, g, -1.36, 0.3, 0, 0.1, 1.4, 1.7);
      fire.castShadow = false;
      const hammer = new THREE.Group();
      hammer.position.set(-1.1, 2.75, 0);
      g.add(hammer);
      mesh(G.boxC(), M.iron, hammer, -0.75, 0, 0, 1.5, 0.16, 0.16);
      mesh(G.boxC(), M.metalDark, hammer, -1.45, -0.32, 0, 0.5, 0.6, 0.7);
      f.smokeAt.set(2.4, 6.4, -1.6);
      f.glow = fireM;
      beacon(0.2, 4.1, 2.1);
      f.anim = (dt, t, on) => {
        fireM.emissiveIntensity = on ? 2.4 + Math.sin(t * 9) * 0.5 + Math.sin(t * 23) * 0.3 : 0.35;
        hammer.rotation.z = on ? 0.22 - 0.6 * Math.pow(Math.abs(Math.sin(t * 2.6)), 0.6) : approach(hammer.rotation.z, -0.45, dt, 0.6);
      };
    } else if (type === 'lab') {
      b.box(M.white2, 4.4, 2.6, 5.0, 1.0, 0.12, 0);
      b.box(M.teal, 4.6, 0.22, 5.2, 1.0, 2.72, 0);
      b.roof(M.glass, 4.0, 1.0, 4.6, 1.0, 2.94, 0);
      b.windows(M.winCool, 'x', -1.22, -1.7, 1.7, 1.2, 3, 0.8, 0.8);
      b.windows(M.winCool, 'z', 2.52, -0.3, 2.3, 1.2, 2, 0.8, 0.8);
      b.cyl(M.iron, 0.09, 2.6, 2.6, 2.94, -1.8, 6);
      const ant = new THREE.Group();
      ant.position.set(2.6, 5.55, -1.8);
      g.add(ant);
      const dish = mesh(G.hemi(10), M.white, ant, 0, 0, 0, 0.75, 0.32, 0.75);
      dish.rotation.z = -Math.PI / 2 + 0.3;
      f.antenna = new THREE.Vector3(x + 2.6 * sc, 5.55 * sc, z - 1.8 * sc);
      const tanks = [];
      const tankCols = [0x5ff2c8, 0xff8fd0, 0xffd45f];
      for (let k = 0; k < 3; k++) {
        b.cyl(M.metalDark, 0.5, 0.18, -0.4 + k * 1.25, 0.12, 2.95, 10);
        b.cyl(M.glass, 0.45, 1.7, -0.4 + k * 1.25, 0.3, 2.95, 10);
        const lm = own(dynMat(tankCols[k], { e: tankCols[k], ei: 0.3, r: 0.3 }));
        const liq = mesh(G.cyl(10), lm, g, -0.4 + k * 1.25, 0.32, 2.95, 0.38, 1.0, 0.38);
        liq.castShadow = false;
        tanks.push({ liq, lm, ph: k * 2.1 });
      }
      f.smokeAt.set(0.0, 3.5, -1.6);
      b.box(M.metalDark, 0.5, 0.6, 0.5, 0.0, 2.9, -1.6);
      beacon(-0.6, 3.2, 1.9);
      f.anim = (dt, t, on) => {
        for (const tk of tanks) {
          const lv = on ? 0.95 + Math.sin(t * 1.6 + tk.ph) * 0.35 : 0.8;
          tk.liq.scale.y = approach(tk.liq.scale.y, lv, dt, 0.4);
          tk.lm.emissiveIntensity = on ? 1.1 + Math.sin(t * 3 + tk.ph) * 0.4 : 0.3;
        }
        ant.rotation.y = on ? Math.sin(t * 0.5) * 0.25 : approach(ant.rotation.y, 0, dt, 1);
      };
    } else if (type === 'workshop') {
      b.box(M.brick, 4.4, 2.8, 5.0, 1.0, 0.12, 0);
      b.roof(M.mustard, 4.8, 1.4, 5.4, 1.0, 2.92, 0);
      b.box(M.brick2, 0.8, 1.8, 0.8, 2.5, 3.4, -1.7);
      b.windows(M.win, 'z', 2.52, -0.2, 2.2, 1.3, 2, 0.6, 0.8);
      const gearGeo = gearGeometry();
      const gears = [];
      for (const [gy, gz, r, dir] of [[1.75, -1.0, 1.0, 1], [1.05, 1.15, 0.68, -1.47]]) {
        const holder = new THREE.Group();
        holder.position.set(-1.38, gy, gz);
        holder.rotation.z = Math.PI / 2;
        g.add(holder);
        const gm = mesh(gearGeo, M.gold, holder, 0, 0, 0, r, 1, r);
        gears.push({ gm, dir });
      }
      f.smokeAt.set(2.5, 5.4, -1.7);
      beacon(-0.4, 3.0, 2.2);
      f.anim = (dt, t, on) => {
        if (!on) return;
        for (const gr of gears) gr.gm.rotation.y += dt * 1.4 * gr.dir;
      };
    } else {
      b.box(M.cream2, 4.4, 2.2, 5.0, 1.0, 0.12, 0);
      for (let k = 0; k < 3; k++) b.roof(M.roofOrange, 1.66, 0.9, 4.4, 1.0, 2.32, -1.66 + k * 1.66, Math.PI / 2);
      b.cyl(M.white, 0.38, 4.6, 2.5, 0.12, -1.9, 10);
      for (let k = 0; k < 3; k++) b.cyl(M.redPaint, 0.4, 0.35, 2.5, 1.5 + k * 1.2, -1.9, 10);
      b.windows(M.win, 'x', -1.22, -1.7, 1.7, 1.0, 3, 0.7, 0.7);
      b.windows(M.win, 'z', 2.52, -0.3, 2.3, 1.0, 2, 0.6, 0.7);
      const fan = new THREE.Group();
      fan.position.set(-0.2, 3.25, 1.8);
      g.add(fan);
      mesh(G.box(), M.metalDark, fan, 0, -0.1, 0, 0.12, 0.2, 0.12);
      for (let k = 0; k < 3; k++) {
        const bl = mesh(G.boxC(), M.metal, fan, 0, 0.12, 0, 0.12, 0.04, 1.0);
        bl.rotation.y = (k / 3) * Math.PI;
      }
      f.smokeAt.set(2.5, 4.8, -1.9);
      beacon(1.0, 3.3, 0);
      f.anim = (dt, t, on) => { if (on) fan.rotation.y += dt * 6; };
    }
    // 进度环（地面上环绕地块）
    f.progRing = arcRing(g, 0, 0.16, 0, 3.12, 3.7, 0xffffff, 0x6b7590, 24);
    f.progRing.visible = false;
    f.progMat = f.progRing.material;
    mats.push(f.progMat);
    f.smokeWorld = new THREE.Vector3(x + f.smokeAt.x * sc, f.smokeAt.y * sc, z + f.smokeAt.z * sc);
    occRect(x - 3.8 * sc, z - 3.8 * sc, x + 3.8 * sc, z + 3.8 * sc);
    return f;
  }
  function gearGeometry() {
    if (B.gearGeo) return B.gearGeo;
    const parts = [prep(new THREE.CylinderGeometry(0.8, 0.8, 0.26, 14))];
    for (let k = 0; k < 10; k++) {
      const a = (k / 10) * TAU;
      parts.push(prep(new THREE.BoxGeometry(0.32, 0.26, 0.3).translate(0, 0, 0.9).rotateY(a)));
    }
    parts.push(prep(new THREE.CylinderGeometry(0.22, 0.22, 0.4, 8)));
    B.gearGeo = track(mergeGeometries(parts, false));
    parts.forEach((p) => p.dispose());
    return B.gearGeo;
  }

  /* ================================================================
   * 8. 货物：小光点（心跳、背景流）和大箱子（真实任务、事件包）
   * ================================================================ */
  const dots = (() => {
    const geo = track(prep(new THREE.OctahedronGeometry(0.21, 0)));
    const m = basicMat(0xffffff, {});
    const im = new THREE.InstancedMesh(geo, m, CAP.dots);
    im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    im.setColorAt(0, _c.set(0xffffff));
    im.instanceColor.setUsage(THREE.DynamicDrawUsage);
    im.count = 0;
    im.frustumCulled = false;
    im.castShadow = false;
    scene.add(im);
    return { im, streams: [], flyers: [] };
  })();
  function seedStreams(lanes) {
    for (const L of lanes) {
      if (L.flow === 'none' || L.path.length < 1) continue;
      const k = Math.max(1, Math.floor(L.path.length / L.gap));
      const offs = new Float32Array(k);
      for (let i = 0; i < k; i++) offs[i] = (i + Math.random() * 0.35) * (L.path.length / k);
      dots.streams.push({ lane: L, offs, color: L.color, size: L.flow === 'main' ? 1.15 : 0.9 });
    }
  }
  seedStreams(staticLanes);
  function flyDots(path, color, { speed = 9, size = 1.6, count = 1, gap = 0.6, delay = 0, reverse = false, life = null } = {}) {
    if (!path || path.length < 0.5) return;
    for (let i = 0; i < count; i++) {
      if (dots.flyers.length > 420) return;
      dots.flyers.push({ path, s: -i * gap - delay * speed, speed, color, size: size * (1 - i * 0.18), reverse, life });
    }
  }

  const cargo = (() => {
    const body = new THREE.BoxGeometry(1, 1, 1).translate(0, 0.5, 0);
    const band = new THREE.BoxGeometry(0.24, 1.03, 1.03).translate(0, 0.5, 0);
    const band2 = new THREE.BoxGeometry(1.03, 1.03, 0.18).translate(0, 0.5, 0);
    const parts = [body, band, band2].map((g, i) => {
      const p = prep(g, false);
      const n = p.attributes.position.count;
      const col = new Float32Array(n * 3).fill(i === 0 ? 1 : 0.74);
      p.setAttribute('color', new THREE.BufferAttribute(col, 3));
      return p;
    });
    const geo = track(mergeGeometries(parts, false));
    parts.forEach((p) => p.dispose());
    const glow = new THREE.InstancedBufferAttribute(new Float32Array(CAP.boxes), 1);
    glow.setUsage(THREE.DynamicDrawUsage);
    geo.setAttribute('aGlow', glow);
    const m = track(new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.5, metalness: 0.05, flatShading: true }));
    m.onBeforeCompile = (sh) => {
      sh.vertexShader = sh.vertexShader
        .replace('#include <common>', '#include <common>\nattribute float aGlow;\nvarying float vGlow;')
        .replace('#include <begin_vertex>', '#include <begin_vertex>\nvGlow = aGlow;');
      sh.fragmentShader = sh.fragmentShader
        .replace('#include <common>', '#include <common>\nvarying float vGlow;')
        .replace('#include <emissivemap_fragment>', '#include <emissivemap_fragment>\ntotalEmissiveRadiance += diffuseColor.rgb * vGlow;');
    };
    m.customProgramCacheKey = () => 'tw-cargo';
    const im = new THREE.InstancedMesh(geo, m, CAP.boxes);
    im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    im.setColorAt(0, _c.set(0xffffff));
    im.instanceColor.setUsage(THREE.DynamicDrawUsage);
    im.count = 0;
    im.castShadow = true;
    im.receiveShadow = true;
    im.frustumCulled = false;
    im.boundingSphere = new THREE.Sphere(new THREE.Vector3(8, 0, 0), 200);
    scene.add(im);
    return { im, glow, refs: [], tasks: new Map(), packets: [], fillers: [], extras: [] };
  })();
  // 悬停时的箱子描边
  const outline = new THREE.LineSegments(track(new THREE.EdgesGeometry(new THREE.BoxGeometry(1.12, 1.12, 1.12).translate(0, 0.5, 0))), track(new THREE.LineBasicMaterial({ color: 0xffe08a, toneMapped: false })));
  outline.visible = false;
  scene.add(outline);

  /* ---------- 8.1 移动：沿路径 / 抛物线跳跃 ---------- */
  function legPath(path, s0 = 0, s1 = null, speed = null) {
    const end = s1 == null ? path.length : s1;
    const L = Math.abs(end - s0);
    return { kind: 'path', path, s: s0, end, speed: speed ?? Math.max(3.4, L / 11) };
  }
  function legHop(to, h = 2.5, dur = 1.1) { return { kind: 'hop', to: to.clone(), h, dur, t: 0, from: null }; }
  function advanceLegs(o, dt) {
    while (o.legs && o.legs.length) {
      const L = o.legs[0];
      if (L.kind === 'path') {
        const dirn = L.end >= L.s ? 1 : -1;
        L.s += dirn * L.speed * dt;
        const done = dirn > 0 ? L.s >= L.end : L.s <= L.end;
        if (done) L.s = L.end;
        L.path.at(L.s, o.pos);
        L.path.dir(L.s, _v3);
        if (Math.abs(_v3.x) + Math.abs(_v3.z) > 0.05) o.yaw = Math.atan2(_v3.x * dirn, _v3.z * dirn);
        if (done) { o.legs.shift(); dt = 0; continue; }
        return;
      }
      if (!L.from) L.from = o.pos.clone();
      L.t += dt;
      const k = clamp(L.t / L.dur, 0, 1), e = easeInOut(k);
      o.pos.lerpVectors(L.from, L.to, e);
      o.pos.y += Math.sin(Math.PI * k) * L.h;
      o.spin = (o.spin || 0) + dt * 5 * (1 - k);
      if (k >= 1) { o.legs.shift(); o.spin = 0; dt = 0; continue; }
      return;
    }
    if (o.legs && !o.legs.length && o.onArrive) {
      const fn = o.onArrive;
      o.onArrive = null;
      try { fn(o); } catch (e) { /* 特效出错不影响主流程 */ }
    }
  }

  /* ================================================================
   * 9. 特效：烟、火花、光环、闪电
   * ================================================================ */
  const smoke = (() => {
    const m = track(new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 1, flatShading: true }));
    const im = new THREE.InstancedMesh(G.ico(0), m, CAP.smoke);
    im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    im.setColorAt(0, _c.set(0xffffff));
    im.count = 0;
    im.frustumCulled = false;
    im.castShadow = false;
    scene.add(im);
    return { im, puffs: [] };
  })();
  function puff(p, color, size = 0.5, life = 3.2, vy = 1.1) {
    if (smoke.puffs.length >= CAP.smoke) return;
    smoke.puffs.push({ x: p.x + (Math.random() - 0.5) * 0.2, y: p.y, z: p.z + (Math.random() - 0.5) * 0.2, vx: (Math.random() - 0.5) * 0.25, vy: vy * (0.8 + Math.random() * 0.4), vz: (Math.random() - 0.5) * 0.25, age: 0, life: life * (0.8 + Math.random() * 0.4), size, col: new THREE.Color(color), rot: Math.random() * TAU });
  }
  /** 预热：直接撒一串不同年龄的烟团，免得刚打开时烟囱是空的 */
  function warmSmoke(p, color, size, life, vy, n) {
    for (let i = 0; i < n; i++) {
      const before = smoke.puffs.length;
      puff(p, color, size, life, vy);
      if (smoke.puffs.length === before) return;
      const q = smoke.puffs[smoke.puffs.length - 1];
      const age = (i / n) * q.life * 0.95;
      q.age = age;
      const t = age / q.life;
      q.y += q.vy * age * (1 - t * 0.3);
      const wx = env.cur.windX * 0.28, wz = env.cur.windZ * 0.28;
      q.x += (q.vx + wx * t * 0.8) * age;
      q.z += (q.vz + wz * t * 0.8) * age;
    }
  }
  const sparks = (() => {
    const im = new THREE.InstancedMesh(G.boxC(), basicMat(0xffffff, {}), CAP.sparks);
    im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    im.setColorAt(0, _c.set(0xffffff));
    im.count = 0;
    im.frustumCulled = false;
    scene.add(im);
    return { im, list: [] };
  })();
  function burst(p, color, n = 18, speed = 4, size = 0.16) {
    const col = new THREE.Color(color);
    for (let i = 0; i < n && sparks.list.length < CAP.sparks; i++) {
      const a = Math.random() * TAU, up = 0.4 + Math.random() * 0.9;
      sparks.list.push({ x: p.x, y: p.y, z: p.z, vx: Math.cos(a) * speed * (0.4 + Math.random() * 0.6), vy: speed * up, vz: Math.sin(a) * speed * (0.4 + Math.random() * 0.6), age: 0, life: 0.9 + Math.random() * 0.6, size, col });
    }
  }
  const rings = (() => {
    const g = track(new THREE.RingGeometry(0.86, 1, 56).rotateX(-Math.PI / 2));
    const list = [];
    for (let i = 0; i < CAP.rings; i++) {
      const m = basicMat(0xffffff, { transparent: true, opacity: 0, additive: true, depthWrite: false, side: THREE.DoubleSide });
      const o = new THREE.Mesh(g, m);
      o.visible = false;
      o.renderOrder = 5;
      scene.add(o);
      list.push({ o, m, active: false, t: 0, dur: 1, r0: 0, r1: 1, alpha: 1 });
    }
    return list;
  })();
  function ring(p, color, { r0 = 0.5, r1 = 6, dur = 1.4, delay = 0, alpha = 0.9, vertical = false } = {}) {
    const slot = rings.find((r) => !r.active) || rings[0];
    slot.active = true;
    slot.t = -delay;
    slot.dur = dur;
    slot.r0 = r0;
    slot.r1 = r1;
    slot.alpha = alpha;
    slot.o.position.copy(p);
    slot.o.rotation.set(vertical ? Math.PI / 2 : 0, 0, 0);
    slot.m.color.set(color);
    slot.m.opacity = 0;
    slot.o.visible = false;
  }
  const bolt = (() => {
    const m = basicMat(0xeef4ff, { transparent: true, opacity: 0, depthWrite: false });
    const o = new THREE.Mesh(new THREE.BufferGeometry(), m);
    o.visible = false;
    o.renderOrder = 6;
    o.frustumCulled = false;
    scene.add(o);
    return { o, m, t: 0, life: 0 };
  })();

  /* ================================================================
   * 10. 天空、灯光、天气粒子
   * ================================================================ */
  const hemi = new THREE.HemisphereLight(0xd4e8ff, 0xb39a78, 1.1);
  scene.add(hemi);
  const key = new THREE.DirectionalLight(0xffffff, 2.6);
  key.castShadow = quality === 'high';
  key.shadow.mapSize.set(2048, 2048);
  key.shadow.camera.left = -66;
  key.shadow.camera.right = 66;
  key.shadow.camera.top = 66;
  key.shadow.camera.bottom = -66;
  key.shadow.camera.near = 1;
  key.shadow.camera.far = 300;
  key.shadow.bias = -0.0004;
  key.shadow.normalBias = 0.035;
  key.target.position.set(8, 0, 0);
  scene.add(key, key.target);
  // 点光源（最多 8 个；这里固定 6 个，数量不变以免重编译）
  const plights = [];
  for (let i = 0; i < 6; i++) {
    const p = new THREE.PointLight(0xffc27a, 0, 16, 2);
    p.castShadow = false;
    scene.add(p);
    plights.push(p);
  }
  plights[0].position.set(0, 4.2, 0);
  plights[0].color.set(0x9ff3ff);
  plights[1].position.set(SITE['approval-gate'].x - 1.2, 3.4, SITE['approval-gate'].z + 2.4);
  plights[2].position.set(SITE['remote-island'].x, 3.5, SITE['remote-island'].z);
  plights[2].color.set(0xb98aff);
  plights[3].position.set(SITE.mayor.x - 0.4, 2.2, SITE.mayor.z - 2.4);
  plights[3].color.set(0xffc27a);
  plights[4].color.set(0xffffff);
  plights[5].color.set(0xff8a3a);

  // 云（围着小岛飘，不挡住小镇）
  const clouds = (() => {
    const m = track(new THREE.MeshLambertMaterial({ color: 0xffffff, emissive: 0xffffff, emissiveIntensity: 0.42, transparent: true, opacity: 0.88, depthWrite: false }));
    const shapes = [];
    const rc = makeRng(42);
    for (let s = 0; s < 3; s++) {
      const parts = [];
      const n = 5 + s;
      for (let k = 0; k < n; k++) {
        const mid = 1 - Math.abs(k - (n - 1) / 2) / n;
        const r = 1.3 + rc() * 0.9 + mid * 1.3;
        parts.push(prep(new THREE.IcosahedronGeometry(r, 1).scale(1, 0.62, 0.85).translate((k - (n - 1) / 2) * 1.75 + rc() * 0.4, mid * 0.9 + rc() * 0.3, (rc() - 0.5) * 1.4)));
      }
      shapes.push(track(mergeGeometries(parts, false)));
      parts.forEach((p) => p.dispose());
    }
    const list = [];
    for (let i = 0; i < 14; i++) {
      const o = new THREE.Mesh(shapes[i % 3], m);
      o.castShadow = false;
      o.receiveShadow = false;
      scene.add(o);
      o.renderOrder = 9;
      list.push({ o, a: (i / 14) * TAU + rc() * 0.3, h: 10 + rc() * 8, s: 1.0 + rc() * 0.6, rx: 84 + rc() * 14, rz: 52 + rc() * 10, vis: 0 });
    }
    return { m, list };
  })();

  const weatherFx = (() => {
    const rainCount = CAP.rain, snowCount = CAP.snow;
    const mk = (n) => {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3));
      const seed = new Float32Array(n * 4);
      for (let i = 0; i < seed.length; i++) seed[i] = Math.random();
      g.setAttribute('aSeed', new THREE.BufferAttribute(seed, 4));
      g.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 1e5);
      return track(g);
    };
    const common = { uTime: { value: 0 }, uBox: { value: new THREE.Vector3(SEA.x1 - LAND.x0 + 4, 30, LAND.z1 - LAND.z0 + 4) }, uCenter: { value: new THREE.Vector3((LAND.x0 + SEA.x1) / 2, 0, 0) }, uWind: { value: new THREE.Vector2() }, uPx: { value: 10 }, uRes: { value: new THREE.Vector2(1, 1) } };
    const rainM = track(new THREE.ShaderMaterial({
      uniforms: { ...common, uSpeed: { value: 26 }, uLen: { value: 1.4 }, uColor: { value: new THREE.Color(0xc9d8ea) }, uOpacity: { value: 0 } },
      vertexShader: `
        attribute vec4 aSeed;
        uniform float uTime; uniform vec3 uBox; uniform vec3 uCenter; uniform vec2 uWind; uniform float uSpeed; uniform float uLen; uniform vec2 uRes;
        varying vec2 vDir; varying float vLen; varying float vFade; varying float vSize;
        void main(){
          float sp = uSpeed * ( 0.85 + 0.3 * aSeed.w );
          float y = mod( aSeed.y * uBox.y - uTime * sp, uBox.y );
          vec3 p = vec3( aSeed.x * uBox.x, y, aSeed.z * uBox.z );
          p.xz += uWind * ( uBox.y - y ) / sp;
          p.xz = mod( p.xz - uCenter.xz + uBox.xz * 0.5, uBox.xz ) + uCenter.xz - uBox.xz * 0.5;
          vec3 dir = normalize( vec3( uWind.x, -sp, uWind.y ) );
          vec4 c0 = projectionMatrix * modelViewMatrix * vec4( p, 1.0 );
          vec4 c1 = projectionMatrix * modelViewMatrix * vec4( p + dir * uLen, 1.0 );
          vec2 sd = ( c1.xy / c1.w - c0.xy / c0.w ) * uRes * 0.5;
          float lp = length( sd );
          vDir = lp > 0.001 ? sd / lp : vec2( 0.0, -1.0 );
          vLen = lp;
          vSize = clamp( lp + 3.0, 3.0, 120.0 );
          gl_Position = ( c0 + c1 ) * 0.5;
          gl_PointSize = vSize;
          vFade = smoothstep( 0.0, 1.5, y ) * ( 1.0 - smoothstep( uBox.y - 6.0, uBox.y, y ) );
        }`,
      fragmentShader: `
        uniform vec3 uColor; uniform float uOpacity;
        varying vec2 vDir; varying float vLen; varying float vFade; varying float vSize;
        void main(){
          vec2 q = ( gl_PointCoord - 0.5 ) * vSize; q.y = -q.y;
          float along = dot( q, vDir ); float across = abs( q.x * vDir.y - q.y * vDir.x );
          float a = ( 1.0 - smoothstep( 0.45, 1.1, across ) ) * ( 1.0 - smoothstep( vLen * 0.5 - 1.0, vLen * 0.5 + 0.5, abs( along ) ) );
          a *= uOpacity * vFade * ( 0.55 + 0.45 * ( along / max( 1.0, vLen ) + 0.5 ) );
          if ( a < 0.01 ) discard;
          gl_FragColor = vec4( uColor, a );
          #include <colorspace_fragment>
        }`,
      transparent: true, depthWrite: false,
    }));
    const snowM = track(new THREE.ShaderMaterial({
      uniforms: { ...common, uFall: { value: 2.2 }, uColor: { value: new THREE.Color(0xffffff) }, uOpacity: { value: 0 }, uSize: { value: 1 } },
      vertexShader: `
        attribute vec4 aSeed;
        uniform float uTime; uniform vec3 uBox; uniform vec3 uCenter; uniform vec2 uWind; uniform float uFall; uniform float uPx; uniform float uSize;
        varying float vA;
        void main(){
          float f = uFall * ( 0.55 + 0.6 * aSeed.w );
          float y = mod( aSeed.y * uBox.y - uTime * f, uBox.y );
          vec3 p = vec3( aSeed.x * uBox.x, y, aSeed.z * uBox.z );
          p.xz += uWind * ( uBox.y - y ) / f;
          p.x += sin( uTime * ( 0.6 + aSeed.w ) + aSeed.z * 40.0 ) * 0.55;
          p.z += cos( uTime * ( 0.5 + aSeed.x ) + aSeed.w * 30.0 ) * 0.55;
          p.xz = mod( p.xz - uCenter.xz + uBox.xz * 0.5, uBox.xz ) + uCenter.xz - uBox.xz * 0.5;
          gl_Position = projectionMatrix * modelViewMatrix * vec4( p, 1.0 );
          gl_PointSize = max( 1.5, uPx * ( 0.2 + 0.2 * aSeed.w ) * uSize );
          vA = smoothstep( 0.0, 1.2, y ) * ( 1.0 - smoothstep( uBox.y - 5.0, uBox.y, y ) );
        }`,
      fragmentShader: `
        uniform vec3 uColor; uniform float uOpacity; varying float vA;
        void main(){
          float d = length( gl_PointCoord - 0.5 );
          float a = ( 1.0 - smoothstep( 0.18, 0.5, d ) ) * uOpacity * vA;
          if ( a < 0.02 ) discard;
          gl_FragColor = vec4( uColor, a );
          #include <colorspace_fragment>
        }`,
      transparent: true, depthWrite: false,
    }));
    const rain = new THREE.Points(mk(rainCount), rainM);
    const snow = new THREE.Points(mk(snowCount), snowM);
    rain.frustumCulled = snow.frustumCulled = false;
    rain.renderOrder = snow.renderOrder = 8;
    rain.visible = snow.visible = false;
    scene.add(rain, snow);
    // 水洼 + 涟漪
    const puddleSpots = [];
    const rp = makeRng(5150);
    for (let i = 0; i < 26; i++) {
      if (i % 2) puddleSpots.push([ROAD.westX + (rp() - 0.5) * 1.6, -26 + rp() * 36]);
      else puddleSpots.push([LAND.x0 + 3 + rp() * 52, ROAD.southZ + (rp() - 0.5) * 1.6]);
    }
    for (let i = 0; i < 8; i++) { const a = rp() * TAU, r = 4.4 + rp() * 1.6; puddleSpots.push([Math.sin(a) * r, Math.cos(a) * r]); }
    const pudM = track(new THREE.MeshStandardMaterial({ color: 0x5b6878, roughness: 0.04, metalness: 0.35, transparent: true, opacity: 0, depthWrite: false }));
    const pud = new THREE.InstancedMesh(track(new THREE.CircleGeometry(1, 14).rotateX(-Math.PI / 2)), pudM, puddleSpots.length);
    puddleSpots.forEach(([x, z], i) => {
      _m.compose(_v.set(x, 0.075, z), _q.setFromAxisAngle(_v2.set(0, 1, 0), rp() * TAU), _s.set(0.7 + rp() * 0.8, 1, 0.45 + rp() * 0.5));
      pud.setMatrixAt(i, _m);
    });
    pud.renderOrder = 3;
    pud.receiveShadow = true;
    scene.add(pud);
    const ripM = track(new THREE.ShaderMaterial({
      uniforms: { uTime: { value: 0 }, uAmt: { value: 0 } },
      vertexShader: `
        varying vec2 vUv; varying float vPh; uniform float uTime;
        void main(){
          vUv = uv;
          vec4 w = instanceMatrix * vec4( position, 1.0 );
          float h = fract( sin( dot( instanceMatrix[3].xz, vec2( 12.9898, 78.233 ) ) ) * 43758.5453 );
          vPh = fract( uTime * ( 0.7 + h * 0.6 ) + h );
          gl_Position = projectionMatrix * modelViewMatrix * w;
        }`,
      fragmentShader: `
        uniform float uAmt; varying vec2 vUv; varying float vPh;
        void main(){
          float r = length( vUv - 0.5 ) * 2.0;
          float ring = 1.0 - smoothstep( 0.0, 0.09, abs( r - vPh ) );
          float a = ring * ( 1.0 - vPh ) * uAmt;
          if ( a < 0.01 ) discard;
          gl_FragColor = vec4( 0.86, 0.93, 1.0, a );
          #include <colorspace_fragment>
        }`,
      transparent: true, depthWrite: false,
    }));
    const ripN = puddleSpots.length * 3;
    const rip = new THREE.InstancedMesh(track(new THREE.PlaneGeometry(1, 1).rotateX(-Math.PI / 2)), ripM, ripN);
    for (let i = 0; i < ripN; i++) {
      const [x, z] = puddleSpots[i % puddleSpots.length];
      _m.compose(_v.set(x + (rp() - 0.5) * 1.0, 0.09, z + (rp() - 0.5) * 0.6), _q.identity(), _s.set(0.9, 1, 0.9));
      rip.setMatrixAt(i, _m);
    }
    rip.renderOrder = 4;
    rip.frustumCulled = false;
    scene.add(rip);
    return { rain, snow, rainM, snowM, common, pudM, ripM, rip };
  })();

  /* ================================================================
   * 11. 环境状态
   * ================================================================ */
  const env = {
    inited: false, clockMs: Date.now(), envMs: null, envPerf: 0, rate: 1,
    sunEl: 0.6, sunAz: 3.4, moonEl: -0.4, moonAz: 0.5, moonPhase: 0.5, daylight: 1,
    weather: 'clear', intensity: 0.5, windSpeed: 2, windDir: 250, temp: 12, season: null,
    cur: { cloud: 0.05, rain: 0, snow: 0, fog: 0, storm: 0, cov: 0.07, str: 0.3, daylight: 1, windX: 0.3, windZ: 0.1 },
    snowCover: 0, wet: 0, flash: 0, flash2: 0, nextStrike: 0, cloudDrift: 0, puffTarget: 3,
    keyDir: new THREE.Vector3(0.4, 0.8, 0.3),
  };
  defaultEnv();
  applySeasonColors(env.season, true);
  function defaultEnv() {
    const d = new Date();
    const h = d.getHours() + d.getMinutes() / 60;
    env.sunEl = Math.sin(((h - 6) / 12) * Math.PI) * 0.9;
    env.sunAz = (h / 24) * TAU + Math.PI;
    env.daylight = smoothstep(-0.1, 0.12, env.sunEl);
    env.moonEl = -env.sunEl * 0.8;
    env.moonAz = env.sunAz + Math.PI;
    const mo = d.getMonth();
    env.season = mo <= 1 || mo === 11 ? 'winter' : mo <= 4 ? 'spring' : mo <= 7 ? 'summer' : 'autumn';
  }
  function setEnvironment(e) {
    if (disposed) return;
    try {
      const E = obj(e);
      const firstEnv = !env.inited;
      const now = nowMs();
      const ms = parseMs(E.date);
      if (ms != null) {
        if (env.envMs != null) {
          const dReal = now - env.envPerf, dEnv = ms - env.envMs;
          if (dReal > 30 && dEnv >= 0) env.rate = clamp(lerp(env.rate, dEnv / dReal, 0.5), 0, 5000);
          else if (dEnv < 0 || dEnv > 3.6e6) env.rate = 1;
        }
        env.envMs = ms;
        env.envPerf = now;
        env.clockMs = ms;
      }
      const sun = obj(E.sun), moon = obj(E.moon);
      env.sunEl = num(sun.elevation, env.sunEl);
      env.sunAz = num(sun.azimuth, env.sunAz);
      env.moonEl = num(moon.elevation, env.moonEl);
      env.moonAz = num(moon.azimuth, env.moonAz);
      env.moonPhase = num(moon.phase, env.moonPhase);
      env.daylight = clamp(num(E.daylight, smoothstep(-0.1, 0.12, env.sunEl)), 0, 1);
      if (typeof E.weather === 'string' && WEATHER[E.weather]) env.weather = E.weather;
      env.intensity = clamp(num(E.intensity, env.intensity), 0, 1);
      const w = obj(E.wind);
      env.windSpeed = clamp(num(w.speed, env.windSpeed), 0, 40);
      env.windDir = num(w.dir, env.windDir);
      env.temp = num(E.temperature, env.temp);
      if (typeof E.season === 'string' && SEASON_COLORS[E.season]) env.season = E.season;
      if (!env.inited) {
        env.inited = true;
        const t = weatherTarget();
        for (const k of WEATHER_KEYS) env.cur[k] = t[k];
        env.cur.daylight = env.daylight;
        env.snowCover = t.snow > 0.05 ? clamp(0.5 + 0.4 * env.intensity, 0, 0.92) : 0;
        if (num(E.snowCover) != null) env.snowCover = clamp(E.snowCover, 0, 1);
        env.wet = t.rain > 0.05 ? 0.9 : 0;
        const wv = windVec();
        env.cur.windX = wv.x;
        env.cur.windZ = wv.z;
        const nv = (WEATHER[env.weather] || WEATHER.clear).puffs;
        clouds.list.forEach((c, i) => { c.vis = i < nv ? 1 : 0; });
      } else if (num(E.snowCover) != null) {
        env.snowCover = clamp(E.snowCover, 0, 1);
      }
      if (env.season) applySeasonColors(env.season, firstEnv);
    } catch (err) {
      report('setEnvironment', err);
    }
  }
  function weatherTarget() {
    const base = WEATHER[env.weather] || WEATHER.clear;
    const k = 0.55 + 0.9 * env.intensity;
    return {
      cloud: clamp(base.cloud * (base.rain || base.snow ? 1 : 0.8 + 0.4 * env.intensity), 0, 1),
      rain: clamp(base.rain * k, 0, 1), snow: clamp(base.snow * k, 0, 1), fog: clamp(base.fog * (base.fog >= 1 ? 0.55 + 0.45 * env.intensity : k), 0, 1),
      storm: base.storm, cov: base.cov, str: base.str,
    };
  }
  function windVec() {
    const a = env.windDir * DEG; // 来向，0 = 北风
    const sp = env.windSpeed;
    return { x: -Math.sin(a) * sp, z: Math.cos(a) * sp };
  }
  function clockNow() {
    if (env.envMs == null) return Date.now();
    return env.envMs + (nowMs() - env.envPerf) * env.rate;
  }

  /* ================================================================
   * 12. 数据对账
   * ================================================================ */
  const S = {
    has: false, alive: null, stale: false, demo: false, tick: 30, rules: [], ruleByName: new Map(), tasks: [], taskById: new Map(), events: new Map(),
    schedules: [], recvPerf: 0, recvMs: Date.now(), firstTasks: true, remoteChecked: null,
  };
  const recentSpawn = new Map(); // 规则名 → 最近一次凭空生成任务箱子的时刻（和事件包去重）
  let lastExternalTick = -1e9, lastAutoTick = 0, lastPollFx = -1e9;

  function normalizeRules(raw) {
    const out = [];
    const seen = new Set();
    for (const r0 of arr(raw)) {
      const r = obj(r0);
      const name = str(r.name).trim() || '未命名规则';
      let nm = name, k = 2;
      while (seen.has(nm)) nm = `${name} (${k++})`;
      seen.add(nm);
      const building = BTYPE[r.building] ? r.building : inferBuilding(r);
      const approval = str(r.approval, 'auto');
      const ask = !['auto', '', 'none', 'never', 'null', 'off'].includes(approval.toLowerCase());
      out.push({ name: nm, rawName: name, id: 'rule:' + nm, building, approval, ask, stats: obj(r.stats), timeoutMin: num(r.timeout_min), schedule: isObj(r.schedule) ? r.schedule : null });
    }
    return out;
  }

  function setData(state) {
    if (disposed) return;
    try {
      applyState(obj(state));
    } catch (err) {
      report('setData', err);
    }
  }

  function applyState(st) {
    const first = !S.has;
    S.has = true;
    S.recvPerf = nowMs();
    S.recvMs = Date.now();
    const hub = obj(st.hub);
    S.alive = hub.alive === true ? true : hub.alive === false ? false : null;
    S.tick = clamp(num(hub.tick_seconds, 30), 5, 600);
    S.stale = st.stale === true;
    S.demo = st.demo === true;
    if (demoEl) demoEl.classList.toggle('tw-hidden', !S.demo);
    // 规则
    const rules = normalizeRules(st.rules);
    S.rules = rules;
    S.ruleByName = new Map();
    for (const r of rules) {
      if (!S.ruleByName.has(r.rawName)) S.ruleByName.set(r.rawName, r);
      S.ruleByName.set(r.name, r);
    }
    const fk = rules.slice(0, MAX_FACTORIES).map((r) => `${r.name}|${r.building}|${r.ask ? 1 : 0}`).join('\n');
    if (fk !== factoryKey) {
      factoryKey = fk;
      buildFactories(rules);
      for (const t of cargo.tasks.values()) t.legs = [];
    }
    // 事件
    S.events = new Map();
    for (const e0 of arr(st.events)) {
      const e = obj(e0);
      if (e.id != null) S.events.set(String(e.id), e);
    }
    // 任务
    S.tasks = [];
    S.taskById = new Map();
    for (const t0 of arr(st.tasks)) {
      const t = obj(t0);
      if (t.id == null) continue;
      const id = String(t.id);
      if (S.taskById.has(id)) continue;
      const task = {
        id, rawId: t.id, rule: str(t.rule), status: STATUS_TEXT[t.status] ? t.status : 'other', elapsed: num(t.elapsed_s), timeoutMin: num(t.timeout_min),
        eventId: t.event_id != null ? String(t.event_id) : null, created: parseMs(t.created_at), demo: t.demo === true,
        resolved: (t.status === 'failed' || t.status === 'unknown') && !!t.resolved_at,
      };
      S.tasks.push(task);
      S.taskById.set(id, task);
    }
    S.tasks.sort((a, b) => (Number(a.rawId) || 0) - (Number(b.rawId) || 0) || (a.id < b.id ? -1 : 1));
    applyTasks(first);
    applyRouter(first);
    applyClock(st);
    applyRegistries(st);
    applyGate();
    applyMayor(st);
    applyFactories();
    applyReports();
    applyPost(st);
    applyMeter(st);
    applyPlanning(st);
    applyVault(st);
    applyRemote(st, first);
    // 群岛：只看 state.portfolio；没有或 enabled 不是 true 时什么都不加载
    try {
      W.portfolio = st.portfolio;
      W.state = st;
      worldFeed();
    } catch (err) {
      report('world.feed', err);
    }
  }

  /* ---------- 12.1 任务箱子的家 ---------- */
  const REP_SLOTS = (() => {
    const out = [];
    for (let lv = 0; lv < 4; lv++) for (let r = 0; r < 7; r++) for (let c = 0; c < 4; c++) out.push(new THREE.Vector3(REP_YARD_X0 + 0.55 + c * 0.92, 0.12 + lv * 0.8, REP_Z - 2.9 + r * 0.95));
    out.sort((a, b) => a.y - b.y || a.x - b.x || a.z - b.z);
    return out;
  })();
  const PILE_SLOTS = (() => {
    const out = [];
    const rp = makeRng(808);
    for (let lv = 0; lv < 4; lv++) for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) out.push(new THREE.Vector3(CHUTE.binX - 0.95 + c * 0.95 + (rp() - 0.5) * 0.2, 0.24 + lv * 0.72, CHUTE.binZ - 0.95 + r * 0.95 + (rp() - 0.5) * 0.2));
    return out;
  })();
  function factoryOf(ruleName) {
    if (!ruleName) return null;
    return factoryByName.get(ruleName) || null;
  }
  function computeHomes() {
    const homes = new Map();
    const gateQ = [], doneL = [], skipL = [], holdL = [];
    const facQ = new Map(), facRun = new Map();
    for (const t of S.tasks) {
      const f = factoryOf(t.rule);
      if (t.status === 'pending_approval') gateQ.push(t);
      else if (t.status === 'queued') { if (f) { if (!facQ.has(f)) facQ.set(f, []); facQ.get(f).push(t); } else holdL.push(t); }
      else if (t.status === 'running') { if (f) { if (!facRun.has(f)) facRun.set(f, []); facRun.get(f).push(t); } else holdL.push(t); }
      else if (t.status === 'done' || t.status === 'failed' || t.status === 'unknown') doneL.push(t);
      else if (t.status === 'skipped' || t.status === 'rejected') skipL.push(t);
      else holdL.push(t);
    }
    gateQ.forEach((t, i) => {
      const s = GATE_S - i * 1.3;
      const p = s > 0.3 ? GATE_PATH.at(s) : GATE_PATH.at(0.3).add(_v.set(0, 1.0 * (i - Math.floor(GATE_S / 1.3)), 0));
      homes.set(t.id, { pos: p, yaw: Math.PI / 2, scale: 1, kind: 'gate', s, hidden: i >= 10 });
    });
    for (const [f, list] of facQ) {
      list.forEach((t, i) => {
        const s = f.inPath.length - 1.4 * f.sc - i * 1.25;
        homes.set(t.id, { pos: f.inPath.at(Math.max(0.2, s)), yaw: Math.PI / 2, scale: Math.max(0.6, f.sc), kind: 'queue', s, f, hidden: i >= 8 });
      });
    }
    for (const [f, list] of facRun) {
      list.forEach((t, i) => {
        const p = f.dock.clone();
        p.z += (i - (list.length - 1) / 2) * 1.0 * f.sc;
        if (i > 2) p.y += 1.0 * f.sc;
        homes.set(t.id, { pos: p, yaw: 0, scale: Math.max(0.6, f.sc) * 0.95, kind: 'run', f });
      });
    }
    const showDone = doneL.slice(-REP_SLOTS.length);
    doneL.forEach((t) => homes.set(t.id, { pos: REP_SLOTS[REP_SLOTS.length - 1].clone(), yaw: 0, scale: 0.78, kind: 'stack', hidden: true }));
    showDone.forEach((t, i) => homes.set(t.id, { pos: REP_SLOTS[i].clone(), yaw: 0, scale: 0.78, kind: 'stack' }));
    const showSkip = skipL.slice(-PILE_SLOTS.length);
    skipL.forEach((t) => homes.set(t.id, { pos: PILE_SLOTS[PILE_SLOTS.length - 1].clone(), yaw: 0, scale: 0.72, kind: 'pile', hidden: true }));
    showSkip.forEach((t, i) => homes.set(t.id, { pos: PILE_SLOTS[i].clone(), yaw: ((Number(t.rawId) || i) * 0.73) % 1.2 - 0.6, scale: 0.72, kind: 'pile' }));
    holdL.forEach((t, i) => homes.set(t.id, { pos: HOLD.clone().add(_v.set((i % 4) * 1.05, Math.floor(i / 16) * 1.0, Math.floor(i / 4) % 4 * 1.05)), yaw: 0, scale: 0.85, kind: 'hold', hidden: i >= 32 }));
    return { homes, doneCount: doneL.length, skipCount: skipL.length };
  }
  function srcPathForTask(t) {
    const ev = t.eventId != null ? S.events.get(t.eventId) : null;
    const src = ev ? str(ev.source) : '';
    return SRC_PATHS[src] || null;
  }
  /** 从当前位置到新家的路线 */
  function routeLegs(rec, t, home, fromStatus) {
    const f = factoryOf(t.rule);
    const legs = [];
    const to = t.status;
    const fromGate = fromStatus === 'pending_approval';
    const fromRun = fromStatus === 'running';
    if (to === 'pending_approval') {
      if (fromStatus == null) {
        const sp = srcPathForTask(t);
        if (sp) legs.push(legPath(sp));
        legs.push(legPath(GATE_PATH, 0, clamp(home.s, 0.3, GATE_PATH.length)));
      } else legs.push(legHop(home.pos, 2, 1.0));
      return legs;
    }
    if ((to === 'running' || to === 'queued') && f) {
      const endS = to === 'running' ? f.inPath.length : clamp(home.s, 0.2, f.inPath.length);
      if (fromStatus == null) {
        const sp = srcPathForTask(t);
        if (sp) legs.push(legPath(sp));
        legs.push(legPath(f.inPath, 0, endS));
      } else if (fromGate || fromStatus === 'queued') {
        const s0 = f.inPath.nearest(rec.pos);
        if (s0 < endS) legs.push(legPath(f.inPath, s0, endS));
        else legs.push(legHop(home.pos, 1.2, 0.8));
      } else legs.push(legHop(home.pos, 2.5, 1.2));
      if (to === 'running' && legs.length) legs.push(legHop(home.pos, 0.3, 0.35));
      return legs;
    }
    if ((to === 'done' || to === 'failed' || to === 'unknown') && f) {
      if (fromStatus == null) {
        const sp = srcPathForTask(t);
        if (sp) legs.push(legPath(sp));
        legs.push(legPath(f.inPath));
      } else if (!fromRun) {
        const s0 = f.inPath.nearest(rec.pos);
        legs.push(legPath(f.inPath, s0, f.inPath.length));
      }
      legs.push(legPath(f.donePath));
      legs.push(legHop(home.pos, 1.6, 0.9));
      return legs;
    }
    if ((to === 'skipped' || to === 'rejected') && f && !fromGate) {
      if (fromStatus == null) {
        const sp = srcPathForTask(t);
        if (sp) legs.push(legPath(sp));
        legs.push(legPath(f.inPath));
      } else if (!fromRun) {
        const s0 = f.inPath.nearest(rec.pos);
        legs.push(legPath(f.inPath, s0, f.inPath.length));
      }
      legs.push(legPath(f.skipPath));
      legs.push(legPath(B.chute.slide, 0, null, 7));
      legs.push(legHop(home.pos, 0.6, 0.5));
      return legs;
    }
    if (to === 'skipped' || to === 'rejected') {
      // 从闸口直接被拒：弹到滑道顶上再滑下去
      legs.push(legHop(new THREE.Vector3(CHUTE.topX + 0.9, HY + 0.4, CHUTE.topZ + 0.4), 9, 2.4));
      legs.push(legPath(B.chute.slide, 0, null, 7));
      legs.push(legHop(home.pos, 0.6, 0.5));
      return legs;
    }
    legs.push(legHop(home.pos, 3, 1.4));
    return legs;
  }
  function applyTasks(first) {
    const { homes, doneCount, skipCount } = computeHomes();
    S.doneCount = doneCount;
    S.skipCount = skipCount;
    const seen = new Set();
    // 不补放历史：上一份快照里一个箱子都没有、或一次冒出很多新任务（例如刚从空数据恢复），新任务直接摆到位
    const fresh = S.tasks.filter((t) => !cargo.tasks.has(t.id)).length;
    const quiet = first || S.firstTasks || cargo.tasks.size === 0 || fresh > 4;
    const TERMINAL = { done: 1, failed: 1, skipped: 1, rejected: 1, unknown: 1 };
    for (const t of S.tasks) {
      seen.add(t.id);
      const home = homes.get(t.id);
      if (!home) continue;
      let rec = cargo.tasks.get(t.id);
      if (!rec) {
        rec = { id: t.id, rawId: t.rawId, rule: t.rule, status: t.status, pos: home.pos.clone(), yaw: home.yaw, scale: home.scale, home, legs: [], glow: 0, spin: 0, fade: 1, born: nowMs() };
        cargo.tasks.set(t.id, rec);
        const oldFinished = TERMINAL[t.status] && t.created != null && Date.now() - t.created > 10 * 60000;
        if (!quiet && !oldFinished) {
          // 新任务：先看有没有在路上的事件包可以接手
          const pk = cargo.packets.find((p) => !p.claimed && p.rule && p.rule === t.rule && nowMs() - p.born < 60000);
          if (pk) {
            pk.claimed = true;
            rec.pos.copy(pk.pos);
            const f = factoryOf(t.rule);
            if (pk.legs.length && pk.legs[0].path && pk.legs[0].path === pk.srcPath) {
              const rest = routeLegs(rec, t, home, null).filter((L) => !(L.kind === 'path' && Object.values(SRC_PATHS).includes(L.path)));
              rec.legs = [pk.legs[0], ...rest];
            } else if (f && pk.legs.length && pk.legs[0].path === f.inPath && (t.status === 'running' || t.status === 'queued' || t.status === 'pending_approval')) {
              const endS = t.status === 'running' ? f.inPath.length : clamp(home.s ?? f.inPath.length, 0.2, f.inPath.length);
              rec.legs = [legPath(f.inPath, pk.legs[0].s, Math.max(pk.legs[0].s, endS))];
              if (t.status === 'running') rec.legs.push(legHop(home.pos, 0.3, 0.35));
            } else rec.legs = [legHop(home.pos, 2, 1.0)];
          } else {
            rec.pos.copy(srcPathForTask(t) ? srcPathForTask(t).at(0) : V3(ROUTER_C));
            rec.legs = routeLegs(rec, t, home, null);
            recentSpawn.set(t.rule, nowMs());
          }
          rec.onArrive = arriveFx(t.status);
        }
      } else if (rec.status !== t.status) {
        const from = rec.status;
        rec.status = t.status;
        rec.legs = routeLegs(rec, t, home, from);
        rec.onArrive = arriveFx(t.status);
        if (t.status === 'running') {
          const f = factoryOf(t.rule);
          if (f) ring(new THREE.Vector3(f.x, 0.3, f.z), 0xffffff, { r1: 4.2, dur: 1.2 });
        }
        if (from === 'pending_approval' && (t.status === 'running' || t.status === 'queued')) openGate();
      }
      rec.status = t.status;
      rec.resolved = t.resolved;
      rec.rule = t.rule;
      rec.home = home;
      rec.demo = t.demo;
    }
    for (const [id, rec] of cargo.tasks) {
      if (!seen.has(id)) {
        rec.gone = true;
      }
    }
    S.firstTasks = false;
  }
  function arriveFx(status) {
    return (o) => {
      const p = o.pos.clone().add(_v.set(0, 0.8, 0));
      if (status === 'done') { burst(p, 0x5dff8f, 16, 4); ring(o.pos.clone().setY(0.2), 0x5dff8f, { r1: 2.6, dur: 0.9 }); }
      else if (status === 'failed') { burst(p, 0xff5a4a, 18, 4); ring(o.pos.clone().setY(0.2), 0xff5a4a, { r1: 2.6, dur: 0.9 }); }
      else if (status === 'skipped' || status === 'rejected') puff(p, 0xb9bec6, 0.4, 1.6, 0.6);
      else if (status === 'unknown') { puff(p, STATUS_HEX.unknown, 0.5, 1.8, 0.8); ring(o.pos.clone().setY(0.2), STATUS_HEX.unknown, { r1: 2.6, dur: 1.2 }); }
      else if (status === 'running') burst(p, 0xffffff, 10, 2.5, 0.12);
    };
  }
  function openGate() {
    if (!B.gate) return;
    B.gate.greenUntil = nowMs() + 4500;
  }

  /* ---------- 12.2 各建筑 ---------- */
  function applyRouter(first) {
    const R = B.router;
    if (first) R.power = S.alive === false ? 0 : S.alive === null ? 0.5 : 1;
    let sub, cls = '';
    if (!S.has) sub = '等待数据…';
    else if (S.alive === true) sub = `运转中 · 每 ${Math.round(S.tick)} 秒心跳`;
    else if (S.alive === false) { sub = '停了'; cls = 'tw-bad'; }
    else { sub = '状态不明'; cls = 'tw-off'; }
    if (S.stale) sub += ' · 数据可能过时';
    setLabel(R.rec, sub, cls);
    setFloat(R.rec.alert, S.alive === false);
  }
  function scheduleInfo(sc) {
    const s = obj(sc);
    const name = str(s.name || s.rule, '定时任务');
    const at = str(s.at);
    const m = /^(\d{1,2}):(\d{2})/.exec(at);
    const wd = num(s.weekday);
    const weekly = wd != null && wd >= 1 && wd <= 7;
    let mins = m ? clamp(+m[1], 0, 23) * 60 + clamp(+m[2], 0, 59) : null;
    const next = parseMs(s.next_run);
    if (mins == null && next != null) { const d = new Date(next); mins = d.getHours() * 60 + d.getMinutes(); }
    if (mins == null) mins = 0;
    return { name, at, mins, weekday: weekly ? wd : null, next, secs: num(s.seconds_to_next), rule: str(s.rule), type: str(s.event_type) };
  }
  const RING_COLS = [0xffcf5a, 0x6fd3ff, 0xff8fb1, 0x9dff8a, 0xc6a0ff, 0xffa86b];
  function applyClock(st) {
    const C = B.clock;
    const list = arr(st.schedules).map(scheduleInfo).slice(0, 6);
    if (list.length !== C.rings.length) {
      for (const r of C.rings) {
        C.ringRoot.remove(r.mesh, r.marker, r.pointer, r.frame);
        r.mesh.geometry.dispose();
        r.mat.dispose();
        disposables.delete(r.mesh.geometry);
        disposables.delete(r.mat);
      }
      C.rings = list.map((sc, i) => {
        const y = 4.0 + i * 1.45;
        const mesh0 = arcRing(C.ringRoot, 0, y, 0, 3.0, 4.0, RING_COLS[i % RING_COLS.length], 0x8fa0c0, sc.weekday ? 7 : 24);
        mesh0.material.uniforms.uAlpha.value = 1;
        mesh0.material.uniforms.uBaseA.value = 0.16;
        const frame = new THREE.Mesh(G.torus(4.05, 0.06, 4, 64), M.metalDark);
        frame.rotation.x = Math.PI / 2;
        frame.position.y = y;
        C.ringRoot.add(frame);
        const marker = new THREE.Mesh(G.oct(), basicMat(RING_COLS[i % RING_COLS.length], {}));
        marker.scale.set(0.34, 0.52, 0.34);
        const pointer = new THREE.Mesh(G.ico(1), basicMat(0xffffff, {}));
        pointer.scale.setScalar(0.22);
        C.ringRoot.add(marker, pointer);
        return { mesh: mesh0, mat: mesh0.material, marker, pointer, frame, y, sc, flash: 0, lastFrac: null };
      });
    } else C.rings.forEach((r, i) => { r.sc = list[i]; });
    C.schedules = list;
    C.recvMs = Date.now();
    updateClockLabel();
  }
  function updateClockLabel() {
    const C = B.clock;
    if (!C.schedules.length) { setLabel(C.rec, S.has ? '没有定时任务' : ''); return; }
    const el = (Date.now() - (C.recvMs || Date.now())) / 1000;
    const items = C.schedules.map((sc) => {
      // 以 next_run 对真实时钟为准（快照里的 seconds_to_next 会过时）；过了就按周期往后推
      let left = null;
      if (sc.next != null) {
        const per = sc.weekday != null ? 7 * 86400 : 86400;
        left = (sc.next - Date.now()) / 1000;
        if (left < -60) left += Math.ceil(-left / per) * per;
      } else if (sc.secs != null) left = sc.secs - el;
      if (left != null && left < 0) left = 0;
      return { sc, left };
    });
    // 前三条定时任务直接列在钟楼标签上（最近的在最上面），再多的放到放大后的细节里
    const order = items.slice().sort((a, b) => (a.left ?? Infinity) - (b.left ?? Infinity));
    const line = (x) => `${shortText(x.sc.name, 10)} · ${x.left == null ? '—' : x.left <= 0 ? '到点了' : `${fmtDur(x.left)}后`}`;
    setLabel(C.rec, order.slice(0, 3).map(line).join('\n'), '', order.slice(3).map(line).join('\n'));
  }
  function applyRegistries(st) {
    const ws = arr(st.watches);
    for (const [id, src] of [['registry-lean', 'lean'], ['registry-protocol', 'experiment']]) {
      const R = B[id];
      const w = ws.find((x) => str(obj(x).source) === src);
      const n = w ? arr(obj(w).entries).length : 0;
      R.count = n;
      R.lamps.forEach((l, i) => { l.material.emissiveIntensity = i < n ? 1.4 : 0; });
      setLabel(R.rec, w ? `已登记 ${n} ${src === 'lean' ? '条陈述' : '份协议'}` : '没有在盯');
    }
  }
  function applyGate() {
    const G0 = B.gate;
    const pend = S.tasks.filter((t) => t.status === 'pending_approval').length;
    G0.pending = pend;
    if (pend > 0) setLabel(G0.rec, `等你批准 ${pend} 个`, 'tw-wait');
    else setLabel(G0.rec, '畅通', '');
  }
  function applyMayor(st) {
    const Mr = B.mayor;
    const dec = obj(st.decisions);
    const n = arr(dec.open).length;
    Mr.count = n;
    Mr.target = n > 0 ? 1 : 0;
    setFloat(Mr.rec.badge, n > 0, String(n));
    setLabel(Mr.rec, n > 0 ? `${n} 张待你拍板` : '没有待拍板', n > 0 ? 'tw-wait' : '');
  }
  function applyFactories() {
    const now = nowMs();
    for (const f of factories) {
      const r = f.rule;
      const mine = S.tasks.filter((t) => t.rule === r.rawName || t.rule === r.name);
      f.runList = mine.filter((t) => t.status === 'running');
      f.pending = mine.filter((t) => t.status === 'pending_approval').length;
      f.queued = mine.filter((t) => t.status === 'queued').length;
      const st = obj(r.stats);
      let last = null;
      if (st.last_task_id != null) last = S.taskById.get(String(st.last_task_id)) || null;
      if (!last && mine.length) last = mine[mine.length - 1];
      f.failedRecent = !!last && last.status === 'failed' && !last.resolved;
      f.unknownRecent = !!last && last.status === 'unknown' && !last.resolved;
      const wasRunning = f.running > 0;
      f.running = f.runList.length;
      f.recv = now;
      if (f.running > 0 && !wasRunning && !f.warmed) { f.warmed = true; warmSmoke(f.smokeWorld, 0xf2f2f2, 0.42 * f.sc + 0.12, 3.4, 1.2, 10); }
      if (f.failedRecent && !f.warmedRed) { f.warmedRed = true; warmSmoke(f.smokeWorld, 0xff5a48, 0.38 * f.sc + 0.1, 2.8, 0.9, 3); }
      const run = f.runList[0];
      if (run) {
        const lim = (run.timeoutMin ?? r.timeoutMin ?? 0) * 60;
        f.prog = { el: run.elapsed, lim: lim > 0 ? lim : 0 };
      } else f.prog = null;
      factoryLabel(f);
    }
  }
  /** 工厂标签：运行中的百分比按真实时间往前推（快照每 5 秒才来一次） */
  function factoryLabel(f) {
    const run = f.runList[0];
    let sub, cls = '';
    const tname = BTYPE[f.type];
    const elNow = f.prog && f.prog.el != null ? f.prog.el + (nowMs() - f.recv) / 1000 : null;
    if (run) {
      const lim = f.prog ? f.prog.lim : 0;
      const el = elNow;
      const pct = lim > 0 && el != null ? Math.min(999, Math.floor((el / lim) * 100)) : null;
      sub = `运行中${pct != null ? ` ${pct}%` : ''}${f.running > 1 ? ` ×${f.running}` : ''}`;
      cls = 'tw-run';
    } else {
      if (f.pending) { sub = `等批准 ${f.pending}`; cls = 'tw-wait'; }
      else if (f.queued) sub = `排队 ${f.queued}`;
      else if (f.failedRecent) { sub = '上次失败'; cls = 'tw-bad'; }
      else if (f.unknownRecent) { sub = '上次结果不确定'; cls = 'tw-unknown'; }
      else sub = '空闲';
    }
    const extras = [tname];
    if (run && elNow != null) extras.push(`已用 ${fmtDur(elNow)}${f.prog.lim ? ` / 上限 ${fmtDur(f.prog.lim)}` : ''}`);
    if (run && (f.pending || f.queued)) extras.push([f.pending ? `等批准 ${f.pending}` : '', f.queued ? `排队 ${f.queued}` : ''].filter(Boolean).join(' · '));
    setLabel(f.rec, sub, cls, extras.join('\n'));
  }
  function applyReports() {
    let done = 0, failed = 0, skipped = 0, rejected = 0, fromStats = false;
    for (const r of S.rules) {
      const st = obj(r.stats);
      if (num(st.done) != null || num(st.failed) != null) fromStats = true;
      done += num(st.done, 0);
      failed += num(st.failed, 0);
      skipped += num(st.skipped, 0);
      rejected += num(st.rejected, 0);
    }
    const lt = { done: 0, failed: 0, skipped: 0, rejected: 0, unknown: 0 };
    for (const t of S.tasks) if (lt[t.status] != null) lt[t.status]++;
    // 结果不确定的箱子也进仓库，但不补填充箱子：只数快照里看得到的和规则统计里记的
    const unknown = Math.max(lt.unknown, S.rules.reduce((n, r) => n + num(obj(r.stats).unknown, 0), 0));
    if (!fromStats) { done = lt.done; failed = lt.failed; skipped = lt.skipped; rejected = lt.rejected; }
    done = Math.max(done, lt.done);
    failed = Math.max(failed, lt.failed);
    skipped = Math.max(skipped, lt.skipped);
    rejected = Math.max(rejected, lt.rejected);
    B.reports.done = done;
    B.reports.failed = failed;
    // 历史上更早、快照里已经没有的任务：用不可点的填充箱子补齐数量
    const extraDone = Math.max(0, done - lt.done), extraFail = Math.max(0, failed - lt.failed);
    const shownTasks = Math.min(REP_SLOTS.length, lt.done + lt.failed + lt.unknown);
    const room = Math.max(0, REP_SLOTS.length - shownTasks);
    const fill = [];
    const nExtra = Math.min(room, extraDone + extraFail);
    for (let i = 0; i < nExtra; i++) fill.push(i < Math.round((nExtra * extraFail) / Math.max(1, extraDone + extraFail)) ? 'failed' : 'done');
    cargo.fillers = fill.map((s, i) => ({ status: s, pos: REP_SLOTS[shownTasks + i].clone(), scale: 0.78 }));
    // 让填充箱子垫在底下：把任务箱子挪到填充箱子之后的槽位
    if (fill.length) {
      const stackRecs = [...cargo.tasks.values()].filter((r) => r.home && r.home.kind === 'stack' && !r.home.hidden);
      stackRecs.sort((a, b) => (Number(a.rawId) || 0) - (Number(b.rawId) || 0));
      cargo.fillers.forEach((fl, i) => { fl.pos.copy(REP_SLOTS[i]); });
      stackRecs.forEach((r, i) => { const k = fill.length + i; if (k < REP_SLOTS.length) r.home.pos.copy(REP_SLOTS[k]); });
    }
    setLabel(B.reports.rec, `完成 ${done} · 失败 ${failed}${unknown ? ` · 结果不确定 ${unknown}` : ''}`, '');
    const skipTxt = rejected ? `跳过 ${skipped} · 拒绝 ${rejected}` : `跳过 ${skipped}`;
    setLabel(B.chute.rec, skipTxt, '');
  }
  function applyPost(st) {
    const inbox = arr(st.inbox);
    const P = B.post;
    P.count = inbox.length;
    const latest = inbox.length ? obj(inbox[0]) : null;
    P.latest = latest ? str(latest.title) : '';
    setLabel(P.rec, inbox.length ? `通知 ${inbox.length} 封` : '暂无通知');
    setLabel(B.radio.rec, latest ? `最近推送 ${fmtWhenShort(parseMs(latest.time))}` : '飞书推送');
  }
  function applyMeter(st) {
    const c = obj(st.costs);
    const day = num(obj(c.day).usd);
    const lim = num(obj(c.alerts).daily_usd);
    const frac = day != null && lim ? day / lim : 0;
    B.meter.target = lerp(-2.1, 2.1, clamp(frac, 0, 1.08));
    const over = lim && day != null && day >= lim;
    setLabel(B.meter.rec, `24 小时 ${fmtUsd(day ?? 0)}${lim ? ` / ${fmtUsd(lim)}` : ''}`, over ? 'tw-bad' : frac > 0.8 ? 'tw-wait' : '');
  }
  function applyPlanning(st) {
    const briefs = arr(obj(st.research).briefs);
    const P = B.planning;
    P.lamps.forEach((l, i) => {
      const b = briefs[i];
      if (!b) { l.material = P.lampOn.off; return; }
      const s = str(obj(b).status);
      l.material = /批准|通过|approved/i.test(s) ? P.lampOn.green : /否决|放弃|搁置|拒绝/.test(s) ? P.lampOn.gray : P.lampOn.yellow;
    });
    const ok = briefs.filter((b) => /批准|通过|approved/i.test(str(obj(b).status))).length;
    setLabel(P.rec, briefs.length ? `简报 ${briefs.length} 份 · 已批准 ${ok}` : '还没有简报');
  }
  function applyVault(st) {
    const exps = arr(st.experiments).map(obj);
    const V = B.vault;
    if (!exps.length) { V.target = 0; setLabel(V.rec, '还没有实验'); drawLed(V.led, '— / —'); return; }
    const active = exps.filter((e) => e.approved === true && !(obj(e.audit).passed === true));
    const pick = active.length ? active : exps;
    let fin = 0, exp = 0;
    const lines = [];
    for (const e of pick.slice(0, 2)) {
      const f = obj(obj(e.ledger).final);
      const n = num(f.success, 0) + num(f.failed, 0) + num(f.interrupted, 0);
      const x = num(e.expected_final_runs, 0);
      fin += n;
      exp += x;
      lines.push(`${shortText(str(e.id, '实验'), 14)} ${n}/${x || '—'}`);
    }
    V.target = exp > 0 ? clamp(fin / exp, 0, 1) : 0;
    drawLed(V.led, `${fin} / ${exp || '—'}`);
    if (V.lastFinal != null && fin > V.lastFinal) V.spin = 2.5;
    V.lastFinal = fin;
    // 本地账本要等实验结束才从远程服务器拷回来；远程账本里已经有的正式运行记录单独写一行，免得看着像没动
    const rm = obj(st.remote);
    const far = rm.enabled !== false && rm.ok === true ? num(rm.ledger_final_lines) : null;
    const farLine = far != null && far > fin ? `\n远程已记录 ${far} 次` : '';
    setLabel(V.rec, `正式运行 ${fin} / ${exp || '—'}${farLine}`, '', lines.length > 1 ? lines.join('\n') : lines.length === 1 ? lines[0] : '');
  }
  function applyRemote(st, first) {
    const r = obj(st.remote);
    const I = B.island;
    const enabled = r.enabled !== false && Object.keys(r).length > 0;
    I.enabled = enabled;
    const ok = r.ok === true;
    const gpu = obj(r.gpu);
    const total = num(gpu.total_mib), used = num(gpu.used_mib), util = num(gpu.util);
    I.utilTarget = enabled && ok && util != null ? clamp(util / 100, 0, 1) : 0;
    I.lampTarget = enabled && ok ? 1 : 0;
    const mem = { neighbor: 0, town: 0, other: 0 };
    for (const p of arr(r.processes)) {
      const P = obj(p);
      const o = P.owner === 'neighbor' || P.owner === 'town' ? P.owner : 'other';
      mem[o] += num(P.used_mib, 0);
    }
    if (total && used != null) {
      const known = mem.neighbor + mem.town + mem.other;
      if (used > known) mem.other += used - known;
      I.memTarget = { neighbor: mem.neighbor / total, town: mem.town / total, other: mem.other / total };
      const s = I.memTarget.neighbor + I.memTarget.town + I.memTarget.other;
      if (s > 1) for (const k of ['neighbor', 'town', 'other']) I.memTarget[k] /= s;
      I.memTarget.free = Math.max(0, 1 - (I.memTarget.neighbor + I.memTarget.town + I.memTarget.other));
    } else I.memTarget = { neighbor: 0, town: 0, other: 0, free: enabled ? 1 : 0 };
    let sub, cls = '', extra = '';
    if (!enabled) { sub = '远程未启用'; cls = 'tw-off'; }
    else if (!ok) { sub = '连不上' + (r.error ? ' · ' + shortText(str(r.error), 16) : ''); cls = 'tw-bad'; }
    else {
      const gb = (v) => (v / 1024).toFixed(1);
      sub = `GPU ${util ?? '—'}%` + (total && used != null ? ` · 显存 ${gb(used)}/${gb(total)} GB` : '');
      // 显存归属（同机任务、我们的实验）直接写在标签上；“其他”放到放大后的细节里
      const owners = [];
      if (mem.neighbor) owners.push(`同机任务 ${gb(mem.neighbor)} GB`);
      if (mem.town) owners.push(`我们的实验 ${gb(mem.town)} GB`);
      if (owners.length) sub += `\n${owners.join(' · ')}`;
      if (mem.other) extra = `其他 ${gb(mem.other)} GB`;
    }
    setLabel(I.rec, sub, cls, extra);
    const checked = str(r.checked_at) || null;
    if (!first && checked && checked !== S.remoteChecked && nowMs() - lastPollFx > 8000) remotePollFx(ok);
    S.remoteChecked = checked;
  }

  /* ================================================================
   * 13. 一次性特效 emit
   * ================================================================ */
  function emit(kind, payload) {
    if (disposed) return undefined;
    try {
      const p = obj(payload);
      switch (kind) {
        case 'event': return emitEvent(p);
        case 'task-status': return emitTaskStatus(p);
        case 'decision-opened': return decisionFx(true, p);
        case 'decision-answered': return decisionFx(false, p);
        case 'notification': return notificationFx();
        case 'hub-tick': lastExternalTick = nowMs(); return heartbeat();
        case 'remote-poll': if (nowMs() - lastPollFx > 4000) remotePollFx(p.ok !== false); return undefined;
        case 'lightning': return strike(num(p.strength, 1));
        // HUD 报来的驾驶引擎状态：这一刻有几个项目在跑一轮（真实数据，决定几艘飞艇离港）
        case 'engine': fleet.engine = clamp(Math.round(num(p.running, 0)), 0, 3); return undefined;
        default: return W.api ? W.api.emit(kind, p) : undefined; // 群岛的一次性特效（§2.5）
      }
    } catch (err) {
      report(`emit ${kind}`, err);
      return undefined;
    }
  }
  function emitEvent(p) {
    const source = str(p.source);
    const rule = str(p.ruleName || p.rule);
    if (source === 'schedule') {
      const C = B.clock;
      const r = C.rings.find((x) => (p.type && x.sc.type === p.type) || (rule && x.sc.rule === rule)) || C.rings[0];
      if (r) r.flash = 1;
      ring(new THREE.Vector3(SITE['clock-tower'].x, 4.2, 0), 0xffcf5a, { r1: 7, dur: 1.4 });
    } else if (source === 'lean' || source === 'experiment') {
      const R = B[source === 'lean' ? 'registry-lean' : 'registry-protocol'];
      R.pulse = 1;
      ring(new THREE.Vector3(R.rec.x + 3, HY + 3, R.rec.z), source === 'lean' ? 0xb9a6ff : 0x7ff0d8, { r1: 6, dur: 1.5 });
    }
    // 刚生成过任务箱子、或钟楼刚为它发过包的规则，不再重复发包
    if (rule && nowMs() - (recentSpawn.get(rule) || -1e9) < 9000) return;
    if (rule && cargo.packets.some((pk) => pk.local && pk.rule === rule && nowMs() - pk.born < 120000)) return;
    launchPacket(source, rule, false);
  }
  function launchPacket(source, rule, local) {
    if (cargo.packets.length >= 40) return;
    const sp = SRC_PATHS[source] || null;
    const f = factoryOf(rule);
    const legs = [];
    if (sp) legs.push(legPath(sp));
    if (f) {
      legs.push(f.rule.ask ? legPath(f.inPath, 0, f.gateS ?? f.inPath.length) : legPath(f.inPath));
    } else legs.push(legHop(V3(ROUTER_C).add(_v.set(0, 3, 0)), 1, 0.6));
    const start = sp ? sp.at(0) : V3(ROUTER_C);
    const pk = { pos: start, yaw: 0, legs, rule, born: nowMs(), srcPath: sp, claimed: false, fade: 1, local };
    pk.onArrive = () => { pk.dying = true; };
    cargo.packets.push(pk);
  }
  function emitTaskStatus(p) {
    const id = p.taskId != null ? String(p.taskId) : null;
    if (!id) return;
    const to = str(p.to);
    const rec = cargo.tasks.get(id);
    const f = factoryOf(str(p.rule) || (rec && rec.rule));
    if (to === 'failed' && f) for (let i = 0; i < 8; i++) puff(f.smokeWorld, 0xff5040, 0.7, 2.6, 1.4);
    if (to === 'running' && f) ring(new THREE.Vector3(f.x, 0.3, f.z), 0xffffff, { r1: 4.4, dur: 1.2 });
    if (to === 'rejected') { const g = B.gate; if (g) g.redFlash = nowMs() + 1500; }
  }
  function decisionFx(opened, p) {
    const tube = B.tubePath;
    if (tube) {
      const legs = opened ? [legPath(tube, 0, tube.length, 7)] : [legPath(tube, tube.length, 0, 7)];
      const cap = { pos: tube.at(opened ? 0 : tube.length), yaw: 0, legs, capsule: true, born: nowMs(), fade: 1 };
      cap.onArrive = () => {
        cap.dying = true;
        if (opened) {
          B.mayor.bounce = 1;
          burst(new THREE.Vector3(SITE.mayor.x - 3.6, 2.2, SITE.mayor.z - 2.7), 0xffd36b, 14, 3);
        } else {
          const ans = str(p.answer);
          if (/拒|否|reject|no/i.test(ans)) B.gate.redFlash = nowMs() + 1800;
          else openGate();
        }
      };
      cargo.extras.push(cap);
    }
    if (opened) B.mayor.target = 1;
  }
  function notificationFx() {
    const R = B.radio;
    for (let i = 0; i < 3; i++) ring(R.top, 0x9fe8ff, { r0: 0.3, r1: 7, dur: 1.6, delay: i * 0.45 });
    R.blinkFast = nowMs() + 3000;
    const mp = B.mailPath;
    if (mp && cargo.extras.length < 30) {
      const letter = { pos: mp.at(0), yaw: 0, legs: [legPath(mp, 0, mp.length, 11)], letter: true, born: nowMs(), fade: 1 };
      letter.onArrive = () => {
        letter.dying = true;
        departTruck();
      };
      cargo.extras.push(letter);
    } else departTruck();
  }
  function departTruck() {
    const P = B.post;
    if (P.s < 0) { P.s = 0; P.count2 = (P.count2 || 0) + 1; }
  }
  function heartbeat() {
    const R = B.router;
    R.pulse = 1;
    ring(new THREE.Vector3(0, 0.25, 0), 0x7ff6ff, { r0: 3.6, r1: 9, dur: 1.6, alpha: 0.8 });
    for (const f of factories) flyDots(f.inPath, DOT_HEART, { speed: 11, size: 1.7, count: 3, gap: 0.55 });
    flyDots(GATE_PATH, DOT_HEART, { speed: 11, size: 1.7, count: 3, gap: 0.55 });
  }
  function remotePollFx(ok) {
    lastPollFx = nowMs();
    const I = B.island;
    I.pingT = 1;
    ring(new THREE.Vector3(SITE['remote-island'].x, 0.4, SITE['remote-island'].z), ok ? 0xc6a0ff : 0xff6a6a, { r0: 2, r1: 9, dur: 1.8 });
    for (const f of factories) if (f.cable) flyDots(f.cable, ok ? DOT_POLL : new THREE.Color(0xff7a7a), { speed: 12, size: 1.5, count: 4, gap: 0.7, reverse: true });
  }
  function strike(strength = 1) {
    env.flash = clamp(0.75 * strength, 0.2, 1);
    env.flash2 = nowMs() + 110 + Math.random() * 90;
    // 远处的闪电线
    const a = Math.random() * TAU;
    const cx = 10 + Math.sin(a) * (58 + Math.random() * 14), cz = Math.cos(a) * (40 + Math.random() * 10);
    const pts = [];
    let x = cx, z = cz;
    for (let i = 0; i <= 12; i++) {
      const y = 44 - i * 3.9;
      pts.push(new THREE.Vector3(x, y, z));
      x += (Math.random() - 0.5) * 3.2;
      z += (Math.random() - 0.5) * 3.2;
    }
    const parts = [];
    const addSeg = (p0, p1, w) => {
      const mid = p0.clone().add(p1).multiplyScalar(0.5);
      const dir = p1.clone().sub(p0);
      const len = dir.length();
      _q.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir.normalize());
      _m.compose(mid, _q, _s.set(w, len + 0.1, w));
      const g = G.boxC().clone();
      g.applyMatrix4(_m);
      parts.push(g);
    };
    for (let i = 0; i < pts.length - 1; i++) addSeg(pts[i], pts[i + 1], 0.36);
    let bx = pts[4].x, bz = pts[4].z;
    let prev = pts[4];
    for (let i = 0; i < 4; i++) {
      bx += 1.6 + Math.random() * 1.4;
      bz += (Math.random() - 0.5) * 2;
      const np = new THREE.Vector3(bx, prev.y - 3.4, bz);
      addSeg(prev, np, 0.2);
      prev = np;
    }
    const g = mergeGeometries(parts, false);
    parts.forEach((p) => p.dispose());
    if (bolt.o.geometry) bolt.o.geometry.dispose();
    bolt.o.geometry = g;
    bolt.t = 0;
    bolt.life = 0.62;
    bolt.o.visible = true;
  }

  /* ================================================================
   * 14. 每帧更新
   * ================================================================ */
  let time = 0;
  let frameCount = 0;
  let lastFrame = nowMs();
  let rafId = 0, timerId = 0;
  let disposed = false;
  let labelHover = null;
  let hoverTarget = null, selected = null;
  let pointerDirty = false;
  const pointer = { x: 0, y: 0, inside: false, downX: 0, downY: 0, downT: 0, down: false };
  let flyTo = null;
  let lastLabelMode = '';

  function updateEnvironment(dt) {
    const c = env.cur;
    const t = weatherTarget();
    for (const k of WEATHER_KEYS) c[k] = approach(c[k], t[k], dt, 3.5);
    c.daylight = approach(c.daylight, env.daylight, dt, 0.8);
    const wv = windVec();
    c.windX = approach(c.windX, wv.x, dt, 3);
    c.windZ = approach(c.windZ, wv.z, dt, 3);
    // 积雪：下雪时每分钟增加，停了慢慢化
    const snowing = c.snow > 0.04;
    if (snowing) env.snowCover = clamp(env.snowCover + (dt / 60) * (0.12 + 0.3 * c.snow), 0, 1);
    else env.snowCover = clamp(env.snowCover - (dt / 60) * (0.05 + (env.temp != null && env.temp > 4 ? 0.12 : 0)), 0, 1);
    const raining = c.rain > 0.04;
    env.wet = clamp(env.wet + (raining ? dt / 25 : -dt / 300), 0, 1);
    U.snow.value = env.snowCover;
    U.wet.value = env.wet;
    U.cov.value = c.cov;
    U.str.value = c.str;
    const wl = Math.hypot(c.windX, c.windZ);
    env.cloudDrift += dt * (0.4 + wl * 0.25);
    U.cloudOff.value.set(-c.windX * 0.004 * time - time * 0.01, -c.windZ * 0.004 * time);
    U.wind.value.set(wl > 0.01 ? c.windX / wl : 1, wl > 0.01 ? c.windZ / wl : 0);
    U.sway.value = 0.012 + clamp(wl, 0, 20) * 0.006;

    // 太阳/月亮方向
    const sunDir = dirFromAzEl(env.sunAz, env.sunEl, _v);
    const moonUp = env.moonEl > 0.02;
    const moonDir = moonUp ? dirFromAzEl(env.moonAz, Math.max(env.moonEl, 0.35), _v2) : dirFromAzEl(3.6, 0.75, _v2);
    const w = smoothstep(-0.1, 0.03, env.sunEl);
    sunDir.y = Math.max(sunDir.y, 0.12);
    env.keyDir.copy(moonDir).lerp(sunDir, w).normalize();
    key.position.copy(key.target.position).addScaledVector(env.keyDir, 140);
    const elDeg = env.sunEl / DEG;
    const dawn = wrapPi(env.sunAz) < 0 ? false : true; // 方位 < 180° 是早上
    const pal = skyPalette(elDeg, dawn);
    const day = c.daylight;
    const night = 1 - day;
    // 天气让天空变灰
    const grayTop = _c2.setHex(0x8a95a3).lerp(_c.setHex(0x161a24), night);
    const gk = clamp(c.cloud * 0.8 + c.fog * 0.5 + c.storm * 0.2, 0, 0.95);
    sky.m.uniforms.uTop.value.copy(pal.top).lerp(grayTop, gk);
    const grayHor = _c2.setHex(0xb7c0ca).lerp(_c.setHex(0x232836), night);
    sky.m.uniforms.uHor.value.copy(pal.hor).lerp(grayHor, clamp(gk * 0.9 + c.fog * 0.3, 0, 0.95));
    if (c.storm > 0.05) {
      sky.m.uniforms.uTop.value.lerp(_c.setHex(0x1e2230), c.storm * 0.75);
      sky.m.uniforms.uHor.value.lerp(_c.setHex(0x454c5e), c.storm * 0.6);
    }
    sky.m.uniforms.uStars.value = clamp(smoothstep(0.35, 0.95, night) * (1 - c.cloud * 1.1) * (1 - c.fog), 0, 1);
    sky.m.uniforms.uTime.value = time;
    sky.m.uniforms.uCloud.value = clamp(c.cloud * 0.9, 0, 1);
    sky.m.uniforms.uCloudCol.value.setHex(0xf4f6fa).lerp(_c.setHex(0x3b4150), clamp(night * 0.85 + c.storm * 0.65 + c.rain * 0.3, 0, 1));
    sky.m.uniforms.uDrift.value.set(-c.windX * 0.0016 * time - env.cloudDrift * 0.004, -c.windZ * 0.0016 * time);
    dirFromAzEl(env.moonAz, env.moonEl, sky.m.uniforms.uMoonDir.value);
    sky.m.uniforms.uMoonVis.value = smoothstep(-0.03, 0.08, env.moonEl) * (1 - c.cloud * 0.85) * clamp(0.25 + night, 0, 1);
    sky.m.uniforms.uPhase.value = env.moonPhase;
    dirFromAzEl(env.sunAz, env.sunEl, sky.m.uniforms.uSunDir.value);
    sky.m.uniforms.uSunVis.value = smoothstep(-0.07, 0.03, env.sunEl) * (1 - c.cloud * 0.9);
    sky.m.uniforms.uSunCol.value.copy(pal.sun);
    // 云海：亮面跟阳光（夜里跟月光）的颜色，暗面带天色；远处化进地平线的雾色
    const S = cloudSea.shared;
    const stormK = clamp(c.storm * 0.7 + c.rain * 0.35, 0, 0.85);
    S.uLit.value.setHex(0xffffff).lerp(pal.sun, 0.55 * smoothstep(24, 2, elDeg) * day).lerp(_c.setHex(0x7d8696), stormK).lerp(_c.setHex(0x7388b4), night * 0.85);
    S.uShade.value.copy(sky.m.uniforms.uTop.value).lerp(_c.setHex(0xc8d6ea), 0.62 * day).lerp(_c.setHex(0x4d5566), stormK).lerp(_c.setHex(0x1c2746), night * 0.8);
    S.uHaze.value.copy(sky.m.uniforms.uHor.value).lerp(_c.setHex(0xffffff), 0.3 * day * (1 - stormK));
    sky.m.uniforms.uSea.value.copy(S.uHaze.value);
    sky.m.uniforms.uAbyss.value.copy(sky.m.uniforms.uTop.value).lerp(_c.setHex(0x2f6fc0), 0.45 * day).multiplyScalar(1 - 0.35 * stormK);
    sky.m.uniforms.uCloudShade.value.copy(S.uShade.value).lerp(sky.m.uniforms.uCloudCol.value, 0.35);
    S.uSunDir.value.copy(env.keyDir);
    S.uOff.value.set(-c.windX * 0.0011 * time - time * 0.0035, -c.windZ * 0.0011 * time);
    S.uCoverAdd.value = c.cloud * 0.16 + c.fog * 0.1;
    S.uFlash.value = env.flash * 0.3;
    cloudSea.follow(controls.target.x, controls.target.z);
    falls.uniforms.uTime.value = time;
    falls.uniforms.uFlow.value = 1 + c.rain * 1.5;
    falls.uniforms.uLight.value = 0.3 + 0.7 * day;
    falls.uniforms.uCol.value.setHex(0xc4e8f6).lerp(pal.sun, 0.3 * smoothstep(20, 2, elDeg) * day);
    // 闪电闪光
    if (env.flash2 && nowMs() > env.flash2) { env.flash = Math.max(env.flash, 0.65); env.flash2 = 0; }
    env.flash = Math.max(0, env.flash - dt * 4.2);
    sky.m.uniforms.uFlash.value = env.flash * 0.42;
    if (c.storm > 0.5) {
      if (!env.nextStrike) env.nextStrike = nowMs() + 600 + Math.random() * 900; // 雷暴一开始很快就来第一道闪电
      else if (nowMs() > env.nextStrike) {
        strike(0.8 + Math.random() * 0.4);
        env.nextStrike = nowMs() + 6000 + Math.random() * 10000;
      }
    } else env.nextStrike = 0;
    // 灯光
    const sunI = pal.sunI * (1 - 0.62 * c.cloud) * (1 - 0.35 * c.fog) * (1 - 0.6 * c.storm);
    const moonI = (0.42 + 0.3 * (1 - Math.abs(env.moonPhase - 0.5) * 2)) * (moonUp ? 1 : 0.6) * (1 - 0.5 * c.cloud);
    key.intensity = lerp(moonI, sunI, w) + env.flash * 1.6;
    key.color.copy(pal.sun).lerp(_c.setHex(0x9db4ff), 1 - w);
    hemi.color.copy(pal.hemiSky).lerp(_c.setHex(0xaab4c4), c.cloud * 0.6);
    hemi.groundColor.copy(pal.hemiGround);
    hemi.intensity = pal.hemiI * (1 + 0.28 * c.cloud) * (1 - 0.42 * c.storm) + env.flash * 2.2;
    renderer.toneMappingExposure = 1.02 + night * 0.62; // 夜里整体提亮一档：月光下的石城要看得清轮廓
    const envK = (0.12 + 0.88 * day) * (1 - 0.5 * c.storm) * (1 - 0.3 * c.cloud);
    for (const e of envMats) e.m.envMapIntensity = e.k * envK;
    // 雾和远处的薄雾（群岛打开时，起止距离按群岛的外包框重算；D = 50 时和原来完全一样）
    _c2.setHex(0xc8ced6).lerp(_c.setHex(0x272c38), night);
    scene.fog.color.copy(sky.m.uniforms.uHor.value).lerp(_c2, 0.5);
    const fz = c.fog;
    let fogD = 50;
    if (W.enabled && W.box) {
      _v3.subVectors(controls.target, camera.position).normalize();
      const T = controls.target;
      for (const x of [W.box.x0, W.box.x1]) for (const z of [W.box.z0, W.box.z1]) {
        fogD = Math.max(fogD, Math.abs((x - T.x) * _v3.x + (0 - T.y) * _v3.y + (z - T.z) * _v3.z));
      }
      // 雨雪的粒子盒跟着镜头走，大小按画面能看到的范围
      const vw = VIEW.w / camZoom(), vh = VIEW.h / camZoom();
      const side = clamp(Math.max(vw, vh * 1.7), 92, 260);
      weatherFx.common.uBox.value.set(side, 30, side);
      weatherFx.common.uCenter.value.set(T.x, 0, T.z);
    }
    // 透视相机：近处清楚，远处的岛慢慢化进天色（空气感）；起雾时雾从镜头前不远处就开始
    const camD = camera.position.distanceTo(controls.target);
    scene.fog.near = lerp(camD + fogD * 0.5 + 60, camD * 0.35, fz);
    scene.fog.far = lerp(camD + fogD + 1500, camD + fogD * 0.9, fz);
    cloudSea.shared.uNear.value = lerp(camD + 240, camD * 0.4, fz);
    cloudSea.shared.uFar.value = lerp(camD + 2100, camD + 220, fz);
    // 夜灯
    const lightsOn = clamp(Math.max(smoothstep(0.55, 0.15, day), c.storm * 0.6, c.cloud > 0.85 ? 0.3 : 0, c.fog * 0.4), 0, 1);
    env.lightsOn = lightsOn;
    M.win.emissiveIntensity = lightsOn * 1.25;
    M.winCool.emissiveIntensity = 0.15 + lightsOn * 1.1;
    M.lampBulb.emissiveIntensity = 0.15 + lightsOn * 2.6;
    M.pool.opacity = lightsOn * 0.5;
    // 云
    const nVis = WEATHER[env.weather] ? WEATHER[env.weather].puffs : 3;
    clouds.m.color.setHex(0xffffff).lerp(_c.setHex(0x6a7080), clamp(c.storm * 0.75 + c.rain * 0.4, 0, 0.85)).lerp(_c.setHex(0x343a4c), night * 0.8);
    clouds.m.emissive.copy(clouds.m.color).lerp(sky.m.uniforms.uHor.value, 0.35);
    clouds.m.emissiveIntensity = 0.35 + 0.25 * night;
    clouds.list.forEach((cl, i) => {
      cl.vis = approach(cl.vis, i < nVis ? 1 : 0, dt, 3);
      cl.a += dt * (0.004 + wl * 0.0016) * (c.windX >= 0 ? 1 : -1);
      cl.o.visible = cl.vis > 0.02;
      cl.o.position.set(10 + Math.sin(cl.a) * cl.rx, cl.h, Math.cos(cl.a) * cl.rz);
      cl.o.scale.setScalar(cl.s * cl.vis);
    });
    // 雨雪
    const wf = weatherFx;
    for (const mm of [wf.rainM, wf.snowM]) {
      mm.uniforms.uTime.value = time;
      mm.uniforms.uWind.value.set(c.windX, c.windZ);
    }
    const H = renderer.domElement.height || 1;
    const px = (H * camZoom()) / Math.max(1e-3, VIEW.h);
    wf.rainM.uniforms.uRes.value.set(renderer.domElement.width, renderer.domElement.height);
    wf.snowM.uniforms.uPx.value = px;
    const rainCap = quality === 'high' ? CAP.rain : LOW_CAP.rain;
    const snowCap = quality === 'high' ? CAP.snow : LOW_CAP.snow;
    const rn = Math.round(rainCap * clamp(c.rain, 0, 1));
    wf.rain.visible = rn > 10;
    wf.rain.geometry.setDrawRange(0, rn);
    wf.rainM.uniforms.uOpacity.value = 0.42 + 0.3 * c.rain;
    wf.rainM.uniforms.uLen.value = 1.0 + 1.2 * c.rain;
    wf.rainM.uniforms.uSpeed.value = 24 + 10 * c.rain;
    wf.rainM.uniforms.uColor.value.setHex(0xcfdcec).lerp(_c.setHex(0x8796ad), night * 0.6);
    const sn = Math.round(snowCap * clamp(c.snow, 0, 1));
    wf.snow.visible = sn > 10;
    wf.snow.geometry.setDrawRange(0, sn);
    wf.snowM.uniforms.uOpacity.value = 0.85;
    wf.snowM.uniforms.uFall.value = 1.7 + c.snow * 1.2;
    wf.snowM.uniforms.uSize.value = 0.85 + c.snow * 0.5;
    wf.snowM.uniforms.uColor.value.setHex(0xffffff).lerp(_c.setHex(0xb8c6e0), night * 0.5);
    wf.pudM.opacity = env.wet * 0.75;
    wf.ripM.uniforms.uTime.value = time;
    wf.ripM.uniforms.uAmt.value = clamp(c.rain * 1.4, 0, 1) * smoothstep(0.2, 0.6, env.wet);
    wf.rip.visible = wf.ripM.uniforms.uAmt.value > 0.01;
    M.water.color.setHex(0x2f9dc4).lerp(_c.setHex(0x4a6878), c.cloud * 0.5).lerp(_c.setHex(0x0d2438), night * 0.7);
    // 季节过渡
    const T = B.trees;
    if (T && T.t < 1) {
      T.t = Math.min(1, T.t + dt / 3);
      writeTreeColors(T.t);
    }
    // 闪电线
    if (bolt.o.visible) {
      bolt.t += dt;
      const k = bolt.t / bolt.life;
      bolt.m.opacity = k < 1 ? (k < 0.15 ? 1 : 0.4 + 0.6 * Math.abs(Math.sin(k * 30))) * (1 - k) : 0;
      if (k >= 1) bolt.o.visible = false;
    }
  }
  function dirFromAzEl(az, el, out) {
    const ce = Math.cos(el);
    return out.set(Math.sin(az) * ce, Math.sin(el), -Math.cos(az) * ce).normalize();
  }
  const SKY_KEYS = [
    // 太阳高度(度), 天顶, 地平, 阳光色, 阳光强度, 天光, 地光, 半球光强度
    [-90, 0x05070f, 0x0d1530, 0x9db4ff, 0, 0x3d5290, 0x1c1e2e, 0.95],
    [-12, 0x070c1e, 0x16214a, 0x9db4ff, 0, 0x42589a, 0x1f2134, 0.95],
    [-5, 0x1a2552, 0x3a3f78, 0xff9e7a, 0, 0x6a6aa8, 0x2c2638, 0.98],
    [-1, 0x2c3b78, 0xd9775c, 0xff8a50, 0.5, 0xc29ab4, 0x4e3a40, 1.1],
    [3, 0x45679f, 0xf3a46a, 0xff9e5a, 1.6, 0xf6c2a4, 0x725646, 1.08],
    [9, 0x5089cc, 0xffd3a2, 0xffc890, 2.5, 0xe9d8c8, 0x9a8466, 0.98],
    [20, 0x4c98e0, 0xc6e6f8, 0xfff0dc, 3.0, 0xd2e6ff, 0xb39a78, 0.92],
    [90, 0x3d8be0, 0xb5dbf5, 0xffffff, 3.2, 0xd8ebff, 0xbca37f, 0.95],
  ];
  const _pal = { top: new THREE.Color(), hor: new THREE.Color(), sun: new THREE.Color(), sunI: 0, hemiSky: new THREE.Color(), hemiGround: new THREE.Color(), hemiI: 1 };
  const _ka = new THREE.Color(), _kb = new THREE.Color();
  function skyPalette(elDeg, dawn) {
    let i = 0;
    while (i < SKY_KEYS.length - 2 && elDeg > SKY_KEYS[i + 1][0]) i++;
    const a = SKY_KEYS[i], b = SKY_KEYS[i + 1];
    const t = clamp((elDeg - a[0]) / (b[0] - a[0]), 0, 1);
    const L = (ia, out) => out.copy(_ka.setHex(a[ia])).lerp(_kb.setHex(b[ia]), t);
    L(1, _pal.top);
    L(2, _pal.hor);
    L(3, _pal.sun);
    _pal.sunI = lerp(a[4], b[4], t);
    L(5, _pal.hemiSky);
    L(6, _pal.hemiGround);
    _pal.hemiI = lerp(a[7], b[7], t);
    if (dawn && elDeg > -8 && elDeg < 8) {
      const k = 1 - Math.abs(elDeg) / 8;
      _pal.hor.lerp(_ka.setHex(0xf2a0b8), k * 0.55);
    }
    return _pal;
  }

  function updateBuildings(dt) {
    const now = nowMs();
    const alive = S.alive;
    // 分拣中心
    const R = B.router;
    const powerT = !S.has ? 0.7 : alive === false ? 0 : alive === null ? 0.5 : 1;
    R.power = approach(R.power, powerT, dt, 0.6);
    R.turn.rotation.y += dt * 0.75 * R.power;
    {
      const K = B.citadel;
      K.crystalM.emissiveIntensity = R.power * (1.1 + 0.5 * Math.sin(time * 1.7)) + R.pulse * 1.2;
      K.crystalM.emissive.setHex(alive === false ? 0x30343c : 0x59e6ff);
      K.crystal.rotation.y += dt * 0.6 * R.power;
      K.crystal.position.y = K.crystal.userData.y0 ?? (K.crystal.userData.y0 = K.crystal.position.y);
      K.crystal.position.y += Math.sin(time * 1.1) * 0.22 * R.power;
      K.core.rotation.y -= dt * 0.25 * R.power;
      K.rings.forEach((rg, i) => { rg.rotation.z += dt * (0.5 + i * 0.22) * (i % 2 ? -1 : 1) * R.power; });
      let running = 0;
      for (const t of cargo.tasks.values()) if (t.status === 'running') running++;
      airships.setFlying(alive === false ? 0 : Math.min(3, running + fleet.engine));
      airships.update(dt, time);
      birds.update(dt, time, env.cur.daylight * (1 - env.cur.rain) * (1 - env.cur.snow));
    }
    R.pulse = Math.max(0, R.pulse - dt * 1.2);
    R.winM.emissiveIntensity = (0.15 + 1.1 * env.lightsOn) * R.power + R.pulse * 1.5;
    if (alive === false) {
      R.beaconM.emissive.setHex(0xff3030);
      R.beaconM.emissiveIntensity = Math.sin(time * 6) > 0 ? 2.2 : 0.2;
    } else if (alive === null) {
      R.beaconM.emissive.setHex(0xffb52e);
      R.beaconM.emissiveIntensity = 1.4 + Math.sin(time * 2) * 0.4;
    } else {
      R.beaconM.emissive.setHex(0x5dff8a);
      R.beaconM.emissiveIntensity = 1.4 + R.pulse * 3 + Math.sin(time * 1.5) * 0.2;
    }
    // 自己的心跳：如果外面没人发 hub-tick（例如单独测试），活着时按 tick 自己跳
    if (alive === true && now - lastExternalTick > 75000 && now - lastAutoTick > S.tick * 1000) {
      lastAutoTick = now;
      heartbeat();
    }
    // 钟楼
    const C = B.clock;
    const ms = clockNow();
    const d = new Date(ms);
    const hh = d.getHours(), mi = d.getMinutes(), se = d.getSeconds() + d.getMilliseconds() / 1000;
    const aH = (((hh % 12) + mi / 60) / 12) * TAU, aM = ((mi + se / 60) / 60) * TAU, aS = (se / 60) * TAU;
    for (const f of C.faces) {
      f.hour.rotation.z = -aH;
      f.minute.rotation.z = -aM;
      f.second.rotation.z = -aS;
    }
    const tod = hh * 60 + mi + se / 60;
    const iso = ((d.getDay() + 6) % 7) + 1;
    for (const r of C.rings) {
      const sc = r.sc;
      const weekly = sc.weekday != null;
      const period = weekly ? 7 * 1440 : 1440;
      const mark = weekly ? (sc.weekday - 1) * 1440 + sc.mins : sc.mins;
      const nowM = weekly ? (iso - 1) * 1440 + tod : tod;
      const frac = (((nowM - mark) % period) + period) % period / period;
      if (r.lastFrac != null && frac < r.lastFrac - 0.5) {
        r.flash = 1;
        // 到点：真实时间且中台活着时，钟楼发一个事件包上传送带（之后 app 发来的同一条事件不再重复发包）
        if (S.alive === true && Math.abs(ms - Date.now()) < 120000) launchPacket('schedule', sc.rule || sc.name, true);
      }
      r.lastFrac = frac;
      const aMark = (mark / period) * TAU, aNow = (nowM / period) * TAU;
      r.mat.uniforms.uStart.value = aMark;
      r.mat.uniforms.uProg.value = frac;
      r.flash = Math.max(0, r.flash - dt * 0.8);
      r.mat.uniforms.uFlash.value = r.flash;
      r.marker.position.set(Math.sin(aMark) * 3.55, r.y + 0.4, -Math.cos(aMark) * 3.55);
      r.marker.rotation.y += dt * 1.5;
      r.pointer.position.set(Math.sin(aNow) * 3.55, r.y + 0.22, -Math.cos(aNow) * 3.55);
    }
    if ((time * 4) % 4 < dt * 4 + 0.001) {
      updateClockLabel();
      for (const f of factories) if (f.running) factoryLabel(f);
    }
    // 登记处
    for (const id of ['registry-lean', 'registry-protocol']) {
      const Rg = B[id];
      Rg.pulse = Math.max(0, Rg.pulse - dt * 0.5);
      Rg.radar.rotation.y += dt * (0.8 + Rg.pulse * 5) * (S.alive === false ? 0.2 : 1);
      Rg.dishM.emissiveIntensity = Rg.pulse * 2.5;
      Rg.tipM.emissiveIntensity = 0.6 + Math.max(0, Math.sin(time * 3)) * 1.2 + Rg.pulse * 2;
    }
    // 闸口
    const Gt = B.gate;
    const green = now < Gt.greenUntil;
    const red = !green && (Gt.pending > 0 || now < (Gt.redFlash || 0));
    Gt.openTarget = green || (!red && Gt.pending === 0) ? 1 : 0;
    Gt.open = approach(Gt.open, Gt.openTarget, dt, 0.35);
    Gt.arm.rotation.x = -Gt.open * 1.35;
    Gt.redM.emissiveIntensity = red ? (Gt.pending > 0 ? 2.2 + Math.sin(time * 5) * 0.6 : 2.6) : 0.05;
    Gt.greenM.emissiveIntensity = !red ? (green ? 2.8 : 1.2) : 0.05;
    // 办公室
    const Mr = B.mayor;
    Mr.up = approach(Mr.up, Mr.count > 0 || (Mr.bounce || 0) > 0 ? 1 : 0, dt, 0.4);
    Mr.flag.rotation.x = -(1 - Mr.up) * (Math.PI / 2);
    Mr.bounce = Math.max(0, (Mr.bounce || 0) - dt);
    // 电台
    const Rd = B.radio;
    const fast = now < (Rd.blinkFast || 0);
    Rd.beaconM.emissiveIntensity = (fast ? Math.sin(time * 18) > 0 : Math.sin(time * 2.4) > 0.2) ? 2.6 : 0.15;
    // 电表
    const Mt = B.meter;
    Mt.angle = approach(Mt.angle, Mt.target + Math.sin(time * 7) * 0.012, dt, 0.5);
    Mt.needle.rotation.z = -Mt.angle;
    // 金库
    const Vt = B.vault;
    Vt.frac = approach(Vt.frac, Vt.target, dt, 0.8);
    Vt.fill.scale.y = Math.max(0.01, Vt.frac * 3.15);
    Vt.fillM.emissiveIntensity = 0.3 + env.lightsOn * 0.6;
    Vt.spin = Math.max(0, Vt.spin - dt);
    Vt.wheel.rotation.x += dt * (0.08 + Vt.spin * 2.5);
    // GPU 岛
    const I = B.island;
    I.util = approach(I.util, I.utilTarget, dt, 1.2);
    I.lamp = approach(I.lamp, I.lampTarget, dt, 0.6);
    const on = I.enabled ? 1 : 0;
    I.coreM.emissiveIntensity = (0.15 + I.util * 2.6) * on + I.pingT * 1.5;
    I.haloM.opacity = (0.08 + I.util * 0.85) * on;
    I.halo1.rotation.set(1.2 + Math.sin(time * 0.3) * 0.2, time * (0.4 + I.util * 2.6), 0);
    I.halo2.rotation.set(1.9, -time * (0.3 + I.util * 1.9), 0.3);
    I.pingT = Math.max(0, I.pingT - dt * 1.2);
    I.bridgeLampM.emissiveIntensity = I.lamp * (0.6 + env.lightsOn * 2.0);
    I.bridgeLampM.color.setHex(I.lamp > 0.5 ? 0xfff2cf : 0x4a4436);
    let acc = 0;
    for (const k of ['neighbor', 'town', 'other', 'free']) {
      I.mem[k] = approach(I.mem[k], I.memTarget[k] ?? 0, dt, 0.8);
      const h = Math.max(0.001, I.mem[k] * 4.2);
      I.segs[k].position.y = acc + 0.2;
      I.segs[k].scale.y = h;
      I.segs[k].visible = I.mem[k] > 0.002;
      acc += h;
    }
    I.foam.material.opacity = 0.22 + Math.sin(time * 1.3) * 0.08;
    // 邮车
    const P = B.post;
    P.lightM.emissiveIntensity = env.lightsOn * 2.2;
    if (P.s >= 0) {
      P.s += dt * 7.5;
      if (P.s >= P.route.length) { P.s = -1; }
      const s = Math.max(0, Math.min(P.route.length, P.s));
      P.route.at(s, P.truck.position);
      P.route.dir(s, _v3);
      P.truck.rotation.y = Math.atan2(_v3.x, _v3.z);
    }
    // 工厂
    for (const f of factories) {
      const run = f.running > 0;
      const live = run && alive !== false;
      try { if (f.anim) f.anim(dt, time, live); } catch (e) { /* 单个工厂的动画出错不影响别的 */ }
      f.beaconM.emissive.setHex(run ? 0xffffff : f.failedRecent ? 0xff4040 : f.unknownRecent ? STATUS_HEX.unknown : f.pending ? 0xffb52e : 0x7dff9a);
      f.beaconM.emissiveIntensity = run ? 1.6 + Math.sin(time * 4) * 0.8 : f.failedRecent ? (Math.sin(time * 3) > 0 ? 2 : 0.4) : f.unknownRecent ? 1.1 + Math.sin(time * 2) * 0.5 : f.pending ? 1.5 : 0.35;
      // 进度环
      if (run && f.prog) {
        f.progRing.visible = true;
        const el = f.prog.el != null ? f.prog.el + (now - f.recv) / 1000 : null;
        const u = f.progMat.uniforms;
        if (f.prog.lim > 0 && el != null) {
          const fr = el / f.prog.lim;
          u.uProg.value = clamp(fr, 0, 1);
          u.uSpin.value = -1;
          // 正常进度用青色：白色在浅色地面上几乎看不出进度环（整合时调的）
          u.uColor.value.setHex(fr >= 1 ? 0xff5a4a : fr > 0.85 ? 0xffb52e : 0x3fdcff);
        } else {
          u.uProg.value = 1;
          u.uSpin.value = (time * 0.35) % 1;
          u.uColor.value.setHex(0x3fdcff);
        }
        u.uFlash.value = 0.15 + Math.sin(time * 3) * 0.1;
      } else f.progRing.visible = false;
      // 烟
      f.smokeT -= dt;
      if (f.smokeT <= 0) {
        if (live) { puff(f.smokeWorld, 0xf2f2f2, 0.42 * f.sc + 0.12, 3.4, 1.2); f.smokeT = 0.32; }
        else if (f.failedRecent) { puff(f.smokeWorld, 0xff5a48, 0.38 * f.sc + 0.1, 2.8, 0.9); f.smokeT = 0.9; }
        else f.smokeT = 0.5;
      }
      // 实验室运行时：数据沿电缆流向 GPU 岛
      if (live && f.cable && Math.random() < dt * 1.6) flyDots(f.cable, DOT_RUN, { speed: 6, size: 0.9, count: 1 });
    }
    // 点光源（夜里才明显）：分拣中心、闸口、反应堆、办公室、运行中的工厂、锻炉
    const lo = env.lightsOn ?? 0;
    plights[0].intensity = (6 + 34 * lo) * R.power + R.pulse * 30;
    const gateRed = Gt.redM.emissiveIntensity > 1;
    plights[1].color.setHex(gateRed ? 0xff4a3a : 0x46ff7a);
    plights[1].intensity = 4 + 22 * lo;
    plights[2].intensity = (8 + 50 * lo) * I.util * (I.enabled ? 1 : 0) + I.pingT * 20;
    plights[3].intensity = 26 * lo;
    const runF = factories.find((f) => f.running > 0);
    if (runF) {
      plights[4].position.set(runF.dock.x, 2.4 * runF.sc, runF.z);
      plights[4].intensity = 10 + 30 * lo;
    } else plights[4].intensity = 0;
    const forge = factories.find((f) => f.type === 'forge');
    if (forge) {
      plights[5].position.set(forge.x - 1.9 * forge.sc, 1.2 * forge.sc, forge.z);
      plights[5].intensity = (forge.running > 0 && alive !== false ? 18 + Math.sin(time * 9) * 4 : 3) * (0.4 + lo);
    } else plights[5].intensity = 0;
    // 冬天/冷天房子的烟囱冒烟
    if (env.temp != null && env.temp < 8 && B.chimneys.length && Math.random() < dt * 1.2) {
      const p = B.chimneys[Math.floor(Math.random() * B.chimneys.length)];
      puff(p, 0xd9dde3, 0.28, 3.6, 0.7);
    }
  }

  const _mt = new THREE.Matrix4();
  const _qt = new THREE.Quaternion();
  const _sc = new THREE.Vector3();
  const _cA = new THREE.Color();
  function updateCargo(dt) {
    // 光点
    const im = dots.im;
    let n = 0;
    const flowK = S.has ? (S.alive === false ? 0 : S.alive === null ? 0.45 : 1) : 0.6;
    for (const st of dots.streams) {
      const L = st.lane.path.length;
      if (L <= 0) continue;
      const k = st.offs.length;
      for (let i = 0; i < k && n < CAP.dots; i++) {
        let s = st.offs[i] + BELT_SPEED * dt * flowK;
        if (s > L) s -= L;
        st.offs[i] = s;
        const fade = clamp(Math.min(s, L - s) / 0.8, 0, 1);
        st.lane.path.at(s, _v);
        const sz = st.size * (0.35 + 0.65 * fade);
        _mt.makeScale(sz, sz, sz).setPosition(_v.x, _v.y + 0.18, _v.z);
        im.setMatrixAt(n, _mt);
        _cA.copy(st.color).multiplyScalar(flowK > 0 ? 1 : 0.35);
        im.setColorAt(n, _cA);
        n++;
      }
    }
    for (let i = dots.flyers.length - 1; i >= 0; i--) {
      const f = dots.flyers[i];
      f.s += f.speed * dt;
      if (f.s > f.path.length) { dots.flyers.splice(i, 1); continue; }
      if (f.s < 0 || n >= CAP.dots) continue;
      const s = f.reverse ? f.path.length - f.s : f.s;
      f.path.at(s, _v);
      const fade = clamp(Math.min(f.s, f.path.length - f.s) / 0.6, 0, 1);
      const sz = f.size * (0.3 + 0.7 * fade);
      _mt.makeScale(sz, sz, sz).setPosition(_v.x, _v.y + 0.22, _v.z);
      im.setMatrixAt(n, _mt);
      im.setColorAt(n, f.color);
      n++;
    }
    im.count = n;
    im.instanceMatrix.needsUpdate = true;
    if (im.instanceColor) im.instanceColor.needsUpdate = true;
    // 大箱子
    const bm = cargo.im;
    const glow = cargo.glow.array;
    let b = 0;
    cargo.refs.length = 0;
    const put = (pos, yaw, scale, colorHex, gl, ref, tilt = 0) => {
      if (b >= CAP.boxes) return;
      _e.set(tilt, yaw, tilt * 0.6);
      _qt.setFromEuler(_e);
      _mt.compose(pos, _qt, _sc.set(scale, scale, scale));
      bm.setMatrixAt(b, _mt);
      bm.setColorAt(b, _cA.setHex(colorHex));
      glow[b] = gl;
      cargo.refs[b] = ref;
      b++;
    };
    for (const [id, rec] of cargo.tasks) {
      if (rec.legs && rec.legs.length) advanceLegs(rec, dt);
      else {
        if (rec.onArrive) advanceLegs(rec, dt);
        if (rec.home) {
          rec.pos.lerp(rec.home.pos, 1 - Math.exp(-dt / 0.35));
          rec.yaw = approach(rec.yaw, rec.home.yaw, dt, 0.3);
        }
      }
      const moving = rec.legs && rec.legs.length > 0;
      const tgtScale = rec.gone ? 0 : moving ? 1 : rec.home ? (rec.home.hidden ? 0 : rec.home.scale) : 1;
      rec.scale = approach(rec.scale, tgtScale, dt, 0.25);
      if (rec.gone && rec.scale < 0.02) { cargo.tasks.delete(id); continue; }
      if (rec.scale < 0.02) continue;
      const stt = rec.status;
      let gl = 0;
      if (stt === 'running') gl = 0.55 + Math.sin(time * 4 + (Number(rec.rawId) || 0)) * 0.25;
      else if (stt === 'pending_approval') gl = 0.18 + (Math.sin(time * 3) * 0.5 + 0.5) * 0.25;
      else if (stt === 'queued') gl = 0.12;
      else if (stt === 'unknown' && !rec.resolved) gl = 0.12 + (Math.sin(time * 2) * 0.5 + 0.5) * 0.18;  // 等你看一眼：慢慢一明一暗
      if (hoverTarget && hoverTarget.type === 'task' && hoverTarget.id === id) gl += 0.5;
      if (selected && selected.type === 'task' && selected.id === id) gl += 0.35;
      gl += env.lightsOn * (stt === 'running' ? 0.35 : 0.08);
      _v.copy(rec.pos);
      put(_v, rec.yaw + (rec.spin || 0), rec.scale, rec.resolved ? STATUS_HEX.resolved : (STATUS_HEX[stt] ?? STATUS_HEX.other), gl, { type: 'task', id }, rec.spin ? 0.3 : 0);
    }
    for (const fl of cargo.fillers) put(fl.pos, 0, fl.scale, STATUS_HEX[fl.status], 0.0, null);
    for (let i = cargo.packets.length - 1; i >= 0; i--) {
      const pk = cargo.packets[i];
      if (pk.claimed) { cargo.packets.splice(i, 1); continue; }
      advanceLegs(pk, dt);
      if (pk.dying) pk.fade -= dt * 2;
      if (pk.fade <= 0 || nowMs() - pk.born > 90000) { cargo.packets.splice(i, 1); continue; }
      _v.copy(pk.pos);
      put(_v, pk.yaw, 0.95 * clamp(pk.fade, 0, 1), STATUS_HEX.packet, 0.75 + Math.sin(time * 6) * 0.15 + env.lightsOn * 0.3, null);
    }
    for (let i = cargo.extras.length - 1; i >= 0; i--) {
      const ex = cargo.extras[i];
      advanceLegs(ex, dt);
      if (ex.dying) ex.fade -= dt * 3;
      if (ex.fade <= 0 || nowMs() - ex.born > 60000) { cargo.extras.splice(i, 1); continue; }
      _v.copy(ex.pos);
      if (ex.capsule) _v.y -= 0.22;
      put(_v, ex.yaw, (ex.capsule ? 0.42 : 0.5) * clamp(ex.fade, 0, 1), ex.capsule ? STATUS_HEX.capsule : STATUS_HEX.letter, 0.8, null);
    }
    bm.count = b;
    bm.instanceMatrix.needsUpdate = true;
    if (bm.instanceColor) bm.instanceColor.needsUpdate = true;
    cargo.glow.needsUpdate = true;
    // 描边跟着悬停的箱子
    if (hoverTarget && hoverTarget.type === 'task') {
      const rec = cargo.tasks.get(hoverTarget.id);
      if (rec && rec.scale > 0.05) {
        outline.visible = true;
        outline.position.copy(rec.pos);
        outline.rotation.set(0, rec.yaw, 0);
        outline.scale.setScalar(rec.scale);
      } else outline.visible = false;
    } else outline.visible = false;
  }

  function updateEffects(dt) {
    // 烟
    const sm = smoke.im;
    const c = env.cur;
    let n = 0;
    const wx = c.windX * 0.28, wz = c.windZ * 0.28;
    for (let i = smoke.puffs.length - 1; i >= 0; i--) {
      const p = smoke.puffs[i];
      p.age += dt;
      const t = p.age / p.life;
      if (t >= 1) { smoke.puffs.splice(i, 1); continue; }
      p.x += (p.vx + wx * t * 1.6) * dt;
      p.y += p.vy * dt * (1 - t * 0.6);
      p.z += (p.vz + wz * t * 1.6) * dt;
      const s = p.size * (0.5 + 1.6 * t) * (t > 0.7 ? 1 - (t - 0.7) / 0.3 : 1);
      _e.set(p.rot, p.rot * 0.7, 0);
      _qt.setFromEuler(_e);
      _mt.compose(_v.set(p.x, p.y, p.z), _qt, _sc.set(s, s * 0.85, s));
      sm.setMatrixAt(n, _mt);
      sm.setColorAt(n, p.col);
      n++;
    }
    sm.count = n;
    sm.instanceMatrix.needsUpdate = true;
    if (sm.instanceColor) sm.instanceColor.needsUpdate = true;
    // 火花
    const sp = sparks.im;
    n = 0;
    for (let i = sparks.list.length - 1; i >= 0; i--) {
      const p = sparks.list[i];
      p.age += dt;
      if (p.age >= p.life) { sparks.list.splice(i, 1); continue; }
      p.vy -= 9 * dt;
      p.x += p.vx * dt;
      p.y = Math.max(0.1, p.y + p.vy * dt);
      p.z += p.vz * dt;
      const s = p.size * (1 - p.age / p.life);
      _mt.makeScale(s, s, s).setPosition(p.x, p.y, p.z);
      sp.setMatrixAt(n, _mt);
      sp.setColorAt(n, p.col);
      n++;
    }
    sp.count = n;
    sp.instanceMatrix.needsUpdate = true;
    if (sp.instanceColor) sp.instanceColor.needsUpdate = true;
    // 光环
    for (const r of rings) {
      if (!r.active) continue;
      r.t += dt;
      if (r.t < 0) { r.o.visible = false; continue; }
      const k = r.t / r.dur;
      if (k >= 1) { r.active = false; r.o.visible = false; continue; }
      r.o.visible = true;
      const rad = lerp(r.r0, r.r1, 1 - Math.pow(1 - k, 2));
      r.o.scale.set(rad, 1, rad);
      r.m.opacity = r.alpha * (1 - k);
    }
  }

  /* ---------- 14.1 相机：飞过去、限制平移 ---------- */
  /** 镜头飞到建筑；第二个参数可选：{ instant: true } 直接跳过去，{ zoom } 指定缩放 */
  function focus(id, o) {
    if (disposed) return false;
    try {
      let key = String(id);
      if (key.startsWith('plant:') && !buildings.has(key) && lastState?.remote?.host && key === `plant:${lastState.remote.host}`) key = 'remote-island';
      if (W.enabled && W.api && (key.startsWith('plate:') || !buildings.has(key)) && W.api.viewBox(key)) return setView(key, o);
      let rec = buildings.get(key);
      if (!rec && W.enabled) {
        // 群岛的点选目标（工位、旗、反应堆……）：按 'type|id' 或只给 id 找
        let e = key.includes('|') ? picks.get(key) : null;
        if (!e) for (const x of picks.values()) if (x.id === key) { e = x; break; }
        if (e) rec = { id: key, center: e.center, isPick: true };
      }
      if (!rec) return false;
      const opt = obj(o);
      const target = rec.center.clone();
      target.y = 0;
      const zoom = num(opt.zoom) ?? (rec.isPick ? 3.0 : rec.id === 'remote-island' ? 2.1 : rec.id.startsWith('rule:') ? 2.6 : rec.id.startsWith('plate:') ? 1.0 : 2.3);
      flyTo = { t: 0, dur: opt.instant ? 0 : 1.15, fromT: controls.target.clone(), toT: target, fromZ: camZoom(), toZ: clamp(zoom, ZOOM.min, ZOOM.max), offset: camera.position.clone().sub(controls.target) };
      if (opt.instant) updateCamera(0);
      return true;
    } catch (err) {
      report('focus', err);
      return false;
    }
  }
  function updateCamera(dt) {
    if (viewShift.applied && (viewShift.x !== viewShift.tx || viewShift.y !== viewShift.ty)) {
      viewShift.x = approach(viewShift.x, viewShift.tx, dt, 0.3);
      viewShift.y = approach(viewShift.y, viewShift.ty, dt, 0.3);
      if (Math.abs(viewShift.x - viewShift.tx) < 0.3) viewShift.x = viewShift.tx;
      if (Math.abs(viewShift.y - viewShift.ty) < 0.3) viewShift.y = viewShift.ty;
      applyViewShift();
    }
    if (flyTo) {
      flyTo.t += dt;
      const k = flyTo.dur > 0 ? easeInOut(clamp(flyTo.t / flyTo.dur, 0, 1)) : 1;
      controls.target.lerpVectors(flyTo.fromT, flyTo.toT, k);
      // 缩放按比例（几何）插值：拉远拉近的速度看起来才均匀
      const fz = flyTo.fromZ * Math.pow(flyTo.toZ / Math.max(1e-3, flyTo.fromZ), k);
      if (flyTo.toOffset) _v3.copy(flyTo.offset).normalize().lerp(_v.copy(flyTo.toOffset).normalize(), k);
      else _v3.copy(flyTo.offset);
      camera.position.copy(controls.target).add(_v3.setLength(distFor(fz)));
      if (flyTo.t >= flyTo.dur) flyTo = null;
    }
    controls.update();
    // 平移范围（群岛打开时是全部地台的外包框再外扩 10 格，§2.2）
    const t = controls.target;
    const PB = W.enabled && W.bounds ? W.bounds : null;
    const cx = PB ? clamp(t.x, PB.x0, PB.x1) : clamp(t.x, -44, 100), cz = PB ? clamp(t.z, PB.z0, PB.z1) : clamp(t.z, -30, 30), cy = clamp(t.y, -2, 6);
    if (cx !== t.x || cz !== t.z || cy !== t.y) {
      const dx = cx - t.x, dy = cy - t.y, dz = cz - t.z;
      t.set(cx, cy, cz);
      camera.position.x += dx;
      camera.position.y += dy;
      camera.position.z += dz;
    }
    // 标签疏密按屏幕上一格有多大来定：窄屏（手机）上整座小镇很小，同样的缩放也要把标签收起来
    // （桌面窗口一格都在 8 像素以上，和原来一样只看缩放；手机竖屏一格只有 3 像素左右）
    const lz = camZoom() * Math.min(1, size.h / Math.max(1e-3, VIEW.h) / 8);
    const region = W.enabled && lz < 0.5; // L0 全景（§2.5，只在群岛打开时才有这一档）
    // 群岛打开时，0.5 以下才是全景（tiny 只留 L0 标签），0.5–0.9 是街区一档的紧凑标签
    const mode = (lz < (W.enabled ? 0.5 : 0.72) ? 'tw-tiny' : lz < 0.9 ? 'tw-compact' : lz >= 1.6 ? 'tw-detail' : '') + (region ? ' tw-region' : '');
    if (mode !== lastLabelMode) {
      labelRenderer.domElement.classList.toggle('tw-tiny', mode.startsWith('tw-tiny'));
      labelRenderer.domElement.classList.toggle('tw-compact', mode.startsWith('tw-compact') || mode.startsWith('tw-tiny'));
      labelRenderer.domElement.classList.toggle('tw-detail', mode === 'tw-detail');
      labelRenderer.domElement.classList.toggle('tw-region', region);
      lastLabelMode = mode;
      for (const r of buildings.values()) if (r.label) r.label.dirty = true;
    }
    if (W.enabled) frameShadows();
  }
  /** 群岛打开时：阴影相机跟着镜头走，范围随缩放变（老城默认视角下和原来一样大） */
  const shadowState = { half: 66, x: 8, z: 0 };
  function frameShadows() {
    const vw = VIEW.w / camZoom(), vh = VIEW.h / camZoom();
    const half = clamp(Math.round(Math.max(vw, vh * 1.5) * 0.62 / 8) * 8, 66, 176);
    const sx = Math.round(controls.target.x / 6) * 6, sz = Math.round(controls.target.z / 6) * 6;
    if (half === shadowState.half && sx === shadowState.x && sz === shadowState.z) return;
    shadowState.half = half;
    shadowState.x = sx;
    shadowState.z = sz;
    const sc = key.shadow.camera;
    sc.left = -half; sc.right = half; sc.top = half; sc.bottom = -half;
    sc.far = 160 + half * 2;
    sc.updateProjectionMatrix();
    key.shadow.normalBias = 0.035 * (half / 66);
    key.target.position.set(sx, 0, sz);
    key.target.updateMatrixWorld();
  }
  function resetShadows() {
    const sc = key.shadow.camera;
    sc.left = -66; sc.right = 66; sc.top = 66; sc.bottom = -66;
    sc.near = 1; sc.far = 300;
    sc.updateProjectionMatrix();
    key.shadow.normalBias = 0.035;
    key.target.position.set(8, 0, 0);
    key.target.updateMatrixWorld();
    shadowState.half = 66; shadowState.x = 8; shadowState.z = 0;
  }

  /* ---------- 14.15 标签避让：重叠的标签往上推开（平滑，避免抖动） ---------- */
  const _lp = new THREE.Vector3();
  const placed = [];
  /** 群岛打开时：现在是哪一层（0 全景 · 1 街区 · 2 工位），每层最多同时显示几个标签（§2.5） */
  function labelLevel() { return lastLabelMode.includes('tw-region') ? 0 : lastLabelMode === 'tw-detail' ? 2 : 1; }
  const LABEL_CAP = [16, 40, 60];
  function labelWanted(rec, lvl) {
    if (rec.disabled) return false;
    if (rec.levels != null) return (rec.levels & (1 << lvl)) !== 0;
    return lvl === 0 ? rec.label.el.classList.contains('tw-t0') : true;
  }
  function declutterLabels(dt) {
    const list = [];
    const lvl = W.enabled ? labelLevel() : 1;
    const tiny = lastLabelMode.startsWith('tw-tiny');
    for (const rec of buildings.values()) {
      const L = rec.label;
      if (!L) continue;
      if (W.enabled) {
        const want = labelWanted(rec, lvl) && (!tiny || lvl === 0 || L.el.classList.contains('tw-keep'));
        if (!want) { L.vis = false; if (L.obj.visible) L.obj.visible = false; continue; }
      } else if (tiny && !L.el.classList.contains('tw-keep')) { L.vis = false; continue; }
      _lp.copy(L.obj.position).project(camera);
      if (_lp.z < -1 || _lp.z > 1 || _lp.x < -1.2 || _lp.x > 1.2 || _lp.y < -1.2 || _lp.y > 1.3) { L.vis = false; continue; }
      if (L.dirty) {
        // 藏着的标签量不出尺寸（0）：先留着 dirty，等它显示出来再量
        const w = L.el.offsetWidth, h = L.el.offsetHeight;
        if (w > 0 && h > 0) { L.w = w; L.h = h; L.dirty = false; }
      }
      L.vis = true;
      L.sx = ((_lp.x + 1) / 2) * size.w;
      L.sy = ((1 - _lp.y) / 2) * size.h;
      L.prio = rec.prio ?? 50;
      L.oldTown = rec.levels == null;
      list.push(L);
    }
    if (W.enabled) {
      // 群岛：优先级高的先占位，每个标签最多挪开一小段（全景 40 像素、拉近 64 像素），
      // 还是会压住别人的、或者超过这一层的上限（§2.5：16 / 40 / 60），这一帧先藏起来，不往上叠成一摞
      const cap = LABEL_CAP[lvl], maxShift = lvl === 0 ? 40 : 64;
      // 老城原有的标签（没有 levels 的）在自己的地盘上先占位：老城不让给群岛
      const rank = (L) => L.prio + (L.wasShown ? 4 : 0) + (L.oldTown ? 10 : 0);
      list.sort((a, b) => rank(b) - rank(a));
      placed.length = 0;
      let shown = 0;
      for (const L of list) {
        const inView = L.sx > -60 && L.sx < size.w + 60 && L.sy > -40 && L.sy < size.h + 80;
        let found = -1;
        if (inView && shown < cap) {
          for (let s = 0; s <= maxShift; s += 4) {
            const t = L.below ? L.sy + 5 + s : L.sy - 5 - s - L.h, b = t + L.h;
            const l = L.sx - L.w / 2 - 3, r = L.sx + L.w / 2 + 3;
            let hit = false;
            for (const P of placed) if (!(r < P.l || l > P.r || b <= P.t || t >= P.b)) { hit = true; break; }
            if (!hit) { found = s; placed.push({ l, r, t: t - 2, b: b + 2 }); break; }
          }
        }
        if (found < 0) {
          L.vis = false;
          L.wasShown = false;
          if (L.obj.visible) L.obj.visible = false;
          continue;
        }
        shown++;
        L.wasShown = true;
        if (!L.obj.visible) { L.obj.visible = true; L.shift = found; L.dirty = true; }
        L.shift = dt > 0 ? approach(L.shift, found, dt, 0.12) : found;
        if (Math.abs(L.shift - (L.shiftShown ?? -1)) > 0.25) {
          L.shiftShown = L.shift;
          L.shiftEl.style.transform = L.shift > 0.25 ? `translateY(${(L.below ? L.shift : -L.shift).toFixed(1)}px)` : '';
        }
      }
      return;
    }
    list.sort((a, b) => b.sy - a.sy);
    placed.length = 0;
    for (const L of list) {
      let bottom = L.sy - 5;
      const left = L.sx - L.w / 2 - 3, right = L.sx + L.w / 2 + 3;
      for (let iter = 0; iter < 8; iter++) {
        let moved = false;
        for (const P of placed) {
          if (right < P.l || left > P.r) continue;
          const top = bottom - L.h;
          if (bottom <= P.t || top >= P.b) continue;
          bottom = P.t - 2;
          moved = true;
        }
        if (!moved) break;
      }
      const target = Math.min(110, Math.max(0, L.sy - 5 - bottom));
      L.shift = dt > 0 ? approach(L.shift, target, dt, 0.12) : target;
      if (Math.abs(L.shift - (L.shiftShown ?? -1)) > 0.25) {
        L.shiftShown = L.shift;
        L.shiftEl.style.transform = L.shift > 0.25 ? `translateY(${(-L.shift).toFixed(1)}px)` : '';
      }
      const b2 = L.sy - 5 - L.shift;
      placed.push({ l: left, r: right, t: b2 - L.h, b: b2 });
    }
  }

  /* ---------- 14.2 点选和悬停 ---------- */
  const raycaster = new THREE.Raycaster();
  const ndc = new THREE.Vector2();
  function pickAt(clientX, clientY) {
    const rect = renderer.domElement.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    ndc.set(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(ndc, camera);
    const hb = raycaster.intersectObject(cargo.im, false);
    let best = null;
    for (const h of hb) {
      const ref = cargo.refs[h.instanceId];
      if (ref && ref.type === 'task') { best = { type: 'task', id: ref.id, d: h.distance }; break; }
    }
    // 箱子小而具体：射线碰到箱子就算箱子（建筑的点选盒子很粗，会把卸货台上的箱子包在里面）
    if (best) return { type: best.type, id: best.id };
    const hits = raycaster.intersectObjects(pickables, false);
    if (hits.length) {
      let h = hits[0];
      if (W.enabled) {
        // 群岛：大盒子里套着小目标（地台里的工位、GPU 岛上的反应堆）时，离第一下不远的范围内挑更具体的那个
        let bp = h.object.userData.prio ?? 1;
        for (const x of hits) {
          if (x.distance > hits[0].distance + 14) break;
          const p = x.object.userData.prio ?? 1;
          if (p > bp) { h = x; bp = p; }
        }
      }
      const u = h.object.userData;
      return { type: u.type || 'building', id: u.id };
    }
    return null;
  }
  function sameTarget(a, b) { return (!a && !b) || (a && b && a.type === b.type && a.id === b.id); }
  /** 点选目标对应的标签（建筑，或者带标签的群岛目标：门楼、反应堆） */
  function labelRecOf(t) {
    if (!t) return null;
    if (t.type === 'building') return buildings.get(t.id) || null;
    const e = picks.get(t.type + '|' + t.id);
    return e && e.rec ? e.rec : null;
  }
  function setHover(t) {
    if (sameTarget(t, hoverTarget)) return;
    const prev = hoverTarget;
    hoverTarget = t;
    { const r = labelRecOf(prev); if (r && r.label) r.label.el.classList.remove('tw-hot'); }
    { const r = labelRecOf(t); if (r && r.label) r.label.el.classList.add('tw-hot'); }
    renderer.domElement.classList.toggle('tw-pointing', !!t);
    if (onHover) {
      try { onHover(t ? { type: t.type, id: t.type === 'task' ? taskIdOut(t.id) : t.id } : null); } catch (e) { report('onHover', e); }
    }
  }
  function taskIdOut(id) {
    const rec = cargo.tasks.get(id);
    return rec && rec.rawId != null ? rec.rawId : id;
  }
  function selectTarget(t, notify) {
    const prev = selected;
    { const r = labelRecOf(prev); if (r && r.label) r.label.el.classList.remove('tw-sel'); }
    selected = t;
    { const r = labelRecOf(t); if (r && r.label) r.label.el.classList.add('tw-sel'); }
    if (notify && onPick) {
      try { onPick(t ? { type: t.type, id: t.type === 'task' ? taskIdOut(t.id) : t.id } : null); } catch (e) { report('onPick', e); }
    }
  }
  const selRing = new THREE.Mesh(track(new THREE.RingGeometry(0.9, 1, 64).rotateX(-Math.PI / 2)), basicMat(0x7fe3ff, { transparent: true, opacity: 0.9, depthWrite: false }));
  selRing.visible = false;
  selRing.renderOrder = 6;
  scene.add(selRing);
  const hovRing = new THREE.Mesh(selRing.geometry, basicMat(0xffd36b, { transparent: true, opacity: 0.85, depthWrite: false }));
  hovRing.visible = false;
  hovRing.renderOrder = 6;
  scene.add(hovRing);
  function updatePicking() {
    if (pointerDirty && pointer.inside && !pointer.down) {
      pointerDirty = false;
      const t = pickAt(pointer.x, pointer.y);
      setHover(t);
    } else if (labelHover) {
      const lr = buildings.get(labelHover);
      setHover(lr && lr.pick ? { type: lr.pick.type, id: lr.pick.id } : { type: 'building', id: labelHover });
    } else if (!pointer.inside && hoverTarget) setHover(null);
    const place = (ringMesh, t, pulse) => {
      if (t && t.type === 'building') {
        const r = buildings.get(t.id);
        if (r) {
          ringMesh.visible = true;
          ringMesh.position.set(r.center.x, 0.2, r.center.z);
          const s = r.hitR * (1 + pulse);
          ringMesh.scale.set(s, 1, s);
          return;
        }
      } else if (t && t.type !== 'task') {
        const e = picks.get(t.type + '|' + t.id);
        if (e) {
          ringMesh.visible = true;
          ringMesh.position.set(e.center.x, e.center.y + 0.2, e.center.z);
          const s = e.r * (1 + pulse);
          ringMesh.scale.set(s, 1, s);
          return;
        }
      }
      ringMesh.visible = false;
    };
    place(hovRing, hoverTarget, Math.sin(time * 4) * 0.03);
    place(selRing, selected, 0.08 + Math.sin(time * 2.5) * 0.02);
  }
  function onPointerMove(ev) {
    const rect = renderer.domElement.getBoundingClientRect();
    pointer.x = ev.clientX;
    pointer.y = ev.clientY;
    pointer.inside = ev.clientX >= rect.left && ev.clientX <= rect.right && ev.clientY >= rect.top && ev.clientY <= rect.bottom;
    pointerDirty = true;
  }
  function onPointerDown(ev) {
    pointer.down = true;
    pointer.downX = ev.clientX;
    pointer.downY = ev.clientY;
    pointer.downT = nowMs();
    pointer.button = ev.button;
    flyTo = null;
  }
  function onPointerUp(ev) {
    const wasDown = pointer.down;
    pointer.down = false;
    pointerDirty = true;
    if (!wasDown || pointer.button !== 0) return;
    const moved = Math.hypot(ev.clientX - pointer.downX, ev.clientY - pointer.downY);
    if (moved > 6 || nowMs() - pointer.downT > 600) return;
    const t = pickAt(ev.clientX, ev.clientY);
    selectTarget(t, true);
  }
  function onDblClick(ev) {
    const t = pickAt(ev.clientX, ev.clientY);
    if (t && t.type === 'building') focus(t.id);
    else if (t && t.type === 'task') {
      const rec = cargo.tasks.get(t.id);
      if (rec) {
        flyTo = { t: 0, dur: 1.0, fromT: controls.target.clone(), toT: rec.pos.clone().setY(0), fromZ: camZoom(), toZ: 3.2, offset: camera.position.clone().sub(controls.target) };
      }
    }
  }
  function onPointerLeave() {
    pointer.inside = false;
    pointerDirty = true;
  }
  const cvs = renderer.domElement;
  cvs.addEventListener('pointermove', onPointerMove);
  cvs.addEventListener('pointerdown', onPointerDown);
  window.addEventListener('pointerup', onPointerUp);
  cvs.addEventListener('dblclick', onDblClick);
  cvs.addEventListener('pointerleave', onPointerLeave);

  /* ---------- 14.3 尺寸、画质、可见性 ---------- */
  function pixelRatioFor(q) {
    const dpr = typeof window !== 'undefined' && window.devicePixelRatio ? window.devicePixelRatio : 1;
    return q === 'low' ? Math.min(dpr, 1) : Math.min(dpr, 2);
  }
  function resize() {
    const w = Math.max(1, rootEl.clientWidth || container.clientWidth || 1);
    const h = Math.max(1, rootEl.clientHeight || container.clientHeight || 1);
    const aspect = w / h;
    const baseH = Math.max(76, 132 / aspect);
    const viewH = baseH / planViewShift(w, h, baseH); // 给 HUD 让位时，窗口太小就整体缩小一点
    const z0 = camZoom();
    VIEW.h = viewH;
    VIEW.w = viewH * aspect;
    camera.aspect = aspect;
    camera.updateProjectionMatrix();
    controls.minDistance = distFor(ZOOM.max);
    controls.maxDistance = distFor(ZOOM.min);
    if (!flyTo) setCamZoom(z0); // 窗口变了：缩放不变，镜头距离跟着换算
    renderer.setSize(w, h, false);
    labelRenderer.setSize(w, h);
    size.w = w;
    size.h = h;
    if (viewShift.applied) applyViewShift();
  }
  const size = { w: 1, h: 1 };

  /* ---------- 14.3a 给 HUD 让位：画面中心挪到面板之间的空地上（屏幕像素，和缩放无关） ---------- */
  const viewShift = { x: 0, y: 0, tx: 0, ty: 0, applied: false, ins: null };
  // 默认视角（HOME）的屏幕右、上方向，用来算默认视角下各建筑在屏幕上的位置
  const homeAxes = (() => {
    const d = new THREE.Vector3(Math.sin(HOME.polar) * Math.sin(HOME.az), Math.cos(HOME.polar), Math.sin(HOME.polar) * Math.cos(HOME.az));
    const f = d.negate();
    const r = new THREE.Vector3().crossVectors(f, new THREE.Vector3(0, 1, 0)).normalize();
    return { r, u: new THREE.Vector3().crossVectors(r, f).normalize() };
  })();
  /**
   * insets = {left, right, top, bottom, avoid?}：四边被 HUD 挡住的像素，画面中心挪到空地中间；
   * avoid = {left, bottom, floor}：右上角那张卡片的左边和下边，以及底部控制条的上沿。默认视角下 GPU 岛的标签
   * 要露在卡片下面：先往下多挪一点，挪到最低的建筑碰到控制条还不够，就整体缩小一点。第一次直接到位，之后平滑挪过去。
   */
  function setViewInsets(v) {
    if (disposed) return;
    try {
      const o = obj(v);
      const px = (k, src = o) => clamp(num(src[k], 0), 0, 8000);
      const a = isObj(o.avoid) && num(o.avoid.left) != null && num(o.avoid.bottom) != null ? o.avoid : null;
      viewShift.ins = {
        left: px('left'), right: px('right'), top: px('top'), bottom: px('bottom'),
        avoid: a ? { left: px('left', a), bottom: px('bottom', a), floor: num(a.floor) != null ? px('floor', a) : null } : null,
      };
      const first = !viewShift.applied || o.instant === true;
      resize();
      if (first) {
        viewShift.x = viewShift.tx;
        viewShift.y = viewShift.ty;
        applyViewShift();
      }
    } catch (err) {
      report('setViewInsets', err);
    }
  }
  /** 算出画面要挪多少（写进 viewShift.tx/ty），返回缩放系数（1 是不缩小） */
  function planViewShift(w, h, baseH) {
    const ins = viewShift.ins;
    if (!ins) {
      viewShift.tx = 0;
      viewShift.ty = 0;
      return 1;
    }
    let sx = (ins.left - ins.right) / 2;
    let sy = (ins.top - ins.bottom) / 2;
    let fit = 1;
    // avoid 是给老城默认视角配的（GPU 岛的标签露在中台卡片下面）；群岛的其他视图（全景、街区、电厂……）不用它
    const av = W.enabled && W.viewName && W.viewName !== 'oldtown' ? null : ins.avoid;
    const island = buildings.get('remote-island');
    if (av && island && island.label) {
      const t = HOME.target;
      const rel = (p) => [(p.x - t.x) * homeAxes.r.x + (p.y - t.y) * homeAxes.r.y + (p.z - t.z) * homeAxes.r.z,
        (p.x - t.x) * homeAxes.u.x + (p.y - t.y) * homeAxes.u.y + (p.z - t.z) * homeAxes.u.z];
      const k0 = h / baseH; // 缩放 1 时一格多少像素
      const [ix, iy] = rel(island.label.obj.position);
      const lw = Math.max(island.label.w || 0, 200), lh = Math.max(island.label.h || 0, 56);
      let low = 0; // 最低的建筑（规划局一带）在默认视角下比中心低多少格
      for (const [id, s] of Object.entries(SITE)) if (id !== 'remote-island') low = Math.min(low, rel(_v.set(s.x, 0, s.z))[1]);
      const c1 = av.bottom + 8; // 岛的标签顶部要在这条线下面
      const c2 = (av.floor ?? h) - 6; // 最低的建筑不要掉到这条线下面
      const labelTop = (s, S) => h / 2 + S - iy * k0 * s - lh;
      if (w / 2 + sx + ix * k0 + lw / 2 > av.left - 6 && labelTop(1, sy) < c1) {
        const need = c1 - labelTop(1, sy);
        const room = c2 - (h / 2 + sy - low * k0);
        if (need <= room) sy += need;
        else {
          fit = clamp((c2 - c1 - lh) / ((iy - low) * k0), 0.7, 1);
          sy = c1 - h / 2 + iy * k0 * fit + lh;
        }
      }
    }
    viewShift.tx = sx;
    viewShift.ty = sy;
    return fit;
  }
  function applyViewShift() {
    viewShift.applied = true;
    if (Math.abs(viewShift.x) < 0.25 && Math.abs(viewShift.y) < 0.25) {
      if (camera.view && camera.view.enabled) camera.clearViewOffset();
      return;
    }
    camera.setViewOffset(size.w, size.h, -viewShift.x, -viewShift.y, size.w, size.h);
  }
  let ro = null;
  if (typeof ResizeObserver !== 'undefined') {
    ro = new ResizeObserver(() => resize());
    ro.observe(rootEl);
  } else window.addEventListener('resize', resize);
  resize();

  function setQuality(q) {
    if (disposed) return;
    try {
      const next = q === 'low' ? 'low' : 'high';
      if (next === quality) return;
      quality = next;
      perf.dpr = null;
      renderer.setPixelRatio(pixelRatioFor(quality));
      key.castShadow = quality === 'high';
      cloudSea.setQuality(quality);
      resize();
    } catch (err) {
      report('setQuality', err);
    }
  }

  /* ---------- 14.4 主循环 ---------- */
  function step(dt) {
    time += dt;
    frameCount++;
    U.time.value = time;
    beltTex.offset.x -= (BELT_SPEED / BELT_TILE) * dt * (S.has ? (S.alive === false ? 0 : S.alive === null ? 0.45 : 1) : 0.6);
    updateEnvironment(dt);
    updateBuildings(dt);
    updateCargo(dt);
    updateEffects(dt);
    updateCamera(dt);
    if (W.api) {
      try {
        W.api.update(dt, time);
      } catch (err) {
        if (!W.updErr) { W.updErr = true; report('world.update', err); }
      }
    }
  }
  function draw(dt) {
    updatePicking();
    renderer.render(scene, camera);
    labelRenderer.render(scene, camera);
    declutterLabels(dt);
  }
  /** 调试用：不等动画帧，直接按固定步长推进 sec 秒再画一帧（给无头浏览器截图看动画中途的样子） */
  function advance(sec, fps = 30) {
    try {
      const dt = 1 / clamp(num(fps, 30), 5, 120);
      const n = Math.min(20000, Math.round(clamp(num(sec, 0), 0, 600) / dt));
      for (let i = 0; i < n; i++) {
        simOffset += dt * 1000;
        step(dt);
      }
      lastFrame = nowMs();
      draw(dt);
    } catch (err) {
      report('_advance', err);
    }
  }
  // 自适应分辨率：连续几秒低于约 45 帧就把像素比往下调一档（不低于 1，不超过画质上限）
  const perf = { acc: 0, n: 0, since: 0, dpr: null };
  function watchPerf(rawDt) {
    if (rawDt <= 0 || rawDt > 0.25) return;
    perf.acc += rawDt;
    perf.n++;
    if (perf.acc < 3) return;
    const avg = perf.acc / perf.n;
    perf.acc = 0;
    perf.n = 0;
    const cur = perf.dpr ?? renderer.getPixelRatio();
    if (avg > 1 / 45 && cur > 1.01) {
      perf.dpr = Math.max(1, Math.round((cur - 0.25) * 4) / 4);
      renderer.setPixelRatio(perf.dpr);
      resize();
    }
  }
  function frame() {
    if (disposed) return;
    const now = nowMs();
    const rawDt = (now - lastFrame) / 1000;
    const dt = clamp(rawDt, 0, 0.1);
    lastFrame = now;
    const hidden = typeof document !== 'undefined' && document.hidden;
    try {
      step(dt);
      if (!hidden) {
        draw(dt);
        watchPerf(rawDt);
      }
    } catch (err) {
      report('frame', err);
    }
    if (hidden) timerId = setTimeout(frame, 250); // 页面看不见时降到每秒 4 帧，只推进状态不渲染
    else rafId = requestAnimationFrame(frame);
  }
  function onVisibility() {
    if (disposed) return;
    if (!document.hidden) {
      clearTimeout(timerId);
      cancelAnimationFrame(rafId);
      lastFrame = nowMs();
      rafId = requestAnimationFrame(frame);
    }
  }
  document.addEventListener('visibilitychange', onVisibility);
  rafId = requestAnimationFrame(frame);

  /* ---------- 14.6a 空中群岛（town/static/world/）：只在 portfolio.enabled === true 时动态加载 ---------- */
  /** 群岛的点选目标：不一定有标签（工位、旗）；noHit 只列名字（负结果）；noRegister 只要点选盒子 */
  function addPick(type, id, name, x, y, z, w, h, d, o = {}) {
    const e = { type: String(type), id: String(id), name: str(name), center: new THREE.Vector3(x, y, z), r: Math.max(w, d, 1) * 0.62, top: new THREE.Vector3(x, y + h + 0.3, z), hit: null, disabled: false };
    if (!o.noHit) {
      const hm = new THREE.Mesh(hitGeo, hitMat);
      hm.position.set(x, y, z);
      hm.rotation.y = o.ry || 0;
      hm.scale.set(Math.max(0.05, w), Math.max(0.05, h), Math.max(0.05, d));
      hm.userData = { type: e.type, id: e.id, prio: o.prio ?? 2 };
      hm.visible = false;
      scene.add(hm);
      hm.updateMatrixWorld(true);
      pickables.push(hm);
      e.hit = hm;
    }
    if (!o.noRegister) picks.set(e.type + '|' + e.id, e);
    return e;
  }
  function removePick(e) {
    if (!e) return;
    const k = e.type + '|' + e.id;
    if (picks.get(k) === e) picks.delete(k);
    if (e.hit) {
      const i = pickables.indexOf(e.hit);
      if (i >= 0) pickables.splice(i, 1);
      scene.remove(e.hit);
    }
  }
  function setPickEnabled(e, v) {
    if (!e) return;
    e.disabled = !v;
    if (e.hit) e.hit.layers.set(v ? 0 : 31);
  }
  function setBuildingEnabled(rec, v) {
    if (!rec) return;
    rec.disabled = !v;
    if (rec.hit) rec.hit.layers.set(v ? 0 : 31);
    if (rec.label && !v) rec.label.obj.visible = false;
  }
  function factoryAnchor(type) {
    const f = factories.find((x) => x.type === type);
    if (!f) return null;
    return f.antenna ? f.antenna.clone() : new THREE.Vector3(f.x, 3.2 * f.sc, f.z);
  }
  /** 群岛开关时，老城要配合改的几件事（关掉时全部恢复原样） */
  const SEA_BOX = { box: weatherFx.common.uBox.value.clone(), center: weatherFx.common.uCenter.value.clone() };
  function worldState(s) {
    const on = !!(s && s.enabled);
    if (on) {
      W.enabled = true;
      W.bounds = s.bounds || null;
      W.box = s.box || null;
      setZoomRange(0.3, 5.5);
      const isl = buildings.get('remote-island');
      if (isl && isl.label) isl.label.el.classList.add('tw-t0', 'tw-plant');
      // GPU 岛显存条的"其他"由橙色改灰色，免得和项目色撞
      const seg = B.island && B.island.segs && B.island.segs.other;
      if (seg) { seg.material.color.setHex(0x9aa1aa); seg.material.emissive.setHex(0x9aa1aa); }
      if (!W.cloudOrig) {
        W.cloudOrig = clouds.list.map((c) => ({ rx: c.rx, rz: c.rz, h: c.h }));
        clouds.list.forEach((c) => { c.rx = c.rx * 1.75; c.rz = c.rz * 2.35; c.h += 8; });
      }
    } else {
      if (!W.enabled) return;
      W.enabled = false;
      W.bounds = null;
      W.box = null;
      setZoomRange(0.62, 5.5);
      if (camZoom() < 0.62) setCamZoom(0.62);
      const isl = buildings.get('remote-island');
      if (isl && isl.label) isl.label.el.classList.remove('tw-t0', 'tw-plant');
      const seg = B.island && B.island.segs && B.island.segs.other;
      if (seg) { seg.material.color.setHex(0xf2a65a); seg.material.emissive.setHex(0xf2a65a); }
      if (W.cloudOrig) { clouds.list.forEach((c, i) => Object.assign(c, W.cloudOrig[i])); W.cloudOrig = null; }
      weatherFx.common.uBox.value.copy(SEA_BOX.box);
      weatherFx.common.uCenter.value.copy(SEA_BOX.center);
      resetShadows();
      for (const r of buildings.values()) if (r.label) r.label.obj.visible = true;
      labelRenderer.domElement.classList.remove('tw-region');
      lastLabelMode = '__';
    }
  }
  /** 某个建筑（老城的或群岛的）在哪：{x, z, r}；没有这个编号返回 null */
  function buildingAt(id) {
    const r = buildings.get(String(id));
    return r ? { x: r.center.x, z: r.center.z, r: r.hitR } : null;
  }
  // 交给 world/ 模块的工具箱：材质（mat / patchMat 带积雪和云影）、单位几何体 G、老城的合批 Batch / Bld 和材质表 M、
  // 老城的占地网格（occRect / occFree）、悬链线 catenary、建筑登记、标签、点选、一次性特效
  const kit = {
    scene, camera, controls, G, M, PAL, STATUS_HEX, SITE, HOME, CAM_DIST, env, B, zoom: () => camZoom(),
    patchMat, mat, dynMat, basicMat, track, Batch, Bld, staticBatch, catenary, occRect, occFree,
    rockGeometry, rootsGeometry, debrisAround, falls, envMat,
    addBuilding, removeBuilding, setLabel, setLabelName, addPick, removePick, setPickEnabled, setBuildingEnabled, buildingAt,
    factoryAnchor, worldState, clockNow, nowMs: () => nowMs(), puff, burst, ring, report,
  };
  function loadWorld() {
    if (W.api || W.loading || W.failed || disposed) return;
    W.loading = true;
    import('./world/index.js').then((mod) => {
      W.loading = false;
      if (disposed) return;
      W.api = mod.createWorld(kit);
      if (W.layers) W.api.setLayers(W.layers);
      if (W.filter) W.api.setFilter(W.filter);
      worldFeed();
    }).catch((err) => {
      W.loading = false;
      W.failed = true;
      report('world', err);
    });
  }
  function worldFeed() {
    const want = isObj(W.portfolio) && W.portfolio.enabled === true;
    if (!W.api) { if (want) loadWorld(); return; }
    try {
      const on = W.api.setPortfolio(W.portfolio, W.state);
      if (on && W.pendingView) {
        const pv = W.pendingView;
        W.pendingView = null;
        setView(pv.v, { ...pv.opt, instant: true });
      }
    } catch (err) {
      report('world.setPortfolio', err);
    }
  }
  /** 默认视角（HOME 方位）下，把一个外包框装进 HUD 之间的空地：返回镜头目标点和缩放 */
  function fitBox(box) {
    const r = homeAxes.r, u = homeAxes.u, h = num(box.h, 10);
    let a0 = Infinity, a1 = -Infinity, b0 = Infinity, b1 = -Infinity;
    for (const x of [box.x0, box.x1]) for (const z of [box.z0, box.z1]) for (const y of [0, h]) {
      const sr = x * r.x + y * r.y + z * r.z, su = x * u.x + y * u.y + z * u.z;
      a0 = Math.min(a0, sr); a1 = Math.max(a1, sr); b0 = Math.min(b0, su); b1 = Math.max(b1, su);
    }
    const cr = (a0 + a1) / 2, cu = (b0 + b1) / 2;
    const det = r.x * u.z - r.z * u.x;
    const ins = viewShift.ins || { left: 0, right: 0, top: 0, bottom: 0 };
    const fw = clamp((size.w - ins.left - ins.right) / size.w, 0.3, 1), fh = clamp((size.h - ins.top - ins.bottom) / size.h, 0.3, 1);
    // box.padPx：外包框之外还要留的屏幕像素（例如挂在最下面那块地台下方的标签），{top, bottom}
    const pad = obj(box.padPx), pt = clamp(num(pad.top, 0), 0, 400), pb = clamp(num(pad.bottom, 0), 0, 400);
    const vh = VIEW.h, vw = VIEW.w;
    const hFree = clamp(size.h * fh - pt - pb, size.h * 0.25, size.h);
    let zoom = Math.min((vw * fw) / Math.max(1, a1 - a0), (vh * (hFree / size.h)) / Math.max(1, b1 - b0)) * 0.98;
    zoom = clamp(zoom, ZOOM.min, ZOOM.max);
    // 留出来的像素换成世界单位，镜头目标往下挪一半：外包框整体往上让
    const ppu = (size.h * zoom) / vh, d = (pb - pt) / 2 / Math.max(1e-3, ppu);
    const cu2 = cu - d;
    const tx2 = (cr * u.z - r.z * cu2) / det, tz2 = (r.x * cu2 - cr * u.x) / det;
    return { target: new THREE.Vector3(tx2, 0, tz2), zoom };
  }
  const HOME_OFFSET = new THREE.Vector3(Math.sin(HOME.polar) * Math.sin(HOME.az), Math.cos(HOME.polar), Math.sin(HOME.polar) * Math.cos(HOME.az));
  // 开场镜头：从主堡东南的低处贴着云海绕到默认视角（约 4 秒）。系统开了"减少动态效果"、或者调用方不要（intro: false）就不做；
  // 中途有人拖动、点视图、飞去别处，就让给他
  let reduceMotion = false;
  try { reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { /* ignore */ }
  let introOff = false;
  try { introOff = new URLSearchParams(location.search).get('intro') === '0'; } catch (e) { /* ignore */ } // 截图时加 ?intro=0，构图才是确定的
  if (opts.intro !== false && !reduceMotion && !introOff) {
    const d = distFor(0.6), az = HOME.az - 1.25, pol = 1.4;
    controls.target.set(HOME.target.x + 26, 0, HOME.target.z - 4);
    camera.position.set(controls.target.x + d * Math.sin(pol) * Math.sin(az), d * Math.cos(pol), controls.target.z + d * Math.sin(pol) * Math.cos(az));
    controls.update();
    flyTo = { t: 0, dur: 4.2, fromT: controls.target.clone(), toT: HOME.target.clone(), fromZ: 0.6, toZ: HOME.zoom, offset: camera.position.clone().sub(controls.target), toOffset: HOME_OFFSET.clone() };
    controls.addEventListener('start', () => { if (flyTo && flyTo.dur === 4.2) flyTo = null; });
  }
  function flyToView(target, zoom, instant) {
    flyTo = { t: 0, dur: instant ? 0 : 1.3, fromT: controls.target.clone(), toT: target.clone(), fromZ: camZoom(), toZ: zoom, offset: camera.position.clone().sub(controls.target), toOffset: HOME_OFFSET.clone() };
    if (instant) updateCamera(0);
  }
  function setView(name, o) {
    if (disposed) return false;
    try {
      const opt = obj(o);
      const v = str(name).trim();
      if (!v) return false;
      const home = v === 'oldtown' || v === 'home' || v === 'H' || v === 'h';
      const vn = home ? 'oldtown' : v;
      if (W.viewName !== vn) {
        W.viewName = vn;
        if (viewShift.ins) resize(); // 老城视角才让 GPU 岛的标签避开中台卡片
      }
      if (home) {
        W.pendingView = null;
        flyToView(HOME.target, clamp(HOME.zoom, ZOOM.min, ZOOM.max), opt.instant === true);
        return true;
      }
      if (!W.enabled || !W.api) {
        // 群岛还没加载（或这次没有 portfolio）：先记下，加载好再飞
        W.pendingView = { v, opt };
        return buildings.has(v) ? focus(v, o) : false;
      }
      W.pendingView = null;
      const slotKey = /^[1-4]$/.test(v) ? W.api.projectForSlot(+v) : null;
      const box = W.api.viewBox(slotKey || v);
      if (box) {
        const f = fitBox(box);
        flyToView(f.target, num(opt.zoom) ?? f.zoom, opt.instant === true);
        return true;
      }
      return focus(v, o);
    } catch (err) {
      report('setView', err);
      return false;
    }
  }
  function setLayers(l) {
    if (disposed) return null;
    try {
      W.layers = l == null ? null : l;
      return W.api ? W.api.setLayers(l) : null;
    } catch (err) {
      report('setLayers', err);
      return null;
    }
  }
  function setFilter(k) {
    if (disposed) return;
    try {
      W.filter = k ? str(k) : null;
      if (W.api) W.api.setFilter(W.filter);
    } catch (err) {
      report('setFilter', err);
    }
  }

  /* ---------- 14.5 给 HUD 的建筑屏幕位置 ---------- */
  function buildingsList() {
    const out = [];
    if (disposed) return out;
    try {
      for (const rec of buildings.values()) {
        const L = rec.label;
        const pos = L ? L.obj.position : _v.set(rec.x, rec.labelY, rec.z);
        _v2.copy(pos).project(camera);
        const vis = _v2.z >= -1 && _v2.z <= 1 && _v2.x >= -1.05 && _v2.x <= 1.05 && _v2.y >= -1.05 && _v2.y <= 1.05;
        const x = ((_v2.x + 1) / 2) * size.w;
        let y = ((1 - _v2.y) / 2) * size.h;
        if (L) {
          if (L.dirty) {
            const h = L.el.offsetHeight;
            if (h > 0) { L.h = h; L.w = L.el.offsetWidth || L.w; L.dirty = false; }
          }
          const shown = W.enabled ? L.obj.visible !== false && L.vis !== false : lastLabelMode !== 'tw-tiny' || L.el.classList.contains('tw-keep');
          if (shown) y = L.below ? y + 5 + L.shift : y - (L.h + 5 + L.shift);
        }
        out.push({ id: rec.id, name: rec.label ? rec.label.name : rec.name, screen: { x, y }, visible: vis });
      }
      // 群岛的点选目标（工位、旗、反应堆、门楼……）和只列名字的条目（负结果、自动化钟）
      if (W.enabled) {
        for (const e of picks.values()) {
          if (e.type === 'building' && buildings.has(e.id)) continue;
          _v2.copy(e.top).project(camera);
          const vis = !e.disabled && _v2.z >= -1 && _v2.z <= 1 && _v2.x >= -1.05 && _v2.x <= 1.05 && _v2.y >= -1.05 && _v2.y <= 1.05;
          out.push({ id: e.id, type: e.type, name: e.name, screen: { x: ((_v2.x + 1) / 2) * size.w, y: ((1 - _v2.y) / 2) * size.h }, visible: vis });
        }
      }
    } catch (err) {
      report('buildings', err);
    }
    return out;
  }

  /* ---------- 14.6 释放 ---------- */
  function dispose() {
    if (disposed) return;
    disposed = true;
    cancelAnimationFrame(rafId);
    clearTimeout(timerId);
    document.removeEventListener('visibilitychange', onVisibility);
    cvs.removeEventListener('pointermove', onPointerMove);
    cvs.removeEventListener('pointerdown', onPointerDown);
    window.removeEventListener('pointerup', onPointerUp);
    cvs.removeEventListener('dblclick', onDblClick);
    cvs.removeEventListener('pointerleave', onPointerLeave);
    if (ro) ro.disconnect();
    else window.removeEventListener('resize', resize);
    if (W.api) { try { W.api.dispose(); } catch (e) { /* ignore */ } W.api = null; }
    controls.dispose();
    scene.traverse((o) => {
      if (o.geometry) disposables.add(o.geometry);
      if (o.material) for (const m of Array.isArray(o.material) ? o.material : [o.material]) disposables.add(m);
    });
    for (const d of disposables) { try { d.dispose(); } catch (e) { /* ignore */ } }
    disposables.clear();
    if (bolt.o.geometry) bolt.o.geometry.dispose();
    renderer.dispose();
    try { renderer.forceContextLoss(); } catch (e) { /* ignore */ }
    rootEl.remove();
    releaseStyle();
  }

  /* ---------- 14.7 对外接口 ---------- */
  const town = {
    setData,
    setEnvironment,
    emit,
    focus,
    buildings: buildingsList,
    setQuality,
    /** 给 HUD 让位（整合时加的，不在规格书接口里）：{left, right, top, bottom} 像素 */
    setViewInsets,
    /** 群岛（设计文档 §2.5）：视图、图层、只看一个项目 */
    setView,
    setLayers,
    setFilter,
    dispose,
    /** 调试用：不等动画帧直接推进若干秒（不在规格书接口里，正式页面不需要调用） */
    _advance: advance,
    /** 调试用：把镜头绕目标点转到指定的方位角和俯仰角（弧度），可选缩放和目标点 */
    _orbit(az, polar, zoom, tx, tz) {
      flyTo = null;
      if (num(tx) != null && num(tz) != null) controls.target.set(tx, 0, tz);
      const d = distFor(clamp(num(zoom) ?? camZoom(), ZOOM.min, ZOOM.max)), p = clamp(num(polar, HOME.polar), controls.minPolarAngle, controls.maxPolarAngle), a = num(az, HOME.az);
      camera.position.set(controls.target.x + d * Math.sin(p) * Math.sin(a), controls.target.y + d * Math.cos(p), controls.target.z + d * Math.sin(p) * Math.cos(a));
      controls.update();
    },
    /** 调试用：屏幕坐标处点到了什么 */
    _pick(x, y) {
      const r = pickAt(x, y);
      const hb = raycaster.intersectObject(cargo.im, false);
      const tasks = [...cargo.tasks.values()].map((t) => {
        _v.copy(t.pos).add(_v2.set(0, 0.5 * t.scale, 0)).project(camera);
        const rect = renderer.domElement.getBoundingClientRect();
        return [t.id, t.status, Math.round(rect.left + ((_v.x + 1) / 2) * rect.width), Math.round(rect.top + ((1 - _v.y) / 2) * rect.height), +t.scale.toFixed(2)];
      });
      return { result: r, boxHits: hb.length, count: cargo.im.count, tasks };
    },
    /** 调试用：某个标签这一帧的排布（显没显示、屏幕位置、尺寸、优先级、挪了多少） */
    _label(id) {
      const r = buildings.get(String(id));
      const L = r && r.label;
      if (!L) return null;
      return { vis: L.vis !== false, shown: L.obj.visible !== false, sx: Math.round(L.sx ?? -1), sy: Math.round(L.sy ?? -1), w: L.w, h: L.h, prio: r.prio, shift: Math.round(L.shift || 0), below: !!L.below, levels: r.levels, cls: L.el.className };
    },
    /** 调试用：渲染统计 */
    stats() {
      let labelsShown = 0;
      for (const r of buildings.values()) if (r.label && r.label.vis && r.label.obj.visible !== false && r.label.el.offsetParent !== null) labelsShown++;
      return { frames: frameCount, dpr: renderer.getPixelRatio(), time: +time.toFixed(2), zoom: +camZoom().toFixed(3), target: controls.target.toArray().map((v) => +v.toFixed(1)), calls: renderer.info.render.calls, triangles: renderer.info.render.triangles, labels: labelsShown, labelMode: lastLabelMode, world: W.api ? W.api.stats() : W.failed ? 'failed' : null, picks: picks.size, geometries: renderer.info.memory.geometries, textures: renderer.info.memory.textures, boxes: cargo.im.count, dots: dots.im.count, puffs: smoke.puffs.length, factories: factories.length, snow: +env.snowCover.toFixed(2), wet: +env.wet.toFixed(2), quality, env: { weather: env.weather, flash: +env.flash.toFixed(2), storm: +env.cur.storm.toFixed(2), cloud: +env.cur.cloud.toFixed(2), daylight: +env.cur.daylight.toFixed(2), sunEl: +(env.sunEl / DEG).toFixed(1), top: '#' + sky.m.uniforms.uTop.value.getHexString(), hemi: +hemi.intensity.toFixed(2), key: +key.intensity.toFixed(2) } };
    },
  };
  return town;
}

/* ================================================================
 * 15. 程序化纹理（不加载外部图片）
 * ================================================================ */
function makeBeltTexture() {
  const c = document.createElement('canvas');
  c.width = 64;
  c.height = 64;
  const g = c.getContext('2d');
  g.fillStyle = '#33363f';
  g.fillRect(0, 0, 64, 64);
  g.fillStyle = 'rgba(0,0,0,0.28)';
  g.fillRect(0, 0, 4, 64);
  g.strokeStyle = '#6c707d';
  g.lineWidth = 8;
  g.lineCap = 'round';
  g.lineJoin = 'round';
  g.beginPath();
  g.moveTo(18, 12);
  g.lineTo(40, 32);
  g.lineTo(18, 52);
  g.stroke();
  const t = new THREE.CanvasTexture(c);
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4;
  return t;
}
function makeRadialTexture() {
  const c = document.createElement('canvas');
  c.width = 64;
  c.height = 64;
  const g = c.getContext('2d');
  const grd = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  grd.addColorStop(0, 'rgba(255,255,255,1)');
  grd.addColorStop(0.4, 'rgba(255,255,255,0.45)');
  grd.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = grd;
  g.fillRect(0, 0, 64, 64);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}
