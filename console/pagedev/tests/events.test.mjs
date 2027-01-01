

import test from 'node:test';
import assert from 'node:assert/strict';
import { createSseParser, streamStale } from '../../zcb_console/static/js/events.js';

function parse(chunks) {
  const seen = [];
  const parser = createSseParser((type, data) => seen.push([type, data]));
  for (const chunk of chunks) parser.push(chunk);
  return seen;
}

test('events with their type and data; an event without a type is "message"', () => {
  assert.deepEqual(parse(['event: update\ndata: {"id":1}\n\ndata: {"id":2}\n\n']), [['update', '{"id":1}'], ['message', '{"id":2}']]);
});

test('comment lines and unknown fields are passed over; an event needs data', () => {
  assert.deepEqual(parse([': hello\n\n: ping\n\nid: 7\nretry: 1000\nevent: conversation\ndata: {}\n\nevent: empty\n\n']),
    [['conversation', '{}']]);
});

test('pieces may end anywhere: in a line, between the two characters of a line end', () => {
  const whole = 'event: message\r\ndata: {"content":"第一行"}\r\n\r\nevent: reactions\ndata: {"id":3}\n\n';
  for (let cut = 1; cut < whole.length; cut++) {
    assert.deepEqual(parse([whole.slice(0, cut), whole.slice(cut)]),
      [['message', '{"content":"第一行"}'], ['reactions', '{"id":3}']], 'cut at ' + cut);
  }
  assert.deepEqual(parse(whole.split('')), [['message', '{"content":"第一行"}'], ['reactions', '{"id":3}']], 'one character at a time');
});

test('several data lines are joined; the space after the colon is optional; nothing comes before the blank line', () => {
  assert.deepEqual(parse(['data:{"a":\ndata: 1}\n\n']), [['message', '{"a":\n1}']]);
  assert.deepEqual(parse(['event: update\ndata: {"id":1}\n']), [], 'not complete yet');
});

test('a stream that was silent for as long as the watchdog allows is stale, however late the timer is', () => {
  const watchdog = 50000;
  const seen = 1000000;
  assert.equal(streamStale(true, seen, seen + 1000, watchdog), false, 'a moment ago');
  assert.equal(streamStale(true, seen, seen + watchdog - 1, watchdog), false);
  assert.equal(streamStale(true, seen, seen + watchdog, watchdog), true);
  assert.equal(streamStale(true, seen, seen + 8 * 3600 * 1000, watchdog), true, 'a phone that slept through the night');

  assert.equal(streamStale(false, seen, seen + 8 * 3600 * 1000, watchdog), false);

  assert.equal(streamStale(true, seen, seen - 60000, watchdog), false);
});
