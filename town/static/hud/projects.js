/**
 * hud/projects.js —— 四个项目街区的 HUD 片段（只拼 HTML，不碰场景）：
 * 左侧项目页签 + 4×9 流水线矩阵、顶部截止条和北京时间小钟、右上中台卡片里的资源条。
 * 文字一律先 redact()（隐私）再转义；颜色只认 #rrggbb。
 */

import { esc, icon, arr, obj, str, toNumber, fmtAgo, fmtUsd, fmtWhen, parseLocalIso, safeColor, redact, shortDate, pad2, beijingWall, beijingAheadHours, WEEKDAYS } from './util.js';
import {
  healthOf, COLUMNS, STATION_STATES, pipelineMatrix, waitingText, daysText, upcomingDeadlines, deadlineDates, certaintyOf,
  blockerOf, stationName, TRACK_LABELS, DEADLINE_KINDS, tzLabel,
} from './portfolio.js';

/** 截止条上的“大”截止：投稿、比赛、冻结（建议日期除外）；其余（内部节点、决策门、建议日期）画成一行的小芯片。 */
export const isMajorDeadline = (d) => ['submit', 'submit_option', 'competition', 'freeze'].includes(d.kind) && d.certainty !== 'proposed';

const t = (x) => esc(redact(x));

export function beamHtml(health, extraCls = '') {
  const h = healthOf(health);
  return `<span class="beam ${extraCls}" data-tone="${h.tone}" title="光柱：${esc(h.beam)} · ${esc(h.label)}">${icon(h.icon)}</span>`;
}

// ---------- 左侧：项目页签 ----------

function deadlineChipInline(nd) {
  if (!nd) return '';
  const c = certaintyOf(nd.certainty);
  return `<span class="pf-dl${c.dashed ? ' is-dashed' : ''}" title="最近的截止：${t(nd.label || nd.id)} · ${esc(daysText(nd.days_left))} · ${esc(c.label)}${c.q ? `，${esc(c.qText)}` : ''}">${icon('flag')}<span>${t(nd.label || nd.id)}</span><b>${esc(daysText(nd.days_left))}${c.q ? '?' : ''}</b></span>`;
}

