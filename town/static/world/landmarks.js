/**
 * 街区里的地标和道具：倒计时地标（按街区方位选外形）、印刷机（论文）、广告牌（artifact / 本地看板）、
 * 碑林（负结果）、中台分站，以及比赛类项目的竞技场、提交亭、训练场。
 * 外形是美术（按地台位置选），数字全部来自 state.portfolio；没有数据就不画那件道具，绝不编数字。
 */
import * as THREE from 'three';
import { C, VBld, plaqueAt, clamp, shortText, str, num, arr, obj, daysText, certMark, certText, fmtMD, fmtMDHM, makeRng, TAU, mixHex } from './common.js';

const L1 = 2, L12 = 6, L2 = 4, L012 = 7;
const FACE = -0.6;

/* ================================================================
 * 倒计时地标
 * ================================================================ */
export function buildLandmark(world, owner, batch, P, x, z) {
  const kit = world.kit, atlas = world.atlas;
  const b = new VBld(kit, batch, x, z);
  const nd = P.next;
  const led1 = nd ? `${shortText(nd.label, 10)} ${daysText(nd.days)}${certMark(nd.cert)}` : '没有登记截止';
  const second = P.secondDeadline;
  const led2 = nd && nd.cert === 'estimated' ? '估计日期 · 官方未公布' : nd && nd.cert === 'conflict' ? '两份档案说法不一' : nd && nd.cert === 'official' ? '官方日期' : '';
  const led2b = second ? `${shortText(second.label, 8)}还剩 ${second.days} 天` : led2;
  let top = new THREE.Vector3(x, 8, z);
  let hit = [12, 9, 10], labelY = 11;
  const style = nd && nd.days != null && nd.days <= 14 ? 'ledr' : 'led';
  if (P.plate === 'nw') {
    // 三座台阶式的仓：玻璃厅（精确窗口）、挂标签的窄高货架（事实路）、按年龄变细的筒仓（梗概递减）+ 积木塔（一块 = 还剩一周）
    b.box(C.stone, 4.6, 0.4, 5.2, -3.4, 0, 0.6);
    b.box(C.stone, 3.6, 0.9, 5.6, 0.6, 0, 0.2);
    b.box(C.stone2, 3.4, 1.4, 6.4, 4.4, 0, -0.2);
    b.box([C.glassC, 'glass'], 3.4, 2.6, 3.0, -3.4, 0.4, 1.2);
    for (const [px, pz] of [[-5.1, -0.3], [-1.7, -0.3], [-5.1, 2.7], [-1.7, 2.7]]) b.box(C.iron, 0.14, 2.7, 0.14, px, 0.4, pz);
    b.box(C.white, 3.7, 0.2, 3.3, -3.4, 3.0, 1.2);
    b.box([C.winCool, 'glow'], 3.2, 0.12, 2.8, -3.4, 0.45, 1.2);
    // 事实路：窄高货架 + 小标签
    for (const px of [-0.2, 1.4]) b.box(C.iron, 0.14, 6.2, 0.14, px, 0.9, 0.2);
    for (let k = 0; k < 7; k++) {
      b.box(C.metalDark, 1.75, 0.08, 1.0, 0.6, 1.5 + k * 0.82, 0.2);
      for (let q = 0; q < 3; q++) {
        b.box([0xe7b64c, 0x5aa6c8, 0xe9785b][(k + q) % 3], 0.38, 0.42, 0.55, 0.05 + q * 0.55, 1.58 + k * 0.82, 0.25);
        b.box(C.paper, 0.18, 0.12, 0.02, 0.05 + q * 0.55, 1.75 + k * 0.82, 0.54);
      }
    }
    // 梗概递减：越旧越细的筒仓
    [[1.05, 5.2], [0.82, 4.5], [0.62, 3.8], [0.44, 3.1]].forEach(([r, h], k) => {
      const pz = -2.6 + k * 1.95;
      b.cyl(C.white, r, h, 4.4, 1.4, pz, 12);
      b.cone(C.roofTeal, r * 1.1, r * 0.9, 4.4, 1.4 + h, pz, 12);
      b.cyl(C.metalDark, r + 0.04, 0.12, 4.4, 1.4 + h * 0.55, pz, 12);
    });
    // 积木塔
    const n = nd && nd.days != null ? clamp(Math.ceil(Math.max(0, nd.days) / 7), 0, 16) : 0;
    const bc = [0xe9785b, 0xe7b64c, 0x5aa6c8, 0x8cc56a];
    b.box(C.stone2, 1.6, 0.3, 1.6, -4.2, 0, -3.4);
    for (let k = 0; k < n; k++) b.box(bc[k % 4], 1.0, 0.86, 1.0, -4.2 + (k % 2 ? 0.07 : -0.07), 0.3 + k * 0.88, -3.4, k * 0.12);
    top = b.world(-4.2, 0.3 + n * 0.88 + 0.2, -3.4);
    plaqueAt(b, atlas, 'led', `${led1}\n${led2 || ''}`.trim(), style, -4.2, 0.12, -2.4, 1.05, FACE, 5.2);
    hit = [13, 9, 11];
    labelY = Math.max(9, 0.3 + n * 0.88 + 1.2);
  } else if (P.plate === 'ne') {
    // 经纬仪塔（几何）+ 16 格抽屉的档案馆（远期 register）+ 测距塔
    for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) b.rod(C.metalDark, [3.6 + px * 1.3, 0, -1 + pz * 1.3], [3.6 + px * 0.35, 8.2, -1 + pz * 0.35], 0.16);
    for (let k = 1; k < 5; k++) {
      const y = k * 1.6, w = 2.6 - k * 0.38;
      b.box(C.metalDark, w, 0.1, 0.1, 3.6, y, -1 + w / 2);
      b.box(C.metalDark, w, 0.1, 0.1, 3.6, y, -1 - w / 2);
      b.box(C.metalDark, 0.1, 0.1, w, 3.6 + w / 2, y, -1);
      b.box(C.metalDark, 0.1, 0.1, w, 3.6 - w / 2, y, -1);
    }
    b.box(C.metal, 1.1, 0.2, 1.1, 3.6, 8.2, -1);
    for (const a of [0, 2.1, 4.2]) b.rod(C.woodDark, [3.6, 8.4, -1], [3.6 + Math.sin(a) * 0.5, 9.2, -1 + Math.cos(a) * 0.5], 0.06);
    b.box(C.mustard, 0.55, 0.45, 0.4, 3.6, 9.2, -1);
    b.put(kit.G.cylC(8), C.iron, 3.6, 9.55, -0.7, 0.1, 0.8, 0.1, -1.2, 0, 0);
    top = b.world(3.6, 10.0, -1);
    b.box(C.lavender ?? 0xe9e1fb, 4.4, 3.1, 2.6, -2.4, 0, 1.2);
    b.box(C.roofPurple, 4.7, 0.25, 2.9, -2.4, 3.1, 1.2);
    for (let r = 0; r < 4; r++) for (let q = 0; q < 4; q++) {
      b.box(C.cream, 0.82, 0.55, 0.12, -3.75 + q * 0.9, 0.35 + r * 0.66, 2.56);
      b.box(C.iron, 0.24, 0.06, 0.06, -3.75 + q * 0.9, 0.58 + r * 0.66, 2.64);
    }
    b.box(C.metalDark, 0.4, 6.0, 0.4, -5.2, 0, -3.4);
    b.hemi(C.white, 0.7, -5.2, 6.0, -3.0, 0.4);
    plaqueAt(b, atlas, 'led', `${led1}\n${led2b || ''}`.trim(), style, -4.6, 2.2, -2.9, 1.0, FACE, 5.6);
    labelY = 10.8;
  } else if (P.plate === 'sw') {
    // 就绪位环岛（环上四个站）+ VLM 控制塔 + 计叫醒次数的钟楼 + 信号塔
    const rr = 3.0;
    for (let k = 0; k < 20; k++) {
      const a = (k / 20) * TAU;
      b.boxC(C.asphalt, 1.05, 0.08, 0.9, -1.4 + Math.sin(a) * rr, 0.05, 0.6 + Math.cos(a) * rr, 0, a, 0);
    }
    b.cyl(C.grass ?? 0x9dc66b, rr - 0.55, 0.12, -1.4, 0, 0.6, 16);
    b.cyl(C.white, 0.5, 0.25, -1.4, 0.12, 0.6, 12);
    b.box(C.coral, 0.12, 1.4, 0.12, -1.4, 0.3, 0.6);
    for (let k = 0; k < 4; k++) {
      const a = (k / 4) * TAU + 0.4;
      b.box(C.cream, 0.9, 0.85, 0.9, -1.4 + Math.sin(a) * (rr + 0.95), 0, 0.6 + Math.cos(a) * (rr + 0.95));
      b.box(C.roofOrange, 1.05, 0.15, 1.05, -1.4 + Math.sin(a) * (rr + 0.95), 0.85, 0.6 + Math.cos(a) * (rr + 0.95));
      plaqueAt(b, atlas, 'sign', String(k + 1), 'dark', -1.4 + Math.sin(a) * (rr + 0.95), 1.0, 0.6 + Math.cos(a) * (rr + 0.95) + 0.5, 0.42, FACE);
    }
    b.cyl(C.white, 0.62, 7.0, 4.6, 0, -2.6, 10);
    b.fr([C.glassC, 'glass'], 1.45, 1.05, 1.2, 4.6, 7.0, -2.6, 8);
    b.box([C.winCool, 'glow'], 1.6, 0.1, 1.6, 4.6, 7.05, -2.6);
    b.cyl(C.roofSlate, 1.55, 0.22, 4.6, 8.2, -2.6, 8);
    b.cyl(C.iron, 0.05, 1.2, 4.6, 8.4, -2.6, 5);
    top = b.world(4.6, 9.7, -2.6);
    b.box(C.brick, 1.3, 4.6, 1.3, 4.9, 0, 2.6);
    b.pyr(C.roofBrown, 1.7, 1.2, 1.7, 4.9, 4.6, 2.6);
    b.put(kit.G.cylC(16), C.white, 4.9, 3.8, 3.27, 0.5, 0.06, 0.5, Math.PI / 2, 0, 0);
    for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) b.rod(C.red, [-5.4 + px * 0.6, 0, -3.6 + pz * 0.6], [-5.4 + px * 0.12, 6.2, -3.6 + pz * 0.12], 0.1);
    plaqueAt(b, atlas, 'led', `${led1}\n${led2b || ''}`.trim(), style, -4.6, 1.2, -2.6, 1.0, FACE, 5.6);
    labelY = 10.5;
  } else if (P.kind === 'mixed' || P.kind === 'competition' || P.plate === 'se') {
    // 椭圆竞技场（arena），LED 写初赛倒计时
    const rx = 5.4, rz = 4.0;
    b.cyl(C.concrete, 1, 0.12, -0.6, 0, 0.8, 24);
    const N = 18;
    for (let k = 0; k < N; k++) {
      const a = (k / N) * TAU;
      const px = -0.6 + Math.sin(a) * rx, pz = 0.8 + Math.cos(a) * rz;
      const len = (TAU * (rx + rz) / 2) / N + 0.2;
      const yaw = Math.atan2(Math.cos(a) * rx, -Math.sin(a) * rz);
      b.boxC(k % 2 ? C.cream2 : C.cream, len, 1.2, 1.1, px, 0.6, pz, 0, yaw, 0);
      b.boxC(k % 3 ? 0xd9468f : C.white, len, 0.6, 0.7, px + Math.sin(a) * 0.55, 1.5, pz + Math.cos(a) * 0.55, 0, yaw, 0);
    }
    b.put(kit.G.cyl(24), C.grass ?? 0x9dc66b, -0.6, 0.02, 0.8, rx - 0.6, 0.06, rz - 0.6);
    b.box(C.navy, 2.4, 0.4, 2.4, -0.6, 0.08, 0.8);
    b.box(C.white, 2.2, 0.06, 2.2, -0.6, 0.48, 0.8);
    for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) b.box(C.red, 0.12, 0.8, 0.12, -0.6 + px * 1.1, 0.48, 0.8 + pz * 1.1);
    // 四根灯杆
    for (const [px, pz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) {
      b.box(C.metalDark, 0.22, 6.2, 0.22, -0.6 + px * (rx + 0.6), 0, 0.8 + pz * (rz + 0.5));
      b.box(C.metal, 0.9, 0.5, 0.3, -0.6 + px * (rx + 0.6), 6.2, 0.8 + pz * (rz + 0.5));
    }
    // LED 大屏（倒计时）
    b.box(C.iron, 0.3, 4.6, 0.3, 1.2, 0, -4.4);
    b.box(C.iron, 0.3, 4.6, 0.3, 5.6, 0, -4.4);
    b.box(C.black, 5.0, 2.1, 0.35, 3.4, 4.1, -4.4);
    const comp = P.competitions[0];
    const ledTxt = nd ? `${shortText(nd.label, 8)} ${fmtMD(nd.day ?? nd.at)} · ${daysText(nd.days)}${certMark(nd.cert)}${comp && comp.rankNote ? '\n' + shortText(comp.rankNote, 14) : ''}` : '没有登记截止';
    plaqueAt(b, atlas, 'led', ledTxt, style, 3.4, 4.25, -4.2, 1.7, 0, 4.8);
    top = b.world(5.0, 6.8, 4.8);
    const ar = owner.building('arena', '竞技场', x - 0.6, z + 0.8, { hit: [11.5, 2.4, 8.6], labelY: 3.2, levels: L12, prio: 40, color: P.colorCss });
    kit.setLabel(ar, comp ? shortText(comp.name || '比赛', 18) : '比赛', '', comp && comp.ranking ? shortText(comp.ranking, 30) : '');
    hit = [6, 7, 2];
    labelY = 7.2;
    const rec = owner.building(`p:${P.key}:landmark`, nd ? nd.label : '倒计时', x + 3.4, z - 4.4, { hit, labelY, levels: L12, prio: 62, color: P.colorCss, labelCls: 'tw-landmark' });
    kit.setLabel(rec, nd ? `${fmtMD(nd.day ?? nd.at)} · ${daysText(nd.days)}${certMark(nd.cert)}` : '没有登记截止', nd && nd.days != null && nd.days <= 14 ? 'tw-bad' : '', nd ? `${certText(nd.cert)}${nd.note ? ' · ' + nd.note : ''}` : '');
    return { top };
  } else {
    b.box(C.stone, 3.0, 0.4, 3.0, 0, 0, 0);
    b.box(C.cream, 2.0, 7.0, 2.0, 0, 0.4, 0);
    b.pyr(P.color, 2.6, 1.6, 2.6, 0, 7.4, 0);
    plaqueAt(b, atlas, 'led', led1, style, 0, 2.5, 1.05, 1.0, 0, 5);
    top = b.world(0, 9.2, 0);
  }
  const rec = owner.building(`p:${P.key}:landmark`, nd ? `${P.short} · ${nd.label}` : `${P.short} · 倒计时`, x, z, { hit, labelY, levels: L12, prio: 62, color: P.colorCss, labelCls: 'tw-landmark' });
  kit.setLabel(rec, nd ? `${fmtMD(nd.day ?? nd.at)} · ${daysText(nd.days)}${certMark(nd.cert)}` : '没有登记截止', nd && nd.days != null && nd.days <= 14 ? 'tw-bad' : '',
    [nd ? certText(nd.cert) : '', second ? `${second.label} ${fmtMD(second.day ?? second.at)} · ${daysText(second.days)}` : ''].filter(Boolean).join(' · '));
  return { top };
}

