

import test from 'node:test';
import assert from 'node:assert/strict';
import { openPage, service, conversation, message, settle } from './page_harness.mjs';

const { createDoubleTap, canEnlarge } = await import('../../zcb_console/static/js/reader.js');

test('two taps on one message within 300 ms and close together are a double tap; a third begins anew', () => {
  const taps = createDoubleTap();
  assert.equal(taps.tap(7, 100, 100, 1000), false);
  assert.equal(taps.tap(7, 110, 92, 1290), true);
  assert.equal(taps.tap(7, 110, 92, 1400), false, 'the third is a first');
  assert.equal(taps.tap(7, 110, 92, 1701), false, 'too late, and a first again');
  assert.equal(taps.tap(7, 110, 130, 1800), false, 'too far away');
  assert.equal(taps.tap(8, 110, 130, 1900), false, 'another message');
  assert.equal(taps.tap(null, 110, 130, 1950), false, 'a tap on a link counts for nothing');
  assert.equal(taps.tap(8, 110, 130, 2000), false, 'and ends what was begun');
});

test('only messages that are text are enlarged', () => {
  const entry = (type, content) => ({ type, data: { content } });
  assert.ok(canEnlarge(entry('me', '话')) && canEnlarge(entry('bot', '话')));
  for (const type of ['card', 'ask', 'askold', 'tell', 'action']) assert.equal(canEnlarge(entry(type, '话')), false, type);
  assert.equal(canEnlarge(entry('bot', '')), false);
});

test('the message\'s menu offers it, not for a progress card; Escape closes it, and so does leaving the conversation', async () => {
  const page = await openPage({ answer: service({ conversations: [conversation(1)],
    messages: { 1: [message(1, 1, '进度', { kind: 'progress' }), message(2, 1, '一段话')] } }) });
  page.$('reader-layer').hidden = true;
  page.$('msg-menu').hidden = true;
  await page.open(1);
  const more = page.$('messages').querySelectorAll('.msg-more');
  more[0].click();
  assert.equal(page.$('msg-menu-enlarge').hidden, true);
  page.$('msg-menu-close').click();
  const enlarge = () => {
    more[1].click();
    assert.equal(page.$('msg-menu-enlarge').hidden, false);
    page.$('msg-menu-enlarge').click();
    assert.equal(page.$('msg-menu').hidden, true);
    assert.equal(page.$('reader-layer').hidden, false);
    assert.equal(page.$('reader-body').textContent, '一段话');
  };
  enlarge();
  page.$('reader-close').click();
  assert.equal(page.$('reader-layer').hidden, true);
  assert.equal(page.$('reader-body').textContent, '');
  enlarge();
  page.$('back-button').click();
  await settle();
  assert.equal(page.$('reader-layer').hidden, true);
});


async function enlarged() {
  const page = await openPage({ touch: true, answer: service({ conversations: [conversation(1)],
    messages: { 1: [message(1, 1, '一段话'), message(2, 1, '另一段')] } }) });
  page.$('reader-layer').hidden = true;
  await page.open(1);
  const tap = (node, at) => node.fire('click', { clientX: 100, clientY: 100, timeStamp: at });
  const bodies = page.$('messages').querySelectorAll('.msg > .body');
  tap(bodies[0], 1000);
  assert.equal(page.$('reader-layer').hidden, true, 'one tap is nothing');
  tap(bodies[0], 1200);
  assert.equal(page.$('reader-layer').hidden, false);
  assert.equal(page.$('reader-body').textContent, '一段话');
  return { page, bodies, tap, shown: () => !page.$('reader-layer').hidden, reader: page.$('reader-scroll') };
}

test('two taps bring the enlarged message back; the second tap that opened it is not the first of those', async () => {
  const { tap, shown, reader } = await enlarged();
  tap(reader, 1300);
  assert.equal(shown(), true, 'a third tap right after the opening pair closes nothing');
  tap(reader, 1700);
  assert.equal(shown(), true, 'too late for the one before');
  tap(reader, 1900);
  assert.equal(shown(), false);
});

test('the taps that close it do not open the message under the finger; two new ones do', async () => {
  const { page, bodies, tap, shown, reader } = await enlarged();
  tap(reader, 5000);
  tap(reader, 5200);
  assert.equal(shown(), false);
  tap(bodies[1], 5300);
  assert.equal(shown(), false, 'a third tap right after the closing pair opens nothing');
  tap(bodies[1], 9000);
  tap(bodies[1], 9200);
  assert.equal(shown(), true);
  assert.equal(page.$('reader-body').textContent, '另一段');
});

test('two taps on a link or a button in it, or while text is selected, leave it open; with a mouse they do nothing', async () => {
  const { page, tap, shown, reader } = await enlarged();
  const link = reader.appendChild(document.createElement('a'));
  tap(link, 5000);
  tap(link, 5100);
  assert.equal(shown(), true, 'a link');
  let selected = true;
  globalThis.getSelection = () => ({ isCollapsed: !selected, rangeCount: 0, removeAllRanges() {} });
  try {
    reader.fire('pointerdown');
    tap(reader, 6000);
    reader.fire('pointerdown');
    tap(reader, 6100);
    assert.equal(shown(), true, 'some text is selected');
    selected = false;
    reader.fire('pointerdown');
    tap(reader, 7000);
    reader.fire('pointerdown');
    tap(reader, 7100);
    assert.equal(shown(), false);
  } finally {
    delete globalThis.getSelection;
  }
  const mouse = await openPage({ answer: service({ conversations: [conversation(1)], messages: { 1: [message(1, 1, '一段话')] } }) });
  mouse.$('reader-layer').hidden = true;
  await mouse.open(1);
  const body = mouse.$('messages').querySelector('.msg > .body');
  tap(body, 1000);
  tap(body, 1100);
  assert.equal(mouse.$('reader-layer').hidden, true, 'a double click selects a word');
});
