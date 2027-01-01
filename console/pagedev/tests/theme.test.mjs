


import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const STATIC = new URL('../../zcb_console/static/', import.meta.url);
const source = readFileSync(new URL('js/theme.js', STATIC), 'utf8');

function memoryStore(initial) {
  const data = new Map(Object.entries(initial || {}));
  return { data, getItem: (k) => data.has(k) ? data.get(k) : null, setItem: (k, v) => data.set(k, String(v)), removeItem: (k) => data.delete(k) };
}


function fakeDocument() {
  const attrs = new Map();
  const meta = (name, content, media) => {
    const a = new Map([['name', name], ['content', content]]);
    if (media) a.set('media', media);
    return { getAttribute: (k) => a.has(k) ? a.get(k) : null, setAttribute: (k, v) => a.set(k, String(v)) };
  };
  const scheme = meta('color-scheme', 'light dark');
  const bars = [meta('theme-color', '#f6f6f4', '(prefers-color-scheme: light)'), meta('theme-color', '#0e0f12', '(prefers-color-scheme: dark)')];
  return {
    scheme, bars, attrs,
    documentElement: { setAttribute: (k, v) => attrs.set(k, String(v)), removeAttribute: (k) => attrs.delete(k), getAttribute: (k) => attrs.has(k) ? attrs.get(k) : null },
    querySelector: (q) => (/color-scheme/.test(q) ? scheme : null),
    querySelectorAll: (q) => (/theme-color/.test(q) ? bars : []),
  };
}


function load(storage, refuse) {
  const document = fakeDocument();
  const context = { document };
  Object.defineProperty(context, 'localStorage', { get() { if (refuse) throw new Error('SecurityError'); return storage; } });
  context.globalThis = context;
  vm.runInNewContext(source, context);
  return context;
}

test('which form a choice gives on a light and on a dark system', () => {
  const { zcbTheme } = load(memoryStore());
  assert.equal(zcbTheme.form('system', false), 'light');
  assert.equal(zcbTheme.form('system', true), 'dark');
  assert.equal(zcbTheme.form('dark', false), 'dark');
  assert.equal(zcbTheme.form('dark', true), 'dark');
  assert.equal(zcbTheme.form('light', true), 'light');
  assert.equal(zcbTheme.form('light', false), 'light');
  assert.equal(zcbTheme.form('sepia', true), 'dark', 'an unknown word is the system');
  assert.deepEqual(Array.from(zcbTheme.THEMES), ['system', 'light', 'dark']);
});

test('the stored choice is on the root and in the metas when the script has run (before the first paint)', () => {
  const dark = load(memoryStore({ 'zcb.console.theme': 'dark' })).document;
  assert.equal(dark.attrs.get('data-theme'), 'dark');
  assert.equal(dark.scheme.getAttribute('content'), 'dark');
  assert.deepEqual(dark.bars.map((m) => m.getAttribute('content')), ['#0e0f12', '#0e0f12']);
  const light = load(memoryStore({ 'zcb.console.theme': 'light' })).document;
  assert.equal(light.attrs.get('data-theme'), 'light');
  assert.equal(light.scheme.getAttribute('content'), 'light');
  assert.deepEqual(light.bars.map((m) => m.getAttribute('content')), ['#f6f6f4', '#f6f6f4']);
  for (const doc of [load(memoryStore()).document, load(memoryStore({ 'zcb.console.theme': 'odd' })).document, load(null, true).document]) {
    assert.equal(doc.attrs.has('data-theme'), false, 'system: no attribute, the stylesheets follow the system');
    assert.equal(doc.scheme.getAttribute('content'), 'light dark');
    assert.deepEqual(doc.bars.map((m) => m.getAttribute('content')), ['#f6f6f4', '#0e0f12'], 'system: as index.html has them');
  }
});

test('a choice applied later and back to the system restores index.html\'s metas; kept, or held where storage is refused', () => {
  const context = load(memoryStore());
  const { zcbTheme, document } = context;
  const store = memoryStore();
  assert.equal(zcbTheme.apply(document, zcbTheme.write(store, 'dark')), 'dark');
  assert.equal(store.data.get('zcb.console.theme'), 'dark');
  assert.equal(zcbTheme.read(store), 'dark');
  zcbTheme.apply(document, zcbTheme.write(store, 'system'));
  assert.equal(store.data.has('zcb.console.theme'), false, 'system: nothing kept');
  assert.equal(document.attrs.has('data-theme'), false);
  assert.equal(document.scheme.getAttribute('content'), 'light dark');
  assert.deepEqual(document.bars.map((m) => m.getAttribute('content')), ['#f6f6f4', '#0e0f12']);
  const refusing = { getItem() { throw new Error('no'); }, setItem() { throw new Error('no'); }, removeItem() { throw new Error('no'); } };
  assert.equal(zcbTheme.write(refusing, 'light'), 'light', 'the choice holds though not kept');
  assert.equal(zcbTheme.read(refusing), 'system');
  assert.equal(zcbTheme.read(null), 'system');
});

test('index.html: the script in <head>, without defer, after the metas; its colours are the metas\'', () => {
  const html = readFileSync(new URL('index.html', STATIC), 'utf8');
  const tag = '<script src="/static/js/theme.js"></script>';
  assert.ok(html.indexOf(tag) > 0 && html.indexOf(tag) < html.indexOf('</head>'));
  assert.ok(html.indexOf(tag) > html.lastIndexOf('<meta name="theme-color"'));
  const { zcbTheme } = load(memoryStore());
  assert.match(html, new RegExp('<meta name="theme-color" content="' + zcbTheme.COLORS.light + '" media="\\(prefers-color-scheme: light\\)">'));
  assert.match(html, new RegExp('<meta name="theme-color" content="' + zcbTheme.COLORS.dark + '" media="\\(prefers-color-scheme: dark\\)">'));
});

test('the stylesheets: the dark list for the system and for the choice are the same; light chosen wins over a dark system', () => {
  for (const file of ['app.css', 'asks.css']) {
    const css = readFileSync(new URL(file, STATIC), 'utf8');
    const system = /@media \(prefers-color-scheme: dark\) \{\s*:root:not\(\[data-theme="light"\]\) \{([^}]*)\}/.exec(css);
    const chosen = /:root\[data-theme="dark"\] \{([^}]*)\}/.exec(css);
    assert.ok(system && chosen, file + ': both blocks');
    const norm = (body) => body.split(/;\s*/).map((l) => l.trim()).filter(Boolean);
    assert.deepEqual(norm(chosen[1]), norm(system[1]), file);
    assert.doesNotMatch(css, /@media \(prefers-color-scheme: dark\) \{\s*:root \{/, file + ': a dark list the choice of light would not undo');

    assert.equal((css.match(/prefers-color-scheme/g) || []).length, 1, file + ': one rule asks the system');
  }
  const app = readFileSync(new URL('app.css', STATIC), 'utf8');
  assert.match(app, /:root\[data-theme="light"\] \{ color-scheme: light; \}/);
  assert.match(app, /:root\[data-theme="dark"\] \{ color-scheme: dark; \}/);
});
