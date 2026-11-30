/**
 * 电线、管道、关系线、桥（§2.4、§1.5）。
 *   电线：颜色 = 项目，粗细 = 卡数（每张卡一根，并排成一束），流光 = 利用率（只有实时数据才流动），
 *         虚线 = 分了卡没在用；"别人的"进程画成灰色虚线伸进云里。
 *   管道：共用的环境、数据集和交叉实验，拱在天上的粗管子。
 *   关系线：方法同源这类关系，高空的细虚线。
 * 所有电线和关系线合成一块网格、一个着色器（一次绘制调用）。
 */
import * as THREE from 'three';
import { C, VBld, plaqueAt, shortText, clamp, num, str, mixHex } from './common.js';

const L1 = 2, L2 = 4, L12 = 6;
const FACE = -0.6;

/* ---------- 电线的着色器 ---------- */
const WIRE_VS = `
attribute vec3 aColor; attribute float aS; attribute float aFlow; attribute float aDash; attribute float aOwner;
varying vec3 vC; varying float vS; varying float vFlow; varying float vDash; varying float vOwner;
#include <fog_pars_vertex>
void main(){
  vC = aColor; vS = aS; vFlow = aFlow; vDash = aDash; vOwner = aOwner;
  vec4 mvPosition = modelViewMatrix * vec4( position, 1.0 );
  gl_Position = projectionMatrix * mvPosition;
  #include <fog_vertex>
}`;
const WIRE_FS = `
uniform float uTime; uniform float uFade[8]; uniform float uNight;
varying vec3 vC; varying float vS; varying float vFlow; varying float vDash; varying float vOwner;
#include <fog_pars_fragment>
void main(){
  if ( vDash > 0.5 && mod( vS, 1.7 ) > 0.95 ) discard;
  int oi = int( vOwner + 0.5 );
  float a = 1.0;
  for ( int i = 0; i < 8; i++ ) { if ( i == oi ) a = uFade[ i ]; }
  float pulse = 0.0;
  if ( vFlow > 0.001 ) {
    float ph = fract( vS * 0.07 - uTime * ( 0.22 + vFlow * 1.2 ) );
    pulse = smoothstep( 0.78, 0.97, ph ) * ( 1.0 - smoothstep( 0.97, 1.0, ph ) );
  }
  vec3 c = vC * ( 0.85 + 0.35 * uNight ) + vec3( 1.0, 0.98, 0.9 ) * pulse * 0.9;
  gl_FragColor = vec4( c, a * ( vDash > 1.5 ? 0.55 : 1.0 ) );
  #include <colorspace_fragment>
  #include <fog_fragment>
}`;

