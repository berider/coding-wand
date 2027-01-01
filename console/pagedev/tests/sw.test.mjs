


import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

function worker(network) {
  const listeners = {};
  const store = new Map([['/static/app.css', { cached: '/static/app.css' }], ['/', { cached: '/' }]]);
  const put = [];
  const context = {
    URL: URL, Promise: Promise,
    Request: function (url) { this.url = url; },
    Response: { error: () => ({ error: true }) },
    self: { location: { origin: 'https://console.test' }, addEventListener: (type, fn) => { listeners[type] = fn; } },
    caches: {
      open: async () => ({ put: async (key) => { put.push(key); } }),
      match: async (key) => store.get(key),
    },
    fetch: network,
  };
  context.self.skipWaiting = () => {};
  vm.runInNewContext(readFileSync(new URL('../../zcb_console/static/sw.js', import.meta.url), 'utf8'), context);
  return {
    put: put,
    ask: function (url, mode) {
      let answer = null;
      listeners.fetch({ request: { method: 'GET', url: 'https://console.test' + url, mode: mode || 'no-cors' },
        respondWith: (p) => { answer = p; } });
      return answer;
    },
  };
}

const answer = (status) => ({ ok: status >= 200 && status < 300, status: status, type: 'basic', clone() { return this; } });

test('an answer that is ok is the answer, and is kept', async () => {
  const sw = worker(async () => answer(200));
  assert.equal((await sw.ask('/static/app.css')).status, 200);
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(sw.put, ['/static/app.css']);
});

test('429, 503, 502 from the network: the cached copy; none cached: the network\'s answer', async () => {
  for (const status of [429, 503, 502]) {
    const sw = worker(async () => answer(status));
    assert.deepEqual(await sw.ask('/static/app.css'), { cached: '/static/app.css' }, String(status));
    assert.deepEqual(await sw.ask('/', 'navigate'), { cached: '/' }, 'the page itself');
    assert.equal((await sw.ask('/static/js/main.js')).status, status, 'not in the cache');
    assert.deepEqual(sw.put, [], 'a bad answer is never kept');
  }
});

test('no answer at all: the cached copy; nothing but the shell is touched', async () => {
  const sw = worker(async () => { throw new Error('offline'); });
  assert.deepEqual(await sw.ask('/static/app.css'), { cached: '/static/app.css' });
  for (const path of ['/c/conversations', '/auth/', '/user_uploads/1/x.png', '/static/not-listed.js']) {
    assert.equal(sw.ask(path), null, path);
  }
});
