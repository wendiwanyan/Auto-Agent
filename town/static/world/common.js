/**
 * 群岛共用的积木：顶点色合批、每个"归属"（一块地台、电厂、大道……）一套材质、文字图集、实例化的灯和小货箱。
 *
 * 为了把绘制调用压在预算内（§2.8：高画质 ≤450），一块地台的静态部件按"层"合成几块网格：
 *   solid 普通实体（顶点色）· glow 夜里会亮的窗（顶点色当自发光）· glass 玻璃 · blue/wire 蓝图（计划中的工位）
 *   gold 金边（过了关卡）· led 发光字牌 · sign 漆面字牌 · neon 常亮的霓虹（对话亭）· evid 证据等级的小奖章（图层可单独开关）
 * 每层一块网格、一种材质，一块地台大约 8 次绘制调用。
 */
import * as THREE from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';

const _m = new THREE.Matrix4();
const _m2 = new THREE.Matrix4();
const _q = new THREE.Quaternion();
const _e = new THREE.Euler();
const _v = new THREE.Vector3();
const _s = new THREE.Vector3();
const _c = new THREE.Color();

export const TAU = Math.PI * 2;
export const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
export const lerp = (a, b, t) => a + (b - a) * t;
export const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
export const arr = (v) => (Array.isArray(v) ? v : []);
export const obj = (v) => (isObj(v) ? v : {});
export const num = (v, d = null) => (typeof v === 'number' && Number.isFinite(v) ? v : d);
export const str = (v, d = '') => (typeof v === 'string' ? v : v == null ? d : String(v));
export function shortText(s, n) {
  const t = str(s);
  return t.length > n ? t.slice(0, n - 1) + '…' : t;
}
export function makeRng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
export function hashStr(s) {
  let h = 2166136261 >>> 0;
  const t = str(s);
  for (let i = 0; i < t.length; i++) {
    h ^= t.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return h;
}
export function mixHex(a, b, t) {
  const ca = new THREE.Color(a), cb = new THREE.Color(b);
  return ca.lerp(cb, t).getHex();
}
/** "#2aa198" → 0x2aa198；不合法时用后备色 */
export function hexOf(s, fallback = 0x9aa1aa) {
  if (typeof s === 'number' && Number.isFinite(s)) return s >>> 0;
  const m = /^#?([0-9a-f]{6})$/i.exec(str(s).trim());
  return m ? parseInt(m[1], 16) : fallback;
}
export function cssHex(h) { return '#' + (h >>> 0).toString(16).padStart(6, '0'); }

/* ---------- 调色板（状态色只用在箱子和灯上；项目色只用在电线、旗和招牌上，§2.3） ---------- */
export const C = {
  grass: 0x8cc063, grass2: 0x7bb356, grassEdge: 0x6fa24c, sand: 0xe6dcb8, soil: 0x9b8468, soil2: 0x7d6a58, rock: 0x6e625a,
  paving: 0xd9d0ba, paving2: 0xc7bea7, concrete: 0xbab5a7, curb: 0xe6e0cf, asphalt: 0x8f897b, line: 0xe4dcc4,
  cream: 0xefe7d2, cream2: 0xe3d9c0, peach: 0xe8cfae, white: 0xf4f0e6, white2: 0xe9ecea, brick: 0xb9755c, brick2: 0x9a5f4b,
  stone: 0xb9b1a0, stone2: 0x9f978a, teal: 0x3f9d98, mustard: 0xe7b64c, coral: 0xe9785b, navy: 0x3b4a6b, slate: 0x5b6475,
  roofRed: 0xc4654b, roofTeal: 0x4fa394, roofSlate: 0x566684, roofBrown: 0x8f5d40, roofBlue: 0x4f7fb6, roofOrange: 0xcf8440, roofPurple: 0x7868b8,
  metal: 0xb9c0ca, metalDark: 0x5a616e, iron: 0x3f434d, gold: 0xd9b04c, silver: 0xc9d1db, wood: 0x9b6b43, woodDark: 0x6d4a30,
  beltBed: 0x4a4e5c, beltRail: 0xd9a441, hazard: 0xf1c232, red: 0xd94a3d, paper: 0xfbf6ea, chalk: 0xf1eee6, tarp: 0x7f90a6,
  glassC: 0xa9dcf2, win: 0xffd38a, winCool: 0x9fe6ff, trunk: 0x8a5a3a, black: 0x24262c, gray: 0x9aa1aa, fogGray: 0xb3b8bf,
};
export const STATUS = { queued: 0x4f8dff, wait: 0xffb52e, done: 0x3ccb6c, failed: 0xff4d4d, running: 0xffffff, off: 0x59606b, blue: 0x6f9bd8, dust: 0xb59f7f };
/** 光柱（街区最急的一种状态，§2.5）：颜色、闪法 */
export const HEALTH = {
  blocked: { col: 0xff4d4d, mode: 'steady', text: '卡住', icon: '⛔', rank: 1, cls: 'tw-bad' },
  waiting_user: { col: 0xffb52e, mode: 'flash', text: '等你', icon: '✋', rank: 2, cls: 'tw-wait' },
  waiting_gpu: { col: 0x59606b, mode: 'off', text: '等卡', icon: '🔌', rank: 3, cls: 'tw-off' },
  stale: { col: 0xb59f7f, mode: 'dust', text: '停摆', icon: '💤', rank: 4, cls: 'tw-dust' },
  paused: { col: 0x6f9bd8, mode: 'steady', text: '你暂停了', icon: '⏸', rank: 5, cls: 'tw-blue' },
  waiting_result: { col: 0xf4f7ff, mode: 'breathe', text: '等结果', icon: '⏳', rank: 6, cls: '' },
  running: { col: 0x3ccb6c, mode: 'steady', text: '在跑', icon: '▶', rank: 7, cls: 'tw-ok' },
  unknown: { col: 0x8a919c, mode: 'off', text: '状态未知', icon: '？', rank: 8, cls: 'tw-off' },
};
export const DRIVER_TEXT = { session: '会话', hub: '中台规则', cron: '外部定时任务', user: '你本人', none: '没人管' };
export const BLOCKER_TEXT = { gpu: '等卡', decision: '等你', user: '等你', result: '等结果', engineering: '工程卡住' };

/* ---------- 顶点色合批 ---------- */
const UV_BASES = new Set(['led', 'sign']);
const UV_LAYERS = { has: (layer) => UV_BASES.has(String(layer).split('@')[0]) };
function colorize(g, hex) {
  const n = g.attributes.position.count;
  _c.setHex(hex);
  const col = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) { col[i * 3] = _c.r; col[i * 3 + 1] = _c.g; col[i * 3 + 2] = _c.b; }
  g.setAttribute('color', new THREE.BufferAttribute(col, 3));
}
export class VBatch {
  constructor() { this.L = new Map(); this.parts = 0; }
  push(layer, g) {
    let a = this.L.get(layer);
    if (!a) this.L.set(layer, (a = []));
    a.push(g);
    this.parts++;
  }
  /** geo 必须只有 position、normal（字牌层还要 uv）；会被复制，不改原件 */
  add(layer, geo, hex, matrix) {
    const g = geo.clone();
    if (matrix) g.applyMatrix4(matrix);
    if (!UV_LAYERS.has(layer) && g.attributes.uv) g.deleteAttribute('uv');
    if (UV_LAYERS.has(layer) && !g.attributes.uv) g.setAttribute('uv', new THREE.Float32BufferAttribute(new Float32Array(g.attributes.position.count * 2), 2));
    colorize(g, hex);
    this.push(layer, g);
  }
  /** 已经带好颜色（和 uv）的几何体直接收下 */
  addRaw(layer, g) { this.push(layer, g); }
  /**
   * 合成网格挂到 parent 上。mats[layer] 是材质；没有材质的层跳过。
   * 返回 {layer: mesh}
   */
  build(parent, mats) {
    const out = {};
    for (const [layer, list] of this.L) {
      if (!list.length) continue;
      // 层名可以带 @标签（例如 'solid@stones'）：用 solid 的材质，但单独成一块网格，图层开关按标签找
      const [base, tagged] = layer.split('@');
      const tag = tagged || (base === 'evid' ? 'evid' : null);
      const m = mats[base] || (base === 'evid' ? mats.solid : null);
      if (!m) { list.forEach((g) => g.dispose()); continue; }
      let merged = null;
      try {
        merged = list.length === 1 ? list[0] : mergeGeometries(list, false);
      } catch (e) { merged = null; }
      if (list.length > 1) list.forEach((g) => g.dispose());
      if (!merged) continue;
      merged.computeBoundingSphere();
      const mesh = new THREE.Mesh(merged, m);
      const opaque = !(base === 'blue' || base === 'wire' || base === 'glass');
      mesh.castShadow = opaque && base !== 'led' && base !== 'sign';
      mesh.receiveShadow = opaque;
      mesh.matrixAutoUpdate = false;
      mesh.updateMatrix();
      mesh.userData.tag = tag;
      if (base === 'blue' || base === 'wire') mesh.renderOrder = 2;
      parent.add(mesh);
      out[layer] = mesh;
    }
    this.L.clear();
    return out;
  }
}

