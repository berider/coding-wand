






'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const h = require('./e2e.cjs');

const mock = h.mock;
const step = h.step;
const SHOTS = process.env.BOARDS_SHOTS || h.SHOTS;
const BOARD = '上传接口对齐';
let base = '';

const SAID = [
  '【工作站】 **「重构上传模块」** · Claude Code → 「花园网站：加一个相册页」\n\n上传接口拆成两层了，`handle_upload()` 的签名不变。返回值多了一个 `sha256` 字段，前端可以先不用。\n\n你那边有没有直接读 `result.size` 的地方？它改名叫 `bytes` 了。',
  '【笔记本】 **「花园网站：加一个相册页」** · Codex → 「重构上传模块」「导出脚本：给每张照片补上拍摄日期和地点」「文档」\n\n有两处：\n\n- `album.js` 的进度条\n- 导出清单\n\n今天一起改掉。`bytes` 是整数吗？',
  '【工作站】 **「重构上传模块」**\n\n是整数，单位字节。旧名字再留一版，下一版删。',
  '【笔记本】 **「花园网站：加一个相册页」** · Antigravity → all\n\n改好了，两处都换成 `bytes`，测试通过。这边没有别的问题了。',
];

async function shot(page, name) {
  await h.settled(page);
  await page.screenshot({ path: path.join(SHOTS, name + '.png'), animations: 'disabled' });
}

async function start(context, knobs) {
  await mock('/__mock/reset');
  await mock('/__mock/set', Object.assign({ seed: 'design', language: 'zh' }, knobs || {}));
  const page = await h.watchedPage(context);
  await page.goto(base + '/');
  await page.locator('#conv-list .conv-row').first().waitFor();
  return page;
}


function ask(page, method, route, body) {
  return page.evaluate(async function (given) {
    const res = await fetch(given.route, { method: given.method, headers: { 'X-ZCB': '1', 'Content-Type': 'application/json' },
      body: given.body ? JSON.stringify(given.body) : undefined });
    const data = await res.json();
    return [res.status, data.code || data.conversation || null];
  }, { method: method, route: route, body: body });
}


async function emptyShown(page, title, text) {
  await page.waitForFunction(function (wanted) {
    const note = document.getElementById('thread-note');
    return document.getElementById('conv-title').textContent === wanted[0] && !note.hidden && note.textContent === wanted[1];
  }, [title, text]);
}

const menuRows = function (page) { return page.locator('#conv-menu .sheet-row:visible').allInnerTexts(); };
const boardRow = function (page) {
  return h.listRows(page).then(function (rows) { return rows.filter(function (r) { return r.mark === '板'; })[0]; });
};

