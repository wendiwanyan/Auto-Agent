/**
 * 对话亭里嵌的终端（后端 town/chatterm.py）。xterm.js 放在 static/vendor/xterm/（npm 的 @xterm/xterm 5.5.0、addon-fit 0.10.0，
 * 校验过 integrity），第一次打开才加载。输出用 fetch 读 text/event-stream，打字和改大小用 POST：和对话一样过令牌、配对这几道检查。
 */

const THEME = { background: '#14161c', foreground: '#e6e6e6', cursor: '#f2a51f', selectionBackground: '#3a4150' };

let loading = null;
function loadXterm() {
  if (!loading) {
    loading = new Promise((resolve, reject) => {
      const css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = '/static/vendor/xterm/xterm.css';
      document.head.appendChild(css);
      const add = (src, next) => {
        const s = document.createElement('script');
        s.src = src;
        s.onload = next;
        s.onerror = () => reject(new Error('终端的页面文件加载不了'));
        document.head.appendChild(s);
      };
      add('/static/vendor/xterm/xterm.js', () => add('/static/vendor/xterm/addon-fit.js', resolve));
    });
  }
  return loading;
}

function decode(b64) {
  const raw = atob(b64);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  return bytes;
}

/** host：放终端的元素；api：对话亭的请求函数；token：页面令牌；onExit(id)：程序退出了。 */
export function createTerminalPane({ host, api, token, toast, onExit }) {
  const views = new Map(); // 终端编号 → {id, term, fit, el, offset, ctrl, queue, sending, exited}
  let current = null;
  let ruler = null;
  let resizeTimer = null;

  async function pumpInput(view) {
    if (view.sending) return;
    view.sending = true;
    while (view.queue && !view.exited) {
      const data = view.queue;
      view.queue = '';
      try {
        await api('/api/chat/terminal/input', { method: 'POST', body: { id: view.id, data } });
      } catch (err) {
        toast(`没发过去：${err.message}`);
        break;
      }
    }
    view.sending = false;
  }

  function send(view, data) {
    view.queue += data;
    pumpInput(view);
  }

  function pushSize(view) {
    if (view !== current || !view.el.offsetWidth) return;
    const before = `${view.term.cols}x${view.term.rows}`;
    view.fit.fit();
    if (before !== `${view.term.cols}x${view.term.rows}` && !view.exited) {
      api('/api/chat/terminal/resize', { method: 'POST', body: { id: view.id, cols: view.term.cols, rows: view.term.rows } }).catch(() => {});
    }
  }

  const observer = new ResizeObserver(() => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { if (current) pushSize(current); }, 100);
  });
  observer.observe(host);

  async function follow(view) {
    const ctrl = new AbortController();
    view.ctrl = ctrl;
    let wait = 300;
    while (!view.exited && view.ctrl === ctrl) {
      try {
        const res = await fetch(`/api/chat/terminal/stream?id=${encodeURIComponent(view.id)}&after=${view.offset}`, {
          headers: { 'X-Town-Token': token, Accept: 'text/event-stream' }, cache: 'no-store', signal: ctrl.signal, credentials: 'same-origin',
        });
        if (res.status === 404 || res.status === 403) {
          ended(view, res.status === 403 ? '这个浏览器没配对，重新配对后再开' : '这个终端已经没了');
          return;
        }
        if (!res.ok || !res.body) throw new Error(String(res.status));
        wait = 300;
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let text = '';
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          text += decoder.decode(value, { stream: true });
          let cut;
          while ((cut = text.indexOf('\n\n')) >= 0) {
            const line = text.slice(0, cut);
            text = text.slice(cut + 2);
            if (!line.startsWith('data: ')) continue;
            const ev = JSON.parse(line.slice(6));
            if (ev.b) view.term.write(decode(ev.b));
            if (typeof ev.o === 'number') view.offset = ev.o;
            if ('exit' in ev) {
              ended(view, ev.exit > 0 && ev.exit !== 129 ? `${view.tool} 退出了（退出码 ${ev.exit}）` : `${view.tool} 退出了`); // 129：点“结束”发的 SIGHUP
              return;
            }
          }
        }
      } catch (err) {
        if (err && err.name === 'AbortError') return;
      }
      await new Promise((r) => setTimeout(r, wait));
      wait = Math.min(wait * 2, 4000);
    }
  }

  /** 浏览器对同一主机最多 6 条连接：只给正在显示的终端留一条流，不然开到第 6 个，整个页面（包括结束终端的按钮）都排队。切回来从 view.offset 接着读。 */
  function stopStream(view) {
    if (!view.ctrl) return;
    const ctrl = view.ctrl;
    view.ctrl = null;
    try { ctrl.abort(); } catch { /* 忽略 */ }
  }

  function ended(view, why) {
    view.exited = true;
    view.term.write(`\r\n\x1b[2m[${why}]\x1b[0m\r\n`);
    view.term.options.disableStdin = true;
    onExit(view.id);
  }

  function build(id, tool) {
    const el = document.createElement('div');
    el.className = 'chat-term-view';
    host.appendChild(el);
    const term = new window.Terminal({
      fontFamily: 'Menlo, Monaco, "SF Mono", Consolas, monospace', fontSize: 12.5, scrollback: 5000, cursorBlink: true, theme: THEME,
    });
    const fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(el);
    const view = { id, tool, term, fit, el, offset: 0, ctrl: null, queue: '', sending: false, exited: false };
    term.onData((data) => send(view, data));
    term.attachCustomKeyEventHandler((e) => {
      if (e.key === 'Enter' && e.shiftKey) { // 和对话亭一样：Shift+Enter 换行。keypress 也要拦，不然 xterm 再发一个回车就提交了
        if (e.type === 'keydown') send(view, '\x1b\r');
        return false;
      }
      return true;
    });
    // Esc、Tab、方向键都要给终端里的程序，不让页面的快捷键（关面板、切街区）接到
    el.addEventListener('keydown', (e) => e.stopPropagation());
    views.set(id, view);
    return view;
  }

  function display(view) {
    for (const v of views.values()) {
      v.el.hidden = v !== view;
      if (v !== view) stopStream(v);
    }
    current = view;
    view.fit.fit();
    view.term.focus();
  }

  /** 显示（必要时开）一个终端：path 是开它的接口。接上已有的也走这里。 */
  async function open(path, body, tool, isStale) {
    await loadXterm();
    // 先用一把尺子量大小：程序要按真实宽度起步，不然第一屏是歪的。尺子不销毁（xterm 销毁后还有计时器会报错）
    host.hidden = false;
    if (!ruler) ruler = build('ruler');
    display(ruler);
    const { cols, rows } = ruler.term;
    ruler.el.hidden = true;
    const reply = await api(path, { method: 'POST', body: { ...body, cols, rows } });
    const view = views.get(reply.id) || build(reply.id, tool);
    if (isStale && isStale()) { // 等它开的时候你已经点了别的：不抢显示，也不抢键盘
      view.el.hidden = true;
      return reply;
    }
    display(view);
    if (reply.reused) { // 接上的：窗口可能变过，让它重画一遍
      api('/api/chat/terminal/resize', { method: 'POST', body: { id: view.id, cols: view.term.cols, rows: view.term.rows } }).catch(() => {});
    }
    if (!view.ctrl) follow(view);
    return reply;
  }

  /** 这个房间、这个工具（Codex 还看这段对话）的终端。 */
  const show = (room, conversationId, tool) => open('/api/chat/terminal/open', { room, conversation_id: conversationId, tool }, tool);
  /** 这个项目专门处理待办的那段 Codex。 */
  const showTodo = (body) => open('/api/todo/terminal', body, 'claude');
  /** 指挥室里这个项目这个 Agent 的那段 Codex。 */
  const showAgent = (body, isStale) => open('/api/control/agent', body, 'claude', isStale);

  function hide() {
    host.hidden = true;
    if (current) stopStream(current);
    current = null;
  }

  async function closeCurrent() {
    if (!current) return;
    await api('/api/chat/terminal/close', { method: 'POST', body: { id: current.id } });
  }

  return { show, showTodo, showAgent, hide, closeCurrent, focus: () => current && current.term.focus() };
}