/* ================================================================
 * 印刷机：纸堆对限高杆、空白页（\pending）、书脊（引用，红缎带 = VERIFY）
 * ================================================================ */
export function buildPress(world, owner, batch, P, pp, x, z) {
  const kit = world.kit, atlas = world.atlas;
  const b = new VBld(kit, batch, x, z);
  b.box(C.concrete, 7.4, 0.1, 8.6, 0, 0, 0);
  // 机器
  b.box(C.metalDark, 2.6, 1.3, 1.8, -1.9, 0.1, -2.0);
  b.cylX(C.iron, 0.28, 2.7, -1.9, 1.65, -2.55, 10);
  b.cylX(C.metal, 0.24, 2.7, -1.9, 1.65, -1.85, 10);
  b.box(C.mustard, 2.7, 0.1, 1.9, -1.9, 1.38, -2.0);
  b.box(C.metal, 1.2, 0.08, 1.0, -0.2, 0.9, -1.9);
  b.box(C.red, 0.16, 0.16, 0.16, -3.1, 1.55, -1.1);
  const unit = 0.15;
  const pm = num(pp.pagesMain), lim = num(pp.limit), tot = num(pp.pagesTotal);
  // 正文纸堆
  if (pm != null) {
    const n = clamp(Math.round(pm), 0, 30);
    for (let k = 0; k < n; k++) b.box(k % 2 ? C.paper : C.cream, 1.25, unit * 0.92, 0.95, 1.4, 0.1 + k * unit, -2.0, (k % 3 - 1) * 0.03);
    if (lim != null) {
      const y = 0.1 + lim * unit;
      b.box(C.metalDark, 0.1, y + 0.4, 0.1, 0.55, 0.1, -2.6);
      b.box(C.metalDark, 0.1, y + 0.4, 0.1, 2.25, 0.1, -2.6);
      for (let k = 0; k < 4; k++) b.box(k % 2 ? C.white : C.red, 0.44, 0.12, 0.08, 0.77 + k * 0.42, y, -2.6);
    }
  }
  // 空白页（待填）
  const pend = num(pp.pending);
  if (pend != null && pend > 0) {
    const n = clamp(Math.round(pend), 0, 48);
    const r = makeRng(n * 31 + 7);
    for (let k = 0; k < n; k++) b.boxC(C.white, 0.85, 0.035, 0.62, -2.4 + (r() - 0.5) * 0.12, 0.12 + k * 0.04, 1.3 + (r() - 0.5) * 0.12, 0, (r() - 0.5) * 0.4, 0);
    plaqueAt(b, atlas, 'sign', `待填 ${Math.round(pend)}`, 'warn', -2.4, 0.15 + n * 0.04 + 0.1, 1.45, 0.42, FACE);
  }
  // 书架：每本书一条引用，VERIFY 系红缎带
  const bt = num(pp.bibTotal), bv = num(pp.bibVerify) || 0;
  if (bt != null && bt > 0) {
    const n = clamp(Math.round(bt), 0, 72);
    const perRow = 18;
    const rows = Math.ceil(n / perRow);
    b.box(C.woodDark, 3.0, 0.42 * rows + 0.15, 0.5, 1.6, 0.1, 1.9);
    const bc = [0x3b6fb5, 0x4f9a5a, 0x8e6bd9, 0xc8664a, 0x5aa6c8, 0xe7b64c];
    for (let k = 0; k < n; k++) {
      const rr = Math.floor(k / perRow), q = k % perRow;
      const bx = 0.25 + q * 0.155, by = 0.2 + rr * 0.42;
      b.box(bc[k % 6], 0.12, 0.34, 0.34, bx, by, 2.0);
      if (k < bv) b.box(C.red, 0.13, 0.08, 0.36, bx, by + 0.2, 2.0);
    }
    plaqueAt(b, atlas, 'sign', `引用 ${n} · 待核 ${bv}`, bv ? 'warn' : 'plaque', 1.6, 0.25 + rows * 0.42, 2.25, 0.42, FACE);
  }
  if (pp.dormant) {
    b.box(C.tarp, 3.0, 1.75, 2.2, -1.9, 0.1, -2.0);
    b.roof(0x6e7f95, 3.0, 0.5, 2.2, -1.9, 1.85, -2.0, Math.PI / 2);
    plaqueAt(b, atlas, 'sign', `休眠${pp.dormantUntil ? ' · 等 ' + pp.dormantUntil : ''}`, 'blue', -1.9, 2.5, -0.85, 0.5, FACE);
  }
  if (pp.newer) plaqueAt(b, atlas, 'sign', '源文件比构建新', 'warn', -1.9, 0.15, -0.9, 0.36, FACE);
  const sub = pm != null ? `正文 ${pm}${lim != null ? '/' + lim : ''} 页${tot != null ? ' · 共 ' + tot + ' 页' : ''}` : pp.dormant ? '休眠中' : '还没有构建产物';
  const sub2 = [pend != null ? `待填 ${pend}` : '', bt != null ? `待核引用 ${bv}/${bt}` : ''].filter(Boolean).join(' · ');
  const rec = owner.building(`p:${P.key}:press:${pp.id}`, `印刷机 · ${shortText(pp.title || pp.venue || pp.id, 14)}`, x, z, {
    hit: [7.4, 3.2, 8.6], labelY: 4.2, levels: L12, prio: 48, color: P.colorCss,
  });
  const over = pm != null && lim != null && pm > lim;
  kit.setLabel(rec, sub + (sub2 ? '\n' + sub2 : ''), over ? 'tw-wait' : '', [pp.builtAt ? '构建于 ' + fmtMDHM(pp.builtAt) : '', pp.newer ? '源文件比构建新' : '', pp.source ? '来源：' + pp.source : ''].filter(Boolean).join(' · '));
  owner.info.papers.push({ id: pp.id, over, sub, sub2 });
}

