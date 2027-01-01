

import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeHistory, normalizeUsage, usageAsksAgain, USAGE_AGAIN_MS, USAGE_GIVE_UP_MS } from '../../zcb_console/static/js/records.js';
import { sessionEnds, daysLeft, warnsOfEnd, WARN_DAYS, CODE_DAYS } from '../../zcb_console/static/js/expiry.js';

const DAY = 86400;
const NOW = 1800000000;

test('a page of the record: turns as they came, the cursor as it came', () => {
  const page = normalizeHistory({ turns: [{ ts: null, user: 'q1', answer: 'a1' }, { ts: 1799990000, user: 'q2', answer: 'a2', cut: true }], before: '25' });
  assert.deepEqual(page, { turns: [{ user: 'q1', answer: 'a1', ts: null, cut: false }, { user: 'q2', answer: 'a2', ts: 1799990000, cut: true }], before: '25' });
  assert.equal(normalizeHistory({ turns: [], before: null }).before, null, 'the record\'s start');
});

test('a page of another shape gives nothing to show and the record\'s start, never an error', () => {
  for (const junk of [null, undefined, 'text', 7, [], {}, { turns: 'no list' }, { turns: [null, 5, 'x', {}, { user: 5, answer: [] }, { user: '  ', answer: '' }] }]) {
    assert.deepEqual(normalizeHistory(junk), { turns: [], before: null }, JSON.stringify(junk));
  }

  assert.equal(normalizeHistory({ turns: [], before: 25 }).before, null);
  assert.equal(normalizeHistory({ turns: [], before: '' }).before, null);

  assert.equal(normalizeHistory({ turns: [{ user: 'only asked' }, { answer: 'only answered' }] }).turns.length, 2);
});

test('the usage text: its three fields, each of its type', () => {
  assert.deepEqual(normalizeUsage({ text: '**x**', at: 1800000000, pending: false, more: 1 }), { text: '**x**', at: 1800000000, pending: false });
  assert.deepEqual(normalizeUsage({ text: '', at: null, pending: true }), { text: '', at: null, pending: true });
  for (const junk of [null, undefined, 'text', {}, { text: 5, at: 'now', pending: 'yes' }]) {
    assert.deepEqual(normalizeUsage(junk), { text: '', at: null, pending: false });
  }
});

test('a reading that is still on its way is asked for again by the page itself, for two minutes', () => {
  assert.deepEqual([USAGE_AGAIN_MS, USAGE_GIVE_UP_MS], [4000, 120000]);
  for (const waited of [0, 6000, 60000, 119999]) assert.equal(usageAsksAgain({ pending: true }, waited), true, String(waited));
  assert.equal(usageAsksAgain({ pending: true }, 120000), false, 'said, and left to the refresh button');
  assert.equal(usageAsksAgain({ pending: false }, 0), false, 'it is there');
});

test('the session\'s end: the login module\'s own word when it says it', () => {
  const state = { session_ends: NOW + 10 * DAY, devices: [{ id: 3, created: NOW - 200 * DAY, current: true }] };
  assert.deepEqual(sessionEnds(state, null), { ends: NOW + 10 * DAY, exact: true });
  assert.deepEqual(sessionEnds(state, NOW - DAY), { ends: NOW + 10 * DAY, exact: true }, 'the page\'s own note does not count then');
});

test('the session\'s end, not said: the device\'s enrolment or the page\'s own last code, plus the 90 days', () => {
  assert.equal(CODE_DAYS, 90);
  const state = { devices: [{ id: 2, created: NOW - 300 * DAY, current: false }, { id: 3, created: NOW - 80 * DAY, current: true }] };
  assert.deepEqual(sessionEnds(state, null), { ends: NOW + 10 * DAY, exact: false });
  assert.deepEqual(sessionEnds(state, NOW - 5 * DAY), { ends: NOW + 85 * DAY, exact: false }, 'a code given since moves it');
  assert.deepEqual(sessionEnds(state, NOW - 100 * DAY), { ends: NOW + 10 * DAY, exact: false }, 'a code from before this enrolment does not');
  for (const junk of [null, undefined, 'x', {}, { devices: 'none' }, { devices: [{ id: 3, created: NOW, current: false }] }, { devices: [{ current: true }] }, { session_ends: 'soon' }]) {
    assert.equal(sessionEnds(junk, null), null, JSON.stringify(junk));
  }
});

test('the bar: from 14 days before the end; whole days left; nothing claimed about an end that is past', () => {
  assert.equal(WARN_DAYS, 14);
  const end = (days) => ({ ends: NOW + days * DAY, exact: true });
  assert.equal(warnsOfEnd(end(15), NOW), false);
  assert.equal(warnsOfEnd(end(14), NOW), true);
  assert.equal(warnsOfEnd(end(0.01), NOW), true);
  assert.equal(warnsOfEnd(end(0), NOW), false);
  assert.equal(warnsOfEnd(end(-3), NOW), false, 'worked out wrong (a code was given elsewhere): the page says nothing');
  assert.equal(warnsOfEnd(null, NOW), false);
  assert.equal(daysLeft(NOW + 10 * DAY, NOW), 10);
  assert.equal(daysLeft(NOW + 9.2 * DAY, NOW), 10);
  assert.equal(daysLeft(NOW + 0.3 * DAY, NOW), 1);
  assert.equal(daysLeft(NOW - DAY, NOW), 0);
});