/**
 * 在局部坐标系里摆零件。颜色参数可以是 0xRRGGBB（solid 层），也可以是 [0xRRGGBB, '层名']。
 * tf(hex, layer) 可选：整体改色改层（蓝图、粉笔白、灰尘……），返回 [hex, layer] 或 null（跳过）。
 */
export class VBld {
  constructor(kit, batch, x = 0, z = 0, ry = 0, sc = 1, y = 0) {
    this.G = kit.G;
    this.batch = batch;
    this.tf = null;
    this.base = new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), ry), new THREE.Vector3(sc, sc, sc));
  }
  put(geo, col, x, y, z, sx, sy, sz, rx = 0, ry = 0, rz = 0) {
    let hex = col, layer = 'solid';
    if (Array.isArray(col)) { hex = col[0]; layer = col[1] || 'solid'; }
    if (this.tf) {
      const r = this.tf(hex, layer);
      if (!r) return this;
      [hex, layer] = r;
    }
    _e.set(rx, ry, rz);
    _q.setFromEuler(_e);
    _m.compose(_v.set(x, y, z), _q, _s.set(sx, sy, sz));
    _m2.multiplyMatrices(this.base, _m);
    if (layer === 'blue+wire') {
      this.batch.add('blue', geo, hex, _m2);
      this.batch.add('wire', geo, hex, _m2);
    } else this.batch.add(layer, geo, hex, _m2);
    return this;
  }
  box(c, w, h, d, x = 0, y = 0, z = 0, ry = 0) { return this.put(this.G.box(), c, x, y, z, w, h, d, 0, ry, 0); }
  boxC(c, w, h, d, x = 0, y = 0, z = 0, rx = 0, ry = 0, rz = 0) { return this.put(this.G.boxC(), c, x, y, z, w, h, d, rx, ry, rz); }
  cyl(c, r, h, x = 0, y = 0, z = 0, seg = 10) { return this.put(this.G.cyl(seg), c, x, y, z, r, h, r); }
  cylX(c, r, len, x = 0, y = 0, z = 0, seg = 10) { return this.put(this.G.cylC(seg), c, x, y, z, r, len, r, 0, 0, Math.PI / 2); }
  cylZ(c, r, len, x = 0, y = 0, z = 0, seg = 10) { return this.put(this.G.cylC(seg), c, x, y, z, r, len, r, Math.PI / 2, 0, 0); }
  fr(c, rTop, rBot, h, x = 0, y = 0, z = 0, seg = 10) { return this.put(this.G.fr(rTop / rBot, seg), c, x, y, z, rBot, h, rBot); }
  cone(c, r, h, x = 0, y = 0, z = 0, seg = 6, ry = 0) { return this.put(this.G.cone(seg), c, x, y, z, r, h, r, 0, ry, 0); }
  pyr(c, w, h, d, x = 0, y = 0, z = 0, ry = 0) { return this.put(this.G.pyr(), c, x, y, z, w, h, d, 0, ry, 0); }
  roof(c, w, h, d, x = 0, y = 0, z = 0, ry = 0) { return this.put(this.G.prism(), c, x, y, z, w, h, d, 0, ry, 0); }
  arch(c, w, h, d, x = 0, y = 0, z = 0, ry = 0) { return this.put(this.G.halfCyl(), c, x, y, z, w / 2, h, d, 0, ry, 0); }
  ball(c, r, x = 0, y = 0, z = 0, d = 0) { return this.put(this.G.ico(d), c, x, y, z, r, r, r); }
  hemi(c, r, x = 0, y = 0, z = 0, sy = 1) { return this.put(this.G.hemi(12), c, x, y, z, r, r * sy, r); }
  torus(c, r, t, x = 0, y = 0, z = 0, rx = Math.PI / 2) {
    const k = Math.max(0.02, Math.round((t / r) * 40) / 40); // 比例取整，免得几何体缓存里堆一堆只差一点点的圆环
    return this.put(this.G.torus(1, k, 6, 22), c, x, y, z, r, r, r, rx, 0, 0);
  }
  /** 两点之间的一根方杆 */
  rod(c, a, b, w = 0.12) {
    const dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2];
    const len = Math.hypot(dx, dy, dz);
    if (len < 1e-4) return this;
    const dir = _v.set(dx / len, dy / len, dz / len);
    _q.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
    const e = new THREE.Euler().setFromQuaternion(_q);
    return this.put(this.G.boxC(), c, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2, w, len, w, e.x, e.y, e.z);
  }
  /** 局部坐标 → 世界坐标 */
  world(x, y, z, out = new THREE.Vector3()) { return out.set(x, y, z).applyMatrix4(this.base); }
}

