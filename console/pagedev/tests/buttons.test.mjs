

import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeButtons, buttonLabel, codeDigits, labelsOf } from '../../zcb_console/static/js/buttons.js';

const ANSWER = {
  builtin: [
    { name: 'stop', label: '停止', args: 'none', hint: '', fresh: false, group: 'session' },
    { name: 'model', label: '模型', args: 'optional', hint: '模型名，或 auto；留空列出可选的模型', fresh: false, group: 'session' },
    { name: 'context', label: '上下文', args: 'none', hint: '', fresh: false, group: 'context', confirm: true },
    { name: 'permission', label: '权限', args: 'optional', hint: 'auto 或 manual；留空查看现在的', fresh: true, group: 'session' },
    { name: 'find', label: '搜索', args: 'required', hint: '要找的词，多个词用空格分开', fresh: false, group: 'instance' },
  ],
  custom: [
    { label: '跑测试', text: '跑一遍测试，把失败的列出来。', confirm: false },
    { label: '提交并推送', text: '第一行\n第二行', confirm: true },
  ],
};

test('the rows under their groups, in the server\'s order; the groups in the page\'s', () => {
  const list = normalizeButtons(ANSWER);
  assert.deepEqual(list.groups.map((g) => [g.id, g.label, g.rows.map((r) => r.name)]), [
    ['session', '这个会话', ['stop', 'model', 'permission']],
    ['context', '上下文和回合', ['context']],
    ['instance', 'Bot 和这台机器', ['find']],
  ]);
  assert.deepEqual(list.groups[0].rows[2], { name: 'permission', label: '权限', args: 'optional', hint: 'auto 或 manual；留空查看现在的', fresh: true, confirm: false });
  assert.deepEqual(list.custom, [
    { label: '跑测试', text: '跑一遍测试，把失败的列出来。', confirm: false },
    { label: '提交并推送', text: '第一行\n第二行', confirm: true },
  ]);
});

test('an answer of another shape gives what can be read of it, never an error', () => {
  assert.deepEqual(normalizeButtons(null), { groups: [], custom: [] });
  assert.deepEqual(normalizeButtons({}), { groups: [], custom: [] });
  assert.deepEqual(normalizeButtons({ builtin: 'no', custom: {} }), { groups: [], custom: [] });
  const list = normalizeButtons({
    builtin: [
      null, 'stop', { label: 'no name' }, { name: '' },
      { name: 'later', group: 'plugins', args: 'many' },
      { name: 'bare' },
      { name: 'later', label: 'twice' },
    ],
    custom: [null, { label: '', text: 'x' }, { label: 'x' }, { label: ' 好 ', text: 'y', confirm: 'yes' }, { label: 7, text: 'z' }],
  });
  assert.deepEqual(list.groups, [
    { id: 'plugins', label: 'plugins', rows: [{ name: 'later', label: 'later', args: 'optional', hint: '', fresh: false, confirm: false }] },
    { id: 'other', label: '其他', rows: [{ name: 'bare', label: 'bare', args: 'optional', hint: '', fresh: false, confirm: false }] },
  ]);
  assert.deepEqual(list.custom, [{ label: '好', text: 'y', confirm: false }]);
});

test('a button that asks for something first says so with its name', () => {
  assert.equal(buttonLabel({ label: '停止', args: 'none' }), '停止');
  assert.equal(buttonLabel({ label: '模型', args: 'optional' }), '模型…');
  assert.equal(buttonLabel({ label: '搜索', args: 'required' }), '搜索…');
});

test('the six digits of a code, however they were typed or pasted', () => {
  assert.equal(codeDigits('123456'), '123456');
  assert.equal(codeDigits(' 123 456 '), '123456');
  assert.equal(codeDigits('123-456'), '123456');
  assert.equal(codeDigits('12345'), '');
  assert.equal(codeDigits('1234567'), '');
  assert.equal(codeDigits('12345a'), '');
  assert.equal(codeDigits('１２３４５６'), '', 'ASCII digits only: what the login module takes');
  assert.equal(codeDigits(''), '');
  assert.equal(codeDigits(null), '');
});

test('the labels an answer carries, by name', () => {
  assert.deepEqual(labelsOf(ANSWER), { stop: '停止', model: '模型', context: '上下文', permission: '权限', find: '搜索' });
  assert.deepEqual(labelsOf(null), {});
});

test('a row the service marks confirm keeps the mark; one without the field is not asked', () => {
  const list = normalizeButtons({ builtin: [
    { name: 'compact', label: '压缩', args: 'optional', hint: '', fresh: false, confirm: true, group: 'context' },
    { name: 'stop', label: '停止', args: 'none', hint: '', fresh: false, group: 'session' },
    { name: 'odd', label: 'odd', confirm: 'yes' },
  ] });
  const rows = list.groups.flatMap((g) => g.rows);
  assert.deepEqual(rows.map((r) => [r.name, r.confirm]), [['stop', false], ['compact', true], ['odd', false]]);
});
