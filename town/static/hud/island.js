/**
 * hud/island.js —— 悬浮岛的收起和展开。
 *
 * 屏幕上的每块面板都是一座离边的浮岛，可以收成一颗小胶囊再点开。收起时胶囊上还留着一句活的数据
 * （几点、多少度、中台活着没有、几件事等你），所以不展开也看得到要紧的。
 *
 * - 默认全部收着：打开页面第一眼只有天空之城和顶部那颗灵动岛（#pulse，hud/tracks.js），
 *   两条轨道从灵动岛展开看。开合记在 localStorage（键 aa-town:islands.v2）。旧键 aa-town:islands 是改版以前的
 *   （那时“轨道”默认开着），不再读：存过开合的人也从新的默认开始，之后自己开了哪座照样记住。
 * - 窄屏（720 以下）一开始全收着，一次只展开一座，开合不记（免得把宽屏的布局带乱）。
 * - 网址参数 isl=all | none | 用逗号隔开的编号（比如 isl=card-time,projects），只管这一次打开，方便截图。
 * - 两种岛：有标题栏的（轨道、项目、流水线），标题栏本身就是开关，收起时它就是胶囊；
 *   没有标题栏的（时间、中台、截止、小地图、日志），这里给它加一颗胶囊和一个“收起”小按钮。
 */

import { icon, esc, obj, storageGet, storageSet } from './util.js';

const STORE_KEY = 'islands.v2'; // 2026-11-13 换键：改版后默认全部收起，旧键里存的开合不带过来
const NARROW = 720;

/** 编号就是元素的 id。head：标题栏按钮的 id；manual：开关由别的模块接（轨道岛还有“大盘”这一档）；
 *  sumOnly：胶囊上有了活数据就不再写名字（时间、中台：数据自己就说明白了）。 */
export const ISLANDS = [
  { id: 'card-time', label: '时间', title: '时间和天气', icon: 'clock', open: false, sumOnly: true },
  { id: 'tracks', label: '轨道', title: '轨道：全自动和半自动', head: 'tracks-toggle', open: false, manual: true },
  { id: 'projects', label: '项目', title: '项目和流水线矩阵', head: 'projects-toggle', open: false },
  { id: 'pipeline', label: '流水线', title: '中台的任务', head: 'pipeline-toggle', open: false },
  { id: 'card-hub', label: '中台', title: '中台状态和花费', icon: 'gear', open: false, sumOnly: true },
  { id: 'minimap', label: '小地图', title: '小地图', icon: 'map', open: false },
  { id: 'deadlines', label: '截止', title: '北京时间和截止条', icon: 'flag', open: false },
  { id: 'ticker', label: '日志', title: '中台日志', icon: 'list', open: false },
];

/** 网址参数 isl= → 要展开的编号集合；没写或认不出来返回 null。 */
export function parseIslandParam(text) {
  if (typeof text !== 'string' || !text.trim()) return null;
  const v = text.trim().toLowerCase();
  if (v === 'all') return new Set(ISLANDS.map((x) => x.id));
  if (v === 'none') return new Set();
  const known = new Set(ISLANDS.map((x) => x.id));
  return new Set(v.split(',').map((s) => s.trim()).filter((s) => known.has(s)));
}

export function createIslands({ params = null, onChange = () => {} } = {}) {
  const $ = (id) => document.getElementById(id);
  const narrow = () => window.innerWidth <= NARROW;
  const saved = obj(storageGet(STORE_KEY, {}));
  const forced = parseIslandParam(params ? params.get('isl') : null);
  const specs = new Map(ISLANDS.map((s) => [s.id, s]));
  const open = new Map();
  const startedNarrow = narrow();

  for (const s of ISLANDS) {
    let v = s.open;
    if (typeof saved[s.id] === 'boolean') v = saved[s.id];
    if (startedNarrow) v = false;
    if (forced) v = forced.has(s.id);
    open.set(s.id, v);
  }

  function build(s) {
    const el = $(s.id);
    if (!el || el.dataset.island) return;
    el.dataset.island = s.id;
    if (s.head) return; // 标题栏自己就是开关
    const pill = document.createElement('button');
    pill.type = 'button';
    pill.className = s.sumOnly ? 'isl-pill is-sum-only' : 'isl-pill';
    pill.dataset.islToggle = s.id;
    pill.title = `展开：${s.title}`;
    pill.innerHTML = `${s.icon ? `<span class="ctl-icon isl-icon">${icon(s.icon)}</span>` : ''}<span class="isl-label">${esc(s.label)}</span><span class="isl-sum"></span>`;
    el.prepend(pill);
    const min = document.createElement('button');
    min.type = 'button';
    min.className = 'isl-min';
    min.dataset.islToggle = s.id;
    min.title = '收起成小胶囊';
    min.setAttribute('aria-label', `收起${s.label}`);
    min.innerHTML = icon('minus');
    el.append(min);
  }

  function apply(id) {
    const s = specs.get(id);
    const el = $(id);
    if (!s || !el) return;
    const on = open.get(id) === true;
    el.classList.toggle('is-collapsed', !on);
    const head = s.head ? $(s.head) : el.querySelector(':scope > .isl-pill');
    if (head) {
      head.setAttribute('aria-expanded', on ? 'true' : 'false');
      if (s.head) head.title = on ? `收起${s.label}` : `展开：${s.title}`;
    }
  }

  function save() {
    if (narrow() || forced) return;
    storageSet(STORE_KEY, Object.fromEntries(open));
  }

  function set(id, on, { quiet = false } = {}) {
    if (!specs.has(id)) return;
    const next = !!on;
    if (open.get(id) === next) {
      apply(id);
      return;
    }
    open.set(id, next);
    if (next && narrow()) { // 窄屏一次只展开一座
      for (const other of specs.keys()) {
        if (other !== id && open.get(other)) {
          open.set(other, false);
          apply(other);
        }
      }
    }
    apply(id);
    save();
    if (!quiet) onChange(id, next);
  }

  const isOpen = (id) => open.get(id) === true;
  const toggle = (id) => set(id, !isOpen(id));

  /** 收起时胶囊上那句活的数据（HTML，调用的人自己转义）。没变就不动 DOM。 */
  function summary(id, html) {
    const el = $(id);
    const sum = el && el.querySelector(':scope > .isl-pill > .isl-sum');
    if (!sum || sum._html === html) return;
    sum.innerHTML = html;
    sum._html = html;
    sum.parentNode.classList.toggle('has-sum', !!html);
  }

  for (const s of ISLANDS) {
    build(s);
    apply(s.id);
  }

  document.addEventListener('click', (e) => {
    const t = e.target.closest ? e.target.closest('[data-isl-toggle]') : null;
    if (t) {
      toggle(t.dataset.islToggle);
      return;
    }
    const head = e.target.closest ? e.target.closest('.island > .panel-head') : null;
    if (!head) return;
    const s = specs.get(head.parentNode.id);
    if (s && !s.manual) toggle(s.id);
  });

  return { isOpen, set, toggle, summary, apply, ids: ISLANDS.map((s) => s.id), narrow };
}
