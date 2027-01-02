








'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const h = require('./e2e.cjs');

const mock = h.mock;
const step = h.step;
const SHOTS = process.env.ASKS_SHOTS || h.SHOTS;

const TITLE = { one: '发版前检查', three: '订单导出改造', long: '排查登录回调', eight: '选发布窗口', five: '年终清理',
  answered: '已经回答过的', far: '很长的一轮', buried: '卡片在很上面' };

async function shot(page, name) {
  await h.settled(page);
  await page.screenshot({ path: path.join(SHOTS, name + '.png') });
}


async function start(context) {
  const page = await h.start(context);
  const made = (await mock('/__mock/asks', { scene: 'all' })).scenes;
  await h.row(page, TITLE.buried).waitFor();
  return { page: page, made: made };
}



function frames(page) {
  return page.evaluate(function () {
    return new Promise(function (resolve) { requestAnimationFrame(function () { requestAnimationFrame(resolve); }); });
  });
}

async function cardText(what) {
  return (await mock('/__mock/asks', what)).content;
}

async function say(conversation, content, kind) {
  return (await mock('/__mock/say', { conversation: conversation, content: content, kind: kind || '' })).id;
}


function itemsIn(page, selector) {
  return page.evaluate(function (sel) {
    return Array.prototype.map.call(document.querySelectorAll(sel + ' .ask-item'), function (item) {
      return {
        n: Number(item.dataset.n),
        text: item.querySelector('.ask-text').innerText.trim(),
        options: Array.prototype.map.call(item.querySelectorAll('.ask-option'), function (button) {
          return (button.classList.contains('is-chosen') ? '*' : '') + button.dataset.option + (button.disabled ? ' (off)' : '');
        }),
      };
    });
  }, selector);
}


async function panel(page) {
  await h.settled(page);
  return page.evaluate(function () {
    const layer = document.getElementById('asks-layer');
    const sheet = document.getElementById('asks-panel').getBoundingClientRect();
    const visible = function (id) { const node = document.getElementById(id); return !node.hidden && node.getClientRects().length > 0; };
    return {
      open: !layer.hidden && layer.getClientRects().length > 0,
      position: getComputedStyle(layer).position,
      box: { left: Math.round(sheet.left), top: Math.round(sheet.top), right: Math.round(sheet.right), bottom: Math.round(sheet.bottom) },
      page: document.getElementById('asks-tab-said').getAttribute('aria-selected') === 'true' ? 'said' : 'open',
      contexts: Array.prototype.map.call(document.querySelectorAll('#asks-groups .asks-group'), function (group) {
        const body = group.querySelector('.asks-background');
        return body ? body.innerText.trim() : null;
      }),
      where: Array.prototype.map.call(document.querySelectorAll('#asks-groups .asks-where'), function (n) { return n.innerText; }),
      none: visible('asks-none') ? document.getElementById('asks-none').innerText : null,
      answer: visible('asks-answer'),
      send: visible('asks-answer') ? document.getElementById('asks-send').innerText + (document.getElementById('asks-send').disabled ? ' (off)' : '') : null,
      placeholder: document.getElementById('asks-text').getAttribute('placeholder'),
      tabCount: visible('asks-tab-count') ? document.getElementById('asks-tab-count').innerText : null,
      said: Array.prototype.map.call(document.querySelectorAll('#asks-said .said-entry'), function (entry) {
        return entry.querySelector('.said-head').innerText.replace(/\s+/g, ' ').trim() + ' | ' + entry.querySelector('.said-text').innerText.trim().slice(0, 10);
      }),
    };
  });
}


function headCount(page) {
  return page.evaluate(function () {
    const button = document.getElementById('asks-button');
    return button.hidden ? null : Number(document.getElementById('asks-button-count').innerText);
  });
}


function threadCards(page) {
  return page.evaluate(function () {
    return Array.prototype.map.call(document.querySelectorAll('#messages .msg-ask, #messages .msg-ask-old'), function (node) {
      if (node.classList.contains('msg-ask-old')) return { id: Number(node.dataset.id), old: node.innerText.trim() };
      return { id: Number(node.dataset.id), open: node.classList.contains('is-open'), count: node.querySelector('.ask-count').innerText,
        more: !node.querySelector('.ask-more').hidden,
        send: node.querySelector('.ask-send').hidden ? null : node.querySelector('.ask-send-button').innerText + (node.querySelector('.ask-send-button').disabled ? ' (off)' : '') };
    });
  });
}

function scrollTop(page) {
  return page.evaluate(function () { return document.getElementById('thread').scrollTop; });
}


function anchor(page) {
  return page.evaluate(function () {
    const top = document.getElementById('thread').getBoundingClientRect().top;
    const nodes = document.getElementById('messages').children;
    for (let i = 0; i < nodes.length; i++) {
      const r = nodes[i].getBoundingClientRect();
      if (r.bottom > top) return { id: nodes[i].dataset.id, top: Math.round(r.top) };
    }
    return null;
  });
}

function sameAnchor(now, before, what) {
  assert.ok(now && before && now.id === before.id && Math.abs(now.top - before.top) <= 2, what + ': ' + JSON.stringify([before, now]));
}

function rowMarks(page) {
  return page.evaluate(function () {
    const marks = {};
    Array.prototype.forEach.call(document.querySelectorAll('#conv-list .conv-row'), function (row) {
      const flag = row.querySelector('.flag-asks');
      if (flag && !flag.hidden) marks[row.querySelector('.conv-name').textContent] = flag.textContent + ' / ' + flag.getAttribute('aria-label');
    });
    return marks;
  });
}

async function sent() {
  return (await h.mockState()).sent;
}


async function revealed(page) {
  await page.locator('#messages .is-revealed').waitFor();
  return page.evaluate(function () {
    const node = document.querySelector('#messages .is-revealed');
    const thread = document.getElementById('thread').getBoundingClientRect();
    const box = node.getBoundingClientRect();
    return { text: node.innerText.trim().slice(0, 12), below: Math.round(box.top - thread.top), inside: box.top >= thread.top && box.top < thread.bottom,
      message: Number(node.closest('.msg').dataset.id) };
  });
}

