/**
 * hud/index.js —— 项目街区 HUD 和对话亭的总入口，app.js 只调用这里导出的 createProjectHud()。
 *
 * app.js 传进来：sceneCall / sceneHas（调场景，出错不抛）、openInspector / closeInspector、
 * showFeed（顶部动态）、toast、debug、getState（当前快照）。
 * 这里负责：项目页签和流水线矩阵、截止条和北京时间、资源条、小地图、图层和过滤、快捷键、闲置巡游、
 * 自动化清单抽屉、待办抽屉（hud/todo.js）、一次性特效（比对 portfolio 前后两份快照）、对话亭、
 * 灵动岛和轨道岛（hud/tracks.js）。
 *
 * 浮岛的开合在 hud/island.js（app.js 建好传进来）。几块“大面板”一次只开一块：自动化清单、待办、指挥室、对话亭、
 * 轨道大盘、引擎的单子（今日摘要、授权书）——开一块就收起别的（closeOthers）；里面的终端照跑，再开还在。
 */

import { icon, esc, arr, obj, redact } from './util.js';
import { normalizePortfolio, diffPortfolio, VIEW_KEYS, VIEW_LABELS, PROJECT_ORDER, upcomingDeadlines, daysText, certaintyOf } from './portfolio.js';
import { projectsBodyHtml, projectsCounts, deadlineStripHtml, beijingClockHtml, resourceStripHtml, isMajorDeadline } from './projects.js';
import { portfolioView, portfolioHover, inventoryHtml } from './inspect.js';
import { createViews } from './views.js';
import { createChat } from './chat.js';
import { createTodo } from './todo.js';
import { createControl } from './control.js';
import { createTracks } from './tracks.js';
import { createIslands } from './island.js';

/** 对话亭的默认房间名（服务器的 /api/chat/config 没读到之前用；以服务器为准）。 */
const ROOM_NAMES = [
  { key: 'hq', name: '总体管理' },
  { key: 'auto_agent', name: 'Auto-Agent 小镇' },
];

