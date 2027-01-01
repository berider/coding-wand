
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { T, t, actionLabel, learnActionLabels, ACTION_LABELS, BUTTON_GROUPS, REACTION_LABELS } from '../../zcb_console/static/js/texts.js';
import { REACTION_GLYPHS } from '../../zcb_console/static/js/config.js';

const STATIC = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'zcb_console', 'static');

test('templates fill their names; an unknown key or name shows as it is', () => {
  assert.equal(t('youPressed', { label: '停止' }), '你点了：停止');
  assert.equal(t('tooLong', { max: 20000 }), '消息太长了（最多 20000 字），请分几次发。');
  assert.equal(t('menuVersion', {}), '页面 {version}');
  assert.equal(t('noSuchKey'), 'noSuchKey');
  assert.equal(t('send'), T.send);
});

test('what a button did: the table\'s label, else the action\'s own name', () => {
  assert.equal(actionLabel('stop'), '停止');
  assert.equal(actionLabel('compact'), '压缩');
  assert.equal(actionLabel('some-later-command'), 'some-later-command');
  assert.equal(actionLabel('toString'), 'toString', 'not something inherited');
  assert.equal(actionLabel(null), '');
  assert.equal(t('youPressed', { label: actionLabel('new') }), '你点了：新建会话');
});

test('the labels of the buttons are the service\'s own, and the server\'s answer wins over the page\'s copy', () => {

  const service = readFileSync(join(STATIC, '..', 'texts.py'), 'utf8');
  const table = service.slice(service.indexOf('BUTTONS = {'), service.indexOf('\n}\n', service.indexOf('BUTTONS = {')));
  const rows = [...table.matchAll(/^\s+"([a-z]+)": \("([^"]+)", "/gm)].map((m) => [m[1], m[2]]);
  assert.ok(rows.length >= 28, 'read ' + rows.length + ' rows of texts.py');
  for (const [name, label] of rows) assert.equal(ACTION_LABELS[name], label, name);

  assert.deepEqual(Object.keys(ACTION_LABELS).filter((name) => !rows.some((row) => row[0] === name)).sort(), ['attach', 'new', 'rename']);

  const groups = /GROUPS = \(([^)]*)\)/.exec(readFileSync(join(STATIC, '..', 'actions.py'), 'utf8'))[1].match(/[a-z]+/g);
  assert.deepEqual(Object.keys(BUTTON_GROUPS), groups);

  learnActionLabels({ compact: '压一压', 'some-later-command': '新命令', bad: 7, empty: '' });
  assert.equal(actionLabel('compact'), '压一压');
  assert.equal(actionLabel('some-later-command'), '新命令');
  assert.equal(actionLabel('bad'), 'bad');
  assert.equal(actionLabel('empty'), 'empty');
  learnActionLabels({ compact: '压缩' });
});

test('every mark the Bot uses has a glyph and a meaning', () => {
  assert.deepEqual(Object.keys(REACTION_GLYPHS).sort(), ['book', 'check', 'cross_mark', 'eyes', 'hourglass', 'stop_button']);
  assert.deepEqual(Object.keys(REACTION_LABELS).sort(), Object.keys(REACTION_GLYPHS).sort());
});

test('index.html and the modules name only keys the texts module has', () => {
  const html = readFileSync(join(STATIC, 'index.html'), 'utf8');
  const keys = [...html.matchAll(/data-t(?:-placeholder|-label|-aria)?="([^"]+)"/g)].map((m) => m[1]);
  assert.ok(keys.length > 20, String(keys.length));
  for (const key of keys) assert.ok(Object.hasOwn(T, key), 'index.html: ' + key);
  for (const file of readdirSync(join(STATIC, 'js'))) {
    const source = readFileSync(join(STATIC, 'js', file), 'utf8');
    for (const m of source.matchAll(/\bT\.([A-Za-z]\w*)/g)) assert.ok(Object.hasOwn(T, m[1]), file + ': T.' + m[1]);
    for (const m of source.matchAll(/\bt\('([A-Za-z]\w*)'/g)) assert.ok(Object.hasOwn(T, m[1]), file + ": t('" + m[1] + "')");
  }
});
