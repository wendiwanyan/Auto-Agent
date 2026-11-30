/**
 * 项目街区（§2.3、§2.4）：一块地台 = 地基 + 北边一条（中台分站、广告牌、印刷机、地标）
 *   + 中间每条主线一排九列工位（驾驶员和 L0–L3 牌在排头）+ 四道闸 + 前沿（对话亭、入口牌、碑林）。
 * 地台上的静态部件全部烤进这块地台自己的几层合批网格（见 common.js），会动的只有共用的实例化小灯和小货箱。
 */
import * as THREE from 'three';
import {
  C, STATUS, HEALTH, DRIVER_TEXT, BLOCKER_TEXT, VBatch, VBld, plaqueAt, mixHex, makeRng, clamp, shortText, str, daysText, certMark, cssHex, TAU,
} from './common.js';
import {
  PLATE_W, DRIVER_U, colU, rowV, rowPitch, STATION, FRONT_V, TRACK_STATIONS, STATION_LABELS, STATE_TEXT, COL_NAMES, GATE_COLS,
} from './layout.js';
import { buildLandmark, buildPress, buildBoard, buildStones, buildHubStation, buildProps } from './landmarks.js';

const L01 = 1 | 2, L1 = 2, L12 = 2 | 4, L2 = 4, L0 = 1, L012 = 7;
const FACE = -0.6; // 默认相机的方位角：独立的字牌大致朝向镜头

/* ---------- 工位的十种状态 ---------- */
const STATE_LAMP = {
  none: null,
  planned: [0x6fa8ff, 'dim'],
  external: [0xf4f1ea, 'dim'],
  active: [0x3ccb6c, 'pulse'],
  blocked: [0xffb52e, 'blink'],
  paused: [0x6f9bd8, 'on'],
  done: [0x3ccb6c, 'dim'],
  verified: [0xffd56a, 'on'],
  failed: [0xff4d4d, 'blink'],
  closed: null,
};
const BLUEPRINT = 0x8cc4ff;
const tfPlanned = (hex, layer) => (layer === 'led' || layer === 'sign' ? null : [BLUEPRINT, 'blue+wire']);
const tfChalk = (hex, layer) => (layer === 'led' || layer === 'sign' ? null : [mixHex(hex, C.chalk, 0.8), layer === 'glass' ? 'glass' : 'solid']);

/** L0 大标签挂在哪个角（相对地台中心）：西北块挂西北角（屏幕左）、东北块挂东北角（最上）、
 *  西南块挂在西南角下面（最下）、东南块挂东南角（最右） */
const PLATE_LABEL = {
  nw: { dx: -24, dz: -24, y: 3 },
  ne: { dx: 24, dz: -24, y: 6 },
  sw: { dx: -22, dz: 22, y: -1, below: true },
  se: { dx: 25, dz: 25, y: 2 },
};

/** 地台各自的地面色调（只是美术，不带数据） */
const GROUND = {
  nw: [0xa9c97a, 0x98bd6a, 0xb8d38a],
  ne: [0x9fc277, 0x8db866, 0xb1cf86],
  sw: [0xcdbd8e, 0xc0ae7c, 0xd8caa0],
  se: [0xb2c784, 0xa3bb74, 0xc2d396],
};

