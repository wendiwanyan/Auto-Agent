/**
 * hud/inspect.js —— 检查器（右侧详情）里项目街区的部分：新建筑编号（§2.7）和四种新点选
 * （station / decision / gpu / deadline），外加流水线矩阵的格子（column）。
 * 小镇不替你做决定：每件事只写“在哪里回答”，不放批准按钮。
 */

import { esc, icon, arr, obj, str, toNumber, fmtWhen, fmtAgo, fmtCountdown, parseLocalIso, safeColor, redact, shortDate, beijingWall, pad2, WEEKDAYS } from './util.js';
import {
  healthOf, COLUMNS, STATION_STATES, stationName, driverOf, LEVELS, EVIDENCE, EVIDENCE_ORDER, certaintyOf, daysText,
  deadlineDates, upcomingDeadlines, allDecisions, projectByKey, waitingText, OWNER_LABELS, lineStateOf, findDecision,
  hqDecisions, DEADLINE_KINDS, LINK_KINDS, tzLabel,
} from './portfolio.js';
import { beamHtml, stationStrip, blockerList, trackLabel } from './projects.js';

const t = (x) => esc(redact(x));

function kv(rows) {
  return `<dl class="kv">${rows.filter(Boolean).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;
}

const srcBadge = (s) => (s ? `<span class="src" data-src="${esc(s)}" title="来源：${esc(s)}">${esc(s)}</span>` : '');
const projLink = (p) => `<button type="button" class="link-btn" data-building="plate:${esc(p.key)}">${t(p.short)}</button>`;

function evidenceBadges(counts) {
  const nz = EVIDENCE_ORDER.filter((k) => counts[k]);
  if (!nz.length) return '<span class="muted">还没登记结论</span>';
  return nz.map((k) => `<span class="ev" data-ev="${esc(EVIDENCE[k].tone)}" title="${esc(k)} ${esc(EVIDENCE[k].label)}：${esc(EVIDENCE[k].desc)}">${esc(k)} ${esc(EVIDENCE[k].label)} <b>${esc(counts[k])}</b></span>`).join('');
}

function levelHtml(l) {
  if (!l.level_now && !l.level_target) return '—';
  const mismatch = l.level_now && l.level_target && l.level_now !== l.level_target;
  const now = l.level_now ? `<span class="lvl" title="${esc(LEVELS[l.level_now]?.desc || '')}">${esc(l.level_now)} ${esc(LEVELS[l.level_now]?.label || '')}</span>` : '<span class="lvl">—</span>';
  const target = l.level_target ? `<span class="lvl${mismatch ? ' is-warn' : ''}" title="${esc(LEVELS[l.level_target]?.desc || '')}">目标 ${esc(l.level_target)}</span>` : '';
  return `${now}${target ? ` → ${target}` : ''}${mismatch ? ' <span class="warn-text">（还没到目标）</span>' : ''}`;
}

function driverHtml(l) {
  const d = driverOf(l.driver);
  return `${esc(d.figure)} · ${esc(d.label)}${l.driver_ref ? `<br><span class="muted">${t(l.driver_ref)}</span>` : ''}`;
}

function jobsHtml(jobs) {
  if (!jobs.length) return '';
  return `<ul class="plain">${jobs.map((j) => `<li><span><code>${t(j.label || '作业')}</code></span><span class="muted">${t(j.host || '')}${j.gpu != null ? ` · ${t(j.gpu)} 号卡` : ''}${j.state ? ` · ${t(j.state)}` : ''}</span></li>`).join('')}</ul>`;
}

/** 一个登记的数：值 + 证据级别 + “暂判”“未复算”。级别只照登记显示，小镇不升级。 */
function numberItem(n, line = null) {
  const cls = EVIDENCE[n.class] ? n.class : null;
  // 这条线上有按 E-R 登记、还没经你确认导入的结论（§5.2）：E-R 的数都挂"待你确认"
  const unconfirmed = cls === 'E-R' && line && (toNumber(line.evidence_unconfirmed) || 0) > 0;
  const ev = cls ? EVIDENCE[cls] : null;
  const tags = [
    ev ? `<span class="ev" data-ev="${esc(ev.tone)}" title="${esc(cls)} ${esc(ev.label)}：${esc(ev.desc)}">${esc(cls)}</span>` : '<span class="ev" data-ev="dashed" title="没标证据级别">未标级别</span>',
    unconfirmed ? '<span class="num-tag is-warn" title="按“判据先行”（E-R）登记，导入时要你确认一次（§5.2）；确认之前不进 Auto-Agent 管的论文">待你确认</span>' : '',
    n.provisional ? '<span class="num-tag is-warn" title="暂判：判据还没终判，不能当成通过">暂判</span>' : '',
    n.recomputed === false ? '<span class="num-tag" title="还没有脚本从结果文件复算过，是手写或转述的数">未复算</span>' : '',
  ].join('');
  return `<li><span class="num-label">${t(n.label || '—')}</span><span class="num-value">${t(n.value ?? '—')}</span><span class="num-tags">${tags}</span>${n.source ? `<span class="num-src" title="${t(n.source)}">来源：${t(n.source)}</span>` : ''}</li>`;
}

const GATE_STATUS = {
  passed_by_rule: '按预设规则通过（既有轨，不在 Auto-Agent 账本里，不画绿勾）', goal: '目标标准，不是协议', draft: '草案',
  preregistered_outside: '先写了判据，但不在 Auto-Agent 账本里',
};

function gateHtml(g) {
  if (!g) return '';
  const crit = arr(g.criteria).map(obj);
  const before = g.set_before_results === true ? '<span class="ok-text">判据先于结果写定</span>' : g.set_before_results === false ? '<span class="warn-text">判据不是先于结果写的</span>' : '<span class="muted">判据什么时候写的待核实</span>';
  const status = g.status ? GATE_STATUS[str(g.status)] || str(g.status) : '';
  return `<div class="gate-card">
    <div class="gate-head">${icon('gate')}<b>${t(g.id)}</b>${g.decision ? `<span class="muted">不过时由你定 ${t(g.decision)}</span>` : ''}</div>
    ${status ? `<p class="small"><span class="${str(g.status) === 'passed_by_rule' ? 'warn-text' : 'muted'}">${t(status)}</span>${g.verdict ? `：${t(g.verdict)}` : ''}</p>` : ''}
    ${g.confirm_note ? `<p class="warn-text small">${t(g.confirm_note)}</p>` : ''}
    ${crit.length ? `<ul class="gate-crit">${crit.map((c) => `<li><b>${t(c.name || '判据')}</b><span>${t(c.where || '')}${c.stat ? ` · ${t(c.stat)}` : ''}</span><code>${t(c.pass_if || '—')}</code></li>`).join('')}</ul>` : '<p class="muted small">判据原文还没登记（待核实）</p>'}
    <div class="small">${before}${g.set_on ? ` · ${esc(shortDate(g.set_on))} 定` : ''}</div>
    ${g.note ? `<p class="muted small">${t(g.note)}</p>` : ''}
  </div>`;
}

function lineCard(p, l, { open = false } = {}) {
  const ls = l.state ? lineStateOf(l.state) : null;
  const since = parseLocalIso(l.since);
  const paused = l.paused ? obj(l.paused) : null;
  const pausedAt = paused ? parseLocalIso(paused.at) : null;
  const gate = l.gate ? arr(p.gates).map(obj).find((g) => str(g.id) === str(l.gate)) : null;
  return `<details class="line-card"${open ? ' open' : ''} style="--pc:${safeColor(p.color)}">
    <summary>
      <span class="line-name">${t(l.name)}</span>
      ${l.negative === true && (l.state === 'done' || l.state === 'closed') ? `<span class="pf-health" data-tone="dust" title="${t(l.stone || '这条线的结论是负的')}">负结论</span>` : ls && l.state !== 'unknown' ? `<span class="pf-health" data-tone="${esc(ls.tone)}">${esc(ls.label)}</span>` : ''}
      ${stationStrip(l.stations, l.track)}
    </summary>
    ${l.headline ? `<p class="line-head">${t(l.headline)}</p>` : ''}
    ${kv([
      ['类型', `${esc(trackLabel(l.track))}${l.evidence_track ? ` · ${esc(l.evidence_track === 'legacy' ? '既有轨' : l.evidence_track === 'protocol' ? '协议轨' : l.evidence_track)}` : ''}`],
      ['驾驶员', driverHtml(l)],
      ['接管等级', levelHtml(l)],
      since ? ['这个状态从', esc(fmtWhen(since))] : null,
      paused ? ['暂停', `${t(paused.by || '你')} 叫停${pausedAt ? `（${esc(fmtWhen(pausedAt))}）` : ''}，不算失败${paused.note ? `<br><span class="muted">${t(paused.note)}</span>` : ''}`] : null,
      l.blockers.length ? ['在等', blockerList(l.blockers)] : null,
      l.negative === true && l.stone ? ['负结论', t(l.stone)] : null,
      arr(l.unknown).length ? ['待核实', `<span class="warn-text">${arr(l.unknown).map((i) => esc(stationName(l.track, Number(i) + 1) || `第 ${Number(i) + 1} 列`)).join('、')}</span> <span class="muted">（登记写明待核实，先按计划中画，不当成做完）</span>`] : null,
      l.next ? ['下一步', t(l.next)] : null,
      l.jobs.length ? ['作业', jobsHtml(l.jobs)] : null,
      ['证据', `<span class="ev-row">${evidenceBadges(l.evidence_counts)}</span>${toNumber(l.evidence_unconfirmed) ? `<br><span class="warn-text small">其中 ${esc(l.evidence_unconfirmed)} 条 E-R 还等你确认导入（§5.2）</span>` : ''}`],
      l.source ? ['来源', srcBadge(l.source)] : null,
    ])}
    ${l.numbers.length ? `<div class="line-sub">登记的数 <span class="muted">（级别照登记，小镇不升级）</span></div><ul class="nums">${l.numbers.map((n) => numberItem(n, l)).join('')}</ul>` : ''}
    ${gate ? `<div class="line-sub">关卡判据</div>${gateHtml(gate)}` : ''}
    <div class="line-actions"><button type="button" class="link-btn" data-building="p:${esc(p.key)}:line:${esc(l.id)}">在小镇里看这条线</button></div>
  </details>`;
}

function paperHtml(x) {
  const total = toNumber(x.pages_total);
  const main = toNumber(x.pages_main);
  const limit = toNumber(x.page_limit);
  const over = main != null && limit != null && main > limit;
  const built = parseLocalIso(x.built_at);
  const refs = toNumber(x.undefined_refs);
  const cites = toNumber(x.undefined_cites);
  const problems = arr(x.problems).map((q) => (typeof q === 'string' ? q : str(obj(q).text || obj(q).message))).filter(Boolean);
  const measured = main != null || total != null || built;
  return `<div class="paper${x.dormant ? ' is-dormant' : ''}">
    <div class="paper-title">${t(x.title || x.id)}${srcBadge(x.source)}${x.dormant ? '<span class="num-tag" title="只在需要时才启动">休眠</span>' : ''}</div>
    ${kv([
      x.venue ? ['投哪', t(x.venue)] : null,
      x.writer ? ['谁在写', t(x.writer)] : null,
      main != null || total != null ? ['篇幅', `${main != null ? `正文 ${esc(main)} 页` : ''}${limit != null ? ` / 限 ${esc(limit)} 页` : ''}${total != null ? ` · 含附录 ${esc(total)} 页` : ''}${over ? ` <span class="warn-text">（超 ${esc(main - limit)} 页）</span>` : ''}`] : null,
      toNumber(x.pending_lines) != null ? ['待回填', `${esc(x.pending_lines)} 处 \\pending`] : null,
      toNumber(x.bib_total) != null ? ['参考文献', `${esc(x.bib_total)} 条${toNumber(x.bib_verify) ? ` · <span class="warn-text">${esc(x.bib_verify)} 处 VERIFY</span>` : ''}`] : null,
      refs || cites ? ['未定义', `<span class="warn-text">${refs ? `${esc(refs)} 处引用` : ''}${refs && cites ? '、' : ''}${cites ? `${esc(cites)} 处文献` : ''}</span>`] : null,
      built ? ['上次构建', `${esc(fmtWhen(built))}${x.sources_newer_than_build ? ' <span class="warn-text">（源文件比构建新）</span>' : ''}`] : null,
      problems.length ? ['问题', `<span class="warn-text">${problems.map(t).join('；')}</span>`] : null,
    ])}
    ${measured ? '' : '<p class="muted small">还没有构建产物可读，只有登记的信息。</p>'}
  </div>`;
}

function decisionItem(d, p) {
  const wait = toNumber(d.wait_days);
  const maybe = d.done_like === true;
  return `<li class="decision${maybe ? ' is-maybe' : ''}" data-decision="${esc(`${p ? p.key : d.project}:${d.id}`)}">
    <span class="flag-pole" style="--pc:${safeColor(p ? p.color : d.color, '#9aa0aa')}" aria-hidden="true">${icon('flag')}</span>
    <span class="decision-body"><b>${t(d.id)}</b> ${t(d.title || '')}${maybe ? ` <span class="num-tag" title="写法像已经定了或做完了，但来源里没标“已定”；不算进等你定的件数">可能已经不用你定</span>` : ''}${d.when ? ` <span class="num-tag">${t(d.when)}</span>` : ''}<br><span class="muted">在哪回答：${t(d.answer_in || '待核实')}${wait != null ? ` · 已等 ${esc(wait)} 天` : d.since ? ` · ${esc(shortDate(d.since))} 起` : ''}${maybe && d.done_note ? ` · ${t(d.done_note)}` : ''}</span></span>
  </li>`;
}

function negativeItem(n) {
  const cls = EVIDENCE[n.class] ? n.class : null;
  const tag = cls ? `<span class="ev" data-ev="${esc(EVIDENCE[cls].tone)}" title="${esc(cls)} ${esc(EVIDENCE[cls].label)}">${esc(cls)}</span>`
    : '<span class="ev" data-ev="dashed" title="登记里没写证据级别，也没有对应的证据条目">未标级别</span>';
  return `<li>${icon('stone')}<span>${t(n.text)} ${tag}${n.line ? ` <span class="muted">· ${t(n.line)}</span>` : ''}</span></li>`;
}

// ---------- 各种详情 ----------

let currentPf = null; // portfolioView 调用期间的 portfolio（给项目详情里的自动化列表查名字）

function projectAutomations(p) {
  const ids = arr(p.automations).map(str);
  if (!ids.length || !currentPf) return '';
  const all = new Map(currentPf.automations.map((a) => [str(a.id), a]));
  const rows = ids.map((id) => all.get(id) || { id, name: id });
  return `<h4>这个项目的自动化 <span class="h4-val">${rows.length} 项</span></h4><ul class="plain">${rows.map((a) => `<li><span>${t(a.name || a.id)}</span><span class="muted">${t(a.schedule || a.cron || '')}${a.where_text ? ` · ${t(a.where_text)}` : ''}</span></li>`).join('')}</ul><p><button type="button" class="btn" data-open-inventory>${icon('list')}<span>打开自动化清单</span></button></p>`;
}

function projectView(state, p) {
  const h = healthOf(p.health);
  const nd = p.next_deadline;
  const papers = p.papers.length ? p.papers.map(paperHtml).join('') : '';
  // 服务器给 lean.{gate_passed, theorems, sorry, source}，各主线的 lean.claimed 是会话自报的原话（粉笔白）
  const selfCount = p.lean ? toNumber(p.lean.theorems ?? p.lean.self_proved) : null;
  const leanLines = p.lines.filter((l) => l.lean && typeof l.lean === 'object' && (l.lean.claimed || arr(l.lean.migrate).length));
  const lean = p.lean ? kv([
    toNumber(p.lean.gate_passed) != null ? ['过了 lean_gate', `${esc(p.lean.gate_passed)} 条 <span class="muted">（只有这些算金砖）</span>`] : null,
    selfCount != null ? ['项目自证（粉笔白）', `${esc(selfCount)} 条`] : null,
    toNumber(p.lean.sorry) != null ? ['sorry', `${esc(p.lean.sorry)}${p.lean.source ? ` <span class="muted">（${t(p.lean.source)}）</span>` : ''}`] : null,
  ]) + (leanLines.length ? `<ul class="plain">${leanLines.map((l) => `<li><span>${t(l.name)}</span><span class="muted">${t(l.lean.claimed || '')}${arr(l.lean.migrate).length ? `<br>打算迁入关卡：${arr(l.lean.migrate).map((m) => t(m)).join('、')}` : ''}</span></li>`).join('')}</ul><p class="muted small">项目自己证的定理没走 Auto-Agent 的陈述批准和 lean_gate，只算粉笔白，不算金砖。</p>` : '') : '';
  // 现状摘要过期：写摘要之后，项目的 STATUS 又有新记录（采集器实测）
  const outdated = arr(p.summary_outdated).map(obj);
  const outdatedHtml = outdated.length ? `<p class="warn-text small">现状摘要过期了：${outdated.map((o) => `${t(o.label || 'STATUS')} 在 ${o.latest_at ? esc(fmtWhen(parseLocalIso(o.latest_at))) : '摘要之后'}又有新记录${o.latest_title ? `「${t(o.latest_title)}」` : ''}`).join('；')}。下面的状态以登记和摘要为准，最新进展看 STATUS。</p>` : '';
  const body = `<div class="hero-status">${beamHtml(p.health)}<span>${esc(h.label)}</span>${p.last_activity_ms ? `<span class="muted">最近动静 ${esc(fmtAgo(p.last_activity_ms))}</span>` : ''}</div>
    ${p.headline ? `<p class="blurb">${t(p.headline)}</p>` : ''}
    ${outdatedHtml}
    ${kv([
      ['在等', t(waitingText(p) || '—')],
      nd ? ['最近截止', `<button type="button" class="link-btn" data-deadline="${esc(nd.id)}">${t(nd.label || nd.id)}</button> · ${esc(daysText(nd.days_left))}${certaintyOf(nd.certainty).q ? ` <span class="muted">（${esc(certaintyOf(nd.certainty).qText)}）</span>` : ''}`] : null,
      ['等你定', `${esc(p.decisions.pending)} 件${toNumber(p.decisions.maybe_done) ? `，另有 ${esc(p.decisions.maybe_done)} 件可能已经不用你定` : ''}${p.decisions.source ? ` <span class="muted">（来源 ${t(p.decisions.source)}${p.decisions.stale ? '，可能过期' : ''}）</span>` : ''}`],
      ['中台接管', `${esc(p.takeover.hub_lines)} / ${esc(p.takeover.lines)} 条主线`],
      p.stale_hours != null ? ['多久没动静', `${esc(p.stale_hours < 48 ? `${Math.round(p.stale_hours)} 小时` : `${Math.floor(p.stale_hours / 24)} 天`)}${p.stale_hours >= 48 ? ' <span class="warn-text">（超过 48 小时算停摆）</span>' : ''}`] : null,
    ])}
    <h4>主线 <span class="h4-val">${p.lines.length} 条</span></h4>
    ${p.lines.length ? p.lines.map((l, i) => lineCard(p, l, { open: i === 0 })).join('') : '<p class="empty">登记里还没有主线</p>'}
    ${arr(p.gates).length ? `<h4>关卡判据 <span class="h4-val">${arr(p.gates).length} 个</span></h4>${arr(p.gates).map((g) => gateHtml(obj(g))).join('')}` : ''}
    ${papers ? `<h4>论文</h4>${papers}` : ''}
    ${lean ? `<h4>Lean</h4>${lean}` : ''}
    ${p.decisions.items.length ? `<h4>等你定的事</h4><ul class="decisions">${p.decisions.items.map((d) => decisionItem(d, p)).join('')}</ul>` : ''}
    ${p.negatives.length ? `<h4>负结果（照实列出）</h4><ul class="negatives">${p.negatives.map(negativeItem).join('')}</ul>` : ''}
    ${p.artifacts.length ? `<h4>产出页面</h4><ul class="plain artifacts">${p.artifacts.map((a) => `<li><span>${t(a.title || '页面')}${a.state === 'retired' ? ' <span class="muted">（已停更，以本地页为准）</span>' : ''}${a.writer ? `<br><span class="muted small">${t(a.writer)}</span>` : ''}</span><span class="muted">${a.local || a.path ? `<code>${t(a.local || a.path)}</code>` : ''}${a.updated ? ` · ${esc(shortDate(a.updated))}` : ''}</span></li>`).join('')}</ul>` : ''}
    ${projectAutomations(p)}
    <p class="muted small">小镇只显示，不替你做决定；每件事都写着在哪里回答。</p>`;
  return { kind: `项目街区 · ${p.key}`, title: p.name, focus: `plate:${p.key}`, body, chat: p.key };
}

function lineView(p, l) {
  return { kind: `主线 · ${p.short}`, title: l.name, focus: `p:${p.key}:line:${l.id}`, body: lineCard(p, l, { open: true }) + `<p class="muted small">所属项目：${projLink(p)}</p>` };
}

function stationView(p, l, col) {
  const c = COLUMNS[col - 1];
  const s = l.stations[col - 1] || 'none';
  const st = STATION_STATES[s];
  // 场景把判据门（天平）放在这条线空着的工位格子里，编号就是那一格（world/district.js 的 balance）
  const gates = s === 'none' ? arr(p.gates).map(obj).filter((g) => str(g.line) === str(l.id)) : [];
  if (gates.length) {
    const ids = gates.map((g) => str(g.id)).filter(Boolean).join(' · ');
    const body = `<p class="blurb">这一格放着这条线的判据门（天平）；第 ${c.n} 列本身这条线用不上。判据只照登记显示，暂判不算通过。</p>
      ${gates.map(gateHtml).join('')}
      ${kv([['主线', `<button type="button" class="link-btn" data-building="p:${esc(p.key)}:line:${esc(l.id)}">${t(l.name)}</button>`], ['项目', projLink(p)]])}`;
    return { kind: `判据门 · ${p.short}`, title: `${l.name} · ${ids || '判据门'}`, focus: `p:${p.key}:line:${l.id}:${col}`, body: `<div style="--pc:${safeColor(p.color)}">${body}</div>` };
  }
  const body = `<div class="hero-status"><i class="st8 big" data-state="${esc(s)}"></i><span>${esc(st.label)}</span></div>
    <p class="blurb">${esc(st.desc)}</p>
    ${kv([
      ['列', `第 ${c.n} 列 · ${esc(c.name)}（${esc(c.shape)}）`],
      ['这条线上', esc(stationName(l.track, col))],
      c.gate ? ['人工节点', `${icon('gate')} ${esc(c.gate)}`] : null,
      ['主线', `<button type="button" class="link-btn" data-building="p:${esc(p.key)}:line:${esc(l.id)}">${t(l.name)}</button>`],
      ['项目', projLink(p)],
    ])}
    ${s === 'blocked' && l.blockers.length ? `<h4>在等</h4>${blockerList(l.blockers)}` : ''}`;
  return { kind: `工位 · ${p.short}`, title: `${l.name} · ${c.name}`, focus: `p:${p.key}:line:${l.id}:${col}`, body: `<div style="--pc:${safeColor(p.color)}">${body}</div>` };
}

function columnView(p, col) {
  const c = COLUMNS[col - 1];
  const rows = p.lines.map((l) => ({ l, s: l.stations[col - 1] || 'none' })).filter((x) => x.s !== 'none');
  const body = `${kv([['列', `第 ${c.n} 列 · ${esc(c.name)}`], c.gate ? ['人工节点', esc(c.gate)] : null, ['项目', projLink(p)]])}
    <h4>这一列的工位</h4>
    ${rows.length ? `<ul class="rows compact">${rows.map(({ l, s }) => `<li class="row" data-building="p:${esc(p.key)}:line:${esc(l.id)}:${col}" tabindex="0"><div class="row-main"><i class="st8" data-state="${esc(s)}"></i><span class="row-name">${t(l.name)}</span><span class="row-meta">${esc(STATION_STATES[s].label)}</span></div><div class="row-sub">${esc(stationName(l.track, col))}</div></li>`).join('')}</ul>` : '<p class="empty">这个项目在这一列没有工位</p>'}`;
  return { kind: `流水线矩阵 · ${p.short}`, title: `${p.short} · ${c.name}`, focus: `plate:${p.key}`, body: `<div style="--pc:${safeColor(p.color)}">${body}</div>` };
}

function deadlineView(pf, d) {
  const p = projectByKey(pf, d.project);
  const c = certaintyOf(d.certainty);
  const jam = pf.congestion.find((j) => d.at_local && d.at_local.slice(0, 10) >= str(j.from) && d.at_local.slice(0, 10) <= str(j.to));
  const body = `<div class="hero-status"><span class="big-num">${esc(daysText(d.days_left))}</span>${c.q ? `<span class="muted">${esc(c.qText)}</span>` : ''}</div>
    ${kv([
      ['日期', `${esc(deadlineDates(d))}${d.date && d.tz && d.tz !== 'Asia/Shanghai' ? ` <span class="muted">${esc(tzLabel(d.tz))}</span>` : ''}`],
      d.at_local ? ['换成本机时间', `${esc(fmtWhen(parseLocalIso(d.at_local)))}${d.tz ? ` <span class="muted">（原文按${esc(tzLabel(d.tz))}）</span>` : ''}`] : null,
      ['确定程度', `${esc(c.label)}${d.certainty === 'conflict' ? '：两份档案说法不一，两个日期都画' : d.certainty === 'estimated' ? '：官方还没公布，虚线门楼加“?”' : d.certainty === 'proposed' ? '：只是建议的日子，你还没定' : ''}`],
      p ? ['项目', projLink(p)] : ['项目', '跨项目'],
      d.kind ? ['类型', esc(DEADLINE_KINDS[d.kind] || d.kind)] : null,
      d.source ? ['来源', t(d.source)] : null,
      jam ? ['拥堵', `<span class="warn-text">${esc(shortDate(jam.from))}–${esc(shortDate(jam.to))} 有 ${esc(jam.count)} 个截止</span>`] : null,
    ])}
    <p class="muted small">日期没核实前，小镇不会按它自动做任何事。</p>`;
  return { kind: '截止', title: d.label, focus: `arch:${d.id}`, body };
}

function avenueView(pf) {
  const list = upcomingDeadlines(pf);
  const body = `<p class="blurb">从 11-01 铺到 03-31，每周一根路桩、每月一座牌坊；“今天电车”每晚前进一格。官方日期是实心门楼，估计日期是虚线门楼加“?”。</p>
    ${pf.congestion.length ? `<h4>截止拥堵段</h4><ul class="plain">${pf.congestion.map((j) => `<li><span class="warn-text">${esc(shortDate(j.from))}–${esc(shortDate(j.to))}</span><span>${esc(j.count)} 个截止</span></li>`).join('')}</ul>` : ''}
    <h4>还没到的截止</h4>
    ${list.length ? `<ul class="rows compact">${list.map((d) => {
      const p = projectByKey(pf, d.project);
      const c = certaintyOf(d.certainty);
      return `<li class="row" data-building="arch:${esc(d.id)}" tabindex="0"><div class="row-main"><i class="dl-dot" style="--pc:${safeColor(p ? p.color : '', '#9aa0aa')}"></i><span class="row-name">${t(d.label)}</span><span class="row-meta">${esc(daysText(d.days_left))}${c.q ? '?' : ''}</span></div><div class="row-sub">${esc(deadlineDates(d))} · ${esc(c.label)}${p ? ` · ${t(p.short)}` : ''}</div></li>`;
    }).join('')}</ul>` : '<p class="empty">没有</p>'}`;
  return { kind: '截止大道', title: '截止大道', focus: 'avenue', body };
}

function hostOf(pf, alias) {
  return pf.hosts.find((h) => str(h.alias) === alias) || null;
}

function ownerName(pf, key) {
  if (key == null) return '—';
  if (key === 'neighbor' || key === 'other') return '别人的';
  if (key === 'data_collection') return '数据收集';
  return projectByKey(pf, key)?.short || str(key);
}

function gpuRows(pf, h) {
  if (!h.gpus.length) return `<p class="empty">${h.managed === false ? '没纳入管理，不登记显卡' : '没有登记显卡'}</p>`;
  return `<table class="tbl"><thead><tr><th>卡</th><th>名义</th><th>实际</th><th class="num">利用率</th><th class="num">显存</th></tr></thead><tbody>${h.gpus.map((g) => {
    const mismatch = g.actual != null && g.assigned != null && g.actual !== g.assigned;
    const live = h.polled === true || g.live === true;
    return `<tr data-gpu="${esc(`${h.alias}:${g.index}`)}"><td>${esc(g.index)}${g.contended ? ' <span class="warn-text" title="几个项目在争这张卡">争用</span>' : ''}</td><td>${esc(ownerName(pf, g.assigned))}</td><td${mismatch ? ' class="warn-text"' : ''}>${live ? esc(ownerName(pf, g.actual ?? null)) : '<span class="muted">没有实时数据</span>'}</td><td class="num">${toNumber(g.util) == null ? '—' : `${esc(g.util)}%`}</td><td class="num">${toNumber(g.used_mib) == null ? '—' : `${(g.used_mib / 1024).toFixed(1)}/${(toNumber(g.total_mib) / 1024 || 0).toFixed(0)} GB`}</td></tr>`;
  }).join('')}</tbody></table>`;
}

function hostStatusHtml(h) {
  const checked = parseLocalIso(h.checked_at);
  if (h.managed === false && h.polled !== true) return `<span class="st st-skipped">${t(h.status || '未纳入管理')}</span><span class="muted">只列出来，小镇不查它</span>`;
  if (h.polled === true && h.ok === false) {
    return h.offline_is_normal ? `<span class="st st-skipped">${t(h.offline_label || '可能休眠')}</span><span class="muted">这台机器离线是常事，不算故障</span>` : `<span class="st st-failed">连不上</span>${checked ? `<span class="muted">${esc(fmtAgo(checked))}试过</span>` : ''}`;
  }
  if (h.polled === true) return `<span class="st st-done">有实时数据</span>${checked ? `<span class="muted">${esc(fmtAgo(checked))}查过${h.managed === false ? ` · ${t(h.status || '未纳入管理')}，只读` : ''}</span>` : ''}`;
  return '<span class="st st-skipped">未接入</span><span class="muted">还没有实时数据，只显示登记的名义分卡</span>';
}

/** 所有机器一张表：电厂视图的镜头框住纳管的主力电厂和 GPU 岛，别的机器从这里点过去 */
function plantsView(pf) {
  const hosts = pf.hosts.filter((h) => h.polled === true || (h.managed !== false && h.gpus.length));
  const rows = hosts.map((h) => {
    const live = h.polled === true && h.ok !== false;
    const owners = [...new Set(h.gpus.map((g) => g.actual).filter((k) => k != null))].map((k) => ownerName(pf, k)).join('、');
    const checked = parseLocalIso(h.checked_at);
    const state = h.polled !== true ? '未接入' : h.ok === false ? (h.offline_is_normal ? str(h.offline_label || '可能休眠') : '连不上') : checked ? `${fmtAgo(checked)}查过` : '查过';
    return `<li class="row" data-building="plant:${esc(h.alias)}" data-focus="plant:${esc(h.alias)}" tabindex="0"><div class="row-main"><span class="row-name">${t(h.label || h.alias)}</span><span class="row-meta">${live ? `在用 ${h.gpus.filter((g) => g.in_use).length}/${h.gpus.length}` : '—'}</span></div><div class="row-sub">${esc(state)}${live ? ` · ${owners ? t(owners) : '空着'}` : ''}</div></li>`;
  });
  return { kind: '电厂', title: '所有机器', body: rows.length ? `<ul class="rows compact">${rows.join('')}</ul><p class="muted small">点一行看这台机器的每张卡，镜头也会移过去。</p>` : '<p class="empty">还没有登记机器</p>' };
}

function plantView(state, pf, alias) {
  const h = hostOf(pf, alias);
  if (!h) return { kind: '电厂', title: alias, focus: `plant:${alias}`, body: '<p class="empty">登记里没有这台机器</p>' };
  const wd = obj(h.watchdog);
  const body = `<div class="hero-status">${hostStatusHtml(h)}</div>
    ${kv([
      ['机器', t(h.label || alias)],
      h.note ? ['说明', t(h.note)] : null,
      h.host_mem ? ['主机内存', t(typeof h.host_mem === 'object' ? JSON.stringify(h.host_mem) : h.host_mem)] : null,
      h.disk ? ['磁盘', t(typeof h.disk === 'object' ? JSON.stringify(h.disk) : h.disk)] : null,
      wd.installed != null ? ['看门狗', wd.installed ? `装了${arr(wd.missing).length ? ` · <span class="warn-text">没配：${arr(wd.missing).map((k) => esc(ownerName(pf, k))).join('、')}</span>` : ''}` : '<span class="warn-text">没装</span>'] : null,
    ])}
    <h4>反应堆（一张卡一座）</h4>${gpuRows(pf, h)}
    <p class="muted small">外圈虚线是名义归属（登记），实心是实际在用的进程归属（实时轮询）；两者不一致时加一圈黄色。别人的进程画成灰线，小镇从不动它们。</p>
    ${state?.remote?.host && alias === state.remote.host ? '<p><button type="button" class="link-btn" data-building="remote-island">看 GPU 岛的实时显存和进程</button></p>' : ''}`;
  return { kind: '电厂', title: str(h.label || alias), focus: `plant:${alias}`, body };
}

function gpuView(pf, id) {
  const [alias, idx] = str(id).split(':');
  const h = hostOf(pf, alias);
  const g = h ? h.gpus.find((x) => String(x.index) === idx) : null;
  if (!g) return { kind: '反应堆', title: id, focus: `plant:${alias}`, body: '<p class="empty">登记里没有这张卡</p>' };
  const live = h.polled === true || g.live === true;
  const users = arr(g.users).map((u) => (typeof u === 'string' ? u : str(obj(u).project || obj(u).owner || obj(u).label))).filter(Boolean);
  const body = `${kv([
    ['机器', t(h.label || alias)],
    g.name ? ['型号', t(g.name)] : null,
    ['名义归属', esc(ownerName(pf, g.assigned))],
    ['实际在用', live ? esc(ownerName(pf, g.actual ?? null)) : '<span class="muted">还没有实时数据</span>'],
    users.length ? ['卡上的进程', users.map((u) => esc(ownerName(pf, u))).join('、')] : null,
    g.contended ? ['争用', '<span class="warn-text">几个项目在争这张卡</span>'] : null,
    ['利用率', toNumber(g.util) == null ? '—' : `${esc(g.util)}%`],
    ['显存', toNumber(g.used_mib) == null ? '—' : `${(g.used_mib / 1024).toFixed(1)} / ${(toNumber(g.total_mib) / 1024 || 0).toFixed(0)} GB`],
  ])}<p class="muted small">分卡只由你定；登记里的名义归属只用来显示。小镇从不动任何进程。</p>`;
  return { kind: '反应堆', title: `${alias} · ${idx} 号卡`, focus: `plant:${alias}:gpu:${idx}`, body };
}

function decisionView(pf, id) {
  const d = findDecision(pf, id);
  if (!d) return { kind: '待拍板', title: str(id), focus: 'decision-wall', body: '<p class="empty">现在的登记里找不到这件事（可能已经定了，也可能编号写法变了）</p>' };
  const p = projectByKey(pf, d.project);
  const line = d.line && p ? p.lines.find((l) => l.id === d.line) : null;
  const body = `${kv([
    ['事情', t(d.title || '—')],
    ['项目', p ? projLink(p) : '跨项目（总体管理）'],
    line ? ['卡住的主线', `<button type="button" class="link-btn" data-building="p:${esc(p.key)}:line:${esc(line.id)}">${t(line.name)}</button>`] : null,
    ['在哪回答', t(d.answer_in || '待核实')],
    toNumber(d.wait_days) != null ? ['已经等了', `${esc(d.wait_days)} 天`] : d.since ? ['从', esc(shortDate(d.since))] : null,
    d.from === 'blocker' ? ['来源', '主线的阻塞里写着这个编号（不在待拍板清单里）'] : p && p.decisions.source ? ['来源', t(p.decisions.source)] : d.project === 'hq' ? ['来源', '登记（总体管理）'] : null,
  ])}<p class="muted small">小镇不替你做决定。你可以在“待办”里回复：原话原样存档，再交给这个项目的 Claude 记进它的 docs/；也可以到“在哪回答”写的地方回复。</p>`;
  return { kind: `待拍板 · ${p ? p.short : '总体'}`, title: str(d.id), focus: 'decision-wall', body };
}

function decisionWallView(state, pf) {
  const list = allDecisions(pf);
  const cards = arr(obj(obj(state).decisions).open);
  const local = obj(pf.local);
  const limitAt = parseLocalIso(local.claude_limit_hit_at);
  const byProject = new Map();
  for (const d of list) {
    if (!byProject.has(d.project)) byProject.set(d.project, []);
    byProject.get(d.project).push(d);
  }
  const groups = [...byProject.entries()].map(([k, items]) => {
    const p = projectByKey(pf, k);
    const shown = items.slice(0, 12);
    return `<h4>${p ? t(p.short) : k === 'hq' ? '总体管理' : '跨项目'} <span class="h4-val">${items.length} 件</span></h4><ul class="decisions">${shown.map((d) => decisionItem(d, p)).join('')}</ul>${items.length > shown.length ? `<p class="more">还有 ${items.length - shown.length} 件</p>` : ''}`;
  }).join('');
  const totalPending = pf.projects.reduce((s, p) => s + (p.decisions.pending || 0), 0) + hqDecisions(pf).filter((d) => d.done_like !== true).length;
  const maybeDone = list.filter((d) => d.done_like === true).length;
  const actions = arr(obj(pf.hq).actions);
  const limitWhere = local.claude_limit_where ? `（${t(local.claude_limit_where)}${toNumber(local.claude_limit_task) != null ? ` · 任务 #${esc(local.claude_limit_task)}` : ''}）` : '';
  const body = `<p class="blurb">每件待拍板的事一面旗，旗杆高度是已经等了几天。中台的卡片照旧插在邮箱上。</p>
    ${kv([
      ['等你定', `${esc(totalPending)} 件${maybeDone ? `，另有 ${esc(maybeDone)} 件写法像已经定了、可能已经不用你定（下面标出来了）` : ''}${list.length - maybeDone < totalPending ? ` <span class="muted">（列出了 ${list.length - maybeDone} 件明细）</span>` : ''}`],
      ['中台卡片', cards.length ? `<button type="button" class="link-btn" data-building="mayor">${esc(cards.length)} 张等回复</button>` : '没有'],
      ['优先级', pf.hq && pf.hq.priority ? t(pf.hq.priority) : '<span class="warn-text">优先级未定</span>'],
      limitAt ? ['额度', `最近一次撞到额度上限：${esc(fmtWhen(limitAt))}${limitWhere}`] : null,
      toNumber(local.disk_free_gb) != null ? ['本机磁盘', `剩 ${esc(local.disk_free_gb)} GB <span class="muted">（实测）</span>`] : null,
    ])}
    ${actions.length ? `<h4>要你本人去做的事 <span class="h4-val">${actions.length} 件</span></h4><ul class="plain">${actions.map((a) => `<li><span>${a.urgent ? '<b class="warn-text">急</b> ' : ''}${t(a.title || a.id)}</span><span class="muted">${t(a.where || '')}</span></li>`).join('')}</ul>` : ''}
    ${groups || '<p class="empty">没有登记待拍板的事</p>'}
    <p class="muted small">小镇里没有批准按钮：中台的卡片照卡片上的命令在终端回复；项目里的事可以在控制条的“待办”里回复，或者到写明的会话里回答。</p>`;
  return { kind: '建筑', title: '决策墙', focus: 'decision-wall', body };
}

function inventoryView(pf) {
  return { kind: '建筑', title: '自动化清单', focus: 'inventory', body: `<p class="blurb">每个会自己动的东西都画成一个钟，放在它实际所在的位置。共 ${pf.automations.length} 项登记的自动化。</p><p><button type="button" class="btn" data-open-inventory>${icon('list')}<span>打开自动化清单</span></button></p>` };
}

function competitionView(p, which) {
  const comp = p.competitions[0];
  const bj = beijingWall(new Date());
  let windowText = '—';
  if (comp && comp.upload_window) {
    const w = obj(comp.upload_window);
    const nowHm = `${pad2(bj.hour)}:${pad2(bj.minute)}`;
    const inWin = w.from && w.to && nowHm >= str(w.from) && nowHm < str(w.to);
    windowText = `北京 ${t(w.from)}–${t(w.to)} · 现在北京 ${nowHm}，${inWin ? '<span class="ok-text">窗口开着</span>' : '窗口关着'}`;
  }
  const quota = comp ? obj(comp.quota) : {};
  const body = comp ? `${kv([
    ['比赛', t(comp.name || '—')],
    toNumber(quota.total) != null ? ['提交次数', `已交 ${esc(quota.used ?? '—')} / ${esc(quota.total)}${quota.per_day ? ` · 每天最多 ${esc(quota.per_day)} 次` : ''}`] : null,
    ['上传窗口', windowText],
    comp.ranking ? ['排名', t(comp.ranking)] : null,
    comp.uploader ? ['谁来上传', t(comp.uploader)] : null,
  ])}<p class="muted small">上传、选版本、发布看板永远由你本人做。</p>` : '<p class="empty">登记里没有比赛信息</p>';
  const titles = { arena: '竞技场', 'arena:kiosk': '提交亭', school: '操作员学校' };
  return { kind: `比赛 · ${titles[which] || which}`, title: titles[which] || which, focus: which, body: body + `<p class="muted small">所属项目：${projLink(p)}</p>` };
}

/** 管道有几个终点时，场景给每一段一个编号 link:<id>:<终点>；这里先按整条找，找不到再去掉最后一段。 */
/** 电线：场景按名义分卡画的 link:power-<机器>-<项目>（不在登记的 links 里）。实际在用只认实时轮询。 */
function powerLinkView(pf, alias, key) {
  const h = hostOf(pf, alias);
  const name = ownerName(pf, key);
  if (!h) return { kind: '电线', title: `${alias} → ${name}`, focus: `plant:${alias}`, body: '<p class="empty">登记里没有这台机器</p>' };
  const cards = h.gpus.filter((g) => str(g.assigned) === key);
  const live = cards.filter((g) => h.polled === true || g.live === true);
  const using = live.filter((g) => arr(g.users).some((u) => str(obj(u).project) === key) || str(g.actual) === key);
  const body = `<p class="blurb">电线颜色是项目，粗细是名义分到的卡数，流光是实时利用率；虚线表示分了卡、没看到在用，或者这台机器还没接入实时轮询。分卡只由你定。</p>${kv([
    ['机器', t(h.label || alias)],
    ['名义分卡', cards.length ? `${esc(cards.length)} 张（${cards.map((g) => `${esc(g.index)} 号`).join('、')}）` : '没有登记'],
    ['实际在用', live.length ? (using.length ? `${using.map((g) => `${esc(g.index)} 号`).join('、')} 在用` : '<span class="muted">实时轮询里没看到这个项目在用</span>') : '<span class="muted">还没接入实时轮询（只是名义分卡）</span>'],
    ['项目', projectByKey(pf, key) ? projLink(projectByKey(pf, key)) : esc(name)],
  ])}`;
  return { kind: '电线', title: `${alias} → ${name}`, focus: `plant:${alias}`, body };
}

function linkView(pf, id) {
  const pm = /^power-(.+)-([a-z][a-z0-9_]*)$/.exec(id);
  if (pm && !pf.links.some((x) => str(x.id) === id)) return powerLinkView(pf, pm[1], pm[2]);
  let l = pf.links.find((x) => str(x.id) === id);
  if (!l && id.includes(':')) l = pf.links.find((x) => str(x.id) === id.slice(0, id.lastIndexOf(':')));
  if (!l) return { kind: '连线', title: id, focus: `link:${id}`, body: '<p class="empty">登记里没有这条线</p>' };
  const name = (x) => {
    const s = str(x);
    if (s.startsWith('plant:')) return `${s.slice(6)} 电厂`;
    if (s === 'oldtown:lab') return '老城实验楼';
    if (s === 'auto_agent') return 'Auto-Agent（老城）';
    return projectByKey(pf, s)?.short || s;
  };
  const line = l.line ? pf.projects.flatMap((p) => p.lines.map((x) => ({ p, x }))).find((r) => r.x.id === l.line) : null;
  return {
    kind: LINK_KINDS[l.kind] || '连线', title: str(l.label || id), focus: `link:${id}`,
    body: kv([
      ['类型', esc(LINK_KINDS[l.kind] || l.kind || '—')],
      ['从', t(name(l.from))],
      ['到', arr(l.to).map((x) => t(name(x))).join('、') || '—'],
      line ? ['相关主线', `<button type="button" class="link-btn" data-building="p:${esc(line.p.key)}:line:${esc(line.x.id)}">${t(line.x.name)}</button>`] : null,
    ]) + (l.kind === 'contention' ? '<p class="muted small">争用只是显示：分卡由你定，小镇和中台都不动任何进程。</p>' : ''),
  };
}

function chatBoothView(rooms, room) {
  const r = arr(rooms).find((x) => x.key === room);
  return { kind: '对话亭', title: r ? r.name : room, focus: `chat:${room}`, chat: room, body: `<p class="blurb">在这里直接和 Claude 对话，按项目分房间。</p><p><button type="button" class="btn" data-chat="${esc(room)}">${icon('chat')}<span>打开对话</span></button></p>` };
}

/**
 * 检查器：sel = {type, id}。认得的返回 {kind, title, focus, body}，不认得的返回 null（交回 app.js 的老城详情）。
 */
export function portfolioView(state, pf, sel, { rooms = null } = {}) {
  if (!sel) return null;
  currentPf = pf;
  const type = sel.type;
  const id = str(sel.id);
  if (type === 'deadline') {
    const d = pf.deadlines.find((x) => x.id === id);
    return d ? deadlineView(pf, d) : { kind: '截止', title: id, focus: 'avenue', body: '<p class="empty">登记里没有这个截止</p>' };
  }
  if (type === 'decision') return decisionView(pf, id);
  if (type === 'gpu') return gpuView(pf, id);
  if (type === 'station') return portfolioView(state, pf, { type: 'building', id }, { rooms });
  if (type === 'column') {
    const [key, col] = id.split(':');
    const p = projectByKey(pf, key);
    return p ? columnView(p, Number(col)) : null;
  }
  if (type !== 'building') return null;
  if (id.startsWith('chat:')) return chatBoothView(rooms, id.slice(5));
  if (!pf.enabled) {
    if (/^(plate:|p:|plant:|lighthouse:|link:|arch:)|^(avenue|decision-wall|inventory|arena|arena:kiosk|school|plants)$/.test(id)) {
      return { kind: '项目街区', title: id, body: '<p class="empty">项目街区还没接入（服务器没有返回 portfolio 数据）</p>' };
    }
    return null;
  }
  if (id.startsWith('plate:')) {
    const p = projectByKey(pf, id.slice(6));
    return p ? projectView(state, p) : null;
  }
  if (id.startsWith('p:')) {
    const [, key, kind, ...rest] = id.split(':');
    const p = projectByKey(pf, key);
    if (!p) return null;
    if (kind === 'line') {
      if (rest.length > 1 && rest[rest.length - 1] === 'num') rest.pop(); // 拉近后的数字牌：看的就是这条线
      const col = /^\d$/.test(rest[rest.length - 1]) && rest.length > 1 ? Number(rest.pop()) : null;
      const l = p.lines.find((x) => x.id === rest.join(':'));
      if (!l) return { kind: `主线 · ${p.short}`, title: rest.join(':'), focus: `plate:${p.key}`, body: '<p class="empty">登记里没有这条线</p>' };
      return col ? stationView(p, l, col) : lineView(p, l);
    }
    if (kind === 'landmark') {
      const mine = pf.deadlines.filter((d) => d.project === p.key).sort((a, b) => (a.at_ms ?? Infinity) - (b.at_ms ?? Infinity));
      return { kind: `倒计时地标 · ${p.short}`, title: p.next_deadline ? `${p.next_deadline.label} · ${daysText(p.next_deadline.days_left)}` : '倒计时', focus: id, body: mine.length ? `<ul class="rows compact">${mine.map((d) => `<li class="row" data-building="arch:${esc(d.id)}" tabindex="0"><div class="row-main"><span class="row-name">${t(d.label)}</span><span class="row-meta">${esc(daysText(d.days_left))}${certaintyOf(d.certainty).q ? '?' : ''}</span></div><div class="row-sub">${esc(deadlineDates(d))} · ${esc(certaintyOf(d.certainty).label)}</div></li>`).join('')}</ul>` : '<p class="empty">登记里没有这个项目的截止</p>' };
    }
    if (kind === 'gates') {
      const nodes = p.lines.map((l) => obj(l.nodes)).filter((n) => Object.keys(n).length);
      return { kind: `四道闸 · ${p.short}`, title: '四道闸', focus: id, body: `<p class="blurb">人来拍板的四个节点：确认研究简报、批准 Lean 陈述、批准实验协议、决定投稿。小镇只显示，不放批准按钮。</p>${COLUMNS.filter((c) => c.gate).map((c) => `<div class="gate-line">${icon('gate')}<span><b>第 ${c.n} 列</b> ${esc(c.gate)}</span></div>`).join('')}${nodes.length ? `<h4>登记的节点状态</h4><ul class="plain">${nodes.map((n) => Object.entries(n).map(([k, v]) => `<li><span>${t(k)}</span><span class="muted">${t(v)}</span></li>`).join('')).join('')}</ul>` : ''}${p.decisions.items.length ? `<h4>等你定的事</h4><ul class="decisions">${p.decisions.items.map((d) => decisionItem(d, p)).join('')}</ul>` : ''}` };
    }
    if (kind === 'press') {
      const paper = p.papers.find((x) => str(x.id) === rest.join(':'));
      return { kind: `印刷机 · ${p.short}`, title: paper ? str(paper.title || paper.id) : rest.join(':'), focus: id, body: paper ? paperHtml(paper) : '<p class="empty">登记里没有这篇论文的实测数据</p>' };
    }
    if (kind === 'board') {
      // 和场景（world/index.js、district.js）同一套编号：前 8 个里有标题的，在用的排前面、过期的其次、停更的最后，从 1 数起
      const rank = (x) => (x.state === 'retired' ? 2 : x.stale === true || x.state === 'stale' ? 1 : 0);
      const boards = p.artifacts.slice(0, 8).filter((x) => str(x.title)).sort((x, y) => rank(x) - rank(y));
      const n = Number(rest[0]);
      const a = Number.isInteger(n) && n >= 1 ? boards[n - 1] : p.artifacts.find((x) => str(x.id) === rest.join(':'));
      return { kind: `广告牌 · ${p.short}`, title: a ? str(a.title || '页面') : '广告牌', focus: id, body: a ? kv([['标题', t(a.title || '—')], ['状态', a.state === 'retired' ? '已停更，以本地页为准' : t(a.state || '—')], a.updated ? ['更新', esc(shortDate(a.updated))] : null, a.local || a.path ? ['本地', `<code>${t(a.local || a.path)}</code>`] : null, a.publisher ? ['发布者', t(a.publisher)] : null]) + '<p class="muted small">小镇和中台都不发布、也不修改网上的 Claude 页面（artifact），这里只给本地路径。</p>' : '<p class="empty">登记里没有这块广告牌</p>' };
    }
    if (kind === 'stones') {
      return { kind: `碑林 · ${p.short}`, title: '负结果和关闭的支线', focus: id, body: p.negatives.length ? `<ul class="negatives">${p.negatives.map(negativeItem).join('')}</ul><p class="muted small">负结果照实写，不藏；碑的颜色照证据四色，没登记级别的画成灰色虚线。</p>` : '<p class="empty">还没有登记负结果</p>' };
    }
    if (kind === 'lot') {
      const l = p.lines.find((x) => x.id === rest.join(':'));
      return l ? lineView(p, l) : { kind: `空地 · ${p.short}`, title: rest.join(':'), focus: id, body: '<p class="empty">一块空地：计划了，还没开工</p>' };
    }
    if (kind === 'hubstation') {
      return { kind: `中台分站 · ${p.short}`, title: '中台分站', focus: id, body: `${kv([['中台接管', `${esc(p.takeover.hub_lines)} / ${esc(p.takeover.lines)} 条主线`]])}<h4>各条线的接管等级</h4><ul class="rows compact">${p.lines.map((l) => `<li class="row" data-building="p:${esc(p.key)}:line:${esc(l.id)}" tabindex="0"><div class="row-main"><span class="row-name">${t(l.name)}</span></div><div class="row-sub">${levelHtml(l)} · ${esc(driverOf(l.driver).figure)}</div></li>`).join('')}</ul><p class="muted small">每多一份权限，都写成 hub/patches/ 下的补丁，由你应用。</p>` };
    }
    return projectView(state, p);
  }
  if (id === 'plants') return plantsView(pf);
  if (id.startsWith('plant:')) {
    const [, alias, sub, idx] = id.split(':');
    if (sub === 'gpu') return gpuView(pf, `${alias}:${idx}`);
    return plantView(state, pf, alias);
  }
  if (id.startsWith('lighthouse:')) {
    const alias = id.slice(11);
    const h = hostOf(pf, alias);
    const wd = obj(h && h.watchdog);
    return { kind: '灯塔 · 看门狗', title: `${alias} 的看门狗`, focus: id, body: h ? kv([['装了没有', wd.installed ? '装了' : wd.installed === false ? '<span class="warn-text">没装</span>' : '—'], ['没配的项目', arr(wd.missing).length ? `<span class="warn-text">${arr(wd.missing).map((k) => esc(ownerName(pf, k))).join('、')}</span>（那个方向留一道暗缝）` : '没有']]) : '<p class="empty">登记里没有这台机器</p>' };
  }
  if (id.startsWith('link:')) return linkView(pf, id.slice(5));
  if (id.startsWith('arch:')) {
    const d = pf.deadlines.find((x) => x.id === id.slice(5));
    return d ? deadlineView(pf, d) : avenueView(pf);
  }
  if (id === 'avenue') return avenueView(pf);
  if (id === 'decision-wall') return decisionWallView(state, pf);
  if (id === 'inventory') return inventoryView(pf);
  if (id === 'arena' || id === 'arena:kiosk' || id === 'school') {
    const p = arr(pf.projects).find((x) => x.kind === 'mixed' || x.kind === 'competition' || arr(x.competitions).length);
    return p ? competitionView(p, id) : null;
  }
  return null;
}

/** 悬停提示：认得的返回 {title, sub}。 */
export function portfolioHover(state, pf, info, { rooms = null } = {}) {
  if (!info) return null;
  const id = str(info.id);
  const type = info.type;
  if (type === 'building' && id.startsWith('chat:')) {
    const r = arr(rooms).find((x) => x.key === id.slice(5));
    return { title: `对话亭 · ${r ? r.name : id.slice(5)}`, sub: '点一下打开对话' };
  }
  if (!pf.enabled) return null;
  if (type === 'deadline' || id.startsWith('arch:')) {
    const d = pf.deadlines.find((x) => x.id === (type === 'deadline' ? id : id.slice(5)));
    return d ? { title: d.label, sub: `${daysText(d.days_left)} · ${deadlineDates(d)} · ${certaintyOf(d.certainty).label}` } : null;
  }
  if (type === 'decision') {
    const d = findDecision(pf, id);
    return { title: `待拍板 · ${d ? d.id : id}`, sub: d ? `${redact(d.title || '')}${d.answer_in ? ` · 在${redact(d.answer_in)}回答` : ''}` : '登记里找不到' };
  }
  if (type === 'gpu' || id.startsWith('plant:')) {
    const [alias, idx] = type === 'gpu' ? id.split(':') : [id.split(':')[1], id.split(':')[3]];
    const h = hostOf(pf, alias);
    if (!h) return null;
    if (idx == null) return { title: str(h.label || alias), sub: h.managed === false && h.polled !== true ? str(h.status || '未纳入管理') : h.polled === true ? `${h.gpus.length} 张卡` : `${h.gpus.length} 张卡 · 还没有实时数据` };
    const g = h.gpus.find((x) => String(x.index) === idx);
    const live = h.polled === true || (g && g.live === true);
    return g ? { title: `${alias} · ${idx} 号卡`, sub: `名义 ${ownerName(pf, g.assigned)} · 实际 ${live ? ownerName(pf, g.actual ?? null) : '没有实时数据'}${g.contended ? ' · 争用' : ''}` } : null;
  }
  if (id.startsWith('plate:') || id.startsWith('p:') || type === 'station') {
    const key = id.startsWith('plate:') ? id.slice(6) : id.split(':')[1];
    const p = projectByKey(pf, key);
    if (!p) return null;
    const m = id.match(/^p:[^:]+:line:(.+?)(?::(\d)|:num)?$/);
    if (m) {
      const l = p.lines.find((x) => x.id === m[1]);
      if (l && m[2]) return { title: `${p.short} · ${l.name}`, sub: `${COLUMNS[m[2] - 1].name}：${STATION_STATES[l.stations[m[2] - 1] || 'none'].label}` };
      if (l) return { title: `${p.short} · ${l.name}`, sub: `${lineStateOf(l.state).label}${l.headline ? ` · ${redact(l.headline).slice(0, 60)}` : ''}` };
    }
    return { title: p.name, sub: `${healthOf(p.health).label}${p.headline ? ` · ${redact(p.headline)}` : ''}` };
  }
  const names = { avenue: '截止大道', 'decision-wall': '决策墙', inventory: '自动化清单', arena: '竞技场', 'arena:kiosk': '提交亭', school: '操作员学校' };
  if (names[id]) return { title: names[id], sub: id === 'decision-wall' ? `${allDecisions(pf).length} 件登记的待拍板` : id === 'inventory' ? `${pf.automations.length} 项自动化` : '' };
  if (id.startsWith('link:')) {
    const lid = id.slice(5);
    const pm = /^power-(.+)-([a-z][a-z0-9_]*)$/.exec(lid);
    if (pm && !pf.links.some((x) => str(x.id) === lid)) {
      const h = hostOf(pf, pm[1]);
      const n = h ? h.gpus.filter((g) => str(g.assigned) === pm[2]).length : 0;
      return { title: `电线 · ${pm[1]} → ${ownerName(pf, pm[2])}`, sub: `名义 ${n} 张卡${h && h.polled === true ? '' : ' · 还没接入实时轮询'}` };
    }
    const l = pf.links.find((x) => str(x.id) === lid) || (lid.includes(':') ? pf.links.find((x) => str(x.id) === lid.slice(0, lid.lastIndexOf(':'))) : null);
    return l ? { title: str(l.label || id), sub: LINK_KINDS[l.kind] || '' } : null;
  }
  if (id === 'oldtown') return { title: '老城 · 中台', sub: '点一下飞进老城' };
  if (id.startsWith('lighthouse:')) return { title: `${id.slice(11)} 的看门狗`, sub: '' };
  return null;
}

/** 自动化清单抽屉的内容：登记的自动化 + 中台自己的定时任务和批准监视，按下次运行时间排。 */
const WHERE_NAMES = {
  'clock-tower': '老城钟楼', 'registry-lean': 'Lean 登记处', 'registry-protocol': '协议登记处', router: '分拣中心', 'remote-island': 'GPU 岛',
};
const STATUS_NAMES = { active: '在用', paused: '停了', disabled: '停用', retired: '退役', unknown: '不清楚', planned: '计划中', stopped: '已停' };
const INACTIVE = ['planned', 'stopped', 'paused', 'disabled', 'retired'];  // 不会自己跑：不给下次运行、不判活没活着
// 中台任务的状态（上次运行）：跳过、失败照实写
const LAST_TEXT = { done: '完成', failed: '失败', skipped: '跳过', rejected: '你拒绝了', running: '在跑', queued: '排队中', pending_approval: '等你批准', unknown: '结果不确定' };

function whereText(a, pf) {
  if (a.where_text) return str(a.where_text);
  const w = str(a.where);
  if (WHERE_NAMES[w]) return WHERE_NAMES[w];
  if (w.startsWith('plant:')) return `${w.slice(6)} 电厂`;
  return projectByKey(pf, w)?.short || w;
}

/** where 能当成场景里的建筑编号时，点一下就飞过去。 */
function whereBuilding(a, pf) {
  const w = str(a.where);
  if (!w) return null;
  if (WHERE_NAMES[w] || w.startsWith('plant:') || w.startsWith('p:') || w.startsWith('plate:') || w === 'decision-wall' || w === 'arena' || w === 'school') return w;
  if (projectByKey(pf, w)) return `plate:${w}`;
  return null;
}

export function inventoryHtml(state, pf) {
  const s = obj(state);
  const items = [];
  const seen = new Set();
  // 中台自己的定时任务：中台状态里的时间是实时算的，比登记（快照）新，按 §3.1 用实时的覆盖登记
  const liveSchedules = new Map(arr(s.schedules).map((x) => [str(x.name), x]));
  for (const a of pf.automations) {
    const p = projectByKey(pf, str(a.project));
    const inactive = INACTIVE.includes(str(a.status));
    const live = a.owner === 'hub' && !inactive ? liveSchedules.get(str(a.name)) : null;
    items.push({
      name: str(a.name || a.id), where: whereText(a, pf), building: whereBuilding(a, pf), owner: str(a.owner || ''),
      when: str(a.schedule || a.cron || ''), cron: a.schedule && a.cron && !live ? str(a.cron) : '',
      // 下次：中台定时的实时时刻（按中台的规则文件算）；上次：服务器从中台任务表取的最近一次任务（不是计划时刻）
      next: inactive ? null : live ? parseLocalIso(live.next_run) : parseLocalIso(a.next_run), last: parseLocalIso(a.last_run),
      lastStatus: str(a.last_status || ''), inactive,
      live: !!live, writes: arr(a.writes).map(str), hosts: arr(a.hosts).map(str),
      alive: a.alive === true ? true : a.alive === false ? false : null, enabled: a.enabled !== false, status: str(a.status || ''),
      stop: a.stop ? str(a.stop) : '', color: p ? p.color : '', project: p ? p.short : str(a.project) === 'auto_agent' ? 'Auto-Agent' : '',
    });
    seen.add(str(a.name));
  }
  // 登记里已经列了中台自己的定时任务和批准监视时，不再从中台状态里重复列一遍
  const hubListed = pf.automations.some((a) => a.owner === 'hub');
  if (!hubListed) {
    for (const x of arr(s.schedules)) {
      if (seen.has(str(x.name))) continue;
      items.push({
        name: str(x.name), where: '老城钟楼', building: 'clock-tower', owner: 'hub', when: x.weekday ? `每${WEEKDAYS[Number(x.weekday) % 7] || `周${x.weekday}`} ${str(x.at)}（本机）` : `每天 ${str(x.at)}（本机）`, cron: '',
        next: parseLocalIso(x.next_run), last: null, lastStatus: '', inactive: false, writes: [], hosts: [],
        alive: obj(s.hub).alive === true ? true : obj(s.hub).alive === false ? false : null, enabled: true, status: '', stop: '', color: '', project: 'Auto-Agent',
      });
    }
    for (const w of arr(s.watches)) {
      const name = `批准监视 · ${str(w.file)}`;
      if (seen.has(name)) continue;
      items.push({ name, where: w.source === 'lean' ? 'Lean 登记处' : '协议登记处', building: w.source === 'lean' ? 'registry-lean' : 'registry-protocol', owner: 'hub', when: '文件一变就触发', cron: '', next: null, last: null, lastStatus: '', inactive: false, writes: [], hosts: [], alive: obj(s.hub).alive === true ? true : null, enabled: true, status: '', stop: '', color: '', project: 'Auto-Agent' });
    }
  }
  items.sort((a, b) => (a.next ?? Infinity) - (b.next ?? Infinity) || a.name.localeCompare(b.name));
  if (!items.length) return '<p class="empty">还没有登记的自动化</p>';
  const now = Date.now();
  const hubAlive = obj(s.hub).alive;
  return `<ul class="inv-list">${items.map((x) => {
    // 中台自己的定时任务：中台活着就算活着（计划中、已停的不算：它们根本不会自己跑）
    const aliveVal = x.inactive ? null : x.alive != null ? x.alive : x.owner === 'hub' && hubAlive != null ? hubAlive === true : null;
    const alive = x.inactive ? ['unknown', x.status === 'planned' ? '还没装' : '不会自己跑'] : aliveVal === true ? ['ok', '活着'] : aliveVal === false ? ['bad', '没动静'] : ['unknown', '不知道活没活着'];
    const off = !x.enabled || x.inactive;
    const nextText = x.inactive ? `<span class="muted">${x.status === 'planned' ? '计划中，还没装，不会自己跑' : '已停，不会自己跑'}</span>`
      : x.next == null ? '<span class="muted">没有固定时间</span>'
        : x.next > now ? `下次 ${esc(fmtWhen(x.next))} · 还有 <span data-countdown="${x.next}">${esc(fmtCountdown((x.next - now) / 1000))}</span>`
          : `<span title="这是快照里记的时间，快照旧了；实际可能已经跑过">预定 ${esc(fmtWhen(x.next))}（已过，待快照刷新）</span>`;
    const lastText = x.lastStatus === 'never' ? '<span class="inv-last" data-status="never">还没跑过</span>'
      : x.last ? `<span class="inv-last" data-status="${esc(x.lastStatus)}">上次 ${esc(fmtWhen(x.last))}${LAST_TEXT[x.lastStatus] ? `（${esc(LAST_TEXT[x.lastStatus])}）` : ''}</span>` : '上次 —';
    return `<li class="inv-item" data-alive="${alive[0]}"${x.color ? ` style="--pc:${safeColor(x.color)}"` : ''}>
      <div class="inv-top"><span class="inv-dot" title="${esc(alive[1])}"></span><b>${t(x.name)}</b><span class="inv-owner" title="谁管">${esc(OWNER_LABELS[x.owner] || x.owner || '—')}</span>${off ? `<span class="inv-off" data-status="${esc(x.status)}">${esc(STATUS_NAMES[x.status] || '停用')}</span>` : ''}<span class="inv-next"${x.live ? ' title="时间取自中台的实时状态"' : ''}>${nextText}</span></div>
      <div class="inv-sub">${[x.project ? `<span class="inv-proj">${t(x.project)}</span>` : '', x.where ? (x.building ? `在 <button type="button" class="link-btn" data-building="${esc(x.building)}">${t(x.where)}</button>` : `在 ${t(x.where)}`) : '', x.when ? `<span${x.cron ? ` title="cron：${t(x.cron)}"` : ''}>${t(x.when)}</span>` : '', lastText, esc(alive[1])].filter(Boolean).join(' · ')}</div>
      ${x.writes.length || x.hosts.length ? `<div class="inv-sub">${x.writes.length ? `写：${x.writes.map(t).join('、')}` : ''}${x.writes.length && x.hosts.length ? ' · ' : ''}${x.hosts.length ? `碰：${x.hosts.map(t).join('、')}` : ''}</div>` : ''}
      ${x.stop ? `<div class="inv-sub muted">怎么停：${t(x.stop)}</div>` : ''}
    </li>`;
  }).join('')}</ul>`;
}
