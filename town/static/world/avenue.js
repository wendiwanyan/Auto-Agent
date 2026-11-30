/**
 * 截止大道（§2.4）：从当月 1 日铺 150 天，每周一根路桩、每月一座牌坊；"今天电车"每晚前进一格。
 *   官方日期是实心门楼；估计日期是虚线门楼加"?"；两份档案说法不一的两个日期都画，中间连虚线写"两说"。
 *   任意 14 天里有 ≥3 个截止的路段铺警示条，写"截止拥堵段"。同一天两个项目的门楼挂两条彩带。
 * 决策墙（你的办公室南边的平台，正对大道）：每件待拍板的事一面旗，颜色是所属项目，旗杆高度是已经等了几天。
 * 自动化清单：每个会自己动的东西画成一个钟，放在它实际所在的位置。
 */
import * as THREE from 'three';
import { C, VBld, plaqueAt, clamp, shortText, str, num, arr, makeRng, TAU, mixHex, daysText, certMark, certText, certSolid, dlShort, fmtMD, fmtMDHM, cssHex } from './common.js';
import { AVENUE, WALL, avenueStart, avenueX, DAY_MS } from './layout.js';
import { bridge } from './links.js';

const L0 = 1, L1 = 2, L2 = 4, L01 = 3, L12 = 6, L012 = 7;
const FACE = -0.6;

/* ================================================================
 * 截止大道
 * ================================================================ */