export class WireSet {
  constructor(parent) {
    this.u = { uTime: { value: 0 }, uFade: { value: new Array(8).fill(1) }, uNight: { value: 0 } };
    this.mat = new THREE.ShaderMaterial({
      uniforms: THREE.UniformsUtils.merge([THREE.UniformsLib.fog, {}]),
      vertexShader: WIRE_VS, fragmentShader: WIRE_FS, transparent: true, depthWrite: true, fog: true,
    });
    Object.assign(this.mat.uniforms, this.u);
    this.parent = parent;
    this.meshes = { power: null, relations: null };
    this.buf = { power: newBuf(), relations: newBuf() };
  }
  begin() { this.buf = { power: newBuf(), relations: newBuf() }; }
  /** pts：THREE.Vector3 数组；opt：{r, color, flow, dash(0 实线 / 1 虚线 / 2 淡虚线), owner(0..7), kind} */
  add(pts, opt) {
    const B = this.buf[opt.kind === 'relation' ? 'relations' : 'power'];
    tube(B, pts, opt.r ?? 0.2, new THREE.Color(opt.color ?? 0xffffff), opt.flow ?? 0, opt.dash ?? 0, opt.owner ?? 0);
  }
  end() {
    for (const k of ['power', 'relations']) {
      const old = this.meshes[k];
      if (old) { old.removeFromParent(); old.geometry.dispose(); this.meshes[k] = null; }
      const B = this.buf[k];
      if (!B.pos.length) continue;
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.Float32BufferAttribute(B.pos, 3));
      g.setAttribute('aColor', new THREE.Float32BufferAttribute(B.col, 3));
      g.setAttribute('aS', new THREE.Float32BufferAttribute(B.s, 1));
      g.setAttribute('aFlow', new THREE.Float32BufferAttribute(B.flow, 1));
      g.setAttribute('aDash', new THREE.Float32BufferAttribute(B.dash, 1));
      g.setAttribute('aOwner', new THREE.Float32BufferAttribute(B.own, 1));
      g.computeBoundingSphere();
      const m = new THREE.Mesh(g, this.mat);
      m.renderOrder = 3;
      m.castShadow = false;
      m.frustumCulled = false;
      this.parent.add(m);
      this.meshes[k] = m;
    }
  }
  setVisible(k, v) { if (this.meshes[k]) this.meshes[k].visible = v; this.vis = { ...(this.vis || {}), [k]: v }; }
  dispose() {
    for (const m of Object.values(this.meshes)) if (m) { m.removeFromParent(); m.geometry.dispose(); }
    this.mat.dispose();
  }
}
function newBuf() { return { pos: [], col: [], s: [], flow: [], dash: [], own: [] }; }
const _t = new THREE.Vector3(), _sd = new THREE.Vector3(), _up = new THREE.Vector3(), _a = new THREE.Vector3(), _b = new THREE.Vector3();
function tube(B, pts, r, col, flow, dash, owner) {
  if (pts.length < 2) return;
  const rings = [];
  let S = 0;
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i];
    const a = pts[Math.max(0, i - 1)], b = pts[Math.min(pts.length - 1, i + 1)];
    _t.subVectors(b, a).normalize();
    _sd.crossVectors(_t, Math.abs(_t.y) > 0.95 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0)).normalize();
    _up.crossVectors(_sd, _t).normalize();
    if (i > 0) S += p.distanceTo(pts[i - 1]);
    const ring = [];
    for (let k = 0; k < 4; k++) {
      const ang = (k / 4) * Math.PI * 2;
      ring.push(p.clone().addScaledVector(_sd, Math.cos(ang) * r).addScaledVector(_up, Math.sin(ang) * r));
    }
    rings.push({ ring, S });
  }
  const push = (v, s) => {
    B.pos.push(v.x, v.y, v.z);
    B.col.push(col.r, col.g, col.b);
    B.s.push(s);
    B.flow.push(flow);
    B.dash.push(dash);
    B.own.push(owner);
  };
  for (let i = 0; i < rings.length - 1; i++) {
    const A = rings[i], Bq = rings[i + 1];
    for (let k = 0; k < 4; k++) {
      const k2 = (k + 1) % 4;
      push(A.ring[k], A.S); push(Bq.ring[k], Bq.S); push(Bq.ring[k2], Bq.S);
      push(A.ring[k], A.S); push(Bq.ring[k2], Bq.S); push(A.ring[k2], A.S);
    }
  }
}

export function catenaryPts(a, b, sag, n = 18) {
  const out = [];
  for (let i = 0; i <= n; i++) {
    const t = i / n;
    out.push(new THREE.Vector3(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t - sag * 4 * t * (1 - t), a.z + (b.z - a.z) * t));
  }
  return out;
}
export function archPts(a, b, rise, n = 24) {
  const out = [];
  for (let i = 0; i <= n; i++) {
    const t = i / n;
    out.push(new THREE.Vector3(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t + rise * 4 * t * (1 - t), a.z + (b.z - a.z) * t));
  }
  return out;
}
function offsetPts(pts, d) {
  if (!d) return pts;
  const out = [];
  for (let i = 0; i < pts.length; i++) {
    const a = pts[Math.max(0, i - 1)], b = pts[Math.min(pts.length - 1, i + 1)];
    const dx = b.x - a.x, dz = b.z - a.z, l = Math.hypot(dx, dz) || 1;
    out.push(new THREE.Vector3(pts[i].x - (dz / l) * d, pts[i].y, pts[i].z + (dx / l) * d));
  }
  return out;
}

