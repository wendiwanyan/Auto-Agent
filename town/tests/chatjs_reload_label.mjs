// 评审复核 REG-RELOAD-LABEL：ask_closed 的显示逻辑。刷新到一半重放这一轮时，本标签页答过的卡要显示成 act（带出处），
// 不能写成"（在别的标签页答过了）"、也不能丢出处。只有真的别的标签页先答了才写那句。
// 用 node 跑：node tests/chatjs_reload_label.mjs（test_chatjs.py 会调它；没装 node 就跳过）。
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const { askClosedLabel } = await import(path.join(here, '..', 'static', 'hud', 'chat.js'));

let failed = 0;
function check(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  if (g !== w) { console.error(`FAIL ${name}\n  got  ${g}\n  want ${w}`); failed++; }
  else console.log(`ok   ${name}`);
}

const allow = { by: 'you', summary: '你允许了：Claude 想运行命令：touch h1.txt', cite: '小镇 c/ab12cd34', act_id: 'ab12cd34ef', outcome: 'allowed' };

// 1) 刷新后重放：本标签页答过的卡（answeringHere 空 rec=undefined，openedLiveHere=false）→ act + 出处（和历史一致）
check('reload-replay-mine', askClosedLabel(allow, undefined, false),
  { type: 'act', text: allow.summary, cite: allow.cite, act_id: allow.act_id, tone: '' });

// 2) 真的两个标签页：本标签页当场见到卡（openedLiveHere=true）但不是自己点的，别的标签页答了 → "（在别的标签页答过了）"，无出处
check('live-other-tab', askClosedLabel(allow, undefined, true),
  { type: 'note', text: `（在别的标签页答过了）${allow.summary}`, cite: null, act_id: null, tone: '' });

// 3) 本标签页点成了（won）→ act + 出处
check('mine-won', askClosedLabel(allow, 'won', true),
  { type: 'act', text: allow.summary, cite: allow.cite, act_id: allow.act_id, tone: '' });

// 4) 正在点、服务器先回了 ask_closed（clicking）→ 也算自己答的
check('mine-clicking', askClosedLabel(allow, 'clicking', true),
  { type: 'act', text: allow.summary, cite: allow.cite, act_id: allow.act_id, tone: '' });

// 5) 抢答输了（lost，409）→ "别的标签页先答了"
check('lost', askClosedLabel(allow, 'lost', true),
  { type: 'note', text: `别的标签页先答了：${allow.summary}`, cite: null, act_id: null, tone: 'warn' });

// 6) 超时替用户拒绝（不是 you）→ 照旧
const timeout = { by: 'timeout', outcome: 'timeout', summary: '运行命令：sleep 8', cite: null, act_id: null };
check('timeout', askClosedLabel(timeout, undefined, true),
  { type: 'note', text: `等你太久，替你拒绝了：${timeout.summary}`, cite: null, act_id: null, tone: '' });

// 7) Claude 停下（cli）→ 照旧
const stopped = { by: 'cli', outcome: 'cancelled', summary: '改文件 x.py', cite: null, act_id: null };
check('cli-stop', askClosedLabel(stopped, undefined, true),
  { type: 'note', text: `Codex 停下了，这个确认作废：${stopped.summary}`, cite: null, act_id: null, tone: '' });

if (failed) { console.error(`${failed} 条不符`); process.exit(1); }
console.log('all ok');