export function buildPlate(world, owner, P, rect) {
  const kit = world.kit;
  const atlas = world.atlas;
  const batch = new VBatch();
  const x0 = rect.x0, z0 = rect.z0;
  const X = (u) => x0 + u, Z = (v) => z0 + v;
  const cx = X(PLATE_W / 2), cz = Z(PLATE_W / 2);
  const rng = makeRng(0x5eed ^ (P.key.length * 977) ^ P.plate.charCodeAt(1));
  const occ = new Uint8Array(PLATE_W * PLATE_W);
  const occRect = (u0, v0, u1, v1) => {
    for (let u = Math.max(0, Math.floor(u0)); u < Math.min(PLATE_W, Math.ceil(u1)); u++) for (let v = Math.max(0, Math.floor(v0)); v < Math.min(PLATE_W, Math.ceil(v1)); v++) occ[v * PLATE_W + u] = 1;
  };
  const occFree = (u, v, r) => {
    for (let a = Math.floor(u - r); a < Math.ceil(u + r); a++) for (let b = Math.floor(v - r); b < Math.ceil(v + r); b++) {
      if (a < 1 || b < 1 || a >= PLATE_W - 1 || b >= PLATE_W - 1 || occ[b * PLATE_W + a]) return false;
    }
    return true;
  };
  const stale = P.health === 'stale' || (P.staleHours != null && P.staleHours >= 48);
  const still = stale || P.health === 'paused'; // 暂停和停摆的街区一律静止（§2.1）
  const anchors = { rect, center: new THREE.Vector3(cx, 0, cz), lineRoof: new Map(), lineStart: new Map(), stationTop: new Map(), rowZ: new Map(), beltX: X(50.9), intakes: [], landmarkTop: null };
  owner.anchors = anchors;
  owner.still = still;
  owner.stale = stale;

  /* ---------- 地基 ---------- */
  ground(kit, batch, rect, GROUND[P.plate] || GROUND.nw);
  // 北边一条铺地，中间工位区水泥地
  const nRows = Math.max(1, P.lines.length);
  const rowTop = rowV(0, nRows) - rowPitch(nRows) / 2 - 0.4, rowBot = rowV(nRows - 1, nRows) + rowPitch(nRows) / 2 + 0.2;
  const b0 = new VBld(kit, batch, x0, z0);
  b0.box(C.paving, PLATE_W - 2, 0.05, 11.2, PLATE_W / 2, 0, 6.9);
  b0.box(C.paving2, PLATE_W - 3.5, 0.06, rowBot - rowTop, PLATE_W / 2 + 0.75, 0, (rowTop + rowBot) / 2);
  b0.box(C.curb, PLATE_W - 3.5, 0.1, 0.22, PLATE_W / 2 + 0.75, 0, rowTop);
  b0.box(C.curb, PLATE_W - 3.5, 0.1, 0.22, PLATE_W / 2 + 0.75, 0, rowBot);
  // 前沿的小路
  b0.box(C.paving, PLATE_W - 6, 0.05, 1.6, PLATE_W / 2, 0, FRONT_V - 1.6);
  occRect(1, 1, PLATE_W - 1, 12.6);
  occRect(1.5, rowTop - 0.3, PLATE_W - 0.5, rowBot + 0.3);
  occRect(2, FRONT_V - 2.6, PLATE_W - 2, FRONT_V - 0.6);

  /* ---------- 北边一条：中台分站、广告牌、印刷机、地标 ---------- */
  buildHubStation(world, owner, batch, P, X(5.5), Z(6.4));
  occRect(1.5, 1.5, 9.8, 11.5);
  // 广告牌：先放本地看板和在用的，停更的排后面（最多两块；编号从 1 起，和登记里的 p:<项目>:board:1 一致）
  const boards = P.artifacts.slice().sort((a, b) => boardRank(a) - boardRank(b)).slice(0, 2);
  boards.forEach((a, i) => buildBoard(world, owner, batch, P, a, i + 1, X(12.2 + i * 4.2), Z(5.2 + i * 2.6)));
  const papers = P.papers.slice(0, 2);
  papers.forEach((pp, i) => buildPress(world, owner, batch, P, pp, X(22.5 + i * 8.2), Z(6.2)));
  if (!papers.length) {
    // 没有论文目录：空的印刷车间，挂"论文未开写"
    const b = new VBld(kit, batch, X(25.5), Z(6.2));
    b.box(C.concrete, 7.2, 0.1, 5.2);
    b.box(C.cream2, 3.0, 1.6, 2.2, -1.6, 0.1, -0.8);
    b.roof(C.roofSlate, 3.2, 0.8, 2.4, -1.6, 1.7, -0.8, Math.PI / 2);
    b.box(C.metalDark, 1.6, 0.6, 1.0, 1.8, 0.1, 0.6);
    plaqueAt(b, atlas, 'sign', '论文未开写', 'chalk', 1.2, 1.0, 1.6, 0.62, FACE);
  }
  const lm = buildLandmark(world, owner, batch, P, X(44.2), Z(6.6));
  anchors.landmarkTop = lm.top;

  /* ---------- 中间：每条主线一排 ---------- */
  const gateStat = GATE_COLS.map(() => ({ passed: 0, total: 0, pending: 0, missing: 0 }));
  P.lines.forEach((L, i) => {
    const v = rowV(i, nRows);
    buildRow(world, owner, batch, P, L, i, v, X, Z, gateStat, still, nRows);
  });
  // 列头：九列的名字（三种主线共用一套，§2.3）
  {
    const hb = new VBld(kit, batch, 0, 0);
    for (let c = 1; c <= 9; c++) plaqueAt(hb, atlas, 'sign', COL_NAMES[c - 1], 'plaque', X(colU(c)), 0.06, Z(rowTop - 0.55), 0.95, FACE, 3.6);
  }
  // 四道闸的门架（贯穿所有排）
  const gateNames = ['闸 1 · 确认简报', '闸 2·3 · 批准陈述 / 协议', '闸 4 · 决定投稿'];
  GATE_COLS.forEach((c, gi) => {
    const u = colU(c) - COL_GAP_HALF();
    const b = new VBld(kit, batch, X(u), 0);
    const zA = Z(rowTop - 0.4), zB = Z(rowBot + 0.3);
    b.box(C.iron, 0.24, 3.5, 0.24, 0, 0, zA);
    b.box(C.iron, 0.24, 3.5, 0.24, 0, 0, zB);
    b.box(C.red, 0.2, 0.22, zB - zA, 0, 3.4, (zA + zB) / 2);
    for (let z = zA + 1.2; z < zB - 0.6; z += 2.4) b.box(C.white, 0.21, 0.23, 0.6, 0, 3.395, z);
    plaqueAt(b, atlas, 'sign', gateNames[gi], 'dark', 0.14, 3.75, zA + 0.6, 0.55, -Math.PI / 2 + 0.95);
  });
  {
    const u = colU(4) - COL_GAP_HALF();
    const zA = Z(rowTop - 0.4), zB = Z(rowBot + 0.3);
    const s = gateStat;
    const sub = `简报 ${s[0].passed}/${s[0].total} · 陈述/协议 ${s[1].passed}/${s[1].total} · 投稿 ${s[2].passed}/${s[2].total}`;
    const pend = s.reduce((a, g) => a + g.pending, 0), miss = s.reduce((a, g) => a + g.missing, 0);
    const rec = owner.building(`p:${P.key}:gates`, '四道闸', X(u), (zA + zB) / 2, {
      hit: [1.2, 4.2, zB - zA], labelY: 4.6, labelZ: -(zB - zA) / 2 + 1.2, levels: L12, prio: 35, color: P.colorCss,
    });
    kit.setLabel(rec, sub, pend ? 'tw-wait' : '', miss ? `缺 ${miss} 处（如简报没走确认）` : '人工节点：Agent 不运行批准脚本');
    owner.info.gates = { sub, pending: pend, missing: miss };
  }

  /* ---------- 前沿：对话亭、入口牌、碑林、附加道具 ---------- */
  world.kiosk(owner, batch, P.key, P.short || P.name, P.color, X(3.6), Z(FRONT_V + 1.6), -0.35);
  occRect(1.5, FRONT_V - 1, 6.5, PLATE_W - 1);
  {
    // 入口门牌：项目色招牌 + "中台接管 n/m 条"
    const b = new VBld(kit, batch, X(10.8), Z(FRONT_V + 2.2));
    b.box(C.iron, 0.22, 3.1, 0.22, -2.0, 0, 0);
    b.box(C.iron, 0.22, 3.1, 0.22, 2.0, 0, 0);
    b.box(P.color, 4.4, 0.62, 0.22, 0, 2.5, 0);
    plaqueAt(b, atlas, 'sign', P.short || P.name, 'p' + P.colorCss, 0, 2.45, 0.13, 0.66, 0, 4.0);
    const to = P.takeover;
    plaqueAt(b, atlas, 'sign', `中台接管 ${to.hub}/${to.lines} 条`, to.hub ? 'ok' : 'plaque', 0, 1.25, 0.14, 0.5, 0, 3.6);
    if (!P.powered) {
      // 名义上有卡、但机器没接入实时轮询：只说"未接入"，不说"停电"
      const unknown = P.nominalGpus > 0 && P.unpolledGpus === P.nominalGpus;
      plaqueAt(b, atlas, 'sign', unknown ? `名义 ${P.nominalGpus} 卡 · 未接入` : '停电：0 卡', unknown ? 'chalk' : 'muted', 0, 0.45, 0.14, 0.42, 0, 3.2);
    }
    if (stale) plaqueAt(b, atlas, 'sign', `停 ${Math.max(2, Math.round((P.staleHours || 48) / 24))} 天`, 'stone', 2.6, 0.1, 0.6, 0.55, FACE);
    occRect(8, FRONT_V, 14, FRONT_V + 3.5);
  }
  buildStones(world, owner, batch, P, X(40.5), Z(FRONT_V + 2.0));
  occRect(31, FRONT_V - 0.4, 51, PLATE_W - 1);
  buildProps(world, owner, batch, P, X(22.5), Z(FRONT_V + 2.0), (u0, v0, u1, v1) => occRect(u0 - x0, v0 - z0, u1 - x0, v1 - z0));
  occRect(15, FRONT_V - 0.5, 30, PLATE_W - 1);

  /* ---------- 电线的进线塔：地台朝电厂那一边的中点（由 links 决定用哪边） ---------- */
  for (const side of ['n', 'e', 's', 'w']) {
    const p = side === 'n' ? [PLATE_W * 0.62, 0.9] : side === 's' ? [PLATE_W * 0.62, PLATE_W - 0.9] : side === 'e' ? [PLATE_W - 0.9, 13.8] : [0.9, 13.8];
    anchors.intakes.push({ side, x: X(p[0]), z: Z(p[1]) });
  }

  /* ---------- 树：填空地 ---------- */
  const trees = [];
  for (let k = 0; k < 900 && trees.length < 46; k++) {
    const u = 1.5 + rng() * (PLATE_W - 3), v = 1.5 + rng() * (PLATE_W - 3);
    if (!occFree(u, v, 0.8)) continue;
    trees.push([u, v, rng() < 0.4, 0.7 + rng() * 0.5, rng()]);
    occRect(u - 0.8, v - 0.8, u + 0.8, v + 0.8);
  }
  world.trees(batch, trees.map(([u, v, pine, s, h]) => [X(u), Z(v), pine, s, h]));

  /* ---------- 整块地台：L0 的大标签（挂在地台朝外的那个角上，不压住地台，也不和老城中间的标签挤在一起） ---------- */
  const H = HEALTH[P.health] || HEALTH.unknown;
  const corner = PLATE_LABEL[P.plate] || PLATE_LABEL.nw;
  const rec = owner.building(`plate:${P.key}`, P.name, cx, cz, {
    hit: [PLATE_W, 0.5, PLATE_W], hitY: -0.45, labelX: corner.dx, labelZ: corner.dz, labelY: corner.y, labelBelow: corner.below,
    levels: L0, prio: 100, keep: true, color: P.colorCss, labelCls: 'tw-plate', pickPrio: 0,
  });
  owner.plateRec = rec;
  owner.health = H;
  // 光柱只显示最急的一种（§2.5）；停摆的街区另外整体落灰
  world.pillar(owner, lm.top.x, lm.top.z, lm.top.y, H.col, H.mode);
  const meshes = batch.build(owner.group, owner.om.mats);
  owner.meshes.push(...Object.values(meshes));
  return anchors;
}

function boardRank(a) { return a.state === 'retired' ? 2 : a.stale ? 1 : 0; }

/* 列与列之间的缝隙一半（门架和挡杆放在缝里） */
function COL_GAP_HALF() { return (4.55 - STATION) / 2 + STATION / 2; }

