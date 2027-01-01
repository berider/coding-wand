

import test from 'node:test';
import assert from 'node:assert/strict';
import { openPage, service, conversation, message, memoryStorage, onItsWay, settle } from './page_harness.mjs';

const away = { status: 503, body: { error: '' } };

test('after a reconnect the missed messages are asked for although the profile request fails', async () => {
  const convs = [conversation(7)];
  const messages = { 7: [message(1, 7, '早先的')] };
  const usual = service({ conversations: convs, messages });
  let failing = false;
  const page = await openPage({ answer: (method, path, params) => (failing && path === '/c/me' ? away : usual(method, path, params)) });
  await page.open(7);
  messages[7].push(message(2, 7, '睡着时来的'));
  convs[0].unread = true;
  failing = true;
  await page.reconnect();
  assert.deepEqual(page.thread(), ['早先的', '睡着时来的']);
  assert.equal(page.asked('/c/read').length, 1, 'read once it is shown');
});

test('a conversation is acknowledged as read only when its messages have loaded', async () => {
  const held = onItsWay();
  const usual = service({ conversations: [conversation(7, { unread: true })], messages: {} });
  const page = await openPage({ answer: (method, path, params) => (path === '/c/messages' ? held.promise : usual(method, path, params)) });
  await page.open(7);
  assert.equal(page.asked('/c/read').length, 0, 'nothing is shown yet');

  await page.event('conversation', conversation(7, { unread: true }));
  assert.equal(page.asked('/c/read').length, 0);
  held.arrive({ messages: [message(1, 7, '答复')], has_more: false });
  await settle();
  assert.deepEqual(page.asked('/c/read').map((request) => request.body), [{ conversation: 7 }]);

  await page.event('message', message(2, 7, '又一条'));
  await page.event('conversation', conversation(7, { unread: true }));
  assert.equal(page.asked('/c/read').length, 2);
});

test('messages that could not be loaded are not acknowledged as read, on opening or after a reconnect', async () => {
  const convs = [conversation(7, { unread: true })];
  const usual = service({ conversations: convs, messages: { 7: [message(1, 7, '答复')] } });
  let failing = true;
  const page = await openPage({ answer: (method, path, params) => {
    if (path === '/c/read') convs[0].unread = false;
    return failing && path === '/c/messages' ? away : usual(method, path, params);
  } });
  await page.open(7);
  assert.equal(page.asked('/c/read').length, 0);
  failing = false;
  await page.reconnect();
  const read = page.asked('/c/read').length;
  assert.ok(read > 0, 'the next reconnect brings them');
  failing = true;
  convs[0].unread = true;
  await page.reconnect();
  assert.equal(page.asked('/c/read').length, read);
});

test('a page of messages asked for before a live change does not undo it', async () => {
  let held = null;
  const messages = { 7: [message(1, 7, '办这件事', { from: 'me' }), message(2, 7, '卡片：进行中', { kind: 'progress' })] };
  const usual = service({ conversations: [conversation(7)], messages });
  const page = await openPage({ answer: (method, path, params) => (held && path === '/c/messages' ? held.promise : usual(method, path, params)) });
  await page.open(7);
  const before = messages[7].concat(message(3, 7, '这台设备还没有的一条'));
  held = onItsWay();
  await page.reconnect();
  await page.event('update', { id: 2, conversation: 7, content: '卡片：已完成', edited: 5, kind: 'progress', uploads: [] });
  await page.event('reactions', { id: 1, conversation: 7, reactions: ['check'] });
  await page.event('update', { id: 3, conversation: 7, content: '改过的一条', edited: 6, kind: '', uploads: [] });
  held.arrive({ messages: before, has_more: false });
  await settle();
  assert.deepEqual(page.thread(), ['办这件事', '卡片：已完成', '改过的一条']);
  assert.equal(page.$('messages').querySelectorAll('.state-mark').length, 1, 'the mark stays');

  messages[7] = [message(1, 7, '办这件事', { from: 'me' }), message(2, 7, '卡片：又改过', { kind: 'progress', edited: 9 })];
  held = null;
  await page.reconnect();
  assert.deepEqual(page.thread().slice(0, 2), ['办这件事', '卡片：又改过']);
  assert.equal(page.$('messages').querySelectorAll('.state-mark').length, 0);
});