function projectRow(p, { filter, view, control }) {
  const live = obj(obj(control).projects)[p.key] ? obj(obj(control).projects)[p.key] : null; // 指挥室算的：实测的，比登记和摘要新
  const h = healthOf(p.health);
  const color = safeColor(p.color);
  // 全自动的线：下一步谁接，指挥室算的（登记里“等什么”写的是人在推的那些线，可能早就过时了）
  const wait = live && arr(live.belt).length ? (live.next ? `${str(live.who || '')}：${str(live.next)}` : str(live.who || '')) : waitingText(p);
  const dimmed = filter && filter !== p.key;
  const extraIcons = p.health_icons.filter((x) => x !== p.health).map((x) => `<span class="pf-mini" title="还有：${esc(healthOf(x).label)}">${icon(healthOf(x).icon)}</span>`).join('');
  const staleDays = p.stale_hours != null && p.stale_hours >= 48 ? Math.floor(p.stale_hours / 24) : null;
  const healthText = staleDays != null && p.health === 'stale' ? `停摆 ${staleDays} 天` : h.label;
  const flags = p.decisions.pending;
  const maybe = toNumber(p.decisions.maybe_done) || 0;  // 写法像已经定了的：不算进旗数，单独提示
  return `<li class="pf-row${dimmed ? ' is-dim' : ''}${view === p.key ? ' is-on' : ''}" data-project="${esc(p.key)}" data-health="${esc(p.health)}" style="--pc:${color}" tabindex="0" aria-label="${t(p.name)}：${esc(healthText)}">
    <div class="pf-top">
      ${beamHtml(p.health)}
      <span class="pf-name">${t(p.short)}</span>
      <span class="pf-health" data-tone="${h.tone}" title="${p.last_activity_ms ? `最近一次动静：${esc(fmtAgo(p.last_activity_ms))}` : ''}">${esc(healthText)}</span>${extraIcons}
      ${flags ? `<span class="pf-flags" title="${esc(flags)} 件事等你定${maybe ? `；另有 ${esc(maybe)} 件写法像已经定了，可能已经不用你定` : ''}">${icon('flag')}<b>${esc(flags)}</b>${maybe ? `<small>+${esc(maybe)}?</small>` : ''}</span>` : maybe ? `<span class="pf-flags is-maybe" title="${esc(maybe)} 件写法像已经定了，可能已经不用你定">${icon('flag')}<small>${esc(maybe)}?</small></span>` : ''}
      <button type="button" class="pf-chat" data-control-open="${esc(p.key)}" title="在指挥室里看 ${t(p.short)} 做到哪一步、有没有断">${icon('target')}<span>进度</span></button>
      <button type="button" class="pf-chat" data-chat="${esc(p.key)}" title="在 ${t(p.short)} 的对话亭里和 Claude 对话">${icon('chat')}<span>对话</span></button>
    </div>
    ${live && live.headline ? `<div class="pf-head" title="${t(`${live.headline}${live.who ? `\n谁在做：${live.who}` : ''}${live.next ? `\n下一步：${live.next}` : ''}`)}"><i class="cr-lamp" data-tone="${esc(str(live.tone))}"></i> ${t(live.headline)}</div>`
    : p.headline ? `<div class="pf-head" title="${t(p.headline)}">${arr(p.summary_outdated).length ? '<span class="num-tag is-warn" title="写这份现状摘要之后，项目的 STATUS 又有新记录；最新进展看 STATUS">摘要过期</span> ' : ''}${t(p.headline)}</div>` : ''}
    <div class="pf-sub">${wait ? `<span class="pf-wait" title="${t(wait)}">${icon('hourglass')}<span>${t(wait)}</span></span>` : '<span class="pf-wait"></span>'}${deadlineChipInline(p.next_deadline)}</div>
  </li>`;
}

export function projectsCounts(pf) {
  if (!pf.enabled) return '';
  const decide = pf.totals.decisions_pending ?? pf.projects.reduce((s, p) => s + (p.decisions.pending || 0), 0);
  const stale = pf.totals.stale_projects ?? pf.projects.filter((p) => p.health === 'stale').length;
  return `<span class="pc">项目 <b>${pf.projects.length}</b></span><span class="pc pc-wait" data-hot="${decide ? 1 : 0}">等你定 <b>${esc(decide)}</b></span>${stale ? `<span class="pc">停摆 <b>${esc(stale)}</b></span>` : ''}`;
}

/** 指挥室的状态 → 矩阵格子的状态。 */
const BELT_STATE = { done: 'done', external: 'external', skip: 'none', active: 'active', queue: 'active', unsure: 'blocked', wait: 'blocked', todo: 'blocked', blocked: 'failed', later: 'planned', paused: 'paused' };