/* ---------- 每个归属一套材质（筛选时整体变淡、停摆时落灰、夜里开关窗灯） ---------- */
export function makeMats(kit, atlas) {
  const { patchMat } = kit;
  const glowU = { value: 0 };
  const solid = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.86, metalness: 0, flatShading: true });
  patchMat(solid);
  const gold = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.3, metalness: 0.78, flatShading: true });
  patchMat(gold);
  const glow = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.35, flatShading: true });
  patchMat(glow, { nosnow: true });
  const base = glow.onBeforeCompile;
  glow.onBeforeCompile = (sh, r) => {
    base(sh, r);
    sh.uniforms.uTwGlow = glowU;
    sh.fragmentShader = sh.fragmentShader
      .replace('#include <common>', '#include <common>\nuniform float uTwGlow;')
      .replace('#include <emissivemap_fragment>', '#include <emissivemap_fragment>\n#ifdef USE_COLOR\ntotalEmissiveRadiance += vColor.rgb * uTwGlow;\n#endif');
  };
  glow.customProgramCacheKey = () => 'tw-world-glow1';
  const glass = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.08, metalness: 0.1, flatShading: true, transparent: true, opacity: 0.55, depthWrite: false });
  patchMat(glass, { nosnow: true });
  const blue = new THREE.MeshBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.2, depthWrite: false, toneMapped: false });
  const wire = new THREE.MeshBasicMaterial({ vertexColors: true, wireframe: true, transparent: true, opacity: 0.62, depthWrite: false, toneMapped: false });
  const led = new THREE.MeshBasicMaterial({ map: atlas.tex, toneMapped: false });
  // 霓虹：白天夜里都一样亮（对话亭的气泡和底座光环）
  const neon = new THREE.MeshBasicMaterial({ vertexColors: true, toneMapped: false });
  const sign = new THREE.MeshStandardMaterial({ map: atlas.tex, roughness: 0.78, metalness: 0 });
  patchMat(sign, { nosnow: true });
  // 天空之城：浮空岩和地台的地面各用一层带细节贴图的材质（顶点色照旧，贴图只添纹理）
  const rock = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.94, metalness: 0, flatShading: true });
  patchMat(rock, { det: 'rock' });
  const ground = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.9, metalness: 0, flatShading: true });
  patchMat(ground, { det: 'tile' });
  if (kit.envMat) { kit.envMat(gold, 1.1); kit.envMat(glass, 1.2); }
  const mats = { solid, gold, glow, glass, blue, wire, led, sign, neon, rock, ground };
  const baseOpacity = {};
  for (const [k, m] of Object.entries(mats)) baseOpacity[k] = m.opacity;
  const state = { fade: 1, tint: 0xffffff };
  return {
    mats,
    glowU,
    /** 1 正常；0.25 筛选时的其他街区 */
    setFade(f) {
      if (Math.abs(f - state.fade) < 1e-3) return;
      state.fade = f;
      for (const [k, m] of Object.entries(mats)) {
        const op = baseOpacity[k] * f;
        const tr = op < 0.999 || k === 'glass' || k === 'blue' || k === 'wire';
        if (m.transparent !== tr) { m.transparent = tr; m.needsUpdate = true; }
        m.opacity = op;
        m.depthWrite = !tr;
      }
    },
    /** 整体染色（停摆落灰 0xcfc4b2；正常 0xffffff） */
    setTint(hex) {
      if (state.tint === hex) return;
      state.tint = hex;
      for (const k of ['solid', 'gold', 'glow', 'sign']) mats[k].color.setHex(k === 'sign' ? mixHex(0xffffff, hex, 0.6) : hex);
    },
    dispose() { for (const m of Object.values(mats)) m.dispose(); },
  };
}

