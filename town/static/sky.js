/**
 * sky.js —— Auto-Agent 小镇的时间、太阳月亮和天气。
 *
 * 大部分是纯函数（不碰 DOM、不碰网络），可以直接在 node 里自测。
 * 有副作用的只有三处：fetchWeather / searchCity（联网）、storageGet / storageSet（localStorage）、
 * 以及把这些拼起来的 createSky()（保存当前位置、时间模式和天气覆盖）。
 *
 * 角度约定：sun / moon 的 elevation、azimuth 都是弧度；
 *   elevation 是高度角，< 0 表示在地平线下；
 *   azimuth 从正北起顺时针量（0 北，π/2 东，π 南，3π/2 西）。
 * 风向 wind.dir 是气象上的“来向”，单位度（270 表示西风，从西边吹来）。
 */

const RAD = Math.PI / 180;
const DEG = 180 / Math.PI;
const MINUTE = 60_000;
const HOUR = 3_600_000;

export const STORAGE_PREFIX = 'aa-town:';
export const WEATHER_REFRESH_MS = 10 * MINUTE;
/** 缓存的天气超过这个时间就不再拿来开场。 */
const WEATHER_CACHE_MAX_AGE = 6 * HOUR;

// ---------- 小工具 ----------

export const clamp = (x, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, x));
const mod = (x, m) => ((x % m) + m) % m;
export function smoothstep(e0, e1, x) {
  const t = clamp((x - e0) / (e1 - e0));
  return t * t * (3 - 2 * t);
}
export const round2 = (x) => Math.round(x * 100) / 100;
const round1 = (x) => Math.round(x * 10) / 10;

/** 数字或数字字符串 → 有限数，其他一律 null。 */
export function toNumber(x) {
  if (typeof x === 'string') {
    if (x.trim() === '') return null;
    x = Number(x);
  }
  return typeof x === 'number' && Number.isFinite(x) ? x : null;
}

// ---------- localStorage（键前缀 aa-town:，读写都不抛错） ----------

function defaultStorage() {
  try {
    return globalThis.localStorage || null;
  } catch {
    return null; // 隐私模式或被禁用时，访问本身就会抛错
  }
}

export function storageGet(key, fallback = null, storage = defaultStorage()) {
  try {
    if (!storage) return fallback;
    const raw = storage.getItem(STORAGE_PREFIX + key);
    return raw == null ? fallback : JSON.parse(raw);
  } catch {
    return fallback;
  }
}

export function storageSet(key, value, storage = defaultStorage()) {
  try {
    if (!storage) return false;
    if (value === undefined || value === null) storage.removeItem(STORAGE_PREFIX + key);
    else storage.setItem(STORAGE_PREFIX + key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

// ---------- 时区 ----------

const formatterCache = new Map();
function partsFormatter(timeZone) {
  let f = formatterCache.get(timeZone);
  if (!f) {
    f = new Intl.DateTimeFormat('en-US', {
      timeZone, hourCycle: 'h23',
      year: 'numeric', month: 'numeric', day: 'numeric',
      hour: 'numeric', minute: 'numeric', second: 'numeric',
    });
    formatterCache.set(timeZone, f);
  }
  return f;
}

export function isValidTimeZone(tz) {
  if (!tz || typeof tz !== 'string') return false;
  try {
    partsFormatter(tz);
    return true;
  } catch {
    return false;
  }
}

/** 浏览器（或 node）当前的 IANA 时区名，拿不到就是 null。 */
export function systemTimeZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
}

/**
 * 某个时区在某一刻相对 UTC 的偏移，单位分钟（东正西负，北京是 +480）。
 * tz 可以是 IANA 名称，也可以直接是分钟数（固定偏移）。
 */
export function tzOffsetMinutes(tz, date) {
  if (typeof tz === 'number' && Number.isFinite(tz)) return tz;
  const parts = partsFormatter(tz).formatToParts(date);
  const get = (type) => Number(parts.find((p) => p.type === type)?.value);
  const hour = get('hour') % 24; // 个别引擎在午夜给出 24
  const asUtc = Date.UTC(get('year'), get('month') - 1, get('day'), hour, get('minute'), get('second'));
  const whole = Math.floor(date.getTime() / 1000) * 1000;
  return Math.round((asUtc - whole) / MINUTE);
}

/** 某一刻在某个时区的墙上时间。weekday 0 是周日。 */
export function wallClock(date, tz) {
  const offset = tzOffsetMinutes(tz, date);
  const s = new Date(date.getTime() + offset * MINUTE);
  return {
    year: s.getUTCFullYear(), month: s.getUTCMonth() + 1, day: s.getUTCDate(),
    hour: s.getUTCHours(), minute: s.getUTCMinutes(), second: s.getUTCSeconds(), ms: s.getUTCMilliseconds(),
    weekday: s.getUTCDay(), offset,
  };
}

/** 某个时区里的墙上时间对应的那一刻（夏令时跳变时取较早的解）。 */
export function instantFromWall({ year, month, day, hour = 0, minute = 0, second = 0 }, tz) {
  const guess = Date.UTC(year, month - 1, day, hour, minute, second);
  const first = tzOffsetMinutes(tz, new Date(guess));
  let t = guess - first * MINUTE;
  const second_ = tzOffsetMinutes(tz, new Date(t));
  if (second_ !== first) t = guess - second_ * MINUTE;
  return new Date(t);
}

/** 用墙上时间造一个本机 Date：getHours()、getMinutes() 读出来正好是这个墙上时间。给钟面用。 */
export function localDateFromWall(w) {
  return new Date(w.year, w.month - 1, w.day, w.hour, w.minute, w.second || 0, w.ms || 0);
}

/** 按经度粗估时区偏移（分钟），只在拿不到真实时区时兜底。 */
export function offsetFromLongitude(lon) {
  return Math.round(lon / 15) * 60;
}

/**
 * 解析 URL 里的 ?time=。
 * '2026-11-02T22:00'、'2026-11-02 22:00:30' → 小镇所在城市的墙上时间；
 * '22:00' → 今天的这个时刻；带 Z 或 +08:00 的 → 绝对时刻。认不出来返回 null。
 */
export function parseTimeParam(text) {
  if (text == null) return null;
  const s = String(text).trim();
  if (!s) return null;
  if (/\d{4}-\d{2}-\d{2}T/.test(s) && /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(s)) {
    const t = Date.parse(s);
    return Number.isFinite(t) ? { instant: new Date(t) } : null;
  }
  let m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2})(?::(\d{2}))?(?::(\d{2}))?)?$/);
  if (m) {
    const wall = { year: +m[1], month: +m[2], day: +m[3], hour: +(m[4] || 0), minute: +(m[5] || 0), second: +(m[6] || 0) };
    if (wall.month < 1 || wall.month > 12 || wall.day < 1 || wall.day > 31 || wall.hour > 23 || wall.minute > 59 || wall.second > 59) return null;
    return { wall };
  }
  m = s.match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?$/);
  if (m && +m[1] <= 23 && +m[2] <= 59) return { timeOfDay: { hour: +m[1], minute: +m[2], second: +(m[3] || 0) } };
  return null;
}