/* ---------- 地面和地基 ---------- */
function ground(kit, batch, rect, pal) {
  const W = rect.x1 - rect.x0, D = rect.z1 - rect.z0;
  const g = new THREE.PlaneGeometry(W, D, Math.round(W / 2.6), Math.round(D / 2.6));
  g.rotateX(-Math.PI / 2);
  g.translate((rect.x0 + rect.x1) / 2, 0, (rect.z0 + rect.z1) / 2);
  const ng = g.toNonIndexed();
  g.dispose();
  ng.deleteAttribute('uv');
  const pos = ng.attributes.position;
  const col = new Float32Array(pos.count * 3);
  const cA = new THREE.Color(pal[0]), cB = new THREE.Color(pal[1]), cC = new THREE.Color(pal[2]), c = new THREE.Color();
  for (let i = 0; i < pos.count; i += 3) {
    // 每个三角形一种颜色（平面着色的斑驳感）
    const x = (pos.getX(i) + pos.getX(i + 1) + pos.getX(i + 2)) / 3, z = (pos.getZ(i) + pos.getZ(i + 1) + pos.getZ(i + 2)) / 3;
    const n1 = Math.sin(x * 0.21 + Math.cos(z * 0.17) * 2) * 0.5 + 0.5;
    const n2 = Math.sin(z * 0.31 + x * 0.07) * 0.5 + 0.5;
    c.copy(cA).lerp(cB, n1 * 0.6).lerp(cC, n2 * 0.35 * (1 - n1));
    for (let k = 0; k < 3; k++) { col[(i + k) * 3] = c.r; col[(i + k) * 3 + 1] = c.g; col[(i + k) * 3 + 2] = c.b; }
  }
  ng.setAttribute('color', new THREE.BufferAttribute(col, 3));
  ng.computeVertexNormals();
  batch.addRaw('ground', ng);
  const b = new VBld(kit, batch, (rect.x0 + rect.x1) / 2, (rect.z0 + rect.z1) / 2);
  b.box(C.grassEdge, W, 0.5, D, 0, -0.52, 0);
  // 天空之城：草皮边下面是一整块浮空岩，岩底垂着树根，四周漂着碎石
  batch.addRaw('rock', kit.rockGeometry(rect, { top: -0.95, depth: 30 }));
  batch.addRaw('solid', kit.rootsGeometry(rect, { top: -1.6 }));
  const bw = new VBld(kit, batch, 0, 0);
  // 四角的小石堡（铜绿尖顶），和老城的一样
  for (const [tx, tz] of [[rect.x0 + 1.1, rect.z0 + 1.1], [rect.x1 - 1.1, rect.z0 + 1.1], [rect.x0 + 1.1, rect.z1 - 1.1], [rect.x1 - 1.1, rect.z1 - 1.1]]) {
    bw.cyl(C.stone, 1.15, 3.6, tx, -0.6, tz, 10);
    bw.cyl(C.stone2, 1.3, 0.6, tx, -0.6, tz, 10);
    bw.cyl(C.cream2, 1.38, 0.45, tx, 2.6, tz, 10);
    bw.cone(C.roofTeal, 1.25, 2.3, tx, 3.0, tz, 10);
    bw.cyl(C.gold, 0.05, 0.7, tx, 5.2, tz, 6);
  }
  for (const r of kit.debrisAround(rect)) bw.put(kit.G.ico(0), r.s > 1.6 ? C.rock : C.stone2, r.x, r.y, r.z, r.s, r.s * 0.72, r.s * 0.9, r.tilt, r.ry, 0);
}