export function matrixHtml(pf, { filter, control } = {}) {
  const rows = pipelineMatrix(pf);
  if (!rows.length) return '';
  // 全自动的线是实测的，单独一行，点开是指挥室；下面几行是登记的
  const liveRows = rows.filter((r) => arr(obj(obj(obj(control).projects)[r.key]).belt).length).map((r) => {
    const belt = arr(obj(obj(control).projects)[r.key].belt);
    const cells = COLUMNS.map((c, i) => {
      const state = BELT_STATE[belt[i]] || 'none';
      return `<button type="button" class="mx-cell st8" data-state="${esc(state)}" data-control-open="${esc(r.key)}" title="${t(`${r.short} · 全自动这条线 · ${c.name}：${STATION_STATES[state].label}（实测，点开指挥室）`)}" aria-label="${t(`${r.short} 全自动 ${c.name} ${STATION_STATES[state].label}`)}"></button>`;
    }).join('');
    return `<div class="mx-row is-live${filter && filter !== r.key ? ' is-dim' : ''}" data-project="${esc(r.key)}" style="--pc:${safeColor(r.color)}"><span class="mx-name" title="${t(`${r.short}：全自动这条线，实测的`)}">${t(r.short)}${icon('bolt')}</span>${cells}</div>`;
  }).join('');
  const head = COLUMNS.map((c) => `<span class="mx-col${c.gate ? ' has-gate' : ''}" title="第 ${c.n} 列 · ${esc(c.name)}${c.gate ? ` · ${esc(c.gate)}` : ''}">${esc(c.name)}</span>`).join('');
  const body = rows.map((r) => {
    const cells = r.cells.map((cell) => {
      const st = STATION_STATES[cell.state];
      const col = COLUMNS[cell.col - 1];
      const tip = cell.lines.length
        ? `${r.short} · ${col.name}：${st.label}\n${cell.lines.map((l) => `${l.name}（${stationName(l.track, cell.col)}）：${STATION_STATES[l.state].label}${l.unsure ? '（待核实）' : ''}${l.dormant ? '（休眠，不计入这一格的颜色）' : ''}`).join('\n')}`
        : `${r.short} · ${col.name}：没有工位`;
      return `<button type="button" class="mx-cell st8" data-state="${esc(cell.state)}" data-mx="${esc(r.key)}:${cell.col}" title="${t(tip)}" aria-label="${t(`${r.short} ${col.name} ${st.label}`)}"></button>`;
    }).join('');
    return `<div class="mx-row${filter && filter !== r.key ? ' is-dim' : ''}" data-project="${esc(r.key)}" style="--pc:${safeColor(r.color)}"><span class="mx-name" title="${t(r.short)}">${t(r.short)}</span>${cells}</div>`;
  }).join('');
  const legend = ['active', 'blocked', 'paused', 'done', 'external', 'planned']
    .map((s) => `<span><i class="st8" data-state="${s}"></i>${esc(STATION_STATES[s].label)}</span>`).join('');
  const allStates = Object.entries(STATION_STATES).map(([, v]) => `${v.label}：${v.desc}`).join('\n');
  return `<section class="pf-matrix-wrap" aria-label="流水线矩阵">
    <h3 class="sec-title" title="${esc(`十种工位状态\n${allStates}`)}">流水线矩阵<span class="sec-hint">每格是这一列最“热”的工位 · 悬停看图例</span></h3>
    <div class="pf-matrix"><div class="mx-row mx-head"><span class="mx-corner"></span>${head}</div>${liveRows}${body}</div>
    <div class="mx-legend">${legend}</div>
  </section>`;
}

/** 左侧“项目”面板的内容。 */
export function projectsBodyHtml(pf, { filter = null, view = null, rooms = null, control = null } = {}) {
  const parts = [];
  if (!pf.ok || pf.error) parts.push(`<div class="pf-alert" data-level="red">${icon('warn')}<span>项目数据读不全：${t(pf.error || '未知原因')}</span></div>`);
  if (pf.stale) parts.push(`<div class="pf-alert" data-level="amber">${icon('hourglass')}<span>现状快照过期了，下面是${pf.snapshot_at ? ` ${esc(fmtWhen(parseLocalIso(pf.snapshot_at)))} 的` : '上一次的'}数据</span></div>`);
  for (const a of pf.alerts.slice(0, 3)) parts.push(`<div class="pf-alert" data-level="${a.level === 'red' ? 'red' : 'amber'}">${icon('warn')}<span>${t(a.text)}</span></div>`);
  if (pf.alerts.length > 3) parts.push(`<div class="more">还有 ${pf.alerts.length - 3} 条告警</div>`);
  parts.push(matrixHtml(pf, { filter, control })); // 矩阵放最上面：不用滚动就能看到哪一列在亮
  if (!pf.projects.length) parts.push('<p class="empty">登记里还没有项目</p>');
  else parts.push(`<ul class="pf-rows">${pf.projects.map((p) => projectRow(p, { filter, view, control })).join('')}</ul>`);
  const asOf = [pf.registry_as_of ? `登记截至 ${fmtWhen(parseLocalIso(pf.registry_as_of))}` : '', pf.snapshot_at ? `快照 ${fmtWhen(parseLocalIso(pf.snapshot_at))}` : ''].filter(Boolean).join(' · ');
  if (asOf) parts.push(`<footer class="sec-foot">${esc(asOf)}</footer>`);
  return parts.join('');
}