// ---------- 太阳：NOAA 太阳位置算法 ----------

export function julianDay(date) {
  return date.getTime() / 86_400_000 + 2440587.5;
}

/** NOAA 的大气折射修正（度），输入是几何高度角（度）。 */
function noaaRefraction(elevDeg) {
  if (elevDeg > 85) return 0;
  const te = Math.tan(elevDeg * RAD);
  let arcsec;
  if (elevDeg > 5) arcsec = 58.1 / te - 0.07 / te ** 3 + 0.000086 / te ** 5;
  else if (elevDeg > -0.575) arcsec = 1735 + elevDeg * (-518.2 + elevDeg * (103.4 + elevDeg * (-12.79 + elevDeg * 0.711)));
  else arcsec = -20.772 / te;
  return arcsec / 3600;
}

/**
 * 太阳位置（NOAA General Solar Position Calculations，精度约 0.01°）。
 * 返回 elevation（含大气折射，渲染用）、geometricElevation（不含折射，算日出日落用）、
 * azimuth（正北起顺时针）、declination（赤纬），都是弧度；eqTime 是时差（分钟）。
 */
export function sunPosition(date, lat, lon) {
  const T = (julianDay(date) - 2451545) / 36525;
  const L0 = mod(280.46646 + T * (36000.76983 + T * 0.0003032), 360);
  const M = 357.52911 + T * (35999.05029 - 0.0001537 * T);
  const e = 0.016708634 - T * (0.000042037 + 0.0000001267 * T);
  const Mr = M * RAD;
  const C = Math.sin(Mr) * (1.914602 - T * (0.004817 + 0.000014 * T))
    + Math.sin(2 * Mr) * (0.019993 - 0.000101 * T)
    + Math.sin(3 * Mr) * 0.000289;
  const omega = (125.04 - 1934.136 * T) * RAD;
  const lambda = (L0 + C - 0.00569 - 0.00478 * Math.sin(omega)) * RAD;
  const eps0 = 23 + (26 + (21.448 - T * (46.815 + T * (0.00059 - T * 0.001813))) / 60) / 60;
  const eps = (eps0 + 0.00256 * Math.cos(omega)) * RAD;
  const decl = Math.asin(Math.sin(eps) * Math.sin(lambda));
  const y = Math.tan(eps / 2) ** 2;
  const L0r = L0 * RAD;
  const eqTime = 4 * DEG * (y * Math.sin(2 * L0r) - 2 * e * Math.sin(Mr) + 4 * e * y * Math.sin(Mr) * Math.cos(2 * L0r)
    - 0.5 * y * y * Math.sin(4 * L0r) - 1.25 * e * e * Math.sin(2 * Mr));

  const utcMinutes = mod(date.getTime() / MINUTE, 1440);
  const trueSolar = mod(utcMinutes + eqTime + 4 * lon, 1440);
  let ha = trueSolar / 4 - 180; // 时角（度）
  if (ha < -180) ha += 360;

  const phi = lat * RAD;
  const cosZen = clamp(Math.sin(phi) * Math.sin(decl) + Math.cos(phi) * Math.cos(decl) * Math.cos(ha * RAD), -1, 1);
  const zen = Math.acos(cosZen);
  const geomDeg = 90 - zen * DEG;

  let azDeg;
  const denom = Math.cos(phi) * Math.sin(zen);
  if (Math.abs(denom) > 1e-9) {
    const a = Math.acos(clamp((Math.sin(phi) * Math.cos(zen) - Math.sin(decl)) / denom, -1, 1)) * DEG;
    azDeg = ha > 0 ? mod(a + 180, 360) : mod(540 - a, 360);
  } else {
    azDeg = lat > 0 ? 180 : 0; // 天顶或极点附近，方位无意义
  }
  return {
    elevation: (geomDeg + noaaRefraction(geomDeg)) * RAD,
    geometricElevation: geomDeg * RAD,
    azimuth: azDeg * RAD,
    declination: decl,
    eqTime,
  };
}

/**
 * 从 dayStart 起 24 小时内的日出、日落（太阳中心几何高度 -0.833°，已含折射和视半径）。
 * 极昼极夜时对应的值是 null，polar 给出 'day' 或 'night'。
 */
