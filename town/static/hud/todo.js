/**
 * hud/todo.js —— 待办：必须由你拍板的事汇成一张清单（GET /api/todo），项目里的事可以直接回复（POST /api/todo/reply）。
 *
 * - 三段：接入流程和“要你批的”（中台卡片、实验协议、Lean 陈述、研究简报、人工节点）走审批台（hud/desk.js）：配对过的浏览器
 *   在这里看内容、点批准，也留着复制命令；“要你回复的”是各项目等你拍板、待你确认的事。
 * - 每个项目有一段专门处理待办的 Claude 终端（服务器的 term_rooms 列出这个浏览器能开的房间）：它把每件事为什么要你定、
 *   影响、推荐选项写进项目的 docs/todo-brief.json，这里显示在条目上（brief）。点选项 = 把“我选：…”打进那个终端，回车你按。
 * - 开不了终端时（没配对、完整模式关着）退回下面的回复框。
 * - 回复：可以点一个选项（单选，可不选），再写几句（可不写，两样不能都空）。服务器先把你的原话原样存档，再交给那个项目
 *   房间的 Claude；它只能改那个项目 docs/ 里的现状、决定、日志，不能运行命令。发出后在对话亭里打开这段对话看它回答。
 * - 角标 = 还要你动手的回复件数（待回复、已回复等入档、出错）+ 终端那组的件数；“可能已经不用你定”“到阶段再定”的不算。
 * - 面板开着时每 10 秒、关着时每 30 秒刷新；对话亭里有一轮答完时马上刷新。正在写回复时不重画，免得冲掉你写的字。
 * - 来自服务器的文字一律经过 esc()（显示前再 redact()）；令牌和对话亭一样从 <meta name="town-token"> 读。
 */

import { esc, icon, arr, obj, str, toNumber, safeColor, redact, storageGet, storageSet, parseLocalIso, fmtAgo } from './util.js';
import { readToken } from './chat.js';
import { createDesk } from './desk.js';

const STATE_TONE = { pending: 'wait', replying: 'live', answered: 'warn', recorded: 'ok', not_recorded: 'muted', error: 'bad' };
const GATE_ICON = { hub: 'hand', protocol: 'target', statement: 'gate', brief: 'book', human: 'gate' };
// 来源的短标签（完整来源在悬停里）
const SOURCE_TAGS = [['docs/NOW.md', 'NOW'], ['docs/DECISIONS.md', '待你确认'], ['overview.html', 'overview'],
  ['status.json', '摘要'], ['registry.json', '登记'], ['采集器快照', '快照']];
const OPEN_MS = 10_000;
const CLOSED_MS = 30_000;
const MAX_CHARS = 20000; // 和对话亭的单条上限一样（服务器以 town/config.json 的 chat.max_message_chars 为准）

const sourceTag = (s) => (SOURCE_TAGS.find(([k]) => str(s).startsWith(k)) || [null, str(s)])[1];

class TodoError extends Error {
  constructor(kind, message, status = 0, reply = null) {
    super(message || kind);
    this.kind = kind;
    this.status = status;
    this.code = reply && reply.code;
    this.output = reply && reply.output;
  }
}

/** 复制到剪贴板（安全上下文用 Clipboard API，否则退回 execCommand）。返回是否成功。 */
async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* 走下面的旧办法 */ }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  ta.remove();
  return ok;
}

/** “问 Claude”的草稿：说清是哪件事、要它帮什么，并写明批准由你自己在终端做。 */
export function askDraft(it) {
  const ref = str(it.ref);
  const title = str(it.title);
  if (it.gate === 'hub') {
    return `中台的决策卡片 #${ref}「${title}」在等我回复（我自己回，你不用替我运行任何命令）。帮我看看：这张卡是哪个任务、为什么要我批，同意和拒绝各会怎样？`;
  }
  if (it.gate === 'protocol') {
    return `实验协议 ${ref} 在等我批准（我自己批）。帮我读一下 experiments/${ref}/protocol.json 和 protocol.md：要跑什么、几个种子、主指标和判据是什么，有没有我批准前该先改的地方？`;
  }
  if (it.gate === 'human') {
    return `${str(it.short)}${ref ? `的 ${ref}` : '的一件事'}「${title}」在等我定。这是四个人工节点之一，我自己定，你不用替我记成决定，也不用改文档。帮我理一下：各个选项会怎样，你建议哪个、为什么？`;
  }
  if (it.gate === 'statement') {
    const path = str(arr(it.commands)[0] && arr(it.commands)[0].command);
    return `Lean 陈述 ${ref} 还没批准，审批包在 ${path}（我自己批）。帮我读审批包：自然语言命题和 Lean 陈述对得上吗？有没有比原意更强或更弱的假设、会不会空洞成立？`;
  }
  return `研究简报 research/briefs/${ref} 在等我确认（确认我自己来）。帮我逐节过一遍：哪些地方还空着，哪些假设、成功标准和放弃条件需要我拍板？`;
}

