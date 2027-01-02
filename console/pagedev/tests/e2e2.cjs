






'use strict';

const assert = require('assert');
const h = require('./e2e.cjs');

const mock = h.mock;
const step = h.step;

function sleep(ms) {
  return new Promise(function (resolve) { setTimeout(resolve, ms); });
}


function mine(page, text) {
  return page.locator('#messages .msg-me', { hasText: text }).last();
}


function api(page, method, route, body) {
  return page.evaluate(async function (args) {
    const init = { method: args.method, headers: {}, credentials: 'same-origin', cache: 'no-store' };
    if (args.method !== 'GET') init.headers['X-ZCB'] = '1';
    if (args.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(args.body);
    }
    const res = await fetch(args.route, init);
    let data = null;
    try {
      data = await res.json();
    } catch (e) {
      data = null;
    }
    return { status: res.status, data: data };
  }, { method: method, route: route, body: body });
}


async function makeUnbound(page, title) {
  const made = await api(page, 'POST', '/c/new', { backend: 'claude', cwd: '/srv/projects/not-there-yet', title: title });
  assert.strictEqual(made.status, 200, JSON.stringify(made));
  await h.row(page, title).waitFor();
  return made.data.conversation.id;
}

function texts(page, selector) {
  return page.locator(selector).allInnerTexts();
}



async function formClosed(page) {
  await page.locator('#new-layer').waitFor({ state: 'hidden', timeout: 10000 }).catch(async function () {
    const form = await page.evaluate(function () {
      const submit = document.getElementById('new-submit');
      return { error: document.getElementById('new-error').textContent, cwd: document.getElementById('new-cwd').value,
        button: submit.textContent, disabled: submit.disabled, focus: document.activeElement && document.activeElement.id };
    });
    throw new Error('the form is still open: ' + JSON.stringify(form));
  });
}



async function toList(page) {
  await mock('/__mock/set', { bot_away: false });
  await page.evaluate(function () { sessionStorage.clear(); });
  await page.reload();
  await page.locator('#conv-list .conv-row').first().waitFor();
}


function tool(page, label) {
  return page.locator('#tools-groups .tool').filter({ hasText: new RegExp('^' + label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '$') });
}

async function openTools(page) {
  await page.locator('#more-button').click();
  await page.locator('#tools-groups .tools-group .tool').first().waitFor();
}


function toolGroups(page) {
  return page.evaluate(function () {
    return Array.prototype.map.call(document.querySelectorAll('#tools-groups .tools-group'), function (group) {
      return [group.querySelector('.tools-group-name').textContent,
        Array.prototype.map.call(group.querySelectorAll('.tool'), function (b) { return b.textContent; })];
    });
  });
}