export function buildAvenue(world, owner, nowMs) {
  const kit = world.kit, atlas = world.atlas;
  const batch = owner.newBatch();
  const model = world.model;
  const start = avenueStart(nowMs);
  const X = (ms) => avenueX(ms, start);
  const zc = (AVENUE.z0 + AVENUE.z1) / 2, wd = AVENUE.z1 - AVENUE.z0;
  const len = AVENUE.x1 - AVENUE.x0, xc = (AVENUE.x0 + AVENUE.x1) / 2;
  const b = new VBld(kit, batch, 0, 0);
  // 路基（漂在天上的一条长路）+ 路面 + 路缘 + 护栏
  b.box(C.concrete, len + 4, 1.0, wd + 1.4, xc, -1.05, zc);
  b.box(C.soil2, len + 3.6, 0.9, wd + 1.0, xc, -1.95, zc);
  b.box(C.asphalt, len + 4, 0.08, wd, xc, -0.06, zc);
  b.box(C.curb, len + 4, 0.14, 0.3, xc, 0, AVENUE.z0 - 0.15);
  b.box(C.curb, len + 4, 0.14, 0.3, xc, 0, AVENUE.z1 + 0.15);
  for (let x = AVENUE.x0 - 1.6; x < AVENUE.x1 + 2; x += 2.4) b.box(C.line, 1.1, 0.02, 0.12, x, 0.02, zc);
  // 电车轨道
  b.box(C.metal, len + 4, 0.06, 0.08, xc, 0.03, zc - 1.6);
  b.box(C.metal, len + 4, 0.06, 0.08, xc, 0.03, zc - 0.9);
  // 两头的端墩
  for (const ex of [AVENUE.x0 - 2.4, AVENUE.x1 + 2.4]) {
    b.box(C.stone, 1.2, 1.4, wd + 1.4, ex, -0.4, zc);
    b.box(C.stone2, 1.4, 0.3, wd + 1.6, ex, 1.0, zc);
  }
  plaqueAt(b, atlas, 'sign', `${fmtMD(start)} 起`, 'plaque', AVENUE.x0 - 2.4, 1.3, AVENUE.z1 + 0.9, 0.62, FACE);
  plaqueAt(b, atlas, 'sign', `至 ${fmtMD(start + AVENUE.days * DAY_MS)}`, 'plaque', AVENUE.x1 + 2.4, 1.3, AVENUE.z1 + 0.9, 0.62, FACE);
  // 和老城、南边两块地台、决策平台连起来的桥
  bridge(kit, batch, { x: -32, z: 30 }, { x: -32, z: AVENUE.z0 - 0.5 }, 2.4);
  bridge(kit, batch, { x: 24, z: 30 }, { x: 24, z: AVENUE.z0 - 0.5 }, 2.4);

  // 每周一根路桩（周一），每月一座牌坊
  const d0 = new Date(start);
  for (let k = 0; k <= AVENUE.days; k++) {
    const d = new Date(d0.getFullYear(), d0.getMonth(), d0.getDate() + k);
    const ms = d.getTime();
    const x = X(ms);
    if (x > AVENUE.x1 + 0.1) break;
    if (d.getDate() === 1) {
      // 牌坊
      const pb = new VBld(kit, batch, x, zc);
      for (const zz of [-wd / 2 - 0.2, wd / 2 + 0.2]) {
        pb.box(C.stone2, 0.8, 0.4, 0.8, 0, 0, zz);
        pb.box(C.red, 0.5, 4.6, 0.5, 0, 0.4, zz);
      }
      pb.box(C.red, 0.5, 0.42, wd + 1.6, 0, 4.2, 0);
      pb.box(C.woodDark, 0.6, 0.3, wd + 2.4, 0, 4.85, 0);
      pb.roof(C.roofTeal, 1.4, 0.7, wd + 2.8, 0, 5.15, 0);
      const label = d.getMonth() === 0 ? `${d.getFullYear()} 年 1 月` : `${d.getMonth() + 1} 月`;
      plaqueAt(pb, atlas, 'sign', label, 'gold', 0, 4.15, 0.33, 0.62, -Math.PI / 2 + 0.6, 3.2);
    } else if (d.getDay() === 1) {
      const sb = new VBld(kit, batch, x, zc);
      for (const zz of [-wd / 2 - 0.05, wd / 2 + 0.05]) {
        sb.box(C.white, 0.26, 0.8, 0.26, 0, 0, zz);
        sb.box(C.red, 0.28, 0.16, 0.28, 0, 0.62, zz);
      }
      plaqueAt(sb, atlas, 'sign', fmtMD(ms), 'plaque', 0, 0.85, wd / 2 + 0.25, 0.32, FACE);
    }
  }

  // 截止拥堵段
  for (const cg of model.congestion) {
    const xa = clamp(X(cg.from), AVENUE.x0, AVENUE.x1), xb = clamp(X(cg.to + DAY_MS), AVENUE.x0, AVENUE.x1);
    if (xb - xa < 0.5) continue;
    const n = Math.max(2, Math.round((xb - xa) / 1.2));
    for (let k = 0; k < n; k++) b.box(k % 2 ? 0x2b2b2b : 0xffa21f, (xb - xa) / n, 0.03, 0.55, xa + ((k + 0.5) * (xb - xa)) / n, 0.02, AVENUE.z1 - 0.45);
    for (let k = 0; k < n; k++) b.box(k % 2 ? 0x2b2b2b : 0xffa21f, (xb - xa) / n, 0.03, 0.55, xa + ((k + 0.5) * (xb - xa)) / n, 0.02, AVENUE.z0 + 0.45);
    plaqueAt(b, atlas, 'sign', `截止拥堵段 · ${cg.count} 个`, 'warn', (xa + xb) / 2, 0.15, AVENUE.z1 + 0.6, 0.62, FACE, 6);
    owner.info.congestion.push({ from: cg.from, to: cg.to, count: cg.count });
  }

  // 门楼：按登记的日期分组（同一天的放一座，挂多条彩带）
  const items = [];
  for (const dl of model.deadlines) {
    const day = dl.day ?? dl.at;
    if (day == null) continue;
    items.push({ dl, at: day, alt: false });
    for (const a of dl.alt) items.push({ dl, at: a, alt: true });
  }
  const groups = new Map();
  for (const it of items) {
    const day = new Date(it.at);
    const key = `${day.getFullYear()}-${day.getMonth()}-${day.getDate()}`;
    let g = groups.get(key);
    if (!g) groups.set(key, (g = { at: new Date(day.getFullYear(), day.getMonth(), day.getDate()).getTime(), items: [] }));
    g.items.push(it);
  }
  const sorted = [...groups.values()].sort((a, b2) => a.at - b2.at);
  const beyond = [];
  const placedX = [];
  let rank = 0;
  for (const g of sorted) {
    let x = X(g.at);
    if (x > AVENUE.x1 + 0.5 || x < AVENUE.x0 - 0.5) { beyond.push(g); continue; }
    for (const px of placedX) if (Math.abs(px - x) < 1.6) x = px + 1.6;
    placedX.push(x);
    // 实心门楼只给官方和内部定下的日期；估计、建议、两说的另一天都画虚线（§2.4）
    const solid = g.items.some((it) => !it.alt && certSolid(it.dl.cert));
    const big = g.items.some((it) => !it.alt && ['submit', 'competition', 'submit_option'].includes(it.dl.kind));
    const past = g.items.every((it) => it.dl.days != null && it.dl.days < 0);
    const H = big ? 7.4 : 4.6;
    const gb = new VBld(kit, batch, x, zc);
    const pillar = (zz) => {
      if (solid) {
        gb.box(past ? C.stone2 : C.stone, 0.9, 0.5, 0.9, 0, 0, zz);
        gb.box(past ? 0xb0aaa0 : C.cream, 0.6, H, 0.6, 0, 0.5, zz);
      } else {
        // 虚线门楼：一节一节的
        for (let y = 0; y < H; y += 0.9) gb.box(C.white, 0.45, 0.55, 0.45, 0, y, zz);
      }
    };
    pillar(-wd / 2 - 0.25);
    pillar(wd / 2 + 0.25);
    if (solid) gb.box(past ? 0xb0aaa0 : C.cream, 0.7, 0.55, wd + 1.6, 0, H + 0.2, 0);
    else for (let z = -wd / 2 - 0.4; z < wd / 2 + 0.6; z += 0.9) gb.box(C.white, 0.5, 0.45, 0.55, 0, H + 0.25, z);
    // 彩带：每个截止一条（项目色）
    const projs = [];
    g.items.forEach((it) => { if (!projs.includes(it.dl.project)) projs.push(it.dl.project); });
    projs.slice(0, 3).forEach((pk, k) => {
      const P = model.projectByKey.get(pk);
      const col = P ? P.color : 0x9aa1aa;
      gb.box(past ? mixHex(col, 0x9aa1aa, 0.6) : col, 0.12, 1.5, 0.7, 0.42, H - 1.35, -wd / 2 + 1.0 + k * 0.85);
    });
    const main = g.items.find((it) => !it.alt) || g.items[0];
    const dl = main.dl;
    const nm = g.items.filter((it) => !it.alt).map((it) => it.dl.label);
    const txt = `${shortText(nm[0] || dl.label, 9)}${nm.length > 1 ? ` 等 ${nm.length} 个` : ''}\n${fmtMD(g.at)} · ${main.alt ? '另一说' : daysText(dl.days) + certMark(dl.cert)}`;
    plaqueAt(gb, atlas, solid && !past ? 'led' : 'sign', txt, solid && !past ? (dl.days != null && dl.days <= 14 ? 'ledr' : 'led') : 'chalk', 0.45, H - 2.9, 0.4, 1.15, -Math.PI / 2 + 0.75, 4.2);
    if (projs.length > 1 && !past) plaqueAt(gb, atlas, 'sign', projs.length === 2 ? '两篇同会，主张错开' : `${projs.length} 个项目同一天`, 'warn', 0.5, H + 0.95, 0, 0.5, -Math.PI / 2 + 0.75, 5);
    for (const it of g.items) {
      const id = it.dl.id + (it.alt ? ':alt' : '');
      const isMain = !it.alt;
      const name = it.dl.label + (it.alt ? '（另一说）' : '');
      const P = model.projectByKey.get(it.dl.project);
      if (isMain) {
        const near = it.dl.days != null && it.dl.days >= 0 ? rank++ : 99;
        // 全景（L0）只留大道自己的总标签（最近的和最近的硬截止）；拉近到街区一档才给每座门楼挂标签
        const rec = owner.building(`arch:${it.dl.id}`, name, x, zc, {
          hit: [1.6, H + 1, wd + 1.4], labelY: H + 2.0, levels: L12, prio: near < 4 ? 60 - near : 36, pick: { type: 'deadline', id: it.dl.id }, pickPrio: 2,
          color: P ? P.colorCss : '#9aa1aa', labelCls: 'tw-arch',
        });
        kit.setLabel(rec, `${fmtMD(it.at)} · ${daysText(it.dl.days)}${certMark(it.dl.cert)}`, it.dl.days != null && it.dl.days >= 0 && it.dl.days <= 14 ? 'tw-bad' : it.dl.days != null && it.dl.days < 0 ? 'tw-off' : '',
          [certText(it.dl.cert), it.dl.tz ? it.dl.tz : '', it.dl.alt.length ? '另一说 ' + it.dl.alt.map(fmtMD).join('、') : '', it.dl.source ? '来源：' + shortText(it.dl.source, 24) : ''].filter(Boolean).join(' · '));
        owner.info.arches.push({ id: it.dl.id, x, rec });
      } else {
        owner.pick('deadline', `${it.dl.id}`, name, x, 0, zc, 1.6, H + 1, wd + 1.4, { prio: 2, noRegister: true });
      }
    }
  }
  // 两说：主日期和另一说之间的虚线
  for (const dl of model.deadlines) {
    if (!dl.alt.length || dl.at == null) continue;
    for (const a of dl.alt) {
      const xa = clamp(X(Math.min(dl.at, a)), AVENUE.x0, AVENUE.x1), xb = clamp(X(Math.max(dl.at, a)), AVENUE.x0, AVENUE.x1);
      for (let x = xa + 0.4; x < xb - 0.3; x += 1.0) b.box(0xffd23f, 0.55, 0.04, 0.16, x, 0.03, AVENUE.z0 + 1.0);
      plaqueAt(b, atlas, 'sign', `两说：${shortText(dl.label, 6)}`, 'warn', (xa + xb) / 2, 0.15, AVENUE.z0 - 0.2, 0.5, FACE, 5);
    }
  }
  // 超出大道范围的截止：堆在尽头
  beyond.slice(0, 5).forEach((g, k) => {
    const it = g.items[0];
    plaqueAt(b, atlas, 'sign', `→ ${fmtMD(g.at)} ${shortText(it.dl.label, 8)}`, 'plaque', AVENUE.x1 + 2.6, 2.0 + k * 0.7, zc, 0.55, FACE, 5);
    for (const x of g.items) if (!x.alt) owner.pick('deadline', x.dl.id, x.dl.label, AVENUE.x1 + 2.6, 0, zc, 2, 4, 2, { prio: 2 });
  });

  // 今天电车
  const today = new Date(nowMs);
  const t0 = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  const tx = clamp(X(t0), AVENUE.x0, AVENUE.x1);
  const tb = new VBld(kit, batch, tx, zc - 1.25);
  tb.box(C.cream, 3.2, 1.5, 1.3, 0, 0.18, 0);
  tb.box(C.red, 3.25, 0.3, 1.35, 0, 0.55, 0);
  tb.box(C.cream2, 3.3, 0.18, 1.4, 0, 1.68, 0);
  for (let k = 0; k < 4; k++) tb.box([C.win, 'glow'], 0.5, 0.42, 0.04, -1.15 + k * 0.76, 1.0, 0.66);
  tb.box(C.iron, 0.08, 0.7, 0.08, 0, 1.86, 0);
  tb.box(C.iron, 1.0, 0.06, 0.06, 0, 2.55, 0);
  for (const wx of [-1.0, 1.0]) for (const wz of [-0.4, 0.4]) tb.box(C.iron, 0.4, 0.3, 0.15, wx, 0, wz);
  plaqueAt(tb, atlas, 'led', `今天 ${fmtMD(t0)}`, 'ledg', 0, 2.75, 0.2, 0.62, FACE);
  const upcoming = model.deadlines.filter((d) => d.days != null && d.days >= 0).sort((a, c) => a.days - c.days || (a.day ?? 0) - (c.day ?? 0));
  const next = upcoming[0];
  // 硬截止：投稿和比赛（内部节点、冻结日不算）
  // 硬截止：投稿和比赛（内部节点、冻结日不算），每个项目只取最近的一个，最多两个
  const hard = [];
  for (const d of upcoming) {
    if (hard.length >= 2) break;
    if (d === next || !['submit', 'competition'].includes(d.kind) || hard.some((x) => x.project === d.project)) continue;
    hard.push(d);
  }
  const one = (d) => `${dlShort(d.label, 10)} ${fmtMD(d.day ?? d.at)} · ${daysText(d.days)}${certMark(d.cert)}`;
  const rec = owner.building('avenue', '截止大道', tx + 2, zc, { hit: [4, 3, wd], labelY: 4.8, levels: L012, prio: 88, keep: true, labelCls: 'tw-avenue' });
  const sub = next ? [`最近：${one(next)}`, ...hard.map((d) => `硬截止：${one(d)}`)].join('\n') : '没有登记截止';
  kit.setLabel(rec, sub, next && next.days <= 14 ? 'tw-wait' : '',
    `${model.deadlines.length} 个截止${model.congestion.length ? ' · 拥堵段 ' + model.congestion.length + ' 处' : ''}`);
  owner.info.today = tx;
  const meshes = batch.build(owner.group, owner.om.mats);
  owner.meshes.push(...Object.values(meshes));
}

