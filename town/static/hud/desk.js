/**
 * hud/desk.js —— 审批台（后端 town/desk.py）：待办抽屉里的接入流程，和每件要你批的事的详情页。
 *
 * - 接入流程：一条协议从打补丁到回卡片的每一步，状态都是服务器按真实文件算的；第一件没做完的是"现在这一步"，后面的点不了。
 * - 详情页：要批的内容（协议、简报、补丁的 diff、卡片）直接摊在这里，不用打开文件；看完在页面上点。
 *   详情带内容的 sha，点的时候原样带回去，内容变过服务器回 409，这里重新读一遍让你再看。
 * - 动作按钮出来 600 毫秒内点不了（和确认卡一样），批准协议、陈述要打编号。
 * - 没配对的浏览器看得到步骤，看不到内容也点不了：在这里配对（配对码弹在系统窗口里）。
 * - 来自服务器的文字一律经过 esc()；Markdown 走 renderMarkdown（先整体转义）；diff 和原文不 redact：批的是什么就显示什么，
 *   看不见的字符服务器已经画成了 ⟨U+202E⟩ 这种记号。
 */

import { esc, icon, arr, obj, str, redact } from './util.js';
import { renderMarkdown } from './markdown.js';
import { pairStart as sendPairStart, pairFinish as sendPairFinish } from './pair.js';

const ARM_MS = 600;
const POLL_MS = 1500;
const STATUS = {
  done: { mark: 'check', label: '做完了' },
  skipped: { mark: 'check', label: '跳过了' },
  todo: { mark: 'hand', label: '等你' },
  waiting: { mark: 'clock', label: '等着' },
  later: { mark: 'lock', label: '还没轮到' },
  problem: { mark: 'warn', label: '有问题' },
};

