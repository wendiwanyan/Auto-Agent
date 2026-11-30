/**
 * hud/control.js —— 指挥室（后端 town/control.py）：每个项目一条流水线，每个工位写明谁在做、有没有断、依据是什么；
 * 每个 Agent（skill）一个真的 Claude 终端，中台替它跑的任务能边跑边看；右边还能读简报、协议、审计报告，不用开文件。
 *
 * - 数据：GET /api/control（总览）、/api/control/project?key=（一个项目）、/api/control/doc（一份文档）。读只要令牌。
 * - 动作：POST /api/control/agent（开 Agent 终端）、/api/control/halt（急停），要配对过的浏览器；没配对时就地配对。
 * - 开着时项目每 5 秒、总览每 10 秒刷新；中台任务在跑时对话每 3 秒重读一次。HTML 没变就不重画，滚动位置和展开的小节都留着。
 * - 来自服务器的文字一律经过 esc()（显示前再 redact()）；Markdown 走 renderMarkdown（先整体转义）。
 */

import { esc, icon, arr, obj, str, toNumber, safeColor, redact, parseLocalIso, fmtWhen, fmtDuration, fmtUsd, beijingWall, pad2 } from './util.js';
import { renderMarkdown } from './markdown.js';
import { readToken } from './chat.js';
import { createTerminalPane } from './chatterm.js';
import { pairStart as sendPairStart, pairFinish as sendPairFinish } from './pair.js';

const STATE = {
  done: { label: '做完了', mark: 'check' },
  external: { label: '流程外', mark: 'plug' },
  skip: { label: '不涉及', mark: 'dust' },
  active: { label: '在做', mark: 'bolt' },
  unsure: { label: '不确定', mark: 'question' },
  queue: { label: '排着', mark: 'clock' },
  wait: { label: '等你', mark: 'hand' },
  todo: { label: '没人接', mark: 'hand' },
  blocked: { label: '卡住了', mark: 'warn' },
  later: { label: '还没轮到', mark: 'lock' },
  paused: { label: '暂停', mark: 'pause' },
};
const TONE = {
  ok: '顺利', live: '在跑', queue: '自动排着', wait: '等你', bad: '出问题了', unsure: '不确定', idle: '没动静', manual: '人在推',
};
const TASK_STATUS = { done: '做完了', failed: '失败了', running: '正在跑', queued: '排队', pending_approval: '等你回卡片', skipped: '跳过了', unknown: '结果不确定' };
const FLOWING = new Set(['active', 'queue']);
const REFRESH_PROJECT_MS = 5000;
const REFRESH_OVERVIEW_MS = 10000;
const TRANSCRIPT_MS = 3000;

const t = (x) => esc(redact(str(x)));
const whenOf = (at) => (at ? fmtWhen(parseLocalIso(at)) : '—');

/** “今天 17:17（北京 09:17）”：实验都在北京时间的机器上跑。 */
function bothTimes(at) {
  const ms = parseLocalIso(at);
  if (ms == null) return '—';
  const w = beijingWall(new Date(ms));
  return `${fmtWhen(ms)}（北京 ${pad2(w.hour)}:${pad2(w.minute)}）`;
}

