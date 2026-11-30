/**
 * hud/util.js —— 项目街区 HUD 和对话亭共用的小工具。
 *
 * 不从 app.js 导入（app.js 会导入 hud/，互相导入容易出初始化顺序的问题），
 * 所以这里有几个和 app.js 同名的小函数，行为保持一致。
 */

import { toNumber, storageGet, storageSet, wallClock } from '../sky.js';

export { toNumber, storageGet, storageSet };

export const pad2 = (n) => String(n).padStart(2, '0');
export const arr = (x) => (Array.isArray(x) ? x : []);
export const obj = (x) => (x && typeof x === 'object' && !Array.isArray(x) ? x : {});
export const str = (x) => (typeof x === 'string' ? x : x == null ? '' : String(x));
export const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

export function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/** 'YYYY-MM-DDTHH:MM[:SS]'（本机本地时间，不带时区）→ 毫秒；带 Z 或 ±08:00 的按绝对时刻；认不出来返回 null。 */
export function parseLocalIso(text) {
  if (typeof text !== 'string') return null;
  if (/[zZ]$|[+-]\d{2}:?\d{2}$/.test(text.trim()) && /T\d/.test(text)) {
    const t = Date.parse(text);
    return Number.isFinite(t) ? t : null;
  }
  const m = text.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/);
  if (!m) return null;
  return new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0), +(m[6] || 0)).getTime();
}

const dayIndex = (ms) => {
  const d = new Date(ms);
  return Math.round(new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 86_400_000);
};

export function sameLocalDay(a, b) {
  return a != null && b != null && dayIndex(a) === dayIndex(b);
}

/** 本机时间的某一刻 → “今天 22:33”“昨天 07:30”“明天 02:00”“周一 09:00”“11月1日 09:00”。 */
export function fmtWhen(ms, now = Date.now()) {
  if (ms == null) return '—';
  const d = new Date(ms);
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  const diff = dayIndex(ms) - dayIndex(now);
  if (diff === 0) return `今天 ${hm}`;
  if (diff === -1) return `昨天 ${hm}`;
  if (diff === 1) return `明天 ${hm}`;
  if (diff > 1 && diff < 7) return `${WEEKDAYS[d.getDay()]} ${hm}`;
  return `${d.getMonth() + 1}月${d.getDate()}日 ${hm}`;
}

export function fmtAgo(ms, now = Date.now()) {
  if (ms == null) return '—';
  const s = Math.round((now - ms) / 1000);
  if (s < 5) return '刚刚';
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  return `${Math.floor(s / 86400)} 天前`;
}

export function fmtUsd(x, digits = 2) {
  const v = toNumber(x);
  if (v == null) return '—';
  return `$${v.toFixed(digits)}`;
}

/** 秒 → “45 秒”“10 分钟”“3 小时 16 分”“6 天 10 小时”。 */
export function fmtDuration(seconds) {
  const s = toNumber(seconds);
  if (s == null) return '—';
  const t = Math.max(0, Math.round(s));
  if (t < 60) return `${t} 秒`;
  if (t < 3600) return `${Math.floor(t / 60)} 分钟`;
  if (t < 86400) {
    const h = Math.floor(t / 3600);
    const m = Math.floor((t % 3600) / 60);
    return m ? `${h} 小时 ${m} 分` : `${h} 小时`;
  }
  const d = Math.floor(t / 86400);
  const h = Math.floor((t % 86400) / 3600);
  return h ? `${d} 天 ${h} 小时` : `${d} 天`;
}

/** 倒计时：一天以内 03:16:43，再远“6 天 10 小时”。 */
export function fmtCountdown(seconds) {
  const s = toNumber(seconds);
  if (s == null) return '—';
  if (s <= 0) return '到点了';
  const t = Math.round(s);
  if (t >= 86400) return fmtDuration(t);
  return `${pad2(Math.floor(t / 3600))}:${pad2(Math.floor((t % 3600) / 60))}:${pad2(t % 60)}`;
}