/**
 * 算电线：每台机器、每个项目一束。返回 [{host, project, cards: [{gpu, state:'live'|'summary'|'idle', util}], toLines:[lineId], contention}]
 * 只按数据：实时轮询给出的实际归属 > 主线 jobs 摘要 > 登记的名义归属。
 */
export function powerPlan(model) {
  const out = [];
  const others = [];
  for (const h of model.hosts) {
    if (!h.managed) continue;
    const polled = h.polled === true && h.ok !== false;
    const byProj = new Map();
    const get = (k) => { let e = byProj.get(k); if (!e) byProj.set(k, (e = { host: h.alias, project: k, cards: [], toLines: new Set(), contention: false })); return e; };
    for (const g of h.gpus) {
      const jobsHere = [];
      for (const p of model.projects) for (const L of p.lines) for (const j of L.jobs) {
        if (j.host === h.alias && (j.gpu == null ? h.gpus.length === 1 : j.gpu === g.index) && j.state === 'running') jobsHere.push({ p: p.key, line: L.id });
      }
      const projs = new Set(jobsHere.map((x) => x.p));
      if (polled && g.actual) {
        if (g.actual === 'neighbor' || g.actual === 'other') {
          others.push({ host: h.alias, gpu: g.index });
          if (g.assigned && model.projectByKey.has(g.assigned)) get(g.assigned).cards.push({ gpu: g.index, state: 'idle', util: 0 });
          continue;
        }
        if (model.projectByKey.has(g.actual)) {
          const e = get(g.actual);
          e.cards.push({ gpu: g.index, state: 'live', util: clamp(num(g.util, 0) / 100, 0, 1) });
          for (const x of jobsHere) if (x.p === g.actual) e.toLines.add(x.line);
          if (g.contention || (g.assigned && g.assigned !== g.actual) || projs.size > 1) e.contention = true;
          continue;
        }
      }
      if (projs.size) {
        for (const k of projs) {
          if (!model.projectByKey.has(k)) continue;
          const e = get(k);
          e.cards.push({ gpu: g.index, state: 'summary', util: 0 });
          for (const x of jobsHere) if (x.p === k) e.toLines.add(x.line);
          if (projs.size > 1 || (g.assigned && g.assigned !== k)) e.contention = true;
        }
        continue;
      }
      // 名义归属：接入了实时轮询却没在用的是 idle（分了卡没在用）；没接入的是 nominal（不知道在不在用，只画登记）
      if (g.assigned && model.projectByKey.has(g.assigned)) get(g.assigned).cards.push({ gpu: g.index, state: polled ? 'idle' : 'nominal', util: 0 });
    }
    for (const e of byProj.values()) if (e.cards.length) out.push({ ...e, toLines: [...e.toLines], polled });
  }
  return { bundles: out, others };
}

