



import { registerHooks } from 'node:module';
import { setTimeout as wait } from 'node:timers/promises';

const JS = new URL('../../zcb_console/static/js/', import.meta.url);
const RENDER = 'data:text/javascript,' + encodeURIComponent(`
  export function renderBody(content, options) {
    const node = document.createElement('div');
    const text = node.appendChild(document.createElement('p'));
    text.textContent = content;
    text.dataset.uploads = JSON.stringify(options && options.uploads || []);
    (options && options.files || []).filter((file) => file.path).forEach((file) => {
      const word = node.appendChild(document.createElement('code'));
      word.className = 'file-name';
      word.dataset.path = file.path;
    });
    return node;
  }
  export function wireFileNames(root, act) {
    root.addEventListener('click', (event) => {
      const word = event.target.closest('.file-name');
      if (word) act(word.dataset.path);
    });
  }
  export function renderDocument() { return document.createElement('div'); }
  export function copyText() { return Promise.resolve(); }
  export function wireCopyButtons() {}`);
const SANITIZE = 'data:text/javascript,export function sanitizeMathML() {}';
registerHooks({
  resolve(specifier, context, next) {
    if (specifier === './render.js') return { url: RENDER, shortCircuit: true };
    if (specifier === './sanitize.js') return { url: SANITIZE, shortCircuit: true };
    return next(specifier, context);
  },
});



const camel = (name) => name.replace(/-(\w)/g, (_, c) => c.toUpperCase());


function matches(node, simple) {
  let ok = true;
  const tag = simple.replace(/\.([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]|:checked/g, (part, name, attr, value) => {
    if (name) ok = ok && node.classList.contains(name);
    else if (attr) {
      const own = attr.startsWith('data-') ? node.dataset[camel(attr.slice(5))] : node[attr] || node.getAttribute(attr);
      ok = ok && own !== undefined && own !== null && (value === undefined || String(own) === value);
    } else ok = ok && !!node.checked;
    return '';
  });
  return ok && (!tag || tag === '*' || node.tagName === tag.toUpperCase());
}


function selects(node, selector, scope) {
  const steps = selector.trim().replace(/\s*>\s*/g, ' >').split(/\s+/);
  function at(n, i) {
    const child = steps[i].startsWith('>');
    const simple = child ? steps[i].slice(1) : steps[i];
    if (!(simple === ':scope' ? n === scope : matches(n, simple))) return false;
    if (i === 0) return true;
    for (let up = n.parentNode; up; up = up.parentNode) {
      if (at(up, i - 1)) return true;
      if (child) return false;
    }
    return false;
  }
  return at(node, steps.length - 1);
}

class Node {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.nodeName = this.tagName;
    this.childNodes = [];
    this.parentNode = null;
    this.dataset = {};
    this.attributes = {};
    this.listeners = {};
    this.classes = new Set();
    const classes = this.classes;
    this.classList = {
      add: (...names) => names.forEach((n) => classes.add(n)),
      remove: (...names) => names.forEach((n) => classes.delete(n)),
      contains: (name) => classes.has(name),
      toggle: (name, on) => { if (on === undefined ? !classes.has(name) : on) classes.add(name); else classes.delete(name); },
    };
    this.style = { setProperty() {} };
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.files = [];
    this.own = '';
    for (const zero of ['scrollTop', 'scrollHeight', 'clientHeight', 'offsetHeight', 'scrollWidth', 'clientWidth']) this[zero] = 0;
  }

  get className() { return [...this.classes].join(' '); }
  set className(value) { this.classes.clear(); String(value).split(/\s+/).filter(Boolean).forEach((n) => this.classes.add(n)); }
  get children() { return this.childNodes; }
  get firstChild() { return this.childNodes[0] || null; }
  get nextSibling() { const all = this.parentNode ? this.parentNode.childNodes : []; return all[all.indexOf(this) + 1] || null; }
  get previousSibling() { const all = this.parentNode ? this.parentNode.childNodes : []; return all[all.indexOf(this) - 1] || null; }
  get isConnected() { let top = this; while (top.parentNode) top = top.parentNode; return top === document.body; }
  get textContent() { return this.own + this.childNodes.map((n) => n.textContent).join(''); }
  set textContent(value) {
    this.childNodes.forEach((n) => { n.parentNode = null; });
    this.childNodes = [];
    this.own = String(value);
  }
  insertBefore(node, before) {
    if (node.parentNode) node.parentNode.removeChild(node);
    const at = before ? this.childNodes.indexOf(before) : this.childNodes.length;
    if (at < 0) throw new Error('insertBefore: not a child');
    this.childNodes.splice(at, 0, node);
    node.parentNode = this;
    return node;
  }
  appendChild(node) { return this.insertBefore(node, null); }
  removeChild(node) {
    const at = this.childNodes.indexOf(node);
    if (at < 0) throw new Error('removeChild: not a child');
    this.childNodes.splice(at, 1);
    node.parentNode = null;
    return node;
  }
  replaceChild(node, old) { this.insertBefore(node, old); return this.removeChild(old); }
  cloneNode() { return new Node(this.tagName); }
  contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; }
  isEqualNode(other) { return this.tagName === other.tagName && this.textContent === other.textContent &&
    JSON.stringify(this.dataset) === JSON.stringify(other.dataset); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  hasAttribute(name) { return name in this.attributes; }
  removeAttribute(name) { delete this.attributes[name]; }
  all() { return this.childNodes.flatMap((n) => [n, ...n.all()]); }
  querySelectorAll(selector) {
    return this.all().filter((n) => selector.split(',').some((one) => selects(n, one, this)));
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) {
    for (let n = this; n; n = n.parentNode) if (selector.split(',').some((one) => selects(n, one, null))) return n;
    return null;
  }
  getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; }
  getClientRects() { return []; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener() {}
  focus() {}
  setSelectionRange() {}
  select() {}
  blur() { this.blurred = true; }
  fire(type, more) {
    const event = { type, target: this, preventDefault() {}, stopPropagation() {}, ...more };
    if (this.isConnected) (document.captures[type] || []).forEach((fn) => fn(event));
    for (let n = this; n; n = n.parentNode) (n.listeners[type] || []).slice().forEach((fn) => fn(event));
  }
  click() { this.fire('click'); }
}

