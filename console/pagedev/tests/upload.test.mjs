



import test from 'node:test';
import assert from 'node:assert/strict';
import {
  runUpload, clampChunk, waitAfter, isRetryable, MAX_FAILURES, WAITS_MS, STALL_MS, REQUEST_TIMEOUT_MS, MIN_CHUNK,
  MAX_CHUNK, DEFAULT_CHUNK,
} from '../../zcb_console/static/js/upload.js';
import { discardUpload } from '../../zcb_console/static/js/api.js';

const KB = 1024;


function makeFile(size, name) {
  const bytes = new Uint8Array(size);
  for (let i = 0; i < size; i += 1) bytes[i] = i % 251;
  return {
    name: name || '设计稿.bin', size: size, bytes: bytes,
    slice: function (a, b) { return { start: a, end: b, size: b - a, bytes: bytes.subarray(a, b) }; },
  };
}

function fail(status, code, extra) {
  const err = new Error(code);
  err.status = status;
  err.code = code;
  return Object.assign(err, extra || {});
}

function tick() {
  return new Promise(function (resolve) { setTimeout(resolve, 0); });
}



class FakeServer {
  constructor(chunk) {
    this.chunk = chunk === undefined ? 256 * KB : chunk;
    this.uploads = new Map();
    this.log = [];
    this.parts = [];
    this.starts = [];
    this.states = [];
    this.cancels = [];
    this.aborts = 0;
    this.next = 1;
  }

  open(size, name) {
    const id = 'up' + this.next++;
    this.uploads.set(id, { id: id, name: name, size: size, chunks: [], offset: 0, done: null });
    return id;
  }


  data(id) {
    const u = this.uploads.get(id);
    const all = new Uint8Array(u.offset);
    let at = 0;
    u.chunks.forEach(function (c) { all.set(c, at); at += c.length; });
    return all;
  }

  append(u, bytes) {
    u.chunks.push(bytes.slice());
    u.offset += bytes.length;
    if (u.offset === u.size) {
      u.done = { id: 40 + this.next, url: '/user_uploads/2/ab/x/' + encodeURIComponent(u.name), name: u.name, size: u.size,
        type: 'application/octet-stream' };
    }
  }

  transport() {
    const self = this;
    return {
      start: function (name, size) {
        self.log.push(['start', name, size]);
        const script = self.starts.shift();
        if (script) return script(name, size);
        const id = self.open(size, name);
        const answer = { id: id, offset: 0, size: size };
        if (self.chunk !== null) answer.chunk = self.chunk;
        return Promise.resolve(answer);
      },
      part: function (id, offset, blob, onSent) {
        self.log.push(['part', id, offset, blob.start, blob.end]);
        const action = self.parts.shift() || 'ok';
        const u = self.uploads.get(id);
        if (action === 'hang') {
          let reject;
          const promise = new Promise(function (res, rej) { reject = rej; });
          return { promise: promise, abort: function () { self.aborts += 1; reject(fail(0, 'ABORTED')); } };
        }
        const call = { abort: function () { self.aborts += 1; } };
        call.promise = new Promise(function (resolve, reject) {
          if (!u) return reject(fail(404, 'NO_UPLOAD'));
          if (u.done) return resolve(Object.assign({ done: true }, u.done));
          if (offset !== u.offset) return reject(fail(409, 'OFFSET', { offset: u.offset }));
          if (action.fail) return reject(fail(action.fail, action.code || 'HTTP_' + action.fail));
          if (action === 'forget') {

            self.uploads.delete(id);
            return reject(fail(404, 'NO_UPLOAD'));
          }
          if (action.ahead !== undefined) {

            self.append(u, blob.bytes.subarray(0, action.ahead));
            return reject(fail(409, 'OFFSET', { offset: u.offset }));
          }
          if (action.break !== undefined) {

            self.append(u, blob.bytes.subarray(0, action.break));
            onSent(Math.min(blob.size, action.break + 50 * KB));
            return reject(fail(0, 'NETWORK'));
          }
          onSent(Math.floor(blob.size / 2));
          onSent(blob.size);
          self.append(u, blob.bytes);
          if (action === 'lost') return reject(fail(0, 'NETWORK'));
          resolve(u.done ? Object.assign({ done: true }, u.done) : { offset: u.offset });
        });
        return call;
      },
      state: function (id) {
        self.log.push(['state', id]);
        const script = self.states.shift();
        if (script) return script(id);
        const u = self.uploads.get(id);
        if (!u) return Promise.reject(fail(404, 'NO_UPLOAD'));
        if (u.done) return Promise.resolve(Object.assign({ done: true }, u.done));
        return Promise.resolve({ offset: u.offset, size: u.size });
      },
      cancel: function (id) {
        self.log.push(['cancel', id]);
        self.cancels.push(id);
        const u = self.uploads.get(id);
        if (u && !u.done) self.uploads.delete(id);
        return Promise.resolve({});
      },
    };
  }

