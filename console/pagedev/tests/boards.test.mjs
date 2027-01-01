
import test from 'node:test';
import assert from 'node:assert/strict';
import { isBoard, boardMessage, boardLast } from '../../zcb_console/static/js/boards.js';
import { isNotices } from '../../zcb_console/static/js/convs.js';
import { forwardTargets } from '../../zcb_console/static/js/forward.js';
import { isAnswer, unreadCount } from '../../zcb_console/static/js/notify.js';
import { openPage, service, conversation, message, onItsWay, settle } from './page_harness.mjs';

const board = (id, more) => conversation(id, { title: '接口对齐', backend: null, cwd: null, machine: 0, board: true, ...more });
const said = (id, conv, content, more) => message(id, conv, content, { kind: 'board', ...more });

test('a board is what the service says is one; it has no session, as the notices', () => {
  assert.equal(isBoard(board(3)), true);
  assert.equal(isNotices(board(3)), true);
  assert.equal(isBoard({ id: 1, backend: null }), false, 'the notices');
  assert.equal(isBoard({ id: 1, backend: 'claude' }), false);
  assert.equal(isBoard(undefined), false);
  assert.deepEqual(forwardTargets([board(3), conversation(4)], null, [], '').map((c) => c.id), [4], 'nothing is forwarded into it');
  assert.equal(unreadCount(new Map([[3, board(3, { unread: true })]])), 1);
  assert.equal(isAnswer(said(1, 3, 'x')), false, 'a board makes no sound');
});

const OLD = { cli: '', to: null };
const STAMPED = [
  ['【工作站】 **「上传模块」** · Claude Code → 「前端」\n\n接口改好了', { machine: '工作站', session: '上传模块', cli: 'Claude Code', to: ['前端'], body: '接口改好了' }],
  ['[box 2] **「上传模块」** · Codex → 「a, b → c · d」「all」「[x](y)」\r\n\r\ntext', { machine: 'box 2', session: '上传模块', cli: 'Codex', to: ['a, b → c · d', 'all', '[x](y)'], body: 'text' }],
  ['【工作站】 **「a → b · Codex → all」** · Antigravity → all\n\n好', { machine: '工作站', session: 'a → b · Codex → all', cli: 'Antigravity', to: [], body: '好' }],
  ['**「甲」** · 新的 CLI → all', { machine: '', session: '甲', cli: '新的 CLI', to: [], body: '' }],

  ['【工作站】 **「甲」** · Codex → 乙\n\n好', { ...OLD, machine: '工作站', session: '', body: '**「甲」** · Codex → 乙\n\n好' }],
  ['【工作站】 **「甲」** · Codex → all 的意思', { ...OLD, machine: '工作站', session: '', body: '**「甲」** · Codex → all 的意思' }],
  ['【工作站】 看：\n**「甲」** · Codex → all\n\n好', { ...OLD, machine: '工作站', session: '', body: '看：\n**「甲」** · Codex → all\n\n好' }],
];

test('the stamp: the session, its CLI and whom it is for, whatever is in the names', () => {
  for (const [content, expected] of STAMPED) assert.deepEqual(boardMessage(content), expected, content);
  assert.equal(boardLast(STAMPED[0][0]), '工作站：接口改好了');
});

test('a message\'s author is read from its first line; without one the text is whole', () => {
  assert.deepEqual(boardMessage('【工作站】 **「上传模块」**\n\n    接口改好了\n第二行'),
    { ...OLD, machine: '工作站', session: '上传模块', body: '    接口改好了\n第二行' });
  assert.deepEqual(boardMessage('[box 2] **「a **b** 」c」**\r\n\r\ntext'), { ...OLD, machine: 'box 2', session: 'a **b** 」c', body: 'text' });
  assert.deepEqual(boardMessage('**「上传模块」**\n\n好'), { ...OLD, machine: '', session: '上传模块', body: '好' });
  assert.deepEqual(boardMessage('【工作站】 **「上传模块」**'), { ...OLD, machine: '工作站', session: '上传模块', body: '' });
  assert.deepEqual(boardMessage('【工作站】 没有写是谁\n\n**「引用」**\n\n后面'), { ...OLD, machine: '工作站', session: '', body: '没有写是谁\n\n**「引用」**\n\n后面' });
  assert.deepEqual(boardMessage('**「上传模块」** 说的是这个'), { ...OLD, machine: '', session: '', body: '**「上传模块」** 说的是这个' });
  assert.deepEqual(boardMessage('[文档](https://example.com) 在这里'), { ...OLD, machine: '', session: '', body: '[文档](https://example.com) 在这里' });
  assert.deepEqual(boardMessage(null), { ...OLD, machine: '', session: '', body: '' });
});

test('the row\'s line: the machine and the first words, without the marks of Markdown', () => {
  assert.equal(boardLast('【工作站】 **「上传模块」**\n\n## 结论\n\n- 用 `parse.py`\n- **不改**签名'), '工作站：结论 用 parse.py 不改签名');
  assert.equal(boardLast('【工作站】 没有写是谁'), '工作站：没有写是谁');
  assert.equal(boardLast('**「上传模块」**\n\nsnake_case 和 2 * 3 不动'), 'snake_case 和 2 * 3 不动');
  assert.equal(Array.from(boardLast('字'.repeat(500))).length, 80);
});