/* ================================================================
 * 广告牌：artifact 或本地看板。停更、过期的褪色
 * ================================================================ */
export function buildBoard(world, owner, batch, P, a, i, x, z) {
  const kit = world.kit, atlas = world.atlas;
  const b = new VBld(kit, batch, x, z, -0.25);
  const faded = a.state === 'retired' || a.stale;
  b.box(C.iron, 0.16, 2.2, 0.16, -1.5, 0, 0);
  b.box(C.iron, 0.16, 2.2, 0.16, 1.5, 0, 0);
  b.box(faded ? 0x9a9ea6 : C.white2, 3.5, 1.8, 0.18, 0, 1.6, -0.05);
  const head = shortText(a.title, 12);
  const tail = a.state === 'retired' ? '已停更，以本地页为准' : [a.version ? a.version : '', a.updated ? fmtMDHM(a.updated) : ''].filter(Boolean).join(' · ') + (a.stale ? ' · 过期' : '');
  plaqueAt(b, atlas, 'sign', `${head}\n${tail || ' '}`, faded ? 'muted' : 'p' + P.colorCss, 0, 1.68, 0.06, 1.6, 0, 3.3);
  const rec = owner.building(`p:${P.key}:board:${i}`, shortText(a.title, 16), x, z, { hit: [3.6, 3.6, 1.4], labelY: 4.0, levels: L2, prio: 22, color: P.colorCss });
  kit.setLabel(rec, tail || '', faded ? 'tw-off' : '', a.local ? '本地：' + shortText(a.local, 40) : '');
}

