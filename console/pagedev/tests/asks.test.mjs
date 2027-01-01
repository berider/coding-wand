


import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import {
  BESIDE_QUERY, answerText, carry, chosenCount, entryHeadIndex, groups, itemsOf, newestAsk, openAsk, prune,
  saidInTurn, stacked, toggle,
} from '../../zcb_console/static/js/asks.js';
import { T } from '../../zcb_console/static/js/texts.js';
import { WIDE_QUERY } from '../../zcb_console/static/js/config.js';

globalThis.location = { origin: 'https://console.example.test' };
const { renderMarkdown } = await import('../../zcb_console/static/js/markdown.js');

const STATIC = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'zcb_console', 'static');
const read = (rel) => readFileSync(join(STATIC, rel), 'utf8');

test('a written answer stays with its conversation even while the panel is closed', () => {
  const fields = {};
  let id = 1;
  let refresh;
  const context = {
    BESIDE_QUERY, window: { matchMedia: () => ({ addEventListener() {} }) },
    $: (name) => (fields[name] = { value: '', addEventListener() {}, setAttribute() {} }),
    initAskCards: () => ({ onChange(fn) { refresh = fn; } }), show() {}, t() {},
  };

  vm.runInNewContext(read('js/askpanel.js').replace(/^import .*$/gm, '').replace('export function', 'function'), context);
  context.initAsks({ thread: () => ({ conversation: () => id }), asksOpen: () => 1 });
  const answer = fields['asks-text'];
  refresh();
  answer.value = 'only for the first one';
  id = 2;
  refresh();
  assert.equal(answer.value, '');
  answer.value = 'second draft';
  id = null;
  refresh();
  id = 1;
  refresh();
  assert.equal(answer.value, 'only for the first one');
  id = 2;
  refresh();
  assert.equal(answer.value, 'second draft');
});


function item(n, text, extra) {
  return Object.assign({ n: n, text: text, entry: null, at: null, options: [], background: null, message: null }, extra || {});
}
function ask(id, items, extra) {
  return Object.assign({ id: id, kind: 'ask', from: 'bot', content: '…', card: { label: 'Claude Code', ref: 'ab12', items: items } }, extra || {});
}
function progress(id, ref, entries) {
  return { id: id, kind: 'progress', from: 'bot', content: '…', card: { label: 'Claude Code', ref: ref, entries: entries } };
}

test('the items of a card, and nothing of a message that is none', () => {
  const card = ask(7, [item(1, '用哪个目录？', { options: ['甲', '乙'], entry: 4, at: '20:55', background: '先说背景。', message: 5 })]);
  assert.deepEqual(itemsOf(card), [{ n: 1, text: '用哪个目录？', options: ['甲', '乙'], entry: 4, at: '20:55', background: '先说背景。', message: 5 }]);
  for (const other of [null, undefined, {}, { kind: 'ask' }, { kind: 'ask', card: null }, { kind: 'ask', card: { items: 'no' } },
    { kind: '', card: card.card }, { kind: 'progress', card: card.card }, { kind: 'ask_old', card: card.card }]) {
    assert.deepEqual(itemsOf(other), [], JSON.stringify(other));
  }
});

test('a card of a shape the page does not know is read as far as it goes, never thrown on', () => {
  const odd = ask(7, [
    null, 'text', { n: '1', text: 'a number as text' }, { n: 2 },
    { n: 3, text: '没有别的字段' },
    { n: 4, text: '字段的类型不对', options: 'yes', entry: '4', at: 2055, background: 7, message: '5' },
    { n: 5, text: '选项里混着别的', options: ['好', 7, null, '', '  ', '不好'], background: '   ', later: { field: true } },
  ]);
  assert.deepEqual(itemsOf(odd), [
    { n: 3, text: '没有别的字段', options: [], entry: null, at: null, background: null, message: null },
    { n: 4, text: '字段的类型不对', options: [], entry: null, at: null, background: null, message: null },
    { n: 5, text: '选项里混着别的', options: ['好', '不好'], entry: null, at: null, background: null, message: null },
  ]);
});