export function createControl({ chat, getTodo, toast = () => {}, debug = () => {}, onOpen = () => {}, onState = () => {} }) {
  const token = readToken();
  const $ = (id) => document.getElementById(id);
  const root = $('control');

  let open = false;
  let tab = 'overview';           // overview 或项目 key
  let overview = null;
  let project = null;
  let problem = null;             // 读不到的时候给你看的字
  let oldServer = false;
  let lineSel = null;
  let stationSel = null;
  let section = 'direction';      // direction | now | decisions | hub | docs
  const openDetails = new Set();  // 展开着的小节，重画时留着
  let right = null;               // {mode: agent | doc | manager, ...}
  let pane = null;                // 终端
  let termOn = false;
  let termId = null;              // 现在显示的终端
  let pairState = null;           // null | code
  let retry = null;               // 配对之后接着做的事
  let transcript = null;          // {id, data}
  let transcriptSeq = 0;          // 切走了就加一：在途的请求回来不再算数
  let termSeq = 0;                // 同上，终端的
  let timer = null;
  let transcriptTimer = null;

  // ---------- 请求 ----------
  async function api(path, { method = 'GET', body = null } = {}) {
    let res;
    try {
      res = await fetch(path, {
        method, cache: 'no-store', credentials: 'same-origin',
        headers: body ? { 'X-Town-Token': token, 'Content-Type': 'application/json' } : { 'X-Town-Token': token },
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch {
      const err = new Error('连不上小镇服务器');
      err.status = 0;
      throw err;
    }
    let data = null;
    try {
      data = await res.json();
    } catch { /* 不是 JSON */ }
    if (!res.ok) {
      const err = new Error((data && data.error) || `服务器返回 ${res.status}`);
      err.status = res.status;
      err.code = data && data.code;
      err.old = res.status === 404 && !data; // 没有这个接口：小镇还是旧的进程
      throw err;
    }
    return data;
  }

  async function refresh() {
    if (!token) {
      problem = '这个页面没有令牌：刷新一下';
      render();
      return;
    }
    try {
      if (tab === 'overview') overview = obj(await api('/api/control'));
      else project = obj(await api(`/api/control/project?key=${encodeURIComponent(tab)}`));
      if (tab !== 'overview' && !overview) overview = obj(await api('/api/control'));
      problem = null;
      oldServer = false;
    } catch (err) {
      oldServer = !!err.old;
      problem = err.message;
    }
    render();
  }

  function schedule() {
    clearTimeout(timer);
    if (!open) return;
    timer = setTimeout(async () => {
      if (open && !document.hidden) await refresh().catch((err) => debug('control.refresh', err));
      schedule();
    }, tab === 'overview' ? REFRESH_OVERVIEW_MS : REFRESH_PROJECT_MS);
  }

  // ---------- 小零件 ----------
  function setHtml(el, html) {
    if (!el || el._html === html) return;
    const top = el.scrollTop;
    const belt = el.querySelector('.cr-beltwrap')?.scrollLeft; // 窄屏时流水线能横着滚
    el.innerHTML = html;
    el._html = html;
    el.scrollTop = top;
    if (belt) {
      const wrap = el.querySelector('.cr-beltwrap');
      if (wrap) wrap.scrollLeft = belt;
    }
  }

  function details(key, summary, inner, { openByDefault = false, cls = '' } = {}) {
    const isOpen = openDetails.has(key) || (openByDefault && !openDetails.has(`closed:${key}`));
    return `<details class="cr-more ${cls}" data-key="${esc(key)}" data-open="${isOpen ? 1 : 0}"${isOpen ? ' open' : ''}><summary>${summary}</summary>${inner}</details>`;
  }

  const chip = (state) => {
    const s = STATE[state] || STATE.later;
    return `<span class="cr-chip" data-state="${esc(state)}">${icon(s.mark)}${esc(s.label)}</span>`;
  };

  const md = (text) => `<div class="md cr-md">${renderMarkdown(str(text))}</div>`;

  function stationButton(st, line, selected) {
    const s = STATE[st.state] || STATE.later;
    const live = line.live ? obj(line.live) : null;
    const progress = st.id === 'run' && live && obj(live.progress).total ? obj(live.progress) : null;
    const pct = progress ? Math.min(100, Math.round((toNumber(progress.done) / toNumber(progress.total)) * 100)) : 0;
    return `<button type="button" class="cr-st" data-st="${esc(st.id)}" data-state="${esc(st.state)}"${selected ? ' aria-pressed="true"' : ''}${st.gate_name ? ' data-gated="1"' : ''} title="${t(`${st.name}（${st.what}）：${s.label}${st.note ? `\n${st.note}` : ''}`)}">
      <span class="cr-st-mark">${icon(s.mark)}</span>
      <b>${esc(st.name)}</b><small>${esc(st.what)}</small>
      ${progress ? `<span class="cr-st-bar" aria-hidden="true"><i style="width:${pct}%"></i></span><span class="cr-st-count">${esc(progress.done)}/${esc(progress.total)}</span>` : `<em>${esc(s.label)}</em>`}
      ${st.gate_name ? `<span class="cr-gate" data-passed="${obj(st.gate).passed ? 1 : 0}" title="${t(`人工节点：${st.gate_name}`)}">${icon('gate')}</span>` : ''}
    </button>`;
  }

  function beltHtml(line, { selected = null, mini = false } = {}) {
    const rows = arr(line.stations).map(obj);
    const parts = [];
    rows.forEach((st, i) => {
      if (mini) {
        parts.push(`<i class="cr-mini" data-state="${esc(st.state)}" title="${t(`${st.name}：${(STATE[st.state] || STATE.later).label}`)}"></i>`);
        return;
      }
      parts.push(stationButton(st, line, selected === st.id));
      if (i < rows.length - 1) {
        const next = rows[i + 1];
        parts.push(`<span class="cr-link" data-flow="${FLOWING.has(next.state) || FLOWING.has(st.state) ? 1 : 0}" data-done="${['done', 'external', 'skip'].includes(st.state) ? 1 : 0}" aria-hidden="true"><i></i></span>`);
      }
    });
    return `<div class="${mini ? 'cr-minibelt' : 'cr-belt'}">${parts.join('')}</div>`;
  }

  function attentionHtml(items) {
    return arr(items).map(obj).map((a) => `<div class="cr-alert" data-level="${esc(str(a.level))}">${icon(a.level === 'bad' ? 'warn' : 'hand')}<span>${t(a.text)}</span>${
      a.action === 'watch' ? '<button type="button" class="btn" data-cr-watch>去打上</button>' : a.agent ? `<button type="button" class="btn" data-agent-open="${esc(str(a.agent))}">开窗口</button>` : ''}</div>`).join('');
  }

  // ---------- 总览 ----------
  function overviewHtml() {
    const d = overview;
    if (!d) return `<p class="empty">${esc(problem || '读取中…')}</p>`;
    const hub = obj(d.hub);
    const watch = obj(hub.watch);
    const next = arr(hub.next).map(obj);
    const hubLine = `<section class="cr-hub">
      <div class="cr-hub-cell" data-ok="${hub.alive === false ? 0 : 1}">${icon('bolt')}<b>中台</b><span>${hub.alive === false ? '没在跑' : hub.alive ? '在跑' : '不确定'}${toNumber(hub.running) ? `，${esc(hub.running)} 个任务在做` : ''}</span></div>
      <div class="cr-hub-cell" data-ok="${watch.fresh ? 1 : 0}">${icon('target')}<b>盯进度</b><span>${watch.fresh ? `每 5 分钟（上次 ${esc(whenOf(watch.at))}）` : watch.installed ? '补丁打了，没在动：看中台日志' : '没打开：每晚 01:30 才看一次'}</span></div>
      <div class="cr-hub-cell" data-ok="${toNumber(hub.cards) ? 0 : 1}">${icon('hand')}<b>等你回的卡片</b><span>${esc(hub.cards || 0)} 张</span></div>
      <div class="cr-hub-cell is-wide">${icon('clock')}<b>接下来</b><span>${next.slice(0, 3).map((s) => `${t(s.name)} ${esc(whenOf(s.at))}`).join(' · ') || '没有定时任务'}</span></div>
    </section>`;
    const rows = arr(d.projects).map(obj).map((p) => {
      const s = obj(p.status);
      return `<button type="button" class="cr-proj" data-cr-tab="${esc(str(p.key))}" data-tone="${esc(str(s.tone))}" style="--pc:${safeColor(p.color)}">
        <span class="cr-proj-top"><i class="cr-lamp" data-tone="${esc(str(s.tone))}"></i><b>${t(p.short)}</b><span class="cr-tone">${esc(TONE[s.tone] || '')}</span>${toNumber(p.asks) ? `<span class="cr-asks">${icon('flag')}${esc(p.asks)} 件等你定</span>` : ''}${p.line ? beltHtml(obj(p.line), { mini: true }) : ''}</span>
        <span class="cr-proj-head">${t(s.headline)}</span>
        <span class="cr-proj-who"><b>谁在做</b> ${t(s.who || '—')}${s.next ? ` · <b>下一步</b> ${t(s.next)}` : ''}${s.next_at ? `（${esc(bothTimes(s.next_at))}）` : ''}</span>
      </button>`;
    }).join('');
    const tasks = arr(d.tasks).map(obj).slice(0, 12).map((row) => `<li class="cr-task" data-status="${esc(str(row.status))}">
        <span class="cr-task-top"><b>#${esc(row.id)}</b> ${t(row.rule)}<span class="cr-task-state">${esc(TASK_STATUS[row.status] || str(row.status))}</span><span class="muted">${esc(whenOf(row.ended_at || row.started_at))}</span>${row.cost_usd ? `<span class="muted">${esc(fmtUsd(row.cost_usd))}</span>` : ''}</span>
        ${row.summary ? `<span class="cr-task-sum">${t(row.summary)}</span>` : ''}
      </li>`).join('');
    return `${attentionHtml(d.attention)}${hubLine}
      <h3 class="sec-title">${icon('layers')}每个项目</h3><div class="cr-projs">${rows}</div>
      <h3 class="sec-title">${icon('list')}中台最近做了什么</h3><ul class="cr-tasks">${tasks || '<li class="empty">还没有任务</li>'}</ul>`;
  }

  // ---------- 一个项目 ----------
  function statusBanner(p) {
    const s = obj(p.status);
    return `<section class="cr-status" data-tone="${esc(str(s.tone))}" style="--pc:${safeColor(p.color)}">
      <i class="cr-lamp" data-tone="${esc(str(s.tone))}"></i>
      <div class="cr-status-main">
        <div class="cr-status-head">${t(s.headline)}</div>
        <div class="cr-status-sub"><b>谁在做</b> ${t(s.who || '—')}${s.next ? ` · <b>下一步</b> ${t(s.next)}` : ''}${s.next_at ? `（${esc(bothTimes(s.next_at))}）` : ''}${s.eta_s ? ` · 按现在的速度还要约 ${esc(fmtDuration(s.eta_s))}` : ''}${s.source === 'NOW' ? ' · <span class="muted">来自文档，不是实时的</span>' : ''}</div>
        ${s.warn ? `<div class="cr-status-warn">${icon('warn')}${t(s.warn)}</div>` : ''}
      </div>
      ${arr(p.agents).some((a) => obj(a).id === 'manager') ? `<button type="button" class="btn" data-agent-open="manager">${icon('terminal')}<span>项目主管</span></button>` : ''}
    </section>`;
  }

  function liveHtml(line) {
    const live = obj(line.live);
    const pr = obj(live.progress);
    const lease = obj(live.lease);
    const stop = obj(live.stop);
    const workers = arr(live.workers).map(obj);
    const running = workers.some((w) => w.alive);
    const stopOn = Object.entries(stop).filter(([, v]) => v).map(([k]) => k);
    const source = { live: '小镇刚看的', watch: '中台盯进度看的', fetched: '上次拉账本拷回的' }[live.source] || '还没看到服务器';
    const rows = workers.map((w) => `<tr data-alive="${w.alive ? 1 : 0}"><td><code>${t(w.job)}</code></td><td>${esc(w.card ?? '—')}</td><td>${w.alive ? '在跑' : '退出了'}</td><td>${esc(w.finished ?? '—')}</td><td>${esc(whenOf(w.started_at))}</td><td>${esc(whenOf(w.ended_at))}</td><td class="cr-why">${t(w.reason || '')}</td></tr>`).join('');
    return `<div class="cr-live">
      <div class="cr-live-top"><span class="cr-live-num"><b>${esc(pr.done ?? 0)}</b>/${esc(pr.total ?? '—')}</span><span>失败 <b>${esc(pr.failed ?? 0)}</b></span>${pr.code ? `<span class="muted" title="代码版本">代码 <code>${t(pr.code)}</code></span>` : ''}
        <span class="muted">${esc(source)}${live.checked_at ? ` · ${esc(bothTimes(live.checked_at))}` : ''}${live.host ? ` · ${t(live.host)}` : ''}</span></div>
      ${live.ok === false ? `<div class="cr-status-warn">${icon('warn')}连不上服务器：${t(live.error)}（连续 ${esc(live.fails)} 次）；下面是上一次看到的</div>` : ''}
      ${live.ended_at ? `<div class="muted">全部跑完：${esc(bothTimes(live.ended_at))}</div>` : ''}
      ${live.eta_s ? `<div class="muted">按现在的速度还要约 ${esc(fmtDuration(live.eta_s))}</div>` : ''}
      ${rows ? `<table class="cr-table"><thead><tr><th>worker</th><th>卡</th><th>状态</th><th>跑完</th><th>开始</th><th>结束</th><th>为什么停</th></tr></thead><tbody>${rows}</tbody></table>` : ''}
      ${lease.expires_at ? `<div class="muted">租约 ${lease.valid ? '有效' : `失效（${t(lease.problem || '')}）`}，到 ${esc(bothTimes(lease.expires_at))}</div>` : ''}
      ${stopOn.length ? `<div class="cr-status-warn">${icon('warn')}停止开关开着：${t(stopOn.join('、'))}</div>` : ''}
      ${line.driver === 'hub' && (running || stop.protocol_stop) ? `<div class="cr-actions">
        ${running ? `<button type="button" class="btn cr-danger" data-cr-halt="${esc(str(line.id))}">${icon('stop')}<span>急停这条线</span></button>` : ''}
        ${stop.protocol_stop ? `<button type="button" class="btn" data-cr-unhalt="${esc(str(line.id))}">拿掉 STOP</button>` : ''}
      </div>` : ''}
    </div>`;
  }

  function agentCard(a) {
    const runs = arr(a.runs).map(obj);
    const bits = [];
    if (a.running) bits.push(`<span class="cr-tag is-live">中台正在跑 #${esc(a.running)}</span>`);
    else if (runs.length) bits.push(`<span class="cr-tag">中台跑过 ${esc(runs.length)} 次</span>`);
    if (a.open) bits.push('<span class="cr-tag is-live">终端开着</span>');
    else if (a.spoken) bits.push(`<span class="cr-tag">有对话 · ${esc(whenOf(a.last_at))}</span>`);
    const on = right && right.mode === 'agent' && right.id === a.id;
    return `<button type="button" class="cr-agent${on ? ' is-on' : ''}" data-agent-open="${esc(str(a.id))}">
      <span class="cr-agent-top">${icon('terminal')}<b>${t(a.name)}</b>${a.kind === 'skill' ? `<code>${t(a.id)}</code>` : a.kind === 'subagent' ? `<code>${t(a.id)}</code><span class="cr-tag">只读</span>` : ''}${bits.join('')}</span>
      <span class="cr-agent-duty">${t(a.duty)}</span>
    </button>`;
  }

  function stationHtml(line, st, p) {
    const agents = arr(p.agents).map(obj).filter((a) => a.station === st.id);
    const gate = obj(st.gate);
    const docs = arr(st.docs).map(str);
    const docLabel = { brief: '研究简报', protocol: '实验协议', audit: '审计报告', lit: '文献检索记录' };
    return `<section class="cr-detail" data-state="${esc(st.state)}">
      <div class="cr-detail-head"><b>${esc(st.name)}</b><span class="muted">${esc(st.what)}</span>${chip(st.state)}${st.who ? `<span class="cr-who">${t(st.who)}</span>` : ''}${st.next_at ? `<span class="muted">${esc(bothTimes(st.next_at))}</span>` : ''}</div>
      ${st.note ? `<p class="cr-note">${t(st.note)}</p>` : ''}
      ${st.warn ? `<div class="cr-status-warn">${icon('warn')}${t(st.warn)}</div>` : ''}
      <div class="cr-source">依据：${t(st.source)}${st.gate_name ? ` · 人工节点“${t(st.gate_name)}”：${gate.outside ? '没走（流程外）' : gate.passed ? `过了${gate.by ? `（${t(gate.by)}${gate.at ? ` ${t(gate.at)}` : ''}）` : gate.at ? `（${t(gate.at)}）` : ''}` : '还没过'}` : ''}</div>
      ${docs.length ? `<div class="cr-actions">${docs.map((id) => `<button type="button" class="btn ghost" data-doc-open="${esc(id)}">${icon('book')}<span>${esc(docLabel[id.split(':')[0]] || '看文档')}</span></button>`).join('')}</div>` : ''}
      ${st.id === 'run' && line.kind === 'protocol' ? liveHtml(line) : ''}
      ${st.id === 'audit' && line.audit ? `<ul class="cr-checks">${arr(obj(line.audit).checks).map(obj).map((c) => `<li data-ok="${c.ok ? 1 : 0}">${icon(c.ok ? 'check' : 'warn')}<span>${t(c.text)}</span></li>`).join('')}</ul>` : ''}
      ${agents.length ? `<div class="cr-agents"><div class="cr-agents-title">这一步的 Agent（每个一段对话，开着不花额度，说话才花）</div>${agents.map(agentCard).join('')}</div>` : ''}
    </section>`;
  }

  function directionHtml(p, line) {
    const now = obj(p.now);
    const dir = obj(line && line.direction);
    const checks = arr(line && line.checks).map(obj);
    const exps = arr(line && line.experiments).map(obj);
    const expRows = exps.map((e) => details(`exp:${e.id}`, `<code>${t(e.id)}</code><span>${t(e.question)}</span>${e.result ? '<span class="cr-tag is-ok">有结果</span>' : ''}`, `
      ${e.claim ? `<div class="cr-kv"><b>想证明</b><span>${t(e.claim)}</span></div>` : ''}
      <div class="cr-kv"><b>实验前的预期</b><span>${t(e.expected)}</span></div>
      ${e.against ? `<div class="cr-kv"><b>什么算反对</b><span>${t(e.against)}</span></div>` : ''}
      <div class="cr-kv"><b>怎么比</b><span><code>${t(e.metric)}</code>（${e.goal === 'min' ? '越小越好' : '越大越好'}）· ${esc(arr(e.arms).length)} 组 × ${esc(e.seeds)} 个种子 = ${esc(e.runs)} 次运行</span></div>
      ${e.result ? `<div class="cr-kv"><b>审计的结果</b>${md(e.result)}</div>` : '<div class="cr-kv"><b>审计的结果</b><span class="muted">还没有：审计通过后这里显示数字。页面不替你判预期对不对。</span></div>'}`)).join('');
    const from = p.kind === 'brief' ? '简报' : 'NOW'; // 没建家的简报那一行：没有 NOW，这两块取自简报
    return `${now.one_liner ? `<div class="cr-block"><h4>这个项目现在要证明什么（${from}）</h4>${md(now.one_liner)}</div>` : ''}
      ${checks.length ? `<div class="cr-block"><h4>走没走错路：机器查得出来的</h4><ul class="cr-checks">${checks.map((c) => `<li data-ok="${c.ok ? 1 : 0}">${icon(c.ok ? 'check' : 'warn')}<span>${t(c.text)}</span></li>`).join('')}</ul></div>` : ''}
      ${dir.abandon || dir.success ? `<div class="cr-block"><h4>你定的线</h4>${dir.abandon ? details('dir:abandon', '放弃条件', md(dir.abandon), { openByDefault: true }) : ''}${dir.success ? details('dir:success', '成功标准和预算', md(dir.success)) : ''}</div>` : ''}
      ${exps.length ? `<div class="cr-block"><h4>这条协议问的 ${esc(exps.length)} 个问题</h4>${expRows}</div>` : ''}
      ${now.risks ? `<div class="cr-block"><h4>风险和止损（${from}）</h4>${md(now.risks)}</div>` : ''}`;
  }

  function nowHtml(p) {
    const now = obj(p.now);
    if (p.kind === 'brief') return `<p class="cr-source">这条线还没有项目的家，没有 NOW：现状和决定都在研究简报里（“文档”里打开）· 简报最后改动：${esc(whenOf(now.updated))}</p>`;
    const block = (title, text) => (text ? `<div class="cr-block"><h4>${esc(title)}</h4>${md(text)}</div>` : '');
    return `<p class="cr-source">文档写的，不是实时的 · 最后更新：${t(now.updated || '—')}</p>
      ${block('等你拍板', now.asks)}${block('待你处理', now.yours)}${block('在跑（文档写的）', now.running)}${block('最新结果', now.results)}${block('下一步', now.next)}${block('现在开着的会话', now.sessions)}${block('机器', now.machines)}`;
  }

  function decisionsHtml(p) {
    const rows = arr(p.decisions).map(obj);
    if (p.kind === 'brief') return '<p class="empty">这条线还没有家，没有 DECISIONS：你定的事记在研究简报里（决策权、变更记录和确认时答的那几节），在“文档”里打开</p>';
    if (!rows.length) return '<p class="empty">这个项目的 DECISIONS 里没有条目</p>';
    const groups = {};
    for (const row of rows) (groups[row.group] = groups[row.group] || []).push(row);
    return Object.entries(groups).map(([name, list]) => `<div class="cr-block"><h4>${esc(name)}（${esc(list.length)}）</h4><ul class="cr-decisions">${list.map((d) => `<li><code>${t(d.id)}</code><span class="muted">${t(d.date || '')}</span><span>${t(d.summary)}</span>${d.quote ? `<q>${t(d.quote)}</q>` : ''}</li>`).join('')}</ul></div>`).join('');
  }

  function hubHtml(p, line) {
    const tasks = arr(line && line.tasks).map(obj);
    const log = arr(p.log).map(obj);
    return `${tasks.length ? `<div class="cr-block"><h4>中台替这条线做的</h4><ul class="cr-tasks">${tasks.map((row) => `<li class="cr-task" data-status="${esc(str(row.status))}">
        <span class="cr-task-top"><b>#${esc(row.id)}</b> ${t(row.rule)}<span class="cr-task-state">${esc(TASK_STATUS[row.status] || str(row.status))}</span><span class="muted">${esc(whenOf(row.ended_at || row.started_at))}</span>${row.cost_usd ? `<span class="muted">${esc(fmtUsd(row.cost_usd))}</span>` : ''}</span>
        ${row.summary ? `<span class="cr-task-sum">${t(row.summary)}</span>` : ''}
        <span class="cr-actions">${row.has_log ? `<button type="button" class="btn ghost" data-hub-view="${esc(row.id)}" data-agent="${esc(str(row.skill))}">${icon('terminal')}<span>看 Claude 做了什么</span></button>` : ''}${row.has_report ? `<button type="button" class="btn ghost" data-doc-open="report:${esc(row.id)}">${icon('book')}<span>报告</span></button>` : ''}</span>
      </li>`).join('')}</ul></div>` : ''}
      <div class="cr-block"><h4>项目日志（最新 ${esc(log.length)} 条）</h4>${log.map((r, i) => details(`log:${i}:${r.at}`, `<span class="muted">${t(r.at)}</span><span class="cr-tag">${t(r.category)}</span><span>${t(r.title)}</span>`, md(r.body))).join('') || `<p class="empty">${p.kind === 'brief' ? '这条线没接中台，也还没有家和 LOG：改动记在简报的变更记录里' : '没有 LOG'}</p>`}</div>`;
  }

  function docsHtml(p, line) {
    const room = arr(p.docs).map(obj);
    const own = arr(line && line.docs).map(obj);
    const button = (d) => `<button type="button" class="btn ghost" data-doc-open="${esc(str(d.id))}">${icon('book')}<span>${t(d.label)}</span></button>`;
    return `${own.length ? `<div class="cr-block"><h4>${line && line.kind === 'brief' ? '这条线' : '这条协议'}</h4><div class="cr-actions">${own.map(button).join('')}</div></div>` : ''}
      ${p.kind === 'brief' ? '' : `<div class="cr-block"><h4>项目的文档</h4><div class="cr-actions">${room.map(button).join('') || '<span class="muted">没有</span>'}</div></div>`}`;
  }

  function currentLine(p) {
    const lines = arr(p.lines).map(obj);
    const others = arr(p.others).map(obj);
    const all = [...lines, ...others];
    return all.find((l) => l.id === lineSel) || lines.find((l) => l.id === obj(p.status).line) || lines[0] || others.find((o) => !o.dormant) || others[0] || null;
  }

  function projectHtml() {
    const p = project;
    if (!p || p.key !== tab) return `<p class="empty">${esc(problem || '读取中…')}</p>`;
    const line = currentLine(p);
    const lines = arr(p.lines).map(obj);
    const others = arr(p.others).map(obj);
    const sid = line ? (arr(line.stations).some((s) => s.id === stationSel) ? stationSel : line.current || null) : null;
    const st = line ? arr(line.stations).map(obj).find((s) => s.id === (sid || arr(line.stations)[0]?.id)) : null;
    const pick = lines.length + others.length > 1 ? `<div class="cr-picks">${[...lines, ...others].map((l) => `<button type="button" class="cr-pick${line && l.id === line.id ? ' is-on' : ''}${l.dormant ? ' is-dim' : ''}" data-line="${esc(str(l.id))}" title="${t(l.title)}">${l.kind === 'protocol' ? `${icon('bolt')}<b>全自动</b> ` : ''}${t(l.kind === 'protocol' ? l.id : l.title)}</button>`).join('')}</div>` : '';
    const lineNote = line && line.kind === 'registry' ? `<p class="cr-source">${icon('warn')}这条线没接全自动：${t(line.driver || '会话')}在推。下面的工位是登记里写的，不是实测的${line.headline ? `。登记：${t(line.headline)}` : ''}</p>`
      : line && line.kind === 'brief' ? `<p class="cr-source">${icon('warn')}这条线还没有项目的家，也没接中台：你在右边的 Agent 窗口里推。工位从简报的状态行、文献文件、陈述批准记录和这些窗口（开没开、多久没新记录）算</p>` : '';
    const sections = [['direction', '方向', 'target'], ['now', '现状', 'list'], ['decisions', `决定 ${arr(p.decisions).length || ''}`, 'gate'], ['hub', '做了什么', 'history'], ['docs', '文档', 'book']];
    const body = { direction: directionHtml, now: nowHtml, decisions: decisionsHtml, hub: hubHtml, docs: docsHtml }[section](p, line && line.kind === 'protocol' ? line : (lines[0] || null));
    return `${statusBanner(p)}${attentionHtml(p.alerts)}
      ${pick}${line ? `<div class="cr-beltwrap">${beltHtml(line, { selected: st ? st.id : null })}</div>` : '<p class="empty">这个项目还没有登记流水线</p>'}${lineNote}
      ${st ? stationHtml(line, st, p) : ''}
      <nav class="cr-sections">${sections.map(([id, label, ic]) => `<button type="button" data-section="${id}" aria-pressed="${section === id}">${icon(ic)}<span>${esc(label)}</span></button>`).join('')}</nav>
      <div class="cr-section">${body}</div>`;
  }

  // ---------- 右边：Agent 窗口、文档 ----------
  function rightAgent() {
    if (!right || right.mode !== 'agent' || !project) return null;
    return arr(project.agents).map(obj).find((a) => a.id === right.id) || null;
  }

  function pairHtml() {
    return `<div class="cr-pair">${icon('lock')}<p>这个浏览器还没和小镇配对。开终端、看 Claude 的记录都要配对。配对码弹在系统窗口里，Claude 拿不到，所以只有你能开。</p>
      ${pairState === 'code'
    ? '<div class="cr-actions"><input class="cr-pair-code" id="cr-pair-code" inputmode="numeric" maxlength="6" placeholder="6 位配对码" aria-label="配对码"><button type="button" class="btn todo-send" data-cr-pair-go>配对</button><button type="button" class="btn ghost" data-cr-pair>重新弹配对码</button></div>'
    : '<div class="cr-actions"><button type="button" class="btn todo-send" data-cr-pair>配对这个浏览器</button></div>'}</div>`;
  }

  function transcriptHtml(data) {
    const d = obj(data);
    const task = obj(d.hub_task);
    const rows = arr(d.messages).map(obj).map((m) => {
      if (m.role === 'note') return `<div class="cr-msg" data-role="note">${t(m.text)}</div>`;
      const tools = arr(m.tools).map(obj);
      return `<div class="cr-msg" data-role="${esc(str(m.role))}">
        <div class="cr-msg-who">${m.via === 'hub' ? '中台派的活' : m.role === 'user' ? '你' : 'Claude'}${m.at ? ` · ${esc(whenOf(m.at))}` : ''}${m.cost_usd ? ` · ${esc(fmtUsd(m.cost_usd))}` : ''}</div>
        ${m.text ? md(m.text) : ''}
        ${tools.length ? `<ul class="cr-tools">${tools.map((x) => `<li data-err="${x.error ? 1 : 0}"><code>${t(x.name)}</code> ${t(x.detail || '')}</li>`).join('')}</ul>` : ''}
        ${m.error ? `<div class="cr-status-warn">${t(m.error)}</div>` : ''}
      </div>`;
    }).join('');
    return `<div class="cr-transcript-head"><b>#${esc(task.id)}</b> ${t(task.rule)}<span class="cr-task-state">${esc(TASK_STATUS[task.status] || str(task.status))}</span>${task.running ? '<i class="chat-live-dot"></i><span class="muted">边跑边看：中台的任务不接受输入，跑完能在终端接着说</span>' : ''}</div>${rows || '<p class="empty">这个任务还没写出东西</p>'}`;
  }

  function rightHtml() {
    if (!right) {
      const agents = project && project.key === tab ? arr(project.agents).map(obj) : [];
      if (!agents.length) return { head: '<b>窗口</b>', body: '<p class="empty cr-hint">这里不开 Agent 窗口。文档在这里读。</p>' };
      const group = (a) => a.station || 'manager';
      const names = new Map([['manager', '全局'], ...arr(project.stations).map(obj).map((s) => [s.id, `${s.name} · ${s.what}`])]);
      const groups = [...new Set(agents.map(group))].map((g) => `<div class="cr-agents"><div class="cr-agents-title">${esc(names.get(g) || g)}</div>${agents.filter((a) => group(a) === g).map(agentCard).join('')}</div>`).join('');
      return { head: `${icon('terminal')}<b>${t(project.short)} 的 Agent</b><span class="muted">每个一段长期的对话，真的 Claude CLI，开着不花额度，说话才花</span>`, body: `<div class="cr-agent-list">${groups}</div>` };
    }
    if (right.mode === 'doc') {
      const d = obj(right.data);
      return { head: `${icon('book')}<b>${t(d.title || '文档')}</b>${d.at ? `<span class="muted">${esc(whenOf(d.at))}</span>` : ''}<button type="button" class="icon-btn" data-right-close title="关掉">${icon('close')}</button>`,
        body: right.error ? `<p class="empty">${t(right.error)}</p>` : right.data ? `<div class="cr-doc">${md(d.text)}</div>` : '<p class="empty">读取中…</p>' };
    }
    if (right.mode === 'manager') {
      const m = obj(obj(overview).manager);
      return { head: `${icon('terminal')}<b>总管</b><span class="muted">看所有项目，一直是这一段对话</span>${termOn ? '<button type="button" class="btn ghost" data-term-end>结束终端</button>' : ''}`,
        body: right.needPair ? pairHtml() : `<div class="cr-window-intro"><p>问它“现在每个项目怎么样、哪里断了、哪里等我”，它读文档答。开着不花额度，说话才花。</p>
          ${m.ready === false ? '<p class="cr-status-warn">这个浏览器开不了：完整模式没开</p>' : `<div class="cr-actions"><button type="button" class="btn todo-send" data-manager-open="open">${icon('terminal')}<span>${m.spoken ? '接着这段对话' : '开总管终端'}</span></button>
          <button type="button" class="btn" data-manager-open="start">${icon('chat')}<span>问一句现在怎么样</span></button></div>`}</div>` };
    }
    const a = rightAgent();
    if (!a) return { head: '<b>窗口</b>', body: '<p class="empty">这个项目没有这个 Agent</p>' };
    const runs = arr(a.runs).map(obj);
    const head = `${icon('terminal')}<b>${t(project.short)} · ${t(a.name)}</b>${a.kind !== 'manager' ? `<code>${t(a.id)}</code>` : ''}
      ${termOn ? '<button type="button" class="btn ghost" data-term-back>看记录</button><button type="button" class="btn ghost" data-term-end>结束终端</button>' : ''}
      <button type="button" class="icon-btn" data-right-close title="关掉（终端照跑）">${icon('close')}</button>`;
    if (right.needPair) return { head, body: pairHtml() };
    const terminal = obj(project.terminal);
    const canTerm = terminal.ready !== false && a.available !== false;
    const busy = a.running ? `<p class="cr-status-warn">${icon('hourglass')}这个 Agent 现在正由中台跑着（#${esc(a.running)}）：看着就行，跑完自动能在终端接着说。</p>` : '';
    const actions = canTerm && !a.running ? `<div class="cr-actions">
        <button type="button" class="btn todo-send" data-term-open="open">${icon('terminal')}<span>${a.open ? '回到终端' : a.spoken ? '接着这段对话' : '开终端'}</span></button>
        ${a.spoken ? '' : `<button type="button" class="btn" data-term-open="start">${icon('play')}<span>开始这一步</span></button>`}
      </div>` : '';
    const cannot = !canTerm ? `<p class="cr-status-warn">开不了终端：${t(terminal.reason || 'skill 文件不在')}</p>` : '';
    const runList = runs.length ? `<div class="cr-runs">${runs.map((r) => `<button type="button" class="cr-pick${transcript && transcript.id === r.id ? ' is-on' : ''}" data-hub-view="${esc(r.id)}" data-agent="${esc(str(a.id))}"><b>#${esc(r.id)}</b> ${esc(TASK_STATUS[r.status] || str(r.status))} · ${esc(whenOf(r.ended_at || r.started_at))}${r.cost_usd ? ` · ${esc(fmtUsd(r.cost_usd))}` : ''}</button>`).join('')}</div>` : '';
    const intro = `<div class="cr-window-intro"><p>${t(a.duty)}</p>${busy}${cannot}${actions}${a.spoken || runs.length ? '' : '<p class="muted">这段对话还没开始过。开终端不花额度，发第一句才花。“开始这一步”会把第一句打进输入框，回车你按。</p>'}</div>`;
    const log = transcript && transcript.data ? `<div class="cr-transcript">${transcriptHtml(transcript.data)}</div>` : transcript && transcript.error ? `<p class="empty">${t(transcript.error)}</p>` : '';
    return { head, body: `${intro}${runList}${log}` };
  }

  // ---------- 画 ----------
  function render() {
    if (!root) return;
    const projects = arr(obj(overview).projects).map(obj);
    const tabs = [`<button type="button" class="cr-tab" data-cr-tab="overview" aria-selected="${tab === 'overview'}">${icon('layers')}<span>总览</span></button>`,
      ...projects.map((p) => `<button type="button" class="cr-tab" data-cr-tab="${esc(str(p.key))}" aria-selected="${tab === p.key}" style="--pc:${safeColor(p.color)}"><i class="cr-lamp" data-tone="${esc(str(obj(p.status).tone))}"></i><span>${t(p.short)}</span></button>`)];
    setHtml($('cr-tabs'), tabs.join(''));
    let left;
    if (oldServer) left = `<div class="todo-stale">${icon('warn')}<span>指挥室要重启小镇才有：从程序坞退出 AI小镇 再点开，刷新这一页。开着的终端会停，之后能接着开。</span></div>`;
    else if (problem && !(tab === 'overview' ? overview : project)) left = `<p class="empty">${t(problem)}</p>`;
    else left = tab === 'overview' ? overviewHtml() : projectHtml();
    setHtml($('cr-left'), left);
    const view = rightHtml();
    setHtml($('cr-right-head'), view.head);
    setHtml($('cr-right-body'), view.body);
    $('cr-right-body').hidden = termOn;
    const asof = $('cr-asof');
    if (asof) asof.textContent = problem && (tab === 'overview' ? overview : project) ? `刷新失败：${problem}` : '';
    onState();
  }

  // ---------- 终端 ----------
  function terminalPane() {
    if (!pane) {
      pane = createTerminalPane({
        host: $('cr-term'), api, token, toast,
        onExit: (id) => { // 后台那几个退出了不用动
          if (id !== termId) return;
          termOn = false;
          termId = null;
          if (pane) pane.hide();
          toast('终端结束了，对话还在，再开就接着');
          refresh();
        },
      });
    }
    return pane;
  }

  function hideTerminal() {
    termSeq += 1; // 还在开的那个回来也不显示
    termOn = false;
    if (pane) pane.hide();
  }

  function stopTranscript() {
    transcriptSeq += 1;
    clearTimeout(transcriptTimer);
  }

  async function startTerminal(body, again) {
    retry = again;
    const mine = ++termSeq;
    try {
      termOn = true;
      render();
      const reply = await terminalPane().showAgent(body, () => mine !== termSeq);
      if (mine !== termSeq) return; // 等它开的时候你已经点了别的
      termId = reply.id;
      if (reply.typed) toast('第一句打在终端里了：看一眼，按回车发送');
      else if (reply.newer) toast('中台后来又跑过这个 Agent：结束这个终端再开，就接那段');
      if (right) right.needPair = false;
      retry = null;
      refresh();
    } catch (err) {
      if (mine !== termSeq) return;
      hideTerminal();
      if (err.code === 'need_pairing') {
        if (right) right.needPair = true;
      } else if (err.code === 'busy') {
        toast(err.message);
        refresh();
      } else {
        toast(`终端没开起来：${err.message}`);
      }
      render();
    }
  }

  async function openTranscript(id) {
    const key = Number(id);
    stopTranscript();
    const mine = transcriptSeq;
    transcript = { id: key, data: transcript && transcript.id === key ? transcript.data : null };
    try {
      const data = obj(await api(`/api/chat/conversation?id=hub-${key}`));
      if (mine !== transcriptSeq) return;
      transcript.data = data;
      if (right) right.needPair = false;
      if (open && obj(data.hub_task).running) transcriptTimer = setTimeout(() => openTranscript(key).catch((err) => debug('control.transcript', err)), TRANSCRIPT_MS);
    } catch (err) {
      if (mine !== transcriptSeq) return;
      if (err.status === 403 && right) {
        right.needPair = true;
        retry = () => openTranscript(key);
      } else if (transcript) transcript.error = err.status === 404 ? '这个任务没有留下可看的记录' : err.message;
    }
    render();
  }

  function selectAgent(id, { keepTranscript = false } = {}) {
    right = { mode: 'agent', id };
    hideTerminal();
    pairState = null;
    if (!keepTranscript) {
      stopTranscript();
      transcript = null;
    }
    render();
    const a = rightAgent();
    const runs = a ? arr(a.runs).map(obj) : [];
    if (!keepTranscript && a && a.running) openTranscript(a.running);
    else if (!keepTranscript && runs.length) openTranscript(runs[0].id);
    if (a && a.open) startTerminal(agentBody(id, 'open'), () => selectAgent(id));
  }

  /** 开这个 Agent 终端的请求体：第一句里写的协议，是页面上选中的那条线。 */
  function agentBody(agent, action) {
    const line = project && project.key === tab ? currentLine(project) : null;
    return { room: tab, agent, action, line: line && line.kind === 'protocol' ? line.id : null };
  }

  async function openDoc(name) {
    right = { mode: 'doc', name };
    hideTerminal();
    stopTranscript();
    render();
    try {
      const data = await api(`/api/control/doc?key=${encodeURIComponent(tab)}&name=${encodeURIComponent(name)}`);
      if (right && right.mode === 'doc' && right.name === name) right.data = data;
    } catch (err) {
      if (right && right.mode === 'doc' && right.name === name) right.error = err.message;
    }
    render();
  }

  function selectTab(next) {
    if (tab === next) return;
    tab = next;
    hideTerminal();
    stopTranscript();
    pairState = null;
    right = next === 'overview' ? { mode: 'manager' } : null;
    transcript = null;
    lineSel = null;
    stationSel = null;
    project = next === 'overview' ? project : null;
    render();
    refresh();
    schedule();
  }

  async function halt(pid, action) {
    const text = action === 'halt'
      ? `急停 ${pid}：在服务器上放 STOP。worker 跑完手上这个运行就退出（不杀进程，已经跑完的都留着）；之后要接着跑得新卡片。确定？`
      : `拿掉 ${pid} 的 STOP？不会自己接着跑，接着跑要新卡片。`;
    if (!window.confirm(text)) return;
    try {
      await api('/api/control/halt', { method: 'POST', body: { protocol: pid, action } });
      toast(action === 'halt' ? 'STOP 放上了：worker 跑完手上这个就退出' : 'STOP 拿掉了');
      refresh();
    } catch (err) {
      if (err.code === 'need_pairing') {
        right = { mode: 'agent', id: 'run-experiment', needPair: true };
        retry = () => halt(pid, action);
        render();
      } else toast(`没成功：${err.message}`);
    }
  }

  async function pairStart() {
    try {
      await sendPairStart((path, body) => api(path, { method: 'POST', body }));
      pairState = 'code';
      render();
      setTimeout(() => $('cr-pair-code')?.focus(), 30);
    } catch (err) {
      toast(`配对窗口没弹出来：${err.message}`);
    }
  }

  async function pairFinish() {
    const code = str($('cr-pair-code')?.value).trim();
    if (!code) return;
    try {
      await sendPairFinish((path, body) => api(path, { method: 'POST', body }), code);
      pairState = null;
      if (right) right.needPair = false;
      if (chat.reloadConfig) chat.reloadConfig();
      toast('配对好了');
      const again = retry;
      retry = null;
      render();
      if (again) again();
    } catch (err) {
      toast(`配对没成功：${err.message}。过期了就点“重新弹配对码”`);
    }
  }

  // ---------- 点击 ----------
  function onClick(e) {
    const el = e.target;
    const tabBtn = el.closest('[data-cr-tab]');
    if (tabBtn) {
      selectTab(tabBtn.dataset.crTab);
      return;
    }
    const st = el.closest('[data-st]');
    if (st) {
      stationSel = st.dataset.st;
      render();
      return;
    }
    const line = el.closest('[data-line]');
    if (line) {
      lineSel = line.dataset.line;
      stationSel = null;
      render();
      return;
    }
    const sec = el.closest('[data-section]');
    if (sec) {
      section = sec.dataset.section;
      render();
      return;
    }
    const agent = el.closest('[data-agent-open]');
    if (agent) {
      selectAgent(agent.dataset.agentOpen);
      return;
    }
    const hubView = el.closest('[data-hub-view]');
    if (hubView) {
      const skill = hubView.dataset.agent;
      if (skill && (!right || right.mode !== 'agent' || right.id !== skill)) right = { mode: 'agent', id: skill };
      hideTerminal();
      openTranscript(hubView.dataset.hubView);
      return;
    }
    const doc = el.closest('[data-doc-open]');
    if (doc) {
      openDoc(doc.dataset.docOpen);
      return;
    }
    const termOpen = el.closest('[data-term-open]');
    if (termOpen && right && right.mode === 'agent') {
      const id = right.id;
      startTerminal(agentBody(id, termOpen.dataset.termOpen), () => selectAgent(id));
      return;
    }
    const manager = el.closest('[data-manager-open]');
    if (manager) {
      const body = { room: 'hq', agent: 'manager', action: manager.dataset.managerOpen };
      startTerminal(body, () => { right = { mode: 'manager' }; startTerminal(body, null); });
      return;
    }
    if (el.closest('[data-term-back]')) {
      hideTerminal();
      render();
      return;
    }
    if (el.closest('[data-term-end]')) {
      if (pane) pane.closeCurrent().catch((err) => toast(`没结束：${err.message}`));
      return;
    }
    if (el.closest('[data-right-close]')) {
      right = tab === 'overview' ? { mode: 'manager' } : null;
      hideTerminal();
      stopTranscript();
      transcript = null;
      render();
      return;
    }
    if (el.closest('[data-cr-watch]')) {
      close();
      const todo = getTodo();
      if (todo) todo.openFlow('run-watch');
      return;
    }
    const haltBtn = el.closest('[data-cr-halt]');
    if (haltBtn) {
      halt(haltBtn.dataset.crHalt, 'halt');
      return;
    }
    const unhalt = el.closest('[data-cr-unhalt]');
    if (unhalt) {
      halt(unhalt.dataset.crUnhalt, 'unhalt');
      return;
    }
    if (el.closest('[data-cr-pair]')) {
      pairStart();
      return;
    }
    if (el.closest('[data-cr-pair-go]')) pairFinish();
  }

  // ---------- 开关 ----------
  function openPanel(key = null) {
    if (!root) return;
    const wasOpen = open;
    open = true;
    root.hidden = false;
    document.body.classList.add('control-open');
    if (!wasOpen) onOpen();
    $('ctl-control')?.setAttribute('aria-expanded', 'true');
    if (key && key !== tab) selectTab(key);
    else {
      if (tab === 'overview' && !right) right = { mode: 'manager' };
      render();
      refresh();
      if (transcript && obj(obj(transcript.data).hub_task).running) openTranscript(transcript.id); // 关着时停了，接着看
    }
    schedule();
  }

  function close() {
    if (!open) return false;
    open = false;
    if (root) root.hidden = true;
    document.body.classList.remove('control-open');
    $('ctl-control')?.setAttribute('aria-expanded', 'false');
    clearTimeout(timer);
    clearTimeout(transcriptTimer);
    onState();
    return true;
  }

  if (root) {
    root.addEventListener('click', onClick);
    root.addEventListener('toggle', (e) => {
      const d = e.target;
      if (!d.matches || !d.matches('details[data-key]')) return;
      if (String(d.open ? 1 : 0) === d.dataset.open) return;
      d.dataset.open = d.open ? '1' : '0';
      if (d.open) {
        openDetails.add(d.dataset.key);
        openDetails.delete(`closed:${d.dataset.key}`);
      } else {
        openDetails.delete(d.dataset.key);
        openDetails.add(`closed:${d.dataset.key}`);
      }
      // 重画时 HTML 要和现在一样，不然下一次刷新会把滚动条抖一下
      const left = $('cr-left');
      if (left) left._html = null;
    }, true);
    root.addEventListener('keydown', (e) => {
      if (e.target && e.target.id === 'cr-pair-code' && e.key === 'Enter') pairFinish();
    });
    $('cr-close')?.addEventListener('click', close);
  }

  document.addEventListener('visibilitychange', () => {
    if (open && !document.hidden) refresh();
  });

  return {
    open: openPanel,
    close,
    toggle: (key) => (open ? close() : openPanel(key)),
    isOpen: () => open,
  };
}
