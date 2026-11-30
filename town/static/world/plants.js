/**
 * 电厂：一台服务器一块地台，一张卡一座反应堆；主远程 GPU 机沿用老城东海上的现有小岛。
 *   光环亮度 = 利用率；外圈虚线 = 名义归属（登记）；实心光环 = 实际在用的进程归属（实时轮询）；两者不一致加一圈黄色。
 *   没接入实时轮询的机器只画名义归属，挂"未接入"；离线是常态的机器连不上写"可能休眠"。
 *   仓库水位 = 磁盘余量；灯塔 = 看门狗，哪个项目没配，那个方向就留一道暗缝。
 * 未纳入管理的机器画成雾里的灰色地块；打开了只读轮询的从雾里出来，画成小电站。
 */
import * as THREE from 'three';
import { C, VBld, plaqueAt, clamp, shortText, str, num, arr, makeRng, TAU, mixHex, fmtMDHM, hostShort } from './common.js';
import { PLANT_SITES, SPARE_FAR } from './layout.js';

const L0 = 1, L1 = 2, L2 = 4, L12 = 6, L012 = 7;
const FACE = -0.6;
const _m = new THREE.Matrix4(), _q = new THREE.Quaternion(), _v = new THREE.Vector3(), _s = new THREE.Vector3(), _c = new THREE.Color(), _e = new THREE.Euler();

/* ---------- 反应堆的会动部分（实例化，全世界共用） ---------- */
export class ReactorSet {
  constructor(kit, parent, cap = 24) {
    this.kit = kit;
    this.cap = cap;
    this.coreMat = new THREE.MeshBasicMaterial({ toneMapped: false });
    this.core = new THREE.InstancedMesh(kit.G.cyl(10), this.coreMat, cap);
    this.haloMat = new THREE.MeshBasicMaterial({ transparent: true, opacity: 0.9, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false });
    this.halo = new THREE.InstancedMesh(kit.G.torus(1, 0.07, 6, 36), this.haloMat, cap * 2);
    this.warnMat = new THREE.MeshBasicMaterial({ color: 0xffd23f, toneMapped: false });
    this.warn = new THREE.InstancedMesh(kit.G.torus(1, 0.05, 4, 40), this.warnMat, cap);
    for (const im of [this.core, this.halo, this.warn]) {
      im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      im.frustumCulled = false;
      im.castShadow = false;
      im.count = 0;
      parent.add(im);
    }
    this.core.setColorAt(0, _c.set(0xffffff));
    this.halo.setColorAt(0, _c.set(0xffffff));
    this.list = [];
    this.sparkT = 0;
  }
  clearOwner(owner) { this.list = this.list.filter((r) => r.owner !== owner); }
  add(r) { if (this.list.length < this.cap) this.list.push(r); return r; }
  update(dt, time) {
    let nc = 0, nh = 0, nw = 0;
    this.sparkT -= dt;
    const spark = this.sparkT <= 0;
    if (spark) this.sparkT = 1.3;
    for (const r of this.list) {
      if (r.warnOnly) {
        if (r.mismatch) {
          _q.setFromEuler(_e.set(Math.PI / 2, 0, 0));
          _m.compose(_v.set(r.x, r.y + 0.12, r.z), _q, _s.setScalar(r.s * 3.3));
          this.warn.setMatrixAt(nw++, _m);
        }
        if (spark && r.contention) this.kit.burst(new THREE.Vector3(r.x, 4.8, r.z), 0xff4d4d, 10, 3.2, 0.12);
        continue;
      }
      r.util = r.util + (r.utilT - r.util) * (1 - Math.exp(-dt / 1.0));
      // 芯：实际归属的颜色；没接入是暗蓝灰；空闲是暗的
      const lit = r.unknown ? 0.18 : 0.22 + r.util * 0.95;
      _c.setHex(r.coreCol).multiplyScalar(lit);
      _m.compose(_v.set(r.x, r.y + 0.5, r.z), _q.identity(), _s.set(r.s * 0.55, r.s * 2.5, r.s * 0.55));
      this.core.setMatrixAt(nc, _m);
      this.core.setColorAt(nc, _c);
      nc++;
      if (!r.unknown && r.util > 0.02 && nh + 2 <= this.cap * 2) {
        r.spin += dt * (0.4 + r.util * 2.6);
        _c.setHex(r.coreCol).multiplyScalar(0.15 + r.util * 0.85);
        for (let k = 0; k < 2; k++) {
          _e.set(1.25 + k * 0.6 + Math.sin(time * 0.3 + k) * 0.15, r.spin * (k ? -0.8 : 1), k * 0.3);
          _q.setFromEuler(_e);
          const rad = r.s * (1.25 + k * 0.4);
          _m.compose(_v.set(r.x, r.y + 1.9 * r.s, r.z), _q, _s.set(rad, rad, rad));
          this.halo.setMatrixAt(nh, _m);
          this.halo.setColorAt(nh, _c);
          nh++;
        }
      }
      if (r.mismatch) {
        _q.setFromEuler(_e.set(Math.PI / 2, 0, 0));
        _m.compose(_v.set(r.x, r.y + 0.12, r.z), _q, _s.setScalar(r.s * 2.75));
        this.warn.setMatrixAt(nw++, _m);
      }
      if (spark && r.contention && !r.unknown) this.kit.burst(new THREE.Vector3(r.x, r.y + 2.6 * r.s, r.z), 0xff4d4d, 10, 3.2, 0.12);
    }
    this.core.count = nc;
    this.halo.count = nh;
    this.warn.count = nw;
    for (const im of [this.core, this.halo, this.warn]) im.instanceMatrix.needsUpdate = true;
    if (this.core.instanceColor) this.core.instanceColor.needsUpdate = true;
    if (this.halo.instanceColor) this.halo.instanceColor.needsUpdate = true;
  }
  dispose() {
    for (const m of [this.coreMat, this.haloMat, this.warnMat]) m.dispose();
    for (const im of [this.core, this.halo, this.warn]) im.dispose();
  }
}