/* ---------- 一排工位 ---------- */
function buildRow(world, owner, batch, P, L, i, v, X, Z, gateStat, still, nRows) {
  const kit = world.kit, atlas = world.atlas;
  const key = P.key;
  const z = Z(v);
  const beltZ = z + Math.min(2.3, rowPitch(nRows) / 2 - 0.15);
  const lineId = `p:${key}:line:${L.id}`;
  const lineStill = still || L.state === 'paused' || L.state === 'dormant' || L.state === 'stale' || L.state === 'closed';
  const b = new VBld(kit, batch, 0, 0);
  // 流水线带子（排和排之间的缝里）
  const uA = DRIVER_U + 2.0, uB = colU(9) + 1.4;
  if (L.state !== 'lot') {
    b.box(C.beltBed, uB - uA, 0.2, 0.52, X((uA + uB) / 2), 0.02, beltZ);
    b.box(C.beltRail, uB - uA, 0.08, 0.07, X((uA + uB) / 2), 0.2, beltZ - 0.28);
    b.box(C.beltRail, uB - uA, 0.08, 0.07, X((uA + uB) / 2), 0.2, beltZ + 0.28);
    for (let u = uA + 0.6; u < uB; u += 1.1) b.box(0x5a6078, 0.08, 0.02, 0.5, X(u), 0.22, beltZ);
  }

  /* 驾驶员 + 接管等级牌 */
  const dx = X(DRIVER_U), dz = z;
  const d = new VBld(kit, batch, dx, dz);
  d.cyl(C.stone, 0.75, 0.32, 0, 0, 0, 10);
  d.cyl(C.stone2, 0.82, 0.08, 0, 0.32, 0, 10);
  const dt = L.driver.type;
  if (dt === 'session' || dt === 'user') {
    d.box(C.navy, 0.16, 0.55, 0.16, -0.12, 0.4, 0);
    d.box(C.navy, 0.16, 0.55, 0.16, 0.12, 0.4, 0);
    d.box(dt === 'user' ? C.coral : 0x3d6fb5, 0.56, 0.62, 0.32, 0, 0.95, 0);
    d.box(dt === 'user' ? C.coral : 0x3d6fb5, 0.14, 0.5, 0.14, -0.36, 1.05, 0.05);
    d.box(dt === 'user' ? C.coral : 0x3d6fb5, 0.14, 0.5, 0.14, 0.36, 1.05, 0.05);
    d.ball(C.peach, 0.25, 0, 1.82, 0, 1);
    if (dt === 'user') d.cone([C.gold, 'gold'], 0.24, 0.28, 0, 2.05, 0, 5);
    else d.box(0x3b2a1e, 0.42, 0.14, 0.42, 0, 2.0, -0.02);
    // 手里的笔记本
    d.box(C.metalDark, 0.42, 0.04, 0.3, 0, 1.15, 0.3);
  } else if (dt === 'hub') {
    d.box(C.metal, 0.62, 0.7, 0.44, 0, 0.42, 0);
    d.box(C.metalDark, 0.46, 0.38, 0.4, 0, 1.15, 0);
    d.box([0x7ff6ff, 'glow'], 0.3, 0.08, 0.04, 0, 1.3, 0.21);
    d.cyl(C.iron, 0.03, 0.4, 0.12, 1.53, 0, 5);
    d.ball(C.red, 0.07, 0.12, 1.95, 0);
    d.box(C.metalDark, 0.12, 0.42, 0.12, -0.4, 0.6, 0);
    d.box(C.metalDark, 0.12, 0.42, 0.12, 0.4, 0.6, 0);
  } else if (dt === 'cron') {
    d.box(C.iron, 0.1, 1.2, 0.1, 0, 0.4, 0);
    d.put(kit.G.cylC(16), C.white, 0, 1.85, 0.0, 0.5, 0.08, 0.5, Math.PI / 2, 0, 0);
    d.put(kit.G.cylC(16), C.iron, 0, 1.85, -0.05, 0.56, 0.06, 0.56, Math.PI / 2, 0, 0);
    d.boxC(C.iron, 0.05, 0.32, 0.03, 0, 1.97, 0.06);
    d.boxC(C.iron, 0.05, 0.42, 0.03, 0.14, 1.85, 0.06, 0, 0, -1.2);
  } else {
    // 空底座：没人管
    d.box(C.stone2, 0.5, 0.2, 0.5, 0, 0.4, 0);
  }
  // L 牌
  const lvl = L.levelNow === L.levelTarget || !L.levelTarget ? L.levelNow : `${L.levelNow}→${L.levelTarget}`;
  const lvMis = L.levelTarget && L.levelNow !== L.levelTarget;
  const ls = new VBld(kit, batch, X(DRIVER_U + 1.75), dz + 0.9);
  ls.box(C.iron, 0.08, 0.95, 0.08, 0, 0, 0);
  plaqueAt(ls, atlas, 'sign', lvl || 'L0', lvMis ? 'warn' : 'plaque', 0, 0.85, 0.06, 0.48, FACE);
  // 排头的线名小牌（放大才看得清；DOM 标签另有）
  plaqueAt(new VBld(kit, batch, X(DRIVER_U - 1.7), dz + 1.35), atlas, 'sign', shortText(L.short, 9), 'dark', 0, 0.05, 0, 0.42, FACE, 3.2);
  anchors(owner).lineStart.set(L.id, new THREE.Vector3(dx, 2.2, dz));
  anchors(owner).rowZ.set(L.id, z);

  /* 工位 */
  const firstBlocked = L.stations.findIndex((s) => s === 'blocked');
  const firstActive = L.stations.findIndex((s) => s === 'active');
  const iconCol = firstBlocked >= 0 ? firstBlocked : -1;
  if (L.state === 'lot') {
    buildLot(world, owner, batch, P, L, X(colU(1) - 1.9), X(colU(9) + 1.9), z);
  } else {
    for (let c = 1; c <= 9; c++) {
      const st = L.stations[c - 1] || 'none';
      const sx = X(colU(c)), sz = z;
      const s = new VBld(kit, batch, sx, sz);
      const lamp = STATE_LAMP[st];
      if (st === 'none') {
        s.box(C.paving, STATION, 0.04, STATION, 0, 0.02, 0);
        for (const [w, dd, ox, oz] of [[STATION, 0.12, 0, -STATION / 2], [STATION, 0.12, 0, STATION / 2], [0.12, STATION, -STATION / 2, 0], [0.12, STATION, STATION / 2, 0]]) s.box(C.curb, w, 0.07, dd, ox, 0.02, oz);
      } else if (st === 'closed') {
        ruins(s, rngFor(L.id + c));
      } else {
        if (st === 'planned') s.tf = tfPlanned;
        else if (st === 'external') s.tf = tfChalk;
        stationShape(kit, s, c, L.track, P);
        s.tf = null;
        if (st === 'external') {
          s.box(C.iron, 0.06, 1.3, 0.06, -1.45, 0.05, 1.5);
          plaqueAt(s, atlas, 'sign', '外部', 'chalk', -1.45, 1.25, 1.53, 0.4, FACE);
        } else if (st === 'paused') {
          tarp(s);
        } else if (st === 'verified') {
          for (const [w, dd, ox, oz] of [[STATION + 0.2, 0.16, 0, -STATION / 2 - 0.05], [STATION + 0.2, 0.16, 0, STATION / 2 + 0.05], [0.16, STATION, -STATION / 2 - 0.05, 0], [0.16, STATION, STATION / 2 + 0.05, 0]]) s.box([C.gold, 'gold'], w, 0.2, dd, ox, 0.02, oz);
        } else if (st === 'failed') {
          s.box(0x3a3030, 0.9, 0.04, 0.9, 0.6, 0.12, 0.6);
          owner.smoke.push({ p: s.world(0, 2.4, 0), col: 0xff5040, every: 0.85, t: Math.random() });
        }
        if (st === 'active' && !(still || lineStill)) {
          if (c === 5 || c === 3) owner.smoke.push({ p: s.world(c === 5 ? 1.1 : -1.0, c === 5 ? 3.4 : 2.9, c === 5 ? -0.95 : -0.8), col: 0xf2f2f2, every: 0.42, t: Math.random() });
          // 小货箱沿带子送进这个工位
          const a = new THREE.Vector3(X(colU(c) - 4.2), 0.25, beltZ), bb = new THREE.Vector3(X(colU(c) - 0.4), 0.25, beltZ);
          world.movers.addLane(a, bb, 3, 0xfff6e2, owner.key, 1.3, 0.36);
        }
      }
      if (lamp) {
        s.box(C.iron, 0.06, 1.75, 0.06, 1.48, 0.05, 1.48);
        const mode = (still || lineStill) && (st === 'active') ? 'dim' : lamp[1];
        owner.lamp(sx + 1.48, 1.95, sz + 1.48, 0.17, lamp[0], mode);
      }
      if (c - 1 === iconCol || (iconCol < 0 && c - 1 === firstActive && L.blockers.length && L.state !== 'running')) blockerIcons(kit, s, L.blockers, P);
      // 登记写明"待核实"的工位（比如 LingBot 旁支训没训）：挂"待核实"牌，不当成做完
      const unsure = L.unknown && L.unknown.includes(c - 1);
      if (unsure) plaqueAt(s, atlas, 'sign', '待核实', 'warn', 1.2, 1.25, 1.53, 0.4, FACE);
      // 工位的点选盒子（每个工位一个，空铺地也有：点开能看到"这条线不需要这个工位"）
      const stationName = STATION_LABELS[(TRACK_STATIONS[L.track] || TRACK_STATIONS.research)[c - 1]] || COL_NAMES[c - 1];
      owner.pick('station', `${lineId}:${c}`, `${L.short} · 第 ${c} 列 ${COL_NAMES[c - 1]}（${stationName}）· ${STATE_TEXT[st] || st}${unsure ? ' · 待核实' : ''}`, sx, 0, sz, STATION, st === 'none' ? 0.3 : 2.6, STATION, { prio: 2 });
      anchors(owner).stationTop.set(`${L.id}:${c}`, new THREE.Vector3(sx, 2.4, sz));
      if (c === 5) anchors(owner).lineRoof.set(L.id, s.world(-1.15, 2.95, -0.9));
    }
    if (iconCol < 0 && firstActive < 0 && L.blockers.length) blockerIcons(kit, new VBld(kit, batch, dx + 1.6, dz - 0.4), L.blockers, P, 2.6);
  }

  /* 四道闸在这一排的挡杆 */
  GATE_COLS.forEach((c, gi) => {
    const node = gateNode(L, gi);
    if (node === 'na' || L.state === 'lot') return;
    const gs = gateStat[gi];
    gs.total++;
    if (node === 'passed') gs.passed++;
    if (node === 'pending') gs.pending++;
    if (node === 'missing') gs.missing++;
    const u = colU(c) - COL_GAP_HALF();
    const g = new VBld(kit, batch, X(u), beltZ);
    if (node === 'outside') {
      g.box(C.chalk, 0.22, 0.9, 0.22, 0, 0, -0.75);
      owner.lamp(X(u), 1.0, beltZ - 0.75, 0.12, 0xf4f1ea, 'dim');
      return;
    }
    g.box(C.white, 0.26, 0.95, 0.26, 0, 0, -0.75);
    g.box(C.red, 0.28, 0.12, 0.28, 0, 0.6, -0.75);
    const up = node === 'passed';
    for (let k = 0; k < 4; k++) {
      const col = k % 2 ? C.white : C.red;
      if (up) g.box(col, 0.1, 0.35, 0.1, 0, 0.95 + k * 0.35, -0.75);
      else g.box(col, 0.1, 0.1, 0.36, 0, 0.78, -0.55 + k * 0.36);
    }
    const lc = { passed: [0x3ccb6c, 'on'], pending: [0xffb52e, 'blink'], missing: [0xff4d4d, 'on'], not_reached: [0x59606b, 'off'] }[node] || [0x59606b, 'off'];
    owner.lamp(X(u), 1.12, beltZ - 0.75, 0.13, lc[0], lc[1]);
  });

  /* 判据门和计数：放在这一排空着的工位格子里（只用登记和摘要里的数，不编） */
  if (L.state !== 'lot') {
    const free = [];
    for (const c of [6, 7, 3, 4, 2]) if ((L.stations[c - 1] || 'none') === 'none') free.push(c);
    const gates = P.gates.filter((g) => g.line === L.id);
    const prov = L.numbers.some((n) => n.provisional);
    if (gates.length && free.length) {
      const c = free.shift();
      balance(world, owner, batch, P, L, gates, prov, X(colU(c)), z, `${lineId}:${c}`);
    } else if (gates.length) {
      // 第 6 列（验收）已经有工位：在它背后立一块判据门的小牌
      const g = new VBld(kit, batch, X(colU(6) - 1.3), z - 1.35);
      g.box(C.iron, 0.07, 2.7, 0.07, 0, 0, 0);
      const byRule = !prov && gates.some((x) => x.status === 'passed_by_rule');
      plaqueAt(g, atlas, 'sign', `判据门 ${gates.map((x) => x.id).join(' · ')}${prov ? ' · 暂判' : byRule ? ' · 按规则过' : ''}`, prov || byRule ? 'warn' : 'plaque', 0.05, 2.45, 0.05, 0.5, FACE, 3.4);
    }
    const ctr = L.numbers.map((n) => ({ n, m: /^\s*(\d{1,5})\s*\/\s*(\d{1,5})(?!\d)/.exec(n.value) })).find((x) => x.m && +x.m[2] > 0 && +x.m[2] <= 5000 && +x.m[1] <= +x.m[2]);
    if (ctr && free.length) counter(world, owner, batch, P, L, ctr.n, +ctr.m[1], +ctr.m[2], X(colU(free.shift())), z);
  }
  // 拉近到工位一档（L2）：这条线最要紧的一个数，带证据级别；"暂判""未预注册"照写，不画成通过
  {
    const pickN = L.numbers.find((n) => n.provisional) || L.numbers.find((n) => n.cls === 'E-A' || n.cls === 'E-R') || L.numbers[0];
    if (pickN) {
      const evText = pickN.cls === 'E-R' && L.erPending > 0 ? '判据先行 · 待你确认' : EV_TEXT[pickN.cls] || '';
      const tag = [pickN.provisional ? '暂判' : '', evText, pickN.cls && !pickN.recomputed && pickN.cls !== 'E-A' ? '未复算' : ''].filter(Boolean).join(' · ');
      const nrec = owner.building(`${lineId}:num`, shortText(pickN.label, 16), X(colU(7)), z, { hit: [0, 0, 0], labelY: 3.2, levels: L2, prio: 18, color: P.colorCss, labelCls: 'tw-num', pick: { type: 'building', id: lineId } });
      kit.setLabel(nrec, shortText(pickN.value, 26) + (tag ? `（${tag}）` : ''), pickN.provisional ? 'tw-wait' : pickN.cls === 'E-U' ? 'tw-off' : '', L.numbers.length > 1 ? `另有 ${L.numbers.length - 1} 个数，点主线看全部` : '');
    }
  }

  /* 证据等级的小奖章（图层"证据等级"） */
  const ev = L.evidence;
  const eb = new VBld(kit, batch, X(colU(9) + 2.75), z - 0.9);
  eb.tf = (hex) => [hex, 'evid'];
  [['EA', C.gold], ['ER', C.silver], ['EX', C.chalk], ['EU', 0x8f96a0]].forEach(([k, col], j) => {
    const n = Math.min(6, ev[k] || 0);
    const ox = 0, oz = j * 0.62;
    eb.box(C.iron, 0.5, 0.06, 0.5, ox, 0.02, oz);
    for (let q = 0; q < n; q++) {
      if (k === 'EU') { eb.put(kit.G.torus(1, 0.18, 4, 12), col, ox, 0.12 + q * 0.13, oz, 0.2, 0.2, 0.2, Math.PI / 2, 0, 0); continue; }
      eb.cyl(k === 'EA' ? [col, 'gold'] : col, 0.2, 0.11, ox, 0.08 + q * 0.13, oz, 10);
    }
  });

  /* 挂起的作业：灰车厢停在侧线上；排队的作业：一面小灯墙 */
  const held = L.jobs.filter((j) => j.state === 'held' || j.state === 'paused').reduce((a, j) => a + (j.count || 1), 0);
  if (held > 0) {
    const n = Math.min(14, held);
    for (let k = 0; k < n; k++) {
      const u = colU(1) + 0.2 + k * 2.95;
      const w = new VBld(kit, batch, X(u), beltZ);
      w.box(0x8d939c, 2.3, 0.75, 0.62, 0, 0.26, 0);
      w.box(0x6f757e, 2.4, 0.1, 0.68, 0, 1.01, 0);
      w.box(C.iron, 0.3, 0.2, 0.62, -0.7, 0.06, 0);
      w.box(C.iron, 0.3, 0.2, 0.62, 0.7, 0.06, 0);
    }
    plaqueAt(new VBld(kit, batch, X(colU(1) + 0.2 + n * 2.95 + 0.6), beltZ), atlas, 'sign', `挂起 ${held}`, 'muted', 0, 0.3, 0.4, 0.5, FACE);
  }
  const queued = L.jobs.filter((j) => j.state === 'queued').reduce((a, j) => a + (j.count || 1), 0);
  if (queued > 0) {
    const n = Math.min(60, queued);
    const bx = X(colU(6)), bz = z - rowPitch(nRows) / 2 + 0.35;
    const lb = new VBld(kit, batch, bx, bz);
    const cols = 12, rows = Math.ceil(n / cols);
    lb.box(C.iron, 3.0, 0.24 * rows + 0.3, 0.12, 0, 2.7, 0);
    for (let k = 0; k < n; k++) owner.lamp(bx - 1.32 + (k % cols) * 0.24, 2.85 + Math.floor(k / cols) * 0.24, bz + 0.09, 0.07, 0x7fb2ff, lineStill ? 'off' : 'on');
    plaqueAt(lb, atlas, 'sign', `排队 ${queued}`, 'dark', -1.95, 2.6, 0.08, 0.38, 0);
  }

  /* 卡住的事里有"等你定"的：排头插一面小旗（点开就是那件决定） */
  const decs = L.blockers.filter((x) => x.kind === 'decision' && x.ref);
  decs.slice(0, 3).forEach((x, k) => {
    const fx = X(DRIVER_U + 2.9 + k * 0.62), fz = z - 1.25;
    const f = new VBld(kit, batch, fx, fz);
    f.box(C.iron, 0.06, 2.0, 0.06, 0, 0, 0);
    f.box(P.color, 0.05, 0.42, 0.55, 0, 1.55, 0.28);
    owner.pick('decision', `${P.key}:${x.ref}`, `${x.ref} · ${x.text || '等你定'}`, fx, 0, fz + 0.2, 0.7, 2.1, 0.9, { prio: 3 });
  });

  /* 休眠 / 关闭 / 暂停：排尾一块说明牌 */
  let note = '';
  if (L.state === 'dormant') note = '休眠' + (L.blockers.find((x) => x.ref) ? ` · 等 ${L.blockers.find((x) => x.ref).ref}` : '');
  else if (L.state === 'paused') note = '你暂停' + (L.paused ? ` · ${shortText(L.paused, 24)}` : '');
  else if (L.state === 'closed') note = '已关闭';
  if (note) plaqueAt(new VBld(kit, batch, X(colU(5)), z + 1.5), atlas, 'sign', note, L.state === 'paused' ? 'blue' : 'stone', 0, 2.75, 0.4, 0.5, FACE, 9);

  /* 这条线的 DOM 标签（排头） */
  const H = lineHealth(L);
  const rec = owner.building(lineId, L.short, dx, dz, {
    hit: [3.4, 2.6, 3.0], labelY: 2.9, levels: L12, prio: 55, color: P.colorCss, labelCls: 'tw-line',
  });
  // 街区一档只写状态和等你定的编号；拉近到工位一档再给现状、卡在哪、驾驶员和接管等级
  const extra = [];
  if (L.headline) extra.push(shortText(L.headline, 34));
  if (L.blockers.length) extra.push('卡在：' + L.blockers.slice(0, 3).map((x) => `${BLOCKER_TEXT[x.kind] || x.kind}${x.text ? ' ' + shortText(x.text, 16) : x.ref ? ' ' + x.ref : ''}`).join('；'));
  const run = L.jobs.filter((j) => j.state === 'running');
  if (run.length) extra.push('在跑：' + run.map((j) => `${j.host}${j.gpu != null ? ' GPU ' + j.gpu : ''}${j.label ? ' ' + shortText(j.label, 14) : ''}`).join('；'));
  extra.push(`${DRIVER_TEXT[dt] || '驾驶员'}${L.driver.ref ? '：' + shortText(L.driver.ref, 16) : ''} · 接管 ${lvl || 'L0'}${lvMis ? '（目标和现在不一致）' : ''}`);
  // 要你拍板的写"等你定"；要你本人去做的事（登记里 kind 是 action，例如 ACT-3 应用补丁）写"等你做"
  const refs = L.blockers.filter((x) => x.kind === 'decision' && x.ref && x.rawKind !== 'action').map((x) => x.ref).slice(0, 2);
  const acts = L.blockers.filter((x) => x.rawKind === 'action' && x.ref).map((x) => x.ref).slice(0, 1);
  kit.setLabel(rec, H.text + (refs.length ? ' · 等你定 ' + refs.join('/') : '') + (acts.length ? ' · 等你做 ' + acts.join('/') : ''), H.cls, extra.join('\n'));
  owner.info.lines.push({ id: L.id, rec });
}

