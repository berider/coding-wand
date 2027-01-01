

import test from 'node:test';
import assert from 'node:assert/strict';
import { createLongPress } from '../../zcb_console/static/js/longpress.js';
import { openPage, service, conversation, settle } from './page_harness.mjs';

function press(t) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const done = [];
  return { done, long: createLongPress((what) => done.push(what)), wait: (ms) => t.mock.timers.tick(ms) };
}

test('a finger that rests half a second is a long press, once; one that lifts before is none', (t) => {
  const { done, long, wait } = press(t);
  long.down('一', 100, 100);
  wait(499);
  assert.deepEqual(done, []);
  wait(1);
  assert.deepEqual(done, ['一']);
  assert.equal(long.wasLong(), true, 'the click of its lifting is no tap');
  long.now('一');
  assert.deepEqual(done, ['一'], 'the browser\'s own word for the same press opens nothing twice');
  long.end();
  long.fresh();
  assert.equal(long.wasLong(), false);
  long.down('二', 100, 100);
  wait(300);
  long.end();
  wait(1000);
  assert.deepEqual(done, ['一']);
  assert.equal(long.wasLong(), false, 'a tap');
});

test('a finger that moves, or that the browser takes for a scroll, presses nothing; a small tremble does not count', (t) => {
  const { done, long, wait } = press(t);
  long.down('一', 100, 100);
  long.move(100, 111);
  long.move(100, 100);
  wait(1000);
  assert.deepEqual(done, [], 'it went further than ten px, and back');
  long.down('一', 100, 100);
  long.end();
  wait(1000);
  assert.deepEqual(done, []);
  long.down('一', 100, 100);
  long.move(106, 107);
  wait(500);
  assert.deepEqual(done, ['一']);
});

test('the browser\'s own long press comes first: ours does not follow it', (t) => {
  const { done, long, wait } = press(t);
  long.down('一', 100, 100);
  wait(450);
  long.now('一');
  wait(1000);
  assert.deepEqual(done, ['一']);
});

test('the row\'s menu: the pin and the archive, for that conversation; the header\'s menu keeps all of its rows', async () => {
  const conversations = [conversation(1), conversation(2, { pinned: true, pinned_ts: 1 }), conversation(3, { worker: { of: 3, number: 1, state: 'done' } })];
  const plain = service({ conversations, messages: {} });
  const page = await openPage({ answer: (method, path, params, body) => (path === '/c/pin' ? { conversation: { ...conversations[1], pinned: false } } : plain(method, path, params, body)) });
  page.$('conv-menu').hidden = true;
  const ROWS = ['info', 'pin', 'search', 'fork', 'rename', 'archive'];
  const rows = () => ROWS.filter((name) => !page.$('conv-menu-' + name).hidden);
  const row = (id) => page.$('conv-list').querySelectorAll('.conv-row').find((node) => node.dataset.id === String(id));
  let prevented = 0;
  const secondary = (id) => row(id).fire('contextmenu', { pointerType: 'mouse', preventDefault() { prevented += 1; } });
  secondary(2);
  assert.equal(prevented, 1, 'not the browser\'s menu');
  assert.equal(page.$('conv-menu').hidden, false);
  assert.equal(page.$('conv-menu-title').textContent, '会话2');
  assert.deepEqual(rows(), ['pin', 'archive']);
  assert.equal(page.$('conv-menu-pin').textContent, '取消置顶');
  page.$('conv-menu-pin').click();
  await settle();
  assert.deepEqual(page.asked('/c/pin').map((request) => request.body), [{ conversation: 2, pinned: false }]);
  assert.equal(page.$('conv-menu').hidden, true);
  secondary(3);
  assert.deepEqual([page.$('conv-menu-title').textContent, ...rows()], ['会话3', 'pin', 'archive'], 'a worker\'s, as its own menu has them');
  page.$('conv-menu-close').click();
  await page.open(1);
  page.$('conv-more').click();
  assert.equal(page.$('conv-menu-title').textContent, '会话1');
  assert.deepEqual(rows(), ROWS);
});

test('a click that ends a long press does not open the conversation; a tap and the keyboard\'s Enter do', async () => {
  const page = await openPage({ touch: true, answer: service({ conversations: [conversation(1)], messages: {} }) });
  const row = page.$('conv-list').querySelector('.conv-row');
  const opened = () => page.asked('/c/messages').length;
  const touch = { isPrimary: true, pointerType: 'touch', clientX: 10, clientY: 10 };
  row.fire('pointerdown', touch);
  row.fire('contextmenu', touch);
  row.fire('pointerup', touch);
  let stopped = false;
  row.fire('click', { detail: 1, stopPropagation() { stopped = true; } });
  assert.equal(stopped, true);
  stopped = false;
  page.$('conv-menu').fire('click', { detail: 1, stopPropagation() { stopped = true; } });
  assert.equal(stopped, true, 'nor does it close the menu, whose shade lies under the finger by then');
  page.$('conv-menu-close').fire('pointerdown', touch);
  stopped = false;
  page.$('conv-menu-close').fire('click', { detail: 1, stopPropagation() { stopped = true; } });
  assert.equal(stopped, false, 'the next tap is the menu\'s');
  row.fire('pointerdown', touch);
  row.fire('pointerup', touch);
  stopped = false;
  row.fire('click', { detail: 1, stopPropagation() { stopped = true; } });
  await settle();
  assert.equal(stopped, false);
  assert.equal(opened(), 1, 'a tap opens it');
  row.fire('pointerdown', touch);
  row.fire('contextmenu', touch);
  row.fire('click', { detail: 0, stopPropagation() { stopped = true; } });
  assert.equal(stopped, false, 'Enter after a long press');
});