export function memoryStorage() {
  const data = new Map();
  return {
    data,
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => { data.set(key, String(value)); },
    removeItem: (key) => { data.delete(key); },
  };
}

function define(name, value) {
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
}




const timer = globalThis.setTimeout;
let loads = 0;


export async function settle() {
  for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
}





export async function openPage({ answer, session = memoryStorage(), local = memoryStorage(), touch = false }) {
  const ids = new Map();
  const body = new Node('body');
  const documentListeners = {};
  function byId(id) {
    if (!ids.has(id)) {
      const node = new Node('div');
      node.id = id;

      const parent = id === 'conv-sub' ? body.appendChild(Object.assign(new Node('div'), { className: 'conv-bar' })) : body;
      parent.appendChild(node);
      ids.set(id, node);
    }
    return ids.get(id);
  }
  const captures = {};
  const listen = (type, fn, capture) => {
    if (capture === true) (captures[type] = captures[type] || []).push(fn); (documentListeners[type] = documentListeners[type] || []).push(fn); };
  define('document', { body, captures, documentElement: new Node('html'), title: '', visibilityState: 'visible', getElementById: byId,
    createElement: (tag) => new Node(tag), querySelectorAll: () => [], addEventListener: listen, removeEventListener() {} });
  define('window', globalThis);
  define('location', { origin: 'https://console.example', assigned: null, assign(to) { this.assigned = to; }, reload() {} });
  define('history', { state: null, pushState() {}, replaceState() {}, back() {}, go() {} });
  define('navigator', { language: 'zh-CN' });
  define('innerHeight', 800);
  define('isSecureContext', false);
  define('localStorage', local);
  define('sessionStorage', session);
  define('matchMedia', (query) => ({ matches: touch && query === '(pointer: coarse)', addEventListener() {} }));
  define('getComputedStyle', () => ({ maxHeight: '0' }));
  define('addEventListener', () => {});
  define('ResizeObserver', undefined);
  define('setTimeout', (...given) => timer(...given).unref());

  const requests = [];
  let stream = null;
  define('fetch', async (path, options = {}) => {
    const url = new URL(path, 'https://console.example');
    if (url.pathname === '/c/events') {
      return { ok: true, status: 200, body: new ReadableStream({ start(controller) { stream = controller; } }) };
    }
    const request = { method: options.method || 'GET', path: url.pathname, params: Object.fromEntries(url.searchParams),
      body: options.body ? JSON.parse(options.body) : undefined };
    requests.push(request);
    const said = await answer(request.method, request.path, request.params, request.body);
    if (said instanceof Error) throw said;
    const status = said && said.status ? said.status : 200;
    return { ok: status < 400, status, json: async () => (said && said.status ? said.body : said) || {} };
  });

  await import(new URL('main.js?load=' + ++loads, JS));
  await settle();
  return {
    $: byId,
    requests,
    asked: (path) => requests.filter((request) => request.path === path),
    event(type, data) {
      stream.enqueue(new TextEncoder().encode('event: ' + type + '\ndata: ' + JSON.stringify(data) + '\n\n'));
      return settle();
    },

    async reconnect() {
      const old = stream;
      old.close();
      while (stream === old) await wait(20);
      await settle();
    },

    thread: () => byId('messages').children.map((node) => (node.querySelector('.body') || node).textContent),
    async open(id) {
      byId('conv-list').querySelectorAll('.conv-row').find((row) => row.dataset.id === String(id)).click();
      await settle();
    },

    async openAt(id, message) {
      const hit = byId('search-hits').appendChild(new Node('button'));
      hit.className = 'search-hit';
      Object.assign(hit.dataset, { conversation: String(id), message: String(message) });
      hit.click();
      await settle();
    },
  };
}



export function service({ conversations, messages }) {
  return function (method, path, params) {
    if (path === '/c/me') {
      return { user: { id: 1, name: '测试', role: 'owner' }, device: { id: 1, name: '手机' }, limits: {},
        app: { name: '控制台', version: '1', language: 'zh' }, bot: { connected: true },
        machines: [{ id: 1, name: '本机', connected: true, removed: false }, { id: 2, name: '家里', connected: true, removed: false }] };
    }
    if (path === '/c/conversations') return { conversations: conversations.map((conv) => ({ ...conv })) };
    if (path === '/c/messages') {
      return { messages: (messages[params.conversation] || []).slice(), has_more: false, has_newer: false };
    }
    return {};
  };
}

export function conversation(id, more) {
  return { id, title: '会话' + id, backend: 'claude', cwd: '/home/demo/p' + id, machine: 1, last_ts: id, busy: false,
    unread: false, pinned: false, archived: false, asks_open: 0, ...more };
}

export function message(id, conv, content, more) {
  return { id, conversation: conv, from: 'bot', kind: '', content, ts: id, edited: null, client_id: null, action: null,
    reactions: [], uploads: [], ...more };
}


export function onItsWay() {
  let arrive;
  const promise = new Promise((resolve) => { arrive = resolve; });
  return { promise, arrive };
}
