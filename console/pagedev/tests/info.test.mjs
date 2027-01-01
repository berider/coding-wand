
import test from 'node:test';
import assert from 'node:assert/strict';
import { sessionMissing, formatTokens, contextText, infoRows } from '../../zcb_console/static/js/info.js';

test('a conversation did not get its session: the Bot says unbound, after it has spoken', () => {
  const conv = { id: 3, backend: 'claude' };
  assert.equal(sessionMissing(conv, { bound: false }, true), true);

  assert.equal(sessionMissing(conv, { bound: false }, false), false);
  assert.equal(sessionMissing(conv, { bound: true }, true), false);

  assert.equal(sessionMissing(conv, undefined, true), false);
  assert.equal(sessionMissing(conv, null, true), false);
  assert.equal(sessionMissing(conv, {}, true), false);
  assert.equal(sessionMissing(conv, { bound: null }, true), false);

  assert.equal(sessionMissing({ id: 9, backend: null }, { bound: false }, true), false);
  assert.equal(sessionMissing(undefined, { bound: false }, true), false);
});

test('token counts read as the Bot writes them', () => {
  assert.equal(formatTokens(812), '812');
  assert.equal(formatTokens(8800), '8.8k');
  assert.equal(formatTokens(41200), '41k');
  assert.equal(formatTokens(167000), '167k');
  assert.equal(formatTokens(1234567), '1.2M');
  assert.equal(formatTokens(-1), '');
  assert.equal(formatTokens('41k'), '');
  assert.equal(contextText({ used: 41200, limit: 167000 }), '41k / 167k（25%）');
  assert.equal(contextText({ used: 8800, limit: null }), '8.8k', 'a backend whose limit is not known');
  assert.equal(contextText(null), '');
  assert.equal(contextText({ limit: 5 }), '');
});

const NAMES = { claude: 'Claude Code', codex: 'Codex', antigravity: 'Antigravity' };

test('the info sheet: a row for what the Bot knows, in a fixed order, in the page\'s words', () => {
  const rows = infoRows({
    bound: true, backend: 'claude', session_id: '00000000-0000-4000-8000-000000000004', cwd: '/srv/projects/sandbox',
    model: 'opus-5', effort: 'high', permission: 'auto', keepalive: 'paused', context: { used: 41200, limit: 167000 },
    account: 'a', state: 'running', queued: 2,
  }, NAMES);
  assert.deepEqual(rows.map((r) => [r.key, r.label, r.value]), [
    ['backend', 'CLI', 'Claude Code'],
    ['cwd', '目录', '/srv/projects/sandbox'],
    ['model', '模型', 'opus-5'],
    ['effort', '思考强度', 'high'],
    ['permission', '权限', 'auto'],
    ['context', '上下文', '41k / 167k（25%）'],
    ['keepalive', '保温', '暂停中'],
    ['account', '账号', 'a'],
    ['state', '状态', '运行中'],
    ['queued', '排队', '2 条'],
    ['session_id', 'CLI 会话 ID', '00000000-0000-4000-8000-000000000004'],
  ]);
  assert.deepEqual(rows.filter((r) => r.mono).map((r) => r.key), ['cwd', 'model', 'session_id']);
});

test('the info sheet: what the Bot does not know has no row; what the page does not know is shown as it is', () => {

  const rows = infoRows({
    bound: true, backend: 'codex', session_id: null, cwd: '/srv/projects/night-jobs', model: null, effort: null,
    permission: null, keepalive: 'off', context: { used: 8800, limit: null }, account: 'codex', state: 'idle', queued: 0,
  }, NAMES);
  assert.deepEqual(rows.map((r) => r.key), ['backend', 'cwd', 'context', 'keepalive', 'account', 'state']);
  assert.equal(rows[2].value, '8.8k');

  const later = infoRows({ bound: true, backend: 'newcli', keepalive: 'warming', state: 'napping', sandbox: 'strict',
    turns: 12, nested: { a: 1 }, list: [1], flag: false }, NAMES);
  assert.deepEqual(later.map((r) => [r.key, r.label, r.value]), [
    ['backend', 'CLI', 'newcli'],
    ['keepalive', '保温', 'warming'],
    ['state', '状态', 'napping'],
    ['flag', 'flag', 'false'],
    ['sandbox', 'sandbox', 'strict'],
    ['turns', 'turns', '12'],
  ]);
  assert.deepEqual(infoRows(null, NAMES), []);
  assert.deepEqual(infoRows({ bound: false, backend: null, queued: 0 }, NAMES), []);

  assert.equal(infoRows({ keepalive: 'toString', backend: 'constructor' }, NAMES)[0].value, 'constructor');
});