test('the card that waits is the newest one, and only while the service says that something waits', () => {
  const messages = [ask(9, [item(1, '第二张')]), { id: 12, kind: '', from: 'bot', content: '回答' }, ask(4, [item(1, '第一张')]),
    { id: 11, kind: 'ask_old', from: 'bot', content: '…' }, ask(10, []), { id: 20, kind: 'ask', from: 'bot', content: '读不出来的卡片' }];
  assert.equal(newestAsk(messages).id, 9, 'a card without items is none; the order of the list does not matter');
  assert.equal(openAsk(messages, 1).id, 9);
  assert.equal(openAsk(messages, 0), null, 'the page does not decide by itself that a card waits');
  assert.equal(openAsk(messages, undefined), null);
  assert.equal(openAsk([], 3), null, 'something waits, but its card is not among what is loaded');
  assert.equal(newestAsk(null), null);
});

test('no card waits while newer messages are not loaded: the one the count is of may be among them', () => {


  const old = ask(120, [item(1, '删掉 scratch 分支吗？', { options: ['删除', '保留'] })]);
  const window = [{ id: 118, kind: '', from: 'me', content: '挨个跑一遍' }, old, { id: 121, kind: '', from: 'bot', content: '好的' }];
  assert.equal(openAsk(window, 1, true), null);
  assert.equal(openAsk(window, 1, false).id, 120, 'the newest page is loaded: the rule is as before');
  assert.equal(openAsk(window, 1).id, 120);
  const newest = ask(480, [item(1, '生产库的备份删掉还是保留？', { options: ['删除', '保留'] })]);
  assert.equal(openAsk(window.concat([newest]), 1, false).id, 480);
});

test('items said in the same breath stand under what was said with them once', () => {
  const said = '看完了，有两件事要你定。';
  const items = [
    item(1, '甲？', { entry: 4, at: '14:28', background: said, message: 30 }),
    item(2, '乙？', { entry: 4, at: '14:28', background: said, message: 30 }),
    item(3, '丙？', { entry: 7, at: '14:31', background: '后来又说了一段。', message: 30 }),
    item(4, '丁？', { at: '14:40' }),
    item(5, '戊？', { at: '14:41' }),
    item(6, '己？', { entry: 4, at: '14:28', background: said, message: 30 }),
  ];
  const found = groups(items);
  assert.deepEqual(found.map((group) => [group.entry, group.at, group.background, group.message, group.items.map((i) => i.n)]), [
    [4, '14:28', said, 30, [1, 2]],
    [7, '14:31', '后来又说了一段。', 30, [3]],
    [null, '14:40', null, null, [4]],
    [null, '14:41', null, null, [5]],
    [4, '14:28', said, 30, [6]],
  ]);
  assert.deepEqual(groups([]), []);

  const late = groups([item(1, '甲？', { entry: 2 }), item(2, '乙？', { entry: 2, background: '背景', message: 8 })]);
  assert.deepEqual([late[0].background, late[0].message, late[0].items.length], ['背景', 8, 2]);
});

test('a tap chooses, the same tap again takes it back, another one replaces it: one choice per item', () => {
  let chosen = {};
  chosen = toggle(chosen, 1, '甲');
  assert.deepEqual(chosen, { 1: '甲' });
  chosen = toggle(chosen, 2, '保留');
  chosen = toggle(chosen, 1, '乙');
  assert.deepEqual(chosen, { 1: '乙', 2: '保留' });
  const before = chosen;
  chosen = toggle(chosen, 2, '保留');
  assert.deepEqual(chosen, { 1: '乙' });
  assert.deepEqual(before, { 1: '乙', 2: '保留' }, 'the object handed in is not changed');
});