export function sunTimes(dayStart, lat, lon) {
  const h0 = -0.833;
  const f = (t) => sunPosition(new Date(t), lat, lon).geometricElevation * DEG - h0;
  const start = dayStart.getTime();
  const step = 10 * MINUTE;
  let sunrise = null;
  let sunset = null;
  let t0 = start;
  let v0 = f(t0);
  const first = v0;
  for (let i = 1; i <= 144; i++) {
    const t1 = start + i * step;
    const v1 = f(t1);
    if (sunrise == null && v0 < 0 && v1 >= 0) sunrise = new Date(bisect(f, t0, t1));
    if (sunset == null && v0 >= 0 && v1 < 0) sunset = new Date(bisect(f, t0, t1));
    t0 = t1;
    v0 = v1;
  }
  const polar = sunrise == null && sunset == null ? (first >= 0 ? 'day' : 'night') : null;
  return { sunrise, sunset, polar };
}

function bisect(f, a, b) {
  let fa = f(a);
  for (let i = 0; i < 14; i++) {
    const m = (a + b) / 2;
    const fm = f(m);
    if ((fa < 0) === (fm < 0)) {
      a = m;
      fa = fm;
    } else {
      b = m;
    }
  }
  return (a + b) / 2;
}

/** 太阳高度角（弧度）→ 0..1 的亮度：民用晨昏蒙影以下是 0，高过 14° 是 1，中间平滑过渡。 */
export function daylightFromElevation(elevation) {
  return smoothstep(-8, 14, elevation * DEG);
}

// ---------- 月亮（低精度星历，误差约 1°，够画画用） ----------

const J1970 = 2440588;
const J2000 = 2451545;
const OBLIQUITY = RAD * 23.4397;

function daysSinceJ2000(date) {
  return date.getTime() / 86_400_000 - 0.5 + J1970 - J2000;
}
function rightAscension(l, b) {
  return Math.atan2(Math.sin(l) * Math.cos(OBLIQUITY) - Math.tan(b) * Math.sin(OBLIQUITY), Math.cos(l));
}
function declination(l, b) {
  return Math.asin(Math.sin(b) * Math.cos(OBLIQUITY) + Math.cos(b) * Math.sin(OBLIQUITY) * Math.sin(l));
}
function siderealTime(d, lw) {
  return RAD * (280.16 + 360.9856235 * d) - lw;
}
function lowPrecisionSun(d) {
  const M = RAD * (357.5291 + 0.98560028 * d);
  const C = RAD * (1.9148 * Math.sin(M) + 0.02 * Math.sin(2 * M) + 0.0003 * Math.sin(3 * M));
  const L = M + C + RAD * 102.9372 + Math.PI;
  return { ra: rightAscension(L, 0), dec: declination(L, 0) };
}
function moonCoords(d) {
  const L = RAD * (218.316 + 13.176396 * d);
  const M = RAD * (134.963 + 13.064993 * d);
  const F = RAD * (93.272 + 13.229350 * d);
  const l = L + RAD * 6.289 * Math.sin(M);
  const b = RAD * 5.128 * Math.sin(F);
  return { ra: rightAscension(l, b), dec: declination(l, b), dist: 385001 - 20905 * Math.cos(M) };
}
function smallRefraction(h) {
  const x = Math.max(h, 0);
  return 0.0002967 / Math.tan(x + 0.00312536 / (x + 0.08901179));
}

/**
 * 月相：phase 0 新月、0.25 上弦、0.5 满月、0.75 下弦；fraction 是被照亮的比例。
 */
export function moonIllumination(date) {
  const d = daysSinceJ2000(date);
  const s = lowPrecisionSun(d);
  const m = moonCoords(d);
  const sunDist = 149598000;
  const phi = Math.acos(clamp(Math.sin(s.dec) * Math.sin(m.dec) + Math.cos(s.dec) * Math.cos(m.dec) * Math.cos(s.ra - m.ra), -1, 1));
  const inc = Math.atan2(sunDist * Math.sin(phi), m.dist - sunDist * Math.cos(phi));
  const angle = Math.atan2(Math.cos(s.dec) * Math.sin(s.ra - m.ra),
    Math.sin(s.dec) * Math.cos(m.dec) - Math.cos(s.dec) * Math.sin(m.dec) * Math.cos(s.ra - m.ra));
  return { fraction: (1 + Math.cos(inc)) / 2, phase: 0.5 + (0.5 * inc * (angle < 0 ? -1 : 1)) / Math.PI };
}

/** 月亮位置（含地平视差和折射的近似修正）和月相。 */
export function moonPosition(date, lat, lon) {
  const d = daysSinceJ2000(date);
  const c = moonCoords(d);
  const phi = lat * RAD;
  const H = siderealTime(d, -lon * RAD) - c.ra;
  let h = Math.asin(clamp(Math.sin(phi) * Math.sin(c.dec) + Math.cos(phi) * Math.cos(c.dec) * Math.cos(H), -1, 1));
  h -= Math.asin(clamp((6378.14 / c.dist) * Math.cos(h), -1, 1)); // 地平视差：站在地面上看，月亮比地心看到的低一点
  h += smallRefraction(h);
  const fromSouth = Math.atan2(Math.sin(H), Math.cos(H) * Math.sin(phi) - Math.tan(c.dec) * Math.cos(phi));
  const illum = moonIllumination(date);
  return { elevation: h, azimuth: mod(fromSouth + Math.PI, 2 * Math.PI), phase: illum.phase, fraction: illum.fraction };
}

export function moonPhaseName(phase) {
  const p = mod(phase, 1);
  if (p < 0.03 || p >= 0.97) return '新月';
  if (p < 0.22) return '蛾眉月';
  if (p < 0.28) return '上弦月';
  if (p < 0.47) return '盈凸月';
  if (p < 0.53) return '满月';
  if (p < 0.72) return '亏凸月';
  if (p < 0.78) return '下弦月';
  return '残月';
}

