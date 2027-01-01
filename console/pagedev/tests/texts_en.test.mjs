


import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as zh from '../../zcb_console/static/js/texts.js';
import * as en from '../../zcb_console/static/js/texts_en.js';



function tables(module) {
  return Object.keys(module).filter((name) => {
    const value = module[name];
    return value !== null && typeof value === 'object' && !Array.isArray(value);
  }).sort();
}

const placeholders = (text) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

const CHINESE = /[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]|[\u{20000}-\u{2ffff}]/u;

test('the English module has exactly the tables of texts.js', () => {
  assert.ok(tables(zh).length >= 8, tables(zh).join(', '));
  assert.deepEqual(tables(en), tables(zh));
  assert.deepEqual(Object.keys(en).filter((name) => typeof en[name] === 'function'), [], 'data only');
});

for (const name of tables(zh)) {
  test(name + ': the same keys, the same placeholders, nothing empty, no Chinese', () => {
    const want = zh[name];
    const got = en[name] || {};
    assert.deepEqual(Object.keys(got).sort(), Object.keys(want).sort(), name + ': keys');
    for (const key of Object.keys(want)) {
      const text = got[key];
      assert.equal(typeof text, 'string', name + '.' + key);
      assert.ok(text.trim().length > 0, name + '.' + key + ' is empty');
      assert.deepEqual(placeholders(text), placeholders(want[key]), name + '.' + key + ': placeholders');
      assert.ok(!/[<>]/.test(text), name + '.' + key + ': no markup');
      assert.ok(!CHINESE.test(text), name + '.' + key + ': Chinese left in "' + text + '"');
    }
  });
}

test('the product is Wand', () => {
  assert.equal(en.T.appName, 'Wand');
});

test('the labels of the buttons are the service\'s own in English too', () => {

  const service = readFileSync(new URL('../../zcb_console/texts_en.py', import.meta.url), 'utf8');
  const table = service.slice(service.indexOf('BUTTONS = {'), service.indexOf('\n}\n', service.indexOf('BUTTONS = {')));
  const rows = [...table.matchAll(/^\s+"([a-z]+)": \("([^"]+)", "/gm)];
  assert.ok(rows.length >= 28, 'read ' + rows.length + ' rows of texts_en.py');
  for (const [, name, label] of rows) assert.equal(en.ACTION_LABELS[name], label.replaceAll("'", '’'), name);
});

test('the check finds what it is for', () => {
  assert.ok(CHINESE.test('发送') && CHINESE.test('（') && CHINESE.test('：') && CHINESE.test('「'));
  assert.ok(!CHINESE.test('Send “{name}” · ↓ ❓ 📨 don’t …'));
  assert.deepEqual(placeholders('{used} / {limit} ({percent}%)'), ['limit', 'percent', 'used']);
});