/* ---------- 雾里的灰云团（远处的灰色地块、"别人的"灰线伸进去的云） ---------- */
export class MistSet {
  constructor(kit, parent, cap = 90) {
    this.mat = new THREE.MeshLambertMaterial({ color: 0xffffff, emissive: 0xdfe6ee, emissiveIntensity: 0.45, transparent: true, opacity: 0.55, depthWrite: false });
    this.im = new THREE.InstancedMesh(kit.G.ico(1), this.mat, cap);
    this.im.count = 0;
    this.im.frustumCulled = false;
    this.im.castShadow = false;
    this.im.renderOrder = 7;
    parent.add(this.im);
    this.cap = cap;
    this.items = [];
  }
  clearOwner(owner) { this.items = this.items.filter((x) => x.owner !== owner); this.dirty = true; }
  add(x, y, z, sx, sy, sz, owner) { if (this.items.length < this.cap) this.items.push({ x, y, z, sx, sy, sz, owner }); this.dirty = true; }
  update(night) {
    if (this.dirty) {
      this.items.forEach((it, i) => {
        _m.compose(_v.set(it.x, it.y, it.z), _q.identity(), _s.set(it.sx, it.sy, it.sz));
        this.im.setMatrixAt(i, _m);
      });
      this.im.count = this.items.length;
      this.im.instanceMatrix.needsUpdate = true;
      this.dirty = false;
    }
    this.mat.emissive.setHex(0xdfe6ee).lerp(_c.setHex(0x3a4254), night * 0.85);
  }
  dispose() { this.mat.dispose(); this.im.dispose(); }
}