  kinds() {
    return this.log.map(function (entry) { return entry[0]; });
  }

  partOffsets() {
    return this.log.filter(function (e) { return e[0] === 'part'; }).map(function (e) { return e[2]; });
  }
}


function upload(server, file, extra) {
  const waits = [];
  const progress = [];
  const options = Object.assign({
    file: file,
    ticket: {},
    transport: server.transport(),
    wait: function (ms) { waits.push(ms); return Promise.resolve(); },
    onProgress: function (f) { progress.push(f); },
  }, extra || {});
  const job = runUpload(options);
  return { job: job, waits: waits, progress: progress, ticket: options.ticket };
}

function assertParts(server, file) {

  server.log.filter(function (e) { return e[0] === 'part'; }).forEach(function (e) {
    assert.equal(e[3], e[2], 'the slice starts at the offset sent');
    assert.ok(e[4] <= file.size && e[4] > e[3], 'a non-empty slice within the file');
  });
}

test('the settings', () => {
  assert.equal(MAX_FAILURES, 6);
  assert.deepEqual(WAITS_MS, [1000, 2000, 4000, 8000, 15000]);
  assert.equal(STALL_MS, 30000);
  assert.equal(REQUEST_TIMEOUT_MS, 30000);
  assert.equal(MIN_CHUNK, 64 * KB);
  assert.equal(MAX_CHUNK, 4 * KB * KB);
  assert.equal(DEFAULT_CHUNK, 256 * KB);
  assert.deepEqual([1, 2, 3, 4, 5, 6, 7, 20].map(waitAfter), [1000, 2000, 4000, 8000, 15000, 15000, 15000, 15000]);
  assert.equal(clampChunk(1000), MIN_CHUNK);
  assert.equal(clampChunk(10 * KB * KB), MAX_CHUNK);
  assert.equal(clampChunk(300 * KB), 300 * KB);
  for (const bad of [undefined, null, 0, -5, NaN, Infinity, '262144']) assert.equal(clampChunk(bad), DEFAULT_CHUNK, String(bad));
  for (const status of [0, 408, 500, 502, 503, 504]) assert.ok(isRetryable({ status: status, code: 'X' }), String(status));
  for (const status of [400, 401, 403, 404, 409, 411, 413, 429, 507, 200]) {
    assert.ok(!isRetryable({ status: status, code: 'X' }), String(status));
  }
  assert.ok(!isRetryable({ status: 0, code: 'ABORTED' }));
});

test('a file of several parts: sent part by part from the confirmed offsets, resolves with the finished answer', async () => {
  const server = new FakeServer();
  const file = makeFile(600 * KB + 7);
  const run = upload(server, file);
  const answer = await run.job.promise;
  assert.deepEqual(server.kinds(), ['start', 'part', 'part', 'part']);
  assert.deepEqual(server.partOffsets(), [0, 256 * KB, 512 * KB]);
  assert.deepEqual(server.log[3].slice(3), [512 * KB, 600 * KB + 7], 'the last part is the rest');
  assertParts(server, file);
  assert.deepEqual(server.data('up1'), file.bytes);

  assert.deepEqual(answer, { url: '/user_uploads/2/ab/x/' + encodeURIComponent(file.name), name: file.name, size: file.size,
    id: 42, type: 'application/octet-stream' });
  assert.equal(run.ticket.id, undefined, 'a finished upload leaves no id behind');
  assert.deepEqual(run.waits, []);
  assert.ok(run.progress.every(function (f) { return f >= 0 && f <= 1; }), run.progress.join(' '));
  for (let i = 1; i < run.progress.length; i += 1) assert.ok(run.progress[i] >= run.progress[i - 1], 'never backwards');
  assert.equal(run.progress[run.progress.length - 1], 1);
  assert.equal(server.log[0][1], file.name);
});

