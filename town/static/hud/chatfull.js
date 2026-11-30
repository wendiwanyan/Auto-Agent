/**
 * hud/chatfull.js —— 对话亭「完整模式」的页面部件（hud/chat.js 用）：
 * - 确认卡：运行命令、改文件、看网页、提问框、四个人工节点的提问、计划审批。卡上的原文一律用 textContent 渲染；
 *   服务器已经把看不见的字符换成 ⟨U+202E⟩、⟨CR⟩、↵、⇥ 这类记号，这里只把记号标出来。不截断，内容区可以滚动。
 * - 防误点：卡出现或内容换了以后 600 毫秒内按钮点不了；页面重新可见、得到焦点时重新计；回车不等于允许；Esc 关不掉卡。
 * - 同意框：硬拦的 / 靠你看卡的分两段写（评审 A6），列出这个房间会替你放行或自动运行的东西（评审 A2）。
 * - 配对框：配对码只显示在系统弹窗里，页面里输一次（评审 A1）。
 */

import { icon } from './util.js';

export const LOCK_MS = 600;
const MARK = /⟨(?:U\+[0-9A-F]{4,6}|CR)⟩|↵|⇥/g;
export const MODE_LABELS = { auto: '自动（auto）', manual: '每步都问', acceptEdits: '自动接受改文件', plan: '只做计划' };
export const MODE_HELP = {
  auto: '和终端的 auto 一样：命令和改文件由分类模型审，不弹卡；小镇硬拦的照样拦，解码后执行、挨着批准脚本的命令这几类还会问你',
  manual: '改文件、运行不是只读的命令、看白名单外的网页、房间外读写都先问你；只读的（读文件、ls）不问',
  acceptEdits: '房间里普通文件的改动替你点允许；命令、网页、房间外、CLAUDE.md 导入的文档和 docs/ 下的固定文档照样问你',
  plan: '只做计划：Codex 先写计划，你批准了再动手；命令照样问你',
};

/** 小工具：建一个元素，文字一律用 textContent。 */
export function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = String(text);
  return node;
}

/** 一段显示用的原文：记号包成红色小块（textContent），别的照原样。 */
export function markedText(text) {
  const frag = document.createDocumentFragment();
  const s = String(text ?? '');
  let last = 0;
  for (const m of s.matchAll(MARK)) {
    if (m.index > last) frag.appendChild(document.createTextNode(s.slice(last, m.index)));
    const mark = el('span', m[0] === '↵' || m[0] === '⇥' ? 'ask-ws' : 'ask-mark', m[0]);
    frag.appendChild(mark);
    last = m.index + m[0].length;
  }
  if (last < s.length) frag.appendChild(document.createTextNode(s.slice(last)));
  return frag;
}

function pre(text, cls = 'ask-pre') {
  const node = el('pre', cls);
  node.appendChild(markedText(text));
  return node;
}

function button(label, decision, cls = 'btn') {
  const b = el('button', cls, label);
  b.type = 'button';
  b.dataset.decision = decision;
  return b;
}