export function createProjectHud(ctx) {
  const { params, sceneCall, sceneHas, openInspector, showFeed, toast, debug, getState } = ctx;
  // 小镇的“现在”：时间面板选了自选时刻或加速时，北京时间小钟跟着走（app.js 不给就用本机时钟）
  const getNow = typeof ctx.getNow === 'function' ? ctx.getNow : () => ({ date: new Date(), live: true });
  const $ = (id) => document.getElementById(id);

  const islands = ctx.islands || createIslands({ params });
  const closePops = typeof ctx.closePops === 'function' ? ctx.closePops : () => false;

  let pf = normalizePortfolio(null);
  let prevPf = null; // 上一份真实数据的 portfolio（比对用）
  let invOpen = false;
  let gotData = false;
  let sceneOk = false;

  // 对话亭在回答时，场景里对应的亭子亮灯（scene 的一次性特效 'chat'）；一轮答完，待办马上刷新状态
  let todo = null;
  let control = null;
  let tracks = null;
  /** 大面板一次只开一块：开 except 这一块时，把别的都收起来（弹出的小面板也收）。 */
  function closeOthers(except) {
    closePops();
    if (except !== 'inventory') closeInventory();
    if (except !== 'todo' && todo) todo.close();
    if (except !== 'chat' && chat) chat.close();
    if (except !== 'control' && control) control.close();
    if (tracks) tracks.closeSurfaces(except === 'board' || except === 'sheet' ? except : null);
  }
  const chat = createChat({
    toast, debug, onState: syncChatButton,
    onOpen: () => closeOthers('chat'),
    onJob: (room, active, ms) => {
      sceneCall('emit', 'chat', { room, active, ms });
      if (!active && todo) todo.refreshSoon();
    },
  });
  // 待办：和自动化清单在同一个位置。对话亭、指挥室里的终端收起来照跑，再开还在
  todo = createTodo({ chat, toast, debug, onOpen: () => closeOthers('todo') });
  // 指挥室：每个项目做到哪一步、有没有断、谁在做；每个 Agent 一个对话窗口。里面的终端关了面板也照跑
  control = createControl({ chat, getTodo: () => todo, toast, debug, onOpen: () => closeOthers('control') });
  let prevControl = null; // 上一份指挥室的汇总：哪个项目的状态变了就提示一句
  const views = createViews({ sceneCall, sceneHas, params, toast, getPf: () => pf, getState, onChange: () => render() });
  const rooms = () => chat.rooms() || (Array.isArray(pf.chat_rooms) && pf.chat_rooms.length ? pf.chat_rooms : ROOM_NAMES);
  // 灵动岛、轨道岛、今日摘要和授权书
  tracks = createTracks({
    islands, chat, toast, debug,
    getTodo: () => todo, getPf: () => pf, getRooms: rooms,
    onOpen: (which) => closeOthers(which),
    onLive: (n) => (sceneHas('emit') ? (sceneCall('emit', 'engine', { running: n }), true) : false),
    onView: (key) => {
      views.setView(key, { quiet: true });
      openInspector({ type: 'building', id: `plate:${key}` });
    },
  });

  // ---------- 静态部分 ----------
  function setup() {
    for (const el of document.querySelectorAll('[data-hicon]')) el.innerHTML = icon(el.dataset.hicon);
    const guide = $('ctl-guide');
    if (guide) guide.href = new URL('../guide.html', import.meta.url).href;
    views.buildPopover();
    $('ctl-chat')?.addEventListener('click', () => chat.toggle());
    $('ctl-todo')?.addEventListener('click', () => todo.toggle());
    $('ctl-control')?.addEventListener('click', () => control.toggle());
    $('ctl-inventory')?.addEventListener('click', () => (invOpen ? closeInventory() : openInventory()));
    $('inventory-close')?.addEventListener('click', closeInventory);
    $('minimap')?.addEventListener('click', (e) => {
      const v = e.target.closest('[data-view]');
      if (v) views.setView(v.getAttribute('data-view'));
    });
    $('deadlines')?.addEventListener('wheel', (e) => {
      const track = $('dl-track');
      if (track && Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
        track.scrollLeft += e.deltaY;
        e.preventDefault();
      }
    }, { passive: false });

    // HUD 里新加的东西（app.js 自己的点击处理还在：data-building、data-task、data-focus、data-copy）
    $('hud')?.addEventListener('click', onHudClick);
    $('hud')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.matches('.pf-row, .decision, tr[data-gpu]')) onHudClick({ target: e.target });
    });
  }

  function onHudClick(e) {
    const t = e.target;
    const controlBtn = t.closest('[data-control-open]');
    if (controlBtn) { // 项目面板上的“进度”
      control.open(controlBtn.dataset.controlOpen);
      return;
    }
    const todoBtn = t.closest('[data-todo-open]');
    if (todoBtn) { // 待拍板详情里的“在待办里回复”
      todo.open(todoBtn.dataset.todoOpen);
      return;
    }
    const hubBtn = t.closest('[data-hub-open]');
    if (hubBtn) { // 规则和任务详情上的“看 Claude 在做什么”
      chat.openHubTask(hubBtn.dataset.hubOpen);
      return;
    }
    const chatBtn = t.closest('[data-chat]');
    if (chatBtn) {
      chat.open(chatBtn.dataset.chat);
      return;
    }
    const apBtn = t.closest('[data-ap-open]');
    if (apBtn) { // 待办里引擎的两样：红线问题去轨道岛答，授权书去单子上签
      if (todo) todo.close();
      tracks.openFromParam(apBtn.dataset.apOpen);
      return;
    }
    if (t.closest('[data-open-inventory]')) {
      openInventory();
      return;
    }
    const dl = t.closest('[data-deadline]');
    if (dl) {
      openInspector({ type: 'deadline', id: dl.dataset.deadline });
      sceneCall('focus', `arch:${dl.dataset.deadline}`);
      return;
    }
    const mx = t.closest('[data-mx]');
    if (mx) {
      const [key] = mx.dataset.mx.split(':');
      openInspector({ type: 'column', id: mx.dataset.mx });
      views.setView(key, { quiet: true });
      return;
    }
    const dec = t.closest('.decision[data-decision]');
    if (dec) {
      openInspector({ type: 'decision', id: dec.dataset.decision });
      return;
    }
    const gpu = t.closest('tr[data-gpu]');
    if (gpu) {
      openInspector({ type: 'gpu', id: gpu.dataset.gpu });
      return;
    }
    const res = t.closest('[data-res]');
    if (res) {
      const k = res.dataset.res;
      if (k === 'gpu') {
        views.setView('plants');
        openInspector({ type: 'building', id: 'plants' });
      } else if (k === 'decide') {
        openInspector({ type: 'building', id: 'decision-wall' });
        sceneCall('focus', 'decision-wall');
      } else if (k === 'stale') {
        const p = pf.projects.find((x) => x.health === 'stale') || pf.projects.find((x) => x.stale_hours != null && x.stale_hours >= 48);
        if (p) {
          views.setView(p.key);
          openInspector({ type: 'building', id: `plate:${p.key}` });
        } else toast('没有停摆的项目');
      } else if (k === 'cost') {
        openInspector({ type: 'building', id: 'cost-meter' });
        sceneCall('focus', 'cost-meter');
      }
      return;
    }
    const row = t.closest('.pf-row[data-project]');
    if (row) {
      views.setView(row.dataset.project, { quiet: true });
      openInspector({ type: 'building', id: `plate:${row.dataset.project}` });
    }
  }

  // ---------- 自动化清单抽屉 ----------
  function openInventory() {
    const el = $('inventory');
    if (!el) return;
    if (!invOpen) closeOthers('inventory');
    invOpen = true;
    el.hidden = false;
    $('ctl-inventory')?.setAttribute('aria-expanded', 'true');
    renderInventory();
  }

  function closeInventory() {
    if (!invOpen) return false;
    invOpen = false;
    const el = $('inventory');
    if (el) el.hidden = true;
    $('ctl-inventory')?.setAttribute('aria-expanded', 'false');
    return true;
  }

  function renderInventory() {
    if (!invOpen) return;
    const body = $('inventory-body');
    if (!body) return;
    const html = inventoryHtml(getState(), pf);
    if (body._html !== html) {
      body.innerHTML = html;
      body._html = html;
    }
    const sub = $('inventory-sub');
    if (sub) sub.textContent = pf.enabled ? '按下次运行时间排；中台的定时任务和批准监视也在里面' : '项目登记还没接入，只列中台自己的定时任务和批准监视';
  }

  // ---------- 对话按钮 ----------
  function syncChatButton() {
    const b = $('ctl-chat');
    if (!b) return;
    const busy = chat.busy();
    b.dataset.busy = busy ? '1' : '0';
    b.setAttribute('aria-pressed', chat.isOpen() ? 'true' : 'false');
    b.title = busy ? `对话亭：${busy} 个对话在回答` : '对话亭：在小镇里直接和 Claude 对话';
  }

  // ---------- 数据 ----------
  /** 每次交给 HUD 新快照时调用。real 是真实数据（不含演示）；realChanged 为真时比对前后两份，放一次性特效。 */
  function update(state, { real = null, realChanged = false } = {}) {
    const src = real || state;
    const next = normalizePortfolio(src ? src.portfolio : null);
    if (realChanged && real) {
      if (prevPf) {
        for (const e of diffPortfolio(prevPf, next)) {
          if (e.kind) sceneCall('emit', e.kind, e.payload);
          if (e.feed) showFeed({ ...e.feed, ttl: e.feed.tone === 'bad' ? 10000 : 7000 });
        }
      }
      prevPf = next;
    }
    pf = next;
    syncControl(src ? src.control : null, realChanged && !!real);
    try {
      tracks.update(state); // 引擎的看板在 state.autopilot；演示模式的合成看板在 tracks 里叠
    } catch (err) {
      debug('tracks.update', err);
    }
    render();
    if (!gotData && state) {
      gotData = true;
      if (sceneOk) views.sceneReady();
    }
  }

  /** 控制条上那盏灯，和“哪个项目的状态变了”的提示。real：这是一份新的真实数据。 */
  function syncControl(summary, real) {
    const rows = obj(obj(summary).projects);
    const tones = Object.values(rows).map((r) => obj(r).tone);
    if (arr(obj(summary).attention).some((a) => obj(a).level === 'bad')) tones.push('bad'); // 中台没在跑
    const worst = ['bad', 'unsure', 'wait', 'live', 'queue', 'manual', 'ok', 'idle'].find((x) => tones.includes(x)) || 'idle';
    const lamp = $('control-lamp');
    if (lamp) lamp.dataset.tone = worst;
    if (!real) return;
    if (prevControl) {
      for (const [key, row] of Object.entries(rows)) {
        const before = obj(prevControl[key]);
        if (before.code && before.code !== obj(row).code) {
          const p = pf.projects.find((x) => x.key === key);
          const tone = { bad: 'bad', wait: 'pending', ok: 'ok', queue: 'ok', live: 'ok' }[obj(row).tone] || 'info';
          showFeed({ tone, text: `${p ? p.short : obj(row).short || key}：${obj(row).headline}`, ttl: tone === 'bad' ? 10000 : 7000 });
        }
      }
    }
    prevControl = rows;
  }

  function setHtml(el, html) {
    if (!el || el._html === html) return;
    const top = el.scrollTop;
    const left = el.scrollLeft;
    el.innerHTML = html;
    el._html = html;
    el.scrollTop = top;
    el.scrollLeft = left;
  }

  function render() {
    const on = pf.enabled;
    document.body.classList.toggle('pf-on', on);
    const projects = $('projects');
    if (projects) {
      projects.hidden = !on;
      projects.dataset.filter = views.filter || '';
      if (on) {
        $('projects-counts').innerHTML = projectsCounts(pf);
        setHtml($('projects-body'), projectsBodyHtml(pf, { filter: views.filter, view: views.view, rooms: rooms(), control: obj(getState()).control }));
      }
    }
    const track = $('dl-track');
    if (track) {
      track.hidden = !on;
      if (on) setHtml(track, deadlineStripHtml(pf));
    }
    const res = $('res-strip');
    if (res) {
      res.hidden = !on;
      if (on) setHtml(res, resourceStripHtml(pf, getState()));
    }
    const mini = $('minimap');
    if (mini) mini.hidden = !on;
    if (on) views.renderMinimap();
    islands.summary('minimap', esc(VIEW_LABELS[views.view] || ''));
    views.syncPopover();
    renderInventory();
    renderClock();
  }

  function renderClock() {
    const el = $('bj-clock');
    if (!el) return;
    let now = { date: new Date(), live: true };
    try {
      const n = getNow();
      if (n && n.date instanceof Date && Number.isFinite(n.date.getTime())) now = { date: n.date, live: n.live !== false };
    } catch { /* 用本机时钟 */ }
    const c = beijingClockHtml(now.date, { live: now.live });
    if (el._html !== c.html) {
      el.innerHTML = c.html;
      el._html = c.html;
      el.title = c.title;
    }
    // 截止条收成胶囊时：北京时间加最近的一个大截止
    const w = c.wall;
    const near = pf.enabled ? upcomingDeadlines(pf).find((d) => isMajorDeadline(d) && d.days_left != null) : null;
    const q = near && certaintyOf(near.certainty).q ? '?' : '';
    islands.summary('deadlines', `<span>北京 <b>${esc(w)}</b></span>${near ? `<span class="isl-dot" aria-hidden="true"></span><span class="isl-clip" title="${esc(redact(`最近的截止：${near.label}`))}">${esc(redact(near.label))}</span><b>${esc(daysText(near.days_left))}${q}</b>` : ''}`);
  }

  // ---------- 给 app.js 的钩子 ----------
  function handlePick(info) {
    if (!info || info.id == null) return false;
    const id = String(info.id);
    if (info.type === 'building' && id.startsWith('chat:')) {
      chat.open(id.slice(5));
      return true;
    }
    if (info.type === 'building' && id === 'inventory') {
      openInventory();
      return true;
    }
    if (info.type === 'building' && id === 'oldtown') { // 全景里“老城 · 中台”那块大标签：直接飞进老城
      views.setView('oldtown');
      return true;
    }
    if (['station', 'decision', 'gpu', 'deadline'].includes(info.type)) {
      openInspector({ type: info.type, id });
      return true;
    }
    return false;
  }

  function inspectorView(state, sel) {
    try {
      const v = portfolioView(state, pf, sel, { rooms: rooms() });
      if (v && v.chat && !/data-chat=/.test(v.body)) v.body = `<p class="insp-actions"><button type="button" class="btn" data-chat="${esc(v.chat)}">${icon('chat')}<span>在对话亭里聊这个项目</span></button></p>${v.body}`;
      // 待拍板的事：可以直接在待办里回复（你的原话原样存档，Claude 只改那个项目的 docs/）
      if (v && sel && sel.type === 'decision' && todo && todo.hasToken()) v.body = `<p class="insp-actions"><button type="button" class="btn" data-todo-open="${esc(sel.id)}">${icon('reply')}<span>在待办里回复</span></button></p>${v.body}`;
      return v;
    } catch (err) {
      debug('hud.inspector', err);
      return null;
    }
  }

  function hoverText(state, info) {
    try {
      return portfolioHover(state, pf, info, { rooms: rooms() });
    } catch (err) {
      debug('hud.hover', err);
      return null;
    }
  }

  /** 快捷键（输入框里不触发，app.js 先挡掉了）。处理了返回 true。 */
  function onKey(e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return false;
    const k = e.key;
    if ((k === 'h' || k === 'H') && !e.shiftKey) {
      views.setView('oldtown');
      return true;
    }
    if (/^[0-5]$/.test(k) && !e.shiftKey) {
      if (k >= '1' && k <= '4') {
        const target = arr(pf.projects)[Number(k) - 1]?.key;
        if (target) views.setView(target);
      } else if (VIEW_KEYS[k]) {
        views.setView(VIEW_KEYS[k]);
      }
      return true;
    }
    return false;
  }

  /** Esc：先关清单抽屉、引擎的单子和轨道大盘，再关待办、对话亭、指挥室。处理了返回 true。 */
  function closeTop() {
    if (closeInventory()) return true;
    if (tracks.closeTop()) return true;
    if (todo.close()) return true;
    if (chat.onEscape()) return true;
    return control.close();
  }

  function everySecond() {
    renderClock();
    views.tick();
    tracks.everySecond();
  }

  function sceneReady() {
    sceneOk = true;
    if (gotData) views.sceneReady();
  }

  setup();
  syncChatButton();
  render();

  // URL 的 chat=<房间> 直接打开对话亭；todo=1 直接打开待办，todo=<项目:编号> 打开并展开那一件的回复框
  const chatParam = params.get('chat');
  if (chatParam) setTimeout(() => chat.open(chatParam), 0);
  const controlParam = params.get('control');
  if (controlParam) setTimeout(() => control.open(controlParam === '1' ? null : controlParam), 0);
  const todoParam = params.get('todo');
  if (todoParam) setTimeout(() => todo.open(todoParam.includes(':') ? todoParam : null), 0);
  // ap=1 | board | board:<项目> | <项目> | digest | charter:<项目>：打开轨道大盘、摊开一行、今日摘要、授权书
  const apParam = params.get('ap');
  if (apParam) setTimeout(() => tracks.openFromParam(apParam), 0);

  return {
    update, render, everySecond, handlePick, inspectorView, hoverText, onKey, closeTop, sceneReady,
    openChat: (room) => chat.open(room),
    openTodo: (key) => todo.open(key),
    tracks,
    get portfolio() { return pf; },
    panelIds: ['projects', 'deadlines', 'minimap'],
    _views: views,
    _projectKeys: () => arr(pf.projects).map((p) => p.key),
  };
}