/* ---------- 地台（电厂、远处的灰地块共用） ---------- */
function slab(kit, batch, r, top, side = C.soil, thick = 4.2) {
  const W = r.x1 - r.x0, D = r.z1 - r.z0, cx = (r.x0 + r.x1) / 2, cz = (r.z0 + r.z1) / 2;
  const b = new VBld(kit, batch, cx, cz);
  b.box(top, W, 0.5, D, 0, -0.5, 0);
  // 天空之城：下面是一块浮空岩（色调跟侧面的颜色走：灰地块偏灰）
  batch.addRaw('rock', kit.rockGeometry(r, { top: -0.95, depth: Math.max(7, Math.min(W, D) * 0.55), tint: side === C.soil ? null : side }));
  batch.addRaw('solid', kit.rootsGeometry(r, { top: -1.6, len: 5 }));
  return b;
}

/** 名义归属 / 实际归属 → 颜色 */
function ownerColor(world, key) {
  if (!key) return null;
  if (key === 'neighbor' || key === 'other' || key === 'others') return 0x9aa1aa;
  const p = world.model && world.model.projectByKey.get(key);
  if (p) return p.color;
  if (key === 'auto_agent' || key === 'town') return 0x4fe0b0;
  return 0x9aa1aa;
}
function ownerName(world, key) {
  if (!key) return '无';
  if (key === 'neighbor' || key === 'other' || key === 'others') return '别人的';
  if (key === 'data_collection') return '数据收集';
  const p = world.model && world.model.projectByKey.get(key);
  if (p) return p.short;
  if (key === 'auto_agent' || key === 'town') return 'Auto-Agent';
  return key;
}

/**
 * 一台机器。返回锚点：{center, gpus: Map(index → {top, x, z}), pylon, cloud}
 */
