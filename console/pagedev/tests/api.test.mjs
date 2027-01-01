import test from 'node:test';
import assert from 'node:assert/strict';
import { api } from '../../zcb_console/static/js/api.js';

test('a connection lost after the headers is still a lost reply', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => new Response('{"id":'));
  await assert.rejects(api.send(17, 'hello', 'try-once'), { status: 0, code: 'NETWORK' });
  await assert.rejects(api.conversations(), { status: 0, code: 'NETWORK' });
});

test('an unreadable error body still carries its status, and an empty JSON object is a reply', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('offline', { status: 503 }));
  await assert.rejects(api.conversations(), { status: 503, code: 'HTTP_503' });
  fetch.mock.mockImplementation(async () => new Response('{}'));
  assert.deepEqual(await api.read(17), {});
});