/* ---------- 文字图集：所有字牌共用一张画布 ---------- */
const STYLES = {
  plaque: { bg: '#f4ead2', fg: '#3b2f22', bd: '#8a6a46' },
  dark: { bg: '#2b3242', fg: '#f2f4f8', bd: '#121722' },
  led: { bg: '#120d08', fg: '#ffbe3a', bd: '#000000', glow: '#ff9a00' },
  ledg: { bg: '#07140c', fg: '#6dff9a', bd: '#000000', glow: '#1aff6a' },
  ledr: { bg: '#170707', fg: '#ff6a5a', bd: '#000000', glow: '#ff2a1a' },
  ledw: { bg: '#0b0f18', fg: '#e8f0ff', bd: '#000000', glow: '#9fc8ff' },
  chalk: { bg: '#f7f5ef', fg: '#6b6b6b', bd: '#c9c4b8' },
  warn: { bg: '#f2b33d', fg: '#2a1c04', bd: '#9a6a10' },
  bad: { bg: '#c8352f', fg: '#ffffff', bd: '#7a1612' },
  ok: { bg: '#2f9a58', fg: '#ffffff', bd: '#1a5a32' },
  blue: { bg: '#5d7088', fg: '#eef3f9', bd: '#3c4a5c' },
  stone: { bg: '#d9d4ca', fg: '#45413b', bd: '#9c958a' },
  muted: { bg: '#8b8f97', fg: '#f4f4f4', bd: '#5d6168' },
  gold: { bg: '#3a2c08', fg: '#ffd56a', bd: '#a07a1a' },
  bp: { bg: '#1d3b66', fg: '#cfe6ff', bd: '#6fa8ff' },
  screen: { bg: '#082633', fg: '#8ff6ff', bd: '#0d4a5e', glow: '#3fd8ff' },
};
export class Atlas {
  constructor(w = 2048, h = 2048) {
    this.W = w;
    this.H = h;
    this.cv = document.createElement('canvas');
    this.cv.width = w;
    this.cv.height = h;
    this.g = this.cv.getContext('2d');
    this.tex = new THREE.CanvasTexture(this.cv);
    this.tex.colorSpace = THREE.SRGBColorSpace;
    this.tex.anisotropy = 8;
    this.cells = new Map();
    this.x = 4;
    this.y = 4;
    this.rowH = 0;
    this.dirty = false;
    this.full = false;
    this.blank = this.cell(' ', 'plaque');
  }
  /** style 可以是上面的名字，或者 'p#rrggbb'（项目色底白字） */
  cell(text, style = 'plaque') {
    const key = style + '|' + text;
    const hit = this.cells.get(key);
    if (hit) return hit;
    let st = STYLES[style];
    if (!st && /^p#[0-9a-f]{6}$/i.test(style)) st = { bg: style.slice(1), fg: '#ffffff', bd: 'rgba(0,0,0,0.35)' };
    if (!st) st = STYLES.plaque;
    const g = this.g;
    const lines = str(text).split('\n').slice(0, 4);
    const fs = 28, lh = 34, pad = 9;
    const font = `700 ${fs}px system-ui,-apple-system,"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC","Microsoft YaHei",sans-serif`;
    g.font = font;
    let tw = 0;
    for (const l of lines) tw = Math.max(tw, g.measureText(l).width);
    const w = Math.min(this.W - 8, Math.ceil(tw + pad * 2)), h = lines.length * lh + pad * 2 - 6;
    if (this.x + w + 4 > this.W) { this.x = 4; this.y += this.rowH + 6; this.rowH = 0; }
    if (this.y + h + 4 > this.H) { this.full = true; return this.blank || { u0: 0, v0: 0, u1: 0.001, v1: 0.001, aspect: 1 }; }
    const x = this.x, y = this.y;
    // 底和边
    g.save();
    g.fillStyle = st.bd;
    roundRect(g, x, y, w, h, 9);
    g.fill();
    g.fillStyle = st.bg;
    roundRect(g, x + 3, y + 3, w - 6, h - 6, 7);
    g.fill();
    g.fillStyle = st.fg;
    g.font = font;
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    if (st.glow) { g.shadowColor = st.glow; g.shadowBlur = 9; }
    lines.forEach((l, i) => g.fillText(l, x + w / 2, y + pad + lh / 2 + i * lh - 3));
    g.restore();
    this.x += w + 6;
    this.rowH = Math.max(this.rowH, h);
    this.dirty = true;
    const c = { u0: x / this.W, v0: 1 - (y + h) / this.H, u1: (x + w) / this.W, v1: 1 - y / this.H, aspect: w / h };
    this.cells.set(key, c);
    return c;
  }
  flush() {
    if (this.dirty) { this.tex.needsUpdate = true; this.dirty = false; }
  }
  dispose() { this.tex.dispose(); }
}
function roundRect(g, x, y, w, h, r) {
  g.beginPath();
  g.moveTo(x + r, y);
  g.lineTo(x + w - r, y);
  g.quadraticCurveTo(x + w, y, x + w, y + r);
  g.lineTo(x + w, y + h - r);
  g.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  g.lineTo(x + r, y + h);
  g.quadraticCurveTo(x, y + h, x, y + h - r);
  g.lineTo(x, y + r);
  g.quadraticCurveTo(x, y, x + r, y);
  g.closePath();
}

/**
 * 字牌：一块带 uv 的四边形，朝局部 +z。h 是字牌高度（世界单位），宽度按文字比例。
 * layer 'led' 发光、'sign' 漆面。返回字牌宽度。
 */
export function plaque(batch, atlas, layer, text, style, matrix, h = 0.8, maxW = 99) {
  const c = atlas.cell(text, style);
  let w = h * c.aspect;
  if (w > maxW) { h *= maxW / w; w = maxW; }
  const pos = [-w / 2, 0, 0, w / 2, 0, 0, w / 2, h, 0, -w / 2, 0, 0, w / 2, h, 0, -w / 2, h, 0];
  const uv = [c.u0, c.v0, c.u1, c.v0, c.u1, c.v1, c.u0, c.v0, c.u1, c.v1, c.u0, c.v1];
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('normal', new THREE.Float32BufferAttribute([0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1], 3));
  g.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
  g.setAttribute('color', new THREE.Float32BufferAttribute(new Array(18).fill(1), 3));
  if (matrix) g.applyMatrix4(matrix);
  batch.addRaw(layer, g);
  return w;
}
/** 在 VBld 的局部坐标里立一块字牌（ry 是绕 y 的朝向，0 朝 +z） */
export function plaqueAt(b, atlas, layer, text, style, x, y, z, h = 0.8, ry = 0, maxW = 99) {
  _e.set(0, ry, 0);
  _q.setFromEuler(_e);
  _m.compose(_v.set(x, y, z), _q, _s.set(1, 1, 1));
  _m2.multiplyMatrices(b.base, _m);
  return plaque(b.batch, atlas, layer, text, style, _m2.clone(), h, maxW);
}

/* ---------- 实例化的小灯（工位状态灯、闸灯、钟的活着灯……） ---------- */
export class LampSet {
  constructor(kit, parent, cap = 900) {
    this.cap = cap;
    this.mat = new THREE.MeshBasicMaterial({ toneMapped: false });
    this.im = new THREE.InstancedMesh(kit.G.ico(1), this.mat, cap);
    this.im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.im.setColorAt(0, _c.set(0xffffff));
    this.im.instanceColor.setUsage(THREE.DynamicDrawUsage);
    this.im.count = 0;
    this.im.frustumCulled = false;
    this.im.castShadow = false;
    parent.add(this.im);
    this.list = [];
    this.free = [];
    this.dirtyM = false;
  }
  add(x, y, z, size, hex, mode = 'on', owner = null) {
    if (this.list.length >= this.cap) return null;
    const L = { x, y, z, size, col: new THREE.Color(hex), mode, owner, ph: Math.random() * TAU, idx: -1, alive: true };
    this.list.push(L);
    this.dirtyM = true;
    return L;
  }
  remove(L) {
    if (!L || !L.alive) return;
    L.alive = false;
    this.dirtyM = true;
  }
  removeOwner(owner) {
    for (const L of this.list) if (L.owner === owner) L.alive = false;
    this.dirtyM = true;
  }
  set(L, hex, mode) {
    if (!L) return;
    if (hex != null) L.col.setHex(hex);
    if (mode) L.mode = mode;
  }
  update(time, fadeOf) {
    if (this.dirtyM) {
      this.list = this.list.filter((L) => L.alive);
      this.list.forEach((L, i) => {
        L.idx = i;
        _m.compose(_v.set(L.x, L.y, L.z), _q.identity(), _s.set(L.size, L.size, L.size));
        this.im.setMatrixAt(i, _m);
      });
      this.im.count = this.list.length;
      this.im.instanceMatrix.needsUpdate = true;
      this.dirtyM = false;
    }
    for (const L of this.list) {
      let k = 1;
      switch (L.mode) {
        case 'blink': k = Math.sin(time * 4.2 + L.ph) > 0 ? 1 : 0.12; break;
        case 'flash': k = Math.sin(time * 7 + L.ph) > 0.1 ? 1.15 : 0.15; break;
        case 'pulse': k = 0.55 + 0.45 * Math.sin(time * 3 + L.ph); break;
        case 'breathe': k = 0.4 + 0.6 * (0.5 + 0.5 * Math.sin(time * 1.3 + L.ph)); break;
        case 'dim': k = 0.38; break;
        case 'off': k = 0.12; break;
        default: k = 1;
      }
      const f = fadeOf ? fadeOf(L.owner) : 1;
      _c.copy(L.col).multiplyScalar(k * (f < 1 ? 0.3 : 1));
      this.im.setColorAt(L.idx, _c);
    }
    if (this.im.instanceColor) this.im.instanceColor.needsUpdate = true;
  }
  dispose() { this.mat.dispose(); this.im.dispose(); }
}

/* ---------- 实例化的小货箱：在跑的工位前，沿流水线往里送 ---------- */
export class MoverSet {
  constructor(kit, parent, cap = 260) {
    this.mat = new THREE.MeshStandardMaterial({ roughness: 0.5, flatShading: true });
    this.im = new THREE.InstancedMesh(kit.G.box(), this.mat, cap);
    this.im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.im.setColorAt(0, _c.set(0xffffff));
    this.im.count = 0;
    this.im.frustumCulled = false;
    this.im.castShadow = true;
    parent.add(this.im);
    this.cap = cap;
    this.lanes = [];
  }
  /** 一条小流水线：从 a 到 b，n 个箱子循环 */
  addLane(a, b, n, hex, owner, speed = 1.6, size = 0.42) {
    const len = a.distanceTo(b);
    this.lanes.push({ a: a.clone(), b: b.clone(), len, n, col: new THREE.Color(hex), owner, speed, size, off: Math.random() * len });
  }
  removeOwner(owner) { this.lanes = this.lanes.filter((l) => l.owner !== owner); }
  update(dt, time, fadeOf) {
    let n = 0;
    for (const L of this.lanes) {
      const f = fadeOf ? fadeOf(L.owner) : 1;
      L.off = (L.off + dt * L.speed) % Math.max(0.01, L.len);
      for (let i = 0; i < L.n && n < this.cap; i++) {
        const s = (L.off + (i * L.len) / L.n) % L.len;
        const t = s / L.len;
        _v.lerpVectors(L.a, L.b, t);
        const k = Math.min(1, s / 0.6, (L.len - s) / 0.6);
        const sz = L.size * Math.max(0.05, k);
        _m.compose(_v, _q.identity(), _s.set(sz, sz, sz));
        this.im.setMatrixAt(n, _m);
        _c.copy(L.col).multiplyScalar(f < 1 ? 0.35 : 1);
        this.im.setColorAt(n, _c);
        n++;
      }
    }
    this.im.count = n;
    this.im.instanceMatrix.needsUpdate = true;
    if (this.im.instanceColor) this.im.instanceColor.needsUpdate = true;
  }
  dispose() { this.mat.dispose(); this.im.dispose(); }
}

/* ---------- 文字 ---------- */
/** 截止的短名字：去掉括号里的补充说明和末尾的"截止"二字 */
export function dlShort(label, n = 10) {
  const t = str(label).replace(/[（(][^）)]*[）)]/g, '').replace(/\s*截止$/, '').trim();
  return shortText(t || str(label), n);
}
/** 机器的短名字：去掉括号，最多留两段"·" */
export function hostShort(label, n = 20) {
  const t = str(label).replace(/[（(][^）)]*[）)]/g, '').split('·').map((x) => x.trim()).filter(Boolean).slice(0, 2).join(' · ');
  return shortText(t || str(label), n);
}
export function daysText(d) {
  if (d == null) return '';
  if (d < 0) return `已过 ${-d} 天`;
  if (d === 0) return '今天';
  return `${d} 天`;
}
export function certMark(c) {
  return c === 'estimated' || c === 'unknown' ? '?' : c === 'conflict' ? '（两说）' : c === 'proposed' ? '（建议）' : '';
}
export function certText(c) {
  return { official: '官方日期', estimated: '估计日期', conflict: '两份档案说法不一', internal: '内部节点', proposed: '建议日期（还没定）', unknown: '日期待核实' }[c] || '';
}
/** 实心门楼只给官方和内部定下的日期；估计、建议、待核实的画虚线 */
export function certSolid(c) { return c === 'official' || c === 'internal'; }
export function fmtMD(ms) {
  if (ms == null) return '';
  const d = new Date(ms);
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
export function fmtMDHM(ms) {
  if (ms == null) return '';
  const d = new Date(ms);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
export function parseMs(v) {
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  if (typeof v === 'string' && v) {
    const t = Date.parse(v);
    return Number.isFinite(t) ? t : null;
  }
  return null;
}
/** 只保留日期部分的"本地午夜"毫秒（YYYY-MM-DD 或 ISO） */
export function dayMs(v) {
  const s = str(v);
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
  if (!m) return null;
  return new Date(+m[1], +m[2] - 1, +m[3]).getTime();
}