/** 画电线：机器 → 进线塔 → 地台进线塔 → 各条主线的厂房屋顶 */
export function buildPower(world, plan, batch) {
  const W = world.wires;
  const lines = [];
  for (const bd of plan.bundles) {
    const pa = world.plantAnchors.get(bd.host);
    const P = world.model.projectByKey.get(bd.project);
    const plate = P && world.plates.get(P.key);
    if (!pa || !plate || !plate.anchors) continue;
    const ci = world.ownerIndex(P.key);
    const target = plate.anchors.center;
    // 电厂这一侧：离地台最近的进线塔
    let pylon = pa.pylons[0] || new THREE.Vector3(pa.center.x, 10, pa.center.z);
    let best = Infinity;
    for (const p of pa.pylons) { const d = (p.x - target.x) ** 2 + (p.z - target.z) ** 2; if (d < best) { best = d; pylon = p; } }
    // 地台这一侧：朝电厂的那条边
    let intake = null; best = Infinity;
    for (const it of plate.anchors.intakes) { const d = (it.x - pylon.x) ** 2 + (it.z - pylon.z) ** 2; if (d < best) { best = d; intake = it; } }
    if (!intake) continue;
    const iTop = new THREE.Vector3(intake.x, 9.2, intake.z);
    plate.intakeUsed = plate.intakeUsed || new Set();
    if (!plate.intakeUsed.has(intake.side)) {
      plate.intakeUsed.add(intake.side);
      const b = new VBld(world.kit, batch, intake.x, intake.z);
      b.box(C.metalDark, 0.42, 9.2, 0.42, 0, 0, 0);
      b.box(C.metalDark, 2.4, 0.18, 0.22, 0, 9.1, 0);
      b.box(C.metal, 0.24, 0.5, 0.24, -0.9, 8.7, 0);
      b.box(C.metal, 0.24, 0.5, 0.24, 0.9, 8.7, 0);
    }
    const n = bd.cards.length;
    const live = bd.cards.filter((c) => c.state === 'live');
    const anyUse = bd.cards.some((c) => c.state === 'live' || c.state === 'summary');
    const nominal = bd.cards.every((c) => c.state === 'nominal');
    bd.cards.forEach((c, k) => {
      const off = (k - (n - 1) / 2) * 0.5;
      const g = pa.gpus.get(c.gpu);
      const dash = c.state === 'idle' ? 1 : c.state === 'nominal' ? 2 : 0;
      const flow = c.state === 'live' ? Math.max(0.05, c.util) : 0;
      const top = g ? g.top : pylon;
      if (g) W.add(catenaryPts(top, new THREE.Vector3(pylon.x + off * 0.4, pylon.y, pylon.z), 0.6, 10), { r: 0.13, color: P.color, flow, dash, owner: ci });
      const span = pylon.distanceTo(iTop);
      const pts = offsetPts(catenaryPts(pylon, iTop, Math.min(8, 1.2 + span * 0.05), Math.max(14, Math.round(span / 3))), off);
      W.add(pts, { r: 0.2, color: P.color, flow, dash, owner: ci });
    });
    // 地台内：进线塔 → 有作业在这台机器上的主线的厂房屋顶
    const toLines = bd.toLines.length ? bd.toLines : [];
    for (const lid of toLines) {
      const roof = plate.anchors.lineRoof.get(lid);
      if (!roof) continue;
      const flow = live.length ? Math.max(0.05, live.reduce((a, c) => a + c.util, 0) / live.length) : 0;
      W.add(catenaryPts(iTop, roof, 1.2, 14), { r: 0.15, color: P.color, flow, dash: 0, owner: ci });
    }
    lines.push({ id: `power-${bd.host}-${bd.project}`, from: pylon, to: iTop, P, cards: n, used: anyUse, nominal, contention: bd.contention, host: bd.host });
  }
  // 别人的：灰色虚线伸进云里
  for (const o of plan.others) {
    const pa = world.plantAnchors.get(o.host);
    const g = pa && pa.gpus.get(o.gpu);
    if (!g) continue;
    const top = g.top.clone();
    const cloud = new THREE.Vector3(top.x + 2.5, top.y + 15, top.z - 3);
    W.add(catenaryPts(top, cloud, -1.2, 12), { r: 0.11, color: 0x9aa1aa, flow: 0, dash: 1, owner: 0 });
    world.mist.add(cloud.x, cloud.y, cloud.z, 2.6, 1.3, 2.2, 'others');
    world.mist.add(cloud.x + 1.6, cloud.y - 0.4, cloud.z + 0.6, 1.8, 1.0, 1.6, 'others');
    world.othersNotes.push({ x: cloud.x, y: cloud.y - 2.6, z: cloud.z, host: o.host, gpu: o.gpu });
  }
  return lines;
}

