

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { TEXT_SIZES, TEXT_SIZE_KEY, DEFAULT_TEXT_SIZE, normalizeTextSize, readTextSize, writeTextSize, applyTextSize }
  from '../../zcb_console/static/js/textsize.js';
import { TEXT_SIZE_LABELS } from '../../zcb_console/static/js/texts.js';

const STATIC = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'zcb_console', 'static');

function fakeStorage(initial) {
  const data = new Map(Object.entries(initial || {}));
  return {
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => { data.set(key, String(value)); },
    removeItem: (key) => { data.delete(key); },
    data,
  };
}

test('four steps, each with its name in the menu; the default is the standard one', () => {
  assert.deepEqual(TEXT_SIZES, ['small', 'standard', 'large', 'xlarge']);
  assert.equal(DEFAULT_TEXT_SIZE, 'standard');
  assert.deepEqual(TEXT_SIZES.map((size) => TEXT_SIZE_LABELS[size]), ['小', '标准', '大', '特大']);
});

test('a step the page does not know is the default', () => {
  for (const value of [null, undefined, '', 'huge', 'LARGE', 3, {}]) assert.equal(normalizeTextSize(value), 'standard');
  for (const size of TEXT_SIZES) assert.equal(normalizeTextSize(size), size);
});

test('the step is kept on the device; the default is kept as nothing', () => {
  const storage = fakeStorage();
  assert.equal(readTextSize(storage), 'standard');
  assert.equal(writeTextSize(storage, 'xlarge'), 'xlarge');
  assert.equal(storage.data.get(TEXT_SIZE_KEY), 'xlarge');
  assert.equal(readTextSize(storage), 'xlarge');
  assert.equal(writeTextSize(storage, 'standard'), 'standard');
  assert.equal(storage.data.has(TEXT_SIZE_KEY), false, 'a device that is back at the default follows a later default');
  assert.equal(writeTextSize(storage, 'no such step'), 'standard');
  assert.equal(readTextSize(fakeStorage({ [TEXT_SIZE_KEY]: 'gigantic' })), 'standard', 'a step of another version');
});

test('a browser that gives no storage, or one that throws, still has its step until the page closes', () => {
  assert.equal(readTextSize(null), 'standard');
  assert.equal(writeTextSize(null, 'large'), 'large');
  const broken = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('full'); }, removeItem() { throw new Error('denied'); } };
  assert.equal(readTextSize(broken), 'standard');
  assert.equal(writeTextSize(broken, 'small'), 'small');
  assert.equal(writeTextSize(broken, 'standard'), 'standard');
});

test('the step is an attribute of the root element', () => {
  const attributes = {};
  const root = { setAttribute: (name, value) => { attributes[name] = value; } };
  assert.equal(applyTextSize(root, 'large'), 'large');
  assert.deepEqual(attributes, { 'data-text-size': 'large' });
  assert.equal(applyTextSize(root, 'nonsense'), 'standard');
  assert.deepEqual(attributes, { 'data-text-size': 'standard' });
});

test('the stylesheet has a size for every step, each larger than the one before; no text is sized in px', () => {
  const css = readFileSync(join(STATIC, 'app.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  const base = /(?:^|\n)html \{ font-size: (\d+)px; \}/.exec(css);
  assert.ok(base, 'the root element has the standard size');
  const sizes = TEXT_SIZES.map((size) => {
    if (size === DEFAULT_TEXT_SIZE) return Number(base[1]);
    const rule = new RegExp('html\\[data-text-size="' + size + '"\\] \\{ font-size: (\\d+)px; \\}').exec(css);
    assert.ok(rule, 'a rule for ' + size);
    return Number(rule[1]);
  });
  assert.equal(sizes[1], 14, 'the standard step: a work tool\'s compact text');
  for (let i = 1; i < sizes.length; i++) assert.ok(sizes[i] > sizes[i - 1], JSON.stringify(sizes));

  const fixed = css.replace(/html(?:\[data-text-size="\w+"\])? \{ font-size: \d+px; \}/g, '').match(/font-size:\s*[\d.]+px/g) || [];
  assert.deepEqual(fixed, [], 'sized in px');
  assert.doesNotMatch(css, /line-height:\s*[\d.]+px/, 'a line height in px would not follow the text');

  assert.match(css, /@media \(pointer: coarse\) \{\s*:root \{ --t-input: max\(16px, 1rem\); \}\s*\}/);
  for (const selector of ['.text', '.search-input', '.field-input']) {
    const rule = new RegExp('(?:^|\\n)' + selector.replace('.', '\\.') + ' \\{[^}]*\\}').exec(css);
    assert.ok(rule && /font-size: var\(--t-input\);/.test(rule[0]), selector + ' is sized as a field');
  }
});

test('the other stylesheets follow the step too: no text and no line height in px', () => {
  for (const name of ['asks.css']) {
    const css = readFileSync(join(STATIC, name), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
    assert.deepEqual(css.match(/font-size:\s*[\d.]*[1-9][\d.]*px/g) || [], [], name + ': sized in px');
    assert.doesNotMatch(css, /line-height:\s*[\d.]+px/, name + ': a line height in px');
  }
});
