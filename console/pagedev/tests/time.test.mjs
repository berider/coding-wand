
import test from 'node:test';
import assert from 'node:assert/strict';

process.env.TZ = 'Asia/Tokyo';
const { deletedIn, formatStamp, setClock, now } = await import('../../zcb_console/static/js/time.js');
const { setLanguage } = await import('../../zcb_console/static/js/texts.js');

const at = (iso) => new Date(iso).getTime();
const NOW = at('2026-12-22T14:30:00+09:00');

test('today shows as the hour, another day as the date, another year with the year', () => {
  setClock(() => NOW);
  assert.equal(now(), NOW);
  assert.equal(formatStamp(at('2026-12-22T14:05:00+09:00') / 1000), '14:05');
  assert.equal(formatStamp(at('2026-12-22T00:00:00+09:00') / 1000), '00:00');
  assert.equal(formatStamp(at('2026-12-22T09:07:00+09:00') / 1000), '09:07');
  assert.equal(formatStamp(at('2026-12-21T23:59:00+09:00') / 1000), '12月21日');
  assert.equal(formatStamp(at('2026-01-03T08:00:00+09:00') / 1000), '1月3日');
  assert.equal(formatStamp(at('2025-12-30T08:00:00+09:00') / 1000), '2025年12月30日');
  setClock(null);
});

test('a message\'s stamp adds the hour to a date; today stays the hour alone', () => {
  setClock(() => NOW);
  assert.equal(formatStamp(at('2026-12-22T14:05:00+09:00') / 1000, true), '14:05');
  assert.equal(formatStamp(at('2026-12-21T23:59:00+09:00') / 1000, true), '12月21日 23:59');
  assert.equal(formatStamp(at('2025-12-30T08:04:00+09:00') / 1000, true), '2025年12月30日 08:04');
  setClock(null);
});

test('the clock decides what "today" is', () => {
  const ts = at('2026-12-22T23:50:00+09:00') / 1000;
  setClock(() => at('2026-12-22T23:59:00+09:00'));
  assert.equal(formatStamp(ts), '23:50');
  setClock(() => at('2026-12-23T00:01:00+09:00'));
  assert.equal(formatStamp(ts), '12月22日');
  setClock(null);
  assert.equal(formatStamp(ts, false, at('2026-12-22T23:59:00+09:00')), '23:50', 'or the moment given');
});

test('a missing or broken time shows as nothing', () => {
  for (const value of [0, null, undefined, NaN, 'x', -5, Infinity]) assert.equal(formatStamp(value), '');
});


test('an archived worker says in how many days it is deleted, counted down in whole days', () => {
  const DAY = 86400;
  const ts = NOW / 1000;
  setClock(() => NOW);
  assert.equal(deletedIn(ts + 7 * DAY), '7 天后删除');
  assert.equal(deletedIn(ts + 6 * DAY + 1), '7 天后删除', 'seven from seven days down to just over six');
  assert.equal(deletedIn(ts + 6 * DAY), '6 天后删除');
  assert.equal(deletedIn(ts + DAY + 1), '2 天后删除');
  assert.equal(deletedIn(ts + DAY), '1 天内删除', 'the last day');
  assert.equal(deletedIn(ts + 60), '1 天内删除');
  assert.equal(deletedIn(ts - 300), '1 天内删除', 'past it, until the service\'s next round');
  setClock(null);
  assert.equal(deletedIn(ts + 3 * DAY, NOW), '3 天后删除', 'or the moment given');
});

test('a conversation that is no archived worker says nothing of it', () => {
  for (const value of [undefined, null, 0, -5, NaN, Infinity, '1798000000', {}]) assert.equal(deletedIn(value, NOW), '');
});

test('the same line in English', () => {
  try {
    setLanguage('en');
    assert.equal(deletedIn(NOW / 1000 + 5 * 86400, NOW), 'deleted in 5 days');
    assert.equal(deletedIn(NOW / 1000 + 3600, NOW), 'deleted within a day');
  } finally {
    setLanguage('zh');
  }
});
