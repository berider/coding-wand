
import test from 'node:test';
import assert from 'node:assert/strict';
import { looksOnly } from '../../zcb_console/static/js/tools.js';
import { openPage, service, settle, conversation, message, onItsWay } from './page_harness.mjs';

const FILES = ['/home/demo/p1/周报/总表.png', '/home/demo/p1/notes.md', '/srv/else/report.pdf'];
const SEND = { name: 'send', label: '让 Bot 发文件给我', args: 'required', hint: '文件路径', fresh: false, group: 'files', confirm: false };


async function withSend(files, more) {
  const usual = service({ conversations: [conversation(1)], messages: { 1: [message(1, 1, '写好了', more)] } });
  const page = await openPage({ touch: true, answer: async (method, path, params) => {
    if (path === '/c/buttons') return { builtin: [{ ...SEND, files: await files() }], custom: [] };
    return path === '/c/action' ? { id: 9 } : usual(method, path, params);
  } });
  for (const id of ['prompt-layer', 'tools-layer', 'prompt-picks']) page.$(id).hidden = true;
  await page.open(1);
  const openTools = async () => { page.$('more-button').click(); await settle(); };
  const press = async () => { page.$('tools-groups').querySelectorAll('.tool').find((n) => n.dataset.name === 'send').click(); await settle(); };
  const type = (text) => { page.$('prompt-input').value = text; page.$('prompt-input').fire('input'); };
  const shown = () => page.$('prompt-picks').querySelectorAll('.pick').map((n) => n.children.map((part) => part.textContent));
  const none = () => page.$('prompt-picks').querySelectorAll('.no-pick').length;
  const sent = () => page.asked('/c/action').map((request) => request.body);
  return { page, openTools, press, type, shown, none, sent };
}

test('the row send opens the list of files; typing narrows it; a tap sends that very path', async () => {
  const { page, openTools, press, type, shown, none, sent } = await withSend(() => FILES);
  await openTools();
  await press();
  assert.equal(page.$('prompt-layer').hidden, false);
  assert.deepEqual(shown(), [['总表.png', '周报'], ['notes.md', 'p1'], ['report.pdf', '/srv/else']]);
  type('zzz');
  assert.deepEqual([shown(), none(), page.$('prompt-picks').hidden], [[], 1, false]);
  type('REP');
  assert.deepEqual([shown(), none()], [[['report.pdf', '/srv/else']], 0]);
  page.$('prompt-picks').querySelector('.pick').click();
  await settle();
  assert.deepEqual(sent(), [{ conversation: 1, action: 'send', args: '/srv/else/report.pdf' }]);
  assert.equal(page.$('prompt-layer').hidden, true);
});

test('the keyboard\'s key and the button: the one file left is sent, of several none, a path as it is typed', async () => {
  const run = async (text) => {
    const { page, openTools, press, type, shown, sent } = await withSend(() => FILES);
    await openTools();
    await press();
    type(text);
    page.$('prompt-input').blurred = false;
    page.$('prompt-form').fire('submit');
    await settle();
    return { left: shown().length, sent: sent().map((body) => body.args), open: !page.$('prompt-layer').hidden, blurred: page.$('prompt-input').blurred };
  };
  assert.deepEqual((await run('总')).sent, [FILES[0]], 'a few letters, one file left: that file');
  assert.deepEqual(await run('e'), { left: 2, sent: [], open: true, blurred: true }, 'several: the keyboard goes, nothing is sent');
  assert.deepEqual((await run('docs/old.md')).sent, ['docs/old.md'], 'none: a path of a file the list does not have');
  assert.deepEqual((await run('/srv/else/rep')).sent, ['/srv/else/rep'], 'a whole path, although it leaves one row');
  assert.deepEqual((await run(FILES[1])).sent, [FILES[1]]);
  assert.deepEqual((await run('')).sent, [], 'nothing typed: nothing');
});

test('no files yet: the empty line with its hint, as before; files that come in while it is open are shown', async () => {
  let files = [];
  const { page, openTools, press, shown, none } = await withSend(() => files);
  await openTools();
  await press();
  assert.deepEqual([shown(), page.$('prompt-picks').hidden, none(), page.$('prompt-hint').textContent], [[], true, 0, '文件路径']);
  page.$('prompt-cancel').click();
  const late = onItsWay();
  files = late.promise;
  await openTools();
  await press();
  assert.deepEqual(shown(), []);
  late.arrive(FILES);
  await settle();
  assert.equal(shown().length, 3);
});

test('a name tapped in an answer asks for its file once: a second tap counts only some seconds after the answer', async () => {
  const { page, sent } = await withSend(() => FILES, { files: [{ name: 'a.md', path: FILES[1] }, { name: 'gone.md' }] });
  const words = page.$('messages').querySelectorAll('.file-name');
  assert.equal(words.length, 1);
  const timers = [];
  globalThis.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return { unref() {} }; };
  words[0].click();
  words[0].click();
  await settle();
  assert.equal(page.$('toast').textContent, '已让 Bot 发这个文件。');
  words[0].click();
  await settle();
  assert.deepEqual(sent(), [{ conversation: 1, action: 'send', args: FILES[1] }], 'nor right after the service has answered');
  timers.filter((timer) => timer.ms === 5000).forEach((timer) => timer.fn());
  words[0].click();
  await settle();
  assert.equal(sent().length, 2);
});

test('a name whose request was refused can be tapped again at once, and nothing says it was asked for', async () => {
  const usual = service({ conversations: [conversation(1)], messages: { 1: [message(1, 1, '写好了', { files: [{ name: 'a.md', path: FILES[1] }] })] } });
  const page = await openPage({ answer: (method, path, params) => (path === '/c/action'
    ? { status: 429, body: { error: { code: 'TOO_MANY', message: '慢一点' } } } : usual(method, path, params)) });
  await page.open(1);
  for (let i = 0; i < 2; i++) {
    page.$('messages').querySelector('.file-name').click();
    await settle();
  }
  assert.equal(page.asked('/c/action').length, 2);
  assert.notEqual(page.$('toast').textContent, '已让 Bot 发这个文件。');
});

test('rewind and restore only look when the last word is the preview\'s, any case', () => {
  assert.equal(looksOnly({ name: 'rewind' }, '2 预览'), true);
  assert.equal(looksOnly({ name: 'restore' }, '3 PREVIEW'), true);
  assert.equal(looksOnly({ name: 'rewind' }, '  1 preview  '), true);
  assert.equal(looksOnly({ name: 'rewind' }, '2'), false);
  assert.equal(looksOnly({ name: 'rewind' }, '预览 2'), false, 'only the last word');
  assert.equal(looksOnly({ name: 'compact' }, 'preview'), false, 'other rows always ask');
  assert.equal(looksOnly({ name: 'rewind' }, undefined), false);
});
