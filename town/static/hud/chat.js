/**
 * hud/chat.js —— 对话亭：在小镇里直接和 Codex 对话，按项目分房间（接口约定 C）。
 *
 * - 令牌从 <meta name="town-token"> 读（服务器返回页面时替换 __TOWN_TOKEN__），所有 /api/chat/* 请求带 X-Town-Token。
 * - 流式输出用 fetch 读 text/event-stream（EventSource 带不了请求头）；断线后用 after=<最后的 seq> 续上；
 *   页面刷新后，从 localStorage 记下的进行中作业续上。
 * - 记住上次选的房间、模型、推理强度、ultracode（localStorage，读写都不抛错）；
 *   权限档不记：每次打开页面都回到“只读”，选“可改项目文件”要再确认一次。
 * - 显示每轮花费和今天的对话总花费；推理强度 max 或开 ultracode 时提示很耗额度。
 * - 服务器没开对话功能、令牌无效、直接打开静态文件（没有令牌）时，给出清楚的提示。
 * - 给待办（hud/todo.js）用：openConversationIn(房间, 对话) 打开一段对话并接上还在回答的那一轮；
 *   openTodoTerminal(房间, 请求) 打开这个项目专门处理待办的 Codex 终端；
 *   openDraft(房间, 草稿) 开一段新对话、把草稿填进输入框，不自动发。待办回复那几轮的权限档是“记录决定（只改 docs/）”。
 * - 完整模式（服务器的 config.full；部件在 hud/chatfull.js）：选它要先配对这个浏览器（系统弹窗里的 6 位数）、
 *   看一遍这个房间的清单并同意；要确认的操作变成钉在输入框上方的确认卡；在跑时“发送”变“插话”，停止分两种；
 *   模式（自动 / 每步都问 / 自动接受改文件 / 只做计划）每次打开页面都回到“自动”，在跑的那一轮显示服务器上的模式。
 *   所有房间在等你确认的个数显示在“对话”按钮的角标和页面标题上。
 */

import {
  esc, icon, arr, obj, str, toNumber, storageGet, storageSet, parseLocalIso, fmtWhen, fmtUsd, fmtDuration, sameLocalDay, redact,
} from './util.js';
import { renderMarkdown } from './markdown.js';
import { buildAskCard, consentBody, el, MODE_LABELS, MODE_HELP } from './chatfull.js';
import { createTerminalPane } from './chatterm.js';

const TOKEN_PLACEHOLDER = '__TOWN_TOKEN__';
const PREFS_KEY = 'chat-prefs'; // 模型和推理强度不记：用户 11-06 要“一打开就调成 Opus 5.5 Max”，默认值在服务器（chat.TOWN_MODEL、TOWN_EFFORT）；页面上改了只管这一次打开
const ACTIVE_KEY = 'chat-active';
const FULL_ROOMS_KEY = 'chat-full-rooms'; // 这个浏览器里"这个房间以后直接用完整模式"的房间（只是省一次确认框，服务器另有同意记录）
const FALLBACK_LIMITS = { max_concurrent: 2, timeout_min: 30, max_message_chars: 20000 };
const EFFORT_NOTES = { low: '省额度', medium: '', high: '', xhigh: '', max: '很耗额度' };
const STARTERS = ['这个项目现在卡在哪？下一步最该做什么？', '把最近两天的进展和还没定的事列一下。', '有哪些结论还只是单种子或暂判，不能当成通过？'];

class ChatError extends Error {
  constructor(kind, message, status = 0, data = null) {
    super(message || kind);
    this.kind = kind;
    this.status = status;
    this.code = data && typeof data.code === 'string' ? data.code : null;
    this.data = data || {};
  }
}