// ---------- 季节 ----------

const NORTH_SEASONS = ['winter', 'winter', 'spring', 'spring', 'spring', 'summer', 'summer', 'summer', 'autumn', 'autumn', 'autumn', 'winter'];
const FLIP_SEASON = { winter: 'summer', summer: 'winter', spring: 'autumn', autumn: 'spring' };
export const SEASON_LABELS = { spring: '春', summer: '夏', autumn: '秋', winter: '冬' };

/** 气象季节：北半球 3–5 月春、6–8 月夏、9–11 月秋、12–2 月冬，南半球反过来。month 是 1..12。 */
export function seasonOf(month, lat = 0) {
  const s = NORTH_SEASONS[mod(Math.round(month) - 1, 12)];
  return lat < 0 ? FLIP_SEASON[s] : s;
}

// ---------- 天气 ----------

export const WEATHER_KINDS = ['clear', 'partly', 'cloudy', 'fog', 'drizzle', 'rain', 'heavy_rain', 'snow', 'heavy_snow', 'thunder'];
export const WEATHER_LABELS = {
  clear: '晴', partly: '少云', cloudy: '多云', fog: '雾', drizzle: '毛毛雨',
  rain: '雨', heavy_rain: '大雨', snow: '雪', heavy_snow: '大雪', thunder: '雷暴',
};
/** 手动选天气时的默认强度。 */
export const DEFAULT_INTENSITY = {
  clear: 0, partly: 0.5, cloudy: 0.8, fog: 0.7, drizzle: 0.4,
  rain: 0.65, heavy_rain: 0.9, snow: 0.6, heavy_snow: 0.9, thunder: 0.85,
};

// WMO 天气代码 → [weather, intensity, 中文说明]。分类按规格书：0/1 晴，2 少云，3 阴，45/48 雾，
// 51–57 毛毛雨，61/63/80/81 雨，65/82 大雨，66/67 冻雨按雨，71/73/77/85 雪，75/86 大雪，95/96/99 雷暴。
const WMO = {
  0: ['clear', 0, '晴'], 1: ['clear', 0.15, '晴'],
  2: ['partly', 0.5, '少云'], 3: ['cloudy', 0.85, '阴'],
  45: ['fog', 0.6, '雾'], 48: ['fog', 0.8, '雾凇'],
  51: ['drizzle', 0.3, '小毛毛雨'], 53: ['drizzle', 0.55, '毛毛雨'], 55: ['drizzle', 0.8, '大毛毛雨'],
  56: ['drizzle', 0.45, '冻毛毛雨'], 57: ['drizzle', 0.8, '冻毛毛雨'],
  61: ['rain', 0.35, '小雨'], 63: ['rain', 0.65, '中雨'], 65: ['heavy_rain', 0.85, '大雨'],
  66: ['rain', 0.5, '冻雨'], 67: ['rain', 0.85, '冻雨'],
  71: ['snow', 0.35, '小雪'], 73: ['snow', 0.65, '中雪'], 75: ['heavy_snow', 0.85, '大雪'],
  77: ['snow', 0.3, '米雪'],
  80: ['rain', 0.45, '小阵雨'], 81: ['rain', 0.75, '阵雨'], 82: ['heavy_rain', 1, '强阵雨'],
  85: ['snow', 0.55, '阵雪'], 86: ['heavy_snow', 1, '强阵雪'],
  95: ['thunder', 0.7, '雷暴'], 96: ['thunder', 0.85, '雷暴伴冰雹'], 99: ['thunder', 1, '强雷暴伴冰雹'],
};

/**
 * WMO 天气代码 → {weather, intensity, label}。
 * 晴、少云、阴三类在有云量（0–100）时用云量微调强度；未知代码按多云处理；没有代码按晴、强度 0。
 */
export function weatherFromWmo(code, { cloudCover = null } = {}) {
  const c = toNumber(code);
  if (c == null) return { weather: 'clear', intensity: 0, label: null };
  const hit = WMO[c];
  if (!hit) return { weather: 'cloudy', intensity: 0.5, label: '多云' };
  let [weather, intensity, label] = hit;
  const cc = toNumber(cloudCover);
  if (cc != null) {
    const f = clamp(cc / 100);
    if (weather === 'clear') intensity = Math.min(0.3, f);
    else if (weather === 'partly') intensity = clamp(f, 0.3, 0.8);
    else if (weather === 'cloudy') intensity = clamp(f, 0.6, 1);
  }
  return { weather, intensity: round2(intensity), label };
}

const WEATHER_ALIASES = {
  live: 'live', auto: 'live', real: 'live', '实时': 'live',
  clear: 'clear', sunny: 'clear', sun: 'clear', '晴': 'clear',
  partly: 'partly', partly_cloudy: 'partly', '少云': 'partly',
  cloudy: 'cloudy', overcast: 'cloudy', clouds: 'cloudy', '多云': 'cloudy', '阴': 'cloudy',
  fog: 'fog', mist: 'fog', '雾': 'fog',
  drizzle: 'drizzle', '毛毛雨': 'drizzle',
  rain: 'rain', rainy: 'rain', '雨': 'rain',
  heavy_rain: 'heavy_rain', heavyrain: 'heavy_rain', downpour: 'heavy_rain', '大雨': 'heavy_rain',
  snow: 'snow', snowy: 'snow', '雪': 'snow',
  heavy_snow: 'heavy_snow', heavysnow: 'heavy_snow', blizzard: 'heavy_snow', '大雪': 'heavy_snow',
  thunder: 'thunder', thunderstorm: 'thunder', storm: 'thunder', '雷暴': 'thunder',
};
/** URL 或存档里的天气名 → 'live' 或 WEATHER_KINDS 之一，认不出来返回 null。 */
export function normalizeWeatherName(name) {
  if (name == null) return null;
  const key = String(name).trim().toLowerCase().replace(/[-\s]+/g, '_');
  return WEATHER_ALIASES[key] || null;
}