test('what is sent: a line per answered item with its number, also on a card with one item', () => {
  const one = [item(1, '要不要先备份？', { options: ['备份', '不用'] })];
  assert.equal(answerText(one, { 1: '备份' }, ''), '1. 备份');
  assert.equal(answerText(one, { 1: '备份' }, '先备份到 /data'), '1. 备份\n先备份到 /data');
  assert.equal(answerText(one, {}, '  等我看一下再说  '), '等我看一下再说');
  assert.equal(answerText(one, {}, ''), '', 'nothing chosen, nothing written: nothing to send');
  const three = [item(1, '格式？', { options: ['只出 CSV', '只出 XLSX'] }), item(2, '旧接口？', { options: ['保留', '直接删'] }), item(3, '在哪台机器？')];
  assert.equal(answerText(three, { 2: '直接删', 1: '只出 CSV' }, ''), '1. 只出 CSV\n2. 直接删', 'in the card\'s order, whatever was tapped first');
  assert.equal(answerText(three, { 2: '保留' }, ''), '2. 保留', 'an item nothing was chosen for is left out');
  assert.equal(answerText(three, { 1: '只出 XLSX' }, '第三个在 worker-2 上'), '1. 只出 XLSX\n第三个在 worker-2 上');
  assert.equal(answerText(three, {}, '都先不动'), '都先不动');

  assert.equal(answerText(three, { 1: '/bot restart', 3: '甲', 9: '乙' }, ''), '');
  assert.equal(chosenCount({ 1: '只出 CSV', 2: '没有这个选项', 9: '乙' }, three), 1);
  assert.deepEqual(prune({ 1: '只出 CSV', 2: '保留' }, three.slice(1)), { 2: '保留' });
});



const PERMISSION_WORDS = [
  '允许', '同意', '可以', '批准', '好', '行', 'ok', 'yes', 'y', 'allow', 'approve',
  '拒绝', '不同意', '不可以', '不行', '不要', 'deny', 'no',
  '永久允许', '总是允许', '一直允许', '以后都允许', '以后不用问', 'always', 'always allow', 'allow always', "don't ask again",
];

test('a button never sends a bare word the Bot reads as the answer to a waiting permission request', () => {


  PERMISSION_WORDS.forEach(function (word) {
    const one = [item(1, '要不要顺手把 README 也更新一下？', { options: [word, '不用'] })];
    const sent = answerText(one, { 1: word }, '');
    assert.notEqual(sent, word, word);
    assert.ok(sent.startsWith('1. '), JSON.stringify(sent));
    assert.notEqual(sent.trim().toLowerCase(), word.toLowerCase(), word);
  });
});

test('a choice stays with its item when the card is posted again, and with nothing else', () => {
  const before = [item(1, '格式？', { options: ['CSV', 'XLSX'] }), item(2, '旧接口？', { options: ['保留', '直接删'] })];
  const again = before.concat([item(3, '在哪台机器？')]);
  assert.deepEqual(carry({ 1: 'CSV', 2: '直接删' }, before, again), { 1: 'CSV', 2: '直接删' }, 'the Bot posts the whole card anew for a new item');

  const other = [item(1, '要不要发版？', { options: ['CSV', 'XLSX'] }), item(2, '旧接口？', { options: ['保留'] })];
  assert.deepEqual(carry({ 1: 'CSV', 2: '直接删' }, before, other), {});
  assert.deepEqual(carry({ 1: 'CSV' }, [], before), {}, 'no card before: nothing to carry');
  assert.deepEqual(carry({}, before, again), {});
});

test('few short options stand side by side, long or many ones under each other', () => {
  assert.equal(stacked(['今晚跑', '现在跑']), false);
  assert.equal(stacked(['删', '留着', '再说']), false);
  assert.equal(stacked(['删', '留着', '再说', '跳过']), false);

  assert.equal(stacked(['只出 CSV', '只出 XLSX', '两种都出']), true);
  assert.equal(stacked(['删', '留着', '再说', '问问别人']), true);
  assert.equal(stacked(['一', '二', '三', '四', '五']), true);
  assert.equal(stacked(['好', '周二 22:00–23:00，夜间低峰']), true);
});