// ---------- 顶部：截止条和北京时间 ----------

/** 北京时间小钟。live 为假时（时间面板选了自选时刻或加速），跟着小镇的时间走，并标出来。 */
export function beijingClockHtml(now = new Date(), { live = true } = {}) {
  const w = beijingWall(now);
  const ahead = beijingAheadHours(now);
  const aheadText = ahead === 0 ? '和本机同一时区' : `比本机${ahead > 0 ? '快' : '慢'} ${Math.abs(ahead)} 小时`;
  return {
    wall: `${pad2(w.hour)}:${pad2(w.minute)}`,
    html: `${icon('clock')}<span class="bj-label">北京</span><b>${pad2(w.hour)}:${pad2(w.minute)}</b><span class="bj-day">${esc(WEEKDAYS[w.weekday])}</span>${live ? '' : '<span class="bj-tag" title="跟着时间面板里的自选时刻走">自选</span>'}`,
    title: `北京时间 ${w.month}月${w.day}日 ${pad2(w.hour)}:${pad2(w.minute)}（${aheadText}）。比赛提交窗口和服务器都按北京时间。${live ? '' : '\n现在显示的是时间面板里的自选时刻，不是此刻。'}`,
  };
}

export function deadlineStripHtml(pf) {
  const list = upcomingDeadlines(pf);
  if (!list.length) return '<span class="dl-empty">登记里没有截止日期</span>';
  const proj = new Map(pf.projects.map((p) => [p.key, p]));
  const jams = pf.congestion.filter((c) => c.from && c.to);
  const out = [];
  const shown = new Set();
  for (const d of list) {
    const day = d.at_local ? d.at_local.slice(0, 10) : null;
    for (const j of jams) {
      const key = `${j.from}|${j.to}`;
      if (!shown.has(key) && day && day >= str(j.from) && day <= str(j.to)) {
        shown.add(key);
        out.push(`<span class="dl-jam" title="任意 14 天里有 ${esc(j.count)} 个截止">${icon('warn')}截止拥堵段 ${esc(shortDate(j.from))}–${esc(shortDate(j.to))} · ${esc(j.count)} 个</span>`);
      }
    }
    const p = proj.get(d.project);
    const c = certaintyOf(d.certainty);
    const color = safeColor(p ? p.color : '', '#9aa0aa');
    const major = isMajorDeadline(d);
    const tip = [
      `${p ? p.short : d.project || '跨项目'} · ${d.label}`,
      `${deadlineDates(d)}${d.tz ? `（${tzLabel(d.tz)}）` : ''}${d.kind && DEADLINE_KINDS[d.kind] ? ` · ${DEADLINE_KINDS[d.kind]}` : ''}`,
      `${c.label}${c.q && c.qText !== c.label ? `，${c.qText}` : ''}`,
      d.days_left == null ? '' : d.days_left === 0 ? '就是今天' : `还剩 ${d.days_left} 天`,
      d.source ? `来源：${d.source}` : '',
    ].filter(Boolean).join('\n');
    const days = `${esc(daysText(d.days_left))}${c.q ? '<span class="dl-q">?</span>' : ''}`;
    out.push(major
      ? `<button type="button" class="dl-chip${c.dashed ? ' is-dashed' : ''}${d.days_left != null && d.days_left <= 7 ? ' is-soon' : ''}" data-deadline="${esc(d.id)}" style="--pc:${color}" title="${t(tip)}">
      <i class="dl-dot" aria-hidden="true"></i><span class="dl-label">${t(d.label)}</span><b class="dl-days">${days}</b><span class="dl-date">${esc(deadlineDates(d))}${d.certainty === 'conflict' ? ' 两说' : ''}</span>
    </button>`
      : `<button type="button" class="dl-chip is-minor${c.dashed ? ' is-dashed' : ''}${d.days_left != null && d.days_left <= 7 ? ' is-soon' : ''}" data-deadline="${esc(d.id)}" style="--pc:${color}" title="${t(tip)}">
      <i class="dl-dot" aria-hidden="true"></i><span class="dl-label">${t(d.label)}</span><b class="dl-days">${days}</b>
    </button>`);
  }
  return out.join('');
}