export function buildPlant(world, owner, host, site, shared = null) {
  const kit = world.kit, atlas = world.atlas;
  // 所有机器共用一个归属和一批合批网格（shared）：一起重建，省绘制调用
  const batch = shared || owner.newBatch();
  const flush = () => { if (!shared) owner.meshes.push(...Object.values(batch.build(owner.group, owner.om.mats))); };
  const anchors = { center: null, gpus: new Map(), pylons: [], island: false };
  owner.anchors = anchors;
  const gpus = host.gpus;
  const polled = host.polled === true && host.ok !== false;
  const unreachable = host.polled === true && host.ok === false;  // 真轮询过、这一轮连不上
  const sleepy = host.offlineIsNormal && unreachable;            // 离线是常态的机器：写"可能休眠"，不写"挂了"
  let used = 0, free = 0, others = 0;
  const assignSummary = new Map();
  const reactors = [];
  const addReactor = (g, x, z, y, s) => {
    const actual = polled ? g.actual : null;
    const util = polled ? clamp(num(g.util, 0) / 100, 0, 1) : 0;
    const coreKey = actual || null;
    const coreCol = coreKey ? ownerColor(world, coreKey) : polled ? 0x2c3343 : 0x55627a;
    const r = {
      owner: owner.key, host: host.alias, x, z, y, s, util: 0, utilT: util, coreCol, unknown: !polled, spin: Math.random() * TAU,
      mismatch: polled && g.assigned && actual && actual !== g.assigned,
      contention: polled && !!g.contention,
    };
    world.reactors.add(r);
    reactors.push(r);
    if (polled) {
      if (actual && actual !== 'neighbor' && actual !== 'other') used++;
      else if (actual) others++;
      else free++;
    }
    if (g.assigned) {
      const a = assignSummary.get(g.assigned) || [];
      a.push(g.index);
      assignSummary.set(g.assigned, a);
    }
    return r;
  };

  if (site.kind === 'island') {
    // 主远程 GPU 岛：老城的小岛已经画好了反应堆和显存柱，这里只补名义虚线圈、看门狗灯塔和点选
    const ix = site.x, iz = site.z;
    anchors.island = true;
    anchors.center = new THREE.Vector3(ix, 0, iz);
    const b = new VBld(kit, batch, ix, iz);
    const g = gpus[0];
    if (g) {
      const nc = g.assigned ? ownerColor(world, g.assigned) : 0x9aa1aa;
      for (let k = 0; k < 16; k++) {
        const a = (k / 16) * TAU;
        b.boxC(nc, 0.7, 0.08, 0.22, Math.sin(a) * 3.0, 0.6, Math.cos(a) * 3.0, 0, a + Math.PI / 2, 0);
      }
      const actual = polled ? g.actual : null;
      // 芯和光环由老城的岛自己画（实时数据），这里只要黄圈（名义和实际不一致）和争用的红火花
      const mis = polled && g.assigned && actual && actual !== g.assigned;
      if (mis || (polled && g.contention)) world.reactors.add({ owner: owner.key, host: host.alias, x: ix, z: iz, y: 0.55, s: 1.0, util: 0, utilT: 0, coreCol: 0, unknown: false, spin: 0, mismatch: mis, contention: polled && !!g.contention, warnOnly: true });
      anchors.gpus.set(g.index ?? 0, { top: new THREE.Vector3(ix, 5.6, iz), x: ix, z: iz });
      // 显存按项目分段：只在有实时数据、能分出归属时画；老城原来那根按进程类别的柱子不动
      if (polled && g.users.length && g.total) {
        const bx = -3.3, bz = -1.7, H = 4.0;
        b.box(C.metalDark, 1.15, 0.18, 1.15, bx, 0.55, bz);
        b.box(C.metalDark, 1.15, 0.16, 1.15, bx, 0.73 + H, bz);
        for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) b.box(C.metalDark, 0.1, H, 0.1, bx + px * 0.52, 0.73, bz + pz * 0.52);
        let y = 0.73;
        for (const u of g.users) {
          const h = clamp(num(u.mib, 0) / g.total, 0, 1) * H;
          if (h < 0.03 || y + h > 0.73 + H + 0.01) continue;
          b.box(ownerColor(world, u.project), 0.86, h, 0.86, bx, y, bz);
          y += h;
        }
        plaqueAt(b, atlas, 'sign', '显存按项目', 'plaque', bx, 0.62, bz + 0.62, 0.34, FACE, 2.4);
      }
      owner.pick('gpu', `${host.alias}:${g.index ?? 0}`, `${host.alias} · GPU ${g.index ?? 0}`, ix, 1.0, iz, 2.4, 4.6, 2.4, { prio: 3 });
      if (polled) {
        if (actual && actual !== 'neighbor' && actual !== 'other') used++;
        else if (actual) others++;
        else free++;
      }
      if (g.assigned) assignSummary.set(g.assigned, [g.index ?? 0]);
    }
    lighthouse(world, owner, batch, host, ix + 4.2, iz - 2.2, 0.7);
    anchors.pylons.push(new THREE.Vector3(ix - 1.6, 6.6, iz + 3.2));
    flush();
    anchors.info = { polled, used, free, others, assign: assignSummary, label: host.label };
    return anchors;
  }

  const r = site;
  const cx = (r.x0 + r.x1) / 2, cz = (r.z0 + r.z1) / 2;
  anchors.center = new THREE.Vector3(cx, 0, cz);
  const b = slab(kit, batch, r, site.kind === 'far' ? 0x9ea4ab : 0x7d817f, site.kind === 'far' ? 0x8f8a84 : C.soil);
  const W = r.x1 - r.x0, D = r.z1 - r.z0;
  b.box(site.kind === 'far' ? 0xa9aeb5 : 0x8a8d8b, W - 1.6, 0.06, D - 1.6, 0, 0, 0);
  if (site.kind === 'far') {
    // 雾里的灰色地块：几栋灰房子与码头吊车，挂"未分配 / 未纳入管理"
    const g = 0xa3a8af;
    b.box(g, 4.5, 2.4, 3.2, -2.5, 0, -2.0);
    b.roof(0x8c9198, 4.8, 1.2, 3.5, -2.5, 2.4, -2.0, Math.PI / 2);
    b.box(g, 3.0, 3.6, 2.6, 3.0, 0, 1.0);
    if (site.crane) {
      b.box(0x8c9198, 0.4, 6.5, 0.4, 4.6, 0, -3.4);
      b.box(0x8c9198, 5.5, 0.35, 0.35, 2.4, 6.5, -3.4);
      b.box(0x8c9198, 0.08, 2.4, 0.08, 0.2, 4.1, -3.4);
    } else {
      for (let k = 0; k < 3; k++) b.box(0x9aa0a8, 1.4, 1.1, 1.4, -4 + k * 1.8, 0, 3.2);
    }
    for (let k = 0; k < 7; k++) {
      const a = (k / 7) * TAU;
      world.mist.add(cx + Math.sin(a) * W * 0.45, 2.5 + (k % 3) * 1.4, cz + Math.cos(a) * D * 0.45, 4.5, 2.2, 3.8, owner.key);
    }
    world.mist.add(cx, 6.5, cz, 7, 2.6, 6, owner.key);
    flush();
    const rec = owner.building(`plant:${host.alias}`, host.alias, cx, cz, { hit: [W, 4, D], labelY: 8.5, levels: L012, prio: 8, labelCls: 'tw-far' });
    kit.setLabel(rec, host.status || '未纳入管理', 'tw-off', host.note ? shortText(host.note, 60) : '');
    anchors.info = { far: true };
    anchors.cloud = new THREE.Vector3(cx, 7, cz);
    return anchors;
  }

  // 正经的电厂：反应堆按 4 个一排
  const n = Math.max(1, gpus.length);
  const perRow = site.kind === 'small' ? 1 : Math.min(4, n);
  const rows = Math.ceil(n / perRow);
  const s = site.kind === 'small' ? 0.85 : 1.0;
  const pitchX = site.kind === 'small' ? 0 : (W - 10) / Math.max(1, perRow - 1);
  const pitchZ = site.kind === 'small' ? 0 : Math.min(11, (D - 12) / Math.max(1, rows - 1));
  gpus.forEach((g, i) => {
    const col = i % perRow, row = Math.floor(i / perRow);
    const x = site.kind === 'small' ? cx + 1.6 : r.x0 + 5 + col * pitchX;
    const z = site.kind === 'small' ? cz + 1.0 : r.z0 + 7.6 + row * pitchZ + (rows === 1 ? (D - 15) / 2 : 0);
    const rb = new VBld(kit, batch, x, z, 0, s);
    rb.cyl(C.metalDark, 2.3, 0.45, 0, 0, 0, 6);
    rb.cyl(C.iron, 1.55, 0.3, 0, 0.45, 0, 6);
    rb.cyl(C.metalDark, 1.05, 0.45, 0, 3.4, 0, 10);
    rb.cone(C.metal, 0.85, 0.6, 0, 3.85, 0, 10);
    for (const a of [0.4, 2.5, 4.6]) rb.box(C.metalDark, 0.18, 3.0, 0.18, Math.sin(a) * 1.15, 0.75, Math.cos(a) * 1.15);
    // 外圈虚线：名义归属（登记）
    const nc = g.assigned ? ownerColor(world, g.assigned) : 0xb9bec6;
    for (let k = 0; k < 14; k++) {
      const a = (k / 14) * TAU;
      rb.boxC(g.assigned ? nc : 0xc9cdd3, 0.62, 0.07, 0.2, Math.sin(a) * 2.75, 0.07, Math.cos(a) * 2.75, 0, a + Math.PI / 2, 0);
    }
    plaqueAt(rb, atlas, 'led', String(g.index ?? i), polled ? (g.actual ? 'ledg' : 'led') : 'ledw', 1.75, 0.5, 1.75, 0.55, FACE);
    addReactor(g, x, z, 0.75 * s, s);
    anchors.gpus.set(g.index ?? i, { top: new THREE.Vector3(x, 4.5 * s, z), x, z });
    const gid = `${host.alias}:${g.index ?? i}`;
    const gr = owner.building(`plant:${host.alias}:gpu:${g.index ?? i}`, `GPU ${g.index ?? i}`, x, z, {
      hit: [4.4 * s, 4.6 * s, 4.4 * s], labelY: 5.3 * s, levels: L2, prio: 28, pick: { type: 'gpu', id: gid }, pickPrio: 3,
    });
    const line = polled
      ? (g.actual ? `${ownerName(world, g.actual)}${g.util != null ? ' · ' + Math.round(g.util) + '%' : ''}` : '空着')
      : g.assigned ? `名义 ${ownerName(world, g.assigned)} · 未接入` : '未接入';
    const mem = polled && g.used != null && g.total ? ` · ${(g.used / 1024).toFixed(0)}/${(g.total / 1024).toFixed(0)} GB` : '';
    kit.setLabel(gr, line + mem, polled ? (g.actual && g.actual !== 'neighbor' ? 'tw-ok' : g.actual ? 'tw-off' : '') : 'tw-off',
      [g.assigned ? '名义：' + ownerName(world, g.assigned) : '名义：未分配', polled && g.actual && g.assigned && g.actual !== g.assigned ? '名义和实际不一致' : '', g.contention ? '有争用' : ''].filter(Boolean).join(' · '));
  });
  // 冷却塔（有卡在用才冒白汽）+ 机柜
  if (site.kind === 'big') {
    for (const [ox, oz] of [[-W / 2 + 4.5, -D / 2 + 3.6], [-W / 2 + 10.5, -D / 2 + 3.2]]) {
      b.fr(C.concrete, 1.6, 2.4, 3.2, ox, 0, oz, 14);
      b.fr(C.concrete, 1.9, 1.6, 3.4, ox, 3.2, oz, 14);
      if (polled && used > 0) owner.smoke.push({ p: new THREE.Vector3(cx + ox, 7.0, cz + oz), col: 0xf4f6f8, every: 0.5, t: Math.random(), size: 0.9 });
    }
    for (let k = 0; k < 5; k++) {
      b.box(C.iron, 1.0, 1.9, 0.8, W / 2 - 2.0, 0, -D / 2 + 3.5 + k * 1.1);
      b.box([0x7dff9a, 'glow'], 0.04, 0.08, 0.5, W / 2 - 2.52, 1.1, -D / 2 + 3.5 + k * 1.1);
    }
  } else {
    // 小电站：一间小屋；离线是常态的节点（如笔记本）屋顶一台打开的笔记本，工作站屋顶一台机箱
    b.box(C.cream, 3.4, 2.0, 2.8, -2.6, 0, -2.2);
    b.box(C.roofBlue, 3.6, 0.2, 3.0, -2.6, 2.0, -2.2);
    if (host.offlineIsNormal) {
      b.box(C.metalDark, 1.6, 0.08, 1.1, -2.6, 2.2, -2.0);
      b.boxC(C.metalDark, 1.6, 1.0, 0.08, -2.6, 2.75, -2.55, -0.25, 0, 0);
      b.boxC([0x9fe6ff, 'glow'], 1.4, 0.82, 0.02, -2.6, 2.75, -2.5, -0.25, 0, 0);
    } else {
      b.box(C.iron, 1.2, 1.7, 1.6, -2.6, 2.2, -2.2);
      b.box([0x7dff9a, 'glow'], 0.04, 0.08, 1.1, -3.22, 3.3, -2.2);
    }
  }
  // 仓库水位：磁盘余量
  {
    const wx = site.kind === 'small' ? -W / 2 + 2.2 : W / 2 - 4.2, wz = site.kind === 'small' ? D / 2 - 2.2 : D / 2 - 3.6;
    const disk = host.disk;
    b.cyl([C.glassC, 'glass'], 1.3, 3.0, wx, 0, wz, 14);
    b.cyl(C.metalDark, 1.38, 0.18, wx, 3.0, wz, 14);
    if (disk && disk.total) {
      const f = clamp(num(disk.free, 0) / disk.total, 0, 1);
      b.cyl(0x5aa6c8, 1.22, Math.max(0.05, f * 2.9), wx, 0.05, wz, 14);
      plaqueAt(b, atlas, 'sign', `磁盘余 ${Math.round(disk.free)} GB`, f < 0.1 ? 'bad' : 'plaque', wx, 0.2, wz + 1.35, 0.42, FACE);
    } else plaqueAt(b, atlas, 'sign', '磁盘 未接入', 'chalk', wx, 0.2, wz + 1.35, 0.4, FACE);
  }
  // 灯塔：看门狗
  if (host.watchdog) {
    const lx = site.kind === 'small' ? W / 2 - 1.8 : -W / 2 + 2.6, lz = site.kind === 'small' ? -D / 2 + 1.8 : D / 2 - 2.6;
    lighthouse(world, owner, batch, host, cx + lx, cz + lz, site.kind === 'small' ? 0.6 : 1.0);
  }
  // 进线塔：四个方向各一根
  for (const [px, pz] of [[0, -D / 2 + 0.9], [0, D / 2 - 0.9], [-W / 2 + 0.9, 0], [W / 2 - 0.9, 0]]) {
    b.box(C.metalDark, 0.45, 10.5, 0.45, px, 0, pz);
    b.box(C.metalDark, 2.6, 0.18, 0.22, px, 10.4, pz);
    anchors.pylons.push(new THREE.Vector3(cx + px, 10.6, cz + pz));
  }
  if (!polled) plaqueAt(b, atlas, 'sign', sleepy ? (host.offlineLabel || '可能休眠') : unreachable ? '连不上' : '未接入实时轮询', sleepy ? 'blue' : 'chalk', -W / 2 + 4.5, 0.1, D / 2 - 1.2, 0.62, FACE, 6);
  flush();
  // 整个电厂的标签
  const names = [...assignSummary.entries()].map(([k, list]) => `${ownerName(world, k)}（${list.join('/')} 号卡）`).join(' · ');
  const rec = owner.building(`plant:${host.alias}`, hostShort(host.label || host.alias, 20), cx, cz, { hit: [W, 0.6, D], hitY: -0.5, labelY: 12, levels: L012, prio: 90, keep: true, labelCls: 'tw-plant', pickPrio: 0 });
  let sub, cls = '';
  if (polled) {
    sub = `在用 ${used}/${n} 卡${others ? ' · 别人占 ' + others : ''} · 空 ${free}`;
    cls = used ? 'tw-ok' : '';
  } else {
    // 没接入实时轮询：只说名义归属，不猜在不在用；离线是常态的写"可能休眠"，不写"挂了"
    sub = sleepy ? `连不上 · ${host.offlineLabel || '可能休眠'}` : unreachable ? '这一轮连不上' : '未接入实时轮询';
    if (names) sub += `\n名义：${names}`;
    cls = 'tw-off';
  }
  const wd = host.watchdog;
  kit.setLabel(rec, sub, cls, [wd ? (wd.installed ? '看门狗 已装' + (wd.missing.length ? '（没配：' + wd.missing.map((k) => ownerName(world, k)).join('、') + '）' : '') : '看门狗 没装') : '', host.checkedAt ? '截至 ' + fmtMDHM(host.checkedAt) : ''].filter(Boolean).join(' · '));
  anchors.info = { polled, used, free, others, assign: assignSummary, label: host.label };
  return anchors;
}

