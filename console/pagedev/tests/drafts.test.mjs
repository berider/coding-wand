
import test from 'node:test';
import assert from 'node:assert/strict';
import { createDrafts } from '../../zcb_console/static/js/drafts.js';

function fakeStorage() {
  const data = new Map();
  return {
    data,
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => { data.set(key, String(value)); },
    removeItem: (key) => { data.delete(key); },
  };
}

test('a draft is kept per conversation and written to the storage', () => {
  const storage = fakeStorage();
  const drafts = createDrafts(storage);
  assert.equal(drafts.get(1), '');
  drafts.set(1, 'first');
  drafts.set(2, 'second\nline');
  assert.equal(drafts.get(1), 'first');
  assert.equal(drafts.get(2), 'second\nline');
  assert.deepEqual([...storage.data.entries()].sort(), [
    ['zcb.console.draft.1', 'first'],
    ['zcb.console.draft.2', 'second\nline'],
  ]);
});

test('a reload reads the drafts back from the storage', () => {
  const storage = fakeStorage();
  createDrafts(storage).set(7, 'kept over the reload');
  const again = createDrafts(storage);
  assert.equal(again.get(7), 'kept over the reload');
  assert.equal(again.get(8), '');
});

test('an empty text forgets the draft in both places', () => {
  const storage = fakeStorage();
  const drafts = createDrafts(storage);
  drafts.set(1, 'text');
  drafts.set(1, '');
  assert.equal(drafts.get(1), '');
  assert.equal(storage.data.size, 0);
  assert.equal(createDrafts(storage).get(1), '');
});

test('a storage that refuses, or none at all, costs nothing: the memory copy works', () => {
  const broken = {
    getItem: () => { throw new Error('denied'); },
    setItem: () => { throw new Error('full'); },
    removeItem: () => { throw new Error('denied'); },
  };
  for (const storage of [broken, null]) {
    const drafts = createDrafts(storage);
    assert.equal(drafts.get(3), '');
    drafts.set(3, 'still here');
    assert.equal(drafts.get(3), 'still here');
    drafts.set(3, '');
    assert.equal(drafts.get(3), '');
  }
});

test('a text that was sent and not stored goes back, in front of what was typed since', () => {
  const storage = fakeStorage();
  const drafts = createDrafts(storage);
  assert.equal(drafts.restore(3, '一条很长的消息'), '一条很长的消息');
  assert.equal(storage.data.get('zcb.console.draft.3'), '一条很长的消息', 'in the storage, for the trip to the login');
  drafts.set(4, '后来又打的');
  assert.equal(drafts.restore(4, '先发的'), '先发的\n后来又打的');
  assert.equal(drafts.get(4), '先发的\n后来又打的');
  drafts.set(5, '留着的');
  assert.equal(drafts.restore(5, ''), '留着的', 'nothing to give back changes nothing');

  assert.equal(createDrafts(storage).get(3), '一条很长的消息');
});
