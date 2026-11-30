/**
 * hud/pair.js —— 配对这个浏览器（系统弹窗里的 6 位数换 HttpOnly cookie），几处共用的一套。
 *
 * 流程只有两步，接口是对话亭那两条：POST /api/chat/pair/start（屏幕上弹出系统窗口显示配对码）、
 * POST /api/chat/pair/finish {code}。指挥室、审批台、轨道岛都走这里，不另写一套。
 *
 * - pairStart(post) / pairFinish(post, code)：只管发请求；post(path, body) 由调用的面板给（各自带令牌、各自报错）。
 * - createPairing(...)：给新面板用的小卡片（要配对时显示，配好了接着做刚才那件事）。
 */

import { esc, icon, str } from './util.js';

export const PAIR_START = '/api/chat/pair/start';
export const PAIR_FINISH = '/api/chat/pair/finish';

export const pairStart = (post) => post(PAIR_START, {});
export const pairFinish = (post, code) => post(PAIR_FINISH, { code: str(code).trim() });

/** 服务器说“要配对”的那种拒绝：403 加 code: need_pairing（老写法只在 error 里写“配对”）。 */
export function isPairError(status, data) {
  if (status !== 403 || !data || typeof data !== 'object') return false;
  return data.code === 'need_pairing' || /配对/.test(str(data.error));
}

/**
 * 一张就地配对的卡片。post(path, body) 发请求；onPaired() 配好以后调一次；onChange() 卡片要重画时调。
 * require(retry)：亮出卡片，配好以后接着做 retry。html(why)：卡片的 HTML（不需要配对时是空字符串）。
 */
export function createPairing({ post, toast = () => {}, onPaired = () => {}, onChange = () => {} }) {
  let need = false;
  let stage = null; // null | 'code'
  let retry = null;
  let busy = false;

  function html(why = '回答红线问题、否决、留话、暂停、签字都要配对。') {
    if (!need) return '';
    return `<div class="desk-pair ap-pair" data-pair-card>${icon('lock')}<span>这个浏览器还没和小镇配对。${esc(why)}配对码弹在系统窗口里，Claude 拿不到，所以只有你能点。</span>
      ${stage === 'code'
    ? `<input class="desk-pair-code" data-pair-code inputmode="numeric" maxlength="6" placeholder="6 位配对码" aria-label="配对码" autocomplete="off"><button type="button" class="btn todo-send" data-pair-go${busy ? ' disabled' : ''}>配对</button><button type="button" class="btn ghost" data-pair-start>重新弹配对码</button>`
    : `<button type="button" class="btn todo-send" data-pair-start${busy ? ' disabled' : ''}>配对这个浏览器</button>`}
      <button type="button" class="btn ghost" data-pair-cancel>先不配</button></div>`;
  }

  async function start(card) {
    if (busy) return;
    busy = true;
    try {
      await pairStart(post);
      stage = 'code';
      toast('屏幕上弹出了一个系统窗口，把里面的 6 位数输进来');
    } catch (err) {
      toast(`配对窗口没弹出来：${err.message}`);
    }
    busy = false;
    onChange();
    const root = card && card.isConnected ? card.parentNode : document;
    setTimeout(() => (root.querySelector ? root : document).querySelector('[data-pair-code]')?.focus(), 30);
  }

  async function finish(card) {
    const input = (card || document).querySelector('[data-pair-code]');
    const code = str(input && input.value).trim();
    if (!code || busy) return;
    busy = true;
    try {
      await pairFinish(post, code);
      need = false;
      stage = null;
      busy = false;
      toast('这个浏览器配对好了');
      onPaired();
      const again = retry;
      retry = null;
      onChange();
      if (again) again();
      return;
    } catch (err) {
      toast(`配对没成功：${err.message}。过期了就点“重新弹配对码”`);
    }
    busy = false;
    onChange();
  }

  /** 点击：处理了返回 true。 */
  function onClick(target) {
    const card = target.closest('[data-pair-card]');
    if (!card) return false;
    if (target.closest('[data-pair-go]')) finish(card);
    else if (target.closest('[data-pair-start]')) start(card);
    else if (target.closest('[data-pair-cancel]')) {
      need = false;
      stage = null;
      retry = null;
      onChange();
    }
    return true;
  }

  /** 配对码框里按回车。处理了返回 true。 */
  function onKeydown(e) {
    if (e.key !== 'Enter' || !e.target.matches || !e.target.matches('[data-pair-code]')) return false;
    e.preventDefault();
    finish(e.target.closest('[data-pair-card]'));
    return true;
  }

  return {
    html, onClick, onKeydown,
    require(fn) {
      need = true;
      retry = typeof fn === 'function' ? fn : null;
      onChange();
    },
    get needed() { return need; },
    /** 正在输配对码：这时不要重画卡片（会把输了一半的数字冲掉）。 */
    typing: () => need && stage === 'code',
  };
}