function anchors(owner) { return owner.anchors; }
function rngFor(s) { let h = 7; for (const ch of String(s)) h = (h * 31 + ch.charCodeAt(0)) >>> 0; return makeRng(h); }

/** 一条线自己的状态 → 标签文字和颜色 */
function lineHealth(L) {
  if (L.negative && (L.state === 'done' || L.state === 'closed')) return { text: '负结论' + (L.stone ? ' · ' + shortText(L.stone, 10) : ''), cls: 'tw-off' };
  const m = {
    running: ['在跑', 'tw-ok'], waiting_result: ['等结果', ''], waiting_user: ['等你', 'tw-wait'], waiting_gpu: ['等卡', 'tw-off'], paused: ['你暂停', 'tw-blue'],
    stale: ['停摆', 'tw-dust'], blocked: ['卡住', 'tw-bad'], dormant: ['休眠', 'tw-off'], lot: ['空地', 'tw-off'], closed: ['已关闭', 'tw-off'], done: ['完成', ''], idle: ['空闲', 'tw-off'],
    failed: ['失败', 'tw-bad'], planned: ['计划', ''], unknown: ['状态未知', 'tw-off'],
  }[L.state] || ['', ''];
  return { text: m[0], cls: m[1] };
}

/** 闸在这条线上的状态：passed / pending / missing / outside / not_reached / na */
function gateNode(L, gi) {
  const n = L.nodes || {};
  const pick = (...keys) => { for (const k of keys) if (n[k]) return str(n[k]); return null; };
  let v = gi === 0 ? pick('brief', 'rules') : gi === 1 ? pick('statement', 'protocol', 'rubric') : pick('submit', 'upload');
  if (v) {
    v = { done: 'passed', approved: 'passed', confirmed: 'passed', waiting: 'pending', waiting_user: 'pending', not_reached: 'not_reached', missing: 'missing', outside: 'outside', none: 'na' }[v] || v;
    if (['passed', 'pending', 'missing', 'outside', 'not_reached', 'na'].includes(v)) return v;
  }
  const col = GATE_COLS[gi];
  const st = L.stations[col - 1] || 'none';
  // 登记没写节点时按工位推断。工位"做完了"只说明活干完了，不说明你过了这道人工节点（比如比赛线的赛规做完了
  // 不等于确认过研究简报），所以只算"在流程外"，不画成抬杆绿灯；过闸只认登记里明确写的节点或金边工位
  return { none: 'na', planned: 'not_reached', external: 'outside', active: 'pending', blocked: 'pending', paused: 'not_reached', done: 'outside', verified: 'passed', failed: 'missing', closed: 'na' }[st] || 'na';
}