test('a live edit that carries files brings them: the size beside a link is there without a reload', async () => {
  const file = { id: 5, name: '报表.pdf', size: 2048, type: 'application/pdf', url: '/user_uploads/2/ab/x/r.pdf', image: false };
  const messages = { 7: [message(1, 7, '卡片：进行中', { kind: 'progress' })] };
  const page = await openPage({ answer: service({ conversations: [conversation(7)], messages }) });
  const files = () => JSON.parse(page.$('messages').querySelector('.body').firstChild.dataset.uploads);
  await page.open(7);
  assert.deepEqual(files(), []);
  await page.event('update', { id: 1, conversation: 7, content: '[报表.pdf](' + file.url + ')', edited: 5, kind: 'progress', uploads: [file] });
  assert.deepEqual(files(), [file]);

  await page.event('update', { id: 1, conversation: 7, content: '[报表.pdf](' + file.url + ')', edited: 5, kind: 'progress', uploads: [] });
  assert.deepEqual(files(), []);

  await page.event('update', { id: 1, conversation: 7, content: '[报表.pdf](' + file.url + ')', edited: 5, kind: 'progress', uploads: [file] });
  await page.event('update', { id: 1, conversation: 7, content: '又改了', edited: 6, kind: 'progress' });
  assert.deepEqual(files(), [file]);
});



const lost = new Error('no connection');

async function type(page, text) {
  page.$('text').value = text;
  page.$('text').fire('input');
  page.$('composer').fire('submit');
  await settle();
}

test('the text of a message that never reached the service is in the input again after a reload', async () => {
  const session = memoryStorage();
  const usual = service({ conversations: [conversation(7), conversation(8)], messages: { 7: [message(1, 7, '早先的')] } });
  let send = lost;
  const answer = (method, path, params) => (path === '/c/send' ? send : usual(method, path, params));
  const page = await openPage({ session, answer });
  await page.open(7);
  await type(page, '第一条，很长');
  send = onItsWay().promise;
  await type(page, '第二条');
  page.$('text').value = '正在打的';
  page.$('text').fire('input');
  await page.reconnect();
  assert.equal(page.$('text').value, '正在打的', 'both are still in the thread, to be tried again: nothing comes back yet');
  assert.deepEqual(page.thread(), ['早先的', '第一条，很长', '第二条']);

  const again = await openPage({ session, answer });
  assert.deepEqual(again.thread(), ['早先的']);
  assert.equal(again.$('text').value, '第一条，很长\n第二条\n正在打的');
  await again.open(8);
  assert.equal(again.$('text').value, '');

  await again.open(7);
  send = { id: 2 };
  again.$('composer').fire('submit');
  await settle();
  const last = await openPage({ session, answer });
  assert.equal(last.$('text').value, '');
});

test('a message the service has does not come back as a draft, whether or not its answer arrived', async () => {
  const session = memoryStorage();
  const messages = { 7: [] };
  const usual = service({ conversations: [conversation(7)], messages });
  let answered = true;
  const page = await openPage({ session, answer: (method, path, params, body) => {
    if (path !== '/c/send') return usual(method, path, params);
    messages[7].push(message(messages[7].length + 1, 7, body.content, { from: 'me', client_id: body.client_id }));
    return answered ? { id: messages[7].length } : lost;
  } });
  await page.open(7);
  await type(page, '答复到了');
  assert.deepEqual([...session.data.keys()].filter((key) => key !== 'zcb.console.open'), [], 'nothing of it is kept');
  answered = false;
  await type(page, '答复丢了');
  const again = await openPage({ session, answer: usual });
  assert.deepEqual(again.thread(), ['答复到了', '答复丢了']);
  assert.equal(again.$('text').value, '');
  assert.deepEqual([...session.data.keys()].filter((key) => key !== 'zcb.console.open'), []);
});