async function openPanel(page, tap) {
  if (tap) await page.locator('#asks-button').tap();
  else await page.locator('#asks-button').click();
  await page.locator('#asks-layer').waitFor();
}

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  const server = await h.startMock();
  h.setBase('http://127.0.0.1:' + server.port);
  const env = Object.assign({}, process.env);
  if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
  const browser = await h.chromium.launch({ channel: 'chromium', env: env });
  console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);

  try {



    let context = await h.phone(browser);
    let started = await start(context);
    let page = started.page;
    let made = started.made;

    await step('list: a conversation in which something waits carries a ❓ with the number; one that was answered, and every other, none', async function () {
      assert.deepStrictEqual(await rowMarks(page), {
        '发版前检查': '❓1 / 有 1 件事等你处理', '订单导出改造': '❓3 / 有 3 件事等你处理', '排查登录回调': '❓1 / 有 1 件事等你处理',
        '选发布窗口': '❓1 / 有 1 件事等你处理', '年终清理': '❓5 / 有 5 件事等你处理', '很长的一轮': '❓1 / 有 1 件事等你处理',
        '卡片在很上面': '❓1 / 有 1 件事等你处理',
      });
      const rows = await h.listRows(page);
      const three = rows.filter(function (row) { return row.title === TITLE.three; })[0];
      assert.ok(three.busy && three.unread, 'beside busy and unread: ' + JSON.stringify(three));
      await h.fitsWidth(page, '#conv-list .conv-row, #conv-list .conv-row *');
      await shot(page, 'phone-list-marks');
      await h.noProblems(page);
    });

    await step('thread: the card is a card of its own with its option as buttons; the head says how many wait; the turn\'s progress card is still at work', async function () {
      await h.openConv(page, TITLE.one);
      assert.deepStrictEqual(await threadCards(page), [{ id: made.one.ask, open: true, count: '1 件', more: true, send: null }]);
      assert.deepStrictEqual(await itemsIn(page, '#messages'), [{ n: 1, text: '迁移要不要放到今晚低峰再跑？回「今晚跑」或「现在跑」', options: ['今晚跑', '现在跑'] }]);
      assert.strictEqual(await page.locator('#messages .msg-ask .ask-num').isVisible(), false, 'one item needs no number');
      assert.strictEqual(await headCount(page), 1);

      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 1);
      const sizes = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#messages .ask-option, #asks-button'), function (b) {
          return Math.round(b.getBoundingClientRect().height);
        });
      });
      assert.ok(sizes.every(function (height) { return height >= 44; }), 'tap targets ' + sizes);
      await h.settled(page);
      await h.fitsWidth(page, '#conv .bar, #conv .bar *, #messages .msg-ask, #messages .msg-ask *');

      const head = await page.evaluate(function () {
        return { heading: Math.round(document.querySelector('.conv-heading').getBoundingClientRect().right),
          button: Math.round(document.getElementById('asks-button').getBoundingClientRect().left),
          clipped: getComputedStyle(document.querySelector('.conv-heading')).overflowX };
      });
      assert.ok(head.heading <= head.button && head.clipped === 'hidden', JSON.stringify(head));
      await shot(page, 'phone-thread-card-one');
      await h.noProblems(page);
    });

    await step('panel on a phone, one question: what was said with it stands above it, its options under it; the conversation behind stays where it was', async function () {
      const before = await scrollTop(page);
      await openPanel(page, true);
      const now = await panel(page);
      assert.strictEqual(now.open, true);
      assert.strictEqual(now.position, 'absolute');
      assert.deepStrictEqual(now.contexts, ['测试全过（212 项）。迁移 0042_add_region 会给 orders 表加一列并回填：表里现在有 380 万行，回填大约要 6 分钟，这段时间里这张表的写入会变慢。\n\n变更说明按提交记录写好了，在 CHANGELOG.md 的 2.4.0 一节。']);
      assert.deepStrictEqual(await itemsIn(page, '#asks-groups'), [{ n: 1, text: '迁移要不要放到今晚低峰再跑？回「今晚跑」或「现在跑」', options: ['今晚跑', '现在跑'] }]);
      assert.deepStrictEqual(now.where, ['进度第 5 条 · 14:29']);
      assert.deepStrictEqual([now.answer, now.send, now.placeholder, now.tabCount], [true, '发送 (off)', '或者直接写回答', '1']);

      assert.deepStrictEqual([now.box.left, now.box.right, now.box.bottom], [0, 360, 780]);
      assert.ok(now.box.top >= 52 && now.box.top < 520, 'top ' + now.box.top);

      const order = await page.evaluate(function () {
        const y = function (sel) { return Math.round(document.querySelector(sel).getBoundingClientRect().top); };
        return [y('#asks-groups .asks-context'), y('#asks-groups .ask-text'), y('#asks-groups .ask-option'), y('#asks-groups .asks-jump'), y('#asks-answer')];
      });
      assert.deepStrictEqual(order.slice().sort(function (a, b) { return a - b; }), order, 'order ' + order);
      assert.strictEqual(await scrollTop(page), before, 'the thread behind did not move');
      assert.strictEqual(await page.locator('#asks-button').getAttribute('aria-expanded'), 'true');
      assert.strictEqual(await page.evaluate(function () { return document.activeElement === document.getElementById('asks-text'); }), false,
        'opening does not bring the keyboard up');
      await h.fitsWidth(page, '#asks-panel, #asks-panel *');
      await shot(page, 'phone-panel-one-question');
      await h.noProblems(page);
    });

    await step('panel on a phone: closed by its ✕, by a tap beside it, by a step back and by Escape; the conversation is where it was every time', async function () {
      const before = await scrollTop(page);
      await page.locator('#asks-close').tap();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#asks-button').getAttribute('aria-expanded'), 'false');
      await openPanel(page, true);
      await page.touchscreen.tap(180, 24);
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await openPanel(page, true);
      await page.goBack();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#conv-title').innerText(), TITLE.one, 'a step back closed the sheet, not the conversation');
      assert.ok(await page.locator('#conv').isVisible());
      await openPanel(page, true);
      await page.keyboard.press('Escape');
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      assert.strictEqual(await scrollTop(page), before);
      assert.strictEqual(await headCount(page), 1, 'closing answers nothing');
      await h.noProblems(page);
    });

    await step('answering, one item: a tap on its option sends it, numbered ("1. 今晚跑"), as the person\'s message; the count falls with the service\'s word and the card is at rest', async function () {
      await openPanel(page, true);
      await page.locator('#asks-groups .ask-option', { hasText: '今晚跑' }).tap();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg-me', { hasText: '今晚跑' }).waitFor();
      await page.waitForFunction(function () { return document.getElementById('asks-button').hidden; });
      assert.deepStrictEqual((await sent()).slice(-1), ['1. 今晚跑']);
      assert.deepStrictEqual(await threadCards(page), [{ id: made.one.ask, open: false, count: '1 件', more: false, send: null }]);
      assert.deepStrictEqual((await itemsIn(page, '#messages'))[0].options, ['今晚跑 (off)', '现在跑 (off)']);
      await page.waitForFunction(function () { return !document.querySelector('#messages .msg-pending'); });
      assert.strictEqual(await page.locator('#messages .msg-me', { hasText: '今晚跑' }).count(), 1, 'sent once');
      await shot(page, 'phone-thread-card-answered');
      await page.locator('#back-button').tap();
      await page.waitForFunction(function (title) {
        const rows = document.querySelectorAll('#conv-list .conv-row');
        for (let i = 0; i < rows.length; i++) {
          if (rows[i].querySelector('.conv-name').textContent === title) {
            const flag = rows[i].querySelector('.flag-asks');
            return !flag || flag.hidden;
          }
        }
        return false;
      }, TITLE.one);
      assert.strictEqual(Object.keys(await rowMarks(page)).indexOf(TITLE.one), -1, 'the list\'s mark went with it');
      await h.noProblems(page);
    });

    await step('panel on a phone, three questions: two said in one breath stand under what was said with them once; taps choose, a second tap takes back', async function () {
      await h.openConv(page, TITLE.three);
      assert.deepStrictEqual(await threadCards(page), [{ id: made.three.ask, open: true, count: '3 件', more: true, send: '发送回答 (off)' }]);
      assert.strictEqual(await page.locator('#messages .msg-ask .ask-num').first().isVisible(), true, 'several items are numbered');
      await shot(page, 'phone-thread-card-three');
      await openPanel(page, true);
      let now = await panel(page);
      assert.strictEqual(now.contexts.length, 2);
      assert.ok(/^看完了导出模块，动手前有两件事要你定。[\s\S]*另外，旧接口 \/export\/all 还有两个脚本在调用。$/.test(now.contexts[0]), now.contexts[0]);
      assert.ok(now.contexts[0].indexOf('导出格式用哪种') < 0, 'the questions are not said twice');
      assert.strictEqual(now.contexts[1], '分批读取写好了，本地 50 万行用时 41 秒。');
      assert.deepStrictEqual(now.where, ['进度第 4 条 · 14:28', '进度第 7 条 · 14:28']);
      assert.deepStrictEqual(await itemsIn(page, '#asks-groups'), [
        { n: 1, text: '导出格式用哪种？', options: ['只出 CSV', '只出 XLSX', '两种都出'] },
        { n: 2, text: '旧接口要不要保留一个版本？回「保留」或「直接删」', options: ['保留', '直接删'] },
        { n: 3, text: '定时任务里那一份要一起改吗？要改的话，请告诉我它在哪台机器上。', options: [] },
      ]);
      assert.deepStrictEqual([now.send, now.tabCount], ['发送回答 (off)', '3']);
      await page.locator('#asks-groups .ask-option', { hasText: '只出 CSV' }).tap();
      await page.locator('#asks-groups .ask-option', { hasText: '直接删' }).tap();
      assert.deepStrictEqual((await itemsIn(page, '#asks-groups')).map(function (item) { return item.options; }),
        [['*只出 CSV', '只出 XLSX', '两种都出'], ['保留', '*直接删'], []]);
      assert.deepStrictEqual(await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#asks-groups .ask-option'), function (b) { return b.getAttribute('aria-pressed'); });
      }), ['true', 'false', 'false', 'false', 'true']);
      now = await panel(page);
      assert.strictEqual(now.send, '发送回答（已选 2 件）');
      assert.deepStrictEqual((await sent()).slice(-1), ['1. 今晚跑'], 'a tap on a card with several items sends nothing');

      assert.strictEqual(await page.evaluate(function () {
        return getComputedStyle(document.querySelector('#asks-groups .ask-option.is-chosen .ask-option-text'), '::before').content;
      }), '"✓\u00a0"');
      await h.fitsWidth(page, '#asks-panel, #asks-panel *');
      await page.evaluate(function () { document.getElementById('asks-page-open').scrollTop = 0; });
      await shot(page, 'phone-panel-three-questions');
      await page.evaluate(function () { const pane = document.getElementById('asks-page-open'); pane.scrollTop = pane.scrollHeight; });
      await shot(page, 'phone-panel-three-questions-end');

      await page.locator('#asks-groups .ask-option', { hasText: '只出 CSV' }).tap();
      assert.strictEqual((await panel(page)).send, '发送回答（已选 1 件）');
      await page.locator('#asks-groups .ask-option', { hasText: '只出 XLSX' }).tap();
      await page.locator('#asks-groups .ask-option', { hasText: '两种都出' }).tap();
      assert.deepStrictEqual((await itemsIn(page, '#asks-groups'))[0].options, ['只出 CSV', '只出 XLSX', '*两种都出']);
      await h.noProblems(page);
    });

    await step('answering, several items: the card in the thread shows the same choices; one button sends them together, one line each, with what was written besides', async function () {
      await page.locator('#asks-close').tap();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      assert.deepStrictEqual((await itemsIn(page, '#messages')).map(function (item) { return item.options; }),
        [['只出 CSV', '只出 XLSX', '*两种都出'], ['保留', '*直接删'], []]);
      assert.strictEqual((await threadCards(page))[0].send, '发送回答（已选 2 件）');
      await page.locator('#messages .ask-more').tap();
      await page.locator('#asks-layer').waitFor();
      await page.locator('#asks-text').fill('第三个在 worker-2 上，一起改');
      await page.locator('#asks-send').tap();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await page.waitForFunction(function () { return document.getElementById('asks-button').hidden; });
      assert.deepStrictEqual((await sent()).slice(-1), ['1. 两种都出\n2. 直接删\n第三个在 worker-2 上，一起改']);
      assert.strictEqual(await page.locator('#asks-text').inputValue(), '');
      assert.deepStrictEqual(await threadCards(page), [{ id: made.three.ask, open: false, count: '3 件', more: false, send: null }]);
      assert.ok((await itemsIn(page, '#messages')).every(function (item) {
        return item.options.every(function (option) { return / \(off\)$/.test(option) && option[0] !== '*'; });
      }), 'at rest, nothing marked');
      await h.noProblems(page);
    });

    await step('answering from the card in the thread: taps choose there too, and its own button sends the lines', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.five);
      assert.strictEqual(await headCount(page), 5);
      const card = page.locator('#messages .msg-ask');
      await card.locator('.ask-item[data-n="1"] .ask-option', { hasText: '删' }).tap();
      await card.locator('.ask-item[data-n="3"] .ask-option', { hasText: '全删' }).tap();
      await card.locator('.ask-item[data-n="4"] .ask-option', { hasText: '不动' }).tap();
      assert.strictEqual((await threadCards(page))[0].send, '发送回答（已选 3 件）');
      await shot(page, 'phone-thread-card-five');
      await page.locator('#messages .ask-send-button').tap();
      await page.waitForFunction(function () { return document.getElementById('asks-button').hidden; });
      assert.deepStrictEqual((await sent()).slice(-1), ['1. 删\n3. 全删\n4. 不动']);


      const bubble = page.locator('#messages .msg-me', { hasText: '全删' }).last();
      assert.deepStrictEqual(await bubble.locator('li').evaluateAll(function (items) {
        return items.map(function (li) { return [li.value, li.textContent.trim()]; });
      }), [[1, '删'], [3, '全删'], [4, '不动']]);
      await page.locator('#thread').evaluate(function (t) { t.scrollTop = t.scrollHeight; });
      await shot(page, 'phone-answer-sent-lines');
      await h.noProblems(page);
    });
    await context.close();


    context = await h.phone(browser);
    started = await start(context);
    page = started.page;
    made = started.made;

    await step('jump to where it was said: the sheet closes, the thread goes to the entry on the progress card and marks it for a moment', async function () {
      await h.openConv(page, TITLE.one);
      await openPanel(page, true);
      await page.locator('#asks-groups .asks-jump').tap();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      const at = await revealed(page);
      assert.deepStrictEqual([at.text.slice(0, 5), at.message, at.inside], ['5. 进度', made.one.progress, true]);

      assert.ok(at.below >= 0 && (at.below <= 40 || await h.atBottom(page)), 'near the thread\'s top: ' + at.below);
      await page.waitForFunction(function () { return !document.querySelector('#messages .is-revealed'); }, null, { timeout: 6000 });
      assert.strictEqual(await headCount(page), 1, 'looking is no answer');
      await h.noProblems(page);
    });

    await step('jump to a place that is not loaded: older pages are fetched until it is', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.far);
      assert.strictEqual(await page.locator('#messages .msg-card').count(), 0, 'the turn\'s progress card is further up than the first page');
      await openPanel(page, true);
      assert.deepStrictEqual((await panel(page)).contexts, ['先把 120 张图过一遍。'], 'the service gives what was said whatever the page has loaded');
      await page.locator('#asks-groups .asks-jump').tap();
      const at = await revealed(page);
      assert.deepStrictEqual([at.text.slice(0, 5), at.message, at.inside], ['2. 进度', made.far.progress, true]);
      await h.noProblems(page);
    });

    await step('something waits but its card is further up than what is loaded: the head still counts it, the panel says where it is, and shows it once it is loaded', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.buried);
      assert.strictEqual(await headCount(page), 1);
      assert.strictEqual(await page.locator('#messages .msg-ask').count(), 0);
      await openPanel(page, true);
      let now = await panel(page);
      assert.deepStrictEqual([now.none, now.answer], ['等你处理的那张卡片不在已加载的消息里，回到会话往上翻或回到最新可以看到。', false]);
      await page.locator('#asks-close').tap();
      await page.evaluate(function () { document.getElementById('thread').scrollTop = 0; });
      await page.locator('#messages .msg-ask').waitFor();
      await openPanel(page, true);
      now = await panel(page);
      assert.deepStrictEqual([now.none, now.answer, now.contexts], [null, true, [null]]);
      assert.deepStrictEqual((await itemsIn(page, '#asks-groups'))[0].options, ['重试', '不重试']);

      await page.locator('#asks-groups .asks-jump').tap();
      assert.strictEqual((await revealed(page)).message, made.buried.ask);
      await h.noProblems(page);
    });

    await step('the second page: what the newest turn said, in order and unfolded, each with its way back', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.three);
      await openPanel(page, true);
      await page.locator('#asks-tab-said').tap();
      const now = await panel(page);
      assert.deepStrictEqual([now.page, now.answer], ['said', false]);
      assert.deepStrictEqual(now.said, ['第 1 条 状态 跳到原处 | 已交给 Codex。', '第 4 条 跳到原处 | 看完了导出模块，动手', '第 7 条 跳到原处 | 分批读取写好了，本地']);

      const fourth = await page.locator('#asks-said .said-entry').nth(1).innerText();
      assert.ok(fourth.indexOf('❓ 导出格式用哪种？') > 0 && fourth.indexOf('只出 XLSX') > 0 && fourth.indexOf('Read') < 0, fourth);
      assert.ok(await page.evaluate(function () {
        const pane = document.getElementById('asks-page-said');
        return pane.scrollHeight - pane.scrollTop - pane.clientHeight < 2;
      }), 'it opens at its end: what was said last');
      await h.fitsWidth(page, '#asks-panel, #asks-panel *');
      await shot(page, 'phone-panel-said');
      await page.locator('#asks-said .said-entry').nth(1).locator('.asks-jump').tap();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      const at = await revealed(page);
      assert.deepStrictEqual([at.text.slice(0, 5), at.message], ['4. 进度', made.three.progress]);

      await openPanel(page, true);
      assert.strictEqual((await panel(page)).page, 'open', 'the head\'s button opens what waits');
      await page.locator('#asks-close').tap();
      await h.noProblems(page);
    });

    await step('a long text of what was said: the question and its options are in view when the panel opens, the text\'s end right above them', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.long);
      await openPanel(page, true);
      await h.settled(page);
      const view = await page.evaluate(function () {
        const pane = document.getElementById('asks-page-open');
        const box = pane.getBoundingClientRect();
        const item = document.querySelector('#asks-groups .ask-item').getBoundingClientRect();
        const context = document.querySelector('#asks-groups .asks-context').getBoundingClientRect();
        return { scrolled: pane.scrollTop > 0, itemIn: item.top >= box.top && item.bottom <= box.bottom + 1,
          contextAbove: context.top < box.top, table: !!document.querySelector('#asks-groups .asks-background table'),
          code: !!document.querySelector('#asks-groups .asks-background pre') };
      });
      assert.deepStrictEqual(view, { scrolled: true, itemIn: true, contextAbove: true, table: true, code: true });
      await h.fitsWidth(page, '#asks-panel, #asks-panel *');
      await shot(page, 'phone-panel-long-background');
      await page.evaluate(function () { document.getElementById('asks-page-open').scrollTop = 0; });
      await shot(page, 'phone-panel-long-background-top');
      await page.locator('#asks-close').tap();
      await h.noProblems(page);
    });

    await step('eight options, some of them long: one under the other, each a full tap target, nothing wider than the screen', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.eight);
      await shot(page, 'phone-thread-card-eight');
      await openPanel(page, true);
      await h.settled(page);
      const buttons = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#asks-groups .ask-option'), function (b) {
          const r = b.getBoundingClientRect();
          return { left: Math.round(r.left), width: Math.round(r.width), height: Math.round(r.height) };
        });
      });
      assert.strictEqual(buttons.length, 8);
      assert.ok(buttons.every(function (b) { return b.height >= 44 && b.left === buttons[0].left && b.width === buttons[0].width; }), JSON.stringify(buttons));
      await h.fitsWidth(page, '#asks-panel, #asks-panel *');
      await shot(page, 'phone-panel-eight-options');
      await page.evaluate(function () { const pane = document.getElementById('asks-page-open'); pane.scrollTop = pane.scrollHeight; });
      await shot(page, 'phone-panel-eight-options-end');
      await page.locator('#asks-close').tap();
      await h.noProblems(page);
    });

    await step('five items on a phone', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.five);
      await openPanel(page, true);
      assert.strictEqual((await itemsIn(page, '#asks-groups')).length, 5);
      assert.strictEqual((await panel(page)).contexts.length, 1, 'five items of one entry: what was said with them stands once');
      await h.fitsWidth(page, '#asks-panel, #asks-panel *');
      await page.evaluate(function () { document.getElementById('asks-page-open').scrollTop = 0; });
      await shot(page, 'phone-panel-five-questions');
      await page.evaluate(function () { const pane = document.getElementById('asks-page-open'); pane.scrollTop = pane.scrollHeight; });
      await shot(page, 'phone-panel-five-questions-end');

      await page.locator('#asks-close').tap();
      await h.noProblems(page);
    });

    await step('a card that was answered before the page saw it is a record: at rest, no button in the head', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.answered);
      assert.strictEqual(await headCount(page), null);
      assert.deepStrictEqual(await threadCards(page), [{ id: made.answered.ask, open: false, count: '1 件', more: false, send: null }]);
      assert.deepStrictEqual((await itemsIn(page, '#messages'))[0].options, ['建 (off)', '不用 (off)']);
      await h.noProblems(page);
    });
    await context.close();


    context = await h.phone(browser);
    started = await start(context);
    page = started.page;

    await step('a card arrives while the conversation is open; what was said with it arrives later, with an update that changes only the card', async function () {
      await h.openConv(page, '试试新命令');
      assert.strictEqual(await headCount(page), null);
      const first = await say(4, await cardText({ ask: { items: [['❓ 先定目录：用哪个？\n- 用现成的 sandbox 目录\n- 新建一个', '进度第 2 条 · 14:30']], ref: 'f00d' } }));
      await page.locator('#messages .msg-ask.is-open').waitFor();
      assert.strictEqual(await headCount(page), 1);
      await openPanel(page, true);
      assert.deepStrictEqual((await panel(page)).contexts, [null], 'the Bot writes the entry onto the progress card seconds later');

      const turn = await say(4, await cardText({ progress: { entries: [['状态', '已交给 Claude Code。'], ['进度', '这个目录是空的，放哪里都行，但放进 sandbox 的话下次清理会被删。\n\n❓ 先定目录：用哪个？\n- 用现成的 sandbox 目录\n- 新建一个']], ref: 'f00d' } }), 'progress');
      await page.waitForFunction(function () { return !!document.querySelector('#asks-groups .asks-background'); });
      assert.deepStrictEqual((await panel(page)).contexts, ['这个目录是空的，放哪里都行，但放进 sandbox 的话下次清理会被删。']);
      assert.deepStrictEqual((await itemsIn(page, '#asks-groups'))[0].options, ['用现成的 sandbox 目录', '新建一个']);
      await page.locator('#asks-groups .asks-jump').tap();
      assert.strictEqual((await revealed(page)).message, turn, 'and the way back leads to the progress card now');
      assert.deepStrictEqual((await threadCards(page)).map(function (card) { return [card.id, card.open]; }), [[first, true]]);
      await h.noProblems(page);
    });

    await step('the Bot posts the card again with one more item: the older copy becomes one quiet line, the choice made on it stays with its item', async function () {

      const items = [['❓ 先定目录：用哪个？\n- 用现成的 sandbox 目录\n- 新建一个', '进度第 2 条 · 14:30'], ['❓ 要不要先建 `README.md`？回「建」或「不用」', '进度第 2 条 · 14:30']];
      const old = (await threadCards(page))[0].id;
      const second = await say(4, await cardText({ ask: { items: items, ref: 'f00d' } }));
      await mock('/__mock/edit', { id: old, content: await cardText({ pointer: 2 }) });
      await page.waitForFunction(function (id) {
        const node = document.querySelector('#messages .msg[data-id="' + id + '"]');
        return node && node.classList.contains('msg-ask-old');
      }, old);
      assert.deepStrictEqual(await threadCards(page), [
        { id: old, old: '这张「待你处理」换成了下面更新的一张' },
        { id: second, open: true, count: '2 件', more: true, send: '发送回答 (off)' },
      ]);
      assert.strictEqual(await headCount(page), 2);

      await page.locator('#messages .msg-ask-old').evaluate(function (node) { node.scrollIntoView({ block: 'center' }); });
      await shot(page, 'phone-thread-older-copy-line');
      await page.locator('#thread').evaluate(function (t) { t.scrollTop = t.scrollHeight; });
      await page.locator('#messages .msg-ask .ask-item[data-n="1"] .ask-option', { hasText: '新建一个' }).tap();
      await shot(page, 'phone-thread-card-posted-again');
      const third = await say(4, await cardText({ ask: { items: items.concat([['❓ 第三件：现在就开始吗？', '14:31']]), ref: 'f00d' } }));
      await mock('/__mock/edit', { id: second, content: await cardText({ pointer: 3 }) });
      await page.waitForFunction(function (id) {
        const node = document.querySelector('#messages .msg[data-id="' + id + '"]');
        return node && node.classList.contains('is-open');
      }, third);
      assert.strictEqual(await headCount(page), 3);
      assert.deepStrictEqual((await itemsIn(page, '#messages')).map(function (item) { return item.options; }),
        [['用现成的 sandbox 目录', '*新建一个'], ['建', '不用'], []]);
      assert.strictEqual((await threadCards(page)).filter(function (card) { return card.open; }).length, 1, 'one card waits, the newest');
      await h.noProblems(page);
    });

    await step('Stop answers nothing: the count stays; the person\'s message is what clears it', async function () {
      await mock('/__mock/conversation', { id: 4, busy: true });
      await page.locator('#stop-button').waitFor();
      await page.locator('#stop-button').tap();
      await page.locator('#messages .msg-action').last().waitFor();
      assert.strictEqual(await headCount(page), 3);
      assert.strictEqual((await threadCards(page)).filter(function (card) { return card.open; }).length, 1);
      await page.locator('#text').fill('都先放一放');
      await page.locator('#send-button').tap();
      await page.waitForFunction(function () { return document.getElementById('asks-button').hidden; });
      assert.strictEqual((await threadCards(page)).filter(function (card) { return card.open; }).length, 0);
      await h.noProblems(page);
    });

    await step('an answer the server refuses for good comes back to the input, and the buttons work again', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, TITLE.three);
      await mock('/__mock/set', { member: true });
      await openPanel(page, true);
      h.expectStatus(/403/);
      await page.locator('#asks-text').fill('/bot restart');
      await page.locator('#asks-send').tap();
      await page.locator('#toast').waitFor();
      await page.waitForFunction(function () { return document.getElementById('text').value === '/bot restart'; });
      assert.strictEqual(await headCount(page), 3, 'nothing was answered');
      assert.ok((await itemsIn(page, '#messages')).every(function (item) {
        return item.options.every(function (option) { return !/ \(off\)$/.test(option); });
      }), 'the buttons are not left at rest');
      await mock('/__mock/set', { member: false });
      page.problems = page.problems.filter(function (p) { return !/status of 403/.test(p); });
      await h.noProblems(page);
    });
    await context.close();


    context = await h.phone(browser, { colorScheme: 'dark' });
    started = await start(context);
    page = started.page;

    await step('dark, on a phone: the card, the panel with one question and with choices made; every text readable', async function () {
      await h.openConv(page, TITLE.one);
      await shot(page, 'phone-thread-card-one-dark');
      await openPanel(page, true);
      for (const selector of ['#asks-groups .ask-text', '#asks-groups .ask-option', '#asks-groups .asks-background', '#asks-groups .asks-context-name',
        '#asks-groups .asks-where', '#asks-groups .asks-jump', '#asks-tab-open', '#asks-tab-said', '#asks-button .asks-pill', '#asks-tab-count']) {
        const c = await h.colours(page, selector);
        assert.ok(h.contrast(c.fg, c.bg) >= 4.5, selector + ' ' + JSON.stringify(c) + ' ' + h.contrast(c.fg, c.bg).toFixed(2));
      }
      await shot(page, 'phone-panel-one-question-dark');
      await page.locator('#asks-close').tap();
      await page.locator('#back-button').tap();
      assert.ok(h.contrast.apply(null, Object.values(await h.colours(page, '#conv-list .flag-asks'))) >= 4.5);
      await shot(page, 'phone-list-marks-dark');
      await h.openConv(page, TITLE.three);
      await openPanel(page, true);
      await page.locator('#asks-groups .ask-option', { hasText: '只出 CSV' }).tap();
      await page.locator('#asks-groups .ask-option', { hasText: '直接删' }).tap();
      const chosen = await h.colours(page, '#asks-groups .ask-option.is-chosen .ask-option-text');
      assert.ok(h.contrast(chosen.fg, chosen.bg) >= 4.5, JSON.stringify(chosen));
      await page.evaluate(function () { document.getElementById('asks-page-open').scrollTop = 0; });
      await shot(page, 'phone-panel-three-questions-dark');
      await page.locator('#asks-tab-said').tap();
      const said = await h.colours(page, '#asks-said .said-n');
      assert.ok(h.contrast(said.fg, said.bg) >= 4.5, JSON.stringify(said));
      await shot(page, 'phone-panel-said-dark');
      await h.noProblems(page);
    });
    await context.close();

    await step('light, on a phone: the same texts are readable', async function () {
      context = await h.phone(browser);
      started = await start(context);
      page = started.page;
      await h.openConv(page, TITLE.three);
      await openPanel(page, true);
      await page.locator('#asks-groups .ask-option', { hasText: '只出 CSV' }).tap();
      for (const selector of ['#asks-groups .ask-text', '#asks-groups .ask-option', '#asks-groups .asks-background', '#asks-groups .asks-context-name',
        '#asks-groups .asks-where', '#asks-groups .asks-jump', '#asks-tab-open', '#asks-tab-said', '#asks-button .asks-pill', '#asks-tab-count',
        '#asks-groups .ask-option.is-chosen .ask-option-text', '#asks-groups .ask-num']) {
        const c = await h.colours(page, selector);
        assert.ok(h.contrast(c.fg, c.bg) >= 4.5, selector + ' ' + JSON.stringify(c) + ' ' + h.contrast(c.fg, c.bg).toFixed(2));
      }
      await h.noProblems(page);
      await context.close();
    });




    context = await h.desktop(browser);
    started = await start(context);
    page = started.page;
    made = started.made;

    await step('wide: the panel is a column beside the conversation; the conversation stays usable and keeps what is being read where it is', async function () {

      await h.openConv(page, '重构上传模块');
      await say(1, await cardText({ ask: { items: [['❓ 方案里的第三步要不要拆成两次合入？回「拆」或「不拆」', '14:30']], ref: 'b0b0' } }));
      await page.locator('#asks-button').waitFor();
      await page.evaluate(function () { const t = document.getElementById('thread'); t.scrollTop = Math.round(t.scrollHeight / 2); });
      await page.waitForTimeout(200);
      const before = await anchor(page);
      const length = await page.evaluate(function () { return history.length; });
      const width = await page.evaluate(function () { return Math.round(document.getElementById('conv-pane').getBoundingClientRect().width); });
      await openPanel(page, false);
      const now = await panel(page);
      assert.deepStrictEqual([now.open, now.position], [true, 'static']);
      const boxes = await page.evaluate(function () {
        const r = function (id) { const b = document.getElementById(id).getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right), Math.round(b.top), Math.round(b.bottom)]; };
        return { list: r('list-pane'), conv: r('conv-pane'), panel: r('asks-layer'), shell: r('shell') };
      });
      assert.strictEqual(boxes.conv[1], boxes.panel[0], 'beside the conversation: ' + JSON.stringify(boxes));
      assert.deepStrictEqual([boxes.panel[1], boxes.panel[2], boxes.panel[3]], [1280, boxes.shell[2], boxes.shell[3]]);
      assert.ok(boxes.panel[1] - boxes.panel[0] >= 340 && boxes.conv[1] - boxes.conv[0] >= 400 && boxes.conv[1] - boxes.conv[0] < width, JSON.stringify(boxes));
      sameAnchor(await anchor(page), before, 'what was being read is where it was');
      assert.strictEqual(await page.evaluate(function () { return history.length; }), length, 'a column is no layer: no step back was put in its way');

      await page.locator('#text').click();
      await page.keyboard.press('Escape');
      assert.strictEqual((await panel(page)).open, true);
      await page.locator('#asks-close').click();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      sameAnchor(await anchor(page), before, 'and again after it closed');
      await h.noProblems(page);
    });

    await step('wide, three questions: choosing in the column, jumping keeps it open, the head\'s button opens and closes it, Escape inside it closes it', async function () {
      await h.openConv(page, TITLE.three);
      await openPanel(page, false);
      await page.locator('#asks-groups .ask-option', { hasText: '只出 XLSX' }).click();
      await page.locator('#asks-groups .ask-option', { hasText: '保留' }).click();
      assert.deepStrictEqual((await itemsIn(page, '#messages')).map(function (item) { return item.options; }),
        [['只出 CSV', '*只出 XLSX', '两种都出'], ['*保留', '直接删'], []], 'the card in the thread beside it shows the same');
      await h.fitsWidth(page, '#asks-panel, #asks-panel *, #conv-pane, #messages .msg');
      await shot(page, 'wide-panel-three-questions');
      await page.locator('#asks-groups .asks-jump').first().click();
      const at = await revealed(page);
      assert.deepStrictEqual([at.text.slice(0, 5), at.message], ['4. 进度', made.three.progress]);
      assert.strictEqual((await panel(page)).open, true, 'the column stays');
      await page.locator('#asks-tab-said').click();
      assert.strictEqual((await panel(page)).said.length, 3);
      await shot(page, 'wide-panel-said');
      await page.locator('#asks-tab-open').click();

      await h.row(page, TITLE.eight).click();
      await h.convShown(page, TITLE.eight);
      assert.strictEqual((await itemsIn(page, '#asks-groups'))[0].options.length, 8);
      await shot(page, 'wide-panel-eight-options');

      await h.row(page, '给导出加上进度条').click();
      await h.convShown(page, '给导出加上进度条');
      const none = await panel(page);
      assert.deepStrictEqual([none.open, none.none, none.answer], [true, '现在没有等你处理的事。', false]);
      await page.locator('#asks-tab-said').focus();
      await page.keyboard.press('Escape');
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await h.row(page, TITLE.three).click();
      await h.convShown(page, TITLE.three);
      await page.locator('#asks-button').click();
      await page.locator('#asks-layer').waitFor();
      assert.deepStrictEqual((await itemsIn(page, '#asks-groups'))[0].options, ['只出 CSV', '只出 XLSX', '两种都出'], 'a choice does not outlive its conversation being left');
      await page.locator('#asks-button').click();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });

    await step('wide, answering: a tap on the one option sends, the column stays and says that nothing waits any more', async function () {
      await h.row(page, TITLE.one).click();
      await h.convShown(page, TITLE.one);
      await openPanel(page, false);
      await shot(page, 'wide-panel-one-question');
      await page.locator('#asks-groups .ask-option', { hasText: '现在跑' }).click();
      await page.waitForFunction(function () { return document.getElementById('asks-button').hidden; });
      assert.deepStrictEqual((await sent()).slice(-1), ['1. 现在跑']);
      const now = await panel(page);
      assert.deepStrictEqual([now.open, now.none, now.answer], [true, '现在没有等你处理的事。', false]);
      await h.noProblems(page);
    });
    await context.close();

    await step('between the two widths (1000 px): still a sheet over the page, closed by Escape', async function () {
      context = await h.desktop(browser, { viewport: { width: 1000, height: 760 } });
      started = await start(context);
      page = started.page;
      await h.openConv(page, TITLE.three);
      await openPanel(page, false);
      const now = await panel(page);
      assert.deepStrictEqual([now.open, now.position, now.box.bottom], [true, 'absolute', 760]);
      assert.ok(now.box.right - now.box.left <= 640, JSON.stringify(now.box));
      await shot(page, 'medium-panel-three-questions');

      await page.setViewportSize({ width: 1280, height: 760 });
      await page.waitForFunction(function () { return getComputedStyle(document.getElementById('asks-layer')).position === 'static'; });
      await frames(page);
      assert.strictEqual((await panel(page)).open, true);
      await page.keyboard.press('Escape');
      assert.strictEqual((await panel(page)).open, true, 'beside the conversation Escape elsewhere is not the panel\'s');
      await page.setViewportSize({ width: 1000, height: 760 });
      await page.waitForFunction(function () { return getComputedStyle(document.getElementById('asks-layer')).position === 'absolute'; });
      await frames(page);
      assert.strictEqual((await panel(page)).open, true);
      await page.keyboard.press('Escape');
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await h.noProblems(page);
      await context.close();
    });


    context = await h.desktop(browser);
    started = await start(context);
    page = started.page;
    made = started.made;
    await step('opened at a search hit, newer messages not loaded: no card is taken for the one that waits, an old card\'s buttons rest; once the newest is in, the newer card waits', async function () {
      const newer = await mock('/__mock/asks', { ask: { label: 'Codex', ref: '2c6c',
        items: [['❓ 生产库的备份要不要也删掉重建？回「重试」或「保留」', '14:29']] } });
      const said = await mock('/__mock/say', { conversation: made.buried.conversation, content: newer.content, kind: 'ask' });
      await h.filter(page, '挨个跑一遍');
      await page.locator('#search-messages').click();
      await page.locator('#search-hits .search-hit').first().waitFor();
      await page.locator('#search-hits .search-hit').first().click();
      await page.locator('#messages .msg-ask[data-id="' + made.buried.ask + '"]').waitFor();
      await page.locator('#jump').waitFor();
      assert.strictEqual(await page.locator('#messages .msg[data-id="' + said.id + '"]').count(), 0, 'the newer card is not loaded');
      assert.strictEqual(await headCount(page), 1, 'the head still counts what waits');
      assert.deepStrictEqual(await threadCards(page), [{ id: made.buried.ask, open: false, count: '1 件', more: false, send: null }]);
      assert.deepStrictEqual((await itemsIn(page, '#messages'))[0].options, ['重试 (off)', '不重试 (off)']);
      const before = (await sent()).length;
      await page.locator('#messages .msg-ask[data-id="' + made.buried.ask + '"] .ask-option').first().click({ force: true });
      await openPanel(page, false);
      const now = await panel(page);
      assert.deepStrictEqual([now.none, now.answer], ['等你处理的那张卡片不在已加载的消息里，回到会话往上翻或回到最新可以看到。', false]);
      assert.strictEqual((await sent()).length, before, 'a tap on the old card sent nothing');

      await page.locator('#jump').click();
      await page.locator('#messages .msg-ask.is-open[data-id="' + said.id + '"]').waitFor();
      assert.deepStrictEqual((await itemsIn(page, '#asks-groups'))[0].options, ['重试', '保留']);
      await h.noProblems(page);
    });
    await context.close();


    context = await h.phone(browser);
    page = await h.start(context);
    let tellConv = null;
    const tellCards = function () {
      return page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#messages .msg-tell'), function (node) {
          const box = node.querySelector('.tell-actions');
          return { id: Number(node.dataset.id), head: node.querySelector('.tell-title').innerText,
            state: node.querySelector('.tell-state').innerText, text: node.querySelector('.tell-text').textContent,
            markup: node.querySelector('.tell-card').querySelectorAll('strong, em, blockquote, a, code, details, pre').length,
            buttons: box.hidden ? [] : Array.prototype.map.call(box.querySelectorAll('button'), function (b) { return b.innerText + (b.disabled ? ' (off)' : ''); }) };
        });
      });
    };

    await step('tell: a proposal\'s card is the Bot\'s text with 发送 and 不发 under it; a press names the card, and the Bot\'s edit takes the buttons away', async function () {
      const made = (await mock('/__mock/asks', { scene: 'tell' })).scenes.tell;
      tellConv = made.conversation;
      await h.row(page, '后端接口').waitFor();
      await h.openConv(page, '后端接口');
      await page.locator('#messages .msg-tell .tell-actions:not([hidden])').waitFor();
      let cards = await tellCards();
      assert.deepStrictEqual(cards, [{ id: made.tell, head: '📨 第 3 条 · 转给「前端联调」', state: '等你同意',
        text: '接口改好了：`/api/v2/orders` 多了 `region` 字段。\n\n请你那边：\n1. 下单页带上地区\n2. 列表按地区筛选', markup: 0,
        buttons: ['发送', '不发'] }]);

      const sizes = await page.locator('#messages .msg-tell .tell-actions button').evaluateAll(function (buttons) {
        return buttons.map(function (b) { const r = b.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; });
      });
      assert.ok(sizes.every(function (s) { return s[0] >= 80 && s[1] >= 44; }), JSON.stringify(sizes));
      await h.settled(page);
      await h.fitsWidth(page, '#messages .msg-tell *');
      await shot(page, 'phone-tell-card');
      await page.locator('#messages .msg-tell .tell-ok').tap();
      await page.locator('#messages .msg-action', { hasText: '你点了：转交的消息' }).waitFor();
      await page.waitForFunction(function () { return document.querySelector('#messages .msg-tell .tell-actions').hidden; });
      cards = await tellCards();
      assert.match(cards[0].head, /^📨 第 3 条 · 转给「前端联调」$/);
      assert.match(cards[0].state, /^已发送 · 14:3\d$/);
      assert.deepStrictEqual(cards[0].buttons, []);
      assert.deepStrictEqual((await h.mockState()).actions.slice(-1), ['/bot tell ok 3 @' + made.tell]);
      await shot(page, 'phone-tell-card-sent');

      const second = (await mock('/__mock/say', { conversation: made.conversation, kind: '',
        content: '**📨 第 4 条 · 转给「前端联调」**（等你同意）\n\n```\n顺便把旧接口下线\n```\n\n`/tell ok 4` 发送，`/tell no 4` 不发；24 小时内没有回复就不发。' })).id;
      await page.locator('#messages .msg-tell[data-id="' + second + '"] .tell-actions:not([hidden])').waitFor();
      await page.locator('#messages .msg-tell[data-id="' + second + '"] .tell-no').tap();
      await page.waitForFunction(function (id) {
        return document.querySelector('#messages .msg-tell[data-id="' + id + '"] .tell-actions').hidden;
      }, second);
      assert.strictEqual(await page.locator('#messages .msg-tell[data-id="' + second + '"] .tell-state').innerText(), '没有发：你选了不发');
      assert.deepStrictEqual((await h.mockState()).actions.slice(-1), ['/bot tell no 4 @' + second]);
      await h.noProblems(page);
    });

    await step('tell: a card for another machine says which; when the service does not deliver, it says why and the card stays', async function () {
      const id = (await mock('/__mock/say', { conversation: tellConv, kind: '',
        content: '**📨 第 7 条 · 转给「家里的活」（机器「家里」）**（等你同意）\n\n```\n接口改好了\n```\n\n' +
          '要发，请点这张卡片上的「发送」（打 `/tell ok 7` 发不了）；`/tell no 7` 不发；24 小时内没有回复就不发。' })).id;
      const node = page.locator('#messages .msg-tell[data-id="' + id + '"]');
      await node.locator('.tell-actions:not([hidden])').waitFor();
      const said = '没有发：机器「家里」上现在没有叫「家里的活」、能收消息的会话，可能改了名、进了归档，或者那台机器已经移除';
      const refuse = function (route) {
        return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: said, code: 'TELL_NO_TARGET' }) });
      };
      h.expectStatus(/status of 409/);
      await page.route('**/c/action', refuse);
      await node.locator('.tell-ok').tap();
      await page.getByText(said).waitFor();
      await page.unroute('**/c/action', refuse);
      let card = (await tellCards()).find(function (c) { return c.id === id; });
      assert.deepStrictEqual(card, { id: id, head: '📨 第 7 条 · 转给「家里的活」（机器「家里」）', state: '等你同意', text: '接口改好了',
        markup: 0, buttons: ['发送', '不发'] });
      await h.fitsWidth(page, '#messages .msg-tell *');
      await shot(page, 'phone-tell-card-machine');
      await node.locator('.tell-ok').tap();
      await node.locator('.tell-actions').waitFor({ state: 'hidden' });
      card = (await tellCards()).find(function (c) { return c.id === id; });
      assert.strictEqual(card.head, '📨 第 7 条 · 转给「家里的活」（机器「家里」）');
      assert.match(card.state, /^已发送 · /);

      h.expectStatus(/status of (409|502)/);
      await mock('/__mock/set', { bot_away: true });
      const away = (await mock('/__mock/say', { conversation: tellConv, kind: '',
        content: '**📨 第 8 条 · 转给「家里的活」（机器「家里」）**（等你同意）\n\n```\n第二件事\n```\n\n' +
          '要发，请点这张卡片上的「发送」（打 `/tell ok 8` 发不了）；`/tell no 8` 不发；24 小时内没有回复就不发。' })).id;
      const other = page.locator('#messages .msg-tell[data-id="' + away + '"]');
      await other.locator('.tell-actions:not([hidden])').waitFor();
      await other.locator('.tell-ok').tap();
      await other.locator('.tell-actions').waitFor({ state: 'hidden' });
      for (const again of [false, true]) {
        if (again) await page.reload();
        await other.waitFor();
        card = (await tellCards()).find(function (c) { return c.id === away; });
        assert.deepStrictEqual([card.state, card.buttons], ['已发送', []], again ? 'after a reload' : 'at once');
      }
      await mock('/__mock/set', { bot_away: false });
      await h.noProblems(page);
    });

    await step('tell: the card shows the text that will be delivered letter for letter: what Markdown would hide or fold is there as it is', async function () {
      const hidden = '先看这里\n[//]: # (hidden)\n**bold** 和 _斜体_\n```spoiler 点开\n折起来的话\n```\n[链接](https://example.test "悬停才看得到")\n' +
        '一个很长的词' + 'abcdefghij'.repeat(12) + '\n\n    缩进四格\n<b>标签</b>';

      const quoted = '````\n' + hidden + '\n````';
      const id = (await mock('/__mock/say', { conversation: tellConv, kind: '',
        content: '**📨 第 6 条 · 转给「前端联调」**（等你同意）\n\n' + quoted + '\n\n`/tell ok 6` 发送，`/tell no 6` 不发；24 小时内没有回复就不发。' })).id;
      const node = page.locator('#messages .msg-tell[data-id="' + id + '"]');
      await node.locator('.tell-actions:not([hidden])').waitFor();
      await h.settled(page);
      const shown = await node.evaluate(function (n) {
        const text = n.querySelector('.tell-text');
        const r = text.getBoundingClientRect();
        return { text: text.textContent, inner: text.innerText, markup: n.querySelector('.tell-card').querySelectorAll('strong, em, a, details, pre, code, b').length,
          whole: text.scrollHeight <= text.clientHeight + 1 && text.scrollWidth <= text.clientWidth + 1, right: r.right, screen: window.innerWidth };
      });
      assert.strictEqual(shown.text, hidden, 'letter for letter');
      for (const piece of ['[//]: # (hidden)', '**bold**', '```spoiler 点开', '折起来的话', '"悬停才看得到"', '<b>标签</b>', '    缩进四格']) {
        assert.ok(shown.inner.indexOf(piece) >= 0, 'shown: ' + piece + ' in ' + JSON.stringify(shown.inner));
      }
      assert.strictEqual(shown.markup, 0, 'nothing rendered as markup');
      assert.ok(shown.whole && shown.right <= shown.screen, 'nothing cut, nothing wider than the screen: ' + JSON.stringify(shown));
      await node.scrollIntoViewIfNeeded();
      await shot(page, 'phone-tell-card-literal');
      await page.locator('#messages .msg-tell[data-id="' + id + '"] .tell-no').tap();
      await node.locator('.tell-actions').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });

    await step('tell: a refused press leaves the buttons working; a member is shown none (the row is the owner\'s)', async function () {
      const third = (await mock('/__mock/say', { conversation: tellConv, kind: '',
        content: '**📨 第 5 条 · 转给「前端联调」**（等你同意）\n\n```\n再提醒一下发版时间\n```\n\n`/tell ok 5` 发送，`/tell no 5` 不发；24 小时内没有回复就不发。' })).id;
      const box = '#messages .msg-tell[data-id="' + third + '"] .tell-actions';
      await page.locator(box + ':not([hidden])').waitFor();

      await mock('/__mock/set', { member: true });
      h.expectStatus(/status of 403/);
      await page.locator(box + ' .tell-ok').tap();
      await page.locator('#toast', { hasText: '只有机主可以这样做' }).waitFor().catch(async function () {
        throw new Error('the toast says: ' + await page.locator('#toast').innerText());
      });
      await page.waitForFunction(function (sel) {
        const buttons = document.querySelectorAll(sel + ' button');
        return buttons.length === 2 && !buttons[0].disabled && !buttons[1].disabled && !document.querySelector(sel).hidden;
      }, box);

      await page.reload();
      await page.locator('#messages .msg-tell[data-id="' + third + '"]').waitFor();
      assert.ok(await page.locator(box).isHidden(), 'no buttons for a member');
      await mock('/__mock/set', { member: false });
      page.problems = page.problems.filter(function (p) { return !/status of 403/.test(p); });
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('tell, wide: the card and its buttons beside the list', async function () {
      await mock('/__mock/asks', { scene: 'tell' });
      await h.openConv(page, '后端接口');
      await page.locator('#messages .msg-tell .tell-actions:not([hidden])').waitFor();
      await shot(page, 'wide-tell-card');
      await h.noProblems(page);
    });
    await context.close();
  } finally {
    await browser.close();
    server.child.kill('SIGTERM');
  }

  const failed = h.results.filter(function (r) { return !r.ok; });
  console.log('\n' + (h.results.length - failed.length) + ' passed, ' + failed.length + ' failed; screenshots in ' + SHOTS);
  process.exitCode = failed.length ? 1 : 0;
}

main().catch(function (err) {
  console.error(err);
  process.exitCode = 1;
});