/* ---------- 九列工位的外形（§2.3 的"外形"列） ---------- */
function stationShape(kit, b, col, track, P) {
  const S = STATION;
  const roofA = P.plate === 'ne' ? C.roofPurple : P.plate === 'sw' ? C.roofOrange : P.plate === 'se' ? C.roofRed : C.roofTeal;
  const roofB = P.plate === 'ne' ? C.roofSlate : P.plate === 'sw' ? C.roofBrown : P.plate === 'se' ? C.roofSlate : C.roofBlue;
  b.box(C.paving, S, 0.1, S, 0, 0, 0);
  switch (col) {
    case 1: { // 告示亭
      b.box(C.cream, 1.3, 1.45, 1.2, -0.75, 0.1, -0.55);
      b.pyr(roofA, 1.75, 0.8, 1.65, -0.75, 1.55, -0.55);
      b.box([C.win, 'glow'], 0.7, 0.45, 0.04, -0.75, 0.75, 0.07);
      b.box(C.woodDark, 0.12, 1.75, 0.12, 0.35, 0.1, 0.75);
      b.box(C.woodDark, 0.12, 1.75, 0.12, 1.45, 0.1, 0.75);
      b.box(C.wood, 1.35, 0.85, 0.1, 0.9, 0.9, 0.75);
      b.box(C.paper, 0.42, 0.55, 0.03, 0.65, 1.0, 0.82);
      b.box(0xf6d6c8, 0.38, 0.5, 0.03, 1.15, 1.03, 0.82);
      b.box(roofA, 1.55, 0.12, 0.3, 0.9, 1.8, 0.75);
      break;
    }
    case 2: { // 天文台 + 书架
      b.cyl(C.white, 0.78, 1.25, -0.6, 0.1, -0.5, 12);
      b.hemi(C.white2, 0.82, -0.6, 1.35, -0.5);
      b.put(kit.G.cylC(8), C.metalDark, -0.4, 2.0, -0.2, 0.13, 0.95, 0.13, -0.95, 0, 0);
      b.box(C.woodDark, 1.5, 1.35, 0.42, 0.72, 0.1, 0.78);
      const bc = [0xc94a3b, 0x3b6fb5, 0xe7b64c, 0x4f9a5a, 0x8e6bd9];
      for (let r = 0; r < 3; r++) for (let k = 0; k < 6; k++) b.box(bc[(k + r * 2) % 5], 0.17, 0.32, 0.3, 0.17 + k * 0.22, 0.2 + r * 0.42, 0.86);
      break;
    }
    case 3: { // 锻炉 + 定理砖墙
      b.box(C.stone, 1.4, 1.05, 1.2, -0.65, 0.1, -0.5);
      b.box(C.stone2, 1.55, 0.18, 1.35, -0.65, 1.15, -0.5);
      b.box(C.brick, 0.42, 1.65, 0.42, -1.05, 1.2, -0.85);
      b.box([0xff8a3a, 'glow'], 0.62, 0.36, 0.05, -0.65, 0.3, 0.11);
      for (let r = 0; r < 3; r++) for (let k = 0; k < 3; k++) b.box((k + r) % 2 ? C.brick : C.brick2, 0.48, 0.27, 0.32, 0.25 + k * 0.52 + (r % 2) * 0.24, 0.1 + r * 0.29, 0.75);
      break;
    }
    case 4: { // 盖章台
      b.box(C.cream2, 2.3, 1.45, 0.2, 0, 0.1, -1.1);
      b.box(roofA, 2.5, 0.18, 0.4, 0, 1.55, -1.1);
      b.box(C.wood, 1.9, 0.12, 1.15, 0, 0.82, 0.15);
      for (const [lx, lz] of [[-0.85, -0.33], [0.85, -0.33], [-0.85, 0.63], [0.85, 0.63]]) b.box(C.woodDark, 0.12, 0.72, 0.12, lx, 0.1, lz);
      b.box(C.paper, 0.85, 0.02, 0.62, -0.35, 0.94, 0.2);
      b.box(C.red, 0.3, 0.02, 0.3, -0.35, 0.96, 0.25);
      b.box(C.red, 0.5, 0.22, 0.5, 0.5, 0.94, 0.1);
      b.cyl(C.woodDark, 0.09, 0.42, 0.5, 1.16, 0.1, 8);
      b.ball(C.woodDark, 0.16, 0.5, 1.62, 0.1);
      break;
    }
    case 5: { // 厂房（屋顶接电线）
      b.box(C.cream2, 2.9, 1.45, 2.4, 0, 0.1, -0.1);
      for (let k = 0; k < 3; k++) b.roof(roofB, 0.82, 0.62, 2.95, 0, 1.55, -0.9 + k * 0.8, Math.PI / 2);
      for (let k = 0; k < 3; k++) b.box([C.win, 'glow'], 0.48, 0.42, 0.04, -1.0 + k * 0.62, 0.7, 1.11);
      b.box(C.black, 0.62, 0.9, 0.04, 1.0, 0.1, 1.11);
      b.cyl(C.white, 0.22, 1.75, 1.1, 1.55, -0.95, 8);
      b.cyl(C.red, 0.24, 0.16, 1.1, 2.75, -0.95, 8);
      b.cyl(C.iron, 0.07, 0.75, -1.15, 2.1, -0.9, 6);
      b.ball(C.metal, 0.13, -1.15, 2.9, -0.9);
      break;
    }
    case 6: { // 金库 / 小擂台
      if (track === 'competition') {
        b.box(C.navy, 2.6, 0.45, 2.6, 0, 0.1, 0);
        b.box(C.white, 2.4, 0.06, 2.4, 0, 0.55, 0);
        for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) b.box(C.white, 0.14, 0.95, 0.14, px * 1.2, 0.55, pz * 1.2);
        for (const h of [0.85, 1.12, 1.38]) {
          b.box(C.red, 2.4, 0.05, 0.05, 0, 0.55 + h - 0.5, 1.2);
          b.box(C.red, 2.4, 0.05, 0.05, 0, 0.55 + h - 0.5, -1.2);
          b.box(C.red, 0.05, 0.05, 2.4, 1.2, 0.55 + h - 0.5, 0);
          b.box(C.red, 0.05, 0.05, 2.4, -1.2, 0.55 + h - 0.5, 0);
        }
      } else {
        b.box(C.stone, 2.3, 0.3, 2.0, 0, 0.1, -0.15);
        b.box(C.white, 1.95, 1.35, 1.5, 0, 0.4, -0.35);
        for (let k = 0; k < 3; k++) b.cyl(C.white, 0.12, 1.3, -0.7 + k * 0.7, 0.4, 0.62, 6);
        b.box(C.white, 2.2, 0.16, 0.5, 0, 1.7, 0.55);
        b.roof(C.stone2, 2.2, 0.6, 2.0, 0, 1.75, -0.2);
        b.put(kit.G.cylC(14), C.iron, 0, 0.95, 0.42, 0.42, 0.08, 0.42, Math.PI / 2, 0, 0);
        b.torus([C.gold, 'gold'], 0.26, 0.05, 0, 0.95, 0.48, 0);
      }
      break;
    }
    case 7: { // 画廊
      b.box(C.white, 2.5, 1.25, 1.5, 0, 0.1, -0.4);
      b.box(C.roofSlate, 2.7, 0.15, 1.7, 0, 1.35, -0.4);
      const cc = [0xe9785b, 0x5aa6c8, 0xe7b64c];
      for (let k = 0; k < 3; k++) {
        b.box(C.woodDark, 0.62, 0.52, 0.05, -0.8 + k * 0.8, 0.55, 0.37);
        b.box(cc[k], 0.48, 0.38, 0.03, -0.8 + k * 0.8, 0.62, 0.41);
      }
      b.box(C.wood, 0.06, 1.1, 0.06, 1.1, 0.1, 1.0);
      b.box(C.paper, 0.5, 0.42, 0.04, 1.1, 0.75, 0.95);
      break;
    }
    case 8: { // 印刷机
      b.box(C.metalDark, 1.7, 0.95, 1.2, -0.45, 0.1, -0.35);
      b.cylX(C.iron, 0.22, 1.8, -0.45, 1.25, -0.62, 10);
      b.cylX(C.metal, 0.18, 1.8, -0.45, 1.25, -0.1, 10);
      b.box(C.mustard, 1.75, 0.08, 1.25, -0.45, 1.05, -0.35);
      b.box(C.paper, 0.8, 0.5, 0.6, 0.95, 0.1, 0.55);
      b.box(C.cream, 0.82, 0.06, 0.62, 0.95, 0.6, 0.55);
      b.boxC(C.metal, 0.7, 0.05, 0.9, 0.5, 0.75, 0.15, 0.3, 0, 0);
      break;
    }
    default: { // 9 站台 / 售票窗
      b.box(C.concrete, 3.0, 0.35, 1.5, 0, 0.1, 0.55);
      b.box(C.hazard, 3.0, 0.02, 0.18, 0, 0.45, 1.2);
      b.box(C.iron, 0.1, 1.6, 0.1, -1.2, 0.45, 0.45);
      b.box(C.iron, 0.1, 1.6, 0.1, 1.2, 0.45, 0.45);
      b.box(roofA, 3.0, 0.12, 1.1, 0, 2.05, 0.45);
      b.box(C.cream, 1.0, 1.35, 0.95, -0.95, 0.1, -0.85);
      b.box(roofA, 1.15, 0.12, 1.1, -0.95, 1.45, -0.85);
      b.box([C.win, 'glow'], 0.6, 0.4, 0.04, -0.95, 0.7, -0.36);
      if (track === 'competition') {
        b.cyl(C.iron, 0.05, 1.4, 0.9, 0.45, -0.8, 6);
        b.hemi(C.white, 0.35, 0.9, 1.9, -0.8, 0.5);
      }
    }
  }
}