test('what the newest turn said: its entries from every card of the turn, in order', () => {
  const messages = [
    progress(10, 'aaaa', [{ n: 1, kind: 'status', text: '上一轮' }, { n: 2, kind: 'progress', text: '上一轮说的' }]),
    { id: 11, kind: '', from: 'bot', content: '上一轮的回答' },
    progress(21, 'bbbb', [{ n: 4, kind: 'progress', text: '第二张卡上的第四条' }, { n: 6, kind: 'progress', text: '第六条' }]),
    progress(20, 'bbbb', [{ n: 1, kind: 'status', text: '开始了' }, { n: 3, kind: 'progress', text: '第三条' }]),
    ask(22, [item(1, '问题')]),
  ];
  assert.deepEqual(saidInTurn(messages), { ref: 'bbbb', entries: [
    { n: 1, kind: 'status', text: '开始了', message: 20 },
    { n: 3, kind: 'progress', text: '第三条', message: 20 },
    { n: 4, kind: 'progress', text: '第二张卡上的第四条', message: 21 },
    { n: 6, kind: 'progress', text: '第六条', message: 21 },
  ] });
  assert.deepEqual(saidInTurn([]), { ref: null, entries: [] });
  assert.deepEqual(saidInTurn([{ id: 1, kind: 'progress', from: 'bot', content: 'a service that gives no card' }]), { ref: null, entries: [] });

  const bare = [progress(5, null, [{ n: 1, kind: 'progress', text: '旧的' }]), progress(6, null, [{ n: 1, kind: 'progress', text: '新的' }])];
  assert.deepEqual(saidInTurn(bare).entries, [{ n: 1, kind: 'progress', text: '新的', message: 6 }]);

  const odd = [progress(7, 'cccc', [{ n: 1, kind: 'later-kind', text: '甲' }, { n: '2', text: '乙' }, null, { n: 3 }])];
  assert.deepEqual(saidInTurn(odd).entries, [{ n: 1, kind: 'progress', text: '甲', message: 7 }]);
});

test('the head of an entry on a rendered card is the bold line that begins with its number', () => {
  const heads = ['1. 状态', '4. 进度', '14. 进度', '40. Progress'];
  assert.equal(entryHeadIndex(heads, 4), 1);
  assert.equal(entryHeadIndex(heads, 1), 0, 'not the 14th');
  assert.equal(entryHeadIndex(heads, 14), 2);
  assert.equal(entryHeadIndex(heads, 40), 3);
  assert.equal(entryHeadIndex(heads, 2), -1);
  assert.equal(entryHeadIndex([], 1), -1);
});