export function readToken() {
  try {
    const el = document.querySelector('meta[name="town-token"]');
    const v = el ? String(el.getAttribute('content') || '').trim() : '';
    // 只认“没替换的占位符”；令牌本身是十六进制，不会含下划线
    if (!v || v === TOKEN_PLACEHOLDER || /^__[A-Z_]*__$/.test(v)) return null;
    return v;
  } catch {
    return null;
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
/** 花费：不到 0.1 美元时多给一位小数（haiku 一轮常常只有 $0.002，两位小数会显示成 $0.00）。 */
const smallUsd = (x) => { const v = toNumber(x); return fmtUsd(v, v != null && v > 0 && v < 0.1 ? 3 : 2); };

/** 解析一段 SSE（"data: {...}" 若干行），返回事件对象；注释行和空行忽略。 */
export function parseSseChunk(chunk) {
  const data = [];
  for (const line of String(chunk).split('\n')) {
    if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
  }
  if (!data.length) return null;
  try {
    const ev = JSON.parse(data.join('\n'));
    return ev && typeof ev === 'object' ? ev : null;
  } catch {
    return null;
  }
}

/**
 * 一张确认卡关掉时（ask_closed）该在对话里显示成什么。纯函数，好单测（评审复核 REG-RELOAD-LABEL）。
 * rec：answeringHere 里这张卡的状态（'won'/'clicking'/'lost' 或 undefined）；openedLiveHere：这张卡是不是
 * 本标签页这次打开期间当场见到的（刷新后重放的卡见不到 live 的 ask 事件，所以是 false）。
 * - 本标签页点的（won/clicking），或刷新后重放、本就是在这里答的：显示成 act（带出处），和回合结束后历史里一样。
 * - 本标签页当场见到、却不是自己点的、又被 you 关掉：才是真的"别的标签页先答了"。
 */
export function askClosedLabel(ev, rec, openedLiveHere) {
  const mine = ev.by === 'you' && (rec === 'won' || rec === 'clicking');
  const replayedMine = ev.by === 'you' && !openedLiveHere && !mine && rec !== 'lost';
  const asAct = mine || replayedMine;
  let text;
  let type = 'note';
  let tone = '';
  if (rec === 'lost') { text = `别的标签页先答了：${ev.summary}`; tone = 'warn'; }
  else if (asAct) { text = ev.summary; type = 'act'; }
  else if (ev.outcome === 'timeout') text = `等你太久，替你拒绝了：${ev.summary}`;
  else if (ev.by === 'you') text = `（在别的标签页答过了）${ev.summary}`;
  else if (ev.by === 'target_changed') { text = `链接被换过，小镇替你拒绝了：${ev.summary}`; tone = 'warn'; }
  else if (ev.by === 'cli' || ev.by === 'stop') text = `Codex 停下了，这个确认作废：${ev.summary}`;
  else text = `这个确认作废了：${ev.summary}`;
  return { type, text, cite: asAct ? (ev.cite || null) : null, act_id: asAct ? (ev.act_id || null) : null, tone };
}

/** 把一个流事件并进一条助手消息（就地修改）。返回 true 表示这一轮结束了。 */
export function applyChatEvent(msg, ev) {
  const t = ev.type;
  if (t === 'start') {
    for (const k of ['model', 'effort', 'profile']) if (ev[k] != null) msg[k] = str(ev[k]);
    if (ev.ultracode != null) msg.ultracode = ev.ultracode === true;
  } else if (t === 'text') {
    const text = str(ev.text);
    const last = msg.parts[msg.parts.length - 1];
    if (last && last.type === 'text') last.text += text;
    else msg.parts.push({ type: 'text', text });
  } else if (t === 'tool') {
    const item = { name: str(ev.name || '工具'), detail: str(ev.detail), error: ev.error === true };
    const last = msg.parts[msg.parts.length - 1];
    if (last && last.type === 'tools') last.items.push(item);
    else msg.parts.push({ type: 'tools', items: [item] });
  } else if (t === 'result') {
    msg.cost_usd = toNumber(ev.cost_usd);
    msg.duration_ms = toNumber(ev.duration_ms);
    msg.is_error = ev.is_error === true;
    msg.denials = toNumber(ev.permission_denials);
  } else if (t === 'error') {
    msg.error = str(ev.message || '出错了');
  } else if (t === 'note' || t === 'act') {
    if (ev.act_id && msg.parts.some((p) => p.act_id === ev.act_id)) return false;
    msg.parts.push({ type: t, text: str(ev.text), cite: ev.cite ? str(ev.cite) : null, act_id: ev.act_id || null, tone: ev.tone || '' });
  } else if (t === 'end') {
    // status：done / error / cancelled / timeout（服务器在 error 事件里已经给了出错原因）
    msg.status = ev.status ? str(ev.status) : msg.status || null;
    if (msg.status === 'cancelled') msg.stopped = true;
    if (msg.status === 'timeout') msg.timedOut = true;
    return true;
  }
  return false;
}

/** 服务器存下来的一条消息 → 本地的消息对象（工具调用放在文字前面）。 */
function fromStored(m) {
  const x = obj(m);
  if (x.role === 'act' || x.role === 'note') {
    return { role: x.role, at: parseLocalIso(x.at), text: str(x.summary || x.text), words: x.role === 'act' ? str(x.text) : '', cite: x.cite ? str(x.cite) : null, act: str(x.act), parts: [] };
  }
  const role = x.role === 'user' ? 'user' : 'assistant';
  const status = x.status ? str(x.status) : null;
  const msg = {
    role, at: parseLocalIso(x.at), model: x.model ? str(x.model) : null, effort: x.effort ? str(x.effort) : null,
    profile: x.profile ? str(x.profile) : null, ultracode: x.ultracode === true,
    cost_usd: toNumber(x.cost_usd), duration_ms: toNumber(x.duration_ms), is_error: x.is_error === true && status !== 'cancelled', error: x.error ? str(x.error) : null,
    status, stopped: status === 'cancelled', timedOut: status === 'timeout', denials: toNumber(x.permission_denials),
    parts: [], text: role === 'user' ? str(x.text) : '', cite: x.cite ? str(x.cite) : null,
    recorded: x.recorded ? str(x.recorded) : null, via: x.via === 'terminal' || x.via === 'hub' ? x.via : null,
  };
  if (role === 'assistant') {
    const tools = arr(x.tools).map((t) => (typeof t === 'string' ? { name: t, detail: '', error: false } : { name: str(obj(t).name || '工具'), detail: str(obj(t).detail), error: obj(t).error === true }));
    if (tools.length) msg.parts.push({ type: 'tools', items: tools });
    if (str(x.text)) msg.parts.push({ type: 'text', text: str(x.text) });
  }
  return msg;
}

function newAssistant(sel) {
  return { role: 'assistant', at: Date.now(), model: sel.model, effort: sel.effort, profile: sel.profile, ultracode: sel.ultracode, parts: [], cost_usd: null, duration_ms: null, is_error: false, error: null, streaming: true };
}

export function createChat({ toast = () => {}, debug = () => {}, onState = () => {}, onJob = () => {}, onOpen = () => {} } = {}) {
  const root = document.getElementById('chat');
  const token = readToken();
  let built = false;
  let open = false;

  let config = null;
  let status = token ? 'idle' : 'notoken'; // idle | loading | ok | disabled | notoken | forbidden | missing | offline | error
  let statusText = '';

  const saved = obj(storageGet(PREFS_KEY, {}));
  const sel = {
    room: str(saved.room) || null,
    model: null,
    effort: null,
    ultracode: saved.ultracode === true,
    termTool: saved.termTool === 'codex' ? 'codex' : 'claude', // 终端开 Codex 工作流还是原生 Codex：记住上次用的
    profile: 'readonly',
    mode: 'manual', // 完整模式下一轮的模式：进完整模式时设成 defaultMode()，"自动接受改文件"从不记住
  };
  const cards = new Map(); // ask_id → {ask, view, job}：钉在输入框上方的确认卡
  const answeringHere = new Map(); // ask_id → 这个标签页答这张卡时拿到的 act_id（没答上是 null）：用来认出"别的标签页先答了"
  const liveAsks = new Set(); // 这个标签页这次打开期间当场见到（没被重放成 closed）的卡：区分"刷新后重放"和"真的别的标签页答的"（评审复核 REG-RELOAD-LABEL）
  let pending = { count: 0, by_room: {}, items: [] };
  let pendingSeen = new Set();
  let pendingTimer = null;
  const baseTitle = document.title;

  const lists = new Map(); // room → {items, at, error}
  const viewed = new Map(); // room → 正在看的对话（本次打开页面期间）
  let conv = null; // {id, room, title, messages, loaded}
  const jobs = new Map(); // job_id → job
  let todayCost = null;
  let todayTurns = null;
  let todayAt = 0;
  let serverToday = false; // 服务器给了 today（新版 chat.py）就用它，不在页面里自己加
  let renderQueued = false;

  // ---------- 请求 ----------
  async function api(path, { method = 'GET', body = null, signal } = {}) {
    if (!token) throw new ChatError('notoken', '没有令牌');
    let res;
    try {
      res = await fetch(path, {
        method, cache: 'no-store', signal, credentials: 'same-origin',
        headers: body ? { 'X-Town-Token': token, 'Content-Type': 'application/json' } : { 'X-Town-Token': token },
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch (err) {
      if (err && err.name === 'AbortError') throw err;
      throw new ChatError('offline', '连不上小镇服务器');
    }
    let data = null;
    try {
      data = await res.json();
    } catch { /* 不是 JSON */ }
    if (res.status === 403 && data && data.code === 'need_pairing') throw new ChatError('unpaired', data.error || '这个浏览器还没配对', 403, data);
    if (res.status === 403) throw new ChatError('forbidden', (data && (data.error || data.message)) || '令牌无效', 403, data);
    if (!res.ok) throw new ChatError(res.status === 404 && !(data && data.code) ? 'missing' : 'http', (data && (data.error || data.message)) || `服务器返回 ${res.status}`, res.status, data);
    return data;
  }

  function setStatus(kind, text = '') {
    status = kind;
    statusText = text;
    if (built) renderState();
    onState();
  }

  let configPromise = null;
  function loadConfig(force = false) {
    if (!token) {
      setStatus('notoken');
      return Promise.resolve(false);
    }
    if (config && status === 'ok' && !force) return Promise.resolve(true);
    if (!configPromise) configPromise = fetchConfig().finally(() => { configPromise = null; });
    return configPromise;
  }

  async function fetchConfig() {
    setStatus('loading');
    try {
      const c = await api('/api/chat/config');
      if (!c || c.enabled !== true) {
        config = null; // 只认开着的配置；关着时只留原因
        setStatus('disabled', str(c && (c.reason || c.error || c.message)));
        return false;
      }
      config = normalizeConfig(c);
      takeToday(config.today);
      pickDefaults();
      if (config.full && config.full.paired === false) { // 完整模式开着：对话亭的接口都要配对过的浏览器
        setStatus('unpaired');
        if (built) buildOptions();
        return false;
      }
      setStatus('ok');
      if (built) buildOptions();
      startPendingPoll();
      return true;
    } catch (err) {
      const kind = err instanceof ChatError ? err.kind : 'error';
      // 503：服务器那边的对话亭没启用（或正在关闭）
      setStatus(kind === 'http' ? (err.status === 503 ? 'disabled' : 'error') : kind, err.message);
      return false;
    }
  }

  /** 服务器算好的“今天”（本机日期）对话花费：{date, cost_usd, turns}。 */
  function takeToday(today) {
    const t = obj(today);
    const v = toNumber(t.cost_usd);
    if (!Object.hasOwn(t, 'cost_usd')) return false;
    todayCost = v;
    todayTurns = toNumber(t.turns);
    todayAt = Date.now();
    serverToday = true;
    return true;
  }

  function normalizeConfig(c) {
    const models = arr(c.models).map((m) => (typeof m === 'string' ? { id: m, label: m } : { id: str(obj(m).id), label: str(obj(m).label || obj(m).id) })).filter((m) => m.id);
    const efforts = arr(c.efforts).map(str).filter(Boolean);
    const profiles = arr(c.profiles).map((p) => ({ ...obj(p), id: str(obj(p).id), label: str(obj(p).label || obj(p).id) })).filter((p) => p.id);
    // extra：服务器查过的额外目录（项目的资料库 library、总体管理读的家目录 home），只有显示名
    const extra = (r) => arr(obj(r).extra).map((x) => ({ kind: str(obj(x).kind) === 'library' ? 'library' : 'home', label: str(obj(x).label), name: str(obj(x).name) })).filter((x) => x.label);
    const rooms = arr(c.rooms).map((r) => ({ key: str(obj(r).key), name: str(obj(r).name || obj(r).key), cwd_label: str(obj(r).cwd_label), extra: extra(r) })).filter((r) => r.key);
    const limits = { ...FALLBACK_LIMITS };
    for (const k of Object.keys(limits)) if (toNumber(obj(c.limits)[k]) != null) limits[k] = toNumber(obj(c.limits)[k]);
    return { ...c, models, efforts, profiles, rooms, limits, defaults: obj(c.defaults) };
  }

  // ---------- 完整模式 ----------
  const full = () => (config && config.full && typeof config.full === 'object' ? config.full : null);
  const defaultMode = () => ((full() && full().modes) || []).some((m) => m.id === 'auto') ? 'auto' : 'manual';
  const fullRoom = (room) => !!(full() && arr(full().rooms).includes(room));
  const fullRemembered = () => arr(storageGet(FULL_ROOMS_KEY, [])).map(str);
  const fullConsented = (room) => !!(full() && obj(full().consent)[room]);

  /** 换房间、刷新配置以后：完整模式只留在开放了、同意过的房间里；勾过"以后直接用"的房间打开就是完整模式。 */
  function fixProfileForRoom() {
    if (sel.profile === 'full' && (!fullRoom(sel.room) || !full().available || !fullConsented(sel.room))) {
      sel.profile = 'readonly';
      sel.mode = 'manual';
    }
    if (sel.profile === 'readonly' && fullRoom(sel.room) && full().available && full().paired
        && fullRemembered().includes(sel.room) && fullConsented(sel.room)) {
      sel.profile = 'full';
      sel.mode = defaultMode();
    }
  }

  async function askFull() {
    const f = full();
    if (!f || !f.available) {
      toast(f && f.reason ? `完整模式现在不能用：${f.reason}` : '完整模式现在不能用');
      syncSelects();
      return;
    }
    if (!f.paired) {
      setStatus('unpaired');
      return;
    }
    let inv;
    try {
      inv = obj(await api(`/api/chat/inventory?room=${encodeURIComponent(sel.room)}`));
    } catch (err) {
      if (err.kind === 'unpaired') setStatus('unpaired');
      else toast(`读不到这个房间的设置：${err.message}`);
      syncSelects();
      return;
    }
    if (fullRemembered().includes(sel.room) && inv.consented && !inv.changed) {
      enterFull();
      return;
    }
    showConsent(inv);
  }

  function enterFull() {
    sel.profile = 'full';
    sel.mode = defaultMode();
    syncSelects();
    renderAll();
    toast('已开完整模式：要确认的操作会弹到这里由你点');
  }

  function showConsent(inv) {
    const room = roomInfo(sel.room);
    const box = document.getElementById('chat-confirm');
    box.hidden = false;
    box.innerHTML = '';
    const card = el('div', 'chat-confirm-card full-confirm');
    const head = el('div', 'chat-confirm-icon');
    head.innerHTML = icon('terminal');
    card.appendChild(head);
    const title = el('b', '', `「${room ? room.name : sel.room}」开完整模式？`);
    title.id = 'chat-confirm-title';
    card.appendChild(title);
    card.appendChild(consentBody({ room, full: full(), inventory: inv }));
    const remember = el('label', 'full-remember');
    const check = el('input');
    check.type = 'checkbox';
    remember.appendChild(check);
    remember.appendChild(document.createTextNode(' 这个浏览器里，这个房间以后直接用完整模式'));
    card.appendChild(remember);
    const actions = el('div', 'chat-confirm-actions');
    const no = el('button', 'btn ghost', '取消，保持只读');
    no.type = 'button';
    const yes = el('button', 'btn btn-warn', '开完整模式');
    yes.type = 'button';
    actions.appendChild(no);
    actions.appendChild(yes);
    card.appendChild(actions);
    const note = el('div', 'ask-status');
    card.appendChild(note);
    box.appendChild(card);
    const done = () => {
      box.hidden = true;
      box.innerHTML = '';
      syncSelects();
      renderComposer();
    };
    no.addEventListener('click', done);
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('/api/chat/consent', { method: 'POST', body: { room: sel.room, fingerprint: inv.fingerprint } });
      } catch (err) {
        yes.disabled = false;
        if (err.code === 'stale_inventory') { note.textContent = '这个房间的设置刚变过，重新读一遍…'; done(); askFull(); return; }
        if (err.kind === 'unpaired') { done(); setStatus('unpaired'); return; }
        note.textContent = `没记上：${err.message}`;
        return;
      }
      const list = fullRemembered().filter((k) => k !== sel.room);
      if (check.checked) list.push(sel.room);
      storageSet(FULL_ROOMS_KEY, list);
      if (full()) full().consent = { ...obj(full().consent), [sel.room]: { fingerprint: inv.fingerprint } };
      done();
      enterFull();
    });
    setTimeout(() => no.focus(), 30);
    box._cancel = done;
  }

  async function pair(codeInput) {
    const code = str(codeInput).trim();
    const note = document.getElementById('chat-pair-note');
    try {
      if (!code) {
        await api('/api/chat/pair/start', { method: 'POST', body: {} });
        if (note) note.textContent = '屏幕上弹出了一个系统窗口，里面有 6 位数，把它输进上面的框。';
        const input = document.getElementById('chat-pair-code');
        if (input) { input.hidden = false; input.focus(); }
        const go = document.getElementById('chat-pair-go');
        if (go) go.hidden = false;
        return;
      }
      await api('/api/chat/pair/finish', { method: 'POST', body: { code } });
    } catch (err) {
      if (note) note.textContent = err.message;
      return;
    }
    toast('这个浏览器配对好了');
    await loadConfig(true);
    renderAll();
    if (status === 'ok') { refreshList(sel.room); refreshTodayCost(); }
  }

  // ---------- 确认卡 ----------
  function addCard(job, ask) {
    if (cards.has(ask.ask_id)) return;
    // 倒计时用服务器给的绝对时刻（评审 e2e 问题 5）：刷新、新标签页、重放旧流时都对得上，不会从 15:00 重新数
    // parseLocalIso 返回的是毫秒数（不是 Date）
    const dl = ask.deadline_at ? parseLocalIso(ask.deadline_at) : null;
    const a = { ...ask, deadline_local: dl ?? (Date.now() + (toNumber(ask.wait_left_s) ?? 900) * 1000) };
    const view = buildAskCard(a, { onAnswer: (decision, extra) => answerCard(job, a, decision, extra) });
    cards.set(ask.ask_id, { ask: a, view, job });
    renderAsks();
    if (!(open && conv && job.conv === conv)) {
      const room = roomInfo(job.room);
      toast(`${room ? room.name : job.room} · ${a.title || 'Codex 有事等你确认'}`);
    }
  }

  function closeCard(askId) {
    const entry = cards.get(askId);
    if (!entry) return;
    cards.delete(askId);
    entry.view.node.remove();
    renderAsks();
  }

  async function answerCard(job, ask, decision, extra) {
    answeringHere.set(ask.ask_id, 'clicking'); // 记下这个标签页正在答这张卡（评审 e2e 问题 2）
    try {
      await api('/api/chat/answer', { method: 'POST', body: { job_id: job.jobId, ask_id: ask.ask_id, shown_sha256: ask.input_sha256, decision, ...extra } });
      answeringHere.set(ask.ask_id, 'won');
      if (ask.kind === 'plan' && decision === 'approve' && ['auto', 'manual', 'acceptEdits'].includes(extra.then)) {
        sel.mode = extra.then; // 批准计划后下一轮继续用批准时选的模式（和终端一致，评审 e2e 问题 9）
        renderComposer();
      }
      return true;
    } catch (err) {
      const entry = cards.get(ask.ask_id);
      // 别的标签页先答了：标记成 lost，让 ask_closed 来的时候写"别的标签页先答了"，不在这里重复（评审 e2e 问题 2）
      if (err.code === 'already_answered') {
        answeringHere.set(ask.ask_id, 'lost');
        closeCard(ask.ask_id);
        return false;
      }
      const why = err.code === 'gone' ? (err.data.why === 'target_changed' ? '链接被换过，小镇替你拒绝了这一步' : 'Codex 停下了，这个确认作废')
        : err.code === 'stale_view' ? '页面上看到的和要确认的对不上：刷新一下再答'
          : err.kind === 'unpaired' ? '这个浏览器还没配对' : `没答上：${err.message}`;
      if (entry && (err.code === 'gone' || err.code === 'no_ask')) {
        applyChatEvent(job.msg, { type: 'note', text: `${ask.title}：${why}`, tone: err.data.why === 'target_changed' ? 'warn' : '' });
        closeCard(ask.ask_id);
        queueStreamRender();
      } else if (entry) {
        entry.view.fail(why);
      }
      return false;
    }
  }

  function renderAsks() {
    if (!built) return;
    const box = document.getElementById('chat-asks');
    const mine = [...cards.values()].filter((c) => conv && c.job.conv === conv);
    for (const node of [...box.children]) if (!mine.some((c) => c.view.node === node)) node.remove();
    for (const c of mine) if (c.view.node.parentNode !== box) box.appendChild(c.view.node);
    box.hidden = !mine.length;
    root.dataset.asking = mine.length ? '1' : '0';
  }

  // 卡出现以后 600 毫秒内点不了；页面重新可见、得到焦点时重新计（防止正在点别处时卡正好冒出来）
  const relock = () => { for (const c of cards.values()) if (c.view.node._relock) c.view.node._relock(); };
  window.addEventListener('focus', relock);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) relock(); });
  setInterval(() => { for (const c of cards.values()) c.view.refresh(!!(c.job && arr(c.job.background).length)); }, 1000);

  // ---------- 所有房间在等你确认的（角标、标题、提示） ----------
  function startPendingPoll() {
    if (pendingTimer || !full() || !full().paired) return;
    const tick = async () => {
      pendingTimer = setTimeout(tick, document.hidden ? 15000 : 5000);
      try {
        pending = obj(await api('/api/chat/pending'));
      } catch (err) {
        // 服务器重启后令牌变了（403）或配对过期：别一直挂着作废的角标和标题（评审 e2e 问题 7）
        if (err instanceof ChatError && (err.status === 403 || err.kind === 'forbidden' || err.kind === 'unpaired')) {
          pending = { count: 0, by_room: {}, items: [] };
          pendingSeen = new Set();
          syncPendingBadge();
        }
        return;
      }
      const ids = new Set(arr(pending.items).map((x) => x.ask_id));
      for (const item of arr(pending.items)) {
        if (!pendingSeen.has(item.ask_id) && !cards.has(item.ask_id) && !(open && conv && conv.id === item.conversation_id)) {
          toast(`对话亭 · ${item.room_name || item.room}：${item.title}，等你确认`);
        }
      }
      pendingSeen = ids;
      syncPendingBadge();
    };
    tick();
  }

  function syncPendingBadge() {
    const n = toNumber(pending.count) || 0;
    const badge = document.getElementById('chat-badge');
    if (badge) {
      badge.hidden = !n;
      badge.textContent = n ? String(n) : '';
    }
    const btn = document.getElementById('ctl-chat');
    if (btn && n) btn.title = `对话亭：${n} 个确认在等你`;
    document.title = n ? `（${n}）${baseTitle}` : baseTitle;
    if (built && config) {
      for (const opt of document.querySelectorAll('#chat-room option')) {
        const r = roomInfo(opt.value);
        const w = obj(pending.by_room)[opt.value];
        opt.textContent = `${r ? r.name : opt.value}${w ? '（等你）' : ''}`;
      }
    }
    onState();
  }

  function pickDefaults() {
    const d = config.defaults;
    const has = (list, v, key = 'id') => list.some((x) => (typeof x === 'string' ? x : x[key]) === v);
    if (!has(config.rooms, sel.room, 'key')) sel.room = has(config.rooms, 'auto_agent', 'key') ? 'auto_agent' : config.rooms[0]?.key || null;
    if (!has(config.models, sel.model)) sel.model = has(config.models, d.model) ? d.model : config.models[0]?.id || null;
    if (!config.efforts.includes(sel.effort)) sel.effort = config.efforts.includes(d.effort) ? d.effort : config.efforts[0] || null;
    if (!has(config.profiles, sel.profile)) sel.profile = has(config.profiles, 'readonly') ? 'readonly' : config.profiles[0]?.id || null;
    if (typeof d.ultracode === 'boolean' && saved.ultracode == null) sel.ultracode = d.ultracode;
  }

  function savePrefs() {
    storageSet(PREFS_KEY, { room: sel.room, ultracode: sel.ultracode, termTool: sel.termTool });
  }

  // ---------- 骨架 ----------
  function build() {
    if (built || !root) return;
    built = true;
    root.innerHTML = `
      <header class="chat-head">
        <div class="chat-title-row">
          <span class="chat-badge" aria-hidden="true">${icon('chat')}</span>
          <div class="chat-title">
            <span class="chat-kicker">对话亭</span>
            <select id="chat-room" class="chat-room" aria-label="房间"></select>
          </div>
          <button type="button" class="icon-btn chat-hist-btn" id="chat-hist" title="历史对话" aria-label="历史对话" aria-expanded="false">${icon('history')}</button>
          <button type="button" class="icon-btn" id="chat-close" title="关闭（Esc）" aria-label="关闭对话亭">${icon('close')}</button>
        </div>
        <div class="chat-cwd" id="chat-cwd"></div>
        <div class="chat-opts">
          <label class="chat-opt"><span>模型</span><select id="chat-model"></select></label>
          <label class="chat-opt"><span>推理强度</span><select id="chat-effort"></select></label>
          <label class="chat-opt"><span>权限</span><select id="chat-profile"></select></label>
          <button type="button" class="chat-switch" id="chat-ultra" aria-pressed="false" title="让模型在一轮里编排多个 agent 并行干活，很耗额度"><span class="switch" aria-hidden="true"></span><span>ultracode</span></button>
        </div>
        <div class="chat-fullbar" id="chat-fullbar" hidden></div>
      </header>
      <div class="chat-body">
        <aside class="chat-side" id="chat-side" aria-label="这个房间的历史对话">
          <button type="button" class="btn chat-new" id="chat-new">${icon('plus')}<span>新对话</span></button>
          <div class="chat-side-title">历史对话</div>
          <ul class="chat-convs" id="chat-convs"></ul>
        </aside>
        <section class="chat-main">
          <div class="chat-state" id="chat-state" hidden></div>
          <div class="chat-term-bar" id="chat-term-bar" hidden>
            <span id="chat-term-label"></span>
            <button type="button" class="chip-btn" id="chat-term-back">回到对话</button>
            <button type="button" class="chip-btn" id="chat-term-close" title="结束这个终端里的程序">结束</button>
          </div>
          <div class="chat-term" id="chat-term" hidden></div>
          <div class="chat-msgs" id="chat-msgs"></div>
          <div class="chat-asks" id="chat-asks" aria-label="等你确认" hidden></div>
          <form class="chat-composer" id="chat-form" autocomplete="off">
            <div class="chat-warn" id="chat-warn" hidden></div>
            <div class="chat-modebar" id="chat-modebar" role="radiogroup" aria-label="完整模式的模式" hidden>
              ${Object.entries(MODE_LABELS).map(([id, label]) => `<button type="button" role="radio" data-mode="${id}" title="${esc(MODE_HELP[id])}">${esc(label)}</button>`).join('')}
            </div>
            <textarea id="chat-input" rows="2" placeholder="问点什么…（Enter 发送，Shift+Enter 换行）" aria-label="消息"></textarea>
            <div class="chat-foot">
              <span class="chat-meta" id="chat-meta"></span>
              <button type="button" class="btn chat-stop" id="chat-stop" hidden>${icon('stop')}<span>停止</span></button>
              <button type="button" class="btn chat-stop" id="chat-stop-all" hidden title="连后台运行的命令一起停掉">${icon('stop')}<span>全部停掉</span></button>
              <button type="submit" class="btn chat-send" id="chat-send">${icon('send')}<span id="chat-send-label">发送</span></button>
            </div>
          </form>
          <div class="chat-confirm" id="chat-confirm" role="alertdialog" aria-modal="true" aria-labelledby="chat-confirm-title" hidden></div>
        </section>
      </div>`;

    const $ = (id) => document.getElementById(id);
    $('chat-close').addEventListener('click', () => close());
    $('chat-fullbar').addEventListener('click', (e) => {
      const copy = e.target.closest('[data-copy-term]');
      if (copy) copyText(copy.dataset.copyTerm, '命令已复制：在终端里粘贴，就能接着这段聊');
      if (e.target.closest('[data-open-term]')) openTerminal();
      if (e.target.closest('[data-embed-term]')) showTerminal();
      if (e.target.closest('[data-todo-term]')) showTodoTerminal({ action: 'open' });
      const pick = e.target.closest('[data-term-tool]');
      if (pick) {
        sel.termTool = pick.dataset.termTool;
        savePrefs();
        if (termFor) showTerminal();
        else renderFullBar();
      }
    });
    $('chat-term-back').addEventListener('click', backFromTerminal);
    $('chat-term-close').addEventListener('click', () => {
      if (termPane) termPane.closeCurrent().catch((err) => toast(`没结束：${err.message}`));
    });
    $('chat-hist').addEventListener('click', () => {
      const on = !root.classList.contains('show-side');
      root.classList.toggle('show-side', on);
      $('chat-hist').setAttribute('aria-expanded', on ? 'true' : 'false');
    });
    $('chat-room').addEventListener('change', (e) => switchRoom(e.target.value));
    $('chat-model').addEventListener('change', (e) => {
      sel.model = e.target.value;
      savePrefs();
      renderComposer();
    });
    $('chat-effort').addEventListener('change', (e) => {
      sel.effort = e.target.value;
      savePrefs();
      renderComposer();
    });
    $('chat-profile').addEventListener('change', (e) => {
      const v = e.target.value;
      if (v === 'readonly' || v === sel.profile) {
        sel.profile = v;
        sel.mode = 'manual';
        syncSelects();
        renderAll();
        return;
      }
      e.target.value = sel.profile; // 先退回去，确认后再切
      if (v === 'full') askFull();
      else askProfile(v);
    });
    $('chat-modebar').addEventListener('click', (e) => {
      const b = e.target.closest('[data-mode]');
      if (b) switchMode(b.dataset.mode);
    });
    $('chat-stop-all').addEventListener('click', () => stopCurrent('all'));
    $('chat-msgs').addEventListener('click', (e) => {
      const c = e.target.closest('[data-copy-cite]');
      if (c) copyText(c.dataset.copyCite, '出处已复制');
    });
    $('chat-ultra').addEventListener('click', () => {
      sel.ultracode = !sel.ultracode;
      savePrefs();
      renderComposer();
    });
    $('chat-new').addEventListener('click', () => {
      showConversation(null);
      root.classList.remove('show-side');
      focusInput();
    });
    $('chat-convs').addEventListener('click', (e) => {
      const li = e.target.closest('[data-conv]');
      if (!li) return;
      root.classList.remove('show-side');
      openConversation(li.dataset.conv);
    });
    $('chat-msgs').addEventListener('click', (e) => {
      const s = e.target.closest('[data-starter]');
      if (s) {
        const input = $('chat-input');
        input.value = s.dataset.starter;
        autoGrow();
        focusInput();
      }
    });
    $('chat-state').addEventListener('click', (e) => {
      if (e.target.closest('[data-chat-retry]')) loadConfig(true).then(() => { renderAll(); if (status === 'ok') { refreshList(sel.room); refreshTodayCost(); } });
      if (e.target.closest('[data-chat-reload]')) location.reload();
      if (e.target.closest('[data-chat-pair]')) pair('');
      if (e.target.closest('#chat-pair-go')) pair(document.getElementById('chat-pair-code')?.value);
    });
    $('chat-state').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.id === 'chat-pair-code') { e.preventDefault(); pair(e.target.value); }
    });
    $('chat-form').addEventListener('submit', (e) => {
      e.preventDefault();
      send();
    });
    $('chat-stop').addEventListener('click', () => stopCurrent());
    const input = $('chat-input');
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        send();
      }
    });
    input.addEventListener('input', () => {
      autoGrow();
      renderComposer();
    });
    if (config) buildOptions();
  }

  function buildOptions() {
    if (!built || !config) return;
    const $ = (id) => document.getElementById(id);
    $('chat-room').innerHTML = config.rooms.map((r) => `<option value="${esc(r.key)}">${esc(r.name)}${obj(pending.by_room)[r.key] ? '（等你）' : ''}</option>`).join('');
    $('chat-model').innerHTML = config.models.map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`).join('');
    $('chat-effort').innerHTML = config.efforts.map((x) => `<option value="${esc(x)}">${esc(x)}${EFFORT_NOTES[x] ? `（${EFFORT_NOTES[x]}）` : ''}</option>`).join('');
    buildProfiles();
    syncSelects();
  }

  /** 权限下拉：完整模式只在开放了的房间里出现；不能用时灰着，悬停写原因。 */
  function buildProfiles() {
    const f = full();
    const opts = config.profiles.map((p) => `<option value="${esc(p.id)}">${esc(p.label)}</option>`);
    if (f && fullRoom(sel.room)) {
      opts.push(`<option value="full"${f.available ? '' : ' disabled'} title="${esc(f.available ? '和终端一样：要确认的操作弹到这里由你点' : f.reason || '')}">${esc(f.label || '完整模式（和终端一样）')}${f.available ? '' : '（现在不能用）'}</option>`);
    }
    const select = document.getElementById('chat-profile');
    select.innerHTML = opts.join('');
  }

  function syncSelects() {
    if (!built) return;
    const $ = (id) => document.getElementById(id);
    if (sel.room) $('chat-room').value = sel.room;
    if (sel.model) $('chat-model').value = sel.model;
    if (sel.effort) $('chat-effort').value = sel.effort;
    if (config) {
      fixProfileForRoom();
      const has = [...$('chat-profile').options].some((o) => o.value === 'full');
      if (has !== (!!full() && fullRoom(sel.room))) buildProfiles();
    }
    if (sel.profile) $('chat-profile').value = sel.profile;
    $('chat-ultra').setAttribute('aria-pressed', sel.ultracode ? 'true' : 'false');
    const room = roomInfo(sel.room);
    const more = extraHtml(room);
    $('chat-cwd').innerHTML = room ? `${icon('globe')}<span>在 <code>${esc(redact(room.cwd_label || '—'))}</code> 目录里工作${more ? `；还能用${more}` : ''}</span>` : '';
    root.dataset.profile = sel.profile || 'readonly';
    renderFullBar();
  }

  const canOpenTerminal = () => {
    const f = full();
    return !!(f && f.terminal && f.available && f.paired && fullRoom(sel.room));
  };

  // ---------- 嵌入的终端（hud/chatterm.js）----------
  let termPane = null;
  let termFor = null; // 现在显示的终端属于哪段对话（房间/会话）；换了房间或对话就回到对话
  const termTool = () => ((full() && full().term_tools) || ['claude']).includes(sel.termTool) ? sel.termTool : 'claude';
  const termResume = () => (termTool() === 'claude' && conv && conv.terminal ? conv : null); // 对话亭沿用工具宿主的会话编号
  let todoTerm = false; // 现在显示的是这个项目专门处理待办的那段 Codex
  const termKey = () => (todoTerm ? `${sel.room}/todo` : `${sel.room}/${termTool()}/${termResume() ? conv.id : ''}`);

  function termChrome(label) {
    if (!termPane) {
      termPane = createTerminalPane({
        host: document.getElementById('chat-term'), api, token, toast,
        onExit: () => {
          document.getElementById('chat-term-close').hidden = true;
          if (conv) conv.terminalOpen = false;
        },
      });
    }
    root.dataset.term = '1';
    document.getElementById('chat-term-bar').hidden = false;
    document.getElementById('chat-term-close').hidden = false;
    document.getElementById('chat-term-label').textContent = label;
    termFor = termKey();
    renderFullBar();
  }

  async function showTodoTerminal(body) {
    todoTerm = true;
    termChrome(body.label || '专门处理待办的 Codex（这个项目一直是这一段对话）');
    try {
      const reply = await termPane.showTodo({ room: sel.room, ...body });
      if (reply.typed) toast('打在终端里了：看一眼，按回车发送');
    } catch (err) {
      toast(`待办终端没开起来：${err.message}`);
      hideTerminal();
    }
  }

  async function showTerminal() {
    const resume = termResume();
    const tool = termTool();
    todoTerm = false;
    termChrome(resume ? '这段对话的 Antigravity'
      : tool === 'codex' ? '这个房间的 Codex（新会话，/resume 可以接旧的）' : '这个房间的 Antigravity（新会话）');
    try {
      const reply = obj(await termPane.show(sel.room, resume ? conv.id : null, tool));
      if (reply.conversation_id) adoptTerminalConversation(reply);
      else if (conv && resume) conv.terminalOpen = true;
      termFor = termKey();
      renderFullBar();
    } catch (err) {
      toast(`终端没开起来：${err.message}`);
      hideTerminal();
    }
  }

  /** 在终端里新开的对话：服务器记进了历史，这里切到它，回到窗口就是同一段。 */
  function adoptTerminalConversation(reply) {
    const c = { id: str(reply.conversation_id), room: sel.room, title: '终端里的对话', messages: [], loading: false, error: null, scrollToEnd: true,
      terminal: reply.terminal ? obj(reply.terminal) : null, terminalOpen: true };
    conv = c;
    viewed.set(c.room, c);
    renderList();
  }

  /** 从终端回到窗口：把终端那边说的读回来。 */
  function backFromTerminal() {
    hideTerminal();
    if (conv && conv.id && !liveJobFor(conv.id)) openConversation(conv.id).catch((err) => debug('chat.backFromTerminal', err));
    refreshList(sel.room);
  }

  function hideTerminal() {
    termFor = null;
    todoTerm = false;
    delete root.dataset.term;
    document.getElementById('chat-term-bar').hidden = true;
    if (termPane) termPane.hide();
    renderFullBar();
  }

  async function openTerminal() {
    try {
      const resume = termResume();
      const reply = obj(await api('/api/chat/terminal', { method: 'POST', body: { room: sel.room, conversation_id: resume ? conv.id : null, tool: termTool() } }));
      if (reply.conversation_id) {
        adoptTerminalConversation(reply);
        renderAll();
      }
      toast('终端开好了');
    } catch (err) {
      toast(`终端没打开：${err.message}`);
    }
  }

  /** 面板顶部常驻的"完整模式"标记和现在的模式（在跑时是服务器上这一轮的模式，评审 A8）。
   * 评审 e2e 问题 12：只要这段对话有可续聊的会话（conv.terminal），"在终端接着聊"就一直显示——哪怕现在是只读档。 */
  function renderFullBar() {
    const bar = document.getElementById('chat-fullbar');
    if (!bar) return;
    const live = conv ? liveJobFor(conv.id) : null;
    const hosted = live && live.hosted;
    const resume = conv && conv.terminal;
    if (termFor && termFor !== termKey()) hideTerminal();
    const hubTask = conv && conv.hubTask ? conv.hubTask : null;
    const canOpen = canOpenTerminal() && (!hubTask || !!resume); // 中台任务只能接着它自己那段会话，不开新的
    const on = sel.profile === 'full' || hosted || resume || canOpen || hubTask;
    bar.hidden = !on;
    if (!on) return;
    const mode = hosted ? live.mode || 'manual' : sel.mode;
    const bits = [];
    if (hubTask) bits.push(`<b>${icon('tool')}中台任务 #${esc(hubTask.id)}${hubTask.skill ? ` · ${esc(hubTask.skill)}` : ''}</b><span>${hubTask.running ? '正在跑，这里每 3 秒刷新；只能看' : '跑完了'}</span>`);
    else if (sel.profile === 'full' || hosted) {
      bits.push(`<b>${icon('terminal')}完整模式</b>`);
      bits.push(`<span>${esc(MODE_LABELS[mode] || mode)}${hosted ? '（这一轮）' : '（下一轮）'}</span>`);
    }
    if (sel.room === 'auto_agent' && (sel.profile === 'full' || hosted)) bits.push('<span class="warn-text">这是小镇自己的目录</span>');
    if (hosted && live.strict) bits.push('<span class="warn-text">这个房间的设置变了，每一步都会问</span>');
    if (hosted && arr(live.background).length) bits.push(`<span>后台在跑（${live.background.length} 个）：${esc(redact(live.background.map((t) => t.description).join('、')))}</span>`);
    const tools = (canOpen && !hubTask && full().term_tools) || [];
    if (tools.length > 1) {
      bits.push(`<span class="chat-term-tools" role="radiogroup" aria-label="终端里开什么">${tools.map((t) => `<button type="button" role="radio" data-term-tool="${t}" aria-checked="${t === termTool()}">${t === 'codex' ? 'Codex 原生' : 'Antigravity 工作流'}</button>`).join('')}</span>`);
    }
    if (canOpen && !hubTask && full().term_todo && !todoTerm) bits.push(`<button type="button" class="chip-btn" data-todo-term title="这个项目专门处理待办的 Antigravity 终端，一直是同一段对话">${icon('hand')}待办</button>`);
    const blocked = live && termTool() === 'claude'; // 这一轮在跑时宿主会话不能两边写；原生 Codex 终端独立
    if (canOpen && full().term_embed && !termFor) bits.push(`<button type="button" class="chip-btn" data-embed-term title="就在这里打开，看得到实时输出"${blocked ? ' disabled' : ''}>${icon('terminal')}${!termResume() ? '终端' : conv.terminalOpen ? '终端（开着，回去）' : '终端（接着这段对话）'}</button>`);
    if (canOpen) bits.push(`<button type="button" class="chip-btn" data-open-term title="用系统的“终端”打开"${blocked ? ' disabled' : ''}>系统终端</button>`);
    else if (resume) bits.push(`<button type="button" class="chip-btn" data-copy-term="${esc(`cd ${conv.terminal.cwd_label} && claude --resume ${conv.terminal.session_id}`)}">${icon('copy')}在终端接着聊</button>`);
    bar.innerHTML = bits.join('');
  }

  async function switchMode(mode) {
    if (!MODE_LABELS[mode]) return;
    const live = conv ? liveJobFor(conv.id) : null;
    if (live && live.hosted) {
      try {
        await api('/api/chat/mode', { method: 'POST', body: { job_id: live.jobId, mode } });
        live.mode = mode;
      } catch (err) {
        if (err.code !== 'not_running') { toast(`没切过去：${err.message}`); return; }
      }
    }
    sel.mode = mode;
    renderComposer();
    renderFullBar();
  }

  function copyText(text, done) {
    try {
      navigator.clipboard.writeText(text).then(() => toast(done), () => toast(text));
    } catch {
      toast(text);
    }
  }

  const roomInfo = (key) => arr(config && config.rooms).find((r) => r.key === key) || null;
  const profileInfo = (id) => arr(config && config.profiles).find((p) => p.id === id) || null;
  const modelLabel = (id) => arr(config && config.models).find((m) => m.id === id)?.label || id || '';

  // ---------- 渲染 ----------
  function renderAll() {
    if (!built) return;
    syncSelects();
    renderState();
    renderList();
    renderMessages();
    renderComposer();
  }

  function renderState() {
    if (!built) return;
    const el = document.getElementById('chat-state');
    const port = location.port || (location.protocol === 'https:' ? '443' : '80');
    const views = {
      notoken: ['要通过小镇服务器打开才能对话', `在终端运行 <code>python3 town/server.py</code>，然后打开它打印的地址（<code>http://127.0.0.1:端口/</code>）。直接打开静态文件、或者用别的静态服务器打开时，页面里没有对话令牌。`, ''],
      missing: ['这个小镇服务器还没有对话功能', '需要新版的 <code>town/server.py</code> 和 <code>town/chat.py</code>：更新后重启服务器，再刷新页面。', '<button type="button" class="btn" data-chat-retry>再试一次</button>'],
      forbidden: ['请求被拦下了（403）', `令牌对不上：小镇服务器重启后令牌会变，刷新页面就好。还不行的话，确认地址栏是 <code>http://127.0.0.1:${esc(port)}/</code> 或 <code>http://localhost:${esc(port)}/</code>，不要从别的网页或别的端口打开。`, '<button type="button" class="btn" data-chat-reload>刷新页面</button>'],
      disabled: ['对话功能没开', statusText ? esc(redact(statusText)) : '服务器说这台电脑上不能用对话功能（比如找不到 claude 命令）。', '<button type="button" class="btn" data-chat-retry>再试一次</button>'],
      unpaired: ['这个浏览器还没和小镇配对', '完整模式开着时，对话亭只认配对过的浏览器：房间里运行的程序拿得到页面令牌，拿不到这个配对。点“配对”后屏幕上会弹出一个系统窗口，里面有 6 位数，把它输进来。不是你点的配对，就别输。', '<button type="button" class="btn btn-warn" data-chat-pair>配对</button><input id="chat-pair-code" class="chat-pair-code" inputmode="numeric" maxlength="6" placeholder="6 位数" aria-label="配对码" hidden><button type="button" class="btn" id="chat-pair-go" hidden>确定</button><p class="chat-pair-note" id="chat-pair-note"></p>'],
      offline: ['连不上小镇服务器', '服务器可能停了。重新运行 <code>python3 town/server.py</code> 后点“再试一次”。', '<button type="button" class="btn" data-chat-retry>再试一次</button>'],
      error: ['对话功能出错了', esc(redact(statusText || '未知错误')), '<button type="button" class="btn" data-chat-retry>再试一次</button>'],
      loading: ['正在连接对话亭…', '', ''],
    };
    const v = views[status];
    root.dataset.status = status;
    if (!v) {
      el.hidden = true;
      el.innerHTML = '';
    } else {
      el.hidden = false;
      el.innerHTML = `<div class="chat-state-card" data-kind="${esc(status)}">${status === 'loading' ? '<span class="chat-spinner" aria-hidden="true"></span>' : icon(status === 'disabled' || status === 'missing' || status === 'unpaired' ? 'lock' : 'warn')}<b>${v[0]}</b>${v[1] ? `<p>${v[1]}</p>` : ''}${v[2] ? `<div class="chat-state-actions">${v[2]}</div>` : ''}</div>`;
    }
  }

  function liveJobFor(convId) {
    if (!convId) return null;
    for (const j of jobs.values()) if (j.convId === convId && !j.finished) return j;
    return null;
  }

  function renderList() {
    if (!built) return;
    const ul = document.getElementById('chat-convs');
    const entry = lists.get(sel.room);
    const items = entry ? entry.items.slice() : [];
    // 刚发出去、服务器列表里还没有的对话也列出来
    for (const j of jobs.values()) {
      if (j.room === sel.room && j.convId && !items.some((c) => c.id === j.convId)) items.unshift({ id: j.convId, title: j.title, updated_at: null, turns: null, cost_usd: null, model: j.model });
    }
    // 刚在终端里开的对话：还没说话，服务器的列表里没有它
    if (conv && conv.id && conv.room === sel.room && !items.some((c) => c.id === conv.id)) items.unshift({ id: conv.id, title: conv.title, updated_at: null, turns: null, cost_usd: null });
    if (!entry && !items.length) {
      ul.innerHTML = `<li class="chat-empty">${status === 'ok' ? '读取中…' : '—'}</li>`;
      return;
    }
    if (entry && entry.error && !items.length) {
      ul.innerHTML = `<li class="chat-empty">${esc(entry.error)}</li>`;
      return;
    }
    if (!items.length) {
      ul.innerHTML = '<li class="chat-empty">这个房间还没有对话</li>';
      return;
    }
    ul.innerHTML = items.map((c) => {
      const live = liveJobFor(c.id) || (c.running_job || (c.hub_task && obj(c.hub_task).status === 'running') ? { remote: true } : null);
      const waiting = arr(pending.items).some((x) => x.conversation_id === c.id) || toNumber(c.waiting) > 0;
      const on = conv && conv.id === c.id;
      const when = parseLocalIso(c.updated_at);
      const windowTurns = !(c.terminal && !toNumber(c.turns)); // 在终端里开、窗口里还没说过话的：轮数和花费这里算不出来，不写 0
      const bits = [when ? fmtWhen(when) : '刚刚', windowTurns && toNumber(c.turns) != null ? `${c.turns} 轮` : '', windowTurns && toNumber(c.cost_usd) != null ? smallUsd(c.cost_usd) : ''].filter(Boolean).join(' · ');
      return `<li><button type="button" class="chat-conv${on ? ' is-on' : ''}" data-conv="${esc(c.id)}">
        <span class="chat-conv-title">${live ? '<i class="chat-live-dot" title="正在回答"></i>' : ''}${waiting ? '<span class="chat-conv-tag" title="有确认在等你">等你</span>' : ''}${c.hub_task ? '<span class="chat-conv-tag" title="中台派 Codex 做的：只能看，跑完可以在终端接着说">中台</span>' : ''}${c.terminal ? '<span class="chat-conv-tag" title="在终端里开的对话">终端</span>' : ''}${c.todo_key ? '<span class="chat-conv-tag" title="从待办回复开的对话">待办</span>' : ''}${c.profile === 'full' ? '<span class="chat-conv-tag is-full" title="完整模式">完整</span>' : ''}${esc(redact(c.title || '（没有标题）'))}</span>
        <span class="chat-conv-meta">${esc(bits)}${c.model ? ` · ${esc(modelLabel(c.model))}` : ''}</span>
      </button></li>`;
    }).join('');
  }

  function citeChip(cite) {
    return cite ? `<button type="button" class="msg-cite" data-copy-cite="${esc(cite)}" title="出处：点一下复制，文档里引用你的原话时用">${esc(cite)}</button>` : '';
  }

  /** 这一轮正停在工具上时，写它在做什么（Bash 的说明、读写的文件）。命令的输出要结束才有，这里没有。 */
  function currentStep(m) {
    const last = m.parts[m.parts.length - 1];
    if (!last || last.type !== 'tools') return '';
    const step = last.items[last.items.length - 1];
    return `正在：${redact(step.detail || step.name)}`;
  }

  function msgHtml(m, i) {
    if (m.role === 'user') {
      return `<div class="msg msg-user" data-i="${i}"><div class="msg-bubble">${esc(redact(m.text)).replace(/\n/g, '<br>')}</div>${m.at || m.cite ? `<div class="msg-time">${m.via ? `<span class="msg-via">${m.via === 'hub' ? '中台派的活' : '在终端里'}</span>` : ''}${m.at ? esc(fmtWhen(m.at)) : ''}${citeChip(m.cite)}</div>` : ''}</div>`;
    }
    if (m.role === 'act' || m.role === 'note') {
      return `<div class="msg msg-${m.role}" data-i="${i}">${icon(m.role === 'act' ? 'hand' : 'tool')}<span>${esc(redact(m.text))}${m.words && m.act !== 'followup' ? `：「${esc(redact(m.words))}」` : ''}</span>${citeChip(m.cite)}</div>`;
    }
    const meta = [m.via === 'terminal' ? '在终端里' : '', modelLabel(m.model), m.effort, m.profile === 'edit' ? '可改文件' : m.profile === 'readonly' ? '只读' : m.profile === 'todo' ? '记录决定（只改 docs/）' : m.profile === 'full' ? '完整模式' : '', m.ultracode ? 'ultracode' : ''].filter(Boolean);
    const body = m.parts.map((p, partIndex) => {
      if (p.type === 'text') return `<div class="md">${renderMarkdown(p.text)}</div>`;
      if (p.type === 'note' || p.type === 'act') return `<div class="msg-${p.type === 'act' ? 'act' : 'note'} is-inline${p.tone ? ` is-${esc(p.tone)}` : ''}">${icon(p.type === 'act' ? 'hand' : 'tool')}<span>${esc(redact(p.text))}</span>${citeChip(p.cite)}</div>`;
      const names = [...new Set(p.items.map((t) => t.name))];
      const failed = p.items.filter((t) => t.error).length;
      const liveTools = m.streaming && partIndex === m.parts.length - 1; // 这一轮还在用工具时展开，看得到每一步
      return `<details class="msg-tools"${liveTools ? ' open' : ''}><summary>${icon('tool')}<span>用了 ${p.items.length} 次工具：${esc(names.slice(0, 4).join('、'))}${names.length > 4 ? ' 等' : ''}${failed ? `（${failed} 次没成功）` : ''}</span></summary><ul>${p.items.map((t) => `<li${t.error ? ' class="is-error"' : ''}><b>${esc(t.name)}</b>${t.detail ? `<span>${esc(redact(t.detail))}</span>` : ''}${t.error ? '<em>没成功</em>' : ''}</li>`).join('')}</ul></details>`;
    }).join('');
    const job = m.streaming ? m.job : null;
    let foot = '';
    if (m.streaming) {
      const what = job && job.status === 'reconnecting' ? '连接断了，正在续上…' : job && job.stopping ? '正在停止…' : currentStep(m) || (m.parts.length ? '还在写…' : '在想…');
      foot = `<div class="msg-foot is-live"><span class="chat-typing" aria-hidden="true"><i></i><i></i><i></i></span>${esc(what)}</div>`;
    } else {
      const bits = [];
      if (m.cost_usd != null) bits.push(`本轮 ${smallUsd(m.cost_usd)}`);
      if (m.duration_ms != null) bits.push(fmtDuration(m.duration_ms / 1000));
      if (m.at) bits.push(fmtWhen(m.at));
      const flags = [
        m.stopped ? '<span class="msg-flag">已停止</span>' : '',
        m.timedOut ? '<span class="msg-flag bad">超时停了</span>' : '',
        m.is_error && !m.stopped && !m.timedOut ? '<span class="msg-flag bad">这一轮出错了</span>' : '',
        m.denials ? `<span class="msg-flag" title="Codex 想做、但这一档权限不允许的操作，都被拒绝了">${esc(m.denials)} 次操作被权限拦下</span>` : '',
        m.lost ? '<span class="msg-flag">这一轮的流找不到了，可能服务器重启过；到历史里看保存下来的内容</span>' : '',
        m.recorded === 'ok' ? '<span class="msg-flag ok" title="DECISIONS 里引用了这段对话">已记（核过）</span>' : '',
        m.recorded === 'missing' ? '<span class="msg-flag warn" title="回答说已记，但 docs/DECISIONS.md 里找不到这段对话的出处">说已记，DECISIONS 里没找到这段对话</span>' : '',
        m.recorded === 'other' ? '<span class="msg-flag" title="只记进了 EVIDENCE、LOG 这类，小镇不核">已记（小镇不核这份）</span>' : '',
      ].join('');
      foot = `<div class="msg-foot">${flags}${esc(bits.join(' · '))}</div>`;
    }
    return `<div class="msg msg-assistant${m.streaming ? ' is-streaming' : ''}" data-i="${i}">
      ${meta.length ? `<div class="msg-meta">${esc(meta.join(' · '))}</div>` : ''}
      ${body || (m.streaming ? '' : '<div class="md muted">（没有文字回答）</div>')}
      ${m.error ? `<div class="msg-error">${icon('warn')}<span>${esc(redact(m.error))}</span></div>` : ''}
      ${foot}
    </div>`;
  }

  /** 房间额外能用的目录（项目在 manager 里的资料库、总体管理读的四个家目录），一小段 HTML；没有就是空串。 */
  function extraHtml(room) {
    const extra = arr(room && room.extra);
    const libs = extra.filter((x) => x.kind === 'library');
    const homes = extra.filter((x) => x.kind === 'home');
    const bits = [];
    if (libs.length) bits.push(`资料库 ${libs.map((x) => `<code>${esc(redact(x.label))}</code>`).join('、')}`);
    if (homes.length) bits.push(`${homes.length} 个项目的家目录（${homes.map((x) => esc(redact(x.name || x.label))).join('、')}）`);
    return bits.join('；');
  }

  /** 选“可改项目文件”时在额外目录里能改什么（没有额外目录就是空串）。 */
  function extraEditHtml(room) {
    const extra = arr(room && room.extra);
    const bits = [];
    const libs = extra.filter((x) => x.kind === 'library');
    if (libs.length) bits.push(`资料库 ${libs.map((x) => `<code>${esc(redact(x.label))}</code>`).join('、')} 里的文件（保护和房间目录一样）`);
    const homes = extra.filter((x) => x.kind === 'home');
    if (homes.length) bits.push(`${homes.length} 个项目家目录 <code>docs/</code> 下的 Markdown 文档`);
    return bits.join('，以及');
  }

  /** 完整模式里额外目录怎么用（评审 M1、S1）：资料库和房间目录一样当工作目录；家目录只给读，改什么都弹卡。 */
  function extraFullHtml(room) {
    const extra = arr(room && room.extra);
    const bits = [];
    const libs = extra.filter((x) => x.kind === 'library');
    if (libs.length) bits.push(`资料库 ${libs.map((x) => `<code>${esc(redact(x.label))}</code>`).join('、')} 和房间目录一样：读不问，改文件看你选的模式；你同意过的自动接受改文件的 agent、带 allowed-tools 的 skill 在里面改也不问`);
    const homes = extra.filter((x) => x.kind === 'home');
    if (homes.length) bits.push(`${homes.length} 个项目的家目录（${homes.map((x) => esc(redact(x.name || x.label))).join('、')}）只给读：读不问，改什么都弹卡（“自动接受改文件”不管这里，子任务、skill 也一样）`);
    return bits.join('；');
  }

  function welcomeHtml() {
    const room = roomInfo(sel.room);
    const name = room ? room.name : '这个房间';
    const more = extraHtml(room);
    return `<div class="chat-welcome">
      <div class="chat-welcome-icon" aria-hidden="true">${icon('chat')}</div>
      <b>在「${esc(name)}」里和 Codex 对话</b>
      ${sel.profile === 'full' ? `<p>现在是<b>完整模式</b>：和终端里一样，它在 <code>${esc(redact(room?.cwd_label || '项目目录'))}</code> 里工作，加载那里的 CLAUDE.md、记忆和 skill，能运行命令、改文件、上网。读文件不问；别的每一步都会弹到输入框上方，由你点“允许”或“拒绝”（看你选的模式）。四个人工节点（确认简报、批准陈述、批准协议、决定投稿）还是你本人在终端做。${more ? `${extraFullHtml(room)}。` : ''}</p>` : `<p>它在 <code>${esc(redact(room?.cwd_label || '项目目录'))}</code> 里工作，遵守那里的 CLAUDE.md。只读档只能读这个目录里的文件、网上搜索、查论文和代码类网站（白名单）；“可改项目文件”档还能改这个目录里的普通文件。两档都不能运行命令，也不会运行任何批准脚本。${more ? `这个房间还能用${more}：只读档能读，可改档能改${extraEditHtml(room)}。` : ''}</p>`}
      <div class="chat-starters">${STARTERS.map((s) => `<button type="button" class="chat-starter" data-starter="${esc(s)}">${esc(s)}</button>`).join('')}</div>
    </div>`;
  }

  function renderMessages() {
    if (!built) return;
    const box = document.getElementById('chat-msgs');
    if (status !== 'ok') {
      box.innerHTML = '';
      return;
    }
    if (!conv || (!conv.messages.length && !conv.loading)) {
      box.innerHTML = welcomeHtml();
      return;
    }
    if (conv.loading && !conv.messages.length) {
      box.innerHTML = '<div class="chat-loading"><span class="chat-spinner" aria-hidden="true"></span>读取对话…</div>';
      return;
    }
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    box.innerHTML = (conv.error ? `<div class="msg-error">${icon('warn')}<span>${esc(conv.error)}</span></div>` : '') + conv.messages.map(msgHtml).join('');
    renderAsks();
    if (nearBottom || conv.scrollToEnd) {
      box.scrollTop = box.scrollHeight;
      conv.scrollToEnd = false;
    }
  }

  /** 只重画最后一条（流式更新时用），用 requestAnimationFrame 合并。 */
  function queueStreamRender() {
    if (renderQueued) return;
    renderQueued = true;
    requestAnimationFrame(() => {
      renderQueued = false;
      if (!built || !open || !conv) return;
      const box = document.getElementById('chat-msgs');
      const i = conv.messages.length - 1;
      const el = box.querySelector(`.msg[data-i="${i}"]`);
      const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
      if (!el) renderMessages();
      else el.outerHTML = msgHtml(conv.messages[i], i);
      if (nearBottom) box.scrollTop = box.scrollHeight;
      renderComposer();
    });
  }

  function renderComposer() {
    if (!built) return;
    const $ = (id) => document.getElementById(id);
    const input = $('chat-input');
    const ready = status === 'ok';
    const live = conv ? liveJobFor(conv.id) || (conv.pendingJob && !conv.pendingJob.finished ? conv.pendingJob : null) : null;
    const hosted = !!(live && live.hosted && !live.stopping);
    const limit = config ? config.limits.max_message_chars : FALLBACK_LIMITS.max_message_chars;
    const len = input.value.length;
    input.disabled = !ready;
    $('chat-form').hidden = !!(conv && conv.hubTask); // 中台任务的对话只能看
    $('chat-send').disabled = !ready || (!!live && !hosted) || !input.value.trim() || len > limit;
    $('chat-send').hidden = !!live && !hosted; // 完整模式在跑时，"发送"变"插话"
    $('chat-send-label').textContent = hosted ? '插话' : '发送';
    $('chat-stop').hidden = !live;
    $('chat-stop').disabled = !!(live && live.stopping);
    $('chat-stop').querySelector('span').textContent = live && live.hosted ? '停下这段回答' : '停止';
    $('chat-stop').title = live && live.hosted ? '只打断现在这段回答，后台运行的命令留着' : '';
    $('chat-stop-all').hidden = !(live && live.hosted);
    $('chat-stop-all').disabled = !!(live && live.stopping);
    const modebar = $('chat-modebar');
    modebar.hidden = !(sel.profile === 'full' || (live && live.hosted));
    const shownMode = live && live.hosted ? live.mode || 'manual' : sel.mode;
    for (const b of modebar.querySelectorAll('[data-mode]')) b.setAttribute('aria-checked', b.dataset.mode === shownMode ? 'true' : 'false');
    input.placeholder = hosted ? '插一句话（这一轮还在进行，Codex 下一步会看到）'
      : conv && conv.terminalOpen ? '这段对话正在终端里开着：点顶上的“终端”回去接着说；在那边结束后，这里才能发'
        : '问点什么…（Enter 发送，Shift+Enter 换行）';
    const warn = $('chat-warn');
    const heavy = [];
    if (sel.effort === 'max' && obj(config && config.defaults).effort !== 'max') heavy.push('推理强度 max'); // 默认就是 max 时不用每次提醒
    if (sel.ultracode) heavy.push('ultracode');
    const notes = [];
    if (heavy.length) notes.push(`<span class="chat-warn-heavy">${icon('bolt')}${esc(heavy.join(' + '))} 很耗额度：一轮可能花掉平时好几倍，而且和你的 Codex 账号共用额度。</span>`);
    if (sel.profile === 'edit') {
      const also = extraEditHtml(roomInfo(sel.room));
      notes.push(`<span class="chat-warn-edit">${icon('pen')}现在是“可改项目文件”档：Codex 可以改 <code>${esc(redact(roomInfo(sel.room)?.cwd_label || '房间目录'))}</code> 里的文件${also ? `，还有${also}` : ''}。</span>`);
    }
    warn.hidden = !notes.length || !ready;
    warn.innerHTML = notes.join('');
    const running = [...jobs.values()].filter((j) => !j.finished).length;
    const bits = [];
    bits.push(`今天对话 ${todayCost == null ? '—' : smallUsd(todayCost)}${todayTurns ? `（${todayTurns} 轮）` : ''}`);
    if (running) bits.push(`${running} 个在回答`);
    if (len > limit * 0.8) bits.push(`<span class="${len > limit ? 'warn-text' : ''}">${len} / ${limit} 字</span>`);
    $('chat-meta').innerHTML = bits.map((b) => (b.startsWith('<') ? b : esc(b))).join(' · ');
    $('chat-meta').title = config ? `单轮最长 ${config.limits.timeout_min} 分钟；最多同时 ${config.limits.max_concurrent} 个对话在回答` : '';
    root.dataset.heavy = heavy.length ? '1' : '0';
    onState();
  }

  function autoGrow() {
    const input = document.getElementById('chat-input');
    if (!input) return;
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
  }

  function focusInput() {
    if (window.innerWidth <= 720) return;
    const input = document.getElementById('chat-input');
    if (input && !input.disabled) setTimeout(() => input.focus(), 30);
  }

  // ---------- 权限档二次确认 ----------
  function askProfile(id) {
    const p = profileInfo(id);
    const room = roomInfo(sel.room);
    const box = document.getElementById('chat-confirm');
    box.hidden = false;
    box.innerHTML = `<div class="chat-confirm-card">
      <div class="chat-confirm-icon" aria-hidden="true">${icon('pen')}</div>
      <b id="chat-confirm-title">切换到「${esc(p ? p.label : id)}」？</b>
      <p>${p && p.warning ? esc(redact(p.warning)) : '这一档能让 Codex 修改项目里的文件。'}</p>
      <ul>
        <li>只限 <code>${esc(redact(room?.cwd_label || '这个房间的目录'))}</code> 里${extraEditHtml(room) ? `（还有${extraEditHtml(room)}）` : ''}，越界的写入会被拒绝。</li>
        <li>会被自动执行或自动加载的文件改不了：CLAUDE.md、AGENTS.md、Codex 的 AGENTS.override.md、.agents/、.codex/，.claude/、.git/、Lean 的 lakefile 和 .lake/、.venv/、.vscode/ 这类。</li>
        <li>仍然不能运行命令（没有 Bash），也不会运行任何批准脚本；但改过的普通脚本，以后你或定时任务运行时会照新内容跑。</li>
        <li>只在这次打开页面期间有效，刷新后回到只读。</li>
      </ul>
      <div class="chat-confirm-actions">
        <button type="button" class="btn ghost" data-confirm="no">取消，保持只读</button>
        <button type="button" class="btn btn-warn" data-confirm="yes">确定切换</button>
      </div>
    </div>`;
    const done = (yes) => {
      box.hidden = true;
      box.innerHTML = '';
      if (yes) {
        sel.profile = id;
        toast('已切到“可改项目文件”，刷新页面后回到只读');
      }
      syncSelects();
      renderComposer();
    };
    box.querySelector('[data-confirm="no"]').addEventListener('click', () => done(false));
    box.querySelector('[data-confirm="yes"]').addEventListener('click', () => done(true));
    // 30 毫秒内就把确认框关掉时，这里重新查会查到 null（评审复核 PREEXISTING-s8：别让它抛 TypeError）
    setTimeout(() => box.querySelector('[data-confirm="no"]')?.focus(), 30);
    box._cancel = () => done(false);
  }

  // ---------- 房间、对话列表（完整模式的确认卡见上面） ----------
  async function refreshList(room) {
    if (status !== 'ok' || !room) return;
    try {
      const data = await api(`/api/chat/conversations?room=${encodeURIComponent(room)}`);
      const items = arr(data).map(obj).filter((c) => c.id).map((c) => ({ ...c, id: str(c.id) }));
      items.sort((a, b) => (parseLocalIso(b.updated_at) ?? 0) - (parseLocalIso(a.updated_at) ?? 0));
      lists.set(room, { items, at: Date.now(), error: null });
    } catch (err) {
      if (err.kind === 'forbidden') setStatus('forbidden', err.message);
      lists.set(room, { items: lists.get(room)?.items || [], at: Date.now(), error: err.kind === 'missing' ? '读不到历史对话' : err.message });
    }
    if (room === sel.room) renderList();
  }

  function switchRoom(room) {
    if (!room || room === sel.room) return;
    if (conv) viewed.set(conv.room, conv);
    sel.room = room;
    if (sel.profile === 'full' && !fullRemembered().includes(room)) { sel.profile = 'readonly'; sel.mode = 'manual'; }
    savePrefs();
    const live = [...jobs.values()].find((j) => j.room === room && !j.finished);
    conv = viewed.get(room) || (live ? live.conv : null);
    renderAll();
    refreshList(room);
  }

  function showConversation(c) {
    conv = c;
    if (c) viewed.set(c.room, c);
    else viewed.delete(sel.room);
    renderAll();
  }

  async function openConversation(id) {
    const live = liveJobFor(id);
    if (live) {
      showConversation(live.conv);
      return;
    }
    const item = (lists.get(sel.room)?.items || []).find((c) => c.id === id);
    const c = { id, room: sel.room, title: item ? str(item.title) : '', messages: [], loading: true, error: null, scrollToEnd: true };
    showConversation(c);
    try {
      const data = obj(await api(`/api/chat/conversation?id=${encodeURIComponent(id)}`));
      c.messages = arr(data.messages).map(fromStored);
      c.loading = false;
      c.terminal = data.terminal_resume ? obj(data.terminal_resume) : null;
      c.terminalOpen = data.terminal_open === true;
      if (data.title) c.title = str(data.title);
      c.hubTask = data.hub_task ? obj(data.hub_task) : null;
      watchHubTask(c);
      // 这段对话还在服务器上回答（别的标签页发的，或者刷新后本地没记住）：接上它的流（确认卡、模式都从流里重放）
      if (data.running_job && !liveJobFor(id)) attachRunning(c, str(data.running_job), obj(data.running));
    } catch (err) {
      c.loading = false;
      c.error = err.status === 404 ? '这段对话找不到了' : `读不出这段对话：${err.message}`;
      if (err.kind === 'forbidden') setStatus('forbidden', err.message);
      if (err.kind === 'unpaired') setStatus('unpaired');
    }
    if (conv === c) {
      c.scrollToEnd = true;
      renderMessages();
      renderComposer();
      renderFullBar(); // “接着这段对话”要等读回来才知道：不重画的话，按钮一直写着“终端”
    }
  }

  // ---------- 中台任务：边跑边看（后端 town/hubtasks.py，每 3 秒读一次日志） ----------
  let hubTimer = null;
  function watchHubTask(c) {
    clearTimeout(hubTimer);
    if (!c.hubTask || !c.hubTask.running) return;
    hubTimer = setTimeout(async () => {
      if (conv !== c) return;
      try {
        const data = obj(await api(`/api/chat/conversation?id=${encodeURIComponent(c.id)}`));
        if (conv !== c) return;
        c.messages = arr(data.messages).map(fromStored);
        c.hubTask = data.hub_task ? obj(data.hub_task) : null;
        c.terminal = data.terminal_resume ? obj(data.terminal_resume) : null;
        renderMessages();
        renderFullBar();
        if (!c.hubTask || !c.hubTask.running) refreshList(sel.room);
      } catch (err) {
        debug('chat.watchHubTask', err);
      }
      watchHubTask(c);
    }, 3000);
  }

  /** 中台的规则和任务详情上的按钮：打开这个任务的对话（它归哪个房间服务器知道）。 */
  async function openHubTask(taskId) {
    const id = `hub-${str(taskId)}`;
    await openPanel(sel.room);
    if (status !== 'ok') return;
    let room;
    try {
      room = str(obj(await api(`/api/chat/conversation?id=${encodeURIComponent(id)}`)).room);
    } catch (err) {
      toast(err.status === 404 ? '这个任务没有留下可看的记录' : `打不开：${err.message}`);
      return;
    }
    await openConversationIn(room, id);
    refreshList(room);
  }

  // ---------- 今天的对话花费（本机日期） ----------
  async function refreshTodayCost() {
    if (status !== 'ok' || !config) return;
    const now = Date.now();
    if (serverToday) {
      try {
        const c = obj(await api('/api/chat/config'));
        if (takeToday(c.today)) {
          renderComposer();
          return;
        }
      } catch { /* 下面自己算 */ }
    }
    let total = 0;
    const partly = [];
    await Promise.all(config.rooms.map((r) => refreshList(r.key)));
    for (const r of config.rooms) {
      for (const c of lists.get(r.key)?.items || []) {
        if (!sameLocalDay(parseLocalIso(c.updated_at), now)) continue;
        if (sameLocalDay(parseLocalIso(c.created_at), now)) total += toNumber(c.cost_usd) || 0;
        else partly.push(c.id); // 昨天开的、今天又聊过：只算今天这几轮
      }
    }
    for (const id of partly.slice(0, 12)) {
      try {
        const data = obj(await api(`/api/chat/conversation?id=${encodeURIComponent(id)}`));
        for (const m of arr(data.messages)) if (sameLocalDay(parseLocalIso(obj(m).at), now)) total += toNumber(obj(m).cost_usd) || 0;
      } catch { /* 读不到就不算 */ }
    }
    // 还在回答、服务器还没记账的不算；回答完会再算一次
    todayCost = total;
    todayAt = now;
    renderComposer();
  }

  // ---------- 发消息、读流 ----------
  async function send() {
    if (status !== 'ok') return;
    const input = document.getElementById('chat-input');
    const text = input.value.trim();
    if (!text) return;
    const limit = config.limits.max_message_chars;
    if (text.length > limit) {
      toast(`一条消息最多 ${limit} 字`);
      return;
    }
    const liveNow = conv ? liveJobFor(conv.id) : null;
    if (liveNow && liveNow.hosted) {
      followup(liveNow, text);
      return;
    }
    if (liveNow) {
      toast('这段对话还在回答，等它结束或者先停止');
      return;
    }
    // 只剩后台任务的完整模式作业不占普通名额（和服务器一致，评审 e2e 问题 4）：别把"后台在跑"数进来
    const running = [...jobs.values()].filter((j) => !j.finished && !(j.hosted && j.state === 'background')).length;
    if (running >= config.limits.max_concurrent) {
      toast(`最多同时 ${config.limits.max_concurrent} 个对话在回答，等一个结束再发`);
      return;
    }
    if (!conv) conv = { id: null, room: sel.room, title: text.slice(0, 40), messages: [], loading: false, error: null };
    const c = conv;
    viewed.set(c.room, c);
    const choice = { model: sel.model, effort: sel.effort, profile: sel.profile, ultracode: sel.ultracode };
    if (sel.profile === 'full') choice.mode = sel.mode;
    c.messages.push({ role: 'user', text, at: Date.now() });
    const msg = newAssistant(choice);
    c.messages.push(msg);
    c.scrollToEnd = true;
    const pending = { finished: false, stopping: false };
    c.pendingJob = pending;
    input.value = '';
    autoGrow();
    renderMessages();
    renderComposer();
    try {
      const res = obj(await api('/api/chat/send', { method: 'POST', body: { room: c.room, conversation_id: c.id, message: text, ...choice } }));
      if (!res.job_id) throw new ChatError('http', '服务器没给作业编号');
      if (!c.id && res.conversation_id) c.id = str(res.conversation_id);
      if (res.cite) c.messages[c.messages.length - 2].cite = str(res.cite);
      const job = startJob({ jobId: str(res.job_id), convId: c.id, room: c.room, title: c.title, model: choice.model, conv: c, msg, after: 0 });
      if (pending.stopRequested) stopJob(job);
      remember();
    } catch (err) {
      msg.streaming = false;
      msg.error = err.kind === 'forbidden' ? '请求被拦下了（403）：刷新页面再试' : err.kind === 'offline' ? '连不上小镇服务器，没发出去' : err.kind === 'unpaired' ? '这个浏览器还没配对，没发出去' : `没发出去：${err.message}`;
      if (err.kind === 'forbidden') setStatus('forbidden', err.message);
      if (err.kind === 'unpaired') setStatus('unpaired');
      if (err.code === 'need_consent' || err.code === 'full_unavailable') {
        sel.profile = 'readonly';
        sel.mode = 'manual';
        syncSelects();
        // 完整模式被关掉了（full-mode.off）：重新拉配置，下拉里的"完整模式"随之变灰（评审 e2e 问题 15）
        if (err.code === 'full_unavailable') loadConfig(true).then(() => { if (built) buildOptions(); });
      }
      input.value = input.value || text; // 发送失败把原话放回输入框
      autoGrow();
    } finally {
      pending.finished = true;
      if (c.pendingJob === pending) c.pendingJob = null;
    }
    if (conv === c) renderMessages();
    renderList();
    renderComposer();
  }

  /** 完整模式在跑的这一轮里插一句话：先存一条，再写进这一轮（Codex 下一步看到）。来晚了就作为新一轮发。 */
  async function followup(job, text) {
    const input = document.getElementById('chat-input');
    input.value = '';
    autoGrow();
    try {
      const res = obj(await api('/api/chat/followup', { method: 'POST', body: { job_id: job.jobId, message: text } }));
      const at = job.conv.messages.indexOf(job.msg);
      job.conv.messages.splice(at < 0 ? job.conv.messages.length : at, 0, { role: 'user', text, at: Date.now(), cite: res.cite ? str(res.cite) : null });
      renderMessages();
    } catch (err) {
      if (err.code === 'turn_over') { // 这一轮已经在收尾：等它结束，作为新一轮发出去
        const end = Date.now() + 30000;
        while (!job.finished && Date.now() < end) await sleep(300);
        input.value = text;
        send();
        return;
      }
      input.value = input.value || text;
      autoGrow();
      toast(err.code === 'not_ready' ? '这一轮还在启动，稍等一下再插话' : `没插上：${err.message}`);
    }
    renderComposer();
  }

  function startJob({ jobId, convId, room, title, model, conv: c, msg, after }) {
    const job = { jobId, convId, room, title, model, conv: c, msg, seq: after, finished: false, status: 'connecting', retries: 0, stopping: false, ctrl: null, hosted: false, mode: null, background: [], strict: false };
    msg.job = job;
    msg.streaming = true;
    jobs.set(jobId, job);
    try { onJob(room, true, (config ? config.limits.timeout_min : FALLBACK_LIMITS.timeout_min) * 60_000); } catch { /* 场景特效出错不影响对话 */ }
    runStream(job).catch((err) => debug('chat.stream', err));
    return job;
  }

  async function runStream(job) {
    while (!job.finished) {
      const ctrl = new AbortController();
      job.ctrl = ctrl;
      try {
        const res = await fetch(`/api/chat/stream?job=${encodeURIComponent(job.jobId)}&after=${job.seq}`, {
          headers: { 'X-Town-Token': token, Accept: 'text/event-stream' }, cache: 'no-store', signal: ctrl.signal, credentials: 'same-origin',
        });
        if (res.status === 404) {
          finishJob(job, { lost: true });
          return;
        }
        if (res.status === 403) {
          setStatus('forbidden', '令牌无效');
          finishJob(job, { error: '请求被拦下了（403）：刷新页面后到历史里看这一轮' });
          return;
        }
        if (!res.ok || !res.body) throw new Error(`服务器返回 ${res.status}`);
        job.status = 'streaming';
        job.retries = 0;
        queueStreamRender();
        const reader = res.body.getReader();
        const dec = new TextDecoder();
        let buf = '';
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true }).replace(/\r\n?/g, '\n');
          let cut;
          while ((cut = buf.indexOf('\n\n')) >= 0) {
            const chunk = buf.slice(0, cut);
            buf = buf.slice(cut + 2);
            const ev = parseSseChunk(chunk);
            if (ev) handleEvent(job, ev);
            if (job.finished) break;
          }
          if (job.finished) {
            reader.cancel().catch(() => {});
            return;
          }
        }
      } catch (err) {
        if (job.finished || job.detached) return;
      }
      if (job.finished || job.detached) return;
      job.retries++;
      job.status = 'reconnecting';
      queueStreamRender();
      if (job.retries > 12) {
        finishJob(job, { lost: true });
        return;
      }
      await sleep(Math.min(8000, 400 * 2 ** (job.retries - 1)));
    }
  }

  /** 完整模式的流事件：确认卡、模式、后台、新的一轮。返回 true 表示处理完了，不用再交给 applyChatEvent。 */
  function hostedEvent(job, ev) {
    const t = ev.type;
    if (t === 'start') {
      job.hosted = ev.profile === 'full';
      job.mode = ev.mode || null;
      job.strict = ev.strict === true;
      return false;
    }
    if (t === 'ask') {
      if (!ev.closed) { addCard(job, ev); liveAsks.add(ev.ask_id); } // 当场见到的卡（重放的是 closed:true，不记）
      return true;
    }
    if (t === 'ask_closed') {
      closeCard(ev.ask_id);
      // 评审 e2e 问题 2：分清这个标签页是答成的、没抢到的、还是旁观别的标签页答的
      const rec = answeringHere.get(ev.ask_id);
      answeringHere.delete(ev.ask_id);
      const openedLiveHere = liveAsks.has(ev.ask_id); // 这张卡是不是这次打开期间当场出现的（不是刷新后重放的）
      liveAsks.delete(ev.ask_id);
      applyChatEvent(job.msg, askClosedLabel(ev, rec, openedLiveHere));
      return true;
    }
    if (t === 'auto') { applyChatEvent(job.msg, { type: 'note', text: `自动接受：${ev.detail}` }); return true; }
    if (t === 'blocked') { applyChatEvent(job.msg, { type: 'note', text: `小镇拦下了：${ev.detail}`, tone: 'warn' }); return true; }
    if (t === 'notice') { applyChatEvent(job.msg, { type: 'note', text: ev.text }); return true; }
    if (t === 'act') {
      if (ev.act === 'followup' || ev.act === 'answer' || ev.act === 'permission' || ev.act === 'plan') return true; // 插话已经放进对话；回答在 ask_closed 里
      applyChatEvent(job.msg, { type: 'act', text: ev.summary, cite: ev.cite, act_id: ev.act_id });
      return true;
    }
    if (t === 'mode') {
      job.mode = ev.mode;
      if (ev.by === 'model') applyChatEvent(job.msg, { type: 'note', text: 'Codex 进入了只做计划' });
      if (ev.by === 'cli') applyChatEvent(job.msg, { type: 'note', text: `批准计划以后：${MODE_LABELS[ev.mode] || ev.mode}` });
      return true;
    }
    if (t === 'state') { job.state = ev.state; job.background = arr(ev.background); return true; }
    if (t === 'background') { job.background = arr(ev.tasks); return true; }
    if (t === 'turn') { // 同一个进程里新的一轮（插话、后台任务做完）：接一条新的回答
      const prev = job.msg;
      prev.streaming = false;
      prev.job = null;
      const msg = newAssistant({ model: prev.model, effort: prev.effort, profile: prev.profile, ultracode: prev.ultracode });
      msg.job = job;
      job.conv.messages.push(msg);
      job.msg = msg;
      return true;
    }
    if (t === 'result' && job.hosted) {
      applyChatEvent(job.msg, ev);
      job.msg.segmentDone = true;
      job.msg.streaming = false; // 这一段答完了；作业可能还在（后台任务、插话开的新一轮）
      if (ev.error) job.msg.error = str(ev.error);
      if (ev.status === 'cancelled') job.msg.stopped = true;
      if (ev.status === 'timeout') job.msg.timedOut = true;
      return false;
    }
    return false;
  }

  function handleEvent(job, ev) {
    const seq = toNumber(ev.seq);
    if (seq != null) {
      if (seq <= job.seq) return; // 续流时重复的
      job.seq = seq;
    }
    if (hostedEvent(job, ev)) {
      if (job.conv === conv) { queueStreamRender(); renderFullBar(); }
      return;
    }
    if (ev.type === 'result' && job.hosted) {
      if (toNumber(ev.today_cost_usd) != null) { todayCost = toNumber(ev.today_cost_usd); todayAt = Date.now(); job.counted = true; }
      if (job.conv === conv) queueStreamRender();
      return;
    }
    const ended = applyChatEvent(job.msg, ev);
    if (ev.type === 'result') {
      if (toNumber(ev.today_cost_usd) != null) { // 服务器算好的今天总花费（含这一轮）
        todayCost = toNumber(ev.today_cost_usd);
        todayAt = Date.now();
        job.counted = true;
      } else if (job.msg.cost_usd != null && todayCost != null && sameLocalDay(todayAt, Date.now())) {
        todayCost += job.msg.cost_usd;
        job.counted = true;
      }
    }
    if (ended) finishJob(job, {});
    else if (job.conv === conv) queueStreamRender();
  }

  function finishJob(job, { lost = false, error = null } = {}) {
    if (job.finished) return;
    job.finished = true;
    job.status = 'done';
    for (const [id, c] of [...cards.entries()]) if (c.job === job) closeCard(id);
    const m = job.msg;
    m.streaming = false;
    m.job = null;
    if (job.hosted && m.segmentDone && !m.parts.length && !m.error) { // 最后一轮的结果已经显示过，空的这条不留
      const at = job.conv.messages.indexOf(m);
      if (at >= 0 && m.cost_usd == null) job.conv.messages.splice(at, 1);
    }
    if (lost) m.lost = true;
    if (error) m.error = error;
    if (job.stopping && !m.cost_usd) m.stopped = true;
    try { job.ctrl && job.ctrl.abort(); } catch { /* 已经结束 */ }
    remember();
    if (![...jobs.values()].some((j) => j.room === job.room && !j.finished)) {
      try { onJob(job.room, false, 0); } catch { /* 场景特效出错不影响对话 */ }
    }
    if (job.conv === conv && open) {
      renderMessages();
      renderComposer();
      renderFullBar(); // 评审 e2e 问题 9：一轮结束后顶栏回到"下一轮"的模式，不再停在"（这一轮）"
    } else if (!lost) {
      const room = roomInfo(job.room);
      toast(`对话亭 · ${room ? room.name : job.room}：${m.error ? '这一轮出错了' : '回答好了'}`);
    }
    refreshList(job.room).then(() => {
      if (serverToday || !job.counted) refreshTodayCost(); // 服务器记完账后再取一次（停止的轮次也算一轮）
    });
    onState();
  }

  async function stopJob(job, scope = 'all') {
    if (!job || job.finished || job.stopping) return;
    const reply = job.hosted && scope === 'reply';
    if (!reply) job.stopping = true;
    queueStreamRender();
    try {
      await api('/api/chat/cancel', { method: 'POST', body: job.hosted ? { job_id: job.jobId, scope } : { job_id: job.jobId } });
      if (reply) { toast('已打断这段回答；后台运行的命令留着'); return; }
      setTimeout(() => {
        if (!job.finished) finishJob(job, {}); // 服务器会发 end；几秒还没到就自己收尾
      }, job.hosted ? 20000 : 6000);
    } catch (err) {
      job.stopping = false;
      toast(`停不下来：${err.message}`);
      queueStreamRender();
    }
  }

  function stopCurrent(scope) {
    if (!conv) return;
    const job = liveJobFor(conv.id);
    if (job) stopJob(job, scope || (job.hosted ? 'reply' : 'all'));
    else if (conv.pendingJob && !conv.pendingJob.finished) conv.pendingJob.stopRequested = true;
  }

  /** 服务器上还在跑的一轮：从头（after=0）读它的流，接在对话最后。服务器要等这一轮结束才存助手消息，所以不用删什么。 */
  function attachRunning(c, jobId, running = null) {
    if (!jobId || jobs.has(jobId)) return null;
    const last = c.messages[c.messages.length - 1];
    const msg = newAssistant({ model: last && last.model, effort: last && last.effort, profile: last && last.profile, ultracode: !!(last && last.ultracode) });
    c.messages.push(msg);
    c.scrollToEnd = true;
    const job = startJob({ jobId, convId: c.id, room: c.room, title: c.title, model: msg.model, conv: c, msg, after: 0 });
    if (running && running.mode) { job.hosted = true; job.mode = str(running.mode); } // 显示服务器上这一轮在用的模式（评审 A8）
    remember();
    return job;
  }

  /** 进行中的作业记在 localStorage：刷新页面后接着读流。 */
  function remember() {
    const active = [...jobs.values()].filter((j) => !j.finished).map((j) => ({ job_id: j.jobId, conversation_id: j.convId, room: j.room, title: j.title, model: j.model }));
    storageSet(ACTIVE_KEY, active.length ? active : null);
  }

  async function resumeStored() {
    const stored = arr(storageGet(ACTIVE_KEY, [])).map(obj).filter((x) => x.job_id && x.conversation_id);
    if (!stored.length) return;
    if (!(await loadConfig())) return;
    for (const s of stored.slice(0, 4)) {
      const c = { id: str(s.conversation_id), room: str(s.room), title: str(s.title), messages: [], loading: true, error: null, scrollToEnd: true };
      let running;
      try {
        const data = obj(await api(`/api/chat/conversation?id=${encodeURIComponent(c.id)}`));
        c.messages = arr(data.messages).map(fromStored);
        running = 'running_job' in data ? (data.running_job ? str(data.running_job) : null) : undefined;
      } catch { running = undefined; /* 读不到也照样试着续流 */ }
      c.loading = false;
      viewed.set(c.room, c);
      if (running === null && c.messages.length && c.messages[c.messages.length - 1].role === 'assistant') continue; // 不在的时候已经答完、存好了
      const jobId = running || str(s.job_id);
      // 旧版服务器不给 running_job：从头（after=0）重放这一轮，已经存下的回答用流里的替换掉
      if (running === undefined && c.messages.length && c.messages[c.messages.length - 1].role === 'assistant') c.messages.pop();
      const last = c.messages[c.messages.length - 1];
      const msg = newAssistant({ model: s.model || (last && last.model) || null, effort: last ? last.effort : null, profile: last ? last.profile : null, ultracode: !!(last && last.ultracode) });
      c.messages.push(msg);
      startJob({ jobId, convId: c.id, room: c.room, title: c.title, model: msg.model, conv: c, msg, after: 0 });
    }
    remember();
    if (open) {
      conv = viewed.get(sel.room) || conv;
      renderAll();
    }
  }

  // ---------- 打开、关闭 ----------
  async function openPanel(room) {
    build();
    if (!root) return;
    if (room && room !== sel.room) {
      if (conv) viewed.set(conv.room, conv);
      sel.room = room;
      savePrefs();
      const live = [...jobs.values()].find((j) => j.room === room && !j.finished);
      conv = viewed.get(room) || (live ? live.conv : null);
    }
    if (!conv || conv.room !== sel.room) {
      // 刷新页面后续上的对话、或者之前在这个房间看的对话
      const live = [...jobs.values()].find((j) => j.room === sel.room && !j.finished);
      conv = viewed.get(sel.room) || (live ? live.conv : null);
    }
    const wasOpen = open;
    open = true;
    root.hidden = false;
    document.body.classList.add('chat-open');
    if (!wasOpen) onOpen(); // 大面板一次只开一块：别的收起来（hud/index.js）
    renderAll();
    onState();
    const ok = await loadConfig();
    if (ok) {
      if (!roomInfo(sel.room)) sel.room = config.rooms[0]?.key || null;
      if (conv && conv.room !== sel.room) conv = viewed.get(sel.room) || null;
      renderAll();
      refreshList(sel.room);
      if (!todayAt || !sameLocalDay(todayAt, Date.now()) || Date.now() - todayAt > 120_000) refreshTodayCost();
      focusInput();
    } else {
      renderAll();
    }
  }

  /** 待办用：打开某个房间的某段对话（服务器上还在回答的那一轮会接着流式显示）。 */
  async function openConversationIn(room, id) {
    await openPanel(room);
    if (status !== 'ok' || !id || sel.room !== room) return;
    root.classList.remove('show-side');
    await openConversation(id);
  }

  /** 待办面板的按钮：打开这个项目专门处理待办的 Codex 终端（body 见 /api/todo/terminal）。 */
  async function openTodoTerminal(room, body) {
    await openPanel(room);
    if (status !== 'ok' || sel.room !== room) return;
    root.classList.remove('show-side');
    await showTodoTerminal(body);
  }

  /** 待办的“问 Codex”：在这个房间开一段新对话，把草稿填进输入框，等你自己改、自己发（不自动发）。 */
  async function openDraft(room, text) {
    await openPanel(room);
    if (status !== 'ok' || sel.room !== room) return;
    root.classList.remove('show-side');
    showConversation(null);
    const input = document.getElementById('chat-input');
    if (!input) return;
    input.value = str(text);
    autoGrow();
    renderComposer();
    if (window.innerWidth > 720) setTimeout(() => { input.focus(); input.setSelectionRange(input.value.length, input.value.length); }, 30);
  }

  function close() {
    if (!open) return;
    open = false;
    if (root) root.hidden = true;
    document.body.classList.remove('chat-open');
    const box = document.getElementById('chat-confirm');
    if (box && !box.hidden && box._cancel) box._cancel();
    onState();
  }

  /** Esc：先关确认框，再关面板。完整模式的确认卡 Esc 关不掉（只能答或停），这时 Esc 什么都不做。处理了返回 true。 */
  function onEscape() {
    if (!open) return false;
    const box = document.getElementById('chat-confirm');
    if (box && !box.hidden) {
      if (box._cancel) box._cancel();
      return true;
    }
    if ([...cards.values()].some((c) => conv && c.job.conv === conv)) return true;
    close();
    return true;
  }

  window.addEventListener('pagehide', (e) => {
    if (e.persisted) return;
    for (const j of jobs.values()) {
      j.detached = true;
      try { j.ctrl && j.ctrl.abort(); } catch { /* 忽略 */ }
    }
  });

  // 页面打开时，有进行中的对话就接着读
  if (token) setTimeout(() => resumeStored().catch((err) => debug('chat.resume', err)), 400);

  return {
    open: (room) => openPanel(room).catch((err) => debug('chat.open', err)),
    openConversationIn: (room, id) => openConversationIn(room, id).catch((err) => debug('chat.openConversation', err)),
    openTodoTerminal: (room, body) => openTodoTerminal(room, body).catch((err) => debug('chat.openTodoTerminal', err)),
    openDraft: (room, text) => openDraft(room, text).catch((err) => debug('chat.openDraft', err)),
    reloadConfig: () => loadConfig(true).catch((err) => debug('chat.reloadConfig', err)), // 在待办里配对之后
    openHubTask: (id) => openHubTask(id).catch((err) => debug('chat.openHubTask', err)),
    close,
    toggle: (room) => (open ? close() : openPanel(room).catch((err) => debug('chat.open', err))),
    isOpen: () => open,
    onEscape,
    busy: () => [...jobs.values()].filter((j) => !j.finished).length,
    waiting: () => toNumber(pending.count) || 0,
    room: () => sel.room,
    rooms: () => (config && config.rooms.length ? config.rooms : null),
    hasToken: () => !!token,
  };
}