/** 你暂停的：蓝灰篷布 + 暂停牌 */
function tarp(b) {
  b.box(C.tarp, 3.1, 1.95, 2.8, 0, 0.08, -0.1);
  b.roof(0x6e7f95, 3.15, 0.7, 2.85, 0, 2.02, -0.1, Math.PI / 2);
  for (const x of [-1.0, 0, 1.0]) b.box(0x6a7a8f, 0.08, 1.9, 2.85, x, 0.1, -0.1);
  b.put(b.G.cylC(16), 0x4a78c4, 1.0, 1.25, 1.33, 0.45, 0.06, 0.45, Math.PI / 2, 0, 0);
  b.box(C.white, 0.1, 0.42, 0.04, 0.88, 1.04, 1.38);
  b.box(C.white, 0.1, 0.42, 0.04, 1.12, 1.04, 1.38);
}

/** 已关闭的支线：石头废墟 + 碑 */
function ruins(b, r) {
  b.box(C.paving2, STATION, 0.05, STATION, 0, 0, 0);
  for (let k = 0; k < 5; k++) {
    const s = 0.35 + r() * 0.5;
    b.boxC(k % 2 ? C.stone : C.stone2, s * 1.3, s, s, (r() - 0.5) * 2.4, s * 0.45, (r() - 0.5) * 2.2, r() * 0.6, r() * TAU, r() * 0.5);
  }
  b.box(C.stone2, 1.0, 0.25, 0.5, 0.4, 0.05, -0.4);
  b.box(C.stone, 0.75, 1.25, 0.2, 0.4, 0.3, -0.4);
  b.roof(C.stone, 0.75, 0.25, 0.2, 0.4, 1.55, -0.4);
}