function normalize(d) {
  const items = arr(d.items).map(obj).filter((x) => x.key);
  const counts = obj(d.counts);
  return {
    generatedAt: str(d.generated_at),
    reply: items.filter((x) => x.kind === 'reply').map((x) => ({ ...x, options: arr(x.options).map(str), sources: arr(x.sources).map(str), notes: arr(x.notes).map(str) })),
    terminal: items.filter((x) => x.kind === 'terminal').map((x) => ({ ...x, commands: arr(x.commands).map(obj).filter((c) => c.command) })),
    asks: items.filter((x) => x.kind === 'chat_ask'), // 对话亭完整模式在等你确认的（完整内容只在对话面板的确认卡里）
    // 驾驶引擎的两样：没答的红线问题、没签的授权书。这里只列出来，回答和签字都在轨道岛（一处回答，不写两套）
    pilot: items.filter((x) => x.kind === 'autopilot_ask' || x.kind === 'autopilot_charter'),
    recorded: arr(d.recorded_recent).map(obj).filter((x) => x.key).map((x) => ({ ...x, notes: arr(x.notes).map(str) })),
    counts: {
      badge: toNumber(counts.badge) || 0, reply: toNumber(counts.reply) || 0, terminal: toNumber(counts.terminal) || 0, flows: toNumber(counts.flows) || 0,
      pilotAsk: toNumber(counts.autopilot_ask) || 0, pilotCharter: toNumber(counts.autopilot_charter) || 0,
      replying: toNumber(counts.replying) || 0, maybeDone: toNumber(counts.maybe_done) || 0, deferred: toNumber(counts.deferred) || 0,
    },
    termRooms: arr(d.term_rooms).map(str),
    briefs: obj(d.briefs),
    flows: arr(d.flows).map(obj),
    desk: { enabled: obj(d.desk).enabled === true, reason: obj(d.desk).reason ? str(obj(d.desk).reason) : '', oldServer: !d.desk },
    replyEnabled: d.reply_enabled === true,
    replyReason: d.reply_reason ? str(d.reply_reason) : '',
  };
}