test('an answer to items 1 and 3 reads 1 and 3 in the person\'s own bubble, not 1 and 2', () => {

  const items = [item(1, '甲？', { options: ['是', '否'] }), item(2, '乙？', { options: ['是', '否'] }), item(3, '丙？', { options: ['是', '否'] })];
  const sent = answerText(items, { 1: '是', 3: '否' }, '');
  assert.equal(sent, '1. 是\n3. 否');
  assert.equal(renderMarkdown(sent).replace(/\n/g, ''), '<ol><li value="1">是</li><li value="3">否</li></ol>');
  assert.equal(renderMarkdown('2. 乙\n5. 戊\n写在后面的话').replace(/\n/g, ''),
    '<ol start="2"><li value="2">乙</li><li value="5">戊<br>写在后面的话</li></ol>');

  assert.equal(renderMarkdown('1. 甲\n2. 乙\n3. 丙').replace(/\n/g, ''), '<ol><li>甲</li><li>乙</li><li>丙</li></ol>');
  assert.equal(renderMarkdown('1. 甲\n1. 乙\n1. 丙').replace(/\n/g, ''), '<ol><li>甲</li><li>乙</li><li>丙</li></ol>');
  assert.equal(renderMarkdown('3. 甲\n2. 乙').replace(/\n/g, ''), '<ol start="3"><li>甲</li><li>乙</li></ol>');
  assert.equal(renderMarkdown('7. 只有一条').replace(/\n/g, ''), '<ol start="7"><li>只有一条</li></ol>');
  assert.equal(renderMarkdown('- 甲\n- 乙').replace(/\n/g, ''), '<ul><li>甲</li><li>乙</li></ul>');

  assert.equal(renderMarkdown('1. 甲\n   1. 子一\n   4. 子四\n2. 乙').replace(/\n/g, ''),
    '<ol><li>甲<ol><li value="1">子一</li><li value="4">子四</li></ol></li><li>乙</li></ol>');

  const sanitize = read('js/sanitize.js');
  assert.match(sanitize, /ALLOWED_ATTR: \[[^\]]*'value'\]/);
  assert.match(sanitize, /data\.attrName === 'value' && !\(node\.nodeName === 'LI' && \/\^\\d\{1,9\}\$\/\.test/);
});



test('the column begins at the same width in the stylesheet and in the script, above the page\'s own breakpoint', () => {
  const width = Number(/^\(min-width: (\d+)px\)$/.exec(BESIDE_QUERY)[1]);
  const css = read('asks.css');
  assert.ok(css.includes('@media (min-width: ' + width + 'px)'), 'asks.css has the same breakpoint');
  assert.ok(css.includes('(max-width: ' + (width - 0.02) + 'px)'), 'and the sheet\'s rules end just below it');
  assert.ok(width > Number(/(\d+)px/.exec(WIDE_QUERY)[1]));
});

test('the stylesheet is the page\'s own: linked from the page, kept by the service worker, nothing from elsewhere', () => {
  const css = read('asks.css');
  assert.match(read('index.html'), /<link rel="stylesheet" href="\/static\/asks\.css">/);
  assert.ok(read('sw.js').includes("'/static/asks.css',"), 'the shell lists it (the lint looks at app.css only)');
  assert.doesNotMatch(css, /url\(|@import|\/\/[a-z0-9-]+\./i, 'no resource of any kind');
  assert.doesNotMatch(css, /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/, 'texts live in texts.js');

  const colours = css.replace(/\/\*[\s\S]*?\*\//g, '').match(/#[0-9a-f]{3,8}\b/gi) || [];

  assert.equal(colours.length, 3, 'only --ask-edge, light and dark: ' + colours.join(' '));
  assert.equal(colours[1], colours[2], 'the same dark for the system and for the choice');
  assert.match(css, /@media \(prefers-color-scheme: dark\) \{\s*:root:not\(\[data-theme="light"\]\) \{ --ask-edge:/);
  assert.match(css, /:root\[data-theme="dark"\] \{ --ask-edge:/);
});

test('the page says the texts of this feature from the one module', () => {
  for (const key of ['askMark', 'askTitle', 'askCount', 'askSendChosen', 'askSendChosenN', 'askSaid', 'askJump', 'askWrite']) {
    assert.ok(typeof T[key] === 'string' && T[key], key);
  }
  assert.equal(T.askTitle, '待你处理');
  assert.equal(T.askSaid, '这一轮说过的话');
  assert.equal(T.askJump, '跳到原处');
  assert.equal(T.askSendChosen, '发送回答');
});

test('thread.js takes a card that changed with the same content, from a page and from an update', () => {


  const thread = read('js/thread.js');
  assert.match(thread, /const sameCard = JSON\.stringify\(old\.card \|\| null\) === JSON\.stringify\(data\.card \|\| null\);/);
  assert.match(thread, /if \(sameBody && sameCard && old\.edited === data\.edited/);
  assert.match(thread, /if \(data\.card === undefined\) delete next\.card;\s*else next\.card = data\.card;/);
});
