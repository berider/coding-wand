
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { tellArgs, isTellCard, tellHead, tellState } from '../../zcb_console/static/js/tellcard.js';

test('a press names the proposal and the card it was made under', () => {
  assert.equal(tellArgs('ok', 3, 1234), 'ok 3 @1234');
  assert.equal(tellArgs('no', 12, 7), 'no 12 @7');

  assert.match(tellArgs('ok', 3, 1234), /^(?:ok|no) [0-9]{1,9} @[0-9]{1,18}$/);
});

test('a card is a message of kind tell with the service\'s card; anything else is the Bot\'s text', () => {
  const card = { number: 3, to: '前端联调', state: 'waiting', at: null, why: null, text: '改好了' };
  assert.ok(isTellCard({ kind: 'tell', card: card }));
  assert.ok(isTellCard({ kind: 'tell', card: Object.assign({}, card, { state: 'sent', at: '14:31' }) }));
  assert.ok(!isTellCard({ kind: 'tell' }), 'the service read no card from it');
  assert.ok(!isTellCard({ kind: '', card: card }), 'only kind tell');
  assert.ok(!isTellCard({ kind: 'ask', card: card }));
  assert.ok(!isTellCard({ kind: 'tell', card: { number: '3', state: 'waiting' } }), 'a number that is no number');
  assert.ok(!isTellCard({ kind: 'tell', card: { number: 3 } }), 'no state');
  assert.ok(!isTellCard(null));
});

test('the head comes from the card\'s fields', () => {
  const card = { number: 3, to: '前端联调', state: 'waiting', at: null, why: null, text: 'x' };
  assert.deepEqual(tellHead(card), ['📨 第 3 条 · 转给「前端联调」', '等你同意']);
  assert.deepEqual(tellHead(Object.assign({}, card, { state: 'sent', at: '14:31' })), ['📨 第 3 条 · 转给「前端联调」', '已发送 · 14:31']);
  assert.deepEqual(tellHead(Object.assign({}, card, { state: 'not_sent', why: '你选了不发' }))[1], '没有发：你选了不发');
  assert.deepEqual(tellHead(Object.assign({}, card, { state: 'later' }))[1], 'later', 'a state the page does not know, as it is');

  const there = Object.assign({}, card, { machine: '家里' });
  assert.deepEqual(tellHead(there), ['📨 第 3 条 · 转给「前端联调」（机器「家里」）', '等你同意']);
  assert.deepEqual(tellHead(Object.assign({}, there, { state: 'sent', at: '14:31' })), ['📨 第 3 条 · 转给「前端联调」（机器「家里」）', '已发送 · 14:31']);

  for (const state of ['waiting', 'not_sent']) {
    const gone = Object.assign({}, there, { state: state, why: 'x', delivered: true });
    assert.equal(tellState(gone), 'sent');
    assert.equal(tellHead(gone)[1], '已发送');
    assert.equal(tellHead(gone, true)[1], '已发送');
  }
  assert.equal(tellHead(Object.assign({}, there, { state: 'sent', at: '14:31', delivered: true }))[1], '已发送 · 14:31');
  assert.equal(tellState(there), 'waiting');

  assert.equal(tellHead(card, true)[1], '机器已移除，发不了');
  assert.equal(tellHead(Object.assign({}, card, { state: 'sent', at: '14:31' }), true)[1], '已发送 · 14:31', 'what was decided stays as it was');
});

test('the text that will be delivered is never put through the Markdown renderer: it is shown as plain text', () => {
  const src = readFileSync(new URL('../../zcb_console/static/js/tellcard.js', import.meta.url), 'utf8');
  assert.doesNotMatch(src, /from '\.\/(render|markdown|sanitize)\.js'/);
  assert.doesNotMatch(src, /innerHTML|insertAdjacentHTML/);
  assert.match(src, /querySelector\('\.tell-text'\)\.textContent = card\.text;/);
  const css = readFileSync(new URL('../../zcb_console/static/asks.css', import.meta.url), 'utf8');
  const rule = /\.tell-text \{[^}]*\}/.exec(css)[0];
  assert.match(rule, /white-space: pre-wrap;/);
  assert.match(rule, /overflow-wrap: anywhere;/);
  assert.doesNotMatch(rule, /max-height|overflow: hidden|text-overflow|line-clamp/, 'nothing of it cut or folded');

  const thread = readFileSync(new URL('../../zcb_console/static/js/thread.js', import.meta.url), 'utf8');
  const fill = thread.slice(thread.indexOf('function fill(entry, body)'));
  assert.ok(fill.indexOf("if (entry.type === 'tell') return deps.tell.fill(") < fill.indexOf('renderBody('));
});
