

import test from 'node:test';
import assert from 'node:assert/strict';
import { visibleConversations, listRows, foldSummary, foldLabel, foldWarning, readFolds, writeFolds, FOLDS_KEY, FOLDS_MAX } from '../../zcb_console/static/js/convs.js';

const conv = (id, title, last_ts, extra) => Object.assign({ id, title, cwd: '/srv/p', last_ts, archived: false, worker: null }, extra || {});
const w = (id, of, number, state, extra) => conv(id, 'Parent · w' + number, 10 + id, Object.assign({ cwd: null, worker: { of, number, state } }, extra || {}));
const LIST = [
  conv(1, 'Parent', 100),
  conv(2, 'Other', 200),
  w(11, 1, 1, 'done'),
  w(12, 1, 2, 'running', { busy: true }),
  w(13, 1, 3, 'full', { unread: true, asks_open: 2 }),
  w(14, 1, 4, 'failed', { asks_open: 1 }),
  w(21, 9999, 1, 'failed', { title: 'orphan' }),
  w(22, null, 2, 'done', { title: 'of nobody' }),
];
const shape = (rows) => rows.map((r) => r.fold ? 'fold:' + r.of + (r.open ? '+' : '-') + r.workers.map((c) => c.id).join(',') : r.conv.id + (r.under ? 'u' : ''));
const rowsFor = (opened, openId, query) => shape(listRows(visibleConversations(LIST, query || ''), query || '', new Set(opened || []), openId == null ? null : openId));

test('closed by default: one fold row under the conversation, no worker rows; workers without one stay rows', () => {
  assert.deepEqual(rowsFor(), ['2', '1', 'fold:1-11,12,13,14', '22', '21']);
});

test('an opened fold shows the workers under it, by their number', () => {
  assert.deepEqual(rowsFor([1]), ['2', '1', 'fold:1+11,12,13,14', '11u', '12u', '13u', '14u', '22', '21']);
  assert.deepEqual(rowsFor([2, 77]), rowsFor(), 'an id with no workers opens nothing');
});

test('the fold of the open conversation\'s conversation is open; the parent open is not enough', () => {
  assert.deepEqual(rowsFor([], 13), ['2', '1', 'fold:1+11,12,13,14', '11u', '12u', '13u', '14u', '22', '21']);
  assert.deepEqual(rowsFor([], 1), rowsFor());
});

test('while the search box holds text there are no folds: matching workers are rows as before', () => {
  assert.deepEqual(rowsFor([], null, 'parent'), ['1', '11u', '12u', '13u', '14u']);
  assert.deepEqual(rowsFor([], null, 'w3'), ['13']);
  assert.deepEqual(rowsFor([], null, '   '), rowsFor(), 'spaces are no search');
});

test('one worker is a fold too; a worker of a worker is in the fold, under its worker', () => {
  const list = [conv(1, 'P', 100), w(11, 1, 1, 'done'), w(31, 11, 1, 'running')];
  const rows = (opened) => shape(listRows(visibleConversations(list, ''), '', new Set(opened), null));
  assert.deepEqual(rows([]), ['1', 'fold:1-11,31']);
  assert.deepEqual(rows([1]), ['1', 'fold:1+11,31', '11u', '31u']);
  const lone = [conv(1, 'P', 100), w(11, 1, 1, 'done')];
  assert.deepEqual(shape(listRows(visibleConversations(lone, ''), '', new Set(), null)), ['1', 'fold:1-11']);
});

test('a circle of workers is shown all the same', () => {
  const list = [w(41, 42, 1, 'done'), w(42, 41, 1, 'done')];
  const out = listRows(visibleConversations(list, ''), '', new Set(), null);
  const ids = [];
  out.forEach((r) => { if (r.fold) r.workers.forEach((c) => ids.push(c.id)); else ids.push(r.conv.id); });
  assert.deepEqual(ids.sort(), [41, 42]);
});

test('the folded row\'s numbers and marks', () => {
  const workers = LIST.filter((c) => c.worker && c.worker.of === 1);
  const s = foldSummary(workers);
  assert.deepEqual(s, { count: 4, running: 1, unread: true, asks: 3, full: true, failed: true });
  assert.equal(foldLabel(s), '🧰 4 个 worker · 1 个在跑');
  assert.equal(foldWarning(s), '额度满，等你 · 出错');
  const quiet = foldSummary([w(11, 1, 1, 'done'), w(12, 1, 2, 'stopped')]);
  assert.deepEqual(quiet, { count: 2, running: 0, unread: false, asks: 0, full: false, failed: false });
  assert.equal(foldLabel(quiet), '🧰 2 个 worker', 'nothing more when none runs');
  assert.equal(foldWarning(quiet), '');

  assert.equal(foldSummary([w(11, 1, 1, 'done', { busy: true })]).running, 1);
});

function memoryStore() {
  const data = new Map();
  return { data, getItem: (k) => data.has(k) ? data.get(k) : null, setItem: (k, v) => data.set(k, String(v)), removeItem: (k) => data.delete(k) };
}

test('the folds opened are kept on the device, small: gone conversations dropped, at most FOLDS_MAX', () => {
  const store = memoryStore();
  assert.deepEqual(Array.from(readFolds(store)), []);
  assert.deepEqual(Array.from(writeFolds(store, new Set([1, 5, 9]), new Set([1, 9, 3]))), [1, 9]);
  assert.equal(store.data.get(FOLDS_KEY), '[1,9]');
  assert.deepEqual(Array.from(readFolds(store)), [1, 9]);
  writeFolds(store, new Set(), null);
  assert.equal(store.data.has(FOLDS_KEY), false, 'none opened: nothing kept');
  const many = new Set(Array.from({ length: FOLDS_MAX + 20 }, (_, i) => i + 1));
  const kept = writeFolds(store, many, null);
  assert.equal(kept.size, FOLDS_MAX);
  assert.ok(kept.has(FOLDS_MAX + 20) && !kept.has(1), 'the latest kept');
  store.data.set(FOLDS_KEY, 'not json');
  assert.deepEqual(Array.from(readFolds(store)), []);
  store.data.set(FOLDS_KEY, '[1,"x",2.5,3]');
  assert.deepEqual(Array.from(readFolds(store)), [1, 3]);

  const refusing = { getItem() { throw new Error('no'); }, setItem() { throw new Error('no'); }, removeItem() { throw new Error('no'); } };
  assert.deepEqual(Array.from(readFolds(refusing)), []);
  assert.deepEqual(Array.from(writeFolds(refusing, new Set([4]), null)), [4]);
  assert.deepEqual(Array.from(readFolds(null)), []);
});