/* ================================================================
 * 碑林：每条负结果一块碑（颜色仍按证据四色）
 * ================================================================ */
export function buildStones(world, owner, batch, P, x, z) {
  const kit = world.kit, atlas = world.atlas;
  const negs = P.negatives;
  const b = new VBld(kit, batch, x, z);
  b.tf = (hex, layer) => [hex, layer + '@stones'];
  b.box(C.paving2, 18.6, 0.06, 6.2, 0, 0, 0);
  // 碑的颜色照证据四色：E-A 金、E-R 银、E-X 粉笔白；E-U 和登记里没标级别的画成灰色虚线（不替它定级，不拔高）
  const rated = (cls) => cls === 'E-A' || cls === 'E-R' || cls === 'E-X' || cls === 'E-U';
  const colOf = (cls) => (cls === 'E-A' ? C.gold : cls === 'E-R' ? C.silver : cls === 'E-X' ? 0xe9e5dc : 0xa7adb6);
  const n = Math.min(10, negs.length);
  for (let k = 0; k < n; k++) {
    const ng = negs[k];
    const col = k % 5, row = Math.floor(k / 5);
    const px = -7.6 + col * 3.8, pz = -1.3 + row * 2.7;
    const c = colOf(ng.cls);
    b.box(C.stone2, 1.3, 0.25, 0.6, px, 0, pz);
    b.box(c, 1.05, 1.45, 0.24, px, 0.25, pz);
    b.roof(c, 1.15, 0.3, 0.26, px, 1.7, pz);
    if (ng.cls === 'E-U' || !rated(ng.cls)) for (let q = 0; q < 4; q++) b.box(C.iron, 0.05, 0.2, 0.26, px - 0.52 + q * 0.35, 0.4, pz + 0.01);
    plaqueAt(b, atlas, 'sign@stones', shortText(ng.text, 9), 'stone', px, 0.55, pz + 0.13, 0.36, 0, 1.0);
    owner.pick('negative', `p:${P.key}:stone:${k}`, ng.text, x + px, 0, z + pz, 1.3, 1.8, 0.7, { noHit: true });
  }
  for (let k = n; k < negs.length; k++) owner.pick('negative', `p:${P.key}:stone:${k}`, negs[k].text, x + 8, 0, z, 1, 1, 1, { noHit: true });
  if (!negs.length) plaqueAt(b, atlas, 'sign@stones', '还没有登记负结果', 'chalk', 0, 0.1, 0.5, 0.45, FACE);
  const rec = owner.building(`p:${P.key}:stones`, '碑林', x, z, { hit: [18.6, 2.2, 6.2], labelY: 2.6, labelX: -6, levels: L12, prio: 30, color: P.colorCss, tag: 'stones' });
  const byCls = ['E-A', 'E-R', 'E-X', 'E-U'].map((k) => [k, negs.filter((x) => x.cls === k).length]).filter(([, n]) => n).map(([k, n]) => `${k} ${n}`);
  const unrated = negs.filter((x) => !rated(x.cls)).length;
  if (unrated) byCls.push(`未标级别 ${unrated}`);
  kit.setLabel(rec, negs.length ? `负结果 ${negs.length} 条` : '没有负结果', 'tw-off', [byCls.length ? byCls.join(' · ') : '', ...negs.slice(0, 3).map((x) => '· ' + shortText(x.text, 22))].filter(Boolean).join('\n'));
}

