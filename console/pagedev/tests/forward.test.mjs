
import test from 'node:test';
import assert from 'node:assert/strict';
import { forwardBody, sourceLine, forwardDraft, forwardContent, overBy, forwardTargets } from '../../zcb_console/static/js/forward.js';
import { initForwardSheet } from '../../zcb_console/static/js/forwardsheet.js';

test('with a part selected the part is forwarded; without, the whole message', () => {
  assert.equal(forwardBody('第二段', '第一段\n\n第二段'), '第二段');
  assert.equal(forwardBody('', '第一段\n\n第二段'), '第一段\n\n第二段');
  assert.equal(forwardBody(null, '整条'), '整条');
  assert.equal(forwardBody('', undefined), '');
});

test('the first line says where it is from; an empty line before the text', () => {
  assert.equal(sourceLine('整理发票'), '（转自「整理发票」）');
  assert.equal(forwardDraft('整理发票', '要搬的那段'), '（转自「整理发票」）\n\n要搬的那段');
  assert.equal(forwardDraft('整理发票', '/stop').split('\n')[0], '（转自「整理发票」）', 'a command never stands first');
});

test('what is sent: trailing white space goes, as the input sends', () => {
  assert.equal(forwardContent('甲\n乙 \n\n'), '甲\n乙');
  assert.equal(forwardContent('  '), '');
});

test('the length is counted as the service counts it (code points)', () => {
  assert.equal(overBy('一二三', 3), 0);
  assert.equal(overBy('一二三四', 3), 1);
  assert.equal(overBy('😀😀', 2), 0, 'an emoji is one');
  assert.equal(overBy('x'.repeat(20005), 20000), 5);
});

const machines = [
  { id: 1, name: '本机', connected: true, removed: false },
  { id: 2, name: '家里', connected: false, removed: false },
  { id: 3, name: '旧电脑', connected: true, removed: true },
];
const convs = [
  { id: 1, title: '通知', backend: null, last_ts: 900 },
  { id: 2, title: '整理发票', backend: 'claude', machine: 1, last_ts: 100 },
  { id: 3, title: '周报草稿', backend: 'codex', machine: 2, last_ts: 300, cwd: '/home/demo/weekly' },
  { id: 4, title: '归档的', backend: 'claude', machine: 1, last_ts: 800, archived: true },
  { id: 5, title: '旧机器上的', backend: 'claude', machine: 3, last_ts: 700 },
  { id: 6, title: '置顶的', backend: 'claude', last_ts: 50, pinned: true, pinned_ts: 1 },
  { id: 7, title: '同一刻', backend: 'claude', machine: 1, last_ts: 300 },
];

test('offered: not archived, not the notices, not a removed machine\'s, not the open one; latest first', () => {
  assert.deepEqual(forwardTargets(convs, 2, machines, '').map((c) => c.id), [7, 3, 6]);
  assert.deepEqual(forwardTargets(convs, null, machines, '').map((c) => c.id), [7, 3, 2, 6], 'pins do not count');
  assert.deepEqual(forwardTargets(convs, 7, [machines[0]], '').map((c) => c.id), [5, 3, 2, 6],
    'a machine the page does not know is not called removed');
});

test('searchable by title (and directory) as the list is', () => {
  assert.deepEqual(forwardTargets(convs, 2, machines, '周报').map((c) => c.id), [3]);
  assert.deepEqual(forwardTargets(convs, 2, machines, 'WEEKLY').map((c) => c.id), [3]);
  assert.deepEqual(forwardTargets(convs, 2, machines, '没有这个').map((c) => c.id), []);
  assert.deepEqual(forwardTargets(undefined, 2, machines, ''), []);
});

test('retry a forward with the same id only for the same text and destination in this sheet', async (t) => {
  const fields = {};
  const rows = [];
  function node(tag) {
    const item = {
      dataset: {}, classList: { toggle() {}, add() {} }, appendChild() {}, setAttribute() {},
      addEventListener(type, fn) { this[type] = fn; }, querySelectorAll() { return rows; },
    };
    if (tag === 'button') rows.push(item);
    return item;
  }
  globalThis.document = { getElementById(id) { fields[id] = node(id); return fields[id]; }, createElement: node };
  t.after(() => { delete globalThis.document; });
  const ids = [];
  const sheet = initForwardSheet({
    conversations: () => convs, machines: () => machines, maxChars: () => 20000,
    layers: { open() {} }, withCode: (act) => act(), errorText: () => 'no reply',
    api: { async send(target, text, id) { ids.push(id); throw { status: 0, code: 'NETWORK' }; } },
  });
  sheet.open(convs[1], 'draft');
  rows[0].click();
  await fields['forward-send'].click();
  await fields['forward-send'].click();
  assert.equal(ids[1], ids[0]);
  fields['forward-text'].value = 'revised';
  await fields['forward-send'].click();
  rows[1].click();
  await fields['forward-send'].click();
  rows.length = 0;
  sheet.open(convs[1], 'draft');
  fields['forward-text'].value = 'revised';
  rows[1].click();
  await fields['forward-send'].click();
  assert.equal(ids.length, 5);
  assert.equal(new Set(ids).size, 4);
});