export function createDesk({ api, toast, getBody, getData, refresh, repaint, openHandover, onPaired }) {
  let detail = null; // {key, view, error, errorOutput, result, busy, typed, answers, choice, text, shut, armed}
  let armTimer = null;
  let pollTimer = null;
  let pairState = null; // null | 'code'

  const isOpen = () => !!detail;

  // ---------- 接入流程（清单里那一段） ----------
  function stepRow(step) {
    const s = STATUS[step.status] || STATUS.problem;
    return `<li class="desk-step" data-status="${esc(step.status)}"${step.current ? ' data-current="1"' : ''}>
      <button type="button" class="desk-step-btn" data-desk-open="${esc(step.key)}">
        <span class="desk-step-mark">${icon(s.mark)}</span>
        <span class="desk-step-main"><b>${esc(redact(str(step.title)))}</b><span class="desk-step-note">${esc(redact(str(step.note)))}</span></span>
        <span class="desk-step-owner">${step.current && step.status === 'todo' ? '<em>去处理</em>' : esc(step.status === 'waiting' ? `${str(step.owner)}` : s.label)}</span>
      </button>
    </li>`;
  }

  function flowCard(flow) {
    const steps = arr(flow.steps).map(obj);
    const pct = flow.total ? Math.round((flow.done / flow.total) * 100) : 0;
    return `<article class="desk-flow">
      <div class="desk-flow-head"><b>${esc(redact(str(flow.title)))}</b><code>${esc(str(flow.protocol))}</code>
        <span class="desk-progress" aria-hidden="true"><i style="width:${pct}%"></i></span><span class="desk-count">${flow.done}/${flow.total}</span></div>
      <ol class="desk-steps">${steps.map(stepRow).join('')}</ol>
    </article>`;
  }

  function pairHtml(deskInfo) {
    if (deskInfo.enabled) return '';
    if (deskInfo.oldServer) return `<div class="todo-stale">${icon('warn')}<span>审批台要重启小镇才有：从程序坞退出 AI小镇 再点开，刷新这一页。对话亭里嵌的终端会停，之后能接着开。</span></div>`;
    if (deskInfo.reason) return `<div class="todo-stale">${icon('lock')}<span>审批台开不了：${esc(redact(str(deskInfo.reason)))}。下面的事只能复制命令到终端做。</span></div>`;
    return `<div class="desk-pair">${icon('lock')}<span>这个浏览器还没配对，看不了内容也点不了。配对码弹在系统窗口里，Claude 拿不到，所以只有你能批。</span>
      ${pairState === 'code'
    ? '<input class="desk-pair-code" inputmode="numeric" maxlength="6" placeholder="6 位配对码" aria-label="配对码"><button type="button" class="btn todo-send" data-desk-pair-go>配对</button>'
    : '<button type="button" class="btn todo-send" data-desk-pair>配对这个浏览器</button>'}
    </div>`;
  }

  /** 清单最上面的一段：配对提示和接入流程。 */
  function sectionHtml() {
    const data = getData();
    if (!data) return '';
    const flows = data.flows.filter((f) => !f.finished);
    const finished = data.flows.filter((f) => f.finished);
    const needPair = !data.desk.enabled && (data.desk.oldServer || flows.length || data.terminal.length);
    let html = needPair ? pairHtml(data.desk) : '';
    if (flows.length) {
      html += `<section class="todo-sec"><h3 class="sec-title">${icon('layers')}接入流程<span class="count" data-hot="1">${flows.length}</span></h3>
        <p class="todo-blurb">一步一步做完，这条协议就交给中台跑了。顺序是定好的，内容都在这里看，不用开文件和终端。</p>
        <div class="todo-list">${flows.map(flowCard).join('')}</div></section>`;
    }
    if (finished.length) {
      html += `<details class="todo-recorded"><summary>${icon('check')}已经接入<span class="count">${finished.length}</span></summary><div class="todo-list">${finished.map(flowCard).join('')}</div></details>`;
    }
    return html;
  }

  // ---------- 详情 ----------
  function blockHtml(block, index) {
    const b = obj(block);
    if (b.type === 'note') return `<div class="todo-line todo-note-line desk-note" data-tone="${esc(str(b.tone))}">${esc(redact(str(b.text)))}</div>`;
    let inner;
    if (b.type === 'md') inner = `<div class="md desk-scroll">${renderMarkdown(str(b.text))}</div>`;
    else if (b.type === 'diff') {
      inner = `<pre class="desk-scroll desk-pre desk-diff">${str(b.text).split('\n').map((line) => {
        const kind = line.startsWith('+++') || line.startsWith('---') ? 'head' : line.startsWith('@@') ? 'hunk' : line[0] === '+' ? 'add' : line[0] === '-' ? 'del' : '';
        return `<span data-k="${kind}">${esc(line)}\n</span>`;
      }).join('')}</pre>`;
    } else inner = `<pre class="desk-scroll desk-pre">${esc(str(b.text))}</pre>`;
    const open = detail.shut.has(index) ? false : (b.open === true || detail.opened.has(index));
    return `<details class="desk-block" data-desk-block="${index}" ${open ? 'open' : ''}><summary>${esc(redact(str(b.title)))}</summary>${inner}</details>`;
  }

  function questionHtml(q) {
    const a = detail.answers[q.n] || {};
    const options = arr(q.options).map(str);
    return `<div class="desk-q" data-desk-q="${q.n}">
      <div class="desk-q-text"><b>${q.n}.</b> ${esc(redact(str(q.question)))}</div>
      ${options.length ? `<div class="todo-picks">${options.map((o, i) => `<button type="button" class="todo-pick${a.choice === o ? ' is-picked' : ''}" data-desk-answer="${i}"><span class="todo-pick-top"><b>${esc(redact(o))}</b></span></button>`).join('')}</div>` : ''}
      ${q.options_text ? `<div class="todo-line"><b>选项</b><span>${esc(redact(str(q.options_text)))}</span></div>` : ''}
      ${q.recommendation ? `<div class="todo-line todo-brief-line"><b>Claude 的建议</b><span>${esc(redact(str(q.recommendation)))}</span></div>` : ''}
      <textarea class="todo-text" rows="2" maxlength="4000" placeholder="${options.length ? '可以再写几句（原样写进简报）' : '写下你的回答（原样写进简报）'}" data-desk-answer-text="${q.n}" aria-label="第 ${q.n} 题的回答">${esc(str(a.text))}</textarea>
    </div>`;
  }

  function optionCards(view) {
    return `<div class="todo-picks desk-options">${arr(view.options_full).map(obj).map((o, i) => `<button type="button" class="todo-pick${o.recommended ? ' is-rec' : ''}${detail.choice === o.label ? ' is-picked' : ''}" data-desk-choice="${i}">
        <span class="todo-pick-top"><b>${esc(redact(str(o.label)))}</b>${o.recommended ? '<em>推荐</em>' : ''}<code>${esc(str(o.sha))}</code></span>
        ${o.effect ? `<span class="todo-pick-effect">${esc(redact(str(o.effect)))}</span>` : ''}
      </button>`).join('')}</div>`;
  }

  function humanForm(view) {
    const options = arr(view.options).map(str);
    return `<div class="desk-q">
      ${options.length ? `<div class="todo-picks">${options.map((o, i) => `<button type="button" class="todo-pick${detail.choice === o ? ' is-picked' : ''}" data-desk-human="${i}"><span class="todo-pick-top"><b>${esc(redact(o))}</b></span></button>`).join('')}</div>` : ''}
      <textarea class="todo-text" rows="3" maxlength="4000" placeholder="写下你的决定（原样存档）" data-desk-free aria-label="你的决定">${esc(detail.text)}</textarea>
    </div>`;
  }

  function handoverHtml(view) {
    const rows = arr(view.sessions).map(obj).map((s, i) => `<div class="desk-session">
        <span><b>${esc(redact(str(s.name)))}</b> <code>${esc(str(s.session8))}</code></span>
        ${s.open_elsewhere ? '<span class="todo-why">这段会话正开着，小镇进不去：到那边说，或者它读了 docs 就知道了</span>'
    : `<button type="button" class="btn ghost" data-desk-say="${i}" data-room="${esc(str(s.room))}">${icon('terminal')}<span>打开它，把这句话打进去</span></button>`}
      </div>`).join('');
    return `<div class="cmd"><code>${esc(redact(str(view.say)))}</code></div>${rows}`;
  }

  function actionsHtml(view) {
    const actions = arr(view.actions).map(obj);
    if (!actions.length) return '';
    const typed = actions.find((a) => a.confirm);
    const notes = actions.filter((a) => a.effect).map((a) => `<div class="todo-line"><b>${esc(str(a.label))}</b><span>${esc(redact(str(a.effect)))}</span></div>`).join('');
    return `<div class="desk-actions-box">
      ${notes}
      ${typed ? `<label class="desk-typed"><span>${esc(redact(str(typed.confirm_label)))}</span><input type="text" autocomplete="off" spellcheck="false" data-desk-typed value="${esc(detail.typed)}"></label>` : ''}
      <div class="todo-actions desk-actions">${actions.map((a, i) => `<button type="button" class="btn ${a.tone === 'ghost' ? 'ghost' : 'todo-send'}" data-desk-act="${i}" disabled>${esc(str(a.label))}</button>`).join('')}</div>
    </div>`;
  }

  function nextHtml() {
    const data = getData();
    if (!detail.view || !data) return '';
    const flow = data.flows.find((f) => arr(f.steps).some((s) => s.key === detail.key));
    if (!flow || !flow.current || flow.current === detail.key) return '';
    const me = arr(flow.steps).find((s) => s.key === detail.key);
    if (!me || !(['done', 'skipped'].includes(me.status) || (me.kind === 'remote' && me.status === 'waiting'))) return '';
    const next = arr(flow.steps).find((s) => s.key === flow.current);
    return `<div class="todo-actions desk-next"><button type="button" class="btn todo-send" data-desk-open="${esc(str(flow.current))}">下一步：${esc(redact(str(next && next.title)))}</button></div>`;
  }

  function draw() {
    const body = getBody();
    if (!detail || !body) return;
    const top = body.scrollTop;
    const v = detail.view ? obj(detail.view) : null;
    const parts = [`<div class="desk-top"><button type="button" class="btn ghost" data-desk-back>${icon('reply')}<span>回到待办</span></button>
      ${v && v.flow_title ? `<span class="desk-crumb">${esc(redact(str(v.flow_title)))}</span>` : ''}</div>`];
    if (detail.error) parts.push(`<div class="todo-err">${icon('warn')}<span>${esc(redact(detail.error))}</span></div>`);
    if (detail.result) {
      parts.push(`<div class="desk-result">${icon('check')}<span>${esc(redact(detail.result.message || '做好了'))}</span></div>`);
      for (const note of detail.result.notes) parts.push(`<div class="todo-line todo-note-line" data-tone="warn">${esc(redact(note))}</div>`);
      if (detail.result.output) parts.push(`<pre class="desk-scroll desk-pre">${esc(detail.result.output)}</pre>`);
    }
    parts.push(nextHtml());
    if (detail.errorOutput) parts.push(`<pre class="desk-scroll desk-pre">${esc(detail.errorOutput)}</pre>`);
    if (!v) {
      if (!detail.error) parts.push('<div class="todo-loading"><span class="chat-spinner" aria-hidden="true"></span>读内容…</div>');
    } else {
      parts.push(`<article class="desk-detail">
        <h3 class="desk-title">${esc(redact(str(v.title)))}</h3>
        ${v.subtitle ? `<div class="todo-line muted">${esc(redact(str(v.subtitle)))}</div>` : ''}
        ${v.why ? `<div class="todo-line todo-brief-line"><b>为什么要你定</b><span>${esc(redact(str(v.why)))}</span></div>` : ''}
        ${v.impact ? `<div class="todo-line todo-brief-line"><b>影响</b><span>${esc(redact(str(v.impact)))}</span></div>` : ''}
        ${v.advice ? `<div class="todo-line todo-brief-line"><b>Claude 的建议</b><span>${esc(redact(str(v.advice)))}</span></div>` : ''}
        ${v.locked ? `<div class="todo-line todo-note-line" data-tone="warn">${esc(redact(str(v.locked)))}</div>` : ''}
        ${arr(v.options_full).length && arr(v.actions).length ? optionCards(v) : ''}
        ${arr(v.questions).length ? `<div class="desk-qs">${arr(v.questions).map(obj).map(questionHtml).join('')}</div>` : ''}
        ${v.free_text ? humanForm(v) : ''}
        ${v.kind === 'handover' ? handoverHtml(v) : ''}
        ${actionsHtml(v)}
        ${v.job ? `<div class="desk-job"><b>${v.job.running ? '正在跑…' : v.job.ok ? '通过了' : '没过'}</b><pre class="desk-scroll desk-pre" data-desk-job>${esc(str(v.job.output))}</pre></div>` : ''}
        <div class="desk-blocks">${arr(v.blocks).map(blockHtml).join('')}</div>
      </article>`);
    }
    body.innerHTML = parts.join('');
    body.scrollTop = top;
    arm();
  }

  /** 按钮出来 600 毫秒后才能点；打字确认和回答没填全时一直点不了。 */
  function arm() {
    clearTimeout(armTimer);
    if (detail) detail.armed = false;
    armTimer = setTimeout(() => {
      if (!detail) return;
      detail.armed = true;
      syncButtons();
    }, ARM_MS);
  }

  function ready(action) {
    const v = obj(detail.view);
    if (detail.busy || !detail.armed) return false;
    if (action.confirm && detail.typed.trim() !== action.confirm) return false;
    if (action.id === 'confirm') return arr(v.questions).map(obj).every((q) => { const a = detail.answers[q.n] || {}; return a.choice || str(a.text).trim(); });
    if (action.id === 'choose') return !!detail.choice;
    if (action.id === 'decide') return !!detail.choice || !!detail.text.trim();
    return true;
  }

  function syncButtons() {
    const body = getBody();
    if (!detail || !body || !detail.view) return;
    const actions = arr(detail.view.actions).map(obj);
    for (const btn of body.querySelectorAll('[data-desk-act]')) {
      btn.disabled = !ready(actions[Number(btn.dataset.deskAct)] || {});
    }
  }

  async function load() {
    const d = detail;
    if (!d) return;
    try {
      const view = obj(await api(`/api/todo/desk?key=${encodeURIComponent(d.key)}`));
      if (detail !== d) return;
      d.view = view;
    } catch (err) {
      if (detail !== d) return;
      d.view = null;
      d.error = err.message;
    }
    clearTimeout(pollTimer);
    if (d.view && d.view.job && d.view.job.running) pollTimer = setTimeout(poll, POLL_MS);
  }

  async function poll() {
    if (!detail) return;
    await load();
    if (!detail) return;
    if (detail.view && detail.view.job && detail.view.job.running) {
      const pre = getBody() && getBody().querySelector('[data-desk-job]');
      if (pre) {
        pre.textContent = str(detail.view.job.output);
        pre.scrollTop = pre.scrollHeight;
        return;
      }
    } else {
      detail.result = null; // "开始干跑了"已经过时，结果在下面
      await refresh();
    }
    draw();
  }

  async function open(key) {
    clearTimeout(pollTimer);
    detail = { key, view: null, error: null, errorOutput: null, result: null, busy: false, typed: '', answers: {}, choice: null, text: '',
      opened: new Set(), shut: new Set(), armed: false };
    repaint();
    await load();
    draw();
  }

  function back() {
    clearTimeout(pollTimer);
    clearTimeout(armTimer);
    detail = null;
    repaint();
  }

  async function act(action) {
    const d = detail;
    if (!d || !ready(action)) return;
    d.busy = true;
    d.error = null;
    d.errorOutput = null;
    d.result = null;
    syncButtons();
    const payload = { key: d.key, action: action.id, sha: d.view.sha };
    if (action.confirm) payload.typed = d.typed.trim();
    if (action.choice) payload.choice = action.choice;
    if (action.id === 'confirm') payload.answers = Object.entries(d.answers).map(([n, a]) => ({ n: Number(n), choice: a.choice || null, text: str(a.text) }));
    if (action.id === 'choose' || action.id === 'decide') payload.choice = d.choice;
    if (action.id === 'decide') payload.text = d.text;
    try {
      const res = obj(await api('/api/todo/desk/act', { method: 'POST', payload }));
      if (detail !== d) return;
      d.result = { message: str(res.message), output: str(res.output), notes: arr(res.notes).map(str) };
      d.typed = '';
    } catch (err) {
      if (detail !== d) return;
      d.error = err.message;
      d.errorOutput = err.output ? str(err.output) : null;
    }
    await load();
    if (detail !== d) return;
    await refresh();
    if (detail !== d) return;
    d.busy = false;
    draw();
  }

  // ---------- 配对 ----------
  async function pairStart() {
    try {
      await sendPairStart((path, payload) => api(path, { method: 'POST', payload }));
      pairState = 'code';
      toast('屏幕上弹出了一个系统窗口，把里面的 6 位数输进来');
      repaint();
      const input = getBody() && getBody().querySelector('.desk-pair-code');
      if (input) input.focus();
    } catch (err) {
      toast(`配对没开始：${err.message}`);
    }
  }

  async function pairFinish() {
    const input = getBody() && getBody().querySelector('.desk-pair-code');
    try {
      await sendPairFinish((path, payload) => api(path, { method: 'POST', payload }), input && input.value);
      pairState = null;
      toast('这个浏览器配对好了');
      onPaired();
      await refresh();
    } catch (err) {
      toast(err.message);
    }
  }

  // ---------- 事件（todo.js 转过来） ----------
  /** 处理了返回 true。 */
  function onClick(t) {
    if (t.closest('[data-desk-pair]')) { pairStart(); return true; }
    if (t.closest('[data-desk-pair-go]')) { pairFinish(); return true; }
    const opener = t.closest('[data-desk-open]');
    if (opener) { open(opener.dataset.deskOpen); return true; }
    if (!detail) return false;
    if (t.closest('[data-desk-back]')) { back(); return true; }
    const v = detail.view ? obj(detail.view) : {};
    const actBtn = t.closest('[data-desk-act]');
    if (actBtn) {
      const action = obj(arr(v.actions)[Number(actBtn.dataset.deskAct)]);
      act(action);
      return true;
    }
    const choice = t.closest('[data-desk-choice]');
    if (choice) {
      const option = obj(arr(v.options_full)[Number(choice.dataset.deskChoice)]);
      detail.choice = str(option.label);
      draw();
      return true;
    }
    const human = t.closest('[data-desk-human]');
    if (human) {
      const label = str(arr(v.options)[Number(human.dataset.deskHuman)]);
      detail.choice = detail.choice === label ? null : label;
      draw();
      return true;
    }
    const pick = t.closest('[data-desk-answer]');
    if (pick) {
      const q = obj(arr(v.questions).map(obj).find((x) => String(x.n) === pick.closest('[data-desk-q]').dataset.deskQ));
      const label = str(arr(q.options)[Number(pick.dataset.deskAnswer)]);
      const a = detail.answers[q.n] || (detail.answers[q.n] = { choice: null, text: '' });
      a.choice = a.choice === label ? null : label;
      draw();
      return true;
    }
    const say = t.closest('[data-desk-say]');
    if (say) {
      openHandover(say.dataset.room, { action: 'handover', key: detail.key, index: Number(say.dataset.deskSay), label: '交接：这句话打在输入框里，回车你按' });
      return true;
    }
    return !!t.closest('.desk-detail');
  }

  function onInput(t) {
    if (!detail) return false;
    if (t.matches('[data-desk-typed]')) detail.typed = t.value;
    else if (t.matches('[data-desk-answer-text]')) {
      const n = t.dataset.deskAnswerText;
      const a = detail.answers[n] || (detail.answers[n] = { choice: null, text: '' });
      a.text = t.value;
    } else if (t.matches('[data-desk-free]')) detail.text = t.value;
    else return false;
    syncButtons();
    return true;
  }

  function onToggle(t) {
    if (!detail || !t.matches('[data-desk-block]')) return;
    const index = Number(t.dataset.deskBlock);
    if (t.open) { detail.opened.add(index); detail.shut.delete(index); } else { detail.shut.add(index); detail.opened.delete(index); }
  }

  return { isOpen, open, back, draw, sectionHtml, onClick, onInput, onToggle };
}