export function createTodo({ chat, toast = () => {}, debug = () => {}, onOpen = () => {} } = {}) {
  const root = document.getElementById('todo');
  const body = document.getElementById('todo-body');
  const sub = document.getElementById('todo-sub');
  const button = document.getElementById('ctl-todo');
  const badge = document.getElementById('todo-badge');
  const token = readToken();

  let data = null;
  let status = token ? 'idle' : 'notoken'; // idle | ok | notoken | forbidden | missing | offline | error
  let statusText = '';
  let open = false;
  let timer = null;
  let soonTimer = null;
  let inflight = null;
  // key → {choice: 选中的选项文字或 null, text, error}。存文字不存序号：写回复期间清单在后台刷新过、选项变了时，
  // 发出去的必须是你看到并点下的那一个（不在新选项里就提示重选），不能按序号对到别的选项上
  const drafts = new Map();
  let composing = null; // 正在写回复的那一条
  let sending = false;
  let dirty = false; // 写回复时来了新数据：写完再重画
  let focusKey = null;
  let showRecorded = storageGet('todo-recorded-open', false) === true;

  // ---------- 请求 ----------
  async function api(path, { method = 'GET', payload = null } = {}) {
    if (!token) throw new TodoError('notoken', '没有令牌');
    let res;
    try {
      res = await fetch(path, {
        method, cache: 'no-store', credentials: 'same-origin',
        headers: payload ? { 'X-Town-Token': token, 'Content-Type': 'application/json' } : { 'X-Town-Token': token },
        body: payload ? JSON.stringify(payload) : undefined,
      });
    } catch {
      throw new TodoError('offline', '连不上小镇服务器');
    }
    let json = null;
    try {
      json = await res.json();
    } catch { /* 不是 JSON */ }
    if (!res.ok) {
      const kind = res.status === 403 ? 'forbidden' : res.status === 404 ? 'missing' : 'http';
      throw new TodoError(kind, (json && json.error) || `服务器返回 ${res.status}`, res.status, json);
    }
    return json;
  }

  const desk = createDesk({
    api, toast, getBody: () => body, getData: () => data, refresh: () => refresh(),
    repaint: () => render(),
    openHandover: (room, request) => goTerminal(room, request),
    onPaired: () => { if (chat.reloadConfig) chat.reloadConfig(); },
  });

  function refresh() {
    if (!token) {
      status = 'notoken';
      syncButton();
      if (open) render();
      return Promise.resolve();
    }
    if (inflight) return inflight;
    inflight = (async () => {
      try {
        data = normalize(obj(await api('/api/todo')));
        status = 'ok';
        statusText = '';
      } catch (err) {
        status = err instanceof TodoError && err.kind !== 'http' ? err.kind : 'error';
        statusText = err.message;
        debug('todo.refresh', err);
      } finally {
        inflight = null;
      }
      syncButton();
      if (open) {
        if (composing || desk.isOpen()) dirty = true;
        else render();
      }
    })();
    return inflight;
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (document.visibilityState !== 'hidden') await refresh();
      schedule();
    }, open ? OPEN_MS : CLOSED_MS);
  }

  function refreshSoon(ms = 800) {
    clearTimeout(soonTimer);
    soonTimer = setTimeout(() => refresh(), ms);
  }

  // ---------- 角标 ----------
  function syncButton() {
    const n = data ? data.counts.badge : 0;
    if (badge) {
      badge.hidden = !n;
      badge.textContent = n > 99 ? '99+' : String(n);
    }
    if (!button) return;
    button.setAttribute('aria-expanded', open ? 'true' : 'false');
    button.dataset.count = String(n);
    if (!token) button.title = '待办：要通过小镇服务器打开才能看';
    else if (!data) button.title = '待办：要你拍板的事';
    else button.title = n ? `待办：${n} 件要你处理（${data.asks.length ? `${data.asks.length} 个对话亭的确认，` : ''}${data.counts.flows ? `${data.counts.flows} 条接入流程在等你，` : ''}${data.counts.reply} 件可以直接回复，${data.counts.terminal} 件要你批）` : '待办：现在没有要你处理的事';
  }

  // ---------- 渲染 ----------
  const findItem = (key) => (data ? data.reply.find((x) => x.key === key) || data.terminal.find((x) => x.key === key) || data.recorded.find((x) => x.key === key) : null) || null;

  function stateCard(title, text, actions = '') {
    return `<div class="todo-state-card">${icon(status === 'notoken' ? 'lock' : 'warn')}<b>${title}</b>${text ? `<p>${text}</p>` : ''}${actions}</div>`;
  }

  /** 驾驶引擎的一条：没答的红线问题，或者没签的授权书。按钮跳到轨道岛对应的项目（回答、签字都在那里）。 */
  function pilotCard(it) {
    const isAsk = it.kind === 'autopilot_ask';
    const text = (x) => esc(redact(str(x)));
    const target = isAsk ? str(it.project) : `charter:${str(it.charter || it.project)}`;
    const sent = isAsk && it.sent && typeof it.sent === 'object' ? it.sent : null;
    const go = isAsk ? (sent ? '去轨道岛看' : '去轨道岛回答') : (it.can_sign === false ? '看授权书' : '看授权书并签字');
    return `<article class="todo-item" data-pilot-key="${esc(str(it.key))}">
      <div class="todo-top">
        <span class="todo-proj" style="--pc:${safeColor(it.color, '#8a8f99')}" title="${text(it.project_name || it.short || it.project)}"><i aria-hidden="true"></i>${text(it.short || it.project)}</span>
        ${it.mode_label ? `<span class="todo-flag">${text(it.mode_label)}</span>` : ''}
        <span class="todo-gate">${icon(isAsk ? 'warn' : 'seal')}${isAsk ? `红线${it.red_line_label || it.red_line ? ` · ${text(it.red_line_label || it.red_line)}` : ''}` : '授权书'}</span>
        ${isAsk && it.blocking === true ? '<span class="todo-chip-state" data-tone="bad">挡着路</span>' : ''}
        ${sent ? `<span class="todo-chip-state" data-tone="ok">已回答“${text(sent.option)}”，等引擎读走</span>` : ''}
        ${it.wait_days != null ? `<span class="todo-wait">${esc(waitText(it.wait_days))}</span>` : ''}
      </div>
      <div class="todo-q">${text(it.title)}</div>
      ${it.detail ? `<div class="todo-line todo-note-line" data-tone="warn"><span>${text(it.detail)}</span></div>` : ''}
      ${it.why_you ? `<div class="todo-line"><b>为什么要你定</b><span>${text(it.why_you)}</span></div>` : ''}
      ${it.impact ? `<div class="todo-line"><b>影响</b><span>${text(it.impact)}</span></div>` : ''}
      <div class="todo-foot"><div class="todo-meta"></div><div class="todo-actions"><button type="button" class="btn todo-reply" data-ap-open="${esc(target)}">${icon(isAsk ? 'rails' : 'pen')}<span>${go}</span></button></div></div>
    </article>`;
  }

  function render() {
    if (!root || !body) return;
    dirty = false;
    if (sub) sub.textContent = subText();
    root.classList.toggle('is-desk', desk.isOpen());
    if (desk.isOpen()) {
      desk.draw();
      return;
    }
    if (status === 'notoken') {
      body.innerHTML = stateCard('要通过小镇服务器打开才能看待办', '在终端运行 <code>python3 town/server.py</code>，然后打开它打印的地址。直接打开静态文件时页面里没有令牌。');
      return;
    }
    if (!data) {
      if (status === 'idle') body.innerHTML = '<div class="todo-loading"><span class="chat-spinner" aria-hidden="true"></span>读取待办…</div>';
      else if (status === 'forbidden') body.innerHTML = stateCard('请求被拦下了（403）', '小镇服务器重启后令牌会变，刷新页面就好。', '<button type="button" class="btn" data-todo-reload>刷新页面</button>');
      else if (status === 'missing') body.innerHTML = stateCard('这个小镇服务器还没有待办功能', '需要新版的 <code>town/server.py</code>：更新后重启服务器，再刷新页面。');
      else body.innerHTML = stateCard(status === 'offline' ? '连不上小镇服务器' : '待办读不出来', esc(redact(statusText)), '<button type="button" class="btn" data-todo-retry>再试一次</button>');
      return;
    }
    const pending = data.reply.filter((x) => x.bucket === 'pending');
    const later = data.reply.filter((x) => x.bucket !== 'pending');
    const parts = [];
    if (status !== 'ok') parts.push(`<div class="todo-stale">${icon('warn')}<span>刚才没刷新成功（${esc(redact(statusText))}），下面是上一次的清单</span></div>`);
    if (!data.replyEnabled && data.replyReason) parts.push(`<div class="todo-stale">${icon('lock')}<span>${esc(redact(data.replyReason))}</span></div>`);
    if (data.asks.length) {
      parts.push(`<section class="todo-sec"><h3 class="sec-title">${icon('hand')}对话亭在等你确认<span class="count" data-hot="1">${data.asks.length}</span></h3><div class="todo-list">${data.asks.map(askCard).join('')}</div></section>`);
    }
    if (data.pilot.length) {
      const hot = data.pilot.filter((x) => x.counted !== false).length;
      parts.push(`<section class="todo-sec"><h3 class="sec-title">${icon('rails')}驾驶引擎在等你<span class="count" data-hot="${hot ? 1 : 0}">${data.pilot.length}</span><span class="todo-sec-note">红线问题和授权书：只有你能定</span></h3><div class="todo-list">${data.pilot.map(pilotCard).join('')}</div></section>`);
    }
    parts.push(desk.sectionHtml());
    parts.push(`<section class="todo-sec"><h3 class="sec-title">${icon('reply')}要你回复的<span class="count" data-hot="${data.counts.reply ? 1 : 0}">${data.counts.reply}</span>${data.counts.replying ? `<span class="todo-sec-note">${data.counts.replying} 件在回复中</span>` : ''}</h3>`);
    if (!pending.length) parts.push('<p class="empty">没有等你回复的事</p>');
    for (const room of [...new Set(pending.map((x) => x.room))]) {
      const group = pending.filter((x) => x.room === room);
      parts.push(groupHead(group[0]));
      parts.push(`<div class="todo-list">${group.map(replyCard).join('')}</div>`);
    }
    if (later.length) {
      parts.push(`<h4 class="todo-sub-title">可能已经不用你定、到阶段再定的<span class="muted">（不算进角标）</span></h4><div class="todo-list is-later">${later.map(replyCard).join('')}</div>`);
    }
    parts.push('</section>');
    parts.push(`<section class="todo-sec"><h3 class="sec-title">${icon('gate')}要你批的<span class="count" data-hot="${data.terminal.length ? 1 : 0}">${data.terminal.length}</span></h3>`);
    parts.push('<p class="todo-blurb">中台的卡片和四个批准节点（研究简报、Lean 陈述、实验协议、投稿）只能你本人定：配对过的浏览器在这里看内容、点批准，Claude 点不了。想在终端里做也可以，命令在卡片里。</p>');
    parts.push(data.terminal.length ? `<div class="todo-list">${data.terminal.map(terminalCard).join('')}</div>` : '<p class="empty">现在没有要你批的事</p>');
    parts.push('</section>');
    if (data.recorded.length) {
      parts.push(`<details class="todo-recorded" ${showRecorded ? 'open' : ''}><summary>${icon('check')}最近已记<span class="count">${data.recorded.length}</span></summary><div class="todo-list">${data.recorded.map(recordedCard).join('')}</div></details>`);
    }
    body.innerHTML = parts.join('');
    restoreComposer();
  }

  function subText() {
    if (!data) return '';
    const bits = [`${data.counts.reply} 件等你回复`, `${data.counts.terminal} 件要你批`];
    if (data.counts.flows) bits.unshift(`${data.counts.flows} 条接入流程在等你`);
    if (data.counts.maybeDone || data.counts.deferred) bits.push(`另有 ${data.counts.maybeDone + data.counts.deferred} 件可能不用定或到阶段再定`);
    return bits.join(' · ');
  }

  function waitText(n) {
    const v = toNumber(n);
    return v == null ? '' : `等了 ${v} 天`; // 和决策墙的“已等 N 天”同一个数（采集器第一次看到起算的至少值）
  }

  function askCard(it) {
    const since = parseLocalIso(it.since);
    const left = toNumber(it.wait_left_s);
    const bits = [since ? `等了 ${fmtAgo(since)}` : '', left != null ? `还剩 ${Math.max(0, Math.round(left / 60))} 分钟` : ''].filter(Boolean).join(' · ');
    return `<article class="todo-item todo-ask" data-todo-key="${esc(it.key)}">
      <div class="todo-row">${projectTag(it)}<span class="todo-q">${esc(redact(it.title || 'Claude 有事等你确认'))}</span></div>
      <div class="todo-meta">${esc(bits)}</div>
      <div class="todo-actions"><button type="button" class="btn btn-warn" data-todo-goask="${esc(it.room)}" data-conv="${esc(it.conversation_id)}">${icon('chat')}<span>去确认</span></button></div>
    </article>`;
  }

  function projectTag(it) {
    return `<span class="todo-proj" style="--pc:${safeColor(it.color, '#8a8f99')}" title="${esc(it.project_name || it.short || it.project)}"><i aria-hidden="true"></i>${esc(it.short || it.project)}</span>`;
  }

  const canTerm = (it) => !!(it.room && data.termRooms.includes(it.room));

  /** 一个项目的待办开头：这个项目那段待办终端的入口。 */
  function groupHead(it) {
    if (!it.room) return '';
    const brief = obj(data.briefs[it.room]);
    const missing = toNumber(brief.missing) || 0;
    const on = canTerm(it);
    const label = !on ? '待办终端' : missing ? `让 Claude 整理（${missing} 件）` : '打开待办终端';
    const bad = brief.status === 'bad' ? `<span class="todo-why">docs/todo-brief.json 写坏了，整理一次会重写</span>` : '';
    return `<div class="todo-group-head" data-todo-room="${esc(it.room)}">${projectTag(it)}${bad}
      <button type="button" class="btn ghost" data-todo-brief ${on ? `title="${missing ? '用你的额度：Claude 读项目文档，写出为什么要你定、影响和推荐选项' : '这个项目一直是同一段对话'}"` : 'disabled title="先在对话亭里配对这个浏览器"'}>${icon('terminal')}<span>${label}</span></button>
    </div>`;
  }

  /** Claude 整理好的：为什么要你定、影响。整理前的条目说明一下，问题改过的提醒可能过时。 */
  function briefLines(it) {
    const brief = it.brief ? obj(it.brief) : null;
    const why = (brief && brief.why_you) || it.why_you;
    const impact = (brief && brief.impact) || it.impact;
    const lines = [];
    if (why) lines.push(`<div class="todo-line todo-brief-line"><b>为什么要你定</b><span>${esc(redact(why))}</span></div>`);
    if (impact) lines.push(`<div class="todo-line todo-brief-line"><b>影响</b><span>${esc(redact(impact))}</span></div>`);
    if (brief && brief.stale) lines.push('<div class="todo-line todo-note-line" data-tone="warn">问题改过了，这份说明可能过时，整理一次会更新</div>');
    return lines;
  }

  /** 选项：每个写清选了会怎样，推荐的排最前。能开终端时点了就打进终端，开不了时打开回复框。 */
  function pickList(it, clickable) {
    const rows = it.brief && arr(it.brief.options).length ? arr(it.brief.options).map(obj) : arr(it.options).map((label) => ({ label }));
    if (!rows.length) return '';
    const reason = it.brief && it.brief.recommend_reason;
    return `<div class="todo-picks">${rows.map((o) => `<${clickable ? `button type="button" data-todo-pick="${esc(o.label)}"` : 'div'} class="todo-pick${o.recommended ? ' is-rec' : ''}">
        <span class="todo-pick-top"><b>${esc(redact(str(o.label)))}</b>${o.recommended ? '<em>推荐</em>' : ''}</span>
        ${o.effect ? `<span class="todo-pick-effect">${esc(redact(str(o.effect)))}</span>` : ''}
      </${clickable ? 'button' : 'div'}>`).join('')}</div>${reason ? `<div class="todo-line todo-brief-line"><b>为什么推荐</b><span>${esc(redact(str(reason)))}</span></div>` : ''}`;
  }

  function replyCard(it) {
    const editing = composing === it.key;
    const term = canTerm(it);
    const tags = [...new Set(it.sources.map(sourceTag))];
    const replying = it.state === 'replying';
    const canReply = it.can_reply && data.replyEnabled && !replying;
    const why = !it.can_reply ? str(it.reply_note) : !data.replyEnabled ? data.replyReason : replying ? '上一轮回复还没结束' : '';
    const lines = briefLines(it);
    if (!it.brief && term) lines.push('<div class="todo-line muted">还没整理：点上面的“让 Claude 整理”，它会写出为什么要你定、影响和推荐选项</div>');
    if (!editing) lines.push(pickList(it, !replying && (term || canReply)));
    if (it.options_text) lines.push(`<div class="todo-line"><b>选项</b><span>${esc(redact(it.options_text))}</span></div>`);
    if (it.recommendation && !it.brief) lines.push(`<div class="todo-line"><b>建议</b><span>${esc(redact(it.recommendation))}</span></div>`);
    if (it.blocked) lines.push(`<div class="todo-line"><b>卡住了</b><span>${esc(redact(it.blocked))}</span></div>`);
    if (it.confirm_text) lines.push(`<div class="todo-line"><b>待你确认</b><span>${esc(redact(it.confirm_text))}</span></div>`);
    if (it.done_like && it.done_note) lines.push(`<div class="todo-line"><b>可能已定</b><span>${esc(redact(it.done_note))}</span></div>`);
    if (it.state_note) lines.push(`<div class="todo-line todo-note-line" data-tone="${STATE_TONE[it.state] || 'muted'}">${esc(redact(it.state_note))}</div>`);
    return `<article class="todo-item${editing ? ' is-editing' : ''}${focusKey === it.key ? ' is-focus' : ''}" data-todo-key="${esc(it.key)}" data-state="${esc(it.state)}">
      <div class="todo-top">
        ${projectTag(it)}
        ${it.id ? `<code class="todo-id">${esc(it.id)}</code>` : '<span class="todo-id is-none">无编号</span>'}
        <span class="todo-chip-state" data-tone="${STATE_TONE[it.state] || 'muted'}">${esc(it.state_label || '')}</span>
        ${it.bucket === 'maybe_done' ? '<span class="todo-flag">可能已经不用你定</span>' : ''}
        ${it.bucket === 'deferred' ? `<span class="todo-flag">到阶段再定${it.when ? `：${esc(redact(it.when))}` : ''}</span>` : ''}
        <span class="todo-wait">${esc(waitText(it.wait_days))}</span>
      </div>
      <div class="todo-q">${esc(redact(it.question))}</div>
      ${lines.join('')}
      <div class="todo-foot">
        <div class="todo-meta">
          <span class="todo-tags" title="来源：${esc(it.sources.join('、'))}">${tags.map((t) => `<span class="todo-tag">${esc(t)}</span>`).join('')}</span>
          ${it.answer_in ? `<span>原来在哪答：${esc(redact(it.answer_in))}</span>` : ''}
          ${why && !replying ? `<span class="todo-why">${esc(redact(why))}</span>` : ''}
        </div>
        ${editing ? '' : `<div class="todo-actions">
          ${it.conversation_id && it.room ? `<button type="button" class="btn ghost" data-todo-conv>${icon('chat')}<span>看对话</span></button>` : ''}
          ${term ? `<button type="button" class="btn todo-reply" data-todo-discuss title="打一句话到这个项目的待办终端，回车你按">${icon('terminal')}<span>和 Claude 商量</span></button>` : `<button type="button" class="btn todo-reply" data-todo-reply ${canReply ? '' : 'disabled'} ${why ? `title="${esc(why)}"` : ''}>${icon('reply')}<span>${it.state === 'error' ? '重试' : '回复'}</span></button>`}
        </div>`}
      </div>
      ${editing ? composerHtml(it) : ''}
    </article>`;
  }

  function composerHtml(it) {
    const d = drafts.get(it.key) || { choice: null, text: '', error: null };
    const where = it.docs
      ? `Claude 只能改 <code>${esc(redact(`${it.room_label || it.short}/docs/`))}</code> 里的现状、决定、日志，不能运行命令`
      : '这个项目还没建档：Claude 只回答，不改文件（你的回复照样原样存进小镇的记录）';
    const empty = d.choice == null && !d.text.trim();
    return `<div class="todo-compose">
      ${it.options.length ? `<div class="todo-chips" role="radiogroup" aria-label="选一个（可以不选）">${it.options.map((o, i) => `<button type="button" class="todo-choice" role="radio" aria-checked="${d.choice === o ? 'true' : 'false'}" data-todo-choice="${i}">${esc(redact(o))}</button>`).join('')}</div>` : ''}
      <textarea class="todo-text" rows="3" maxlength="${MAX_CHARS}" placeholder="写下你的决定或问题，会原样存档" aria-label="你的回复">${esc(d.text)}</textarea>
      <div class="todo-note">${icon('lock')}<span>${where}</span></div>
      ${d.error ? `<div class="todo-err">${icon('warn')}<span>${esc(redact(d.error))}</span></div>` : ''}
      <div class="todo-compose-foot">
        <span class="todo-hint">点的选项和写的字原样存档，Claude 记的时候只能照抄（⌘/Ctrl + Enter 发送）</span>
        <button type="button" class="btn ghost" data-todo-cancel>取消</button>
        <button type="button" class="btn todo-send" data-todo-send ${sending || empty ? 'disabled' : ''}>${icon('send')}<span>${sending ? '发送中…' : '发送'}</span></button>
      </div>
    </div>`;
  }

  function terminalCard(it) {
    const cmdRows = it.commands.map((c, i) => `<div class="cmd todo-cmd"><code>${esc(c.command)}</code><button type="button" class="copy-btn" data-todo-copy="${i}" title="${esc(c.label || '')}">${icon('copy')}<span>${c.kind === 'path' ? '复制路径' : '复制命令'}</span></button></div>${c.label ? `<div class="cmd-alt">${esc(c.label)}</div>` : ''}`).join('');
    // 配对过的浏览器主路是审批台，命令收起来；开不了审批台时命令就是唯一的路，摊开
    const cmds = !cmdRows ? '' : data.desk.enabled ? `<details class="desk-cmds"><summary>在终端里做</summary>${cmdRows}</details>` : cmdRows;
    return `<article class="todo-item todo-term" data-todo-key="${esc(it.key)}" data-gate="${esc(it.gate)}">
      <div class="todo-top">
        <span class="todo-gate">${icon(GATE_ICON[it.gate] || 'hand')}${esc(it.gate_label || '')}</span>
        ${it.ref ? `<code class="todo-id">${esc(it.ref)}</code>` : ''}
        <span class="todo-wait">${esc(waitText(it.wait_days))}</span>
      </div>
      <div class="todo-q">${esc(redact(it.title))}</div>
      ${it.detail ? `<div class="todo-line muted">${esc(redact(it.detail))}</div>` : ''}
      ${briefLines(it).join('')}
      ${it.brief ? pickList(it, false) : ''}
      ${cmds}
      ${it.note ? `<div class="todo-line todo-note-line" data-tone="warn">${esc(redact(it.note))}</div>` : ''}
      <div class="todo-foot">
        <div class="todo-meta"><span>${esc(redact(it.how || ''))}</span></div>
        <div class="todo-actions">
          ${it.gate === 'human' && canTerm(it) ? `<button type="button" class="btn ghost" data-todo-discuss title="打一句话到这个项目的待办终端，回车你按">${icon('terminal')}<span>和 Claude 商量</span></button>` : `<button type="button" class="btn ghost" data-todo-ask ${it.room ? 'title="打开对话亭，填好一段草稿（不自动发）"' : 'disabled title="没有可用的对话房间"'}>${icon('chat')}<span>问 Claude</span></button>`}
          <button type="button" class="btn todo-send" data-desk-open="${esc(it.key)}" ${data.desk.enabled ? '' : 'disabled title="先配对这个浏览器"'}>${icon('gate')}<span>看内容，在这里批</span></button>
        </div>
      </div>
    </article>`;
  }

  function recordedCard(it) {
    const where = it.where && it.where.section ? `${str(it.where.file || 'docs/DECISIONS.md')}「${str(it.where.section)}」` : it.tail ? str(it.tail) : '';
    return `<article class="todo-item todo-rec" data-todo-key="${esc(it.key)}" data-state="${esc(it.state)}">
      <div class="todo-top">${projectTag(it)}${it.id ? `<code class="todo-id">${esc(it.id)}</code>` : ''}<span class="todo-chip-state" data-tone="${STATE_TONE[it.state] || 'ok'}">${esc(it.state_label || '已记')}</span></div>
      <div class="todo-q">${esc(redact(it.question || ''))}</div>
      ${where ? `<div class="todo-line muted">${esc(redact(where))}</div>` : ''}
      ${it.notes.map((n) => `<div class="todo-line todo-note-line" data-tone="warn">${esc(redact(n))}</div>`).join('')}
      ${it.conversation_id && it.room ? `<div class="todo-foot"><div class="todo-meta"></div><div class="todo-actions"><button type="button" class="btn ghost" data-todo-conv>${icon('chat')}<span>看对话</span></button></div></div>` : ''}
    </article>`;
  }

  /** 重画后把正在写的回复框找回来（光标放到最后）。 */
  function restoreComposer() {
    if (!composing) {
      if (focusKey) {
        const el = body.querySelector(`[data-todo-key="${CSS.escape(focusKey)}"]`);
        if (el) el.scrollIntoView({ block: 'nearest' });
      }
      return;
    }
    const card = body.querySelector(`[data-todo-key="${CSS.escape(composing)}"]`);
    const ta = card && card.querySelector('.todo-text');
    if (!card || !ta) {
      composing = null;
      return;
    }
    card.scrollIntoView({ block: 'nearest' });
    if (window.innerWidth > 720 && document.activeElement !== ta) {
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
    }
  }

  // ---------- 动作 ----------
  function startCompose(it) {
    if (!it || it.kind !== 'reply') return;
    if (!data.replyEnabled) {
      toast(data.replyReason || '现在回复不了');
      return;
    }
    if (it.state === 'replying') {
      toast('这条上一轮回复还没结束，等它答完');
      return;
    }
    if (!drafts.has(it.key)) {
      // 重试：带上上一次点的选项和写的字（存档里的原话清洗过，发之前你可以改）
      const last = it.state === 'error' && it.last_reply ? obj(it.last_reply) : null;
      const prev = last && last.choice != null ? str(last.choice) : null;
      drafts.set(it.key, { choice: prev != null && it.options.includes(prev) ? prev : null, text: last ? str(last.words) : '', error: null });
    }
    composing = it.key;
    render();
  }

  function cancelCompose() {
    composing = null;
    render(); // 写回复期间攒下的新数据（dirty）也一起画上
  }

  function syncSendButton(card, d) {
    const btn = card && card.querySelector('[data-todo-send]');
    if (btn) btn.disabled = sending || (d.choice == null && !d.text.trim());
  }

  /** 写回复期间清单在后台刷新过，这件待办已经不在“要你回复的”里了（记进文档了，或者 NOW 里删了）：
   *  收起回复框（写的字留在 drafts 里），画出新的清单。处理了返回 true。 */
  function staleCompose(key) {
    if (!data || data.reply.some((x) => x.key === key)) return false;
    if (composing === key) composing = null;
    toast('这件待办刚刚变了（可能已经记进文档了），看一眼新的清单');
    render();
    return true;
  }

  async function send(it) {
    const d = drafts.get(it.key);
    if (!d || sending) return;
    if (staleCompose(it.key)) return;
    if (d.choice != null && !it.options.includes(d.choice)) {
      // 写回复期间清单刷新过，这件待办的选项变了：不猜，让你看着新的选项重选
      d.choice = null;
      d.error = '这件待办的选项刚刚变了，请看一眼新的选项再选';
      render();
      return;
    }
    const choice = d.choice;
    if (choice == null && !d.text.trim()) {
      d.error = '选一个选项，或者写几句话再发';
      render();
      return;
    }
    sending = true;
    d.error = null;
    render();
    try {
      const res = obj(await api('/api/todo/reply', { method: 'POST', payload: { key: it.key, choice, text: d.text } }));
      drafts.delete(it.key);
      composing = null;
      sending = false;
      toast('已原样存档，交给 Claude 记录；回答在对话亭里');
      close();
      if (res.conversation_id && chat) chat.openConversationIn(str(res.room || it.room), str(res.conversation_id));
      refreshSoon(1200);
    } catch (err) {
      sending = false;
      d.error = err.kind === 'forbidden' ? '请求被拦下了（403）：刷新页面再试' : err.kind === 'offline' ? '连不上小镇服务器，没发出去' : `没发出去：${err.message}`;
      if (err.status === 409) refreshSoon(0);
      render();
    }
  }

  function goTerminal(room, body) {
    close();
    chat.openTodoTerminal(room, body);
    refreshSoon(1200);
  }

  async function copyCommand(it, index, btn) {
    const c = it.commands[index];
    if (!c) return;
    const ok = await copyText(c.command);
    toast(ok ? (c.kind === 'path' ? '已复制审批包的路径，先读审批包' : '已复制，到终端里粘贴运行') : '复制不了，请手动选中');
    if (ok && btn) {
      btn.classList.add('done');
      btn.innerHTML = `${icon('check')}<span>已复制</span>`;
      setTimeout(() => {
        btn.classList.remove('done');
        btn.innerHTML = `${icon('copy')}<span>${c.kind === 'path' ? '复制路径' : '复制命令'}</span>`;
      }, 1800);
    }
  }

  function onClick(e) {
    const t = e.target;
    if (t.closest('#todo-close')) {
      close();
      return;
    }
    if (t.closest('#todo-refresh')) {
      refresh();
      return;
    }
    if (desk.onClick(t)) return;
    if (t.closest('[data-todo-reload]')) {
      location.reload();
      return;
    }
    if (t.closest('[data-todo-retry]')) {
      status = 'idle';
      render();
      refresh();
      return;
    }
    const go = t.closest('[data-todo-goask]');
    if (go) { // 完整模式的确认卡只在对话面板里（显示原文的逻辑只放一处）
      close();
      chat.openConversationIn(go.dataset.todoGoask, go.dataset.conv);
      return;
    }
    const head = t.closest('[data-todo-brief]') && t.closest('[data-todo-room]');
    if (head) {
      goTerminal(head.dataset.todoRoom, { action: 'brief' });
      return;
    }
    const card = t.closest('[data-todo-key]');
    // 正在写的回复框里点了什么，这件待办却已经不在“要你回复的”里了：收起回复框（不然按钮全都没反应）
    if (card && t.closest('.todo-compose') && staleCompose(card.dataset.todoKey)) return;
    const it = card ? findItem(card.dataset.todoKey) : null;
    if (!it) return;
    if (t.closest('[data-todo-pick]')) {
      const label = t.closest('[data-todo-pick]').dataset.todoPick;
      if (canTerm(it)) goTerminal(it.room, { action: 'decide', key: it.key, choice: label });
      else if (it.options.includes(label)) {
        startCompose(it);
        drafts.get(it.key).choice = label;
        render();
      }
    } else if (t.closest('[data-todo-discuss]')) {
      goTerminal(it.room, { action: 'discuss', key: it.key });
    } else if (t.closest('[data-todo-reply]')) {
      startCompose(it);
    } else if (t.closest('[data-todo-cancel]')) {
      cancelCompose();
    } else if (t.closest('[data-todo-choice]')) {
      const d = drafts.get(it.key);
      const btn = t.closest('[data-todo-choice]');
      if (!d || staleCompose(it.key)) return;
      // 认按钮上显示的字（页面画的是你看到的那一版选项；后台刷新过的新清单可能已经不一样了）。
      // 新清单里没有这个字就不按序号去对——那会选中你没看到的另一个选项：清掉，画出新的选项让你重选
      const picked = btn.textContent;
      const label = it.options.find((o) => redact(o) === picked);
      if (label == null) {
        d.choice = null;
        d.error = '这件待办的选项刚刚变了，请看一眼新的选项再选';
        render();
        return;
      }
      d.choice = d.choice === label ? null : label; // 再点一次取消
      for (const b of card.querySelectorAll('[data-todo-choice]')) b.setAttribute('aria-checked', b === btn && d.choice != null ? 'true' : 'false');
      syncSendButton(card, d);
    } else if (t.closest('[data-todo-send]')) {
      send(it);
    } else if (t.closest('[data-todo-conv]')) {
      if (it.room && it.conversation_id && chat) {
        close();
        chat.openConversationIn(it.room, it.conversation_id);
      }
    } else if (t.closest('[data-todo-copy]')) {
      copyCommand(it, Number(t.closest('[data-todo-copy]').dataset.todoCopy), t.closest('[data-todo-copy]'));
    } else if (t.closest('[data-todo-ask]')) {
      if (it.room && chat) {
        close();
        chat.openDraft(it.room, askDraft(it));
      }
    }
  }

  // ---------- 打开、关闭 ----------
  function openPanel(key = null) {
    if (!root) return;
    const wasOpen = open;
    open = true;
    root.hidden = false;
    if (!wasOpen) onOpen();
    focusKey = key || null;
    syncButton();
    render();
    refresh().then(() => {
      if (!focusKey || !data) return;
      // 从决策墙点过来的编号（项目:编号）；HQ- 的事归总体管理，按编号再找一次
      const id = focusKey.split(':').pop();
      const it = data.reply.find((x) => x.key === focusKey) || data.reply.find((x) => x.id && x.id === id);
      if (it) {
        focusKey = it.key;
        if (!canTerm(it) && it.can_reply && data.replyEnabled && it.state !== 'replying') startCompose(it);
        else render();
      } else {
        toast('待办里找不到这件事（可能已经记进文档了）');
      }
    });
    schedule();
  }

  function close() {
    if (!open) return false;
    if (desk.isOpen()) { // 详情页开着：Esc、关闭都先回到清单
      desk.back();
      return true;
    }
    open = false;
    composing = null; // 写了一半的字留在 drafts 里，下次点“回复”还在
    focusKey = null;
    if (root) root.hidden = true;
    syncButton();
    schedule();
    return true;
  }

  if (root) {
    root.addEventListener('click', onClick);
    root.addEventListener('input', (e) => {
      if (desk.onInput(e.target)) return;
      if (!e.target.matches('.todo-text')) return;
      const card = e.target.closest('[data-todo-key]');
      const d = card && drafts.get(card.dataset.todoKey);
      if (!d) return;
      d.text = e.target.value;
      syncSendButton(card, d);
    });
    root.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && e.target.matches('.todo-text')) {
        e.preventDefault();
        const card = e.target.closest('[data-todo-key]');
        if (!card || staleCompose(card.dataset.todoKey)) return;
        const it = findItem(card.dataset.todoKey);
        if (it) send(it);
      }
    });
    root.addEventListener('toggle', (e) => {
      desk.onToggle(e.target);
      if (e.target.matches('.todo-recorded')) {
        showRecorded = e.target.open;
        storageSet('todo-recorded-open', showRecorded);
      }
    }, true);
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') refreshSoon(300);
  });

  syncButton();
  if (token) setTimeout(() => refresh().catch((err) => debug('todo.first', err)), 700);
  schedule();

  return {
    open: openPanel,
    /** 指挥室的按钮：打开待办，直接到这条接入流程现在要做的那一步。 */
    openFlow: (protocol) => {
      openPanel();
      refresh().then(() => {
        const flow = data && data.flows.find((f) => f.protocol === protocol);
        const step = flow && (arr(flow.steps).map(obj).find((s) => s.current) || arr(flow.steps).map(obj)[0]);
        const btn = step && body && body.querySelector(`[data-desk-open="${CSS.escape(step.key)}"]`);
        if (btn) btn.click();
      });
    },
    close,
    toggle: () => (open ? close() : openPanel()),
    isOpen: () => open,
    refresh,
    refreshSoon,
    hasToken: () => !!token,
    count: () => (data ? data.counts.badge : 0),
    counts: () => (data ? data.counts : null),
    pilot: () => (data ? data.pilot : []), // 驾驶引擎的两样（红线问题带 sent：答了、引擎还没读走）
  };
}