/** “11-03”这样的短日期（本机时间）。 */
export function fmtMonthDay(ms) {
  if (ms == null) return '—';
  const d = new Date(ms);
  return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

/** 'YYYY-MM-DD' 或 ISO → “12-03”；认不出来原样返回。 */
export function shortDate(text) {
  const m = str(text).match(/^\d{4}-(\d{2})-(\d{2})/);
  return m ? `${m[1]}-${m[2]}` : str(text);
}

// ---------- 北京时间（本机在太平洋时间，比赛窗口和服务器按北京时间） ----------

export const BEIJING_TZ = 'Asia/Shanghai';

/** 北京时间的墙上时间：{hour, minute, weekday, month, day, offset}，offset 是相对 UTC 的分钟数。 */
export function beijingWall(date = new Date()) {
  try {
    return wallClock(date, BEIJING_TZ);
  } catch {
    const s = new Date(date.getTime() + 480 * 60_000);
    return { year: s.getUTCFullYear(), month: s.getUTCMonth() + 1, day: s.getUTCDate(), hour: s.getUTCHours(), minute: s.getUTCMinutes(), second: s.getUTCSeconds(), weekday: s.getUTCDay(), offset: 480 };
  }
}

/** 北京比本机快几小时（可以是负数、小数）。 */
export function beijingAheadHours(date = new Date()) {
  const bj = beijingWall(date).offset;
  const local = -date.getTimezoneOffset();
  return (bj - local) / 60;
}

// ---------- 图标（原创的简单线条图标，和 app.js 的风格一致） ----------

const ICONS = {
  chat: '<path d="M4.5 6.5A2.5 2.5 0 0 1 7 4h10a2.5 2.5 0 0 1 2.5 2.5v7A2.5 2.5 0 0 1 17 16h-6.2L6.5 19.5V16H7a2.5 2.5 0 0 1-2.5-2.5z"/><path d="M8.5 9h7M8.5 12h4.5"/>',
  layers: '<path d="M12 4l8.5 4.5L12 13 3.5 8.5z"/><path d="M3.5 12.5L12 17l8.5-4.5"/><path d="M3.5 16.2L12 20.7l8.5-4.5"/>',
  list: '<path d="M9 6.5h11M9 12h11M9 17.5h11"/><circle cx="5" cy="6.5" r="1.2"/><circle cx="5" cy="12" r="1.2"/><circle cx="5" cy="17.5" r="1.2"/>',
  book: '<path d="M4.5 5.5A1.5 1.5 0 0 1 6 4h5.5v15.5H6a1.5 1.5 0 0 0-1.5 1.5z"/><path d="M19.5 5.5A1.5 1.5 0 0 0 18 4h-5.5v15.5H18a1.5 1.5 0 0 1 1.5 1.5z"/>',
  map: '<path d="M3.5 6.5l5.5-2.5 6 2.5 5.5-2.5v13.5l-5.5 2.5-6-2.5-5.5 2.5z"/><path d="M9 4v13.5M15 6.5V20"/>',
  flag: '<path d="M6.5 21V3.5"/><path d="M6.5 4.5l11.5 4-11.5 4.5z"/>',
  close: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  send: '<path d="M4 12l16-7.5-5.5 16-3-6.5z"/><path d="M11.5 14l3-3.5"/>',
  stop: '<rect x="6.5" y="6.5" width="11" height="11" rx="2"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  tool: '<path d="M14.5 5.5a4 4 0 0 0-5 5L4 16l4 4 5.5-5.5a4 4 0 0 0 5-5l-2.5 2.5-3-1-1-3z"/>',
  history: '<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4.5v3.8h3.8"/><path d="M12 8v4.3l3 1.7"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  warn: '<path d="M12 4l9 15.5H3z"/><path d="M12 10v4.2"/><circle cx="12" cy="16.9" r="0.5"/>',
  lock: '<rect x="5.5" y="10.5" width="13" height="9.5" rx="2"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
  pen: '<path d="M5 19l1-4L15.5 5.5l3 3L9 18z"/><path d="M13.5 7.5l3 3"/>',
  spark: '<path d="M12 3.5l1.8 5.4 5.7.1-4.6 3.4 1.7 5.5-4.6-3.3-4.6 3.3 1.7-5.5L4.5 9l5.7-.1z"/>',
  pause: '<path d="M9 6.5v11M15 6.5v11"/>',
  play: '<path d="M8 5.5l10 6.5-10 6.5z"/>',
  hourglass: '<path d="M7 4h10M7 20h10M8 4c0 5 8 5 8 8s-8 3-8 8M16 4c0 5-8 5-8 8s8 3 8 8"/>',
  hand: '<path d="M8.5 12V6.5a1.5 1.5 0 0 1 3 0V11M11.5 10.5V5a1.5 1.5 0 0 1 3 0v6M14.5 11V6.5a1.5 1.5 0 0 1 3 0v7c0 4-2.5 6.5-6 6.5-2.5 0-4-1.2-5.2-3.2L4.6 13a1.5 1.5 0 0 1 2.6-1.5L8.5 13.5"/>',
  plug: '<path d="M9 3.5v4M15 3.5v4"/><path d="M6.5 7.5h11v3a5.5 5.5 0 0 1-11 0z"/><path d="M12 16v4.5"/>',
  wrench: '<path d="M14.5 5.5a4 4 0 0 0-5 5L4 16l4 4 5.5-5.5a4 4 0 0 0 5-5l-2.5 2.5-3-1-1-3z"/>',
  dust: '<circle cx="7" cy="15" r="1.3"/><circle cx="12" cy="17.5" r="1.3"/><circle cx="17" cy="14.5" r="1.3"/><circle cx="9.5" cy="10.5" r="1"/><circle cx="15" cy="9.5" r="1"/>',
  cross: '<circle cx="12" cy="12" r="8.5"/><path d="M9 9l6 6M15 9l-6 6"/>',
  question: '<circle cx="12" cy="12" r="8.5"/><path d="M9.6 9.6a2.5 2.5 0 1 1 3.4 2.3c-.6.3-1 .8-1 1.5v.6"/><circle cx="12" cy="16.8" r="0.5"/>',
  stone: '<path d="M7 20V9.5a5 5 0 0 1 10 0V20z"/><path d="M5 20h14M10 12.5h4"/>',
  gate: '<path d="M5 20V6M19 20V6M5 8.5h14"/><path d="M8 8.5v4M11 8.5v4M14 8.5v4"/>',
  chevron: '<path d="M9 6l6 6-6 6"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  target: '<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.2"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3"/>',
  globe: '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.6 2.6 2.6 14.4 0 17M12 3.5c-2.6 2.6-2.6 14.4 0 17"/>',
  bolt: '<path d="M13 3.5L6 13.5h5l-1 7 7-10h-5z"/>',
  sidebar: '<rect x="4" y="5" width="16" height="14" rx="2"/><path d="M9.5 5v14"/>',
  // 待办（hud/todo.js）
  todo: '<rect x="5.5" y="4.5" width="13" height="16" rx="2"/><path d="M9.5 4.5V3.5h5v1"/><path d="M8.6 12.4l2.2 2.2 4.6-4.6"/>',
  reply: '<path d="M10 6.5L4.5 12l5.5 5.5"/><path d="M5 12h9a5.5 5.5 0 0 1 5.5 5.5v1"/>',
  copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15.5 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
  terminal: '<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M7.5 10l3 2.5-3 2.5M12.5 15.5h4"/>',
  refresh: '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4h-4"/>',
  // 悬浮岛和轨道（hud/island.js、hud/tracks.js）
  rails: '<path d="M3.5 8.5h17M3.5 15.5h17M7 6v12M12 6v12M17 6v12"/>',
  grid: '<rect x="4.5" y="4.5" width="6" height="6" rx="1.5"/><rect x="13.5" y="4.5" width="6" height="6" rx="1.5"/><rect x="4.5" y="13.5" width="6" height="6" rx="1.5"/><rect x="13.5" y="13.5" width="6" height="6" rx="1.5"/>',
  belt: '<rect x="3.5" y="13.5" width="17" height="6" rx="3"/><circle cx="7.5" cy="16.5" r="0.9"/><circle cx="12" cy="16.5" r="0.9"/><circle cx="16.5" cy="16.5" r="0.9"/><rect x="6" y="6.5" width="5" height="4.5" rx="1"/><rect x="14" y="8" width="4" height="3" rx="1"/>',
  minus: '<path d="M6.5 12h11"/>',
  expand: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  bell: '<path d="M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 2h-14z"/><path d="M10 20.5a2 2 0 0 0 4 0"/>',
  undo: '<path d="M8.5 6.5l-4 4 4 4"/><path d="M5 10.5h9a5 5 0 0 1 0 10h-3"/>',
  receipt: '<path d="M7 4.5h10a2 2 0 0 1 2 2v13l-2.5-1.5-2.5 1.5-2.5-1.5-2.5 1.5L6.5 18 5 19.5v-13a2 2 0 0 1 2-2z"/><path d="M8.5 9h7M8.5 12.5h7"/>',
  seal: '<circle cx="12" cy="9.5" r="5.5"/><path d="M9 14.2l-1.5 6.3 4.5-2 4.5 2-1.5-6.3"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 3.5v2.5M12 18v2.5M3.5 12H6M18 12h2.5M6 6l1.8 1.8M16.2 16.2L18 18M6 18l1.8-1.8M16.2 7.8L18 6"/>',
};

export function icon(name, cls = '') {
  return `<svg class="ico ${cls}" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[name] || ''}</svg>`;
}

/** 颜色是不是像样的 #rrggbb（数据里来的颜色只认这种，免得往 style 里塞奇怪的东西）。 */
export function safeColor(c, fallback = '#8a8f99') {
  return typeof c === 'string' && /^#[0-9a-fA-F]{6}$/.test(c) ? c : fallback;
}

/** 隐私：页面上不显示 IP、user@host、Claude 网页版（artifact）的链接、webhook、常见的令牌。只改显示，不改数据。 */
export function redact(text) {
  return str(text)
    .replace(/https?:\/\/[^\s)'"<>]*claude\.ai[^\s)'"<>]*/gi, '[网页版链接已隐藏]')
    .replace(/\b(?:[\w-]+\.)*claude\.ai\b[^\s)'"<>]*/gi, '[网页版链接已隐藏]')
    .replace(/https?:\/\/[^\s)'"<>]*(?:webhook|hook\/|open-apis\/bot)[^\s)'"<>]*/gi, '[webhook 已隐藏]')
    .replace(/\b(?:sk-ant-[\w-]{8,}|sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16})\b/g, '[令牌已隐藏]')
    .replace(/\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?\b/g, (m) => {
      const parts = m.split(/[.:]/).slice(0, 4).map(Number);
      if (!parts.every((p) => p <= 255)) return m; // 不是 IP（某一段超过 255，比如长版本号）
      if (parts[0] === 127 || m.startsWith('0.0.0.0')) return m; // 本机回环地址不算泄露
      return '[IP 已隐藏]';
    })
    .replace(/\b[A-Za-z_][\w.-]*@([\w][\w.-]*)/g, (m, host) => (/^\d+(?:\.\d+)+(?:[-+][\w.]+)?$/.test(host) ? m : '[用户@主机 已隐藏]'));
}