test('a network failure in a part: waits, asks the state and continues from its offset (not 0, not its own guess)', async () => {
  const server = new FakeServer();
  const file = makeFile(700 * KB);
  server.parts = ['ok', { break: 100 * KB }];
  const run = upload(server, file);
  await run.job.promise;
  assert.deepEqual(server.kinds(), ['start', 'part', 'part', 'state', 'part', 'part']);

  assert.deepEqual(server.partOffsets(), [0, 256 * KB, 356 * KB, 612 * KB]);
  assertParts(server, file);
  assert.deepEqual(server.data('up1'), file.bytes);
  assert.deepEqual(run.waits, [1000]);

  assert.ok(run.progress.every(function (f) { return f >= 0 && f <= 1; }));
  assert.ok(run.progress.indexOf(356 * KB / file.size) >= 0, 'the state\'s offset shown');
  assert.equal(run.progress[run.progress.length - 1], 1);
});

test('409 OFFSET realigns to the server\'s offset at once, no wait, no failure', async () => {
  const server = new FakeServer();
  const file = makeFile(600 * KB);
  server.parts = ['ok', { ahead: 30 * KB }];
  const run = upload(server, file);
  await run.job.promise;
  assert.deepEqual(server.kinds(), ['start', 'part', 'part', 'part', 'part']);
  assert.deepEqual(server.partOffsets(), [0, 256 * KB, 286 * KB, 542 * KB]);
  assertParts(server, file);
  assert.deepEqual(server.data('up1'), file.bytes);
  assert.deepEqual(run.waits, []);
});

test('404 NO_UPLOAD (the server forgot it): a new id, from 0 again', async () => {
  const server = new FakeServer();
  const file = makeFile(600 * KB);
  const ticket = {};
  server.parts = ['ok', 'forget'];
  const run = upload(server, file, { ticket: ticket });
  await run.job.promise;
  assert.deepEqual(server.kinds(), ['start', 'part', 'part', 'start', 'part', 'part', 'part']);
  assert.deepEqual(server.log.filter(function (e) { return e[0] === 'part'; }).map(function (e) { return e[1] + '@' + e[2]; }),
    ['up1@0', 'up1@' + 256 * KB, 'up2@0', 'up2@' + 256 * KB, 'up2@' + 512 * KB]);
  assert.deepEqual(server.data('up2'), file.bytes);
  assert.equal(ticket.id, undefined);
  assert.deepEqual(run.waits, [], 'no wait before starting again');
  assert.ok(run.progress.lastIndexOf(0) > 0, 'the bar went back to 0 with the server');
});

test('the final answer lost: the state says done, nothing is sent again', async () => {
  const server = new FakeServer();
  const file = makeFile(300 * KB);
  server.parts = ['ok', 'lost'];
  const run = upload(server, file);
  const answer = await run.job.promise;
  assert.deepEqual(server.kinds(), ['start', 'part', 'part', 'state']);
  assert.equal(answer.size, file.size);
  assert.equal(answer.url.indexOf('/user_uploads/'), 0);
  assert.deepEqual(run.waits, [1000]);
  assert.equal(run.progress[run.progress.length - 1], 1);
});

test('six failures in a row without growth reject with the last error', async () => {
  const server = new FakeServer();
  const file = makeFile(300 * KB);
  server.parts = [1, 2, 3, 4, 5, 6].map(function (n) { return { fail: 503, code: 'E' + n }; });
  const run = upload(server, file);
  await assert.rejects(run.job.promise, function (err) { return err.code === 'E6' && err.status === 503; });
  assert.deepEqual(run.waits, [1000, 2000, 4000, 8000, 15000]);
  assert.equal(server.partOffsets().length, 6);

  assert.deepEqual(server.kinds().slice(-2), ['part', 'state']);
  assert.equal(run.ticket.id, 'up1', 'the id stays: 重传 continues from there');
});