/* ================================================================
 * 中台分站：这个项目的规则工厂建在这里（现在多半是空的）
 * ================================================================ */
export function buildHubStation(world, owner, batch, P, x, z) {
  const kit = world.kit, atlas = world.atlas;
  const b = new VBld(kit, batch, x, z);
  b.cyl(C.paving, 3.6, 0.08, 0, 0, 0, 20);
  b.cyl(C.stone, 2.0, 0.4, 0, 0.08, 0, 14);
  b.cyl(C.cream, 1.75, 1.35, 0, 0.48, 0, 14);
  b.cyl(C.roofTeal, 2.0, 0.26, 0, 1.83, 0, 14);
  b.cyl(C.teal, 1.6, 0.2, 0, 2.09, 0, 14);
  b.box([C.winCool, 'glow'], 1.8, 0.35, 0.05, 0, 0.95, 1.73);
  const n = Math.min(4, P.hubRules);
  for (let k = 0; k < 4; k++) {
    const a = 2.2 + k * 0.62;
    const px = Math.sin(a) * 2.9, pz = Math.cos(a) * 2.9;
    if (k < n) {
      b.box(C.cream2, 1.0, 0.9, 1.0, px, 0.08, pz);
      b.roof(C.roofOrange, 1.1, 0.4, 1.1, px, 0.98, pz);
    } else {
      for (const [w, d, ox, oz] of [[1.0, 0.08, 0, -0.5], [1.0, 0.08, 0, 0.5], [0.08, 1.0, -0.5, 0], [0.08, 1.0, 0.5, 0]]) b.box(C.curb, w, 0.06, d, px + ox, 0.08, pz + oz);
    }
  }
  plaqueAt(b, atlas, 'sign', `中台分站 · 规则 ${P.hubRules} 条`, 'dark', 0, 2.4, 0.4, 0.46, FACE, 4.5);
  owner.lamp(x, 2.6, z, 0.2, P.hubRules ? 0x5dff8a : 0x59606b, P.hubRules ? 'on' : 'off');
  const rec = owner.building(`p:${P.key}:hubstation`, '中台分站', x, z, { hit: [5, 3, 5], labelY: 3.4, levels: L2, prio: 25, color: P.colorCss });
  kit.setLabel(rec, `接管 ${P.takeover.hub}/${P.takeover.lines} 条`, P.takeover.hub ? 'tw-ok' : 'tw-off', P.hubRules ? `规则 ${P.hubRules} 条` : '这个项目还没有中台规则（只读显示）');
}