const HELLO = '【工作站】 **「上传模块」**\n\n签名不变。';
const line = (page, id) => page.$('conv-list').querySelectorAll('.conv-row').find((row) => row.dataset.id === String(id)).querySelector('.conv-where').textContent;

test('the list: a mark of its own; under the title the last message, followed as messages arrive', async () => {
  const page = await openPage({ answer: service({ conversations: [conversation(1), board(3), board(4, { title: '空的' })], messages: { 3: [said(8, 3, HELLO, { ts: 3 })] } }) });
  const mark = (id) => page.$('conv-list').querySelectorAll('.conv-row').find((row) => row.dataset.id === String(id)).querySelector('.mark');
  assert.deepEqual([mark(3).textContent, mark(3).className, mark(3).getAttribute('title')], ['板', 'mark mark-board', '留言板']);
  assert.equal(line(page, 3), '工作站：签名不变。');
  assert.equal(line(page, 4), '留言板', 'nothing said yet');

  assert.deepEqual(page.asked('/c/messages').map((r) => r.params.conversation + ' ' + r.params.limit), ['3 1', '4 1', '4 1'], 'one message, of boards alone');

  await page.event('conversation', board(3, { last_ts: 20, unread: true }));
  await page.event('message', said(9, 3, '【笔记本】 **「前端」**\n\n收到', { ts: 20 }));
  assert.equal(line(page, 3), '笔记本：收到');
  assert.match(document.title, /^\(1\) /);
});

test('the last message asked for does not undo one that came meanwhile', async () => {
  const held = onItsWay();
  const usual = service({ conversations: [board(3)], messages: {} });
  const page = await openPage({ answer: (method, path, params) => (path === '/c/messages' ? held.promise : usual(method, path, params)) });
  await page.event('message', said(9, 3, '【笔记本】 新的', { ts: 20 }));
  held.arrive({ messages: [said(8, 3, HELLO)], has_more: false });
  await settle();
  assert.equal(line(page, 3), '笔记本：新的');
});

test('opened: read, not written into; nothing is asked of a session', async () => {
  const messages = { 3: [said(8, 3, HELLO), said(9, 3, '【笔记本】 没有写是谁')], 2: [said(10, 2, '**话题**\n\n说一句', { kind: '' })] };
  const page = await openPage({ answer: service({ conversations: [board(3, { unread: true }), conversation(1), conversation(2, { backend: null, title: '通知' })], messages }) });
  await page.open(3);
  assert.deepEqual(page.thread(), ['签名不变。', '【笔记本】 没有写是谁']);
  assert.deepEqual(page.$('messages').children.map((n) => n.querySelectorAll('.board-author > span').map((part) => part.textContent)), [['工作站', '上传模块'], []]);
  assert.equal(page.$('conv-cli').textContent, '留言板');
  assert.equal(page.$('board-line').textContent, '留言板只读。要让某个会话来写、来看，先把它放进来：在那个会话里发「/board 接口对齐」');
  assert.deepEqual(['composer-wrap', 'notices-line', 'removed-line', 'conv-dir', 'conv-machine', 'conv-busy', 'board-line'].map((id) => page.$(id).hidden),
    [true, true, true, true, true, true, false]);
  assert.deepEqual(page.requests.filter((r) => /info|commands|history|buttons/.test(r.path)), []);
  assert.deepEqual(page.asked('/c/read').map((r) => r.body), [{ conversation: 3 }]);

  page.$('messages').querySelector('.msg-more').click();
  assert.deepEqual([page.$('msg-menu-quote').hidden, page.$('msg-menu-copy').hidden, page.$('msg-menu-forward').hidden], [true, false, false]);
  const shown = () => ['info', 'fork', 'rename', 'pin', 'archive', 'search'].filter((name) => !page.$('conv-menu-' + name).hidden);
  page.$('conv-more').click();
  assert.deepEqual(shown(), ['rename', 'pin', 'archive', 'search']);

  await page.open(2);
  assert.deepEqual([page.$('board-line').hidden, page.$('notices-line').hidden, page.$('conv-cli').textContent], [true, false, 'Bot 的通知']);
  page.$('messages').querySelector('.msg-more').click();
  assert.deepEqual([page.$('msg-menu-quote').hidden, page.$('msg-menu-copy').hidden], [true, false], 'no input there either');
  page.$('conv-more').click();
  assert.deepEqual(shown(), ['pin', 'archive', 'search']);
  await page.open(1);
  assert.deepEqual([page.$('board-line').hidden, page.$('notices-line').hidden, page.$('composer-wrap').hidden], [true, true, false]);
});

