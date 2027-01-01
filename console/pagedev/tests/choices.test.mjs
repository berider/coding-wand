
import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeChoices, modelsOf, effortsOf, attachTitle, sessionsOffered, sessionsCount } from '../../zcb_console/static/js/choices.js';

const KNOWN = ['claude', 'codex', 'antigravity'];
const ANSWER = {
  backends: [
    { id: 'claude', models: [{ id: 'opus-5', label: 'Opus 5', efforts: ['low', 'high'] }, { id: 'haiku-5', label: 'Haiku 5', efforts: [] }] },
    { id: 'codex', models: [] },
  ],
  workspace_roots: ['/srv/projects', '/srv/projects/harbor-api'],
  recent_dirs: ['/srv/projects/harbor-api', '/srv/projects/night-jobs'],
};

test('the backends the Bot runs, with their models; the directories: used lately first, then the roots, each once', () => {
  const choices = normalizeChoices(ANSWER, KNOWN);
  assert.deepEqual(choices.backends.map((b) => b.id), ['claude', 'codex'], 'only what the Bot runs');
  assert.deepEqual(choices.dirs, [
    { path: '/srv/projects/harbor-api', kind: 'recent' },
    { path: '/srv/projects/night-jobs', kind: 'recent' },
    { path: '/srv/projects', kind: 'root' },
  ]);
  assert.deepEqual(modelsOf(choices, 'claude').map((m) => [m.id, m.label]), [['opus-5', 'Opus 5'], ['haiku-5', 'Haiku 5']]);
  assert.deepEqual(modelsOf(choices, 'codex'), []);
  assert.deepEqual(modelsOf(choices, 'antigravity'), [], 'a backend that is not listed');
  assert.deepEqual(effortsOf(choices, 'claude', 'opus-5'), ['low', 'high']);
  assert.deepEqual(effortsOf(choices, 'claude', 'haiku-5'), []);
  assert.deepEqual(effortsOf(choices, 'claude', ''), [], 'no model chosen');
  assert.deepEqual(effortsOf(choices, 'codex', 'opus-5'), []);
});

test('no answer, or one of another shape: the CLIs this page knows, nothing to choose from, never an error', () => {
  for (const data of [null, undefined, {}, { backends: 'claude', workspace_roots: {}, recent_dirs: 7 }, { backends: [] }]) {
    assert.deepEqual(normalizeChoices(data, KNOWN), { backends: KNOWN.map((id) => ({ id: id, models: [] })), dirs: [] });
  }
  const odd = normalizeChoices({
    backends: [null, { models: [] }, { id: 'claude', models: 'none' }, { id: 'claude' }, { id: 'newcli', models: [null, { label: 'x' }, { id: 'm1' }, { id: 'm2', efforts: ['a', 3, ''] }] }],
    workspace_roots: ['/a', 5, '', '/a'],
    recent_dirs: [null, '/a/b'],
  }, KNOWN);
  assert.deepEqual(odd.backends, [
    { id: 'claude', models: [] },
    { id: 'newcli', models: [{ id: 'm1', label: 'm1', efforts: [] }, { id: 'm2', label: 'm2', efforts: ['a'] }] },
  ]);
  assert.deepEqual(odd.dirs, [{ path: '/a/b', kind: 'recent' }, { path: '/a', kind: 'root' }]);
});

test('a session\'s name as a title the service takes: one line, single spaces, sixty characters', () => {
  assert.equal(attachTitle('  调试 \n 登录回调\t '), '调试 登录回调');
  assert.equal(attachTitle(''), '');
  assert.equal(attachTitle(null), '');
  const long = attachTitle('长'.repeat(80));
  assert.equal(Array.from(long).length, 60);
  assert.equal(Array.from(attachTitle('ab '.repeat(40))).length <= 60, true);
  assert.equal(attachTitle('ab '.repeat(40)).endsWith(' '), false, 'nothing to strip at its end');

  assert.equal(attachTitle('😀'.repeat(70)), '😀'.repeat(60));
});

test('sessions to attach: not the ones a conversation has; the count moves the next page on by all of them', () => {
  const data = { sessions: [
    { backend: 'claude', session_id: 'a', title: '一', cwd: '/srv/p', last_ts: 10, topic: null, conversation: null, bound: false },
    { backend: 'codex', session_id: 'b', title: '二', cwd: '/srv/q', last_ts: 9, topic: '话题', conversation: 4, bound: true },
    { backend: 'codex', session_id: 'c', title: '三', cwd: '/srv/q', last_ts: 8, topic: '别人的', conversation: null, bound: true },
    { backend: 'antigravity', session_id: 'd', title: null, cwd: null, last_ts: null },
    { backend: 'claude', title: 'no id' }, null, 'x',
  ], has_more: true };
  assert.deepEqual(sessionsOffered(data), [
    { backend: 'claude', session_id: 'a', title: '一', cwd: '/srv/p', last_ts: 10 },
    { backend: 'antigravity', session_id: 'd', title: '', cwd: null, last_ts: 0 },
  ]);
  assert.equal(sessionsCount(data), 7);
  assert.deepEqual(sessionsOffered(null), []);
  assert.deepEqual(sessionsOffered({ sessions: 'none' }), []);
  assert.equal(sessionsCount({}), 0);
});