/** 灯塔：看门狗。配了的项目方向有一道光，没配的留暗缝 */
function lighthouse(world, owner, batch, host, x, z, s) {
  const kit = world.kit, atlas = world.atlas;
  const b = new VBld(kit, batch, x, z, 0, s);
  b.fr(C.white, 0.75, 1.1, 5.4, 0, 0, 0, 10);
  for (let k = 0; k < 3; k++) b.fr(C.red, 0.82 - k * 0.08 + 0.02, 0.9 - k * 0.08 + 0.02, 0.5, 0, 1.0 + k * 1.6, 0, 10);
  b.cyl(C.metalDark, 1.0, 0.2, 0, 5.4, 0, 10);
  b.cyl([C.glassC, 'glass'], 0.62, 0.9, 0, 5.6, 0, 10);
  b.cone(C.red, 0.8, 0.7, 0, 6.5, 0, 10);
  const wd = host.watchdog || {};
  const installed = wd.installed === true;
  owner.lamp(x, (6.05) * s, z, 0.42 * s, installed ? 0xfff0a8 : 0x59606b, installed ? 'on' : 'off');
  // 光束：朝每个项目街区（没配看门狗的项目留暗缝）
  const missing = new Set(wd.missing || []);
  if (installed) {
    for (const p of world.model.projects) {
      if (!p.anchorsCenter) continue;
      const dx = p.anchorsCenter.x - x, dz = p.anchorsCenter.z - z;
      const yaw = Math.atan2(dx, dz);
      if (missing.has(p.key)) {
        b.put(kit.G.boxC(), 0x2b2f38, Math.sin(yaw) * 1.25, 6.05, Math.cos(yaw) * 1.25, 0.3, 0.5, 0.1, 0, yaw, 0);
        continue;
      }
      b.put(kit.G.cone(8), [0xfff3b0, 'glass'], Math.sin(yaw) * 2.6, 6.05, Math.cos(yaw) * 2.6, 0.55, 4.4, 0.55, Math.PI / 2, yaw, 0);
    }
  }
  const missTxt = (wd.missing || []).map((k) => ownerName(world, k)).join('、');
  plaqueAt(b, atlas, 'sign', installed ? (missTxt ? `看门狗 · 没配 ${missTxt}` : '看门狗') : '看门狗 没装', installed && !missTxt ? 'plaque' : 'warn', 0, 0.2, 1.25, 0.45, FACE, 4.5);
  const rec = owner.building(`lighthouse:${host.alias}`, '看门狗灯塔', x, z, { hit: [2.4 * s, 7 * s, 2.4 * s], labelY: 7.4 * s, levels: L2, prio: 16 });
  kit.setLabel(rec, installed ? (missTxt ? `没配：${missTxt}` : '各项目都配了') : '没装', installed && !missTxt ? '' : 'tw-wait', '');
}