/* ================================================================
 * 附加道具：比赛项目的提交亭与附加设施；登记里带 props 时画出来
 * ================================================================ */
export function buildProps(world, owner, batch, P, x, z, occWorld) {
  const kit = world.kit, atlas = world.atlas;
  if (P.kind === 'mixed' || P.kind === 'competition' || (P.competitions && P.competitions.length)) {
    // 操作员学校（屋顶是大键 + 摇杆；键的高度只在登记给了使用比例时才不一样）
    const s = new VBld(kit, batch, x - 2.6, z + 0.2);
    s.box(C.cream, 5.2, 2.0, 3.4, 0, 0, 0);
    s.box(C.roofSlate, 5.5, 0.2, 3.7, 0, 2.0, 0);
    for (let k = 0; k < 4; k++) s.box([C.win, 'glow'], 0.7, 0.6, 0.04, -1.9 + k * 1.25, 0.8, 1.72);
    const keys = arr(obj(P.propsByKind.keys).items);
    for (let k = 0; k < 10; k++) {
      const v = keys[k] ? clamp(num(keys[k].value, 0), 0, 1) : null;
      const h = v != null ? 0.2 + v * 1.4 : 0.35;
      s.box(k % 2 ? 0xd9468f : C.white, 0.7, h, 0.7, -2.1 + (k % 5) * 1.0, 2.2, -0.7 + Math.floor(k / 5) * 1.2);
    }
    s.cyl(C.iron, 0.12, 0.9, 2.2, 2.2, 0.9, 6);
    s.ball(C.red, 0.28, 2.2, 3.2, 0.9);
    const sch = owner.building('school', '操作员学校', x - 2.6, z + 0.2, { hit: [5.4, 3.6, 3.6], labelY: 4.0, levels: L12, prio: 32, color: P.colorCss });
    const lineB = P.lines.find((l) => /操作员|operator/i.test(l.name) || /\.B$/.test(l.id));
    kit.setLabel(sch, lineB ? shortText(lineB.headline || lineB.name, 18) : 'AI 操作员', lineB && lineB.state === 'running' ? 'tw-ok' : '', keys.length ? '键高 = 最近一次评测的使用比例' : '');
    // 提交亭：票打孔；窗口灯按北京时间开关，同时显示本机时间
    const comp = P.competitions[0];
    const k = new VBld(kit, batch, x + 4.6, z + 0.6, -0.3);
    k.box(C.white, 2.2, 2.2, 1.6, 0, 0, 0);
    k.box(0xd9468f, 2.4, 0.3, 1.8, 0, 2.2, 0);
    k.box(C.metalDark, 1.3, 0.6, 0.05, 0, 1.0, 0.82);
    const total = comp ? clamp(num(comp.quota.total, 0), 0, 40) : 0, used = comp ? clamp(num(comp.quota.used, 0), 0, total) : 0;
    for (let q = 0; q < total; q++) {
      const px = -1.0 + (q % 10) * 0.22, py = 0.25 + Math.floor(q / 10) * 0.32;
      k.box(q < used ? C.metalDark : C.cream, 0.18, 0.26, 0.03, px, py, 0.82);
    }
    const open = comp ? windowOpen(comp.window, world.kit.clockNow()) : null;
    owner.lamp(x + 4.6 + 0.9, 2.9, z + 0.9, 0.2, open ? 0x3ccb6c : 0x59606b, open ? 'on' : 'off');
    const kr = owner.building('arena:kiosk', '提交亭', x + 4.6, z + 0.6, { hit: [2.6, 3.0, 2.2], labelY: 3.4, levels: L12, prio: 34, color: P.colorCss });
    const winTxt = comp && comp.window ? `窗口 北京 ${comp.window.from}–${comp.window.to}` : '';
    const local = new Date(world.kit.clockNow());
    const p2 = (n) => String(n).padStart(2, '0');
    kit.setLabel(kr, comp ? `已交 ${used}/${total} 次${open != null ? (open ? ' · 窗口开着' : ' · 窗口关着') : ''}` : '没有登记比赛', open ? 'tw-ok' : '', [winTxt, `本机 ${p2(local.getHours())}:${p2(local.getMinutes())}`, comp && comp.uploader ? '上传：' + comp.uploader : ''].filter(Boolean).join(' · '));
    owner.info.kioskWindow = comp ? comp.window : null;
    return;
  }
  // 其他项目：登记里的道具（没有就空着，铺一点小花园）
  const props = P.props.slice(0, 3);
  props.forEach((pr, i) => buildProp(world, owner, batch, P, pr, x - 5 + i * 5, z));
}

