/**
 * hud/tracks.js —— 灵动岛（顶部那颗大岛）、轨道岛、引擎的两张单子（今日摘要、授权书）。数据约定见 autopilot/README.md。
 *
 * - 灵动岛（#pulse，顶部中间，常驻）：水晶灯就是引擎灯（亮、呼吸跟引擎的真实状态走），
 *   两条轨道各几条进行中、几件事等你。平时在岛上轮播“正在发生的事”（哪个项目在哪一站、这一轮跑了多久、还有多久叫醒、
 *   最近的截止、几件事等你；都是看板和登记里有的，没有就照实说引擎没装、没在跑）；哪个项目刚结束一轮，插一句摘要。
 *   鼠标移上去（或键盘聚焦）展开成全自动、半自动两栏的轨道大盘，移开过一会儿收回；点一下固定。触屏没有悬停，点一下就是固定。
 *   有红线问题等你时岛自己展开，把问题和选项摆在岛上：选了再点“提交回答”，走的就是下面 answer() 那一条（要配对，
 *   没配对就在岛上就地配对）；没有选项、要你自己写的问题，按钮带你去那一行写。别的大面板开着时岛不展开，只在那一行里提醒。
 * - 轨道岛（#tracks）：全自动、半自动、没接引擎三栏，每个项目一行（九工位迷你传送带，只有真在跑的一轮才有货在走）。
 *   同一个元素两种摆法：宽屏可以停在左边（dock，默认收成胶囊），岛展开时飞到中间变成两栏的大盘（board）；窄屏只有大盘。
 *   点一行展开：红线问题（选项、补充说明）、关卡、留话、叫醒、暂停、AI 自定的决定（可否决）、授权书。
 * - 单子（#ap-sheet）：今日摘要加最近 30 轮；授权书的内容、sha256 和签字。
 *
 * 读：/api/state 的 autopilot 字段（app.js 每 5 秒拉一次）、GET /api/autopilot、/api/autopilot/charter、/api/autopilot/digest。
 * 写：POST /api/autopilot/answer | veto | say | pause | wake | sign，要配对过的浏览器；没配对就地配对（hud/pair.js），配好接着做。
 * 接口还没接上（404）时只提示一句，不抛错。演示模式的项目带“演示”标，点的按钮只改合成数据，不发给引擎。
 * 正在打字的输入框所在的那一块不重画（重画会打断中文输入法）。
 */

import { esc, icon, arr, obj, str, toNumber, pad2, parseLocalIso, fmtAgo } from './util.js';
import { readToken } from './chat.js';
import { createPairing, isPairError } from './pair.js';
import {
  normalizeAutopilot, normalizeCharters, withCharters, pulseModel, createAutopilotDemo, mergeDemoBoard, unassignedProjects, laneColor,
  laneRowHtml, laneDetailHtml, engineStripHtml, installNoteHtml, unassignedHtml, digestHtml, charterHtml, normalizeTurns,
  fmtElapsed, fmtCountdownTo, MODES, gateWaitsUser, islandLines, islandAskHtml,
} from './autopilot.js';
import { upcomingDeadlines, certaintyOf } from './portfolio.js';
import { isMajorDeadline } from './projects.js';

const NOTE_MS = 7000;        // 岛上插播的一句摘要停多久
const ROTATE_S = 5;          // 岛上轮播的一句话停几秒
const PEEK_IN_MS = 180;      // 鼠标在岛上停多久才展开大盘（路过不算）
const PEEK_OUT_MS = 520;     // 鼠标移开多久收回（够从岛挪到大盘上）
const BIG_PANELS = ['todo', 'chat', 'control', 'inventory', 'ap-sheet']; // 这些开着时岛不自己展开红线问题（会被它们盖住）
const PENDING_MS = 10 * 60_000; // “已提交，等引擎处理”最多挂多久
const SHEET_REFRESH_MS = 30_000;
const CHARTERS_REFRESH_MS = 60_000; // 每份授权书签没签（引擎没跑也有）隔多久再问一次
const MISSING_TEXT = '引擎接口还没接上：小镇服务器还是旧的，或者引擎没装好';

const NOOP = {
  update() {}, everySecond() {}, closeTop: () => false, closeSurfaces: () => false, openBoard() {}, openDigest() {}, openCharter() {}, reveal() {},
  isBoardOpen: () => false, openFromParam() {},
};

const todayStr = (ms = Date.now()) => {
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
};
const shiftDay = (date, by) => {
  const m = str(date).match(/^(\d{4})-(\d{2})-(\d{2})$/);
  const base = m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date();
  base.setDate(base.getDate() + by);
  return todayStr(base.getTime());
};
const typingIn = (el) => {
  const a = document.activeElement;
  return !!(el && a && el.contains(a) && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));
};

