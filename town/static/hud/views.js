/**
 * hud/views.js —— 看哪里：视图（全景、老城、四个街区、电厂）、图层、只看一个项目、URL 参数、小地图、闲置巡游。
 *
 * 场景接口（scene.js）：setView(name)、setLayers({power, pipes, …})、setFilter(key | null)。
 * 场景还没有这几个接口时退回 focus(建筑编号)，图层和过滤只在 HUD 里生效。
 * 小地图的位置从 world/layout.js 读（动态导入，读不到就用这里的备用数值，和设计文档 §2.2 一致）。
 */

import { esc, icon, obj, str, safeColor, storageGet, storageSet } from './util.js';
import { VIEWS, VIEW_LABELS, LAYERS, DEFAULT_LAYERS, parseLayersParam, healthOf, tourStops, PROJECT_ORDER } from './portfolio.js';

const IDLE_MS = 120_000;
const TOUR_STEP_MS = 9000;

const FALLBACK = {
  OLD_TOWN: { x0: -46, x1: 66, z0: -30, z1: 30 },
  LAND: { x0: -46, x1: 38, z0: -30, z1: 30 },
  PLATE_RECTS: {
    nw: { x0: -70, x1: -18, z0: -100, z1: -48 }, ne: { x0: 26, x1: 78, z0: -100, z1: -48 },
    sw: { x0: -70, x1: -18, z0: 48, z1: 100 }, se: { x0: 26, x1: 78, z0: 48, z1: 100 },
  },
  PLATE_ORDER: ['nw', 'ne', 'sw', 'se'],
  DEFAULT_PLATE: {},
  PLANT_SITES: {
    primary: { x0: -12, x1: 20, z0: -90, z1: -60, kind: 'big' },
    workstation: { x0: 84, x1: 96, z0: 66, z1: 78, kind: 'small' },
    island: { x: 54, z: 2.5, kind: 'island' },
    remote1: { x0: 106, x1: 122, z0: -42, z1: -28, kind: 'far' },
    remote2: { x0: -104, x1: -88, z0: 2, z1: 16, kind: 'far' },
  },
  AVENUE: { x0: -70, x1: 106, z0: 36, z1: 42 },
  WORLD_BOX: { x0: -104, x1: 122, z0: -100, z1: 100 },
};

/** 场景没有 setView 时，用哪个建筑当落点。 */
function viewAnchors(name) {
  if (name === 'overview' || name === 'oldtown') return ['router'];
  if (name === 'plants') return ['remote-island'];
  return [`plate:${name}`];
}