export function forecastUrl(lat, lon) {
  return `https://api.open-meteo.com/v1/forecast?latitude=${lat}&longitude=${lon}`
    + '&current=temperature_2m,weather_code,wind_speed_10m,wind_direction_10m,is_day,precipitation,snowfall,cloud_cover&timezone=auto';
}

export function geocodeUrl(name) {
  return `https://geocoding-api.open-meteo.com/v1/search?name=${encodeURIComponent(name)}&count=5&language=zh&format=json`;
}

/** Open-Meteo 的 forecast 响应 → 小镇用的天气对象。格式不对就抛错。 */
export function parseForecast(json, fetchedAt = Date.now()) {
  const c = json && json.current;
  if (!c || toNumber(c.weather_code) == null) throw new Error('天气数据格式不对');
  const units = (json && json.current_units) || {};
  let wind = toNumber(c.wind_speed_10m);
  if (wind != null) {
    const unit = String(units.wind_speed_10m || 'km/h').toLowerCase();
    if (unit.includes('km')) wind /= 3.6;
    else if (unit.includes('mp')) wind *= 0.44704;
    else if (unit.includes('kn')) wind *= 0.514444;
  }
  const mapped = weatherFromWmo(c.weather_code, { cloudCover: c.cloud_cover });
  return {
    code: toNumber(c.weather_code),
    weather: mapped.weather,
    intensity: mapped.intensity,
    label: mapped.label,
    temperature: toNumber(c.temperature_2m),
    wind: { speed: wind == null ? 0 : round1(wind), dir: toNumber(c.wind_direction_10m) ?? 0 },
    isDay: c.is_day == null ? null : c.is_day === 1,
    cloudCover: toNumber(c.cloud_cover),
    precipitation: toNumber(c.precipitation),
    snowfall: toNumber(c.snowfall),
    timezone: typeof json.timezone === 'string' ? json.timezone : null,
    utcOffsetSeconds: toNumber(json.utc_offset_seconds),
    observedAt: typeof c.time === 'string' ? c.time : null,
    fetchedAt,
  };
}