function windowOpen(w, nowMs) {
  if (!w || !w.from || !w.to) return null;
  // 北京时间 = UTC+8（不随夏令时变）
  const d = new Date(nowMs);
  const mins = ((d.getUTCHours() + 8) % 24) * 60 + d.getUTCMinutes();
  const hm = (s) => { const m = /^(\d{1,2}):(\d{2})/.exec(str(s)); return m ? +m[1] * 60 + +m[2] : null; };
  const a = hm(w.from), b = hm(w.to);
  if (a == null || b == null) return null;
  return a <= b ? mins >= a && mins < b : mins >= a || mins < b;
}

/** 登记里的一件道具（kind：balance / bars / silo / seeds / bricks / meter） */
function buildProp(world, owner, batch, P, pr, x, z) {
  const kit = world.kit, atlas = world.atlas;
  const b = new VBld(kit, batch, x, z);
  b.box(C.paving, 4.4, 0.06, 4.4);
  const label = shortText(pr.label || '', 12);
  const kind = pr.kind;
  if (kind === 'balance') {
    // 天平：判据阈值杆 + 种子箱。暂判不画绿勾
    b.box(C.metalDark, 0.25, 2.2, 0.25, 0, 0, -0.6);
    b.box(C.metal, 3.4, 0.12, 0.12, 0, 2.2, -0.6, -0.08);
    b.box(C.metal, 1.3, 0.08, 0.9, -1.5, 1.6, -0.6);
    b.box(C.metal, 1.3, 0.08, 0.9, 1.5, 1.9, -0.6);
    arr(pr.items).slice(0, 4).forEach((it, k) => {
      b.box(it.note ? 0xf2c59c : C.cream2, 0.38, 0.38, 0.38, -1.95 + k * 0.45, 1.68, -0.6);
    });
    if (pr.threshold != null) b.box(C.red, 0.06, 1.2, 0.06, 1.95, 1.98, -0.6);
    plaqueAt(b, atlas, 'sign', `${label}${pr.provisional ? ' · 暂判' : ''}`, pr.provisional ? 'warn' : 'plaque', 0, 0.12, 1.3, 0.48, FACE, 4.2);
  } else if (kind === 'bars') {
    const items = arr(pr.items).slice(0, 4);
    const th = num(pr.threshold);
    items.forEach((it, k) => {
      const v = clamp(num(it.value, 0), 0, 1);
      b.box(C.metalDark, 0.42, 0.1, 0.42, -1.2 + k * 0.9, 0.05, -0.4);
      b.box(v >= (th ?? 2) ? C.gold : C.coral, 0.32, 0.05 + v * 3.2, 0.32, -1.2 + k * 0.9, 0.15, -0.4);
    });
    if (th != null) {
      b.box(C.iron, 0.06, th * 3.2 + 0.3, 0.06, -1.7, 0.05, -0.4);
      b.box(C.red, 3.6, 0.06, 0.06, -0.3, 0.15 + th * 3.2, -0.4);
    }
    plaqueAt(b, atlas, 'sign', label + (th != null ? ` · 门槛 ${th}` : ''), 'plaque', 0, 0.12, 1.3, 0.46, FACE, 4.2);
  } else if (kind === 'silo') {
    const f = clamp(num(pr.fill, 0), 0, 1);
    b.cyl([C.glassC, 'glass'], 1.2, 3.6, 0, 0.1, -0.4, 14);
    b.cyl(C.mustard, 1.12, Math.max(0.02, f * 3.5), 0, 0.12, -0.4, 14);
    b.cone(C.roofSlate, 1.3, 0.8, 0, 3.7, -0.4, 14);
    plaqueAt(b, atlas, 'sign', `${label} ${Math.round(f * 100)}%${pr.note ? '\n' + shortText(pr.note, 10) : ''}`, 'plaque', 0, 0.12, 1.3, 0.5, FACE, 4.2);
  } else if (kind === 'seeds') {
    const done = clamp(Math.round(num(pr.done, 0)), 0, 2000), total = clamp(Math.round(num(pr.total, done)), done, 2000);
    const cells = 64, perCell = Math.max(1, Math.ceil(total / cells));
    const nCells = Math.ceil(total / perCell), nDone = Math.floor(done / perCell);
    for (let k = 0; k < nCells; k++) {
      const px = -1.6 + (k % 8) * 0.45, pz = -1.8 + Math.floor(k / 8) * 0.42;
      if (k < nDone) b.box(C.done ?? 0x3ccb6c, 0.34, 0.34, 0.34, px, 0.08, pz);
      else b.put(kit.G.box(), [0x8cc4ff, 'blue+wire'], px, 0.08, pz, 0.34, 0.34, 0.34);
    }
    plaqueAt(b, atlas, 'sign', `${label} ${done}/${total}`, 'plaque', 0, 0.12, 1.75, 0.46, FACE, 4.2);
  } else if (kind === 'bricks') {
    const n = clamp(Math.round(num(pr.count, 0)), 0, 60), g = clamp(Math.round(num(pr.verified, 0)), 0, n);
    for (let k = 0; k < n; k++) {
      const px = -1.8 + (k % 8) * 0.48 + (Math.floor(k / 8) % 2) * 0.24, py = 0.08 + Math.floor(k / 8) * 0.26;
      b.box(k < g ? [C.gold, 'gold'] : C.chalk, 0.44, 0.24, 0.3, px, py, -0.4);
    }
    plaqueAt(b, atlas, 'sign', `${label} ${n} 块 · 过关卡 ${g}`, g ? 'plaque' : 'chalk', 0, 0.12, 1.3, 0.46, FACE, 4.2);
  } else if (kind === 'meter') {
    const v = num(pr.value), tg = num(pr.target);
    b.box(C.metalDark, 2.6, 2.0, 0.4, 0, 0.1, -0.4);
    b.put(kit.G.cylC(24), C.white, 0, 1.25, -0.15, 0.85, 0.06, 0.85, Math.PI / 2, 0, 0);
    const ang = (t) => -2.1 + clamp(t, 0, 1) * 4.2;
    const mx = Math.max(1e-6, num(pr.max, Math.max(v ?? 0, tg ?? 0) * 2 || 1));
    if (tg != null) b.boxC(C.done ?? 0x3ccb6c, 0.08, 0.5, 0.04, Math.sin(ang(tg / mx)) * 0.62, 1.25 + Math.cos(ang(tg / mx)) * 0.62, -0.1, 0, 0, -ang(tg / mx));
    if (v != null) b.boxC(C.red, 0.06, 0.75, 0.04, Math.sin(ang(v / mx)) * 0.36, 1.25 + Math.cos(ang(v / mx)) * 0.36, -0.08, 0, 0, -ang(v / mx));
    plaqueAt(b, atlas, 'sign', `${label} ${v ?? '—'}${pr.unit || ''}${tg != null ? ' · 目标 ' + tg + (pr.unit || '') : ''}`, 'plaque', 0, 0.12, 1.3, 0.46, FACE, 4.2);
  } else {
    plaqueAt(b, atlas, 'sign', label || '道具', 'plaque', 0, 0.12, 1.3, 0.46, FACE, 4.2);
  }
}