export function createViews({ sceneCall, sceneHas, params, toast = () => {}, getPf, getState, onChange = () => {} }) {
  let layout = FALLBACK;
  import('../world/layout.js').then((m) => {
    if (m && m.PLATE_RECTS) layout = { ...FALLBACK, ...m };
    renderMinimap();
  }).catch(() => { /* 场景的布局模块还没有，用备用数值 */ });

  function projectList() {
    const pf = getPf();
    return pf && Array.isArray(pf.projects) ? pf.projects : [];
  }
  function projectKeys() {
    const keys = projectList().map((p) => p.key);
    return keys.length ? keys : PROJECT_ORDER;
  }
  function isValidView(name) {
    return typeof name === 'string' && (VIEWS.includes(name) || projectKeys().includes(name));
  }
  function labelFor(name) {
    if (VIEW_LABELS[name]) return VIEW_LABELS[name];
    const p = projectList().find((x) => x.key === name);
    return p ? `${p.short || p.name || name} 街区` : name;
  }

  // ---------- 状态（URL 参数优先，其次是上次的选择） ----------
  const urlLayers = parseLayersParam(params.get('layers'));
  let layers = urlLayers || { ...DEFAULT_LAYERS, ...obj(storageGet('layers', {})) };
  const urlProject = params.get('project');
  let filter = urlProject && urlProject !== 'all' ? urlProject : (urlProject === '' || urlProject === 'all' ? null : (storageGet('filter', null) || null));
  const rawUrlView = params.get('view');
  const urlView = rawUrlView && /^[A-Za-z0-9._-]{1,64}$/.test(rawUrlView) ? rawUrlView : null;
  let view = urlView || null;
  const urlTour = params.get('tour');
  let tourOn = urlTour === '0' ? false : urlTour === '1' ? true : storageGet('tour', true) !== false;
  let pendingUrlView = urlView;
  let lastInput = Date.now();
  let tour = null; // {stops, i, next}
  let pushedFilter = undefined;
  let pushedLayers = '';

  // ---------- 推给场景 ----------
  function pushScene() {
    const lk = JSON.stringify(layers);
    if (lk !== pushedLayers && sceneHas('setLayers')) {
      sceneCall('setLayers', { ...layers });
      pushedLayers = lk;
    }
    if (filter !== pushedFilter && sceneHas('setFilter')) {
      sceneCall('setFilter', filter);
      pushedFilter = filter;
    }
  }

  function goView(name, { instant = false } = {}) {
    if (!isValidView(name)) return false;
    if (sceneHas('setView')) {
      const r = sceneCall('setView', name, { instant });
      return r !== false;
    }
    for (const id of viewAnchors(name)) {
      const zoom = name === 'overview' ? 0.3 : name === 'oldtown' ? 1 : name === 'plants' ? 1.2 : 1.1;
      if (sceneCall('focus', id, { zoom, instant }) === true) return true;
    }
    return false;
  }

  function setView(name, { instant = false, quiet = false } = {}) {
    const pf = getPf();
    const isBase = VIEWS.includes(name);
    if (!isBase && pf && pf.enabled && !pf.projects.some((p) => p.key === name)) {
      if (!quiet) toast(`登记里没有「${labelFor(name)}」`);
      return false;
    }
    if (!isBase && (!pf || !pf.enabled)) {
      if (!quiet) toast('项目街区还没接入：服务器没有返回 portfolio 数据');
      return false;
    }
    if (name !== 'oldtown' && name !== 'overview' && (!pf || !pf.enabled)) {
      if (!quiet) toast('项目街区还没接入：服务器没有返回 portfolio 数据');
      return false;
    }
    view = name;
    const ok = goView(name, { instant });
    renderMinimap();
    onChange();
    return ok;
  }

  function setFilter(key) {
    filter = key && projectKeys().includes(key) ? key : null;
    storageSet('filter', filter);
    pushScene();
    syncPopover();
    renderMinimap();
    onChange();
  }

  function setLayer(key, on) {
    if (!(key in layers)) return;
    layers = { ...layers, [key]: !!on };
    storageSet('layers', layers);
    pushScene();
    syncPopover();
  }

  function setTour(on) {
    tourOn = !!on;
    storageSet('tour', tourOn);
    if (!tourOn) stopTour();
    syncPopover();
  }

  /** 场景准备好、并且拿到第一份数据之后调用：按 URL 的 view= 飞过去（只做一次）。 */
  function sceneReady() {
    pushedFilter = undefined;
    pushedLayers = '';
    pushScene();
    if (pendingUrlView) {
      const v = pendingUrlView;
      const pf = getPf();
      if (v === 'oldtown' || v === 'overview' || (pf && pf.enabled)) {
        pendingUrlView = null;
        setView(v, { instant: true, quiet: true });
      }
    }
  }

  // ---------- 图层弹出面板 ----------
  function popoverHtml() {
    const projs = projectList().slice(0, 4);
    const views = ['overview', 'oldtown', ...projs.map((p) => p.key), 'plants'];
    const keyOf = { overview: '0', plants: '5', oldtown: 'H' };
    const SHORT = { overview: '全景', oldtown: '老城', plants: '电厂' };
    projs.forEach((p, idx) => {
      keyOf[p.key] = String(idx + 1);
      SHORT[p.key] = p.short || p.name || p.key;
    });
    return `<div class="pop-head">${icon('layers')}<span>看哪里</span></div>
      <div class="view-grid" role="group" aria-label="视图">${views.map((v) => `<button type="button" class="view-opt" data-view="${esc(v)}" title="${esc(labelFor(v))}"><span>${esc(SHORT[v] || v)}</span><kbd>${keyOf[v] || ''}</kbd></button>`).join('')}</div>
      <div class="pop-sub">只看一个项目<span class="muted">（其他街区变淡）</span></div>
      <div class="segctl filter-seg" role="radiogroup" aria-label="只看一个项目"><button type="button" data-filter="" role="radio">全部</button>${projs.map((p) => `<button type="button" data-filter="${esc(p.key)}" role="radio">${esc(p.short || p.key)}</button>`).join('')}</div>
      <div class="pop-sub">图层</div>
      <div class="layer-grid">${LAYERS.map((l) => `<label class="layer-opt"><input type="checkbox" data-layer="${l.key}"><span><b>${esc(l.label)}</b><small>${esc(l.hint)}</small></span></label>`).join('')}</div>
      <label class="layer-opt tour-opt"><input type="checkbox" id="tour-toggle"><span><b>闲置巡游</b><small>两分钟没动就依次飞到有事的地方，动一下就停</small></span></label>
      <p class="pop-note">快捷键：<kbd>0</kbd> 全景、<kbd>1</kbd>–<kbd>4</kbd> 项目街区、<kbd>5</kbd> 电厂、<kbd>H</kbd> 老城、<kbd>Shift</kbd>+<kbd>H</kbd> 隐藏面板。</p>`;
  }

  function buildPopover() {
    const el = document.getElementById('pop-layers');
    if (!el) return;
    el.innerHTML = popoverHtml();
    el.addEventListener('click', (e) => {
      const v = e.target.closest('[data-view]');
      if (v) setView(v.dataset.view);
      const f = e.target.closest('[data-filter]');
      if (f) setFilter(f.dataset.filter || null);
    });
    el.addEventListener('change', (e) => {
      const l = e.target.closest('[data-layer]');
      if (l) setLayer(l.dataset.layer, l.checked);
      if (e.target.id === 'tour-toggle') setTour(e.target.checked);
    });
    syncPopover();
  }

  let lastPopKeys = '';
  function syncPopover() {
    const el = document.getElementById('pop-layers');
    if (!el) return;
    const keys = projectList().slice(0, 4).map((p) => `${p.key}:${p.short || ''}`).join('|');
    if (keys !== lastPopKeys) {
      lastPopKeys = keys;
      el.innerHTML = popoverHtml();
    }
    for (const b of el.querySelectorAll('[data-filter]')) {
      const on = (b.dataset.filter || null) === filter;
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    }
    for (const b of el.querySelectorAll('[data-view]')) b.classList.toggle('is-on', b.dataset.view === view);
    for (const c of el.querySelectorAll('[data-layer]')) c.checked = !!layers[c.dataset.layer];
    const t = el.querySelector('#tour-toggle');
    if (t) t.checked = tourOn;
    const pf = getPf();
    for (const b of el.querySelectorAll('[data-view], [data-filter]')) {
      const k = b.dataset.view || b.dataset.filter;
      const needsPf = k && k !== 'overview' && k !== 'oldtown';
      b.disabled = !!(needsPf && (!pf || !pf.enabled));
    }
    const ctl = document.getElementById('ctl-layers');
    if (ctl) ctl.dataset.on = filter || Object.values(layers).some((v) => !v) ? '1' : '0';
  }

  // ---------- 小地图 ----------
  function minimapSvg() {
    const L = layout;
    // 只框住老城、四块地台、电厂和大道（远处没纳入管理的灰色地块不画）
    const W = { x0: -76, x1: 100, z0: -104, z1: 104 };
    const pad = 4;
    const vb = [W.x0 - pad, W.z0 - pad, W.x1 - W.x0 + pad * 2, W.z1 - W.z0 + pad * 2];
    const rect = (r, cls, extra = '') => `<rect class="${cls}" x="${r.x0}" y="${r.z0}" width="${r.x1 - r.x0}" height="${r.z1 - r.z0}" rx="3" ${extra}/>`;
    const pf = getPf();
    const parts = [];
    const land = L.LAND || FALLBACK.LAND;
    const old = L.OLD_TOWN || FALLBACK.OLD_TOWN;
    parts.push(rect({ x0: land.x1 - 1.6, x1: old.x1, z0: old.z0, z1: old.z1 }, 'mm-sea'));
    parts.push(`<g class="mm-hit${view === 'oldtown' ? ' is-on' : ''}" data-view="oldtown"><title>老城（中台）</title>${rect(land, 'mm-old')}<text x="${(land.x0 + land.x1) / 2}" y="${(land.z0 + land.z1) / 2 + 4}" class="mm-label">老城</text></g>`);
    const av = L.AVENUE || FALLBACK.AVENUE;
    parts.push(`<g data-building="avenue" class="mm-hit"><title>截止大道</title>${rect(av, 'mm-avenue')}</g>`);
    const sites = L.PLANT_SITES || FALLBACK.PLANT_SITES;
    for (const [name, s] of Object.entries(sites)) {
      if (s.kind === 'far') continue;
      if (s.x0 != null) parts.push(`<g class="mm-hit" data-view="plants"><title>${esc(name)} 电厂</title>${rect(s, 'mm-plant')}</g>`);
      else parts.push(`<g class="mm-hit" data-view="plants"><title>GPU 岛</title><circle class="mm-plant" cx="${s.x}" cy="${s.z}" r="5"/></g>`);
    }
    if (pf && pf.enabled) {
      const plates = L.PLATE_RECTS || FALLBACK.PLATE_RECTS;
      const defaults = L.DEFAULT_PLATE || FALLBACK.DEFAULT_PLATE;
      const order = L.PLATE_ORDER || FALLBACK.PLATE_ORDER;
      pf.projects.forEach((p, idx) => {
        const r = plates[p.plate] || plates[defaults[p.key]] || plates[order[idx % order.length]];
        if (!r) return;
        const h = healthOf(p.health);
        const dim = filter && filter !== p.key;
        parts.push(`<g class="mm-hit mm-plate${view === p.key ? ' is-on' : ''}${dim ? ' is-dim' : ''}" data-view="${esc(p.key)}" style="--pc:${safeColor(p.color)}"><title>${esc(p.name)} · ${esc(h.label)}</title>${rect(r, 'mm-plate-r')}<text x="${(r.x0 + r.x1) / 2}" y="${(r.z0 + r.z1) / 2 + 4}" class="mm-label">${esc(p.short)}</text><circle class="mm-beam" data-tone="${h.tone}" cx="${r.x1 - 7}" cy="${r.z0 + 7}" r="4.2"/></g>`);
      });
    }
    const cam = cameraPoint();
    if (cam) parts.push(`<g class="mm-cam" transform="translate(${cam.x.toFixed(1)} ${cam.z.toFixed(1)})"><circle r="7"/><path d="M-11 0h5M6 0h5M0 -11v5M0 6v5"/></g>`);
    return `<svg viewBox="${vb.join(' ')}" role="img" aria-label="小地图：北在上">${parts.join('')}</svg>`;
  }

  function cameraPoint() {
    const s = sceneHas('cameraState') ? sceneCall('cameraState') : sceneHas('stats') ? sceneCall('stats') : null;
    const t = s && Array.isArray(s.target) ? s.target : null;
    if (!t || !Number.isFinite(t[0]) || !Number.isFinite(t[2])) return null;
    return { x: t[0], z: t[2] };
  }

  let lastMini = '';
  function renderMinimap() {
    const box = document.getElementById('minimap-map');
    if (!box) return;
    const html = minimapSvg();
    if (html === lastMini) return;
    lastMini = html;
    box.innerHTML = html;
    const label = document.getElementById('minimap-view');
    if (label) label.textContent = view ? labelFor(view) : '自由视角';
  }

  // ---------- 闲置巡游 ----------
  function noteActivity() {
    lastInput = Date.now();
    if (tour) stopTour(true);
  }

  function startTour() {
    const stops = tourStops(getPf(), getState());
    if (!stops.length) return;
    tour = { stops, i: -1, next: 0 };
    step();
  }

  function step() {
    if (!tour) return;
    for (let tries = 0; tries < tour.stops.length; tries++) {
      tour.i = (tour.i + 1) % tour.stops.length;
      const s = tour.stops[tour.i];
      const ok = s.view ? (isValidView(s.view) && goView(s.view)) : sceneCall('focus', s.building) === true;
      if (ok !== false) {
        if (s.view) view = s.view;
        showTourChip(s.label);
        break;
      }
    }
    tour.next = Date.now() + TOUR_STEP_MS;
    renderMinimap();
  }

  function stopTour(byUser = false) {
    if (!tour) return;
    tour = null;
    const chip = document.getElementById('tour-chip');
    if (chip) chip.hidden = true;
    if (byUser) onChange();
  }

  function showTourChip(label) {
    const chip = document.getElementById('tour-chip');
    if (!chip) return;
    chip.hidden = false;
    chip.innerHTML = `${icon('play')}<span>巡游中：${esc(label)}</span><em>动一下鼠标就停</em>`;
  }

  function tick() {
    const now = Date.now();
    if (tourOn && !tour && now - lastInput > IDLE_MS && document.visibilityState === 'visible' && sceneHas('focus')) startTour();
    else if (tour && now >= tour.next) step();
    renderMinimap();
  }

  for (const ev of ['pointerdown', 'wheel', 'keydown', 'touchstart']) window.addEventListener(ev, noteActivity, { passive: true, capture: true });
  window.addEventListener('pointermove', (e) => {
    if (e.movementX || e.movementY) noteActivity();
  }, { passive: true });

  return {
    setView, setFilter, setLayer, setTour, sceneReady, buildPopover, syncPopover, renderMinimap, tick,
    get view() { return view; },
    get filter() { return filter; },
    get layers() { return { ...layers }; },
    get touring() { return !!tour; },
    pushScene,
  };
}