/** 管道、关系线、争用线、蓝图传送带（登记的 links） */
export function buildLinks(world, owner, batch) {
  const kit = world.kit;
  const out = [];
  for (const L of world.model.links) {
    if (L.kind === 'conveyor') { conveyor(world, owner, batch, L); continue; }
    const from = world.endpoint(L.from, null);
    if (!from) continue;
    const Pf = world.model.projectByKey.get(L.from);
    let k = 0;
    for (const t of L.to) {
      const to = world.endpoint(t, L.line);
      if (!to || to.distanceTo(from) < 2) continue;
      const P = world.model.projectByKey.get(t.split(':')[0]);
      const col = P ? P.color : 0x9aa1aa;
      const sub = L.to.length > 1 ? ':' + t : '';
      if (L.kind === 'relation' || L.kind === 'contention') {
        // 关系线：高空的淡虚线（两头项目色的中间色）；争用线：橙红虚线，挂"争用"
        const conflict = L.kind === 'contention';
        const h = conflict ? 12 + k * 0.6 : 15 + k * 0.8;
        const a = from.clone().setY(h), b = to.clone().setY(h);
        const d = a.distanceTo(b);
        const rise = conflict ? 3 + d * 0.04 : 6 + d * 0.06;
        const c = conflict ? 0xff7a4d : mixHex(mixHex(Pf ? Pf.color : 0xffffff, col, 0.5), 0xffffff, 0.35);
        world.wires.add(archPts(a, b, rise, 28), { r: conflict ? 0.13 : 0.12, color: c, flow: 0, dash: conflict ? 1 : 2, owner: 0, kind: 'relation' });
        const mid = archPts(a, b, rise, 2)[1];
        // 一条线有几个终点时只在第一段挂标签，其余几段只能点选（免得同一句话挂好几遍）
        const rec = owner.building(`link:${L.id}${sub}`, shortText(L.label || (conflict ? '争用' : '关系'), 16), mid.x, mid.z, {
          hit: [3, 3, 3], hitY: mid.y - 1.5, labelY: mid.y + 1.2, levels: k === 0 ? L2 : 0, prio: conflict ? 15 : 12, labelCls: 'tw-link', tag: 'relations',
        });
        kit.setLabel(rec, conflict ? '争用' : '关系', conflict ? 'tw-wait' : '', L.label || '');
        out.push(rec);
        k++;
        continue;
      }
      // 管道：拱起来的粗管子 + 两头的项目色箍
      const a = from.clone().setY(Math.max(4, from.y)), b = to.clone().setY(Math.max(4, to.y));
      const d = a.distanceTo(b);
      const pts = archPts(a, b, 4 + d * 0.06, Math.max(18, Math.round(d / 2.5)));
      pipe(kit, batch, pts, 0.27, 0x8fb3c8, col);
      const mid = pts[Math.floor(pts.length / 2)];
      const rec = owner.building(`link:${L.id}${sub}`, shortText(L.label || '管道', 18), mid.x, mid.z, { hit: [3, 3, 3], hitY: mid.y - 1.5, labelY: mid.y + 1.4, levels: L12, prio: 13, labelCls: 'tw-link', tag: 'pipes' });
      kit.setLabel(rec, '管道', '', L.label || '');
      out.push(rec);
    }
  }
  return out;
}