test('growth in between sets the count back', async () => {
  const server = new FakeServer();
  const file = makeFile(300 * KB);
  const fives = [1, 2, 3, 4, 5].map(function (n) { return { fail: 502, code: 'E' + n }; });

  server.parts = fives.concat([{ break: 1000 }], fives);
  const run = upload(server, file);
  const answer = await run.job.promise;
  assert.equal(answer.size, file.size);
  assert.deepEqual(server.data('up1'), file.bytes);
  assert.deepEqual(run.waits, [1000, 2000, 4000, 8000, 15000, 1000, 2000, 4000, 8000, 15000]);
});

test('401, 413, 429, 507 and 400 give up at once, no retry', async () => {
  for (const [status, code] of [[413, 'TOO_LARGE'], [429, 'TOO_MANY'], [507, 'STORAGE_FULL'], [401, 'NO_SESSION']]) {
    const server = new FakeServer();
    server.starts = [function () { return Promise.reject(fail(status, code)); }];
    const run = upload(server, makeFile(10 * KB));
    await assert.rejects(run.job.promise, function (err) { return err.status === status && err.code === code; });
    assert.deepEqual(server.kinds(), ['start'], code);
    assert.deepEqual(run.waits, []);
  }
  for (const [status, code] of [[401, 'NO_SESSION'], [400, 'BAD_REQUEST']]) {
    const server = new FakeServer();
    server.parts = [{ fail: status, code: code }];
    const run = upload(server, makeFile(10 * KB));
    await assert.rejects(run.job.promise, function (err) { return err.status === status; });
    assert.deepEqual(server.kinds(), ['start', 'part'], code);
    assert.deepEqual(run.waits, []);
  }
});

test('abort during a part: ABORTED, cancel once, nothing sent afterwards', async () => {
  const server = new FakeServer();
  const file = makeFile(600 * KB);
  server.parts = ['ok', 'hang'];
  const run = upload(server, file);
  for (let i = 0; i < 5; i += 1) await tick();
  assert.deepEqual(server.kinds(), ['start', 'part', 'part']);
  const seen = run.progress.length;
  run.job.abort();
  run.job.abort();
  await assert.rejects(run.job.promise, function (err) { return err.code === 'ABORTED' && err.status === 0; });
  for (let i = 0; i < 5; i += 1) await tick();
  assert.equal(server.aborts, 1, 'the running part was aborted');
  assert.deepEqual(server.cancels, ['up1']);
  assert.deepEqual(server.kinds(), ['start', 'part', 'part', 'cancel']);
  assert.equal(run.ticket.id, undefined, 'a cancelled upload cannot be continued');
  assert.equal(run.progress.length, seen, 'no progress after abort');
});

test('abort during a wait: ABORTED, cancel once, nothing sent when the wait ends', async () => {
  const server = new FakeServer();
  const file = makeFile(600 * KB);
  server.parts = [{ break: 10 * KB }];
  let release;
  const run = upload(server, file, { wait: function () { return new Promise(function (resolve) { release = resolve; }); } });
  for (let i = 0; i < 5; i += 1) await tick();
  assert.ok(release, 'waiting');
  run.job.abort();
  await assert.rejects(run.job.promise, function (err) { return err.code === 'ABORTED'; });
  release();
  for (let i = 0; i < 5; i += 1) await tick();
  assert.deepEqual(server.kinds(), ['start', 'part', 'cancel']);
  assert.deepEqual(server.cancels, ['up1']);
});

test('abort before the start was answered: the upload the server opened is cancelled when its answer comes', async () => {
  const server = new FakeServer();
  let answer;
  server.starts = [function (name, size) {
    return new Promise(function (resolve) { answer = function () { resolve({ id: server.open(size, name), offset: 0, size: size }); }; });
  }];
  const run = upload(server, makeFile(10 * KB));
  await tick();
  run.job.abort();
  await assert.rejects(run.job.promise, function (err) { return err.code === 'ABORTED'; });
  answer();
  for (let i = 0; i < 5; i += 1) await tick();
  assert.deepEqual(server.kinds(), ['start', 'cancel']);
  assert.deepEqual(server.cancels, ['up1']);
});

