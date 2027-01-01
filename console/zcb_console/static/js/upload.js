









export const MAX_FAILURES = 6;
export const WAITS_MS = [1000, 2000, 4000, 8000, 15000];
export const STALL_MS = 30000;
export const REQUEST_TIMEOUT_MS = 30000;
export const MIN_CHUNK = 64 * 1024;
export const MAX_CHUNK = 4 * 1024 * 1024;
export const DEFAULT_CHUNK = 256 * 1024;


export function waitAfter(failures) {
  return WAITS_MS[Math.min(Math.max(failures, 1), WAITS_MS.length) - 1];
}


export function clampChunk(chunk) {
  if (typeof chunk !== 'number' || !isFinite(chunk) || chunk < 1) return DEFAULT_CHUNK;
  return Math.min(MAX_CHUNK, Math.max(MIN_CHUNK, Math.floor(chunk)));
}




export function isRetryable(err) {
  const status = err && typeof err.status === 'number' ? err.status : 0;
  if (err && err.code === 'ABORTED') return false;
  return status === 0 || status === 408 || (status >= 500 && status !== 507);
}

function plainError(status, code, text) {
  const err = new Error(text || code);
  err.status = status;
  err.code = code;
  err.text = text || '';
  return err;
}

function noop() {}


function cancelQuietly(transport, id) {
  Promise.resolve().then(function () { return transport.cancel(id); }).catch(noop);
}

function validOffset(n, size) {
  return typeof n === 'number' && Math.floor(n) === n && n >= 0 && n <= size;
}












export function runUpload(options) {
  const file = options.file;
  const size = file.size;
  const transport = options.transport;
  const kept = !!options.ticket;
  const ticket = options.ticket || {};
  const makeError = options.error || plainError;
  const onProgress = options.onProgress || noop;
  let stopped = false;
  let finished = false;
  let running = null;
  let shown = -1;
  let rejectAbort = null;
  const aborted = new Promise(function (resolve, reject) { rejectAbort = reject; });
  aborted.catch(noop);


  function guard(promise) {
    return Promise.race([promise, aborted]);
  }

  function report(bytes, fromServer) {
    if (stopped || finished) return;
    const fraction = size > 0 ? Math.min(1, Math.max(0, bytes / size)) : 1;

    if (fraction < shown && !fromServer) return;
    if (fraction === shown) return;
    shown = fraction;
    onProgress(fraction);
  }

  function forget() {
    delete ticket.id;
  }

  async function loop() {
    let id = ticket.id || null;
    let offset = 0;
    let chunk = DEFAULT_CHUNK;
    let failures = 0;
    let lastError = null;
    let need = id ? 'state' : 'start';


    function confirm(n) {
      if (!validOffset(n, size)) throw makeError(0, 'BAD_ANSWER', '');
      if (n > offset) failures = 0;
      offset = n;
      report(n, true);
    }

    function done(answer) {
      if (!answer || typeof answer.url !== 'string') throw makeError(0, 'BAD_ANSWER', '');
      forget();
      finished = true;
      onProgress(1);
      return { url: answer.url, name: answer.name, size: answer.size, id: answer.id, type: answer.type };
    }

    for (;;) {
      try {
        if (need === 'start') {
          const call = transport.start(file.name || 'file', size);

          Promise.resolve(call).then(function (answer) {
            if (stopped && answer && answer.id) cancelQuietly(transport, answer.id);
          }, noop);
          const answer = await guard(call);
          if (!answer || typeof answer.id !== 'string' || !answer.id) throw makeError(0, 'BAD_ANSWER', '');
          id = answer.id;
          ticket.id = id;
          chunk = clampChunk(answer.chunk);
          if (options.onChunk) options.onChunk(chunk);
          offset = 0;
          confirm(answer.offset || 0);
          need = 'part';
        } else if (need === 'state') {
          const answer = await guard(transport.state(id));
          if (answer && answer.done) return done(answer);
          if (!answer || answer.size !== size) {

            cancelQuietly(transport, id);
            forget();
            id = null;
            need = 'start';
            continue;
          }
          confirm(answer.offset);

          if (failures >= MAX_FAILURES) throw { giveUp: lastError };
          need = 'part';
        } else {
          if (offset >= size) throw makeError(0, 'BAD_ANSWER', '');
          const from = offset;
          running = transport.part(id, from, file.slice(from, Math.min(from + chunk, size)), function (sent) {
            report(from + sent, false);
          });
          const answer = await guard(running.promise);
          running = null;
          if (answer && answer.done) return done(answer);
          confirm(answer && answer.offset);
        }
      } catch (err) {
        running = null;
        if (stopped) throw makeError(0, 'ABORTED', '');
        if (err && err.giveUp) throw err.giveUp;
        if (err && err.code === 'OFFSET' && validOffset(err.offset, size) && err.offset !== offset) {

          confirm(err.offset);
          need = 'part';
          continue;
        }
        if (err && err.code === 'NO_UPLOAD') {

          forget();
          id = null;
          failures += 1;
          if (failures >= MAX_FAILURES) throw err;
          need = 'start';
          continue;
        }
        if (!(err && err.code === 'OFFSET') && !isRetryable(err)) throw err;
        failures += 1;
        lastError = err;
        if (failures >= MAX_FAILURES) {


          if (!id || need === 'state') throw err;
          need = 'state';
          continue;
        }
        await guard(options.wait(waitAfter(failures)));

        need = id ? 'state' : 'start';
      }
    }
  }

  const promise = loop().then(function (answer) {
    finished = true;
    return answer;
  }, function (err) {
    finished = true;
    if (stopped) throw makeError(0, 'ABORTED', '');
    if (!kept && ticket.id) {


      cancelQuietly(transport, ticket.id);
      forget();
    }
    throw err;
  });

  function abort() {
    if (stopped || finished) return;
    stopped = true;
    if (running) running.abort();
    if (ticket.id) {

      cancelQuietly(transport, ticket.id);
      forget();
    }
    rejectAbort(makeError(0, 'ABORTED', ''));
  }

  return { promise: promise, abort: abort };
}
