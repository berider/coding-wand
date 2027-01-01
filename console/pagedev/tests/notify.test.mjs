
import test from 'node:test';
import assert from 'node:assert/strict';
import { titleFor, unreadCount, isAnswer, shouldSound, readSound, writeSound, SOUND_KEY } from '../../zcb_console/static/js/notify.js';

test('the title counts the conversations with something unread', () => {
  assert.equal(titleFor('我的魔杖', 0), '我的魔杖');
  assert.equal(titleFor('我的魔杖', 2), '(2) 我的魔杖');
  const convs = new Map([[1, { unread: true }], [2, { unread: false }], [3, { unread: true, archived: true }], [4, { unread: true }]]);
  assert.equal(unreadCount(convs), 2);
});

test('an answer is the Bot\'s text or a card of what waits; not a progress card or a button\'s line', () => {
  assert.ok(isAnswer({ from: 'bot', kind: '' }));
  assert.ok(isAnswer({ from: 'bot', kind: 'ask' }));
  assert.ok(isAnswer({ from: 'bot', kind: 'tell' }));
  assert.ok(!isAnswer({ from: 'bot', kind: 'progress' }));
  assert.ok(!isAnswer({ from: 'bot', kind: 'ask_old' }));
  assert.ok(!isAnswer({ from: 'me', kind: '' }));
  assert.ok(!isAnswer({ from: 'me', kind: 'action' }));
});

test('sounded only when on, and never for the conversation on screen while the page is in front', () => {
  const answer = { from: 'bot', kind: '', conversation: 3 };
  assert.equal(shouldSound(false, answer, 1, true), false);
  assert.equal(shouldSound(true, answer, 1, true), true, 'another conversation');
  assert.equal(shouldSound(true, answer, 3, true), false, 'the one on screen');
  assert.equal(shouldSound(true, answer, 3, false), true, 'the page is not in front');
  assert.equal(shouldSound(true, { from: 'bot', kind: 'progress', conversation: 2 }, 1, false), false);
});

test('the setting is kept on the device; off unless turned on', () => {
  const kept = new Map();
  const storage = { getItem: (k) => (kept.has(k) ? kept.get(k) : null), setItem: (k, v) => kept.set(k, v), removeItem: (k) => kept.delete(k) };
  assert.equal(readSound(storage), false);
  writeSound(storage, true);
  assert.equal(kept.get(SOUND_KEY), 'on');
  assert.equal(readSound(storage), true);
  writeSound(storage, false);
  assert.equal(readSound(storage), false);
  assert.equal(readSound(null), false);
  assert.equal(readSound({ getItem: () => { throw new Error('no'); } }), false);
});