/** 卡住的原因：插头 = 等卡，举手 = 等你，沙漏 = 等结果，扳手 = 工程卡住（形状各不相同，不只靠颜色） */
function blockerIcons(kit, b, blockers, P, y0 = 3.15) {
  const kinds = [];
  for (const x of blockers) {
    const k = x.kind === 'user' ? 'decision' : x.kind;
    if (!kinds.includes(k)) kinds.push(k);
  }
  kinds.slice(0, 3).forEach((k, i) => {
    const ox = (i - (Math.min(3, kinds.length) - 1) / 2) * 0.95, y = y0;
    const A = [0xffb52e, 'solid'];
    b.cyl(C.iron, 0.03, y - 0.2, ox, 0.1, 0, 4);
    if (k === 'gpu') {
      b.box(C.black, 0.42, 0.5, 0.28, ox, y, 0);
      b.box(A, 0.07, 0.28, 0.07, ox - 0.1, y + 0.5, 0);
      b.box(A, 0.07, 0.28, 0.07, ox + 0.1, y + 0.5, 0);
      b.box(C.black, 0.1, 0.32, 0.1, ox, y - 0.3, 0);
    } else if (k === 'decision') {
      b.box(A, 0.46, 0.5, 0.14, ox, y, 0);
      for (let f = 0; f < 4; f++) b.box(A, 0.09, 0.3, 0.1, ox - 0.17 + f * 0.113, y + 0.5, 0);
      b.boxC(A, 0.1, 0.28, 0.1, ox - 0.3, y + 0.3, 0, 0, 0, 0.7);
    } else if (k === 'result') {
      b.put(b.G.cone(8), A, ox, y + 0.38, 0, 0.3, -0.38, 0.3);
      b.put(b.G.cone(8), A, ox, y + 0.38, 0, 0.3, 0.38, 0.3);
      b.cyl(C.woodDark, 0.34, 0.07, ox, y - 0.07, 0, 8);
      b.cyl(C.woodDark, 0.34, 0.07, ox, y + 0.76, 0, 8);
    } else {
      b.boxC(A, 0.13, 0.75, 0.08, ox, y + 0.3, 0, 0, 0, 0.6);
      b.put(b.G.torus(1, 0.32, 4, 10), A, ox + 0.2, y + 0.62, 0, 0.2, 0.2, 0.2, 0, 0, 0.6);
    }
  });
}

const EV_TEXT = { 'E-A': '审计过', 'E-R': '判据先行', 'E-X': '未预注册', 'E-U': '未核' };

/** 判据门：一架天平 + 阈值杆。暂判时挂琥珀牌"暂判"，任何时候都不画绿勾（§2.1 第 2 条） */
function balance(world, owner, batch, P, L, gates, prov, x, z, id) {
  const kit = world.kit, atlas = world.atlas;
  const b = new VBld(kit, batch, x, z);
  b.box(C.paving, STATION, 0.1, STATION, 0, 0, 0);
  b.box(C.stone2, 0.9, 0.3, 0.9, 0, 0.1, -0.4);
  b.box(C.metalDark, 0.16, 1.9, 0.16, 0, 0.4, -0.4);
  b.box(C.metal, 2.6, 0.1, 0.1, 0, 2.3, -0.4, -0.06);
  for (const sx of [-1.15, 1.15]) {
    b.box(C.iron, 0.03, 0.55, 0.03, sx, 1.8, -0.4);
    b.box(C.metal, 0.9, 0.06, 0.7, sx, 1.76, -0.4);
  }
  // 阈值杆：红白相间，表示"线在这里"
  for (let k = 0; k < 4; k++) b.box(k % 2 ? C.white : C.red, 0.1, 0.3, 0.1, 1.42, 0.1 + k * 0.3, 0.75);
  const g = gates[0];
  const thr = g.criteria.map((c) => c.passIf).filter(Boolean).slice(0, 2).join(' · ');
  const byRule = !prov && g.status === 'passed_by_rule';
  plaqueAt(b, atlas, 'sign', `${gates.map((x) => x.id).join(' · ')}${prov ? ' · 暂判' : byRule ? ' · 按规则过' : ''}${thr ? '\n' + shortText(thr, 16) : ''}`, prov || byRule ? 'warn' : 'plaque', -0.2, 0.15, 1.2, 0.62, FACE, 3.2);
  // 编号就是它所在的工位（p:<项目>:line:<主线>:<列>），点开看的是这一列的工位详情
  const rec = owner.building(id, `判据门 ${gates.map((x) => x.id).join(' · ')}`, x, z, { hit: [STATION, 2.6, STATION], labelY: 3.0, levels: L2, prio: 24, color: P.colorCss, pickPrio: 3 });
  // 判据什么时候写的：先于结果 / 不是 / 待核实（登记没写就是待核实，不当成"先于结果"）
  const when = g.before === true ? '判据先于结果写定' : g.before === false ? '判据不是先于结果写的' : '判据何时写定待核实';
  const head = prov ? '暂判（没出终判，不算通过）' : byRule ? `按预设规则通过${g.confirmNote ? ' · 判据口径待你确认' : ''}` : when;
  kit.setLabel(rec, head, prov || byRule ? 'tw-wait' : '',
    [byRule && g.verdict ? shortText(g.verdict, 40) : '', ...g.criteria.map((c) => `${c.name || ''} ${c.passIf || ''}`.trim()).filter(Boolean).slice(0, 3)].filter(Boolean).join('\n'));
}

/** 计数格：a/b 这样的数（例如正式录帧 0/900）画成一格格方块：做完的实心，没做的是蓝图线框 */
function counter(world, owner, batch, P, L, n, a, total, x, z) {
  const kit = world.kit, atlas = world.atlas;
  const b = new VBld(kit, batch, x, z);
  b.box(C.paving, STATION, 0.1, STATION, 0, 0, 0);
  const cells = Math.min(total, 48), per = Math.ceil(total / cells), full = Math.floor(a / per);
  const cols = 8;
  for (let k = 0; k < cells; k++) {
    const px = -1.3 + (k % cols) * 0.37, pz = -1.25 + Math.floor(k / cols) * 0.37;
    if (k < full) b.box(C.cream2, 0.3, 0.3, 0.3, px, 0.1, pz);
    else b.put(kit.G.box(), [0x8cc4ff, 'blue+wire'], px, 0.1, pz, 0.3, 0.3, 0.3);
  }
  plaqueAt(b, atlas, 'sign', `${shortText(n.label, 8)} ${a}/${total}`, 'plaque', 0, 0.45, 1.35, 0.5, FACE, 3.2);
}

/** 空地：围栏 + 测量桩 + 牌子 */
function buildLot(world, owner, batch, P, L, xa, xb, z) {
  const kit = world.kit;
  const b = new VBld(kit, batch, (xa + xb) / 2, z);
  const w = xb - xa, d = 3.4;
  b.box(0xb39a72, w, 0.05, d, 0, 0.01, 0);
  for (let x = -w / 2; x <= w / 2 + 0.01; x += 1.8) {
    b.box(C.wood, 0.1, 0.7, 0.1, x, 0, -d / 2);
    b.box(C.wood, 0.1, 0.7, 0.1, x, 0, d / 2);
  }
  b.box(C.wood, w, 0.06, 0.05, 0, 0.55, -d / 2);
  b.box(C.wood, w, 0.06, 0.05, 0, 0.55, d / 2);
  b.box(C.wood, w, 0.06, 0.05, 0, 0.3, d / 2);
  for (let k = 0; k < 6; k++) {
    b.box(C.white, 0.08, 0.55, 0.08, -w / 2 + 3 + k * (w - 6) / 5, 0, (k % 2 ? 0.6 : -0.6));
    b.box(0xff6a3a, 0.09, 0.12, 0.09, -w / 2 + 3 + k * (w - 6) / 5, 0.5, (k % 2 ? 0.6 : -0.6));
  }
  const ref = L.blockers.find((x) => x.ref);
  plaqueAt(b, world.atlas, 'sign', `空地 · ${shortText(L.short, 12)}${ref ? ' · 等 ' + ref.ref : ''}`, 'plaque', -w / 2 + 6, 0.65, d / 2 + 0.1, 0.55, 0, 10);
  const rec = owner.building(`p:${P.key}:lot:${L.id}`, `空地 · ${L.short}`, (xa + xb) / 2, z, { hit: [w, 1.2, d], labelY: 2.2, levels: L2, prio: 20, color: P.colorCss });
  kit.setLabel(rec, ref ? `等 ${ref.ref}` : '还没开始', 'tw-off', L.headline || '');
}
