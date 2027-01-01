

import test from 'node:test';
import assert from 'node:assert/strict';
import { openPage, service, conversation, message, settle } from './page_harness.mjs';

const large = (page) => page.$('conv').classList.contains('is-writing');

async function write(page, text) {
  page.$('text').value = text;
  page.$('text').fire('input');
  await settle();
}

test('the button makes the input large and back; Escape brings it back; the text is the same all along', async () => {
  const page = await openPage({ answer: service({ conversations: [conversation(1)], messages: { 1: [message(1, 1, '答')] } }) });
  await page.open(1);
  await write(page, '第一段');
  assert.equal(large(page), false);
  page.$('composer-grow').click();
  assert.equal(large(page), true);
  assert.equal(page.$('composer-grow').getAttribute('aria-label'), '缩回输入框');
  await write(page, '第一段\n第二段');
  page.$('composer-grow').click();
  assert.equal(large(page), false);
  assert.equal(page.$('composer-grow').getAttribute('aria-label'), '放大输入框');
  assert.equal(page.$('text').value, '第一段\n第二段');
  page.$('composer-grow').click();
  page.$('composer').fire('keydown', { key: 'Escape', isComposing: true });
  assert.equal(large(page), true, 'an input method\'s own Escape');
  page.$('composer').fire('keydown', { key: 'Escape' });
  assert.equal(large(page), false);
  assert.equal(page.$('text').value, '第一段\n第二段');
});

test('sending brings it back, and so does going to another conversation, whose own draft it then shows', async () => {
  const page = await openPage({ answer: service({ conversations: [conversation(1), conversation(2)], messages: {} }) });
  await page.open(1);
  await write(page, '  ');
  page.$('composer-grow').click();
  page.$('composer').fire('submit');
  assert.equal(large(page), true, 'nothing to send: nothing happened');
  await write(page, '长的一段');
  page.$('composer').fire('submit');
  await settle();
  assert.equal(large(page), false);
  assert.equal(page.$('text').value, '');
  assert.equal(page.asked('/c/send')[0].body.content, '长的一段');
  await write(page, '草稿一');
  page.$('composer-grow').click();
  await page.open(2);
  assert.equal(large(page), false);
  assert.equal(page.$('text').value, '');
  await page.open(1);
  assert.equal(page.$('text').value, '草稿一');
});