async function getJson(url, { fetchImpl = globalThis.fetch, timeoutMs = 10_000 } = {}) {
  if (typeof fetchImpl !== 'function') throw new Error('没有可用的网络请求');
  const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
  try {
    const res = await fetchImpl(url, ctrl ? { signal: ctrl.signal } : undefined);
    if (!res || !res.ok) throw new Error(`请求失败（${res ? res.status : '无响应'}）`);
    return await res.json();
  } catch (err) {
    if (err && err.name === 'AbortError') throw new Error('请求超时');
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/** 取当前天气（Open-Meteo）。失败时抛错，由调用方决定保留旧结果。 */
export async function fetchWeather(lat, lon, opts = {}) {
  return parseForecast(await getJson(forecastUrl(lat, lon), opts));
}

/** Open-Meteo 地理编码响应 → [{name, admin1, country, lat, lon, tz}]，坐标保留 2 位小数。 */
export function parseGeocode(json) {
  const list = (json && Array.isArray(json.results)) ? json.results : [];
  return list
    .filter((r) => toNumber(r.latitude) != null && toNumber(r.longitude) != null && r.name)
    .map((r) => ({
      name: String(r.name),
      admin1: r.admin1 ? String(r.admin1) : '',
      country: r.country ? String(r.country) : '',
      lat: round2(r.latitude),
      lon: round2(r.longitude),
      tz: isValidTimeZone(r.timezone) ? r.timezone : null,
    }));
}

/** 按名字搜城市。 */
export async function searchCity(name, opts = {}) {
  const q = String(name || '').trim();
  if (!q) return [];
  return parseGeocode(await getJson(geocodeUrl(q), opts));
}

// ---------- 默认城市 ----------

export const CITY_BY_TZ = {
  'Asia/Shanghai': { name: '北京', lat: 39.9, lon: 116.4 },
  'Asia/Chongqing': { name: '重庆', lat: 29.56, lon: 106.55 },
  'Asia/Harbin': { name: '哈尔滨', lat: 45.8, lon: 126.53 },
  'Asia/Urumqi': { name: '乌鲁木齐', lat: 43.83, lon: 87.62 },
  'Asia/Hong_Kong': { name: '香港', lat: 22.32, lon: 114.17 },
  'Asia/Macau': { name: '澳门', lat: 22.2, lon: 113.54 },
  'Asia/Taipei': { name: '台北', lat: 25.03, lon: 121.57 },
  'Asia/Tokyo': { name: '东京', lat: 35.68, lon: 139.69 },
  'Asia/Seoul': { name: '首尔', lat: 37.57, lon: 126.98 },
  'Asia/Singapore': { name: '新加坡', lat: 1.35, lon: 103.82 },
  'America/Los_Angeles': { name: '洛杉矶', lat: 34.05, lon: -118.24 },
  'America/Vancouver': { name: '温哥华', lat: 49.28, lon: -123.12 },
  'America/Halifax': { name: '哈利法克斯', lat: 44.65, lon: -63.57 },
  'America/New_York': { name: '纽约', lat: 40.71, lon: -74.01 },
  'America/Toronto': { name: '多伦多', lat: 43.65, lon: -79.38 },
  'America/Chicago': { name: '芝加哥', lat: 41.88, lon: -87.63 },
  'America/Denver': { name: '丹佛', lat: 39.74, lon: -104.99 },
  'Europe/London': { name: '伦敦', lat: 51.51, lon: -0.13 },
  'Europe/Paris': { name: '巴黎', lat: 48.86, lon: 2.35 },
  'Europe/Berlin': { name: '柏林', lat: 52.52, lon: 13.4 },
  'Australia/Sydney': { name: '悉尼', lat: -33.87, lon: 151.21 },
};
export const FALLBACK_TZ = 'Asia/Shanghai';

/** 按浏览器时区猜默认城市，未知时区 → 北京。 */
export function defaultCity(timeZone) {
  const hit = CITY_BY_TZ[timeZone];
  if (hit) return { ...hit, tz: timeZone };
  return { ...CITY_BY_TZ[FALLBACK_TZ], tz: FALLBACK_TZ };
}

/** 坐标附近（约 0.6° 内）有没有表里的城市，有就返回带时区的城市。 */
export function nearestKnownCity(lat, lon) {
  let best = null;
  for (const [tz, c] of Object.entries(CITY_BY_TZ)) {
    const d = Math.hypot(c.lat - lat, (c.lon - lon) * Math.cos(lat * RAD));
    if (d < 0.6 && (!best || d < best.d)) best = { ...c, tz, d };
  }
  if (!best) return null;
  const { d, ...city } = best;
  return city;
}

export function formatCoord(lat, lon) {
  const a = `${Math.abs(lat).toFixed(2)}°${lat >= 0 ? 'N' : 'S'}`;
  const b = `${Math.abs(lon).toFixed(2)}°${lon >= 0 ? 'E' : 'W'}`;
  return `${a} ${b}`;
}

function sanitizeLocation(x) {
  if (!x || typeof x !== 'object') return null;
  const lat = toNumber(x.lat);
  const lon = toNumber(x.lon);
  if (lat == null || lon == null || Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
  return {
    name: typeof x.name === 'string' && x.name.trim() ? x.name.trim().slice(0, 40) : formatCoord(lat, lon),
    lat: round2(lat),
    lon: round2(lon),
    tz: isValidTimeZone(x.tz) ? x.tz : null,
    source: typeof x.source === 'string' ? x.source : 'saved',
  };
}

function sanitizeOverride(x) {
  if (!x || typeof x !== 'object') return null;
  const weather = normalizeWeatherName(x.weather);
  if (!weather) return null;
  const intensity = toNumber(x.intensity);
  return { weather, intensity: intensity == null ? (DEFAULT_INTENSITY[weather] ?? 0.7) : clamp(intensity) };
}

// ---------- 把时间、位置、天气拼起来 ----------

/**
 * 小镇的“天空”：当前时刻（实时 / 自选时刻 / 加速）、位置、实时天气和手动覆盖。
 *
 * params 读 time、speed、weather、intensity、lat、lon（URL 参数只在本次打开有效，不写进存档）。
 * 界面里改的位置和天气覆盖会存进 localStorage。
 */
export function createSky({
  params = null,
  storage = defaultStorage(),
  fetchImpl = typeof fetch === 'function' ? fetch.bind(globalThis) : null,
  geolocation = typeof navigator !== 'undefined' ? navigator.geolocation : null,
  timeZone = systemTimeZone(),
  now = () => Date.now(),
  timers = globalThis,
} = {}) {
  const browserTz = isValidTimeZone(timeZone) ? timeZone : FALLBACK_TZ;
  const get = (k) => (params && typeof params.get === 'function' ? params.get(k) : null);
  const listeners = new Set();
  const changed = (what) => {
    for (const fn of listeners) fn(what);
  };

  // 位置：URL > 存档 > 按时区猜
  let location;
  const urlLat = toNumber(get('lat'));
  const urlLon = toNumber(get('lon'));
  if (urlLat != null && urlLon != null && Math.abs(urlLat) <= 90 && Math.abs(urlLon) <= 180) {
    const known = nearestKnownCity(urlLat, urlLon);
    location = { name: known ? known.name : formatCoord(urlLat, urlLon), lat: round2(urlLat), lon: round2(urlLon), tz: known ? known.tz : null, source: 'url' };
  } else {
    const saved = sanitizeLocation(storageGet('location', null, storage));
    location = saved || { ...defaultCity(browserTz), source: 'default' };
  }

  // 天气覆盖：URL > 存档 > 实时
  let override = sanitizeOverride(storageGet('weather', null, storage)) || { weather: 'live', intensity: 0.7 };
  const urlWeather = normalizeWeatherName(get('weather'));
  const urlIntensity = toNumber(get('intensity'));
  if (urlWeather) {
    override = {
      weather: urlWeather,
      intensity: urlIntensity != null ? clamp(urlIntensity) : (urlWeather === 'live' ? override.intensity : DEFAULT_INTENSITY[urlWeather]),
    };
  } else if (urlIntensity != null && override.weather !== 'live') {
    override = { ...override, intensity: clamp(urlIntensity) };
  }

  // 实时天气：先用缓存开场（同一地点、6 小时内）
  let live = null;
  let weatherError = null;
  let inflight = null;
  let timer = null;
  let retryTimer = null;
  let failures = 0; // 连续失败次数：失败后 1、2、4… 分钟重试，最长 10 分钟
  const cached = storageGet('weather-cache', null, storage);
  if (cached && cached.forLat === location.lat && cached.forLon === location.lon
      && toNumber(cached.fetchedAt) != null && now() - cached.fetchedAt < WEATHER_CACHE_MAX_AGE && cached.weather) {
    live = { ...cached, fromCache: true };
  }

  function zone() {
    if (location.tz && isValidTimeZone(location.tz)) return location.tz;
    if (live && live.forLat === location.lat && live.forLon === location.lon) {
      if (isValidTimeZone(live.timezone)) return live.timezone;
      if (toNumber(live.utcOffsetSeconds) != null) return Math.round(live.utcOffsetSeconds / 60);
    }
    const est = offsetFromLongitude(location.lon);
    const machine = -new Date(now()).getTimezoneOffset();
    return Math.abs(est - machine) <= 90 ? browserTz : est;
  }

  // 时间：live 实时；custom 定在某个墙上时间；fast 从 anchor 起按 speed 倍速走
  let time = { mode: 'live', speed: 1 };
  {
    const parsed = parseTimeParam(get('time'));
    const speed = toNumber(get('speed'));
    let start = null;
    if (parsed) {
      if (parsed.instant) start = parsed.instant;
      else if (parsed.wall) start = instantFromWall(parsed.wall, zone());
      else if (parsed.timeOfDay) {
        const w = wallClock(new Date(now()), zone());
        start = instantFromWall({ year: w.year, month: w.month, day: w.day, ...parsed.timeOfDay }, zone());
      }
    }
    if (speed != null && speed > 0 && (speed !== 1 || start)) {
      time = { mode: 'fast', anchor: (start || new Date(now())).getTime(), anchorReal: now(), speed: clamp(speed, 0.1, 3600) };
    } else if (start) {
      time = { mode: 'custom', wall: stripMs(wallClock(start, zone())), speed: 60 };
    }
  }

  function stripMs(w) {
    return { year: w.year, month: w.month, day: w.day, hour: w.hour, minute: w.minute, second: w.second };
  }

  function instant() {
    if (time.mode === 'custom') return instantFromWall(time.wall, zone());
    if (time.mode === 'fast') return new Date(time.anchor + (now() - time.anchorReal) * time.speed);
    return new Date(now());
  }

  function effectiveWeather() {
    const base = live
      ? { weather: live.weather, intensity: live.intensity, wind: { ...live.wind }, temperature: live.temperature, label: live.label }
      : { weather: 'clear', intensity: 0, wind: { speed: 2, dir: 270 }, temperature: null, label: null };
    if (override.weather === 'live') return { ...base, manual: false };
    const kind = override.weather;
    const intensity = clamp(override.intensity);
    const wind = { ...base.wind };
    // 手动选了大风大雨时，让雨雪斜一点，看得出风
    const gust = { thunder: 1, heavy_rain: 0.8, heavy_snow: 0.6, rain: 0.4, snow: 0.3 }[kind] || 0;
    if (gust) wind.speed = Math.max(wind.speed || 0, round1(2 + 8 * gust * intensity));
    return { weather: kind, intensity, wind, temperature: base.temperature, label: WEATHER_LABELS[kind], manual: true };
  }

  const sunTimesCache = { key: null, value: null };
  function sunTimesFor(w, z) {
    const key = `${w.year}-${w.month}-${w.day}|${location.lat},${location.lon}|${z}`;
    if (sunTimesCache.key !== key) {
      const dayStart = instantFromWall({ year: w.year, month: w.month, day: w.day, hour: 0, minute: 0, second: 0 }, z);
      const t = sunTimes(dayStart, location.lat, location.lon);
      sunTimesCache.key = key;
      sunTimesCache.value = {
        sunrise: t.sunrise ? wallClock(t.sunrise, z) : null,
        sunset: t.sunset ? wallClock(t.sunset, z) : null,
        polar: t.polar,
      };
    }
    return sunTimesCache.value;
  }

  /** 给 town.setEnvironment() 的 env（字段见规格书第 4 节）。 */
  function environment() {
    const at = instant();
    const z = zone();
    const w = wallClock(at, z);
    const sun = sunPosition(at, location.lat, location.lon);
    const moon = moonPosition(at, location.lat, location.lon);
    const eff = effectiveWeather();
    return {
      date: localDateFromWall(w), // 钟面时刻：小镇所在城市的墙上时间，用 getHours() 等本地方法读
      sun: { elevation: sun.elevation, azimuth: sun.azimuth },
      moon: { elevation: moon.elevation, azimuth: moon.azimuth, phase: moon.phase },
      daylight: daylightFromElevation(sun.elevation),
      weather: eff.weather,
      intensity: eff.intensity,
      wind: { speed: eff.wind.speed, dir: eff.wind.dir },
      temperature: eff.temperature,
      season: seasonOf(w.month, location.lat),
    };
  }

  /** HUD 要的全部信息。 */
  function info() {
    const at = instant();
    const z = zone();
    const w = wallClock(at, z);
    const sun = sunPosition(at, location.lat, location.lon);
    const moon = moonPosition(at, location.lat, location.lon);
    const machineNow = new Date(now());
    return {
      instant: at,
      wall: w,
      zone: z,
      zoneName: typeof z === 'string' ? z : `UTC${z >= 0 ? '+' : '-'}${Math.floor(Math.abs(z) / 60)}${Math.abs(z) % 60 ? `:${String(Math.abs(z) % 60).padStart(2, '0')}` : ''}`,
      sameZoneAsMachine: w.offset === -at.getTimezoneOffset(),
      machine: { hour: machineNow.getHours(), minute: machineNow.getMinutes() },
      location: { ...location },
      time: { ...time },
      override: { ...override },
      weather: effectiveWeather(),
      live: live ? { ...live } : null,
      weatherError,
      weatherLoading: !!inflight,
      sun: { elevation: sun.elevation, azimuth: sun.azimuth },
      daylight: daylightFromElevation(sun.elevation),
      moon: { elevation: moon.elevation, phase: moon.phase, fraction: moon.fraction, name: moonPhaseName(moon.phase) },
      sunTimes: sunTimesFor(w, z),
      season: seasonOf(w.month, location.lat),
    };
  }

  function persistLocation() {
    storageSet('location', { name: location.name, lat: location.lat, lon: location.lon, tz: location.tz, source: location.source }, storage);
  }

  async function refreshWeather() {
    if (inflight) return inflight;
    const target = { lat: location.lat, lon: location.lon };
    inflight = (async () => {
      try {
        const result = await fetchWeather(target.lat, target.lon, { fetchImpl });
        if (target.lat !== location.lat || target.lon !== location.lon) return; // 请求途中换了位置，丢掉
        live = { ...result, forLat: target.lat, forLon: target.lon };
        weatherError = null;
        failures = 0;
        if (!location.tz && isValidTimeZone(result.timezone)) {
          location = { ...location, tz: result.timezone };
          if (location.source === 'search' || location.source === 'geo' || location.source === 'saved') persistLocation();
        }
        storageSet('weather-cache', live, storage);
      } catch (err) {
        if (target.lat === location.lat && target.lon === location.lon) {
          weatherError = (err && err.message) || '天气暂时取不到';
          failures++;
          if (timer && !retryTimer) {
            const wait = Math.min(WEATHER_REFRESH_MS, MINUTE * 2 ** (failures - 1));
            retryTimer = timers.setTimeout(() => {
              retryTimer = null;
              refreshWeather();
            }, wait);
          }
        }
      } finally {
        inflight = null;
        changed('weather');
      }
    })();
    changed('weather');
    return inflight;
  }

  function setLocation(loc, { persist = true } = {}) {
    const clean = sanitizeLocation(loc);
    if (!clean) throw new Error('坐标不对');
    location = { ...clean, source: loc.source || 'search' };
    if (persist) persistLocation();
    live = null;
    weatherError = null;
    const c = storageGet('weather-cache', null, storage);
    if (c && c.forLat === location.lat && c.forLon === location.lon && now() - c.fetchedAt < WEATHER_CACHE_MAX_AGE) live = { ...c, fromCache: true };
    changed('location');
    refreshWeather();
    return { ...location };
  }

  function resetLocation() {
    storageSet('location', null, storage);
    return setLocation({ ...defaultCity(browserTz), source: 'default' }, { persist: false });
  }

  function locate() {
    return new Promise((resolve, reject) => {
      if (!geolocation || typeof geolocation.getCurrentPosition !== 'function') {
        reject(new Error('这个浏览器不支持定位'));
        return;
      }
      geolocation.getCurrentPosition(
        (pos) => {
          try {
            resolve(setLocation({ name: '我的位置', lat: pos.coords.latitude, lon: pos.coords.longitude, tz: browserTz, source: 'geo' }));
          } catch (err) {
            reject(err);
          }
        },
        (err) => {
          const msg = err && err.code === 1 ? '没有定位权限' : err && err.code === 3 ? '定位超时' : '暂时定位不到';
          reject(new Error(msg));
        },
        { timeout: 12_000, maximumAge: 10 * MINUTE },
      );
    });
  }

  function setWeather(kind, intensity) {
    const k = normalizeWeatherName(kind);
    if (!k) return;
    const i = toNumber(intensity);
    override = { weather: k, intensity: i != null ? clamp(i) : (k === 'live' ? override.intensity : DEFAULT_INTENSITY[k]) };
    storageSet('weather', override, storage);
    changed('weather');
  }

  function setIntensity(x) {
    const i = toNumber(x);
    if (i == null) return;
    override = { ...override, intensity: clamp(i) };
    storageSet('weather', override, storage);
    changed('weather');
  }

  function setTimeMode(mode) {
    const at = instant();
    if (mode === 'live') time = { mode: 'live', speed: time.speed };
    else if (mode === 'custom') time = { mode: 'custom', wall: stripMs(wallClock(at, zone())), speed: time.speed };
    else if (mode === 'fast') time = { mode: 'fast', anchor: at.getTime(), anchorReal: now(), speed: time.speed > 1 ? time.speed : 60 };
    else return;
    changed('time');
  }

  function setSpeed(speed) {
    const s = toNumber(speed);
    if (s == null || s <= 0) return;
    const at = instant();
    time = { mode: 'fast', anchor: at.getTime(), anchorReal: now(), speed: clamp(s, 0.1, 3600) };
    changed('time');
  }

  /** 把当天的时刻改成 minutes（0..1439）；加速模式下从新时刻接着走。 */
  function setTimeOfDay(minutes) {
    const z = zone();
    const w = wallClock(instant(), z);
    const m = clamp(Math.round(toNumber(minutes) ?? 0), 0, 1439);
    const wall = { year: w.year, month: w.month, day: w.day, hour: Math.floor(m / 60), minute: m % 60, second: 0 };
    if (time.mode === 'fast') time = { ...time, anchor: instantFromWall(wall, z).getTime(), anchorReal: now() };
    else time = { mode: 'custom', wall, speed: time.speed };
    changed('time');
  }

  function start() {
    if (timer) return;
    timer = timers.setInterval(refreshWeather, WEATHER_REFRESH_MS);
    refreshWeather();
  }

  function stop() {
    if (timer) timers.clearInterval(timer);
    if (retryTimer) timers.clearTimeout(retryTimer);
    timer = null;
    retryTimer = null;
  }

  return {
    browserTimeZone: browserTz,
    instant, zone, environment, info,
    setTimeMode, setSpeed, setTimeOfDay,
    setWeather, setIntensity,
    setLocation, resetLocation, locate,
    search: (name) => searchCity(name, { fetchImpl }),
    refreshWeather, start, stop,
    onChange(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
}