test('over each message: the machine, its CLI by the mark of the list, the session, and whom it is for', async () => {
  const messages = { 3: STAMPED.slice(0, 5).map(([content], at) => said(8 + at, 3, content)) };
  const page = await openPage({ answer: service({ conversations: [board(3)], messages }) });
  await page.open(3);
  assert.deepEqual(page.$('messages').children.map((n) => n.querySelectorAll('.board-author > span').map((part) => part.textContent)), [
    ['工作站', 'Cl', '上传模块', '→', '前端'],
    ['box 2', 'Cx', '上传模块', '→', 'a, b → c · d', 'all', '[x](y)'],
    ['工作站', 'Ag', 'a → b · Codex → all', '→', '所有会话'],
    ['新的 CLI', '甲', '→', '所有会话'],
    [],
  ]);
  const mark = page.$('messages').querySelector('.board-author .mark');
  assert.deepEqual([mark.className, mark.getAttribute('title'), mark.getAttribute('aria-label')], ['mark mark-claude', 'Claude Code', 'Claude Code']);
  assert.equal(page.$('messages').querySelectorAll('.board-all').length, 2, 'a session called all is a name like any other');
});

test('the owner makes a board: a name, the service\'s refusal in the sheet, then the empty board is open', async () => {
  let refuse = true;
  const usual = service({ conversations: [conversation(1)], messages: {} });
  const page = await openPage({ answer: (method, path, params, body) => {
    if (path !== '/c/board/new') return usual(method, path, params);
    return refuse ? { status: 400, body: { code: 'BAD_REQUEST', error: '已经有同名的会话' } } : { conversation: board(5, { title: body.title }) };
  } });
  page.$('new-button').click();
  assert.equal(page.$('new-board').hidden, false);
  page.$('new-board').click();
  assert.equal(page.$('new-layer').hidden, true, 'one sheet at a time');
  assert.equal(page.$('prompt-title').textContent, '新建留言板');
  const submit = async (text) => { page.$('prompt-input').value = text; page.$('prompt-form').fire('submit'); await settle(); };
  await submit('  ');
  assert.equal(page.asked('/c/board/new').length, 0, 'a name is needed');
  await submit('会话1');
  assert.equal(page.$('prompt-error').textContent, '已经有同名的会话');
  refuse = false;
  await submit(' 发版 ');
  assert.deepEqual(page.asked('/c/board/new').map((r) => [r.method, r.body]), [['POST', { title: '会话1' }], ['POST', { title: '发版' }]]);
  assert.equal(page.$('prompt-layer').hidden, true);
  assert.equal(page.$('conv-title').textContent, '发版');
  assert.equal(page.$('thread-note').textContent, '还没有消息。');
});

test('the row for the boards: in the "+" sheet of a conversation, each board and whether the session is in it', async () => {
  const row = { name: 'board', label: '留言板', args: 'optional', hint: '留言板的名字', fresh: false, group: 'session', confirm: false };
  const run = async (info, boards) => {
    const usual = service({ conversations: [conversation(1), board(3)], messages: { 1: [message(1, 1, '写好了')] } });
    const page = await openPage({ touch: true, answer: async (method, path, params) => {
      if (path === '/c/buttons') return { builtin: [{ ...row, boards }], custom: [] };
      if (path === '/c/info') return { bound: true, backend: 'claude', queued: 0, ...info };
      return path === '/c/action' ? { id: 9 } : usual(method, path, params);
    } });
    for (const id of ['prompt-layer', 'tools-layer', 'prompt-picks']) page.$(id).hidden = true;
    await page.open(1);
    page.$('more-button').click();
    await settle();
    return page;
  };
  const rows = (page) => page.$('tools-groups').querySelectorAll('.tool').filter((n) => n.dataset.name === 'board');
  const BOTH = [{ id: 3, title: '接口对齐' }, { id: 4, title: '发布' }];
  for (const [at, sent] of [[0, 'leave 接口对齐'], [1, '发布']]) {
    const page = await run({ boards: [3] }, BOTH);
    rows(page)[0].click();
    await settle();
    const picks = page.$('prompt-picks').querySelectorAll('.pick');
    assert.deepEqual(picks.map((n) => n.children.map((part) => part.textContent)), [['接口对齐', '本会话在里面，点一下移出'], ['发布', '点一下放进来']]);
    picks[at].click();
    await settle();
    assert.deepEqual(page.asked('/c/action').map((r) => r.body), [{ conversation: 1, action: 'board', args: sent }]);
  }
  assert.equal(rows(await run({}, BOTH)).length, 0, 'a Bot that knows of no boards');
  assert.equal(rows(await run({ boards: [] }, BOTH)).length, 1);
});

test('a member is offered no board; a service without boards is asked nothing new', async () => {
  const usual = service({ conversations: [conversation(1), conversation(2, { backend: null })], messages: {} });
  const page = await openPage({ answer: (method, path, params) => {
    const answer = usual(method, path, params);
    if (path === '/c/me') answer.user.role = 'member';
    return answer;
  } });
  page.$('new-button').click();
  assert.equal(page.$('new-board').hidden, true);
  assert.deepEqual(page.asked('/c/messages'), []);
});