/** 机器 → 地块位置（按纳管状态和卡数自动分配大电厂、GPU 岛、小电站或灰色备用空位） */
export function plantSites(hosts) {
  const out = new Map();
  let usedBig = false, usedIsland = false, usedSmall = false, spare = 0;
  const farSlots = [PLANT_SITES.remote1, PLANT_SITES.remote2, ...SPARE_FAR];
  for (const h of hosts) {
    const s = PLANT_SITES[h.alias];
    if (s) {
      out.set(h.alias, s.kind === 'far' && h.polled ? { ...s, kind: 'small' } : s);
      if (s.kind === 'big') usedBig = true;
      else if (s.kind === 'island') usedIsland = true;
      else if (s.kind === 'small') usedSmall = true;
      continue;
    }
    if (h.managed) {
      const gpus = (h.gpus && h.gpus.length) || h.gpu_count || 1;
      if (gpus >= 2 && !usedBig) {
        out.set(h.alias, PLANT_SITES.primary);
        usedBig = true;
      } else if (!usedIsland) {
        out.set(h.alias, PLANT_SITES.island);
        usedIsland = true;
      } else if (!usedSmall) {
        out.set(h.alias, PLANT_SITES.workstation);
        usedSmall = true;
      } else if (spare < farSlots.length) {
        out.set(h.alias, { ...farSlots[spare++], kind: 'small' });
      }
    } else if (spare < farSlots.length) {
      out.set(h.alias, { ...farSlots[spare++], kind: h.polled ? 'small' : 'far', crane: spare === 1 });
    }
  }
  return out;
}
