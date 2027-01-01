

import test from 'node:test';
import assert from 'node:assert/strict';
import { openPage, service, conversation, settle } from './page_harness.mjs';

const listed = (page) => page.$('conv-list').querySelectorAll('.conv-name').map((node) => node.textContent);
const shown = (page) => ['app-name', 'search-button', 'new-button', 'search-box', 'search-off'].filter((id) => !page.$(id).hidden);
const CLOSED = ['app-name', 'search-button', 'new-button'];

async function type(page, text) {
  page.$('search').value = text;
  page.$('search').fire('input');
  await settle();
}

test('the magnifier turns the bar into the field; its button and Escape empty it and bring the title back', async () => {
  const page = await openPage({ answer: service({ conversations: [conversation(1, { title: '甲' }), conversation(2, { title: '乙' })], messages: {} }) });
  assert.deepEqual(shown(page), CLOSED);
  for (const close of [() => page.$('search-off').click(), () => page.$('search').fire('keydown', { key: 'Escape' })]) {
    page.$('search-button').click();
    assert.deepEqual(shown(page), ['search-box', 'search-off']);
    await type(page, '乙');
    assert.deepEqual(listed(page), ['乙']);
    assert.equal(page.$('search-messages').hidden, false, 'the way on to the messages is offered as before');
    close();
    await settle();
    assert.deepEqual(shown(page), CLOSED);
    assert.equal(page.$('search').value, '');
    assert.deepEqual(listed(page), ['乙', '甲'], 'every conversation again');
    assert.equal(page.$('search-messages').hidden, true);
  }
});

test('Escape that belongs to an input method closes nothing', async () => {
  const page = await openPage({ answer: service({ conversations: [conversation(1)], messages: {} }) });
  page.$('search-button').click();
  page.$('search').fire('keydown', { key: 'Escape', isComposing: true });
  assert.deepEqual(shown(page), ['search-box', 'search-off']);
});
