



import { runUpload, clampChunk, DEFAULT_CHUNK, REQUEST_TIMEOUT_MS, STALL_MS } from './upload.js';

export class ApiError extends Error {
  constructor(status, code, text) {
    super(text || code);
    this.status = status;
    this.code = code;
    this.text = text || '';
  }
}


async function request(method, path, body, timeout) {
  const headers = {};
  let payload;
  if (method !== 'GET') headers['X-ZCB'] = '1';
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  const controller = timeout ? new AbortController() : null;
  const timer = controller ? setTimeout(function () { controller.abort(); }, timeout) : null;
  let response;
  let data = null;
  try {
    try {
      response = await fetch(path, {
        method: method,
        headers: headers,
        body: payload,
        credentials: 'same-origin',
        cache: 'no-store',
        signal: controller ? controller.signal : undefined,
      });
    } catch (e) {
      throw new ApiError(0, 'NETWORK', '');
    }
    try {
      data = await response.json();
    } catch (e) {
      if (response.ok) throw new ApiError(0, 'NETWORK', '');
      data = null;
    }
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (!response.ok) {
    throw new ApiError(response.status, (data && data.code) || 'HTTP_' + response.status, (data && data.error) || '');
  }
  return data || {};
}

function query(params) {
  const parts = [];
  Object.keys(params).forEach(function (key) {
    const value = params[key];
    if (value !== undefined && value !== null) parts.push(encodeURIComponent(key) + '=' + encodeURIComponent(value));
  });
  return parts.length ? '?' + parts.join('&') : '';
}

export const api = {
  me: function () { return request('GET', '/c/me'); },
  conversations: function () { return request('GET', '/c/conversations'); },

  archived: function () { return request('GET', '/c/conversations?archived=1'); },

  fork: function (body) { return request('POST', '/c/fork', body); },

  messages: function (params) { return request('GET', '/c/messages' + query(params)); },
  pin: function (conversation, pinned) { return request('POST', '/c/pin', { conversation: conversation, pinned: pinned }); },

  search: function (params) { return request('GET', '/c/search' + query(params)); },

  searchFile: function (conversation, upload) {
    return request('GET', '/c/search/file' + query({ conversation: conversation, upload: upload }));
  },

  newConversation: function (body) { return request('POST', '/c/new', body); },


  dirs: function (path, machine) { return request('GET', '/c/dirs' + query({ path: path, machine: machine })); },

  choices: function (machine) { return request('GET', '/c/choices' + query({ machine: machine })); },

  sessions: function (params) { return request('GET', '/c/sessions' + query(params || {})); },

  attach: function (body) { return request('POST', '/c/attach', body); },

  send: function (conversation, content, clientId, uploads) {
    const body = { conversation: conversation, content: content, client_id: clientId };
    if (uploads && uploads.length) body.uploads = uploads;
    return request('POST', '/c/send', body);
  },
  stop: function (conversation) { return request('POST', '/c/stop', { conversation: conversation }); },

  action: function (conversation, name, args) {
    const body = { conversation: conversation, action: name };
    if (args) body.args = args;
    return request('POST', '/c/action', body);
  },
  buttons: function (conversation) { return request('GET', '/c/buttons' + query({ conversation: conversation })); },

  verify: function (code) { return request('POST', '/auth/verify', { code: code }); },

  authState: function () { return request('GET', '/auth/state'); },


  history: function (conversation, before, limit) {
    return request('GET', '/c/history' + query({ conversation: conversation, before: before, limit: limit }));
  },
  usage: function (machine) { return request('GET', '/c/usage' + query({ machine: machine })); },

  version: function () { return request('GET', '/c/version'); },
  release: function (commit, code) { return request('POST', '/c/release', { commit: commit, code: code }); },
  read: function (conversation) { return request('POST', '/c/read', { conversation: conversation }); },
  commands: function (conversation) { return request('GET', '/c/commands' + query({ conversation: conversation })); },

  info: function (conversation) { return request('GET', '/c/info' + query({ conversation: conversation })); },

  retry: function (conversation) { return request('POST', '/c/retry', { conversation: conversation }); },
  rename: function (conversation, title) { return request('POST', '/c/rename', { conversation: conversation, title: title }); },

  boardNew: function (title) { return request('POST', '/c/board/new', { title: title }); },
  archive: function (conversation, archived) {
    return request('POST', '/c/archive', { conversation: conversation, archived: archived });
  },

  uploadStart: function (name, size) { return request('POST', '/c/upload/start', { name: name, size: size }, REQUEST_TIMEOUT_MS); },
  uploadState: function (id) { return request('GET', '/c/upload/state' + query({ id: id }), undefined, REQUEST_TIMEOUT_MS); },
  uploadCancel: function (id) { return request('POST', '/c/upload/cancel', { id: id }, REQUEST_TIMEOUT_MS); },
};



function parseJson(text) {
  try {
    return JSON.parse(text);
  } catch (e) {
    return null;
  }
}



function uploadWhole(file, onProgress) {
  const xhr = new XMLHttpRequest();
  const promise = new Promise(function (resolve, reject) {
    xhr.open('PUT', '/c/upload' + query({ name: file.name || 'file' }));
    xhr.setRequestHeader('X-ZCB', '1');
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.addEventListener('progress', function (event) {
      if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
    });
    xhr.addEventListener('load', function () {
      const data = parseJson(xhr.responseText);
      if (xhr.status >= 200 && xhr.status < 300 && data && data.url) resolve(data);
      else reject(new ApiError(xhr.status, (data && data.code) || 'HTTP_' + xhr.status, (data && data.error) || ''));
    });
    xhr.addEventListener('error', function () { reject(new ApiError(0, 'NETWORK', '')); });
    xhr.addEventListener('abort', function () { reject(new ApiError(0, 'ABORTED', '')); });
    xhr.send(file);
  });
  return { promise: promise, abort: function () { xhr.abort(); } };
}




function sendPart(id, offset, blob, onSent) {
  const xhr = new XMLHttpRequest();
  let stalled = false;
  let watchdog = null;
  function feed() {
    clearTimeout(watchdog);
    watchdog = setTimeout(function () {
      stalled = true;
      xhr.abort();
    }, STALL_MS);
  }
  const promise = new Promise(function (resolve, reject) {
    xhr.open('PUT', '/c/upload/part' + query({ id: id, offset: offset }));
    xhr.setRequestHeader('X-ZCB', '1');
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.addEventListener('progress', function (event) {
      feed();
      onSent(event.loaded);
    });
    xhr.addEventListener('load', function () {
      clearTimeout(watchdog);
      const data = parseJson(xhr.responseText);
      if (xhr.status >= 200 && xhr.status < 300 && data) {
        resolve(data);
        return;
      }
      const err = new ApiError(xhr.status, (data && data.code) || 'HTTP_' + xhr.status, (data && data.error) || '');
      if (data && typeof data.offset === 'number') err.offset = data.offset;
      reject(err);
    });
    xhr.addEventListener('error', function () {
      clearTimeout(watchdog);
      reject(new ApiError(0, 'NETWORK', ''));
    });
    xhr.addEventListener('abort', function () {
      clearTimeout(watchdog);
      reject(new ApiError(0, stalled ? 'NETWORK' : 'ABORTED', ''));
    });
    feed();
    xhr.send(blob);
  });
  return { promise: promise, abort: function () { xhr.abort(); } };
}

const TRANSPORT = { start: api.uploadStart, part: sendPart, state: api.uploadState, cancel: api.uploadCancel };


let partSize = DEFAULT_CHUNK;



export function goesWhole(size, part) {
  return !(size > clampChunk(part));
}





export function uploadFile(file, onProgress, ticket) {
  if (goesWhole(file.size, partSize)) return uploadWhole(file, onProgress);
  return runUpload({
    file: file,
    ticket: ticket,
    transport: TRANSPORT,
    wait: function (ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); },
    onProgress: onProgress,
    onChunk: function (bytes) { partSize = bytes; },
    error: function (status, code, text) { return new ApiError(status, code, text); },
  });
}



export function discardUpload(ticket) {
  if (!ticket || !ticket.id) return;
  api.uploadCancel(ticket.id).catch(function () {  });
  delete ticket.id;
}


export function newClientId() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.prototype.map.call(bytes, function (b) { return (b + 0x100).toString(16).slice(1); }).join('');
  return hex.slice(0, 8) + '-' + hex.slice(8, 12) + '-' + hex.slice(12, 16) + '-' + hex.slice(16, 20) + '-' + hex.slice(20);
}