/** 蓝图传送带：同一块地台里，从一条主线的排尾伸到另一条（例如主线 A → 合并论文的空地）。只是计划，画成蓝图 */
function conveyor(world, owner, batch, L) {
  const kit = world.kit;
  const [pk, lineA] = str(L.from).split(':');
  const plate = world.plates.get(pk);
  if (!plate || !plate.anchors || !plate.anchors.rowZ) return;
  const za = plate.anchors.rowZ.get(lineA);
  for (const t of L.to) {
    const [pk2, lineB] = str(t).split(':');
    if (pk2 !== pk) continue;
    const zb = plate.anchors.rowZ.get(lineB);
    if (za == null || zb == null) continue;
    const x = plate.anchors.beltX;
    const b = new VBld(kit, batch, 0, 0);
    b.tf = (hex, layer) => [0x8cc4ff, 'blue+wire'];
    const z0 = Math.min(za, zb), z1 = Math.max(za, zb);
    b.box(0x8cc4ff, 0.7, 0.35, z1 - z0 + 0.7, x, 0.05, (z0 + z1) / 2);
    for (let z = z0 + 0.4; z < z1; z += 1.3) b.box(0x8cc4ff, 0.9, 0.12, 0.12, x, 0.42, z);
    b.box(0x8cc4ff, 1.6, 0.35, 0.7, x - 0.8, 0.05, za);
    b.box(0x8cc4ff, 1.6, 0.35, 0.7, x - 0.8, 0.05, zb);
    const rec = owner.building(`link:${L.id}`, shortText(L.label || '传送带', 18), x, (z0 + z1) / 2, { hit: [1.4, 1, z1 - z0 + 1], labelY: 1.6, levels: L2, prio: 14, labelCls: 'tw-link', tag: 'pipes' });
    kit.setLabel(rec, '计划（蓝图）', '', L.label || '');
  }
}
function pipe(kit, batch, pts, r, col, endCol) {
  const b = new VBld(kit, batch, 0, 0);
  b.tf = (hex, layer) => [hex, layer + '@pipes'];
  for (let i = 0; i < pts.length - 1; i++) {
    const p = pts[i], q = pts[i + 1];
    b.rod(col, [p.x, p.y, p.z], [q.x, q.y, q.z], r * 2);
    if (i % 4 === 0) b.rod(0x6f8fa3, [p.x, p.y, p.z], [p.x + (q.x - p.x) * 0.08, p.y + (q.y - p.y) * 0.08, p.z + (q.z - p.z) * 0.08], r * 2.6);
  }
  const s = pts[0], e = pts[pts.length - 1];
  for (const p of [s, e]) {
    b.box(C.metalDark, 0.5, p.y, 0.5, p.x, 0, p.z);
    b.box(endCol, 1.1, 0.6, 1.1, p.x, p.y - 0.3, p.z);
  }
}

/** 桥：把地台、电厂、大道接到老城上（静态） */
export function bridge(kit, batch, a, b, w = 2.2) {
  // a、b：{x, z}，桥面 y = 0
  const dx = b.x - a.x, dz = b.z - a.z, len = Math.hypot(dx, dz);
  const yaw = Math.atan2(dx, dz);
  const bb = new VBld(kit, batch, (a.x + b.x) / 2, (a.z + b.z) / 2, yaw);
  bb.box(C.wood, w, 0.24, len, 0, -0.2, 0);
  bb.box(C.woodDark, 0.12, 0.12, len, -w / 2, 0.5, 0);
  bb.box(C.woodDark, 0.12, 0.12, len, w / 2, 0.5, 0);
  for (let s = -len / 2 + 0.8; s < len / 2; s += 2.2) {
    bb.box(C.woodDark, 0.1, 0.55, 0.1, -w / 2, 0, s);
    bb.box(C.woodDark, 0.1, 0.55, 0.1, w / 2, 0, s);
  }
  // 下面一道拱
  const n = Math.max(6, Math.round(len / 2));
  for (let k = 0; k < n; k++) {
    const t0 = k / n, t1 = (k + 1) / n;
    const y0 = -0.4 - 2.6 * Math.sin(Math.PI * t0), y1 = -0.4 - 2.6 * Math.sin(Math.PI * t1);
    const z0 = -len / 2 + t0 * len, z1 = -len / 2 + t1 * len;
    bb.rod(C.metalDark, [0, y0, z0], [0, y1, z1], 0.22);
    if (k % 2 === 0) bb.rod(C.metalDark, [0, y0, z0], [0, -0.3, z0], 0.1);
  }
}