export function createTracks({
  islands, chat = null, getTodo = () => null, getPf = () => null, getRooms = () => [],
  toast = () => {}, debug = () => {}, onOpen = () => {}, onView = () => {}, onLive = () => {},
} = {}) {
  const $ = (id) => document.getElementById(id);
  const pulse = $('pulse');
  const tracks = $('tracks');
  const body = $('tracks-body');
  const sheetEl = $('ap-sheet');
  if (!pulse || !tracks || !body || !islands) return NOOP;
  const token = readToken();
  const mockMode = new URLSearchParams(location.search).get('mock') === '1'; // 开发用假数据：不去问真实的授权书

  let board = normalizeAutopilot(null);
  let realEnabled = false;   // 真实数据里引擎装没装（演示叠加之前）
  let gotState = false;
  let boardOpen = false;
  let boardPinned = false;   // 大盘是点开固定的（true），还是鼠标移上来临时展开的（false）
  const openKeys = new Set();
  const lastTurn = new Map(); // 项目 → 上一轮的编号（变了就是刚结束一轮）
  const demo = createAutopilotDemo();

  // 点开的详情里的界面状态
  const ui = {
    picks: new Map(),        // 问题编号 → 选中的选项文字
    drafts: new Map(),       // note:<问题> | veto:<决定> | say:<项目> | sign:<项目> → 打了一半的字
    pendingAsks: new Map(),  // 问题编号 → {option, note, at}：提交了，等引擎下一拍
    pendingVetos: new Map(), // 决定编号 → at
    pausing: new Map(),      // 项目 → 想要的暂停状态（提交了，看板还没跟上）
    vetoOpen: null,
    later: new Set(),        // 岛上点了“先收起”的红线问题（只管这次打开页面）
    charters: new Map(),     // 项目 → {signed_ms, sha256}（点开过才有）
    canView: (key) => arr(obj(getPf()).projects).some((p) => p && p.key === key),
    hasRoom: (key) => arr(getRooms()).some((r) => r && r.key === key),
  };
  let pausingAll = null;     // {on, at}
  const busy = new Set();
  let sheet = null;          // {mode: 'digest', date, data} | {mode: 'charter', key, data, busy}
  let sheetTimer = null;
  let sheetSeq = 0;

  // ---------- 请求 ----------
  async function api(path, { method = 'GET', body: payload = null } = {}) {
    const fail = (kind, message, status = 0) => Object.assign(new Error(message), { kind, status });
    if (!token) throw fail('notoken', '要通过小镇服务器打开这个页面才能操作');
    let res;
    try {
      res = await fetch(path, {
        method, cache: 'no-store', credentials: 'same-origin',
        headers: payload ? { 'X-Town-Token': token, 'Content-Type': 'application/json' } : { 'X-Town-Token': token },
        body: payload ? JSON.stringify(payload) : undefined,
      });
    } catch {
      throw fail('offline', '连不上小镇服务器');
    }
    let data = null;
    try {
      data = await res.json();
    } catch { /* 不是 JSON */ }
    if (res.ok) return data;
    const message = (data && (data.error || data.message)) || `服务器返回 ${res.status}`;
    if (isPairError(res.status, data)) throw fail('pair', message, res.status);
    // 没有这个接口（旧的小镇进程、后端还没接上）：404 而且不是引擎自己说的“找不到这个项目”
    if ((res.status === 404 && !(data && data.code)) || res.status === 405 || res.status === 501) throw fail('missing', MISSING_TEXT, res.status);
    throw fail(res.status === 403 ? 'forbidden' : 'http', message, res.status);
  }

  const pairing = createPairing({
    post: (path, payload) => api(path, { method: 'POST', body: payload }),
    toast,
    onPaired: () => { if (chat && chat.reloadConfig) chat.reloadConfig(); },
    onChange: () => renderPair(),
  });

  function problem(err, retry) {
    if (err && err.kind === 'pair') {
      pairing.require(retry);
      const card = (sheet ? sheetEl : tracks).querySelector('[data-pair-card]');
      if (card && card.scrollIntoView) card.scrollIntoView({ block: 'nearest' });
      return;
    }
    const kind = err && err.kind;
    if (kind === 'missing') toast(MISSING_TEXT);
    else if (kind === 'forbidden') toast(/开不了/.test(str(err.message)) ? err.message : '请求被拦下了（403）：刷新页面再试');
    else if (kind === 'offline') toast('连不上小镇服务器，没发出去');
    else toast(kind === 'notoken' ? err.message : `没成功：${(err && err.message) || err}`);
  }

  /** 发一个写请求。演示项目只改合成数据。成功了调 onOk(res)，再弹一句。 */
  async function send(kind, payload, { isDemo = false, okText = '', onOk = () => {}, retry = null, lock = kind } = {}) {
    if (busy.has(lock)) return false;
    busy.add(lock);
    let ok = false;
    try {
      const res = isDemo ? demo.act(kind, payload) : obj(await api(`/api/autopilot/${kind}`, { method: 'POST', body: payload }));
      if (res.ok === false) throw Object.assign(new Error(str(res.message || res.error) || '引擎没收下'), { kind: 'http' });
      onOk(res);
      toast(str(res.message) || okText);
      ok = true;
    } catch (err) {
      problem(err, retry);
    }
    busy.delete(lock);
    if (isDemo && ok) refreshDemo();
    render();
    return ok;
  }

  // ---------- 数据 ----------
  const findProject = (key) => board.projects.find((p) => p.key === key) || null;
  function findAsk(id) {
    for (const p of board.projects) {
      const a = p.asks.find((x) => String(x.id) === String(id));
      if (a) return { p, a };
    }
    return null;
  }
  function findDecision(id) {
    for (const p of board.projects) {
      const d = p.decisions.find((x) => String(x.id) === String(id));
      if (d) return { p, d };
    }
    return null;
  }
  const todoWait = () => {
    const todo = getTodo();
    const c = todo && todo.counts ? todo.counts() : null;
    return c ? toNumber(c.terminal) || 0 : 0;
  };

  let lastRaw = null;
  let lastDemo = false;
  let charterList = [];      // GET /api/autopilot 的 charters：有授权书的项目，签没签
  let chartersAt = 0;
  let chartersBusy = false;
  function setBoard(raw, isDemo) {
    lastRaw = raw;
    lastDemo = isDemo;
    realEnabled = obj(raw).enabled === true;
    // 演示模式、引擎又没装时只摆合成的看板，不和真实的授权书混在一起
    board = isDemo && !realEnabled
      ? normalizeAutopilot(demo.board(Date.now()))
      : withCharters(normalizeAutopilot(isDemo ? mergeDemoBoard(raw, demo.board(Date.now())) : raw), charterList);
  }

  /** 问一次每份授权书签没签：引擎没装、没跑的时候，没签的项目也要摆出来。接口没接上就算了。 */
  async function refreshCharters(force = false) {
    if (!token || chartersBusy || (!force && Date.now() - chartersAt < CHARTERS_REFRESH_MS)) return;
    chartersBusy = true;
    chartersAt = Date.now();
    try {
      const res = obj(await api('/api/autopilot'));
      charterList = normalizeCharters(res.charters);
      for (const c of charterList) if (c.signed) ui.charters.set(c.key, { signed_ms: c.signed_ms, sha256: c.sha256 });
      if (gotState) {
        setBoard(lastRaw, lastDemo);
        render();
      }
    } catch { /* 旧的小镇进程没有这个接口：只看 /api/state 里的看板 */ }
    chartersBusy = false;
  }
  function refreshDemo() {
    if (lastDemo) setBoard(lastRaw, true);
  }

  /** app.js 每次拿到新快照（或演示数据走了一步）时调。 */
  function update(state) {
    const s = obj(state);
    const isDemo = s.demo === true;
    if (isDemo) demo.step(Date.now());
    else if (demo.active()) demo.reset();
    gotState = !!state;
    setBoard(state ? s.autopilot : null, isDemo);
    if (state && !mockMode) refreshCharters();
    // 哪个项目刚结束一轮：胶囊滚过一句摘要（第一次见到不补放）
    for (const p of board.projects) {
      const id = p.last && p.last.id != null ? String(p.last.id) : '';
      if (id && lastTurn.has(p.key) && lastTurn.get(p.key) !== id) {
        pushNote({ tone: p.last.status === 'blocked' ? 'bad' : p.asks.length ? 'wait' : 'ok', text: `${p.short} 刚结束一轮：${p.last.summary || '没有写摘要'}`, demo: p.demo });
      }
      lastTurn.set(p.key, id);
    }
    prune();
    render();
  }

  /** “已提交”的标记：看板跟上了、或者挂太久了就拿掉。 */
  function prune() {
    const now = Date.now();
    // 待办那边知道哪些问题已经答了、引擎还没读走（刷新页面以后这里就靠它）
    const todo = getTodo();
    for (const it of arr(todo && todo.pilot ? todo.pilot() : [])) {
      const sent = it && it.kind === 'autopilot_ask' && it.sent && typeof it.sent === 'object' ? it.sent : null;
      if (sent && it.ask != null && !ui.pendingAsks.has(String(it.ask))) ui.pendingAsks.set(String(it.ask), { option: str(sent.option), note: '', at: now });
    }
    for (const [id, x] of ui.pendingAsks) if (!findAsk(id) || now - x.at > PENDING_MS) ui.pendingAsks.delete(id);
    for (const [id, at] of ui.pendingVetos) {
      const hit = findDecision(id);
      if (!hit || hit.d.vetoed || now - at > PENDING_MS) ui.pendingVetos.delete(id);
    }
    for (const [key, x] of ui.pausing) {
      const p = findProject(key);
      if (!p || (p.state === 'paused' || board.pause.keys.includes(key)) === x.on || now - x.at > 60_000) ui.pausing.delete(key);
    }
    if (pausingAll && ((board.engine.paused || board.pause.all) === pausingAll.on || now - pausingAll.at > 60_000)) pausingAll = null;
    for (const key of [...openKeys]) if (gotState && board.enabled && !findProject(key)) openKeys.delete(key);
  }

  // ---------- 灵动岛（#pulse） ----------
  const pulseMain = $('pulse-main');
  const nowBox = $('pulse-now');
  const askBox = $('pulse-ask');
  const reduceMotion = () => !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  /** 别的大面板（待办、对话亭、指挥室、清单、单子）开着没有。 */
  const bigPanelOpen = () => BIG_PANELS.some((id) => { const el = $(id); return !!el && !el.hidden; });

  let pulseKey = '';
  let liveSent = -1;
  function renderPulse() {
    const m = pulseModel(board, { todoWait: todoWait(), answered: ui.pendingAsks.size });
    // 这一刻有几个项目真有模型在干活（主管的一轮或代批的审查）：报给场景，主堡的飞艇按这个数离港
    const live = gotState && m.engine.state !== 'dead' ? m.auto.live + m.semi.live : 0;
    if (live !== liveSent) { try { if (onLive(live) !== false) liveSent = live; } catch (e) { debug('tracks.onLive', e); } } // 场景还没加载好就下次再报
    renderAsk();
    renderNow(m);
    const key = JSON.stringify([m.engine, m.auto, m.semi, m.asks, m.todoWait, m.alert, m.demo, gotState, boardOpen, boardPinned]);
    if (key === pulseKey) return;
    pulseKey = key;
    pulse.dataset.engine = gotState ? m.engine.state : 'unknown';
    pulse.dataset.alert = m.alert || '';
    pulse.dataset.board = boardOpen ? (boardPinned ? 'pin' : 'peek') : '';
    $('pulse-lamp').dataset.state = gotState ? m.engine.state : 'unknown';
    $('pulse-engine').textContent = gotState ? m.engine.label : '引擎连接中…';
    const seg = (mode, c) => `<span class="pulse-seg" data-mode="${mode}" data-live="${c.live ? 1 : 0}" title="${esc(`${MODES[mode].label} ${c.total} 条：${c.lanes.join('，')}。进行中＝引擎推着在走（这一轮在跑、排着下一轮、代批审查中、额度挂起到点自己续）；${c.live ? `其中 ${c.live} 条这一刻有模型在干活` : '这一刻没有模型在干活'}`)}"><span class="pulse-word">${MODES[mode].label}</span><b>${c.moving}</b><i>/${c.total}</i><span class="pulse-word pulse-run">进行中</span></span>`;
    $('pulse-segs').innerHTML = board.projects.length ? `${seg('auto', m.auto)}${seg('semi', m.semi)}${m.demo ? '<span class="demo-tag">演示</span>' : ''}` : '';
    pulseMain.setAttribute('aria-expanded', boardOpen ? 'true' : 'false');
    pulseMain.title = `${m.engine.tip}。${boardOpen ? (boardPinned ? '点一下收回轨道大盘' : '点一下把轨道大盘固定住') : '移上来看全自动、半自动两栏大盘；点一下固定'}`;
    const you = $('pulse-you');
    you.hidden = !gotState || (!board.projects.length && !m.you);
    you.dataset.hot = m.you ? '1' : '0';
    you.innerHTML = `<span>待你</span><b>${m.you}</b>`;
    you.title = m.you
      ? `${m.asks ? `${m.asks} 个红线问题等你回答` : ''}${m.asks && m.todoWait ? '，' : ''}${m.todoWait ? `待办里 ${m.todoWait} 件要你批` : ''}。点一下过去`
      : '现在没有等你的事';
  }

  // —— 岛上摊开的红线问题 ——
  /** 还没答（也没点“先收起”）的红线问题里最要紧的一个：挡着路的在前。大盘或别的大面板开着时不摊。 */
  function islandAsk() {
    if (!gotState || boardOpen || bigPanelOpen()) return null;
    const open = [];
    for (const p of board.projects) for (const a of p.asks) if (!ui.pendingAsks.has(String(a.id))) open.push({ p, a });
    const fresh = open.filter((x) => !ui.later.has(String(x.a.id)));
    if (!fresh.length) return null;
    fresh.sort((x, y) => (y.a.blocking === true) - (x.a.blocking === true));
    return { ...fresh[0], more: open.length - 1 };
  }

  let shownAsk = null; // 现在摊在岛上的问题编号
  function renderAsk() {
    if (!askBox) return;
    if (pairing.typing() && typingIn(askBox)) return; // 正在输配对码：别冲掉
    const hit = islandAsk();
    shownAsk = hit ? String(hit.a.id) : null;
    const html = hit ? islandAskHtml(hit.a, hit.p, ui, { now: stableNow(Date.now()), more: hit.more, pairHtml: pairing.html('回答红线问题要配对。') }) : '';
    if (!setHtml(askBox, html)) return;
    askBox.hidden = !html;
    pulse.dataset.ask = html ? '1' : '0';
    if (html) cancelPeek(); // 问题摊开了：鼠标在岛上是来答题的，不再顺手展开大盘
  }

  // —— 岛上轮播的一句话 ——
  const notes = [];        // 插播：哪个项目刚结束一轮
  let note = null;         // 正在插播的那一句 {tone, text, demo, until}
  let lines = [];
  let lineKey = '';        // 现在停在哪一句（按 key 记，数据刷新了不跳回第一句）
  let lineAge = 0;         // 这一句停了几秒
  let nowHtml = null;
  function pushNote(n) {
    notes.push(n);
    if (notes.length > 4) notes.splice(0, notes.length - 4);
    renderNow();
  }

  function nearestDeadline() {
    const pf = getPf();
    const d = pf && pf.enabled ? upcomingDeadlines(pf).find((x) => isMajorDeadline(x) && x.days_left != null) : null;
    if (!d) return null;
    const c = certaintyOf(d.certainty);
    return { label: d.label, days_left: d.days_left, q: !!c.q, qText: c.qText };
  }

  function renderNow(model = null) {
    if (!nowBox) return;
    const now = Date.now();
    if (note && now >= note.until) note = null;
    if (!note && notes.length) note = { ...notes.shift(), until: now + NOTE_MS };
    const m = model || pulseModel(board, { todoWait: todoWait(), answered: ui.pendingAsks.size });
    lines = islandLines(board, {
      now: stableNow(now), known: gotState, answered: new Set(ui.pendingAsks.keys()), skipAsk: shownAsk,
      deadline: nearestDeadline(), todoWait: m.todoWait,
    });
    let cur = null;
    let at = '';
    if (note) cur = { key: `note:${note.until}`, tone: note.tone || 'ok', demo: note.demo, html: `<span class="pn-bit">${esc(note.text)}</span>`, text: note.text };
    else if (lines.length) {
      let i = lines.findIndex((x) => x.key === lineKey);
      if (i < 0) {
        i = 0;
        lineAge = 0;
      }
      cur = lines[i];
      lineKey = cur.key;
      if (lines.length > 1) at = `<span class="pn-at" aria-hidden="true">${i + 1}/${lines.length}</span>`;
    }
    const html = cur
      ? `<span class="pn-line" data-key="${esc(cur.key)}" data-tone="${esc(cur.tone)}" title="${esc(cur.text)}"><i class="cr-lamp" data-tone="${esc(cur.tone)}" aria-hidden="true"></i><span class="pn-text">${cur.html}</span>${cur.demo ? '<span class="demo-tag">演示</span>' : ''}${at}</span>`
      : '';
    if (html === nowHtml) return;
    const swapped = !nowBox.firstElementChild || nowBox.firstElementChild.dataset.key !== (cur ? cur.key : '');
    nowHtml = html;
    nowBox.innerHTML = html;
    if (swapped && nowBox.firstElementChild && !reduceMotion()) nowBox.firstElementChild.classList.add('is-in');
    tickTimers(now, pulse);
  }

  /** 每秒：到点换下一句（鼠标停在岛上、正在插播时不换）。 */
  function rotateNow() {
    if (note || lines.length < 2 || pulse.matches(':hover')) return;
    lineAge += 1;
    if (lineAge < ROTATE_S) return;
    lineAge = 0;
    const i = lines.findIndex((x) => x.key === lineKey);
    lineKey = lines[(i + 1) % lines.length].key;
  }

  // ---------- 轨道岛 ----------
  const visible = () => boardOpen || (islands.isOpen('tracks') && !islands.narrow());

  function setHtml(el, html) {
    if (!el || el._html === html) return false;
    el.innerHTML = html;
    el._html = html;
    return true;
  }

  function skeleton() {
    if (body.dataset.built === '1') return;
    body.dataset.built = '1';
    const col = (mode) => `<section class="ap-col" data-mode="${mode}"><h3 class="ap-col-title" data-mode="${mode}">${icon(MODES[mode].icon)}<span>${MODES[mode].label}</span><span class="count" data-count="${mode}">0</span><span class="sec-hint">${mode === 'auto' ? '代批；红线才问你' : '定题和陈述你批'}</span></h3><div class="ap-lanes" data-lanes="${mode}"></div></section>`;
    body.innerHTML = `<div data-ap-part="pair"></div><div data-ap-part="top"></div>
      <div class="ap-cols" data-ap-part="cols">${col('auto')}${col('semi')}</div>
      <details class="ap-off" data-ap-part="off"><summary><span class="ap-off-title">没接引擎</span><span class="count" data-count="off">0</span><span class="sec-hint">登记里有，没有授权书</span><span class="chev" aria-hidden="true"></span></summary><div data-ap-part="off-body"></div></details>
      <footer class="sec-foot ap-foot" data-ap-part="foot"></footer>`;
  }
  const part = (name) => body.querySelector(`[data-ap-part="${name}"]`);

  function renderPair() {
    setHtml(part('pair'), pairing.typing() && typingIn(part('pair')) ? part('pair')._html : pairing.html());
    if (sheet && sheet.mode === 'charter') renderSheet();
    renderAsk(); // 岛上摊着红线问题时，配对卡片也在岛上
  }

  let offTouched = false;
  function renderTracks() {
    const m = pulseModel(board, { todoWait: 0, answered: ui.pendingAsks.size });
    const waitGates = board.projects.reduce((n, p) => n + p.gates.filter(gateWaitsUser).length, 0);
    const wait = m.asks + waitGates;
    const unsigned = board.projects.filter((p) => !p.signed).length;
    setHtml($('tracks-counts'), !gotState ? '' : board.projects.length
      ? `<span class="pc">全自动 <b>${m.auto.total}</b></span><span class="pc">半自动 <b>${m.semi.total}</b></span>${board.enabled || wait ? `<span class="pc pc-wait" data-hot="${wait ? 1 : 0}">等你 <b>${wait}</b></span>` : ''}${unsigned ? `<span class="pc pc-wait" data-hot="1">待签 <b>${unsigned}</b></span>` : ''}`
      : `<span class="pc">${esc(m.engine.label)}</span>`);
    if (!visible()) return;
    skeleton();
    const now = Date.now();
    const pf = getPf();
    if (!pairing.typing() || !typingIn(part('pair'))) setHtml(part('pair'), pairing.html());
    setHtml(part('top'), !gotState ? '<p class="empty">正在读引擎的看板…</p>' : board.enabled ? engineStripHtml(board, { now, pausingAll: pausingAll ? pausingAll.on : null }) : installNoteHtml(board));
    part('cols').hidden = !board.projects.length;
    for (const mode of ['auto', 'semi']) {
      const list = board.projects.filter((p) => p.mode === mode);
      const count = body.querySelector(`[data-count="${mode}"]`);
      if (count) count.textContent = String(list.length);
      renderLanes(body.querySelector(`[data-lanes="${mode}"]`), list, { now, pf, mode });
    }
    const off = unassignedProjects(board, pf);
    const offBox = part('off');
    offBox.hidden = !off.length && board.projects.length > 0;
    const offCount = body.querySelector('[data-count="off"]');
    if (offCount) offCount.textContent = String(off.length);
    if (!offTouched) offBox.open = !board.projects.length && gotState; // 一条车道都没有时下面只有这一栏，直接摊开
    setHtml(part('off-body'), unassignedHtml(off, { rooms: arr(getRooms()), canView: ui.canView }));
    const foot = [];
    if (board.enabled && board.generated_ms != null) foot.push(`看板 <span data-ago="${board.generated_ms}"></span>写的`);
    if (board.projects.some((p) => p.demo)) foot.push('带“演示”标的是合成数据，点了不会发给引擎');
    setHtml(part('foot'), foot.join(' · '));
    part('foot').hidden = !foot.length;
    tickTimers(now);
  }

  /** 行里的计时：这一轮已跑多久、还有多久叫醒。root：轨道岛，或者灵动岛上那一句。 */
  function tickTimers(now = Date.now(), root = tracks) {
    for (const el of root.querySelectorAll('[data-ap-since]')) {
      const t0 = toNumber(el.dataset.apSince);
      if (t0 != null) el.textContent = fmtElapsed((now - t0) / 1000);
    }
    for (const el of root.querySelectorAll('[data-countdown]')) {
      const at = toNumber(el.dataset.countdown);
      if (at != null) el.textContent = fmtCountdownTo(at, now);
    }
    for (const el of root.querySelectorAll('[data-ago]')) {
      const at = toNumber(el.dataset.ago);
      if (at != null && !el.textContent) el.textContent = fmtAgo(at, now);
    }
  }

  /** 一栏里的车道：按编号对上已有的元素，行随时重画；点开的详情里有人在打字时不重画。 */
  function renderLanes(box, list, { now, pf, mode }) {
    if (!box) return;
    const have = new Map([...box.children].filter((el) => el.dataset.lane).map((el) => [el.dataset.lane, el]));
    if (!list.length) {
      for (const el of have.values()) el.remove();
      if (!box.querySelector('.ap-empty')) box.innerHTML = `<p class="ap-empty">这条轨道上还没有项目。签了授权书、写的是“${MODES[mode].label}”的项目会出现在这里。</p>`;
      return;
    }
    const empty = box.querySelector(':scope > .ap-empty');
    if (empty) empty.remove();
    let prev = null;
    for (const p of list) {
      let el = have.get(p.key);
      if (!el) {
        el = document.createElement('div');
        el.className = 'ap-lane';
        el.dataset.lane = p.key;
        el.innerHTML = '<div data-lane-row></div><div class="ap-detail" data-lane-detail hidden></div>';
      }
      have.delete(p.key);
      const want = prev ? prev.nextElementSibling : box.firstElementChild;
      if (want !== el) box.insertBefore(el, want);
      prev = el;
      const open = openKeys.has(p.key);
      el.classList.toggle('is-open', open);
      el.dataset.tone = p.tone;
      const answered = new Set(ui.pendingAsks.keys());
      el.dataset.ask = p.asks.some((a) => !answered.has(String(a.id))) ? '1' : '0';
      setHtml(el.querySelector('[data-lane-row]'), laneRowHtml(p, { board, color: laneColor(p.key, pf), now: stableNow(now), open, answered }));
      const detail = el.querySelector('[data-lane-detail]');
      detail.hidden = !open;
      if (open && !typingIn(detail)) {
        if (setHtml(detail, laneDetailHtml(p, { board, ui: detailUi(), now }))) growAll(detail);
      } else if (!open && detail._html) {
        detail.innerHTML = '';
        detail._html = '';
      }
    }
    for (const el of have.values()) el.remove();
  }

  // 行里的计时（已跑多久、还有多久叫醒）每秒由 everySecond 和 app.js 直接改文字；拼 HTML 时把“现在”取整到一分钟，
  // 免得每次轮询都因为秒数变了而整行重画
  const stableNow = (now) => Math.floor(now / 60_000) * 60_000;

  function detailUi() {
    return { ...ui, migrated: board.engine.migrated, pausing: new Map([...ui.pausing].map(([k, v]) => [k, v.on])) };
  }

  function growAll(root) {
    for (const ta of root.querySelectorAll('textarea.ap-input')) grow(ta);
  }
  function grow(ta) {
    ta.style.height = 'auto';
    ta.style.height = `${Math.min(140, Math.max(34, ta.scrollHeight + 2))}px`;
  }

  function render() {
    try {
      renderPulse();
      renderTracks();
    } catch (err) {
      debug('tracks.render', err);
    }
  }

  // ---------- 大盘（灵动岛展开） ----------
  // 两种开法：点开是固定的（别的大面板让开，点岛、点小镇、Esc 才收）；鼠标移上来是临时的（peek：不关别的面板，移开过一会儿自己收，
  // 在大盘里点一下或者开始打字就变成固定的）。
  let peekTimer = null;
  let leaveTimer = null;
  function openBoard(focusKey = null, { peek = false } = {}) {
    if (focusKey) openKeys.add(focusKey);
    clearTimeout(peekTimer);
    clearTimeout(leaveTimer);
    if (!boardOpen) {
      boardOpen = true;
      boardPinned = !peek;
      if (!peek) {
        closeSheet();
        onOpen('board');
      }
      tracks.dataset.mode = 'board';
      tracks.dataset.pin = peek ? '0' : '1';
      tracks.classList.remove('is-collapsed');
      $('tracks-toggle').setAttribute('aria-expanded', 'true');
      $('tracks-toggle').title = '收回轨道大盘';
      document.body.classList.add('board-open');
    } else if (!peek) pinBoard();
    render();
    if (focusKey) scrollToLane(focusKey);
  }

  /** 临时展开的大盘固定住：从这一刻起它和点开的一样。 */
  function pinBoard() {
    clearTimeout(leaveTimer);
    if (!boardOpen || boardPinned) return;
    boardPinned = true;
    tracks.dataset.pin = '1';
    closeSheet();
    onOpen('board');
    render();
  }

  function closeBoard() {
    clearTimeout(peekTimer);
    clearTimeout(leaveTimer);
    if (!boardOpen) return false;
    boardOpen = false;
    boardPinned = false;
    tracks.dataset.mode = 'dock';
    delete tracks.dataset.pin;
    document.body.classList.remove('board-open');
    islands.apply('tracks');
    render();
    return true;
  }

  /** 鼠标移到岛上（或键盘聚焦）：停一小会儿才展开。窄屏、轨道岛已经在左边开着、岛上正摊着红线问题时不展开。 */
  function wantPeek() {
    clearTimeout(leaveTimer);
    clearTimeout(peekTimer);
    if (boardOpen || shownAsk || islands.narrow() || islands.isOpen('tracks')) return;
    peekTimer = setTimeout(() => {
      if (boardOpen || shownAsk || islands.isOpen('tracks')) return;
      if (pulseMain.matches(':hover') || document.activeElement === pulseMain) openBoard(null, { peek: true });
    }, PEEK_IN_MS);
  }
  function cancelPeek() {
    clearTimeout(peekTimer);
  }
  /** 鼠标离开岛或大盘：过一会儿收回（又回来了、已经固定了、正在里面打字就不收）。 */
  function wantLeave() {
    clearTimeout(peekTimer);
    clearTimeout(leaveTimer);
    if (!boardOpen || boardPinned) return;
    leaveTimer = setTimeout(() => {
      if (!boardOpen || boardPinned) return;
      if (pulse.matches(':hover') || tracks.matches(':hover') || document.activeElement === pulseMain) return;
      if (tracks.contains(document.activeElement)) {
        pinBoard();
        return;
      }
      closeBoard();
    }, PEEK_OUT_MS);
  }

  function scrollToLane(key) {
    requestAnimationFrame(() => {
      const el = body.querySelector(`[data-lane="${CSS.escape(key)}"]`);
      if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
    });
  }

  /** 把某个项目的那一行摊开给你看：左边的岛开着就在岛里，否则开大盘（临时展开着的就固定住）。 */
  function reveal(key) {
    if (key) openKeys.add(key);
    if (boardOpen && !boardPinned) pinBoard();
    if (visible()) {
      render();
      if (key) scrollToLane(key);
    } else openBoard(key);
  }

  function goYou() {
    const hit = board.projects.find((p) => p.asks.some((a) => !ui.pendingAsks.has(String(a.id)))) || board.projects.find((p) => p.gates.some(gateWaitsUser));
    if (hit) {
      reveal(hit.key);
      return;
    }
    const todo = getTodo();
    if (todoWait() && todo) todo.open();
    else toast('现在没有等你的事');
  }

  // ---------- 动作 ----------
  function answer(askId) {
    const hit = findAsk(askId);
    if (!hit) return;
    const { p, a } = hit;
    const typed = str(ui.drafts.get(`note:${a.id}`)).trim();
    const option = a.options.length ? ui.picks.get(String(a.id)) : typed;
    if (!option) {
      toast(a.options.length ? '先选一个选项' : '先写下你的决定');
      return;
    }
    const note = a.options.length ? typed : '';
    send('answer', note ? { ask: a.id, option, note } : { ask: a.id, option }, {
      isDemo: p.demo, lock: `answer:${a.id}`, okText: '已提交：引擎下一拍叫醒主管，由它记进项目文档并照做', retry: () => answer(askId),
      onOk: () => {
        ui.pendingAsks.set(String(a.id), { option, note, at: Date.now() });
        ui.drafts.delete(`note:${a.id}`);
        ui.picks.delete(String(a.id));
      },
    });
  }

  function veto(decisionId) {
    const hit = findDecision(decisionId);
    if (!hit) return;
    const note = str(ui.drafts.get(`veto:${hit.d.id}`)).trim();
    if (!note) {
      toast('否决要写一句为什么');
      return;
    }
    send('veto', { decision: hit.d.id, note }, {
      isDemo: hit.p.demo, lock: `veto:${hit.d.id}`, okText: '否决已提交：引擎下一拍叫醒主管照着改', retry: () => veto(decisionId),
      onOk: () => {
        ui.pendingVetos.set(String(hit.d.id), Date.now());
        ui.drafts.delete(`veto:${hit.d.id}`);
        ui.vetoOpen = null;
      },
    });
  }

  function say(key) {
    const p = findProject(key);
    const text = str(ui.drafts.get(`say:${key}`)).trim();
    if (!p || !text) return;
    send('say', { key, text }, {
      isDemo: p.demo, lock: `say:${key}`, okText: '留话已送到：引擎下一拍叫醒主管', retry: () => say(key),
      onOk: () => ui.drafts.delete(`say:${key}`),
    });
  }

  function wake(key) {
    const p = findProject(key);
    if (!p) return;
    send('wake', { key, reason: '小镇里点的“现在叫醒”' }, { isDemo: p.demo, lock: `wake:${key}`, okText: '已叫醒：引擎下一拍起一轮', retry: () => wake(key) });
  }

  function pause(key, on) {
    if (key === 'all') {
      if (on && !window.confirm('全部暂停：所有项目不再起新的一轮，在跑的那一轮会跑完。服务器上的作业不归它管。确定？')) return;
      const isDemo = !realEnabled && lastDemo;
      send('pause', { key: 'all', on }, {
        isDemo, lock: 'pause:all', okText: on ? '全部暂停了' : '全部恢复了', retry: () => pause(key, on),
        onOk: (res) => { pausingAll = { on: typeof res.paused === 'boolean' ? res.paused : on, at: Date.now() }; },
      });
      return;
    }
    const p = findProject(key);
    if (!p) return;
    send('pause', { key, on }, {
      isDemo: p.demo, lock: `pause:${key}`, okText: on ? `${p.short} 暂停了：在跑的这一轮会跑完` : `${p.short} 恢复了`, retry: () => pause(key, on),
      onOk: (res) => ui.pausing.set(key, { on: typeof res.paused === 'boolean' ? res.paused : on, at: Date.now() }),
    });
  }

  // ---------- 单子：今日摘要、授权书 ----------
  function showSheet() {
    if (!sheetEl) return;
    const wasHidden = sheetEl.hidden;
    sheetEl.hidden = false;
    sheetEl.dataset.mode = sheet.mode;
    if (wasHidden) onOpen('sheet');
    renderSheet();
  }

  function closeSheet() {
    if (!sheet) return false;
    sheet = null;
    sheetSeq++;
    clearTimeout(sheetTimer);
    if (sheetEl) sheetEl.hidden = true;
    return true;
  }

  function renderSheet() {
    if (!sheet || !sheetEl) return;
    const sheetBody = $('ap-sheet-body');
    const now = Date.now();
    if (sheet.mode === 'digest') {
      setHtml($('ap-sheet-title'), `<span class="ctl-icon">${icon('receipt')}</span>今日摘要`);
      $('ap-sheet-sub').textContent = '引擎每天写一份：做了什么、AI 自定了什么、哪里等你；右边是最近 30 轮';
      const pf = getPf();
      const names = (key) => {
        const p = findProject(key) || arr(obj(pf).projects).find((x) => x && x.key === key);
        return { short: p ? p.short : key, color: laneColor(key, pf) };
      };
      setHtml(sheetBody, digestHtml(sheet.data, { names, now }));
      return;
    }
    const p = findProject(sheet.key);
    setHtml($('ap-sheet-title'), `<span class="ctl-icon">${icon('seal')}</span>授权书 · ${esc(p ? p.name : sheet.key)}`);
    $('ap-sheet-sub').textContent = p ? `${MODES[p.mode].label}：${MODES[p.mode].blurb}` : '';
    if (typingIn(sheetBody)) return;
    setHtml(sheetBody, charterHtml(sheet.data, { draft: str(ui.drafts.get(`sign:${sheet.key}`)), busy: !!sheet.busy, now, pairHtml: pairing.html('签字要配对。') }));
  }

  function openDigest() {
    closeBoard();
    sheet = { mode: 'digest', date: null, data: { loading: true, isToday: true, date: todayStr(), turns: [] } };
    showSheet();
    loadDigest();
  }

  async function loadDigest() {
    if (!sheet || sheet.mode !== 'digest') return;
    const mine = ++sheetSeq;
    const cur = sheet;
    clearTimeout(sheetTimer);
    const date = cur.date || todayStr();
    const isToday = date === todayStr();
    const keep = { turns: arr(cur.data.turns), date, isToday };
    try {
      if (lastDemo && !realEnabled) {
        const d = demo.digest(Date.now());
        cur.data = { ...keep, text: isToday ? d.text : '', turns: normalizeTurns(d.turns), demo: true };
      } else if (!cur.date) {
        const res = obj(await api('/api/autopilot'));
        if (mine !== sheetSeq) return;
        const dg = obj(res.digest);
        cur.data = { ...keep, date: str(dg.date) || date, isToday: !dg.date || str(dg.date) === todayStr(), text: str(dg.text), turns: normalizeTurns(res.turns) };
      } else {
        const res = obj(await api(`/api/autopilot/digest?date=${encodeURIComponent(date)}`));
        if (mine !== sheetSeq) return;
        cur.data = { ...keep, text: str(res.text) };
      }
    } catch (err) {
      if (mine !== sheetSeq) return;
      cur.data = { ...keep, text: '', error: err.kind === 'missing' ? MISSING_TEXT : err.message };
    }
    if (sheet !== cur) return;
    renderSheet();
    if (cur.data.isToday && !cur.data.error) sheetTimer = setTimeout(() => { if (sheet === cur && !document.hidden) loadDigest(); }, SHEET_REFRESH_MS);
  }

  function openCharter(key) {
    if (!key) return;
    closeBoard();
    sheet = { mode: 'charter', key, data: { loading: true, key }, busy: false };
    showSheet();
    loadCharter();
  }

  async function loadCharter() {
    if (!sheet || sheet.mode !== 'charter') return;
    const mine = ++sheetSeq;
    const cur = sheet;
    const p = findProject(cur.key);
    try {
      const res = p && p.demo ? obj(demo.charter(cur.key)) : obj(await api(`/api/autopilot/charter?key=${encodeURIComponent(cur.key)}`));
      if (mine !== sheetSeq) return;
      cur.data = {
        key: str(res.key) || cur.key, text: str(res.text), signed: res.signed === true, signed_ms: parseLocalIso(res.signed_at),
        sha256: str(res.sha256), problem: res.problem ? str(res.problem) : '', demo: res.demo === true,
        can_sign: typeof res.can_sign === 'boolean' ? res.can_sign : null, redacted: res.redacted === true,
        // 迁移做没做：授权书接口说了算；它没说就看看板
        migrated: typeof res.migrated === 'boolean' ? res.migrated : (board.enabled ? board.engine.migrated : null),
      };
      ui.charters.set(cur.key, { signed_ms: cur.data.signed_ms, sha256: cur.data.sha256 });
    } catch (err) {
      if (mine !== sheetSeq) return;
      cur.data = { key: cur.key, error: err.kind === 'missing' ? MISSING_TEXT : err.message };
    }
    if (sheet !== cur) return;
    $('ap-sheet-body')._html = null;
    renderSheet();
    render();
  }

  /** 点开一行时顺便问一下签字时间（只读；问不到就不显示）。 */
  async function peekCharter(key) {
    const p = findProject(key);
    if (!p || !p.signed || ui.charters.has(key)) return;
    ui.charters.set(key, { signed_ms: null, sha256: '' });
    try {
      const res = p.demo ? obj(demo.charter(key)) : obj(await api(`/api/autopilot/charter?key=${encodeURIComponent(key)}`));
      ui.charters.set(key, { signed_ms: parseLocalIso(res.signed_at), sha256: str(res.sha256) });
      render();
    } catch { /* 接口还没接上：只写“已签字”，不写时间 */ }
  }

  async function sign(key) {
    if (!sheet || sheet.mode !== 'charter' || sheet.key !== key || sheet.busy) return;
    const cur = sheet;
    const confirm = str(ui.drafts.get(`sign:${key}`)).trim();
    if (confirm !== str(cur.data.key) || !cur.data.sha256 || cur.data.migrated === false || cur.data.can_sign === false) return;
    cur.busy = true;
    $('ap-sheet-body')._html = null;
    if (document.activeElement && sheetEl.contains(document.activeElement)) document.activeElement.blur();
    renderSheet();
    const ok = await send('sign', { key, confirm, sha256: cur.data.sha256 }, {
      isDemo: cur.data.demo === true, lock: `sign:${key}`, okText: '签好了：引擎下一拍给这个项目开车道', retry: () => sign(key),
      onOk: () => ui.drafts.delete(`sign:${key}`),
    });
    cur.busy = false;
    if (sheet !== cur) return;
    if (ok) {
      ui.charters.delete(key);
      refreshCharters(true);
      await loadCharter();
    } else {
      $('ap-sheet-body')._html = null;
      renderSheet();
    }
  }

  // ---------- 事件 ----------
  function toggleLane(key) {
    if (openKeys.has(key)) openKeys.delete(key);
    else {
      openKeys.add(key);
      peekCharter(key);
    }
    render();
  }

  /** 点了红线问题的一个选项（轨道岛那一行里的，或者灵动岛上的）：选中，再点一下取消。处理了返回 true。 */
  function onPickClick(el) {
    const pick = el.closest('[data-ap-pick]');
    if (!pick) return false;
    const hit = findAsk(pick.dataset.apPick);
    if (hit) {
      const option = hit.a.options[Number(pick.dataset.opt)];
      const id = String(hit.a.id);
      if (ui.picks.get(id) === option) ui.picks.delete(id);
      else ui.picks.set(id, option);
      render();
    }
    return true;
  }

  /** 灵动岛上的点击：红线问题的选项和“提交回答”（和轨道岛同一个 answer）、就地配对、先收起、去那一行；其余的是开合大盘。 */
  function onPulseClick(e) {
    const el = e.target;
    if (!el.closest) return;
    if (el.closest('#pulse-you')) {
      goYou();
      return;
    }
    if (el.closest('#pulse-ask')) {
      if (pairing.onClick(el)) return;
      if (onPickClick(el)) return;
      const go = el.closest('[data-ap-answer]');
      if (go) {
        answer(go.dataset.apAnswer);
        return;
      }
      const later = el.closest('[data-island-later]');
      if (later) {
        ui.later.add(String(later.dataset.islandLater));
        render();
        return;
      }
      const more = el.closest('[data-island-more]');
      if (more) reveal(more.dataset.islandMore);
      return;
    }
    if (el.closest('#pulse-main')) {
      if (!boardOpen) openBoard();
      else if (boardPinned) closeBoard();
      else pinBoard();
    }
  }

  function onTracksClick(e) {
    const el = e.target;
    if (!el.closest) return;
    if (el.closest('#tracks-toggle')) {
      if (boardOpen) closeBoard();
      else {
        islands.toggle('tracks');
        render();
      }
      return;
    }
    if (pairing.onClick(el)) return;
    if (onPickClick(el)) return;
    const act = el.closest('[data-ap-answer], [data-ap-veto-open], [data-ap-veto-cancel], [data-ap-veto], [data-ap-say], [data-ap-wake], [data-ap-pause], [data-ap-digest], [data-ap-charter], [data-ap-view]');
    if (act) {
      const d = act.dataset;
      if ('apAnswer' in d) answer(d.apAnswer);
      else if ('apVetoOpen' in d) {
        ui.vetoOpen = d.apVetoOpen;
        render();
        setTimeout(() => body.querySelector(`[data-ap-draft="veto:${CSS.escape(d.apVetoOpen)}"]`)?.focus(), 30);
      } else if ('apVetoCancel' in d) {
        ui.vetoOpen = null;
        render();
      } else if ('apVeto' in d) veto(d.apVeto);
      else if ('apSay' in d) say(d.apSay);
      else if ('apWake' in d) wake(d.apWake);
      else if ('apPause' in d) pause(d.apPause, act.getAttribute('aria-checked') !== 'true');
      else if ('apDigest' in d) openDigest();
      else if ('apCharter' in d) openCharter(d.apCharter);
      else if ('apView' in d) {
        closeBoard();
        onView(d.apView);
      }
      return;
    }
    if (el.closest('button, a, input, textarea, select, summary, .ap-detail, .cmd')) return; // 别的按钮交给 #hud 上的委托
    const row = el.closest('[data-ap-row]');
    if (row) toggleLane(row.dataset.apRow);
  }

  function onInput(e) {
    const el = e.target;
    if (!el.matches || !el.matches('[data-ap-draft]')) return;
    const key = el.dataset.apDraft;
    ui.drafts.set(key, el.value);
    if (el.tagName === 'TEXTAREA') grow(el);
    const [kind, id] = [key.slice(0, key.indexOf(':')), key.slice(key.indexOf(':') + 1)];
    const root = el.closest('.ap-lane, .ap-charter') || document;
    const has = !!el.value.trim();
    if (kind === 'veto') {
      const b = root.querySelector(`[data-ap-veto="${CSS.escape(id)}"]`);
      if (b) b.disabled = !has;
    } else if (kind === 'say') {
      const b = root.querySelector(`[data-ap-say="${CSS.escape(id)}"]`);
      if (b) b.disabled = !has;
    } else if (kind === 'note') {
      const hit = findAsk(id);
      const b = root.querySelector(`[data-ap-answer="${CSS.escape(id)}"]`);
      if (hit && b && !hit.a.options.length) b.disabled = !has;
    } else if (kind === 'sign') {
      const b = root.querySelector(`[data-ap-sign="${CSS.escape(id)}"]`);
      if (b && sheet && sheet.mode === 'charter') b.disabled = el.value.trim() !== str(sheet.data.key) || !sheet.data.sha256;
    }
  }

  function onKeydown(e) {
    if (pairing.onKeydown(e)) return;
    const el = e.target;
    if (!el.matches) return;
    if (el.matches('[data-ap-row]') && (e.key === 'Enter' || e.key === ' ')) {
      e.preventDefault();
      toggleLane(el.dataset.apRow);
      return;
    }
    if (e.key !== 'Enter' || e.isComposing || !el.matches('[data-ap-draft]')) return;
    const key = el.dataset.apDraft;
    const id = key.slice(key.indexOf(':') + 1);
    if (key.startsWith('note:')) {
      if (!(e.metaKey || e.ctrlKey)) return; // 多行的框里回车是换行，⌘/Ctrl + 回车才提交
      e.preventDefault();
      el.blur();
      answer(id);
      return;
    }
    e.preventDefault();
    el.blur(); // 先离开输入框，结果才画得上去
    if (key.startsWith('veto:')) veto(id);
    else if (key.startsWith('say:')) say(id);
    else if (key.startsWith('sign:')) sign(id);
  }

  tracks.addEventListener('click', onTracksClick);
  tracks.addEventListener('input', onInput);
  tracks.addEventListener('keydown', onKeydown);
  tracks.addEventListener('focusout', () => setTimeout(render, 0)); // 打完字离开：把攒着没画的画上
  tracks.addEventListener('toggle', (e) => {
    if (e.target.matches && e.target.matches('.ap-off')) offTouched = true;
  }, true);

  pulse.addEventListener('click', onPulseClick);
  pulse.addEventListener('keydown', (e) => { pairing.onKeydown(e); });
  // 鼠标移上来展开、移开收回（触屏没有悬停：点一下就是固定）；键盘 Tab 到岛上也展开
  pulseMain.addEventListener('pointerenter', (e) => { if (e.pointerType !== 'touch') wantPeek(); });
  pulseMain.addEventListener('focus', () => { if (pulseMain.matches(':focus-visible')) wantPeek(); });
  pulseMain.addEventListener('blur', wantLeave);
  pulse.addEventListener('pointerleave', wantLeave);
  tracks.addEventListener('pointerenter', () => clearTimeout(leaveTimer));
  tracks.addEventListener('pointerleave', wantLeave);
  // 在临时展开的大盘里点了一下、或者焦点进去了：固定住
  tracks.addEventListener('pointerdown', () => { if (boardOpen && !boardPinned) pinBoard(); });
  tracks.addEventListener('focusin', () => { if (boardOpen && !boardPinned) pinBoard(); });
  // 大盘开着时点一下小镇，收回去
  document.addEventListener('pointerdown', (e) => {
    if (boardOpen && e.target.closest && e.target.closest('#town')) closeBoard();
  });

  if (sheetEl) {
    sheetEl.addEventListener('click', (e) => {
      const el = e.target;
      if (!el.closest) return;
      if (el.closest('#ap-sheet-close')) {
        closeSheet();
        return;
      }
      if (el.closest('#ap-sheet-refresh')) {
        if (sheet && sheet.mode === 'digest') loadDigest();
        else loadCharter();
        return;
      }
      if (pairing.onClick(el)) return;
      const day = el.closest('[data-ap-day]');
      if (day && sheet && sheet.mode === 'digest') {
        const next = shiftDay(sheet.data.date || todayStr(), Number(day.dataset.apDay));
        if (next > todayStr()) return;
        sheet.date = next === todayStr() ? null : next;
        sheet.data = { ...sheet.data, date: next, isToday: next === todayStr(), loading: true, text: '', error: null };
        renderSheet();
        loadDigest();
        return;
      }
      const signBtn = el.closest('[data-ap-sign]');
      if (signBtn) sign(signBtn.dataset.apSign);
    });
    sheetEl.addEventListener('input', onInput);
    sheetEl.addEventListener('keydown', onKeydown);
    sheetEl.addEventListener('focusout', () => setTimeout(renderSheet, 0));
  }

  // ---------- 给 hud/index.js 的钩子 ----------
  function everySecond() {
    if (visible()) tickTimers();
    rotateNow();
    renderPulse(); // 待办的件数、挂起到点了、别的面板开合：这些不跟着 /api/state 变
    tickTimers(Date.now(), pulse);
  }

  /** Esc：先关单子，再关大盘。处理了返回 true。 */
  function closeTop() {
    return closeSheet() || closeBoard();
  }

  /** 别的面板要开了：把单子和大盘都收起来。 */
  function closeSurfaces(except = null) {
    let any = false;
    if (except !== 'sheet') any = closeSheet() || any;
    if (except !== 'board') any = closeBoard() || any;
    if (except !== 'board') setTimeout(renderPulse, 0); // 别的面板开了：岛上摊着的红线问题收成一行，不和它叠在一起
    return any;
  }

  /** 网址参数 ap=：1 或 board 开大盘；board:<项目> 开大盘并摊开那一行；<项目> 摊开那一行；digest 今日摘要；charter:<项目> 授权书。 */
  function openFromParam(value) {
    const v = str(value).trim();
    if (!v) return;
    if (v === '1' || v === 'board') openBoard();
    else if (v.startsWith('board:')) {
      peekCharter(v.slice(6));
      openBoard(v.slice(6));
    } else if (v === 'digest') openDigest();
    else if (v.startsWith('charter:')) openCharter(v.slice(8));
    else reveal(v);
  }

  render();

  return {
    update, everySecond, closeTop, closeSurfaces, openBoard, openDigest, openCharter, reveal, openFromParam,
    isBoardOpen: () => boardOpen,
  };
}