/* ================================================================
 * 决策墙（你的办公室南边的平台，正对大道）+ 总体管理的对话亭
 * ================================================================ */
export function buildWall(world, owner) {
  const kit = world.kit, atlas = world.atlas;
  const model = world.model;
  const batch = owner.newBatch();
  const x0 = WALL.x0 - 5.5, x1 = WALL.x1 + 4.2, z0 = 30.15, z1 = AVENUE.z0;
  const b = new VBld(kit, batch, 0, 0);
  b.box(C.paving, x1 - x0, 0.06, z1 - z0, (x0 + x1) / 2, 0, (z0 + z1) / 2);
  b.box(C.stone, x1 - x0, 1.1, z1 - z0, (x0 + x1) / 2, -1.12, (z0 + z1) / 2);
  b.box(C.stone2, x1 - x0 - 0.3, 0.9, z1 - z0 - 0.3, (x0 + x1) / 2, -2.0, (z0 + z1) / 2);
  // 墙（南墙正对大道）：高一点，远远能看见一排旗
  const wz = 31.3;
  b.box(C.cream, WALL.x1 - WALL.x0, 2.2, 0.5, (WALL.x0 + WALL.x1) / 2, 0, wz);
  b.box(C.brick, WALL.x1 - WALL.x0 + 0.3, 0.24, 0.7, (WALL.x0 + WALL.x1) / 2, 2.2, wz);
  // 旗：每件待拍板的事一面（最多 12 面，按项目轮流挑等得最久的）
  const every = [];
  for (const P of model.projects) for (const it of P.decisions.items) every.push({ ...it, project: P.key, color: P.color, colorCss: P.colorCss, short: P.short });
  for (const it of model.hq.decisions) every.push({ ...it, project: 'hq', color: 0x5d6b80, colorCss: '#5d6b80', short: '总体' });
  // 写法像已经做完、或者登记写明在别处定了的（done_like）：不插旗、不算进"等你定"，单独挂一块"可能已经不用你定"
  const all = every.filter((it) => !it.doneLike);
  const maybe = every.filter((it) => it.doneLike);
  const byProj = new Map();
  for (const it of all) { if (!byProj.has(it.project)) byProj.set(it.project, []); byProj.get(it.project).push(it); }
  for (const l of byProj.values()) l.sort((a, c) => (c.waitDays ?? 0) - (a.waitDays ?? 0));
  const shown = [];
  const queues = [...byProj.values()].map((l) => l.slice());
  while (shown.length < 12 && queues.some((q) => q.length)) for (const q of queues) if (q.length && shown.length < 12) shown.push(q.shift());
  const pitch = (WALL.x1 - WALL.x0 - 1.2) / 12;
  shown.forEach((it, k) => {
    const fx = WALL.x0 + 0.8 + k * pitch, fz = wz + 1.15;
    // 旗杆高度 = 已经等了几天（没有日期的按 0 天）；旗是所属项目的颜色
    const h = 2.9 + clamp(it.waitDays ?? 0, 0, 28) * 0.2;
    b.box(C.iron, 0.1, h, 0.1, fx, 0, fz);
    b.ball(C.gold, 0.1, fx, h + 0.05, fz);
    b.box(it.color, 0.06, 0.82, 1.15, fx, h - 0.88, fz + 0.58);
    owner.pick('decision', `${it.project}:${it.id}`, `${it.short} · ${it.id} ${it.title || ''}${it.answerIn ? ' · 在' + it.answerIn + '回答' : ''}`, fx, 0, fz + 0.4, 0.7, h + 0.2, 1.5, { prio: 3 });
  });
  for (const it of all) if (!shown.includes(it)) owner.pick('decision', `${it.project}:${it.id}`, `${it.short} · ${it.id} ${it.title || ''}`, WALL.x1 - 0.4, 0, wz + 1.2, 1, 2, 1, { noHit: true });
  for (const it of maybe) owner.pick('decision', `${it.project}:${it.id}`, `${it.short} · ${it.id} ${it.title || ''}（可能已经不用你定${it.doneNote ? '：' + it.doneNote : ''}）`, WALL.x1 - 0.4, 0, wz + 1.2, 1, 2, 1, { noHit: true });
  if (maybe.length) plaqueAt(b, atlas, 'sign', `另 ${maybe.length} 件可能已经不用你定`, 'plaque', (WALL.x0 + WALL.x1) / 2 + 3.4, 0.55, wz + 0.27, 0.42, 0, 6);
  const total = model.totals.decisions != null ? Math.max(model.totals.decisions, all.length) : all.length;
  const extraN = total - shown.length;
  if (extraN > 0) plaqueAt(b, atlas, 'sign', `+${extraN}`, 'warn', WALL.x1 - 0.1, 0.5, wz + 1.4, 0.72, FACE);
  const counts = [...byProj.entries()].map(([k, l]) => `${l[0].short} ${l.length}`);
  plaqueAt(b, atlas, 'sign', `等你定 ${total} 件`, total ? 'warn' : 'ok', (WALL.x0 + WALL.x1) / 2 - 3.2, 0.55, wz + 0.27, 0.62, 0, 6);
  // 优先级台
  const px = WALL.x0 - 2.6, pz = 33.2;
  b.box(C.stone, 1.4, 0.4, 1.2, px - 1.3, 0, pz);
  b.box(C.stone, 1.4, 0.8, 1.2, px, 0, pz);
  b.box(C.stone, 1.4, 0.6, 1.2, px + 1.3, 0, pz);
  const pr = model.hq.priority;
  if (!pr || !pr.length) plaqueAt(b, atlas, 'sign', '优先级未定', 'chalk', px, 0.85, pz + 0.62, 0.5, FACE, 3.6);
  else pr.slice(0, 3).forEach((k, i) => {
    const P = model.projectByKey.get(k);
    const ox = [0, -1.3, 1.3][i], oy = [0.8, 0.4, 0.6][i];
    b.box(C.iron, 0.07, 1.4, 0.07, px + ox, oy, pz);
    b.box(P ? P.color : 0x9aa1aa, 0.05, 0.45, 0.6, px + ox, oy + 0.95, pz + 0.3);
  });
  // 额度牌、本机磁盘表
  const lim = model.local.limitHitAt;
  if (lim != null) {
    const recent = world.kit.clockNow() - lim < 24 * 3600e3;
    plaqueAt(b, atlas, 'sign', `最近一次撞到额度上限：${fmtMDHM(lim)}${model.local.limitTask ? `（任务 #${model.local.limitTask}）` : ''}`, recent ? 'warn' : 'plaque', WALL.x0 + 4.6, 0.95, wz + 0.27, 0.42, 0, 9);
  }
  const disk = model.local.diskFree;
  {
    const mx = WALL.x1 - 2.4;
    b.box(C.metalDark, 1.5, 1.1, 0.3, mx, 0.1, wz + 0.4);
    b.put(kit.G.cylC(20), C.white, mx, 0.68, wz + 0.58, 0.45, 0.05, 0.45, Math.PI / 2, 0, 0);
    if (disk != null) {
      const f = clamp(disk / 400, 0, 1), ang = -2.1 + f * 4.2;
      b.boxC(C.red, 0.05, 0.4, 0.04, mx + Math.sin(ang) * 0.2, 0.68 + Math.cos(ang) * 0.2, wz + 0.62, 0, 0, -ang);
    }
    plaqueAt(b, atlas, 'sign', disk != null ? `本机磁盘余 ${Math.round(disk)} GB` : '本机磁盘 —', disk != null && disk < 15 ? 'bad' : 'plaque', mx, 1.3, wz + 0.5, 0.36, 0, 2.6);
  }
  // 告警（红）：挂在墙上
  const reds = model.alerts.filter((a) => a.level === 'red');
  if (reds.length) {
    plaqueAt(b, atlas, 'sign', `告警 ${reds.length}：${shortText(reds[0].text, 16)}`, 'bad', (WALL.x0 + WALL.x1) / 2 + 2.6, 1.95, wz + 0.4, 0.5, 0, 9);
    owner.lamp((WALL.x0 + WALL.x1) / 2 + 7.2, 2.3, wz + 0.4, 0.25, 0xff4d4d, 'blink');
  }
  // 要你本人去做的事（总体管理登记的 actions）：墙西头一块小告示
  const acts = model.hq.actions;
  if (acts.length) {
    const ab = new VBld(kit, batch, WALL.x0 - 0.2, wz + 1.6, -0.3);
    ab.box(C.woodDark, 0.12, 1.5, 0.12, -0.9, 0, 0);
    ab.box(C.woodDark, 0.12, 1.5, 0.12, 0.9, 0, 0);
    plaqueAt(ab, atlas, 'sign', `你本人要做 ${acts.length} 件\n${shortText(acts[0].title, 11)}`, acts.some((a) => a.urgent) ? 'warn' : 'plaque', 0, 0.75, 0.08, 0.9, 0, 2.4);
  }
  // 总体管理的对话亭
  world.kiosk(owner, batch, 'hq', '总体管理', 0x5d6b80, WALL.x1 + 2.1, 33.6, -0.35);
  const meshes = batch.build(owner.group, owner.om.mats);
  owner.meshes.push(...Object.values(meshes));
  const rec = owner.building('decision-wall', '决策墙', (WALL.x0 + WALL.x1) / 2, wz + 0.6, { hit: [WALL.x1 - WALL.x0, 2.0, 1.2], labelY: 6.6, levels: L012, prio: 96, keep: true, labelCls: 'tw-wall' });
  kit.setLabel(rec, `等你定 ${total} 件${maybe.length ? `（另 ${maybe.length} 件可能已定）` : ''}\n${counts.join(' · ')}`, total ? 'tw-wait' : 'tw-ok',
    [pr && pr.length ? '优先级：' + pr.map((k) => (model.projectByKey.get(k) || { short: k }).short).join(' > ') : '优先级未定', lim != null ? '额度上限 ' + fmtMDHM(lim) : '', disk != null ? `本机磁盘余 ${Math.round(disk)} GB` : ''].filter(Boolean).join(' · '));
  owner.info.wall = { total, counts, maybeDone: maybe.length };
}

/* ================================================================
 * 老城里新增的：L0 的"老城 · 中台"总标签、Auto-Agent 对话亭、自动化清单牌
 * ================================================================ */
export function buildOldTown(world, owner, state) {
  const kit = world.kit, atlas = world.atlas;
  const batch = owner.newBatch();
  // 对话亭：分拣中心旁边找一块空地（避开树、路和传送带）
  let spot = null;
  for (let r = 8; r <= 14 && !spot; r += 1.5) {
    for (let k = 0; k < 24; k++) {
      const a = (k / 24) * TAU + 2.4;
      const x = Math.sin(a) * r, z = Math.cos(a) * r;
      if (kit.occFree(x, z, 1.6)) { spot = [x, z]; break; }
    }
  }
  if (!spot) spot = [-5.5, 7.5];
  world.kiosk(owner, batch, 'auto_agent', 'Auto-Agent 小镇', 0x3f9d98, spot[0], spot[1], -0.35);
  // 自动化清单牌：钟楼旁边的空地
  let inv = null;
  const ck = kit.SITE['clock-tower'];
  for (let r = 6.5; r <= 13 && !inv; r += 1.2) {
    for (let k = 0; k < 20; k++) {
      const a = (k / 20) * TAU + 0.5;
      const x = ck.x + Math.sin(a) * r, z = ck.z + Math.cos(a) * r;
      if (kit.occFree(x, z, 1.4)) { inv = [x, z]; break; }
    }
  }
  if (!inv) inv = [WALL.x0 - 4.6, 33.2];
  const ib = new VBld(kit, batch, inv[0], inv[1], -0.3);
  ib.box(C.woodDark, 0.16, 2.2, 0.16, -1.0, 0, 0);
  ib.box(C.woodDark, 0.16, 2.2, 0.16, 1.0, 0, 0);
  ib.box(C.wood, 2.4, 1.3, 0.14, 0, 1.0, 0);
  ib.box(C.roofTeal, 2.7, 0.16, 0.5, 0, 2.3, 0);
  const autos = world.model.automations;
  const alive = autos.filter((a) => a.alive === true).length;
  plaqueAt(ib, atlas, 'sign', `自动化清单\n${autos.length} 个钟 · 活着 ${alive}`, 'plaque', 0, 1.05, 0.09, 1.15, 0, 2.3);
  const rec = owner.building('inventory', '自动化清单', inv[0], inv[1], { hit: [2.8, 2.6, 1.2], labelY: 3.2, levels: L12, prio: 26 });
  kit.setLabel(rec, `${autos.length} 个定时器 · 活着 ${alive}`, '', autos.slice(0, 4).map((a) => `· ${shortText(a.name, 12)}${a.nextRun ? ' 下次 ' + fmtMDHM(a.nextRun) : ''}`).join('\n'));
  owner.info.inventoryAt = new THREE.Vector3(inv[0], 0, inv[1]);
  // L0：整座老城一个标签
  // 全景下整座老城一个标签：挂在老城北边（南边留给决策墙和大道）
  const ol = owner.building('oldtown', '老城 · 中台', 0, 0, { hit: [0, 0, 0], labelX: -20, labelZ: -28, labelY: 9, levels: L0, prio: 95, keep: true, labelCls: 'tw-region-label' });
  owner.info.oldtownRec = ol;
  updateOldTownLabel(world, owner, state);
  const meshes = batch.build(owner.group, owner.om.mats);
  owner.meshes.push(...Object.values(meshes));
}
export function updateOldTownLabel(world, owner, state) {
  const rec = owner.info.oldtownRec;
  if (!rec) return;
  const hub = (state && state.hub) || {};
  const alive = hub.alive === true ? '中台运转中' : hub.alive === false ? '中台停了' : '中台状态不确定';
  const tasks = Array.isArray(state && state.tasks) ? state.tasks : [];
  const run = tasks.filter((t) => t && t.status === 'running').length, wait = tasks.filter((t) => t && t.status === 'pending_approval').length;
  // 群岛的数据多半来自采集器的快照：过期了照实写出来（快照时间 + "过期"），免得把旧数当成现在
  const m = world.model;
  const snap = m && m.stale ? `\n群岛快照${m.snapshotAt ? ' ' + fmtMDHM(m.snapshotAt) : ''} · 已过期` : '';
  world.kit.setLabel(rec, `${alive}${run ? ' · 在跑 ' + run : ''}${wait ? ' · 等批准 ' + wait : ''}${snap}`, hub.alive === false ? 'tw-bad' : wait ? 'tw-wait' : '', '');
}

/* ================================================================
 * 自动化清单的钟：放在它实际所在的位置
 * ================================================================ */
export function buildClocks(world, owner) {
  const kit = world.kit, atlas = world.atlas;
  const batch = owner.newBatch();
  const slots = new Map();
  const nextSlot = (key, base, dx, dz) => {
    const n = slots.get(key) || 0;
    slots.set(key, n + 1);
    return new THREE.Vector3(base.x + dx * n, 0, base.z + dz * n);
  };
  /** 老城里某个建筑旁边找一块空地（避开树、路和传送带） */
  const nearOld = (key, at) => {
    const n = slots.get(key) || 0;
    slots.set(key, n + 1);
    let k = 0;
    for (let r = (at.r || 2) + 1.6; r <= (at.r || 2) + 9; r += 0.9) {
      for (let q = 0; q < 16; q++) {
        const a = (q / 16) * TAU + 2.2;
        const x = at.x + Math.sin(a) * r, z = at.z + Math.cos(a) * r;
        if (kit.occFree(x, z, 0.7)) { if (k++ === n) return new THREE.Vector3(x, 0, z); }
      }
    }
    return new THREE.Vector3(at.x + 2 + n * 1.2, 0, at.z + 2);
  };
  const farPlot = (pref) => {
    const list = [...world.plantAnchors.entries()].filter(([, x]) => x.cloud);
    const hit = list.find(([a]) => pref.test(a)) || list[0];
    return hit ? hit[1] : null;
  };
  for (const a of world.model.automations) {
    let pos = null;
    const w = str(a.where);
    const head = w.split(':')[0], rest = w.split(':')[1] || '';
    const plateKey = head === 'p' || head === 'plate' ? rest : world.plates.has(w) ? w : null;
    const islandHost = [...world.plantAnchors.entries()].find(([, a]) => a && a.island)?.[0] || null;
    const plantKey = head === 'plant' || head === 'lighthouse' ? rest : w === 'remote-island' ? islandHost : world.plantAnchors.has(w) ? w : null;
    const plate = plateKey ? world.plates.get(plateKey) : null;
    const plant = plantKey ? world.plantAnchors.get(plantKey) : null;
    const spot = kit.buildingAt(w);
    if (plate && plate.anchors) {
      // 地台上的：挂在它说的那个建筑旁边（例如看板广告牌），没说就排在北边那条
      if (spot && head === 'p') pos = nextSlot('b:' + w, { x: spot.x + 2.4, z: spot.z + 1.6 }, 1.2, 0);
      else { const r = plate.anchors.rect; pos = nextSlot('p:' + plateKey, { x: r.x0 + 10.6, z: r.z0 + 11.7 }, 1.4, 0); }
    } else if (plant) {
      const c = head === 'lighthouse' && spot ? spot : plant.center;
      pos = nextSlot('h:' + plantKey + head, { x: c.x + (plant.island ? -3.4 : head === 'lighthouse' ? 1.6 : -3), z: c.z + (plant.island ? 3.6 : head === 'lighthouse' ? -1.6 : 9) }, plant.island ? 1.2 : 1.5, 0);
    } else if (/gr[ae]y|unmanaged|灰/i.test(w)) {
      const far = farPlot(/.*/);
      if (far) pos = nextSlot('gray', { x: far.center.x - 4, z: far.center.z + 4 }, 1.4, 0);
    } else if (spot) {
      pos = nearOld('o:' + w, spot);
    }
    if (!pos) {
      const at = world.owners.get('oldtown');
      const base = at && at.info.inventoryAt ? at.info.inventoryAt : new THREE.Vector3(WALL.x0 - 4.6, 0, 33.2);
      pos = nearOld('town', { x: base.x, z: base.z, r: 1.6 });
    }
    const b = new VBld(kit, batch, pos.x, pos.z);
    b.box(C.iron, 0.09, 1.4, 0.09, 0, 0, 0);
    const off = a.enabled === false || a.status === 'stopped' || a.status === 'planned';
    const face = off ? 0xb9bec6 : C.white;
    b.put(kit.G.cylC(16), face, 0, 1.75, 0, 0.42, 0.07, 0.42, Math.PI / 2, -0.6, 0);
    b.put(kit.G.cylC(16), a.owner === 'hub' ? C.teal : a.owner === 'desktop' ? C.coral : a.owner === 'server' ? C.navy : C.metalDark, 0, 1.75, -0.03, 0.47, 0.05, 0.47, Math.PI / 2, -0.6, 0);
    const nr = a.nextRun != null ? new Date(a.nextRun) : null;
    const hA = nr ? (((nr.getHours() % 12) + nr.getMinutes() / 60) / 12) * TAU : 0, mA = nr ? (nr.getMinutes() / 60) * TAU : 0;
    const fx = Math.cos(-0.6), fz = -Math.sin(-0.6);
    for (const [ang, L, wd] of [[hA, 0.22, 0.06], [mA, 0.32, 0.04]]) {
      b.put(kit.G.boxC(), C.iron, Math.sin(ang) * L / 2 * fx, 1.75 + Math.cos(ang) * L / 2, Math.sin(ang) * L / 2 * fz + 0.05, wd, L, 0.03, 0, -0.6, -ang);
    }
    // 活着灯：确认活着绿、确认停了红闪；只是登记、没法确认的暗灰（不画成活着）
    const lc = a.alive === true ? [0x5dff8a, 'on'] : a.alive === false && !off ? [0xff4d4d, 'blink'] : [0x8a919c, 'dim'];
    owner.lamp(pos.x, 2.32, pos.z, 0.13, lc[0], lc[1]);
    owner.pick('building', 'inventory', `自动化清单 · ${a.name}`, pos.x, 0, pos.z, 1.1, 2.4, 1.1, { prio: 2, noRegister: true });
    owner.pick('automation', `inventory:${a.id}`, `${a.name}${a.whereText ? ' · ' + a.whereText : ''}`, pos.x, 0, pos.z, 1, 2.4, 1, { noHit: true });
  }
  const meshes = batch.build(owner.group, owner.om.mats);
  owner.meshes.push(...Object.values(meshes));
}