async function main() {
  require('fs').mkdirSync(h.SHOTS, { recursive: true });
  const server = await h.startMock();
  const base = 'http://127.0.0.1:' + server.port;
  h.setBase(base);
  const env = Object.assign({}, process.env);
  if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
  const browser = await h.chromium.launch({ channel: 'chromium', env: env });
  console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);

  try {



    let context = await h.phone(browser);
    let page = await h.start(context);

    await step('bot away: a thin calm bar; what is sent then is stored and says so; the Bot back, its own marks take over', async function () {
      assert.ok(await page.locator('#bot-bar').isHidden(), 'no bar while the Bot is there');
      h.expectStatus(/status of 502/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#bot-bar').waitFor();
      assert.strictEqual(await page.locator('#bot-bar').innerText(), 'Bot 不在线，消息会先存着');
      const bar = await page.evaluate(function () {
        const r = document.getElementById('bot-bar').getBoundingClientRect();
        return { height: Math.round(r.height), top: Math.round(r.top) };
      });
      assert.ok(bar.height <= 30 && bar.top === 0, 'a thin line at the top: ' + JSON.stringify(bar));
      const calm = await h.colours(page, '#bot-bar');
      assert.ok(h.contrast(calm.fg, calm.bg) >= 4.5, 'readable: ' + JSON.stringify(calm));
      await h.openConv(page, '试试新命令');
      await page.fill('#text', '趁 Bot 不在发一条');
      await page.locator('#send-button').tap();
      const sent = mine(page, '趁 Bot 不在发一条');
      await sent.locator('.away-mark').waitFor();
      assert.strictEqual(await sent.locator('.away-mark').innerText(), '已存下，等 Bot 上线');
      assert.ok(/^\d+$/.test(await sent.getAttribute('data-id')), 'stored: it has its id');
      assert.strictEqual(await sent.locator('.state-mark').count(), 0, 'the Bot has not seen it');
      assert.ok(await page.locator('#stop-button').isHidden(), 'nothing runs');
      await h.fitsWidth(page, '#bot-bar, #messages .msg');
      await h.shot(page, 'p2-bot-away-phone-light');

      await mock('/__mock/set', { bot_away: false });
      await page.locator('#bot-bar').waitFor({ state: 'hidden' });
      await sent.locator('.state-mark[data-reaction="check"]').waitFor();
      assert.strictEqual(await sent.locator('.away-mark').count(), 0);
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });

    await step('bot away: the bar is there from the start, and is learnt again after a reconnect (the event has no backlog)', async function () {
      h.expectStatus(/status of 50[23]/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#bot-bar').waitFor();
      await page.reload();
      await page.locator('#shell').waitFor();
      await page.locator('#bot-bar').waitFor();

      await mock('/__mock/set', { refuse_stream: true });
      await page.locator('#conn-bar').waitFor({ timeout: 20000 });
      assert.ok(await page.locator('#bot-bar').isHidden(), 'one line at a time: while the stream is lost nothing is known of the Bot');
      await mock('/__mock/set', { bot_away: false });
      const before = (await h.mockState()).me;
      await mock('/__mock/set', { refuse_stream: false });
      await page.locator('#conn-bar').waitFor({ state: 'hidden', timeout: 40000 });
      await page.waitForFunction(function () { return document.getElementById('bot-bar').hidden; });
      assert.ok((await h.mockState()).me > before, 'GET /c/me was asked again after the reconnect');

      await mock('/__mock/set', { refuse_stream: true });
      await page.locator('#conn-bar').waitFor({ timeout: 20000 });
      await mock('/__mock/set', { bot_away: true });
      await mock('/__mock/set', { refuse_stream: false });
      await page.locator('#bot-bar').waitFor({ timeout: 40000 });
      await mock('/__mock/set', { bot_away: false });
      await page.locator('#bot-bar').waitFor({ state: 'hidden' });
    });

    await step('stream: a page that slept comes back to a silent stream and connects at once, without the bar', async function () {
      await page.reload();
      await page.locator('#shell').waitFor();
      await page.waitForFunction(function () { return document.querySelectorAll('#messages .msg').length > 0; });
      const opened = (await h.mockState()).stream_opens;

      await page.evaluate(function () { document.dispatchEvent(new Event('visibilitychange')); });
      await sleep(400);
      assert.strictEqual((await h.mockState()).stream_opens, opened, 'a live stream is kept');


      let again = opened;
      for (let i = 1; i <= 4 && again === opened; i++) {
        await page.clock.setFixedTime(new Date(h.NOW.getTime() + i * 120000));
        await page.evaluate(function () { document.dispatchEvent(new Event('visibilitychange')); });
        await sleep(500);
        again = (await h.mockState()).stream_opens;
      }
      assert.strictEqual(again, opened + 1, 'one new stream');
      assert.ok(await page.locator('#conn-bar').isHidden(), 'no bar for it');
      await page.clock.setFixedTime(h.NOW);
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('bot away, desktop and dark: the bar spans the top; Stop pressed then is stored and says so', async function () {
      await h.openConv(page, '排查夜间任务超时');
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#bot-bar').waitFor();
      await page.locator('#stop-button').click();
      const line = page.locator('#messages .msg-action').last();
      await line.locator('.away-mark').waitFor();
      assert.strictEqual(await line.locator('.action-text').innerText(), '你点了：停止');
      const calm = await h.colours(page, '#bot-bar');
      assert.ok(h.contrast(calm.fg, calm.bg) >= 4.5, 'readable in dark: ' + JSON.stringify(calm));
      await h.shot(page, 'p2-bot-away-desktop-dark');
      await mock('/__mock/set', { bot_away: false });
      await page.locator('#bot-bar').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#messages .away-mark').count(), 0, 'the Bot is back: nothing is marked as waiting');
      await h.noProblems(page);
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);

    await step('no session: a conversation the Bot could not make a session for says so over the input, after the Bot\'s reply; one that has its session says nothing', async function () {
      await h.openConv(page, '试试新命令');
      assert.ok((await h.mockState()).info >= 1, 'GET /c/info is asked when a conversation opens');
      assert.ok(await page.locator('#unbound').isHidden());
      await page.locator('#back-button').tap();
      await makeUnbound(page, '建不成的会话');
      await h.openConv(page, '建不成的会话');
      await page.locator('#unbound').waitFor();
      assert.deepStrictEqual(await texts(page, '#messages .msg-action .action-text'), ['你点了：新建会话']);
      assert.match(await page.locator('#messages .msg-bot').last().innerText(), /无法新建会话：目录不存在/);
      assert.strictEqual(await page.locator('#unbound .conv-notice-text').innerText(), '这个会话没有建成：Bot 没有给它接上 CLI 的会话，原因在上面。');
      assert.deepStrictEqual(await texts(page, '#unbound .button'), ['删除', '重试']);

      const boxes = await page.evaluate(function () {
        const box = function (id) { const r = document.getElementById(id).getBoundingClientRect(); return [Math.round(r.top), Math.round(r.bottom)]; };
        const last = document.querySelector('#messages .msg:last-child').getBoundingClientRect();
        return { thread: box('thread'), bar: box('unbound'), input: box('composer'), last: Math.round(last.bottom),
          buttons: Array.prototype.map.call(document.querySelectorAll('#unbound .button'), function (b) { return Math.round(b.getBoundingClientRect().height); }) };
      });
      assert.ok(boxes.thread[1] <= boxes.bar[0] && boxes.bar[1] <= boxes.input[0] && boxes.last <= boxes.thread[1], JSON.stringify(boxes));
      assert.ok(boxes.buttons.every(function (height) { return height >= 38; }), 'tap targets ' + boxes.buttons);
      await h.settled(page);
      await h.fitsWidth(page, '#unbound, #unbound *');
      await h.shot(page, 'p2-unbound-phone-light');
      await h.noProblems(page);
    });

    await step('no session: 重试 posts the creation line again; a refusal shows the server\'s own text; once the Bot has made the session the bar goes', async function () {
      const id = Number(await page.evaluate(function () { return sessionStorage.getItem('zcb.console.open'); }));

      await page.locator('#unbound-retry').tap();
      await page.waitForFunction(function () { return document.querySelectorAll('#messages .msg-action').length === 2; });
      await page.waitForFunction(function () {
        return document.querySelectorAll('#messages .msg-bot').length === 2 && !document.getElementById('unbound-retry').disabled;
      });
      assert.deepStrictEqual((await h.mockState()).retries, [id]);
      assert.ok(await page.locator('#unbound').isVisible());
      assert.strictEqual(await page.locator('#unbound-retry').innerText(), '重试');
      assert.ok(await page.locator('#unbound-error').isHidden());

      h.expectStatus(/status of (502|409)/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#bot-bar').waitFor();
      await page.locator('#unbound-retry').tap();
      await page.locator('#unbound-error').waitFor();
      assert.strictEqual(await page.locator('#unbound-error').innerText(), 'Bot 没有连上，请稍后再试');
      await mock('/__mock/set', { bot_away: false });
      await page.locator('#bot-bar').waitFor({ state: 'hidden' });

      await mock('/__mock/conversation', { id: id, line: null });
      await page.locator('#unbound-retry').tap();
      await page.waitForFunction(function () { return /早先建的/.test(document.getElementById('unbound-error').textContent); });
      assert.strictEqual(await page.locator('#unbound-error').innerText(), '这个会话是早先建的，没有留下建会话用的那条命令，不能重试；可以把它归档，再新建一个');
      await h.fitsWidth(page, '#unbound, #unbound *');
      assert.ok(await page.locator('#unbound-retry').isHidden(), 'B8: it cannot be retried, so only "delete" is offered');
      assert.ok(await page.locator('#unbound-delete').isVisible());
      await h.shot(page, 'p2-unbound-refused-phone-light');
      assert.deepStrictEqual((await h.mockState()).retries, [id], 'a refused retry posts nothing');

      await mock('/__mock/conversation', { id: id, line: '/bot new claude /srv/projects/not-there-yet' });
      await mock('/__mock/absent', { dirs: [] });

      await page.reload();
      await h.convShown(page, '建不成的会话');
      await page.locator('#unbound-retry').waitFor();
      await page.locator('#unbound-retry').tap();
      await page.locator('#unbound').waitFor({ state: 'hidden' });
      assert.match(await page.locator('#messages .msg-bot').last().innerText(), /已新建 claude 会话/);
      assert.strictEqual(await page.locator('#messages .msg-action').count(), 3);
      await h.waitAtBottom(page);
      await h.noProblems(page);
    });

    await step('no session: 删除 asks once, from the bottom of the screen; then the conversation is archived, closed, and gone from the list', async function () {
      await mock('/__mock/absent', { dirs: ['/srv/projects/not-there-yet'] });
      await page.locator('#back-button').tap();
      const id = await makeUnbound(page, '要删掉的会话');
      await h.openConv(page, '要删掉的会话');
      await page.locator('#unbound-delete').tap();
      await page.locator('#ask-layer').waitFor();
      assert.strictEqual(await page.locator('#ask-text').innerText(), '删除这个会话？它会被归档，不再出现在列表里。');
      assert.deepStrictEqual(await texts(page, '#ask-layer .button'), ['取消', '删除']);

      await h.settled(page);
      const reach = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#ask-layer .button'), function (b) {
          const r = b.getBoundingClientRect();
          return { w: Math.round(r.width), h: Math.round(r.height), fromBottom: Math.round(window.innerHeight - r.bottom) };
        });
      });
      assert.ok(reach.every(function (b) { return b.w >= 120 && b.h >= 44 && b.fromBottom <= 40; }), JSON.stringify(reach));
      await h.shot(page, 'p2-ask-delete-phone-light');

      await page.locator('#ask-no').tap();
      await page.locator('#ask-layer').waitFor({ state: 'hidden' });
      await page.locator('#unbound-delete').tap();
      await page.locator('#ask-layer').waitFor();
      await page.goBack();
      await page.locator('#ask-layer').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#conv-title').innerText(), '要删掉的会话', 'the conversation is still open');

      await page.locator('#unbound-delete').tap();
      await page.locator('#ask-yes').tap();
      await page.locator('#list-pane').waitFor();
      await h.row(page, '要删掉的会话').waitFor({ state: 'detached' });
      assert.ok(await page.locator('#toast').isHidden(), 'it was the person\'s own doing: no line about it');
      const archived = await api(page, 'GET', '/c/conversations?archived=1');
      assert.deepStrictEqual(archived.data.conversations.map(function (c) { return c.id; }), [id]);

      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      assert.ok(await page.locator('#list-pane').isVisible());
      await h.noProblems(page);
    });

    await step('archived elsewhere: the open conversation closes with a line saying so', async function () {
      await h.openConv(page, '把配置迁到 TOML');
      await mock('/__mock/conversation', { id: 6, archived: true });
      await page.locator('#list-pane').waitFor();
      await page.waitForFunction(function () { return !document.getElementById('toast').hidden; });
      assert.strictEqual(await page.locator('#toast').innerText(), '这个会话已经归档了。');
      await h.row(page, '把配置迁到 TOML').waitFor({ state: 'detached' });
    });
    await context.close();

    context = await h.desktop(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('no session, desktop and dark: the bar over the input, the question as a box in the middle', async function () {
      await makeUnbound(page, '建不成的会话');
      await h.openConv(page, '建不成的会话');
      await page.locator('#unbound').waitFor();
      const colours = await h.colours(page, '#unbound .conv-notice-text');
      assert.ok(h.contrast(colours.fg, colours.bg) >= 4.5, JSON.stringify(colours));
      await page.locator('#unbound-delete').click();
      await page.locator('#ask-layer').waitFor();
      await h.settled(page);
      const box = await page.evaluate(function () {
        const r = document.querySelector('#ask-layer .sheet').getBoundingClientRect();
        return { width: Math.round(r.width), middle: Math.round((r.left + r.right) / 2), top: Math.round(r.top), bottom: Math.round(window.innerHeight - r.bottom) };
      });
      assert.ok(box.width <= 460 && Math.abs(box.middle - 640) <= 2 && Math.abs(box.top - box.bottom) <= 2, JSON.stringify(box));
      const danger = await h.colours(page, '#ask-yes');
      assert.ok(h.contrast(danger.fg, danger.bg) >= 4.5, 'the red button is readable in dark: ' + JSON.stringify(danger));
      await h.shot(page, 'p2-ask-delete-desktop-dark');

      await page.keyboard.press('Escape');
      await page.locator('#ask-layer').waitFor({ state: 'hidden' });
      assert.ok(await page.locator('#unbound').isVisible());
      await h.noProblems(page);
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);

    await step('menu of a conversation: its rows from the bottom of the screen, under the conversation\'s title; a step back closes it', async function () {
      await h.openConv(page, '重构上传模块');
      const more = page.locator('#conv-more');
      assert.strictEqual(await more.getAttribute('aria-label'), '会话菜单');
      const size = await more.boundingBox();
      assert.ok(Math.round(size.width) >= 40 && Math.round(size.height) >= 40, JSON.stringify(size));
      await more.tap();
      await page.locator('#conv-menu').waitFor();
      assert.strictEqual(await more.getAttribute('aria-expanded'), 'true');
      assert.strictEqual(await page.locator('#conv-menu-title').innerText(), '重构上传模块');
      assert.deepStrictEqual(await texts(page, '#conv-menu .sheet-row'), ['会话信息', '置顶', '在这个会话里找', '分叉', '改名', '归档']);
      await h.settled(page);
      const rows = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#conv-menu .sheet-row, #conv-menu-close'), function (b) {
          const r = b.getBoundingClientRect();
          return { h: Math.round(r.height), w: Math.round(r.width), bottom: Math.round(r.bottom) };
        });
      });
      assert.ok(rows.every(function (r) { return r.h >= 44 && r.w >= 300; }), JSON.stringify(rows));
      assert.ok(rows[rows.length - 1].bottom >= 780 - 24, 'the sheet stands on the bottom edge: ' + JSON.stringify(rows));
      await h.settled(page);
      await h.fitsWidth(page, '#conv-menu *');
      await h.shot(page, 'p2-conv-menu-phone-light');
      await page.goBack();
      await page.locator('#conv-menu').waitFor({ state: 'hidden' });
      assert.strictEqual(await more.getAttribute('aria-expanded'), 'false');
      assert.strictEqual(await page.locator('#conv-title').innerText(), '重构上传模块', 'the conversation is still open');

      await more.tap();
      await page.locator('#conv-menu-close').tap();
      await page.locator('#conv-menu').waitFor({ state: 'hidden' });
      await more.tap();
      await page.locator('#conv-menu').tap({ position: { x: 180, y: 60 } });
      await page.locator('#conv-menu').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });

    await step('info: what the Bot knows of the session, each in a row; a long directory and id wrap inside the sheet', async function () {
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-info').tap();
      await page.locator('#info-layer').waitFor();
      assert.ok(await page.locator('#conv-menu').isHidden(), 'one sheet at a time');
      await page.locator('#info-list [data-key="session_id"]').waitFor();
      const rows = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#info-list > div'), function (row) {
          return row.querySelector('dt').textContent + '=' + row.querySelector('dd').textContent;
        });
      });
      assert.deepStrictEqual(rows, ['CLI=Claude Code', '目录=/srv/projects/harbor-api', '模型=opus-5', '思考强度=high', '权限=auto',
        '上下文=41k / 167k（25%）', '保温=关', '账号=a', '状态=空闲', 'CLI 会话 ID=00000000-0000-4000-8000-000000000001']);
      assert.ok(await page.locator('#info-note').isHidden());
      await h.settled(page);
      await h.fitsWidth(page, '#info-layer *');
      await h.shot(page, 'p2-info-phone-light');
      await page.locator('#info-close').tap();
      await page.locator('#info-layer').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });

    await step('info: a conversation without a session says so; the Bot away: the server\'s text, and what the page knows by itself', async function () {
      await page.locator('#back-button').tap();
      await makeUnbound(page, '建不成的会话');
      await h.openConv(page, '建不成的会话');
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-info').tap();
      await page.waitForFunction(function () { return document.getElementById('info-note').textContent === '这个会话没有接上 CLI 的会话。'; });
      assert.deepStrictEqual(await texts(page, '#info-list dd'), ['Claude Code', '/srv/projects/not-there-yet']);
      await page.locator('#info-close').tap();
      h.expectStatus(/status of 502/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-info').tap();
      await page.waitForFunction(function () { return /没读到/.test(document.getElementById('info-note').textContent); });
      assert.strictEqual(await page.locator('#info-note').innerText(), '没读到 Bot 那边的信息：Bot 没有连上，请稍后再试');
      assert.deepStrictEqual(await texts(page, '#info-list dd'), ['Claude Code', '/srv/projects/not-there-yet']);
      await page.goBack();
      await page.locator('#info-layer').waitFor({ state: 'hidden' });
      await mock('/__mock/set', { bot_away: false });
      await page.locator('#bot-bar').waitFor({ state: 'hidden' });
    });

    await step('rename: the title in a field over the keyboard; a refusal in the server\'s words stays in the sheet; then the header, the list and the Bot have the new name', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, '试试新命令');
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-rename').tap();
      await page.locator('#prompt-layer').waitFor();
      assert.strictEqual(await page.locator('#prompt-title').innerText(), '给会话改名');
      assert.strictEqual(await page.inputValue('#prompt-input'), '试试新命令');
      assert.strictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'prompt-input', 'ready to type');
      assert.strictEqual(await page.locator('#prompt-input').getAttribute('maxlength'), '60');
      assert.deepStrictEqual(await texts(page, '#prompt-layer .button'), ['取消', '改名']);

      await page.setViewportSize({ width: 360, height: 440 });
      await page.waitForFunction(function () { return document.getElementById('app').getBoundingClientRect().height <= 441; });
      await h.settled(page);
      const fits = await page.evaluate(function () {
        const r = document.querySelector('#prompt-layer .sheet').getBoundingClientRect();
        return { top: Math.round(r.top), bottom: Math.round(r.bottom), height: window.innerHeight };
      });
      assert.ok(fits.top >= 0 && fits.bottom <= fits.height, 'the whole sheet is above the keyboard: ' + JSON.stringify(fits));
      await h.shot(page, 'p2-rename-keyboard-phone-light');
      await page.setViewportSize({ width: 360, height: 780 });

      h.expectStatus(/status of 400/);
      await page.fill('#prompt-input', '周报数据核对');
      await page.locator('#prompt-ok').tap();
      await page.locator('#prompt-error').waitFor();
      assert.strictEqual(await page.locator('#prompt-error').innerText(), '已经有同名的会话');
      assert.strictEqual(await page.inputValue('#prompt-input'), '周报数据核对');
      assert.strictEqual(await page.locator('#conv-title').innerText(), '试试新命令');

      await page.fill('#prompt-input', '   ');
      await page.locator('#prompt-ok').tap();
      assert.ok(await page.locator('#prompt-layer').isVisible());

      await page.fill('#prompt-input', '  新的 标题  ');
      await page.locator('#prompt-input').press('Enter');
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#conv-title').innerText(), '新的 标题');
      await page.locator('#messages .msg-action', { hasText: '你点了：改名' }).waitFor();
      await page.locator('#messages .msg-bot', { hasText: '会话已改名为「新的 标题」。' }).waitFor();
      await page.locator('#back-button').tap();
      await h.row(page, '新的 标题').waitFor();
      assert.strictEqual(await h.row(page, '试试新命令').count(), 0);
      await h.noProblems(page);
    });

    await step('archive: asked once; 取消 keeps it; then it is closed and gone from the list', async function () {
      await h.openConv(page, '新的 标题');
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-archive').tap();
      await page.locator('#ask-layer').waitFor();
      assert.strictEqual(await page.locator('#ask-text').innerText(), '归档这个会话？它不再出现在列表里，CLI 那边的会话记录还留着。');
      assert.deepStrictEqual(await texts(page, '#ask-layer .button'), ['取消', '归档']);
      await page.locator('#ask-no').tap();
      await page.locator('#ask-layer').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#conv-title').innerText(), '新的 标题');
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-archive').tap();
      await page.locator('#ask-yes').tap();
      await page.locator('#list-pane').waitFor();
      await h.row(page, '新的 标题').waitFor({ state: 'detached' });
      const archived = await api(page, 'GET', '/c/conversations?archived=1');
      assert.deepStrictEqual(archived.data.conversations.map(function (c) { return c.title; }), ['新的 标题']);
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('menu and info, dark', async function () {
      await h.openConv(page, '排查夜间任务超时');
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu').waitFor();
      await h.shot(page, 'p2-conv-menu-phone-dark');
      await page.locator('#conv-menu-info').tap();
      await page.locator('#info-list [data-key="state"]').waitFor();

      assert.deepStrictEqual(await texts(page, '#info-list dd'), ['Codex', '/srv/projects/night-jobs', 'gpt-6-codex', '8.8k', '关', 'codex', '运行中',
        '00000000-0000-4000-8000-000000000002']);
      const label = await h.colours(page, '#info-list dt');
      assert.ok(h.contrast(label.fg, label.bg) >= 4.5, JSON.stringify(label));
      await h.shot(page, 'p2-info-phone-dark');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('menu of a conversation, desktop: a box in the middle; rename by keyboard; Escape gives up', async function () {
      await h.openConv(page, '周报数据核对');
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu').waitFor();
      await h.shot(page, 'p2-conv-menu-desktop-light');
      await page.locator('#conv-menu-rename').click();
      await page.locator('#prompt-layer').waitFor();
      await page.keyboard.type('（改）');
      assert.strictEqual(await page.inputValue('#prompt-input'), '（改）');
      await page.keyboard.press('Escape');
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#conv-title').innerText(), '周报数据核对', 'nothing was renamed');
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-info').click();
      await page.locator('#info-list [data-key="keepalive"]').waitFor();
      assert.strictEqual(await page.locator('#info-list [data-key="keepalive"] dd').innerText(), '这个 CLI 不支持');
      await h.shot(page, 'p2-info-desktop-light');
      await page.keyboard.press('Escape');
      await page.locator('#info-layer').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);

    await step('buttons: "+" beside the input opens the Bot\'s commands in their groups, the owner\'s own below; the palette says whose commands it lists', async function () {
      await h.openConv(page, '重构上传模块');
      const more = await page.locator('#more-button').boundingBox();
      assert.ok(Math.round(more.width) >= 40 && Math.round(more.height) >= 40, JSON.stringify(more));
      assert.strictEqual(await page.locator('#more-button').getAttribute('aria-label'), '更多');
      await openTools(page);
      assert.strictEqual(await page.locator('#tools-title').innerText(), 'Bot 的命令');
      await page.waitForFunction(function () { return document.querySelectorAll('#tools-groups .tools-group .tool').length === 32; });
      assert.deepStrictEqual(await toolGroups(page), [
        ['这个会话', ['停止', '状态', '模型…', '思考强度…', '权限…', '保温…', '排队…', '旁问…', '代码审查…', 'Bot 的语言…', '解除绑定', '转交的消息…']],
        ['上下文和回合', ['上下文', '压缩…', '自动压缩…', '回顾…', '回退…']],
        ['文件', ['改了什么…', '恢复文件…', '发过的文件…', '让 Bot 发文件给我…', '放弃待送附件']],
        ['Bot 和这台机器', ['用量', '账号…', '本机会话…', '搜索…', '重启 Bot…', '升级…', '帮助']],
        ['我的按钮', ['跑测试', '提交并推送', '看用量']],
      ]);

      const locked = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#tools-groups .tool .tool-lock'), function (icon) {
          return icon.closest('.tool').getAttribute('aria-label');
        });
      });
      assert.deepStrictEqual(locked, ['权限…（要验证码）', '账号…（要验证码）', '重启 Bot…（要验证码）', '升级…（要验证码）']);

      await h.settled(page);
      const layout = await page.evaluate(function () {
        const sheet = document.querySelector('#tools-layer .sheet');
        const r = sheet.getBoundingClientRect();
        const sizes = Array.prototype.map.call(sheet.querySelectorAll('.tool'), function (b) {
          const box = b.getBoundingClientRect();
          return [Math.round(box.width), Math.round(box.height)];
        });
        return { top: Math.round(r.top), bottom: Math.round(r.bottom), scrolls: sheet.scrollHeight > sheet.clientHeight,
          minW: Math.min.apply(null, sizes.map(function (x) { return x[0]; })), minH: Math.min.apply(null, sizes.map(function (x) { return x[1]; })) };
      });
      assert.ok(layout.top >= 0 && layout.bottom <= 780, JSON.stringify(layout));
      assert.ok(layout.minW >= 96 && layout.minH >= 44, JSON.stringify(layout));
      await h.settled(page);
      await h.fitsWidth(page, '#tools-layer *');
      await h.shot(page, 'p2-tools-phone-light');
      await page.locator('#tools-layer .sheet').evaluate(function (sheet) { sheet.scrollTop = sheet.scrollHeight; });
      await h.shot(page, 'p2-tools-end-phone-light');
      await page.goBack();
      await page.locator('#tools-layer').waitFor({ state: 'hidden' });

      await page.fill('#text', '/');
      await page.locator('#palette .palette-item').first().waitFor();
      assert.strictEqual(await page.locator('#palette .palette-caption-name').innerText(), 'CLI 的命令');
      assert.strictEqual(await page.locator('#palette .palette-caption-hint').innerText(), 'Bot 的命令在左边的 ＋ 里');
      await h.shot(page, 'p2-palette-caption-phone-light');
      await page.fill('#text', '');
      await h.noProblems(page);
    });

    await step('buttons: one without an argument goes at once; one with an argument asks for a line under the server\'s hint; a wrong shape is refused in the server\'s words', async function () {
      await openTools(page);
      await tool(page, '状态').tap();
      await page.locator('#tools-layer').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg-action', { hasText: '你点了：状态' }).waitFor();
      await page.locator('#messages .msg-bot', { hasText: '收到命令 status' }).waitFor();
      assert.deepStrictEqual((await h.mockState()).actions, ['/bot status']);

      await openTools(page);
      await tool(page, '模型…').tap();
      await page.locator('#prompt-layer').waitFor();
      assert.ok(await page.locator('#tools-layer').isHidden(), 'one sheet at a time');
      assert.strictEqual(await page.locator('#prompt-title').innerText(), '模型');
      assert.strictEqual(await page.locator('#prompt-hint').innerText(), '模型名，或 auto；留空列出可选的模型');
      assert.deepStrictEqual(await texts(page, '#prompt-layer .button'), ['取消', '执行']);
      assert.strictEqual(await page.inputValue('#prompt-input'), '');
      h.expectStatus(/status of 400/);
      await page.fill('#prompt-input', 'two words');
      await page.setViewportSize({ width: 360, height: 440 });
      await page.locator('#prompt-ok').tap();
      await page.locator('#prompt-error').waitFor();
      assert.strictEqual(await page.locator('#prompt-error').innerText(), '操作的参数无效');
      assert.strictEqual(await page.inputValue('#prompt-input'), 'two words', 'what was typed is still there to correct');
      await h.settled(page);
      const fits = await page.evaluate(function () {
        const r = document.querySelector('#prompt-layer .sheet').getBoundingClientRect();
        return { top: Math.round(r.top), bottom: Math.round(r.bottom), height: window.innerHeight };
      });
      assert.ok(fits.top >= 0 && fits.bottom <= fits.height, JSON.stringify(fits));
      await h.shot(page, 'p2-tool-args-refused-phone-light');
      await page.setViewportSize({ width: 360, height: 780 });
      await page.fill('#prompt-input', 'opus-5');
      await page.locator('#prompt-ok').tap();
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg-action', { hasText: '你点了：模型' }).waitFor();

      await openTools(page);
      await tool(page, '保温…').tap();
      await page.locator('#prompt-ok').tap();
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      await openTools(page);
      await tool(page, '旁问…').tap();
      await page.locator('#prompt-ok').tap();
      assert.ok(await page.locator('#prompt-layer').isVisible(), 'a required argument: nothing goes without it');
      await page.fill('#prompt-input', '现在做到哪一步了');
      await page.locator('#prompt-input').press('Enter');
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      assert.deepStrictEqual((await h.mockState()).actions, ['/bot status', '/bot model opus-5', '/bot keepalive', '/bot btw 现在做到哪一步了']);
      page.problems = page.problems.filter(function (p) { return !/status of 400/.test(p); });
      await h.noProblems(page);
    });

    await step('buttons: 解除绑定 is asked once before it goes', async function () {
      await openTools(page);
      await tool(page, '解除绑定').tap();
      await page.locator('#ask-layer').waitFor();
      assert.strictEqual(await page.locator('#ask-text').innerText(), '解除绑定？这个会话就不再连着 CLI 的会话了（CLI 那边的记录还在，机主可以再接上）。');
      assert.deepStrictEqual(await texts(page, '#ask-layer .button'), ['取消', '解除绑定']);
      await page.locator('#ask-no').tap();
      await page.locator('#ask-layer').waitFor({ state: 'hidden' });
      assert.strictEqual((await h.mockState()).actions.length, 4, 'nothing was posted');
      await openTools(page);
      await tool(page, '解除绑定').tap();
      await page.locator('#ask-yes').tap();
      await page.locator('#messages .msg-action', { hasText: '你点了：解除绑定' }).waitFor();
      await page.locator('#messages .msg-bot', { hasText: '已解除当前话题与会话的绑定。' }).waitFor();

      await page.locator('#unbound').waitFor();
      await h.noProblems(page);
    });

    await step('a fresh code: the row answers 403 REVERIFY, six digits go to the login module, and the action goes once more; a wrong code in the login module\'s words', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, '把配置迁到 TOML');
      h.expectStatus(/status of (403|429)/);
      await openTools(page);
      await tool(page, '权限…').tap();
      await page.fill('#prompt-input', 'manual');
      await page.locator('#prompt-ok').tap();
      await page.locator('#code-layer').waitFor();
      assert.strictEqual(await page.locator('#code-title').innerText(), '需要验证码');
      assert.strictEqual(await page.locator('#code-note').innerText(), '这一步要先输入验证器 App 里现在的 6 位数字。');
      const input = await page.locator('#code-input').evaluate(function (n) {
        return [n.getAttribute('inputmode'), n.getAttribute('autocomplete'), document.activeElement === n, n.getAttribute('aria-label')];
      });
      assert.deepStrictEqual(input, ['numeric', 'one-time-code', true, '验证码']);
      assert.deepStrictEqual(await texts(page, '#code-layer .button'), ['取消', '确认']);
      await page.setViewportSize({ width: 360, height: 440 });
      await page.waitForFunction(function () { return document.getElementById('app').getBoundingClientRect().height <= 441; });
      await h.settled(page);
      const fits = await page.evaluate(function () {
        const r = document.querySelector('#code-layer .sheet').getBoundingClientRect();
        return { top: Math.round(r.top), bottom: Math.round(r.bottom), height: window.innerHeight };
      });
      assert.ok(fits.top >= 0 && fits.bottom <= fits.height, JSON.stringify(fits));
      await h.shot(page, 'p2-code-phone-light');
      await page.setViewportSize({ width: 360, height: 780 });

      await page.fill('#code-input', '12345');
      await page.locator('#code-ok').tap();
      assert.deepStrictEqual((await h.mockState()).codes, []);

      await page.fill('#code-input', '111111');
      await page.locator('#code-ok').tap();
      await page.locator('#code-error').waitFor();
      assert.strictEqual(await page.locator('#code-error').innerText(), '验证码不对。连续错 5 次，这台设备会被下线。');
      assert.strictEqual(await page.inputValue('#code-input'), '');
      assert.deepStrictEqual((await h.mockState()).actions.filter(function (l) { return /permission/.test(l); }), [], 'not done yet');

      await page.fill('#code-input', '123 456');
      await page.locator('#code-input').press('Enter');
      await page.locator('#code-layer').waitFor({ state: 'hidden' });
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg-action', { hasText: '你点了：权限' }).waitFor();
      let state = await h.mockState();
      assert.deepStrictEqual(state.codes, ['111111', '123456']);
      assert.deepStrictEqual(state.actions.filter(function (l) { return /permission/.test(l); }), ['/bot permission manual']);

      await openTools(page);
      await tool(page, '重启 Bot…').tap();
      await page.locator('#prompt-ok').tap();
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg-action', { hasText: '你点了：重启 Bot' }).waitFor();
      assert.ok(await page.locator('#code-layer').isHidden());

      await mock('/__mock/set', { fresh: false });
      await openTools(page);
      await tool(page, '账号…').tap();
      await page.fill('#prompt-input', 'b');
      await page.locator('#prompt-ok').tap();
      await page.locator('#code-layer').waitFor();
      await page.locator('#code-cancel').tap();
      await page.locator('#code-layer').waitFor({ state: 'hidden' });
      assert.ok(await page.locator('#prompt-layer').isVisible());
      assert.ok(await page.locator('#prompt-error').isHidden());
      assert.strictEqual(await page.inputValue('#prompt-input'), 'b');

      await mock('/__mock/set', { verify: 'locked' });
      await page.locator('#prompt-ok').tap();
      await page.locator('#code-layer').waitFor();
      await page.fill('#code-input', '123456');
      await page.locator('#code-ok').tap();
      await page.locator('#code-error').waitFor();
      assert.strictEqual(await page.locator('#code-error').innerText(), '验证码错的次数太多，请过一刻钟再试');

      await page.goBack();
      await page.locator('#code-layer').waitFor({ state: 'hidden' });
      await page.goBack();
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      state = await h.mockState();
      assert.deepStrictEqual(state.actions.filter(function (l) { return /account/.test(l); }), []);
      await mock('/__mock/set', { verify: 'ok' });
      page.problems = page.problems.filter(function (p) { return !/status of (403|429)/.test(p); });
      await h.noProblems(page);
    });

    await step('the owner\'s own buttons: one sends its text as if typed; one marked confirm shows the text first; label and text are text, never markup', async function () {
      await openTools(page);
      await tool(page, '跑测试').tap();
      await page.locator('#tools-layer').waitFor({ state: 'hidden' });
      await mine(page, '跑一遍测试，把失败的列出来。').waitFor();
      await mine(page, '跑一遍测试，把失败的列出来。').locator('.state-mark[data-reaction="check"]').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      assert.deepStrictEqual((await h.mockState()).sent, ['跑一遍测试，把失败的列出来。']);

      await openTools(page);
      await tool(page, '提交并推送').tap();
      await page.locator('#ask-layer').waitFor();
      assert.strictEqual(await page.locator('#ask-text').innerText(), '发送这段内容？');
      assert.strictEqual(await page.locator('#ask-detail').evaluate(function (n) { return n.textContent; }),
        '把现在的改动提交，然后推到远端。\n提交信息用中文，一句话说清改了什么。');
      assert.deepStrictEqual(await texts(page, '#ask-layer .button'), ['取消', '发送']);
      await h.shot(page, 'p2-custom-confirm-phone-light');
      await page.locator('#ask-no').tap();
      assert.strictEqual((await h.mockState()).sent.length, 1, 'not sent');
      await openTools(page);
      await tool(page, '提交并推送').tap();
      await page.locator('#ask-yes').tap();
      await mine(page, '提交信息用中文').locator('.state-mark[data-reaction="check"]').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });

      await mock('/__mock/buttons', { custom: [
        { label: '<img src=x onerror="window.__xss=1">', text: '<b>粗</b> <script>window.__xss=2</script>\n[链接](javascript:1)', confirm: true },
        { label: '重启（要验证码）', text: '/bot restart', confirm: false },
      ] });
      await openTools(page);
      await page.waitForFunction(function () { return document.querySelectorAll('#tools-groups .tool-custom').length === 2; });
      assert.strictEqual(await page.locator('#tools-groups .tool-custom').first().innerText(), '<img src=x onerror="window.__xss=1">');
      await page.locator('#tools-groups .tool-custom').first().tap();
      await page.locator('#ask-layer').waitFor();
      assert.strictEqual(await page.locator('#ask-detail').evaluate(function (n) { return n.textContent; }),
        '<b>粗</b> <script>window.__xss=2</script>\n[链接](javascript:1)');
      assert.strictEqual(await page.locator('#tools-groups img, #tools-groups script, #ask-layer b, #ask-layer script, #ask-layer a').count(), 0);
      assert.strictEqual(await page.evaluate(function () { return window.__xss; }), undefined);
      await h.fitsWidth(page, '#ask-layer *');
      await page.locator('#ask-no').tap();


      h.expectStatus(/status of 403/);
      await mock('/__mock/set', { fresh: false });
      await openTools(page);
      await tool(page, '重启（要验证码）').tap();
      await page.locator('#code-layer').waitFor();
      await page.fill('#code-input', '123456');
      await page.locator('#code-ok').tap();
      await page.locator('#code-layer').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg-me[data-id]', { hasText: '/bot restart' }).waitFor();
      assert.deepStrictEqual((await h.mockState()).sent.slice(2), ['/bot restart']);

      await mock('/__mock/set', { fresh: false });
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      await page.fill('#text', '/bot upgrade claude');
      await page.locator('#send-button').tap();
      await page.locator('#code-layer').waitFor();
      await page.locator('#code-cancel').tap();
      await page.waitForFunction(function () { return document.getElementById('text').value === '/bot upgrade claude'; });
      assert.strictEqual(await page.locator('#messages .msg-pending, #messages .msg-failed').count(), 0);
      assert.ok(await page.locator('#toast').isHidden());
      await page.fill('#text', '');
      page.problems = page.problems.filter(function (p) { return !/status of 403/.test(p); });
      await h.noProblems(page);
    });

    await step('a member: no rows of the owner\'s, none of the owner\'s /bot buttons; a Codex conversation has Codex\'s rows', async function () {
      await mock('/__mock/reset');
      await mock('/__mock/set', { member: true });
      await page.evaluate(function () { sessionStorage.clear(); });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await h.openConv(page, '排查夜间任务超时');
      await openTools(page);
      await page.waitForFunction(function () { return document.querySelectorAll('#tools-groups .tools-group').length === 5; });
      assert.deepStrictEqual(await toolGroups(page), [
        ['这个会话', ['停止', '模型…', '思考强度…', '保温…', '排队…', '旁问…', '代码审查…', 'Bot 的语言…', '解除绑定']],
        ['上下文和回合', ['上下文', '压缩…', '自动压缩…', '回顾…', '回退…']],
        ['文件', ['改了什么…', '发过的文件…']],
        ['Bot 和这台机器', ['帮助']],
        ['我的按钮', ['跑测试', '提交并推送', '只给 Codex']],
      ]);
      await page.goBack();
      await page.locator('#tools-layer').waitFor({ state: 'hidden' });


      h.expectStatus(/status of 403/);
      await page.fill('#text', '/find 密码');
      await page.locator('#send-button').tap();
      await page.locator('#toast', { hasText: '只有机主可以这样做' }).waitFor();
      await page.waitForFunction(function () { return document.getElementById('text').value === '/find 密码'; });
      await page.fill('#text', '/queue');
      await page.locator('#send-button').tap();
      await page.locator('#messages .msg-me[data-id]', { hasText: '/queue' }).waitFor();
      assert.deepStrictEqual((await h.mockState()).sent, ['/queue']);
      page.problems = page.problems.filter(function (p) { return !/status of 403/.test(p); });
      await h.noProblems(page);
    });

    await step('a code at the session\'s fifth wrong try: the device is signed out, and the page goes to the login', async function () {
      await mock('/__mock/reset');
      await page.evaluate(function () { sessionStorage.clear(); });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await h.openConv(page, '重构上传模块');
      h.expectStatus(/status of (401|403)/);
      await openTools(page);
      await tool(page, '重启 Bot…').tap();
      await page.locator('#prompt-ok').tap();
      await page.locator('#code-layer').waitFor();
      await mock('/__mock/set', { verify: 'gone' });
      await page.fill('#code-input', '000000');
      await page.locator('#code-ok').tap();
      await page.waitForURL(base + '/auth/');
    });
    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('buttons and the code sheet, dark', async function () {
      await h.openConv(page, '重构上传模块');
      await openTools(page);
      await page.waitForFunction(function () { return document.querySelectorAll('#tools-groups .tools-group .tool').length === 32; });
      const colours = await h.colours(page, '#tools-groups .tool');
      assert.ok(h.contrast(colours.fg, colours.bg) >= 4.5, JSON.stringify(colours));
      const custom = await h.colours(page, '#tools-groups .tool-custom');
      assert.ok(h.contrast(custom.fg, custom.bg) >= 4.5, JSON.stringify(custom));
      await h.shot(page, 'p2-tools-phone-dark');
      h.expectStatus(/status of 403/);
      await tool(page, '升级…').tap();
      await page.locator('#prompt-layer').waitFor();
      await h.shot(page, 'p2-tool-args-phone-dark');
      await page.locator('#prompt-ok').tap();
      await page.locator('#code-layer').waitFor();
      await h.shot(page, 'p2-code-phone-dark');
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('buttons, desktop: a box in the middle, four to a row; the keyboard alone does it', async function () {
      await h.openConv(page, '重构上传模块');
      await openTools(page);
      await page.waitForFunction(function () { return document.querySelectorAll('#tools-groups .tools-group .tool').length === 32; });
      const columns = await page.evaluate(function () {
        const tops = Array.prototype.map.call(document.querySelectorAll('#tools-groups .tools-group:first-of-type .tool'), function (b) { return Math.round(b.getBoundingClientRect().top); });
        return tops.filter(function (top) { return top === tops[0]; }).length;
      });
      assert.strictEqual(columns, 4);
      await h.shot(page, 'p2-tools-desktop-light');
      await tool(page, '回顾…').focus();
      await page.keyboard.press('Enter');
      await page.locator('#prompt-layer').waitFor();
      await page.keyboard.type('3');
      await page.keyboard.press('Enter');
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg-action', { hasText: '你点了：回顾' }).waitFor();
      assert.deepStrictEqual((await h.mockState()).actions, ['/bot recap 3']);
      await h.noProblems(page);
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);

    await step('notices: their own mark in the list; opened, each notice under its topic, a line instead of the input, and nothing asked of a session that is not there', async function () {
      const rows = await h.listRows(page);
      const notices = rows.filter(function (r) { return r.title === '通知'; })[0];
      assert.deepStrictEqual(notices, { title: '通知', mark: '通', dir: 'Bot 的通知', time: '11月12日', busy: false, unread: false });
      assert.strictEqual(await h.row(page, '通知').locator('.mark').getAttribute('title'), 'Bot 的通知');
      const before = await h.mockState();
      await h.openConv(page, '通知');
      assert.strictEqual(await page.locator('#conv-cli').innerText(), 'Bot 的通知');
      assert.ok(await page.locator('#conv-dir').isHidden());

      assert.deepStrictEqual(await texts(page, '#messages .msg-bot .body > p:first-child > strong:only-child'), ['CLI 版本', '登录提醒', '备份']);
      assert.strictEqual(await page.locator('#messages .msg-bot').nth(1).locator('ol > li').count(), 2);
      assert.strictEqual(await page.locator('#messages .msg-bot').nth(2).locator('code').innerText(), 'state.sqlite3');

      assert.ok(await page.locator('#composer-wrap').isHidden());
      assert.ok(await page.locator('#more-button').isHidden() && await page.locator('#send-button').isHidden());
      assert.strictEqual(await page.locator('#notices-line').innerText(), '这里是 Bot 的通知（CLI 版本变化、登录快到期之类），不是会话，不能在这里发消息。');
      assert.ok(await page.locator('#unbound').isHidden(), 'having no session is what the notices are, not a failure');
      const after = await h.mockState();
      assert.strictEqual(after.info, before.info, 'GET /c/info is not asked for the notices');
      assert.strictEqual(after.commands, before.commands, 'nor GET /c/commands');
      await h.settled(page);
      await h.fitsWidth(page, '#notices-line, #messages .msg');
      await h.shot(page, 'p2-notices-phone-light');

      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu').waitFor();
      assert.deepStrictEqual(await page.locator('#conv-menu .sheet-row:visible').allInnerTexts(), ['置顶', '在这个会话里找', '归档']);
      await page.locator('#conv-menu-close').tap();


      await mock('/__mock/say', { conversation: 11, content: '**登录提醒**\n\n账号 a 的登录已经续上了。' });
      await page.locator('#messages .msg-bot', { hasText: '已经续上了' }).waitFor();
      await page.locator('#back-button').tap();
      await h.openConv(page, '试试新命令');
      assert.ok(await page.locator('#composer-wrap').isVisible(), 'the input is back in a conversation');
      assert.ok(await page.locator('#notices-line').isHidden());
      await page.locator('#conv-more').tap();
      assert.deepStrictEqual(await page.locator('#conv-menu .sheet-row:visible').allInnerTexts(), ['会话信息', '置顶', '在这个会话里找', '分叉', '改名', '归档']);
      await page.locator('#conv-menu-close').tap();
      await mock('/__mock/say', { conversation: 11, content: '**备份**\n\n今晚的备份失败了：磁盘空间不够。' });
      await page.locator('#back-button').tap();
      await page.waitForFunction(function () {
        const first = document.querySelector('#conv-list .conv-row');
        return first.querySelector('.conv-name').textContent === '通知' && !first.querySelector('.flag-unread').hidden;
      });
      await h.shot(page, 'p2-notices-list-phone-light');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('notices, desktop and dark: the mark and the line are readable', async function () {
      await h.openConv(page, '通知');
      const mark = await h.colours(page, '#conv-list .conv-row.is-open .mark');
      assert.ok(h.contrast(mark.fg, mark.bg) >= 4.5, JSON.stringify(mark));
      const line = await h.colours(page, '#notices-line');
      assert.ok(h.contrast(line.fg, line.bg) >= 4.5, JSON.stringify(line));
      assert.notStrictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'text', 'nothing to type into');
      await h.shot(page, 'p2-notices-desktop-dark');
      await h.noProblems(page);
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);

    function options(selector) {
      return page.locator(selector + ' option').allInnerTexts();
    }

    await step('new conversation: the CLIs side by side, a directory chosen with one tap, a model and its efforts; then the server makes it', async function () {
      await page.locator('#new-button').tap();
      await page.locator('#new-layer').waitFor();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      assert.deepStrictEqual(await texts(page, '#new-tabs .tab'), ['新建', '接着已有的会话']);
      assert.notStrictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'new-cwd', 'no keyboard over the choices');
      assert.strictEqual(await page.inputValue('#new-cwd'), '');

      await h.settled(page);
      const segments = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#new-backends .segment'), function (n) {
          const r = n.getBoundingClientRect();
          return { name: n.querySelector('.segment-name').textContent, on: n.classList.contains('is-on'), top: Math.round(r.top), h: Math.round(r.height), w: Math.round(r.width) };
        });
      });
      assert.deepStrictEqual(segments.map(function (x) { return [x.name, x.on]; }), [['Claude Code', true], ['Codex', false], ['Antigravity', false]]);
      assert.ok(segments.every(function (x) { return x.top === segments[0].top && x.h >= 44 && x.w >= 96; }), JSON.stringify(segments));

      const dirs = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#new-dirs .dir-row'), function (n) {
          return [n.querySelector('.dir-name').firstChild.textContent, n.querySelector('.dir-path').textContent, n.querySelector('.dir-tag') ? n.querySelector('.dir-tag').textContent : ''];
        });
      });
      assert.deepStrictEqual(dirs, [
        ['harbor-api', '/srv/projects/harbor-api', ''], ['night-jobs', '/srv/projects/night-jobs', ''],
        ['weekly-report', '/srv/projects/weekly-report', ''],
        ['console-page', '/srv/projects/a-directory-with-quite-a-long-name/packages/console-page', ''],
        ['sandbox', '/srv/projects/sandbox', ''], ['projects', '/srv/projects', '根目录'],
      ]);
      await h.settled(page);
      await h.fitsWidth(page, '#new-layer *');
      await h.shot(page, 'p2-new-form-phone-light');
      await page.locator('#new-dirs .dir-row', { hasText: 'night-jobs' }).tap();
      assert.strictEqual(await page.inputValue('#new-cwd'), '/srv/projects/night-jobs');
      assert.notStrictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'new-cwd', 'a directory used before is complete: no keyboard comes up over the choices');
      assert.strictEqual(await page.locator('#new-dirs .dir-row[aria-pressed="true"] .dir-path').innerText(), '/srv/projects/night-jobs');

      assert.deepStrictEqual(await options('#new-model'), ['默认', 'Opus 5', 'Sonnet 5', 'Haiku 5']);
      assert.ok(await page.locator('#new-effort-field').isHidden(), 'no model chosen: no effort to choose');
      await page.selectOption('#new-model', 'opus-5');
      assert.deepStrictEqual(await options('#new-effort'), ['默认', 'low', 'medium', 'high', 'xhigh']);
      await page.selectOption('#new-effort', 'high');
      await page.selectOption('#new-model', 'haiku-5');
      assert.ok(await page.locator('#new-effort-field').isHidden(), 'a model without efforts');

      await page.locator('#new-backends .segment', { hasText: 'Codex' }).tap();
      assert.deepStrictEqual(await options('#new-model'), ['默认', 'GPT-6 Codex']);
      await page.locator('#new-backends .segment', { hasText: 'Antigravity' }).tap();
      assert.ok(await page.locator('#new-model-field').isHidden());
      await page.locator('#new-backends .segment', { hasText: 'Claude Code' }).tap();
      await page.selectOption('#new-model', 'opus-5');
      await page.selectOption('#new-effort', 'high');

      await page.locator('#new-name').tap();
      await page.setViewportSize({ width: 360, height: 440 });
      await page.waitForFunction(function () { return document.getElementById('app').getBoundingClientRect().height <= 441; });
      await page.fill('#new-name', '选目录建的');
      await h.settled(page);
      const reach = await page.evaluate(function () {
        const r = document.getElementById('new-submit').getBoundingClientRect();
        const s = document.querySelector('#new-layer .sheet').getBoundingClientRect();
        return { top: Math.round(r.top), bottom: Math.round(r.bottom), height: window.innerHeight, sheetTop: Math.round(s.top) };
      });
      assert.ok(reach.top > 0 && reach.bottom <= reach.height && reach.sheetTop >= 0, JSON.stringify(reach));
      await h.shot(page, 'p2-new-form-keyboard-phone-light');
      await page.setViewportSize({ width: 360, height: 780 });
      await page.locator('#new-submit').tap();
      await h.convShown(page, '选目录建的');
      await page.locator('#messages .msg-action', { hasText: '你点了：思考强度' }).waitFor();
      assert.deepStrictEqual(await texts(page, '#messages .msg-action .action-text'), ['你点了：新建会话', '你点了：模型', '你点了：思考强度']);
      const state = await h.mockState();

      assert.deepStrictEqual(state.new, [{ backend: 'claude', cwd: '/srv/projects/night-jobs', title: '选目录建的', model: 'opus-5', effort: 'high' }]);
      assert.deepStrictEqual(state.actions, []);
      await h.noProblems(page);
    });

    await step('new conversation: a root is a start to type on from; with the Bot away the form still takes a typed directory', async function () {
      await page.locator('#back-button').tap();
      await page.locator('#new-button').tap();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      assert.strictEqual(await page.inputValue('#new-cwd'), '', 'a fresh form every time');
      assert.strictEqual(await page.inputValue('#new-model'), '');
      await page.locator('#new-dirs .dir-row', { hasText: '根目录' }).tap();
      assert.strictEqual(await page.inputValue('#new-cwd'), '/srv/projects');




      assert.deepStrictEqual(await page.evaluate(function () {
        const field = document.getElementById('new-cwd');
        return [document.activeElement === field, field.selectionStart, field.selectionEnd];
      }), [true, 13, 13]);
      await page.keyboard.type('/brand-new');
      assert.strictEqual(await page.locator('#new-dirs .dir-row[aria-pressed="true"]').count(), 0, 'typed on: none of the choices any more');
      assert.strictEqual(await page.inputValue('#new-cwd'), '/srv/projects/brand-new', 'typing went on at the end of the chosen path');
      await page.locator('#new-submit').tap();
      await formClosed(page);
      await h.convShown(page, 'brand-new');
      await page.locator('#back-button').tap();

      h.expectStatus(/status of 502/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#bot-bar').waitFor();
      await page.locator('#new-button').tap();
      await page.waitForFunction(function () { return /没有连上/.test(document.getElementById('new-dirs-note').textContent); });
      assert.strictEqual(await page.locator('#new-dirs-note').innerText(), 'Bot 没有连上，下面是上次读到的；目录也可以直接填。');
      assert.strictEqual(await page.locator('#new-dirs .dir-row').count(), 6);
      assert.ok(await page.locator('#new-model-field').isVisible());
      await page.locator('#new-cancel').tap();


      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.locator('#bot-bar').waitFor();
      await page.locator('#new-button').tap();
      await page.waitForFunction(function () { return /读不到/.test(document.getElementById('new-dirs-note').textContent); });
      assert.strictEqual(await page.locator('#new-dirs-note').innerText(), 'Bot 没有连上，读不到可以选的目录和模型；目录可以直接填。');
      assert.ok(await page.locator('#new-dirs').isHidden() && await page.locator('#new-model-field').isHidden());
      assert.strictEqual(await page.locator('#new-backends .segment').count(), 3);
      await page.fill('#new-cwd', '/srv/projects/typed-while-away');
      await page.locator('#new-submit').tap();
      await page.locator('#conv').waitFor();
      await page.waitForFunction(function () { return document.getElementById('conv-title').textContent === 'typed-while-away'; });



      await page.locator('#messages .msg-action', { hasText: '你点了：新建会话' }).waitFor();
      assert.ok(await page.locator('#bot-bar').isVisible());
      assert.ok(await page.locator('#unbound').isHidden());
      await mock('/__mock/set', { bot_away: false });
      await page.locator('#messages .msg-bot', { hasText: '已新建 claude 会话' }).waitFor();
      assert.ok(await page.locator('#unbound').isHidden());
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });

    await step('attach: the owner\'s second tab lists the machine\'s sessions that no conversation has, page by page, searchable; one is chosen, then attached', async function () {
      await toList(page);
      await page.locator('#new-button').tap();
      await page.locator('#new-tab-attach').tap();
      await page.locator('#attach-list .attach-row').first().waitFor();
      assert.ok(await page.locator('#new-pane').isHidden());
      assert.strictEqual(await page.locator('#new-submit').innerText(), '接上');
      assert.ok(await page.locator('#new-submit').isDisabled(), 'nothing chosen yet');

      assert.strictEqual(await page.locator('#attach-list .attach-row').count(), 27);
      const first = await page.evaluate(function () {
        return Array.prototype.slice.call(document.querySelectorAll('#attach-list .attach-row'), 0, 5).map(function (n) {
          return [n.querySelector('.mark').textContent, n.querySelector('.attach-name').textContent, n.querySelector('.attach-where').textContent];
        });
      });
      assert.deepStrictEqual(first, [
        ['Cl', '终端里开的：调试登录回调', 'harbor-api'],
        ['Ag', 'IDE 里的会话：整理周报模板', '没有目录'],
        ['Cx', '给 CSV 导出加单元测试', 'export-tool'],
        ['Cl', '（无标题）', 'sandbox'],
        ['Cl', '一个标题特别特别长的会话，长到一行肯定放不下，用来看列表里怎么截断，也看接上以后标题会不会超过六十个字的上限所以再多写一点', 'media-lab'],
      ]);
      await h.settled(page);
      await h.fitsWidth(page, '#new-layer *');
      await h.shot(page, 'p2-attach-phone-light');
      await page.locator('#attach-more').tap();
      await page.waitForFunction(function () { return document.querySelectorAll('#attach-list .attach-row').length === 40; });
      assert.ok(await page.locator('#attach-more').isHidden(), 'that was all');
      assert.deepStrictEqual((await h.mockState()).sessions.map(function (q) { return q.offset; }), [0, 30]);

      await page.fill('#attach-search', '导出');
      await page.waitForFunction(function () { return document.querySelectorAll('#attach-list .attach-row').length === 1; });
      assert.strictEqual(await page.locator('#attach-list .attach-name').innerText(), '给 CSV 导出加单元测试');
      await page.fill('#attach-search', '没有这样的会话');
      await page.waitForFunction(function () { return document.getElementById('attach-note').textContent === '没有可以接上的会话。'; });
      await page.fill('#attach-search', '');
      await page.selectOption('#attach-backend', 'antigravity');
      await page.waitForFunction(function () { return document.querySelectorAll('#attach-list .attach-row').length === 1; });
      await page.selectOption('#attach-backend', '');
      await page.waitForFunction(function () { return document.querySelectorAll('#attach-list .attach-row').length === 27; });

      await page.locator('#attach-list .attach-row', { hasText: '一个标题特别特别长的会话' }).tap();
      assert.strictEqual(await page.locator('#attach-list .attach-row[aria-pressed="true"]').count(), 1);
      const offered = await page.inputValue('#attach-title');
      assert.strictEqual(Array.from(offered).length, 60);
      assert.ok(await page.locator('#new-submit').isEnabled());

      h.expectStatus(/status of 400/);
      await page.fill('#attach-title', '重构上传模块');
      await page.locator('#new-submit').tap();
      await page.locator('#new-error').waitFor();
      assert.strictEqual(await page.locator('#new-error').innerText(), '已经有同名的会话');
      await page.fill('#attach-title', '接上的长标题会话');
      await page.locator('#new-submit').tap();
      await formClosed(page);
      await h.convShown(page, '接上的长标题会话');
      assert.deepStrictEqual(await texts(page, '#messages .msg-action .action-text'), ['你点了：接上已有会话']);
      await page.locator('#messages .msg-bot', { hasText: '已接上 Claude Code 会话' }).waitFor();
      assert.ok(await page.locator('#unbound').isHidden());
      assert.strictEqual(await page.locator('#conv-dir').innerText(), '没有目录', 'the directory of an attached session is the Bot\'s to know');

      await page.locator('#back-button').tap();
      await page.locator('#new-button').tap();
      await page.locator('#new-tab-attach').tap();
      await page.locator('#attach-list .attach-row').first().waitFor();
      assert.strictEqual(await page.locator('#attach-list .attach-row', { hasText: '一个标题特别特别长的会话' }).count(), 0);
      await page.locator('#new-cancel').tap();
      page.problems = page.problems.filter(function (p) { return !/status of 400/.test(p); });
      await h.noProblems(page);
    });

    await step('attach: a first answer that is still empty says so and offers to go on; the Bot away says why; a member has no second tab', async function () {
      await toList(page);
      await mock('/__mock/set', { slow_sessions: true });
      await page.locator('#new-button').tap();
      await page.locator('#new-tab-attach').tap();
      await page.waitForFunction(function () { return document.getElementById('attach-note').textContent === 'Bot 还在读会话记录，点「更多」接着找。'; });
      await page.locator('#attach-more').tap();
      await page.locator('#attach-list .attach-row').first().waitFor();
      await page.goBack();
      await page.locator('#new-layer').waitFor({ state: 'hidden' });
      h.expectStatus(/status of 502/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#new-button').tap();
      await page.locator('#new-tab-attach').tap();
      await page.waitForFunction(function () { return /没读到/.test(document.getElementById('attach-note').textContent); });
      assert.strictEqual(await page.locator('#attach-note').innerText(), '没读到：Bot 没有连上，请稍后再试');
      await page.locator('#new-cancel').tap();
      await mock('/__mock/set', { bot_away: false, member: true });
      await page.evaluate(function () { sessionStorage.clear(); });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.locator('#new-button').tap();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      assert.ok(await page.locator('#new-tabs').isHidden(), 'the list of every session on the machine is the owner\'s');
      assert.strictEqual(await page.locator('#new-submit').innerText(), '新建');
      await page.locator('#new-cancel').tap();
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('new conversation and attach, dark', async function () {
      await page.locator('#new-button').tap();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      await page.locator('#new-dirs .dir-row').first().tap();
      const on = await h.colours(page, '#new-backends .segment.is-on .segment-name');
      assert.ok(h.contrast(on.fg, on.bg) >= 4.5, JSON.stringify(on));
      const path = await h.colours(page, '#new-dirs .dir-row[aria-pressed="true"] .dir-path');
      assert.ok(h.contrast(path.fg, path.bg) >= 4.5, JSON.stringify(path));
      await h.shot(page, 'p2-new-form-phone-dark');
      await page.locator('#new-tab-attach').tap();
      await page.locator('#attach-list .attach-row').first().waitFor();
      await page.locator('#attach-list .attach-row').first().tap();
      await h.shot(page, 'p2-attach-phone-dark');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('new conversation, desktop: a box in the middle, the directory ready to type; Tab and the arrows choose the CLI', async function () {
      await page.locator('#new-button').click();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      assert.strictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'new-cwd');
      await page.locator('#new-backends input[value="claude"]').focus();
      await page.keyboard.press('ArrowRight');
      assert.strictEqual(await page.locator('#new-backends .segment.is-on .segment-name').innerText(), 'Codex');
      assert.deepStrictEqual(await options('#new-model'), ['默认', 'GPT-6 Codex']);
      await h.shot(page, 'p2-new-form-desktop-light');
      await page.locator('#new-tab-attach').click();
      await page.locator('#attach-list .attach-row').first().waitFor();
      await h.shot(page, 'p2-attach-desktop-light');
      await page.keyboard.press('Escape');
      await page.locator('#new-layer').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);
    await step('list: an event that comes in while the list is on its way is not undone by the older list', async function () {

      let fetched;
      let release;
      const wasFetched = new Promise(function (resolve) { fetched = resolve; });
      const held = new Promise(function (resolve) { release = resolve; });
      await page.route('**/c/conversations', async function (route) {
        const response = await route.fetch();
        fetched();
        await held;
        await route.fulfill({ response: response });
      });
      await mock('/__mock/drop');
      await wasFetched;
      await mock('/__mock/conversation', { id: 7, title: '事件带来的新标题', busy: true });
      await h.row(page, '事件带来的新标题').waitFor();
      const answered = page.waitForResponse('**/c/conversations');
      release();
      await (await answered).finished();
      await page.waitForTimeout(300);
      const rows = (await h.listRows(page)).filter(function (r) { return /新标题|README/.test(r.title); });
      assert.deepStrictEqual(rows.map(function (r) { return [r.title, r.busy]; }), [['事件带来的新标题', true]], 'the event\'s view stayed');
      await page.unroute('**/c/conversations');

      await mock('/__mock/drop');
      await page.waitForTimeout(1500);
      assert.strictEqual(await h.row(page, '事件带来的新标题').count(), 1);
      await h.noProblems(page);
    });
    await context.close();





    const textSizes = function (target) {
      return target.evaluate(function () {
        const px = function (selector) {
          const node = document.querySelector(selector);
          return node ? Math.round(parseFloat(getComputedStyle(node).fontSize) * 10) / 10 : null;
        };
        return { step: document.documentElement.getAttribute('data-text-size'), list: px('#conv-list .conv-name'),
          bot: px('#messages .msg-bot > .body'), mine: px('#messages .bubble'), code: px('#messages .msg-bot pre'),
          input: px('#text'), search: px('#search'), kept: localStorage.getItem('zcb.console.textsize') };
      });
    };
    const toTable = function (target) {
      return target.evaluate(function () {
        const thread = document.getElementById('thread');
        const tables = document.querySelectorAll('#messages .msg-bot:not(.msg-card) .table-wrap');
        thread.scrollTop += tables[tables.length - 1].getBoundingClientRect().top - thread.getBoundingClientRect().top - 10;
      });
    };

    context = await h.phone(browser);
    page = await h.start(context);
    await step('text size: four steps in the menu; 特大 makes what is read and written larger at once and a reload keeps it; a field never goes under 16px on a phone; 标准 brings it back', async function () {
      await page.locator('#menu-button').tap();
      assert.deepStrictEqual(await page.locator('#text-sizes .size-step').allInnerTexts(), ['小', '标准', '大', '特大']);
      assert.strictEqual(await page.locator('#text-sizes .size-step[aria-checked="true"]').innerText(), '标准');
      const steps = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#text-sizes .size-step'), function (n) {
          const r = n.getBoundingClientRect();
          return [Math.round(r.height), Math.round(r.top)];
        });
      });
      assert.ok(steps.every(function (s) { return s[0] >= 44 && s[1] === steps[0][1]; }), 'a finger\'s height, side by side: ' + JSON.stringify(steps));

      let now = await textSizes(page);
      assert.deepStrictEqual([now.step, now.list, now.search, now.kept], ['standard', 15, 16, null]);
      await h.shot(page, 'p3-text-menu-phone-light');

      await page.locator('#text-sizes .size-step[data-size="xlarge"]').tap();
      now = await textSizes(page);
      assert.deepStrictEqual([now.step, now.list, now.search, now.kept], ['xlarge', 19.3, 18, 'xlarge']);
      assert.strictEqual(await page.locator('#text-sizes .size-step[aria-checked="true"]').innerText(), '特大');
      await h.fitsWidth(page, '#menu *, #list-pane *');
      await page.locator('#menu-close').tap();
      await h.openConv(page, '重构上传模块');
      now = await textSizes(page);
      assert.deepStrictEqual([now.bot, now.mine, now.input], [18, 18, 18]);
      assert.ok(now.code > 16 && now.code < 18, 'code a little under the text: ' + now.code);
      await h.settled(page);
      await h.fitsWidth(page, '#conv .bar *, #messages .msg, #composer *');
      await toTable(page);
      await h.shot(page, 'p3-text-xlarge-phone-light');

      await page.reload();
      await h.convShown(page, '重构上传模块');
      now = await textSizes(page);
      assert.deepStrictEqual([now.step, now.bot], ['xlarge', 18]);

      await page.locator('#back-button').tap();
      await page.locator('#menu-button').tap();
      await page.locator('#text-sizes .size-step[data-size="small"]').tap();
      await page.locator('#menu-close').tap();
      await h.openConv(page, '重构上传模块');
      now = await textSizes(page);
      assert.deepStrictEqual([now.step, now.bot, now.mine, now.input, now.kept], ['small', 13, 13, 16, 'small']);
      await toTable(page);
      await h.shot(page, 'p3-text-small-phone-light');

      await page.locator('#back-button').tap();
      await page.locator('#menu-button').tap();
      await page.locator('#text-sizes .size-step[data-size="standard"]').tap();
      await page.locator('#menu-close').tap();
      await h.openConv(page, '重构上传模块');
      now = await textSizes(page);
      assert.deepStrictEqual([now.step, now.bot, now.mine, now.input, now.kept], ['standard', 14, 14, 16, null]);
      assert.ok(now.code === 13, 'code and tables about 13px: ' + now.code);

      const taps = await page.evaluate(function () {
        return ['send-button', 'more-button', 'back-button', 'conv-more', 'text'].map(function (id) {
          return Math.round(document.getElementById(id).getBoundingClientRect().height);
        });
      });
      assert.ok(taps.every(function (height) { return height >= 40; }), JSON.stringify(taps));
      await toTable(page);
      await h.shot(page, 'p3-text-standard-phone-light');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('text size, desktop: the open conversation keeps the place that is being read; fields follow the step; with a mouse rows and buttons are denser', async function () {
      await h.openConv(page, '重构上传模块');
      let now = await textSizes(page);
      assert.deepStrictEqual([now.step, now.bot, now.input, now.search], ['standard', 14, 14, 14]);
      const dense = await page.evaluate(function () {
        return ['send-button', 'more-button', 'text'].map(function (id) { return Math.round(document.getElementById(id).getBoundingClientRect().height); });
      });
      assert.deepStrictEqual(dense, [40, 40, 40], 'the input alone keeps its circles');

      await toTable(page);
      await page.waitForTimeout(200);
      const before = await h.anchor(page);
      await page.locator('#menu-button').click();
      await page.locator('#text-sizes .size-step[data-size="large"]').click();
      now = await textSizes(page);
      assert.deepStrictEqual([now.step, now.bot, now.input, now.kept], ['large', 16, 16, 'large']);
      let after = await h.anchor(page);
      assert.strictEqual(after.id, before.id, 'the same message is at the top of the view');
      assert.ok(Math.abs(after.top - before.top) <= 1, JSON.stringify([before, after]));
      await h.shot(page, 'p3-text-large-desktop-light');
      await page.locator('#text-sizes .size-step[data-size="standard"]').click();
      after = await h.anchor(page);
      assert.strictEqual(after.id, before.id);
      assert.ok(Math.abs(after.top - before.top) <= 1, JSON.stringify([before, after]));
      await page.keyboard.press('Escape');
      await page.locator('#menu').waitFor({ state: 'hidden' });

      await page.evaluate(function () { const t = document.getElementById('thread'); t.scrollTop = t.scrollHeight; });
      await page.locator('#menu-button').click();
      await page.locator('#text-sizes .size-step[data-size="xlarge"]').click();
      await h.waitAtBottom(page);
      await page.locator('#text-sizes .size-step[data-size="standard"]').click();
      await h.waitAtBottom(page);
      await page.keyboard.press('Escape');
      await h.shot(page, 'p3-text-standard-desktop-light');
      await h.noProblems(page);
    });
    await context.close();




    const note = { name: '改动说明.txt', mimeType: 'text/plain', buffer: Buffer.from('把上传拆成三层：解析、校验、落盘。\n') };
    const trace = { name: 'trace-0412.log', mimeType: 'text/plain', buffer: Buffer.alloc(300 * 1024, 'x') };
    const trace2 = { name: 'trace-0413.log', mimeType: 'text/plain', buffer: Buffer.alloc(100 * 1024, 'y') };
    const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';

    const chips = function (target) {
      return target.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#attachments .attachment'), function (n) {
          return [n.querySelector('.attachment-name').textContent, n.querySelector('.attachment-size').textContent,
            n.classList.contains('is-done') ? 'done' : n.classList.contains('is-failed') ? 'failed' : 'uploading'];
        });
      });
    };
    const chipsDone = function (target, count) {
      return target.waitForFunction(function (wanted) {
        return document.querySelectorAll('#attachments .attachment.is-done').length === wanted &&
          document.querySelectorAll('#attachments .attachment').length === wanted;
      }, count, { timeout: 20000 });
    };

    context = await h.phone(browser);
    page = await h.start(context);
    await step('files: chosen from the sheet behind "+"; a small one goes whole, a large one in parts with its progress; the message waits for them and is shown as the service stores it; the link downloads', async function () {
      await mock('/__mock/set', { upload_chunk: 65536, upload_delay: 0.35 });
      await h.openConv(page, '试试新命令');
      await page.locator('#more-button').tap();
      await page.locator('#tools-groups .tool-file').waitFor();
      assert.strictEqual(await page.locator('#tools-groups > :first-child').innerText(), '从这台设备选文件或图片…', 'first in the sheet, before the Bot has answered');
      const choosing = page.waitForEvent('filechooser');
      await page.locator('#tools-groups .tool-file').tap();
      const chooser = await choosing;
      assert.ok(chooser.isMultiple(), 'several at once');
      await page.locator('#tools-layer').waitFor({ state: 'hidden' });
      await chooser.setFiles([note, trace]);

      await page.locator('#attachments .attachment').nth(1).waitFor();
      assert.deepStrictEqual((await chips(page)).map(function (c) { return [c[0], c[1]]; }), [['改动说明.txt', '52 B'], ['trace-0412.log', '300 KB']]);
      assert.ok(await page.locator('#send-button').isDisabled(), 'not sent before its files are up');
      await page.fill('#text', '看一下这两个文件');
      await page.keyboard.press('Control+Enter');
      assert.strictEqual(await page.locator('#toast').innerText(), '文件还在上传，传完再发。');
      {

        const boxes = await page.evaluate(function () {
          const t = document.getElementById('toast');
          return { hidden: t.hidden, toast: t.getBoundingClientRect().bottom, input: document.getElementById('composer-wrap').getBoundingClientRect().top,
            chips: document.getElementById('attachments').getBoundingClientRect().top };
        });
        assert.ok(!boxes.hidden && boxes.toast <= boxes.input && boxes.toast <= boxes.chips, 'the toast is clear of the attachments: ' + JSON.stringify(boxes));
      }
      assert.strictEqual(await page.inputValue('#text'), '看一下这两个文件', 'and what was typed stays');

      await page.waitForFunction(function () {
        const bars = document.querySelectorAll('#attachments .attachment-bar');
        return bars.length === 2 && bars[0].hidden && !bars[1].hidden && bars[1].value > 0 && bars[1].value < 1;
      }, null, { timeout: 15000 });
      await h.fitsWidth(page, '#composer-wrap *');
      await h.shot(page, 'p3-files-uploading-phone-light');
      await chipsDone(page, 2);
      assert.ok(await page.locator('#send-button').isEnabled());
      const up = (await h.mockState()).uploads;
      assert.deepStrictEqual(up, [{ name: '改动说明.txt', size: 52, route: 'whole', parts: 1 }, { name: 'trace-0412.log', size: 307200, route: 'parts', parts: 5 }],
        'one that fits in a part goes whole; the other in parts of the size the server asked for');
      await mock('/__mock/set', { upload_delay: 0 });
      await page.locator('#send-button').tap();
      const sent = page.locator('#messages .msg-me[data-id]', { hasText: '看一下这两个文件' });
      await sent.waitFor();
      assert.ok(await page.locator('#attachments').isHidden(), 'the chips went with the message');
      const links = await sent.evaluate(function (node) {
        return Array.prototype.map.call(node.querySelectorAll('a.file-link'), function (a) {
          return [a.firstChild.textContent, a.querySelector('.file-size').textContent, a.getAttribute('download'), a.getAttribute('target'), a.getAttribute('href')];
        });
      });
      assert.deepStrictEqual(links, [
        ['改动说明.txt', '52 B', '改动说明.txt', null, '/user_uploads/2/01/mockfile000000000001/%E6%94%B9%E5%8A%A8%E8%AF%B4%E6%98%8E.txt'],
        ['trace-0412.log', '300 KB', 'trace-0412.log', null, '/user_uploads/2/02/mockfile000000000002/trace-0412.log'],
      ]);
      const state = await h.mockState();
      assert.strictEqual(state.sent[state.sent.length - 1], '看一下这两个文件\n[改动说明.txt](/user_uploads/2/01/mockfile000000000001/%E6%94%B9%E5%8A%A8%E8%AF%B4%E6%98%8E.txt)\n[trace-0412.log](/user_uploads/2/02/mockfile000000000002/trace-0412.log)');
      assert.deepStrictEqual(state.sent_uploads, [[1, 2]], 'named by their ids');
      await h.fitsWidth(page, '#messages .msg');

      await sent.locator('a.file-link').first().tap();
      const downloading = page.waitForEvent('download');
      await page.locator('#preview-download').tap();
      assert.strictEqual((await downloading).suggestedFilename(), '改动说明.txt');
      await page.locator('#preview-close').tap();
      await sent.locator('.state-mark[data-reaction="check"]').waitFor({ timeout: 15000 });
      await page.locator('#thread').evaluate(function (t) { t.scrollTop = t.scrollHeight; });
      await h.shot(page, 'p3-files-sent-phone-light');
      await h.noProblems(page);
    });

    await step('files: one the server refuses says why and can be tried again; a part that breaks is sent again by itself; one taken off while it uploads is dropped on the server; one that is too large is never sent', async function () {
      h.expectStatus(/status of (500|507)/);
      await mock('/__mock/set', { upload_refuse: 507 });
      await page.setInputFiles('#file-input', note);
      await page.locator('#attachments .attachment.is-failed').waitFor();
      assert.strictEqual(await page.locator('#toast').innerText(), '“改动说明.txt”没传上去：存储空间已满');
      {

        const boxes = await page.evaluate(function () {
          const t = document.getElementById('toast');
          return { hidden: t.hidden, toast: t.getBoundingClientRect().bottom, input: document.getElementById('composer-wrap').getBoundingClientRect().top,
            chips: document.getElementById('attachments').getBoundingClientRect().top };
        });
        assert.ok(!boxes.hidden && boxes.toast <= boxes.input && boxes.toast <= boxes.chips, 'the toast is clear of the attachments: ' + JSON.stringify(boxes));
      }
      assert.deepStrictEqual(await chips(page), [['改动说明.txt', '没传上去', 'failed']]);
      assert.ok(await page.locator('#send-button').isEnabled(), 'nothing is on its way');
      const retry = await page.locator('#attachments .attachment-retry').evaluate(function (n) { return [n.textContent, !n.hidden]; });
      assert.deepStrictEqual(retry, ['重传', true]);
      await h.shot(page, 'p3-files-failed-phone-light');
      await mock('/__mock/set', { upload_refuse: 0 });
      await page.locator('#attachments .attachment-retry').tap();
      await chipsDone(page, 1);
      await page.locator('#attachments .attachment-remove').tap();
      assert.ok(await page.locator('#attachments').isHidden());

      await mock('/__mock/set', { fail_parts: 1 });
      await page.setInputFiles('#file-input', trace2);
      await chipsDone(page, 1);
      let state = await h.mockState();
      assert.strictEqual(state.parts_broken, 1);
      assert.deepStrictEqual(state.uploads[state.uploads.length - 1], { name: 'trace-0413.log', size: 102400, route: 'parts', parts: 2 });
      await page.locator('#attachments .attachment-remove').tap();

      await mock('/__mock/set', { upload_delay: 1.2 });
      await page.setInputFiles('#file-input', trace);
      await page.waitForFunction(function () {
        const bar = document.querySelector('#attachments .attachment-bar');
        return bar && bar.value > 0;
      }, null, { timeout: 15000 });
      await page.locator('#attachments .attachment-remove').tap();
      assert.ok(await page.locator('#attachments').isHidden());
      assert.ok(await page.locator('#send-button').isDisabled(), 'nothing to send any more');
      for (let i = 0; i < 60 && (await h.mockState()).upload_cancels < 1; i++) await page.waitForTimeout(100);
      state = await h.mockState();
      assert.strictEqual(state.upload_cancels, 1);
      await mock('/__mock/set', { upload_delay: 0 });
      await page.waitForTimeout(1500);
      assert.strictEqual((await h.mockState()).uploads.length, state.uploads.length, 'nothing more was stored');

      await mock('/__mock/set', { max_upload_bytes: 1000 });
      await page.reload();
      await h.convShown(page, '试试新命令');
      await page.setInputFiles('#file-input', [trace2, note]);
      await page.locator('#toast').waitFor();
      assert.strictEqual(await page.locator('#toast').innerText(), '“trace-0413.log”太大了，最大 1000 B。');
      await chipsDone(page, 1);
      assert.deepStrictEqual(await chips(page), [['改动说明.txt', '52 B', 'done']], 'the one that fits is taken');
      await page.locator('#attachments .attachment-remove').tap();
      await mock('/__mock/set', { max_upload_bytes: 50 * 1024 * 1024 });
      page.problems = page.problems.filter(function (p) { return !/status of (500|507)/.test(p); });
      await h.noProblems(page);
    });

    await step('files: pasted into the text, dropped on the conversation; kept with their conversation; a message of files alone; one\'s own picture is shown, a file of the Bot\'s is a named link with its size', async function () {
      await page.reload();
      await h.convShown(page, '试试新命令');

      await page.evaluate(function (b64) {
        const bytes = Uint8Array.from(atob(b64), function (c) { return c.charCodeAt(0); });
        const data = new DataTransfer();
        data.items.add(new File([bytes], '截图 2026-12-22.png', { type: 'image/png' }));
        document.getElementById('text').dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
      }, PNG);
      await chipsDone(page, 1);
      assert.strictEqual(await page.inputValue('#text'), '', 'a pasted file is not pasted as text');

      const dragged = await page.evaluateHandle(function () {
        const data = new DataTransfer();
        data.items.add(new File(['02:10 sync started\n02:40 timeout\n'], '夜间日志.txt', { type: 'text/plain' }));
        return data;
      });
      await page.dispatchEvent('#conv', 'dragenter', { dataTransfer: dragged });
      await page.locator('#drop-note').waitFor();
      assert.strictEqual(await page.locator('#drop-note').innerText(), '松开，把文件加到这条消息里');
      await page.dispatchEvent('#conv', 'drop', { dataTransfer: dragged });
      await chipsDone(page, 2);
      assert.ok(await page.locator('#drop-note').isHidden());
      assert.deepStrictEqual((await chips(page)).map(function (c) { return c[0]; }), ['截图 2026-12-22.png', '夜间日志.txt']);

      const words = await page.evaluateHandle(function () {
        const data = new DataTransfer();
        data.setData('text/plain', 'just words');
        return data;
      });
      await page.dispatchEvent('#conv', 'dragenter', { dataTransfer: words });
      assert.ok(await page.locator('#drop-note').isHidden());

      await page.locator('#back-button').tap();
      await h.openConv(page, '周报数据核对');
      assert.ok(await page.locator('#attachments').isHidden());
      await page.locator('#back-button').tap();
      await h.openConv(page, '试试新命令');
      assert.strictEqual((await chips(page)).length, 2);

      await page.locator('#send-button').tap();
      const sent = page.locator('#messages .msg-me[data-id]').last();
      await page.locator('#messages .msg-me[data-id] img').waitFor();
      const shown = await sent.evaluate(function (node) {
        const img = node.querySelector('img');
        return { img: [img.getAttribute('alt'), /^\/user_uploads\/2\//.test(img.getAttribute('src'))],
          links: Array.prototype.map.call(node.querySelectorAll('a'), function (a) { return [a.className, a.firstChild.textContent, a.querySelector('.file-size').textContent]; }) };
      });
      assert.deepStrictEqual(shown, { img: ['截图 2026-12-22.png', true], links: [['file-link', '夜间日志.txt', '33 B']] });
      await page.waitForFunction(function () { const img = document.querySelector('#messages .msg-me[data-id] img'); return img.complete && img.naturalWidth === 1; });
      const state = await h.mockState();
      assert.match(state.sent[state.sent.length - 1], /^\[截图 2026-12-22\.png\]\(\/user_uploads\/2\/[^)]+\)\n\[夜间日志\.txt\]\(\/user_uploads\/2\/[^)]+\)$/);
      await sent.locator('.state-mark[data-reaction="check"]').waitFor({ timeout: 15000 });

      const report = await mock('/__mock/file', { name: '周报 第51周.pdf', size: 20480 });
      const chart = await mock('/__mock/file', { name: '对比图.png', size: 2048 });
      await mock('/__mock/say', { conversation: 4, content: '报告做好了：[周报 第51周.pdf](' + report.url + ')\n\n图在这里：[对比图.png](' + chart.url + ')' });
      const answer = page.locator('#messages .msg-bot', { hasText: '报告做好了' });
      await answer.waitFor();
      const files = await answer.evaluate(function (node) {
        return Array.prototype.map.call(node.querySelectorAll('a'), function (a) {
          return [a.className, a.firstChild.textContent, a.querySelector('.file-size').textContent, a.getAttribute('download'), a.hasAttribute('target')];
        });
      });
      assert.deepStrictEqual(files, [['file-link', '周报 第51周.pdf', '20 KB', '周报 第51周.pdf', false], ['file-link', '对比图.png', '2 KB', '对比图.png', false]]);
      assert.strictEqual(await answer.locator('img').count(), 0);
      const downloading = page.waitForEvent('download');
      await answer.locator('a.file-link').nth(1).tap();
      assert.strictEqual((await downloading).suggestedFilename(), '对比图.png');
      await h.fitsWidth(page, '#messages .msg');
      await page.locator('#thread').evaluate(function (t) { t.scrollTop = t.scrollHeight; });
      {

        const links = await page.evaluate(function () {
          return Array.prototype.map.call(document.querySelectorAll('#messages a.file-link'), function (a) {
            const r = a.getBoundingClientRect();
            return [Math.round(r.top), Math.round(r.bottom), a.closest('.msg').dataset.id];
          });
        });
        assert.ok(links.length >= 4, 'file links: ' + JSON.stringify(links));
        links.forEach(function (l, i) {
          assert.ok(l[1] - l[0] >= 36, 'high enough: ' + JSON.stringify(links));
          if (i && links[i - 1][2] === l[2] && l[0] >= links[i - 1][1]) assert.ok(l[0] - links[i - 1][1] >= 6, 'apart: ' + JSON.stringify(links));
        });
      }
      await h.shot(page, 'p3-files-received-phone-light');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('files, desktop and dark: a file dragged over the conversation, the chips, a file in a message; all readable', async function () {
      await mock('/__mock/set', { upload_refuse: 507 });
      h.expectStatus(/status of 507/);
      await h.openConv(page, '试试新命令');
      await page.setInputFiles('#file-input', note);
      await page.locator('#attachments .attachment.is-failed').waitFor();
      await mock('/__mock/set', { upload_refuse: 0 });
      await page.setInputFiles('#file-input', trace2);
      await page.waitForFunction(function () { return document.querySelectorAll('#attachments .attachment.is-done').length === 1; });
      for (const selector of ['#attachments .attachment.is-done .attachment-name', '#attachments .attachment.is-done .attachment-size', '#attachments .attachment.is-failed .attachment-size']) {
        const c = await h.colours(page, selector);
        assert.ok(h.contrast(c.fg, c.bg) >= 4.5, selector + ' ' + JSON.stringify(c));
      }
      const dragged = await page.evaluateHandle(function () {
        const data = new DataTransfer();
        data.items.add(new File(['x'], 'dragged.txt', { type: 'text/plain' }));
        return data;
      });
      await page.dispatchEvent('#conv', 'dragenter', { dataTransfer: dragged });
      await page.locator('#drop-note').waitFor();
      const drop = await h.colours(page, '#drop-note');
      assert.ok(h.contrast(drop.fg, drop.bg) >= 4.5, JSON.stringify(drop));
      await h.shot(page, 'p3-files-drop-desktop-dark');
      await page.dispatchEvent('#conv', 'dragleave', { dataTransfer: dragged });
      assert.ok(await page.locator('#drop-note').isHidden());

      await page.locator('#text').click();
      await page.keyboard.type('这个日志');
      await page.keyboard.press('Enter');
      assert.strictEqual(await page.locator('#toast').innerText(), '没传上去的文件没有一起发，可以点「重传」。');
      const sent = page.locator('#messages .msg-me[data-id]', { hasText: '这个日志' });
      await sent.waitFor();
      assert.deepStrictEqual((await chips(page)).map(function (c) { return [c[0], c[2]]; }), [['改动说明.txt', 'failed']]);
      const link = await h.colours(page, '#messages .msg-me[data-id] a.file-link');
      assert.ok(h.contrast(link.fg, link.bg) >= 4.5, JSON.stringify(link));
      const size = await h.colours(page, '#messages .msg-me[data-id] a.file-link .file-size');
      assert.ok(h.contrast(size.fg, size.bg) >= 4.5, JSON.stringify(size));
      await h.shot(page, 'p3-files-desktop-dark');
      page.problems = page.problems.filter(function (p) { return !/status of 507/.test(p); });
      await h.noProblems(page);
    });
    await context.close();




    const pastTurns = function (target) {
      return target.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#history-turns .past-turn'), function (n) {
          const asked = n.querySelector('.past-user');
          const answer = n.querySelector('.past-answer');
          return [asked ? asked.innerText.trim() : '', answer ? answer.innerText.trim().split('\n')[0] : ''];
        });
      });
    };

    const toFirstMessage = async function (target) {
      for (let i = 0; i < 20 && await target.locator('#thread-start').isHidden(); i++) {
        await target.locator('#thread').evaluate(function (t) { t.scrollTop = 0; });
        await target.waitForTimeout(250);
      }
      assert.ok(await target.locator('#thread-start').isVisible(), 'the first message is loaded');
    };

    context = await h.phone(browser);
    page = await h.start(context);
    await step('older history: offered above the first message of a conversation that has a session; loaded page by page as plain past turns, apart from the messages; the place being read is kept', async function () {
      await h.openConv(page, '重构上传模块');
      assert.ok(await page.locator('#history').isHidden(), 'not while the console itself has older messages to load');
      await toFirstMessage(page);
      await page.locator('#history-more').waitFor();
      assert.strictEqual(await page.locator('#history-more').innerText(), '更早的记录');
      assert.ok(await page.locator('#history-caption').isHidden() && await page.locator('#history-turns .past-turn').count() === 0);

      await page.locator('#thread').evaluate(function (t) { t.scrollTop = 160; });
      await page.waitForTimeout(150);
      const before = await h.anchor(page);
      await page.locator('#history-more').evaluate(function (n) { n.click(); });
      await page.waitForFunction(function () { return document.querySelectorAll('#history-turns .past-turn').length === 20; });
      const after = await h.anchor(page);
      assert.strictEqual(after.id, before.id);
      assert.ok(Math.abs(after.top - before.top) <= 1, JSON.stringify([before, after]));
      let turns = await pastTurns(page);
      assert.deepStrictEqual(turns[0], ['记录里的第 26 问：store.py 的第 182 行为什么要加锁？', '记录里的第 26 答：因为清理和写盘会同时动同一个目录。'], 'the newest page, oldest turn first');
      assert.strictEqual(turns[19][0], '记录里的第 45 问：store.py 的第 315 行为什么要加锁？');
      assert.strictEqual(await page.locator('#history-more').innerText(), '再往前');
      assert.strictEqual(await page.locator('#history-caption').innerText(), '以上是 CLI 自己的会话记录，以下是这里的消息');

      assert.strictEqual(await page.locator('#history .msg-card, #history .state-mark, #history .card').count(), 0);
      assert.strictEqual(await page.locator('#history-turns .past-turn pre code').count(), 2, 'a fenced block in two of the answers');
      assert.strictEqual(await page.locator('#history-turns .past-meta').innerText(), '太长，只显示了前面一部分');
      assert.strictEqual(await page.locator('#history-turns img, #history-turns script').count(), 0);
      assert.strictEqual(await page.evaluate(function () { return window.__xss; }), undefined);
      assert.ok(turns[18][0].indexOf('<img src=x onerror=') === 0, 'shown as the text it is: ' + turns[18][0]);

      await page.locator('#thread').evaluate(function (t) { t.scrollTop = 0; });
      await page.locator('#history-more').tap();
      await page.waitForFunction(function () { return document.querySelectorAll('#history-turns .past-turn').length === 40; });
      await page.locator('#thread').evaluate(function (t) { t.scrollTop = 0; });
      await page.locator('#history-more').tap();
      await page.waitForFunction(function () { return document.querySelectorAll('#history-turns .past-turn').length === 45; });
      turns = await pastTurns(page);
      assert.deepStrictEqual([turns[0][0], turns[44][0]], ['记录里的第 1 问：store.py 的第 7 行为什么要加锁？', '记录里的第 45 问：store.py 的第 315 行为什么要加锁？'], 'in the record\'s order');
      assert.ok(await page.locator('#history-more').isHidden());
      assert.strictEqual(await page.locator('#history-note').innerText(), 'CLI 的记录到头了。');
      assert.deepStrictEqual((await h.mockState()).history, [{ conversation: 1, before: null }, { conversation: 1, before: '25' }, { conversation: 1, before: '5' }]);
      await h.fitsWidth(page, '#history *');

      await page.evaluate(function () {
        const thread = document.getElementById('thread');
        thread.scrollTop += document.getElementById('history-caption').getBoundingClientRect().top - thread.getBoundingClientRect().top - 420;
      });
      await h.shot(page, 'p3-history-phone-light');
      const grey = await h.colours(page, '#history-turns .past-turn:last-child .past-answer');
      assert.ok(h.contrast(grey.fg, grey.bg) >= 4.5, JSON.stringify(grey));
      await h.noProblems(page);
    });

    await step('older history: a session without a record says so; the Bot away says why and the button stays; none is offered without a session, nor in the notices', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, '试试新命令');
      await page.locator('#history-more').waitFor();
      await page.locator('#history-more').tap();
      await page.waitForFunction(function () { return document.getElementById('history-note').textContent === 'CLI 那边没有更早的记录。'; });
      assert.ok(await page.locator('#history-more').isHidden() && await page.locator('#history-caption').isHidden());
      await page.locator('#back-button').tap();

      await h.openConv(page, '周报数据核对');
      await page.locator('#history-more').waitFor();
      h.expectStatus(/status of 502/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#bot-bar').waitFor();
      await page.locator('#history-more').tap();
      await page.waitForFunction(function () { return /没读到/.test(document.getElementById('history-note').textContent); });
      assert.strictEqual(await page.locator('#history-note').innerText(), '没读到：Bot 没有连上，请稍后再试');
      assert.ok(await page.locator('#history-more').isEnabled());
      await mock('/__mock/set', { bot_away: false });
      await page.locator('#bot-bar').waitFor({ state: 'hidden' });
      await page.locator('#history-more').tap();
      await page.waitForFunction(function () { return document.querySelectorAll('#history-turns .past-turn').length === 3; });
      assert.strictEqual(await page.locator('#history-note').innerText(), 'CLI 的记录到头了。');
      await page.locator('#back-button').tap();

      await makeUnbound(page, '没有会话的');
      await h.openConv(page, '没有会话的');
      await page.locator('#unbound').waitFor();
      assert.ok(await page.locator('#history').isHidden());
      await page.locator('#back-button').tap();
      await h.openConv(page, '通知');
      await page.waitForTimeout(300);
      assert.ok(await page.locator('#history').isHidden());
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);
    await step('usage: the owner\'s, from the menu; a reading that is still on its way says so and is asked for once more by itself; then the Bot\'s text with when it was read', async function () {
      await mock('/__mock/set', { usage_pending: 1 });
      await page.locator('#menu-button').tap();
      assert.strictEqual(await page.locator('#menu-usage').innerText(), '用量');
      await page.locator('#menu-usage').tap();
      await page.locator('#usage-layer').waitFor();
      assert.ok(await page.locator('#menu').isHidden());
      await page.waitForFunction(function () { return document.getElementById('usage-note').textContent === '正在读取…'; });
      for (let i = 0; i < 40 && (await h.mockState()).usage < 1; i++) await page.waitForTimeout(50);
      assert.ok(await page.locator('#usage-refresh').isDisabled(), 'nothing to press while it asks by itself');
      await page.locator('#usage-body table').waitFor({ timeout: 10000 });
      assert.strictEqual((await h.mockState()).usage, 2, 'asked again once, without a tap');
      assert.strictEqual(await page.locator('#usage-note').innerText(), '读取于 14:30');
      assert.deepStrictEqual(await page.locator('#usage-body th').allInnerTexts(), ['账号', '5 小时窗口', '每周窗口', '重置']);
      assert.strictEqual(await page.locator('#usage-body tbody tr').count(), 4);
      await h.settled(page);
      await h.fitsWidth(page, '#usage-layer *');
      await h.shot(page, 'p3-usage-phone-light');


      await mock('/__mock/set', { usage_pending: 2 });
      await page.locator('#usage-refresh').tap();
      await page.waitForFunction(function () { return document.getElementById('usage-note').textContent === '正在读取新的，下面是上一次读到的（14:20）。'; }, null, { timeout: 10000 });
      assert.strictEqual(await page.locator('#usage-body tbody tr').count(), 4);
      await page.waitForFunction(function () { return document.getElementById('usage-note').textContent === '读取于 14:30'; }, null, { timeout: 20000 });
      assert.strictEqual((await h.mockState()).usage, 5);
      assert.ok(await page.locator('#usage-refresh').isEnabled());

      h.expectStatus(/status of 502/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#usage-refresh').tap();
      await page.waitForFunction(function () { return /没读到/.test(document.getElementById('usage-note').textContent); });
      assert.strictEqual(await page.locator('#usage-note').innerText(), '没读到：Bot 没有连上，请稍后再试');
      await mock('/__mock/set', { bot_away: false });
      await page.goBack();
      await page.locator('#usage-layer').waitFor({ state: 'hidden' });

      await mock('/__mock/set', { member: true });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.locator('#menu-button').tap();
      await page.locator('#menu').waitFor();
      assert.ok(await page.locator('#menu-usage').isHidden());
      await page.locator('#menu-close').tap();
      await mock('/__mock/set', { member: false });
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });

    await step('this device\'s login: from 14 days before its end a calm bar says how long is left and takes a code, which moves the end; a wrong code in the login module\'s words', async function () {
      await mock('/__mock/set', { session_days: 40 });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      for (let i = 0; i < 40 && (await h.mockState()).auth_state < 1; i++) await page.waitForTimeout(50);
      await page.waitForTimeout(200);
      assert.ok(await page.locator('#session-bar').isHidden(), 'forty days left: nothing to say');
      await mock('/__mock/set', { session_days: 9.5 });
      await page.reload();
      await page.locator('#session-bar').waitFor();
      assert.strictEqual(await page.locator('#session-bar').innerText(), '这台设备的登录还有 10 天到期，输入一次验证码就延长');
      const bar = await page.evaluate(function () {
        const r = document.getElementById('session-bar').getBoundingClientRect();
        return { top: Math.round(r.top), height: Math.round(r.height), width: Math.round(r.width) };
      });
      assert.ok(bar.top === 0 && bar.height >= 44 && bar.width === 360, JSON.stringify(bar));
      const calm = await h.colours(page, '#session-bar');
      assert.ok(h.contrast(calm.fg, calm.bg) >= 4.5, JSON.stringify(calm));
      await h.fitsWidth(page, '#session-bar');
      await h.shot(page, 'p3-session-bar-phone-light');
      await page.locator('#session-bar').tap();
      await page.locator('#code-layer').waitFor();
      h.expectStatus(/status of 403/);
      await page.fill('#code-input', '000000');
      await page.locator('#code-ok').tap();
      await page.locator('#code-error').waitFor();
      assert.strictEqual(await page.locator('#code-error').innerText(), '验证码不对。连续错 5 次，这台设备会被下线。');
      assert.ok(await page.locator('#session-bar').isVisible());
      await page.fill('#code-input', '123456');
      await page.locator('#code-ok').tap();
      await page.locator('#code-layer').waitFor({ state: 'hidden' });
      await page.locator('#session-bar').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#toast').innerText(), '登录已延长。');
      assert.deepStrictEqual((await h.mockState()).codes, ['000000', '123456']);

      await mock('/__mock/set', { session_days: 0.4 });
      await page.reload();
      await page.locator('#session-bar').waitFor();
      assert.strictEqual(await page.locator('#session-bar').innerText(), '这台设备的登录今天到期，输入一次验证码就延长');
      await page.locator('#session-bar').tap();
      await page.locator('#code-layer').waitFor();
      await page.locator('#code-cancel').tap();
      assert.ok(await page.locator('#session-bar').isVisible());
      page.problems = page.problems.filter(function (p) { return !/status of 403/.test(p); });
      await h.noProblems(page);
    });

    await step('this device\'s login, a login module that does not say the end: worked out from the enrolment and the page\'s own last code; nothing is claimed about an end that is past', async function () {


      await mock('/__mock/set', { session_days: null, device_age_days: 80.5 });
      await page.evaluate(function () { localStorage.removeItem('zcb.console.codeAt'); });
      await page.reload();
      await page.locator('#session-bar').waitFor();
      assert.strictEqual(await page.locator('#session-bar').innerText(), '这台设备的登录还有 10 天到期，输入一次验证码就延长');
      await page.locator('#session-bar').tap();
      await page.fill('#code-input', '123456');
      await page.locator('#code-ok').tap();
      await page.locator('#session-bar').waitFor({ state: 'hidden' });

      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      for (let i = 0; i < 40 && (await h.mockState()).auth_state < 3; i++) await page.waitForTimeout(50);
      await page.waitForTimeout(200);
      assert.ok(await page.locator('#session-bar').isHidden());

      await mock('/__mock/set', { device_age_days: 120 });
      await page.evaluate(function () { localStorage.removeItem('zcb.console.codeAt'); });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.waitForTimeout(400);
      assert.ok(await page.locator('#session-bar').isHidden());
      await mock('/__mock/set', { session_days: 60, device_age_days: 5 });
      await h.noProblems(page);
    });

    await step('a new device: the page says that one was enrolled, at once and in the menu, over the link to the list of devices; its name is text', async function () {
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.waitForFunction(function () { return document.getElementById('conn-bar').hidden; });
      for (let i = 0; i < 40 && (await h.mockState()).streams < 1; i++) await page.waitForTimeout(50);
      assert.ok(await page.locator('#menu-button').evaluate(function (n) { return !n.classList.contains('has-notice'); }));
      await mock('/__mock/device', { name: '办公室的电脑 <b>Chrome</b>' });
      await page.locator('#toast').waitFor();
      assert.strictEqual(await page.locator('#toast').innerText(), '新设备已登记：办公室的电脑 <b>Chrome</b>');
      assert.strictEqual(await page.locator('#toast b').count(), 0);
      assert.ok(await page.locator('#menu-button').evaluate(function (n) { return n.classList.contains('has-notice'); }), 'a mark on the menu\'s button');
      await page.locator('#menu-button').tap();
      await page.locator('#menu-device-new').waitFor();
      assert.strictEqual(await page.locator('#menu-device-new').innerText(), '新设备已登记：办公室的电脑 <b>Chrome</b>');
      const order = await page.evaluate(function () {
        const notice = document.getElementById('menu-device-new').getBoundingClientRect();
        const link = document.getElementById('menu-auth').getBoundingClientRect();
        return [notice.bottom <= link.top + 1, document.getElementById('menu-auth').getAttribute('href'), document.getElementById('menu-auth').textContent];
      });
      assert.deepStrictEqual(order, [true, '/auth/', '设备与登录'], 'the way to the list of devices is right under it');
      assert.ok(await page.locator('#menu-button').evaluate(function (n) { return !n.classList.contains('has-notice'); }), 'seen');
      const warn = await h.colours(page, '#menu-device-new');
      assert.ok(h.contrast(warn.fg, warn.bg) >= 4.5, JSON.stringify(warn));
      await h.fitsWidth(page, '#menu *');
      await h.shot(page, 'p3-device-menu-phone-light');
      await page.locator('#menu-close').tap();
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('older history, usage and the login bar, desktop and dark', async function () {
      await mock('/__mock/set', { session_days: 3 });
      await page.reload();
      await page.locator('#session-bar').waitFor();
      const bar = await h.colours(page, '#session-bar');
      assert.ok(h.contrast(bar.fg, bar.bg) >= 4.5, JSON.stringify(bar));
      await h.openConv(page, '周报数据核对');
      await page.locator('#history-more').waitFor();
      await page.locator('#history-more').click();
      await page.waitForFunction(function () { return document.querySelectorAll('#history-turns .past-turn').length === 3; });
      for (const selector of ['#history-turns .past-answer', '#history-turns .past-user .body', '#history-caption', '#history-note']) {
        const c = await h.colours(page, selector);
        assert.ok(h.contrast(c.fg, c.bg) >= 4.5, selector + ' ' + JSON.stringify(c));
      }
      await h.shot(page, 'p3-history-desktop-dark');
      await page.locator('#menu-button').click();
      await page.locator('#menu-usage').click();
      await page.locator('#usage-body table').waitFor({ timeout: 10000 });
      await h.settled(page);
      const sheet = await page.evaluate(function () {
        const r = document.querySelector('#usage-layer .sheet').getBoundingClientRect();
        return [Math.round(r.width) <= 620, r.left > 200];
      });
      assert.deepStrictEqual(sheet, [true, true], 'a box in the middle');
      await h.shot(page, 'p3-usage-desktop-dark');
      await page.keyboard.press('Escape');
      await page.locator('#usage-layer').waitFor({ state: 'hidden' });
      await mock('/__mock/set', { session_days: 60 });
      await h.noProblems(page);
    });
    await context.close();

    await step('a sheet longer than the screen: outside its round corners the page behind is seen, phone and desktop', async function () {
      for (const make of [h.phone, h.desktop]) {
        const short = await make(browser, make === h.phone ? { viewport: { width: 360, height: 640 } } : { viewport: { width: 1280, height: 480 } });
        const view = await h.start(short);
        await view.locator('#new-button').click();
        await view.locator('#new-dirs .dir-row').first().waitFor();
        await view.fill('#new-cwd', '/srv/projects/harbor-api');
        await view.locator('#new-model-field').waitFor();
        await h.settled(view);
        const picture = (await view.screenshot()).toString('base64');
        const seen = await view.evaluate(async function (data) {
          const sheet = document.getElementById('new-form');
          const box = sheet.getBoundingClientRect();
          const image = new Image();
          image.src = 'data:image/png;base64,' + data;
          await image.decode();
          const canvas = document.createElement('canvas');
          canvas.width = image.width;
          canvas.height = image.height;
          const context = canvas.getContext('2d');
          context.drawImage(image, 0, 0);
          const scale = image.width / innerWidth;
          const light = function (x, y) { return context.getImageData(Math.round(x * scale), Math.round(y * scale), 1, 1).data[0]; };
          const corners = [light(box.left + 1, box.top + 1), light(box.right - 2, box.top + 1)];
          if (innerWidth > 900) corners.push(light(box.left + 1, box.bottom - 2), light(box.right - 2, box.bottom - 2));
          return { scrolls: sheet.scrollHeight > sheet.clientHeight, corners: corners };
        }, picture);
        assert.ok(seen.scrolls && seen.corners.every(function (value) { return value > 90 && value < 250; }), JSON.stringify(seen));
        await short.close();
      }
    });
  } finally {
    await browser.close();
    server.child.kill('SIGTERM');
  }

  const failed = h.results.filter(function (r) { return !r.ok; });
  console.log('\n' + (h.results.length - failed.length) + ' passed, ' + failed.length + ' failed; screenshots in ' + h.SHOTS);
  process.exitCode = failed.length ? 1 : 0;
}

main().catch(function (err) {
  console.error(err);
  process.exitCode = 1;
});
