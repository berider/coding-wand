







import { STREAM_WATCHDOG_MS, STREAM_RETRY_MAX_MS } from './config.js';




export function createSseParser(onEvent) {
  let buffer = '';
  let type = '';
  let data = [];

  function line(text) {
    if (text === '') {
      if (data.length) onEvent(type || 'message', data.join('\n'));
      type = '';
      data = [];
      return;
    }
    if (text.charAt(0) === ':') return;
    const colon = text.indexOf(':');
    const field = colon < 0 ? text : text.slice(0, colon);
    let value = colon < 0 ? '' : text.slice(colon + 1);
    if (value.charAt(0) === ' ') value = value.slice(1);
    if (field === 'event') type = value;
    else if (field === 'data') data.push(value);
  }

  return {
    push: function (chunk) {
      buffer += chunk;
      for (;;) {
        const at = buffer.search(/\r\n|\n|\r/);

        if (at < 0 || (buffer.charAt(at) === '\r' && at === buffer.length - 1)) return;
        const width = buffer.charAt(at) === '\r' && buffer.charAt(at + 1) === '\n' ? 2 : 1;
        line(buffer.slice(0, at));
        buffer = buffer.slice(at + width);
      }
    },
  };
}




export function streamStale(open, lastSeenMs, nowMs, watchdogMs) {
  return !!open && nowMs - lastSeenMs >= watchdogMs;
}



export function openEventStream(handlers) {
  let controller = null;
  let open = false;
  let attempt = 0;
  let retryTimer = null;
  let watchdog = null;
  let stopped = false;
  let lastSeen = Date.now();

  function kick() {
    lastSeen = Date.now();
    clearTimeout(watchdog);
    watchdog = setTimeout(function () { drop(); }, STREAM_WATCHDOG_MS);
  }

  async function connect() {
    clearTimeout(retryTimer);
    retryTimer = null;
    if (stopped) return;
    if (controller) controller.abort();
    const mine = new AbortController();
    controller = mine;
    open = false;
    kick();
    try {
      const response = await fetch('/c/events', {
        headers: { Accept: 'text/event-stream' },
        credentials: 'same-origin',
        cache: 'no-store',
        signal: mine.signal,
      });
      if (controller !== mine) return;
      if (response.status === 401) {
        close();
        handlers.onDenied();
        return;
      }
      if (!response.ok || !response.body) throw new Error('stream answered ' + response.status);
      open = true;
      attempt = 0;
      kick();
      handlers.onOpen();
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      const parser = createSseParser(function (type, text) {
        let data;
        try {
          data = JSON.parse(text);
        } catch (e) {
          return;
        }
        handlers.onEvent(type, data);
      });
      for (;;) {
        const part = await reader.read();
        if (controller !== mine) return;
        if (part.done) break;
        kick();
        parser.push(decoder.decode(part.value, { stream: true }));
      }
    } catch (e) {
      if (controller !== mine) return;
    }
    drop();
  }

  function drop() {
    clearTimeout(watchdog);
    if (controller) {
      const old = controller;
      controller = null;
      old.abort();
    }
    open = false;
    if (stopped || retryTimer) return;
    const base = Math.min(STREAM_RETRY_MAX_MS, 1000 * Math.pow(2, attempt));
    attempt += 1;
    const delay = Math.round(base / 2 + Math.random() * base / 2);
    retryTimer = setTimeout(connect, delay);
    handlers.onDown(attempt);
  }



  function now() {
    if (stopped || (open && !streamStale(open, lastSeen, Date.now(), STREAM_WATCHDOG_MS))) return;
    attempt = 0;
    connect();
  }

  function onVisible() {
    if (document.visibilityState === 'visible') now();
  }

  function close() {
    stopped = true;
    clearTimeout(retryTimer);
    clearTimeout(watchdog);
    if (controller) {
      const old = controller;
      controller = null;
      old.abort();
    }
    open = false;
    document.removeEventListener('visibilitychange', onVisible);
    window.removeEventListener('online', now);
  }

  document.addEventListener('visibilitychange', onVisible);
  window.addEventListener('online', now);
  connect();

  return { close: close, reconnectNow: now };
}