test('the messages did not load after the reload: the text waits for them, and is not lost', async () => {
  const session = memoryStorage();
  const usual = service({ conversations: [conversation(7)], messages: { 7: [] } });
  const page = await openPage({ session, answer: (method, path, params) => (path === '/c/send' ? lost : usual(method, path, params)) });
  await page.open(7);
  await type(page, '没发出去');
  let failing = true;
  const again = await openPage({ session, answer: (method, path, params) => (failing && path === '/c/messages' ? away : usual(method, path, params)) });
  assert.equal(again.$('text').value, '');
  failing = false;
  await again.reconnect();
  assert.equal(again.$('text').value, '没发出去');
});



test('the sessions of the machine chosen before are not listed when they come late, nor those of a form closed since', async () => {
  const slow = [onItsWay(), onItsWay(), onItsWay()];
  const session = (id) => ({ sessions: [{ session_id: id, backend: 'claude', title: id, cwd: '/home/demo', last_ts: 1 }], has_more: false });
  let asked = 0;
  const usual = service({ conversations: [], messages: {} });
  const page = await openPage({ answer: (method, path, params) => (path === '/c/sessions' ? slow[asked++].promise : usual(method, path, params)) });
  const listed = () => page.$('attach-list').querySelectorAll('.attach-row').map((row) => row.dataset.id);
  page.$('new-button').click();
  page.$('new-tab-attach').click();
  await settle();
  page.$('new-machine').value = '2';
  page.$('new-machine').fire('change');
  await settle();
  assert.deepEqual(page.asked('/c/sessions').map((request) => request.params.machine), [undefined, '2']);
  slow[1].arrive(session('on-machine-2'));
  await settle();
  slow[0].arrive(session('on-machine-1'));
  await settle();
  assert.deepEqual(listed(), ['on-machine-2']);

  page.$('attach-backend').fire('change');
  await settle();
  page.$('new-cancel').click();
  page.$('new-button').click();
  slow[2].arrive(session('of-the-closed-form'));
  await settle();
  assert.deepEqual(listed(), []);
});



test('a message that arrives while a search hit\'s window is loading makes no hole in the conversation', async () => {
  const hit = onItsWay();
  const range = (from, to) => Array.from({ length: to - from + 1 }, (_, i) => message(from + i, 7, String(from + i)));
  const usual = service({ conversations: [conversation(7)], messages: {} });
  let newest = 9;
  const page = await openPage({ answer: (method, path, params) => {
    if (path !== '/c/messages') return usual(method, path, params);
    if (params.around) return hit.promise;
    if (params.after) return { messages: range(Number(params.after) + 1, newest), has_more: true, has_newer: false };
    return { messages: range(1, newest), has_more: false };
  } });
  await page.openAt(7, 2);
  assert.equal(page.asked('/c/messages')[0].params.around, '2');
  newest = 10;
  await page.event('message', message(10, 7, '10'));
  hit.arrive({ messages: range(1, 4), has_more: false, has_newer: true });
  await settle();
  assert.deepEqual(page.thread(), ['1', '2', '3', '4']);
  assert.equal(page.$('jump').hidden, false, 'there is more further down');
  page.$('thread').fire('scroll');
  await settle();
  assert.equal(page.asked('/c/messages').pop().params.after, '4');
  assert.deepEqual(page.thread(), ['1', '2', '3', '4', '5', '6', '7', '8', '9', '10']);
});

test('what arrives while the window is loading is shown after it when the window reaches the newest message', async () => {
  const hit = onItsWay();
  const usual = service({ conversations: [conversation(7)], messages: {} });
  const page = await openPage({ answer: (method, path, params) => (path === '/c/messages' ? hit.promise : usual(method, path, params)) });
  await page.openAt(7, 2);
  await page.event('message', message(3, 7, '刚到的'));
  hit.arrive({ messages: [message(1, 7, '甲'), message(2, 7, '乙')], has_more: false, has_newer: false });
  await settle();
  assert.deepEqual(page.thread(), ['甲', '乙', '刚到的']);
});