function fmtLeft(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** 卡上的倒计时文字。到时的动作取决于有没有后台任务（评审 e2e 问题 11）：有后台任务只拒绝这一步，否则拒绝并停下这一轮。 */
export function countdownText(ask, hasBackground) {
  const left = (ask.deadline_local - Date.now()) / 1000;
  const act = hasBackground ? '只拒绝这一步（后台任务留着）' : '替你拒绝并停下这一轮';
  return left > 0 ? `还会等 ${fmtLeft(left)}，到时没回答就${act}` : `马上${act}`;
}

/**
 * 一张确认卡。onAnswer(decision, extra) 返回 Promise；extra 里是 words、answers、then。
 * 返回 {node, refresh()}：refresh 更新倒计时。
 */
export function buildAskCard(ask, { onAnswer }) {
  const card = el('section', `ask-card ask-${ask.kind}`);
  card.dataset.ask = ask.ask_id;
  card.setAttribute('role', 'group');
  card.setAttribute('aria-label', ask.title || '确认');
  card._readyAt = Date.now() + LOCK_MS;
  const head = el('div', 'ask-head');
  const title = ask.kind === 'question' && ask.human_gate ? '这件事要你本人定'
    : ask.kind === 'question' ? `${ask.agent ? '子任务' : 'Codex'} 有问题问你`
      : ask.kind === 'plan' ? 'Codex 写好了计划' : `${ask.agent ? '子任务' : 'Codex'} 想${ask.tool_label || ask.tool || '做一步'}`;
  head.innerHTML = icon(ask.kind === 'plan' ? 'list' : ask.kind === 'question' ? 'question' : 'hand');
  head.appendChild(el('b', 'ask-title', title));
  const count = el('span', 'ask-count', countdownText(ask, false));
  head.appendChild(count);
  card.appendChild(head);

  const notes = [];
  if (ask.warnings && ask.warnings.length) notes.push(['bad', `里面有看不见的字符：${ask.warnings.join('、')}（已经标成红色记号）`]);
  if (ask.reason) notes.push([ask.reason_type === 'hook' ? 'warn' : '', `${ask.reason_type === 'hook' ? '小镇提醒' : 'CLI 说'}：${ask.reason}`]);
  if (ask.blocked_path) notes.push(['', `涉及：${ask.blocked_path}`]);
  // 评审 e2e 问题 15：这张卡本来就是"设置变了"触发的（reason 已经说了）就不再重复一遍
  if (ask.strict && !(ask.reason && ask.reason.includes('上次同意的不一样'))) notes.push(['warn', '这个房间的设置和你上次同意的不一样，这一轮每一步都会问你。']);
  if (ask.mode === 'plan' && ask.kind === 'permission' && /Edit|Write/.test(ask.tool || '')) notes.push(['warn', '现在是只做计划，一般不该改文件。']);
  if (ask.auto_edits && ask.auto_edits.length) notes.push(['warn', `这一轮自动接受过的改动：${ask.auto_edits.join('、')}。这条命令可能会运行它们。`]);
  for (const [tone, text] of notes) {
    const n = el('div', `ask-note${tone ? ` is-${tone}` : ''}`);
    n.appendChild(markedText(text));
    card.appendChild(n);
  }

  const body = el('div', 'ask-body');
  const state = { picks: new Map(), other: new Map() };
  if (ask.kind === 'question') {
    for (const q of ask.questions || []) {
      const box = el('div', 'ask-q');
      if (q.header) box.appendChild(el('span', 'ask-q-head', q.header));
      const qt = el('div', 'ask-q-text');
      qt.appendChild(markedText(q.shown));
      box.appendChild(qt);
      if (!ask.human_gate) {
        const opts = el('div', 'ask-opts');
        opts.setAttribute('role', q.multiSelect ? 'group' : 'radiogroup');
        for (const o of q.options || []) {
          const b = el('button', 'ask-opt');
          b.type = 'button';
          b.setAttribute(q.multiSelect ? 'aria-pressed' : 'aria-checked', 'false');
          if (!q.multiSelect) b.setAttribute('role', 'radio');
          b.appendChild(markedText(o.shown));
          if (o.description) b.appendChild(el('small', '', o.description));
          b.addEventListener('click', () => {
            if (Date.now() < card._readyAt) return;
            const set = state.picks.get(q.q) || new Set();
            if (q.multiSelect) {
              if (set.has(o.label)) set.delete(o.label); else set.add(o.label);
            } else {
              set.clear();
              set.add(o.label);
            }
            state.picks.set(q.q, set);
            for (const other of opts.children) other.setAttribute(q.multiSelect ? 'aria-pressed' : 'aria-checked', 'false');
            for (const [i, opt] of (q.options || []).entries()) {
              if (set.has(opt.label)) opts.children[i].setAttribute(q.multiSelect ? 'aria-pressed' : 'aria-checked', 'true');
            }
          });
          opts.appendChild(b);
        }
        box.appendChild(opts);
        const own = el('input', 'ask-own');
        own.type = 'text';
        own.placeholder = q.multiSelect ? '还可以自己写一个（可选）' : '或者自己写（写了就不用点选项）';
        own.maxLength = 4000;
        own.addEventListener('input', () => state.other.set(q.q, own.value));
        box.appendChild(own);
      }
      body.appendChild(box);
    }
    if (ask.human_gate) body.appendChild(el('p', 'ask-gate', `这是四个人工节点之一（${ask.human_gate}）：要你本人在终端或项目主会话里做，小镇里不答。`));
  } else if (ask.kind === 'plan') {
    body.appendChild(ask.plan ? pre(ask.plan, 'ask-pre ask-plan') : el('p', 'ask-gate', 'Codex 想结束计划，没写计划文件。'));
  } else {
    for (const v of ask.views || []) {
      const row = el('div', 'ask-view');
      row.appendChild(el('span', 'ask-label', v.label + (v.note ? `（${v.note}）` : '')));
      row.appendChild(pre(v.shown, v.label === '命令' ? 'ask-pre ask-cmd' : 'ask-pre'));
      body.appendChild(row);
    }
  }
  card.appendChild(body);
  const raw = el('details', 'ask-raw');
  raw.appendChild(el('summary', '', '看原文（CLI 发来的完整输入）'));
  raw.appendChild(pre(ask.input_json || '', 'ask-pre ask-json'));
  card.appendChild(raw);

  const words = el('textarea', 'ask-words');
  words.rows = 2;
  words.maxLength = 4000;
  words.placeholder = ask.kind === 'plan' ? '“再改改”要写几句：哪里要改' : ask.kind === 'question' ? '跳过时可以写一句（可选）' : '拒绝时可以写一句原因（可选）';
  words.hidden = !!ask.human_gate;
  card.appendChild(words);

  const actions = el('div', 'ask-actions');
  const offers = new Set(ask.offers || []);
  const add = (label, decision, cls, extra) => {
    const b = button(label, decision, cls);
    b._extra = extra || {};
    actions.appendChild(b);
    return b;
  };
  if (ask.kind === 'permission') {
    add('允许', 'allow', 'btn btn-warn ask-allow');
    if (offers.has('allow_turn')) {
      const b = add('这一轮里同样的不再问', 'allow_turn', 'btn ghost');
      b.title = `会加一条只在这一轮有效的规则：${ask.turn_rule || ''}`;
    }
    add('拒绝', 'deny', 'btn');
    add('拒绝并停下', 'deny_stop', 'btn ghost');
  } else if (ask.kind === 'question') {
    if (offers.has('gate')) add('告诉 Codex：这个我自己在终端定', 'gate', 'btn btn-warn');
    if (offers.has('answer')) add('回答', 'answer', 'btn btn-warn ask-allow');
    if (offers.has('skip')) add('跳过（让 Codex 自己拿主意）', 'skip', 'btn');
    add('停下', 'stop', 'btn ghost');
  } else {
    add('批准，自动做', 'approve', 'btn btn-warn ask-allow', { then: 'auto' });
    add('批准，开始做（每步都问）', 'approve', 'btn', { then: 'manual' });
    add('批准，并自动接受改文件', 'approve', 'btn', { then: 'acceptEdits' });
    add('再改改', 'revise', 'btn');
    add('停下', 'stop', 'btn ghost');
  }
  const status = el('div', 'ask-status');
  status.setAttribute('aria-live', 'polite');
  card.appendChild(actions);
  card.appendChild(status);

  const setBusy = (on) => { for (const b of actions.querySelectorAll('button')) b.disabled = on; };
  const syncLock = () => {
    const locked = Date.now() < card._readyAt;
    card.classList.toggle('is-locked', locked);
    if (locked) setTimeout(syncLock, Math.max(30, card._readyAt - Date.now() + 10));
  };
  syncLock();
  card._relock = () => { card._readyAt = Date.now() + LOCK_MS; syncLock(); };
  card.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.tagName !== 'TEXTAREA') e.preventDefault(); // 回车不等于允许
  });
  actions.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-decision]');
    if (!b || b.disabled) return;
    if (Date.now() < card._readyAt) { status.textContent = '卡刚出来，看清楚再点'; return; }
    const decision = b.dataset.decision;
    const extra = { ...b._extra };
    const text = words.value;
    if (['deny', 'skip', 'revise'].includes(decision) && text.trim()) extra.words = text;
    if (decision === 'revise' && !text.trim()) { status.textContent = '“再改改”要写几句'; words.focus(); return; }
    if (decision === 'answer') {
      const answers = [];
      for (const q of ask.questions || []) {
        const labels = [...(state.picks.get(q.q) || [])];
        const other = (state.other.get(q.q) || '').trim();
        if (!q.multiSelect && labels.length && other) { status.textContent = '这道题只能选一个或者只写自己的话'; return; }
        if (labels.length || other) answers.push({ q: q.q, labels: q.multiSelect || !other ? labels : [], other: other || null });
      }
      if (!answers.length) { status.textContent = '至少答一道题（点选项或者自己写）'; return; }
      extra.answers = answers;
    }
    setBusy(true);
    status.textContent = '发给 Codex…';
    Promise.resolve(onAnswer(decision, extra)).then((ok) => {
      if (!ok) setBusy(false);
    }).catch(() => setBusy(false));
  });
  return {
    node: card,
    refresh(hasBackground) { count.textContent = countdownText(ask, hasBackground); },
    fail(text) { status.textContent = text; setBusy(false); },
  };
}

