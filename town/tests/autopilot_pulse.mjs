// 顶部胶囊的"全自动 N/总数 进行中"：N 数引擎推着在走的车道，不只数这一刻有一轮在跑的。
// 用 node 跑：node tests/autopilot_pulse.mjs（test_autopilot.py 会调它；没装 node 就跳过）。
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const { normalizeAutopilot, pulseModel } = await import(path.join(here, '..', 'static', 'hud', 'autopilot.js'));

let failed = 0;
function check(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  if (g !== w) { console.error(`FAIL ${name}\n  got  ${g}\n  want ${w}`); failed++; }
  else console.log(`ok   ${name}`);
}

const NOW = Date.parse('2026-11-11T04:50:00');
const lane = (key, short, mode, state, extra = {}) => ({ key, short, name: short, mode, state, signed: state !== 'unsigned', ...extra });
const board = (projects) => normalizeAutopilot({
  enabled: true, generated_at: '2026-11-11T04:50:00',
  engine: { alive: true, heartbeat_at: '2026-11-11T04:49:50', running: 1, max_parallel: 2, model: 'gemini-4-carbon-high' },
  projects,
});
const auto = (b) => { const c = pulseModel(b, { now: NOW }).auto; return [c.moving, c.total, c.live]; };

// 1) 真实看板场景：Alpha 的协议在代批审查（审查那一轮在跑），Delta、Epsilon 没签
const real = board([
  lane('delta', '竞赛', 'auto', 'unsigned'),
  lane('alpha', 'Alpha', 'auto', 'waiting_gate', { gates: [{ id: 1, kind: 'protocol', subject: 'alpha-gates', policy: 'delegate', status: 'reviewing', round: 1 }] }),
  lane('epsilon', '探索', 'auto', 'unsigned'),
  lane('beta', 'Beta', 'semi', 'unsigned'),
  lane('gamma', 'Gamma', 'semi', 'unsigned'),
]);
check('real-auto', auto(real), [1, 3, 1]);
check('real-semi', (({ moving, total, live }) => [moving, total, live])(pulseModel(real, { now: NOW }).semi), [0, 2, 0]);
check('real-lanes', pulseModel(real, { now: NOW }).auto.lanes, ['竞赛 没签', 'Alpha 代批审查中', '探索 没签']);

// 2) 两轮之间（排着下一次叫醒）：照样算进行中，只是这一刻没有模型在干活
check('between-turns', auto(board([lane('alpha', 'Alpha', 'auto', 'scheduled')])), [1, 1, 0]);
// 3) 一轮在跑
check('running', auto(board([lane('alpha', 'Alpha', 'auto', 'running', { turn: { id: 10, kind: 'director' } })])), [1, 1, 1]);
// 4) 额度挂起：到点自己续，算进行中
check('held', auto(board([lane('alpha', 'Alpha', 'auto', 'held')])), [1, 1, 0]);
// 5) 等你答红线、连续没跑成、暂停、没签、签了还没接手：都不算进行中
for (const st of ['waiting_user', 'failing', 'paused', 'unsigned', 'waiting_engine']) {
  check(`not-moving-${st}`, auto(board([lane('alpha', 'Alpha', 'auto', st)])), [0, 1, 0]);
}
// 6) 审查结束（关卡过了、等主管下一轮）：不再算"这一刻有模型在干活"
check('gate-passed', auto(board([lane('alpha', 'Alpha', 'auto', 'scheduled', { gates: [{ id: 1, kind: 'protocol', status: 'passed' }] })])), [1, 1, 0]);

if (failed) { console.error(`${failed} failed`); process.exit(1); }
console.log('all ok');