test('a ticket with an id asks the state first and continues from there', async () => {
  const server = new FakeServer();
  const file = makeFile(600 * KB);
  const id = server.open(file.size, file.name);
  server.append(server.uploads.get(id), file.bytes.subarray(0, 300 * KB));
  const ticket = { id: id };
  const run = upload(server, file, { ticket: ticket });
  await run.job.promise;
  assert.deepEqual(server.kinds(), ['state', 'part', 'part']);
  assert.deepEqual(server.partOffsets(), [300 * KB, 556 * KB]);
  assert.deepEqual(server.data(id), file.bytes);
  assert.equal(run.progress[0], 0.5, 'the first progress is what the server has');
  assert.equal(ticket.id, undefined);
});

test('a ticket whose id the server forgot starts anew', async () => {
  const server = new FakeServer();
  const file = makeFile(100 * KB);
  const ticket = { id: 'gone' };
  const run = upload(server, file, { ticket: ticket });
  await run.job.promise;
  assert.deepEqual(server.kinds(), ['state', 'start', 'part']);
  assert.deepEqual(server.data('up1'), file.bytes);
  assert.equal(ticket.id, undefined);
});

test('the id is in the ticket while the upload runs', async () => {
  const server = new FakeServer();
  server.parts = ['hang'];
  const ticket = {};
  const run = upload(server, makeFile(10 * KB), { ticket: ticket });
  for (let i = 0; i < 5; i += 1) await tick();
  assert.equal(ticket.id, 'up1');
  run.job.abort();
  await assert.rejects(run.job.promise);
});

test('the server\'s chunk is clamped; none means 256 KB', async () => {
  for (const [chunk, expected] of [[1000, 64 * KB], [10 * KB * KB, 4 * KB * KB], [null, 256 * KB], [128 * KB, 128 * KB]]) {
    const server = new FakeServer(chunk);
    const file = makeFile(5 * KB * KB);
    await upload(server, file).job.promise;
    const parts = server.log.filter(function (e) { return e[0] === 'part'; });
    assert.equal(parts[0][4] - parts[0][3], expected, String(chunk));
    assert.equal(parts.length, Math.ceil(file.size / expected), String(chunk));
    assert.deepEqual(server.data('up1'), file.bytes);
  }
});

test('giving up: a caller that keeps no ticket has the server drop the upload; one that keeps it does not', async () => {
  const sixFailures = function () { return [1, 2, 3, 4, 5, 6].map(function (n) { return { fail: 503, code: 'E' + n }; }); };

  const server = new FakeServer();
  server.parts = sixFailures();
  const run = upload(server, makeFile(300 * KB), { ticket: undefined });
  await assert.rejects(run.job.promise, function (err) { return err.code === 'E6'; });
  await tick();
  assert.deepEqual(server.cancels, ['up1']);
  assert.equal(server.uploads.has('up1'), false);

  const other = new FakeServer();
  other.parts = sixFailures();
  const kept = upload(other, makeFile(300 * KB));
  await assert.rejects(kept.job.promise, function (err) { return err.code === 'E6'; });
  await tick();
  assert.deepEqual(other.cancels, []);
  assert.equal(kept.ticket.id, 'up1');
});


test('discarding: a ticket with an id cancels that upload once; a finished or empty one sends nothing', async () => {
  const sent = [];
  const realFetch = globalThis.fetch;
  let refuse = false;
  globalThis.fetch = async (path, init) => {
    sent.push([init.method, path, JSON.parse(init.body), init.headers['X-ZCB']]);
    if (refuse) throw new Error('offline');
    return { ok: true, json: async () => ({}) };
  };
  try {
    const ticket = { id: 'up7' };
    discardUpload(ticket);
    assert.equal(ticket.id, undefined, 'the id goes at once');
    discardUpload(ticket);
    discardUpload({});
    discardUpload(undefined);
    discardUpload(null);

    const server = new FakeServer();
    const finished = {};
    await upload(server, makeFile(10 * KB), { ticket: finished }).job.promise;
    discardUpload(finished);

    refuse = true;
    const offline = { id: 'up8' };
    discardUpload(offline);
    assert.equal(offline.id, undefined);
    await tick();
  } finally {
    globalThis.fetch = realFetch;
  }
  assert.deepEqual(sent, [
    ['POST', '/c/upload/cancel', { id: 'up7' }, '1'],
    ['POST', '/c/upload/cancel', { id: 'up8' }, '1'],
  ]);
});