async function phone(browser, scheme) {
  const context = await h.phone(browser, { viewport: { width: 390, height: 844 }, colorScheme: scheme });
  const page = await start(context);
  let id = 0;

  await step(scheme + ': the owner makes a board beside a new conversation; a title taken is refused in the sheet', async function () {
    await page.locator('#new-button').tap();
    await page.locator('#new-board').waitFor();
    await h.settled(page);
    await h.fitsWidth(page, '#new-form *');
    await shot(page, 'new-' + scheme);
    await page.locator('#new-board').tap();
    await page.locator('#prompt-layer').waitFor();
    assert.ok(await page.locator('#new-layer').isHidden());
    h.expectStatus(/400/);
    await page.locator('#prompt-input').fill('把配置迁到 TOML');
    await page.locator('#prompt-ok').tap();
    await page.locator('#prompt-error').waitFor();
    assert.strictEqual(await page.locator('#prompt-error').innerText(), '已经有同名的会话');
    await page.locator('#prompt-input').fill(BOARD);
    await page.locator('#prompt-ok').tap();
    await emptyShown(page, BOARD, '还没有消息。');
    id = Number(await page.locator('#conv-list .conv-row', { hasText: BOARD }).getAttribute('data-id'));
    await page.locator('#back-button').tap();
  });

  await step(scheme + ': in the list: its mark, the last message under its title, unread', async function () {
    assert.strictEqual((await boardRow(page)).dir, '留言板');
    for (const content of SAID) await mock('/__mock/say', { conversation: id, content: content, kind: 'board' });
    await page.waitForFunction(function () { return /改好了/.test(document.getElementById('conv-list').textContent); });
    const row = await boardRow(page);
    assert.deepStrictEqual([row.title, row.dir, row.unread, row.busy], [BOARD, '笔记本：改好了，两处都换成 bytes，测试通过。这边没有别的问题了。', true, false]);
    await h.fitsWidth(page, '#conv-list *');
    const mark = await h.colours(page, '#conv-list .mark-board');
    assert.ok(h.contrast(mark.fg, mark.bg) >= 4.5, JSON.stringify(mark));

    const tints = await page.evaluate(function () {
      return Array.prototype.map.call(document.querySelectorAll('#conv-list .mark'), function (n) { return n.className + ' ' + getComputedStyle(n).backgroundColor; });
    });
    assert.strictEqual(new Set(tints).size, new Set(tints.map(function (t) { return t.replace(/^\S+ \S+ /, ''); })).size, tints.join(' | '));
    await shot(page, 'list-' + scheme);
  });

  await step(scheme + ': opened: who wrote each message, a line instead of the input, nothing asked of a session', async function () {
    const before = await h.mockState();
    await h.openConv(page, BOARD);
    await page.locator('#messages .msg').nth(3).waitFor();
    assert.deepStrictEqual(await page.locator('#messages .board-machine').allInnerTexts(), ['工作站', '笔记本', '工作站', '笔记本']);
    assert.deepStrictEqual((await page.locator('#messages .board-session').allInnerTexts()).slice(0, 2), ['重构上传模块', '花园网站：加一个相册页']);

    assert.deepStrictEqual(await page.locator('#messages .board-author').evaluateAll(function (all) {
      return all.map(function (author) {
        return Array.prototype.map.call(author.querySelectorAll('.mark, .board-to, .board-all'), function (n) { return n.textContent; });
      });
    }), [['Cl', '花园网站：加一个相册页'], ['Cx', '重构上传模块', '导出脚本：给每张照片补上拍摄日期和地点', '文档'], [], ['Ag', '所有会话']]);
    assert.ok(!/【|「/.test(await page.locator('#messages .body').allInnerTexts().then(function (all) { return all.join('\n'); })), 'the author is not in the text again');
    assert.strictEqual(await page.locator('#messages .msg').nth(1).locator('li').count(), 2, 'Markdown as ever');
    assert.ok(await page.locator('#composer-wrap').isHidden());
    assert.ok(await page.locator('#conv-dir').isHidden() && await page.locator('#conv-busy').isHidden() && await page.locator('#asks-button').isHidden());
    assert.strictEqual(await page.locator('#board-line').innerText(), '留言板只读。要让某个会话来写、来看，先把它放进来：在那个会话里发「/board ' + BOARD + '」');
    const after = await h.mockState();
    assert.deepStrictEqual([after.info, after.commands, after.history.length], [before.info, before.commands, before.history.length]);
    await h.settled(page);
    await h.fitsWidth(page, '#board-line, #messages .msg, .board-author');
    for (const where of ['.board-machine', '.board-session', '.board-author .mark', '.board-arrow', '.board-to', '.board-all', '#board-line']) {
      const found = await h.colours(page, where);
      assert.ok(h.contrast(found.fg, found.bg) >= 4.5, where + JSON.stringify(found));
    }
    await shot(page, 'board-' + scheme);
  });

  await step(scheme + ': a text shaped like a progress card is text; one without an author is whole; hostile text stays text', async function () {
    await mock('/__mock/say', { conversation: id, kind: 'board', content: '【工作站】 没有写是谁' });
    await mock('/__mock/say', { conversation: id, kind: 'board', content: '【工作站】 **「<img src=x onerror=alert(1)>」**\n\n**🛠️ Claude Code · 进度**' });
    await page.locator('#messages .msg').nth(5).waitFor();
    assert.strictEqual(await page.locator('#messages .msg').nth(4).locator('.body').innerText(), '【工作站】 没有写是谁');
    assert.strictEqual(await page.locator('#messages .msg').nth(4).locator('.board-author').count(), 0);
    assert.strictEqual(await page.locator('#messages .board-session').last().innerText(), '<img src=x onerror=alert(1)>');
    assert.strictEqual(await page.locator('#messages .msg-card, #messages img').count(), 0);
  });

  await step(scheme + ': a session is put into it from its own "+" sheet, and taken out again; the board says so', async function () {
    await page.locator('#back-button').tap();
    await h.openConv(page, '重构上传模块，拆成解析和落盘两层');
    const press = async function (wanted) {
      await page.locator('#more-button').tap();
      await page.locator('#tools-groups .tool[data-name="board"]').tap();
      const pick = page.locator('#prompt-picks .pick', { hasText: BOARD });
      await pick.waitFor();
      assert.strictEqual(await pick.locator('.pick-folder').innerText(), wanted);
      await h.settled(page);
      await h.fitsWidth(page, '#prompt-form *');
      if (wanted === '点一下放进来') await shot(page, 'put-in-' + scheme);
      await pick.tap();
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
    };
    await press('点一下放进来');
    await page.locator('#messages .msg-bot', { hasText: '已把本会话放进「' + BOARD + '」。' }).waitFor();
    await press('本会话在里面，点一下移出');
    await page.locator('#messages .msg-bot', { hasText: '已把本会话移出「' + BOARD + '」。' }).waitFor();
    assert.deepStrictEqual((await h.mockState()).actions.slice(-2), ['/bot board ' + BOARD, '/bot board leave ' + BOARD]);
    await page.locator('#back-button').tap();
    await h.openConv(page, BOARD);
    const lines = page.locator('#messages .msg', { hasText: '机主把这个会话' });
    await lines.nth(1).waitFor();
    assert.deepStrictEqual(await lines.locator('.body').allInnerTexts(), ['（机主把这个会话放进了留言板。）', '（机主把这个会话移出了留言板。）']);
  });

  await step(scheme + ': its menus: renamed from the row, found by the new name; archived, and taken out', async function () {
    await page.locator('#messages .msg-more').first().tap();
    await page.locator('#msg-menu').waitFor();
    assert.ok(await page.locator('#msg-menu-quote').isHidden(), 'there is no input to quote into');
    await page.locator('#msg-menu-close').tap();
    await page.locator('#conv-more').tap();
    await page.locator('#conv-menu').waitFor();
    assert.deepStrictEqual(await menuRows(page), ['置顶', '在这个会话里找', '改名', '归档']);
    await page.locator('#conv-menu-close').tap();
    await page.locator('#back-button').tap();
    await h.press(page, h.row(page, BOARD), 700);
    await page.locator('#conv-menu').waitFor();
    assert.deepStrictEqual(await menuRows(page), ['置顶', '改名', '归档']);
    await page.locator('#conv-menu-rename').tap();
    assert.strictEqual(await page.locator('#prompt-title').innerText(), '给留言板改名');
    await page.locator('#prompt-input').fill('接口');
    await page.locator('#prompt-ok').tap();
    await page.waitForFunction(function () {
      return Array.prototype.some.call(document.querySelectorAll('#conv-list .conv-name'), function (n) { return n.textContent === '接口'; });
    });
    await h.press(page, page.locator('#conv-list .conv-row', { has: page.locator('.mark-board') }), 700);
    await page.locator('#conv-menu-archive').tap();
    assert.ok(/^归档这个留言板？/.test(await page.locator('#ask-text').innerText()));
    await page.locator('#ask-yes').tap();
    await page.waitForFunction(function () { return !document.querySelector('#conv-list .mark-board'); });
    await page.locator('#menu-button').tap();
    await page.locator('#menu-archive').tap();
    const item = page.locator('#archive-list .archive-item', { hasText: '接口' });
    await item.waitFor();
    assert.ok(/^留言板 · /.test(await item.locator('.archive-where').innerText()));
    await item.locator('.archive-out').tap();
    await page.waitForFunction(function () { return !!document.querySelector('#conv-list .mark-board'); });
    await h.noProblems(page);
  });
  await context.close();
}

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  const server = await h.startMock();
  base = 'http://127.0.0.1:' + server.port;
  h.setBase(base);
  const env = Object.assign({}, process.env);
  if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
  let browser = null;
  try {
    browser = await h.chromium.launch({ channel: 'chromium', env: env });
    console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);
    await phone(browser, 'light');
    await phone(browser, 'dark');

    await step('desktop: a board beside the list; in English the texts are English', async function () {
      const context = await h.desktop(browser, { locale: 'en-US' });
      const page = await start(context, { language: 'en' });
      await page.locator('#new-button').click();
      await page.locator('#new-board', { hasText: 'New board' }).click();
      await page.locator('#prompt-input').fill('Upload API');
      await page.keyboard.press('Enter');
      await emptyShown(page, 'Upload API', 'Nothing pinned up yet.');
      const id = Number(await page.locator('#conv-list .conv-row.is-open').getAttribute('data-id'));
      await mock('/__mock/say', { conversation: id, kind: 'board', content: '[box] **「Split the uploads」** · Claude Code → 「Garden site」「Docs」\n\nThe signature stays.' });
      await mock('/__mock/say', { conversation: id, kind: 'board', content: '[laptop] **「Garden site」** · Codex → all\n\nBoth places use it now.' });
      await page.locator('#messages .board-author', { hasText: 'Garden site' }).nth(1).waitFor();
      assert.deepStrictEqual(await page.locator('#messages .board-author').evaluateAll(function (all) {
        return all.map(function (author) { return Array.prototype.map.call(author.children, function (n) { return n.textContent; }).join('|'); });
      }), ['box|Cl|Split the uploads|→|Garden site|Docs', 'laptop|Cx|Garden site|→|everyone']);
      await shot(page, 'desktop-en');
      assert.strictEqual(await page.locator('#conv-list .conv-row.is-open .conv-where').innerText(), 'laptop: Both places use it now.');
      assert.strictEqual(await page.locator('#conv-list .conv-row.is-open .mark').innerText(), 'B');
      assert.ok(/^You can read this board\. /.test(await page.locator('#board-line').innerText()));
      await h.noProblems(page);
      await context.close();
    });

    await step('a member sees no board and no way to make one; what a board cannot do is refused', async function () {
      const context = await h.phone(browser);
      const page = await start(context);
      const made = (await ask(page, 'POST', '/c/board/new', { title: BOARD }))[1];
      assert.deepStrictEqual([made.board, made.backend, made.machine], [true, null, 0]);
      h.expectStatus(/40[349]/);
      for (const route of ['send', 'stop', 'retry', 'fork', 'action']) {
        const body = { conversation: made.id, content: 'x', client_id: 'c1', action: 'stop' };
        assert.deepStrictEqual(await ask(page, 'POST', '/c/' + route, body), [409, 'BOARD'], route);
      }
      for (const route of ['info', 'commands', 'history']) {
        assert.deepStrictEqual(await ask(page, 'GET', '/c/' + route + '?conversation=' + made.id), [409, 'BOARD'], route);
      }
      await mock('/__mock/set', { member: true });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      assert.strictEqual(await page.locator('#conv-list .mark-board').count(), 0);
      await page.locator('#new-button').tap();
      await page.locator('#new-form').waitFor();
      assert.ok(await page.locator('#new-board').isHidden());
      assert.deepStrictEqual(await ask(page, 'POST', '/c/board/new', { title: 'x' }), [403, 'FORBIDDEN']);
      await h.noProblems(page);
      await context.close();
    });
  } finally {
    if (browser) await browser.close();
    server.child.kill('SIGTERM');
  }
  const failed = h.results.filter(function (r) { return !r.ok; });
  console.log('\n' + (h.results.length - failed.length) + ' passed, ' + failed.length + ' failed; pictures in ' + SHOTS);
  process.exitCode = failed.length ? 1 : 0;
}

main().catch(function (err) {
  console.error(err);
  process.exitCode = 1;
});