/** 同意框的内容：两段说明（硬拦的、靠你看卡的）+ 这个房间会替你放行或自动运行的东西。 */
export function consentBody({ room, full, inventory }) {
  const box = el('div', 'full-consent');
  const intro = el('ul', 'full-consent-list');
  const lines = [
    '和终端里一样：加载这个项目的 CLAUDE.md、记忆、skill，还有你的用户设置（MCP 默认不开）。项目/用户自己的 hook 不加载，由小镇自己的 hook 管权限。',
    '能运行命令、上网、改文件：默认是自动（auto），和终端一样由分类模型审、不弹卡；可以切到每步都问。',
    `每轮起步花费比只读高。页面都关着时，确认最多等 ${Math.round((full.ask_wait_s || 900) / 60)} 分钟，到时替你拒绝。`,
    full.memory_writes === 'block' ? '改自动记忆一律不许。' : '要改自动记忆时每次问你（以后终端里的会话也会读到它）。',
  ];
  for (const t of lines) intro.appendChild(el('li', '', t));
  box.appendChild(intro);
  const hard = el('div', 'full-consent-sec');
  hard.appendChild(el('b', '', '小镇硬拦的（你点了允许也跑不了）'));
  for (const t of full.hard || []) hard.appendChild(el('p', '', t));
  box.appendChild(hard);
  const soft = el('div', 'full-consent-sec is-warn');
  soft.appendChild(el('b', '', '靠你看卡的（和终端一样，小镇管不了）'));
  for (const t of full.soft || []) soft.appendChild(el('p', '', t));
  box.appendChild(soft);
  const inv = el('div', 'full-consent-sec');
  inv.appendChild(el('b', '', `这个房间里会替你放行或自动运行的东西（${(inventory.items || []).length} 项）`));
  if (!(inventory.items || []).length) inv.appendChild(el('p', 'muted', '没有：没有 hook、放行规则、MCP、agent 的 permissionMode。'));
  const list = el('ul', 'full-inv');
  for (const item of inventory.items || []) list.appendChild(el('li', '', item.text));
  inv.appendChild(list);
  if (inventory.changed) inv.appendChild(el('p', 'warn-text', '这些和你上次同意的不一样了：同意以后按新的算；不同意的话这一轮每一步都会问你。'));
  inv.appendChild(el('small', 'muted', `指纹 ${String(inventory.fingerprint || '').slice(0, 12)} · ${room ? room.name : ''}`));
  box.appendChild(inv);
  return box;
}