// ---------- 右上：资源条 ----------

export function resourceStripHtml(pf, state) {
  const tot = pf.totals;
  const gpuUsed = tot.gpus_in_use;
  const gpuAll = tot.gpus_total ?? pf.hosts.reduce((s, h) => s + h.gpus.length, 0);
  const decide = tot.decisions_pending ?? pf.projects.reduce((s, p) => s + (p.decisions.pending || 0), 0);
  const stale = tot.stale_projects ?? pf.projects.filter((p) => p.health === 'stale').length;
  const week = toNumber(obj(obj(state).costs).week?.usd);
  // 只数纳入管理、登记了显卡的机器（未纳入管理的机器不算“还没接入”）
  const managed = pf.hosts.filter((h) => h.managed !== false && h.gpus.length);
  const unpolled = managed.filter((h) => h.polled !== true).map((h) => str(h.alias)).filter(Boolean);
  const gpuTip = gpuUsed == null
    ? `在用数还不知道：${unpolled.length ? `${unpolled.join('、')} 还没有实时数据（只显示登记的名义分卡）` : '还没有实时数据'}`
    : `${gpuUsed} 张卡在用，共 ${gpuAll} 张${unpolled.length ? `；${unpolled.join('、')} 还没有实时数据，没算进“在用”` : ''}`;
  const cell = (key, val, label, tip, hot = false) => `<button type="button" class="res${hot ? ' is-hot' : ''}" data-res="${key}" title="${t(tip)}"><b>${esc(val)}</b><span>${esc(label)}</span></button>`;
  return [
    cell('gpu', `${gpuUsed == null ? '—' : gpuUsed}/${gpuAll || '—'}`, 'GPU 在用', gpuTip),
    cell('decide', decide ?? '—', '等你定', '所有项目里等你拍板的事（中台卡片另算，在“你的办公室”）', !!decide),
    cell('stale', stale ?? '—', '停摆项目', '超过 48 小时没有动静的项目', !!stale),
    cell('cost', week == null ? '—' : fmtUsd(week), '本周花费', '中台最近 7 天的模型花费（对话亭的花费在对话面板里看）'),
  ].join('');
}

// ---------- 小东西：给检查器用 ----------

export function stationStrip(stations, track) {
  return `<span class="sstrip" role="img" aria-label="九列工位">${stations.map((s, i) => `<i class="st8" data-state="${esc(s)}" title="${esc(COLUMNS[i].name)}（${esc(stationName(track, i + 1))}）：${esc(STATION_STATES[s].label)}"></i>`).join('')}</span>`;
}

export function blockerList(blockers, { now = Date.now() } = {}) {
  if (!blockers.length) return '';
  return `<ul class="blockers">${blockers.map((b) => {
    const k = blockerOf(b.kind);
    const eta = parseLocalIso(b.eta);
    // 文字里已经以编号开头（“A13：……”）就不再重复写编号
    const refShown = b.ref && !str(b.text).startsWith(str(b.ref));
    const late = eta != null && eta < now;
    return `<li>${icon(k.icon)}<span><b>${esc(k.label)}</b>${b.text ? `：${t(b.text)}` : ''}${refShown ? `（${t(b.ref)}）` : ''}${eta ? `<span class="${late ? 'warn-text' : 'muted'}"> · 预计 ${esc(fmtWhen(eta))}${late ? '（已过预计时间，结果到没到待核实）' : ''}</span>` : ''}</span></li>`;
  }).join('')}</ul>`;
}

export const trackLabel = (track) => TRACK_LABELS[track] || track || '';
