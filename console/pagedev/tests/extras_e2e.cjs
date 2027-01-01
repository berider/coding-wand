







'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const h = require('./e2e.cjs');
const { readOgg } = require('./oggcheck.cjs');

const mock = h.mock;
const step = h.step;
const SHOTS = process.env.EXTRAS_SHOTS || h.SHOTS;
const FIRST = '重构上传模块';
const RUNNING = '排查夜间任务超时';

async function shot(page, name) {
  await h.settled(page);
  await page.screenshot({ path: path.join(SHOTS, name + '.png') });
}




async function drag(page, selector, from, to, contains) {
  const box = await page.evaluate(function (args) {
    const all = Array.prototype.filter.call(document.querySelectorAll(args.selector), function (n) {
      return n.textContent.indexOf(args.contains || '') >= 0 && n.getClientRects().length > 0;
    });
    const root = all[0];
    if (!root) return null;
    root.scrollIntoView({ block: 'center' });
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node = walker.nextNode();
    while (node && node.data.trim().length < args.to) node = walker.nextNode();
    if (!node) return null;
    const range = document.createRange();
    range.setStart(node, args.from);
    range.setEnd(node, args.from + 1);
    const a = range.getBoundingClientRect();
    range.setStart(node, args.to - 1);
    range.setEnd(node, args.to);
    const b = range.getBoundingClientRect();
    return { x1: a.left + 1, y1: a.top + a.height / 2, x2: b.right - 1, y2: b.top + b.height / 2, want: node.data.slice(args.from, args.to) };
  }, { selector: selector, from: from, to: to, contains: contains });
  assert.ok(box, 'no text of that length under ' + selector);
  await page.mouse.move(box.x1, box.y1);
  await page.mouse.down();
  await page.mouse.move((box.x1 + box.x2) / 2, (box.y1 + box.y2) / 2, { steps: 4 });
  await page.mouse.move(box.x2, box.y2, { steps: 4 });
  await page.mouse.up();
  return { want: box.want, got: await page.evaluate(function () { return String(window.getSelection()); }) };
}



function selectText(page, selector, from, to) {
  return page.evaluate(function (args) {
    const root = document.querySelector(args.selector);
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node = walker.nextNode();
    while (node && node.data.trim().length < args.to) node = walker.nextNode();
    const range = document.createRange();
    range.setStart(node, args.from);
    range.setEnd(node, args.to);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    window.__selected = node;
    return selection.toString();
  }, { selector: selector, from: from, to: to });
}

function selection(page) {
  return page.evaluate(function () {
    const s = window.getSelection();
    return { text: String(s), connected: !!window.__selected && window.__selected.isConnected,
      same: s.rangeCount > 0 && s.getRangeAt(0).startContainer === window.__selected };
  });
}


function cancelled(page, selector) {
  return page.evaluate(function (sel) {
    const target = document.querySelector(sel);
    const out = {};
    ['pointerdown', 'mousedown', 'touchstart', 'selectstart', 'contextmenu', 'dragstart'].forEach(function (type) {
      let event;
      if (type === 'touchstart') {
        const touch = new Touch({ identifier: 1, target: target, clientX: 10, clientY: 10 });
        event = new TouchEvent(type, { bubbles: true, cancelable: true, touches: [touch], targetTouches: [touch], changedTouches: [touch] });
      } else {
        event = new Event(type, { bubbles: true, cancelable: true });
      }
      target.dispatchEvent(event);
      out[type] = event.defaultPrevented;
    });
    out.userSelect = getComputedStyle(target).userSelect || getComputedStyle(target).webkitUserSelect;
    return out;
  }, selector);
}

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  const server = await h.startMock();
  h.setBase('http://127.0.0.1:' + server.port);
  const env = Object.assign({}, process.env);
  if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
  const browser = await h.chromium.launch({ channel: 'chromium', env: env });
  console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);
  let context;
  let page;
  try {



    context = await h.phone(browser);
    page = await h.start(context);

    await step('copy a part: a drag inside a paragraph, a code block, a table cell, a list item and a progress card selects just that; nothing of the page cancels a press or a drag there', async function () {
      await h.openConv(page, FIRST);
      await h.settled(page);
      const targets = [
        ['paragraph', '#messages .msg-bot .body p', 2, 8, '先说结论'],
        ['code', '#messages .msg-bot .body pre code', 4, 18, 'def handle_upload'],
        ['table cell', '#messages .msg-bot .body td', 0, 4, '解析、校验'],
        ['list item', '#messages .msg-bot .body li', 1, 4, '先合入解析层'],
        ['progress card', '#messages .msg-card .body', 0, 4, ''],
      ];
      const results = {};
      for (const target of targets) {
        await page.evaluate(function () { window.getSelection().removeAllRanges(); });
        const got = await drag(page, target[1], target[2], target[3], target[4]);
        results[target[0]] = got;
        assert.strictEqual(got.got, got.want, target[0] + ': ' + JSON.stringify(got));
      }
      for (const selector of ['#messages .msg-bot .body p', '#messages .msg-bot .body pre', '#messages .msg-card .body', '#messages .msg-me .body']) {
        const said = await cancelled(page, selector);
        assert.deepStrictEqual([said.pointerdown, said.mousedown, said.touchstart, said.selectstart, said.contextmenu], [false, false, false, false, false], selector + ' ' + JSON.stringify(said));
        assert.notStrictEqual(said.userSelect, 'none', selector);
      }
      await drag(page, '#messages .msg-bot .body p', 2, 12, '先说结论');
      await shot(page, 'x1-selected-part-phone-light');
      await h.noProblems(page);
    });

    await step('copy a part: the selection survives a new message and the progress card being edited around it', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, RUNNING);
      await h.settled(page);
      const chosen = await selectText(page, '#messages .msg-card .body', 0, 4);
      assert.ok(chosen.length === 4, chosen);
      const id = Number(await h.row(page, RUNNING).getAttribute('data-id'));
      const card = await page.evaluate(async function (cid) {
        const answer = await fetch('/c/messages?conversation=' + cid + '&limit=30', { credentials: 'same-origin' });
        return (await answer.json()).messages.filter(function (m) { return m.kind === 'progress'; }).pop();
      }, id);
      await mock('/__mock/say', { conversation: id, content: '新来的一条：日志里没有别的错误。' });
      await page.locator('#messages .msg-bot', { hasText: '新来的一条' }).waitFor();
      let now = await selection(page);
      assert.deepStrictEqual([now.text, now.connected, now.same], [chosen, true, true], 'after a new message');
      await mock('/__mock/edit', { id: card.id, content: card.content + '\n\n*又过了一会儿。*' });
      await page.locator('#messages .msg-card', { hasText: '又过了一会儿' }).waitFor();
      now = await selection(page);
      assert.deepStrictEqual([now.text, now.connected, now.same], [chosen, true, true], 'after the card was edited');
      await h.noProblems(page);
    });

    await step('copy a part: inside the card of what waits and its panel, a drag selects just that', async function () {
      await mock('/__mock/asks', { scene: 'three' });
      await page.locator('#back-button').tap();
      await h.openConv(page, '订单导出改造');
      await h.settled(page);
      let got = await drag(page, '#messages .msg-ask .ask-text', 0, 4, '');
      assert.strictEqual(got.got, got.want, 'card: ' + JSON.stringify(got));
      await page.evaluate(function () { window.getSelection().removeAllRanges(); });
      await page.locator('#asks-button').tap();
      await page.locator('#asks-layer').waitFor();
      await h.settled(page);
      got = await drag(page, '#asks-groups .asks-background', 2, 9, '');
      assert.strictEqual(got.got, got.want, 'panel: ' + JSON.stringify(got));
      const said = await cancelled(page, '#asks-groups .asks-background');
      assert.deepStrictEqual([said.pointerdown, said.touchstart, said.selectstart, said.contextmenu], [false, false, false, false], JSON.stringify(said));
      await shot(page, 'x1-selected-in-panel-phone-light');
      await page.keyboard.press('Escape');
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser);
    page = await h.start(context);
    await step('the "⋯" at a message\'s foot: always there on a phone; 复制全文 copies the message\'s own Markdown', async function () {
      await h.openConv(page, FIRST);
      await h.settled(page);
      const last = page.locator('#messages .msg-bot:not(.msg-card)').last();
      const more = last.locator('.meta .msg-more');
      const box = await more.boundingBox();
      assert.ok(box && box.width >= 32, JSON.stringify(box));
      assert.strictEqual(await more.evaluate(function (n) { return getComputedStyle(n).opacity; }), '1');

      const counts = await page.evaluate(function () {
        return [document.querySelectorAll('#messages .msg .meta').length, document.querySelectorAll('#messages .msg .meta .msg-more').length];
      });
      assert.strictEqual(counts[0], counts[1], JSON.stringify(counts));
      await more.tap();
      await page.locator('#msg-menu').waitFor();
      assert.deepStrictEqual(await page.locator('#msg-menu .sheet-row:visible').allInnerTexts(), ['复制全文', '放大看', '引用回复', '转发到…']);
      await shot(page, 'x1-message-menu-phone-light');
      await page.locator('#msg-menu-copy').tap();
      await page.locator('#msg-menu').waitFor({ state: 'hidden' });
      const copied = await page.evaluate(function () { return navigator.clipboard.readText(); });
      assert.ok(copied.indexOf('## 上传模块的重构方案') === 0 && copied.indexOf('````spoiler') > 0, copied.slice(0, 80));
      await page.locator('#toast', { hasText: '已复制全文' }).waitFor();

      await page.locator('#messages .msg-card').last().locator('.msg-more').tap();
      await page.locator('#msg-menu-copy').tap();
      const card = await page.evaluate(function () { return navigator.clipboard.readText(); });
      assert.ok(card.length > 20 && card.indexOf('**') < 0, card.slice(0, 80));
      await h.noProblems(page);
    });

    await step('引用回复: the part selected in the message, else the whole cut to twelve lines; what was typed stays above; the caret after it', async function () {

      const last = page.locator('#messages .msg-bot:not(.msg-card)').last();

      await page.locator('#text').fill('先写好的一句');
      await page.locator('#text').blur();
      const chosen = await last.evaluate(function (node) {
        const p = node.querySelector('.body p');
        const text = p.firstChild;
        const range = document.createRange();
        range.setStart(text, 0);
        range.setEnd(text, 5);
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(range);
        return String(window.getSelection());
      });
      await last.locator('.msg-more').tap();
      await page.locator('#msg-menu-quote').tap();
      await page.locator('#msg-menu').waitFor({ state: 'hidden' });
      const input = await page.evaluate(function () {
        const t = document.getElementById('text');
        return { value: t.value, caret: t.selectionStart, focus: document.activeElement === t };
      });
      assert.deepStrictEqual(input, { value: '先写好的一句\n\n> ' + chosen + '\n\n', caret: input.value.length, focus: true });
      await shot(page, 'x1-quoted-part-phone-light');

      await page.locator('#text').fill('');
      await page.evaluate(function () { window.getSelection().removeAllRanges(); });
      await last.locator('.msg-more').tap();
      await page.locator('#msg-menu-quote').tap();
      const whole = (await page.locator('#text').inputValue()).split('\n');
      assert.strictEqual(whole[0], '> ## 上传模块的重构方案');
      assert.strictEqual(whole[12], '> …');
      assert.deepStrictEqual(whole.slice(13), ['', '']);
      assert.ok(whole.slice(0, 13).every(function (line) { return line === '>' || line.indexOf('> ') === 0; }), whole.join('|'));

      await page.locator('#text').fill('> 引一句\n\n我的看法');
      await page.locator('#send-button').tap();
      await page.locator('#messages .msg-me blockquote').last().waitFor();
      await h.noProblems(page);
    });

    await step('再发一次: on the person\'s own messages only; sends the text again; a command is asked once', async function () {
      const mine = page.locator('#messages .msg-me', { hasText: '我的看法' }).last();
      await mine.locator('.msg-more').tap();
      assert.deepStrictEqual(await page.locator('#msg-menu .sheet-row:visible').allInnerTexts(), ['复制全文', '放大看', '引用回复', '转发到…', '再发一次']);
      await page.locator('#msg-menu-resend').tap();
      await page.waitForFunction(function () {
        return Array.prototype.filter.call(document.querySelectorAll('#messages .msg-me:not(.msg-pending)'), function (n) { return n.textContent.indexOf('我的看法') >= 0; }).length === 2;
      });

      await page.locator('#text').fill('/config theme=dark');
      await page.locator('#send-button').tap();
      const command = page.locator('#messages .msg-me', { hasText: '/config theme=dark' }).last();
      await command.waitFor();
      await page.waitForFunction(function () { return !document.querySelector('#messages .msg-me.msg-pending'); });
      await command.locator('.msg-more').tap();
      await page.locator('#msg-menu-resend').tap();
      await page.locator('#ask-layer').waitFor();
      await shot(page, 'x1-resend-command-phone-light');
      await page.locator('#ask-no').tap().catch(async function () { await page.keyboard.press('Escape'); });
      await page.locator('#ask-layer').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#messages .msg-me', { hasText: '/config theme=dark' }).count(), 1, 'not sent when refused');
      await h.noProblems(page);
    });

    await step('复制全文 and 引用回复 leave out characters without a glyph and say how many; an emoji\'s joiner stays', async function () {


      const id = Number(await h.row(page, FIRST).getAttribute('data-id'));
      const hidden = '原文：看\u200b不\u202e见\u{E0041}\u{E0042}的\uE000字 👨\u200d👩\u200d👧';
      await mock('/__mock/say', { conversation: id, content: hidden });
      const said = page.locator('#messages .msg-bot', { hasText: '原文：' }).last();
      await said.waitFor();
      await said.locator('.msg-more').tap();
      await page.locator('#msg-menu-copy').tap();
      await page.locator('#toast', { hasText: '已去掉 5 个看不见的字符' }).waitFor();
      assert.strictEqual(await page.evaluate(function () { return navigator.clipboard.readText(); }), '原文：看不见的字 👨\u200d👩\u200d👧');
      await page.locator('#text').fill('');
      await page.evaluate(function () { window.getSelection().removeAllRanges(); });
      await said.locator('.msg-more').tap();
      await page.locator('#msg-menu-quote').tap();
      assert.strictEqual(await page.locator('#text').inputValue(), '> 原文：看不见的字 👨\u200d👩\u200d👧\n\n');
      await page.locator('#text').fill('');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser);
    page = await h.start(context);
    await h.openConv(page, FIRST);
    await step('放大看: from the menu, and by two taps on the text; larger, nothing else on it, its copy button works; two taps again, a step back and Escape close it; not for a card, nor by taps on a link or a button', async function () {
      await page.evaluate(function () { window.getSelection().removeAllRanges(); });
      const reader = page.locator('#reader-layer');
      const answer = page.locator('#messages .msg-bot:not(.msg-card)', { hasText: '上传模块的重构方案' });
      await answer.locator('.msg-more').tap();
      await page.locator('#msg-menu-enlarge').tap();
      await reader.waitFor();
      const seen = await page.evaluate(function () {
        const px = function (sel) { return parseFloat(getComputedStyle(document.querySelector(sel)).fontSize); };
        const layer = document.getElementById('reader-layer').getBoundingClientRect();
        const pane = document.getElementById('conv-pane').getBoundingClientRect();
        const first = document.querySelector('#reader-body > *').getBoundingClientRect();
        return { top: Math.round(first.top - layer.top), left: Math.round(first.left - layer.left), button: document.getElementById('reader-close').getClientRects().length,
          times: px('#reader-body') / px('#messages .msg-bot > .body'), code: px('#reader-body pre') / px('#messages .msg-bot pre'),
          covers: [layer.top - pane.top, layer.bottom - pane.bottom, layer.width - pane.width],
          selectable: getComputedStyle(document.getElementById('reader-body')).userSelect };
      });
      assert.ok(Math.abs(seen.times - 1.35) < 0.01 && Math.abs(seen.code - 1.35) < 0.01, JSON.stringify(seen));
      assert.deepStrictEqual([seen.covers, seen.selectable], [[0, 0, 0], 'text']);
      assert.deepStrictEqual([seen.top, seen.left, seen.button], [16, 16, 0], 'the message from the top, no bar and no button');
      await h.fitsWidth(page, '#reader-layer *');
      await page.locator('#reader-body .copy-button').first().tap();
      await page.waitForFunction(function () { return document.querySelector('#reader-body .copy-button').textContent === '已复制'; });
      await shot(page, 'x-reader-phone-light');
      await page.keyboard.press('Escape');
      await reader.waitFor({ state: 'hidden' });
      await page.waitForFunction(function () { return document.getElementById('conv').hidden === false && history.state !== null; });
      const twice = async function (target) {
        const box = await target.boundingBox();
        for (let i = 0; i < 2; i++) await page.touchscreen.tap(box.x + 12, box.y + box.height / 2);
      };
      const text = answer.locator('.body > p').last();
      await text.scrollIntoViewIfNeeded();
      const place = await h.anchor(page);
      const shown = page.locator('#reader-body > p').first();
      for (const close of [function () { return page.goBack(); }, function () { return page.keyboard.press('Escape'); }, function () { return twice(shown); }]) {
        await twice(text);
        await reader.waitFor();
        await page.waitForTimeout(400);
        assert.ok(await reader.isVisible(), 'it stays: the taps that opened it do not close it');
        await close();
        await reader.waitFor({ state: 'hidden' });
        await page.waitForTimeout(400);
        assert.ok(await reader.isHidden(), 'nor do the taps that closed it open what lies under the finger');
        assert.ok(await page.locator('#conv').isVisible(), 'the conversation is still open');
        assert.deepStrictEqual(await h.anchor(page), place, 'where it was');
      }

      await twice(text);
      await reader.waitFor();
      await twice(page.locator('#reader-body .copy-button').first());
      await page.waitForTimeout(200);
      assert.ok(await reader.isVisible(), 'a button');
      await selectText(page, '#reader-body > p', 0, 4);
      await shown.tap();
      await page.waitForTimeout(400);
      assert.ok(await reader.isVisible(), 'a tap that lets go of the selection');
      await twice(shown);
      await reader.waitFor({ state: 'hidden' });

      await text.tap();
      await page.waitForTimeout(400);
      const card = page.locator('#messages .msg-card .body > p').first();
      await card.scrollIntoViewIfNeeded();
      await twice(card);
      await page.waitForTimeout(200);
      assert.ok(await reader.isHidden());
      await page.locator('#messages .msg-card .msg-more').first().tap();
      await page.locator('#msg-menu').waitFor();
      assert.ok(await page.locator('#msg-menu-enlarge').isHidden(), 'a card is not enlarged');
      await page.locator('#msg-menu-close').tap();
      await h.noProblems(page);
    });

    await step('放大看, with a mouse: a round button over the text closes it; a double click selects a word there', async function () {
      const desk = await h.desktop(browser);
      const view = await h.start(desk);
      await h.openConv(view, FIRST);
      const answer = view.locator('#messages .msg-bot:not(.msg-card)', { hasText: '上传模块的重构方案' });
      await answer.locator('.body > p').first().dblclick();
      assert.ok(await view.locator('#reader-layer').isHidden(), 'a double click opens nothing');
      await answer.hover();
      await answer.locator('.msg-more').click();
      await view.locator('#msg-menu-enlarge').click();
      await view.locator('#reader-layer').waitFor();
      await h.settled(view);
      const button = view.locator('#reader-close');
      const box = await button.boundingBox();
      assert.deepStrictEqual([box.width, box.height, await button.getAttribute('aria-label')], [40, 40, '关闭']);
      assert.ok(box.x + box.width <= 1280 && 1280 - box.x - box.width <= 30, 'at the right: ' + JSON.stringify(box));
      await view.locator('#reader-body > p').first().dblclick();
      assert.ok((await view.evaluate(function () { return String(window.getSelection()); })).trim().length > 0, 'a word is selected');
      assert.ok(await view.locator('#reader-layer').isVisible());
      await shot(view, 'x-reader-desktop-light');
      await button.click();
      await view.locator('#reader-layer').waitFor({ state: 'hidden' });
      await h.noProblems(view);
      await desk.close();
    });

    await step('放大输入框: the button is there with the focus or a text; the input fills the place under the header; one draft; the button, Escape, a step back and sending bring it back', async function () {
      const grow = page.locator('#composer-grow');
      await page.evaluate(function () { document.activeElement.blur(); });
      await page.fill('#text', '');
      await page.evaluate(function () { document.activeElement.blur(); });
      assert.ok(await grow.isHidden());
      await page.evaluate(function () { const t = document.getElementById('thread'); t.scrollTop = t.scrollHeight - t.clientHeight - 400; });
      const place = await h.anchor(page);
      await page.locator('#text').tap();
      assert.ok(await grow.isVisible(), 'with the focus');
      await page.keyboard.type('第一段');
      const size = async function () {
        await h.settled(page);
        return page.evaluate(function () {
          const box = function (sel) { const r = document.querySelector(sel).getBoundingClientRect(); return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), h: Math.round(r.height) }; };
          return { bar: box('.conv-bar'), wrap: box('#composer-wrap'), text: box('#text'), send: box('#send-button'), more: box('#more-button'), grow: box('#composer-grow'),
            focus: document.activeElement.id, high: innerHeight };
        });
      };
      const small = await size();
      await grow.tap();
      const large = await size();
      assert.ok(large.wrap.top === large.bar.bottom && large.wrap.bottom === large.high, JSON.stringify(large));
      assert.ok(large.text.h > 500 && large.text.bottom <= large.send.top && large.more.top === large.send.top, JSON.stringify(large));
      assert.strictEqual(large.focus, 'text', 'the keyboard stays');
      assert.strictEqual(await grow.getAttribute('aria-label'), '缩回输入框');
      await page.keyboard.type('，接着写');
      await shot(page, 'x-input-large-phone-light');
      await grow.tap();
      assert.deepStrictEqual(await size(), small, 'as it was');
      assert.strictEqual(await page.inputValue('#text'), '第一段，接着写');
      assert.deepStrictEqual(await h.anchor(page), place, 'the messages are where they were');
      for (const back of [function () { return page.keyboard.press('Escape'); }, function () { return page.goBack(); }]) {
        await grow.tap();
        assert.ok((await size()).text.h > 500);
        await back();
        await page.waitForFunction(function () { return document.getElementById('text').getBoundingClientRect().height < 60; });
        assert.ok(await page.locator('#conv').isVisible());
      }
      await grow.tap();
      await page.locator('#send-button').tap();
      await page.locator('#messages .msg-me[data-id]', { hasText: '第一段，接着写' }).waitFor();
      assert.ok((await size()).text.h === 40 && await page.locator('#thread').isVisible());
      await page.locator('#stop-button').waitFor({ state: 'hidden', timeout: 15000 });
      await h.noProblems(page);
    });

    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('the "⋯" and its menu, dark: readable', async function () {
      await h.openConv(page, FIRST);
      await h.settled(page);
      const more = page.locator('#messages .msg-bot:not(.msg-card)').last().locator('.msg-more');
      await more.tap();
      await page.locator('#msg-menu').waitFor();
      const row = await h.colours(page, '#msg-menu-copy');
      assert.ok(h.contrast(row.fg, row.bg) >= 4.5, JSON.stringify(row));
      await shot(page, 'x1-message-menu-phone-dark');
      await page.keyboard.press('Escape');
      await h.noProblems(page);
    });

    await step('a file without typing its path: a name in the line of new files asks for it; 让 Bot 发文件给我 lists the files, typing narrows them, a tap sends one', async function () {
      if (await page.locator('#back-button').isVisible()) await page.locator('#back-button').tap();
      await h.openConv(page, FIRST);
      const id = Number(await h.row(page, FIRST).getAttribute('data-id'));
      const cwd = await page.evaluate(async function (conv) {
        const list = await (await fetch('/c/conversations', { credentials: 'same-origin' })).json();
        return list.conversations.filter(function (one) { return one.id === conv; })[0].cwd;
      }, id);
      const actions = async function () { return (await h.mockState()).actions; };
      const before = (await actions()).length;
      const sheet = '图表/2026-03-09/导出/销量图_第二版_可打印.png';
      const older = ['docs/发布清单.md', '图表/2026-03-02/导出/销量图_第一版.png', '图表/2026-03-02/说明.txt', 'scripts/export_table.py', 'README.md'];
      await mock('/__mock/say', { conversation: id, content: '上周的做好了。', files: older.map(function (name) { return { name: name, path: cwd + '/' + name }; }) });
      const names = [sheet, sheet.replace('.png', '.txt'), 'draft.md'];
      await mock('/__mock/say', { conversation: id,
        content: '`' + names[0] + '` 是给你打印的，另一份是同样内容的文字版。\n\n本轮新建文件：' + names.map(function (name) { return '`' + name + '`'; }).join('、') +
          '\n\n---\n\n*模型 opus-5 · Effort high · 用时 2 分 8 秒 · 上下文 52k/167k（31%） · 回合 57a2f4fa*',
        files: [{ name: names[0], path: cwd + '/' + names[0] }, { name: names[1], path: cwd + '/' + names[1] }, { name: names[2] },
          { path: cwd + '/周报/模板.md' }] });
      const word = page.locator('#messages .file-name');
      await word.first().waitFor();

      assert.deepStrictEqual(await word.allInnerTexts(), names.slice(0, 2));
      assert.strictEqual(await page.locator('#messages .files-line').count(), 1);
      const colours = await h.colours(page, '#messages .file-name');
      assert.ok(h.contrast(colours.fg, colours.bg) >= 4.5, JSON.stringify(colours));
      await h.waitAtBottom(page);
      await shot(page, 'files-line-dark');
      await word.nth(1).tap();
      await page.locator('#messages .msg-action', { hasText: '让 Bot 发文件给我' }).waitFor();
      await page.locator('#toast', { hasText: '已让 Bot 发这个文件' }).waitFor();
      await word.nth(1).tap();
      await page.waitForTimeout(300);
      assert.deepStrictEqual((await actions()).slice(before), ['/bot send ' + cwd + '/' + names[1]]);
      assert.ok(await page.locator('#reader-layer').isHidden());
      await page.locator('#toast').waitFor({ state: 'hidden' });

      await page.locator('#more-button').tap();
      await page.locator('#tools-groups .tool[data-name="send"]').tap();
      await page.locator('#prompt-layer').waitFor();
      const listed = page.locator('#prompt-picks .pick');
      const shown = function () {
        return page.evaluate(function () {
          return Array.prototype.map.call(document.querySelectorAll('#prompt-picks .pick'), function (n) { return n.querySelector('.pick-name').textContent; });
        });
      };
      assert.deepStrictEqual(await shown(), ['销量图_第二版_可打印.png', '销量图_第二版_可打印.txt', '模板.md', '发布清单.md',
        '销量图_第一版.png', '说明.txt', 'export_table.py', 'README.md']);
      assert.strictEqual(await listed.first().locator('.pick-folder').innerText(), '图表/2026-03-09/导出');
      assert.notStrictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'prompt-input', 'no keyboard over the list');
      await h.settled(page);
      const fits = await page.evaluate(function () {
        const ok = document.getElementById('prompt-ok').getBoundingClientRect();
        return ok.bottom <= window.innerHeight && document.documentElement.scrollWidth <= window.innerWidth;
      });
      assert.ok(fits, 'the buttons stay in sight, nothing is wider than the screen');
      await shot(page, 'send-list-dark');
      const top = async function () { return (await page.locator('#prompt-input').boundingBox()).y; };
      const at = await top();
      await page.locator('#prompt-input').fill('销量图 第一');
      assert.deepStrictEqual(await shown(), ['销量图_第一版.png']);
      assert.strictEqual(await top(), at, 'the line stays where it is while the list grows shorter');
      await shot(page, 'x1-send-list-narrowed-phone-dark');
      await page.locator('#prompt-input').fill('没有这个');
      assert.deepStrictEqual(await shown(), []);
      await page.locator('#prompt-picks .no-pick').waitFor();
      assert.strictEqual(await top(), at);

      await page.locator('#prompt-input').fill('销量图');
      await page.locator('#prompt-input').press('Enter');
      assert.strictEqual((await shown()).length, 3);
      assert.notStrictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'prompt-input');
      assert.strictEqual((await actions()).length, before + 1);
      await page.locator('#prompt-input').fill('发布');
      await listed.first().tap();
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      await page.locator('#more-button').tap();
      await page.locator('#tools-groups .tool[data-name="send"]').tap();
      await page.locator('#prompt-input').fill('export');
      await page.locator('#prompt-input').press('Enter');
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      assert.deepStrictEqual((await actions()).slice(before + 1),
        ['/bot send ' + cwd + '/docs/发布清单.md', '/bot send ' + cwd + '/scripts/export_table.py']);
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('the "⋯" with a mouse: shown on hover; a drag selects a part of a message', async function () {
      await h.openConv(page, FIRST);
      await h.settled(page);
      const last = page.locator('#messages .msg-bot:not(.msg-card)').last();
      const more = last.locator('.msg-more');
      assert.strictEqual(await more.evaluate(function (n) { return getComputedStyle(n).opacity; }), '0');
      await last.hover();
      await page.waitForFunction(function () {
        const all = document.querySelectorAll('#messages .msg-bot:not(.msg-card) .msg-more');
        return getComputedStyle(all[all.length - 1]).opacity === '1';
      });
      const got = await drag(page, '#messages .msg-bot .body p', 2, 10, '先说结论');
      assert.strictEqual(got.got, got.want, JSON.stringify(got));
      await last.hover();
      await shot(page, 'x1-message-more-desktop-light');
      await h.noProblems(page);
    });
    await context.close();




    const hitsShown = function (page) {
      return page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#search-hits .search-hit'), function (hit) {
          const title = hit.querySelector('.search-hit-title');
          return { title: title ? title.textContent : null, who: hit.querySelector('.search-hit-who').textContent,
            match: hit.querySelector('mark').textContent, text: hit.querySelector('.search-hit-text').textContent,
            message: Number(hit.dataset.message) };
        });
      });
    };

    const chosen = function (page) {
      return page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#search-layer .size-step[aria-checked="true"]'), function (b) {
          return b.firstElementChild ? b.firstElementChild.textContent : b.textContent;
        });
      });
    };
    context = await h.phone(browser);
    page = await h.start(context);
    const firstId = Number(await h.row(page, FIRST).getAttribute('data-id'));
    await step('search: the box over the list offers 在消息里找「…」 under the titles; the hits, newest first, the match marked; 更多', async function () {
      await h.filter(page, '边界');
      await page.locator('#search-messages').waitFor();
      assert.strictEqual(await page.locator('#search-messages').innerText(), '在消息里找「边界」');
      await shot(page, 'x2-search-offer-phone-light');
      await page.locator('#search-messages').tap();
      await page.locator('#search-layer').waitFor();
      await page.locator('#search-hits .search-hit').first().waitFor();
      let hits = await hitsShown(page);
      assert.strictEqual(hits.length, 30);
      assert.deepStrictEqual([hits[0].title, hits[0].who, hits[0].match], [FIRST, 'Bot', '边界']);
      assert.ok(hits[0].text.indexOf('第 65 答') >= 0, hits[0].text);
      assert.ok(hits.every(function (hit, i) { return i === 0 || hit.message < hits[i - 1].message; }), 'newest first');
      assert.strictEqual(await page.locator('#search-text').inputValue(), '边界');
      await h.fitsWidth(page, '#search-layer *');
      await shot(page, 'x2-search-hits-phone-light');
      await page.locator('#search-more').tap();
      await page.waitForFunction(function () { return document.querySelectorAll('#search-hits .search-hit').length === 60; });
      hits = await hitsShown(page);
      assert.strictEqual(new Set(hits.map(function (h) { return h.message; })).size, 60, 'no hit twice');
      await h.noProblems(page);
    });

    await step('search: a hit opens its conversation at that message, marked; down from there the newer pages come; 回到最新 goes to the end', async function () {
      const target = (await hitsShown(page))[40];
      await page.locator('#search-hits .search-hit[data-message="' + target.message + '"]').tap();
      await page.locator('#search-layer').waitFor({ state: 'hidden' });
      await h.convShown(page, FIRST);
      const node = page.locator('#messages .msg[data-id="' + target.message + '"]');
      await node.waitFor();
      const place = await node.evaluate(function (n) {
        const r = n.getBoundingClientRect();
        const t = document.getElementById('thread').getBoundingClientRect();
        return { inView: r.top >= t.top - 1 && r.top < t.bottom, marked: n.classList.contains('is-revealed') };
      });
      assert.deepStrictEqual(place, { inView: true, marked: true });
      assert.strictEqual(await page.locator('#jump').innerText(), '↓ 回到最新');
      assert.strictEqual(await page.locator('#messages .msg-bot', { hasText: '上传模块的重构方案' }).count(), 0, 'the newest is not shown yet');
      await shot(page, 'x2-search-opened-at-phone-light');

      await mock('/__mock/say', { conversation: firstId, content: '搜索时新来的一条。' });
      await page.waitForTimeout(400);
      assert.strictEqual(await page.locator('#messages .msg-bot', { hasText: '搜索时新来的一条' }).count(), 0);

      for (let i = 0; i < 20 && await page.locator('#messages .msg-bot', { hasText: '搜索时新来的一条' }).count() === 0; i++) {
        await page.evaluate(function () { const t = document.getElementById('thread'); t.scrollTop = t.scrollHeight; });
        await page.waitForTimeout(250);
      }
      await page.locator('#messages .msg-bot', { hasText: '上传模块的重构方案' }).waitFor();
      await page.locator('#messages .msg-bot', { hasText: '搜索时新来的一条' }).waitFor();
      const ids = await page.evaluate(function () { return Array.prototype.map.call(document.querySelectorAll('#messages .msg[data-id]'), function (n) { return Number(n.dataset.id); }); });
      assert.ok(ids.every(function (v, i) { return i === 0 || v > ids[i - 1]; }), 'in order, no gap: ' + ids.join(','));

      await page.locator('#back-button').tap();
      await page.locator('#search-messages').tap();
      await page.locator('#search-hits .search-hit').first().waitFor();
      await page.locator('#search-hits .search-hit').nth(20).tap();
      await page.locator('#jump').waitFor();
      await page.locator('#jump').tap();
      await page.locator('#messages .msg-bot', { hasText: '搜索时新来的一条' }).waitFor();
      await page.waitForFunction(function () { const t = document.getElementById('thread'); return t.scrollHeight - t.scrollTop - t.clientHeight < 2; });
      await h.noProblems(page);
    });

    await step('search: inside one conversation from its menu, widened to all; nothing found; the search that stopped early says so and goes on', async function () {
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-search').tap();
      await page.locator('#search-layer').waitFor();
      assert.deepStrictEqual(await chosen(page), ['这个会话', '消息']);
      assert.strictEqual(await page.locator('#search-here-title').innerText(), FIRST);
      await page.locator('#search-text').fill('写盘');
      await page.locator('#search-go').tap();
      await page.locator('#search-hits .search-hit').first().waitFor();
      let hits = await hitsShown(page);
      assert.ok(hits.every(function (h) { return h.title === null; }), 'no title inside one conversation');
      await shot(page, 'x2-search-in-one-phone-light');
      await page.locator('#search-where .size-step').first().tap();
      await page.waitForFunction(function () { return document.querySelector('#search-hits .search-hit-title') !== null; });
      assert.deepStrictEqual(await chosen(page), ['所有会话', '消息']);
      await page.locator('#search-text').fill('一个不会出现的词组');
      await page.locator('#search-go').tap();
      await page.locator('#search-note', { hasText: '没有找到。' }).waitFor();
      await mock('/__mock/set', { search_cut: true });
      await page.locator('#search-text').fill('边界');
      await page.locator('#search-go').tap();
      await page.locator('#search-cut').waitFor();
      assert.match(await page.locator('#search-cut').innerText(), /^没查完：更早的还没看。\s*继续找$/);
      assert.ok(await page.locator('#search-more').isHidden());
      await shot(page, 'x2-search-cut-phone-light');
      await mock('/__mock/set', { search_cut: false });
      await page.locator('#search-on').tap();
      await page.waitForFunction(function () { return document.querySelectorAll('#search-hits .search-hit').length === 60; });
      hits = await hitsShown(page);
      assert.strictEqual(new Set(hits.map(function (h) { return h.message; })).size, 60);
      await page.keyboard.press('Escape');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('search, dark: the hits and the mark readable', async function () {
      await h.filter(page, '边界');
      await page.locator('#search-messages').tap();
      await page.locator('#search-hits .search-hit').first().waitFor();
      const text = await h.colours(page, '#search-hits .search-hit-text');
      assert.ok(h.contrast(text.fg, text.bg) >= 4.5, JSON.stringify(text));
      const mark = await h.colours(page, '#search-hits .search-match');
      assert.ok(h.contrast(mark.fg, mark.bg) >= 4.5, JSON.stringify(mark));
      await shot(page, 'x2-search-hits-phone-dark');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('search, desktop: the sheet in the middle; a hit opens beside the list', async function () {
      await h.filter(page, '边界');
      await page.locator('#search-messages').click();
      await page.locator('#search-hits .search-hit').first().waitFor();
      await shot(page, 'x2-search-hits-desktop-light');
      await page.locator('#search-hits .search-hit').nth(3).click();
      await h.convShown(page, FIRST);
      await h.settled(page);
      assert.ok(await page.locator('#list-pane').isVisible());
      await shot(page, 'x2-search-opened-at-desktop-light');
      await h.noProblems(page);
    });
    await context.close();




    const listed = function (page) {
      return page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#conv-list .conv-row'), function (row) {
          return (row.querySelector('.conv-pin').hidden ? '' : '📌') + row.querySelector('.conv-name').textContent;
        });
      });
    };
    const pinFromMenu = async function (page, title, label) {
      if (await page.locator('#back-button').isVisible()) await page.locator('#back-button').tap();
      await h.openConv(page, title);
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-pin').waitFor();
      assert.strictEqual(await page.locator('#conv-menu-pin').innerText(), label);
      await page.locator('#conv-menu-pin').tap();
      await page.locator('#conv-menu').waitFor({ state: 'hidden' });
      await page.locator('#back-button').tap();
    };
    context = await h.phone(browser);
    page = await h.start(context);
    await step('pinning: 置顶 in the conversation\'s menu; pinned ones first with a small pin, in the order pinned; 取消置顶 puts it back by its time', async function () {
      await mock('/__mock/asks', { scene: 'all' });
      await page.waitForFunction(function () { return document.querySelectorAll('#conv-list .conv-row').length >= 20; });
      const before = await listed(page);
      await pinFromMenu(page, '定时备份为什么慢', '置顶');
      await page.waitForFunction(function () { return !document.querySelector('#conv-list .conv-row .conv-pin').hidden; });
      await pinFromMenu(page, '周报数据核对', '置顶');
      await pinFromMenu(page, '把配置迁到 TOML', '置顶');
      await page.waitForFunction(function () { return document.querySelectorAll('#conv-list .conv-pin:not([hidden])').length === 3; });
      const after = await listed(page);
      assert.deepStrictEqual(after.slice(0, 3), ['📌定时备份为什么慢', '📌周报数据核对', '📌把配置迁到 TOML']);
      assert.deepStrictEqual(after.slice(3), before.filter(function (t) { return ['定时备份为什么慢', '周报数据核对', '把配置迁到 TOML'].indexOf(t) < 0; }));

      const id = Number(await h.row(page, '周报数据核对').getAttribute('data-id'));
      await mock('/__mock/say', { conversation: id, content: '又核对了一遍。' });
      await page.waitForTimeout(400);
      assert.deepStrictEqual((await listed(page)).slice(0, 3), ['📌定时备份为什么慢', '📌周报数据核对', '📌把配置迁到 TOML']);
      await page.evaluate(function () { document.getElementById('conv-scroll').scrollTop = 0; });
      await shot(page, 'x3-pinned-twenty-phone-light');
      await pinFromMenu(page, '定时备份为什么慢', '取消置顶');
      await page.waitForFunction(function () { return document.querySelectorAll('#conv-list .conv-pin:not([hidden])').length === 2; });
      const back = await listed(page);
      assert.deepStrictEqual(back.slice(0, 2), ['📌周报数据核对', '📌把配置迁到 TOML']);
      assert.strictEqual(back[back.length - 1].replace('📌', ''), before[before.length - 1].replace('📌', ''), 'back where its time puts it');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('pinning, dark, and on a wide screen: the mark is readable', async function () {
      await mock('/__mock/asks', { scene: 'all' });
      await page.waitForFunction(function () { return document.querySelectorAll('#conv-list .conv-row').length >= 20; });
      await pinFromMenu(page, '周报数据核对', '置顶');
      await pinFromMenu(page, '把配置迁到 TOML', '置顶');
      await page.waitForFunction(function () { return document.querySelectorAll('#conv-list .conv-pin:not([hidden])').length === 2; });
      const pin = await h.colours(page, '#conv-list .conv-pin:not([hidden])');
      assert.ok(h.contrast(pin.fg, pin.bg) >= 3, JSON.stringify(pin));
      await page.evaluate(function () { document.getElementById('conv-scroll').scrollTop = 0; });
      await shot(page, 'x3-pinned-twenty-phone-dark');
      await h.noProblems(page);
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);
    await step('a sign: the tab\'s title counts the conversations with something unread; 提醒音 is off until turned on, then sounds once per answer elsewhere, never for the one on screen or a progress card', async function () {
      const unread = await page.locator('#conv-list .conv-row.is-unread').count();
      assert.ok(unread >= 1, 'the mock has an unread one');
      assert.strictEqual(await page.title(), '(' + unread + ') 我的魔杖');
      const other = Number(await h.row(page, RUNNING).getAttribute('data-id'));
      const here = Number(await h.row(page, FIRST).getAttribute('data-id'));
      await h.openConv(page, FIRST);

      await mock('/__mock/say', { conversation: other, content: '另一个会话的回答（关着提醒音）。' });
      await page.waitForFunction(function (n) { return document.title === '(' + n + ') 我的魔杖'; }, unread + 1);
      assert.strictEqual(await page.evaluate(function () { return window.__soundAsked || 0; }), 0);

      await page.locator('#back-button').tap();
      await page.locator('#menu-button').tap();
      await page.locator('#sound-steps [data-sound="off"][aria-checked="true"]').waitFor();
      await page.locator('#sound-steps [data-sound="on"]').tap();
      assert.strictEqual(await page.locator('#sound-steps [data-sound="on"]').getAttribute('aria-checked'), 'true');
      await shot(page, 'x5-sound-menu-phone-light');
      await page.locator('#menu-close').tap();
      await h.openConv(page, FIRST);
      await mock('/__mock/say', { conversation: other, content: '另一个会话的回答。' });
      await page.waitForFunction(function () { return window.__soundAsked === 1; });
      await mock('/__mock/say', { conversation: other, content: '**进度**', kind: 'progress' });
      await mock('/__mock/say', { conversation: here, content: '眼前这个会话的回答。' });
      await page.locator('#messages .msg-bot', { hasText: '眼前这个会话的回答' }).waitFor();
      await page.waitForTimeout(300);
      assert.strictEqual(await page.evaluate(function () { return window.__soundAsked; }), 1, 'not for a progress card, not for the one on screen');
      console.log('     (sounds actually made: ' + await page.evaluate(function () { return window.__sounded || 0; }) + ')');

      await page.reload();
      await h.convShown(page, FIRST);
      assert.strictEqual(await page.locator('#sound-steps [data-sound="on"]').getAttribute('aria-checked'), 'true');

      if (await page.locator('#back-button').isVisible()) await page.locator('#back-button').tap();
      const before = await page.title();
      await h.openConv(page, RUNNING);
      await page.waitForFunction(function (old) { return document.title !== old; }, before);
      await h.noProblems(page);
    });
    await context.close();




    const subdirs = function (page) {
      return page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#new-subdirs .subdir-row'), function (b) { return b.textContent; });
      });
    };
    context = await h.phone(browser);
    page = await h.start(context);
    await step('new conversation: under a chosen directory its directories, one tap each to go down, ↑ to go up; cut said; the effort goes with the form', async function () {
      await page.locator('#new-button').tap();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      await page.locator('#new-dirs .dir-row[data-kind="root"]').first().tap();
      await page.locator('#new-subdirs .subdir-row').first().waitFor();
      assert.strictEqual(await page.locator('#new-subdirs-head').innerText(), '「projects」下面的目录：');
      let names = await subdirs(page);
      assert.deepStrictEqual(names.slice(0, 3), ['a-directory-with-quite-a-long-name', 'archive-2025', 'docs-site']);
      assert.strictEqual(names[names.length - 1], '.shared', 'dot-names last');
      assert.ok(names.indexOf('↑ 上一级') < 0, 'no way up above the root that was chosen');
      await page.locator('#new-subdirs .subdir-row', { hasText: /^harbor-api$/ }).tap();
      await page.waitForFunction(function () { return document.getElementById('new-cwd').value === '/srv/projects/harbor-api'; });
      await page.waitForFunction(function () { return document.querySelectorAll('#new-subdirs .subdir-row').length === 6; });
      names = await subdirs(page);
      assert.deepStrictEqual(names, ['↑ 上一级', 'deploy', 'harbor', 'migrations', 'tests', '.github']);
      await shot(page, 'x6-new-subdirs-phone-light');
      await page.locator('#new-subdirs .subdir-row', { hasText: /^harbor$/ }).tap();
      await page.waitForFunction(function () { return document.getElementById('new-cwd').value === '/srv/projects/harbor-api/harbor'; });
      await page.locator('#new-subdirs .subdir-row', { hasText: 'auth' }).waitFor();
      await page.locator('#new-subdirs .subdir-up').tap();
      await page.waitForFunction(function () { return document.getElementById('new-cwd').value === '/srv/projects/harbor-api'; });
      await page.locator('#new-subdirs .subdir-row', { hasText: /^tests$/ }).tap();
      await page.locator('#new-subdirs-note', { hasText: '下面没有目录。' }).waitFor();
      await mock('/__mock/set', { dirs_cut: true });
      await page.locator('#new-subdirs .subdir-up').tap();
      await page.locator('#new-subdirs-note', { hasText: '只列出了前面一部分' }).waitFor();
      await mock('/__mock/set', { dirs_cut: false });
      await h.fitsWidth(page, '#new-layer *');
      await page.locator('#new-cancel').tap();
      await h.noProblems(page);
    });

    await step('a row the service marks confirm is asked once before it goes; rewind only to look is not asked', async function () {
      await h.openConv(page, FIRST);
      await page.locator('#more-button').tap();
      await page.locator('#tools-groups .tools-group .tool').first().waitFor();
      await page.locator('#tools-groups .tool', { hasText: /^压缩…$/ }).tap();
      await page.locator('#prompt-layer').waitFor();
      await page.locator('#prompt-ok').tap();
      await page.locator('#ask-layer').waitFor();
      assert.strictEqual(await page.locator('#ask-text').innerText(), '确定要压缩？这一步做了就收不回。');
      await shot(page, 'x6-confirm-compact-phone-light');
      await page.locator('#ask-no').tap();
      await page.locator('#ask-layer').waitFor({ state: 'hidden' });
      assert.deepStrictEqual((await h.mockState()).actions, [], 'not sent when refused');
      await page.locator('#prompt-layer').waitFor({ state: 'hidden' });
      await page.locator('#more-button').tap();
      await page.locator('#tools-groups .tools-group .tool').first().waitFor();
      await page.locator('#tools-groups .tool', { hasText: /^回退…$/ }).tap();
      await page.locator('#prompt-layer').waitFor();
      await page.locator('#prompt-input').fill('-2 预览');
      await page.locator('#prompt-ok').tap();
      await page.locator('#messages .msg-action', { hasText: '你点了：回退' }).waitFor();
      assert.ok(await page.locator('#ask-layer').isHidden(), 'a look is not asked');
      assert.deepStrictEqual((await h.mockState()).actions, ['/bot rewind -2 预览']);
      await h.noProblems(page);
    });

    await step('the palette says why a list is empty in the service\'s word; a message stored while the Bot is away carries its mark from its own view', async function () {

      await page.locator('#back-button').tap();
      await h.openConv(page, RUNNING);
      await page.locator('#text').fill('/');

      await page.locator('#palette .palette-note', { hasText: '这个 CLI 没有能在这里用的命令。' }).waitFor();
      assert.strictEqual(await page.locator('#palette .palette-note').innerText(), '这个 CLI 没有能在这里用的命令。');
      await page.locator('#text').fill('');

      h.expectStatus(/status of 502/);
      await mock('/__mock/set', { bot_away: true });
      await page.locator('#bot-bar').waitFor();
      await page.locator('#text').fill('趁 Bot 不在发的一句');
      await page.locator('#send-button').tap();
      const mine = page.locator('#messages .msg-me', { hasText: '趁 Bot 不在发的一句' });
      await mine.locator('.away-mark').waitFor();
      await page.reload();
      await h.convShown(page, RUNNING);
      await page.locator('#messages .msg-me', { hasText: '趁 Bot 不在发的一句' }).locator('.away-mark').waitFor();
      await mock('/__mock/set', { bot_away: false });
      await page.locator('#bot-bar').waitFor({ state: 'hidden' });
      await page.waitForFunction(function () { return !document.querySelector('#messages .away-mark'); });
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser);
    page = await h.start(context);
    await step('分叉 in the conversation\'s menu: the branch opens with the Bot\'s word; a refusal in the service\'s words under the line', async function () {
      const fork = async function (title) {
        if (await page.locator('#back-button').isVisible()) await page.locator('#back-button').tap();
        await h.openConv(page, title);
        await page.locator('#conv-more').tap();
        await page.locator('#conv-menu-fork').tap();
        await page.locator('#prompt-layer').waitFor();
      };
      await fork(RUNNING);
      assert.strictEqual(await page.locator('#prompt-title').innerText(), '分叉出一个新会话');
      h.expectStatus(/status of 409/);
      await page.locator('#prompt-ok').tap();
      await page.locator('#prompt-error', { hasText: '有任务正在运行，等它结束后再分叉' }).waitFor();
      await shot(page, 'x6-fork-refused-phone-light');
      await page.locator('#prompt-cancel').tap();
      await fork('周报数据核对');
      await page.locator('#prompt-ok').tap();
      await page.locator('#prompt-error', { hasText: '这种会话不能分叉' }).waitFor();
      await page.locator('#prompt-cancel').tap();
      await fork(FIRST);
      await shot(page, 'x6-fork-form-phone-light');
      await page.locator('#prompt-ok').tap();
      await h.convShown(page, FIRST + ' 支线');
      await page.locator('#messages .msg-bot', { hasText: '分出来的新会话' }).waitFor();
      page.problems = page.problems.filter(function (p) { return !/status of 409/.test(p); });
      await h.noProblems(page);
    });

    await step('the archive: 归档的会话 in the menu lists them; 取出 brings one back to the list; a title taken meanwhile is said under its row', async function () {
      await page.locator('#back-button').tap();
      await h.openConv(page, '定时备份为什么慢');
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-archive').tap();
      await page.locator('#ask-yes').tap();
      await page.waitForFunction(function () {
        return !Array.prototype.some.call(document.querySelectorAll('#conv-list .conv-name'), function (n) { return n.textContent === '定时备份为什么慢'; });
      });
      if (await page.locator('#back-button').isVisible()) await page.locator('#back-button').tap();
      await page.locator('#menu-button').tap();
      await page.locator('#menu-archive').tap();
      await page.locator('#archive-list .archive-item').first().waitFor();
      const names = await page.locator('#archive-list .archive-name').allInnerTexts();
      assert.ok(names.indexOf('定时备份为什么慢') >= 0, names.join('|'));
      await shot(page, 'x6-archive-phone-light');
      await page.locator('#archive-list .archive-item', { hasText: '定时备份为什么慢' }).locator('.archive-out').tap();
      await page.locator('#toast', { hasText: '已取出：定时备份为什么慢' }).waitFor();
      assert.strictEqual(await page.locator('#archive-list .archive-item', { hasText: '定时备份为什么慢' }).count(), 0);
      await page.locator('#archive-close').tap();
      await h.row(page, '定时备份为什么慢').waitFor();

      await h.openConv(page, '定时备份为什么慢');
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-archive').tap();
      await page.locator('#ask-yes').tap();
      await page.waitForFunction(function () { return !document.querySelector('#conv-title') || document.getElementById('conv').hidden || document.getElementById('conv-title').textContent !== '定时备份为什么慢'; });
      await mock('/__mock/conversation', { id: Number(await h.row(page, '图片压缩质量对比').getAttribute('data-id')), title: '定时备份为什么慢' });
      if (await page.locator('#back-button').isVisible()) await page.locator('#back-button').tap();
      await page.locator('#menu-button').tap();
      await page.locator('#menu-archive').tap();
      h.expectStatus(/status of 400/);
      await page.locator('#archive-list .archive-item', { hasText: '定时备份为什么慢' }).locator('.archive-out').tap();
      await page.locator('#archive-list .archive-error', { hasText: '先给其中一个改名' }).waitFor();
      await shot(page, 'x6-archive-taken-phone-light');
      page.problems = page.problems.filter(function (p) { return !/status of 400/.test(p); });
      await h.noProblems(page);
    });

    await step('a long press on a row: the menu with 置顶 and 归档; archived from there, and taken back; a scroll and a tap are none', async function () {
      const ctx = await h.phone(browser, { viewport: { width: 360, height: 560 } });
      const view = await h.start(ctx);
      const menu = view.locator('#conv-menu');
      const TITLE = '周报数据核对';
      const rows = function () { return view.locator('#conv-menu .sheet-row:visible').allInnerTexts(); };
      await h.press(view, h.row(view, TITLE), 700);
      await menu.waitFor();
      await view.waitForTimeout(400);
      assert.ok(await menu.isVisible(), 'it stays when the finger lifts');
      assert.strictEqual(await view.locator('#app').getAttribute('data-view'), 'list', 'and the conversation is not opened');
      assert.strictEqual(await view.evaluate(function () { return String(window.getSelection()); }), '', 'nothing is selected');
      assert.strictEqual(await view.locator('#conv-menu-title').innerText(), TITLE);
      assert.deepStrictEqual(await rows(), ['置顶', '归档']);
      await view.goBack();
      await menu.waitFor({ state: 'hidden' });

      await h.press(view, h.row(view, TITLE), 900, [0, -60]);
      assert.ok(await menu.isHidden(), 'a scroll');
      assert.ok(await view.evaluate(function () { return document.getElementById('conv-scroll').scrollTop; }) > 20, 'it did scroll');
      await view.evaluate(function () { document.getElementById('conv-scroll').scrollTop = 0; });

      await h.press(view, h.row(view, TITLE), 700);
      await menu.waitFor();
      await view.locator('#conv-menu-pin').tap();
      await view.waitForFunction(function (title) { return document.querySelector('#conv-list .conv-name').textContent === title; }, TITLE);
      await h.press(view, h.row(view, TITLE), 700);
      await menu.waitFor();
      assert.deepStrictEqual(await rows(), ['取消置顶', '归档']);

      await view.locator('#conv-menu-archive').tap();
      await view.locator('#ask-layer').waitFor();
      assert.strictEqual(await view.locator('#ask-text').innerText(), '归档这个会话？它不再出现在列表里，CLI 那边的会话记录还留着。');
      await view.locator('#ask-yes').tap();
      await h.row(view, TITLE).waitFor({ state: 'detached' });
      await view.locator('#menu-button').tap();
      await view.locator('#menu-archive').tap();
      const kept = view.locator('#archive-list .archive-item', { hasText: TITLE });
      await kept.waitFor();
      await h.press(view, kept, 700);
      assert.ok(await menu.isHidden(), 'nothing new on a row of the archive');
      await kept.locator('.archive-out').tap();
      await view.locator('#archive-close').tap();
      await h.row(view, TITLE).waitFor();
      await view.locator('#archive-layer').waitFor({ state: 'hidden' });

      await h.row(view, TITLE).tap();
      await h.convShown(view, TITLE);
      await h.noProblems(view);
      await ctx.close();
    });

    await step('the row\'s menu with a mouse and on a keyboard: the secondary button, the menu key; the open conversation archived from its row closes', async function () {
      const ctx = await h.desktop(browser);
      const view = await h.start(ctx);
      const menu = view.locator('#conv-menu');
      await h.openConv(view, FIRST);
      await h.row(view, '周报数据核对').click({ button: 'right' });
      await menu.waitFor();
      assert.strictEqual(await view.locator('#conv-menu-title').innerText(), '周报数据核对', 'the row\'s, not the open one\'s');
      await view.keyboard.press('Escape');
      await menu.waitFor({ state: 'hidden' });
      assert.strictEqual(await view.locator('#conv-title').innerText(), FIRST);
      await h.row(view, FIRST).focus();
      await view.keyboard.press('Shift+F10');
      if (await menu.isHidden()) await view.keyboard.press('ContextMenu');
      await menu.waitFor();
      assert.strictEqual(await view.locator('#conv-menu-title').innerText(), FIRST);
      await view.locator('#conv-menu-archive').click();
      await view.locator('#ask-yes').click();
      await h.row(view, FIRST).waitFor({ state: 'detached' });
      await view.locator('#conv-none').waitFor();
      await h.noProblems(view);
      await ctx.close();
    });
    await context.close();




    context = await h.phone(browser);
    page = await h.start(context);
    await step('workers: each under the conversation it is of, indented, its number and how its last turn ended; a new state moves nothing', async function () {
      const parent = Number(await h.row(page, FIRST).getAttribute('data-id'));
      await mock('/__mock/worker', { of: parent, number: 2, state: 'running', busy: true });
      await mock('/__mock/worker', { of: parent, number: 1, state: 'done' });
      await mock('/__mock/worker', { of: parent, number: 3, state: 'full' });
      await mock('/__mock/worker', { of: 9999, number: 1, state: 'failed', title: '没有上级的 worker' });

      await page.locator('#conv-list .conv-fold').tap();
      await page.waitForFunction(function () { return document.querySelectorAll('#conv-list .conv-item.is-worker').length === 3; });
      const rows = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#conv-list .conv-item'), function (item) {
          const mark = item.querySelector('.conv-worker');
          return [item.querySelector('.conv-name').textContent, item.classList.contains('is-worker'), mark.hidden ? '' : mark.textContent,
            item.querySelector('.conv-where').textContent];
        });
      });
      const at = rows.findIndex(function (r) { return r[0] === FIRST; });

      const whose = '「' + FIRST + '」的 worker · ';
      assert.deepStrictEqual(rows.slice(at, at + 4).map(function (r) { return r.slice(0, 3).concat([r[3].startsWith('「') ? r[3] : '(dir)']); }), [
        [FIRST, false, '', '(dir)'],
        [FIRST + ' · w1', true, '完成', whose + '完成'],
        [FIRST + ' · w2', true, '在跑', whose + '在跑'],
        [FIRST + ' · w3', true, '额度满，等你', whose + '额度满，等你'],
      ]);
      const alone = rows.filter(function (r) { return r[0] === '没有上级的 worker'; })[0];
      assert.deepStrictEqual(alone, ['没有上级的 worker', false, 'w1 · 出错', 'Bot 派出的 worker · 出错']);
      await mock('/__mock/worker', { of: parent, number: 2, state: 'done', busy: false });
      await page.waitForFunction(function () {
        return Array.prototype.some.call(document.querySelectorAll('#conv-list .conv-worker'), function (n) { return n.textContent === '完成' && n.closest('.conv-row').querySelector('.conv-name').textContent.endsWith('w2'); });
      });
      assert.ok(await page.evaluate(function () {
        return Array.prototype.some.call(document.querySelectorAll('#conv-list .conv-row'), function (b) {
          return b.querySelector('.conv-name').textContent.endsWith('w2') && b.querySelector('.conv-where').textContent.endsWith('」的 worker · 完成');
        });
      }), 'the line under the title follows the state');
      await h.fitsWidth(page, '#conv-list *');
      await page.evaluate(function (t) {
        const rowsNow = document.querySelectorAll('#conv-list .conv-item');
        for (const r of rowsNow) { if (r.querySelector('.conv-name').textContent === t) { r.scrollIntoView({ block: 'start' }); break; } }
      }, FIRST);
      await shot(page, 'x8-workers-phone-light');
      await h.noProblems(page);
    });
    await context.close();


    const FOLD_SHOTS = process.env.FOLD_SHOTS || SHOTS;
    fs.mkdirSync(FOLD_SHOTS, { recursive: true });
    async function foldShot(name) {
      await h.settled(page);
      await page.screenshot({ path: path.join(FOLD_SHOTS, name + '.png') });
    }

    function foldSeen(title) {
      return page.evaluate(function (wanted) {
        const items = Array.prototype.slice.call(document.querySelectorAll('#conv-list > li'));
        const at = items.findIndex(function (li) { const n = li.querySelector('.conv-name'); return n && n.textContent === wanted; });
        const next = items[at + 1];
        const button = next && next.querySelector('.conv-fold');
        if (!button) return null;
        const asks = button.querySelector('.flag-asks');
        const warn = button.querySelector('.fold-warn');
        return {
          label: button.querySelector('.fold-label').textContent,
          expanded: button.getAttribute('aria-expanded'),
          warn: warn.hidden ? '' : warn.textContent,
          unread: !button.querySelector('.flag-unread').hidden,
          asks: asks && !asks.hidden ? asks.textContent : '',
          workers: document.querySelectorAll('#conv-list .conv-item.is-worker').length,
          after: items.slice(at + 2).filter(function (li) { return li.classList.contains('is-worker'); }).length,
        };
      }, title);
    }
    async function foldIs(want, title) {
      const got = { v: null };
      for (let i = 0; i < 100; i += 1) {
        got.v = await foldSeen(title || FIRST);
        if (got.v && Object.keys(want).every(function (k) { return got.v[k] === want[k]; })) return got.v;
        await page.waitForTimeout(50);
      }
      assert.fail('the fold: wanted ' + JSON.stringify(want) + ', saw ' + JSON.stringify(got.v));
    }
    let workerIds = [];
    context = await h.phone(browser);
    page = await h.start(context);
    await step('workers fold: closed by default, the count and how many run; opens and closes', async function () {
      const parent = Number(await h.row(page, FIRST).getAttribute('data-id'));
      workerIds = [];
      workerIds.push((await mock('/__mock/worker', { of: parent, number: 1, state: 'done' })).id);
      workerIds.push((await mock('/__mock/worker', { of: parent, number: 2, state: 'running', busy: true })).id);
      workerIds.push((await mock('/__mock/worker', { of: parent, number: 3, state: 'stopped' })).id);
      await foldIs({ label: '🧰 3 个 worker · 1 个在跑', expanded: 'false', warn: '', unread: false, asks: '', workers: 0 });
      await mock('/__mock/worker', { of: parent, number: 2, state: 'done', busy: false });
      await foldIs({ label: '🧰 3 个 worker', workers: 0 });
      await page.locator('#conv-list .conv-fold').tap();
      await foldIs({ expanded: 'true', workers: 3, after: 3 });
      await page.locator('#conv-list .conv-fold').tap();
      await foldIs({ expanded: 'false', workers: 0 });

      await page.locator('#conv-list .conv-fold').focus();
      await page.keyboard.press('Enter');
      await foldIs({ expanded: 'true', workers: 3 });
      await page.keyboard.press('Enter');
      await foldIs({ expanded: 'false', workers: 0 });
      await h.noProblems(page);
    });

    await step('workers fold: while closed it carries what its workers carry (unread, the questions summed, full, failed)', async function () {
      await mock('/__mock/conversation', { id: workerIds[0], unread: true });
      await foldIs({ unread: true, workers: 0 });
      await mock('/__mock/conversation', { id: workerIds[1], asks_open: 2 });
      await mock('/__mock/conversation', { id: workerIds[2], asks_open: 1 });
      await foldIs({ asks: '❓3', workers: 0 });
      const parent = Number(await h.row(page, FIRST).getAttribute('data-id'));
      await mock('/__mock/worker', { of: parent, number: 3, state: 'full' });
      await foldIs({ warn: '额度满，等你', workers: 0 });
      await mock('/__mock/worker', { of: parent, number: 1, state: 'failed' });
      await foldIs({ warn: '额度满，等你 · 出错', workers: 0 });
      await page.evaluate(function (t) {
        for (const r of document.querySelectorAll('#conv-list .conv-item')) { if (r.querySelector('.conv-name').textContent === t) { r.scrollIntoView({ block: 'start' }); break; } }
      }, FIRST);
      await h.fitsWidth(page, '#conv-list *');
      await page.evaluate(function () { document.activeElement.blur(); });
      await foldShot('fold-closed-phone-light');
      await page.locator('#conv-list .conv-fold').tap();
      await foldIs({ expanded: 'true', workers: 3 });
      await foldShot('fold-open-phone-light');
      await h.noProblems(page);
    });

    await step('workers fold: the search shows matching workers as rows; the choice survives a reload', async function () {
      await h.filter(page, 'w2');
      await page.waitForFunction(function () { return !document.querySelector('#conv-list .conv-fold') && document.querySelectorAll('#conv-list .conv-item.is-worker').length === 0 && document.querySelectorAll('#conv-list .conv-row').length === 1; });
      assert.strictEqual(await page.locator('#conv-list .conv-name').textContent(), FIRST + ' · w2');
      await h.filter(page, FIRST);
      await page.waitForFunction(function () { return !document.querySelector('#conv-list .conv-fold') && document.querySelectorAll('#conv-list .conv-item.is-worker').length === 3; });
      await h.filter(page, '');
      await foldIs({ expanded: 'true', workers: 3 });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await foldIs({ expanded: 'true', workers: 3 });
      await page.locator('#conv-list .conv-fold').tap();
      await foldIs({ expanded: 'false', workers: 0 });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await foldIs({ expanded: 'false', workers: 0 });
      assert.strictEqual(await page.evaluate(function () { return localStorage.getItem('zcb.console.folds'); }), null, 'nothing opened: nothing kept');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('workers fold, dark: twelve workers in mixed states, closed and open', async function () {
      const parent = Number(await h.row(page, FIRST).getAttribute('data-id'));
      await mock('/__mock/workers', { of: parent, count: 12 });
      await foldIs({ label: '🧰 12 个 worker · 3 个在跑', warn: '额度满，等你 · 出错', unread: true, asks: '❓1', workers: 0 });
      const c = await h.colours(page, '#conv-list .fold-label');
      assert.ok(h.contrast(c.fg, c.bg) >= 4.5, 'the label readable: ' + JSON.stringify(c));
      const w = await h.colours(page, '#conv-list .fold-warn');
      assert.ok(h.contrast(w.fg, w.bg) >= 4.5, 'the warning readable: ' + JSON.stringify(w));
      await foldShot('fold-closed-phone-dark');
      await page.locator('#conv-list .conv-fold').tap();
      await foldIs({ expanded: 'true', workers: 12 });
      await foldShot('fold-open-phone-dark');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('workers fold, wide: the open worker\'s fold stays open, also when it was opened from elsewhere', async function () {
      const parent = Number(await h.row(page, FIRST).getAttribute('data-id'));
      const ids = (await mock('/__mock/workers', { of: parent, count: 12 })).ids;
      await foldIs({ label: '🧰 12 个 worker · 3 个在跑', expanded: 'false', workers: 0 });

      const cut = await page.evaluate(function () {
        return ['.fold-count', '.fold-running', '.fold-warn'].filter(function (selector) {
          const node = document.querySelector('#conv-list ' + selector);
          const box = node.getBoundingClientRect();
          const row = node.closest('.conv-fold').getBoundingClientRect();
          return node.hidden || !box.width || node.scrollWidth > node.clientWidth || box.right > row.right + 0.5;
        });
      });
      assert.deepStrictEqual(cut, [], 'seen whole in the wide layout\'s column');
      await foldShot('fold-closed-wide');
      await page.locator('#conv-list .conv-fold').click();
      await foldIs({ expanded: 'true', workers: 12 });
      await h.openConv(page, FIRST + ' · w5');

      await page.locator('#conv-list .conv-fold').click();
      await foldIs({ expanded: 'true', workers: 12 });
      assert.ok(await page.locator('#conv-list .conv-row.is-open', { hasText: FIRST + ' · w5' }).isVisible());
      await foldShot('fold-open-wide');


      await page.evaluate(function (id) {
        localStorage.removeItem('zcb.console.folds');
        sessionStorage.setItem('zcb.console.open', String(id));
      }, ids[7]);
      await page.reload();
      await h.convShown(page, FIRST + ' · w8');
      await foldIs({ expanded: 'true', workers: 12 });
      assert.ok(await page.locator('#conv-list .conv-row.is-open', { hasText: FIRST + ' · w8' }).isVisible());

      await h.openConv(page, RUNNING);
      await foldIs({ expanded: 'false', workers: 0 });
      await h.noProblems(page);
    });
    await context.close();




    const THEME_SHOTS = process.env.FOLD_SHOTS || SHOTS;
    fs.mkdirSync(THEME_SHOTS, { recursive: true });
    async function themeShot(name) {
      await h.settled(page);
      await page.screenshot({ path: path.join(THEME_SHOTS, name + '.png') });
    }

    const isDark = function (colour) {
      assert.ok(/^rgb\(/.test(colour), 'an opaque colour: ' + colour);
      return h.contrast(colour, 'rgb(0, 0, 0)') < h.contrast(colour, 'rgb(255, 255, 255)');
    };
    async function themeSeen() {
      return page.evaluate(function () {
        const bars = Array.prototype.map.call(document.querySelectorAll('meta[name="theme-color"]'), function (m) { return m.getAttribute('content'); });
        return {
          attr: document.documentElement.getAttribute('data-theme'),
          scheme: document.querySelector('meta[name="color-scheme"]').getAttribute('content'),
          bars: bars,
          body: getComputedStyle(document.body).backgroundColor,
          stored: localStorage.getItem('zcb.console.theme'),
          checked: Array.prototype.filter.call(document.querySelectorAll('#theme-steps .size-step'), function (b) { return b.getAttribute('aria-checked') === 'true'; }).map(function (b) { return b.textContent; }),
        };
      });
    }
    async function chooseTheme(label) {
      if (!(await page.locator('#theme-steps').isVisible())) {
        await page.locator('#menu-button').tap();
        await page.locator('#theme-steps').waitFor();
      }
      await page.locator('#theme-steps .size-step', { hasText: label }).tap();
    }
    async function closeMenuIfOpen() {
      if (await page.locator('#menu-close').isVisible()) await page.locator('#menu-close').tap();
      await page.locator('#menu-close').waitFor({ state: 'hidden' });
    }

    context = await h.phone(browser);
    page = await h.start(context);
    await step('theme: on a light system choose 深色: the root, the metas, the list, a card and a code block are dark; a reload has no light frame; 跟随系统 is light again', async function () {
      await page.locator('#menu-button').tap();
      await page.locator('#theme-steps').waitFor();
      assert.deepStrictEqual(await page.locator('#theme-steps .size-step').allTextContents(), ['跟随系统', '浅色', '深色']);
      assert.strictEqual(await page.locator('#menu-theme .menu-line').textContent(), '外观');
      let seen = await themeSeen();
      assert.deepStrictEqual([seen.attr, seen.scheme, seen.bars, seen.stored, seen.checked], [null, 'light dark', ['#f6f6f4', '#0e0f12'], null, ['跟随系统']]);
      assert.ok(!isDark(seen.body), 'light at first: ' + seen.body);
      await page.locator('#theme-steps').scrollIntoViewIfNeeded();
      await themeShot('theme-menu-phone-light');
      await chooseTheme('深色');
      seen = await themeSeen();
      assert.deepStrictEqual([seen.attr, seen.scheme, seen.bars, seen.stored, seen.checked], ['dark', 'dark', ['#0e0f12', '#0e0f12'], 'dark', ['深色']]);
      assert.strictEqual(seen.body, 'rgb(14, 15, 18)', 'the dark page at once, no reload');
      assert.strictEqual(await page.evaluate(function () { return window.matchMedia('(prefers-color-scheme: dark)').matches; }), false, 'the system is still light');
      await themeShot('theme-menu-phone-dark-chosen');
      await closeMenuIfOpen();
      const list = await h.colours(page, '#conv-list .conv-name');
      assert.ok(isDark(list.bg) && h.contrast(list.fg, list.bg) >= 7, 'the list: ' + JSON.stringify(list));
      await h.openConv(page, FIRST);
      await h.settled(page);
      const dark = await page.evaluate(function () {
        const bg = function (selector) { const n = document.querySelector(selector); return n ? getComputedStyle(n).backgroundColor : null; };
        return { card: bg('#messages .msg-card .card'), code: bg('#messages .msg-bot .code-block') };
      });
      dark.conv = (await h.colours(page, '#conv-title')).bg;
      assert.ok(dark.card && dark.code && isDark(dark.card) && isDark(dark.code) && isDark(dark.conv), JSON.stringify(dark));
      assert.strictEqual(dark.code, 'rgb(33, 37, 43)', 'the code block has the dark --code-bg');
      const code = await h.colours(page, '#messages .msg-bot pre code');
      assert.ok(h.contrast(code.fg, code.bg) >= 7, 'code readable: ' + JSON.stringify(code));
      await page.evaluate(function () {
        const t = document.getElementById('thread');
        const pre = document.querySelector('#messages .msg-bot pre');
        t.scrollTop += pre.getBoundingClientRect().top - t.getBoundingClientRect().top - 120;
      });
      await themeShot('theme-conversation-dark-on-light-system-phone');

      await page.addInitScript(function () {
        window.__themeAt = {};
        const note = function () {
          if (!('body' in window.__themeAt) && document.body) window.__themeAt.body = document.documentElement.getAttribute('data-theme');
          if (!('row' in window.__themeAt) && document.querySelector('.conv-row')) window.__themeAt.row = document.documentElement.getAttribute('data-theme');
        };
        new MutationObserver(note).observe(document, { childList: true, subtree: true });
      });
      await page.goBack();
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      assert.deepStrictEqual(await page.evaluate(function () { return window.__themeAt; }), { body: 'dark', row: 'dark' });
      seen = await themeSeen();
      assert.deepStrictEqual([seen.attr, seen.scheme, seen.bars, seen.body], ['dark', 'dark', ['#0e0f12', '#0e0f12'], 'rgb(14, 15, 18)']);
      await chooseTheme('跟随系统');
      seen = await themeSeen();
      assert.deepStrictEqual([seen.attr, seen.scheme, seen.bars, seen.stored, seen.checked], [null, 'light dark', ['#f6f6f4', '#0e0f12'], null, ['跟随系统']]);
      assert.strictEqual(seen.body, 'rgb(246, 246, 244)', 'light again');
      await closeMenuIfOpen();
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('theme: on a dark system choose 浅色: light, the metas light; kept over a reload', async function () {
      let seen = await themeSeen();
      assert.ok(isDark(seen.body), 'dark by the system at first: ' + seen.body);
      await chooseTheme('浅色');
      seen = await themeSeen();
      assert.deepStrictEqual([seen.attr, seen.scheme, seen.bars, seen.stored, seen.checked], ['light', 'light', ['#f6f6f4', '#f6f6f4'], 'light', ['浅色']]);
      assert.strictEqual(seen.body, 'rgb(246, 246, 244)');
      await closeMenuIfOpen();
      await h.openConv(page, FIRST);
      const card = await page.evaluate(function () { return getComputedStyle(document.querySelector('#messages .msg-card .card')).backgroundColor; });
      assert.ok(!isDark(card), 'a card light: ' + card);
      await page.reload();
      await h.convShown(page, FIRST);
      seen = await themeSeen();
      assert.deepStrictEqual([seen.attr, seen.body], ['light', 'rgb(246, 246, 244)']);
      await h.noProblems(page);
    });
    await context.close();




    const INSTALLED = '3f2a9c1e' + '0'.repeat(32);
    const HEAD = '9e8d7c6b' + '1'.repeat(32);
    const PREVIOUS = '1a2b3c4d' + '2'.repeat(32);
    const RELEASE_SHOTS = process.env.RELEASE_SHOTS || SHOTS;
    fs.mkdirSync(RELEASE_SHOTS, { recursive: true });
    async function releaseShot(name) {
      await h.settled(page);
      await page.screenshot({ path: path.join(RELEASE_SHOTS, name + '.png') });
    }
    async function openRelease() {
      if (await page.locator('#release-layer').isVisible()) return;
      await page.locator('#menu-button').tap();
      await page.locator('#menu-release').tap();
      await page.locator('#release-layer').waitFor();
    }


    async function giveCode(digits) {
      await page.waitForFunction(function () {
        return !document.getElementById('code-layer').hidden && document.getElementById('code-input').value === '' &&
          !document.getElementById('code-ok').disabled;
      });
      const before = (await h.mockState()).release_codes.length;
      await page.locator('#code-input').fill(digits || '123456');
      await page.locator('#code-ok').tap();
      for (let i = 0; i < 100 && (await h.mockState()).release_codes.length === before; i += 1) await page.waitForTimeout(50);
    }
    const said = function () { return page.locator('#release-body .release-line').textContent(); };

    context = await h.phone(browser);
    page = await h.start(context);
    await step('release: a member\'s menu has no row 版本; the owner\'s has it', async function () {
      await mock('/__mock/set', { member: true });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.locator('#menu-button').tap();
      await page.locator('#menu-close').waitFor();
      assert.strictEqual(await page.locator('#menu-release').isVisible(), false, 'a member sees no row');
      await page.locator('#menu-close').tap();
      await mock('/__mock/set', { member: false });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.locator('#menu-button').tap();
      await page.locator('#menu-release').waitFor();
      assert.strictEqual((await page.locator('#menu-release').textContent()).trim(), '版本');
      await page.locator('#menu-close').tap();
      await h.noProblems(page);
    });

    await step('release: the sheet with new commits, newest first; a title that looks like markup stays text; 还有更多', async function () {
      await openRelease();
      await page.locator('#release-body .release-commit').nth(2).waitFor();
      assert.strictEqual(await page.locator('#release-installed').textContent(), '现在的版本 3f2a9c1');
      assert.strictEqual(await page.locator('#release-installed').getAttribute('title'), INSTALLED);
      assert.strictEqual(await page.locator('#release-body .release-repo').textContent(), '有 3 个新提交');
      assert.strictEqual(await page.locator('#release-body .release-agents').textContent(), '这些说明是 agent 写的，不是代码审查');
      const subjects = await page.locator('#release-body .release-subject').allTextContents();
      assert.deepStrictEqual(subjects, ['页面：版本一行可以发布新版本', '<img src=x onerror=alert(1)> **不是** Markdown', '服务：读根的状态文件']);
      assert.strictEqual(await page.locator('#release-layer img, #release-layer strong, #release-layer b').count(), 0, 'no markup from a title');
      assert.match(await page.locator('#release-body .release-when').first().textContent(), /^9e8d7c6 · /);
      assert.strictEqual(await page.locator('#release-body .release-go').textContent(), '发布 9e8d7c6');
      assert.strictEqual(await page.locator('#release-body .release-more').count(), 0);
      await releaseShot('release-new-commits-phone-light');
      await mock('/__mock/release', { repo: { state: 'ok', branch: 'main', head: HEAD, ahead: 45, more: true,
        commits: [{ id: HEAD, subject: '最新的一条', when: 1797900000 }] } });
      await page.locator('#release-refresh').tap();
      await page.locator('#release-body .release-more', { hasText: '还有更多' }).waitFor();
      assert.strictEqual(await page.locator('#release-body .release-repo').textContent(), '有 45 个新提交');
      for (const pair of [[{ state: 'bot_away' }, 'Bot 不在'], [{ state: 'not_set' }, '没有设置代码目录'], [{ state: 'unreadable' }, '读不出来'],
        [{ state: 'ok', head: INSTALLED, ahead: 0, commits: [], more: false }, '已是最新']]) {
        await mock('/__mock/release', { repo: pair[0] });
        await page.locator('#release-refresh').tap();
        await page.locator('#release-body .release-repo', { hasText: pair[1] }).waitFor();
        assert.strictEqual(await page.locator('#release-body .release-go').count(), 0, pair[1] + ': nothing to release');
      }
      await mock('/__mock/release', { installed: null });
      await page.locator('#release-refresh').tap();
      await page.locator('#release-installed', { hasText: '这不是安装好的版本' }).waitFor();
      assert.strictEqual(await page.locator('#release-body button').count(), 0, 'nothing to tap');


      await mock('/__mock/release', { repo: { state: 'none' } });
      await page.locator('#release-refresh').tap();
      await page.locator('#release-body .release-repo', { hasText: '要装新版本，请到控制台所在的服务器上用终端安装。' }).waitFor();
      assert.strictEqual(await page.locator('#release-installed').textContent(), '');
      await mock('/__mock/release', { installed: INSTALLED });
      await page.locator('#release-refresh').tap();
      await page.locator('#release-installed', { hasText: '现在的版本 3f2a9c1' }).waitFor();
      assert.strictEqual(await page.locator('#release-body').innerText(), '要装新版本，请到控制台所在的服务器上用终端安装。');
      await releaseShot('release-no-local-bot-phone-light');
      await mock('/__mock/release', { installed: INSTALLED, repo: { state: 'ok', branch: 'main', head: HEAD, ahead: 1, more: false,
        commits: [{ id: HEAD, subject: '页面：版本一行可以发布新版本', when: 1797900000 }] } });
      await page.locator('#release-refresh').tap();
      await page.locator('#release-body .release-go').waitFor();
      await h.noProblems(page);
    });

    await step('release: a busy conversation is asked about; the code is asked for although the session is fresh and goes with the release; a wrong one is said in the code sheet and typed again', async function () {
      h.expectStatus(/status of 403/);
      await mock('/__mock/set', { fresh: true });
      const verified = (await h.mockState()).codes.length;
      await openRelease();
      await page.locator('#release-body .release-go').tap();
      await page.locator('#ask-layer').waitFor();
      assert.strictEqual(await page.locator('#ask-text').textContent(), '有 1 个任务在跑，发布会打断它们，仍然发布？');
      await page.locator('#ask-yes').tap();
      await giveCode('000000');
      await page.locator('#code-error', { hasText: '验证码不对。连续错 5 次，这台设备会被下线。' }).waitFor();
      assert.strictEqual(await page.locator('#code-layer').isVisible(), true, 'the code sheet stays');
      assert.strictEqual(await page.locator('#release-error').isVisible(), false, 'said in the code sheet only');
      await giveCode();
      await page.waitForFunction(function () {
        const line = document.querySelector('#release-body .release-line');
        return line && line.textContent === '等机器接手…';
      });
      assert.strictEqual(await page.locator('#code-layer').isVisible(), false);
      const state = await h.mockState();
      assert.deepStrictEqual(state.releases, [HEAD]);
      assert.deepStrictEqual(state.release_codes.slice(-2), ['000000', '123456']);
      assert.strictEqual(state.codes.length, verified, 'nothing went to /auth/verify');
      assert.strictEqual(await page.locator('#release-body button').count(), 0, 'nothing to tap while asked');
      assert.strictEqual(await page.locator('#release-body .release-commit').count(), 0, 'the release, not the commits');
      page.problems = page.problems.filter(function (p) { return !/status of 403/.test(p); });
      await h.noProblems(page);
    });

    await step('release: asked -> running -> a reload (the watch is taken up again, the sheet left closed) -> the service away for a while (no error shown) -> done -> the page loads anew on the new files', async function () {
      h.expectStatus(/status of 502/);
      let loads = 0;
      page.on('load', function () { loads += 1; });
      await mock('/__mock/release', { release: { state: 'running' } });
      await page.waitForFunction(function () {
        const line = document.querySelector('#release-body .release-line');
        return line && line.textContent === '正在安装，页面会断开一会儿…';
      }, null, { timeout: 10000 });
      await releaseShot('release-installing-phone-light');

      await page.locator('#release-close').tap();
      await page.locator('#menu-button').tap();
      assert.strictEqual(await page.locator('#menu-release-state').textContent(), '正在安装，页面会断开一会儿…');
      await page.locator('#menu-close').tap();


      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.waitForFunction(function () {
        return document.getElementById('menu-release-state').textContent === '正在安装，页面会断开一会儿…';
      }, null, { timeout: 10000 });
      assert.strictEqual(await page.locator('#release-layer').isVisible(), false, 'the sheet was not opened');
      assert.strictEqual(JSON.parse(await page.evaluate(function () { return sessionStorage.getItem('zcb.console.watching'); })).commit, HEAD);
      loads = 0;
      const before = (await h.mockState()).version;
      await mock('/__mock/release', { down: true });
      await page.waitForTimeout(7500);
      assert.strictEqual(await page.locator('#toast').isVisible(), false, 'no error for the time the service is away');
      assert.strictEqual(await page.evaluate(function () { return document.documentElement.dataset.build || ''; }), '');
      await mock('/__mock/release', { down: false, new_build: true, installed: HEAD, previous: INSTALLED,
        repo: { state: 'ok', branch: 'main', head: HEAD, ahead: 0, commits: [], more: false },
        release: { state: 'done', finished_at: 1797900100 } });
      assert.ok((await h.mockState()).version >= before, 'asked meanwhile');
      await page.waitForFunction(function () {
        return document.documentElement.dataset.build === 'new' && globalThis.__mockBuild === 'new';
      }, null, { timeout: 30000 });
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.locator('#toast', { hasText: '已更新到 9e8d7c6' }).waitFor();
      assert.ok(await page.evaluate(function () { return !!navigator.serviceWorker.controller; }), 'a service worker controls the new page');
      await page.waitForTimeout(4000);
      assert.strictEqual(loads, 1, 'loaded anew once, not again');
      assert.strictEqual(await page.evaluate(function () { return sessionStorage.getItem('zcb.console.watching'); }), null, 'the watch ended before the reload');
      await openRelease();
      await page.locator('#release-body .release-line', { hasText: '已更新到 9e8d7c6' }).waitFor();
      assert.strictEqual(await page.locator('#release-body .release-repo').textContent(), '已是最新');
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });

    await step('release: failed, with root\'s output unfolded as plain text; the other ends\' sentences', async function () {
      const tail = 'step 4/6: tests\nFAILED test_upload <b>not bold</b>\n<script>window.__x = 1</script>\nbringing back 3f2a9c1\ndone: 3f2a9c1 again';
      await mock('/__mock/release', { new_build: false, installed: INSTALLED, previous: PREVIOUS,
        repo: { state: 'ok', branch: 'main', head: HEAD, ahead: 1, more: false, commits: [{ id: HEAD, subject: '页面：版本一行可以发布新版本', when: 1797900000 }] },
        release: { commit: HEAD, state: 'failed', went_back: true, tail: tail } });
      await openRelease();
      await page.locator('#release-refresh').tap();
      await page.locator('#release-body .release-line', { hasText: '没装上，已回到原来的版本' }).waitFor();
      assert.strictEqual(await page.locator('#release-body .release-tail').isVisible(), false, 'folded at first');
      await page.locator('#release-body .release-tail-toggle', { hasText: '看输出' }).tap();
      await page.locator('#release-body .release-tail').waitFor();
      assert.strictEqual(await page.locator('#release-body .release-tail').textContent(), tail);
      assert.strictEqual(await page.locator('#release-body .release-tail *').count(), 0, 'text, never markup');
      assert.strictEqual(await page.evaluate(function () { return window.__x; }), undefined);
      await releaseShot('release-failed-output-phone-light');
      for (const pair of [[{ state: 'failed', went_back: false }, '没装上，也没能回到原来的版本：请到终端处理'], [{ state: 'failed', went_back: null }, '没装上'],
        [{ state: 'refused', tail: '请求太旧了' }, '机器没有接受这次发布'], [{ state: 'expired', tail: '' }, '机器没有接手这次发布（10 分钟内没有动静）']]) {
        await mock('/__mock/release', { release: pair[0] });
        await page.locator('#release-refresh').tap();
        await page.locator('#release-body .release-line', { hasText: pair[1] }).waitFor();
      }
      await h.noProblems(page);
    });

    await step('release: going back to the previous version: the sentence before it, the question, the code, the post', async function () {
      await page.locator('#release-refresh').tap();
      await page.locator('#release-body .release-back').waitFor();
      assert.strictEqual(await page.locator('#release-body .release-back').textContent(), '退回上一版 1a2b3c4');
      assert.strictEqual(await page.locator('#release-body .release-back-note').textContent(), '退回只换程序，不会撤销新版本对数据做过的改动');
      await page.locator('#release-body .release-back').tap();
      await page.locator('#ask-layer').waitFor();
      assert.strictEqual(await page.locator('#ask-text').textContent(), '有 1 个任务在跑，退回会打断它们，仍然退回？');
      await page.locator('#ask-yes').tap();



      await mock('/__mock/release', { slow: 2.5 });
      await page.waitForFunction(function () {
        return !document.getElementById('code-layer').hidden && !document.getElementById('code-ok').disabled;
      });
      assert.strictEqual(await page.locator('#code-cancel').isDisabled(), false, 'cancel is there before the post');
      await page.locator('#code-input').fill('123456');
      await page.locator('#code-ok').tap();
      await page.waitForFunction(function () { return document.getElementById('code-cancel').disabled; });
      await page.keyboard.press('Escape');
      await page.locator('#code-layer').click({ position: { x: 4, y: 4 } });
      await page.evaluate(function () { history.back(); });
      await page.waitForTimeout(400);
      assert.strictEqual(await page.locator('#code-layer').isVisible(), true, 'the code sheet stays while the post is on its way');
      assert.strictEqual(await page.locator('#release-layer').isVisible(), true, 'and the sheet under it');
      await page.locator('#code-layer').waitFor({ state: 'hidden', timeout: 10000 });
      await page.locator('#release-body .release-line', { hasText: '等机器接手…' }).waitFor();
      assert.strictEqual(JSON.parse(await page.evaluate(function () { return sessionStorage.getItem('zcb.console.watching'); })).commit, PREVIOUS);
      assert.deepStrictEqual((await h.mockState()).releases.slice(-1), [PREVIOUS]);
      await mock('/__mock/release', { slow: 0 });
      assert.strictEqual(await page.locator('#code-cancel').isDisabled(), false, 'cancel again for the next sheet');
      await mock('/__mock/release', { release: null });
      await h.noProblems(page);
    });

    await step('release: a refusal shows the server\'s sentence and the version is asked anew; giving up the code posts nothing', async function () {
      h.expectStatus(/status of 409/);
      await mock('/__mock/release', { installed: INSTALLED, previous: null, refuse: { status: 409, code: 'IN_PROGRESS', error: '已经有一次发布在进行。' },
        repo: { state: 'ok', branch: 'main', head: HEAD, ahead: 1, more: false, commits: [{ id: HEAD, subject: '再来一次', when: 1797900000 }] } });
      await page.locator('#release-refresh').tap();
      await page.locator('#release-body .release-go').waitFor();
      const posts = (await h.mockState()).releases.length;
      await page.locator('#release-body .release-go').tap();
      await page.locator('#ask-yes').tap();
      await page.locator('#code-layer').waitFor();
      await page.locator('#code-cancel').tap();
      await page.waitForTimeout(300);
      assert.strictEqual((await h.mockState()).releases.length, posts, 'no code, no post');
      const asked = (await h.mockState()).version;
      await page.locator('#release-body .release-go').tap();
      await page.locator('#ask-yes').tap();
      await giveCode();
      await page.locator('#release-error', { hasText: '已经有一次发布在进行。' }).waitFor();
      assert.strictEqual(await page.locator('#code-layer').isVisible(), false, 'any other refusal closes the code sheet');
      assert.ok((await h.mockState()).version > asked, 'asked anew');
      page.problems = page.problems.filter(function (p) { return !/status of 409/.test(p); });
      await h.noProblems(page);
    });

    const kept = function () { return page.evaluate(function () { return sessionStorage.getItem('zcb.console.watching'); }); };

    await step('release: a terminal\'s run seen by an open page: asked about while it runs, not watched; the asking ends when it is no longer shown', async function () {
      await mock('/__mock/release', { release: null });
      await mock('/__mock/release', { release: { commit: PREVIOUS, state: 'running', asked_at: null, finished_at: null, went_back: null, tail: '' } });
      await page.locator('#release-refresh').tap();
      await page.locator('#release-body .release-line', { hasText: '正在安装，页面会断开一会儿…' }).waitFor();
      const at = (await h.mockState()).version;
      await page.waitForTimeout(7000);
      assert.ok((await h.mockState()).version >= at + 2, 'asked about every 3 s while it runs');
      assert.strictEqual(await kept(), null, 'a terminal\'s run is not watched');
      await mock('/__mock/release', { release: null });
      await page.locator('#release-body .release-line').waitFor({ state: 'detached', timeout: 10000 });
      await page.waitForTimeout(500);
      const stopped = (await h.mockState()).version;
      await page.waitForTimeout(7000);
      assert.strictEqual((await h.mockState()).version, stopped, 'no more asking once it is no longer shown');
      await page.locator('#release-body .release-go').waitFor();
      await h.noProblems(page);
    });

    await step('release: a post whose answer was lost (502): the page asks until it reads an answer; that shows the release at work: watched, no error said', async function () {
      h.expectStatus(/status of 502/);
      await mock('/__mock/release', { lose: true });
      await page.locator('#release-body .release-go').tap();
      await page.locator('#ask-yes').tap();
      await giveCode();
      await mock('/__mock/release', { down: true });
      await page.locator('#code-layer').waitFor({ state: 'hidden', timeout: 10000 });
      await page.waitForTimeout(4000);
      assert.strictEqual(await page.locator('#release-error').isVisible(), false, 'nothing said while it is not known');
      await mock('/__mock/release', { down: false });
      await page.locator('#release-body .release-line', { hasText: '等机器接手…' }).waitFor({ timeout: 10000 });
      assert.strictEqual(await page.locator('#release-error').isVisible(), false, 'no error: it was taken');
      assert.strictEqual(JSON.parse(await kept()).commit, HEAD, 'watched');
      assert.deepStrictEqual((await h.mockState()).releases.slice(-1), [HEAD]);
      await mock('/__mock/release', { release: null });
      await page.locator('#release-body .release-line').waitFor({ state: 'detached', timeout: 10000 });
      assert.strictEqual(await kept(), null, 'no release: over');
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });

    await step('release: a post whose answer was lost while an answer asked before it was on its way: that answer is old and asked again; the asking goes on through the service being away (P-1 of the sixth review)', async function () {
      h.expectStatus(/status of 502/);
      await page.locator('#release-body .release-go').waitFor();
      await mock('/__mock/release', { lose: true, version_slow: 5 });
      await page.locator('#release-refresh').tap();
      await page.waitForTimeout(300);
      await page.locator('#release-body .release-go').tap();
      await page.locator('#ask-yes').tap();
      await giveCode();
      await mock('/__mock/release', { down: true, version_slow: 0 });
      await page.locator('#code-layer').waitFor({ state: 'hidden', timeout: 10000 });
      await page.waitForTimeout(7000);
      assert.strictEqual(await page.locator('#release-error').isVisible(), false, 'nothing said while it is not known');
      assert.strictEqual(await page.locator('#release-note').isVisible(), false, 'no "没读到": the asking goes on');
      await mock('/__mock/release', { down: false });
      await page.locator('#release-body .release-line', { hasText: '等机器接手…' }).waitFor({ timeout: 10000 });
      assert.strictEqual(JSON.parse(await kept()).commit, HEAD, 'watched');
      await mock('/__mock/release', { release: null });
      await page.locator('#release-body .release-line').waitFor({ state: 'detached', timeout: 10000 });
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });

    await step('release: the start of the page while the service stops: an ok reply of GET /c/me cut off is no reply; with a kept watch the start waits and keeps the watch, without one it says it cannot reach the server (P-2 of the sixth review)', async function () {
      await mock('/__mock/release', { release: { commit: HEAD, state: 'running', asked_at: 1797900000, finished_at: null,
        went_back: null, tail: '' } });
      await page.evaluate(function (commit) {
        sessionStorage.setItem('zcb.console.watching', JSON.stringify({ commit: commit, since: Date.now() }));
      }, HEAD);
      await mock('/__mock/set', { me_cut: 2 });
      await page.reload();
      await page.locator('#boot-text', { hasText: '正在安装，页面会断开一会儿…' }).waitFor({ timeout: 10000 });
      await page.locator('#conv-list .conv-row').first().waitFor({ timeout: 20000 });
      assert.strictEqual(JSON.parse(await kept()).commit, HEAD, 'the watch kept');
      await page.waitForFunction(function () {
        return document.getElementById('menu-release-state').textContent === '正在安装，页面会断开一会儿…';
      }, null, { timeout: 10000 });
      await mock('/__mock/release', { release: null });
      await page.waitForFunction(function () { return sessionStorage.getItem('zcb.console.watching') === null; }, null,
        { timeout: 10000 });

      await mock('/__mock/set', { me_cut: 1 });
      await page.reload();
      await page.locator('#boot-text', { hasText: '连不上服务器。' }).waitFor({ timeout: 10000 });
      await page.locator('#boot-retry').tap();
      await page.locator('#conv-list .conv-row').first().waitFor({ timeout: 10000 });
      await openRelease();
      await page.locator('#release-body .release-go').waitFor();
      await h.noProblems(page);
    });

    await step('release: the session ends while a watch is kept: leaving for the login page drops it (P-4 of the sixth review)', async function () {
      const base = 'http://127.0.0.1:' + server.port;
      await page.evaluate(function (commit) {
        sessionStorage.setItem('zcb.console.watching', JSON.stringify({ commit: commit, since: Date.now() }));
      }, HEAD);
      await mock('/__mock/set', { login_gone: true });
      await mock('/__mock/drop');
      await page.waitForURL(base + '/auth/', { timeout: 20000 });
      assert.strictEqual(await page.evaluate(function () { return sessionStorage.getItem('zcb.console.watching'); }), null,
        'the watch went with the session');
      await mock('/__mock/set', { login_gone: false });
    });
    await context.close();





    const MACHINE_SHOTS = process.env.MACHINE_SHOTS || SHOTS;
    fs.mkdirSync(MACHINE_SHOTS, { recursive: true });
    async function machineShot(page, name) {
      await h.settled(page);
      await page.screenshot({ path: path.join(MACHINE_SHOTS, name + '.png') });
    }
    context = await h.phone(browser);
    page = await h.start(context);

    await step('machines: with one machine nothing of machines is shown, and the routes are asked as before', async function () {
      assert.strictEqual(await page.locator('#conv-list .conv-machine:visible').count(), 0, 'no machine on a row');
      await h.openConv(page, FIRST);
      assert.ok(await page.locator('#conv-machine').isHidden(), 'none in the header');
      await page.locator('#back-button').click();
      await page.locator('#menu-button').click();
      assert.ok(await page.locator('#menu-machines').isHidden(), 'no machines in the menu');
      assert.ok(await page.locator('#menu-version-here').isHidden(), 'the version row as it was');
      await page.locator('#menu-close').click();
      await page.locator('#new-button').click();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      assert.ok(await page.locator('#new-machine-field').isHidden(), 'no machine to choose');
      await page.locator('#new-cancel').click();
      await h.noProblems(page);
    });


    let machineConvs = {};
    await step('machines: the list and the header name the machine of each conversation once there are several', async function () {
      await mock('/__mock/machine', { id: 2, name: '家里的电脑' });
      await mock('/__mock/machine', { id: 3, name: '公司电脑', paths: 'windows' });
      await mock('/__mock/machine', { id: 4, name: '旧笔记本' });
      machineConvs.home = (await mock('/c/new', { backend: 'claude', cwd: '/home/dev/work/garden-site', title: '花园网站', machine: 2 })).conversation.id;
      machineConvs.office = (await mock('/c/new', { backend: 'codex', cwd: 'D:\\Work\\ledger-app', title: '账本导出', machine: 3 })).conversation.id;
      machineConvs.old = (await mock('/c/new', { backend: 'claude', cwd: '/home/dev/work/photo-sorter', title: '照片整理', machine: 4 })).conversation.id;
      await mock('/__mock/machine', { id: 2, away: true });
      await mock('/__mock/machine', { id: 4, removed: true });
      await h.row(page, '照片整理').waitFor();
      await page.waitForFunction(function () {
        const row = Array.prototype.filter.call(document.querySelectorAll('#conv-list .conv-row'), function (b) {
          return b.querySelector('.conv-name').textContent === '账本导出';
        })[0];
        return row && !row.querySelector('.conv-machine').hidden;
      });
      const rows = await page.evaluate(function () {
        const out = {};
        Array.prototype.forEach.call(document.querySelectorAll('#conv-list .conv-row'), function (b) {
          const m = b.querySelector('.conv-machine');
          out[b.querySelector('.conv-name').textContent] = { machine: m.hidden ? null : m.textContent, dir: b.querySelector('.conv-where').textContent };
        });
        return out;
      });
      assert.deepStrictEqual(rows['账本导出'], { machine: '公司电脑', dir: 'ledger-app' }, 'a windows directory by its last part');
      assert.deepStrictEqual(rows['花园网站'], { machine: '家里的电脑', dir: 'garden-site' });
      assert.deepStrictEqual(rows['照片整理'], { machine: '旧笔记本', dir: 'photo-sorter' });
      assert.deepStrictEqual(rows[FIRST], { machine: '本机', dir: 'harbor-api' });
      assert.strictEqual(rows['通知'].machine, null, 'the notices are of no machine');
      await machineShot(page, 'machines-list');
      await h.openConv(page, '账本导出');
      assert.strictEqual(await page.locator('#conv-machine').innerText(), '公司电脑');
      assert.strictEqual(await page.locator('#conv-dir').getAttribute('title'), 'D:\\Work\\ledger-app', 'as the machine writes it');
      await page.locator('#back-button').click();
      await h.noProblems(page);
    });

    await step('machines: "the Bot is away" is said of the open conversation\'s machine, by name; the menu marks each machine', async function () {
      h.expectStatus(/status of 502/);
      assert.ok(await page.locator('#bot-bar').isHidden(), 'none open: nothing said with several machines');
      await h.openConv(page, '花园网站');
      await page.locator('#bot-bar').waitFor();
      assert.strictEqual(await page.locator('#bot-bar').innerText(), '「家里的电脑」的 Bot 不在线，消息会先存着');
      await page.locator('#back-button').click();
      await h.openConv(page, FIRST);
      assert.ok(await page.locator('#bot-bar').isHidden(), 'this machine is there');
      await page.locator('#back-button').click();
      await page.locator('#menu-button').click();
      await page.locator('#menu-machines').waitFor();
      const listed = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#menu-machine-list .menu-machine'), function (li) {
          return li.textContent;
        });
      });
      assert.deepStrictEqual(listed, ['本机', '家里的电脑不在线', '公司电脑', '旧笔记本已移除']);
      assert.ok(await page.locator('#menu-version-here').isVisible(), 'the version row is this server\'s');
      await machineShot(page, 'machines-menu');
      await page.locator('#menu-close').click();

      await h.openConv(page, '花园网站');
      await mock('/__mock/machine', { id: 2, away: false });
      await page.waitForFunction(function () { return document.getElementById('bot-bar').hidden; });
      await mock('/__mock/machine', { id: 2, away: true });
      await page.locator('#bot-bar').waitFor();
      await page.locator('#back-button').click();
      await h.noProblems(page);
    });

    await step('machines: the form begins with the machine; a windows machine\'s directories go down and up with "\\"; an away one offers nothing', async function () {
      h.expectStatus(/status of 502/);
      await page.locator('#new-button').click();
      await page.locator('#new-machine-field').waitFor();
      const options = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#new-machine option'), function (o) { return [o.value, o.textContent]; });
      });
      assert.deepStrictEqual(options, [['1', '本机'], ['2', '家里的电脑（不在线）'], ['3', '公司电脑']], 'a removed machine is not offered');
      await page.locator('#new-dirs .dir-row').first().waitFor();
      await page.selectOption('#new-machine', '3');
      await page.locator('#new-dirs .dir-row', { hasText: 'ledger-app' }).waitFor();
      await page.locator('#new-dirs .dir-row[data-kind="root"]').click();
      assert.strictEqual(await page.inputValue('#new-cwd'), 'D:\\Work');
      await page.locator('#new-subdirs .subdir-row', { hasText: 'printer-tools' }).waitFor();
      await page.locator('#new-subdirs .subdir-row', { hasText: 'ledger-app' }).click();
      assert.strictEqual(await page.inputValue('#new-cwd'), 'D:\\Work\\ledger-app');
      await page.locator('#new-subdirs .subdir-row', { hasText: 'tests' }).waitFor();
      await page.locator('#new-subdirs .subdir-up').click();
      assert.strictEqual(await page.inputValue('#new-cwd'), 'D:\\Work');
      await page.locator('#new-subdirs .subdir-row', { hasText: 'printer-tools' }).click();
      await machineShot(page, 'machines-form');

      await page.selectOption('#new-machine', '2');
      await page.waitForFunction(function () { return document.getElementById('new-dirs-note').textContent.indexOf('不在线') >= 0; });
      assert.strictEqual(await page.inputValue('#new-cwd'), '', 'nothing of the other machine stays');
      assert.strictEqual(await page.locator('#new-dirs .dir-row').count(), 0);

      await page.selectOption('#new-machine', '3');
      await page.locator('#new-tab-attach').click();
      await page.locator('#attach-list .attach-row', { hasText: '账本导出 Excel' }).waitFor();
      assert.strictEqual(await page.locator('#attach-list .attach-row').count(), 1);
      assert.strictEqual((await h.mockState()).sessions.pop().machine, 3);
      await page.locator('#new-tab-new').click();
      await page.locator('#new-dirs .dir-row[data-kind="root"]').click();
      await page.fill('#new-cwd', 'D:\\Work\\printer-tools');
      await page.fill('#new-name', '打印小工具');
      await page.locator('#new-submit').click();
      await h.convShown(page, '打印小工具');
      assert.deepStrictEqual((await h.mockState()).new.pop(), { backend: 'claude', cwd: 'D:\\Work\\printer-tools', title: '打印小工具', machine: 3 });
      assert.strictEqual(await page.locator('#conv-machine').innerText(), '公司电脑');
      await page.locator('#back-button').click();

      await page.locator('#new-button').click();
      await page.locator('#new-machine-field').waitFor();
      assert.strictEqual(await page.inputValue('#new-machine'), '3');
      await page.locator('#new-dirs .dir-row', { hasText: 'ledger-app' }).waitFor();
      await page.locator('#new-cancel').click();
      await h.noProblems(page);
    });

    await step('machines: a conversation of a removed machine says so and has no input; a refusal for it is said in the same words', async function () {
      h.expectStatus(/status of 409/);
      await h.openConv(page, '照片整理');
      await page.locator('#removed-line').waitFor();
      assert.strictEqual(await page.locator('#removed-line').innerText(), '这台机器已经移除：这个会话只能查看，不能再发消息。');
      assert.ok(await page.locator('#composer-wrap').isHidden(), 'no input');
      assert.ok(await page.locator('#bot-bar').isHidden(), 'removed, not away');
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-info').waitFor();
      assert.ok(await page.locator('#conv-menu-fork').isHidden(), 'no branch');
      await page.locator('#conv-menu-info').click();
      await page.waitForFunction(function () {
        return document.getElementById('info-note').textContent.indexOf('这台机器已经移除：这个会话只能查看') >= 0;
      });
      await page.locator('#info-close').click();

      await page.locator('#back-button').click();
      await h.openConv(page, '账本导出');
      assert.ok(await page.locator('#composer-wrap').isVisible());
      await mock('/__mock/machine', { id: 3, removed: true });
      await page.locator('#removed-line').waitFor();
      assert.ok(await page.locator('#composer-wrap').isHidden());
      await mock('/__mock/machine', { id: 3, removed: false });
      await page.waitForFunction(function () { return !document.getElementById('composer-wrap').hidden; });


      const ledger = Number(await h.row(page, '账本导出').getAttribute('data-id'));
      const ask = await mock('/__mock/asks', { ask: { label: 'Claude Code', items: [['❓ 导出成哪种格式？\n- CSV\n- XLSX', null]] } });
      await mock('/__mock/say', { conversation: ledger, content: ask.content, kind: 'ask' });
      const fence = '```';
      await mock('/__mock/say', { conversation: ledger, kind: 'tell', content: '**\u{1f4e8} 第 4 条 · 转给「对账脚本」**（等你同意）\n\n' +
        fence + '\n导出改成 CSV 了。\n' + fence + '\n\n`/tell ok 4` 发送，`/tell no 4` 不发；24 小时内没有回复就不发。' });
      await page.locator('#messages .ask-option').first().waitFor();
      await page.locator('#messages .tell-ok').waitFor();
      const buttons = function () {
        return page.evaluate(function () {
          return Array.prototype.map.call(document.querySelectorAll('#messages .ask-option, #messages .tell-actions button'),
            function (b) { return b.disabled; });
        });
      };
      assert.deepStrictEqual(await buttons(), [false, false, false, false], 'live while the machine is there');
      await mock('/__mock/machine', { id: 3, removed: true });
      await page.locator('#removed-line').waitFor();
      await page.waitForFunction(function () {
        return Array.prototype.every.call(document.querySelectorAll('#messages .ask-option, #messages .tell-actions button'), function (b) { return b.disabled; });
      });
      assert.deepStrictEqual(await buttons(), [true, true, true, true], 'at rest on a removed machine');
      assert.strictEqual(await page.locator('#messages .tell-state').innerText(), '机器已移除，发不了', 'B3: not "waiting for you"');
      assert.ok(await page.locator('#asks-button').isHidden(), 'nothing waits that can be answered');
      const before = await h.mockState();
      await page.locator('#messages .tell-ok').click({ force: true });
      await page.locator('#messages .ask-option').first().click({ force: true });
      await h.settled(page);
      const after = await h.mockState();
      assert.deepStrictEqual([after.actions.length, after.sent.length], [before.actions.length, before.sent.length], 'a press posts nothing');
      await machineShot(page, 'm-removed-cards-phone-light');
      await page.locator('#back-button').click();
      await h.openConv(page, '账本导出');
      await page.locator('#messages .tell-ok').waitFor();
      assert.deepStrictEqual(await buttons(), [true, true, true, true], 'at rest when opened on a removed machine');
      await mock('/__mock/machine', { id: 3, removed: false });
      await page.waitForFunction(function () {
        return !Array.prototype.some.call(document.querySelectorAll('#messages .ask-option, #messages .tell-actions button'), function (b) { return b.disabled; });
      });
      assert.strictEqual(await page.locator('#messages .tell-state').innerText(), '等你同意', 'the machine is back: it waits again');
      await page.locator('#back-button').click();
      await h.noProblems(page);
    });

    await step('machines: usage has a machine to choose', async function () {
      await page.locator('#menu-button').click();
      await page.locator('#menu-usage').click();
      await page.locator('#usage-machine-field').waitFor();
      await page.waitForFunction(function () { return document.getElementById('usage-body').textContent.indexOf('订阅用量') >= 0; });
      await page.selectOption('#usage-machine', '3');
      await page.waitForFunction(function () { return document.getElementById('usage-body').textContent.indexOf('公司电脑') >= 0; });
      await page.locator('#usage-close').click();
      await h.noProblems(page);
    });



    async function onlyMachines(ids) {
      await page.unroute('**/c/me');
      await page.route('**/c/me', async function (route) {
        const answer = await route.fetch();
        const me = await answer.json();
        me.machines = me.machines.filter(function (m) { return ids.indexOf(m.id) >= 0; });
        await route.fulfill({ response: answer, json: me });
      });
      await page.goto('http://127.0.0.1:' + server.port + '/');
      await page.locator('#list-note').waitFor();
    }

    await step('machines: a person with no machine yet: one sentence in the list, the form (both tabs; nobody is asked) and usage', async function () {
      const none = '还没有可以用的机器：在控制台所在的服务器上用 add-machine 加一台，再用 add-person --machine 给出目录。';
      const asked = [];
      page.on('request', function (r) { if (/\/c\/(choices|dirs|sessions|new|attach)/.test(r.url())) asked.push(r.url()); });
      await page.route('**/c/conversations', function (route) {
        route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ conversations: [] }) });
      });
      await onlyMachines([]);
      assert.strictEqual(await page.locator('#list-note').innerText(), none);
      assert.ok(await page.locator('#bot-bar').isHidden(), 'no Bot is said to be away');
      await machineShot(page, 'machines-none-list');
      await page.locator('#new-button').click();
      await page.locator('#new-dirs-note').waitFor();
      assert.strictEqual(await page.locator('#new-dirs-note').innerText(), none);
      assert.ok(await page.locator('#new-machine-field').isHidden());
      await machineShot(page, 'machines-none-form');
      await page.locator('#new-cwd').fill('/srv/projects/x');
      await page.locator('#new-submit').click();
      assert.strictEqual(await page.locator('#new-error').innerText(), none);
      await page.locator('#new-tab-attach').click();
      await page.locator('#attach-note').waitFor();
      assert.strictEqual(await page.locator('#attach-note').innerText(), none);
      await machineShot(page, 'machines-none-attach');
      await page.locator('#new-cancel').click();
      assert.deepStrictEqual(asked, []);

      h.expectStatus(/404/);
      await page.route('**/c/usage', function (route) {
        route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: '没有这台机器', code: 'NOT_FOUND' }) });
      });
      await page.locator('#menu-button').click();
      await page.locator('#menu-usage').click();
      await page.locator('#usage-note', { hasText: none }).waitFor();
      await page.locator('#usage-close').click();
      await page.unroute('**/c/usage');
      await h.noProblems(page);
    });

    await step('machines: with one machine, and that one elsewhere, everything is asked of it and nothing of machine 1', async function () {
      const asked = [];
      page.on('request', function (r) { if (/\/c\/(choices|sessions|usage)/.test(r.url())) asked.push(new URL(r.url()).searchParams.get('machine')); });
      await onlyMachines([3]);
      assert.strictEqual(await page.locator('#list-note').innerText(), '还没有会话。点右上角的“＋”新建一个。');
      await page.locator('#new-button').click();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      assert.ok(await page.locator('#new-machine-field').isHidden(), 'one machine: none to choose');
      await page.locator('#new-tab-attach').click();
      await page.locator('#attach-list .attach-row').first().waitFor();
      await page.locator('#new-cancel').click();
      await page.locator('#menu-button').click();
      await page.locator('#menu-usage').click();
      await page.waitForFunction(function () { return document.getElementById('usage-body').textContent.indexOf('公司电脑') >= 0; });
      await page.locator('#usage-close').click();
      assert.deepStrictEqual(asked, ['3', '3', '3']);
      await h.noProblems(page);
    });
    await context.close();





    const FORWARD_SHOTS = process.env.FORWARD_SHOTS || SHOTS;
    fs.mkdirSync(FORWARD_SHOTS, { recursive: true });
    context = await h.phone(browser);
    page = await h.start(context);
    await mock('/__mock/machine', { id: 2, name: '书房电脑' });
    await mock('/__mock/machine', { id: 3, name: '退役主机' });
    const study = (await mock('/c/new', { backend: 'claude', cwd: '/home/dev/work/recipe-box', title: '菜谱整理', machine: 2 })).conversation.id;
    await mock('/c/new', { backend: 'codex', cwd: '/home/dev/work/old-blog', title: '旧博客迁移', machine: 3 });
    await mock('/__mock/machine', { id: 3, removed: true });
    await mock('/__mock/say', { conversation: study, content: '菜谱的目录已经列好。' });
    await h.row(page, '菜谱整理').waitFor();
    const SOURCE = '（转自「' + FIRST + '」）';


    async function forwardMenu(select) {
      const last = page.locator('#messages .msg-bot:not(.msg-card)').last();
      const part = await last.evaluate(function (node, select) {
        window.getSelection().removeAllRanges();
        if (!select) return '';
        const text = node.querySelector('.body p').firstChild;
        const range = document.createRange();
        range.setStart(text, select[0]);
        range.setEnd(text, select[1]);
        window.getSelection().addRange(range);
        return String(window.getSelection());
      }, select || null);
      await last.locator('.msg-more').tap();
      await page.locator('#msg-menu').waitFor();
      return part;
    }

    function sheetRows() {
      return page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#forward-list .forward-row'), function (b) {
          return [b.querySelector('.forward-name').textContent, b.querySelector('.forward-where').textContent.split(' · ')[0]];
        });
      });
    }

    await step('forward: 转发到… in a message\'s menu; a part selected is what goes, the source line in front; the others offered, latest first, by machine; sent as their own message there; the toast opens it', async function () {
      await h.openConv(page, FIRST);
      await h.settled(page);
      const part = await forwardMenu([0, 6]);
      assert.ok(part.length === 6, part);
      assert.deepStrictEqual(await page.locator('#msg-menu .sheet-row:visible').allInnerTexts(), ['复制全文', '放大看', '引用回复', '转发到…']);
      await h.settled(page);
      await page.screenshot({ path: path.join(FORWARD_SHOTS, 'forward-menu.png') });
      await page.locator('#msg-menu-forward').tap();
      await page.locator('#forward-layer').waitFor();
      assert.strictEqual(await page.locator('#forward-text').inputValue(), SOURCE + '\n\n' + part);
      const rows = await sheetRows();
      const names = rows.map(function (r) { return r[0]; });
      assert.strictEqual(names[0], '菜谱整理', 'the most recently active first: ' + names.join('|'));
      assert.deepStrictEqual(rows[0], ['菜谱整理', '书房电脑'], 'the machine by name with several');
      assert.ok(names.indexOf(FIRST) < 0, 'not the open one');
      assert.ok(names.indexOf('通知') < 0, 'not the notices');
      assert.ok(names.indexOf('旧博客迁移') < 0, 'not one of a removed machine');
      assert.ok(names.indexOf(RUNNING) > 0, names.join('|'));
      assert.ok(await page.locator('#forward-send').isDisabled(), 'nothing chosen yet');
      assert.strictEqual(await page.locator('#forward-note').innerText(), '先在上面选一个会话。');

      await page.locator('#forward-find').fill('菜谱');
      assert.deepStrictEqual((await sheetRows()).map(function (r) { return r[0]; }), ['菜谱整理']);
      await page.locator('#forward-list .forward-row').first().tap();
      assert.ok(await page.locator('#forward-send').isEnabled());
      assert.ok(await page.locator('#forward-note').isHidden());
      await page.locator('#forward-find').fill('');
      await page.locator('#forward-text').blur();
      await h.settled(page);
      await page.screenshot({ path: path.join(FORWARD_SHOTS, 'forward-sheet.png') });
      const before = (await h.mockState()).sent.length;
      await page.locator('#forward-send').tap();
      await page.locator('#forward-layer').waitFor({ state: 'hidden' });
      const sent = (await h.mockState()).sent;
      assert.deepStrictEqual(sent.slice(before), [SOURCE + '\n\n' + part]);
      await page.locator('#toast', { hasText: '已转发到「菜谱整理」' }).waitFor();
      assert.strictEqual(await page.locator('#conv-title').textContent(), FIRST, 'the conversation they were in stays open');
      await page.locator('#toast').tap();
      await h.convShown(page, '菜谱整理');
      await page.locator('#messages .msg-me', { hasText: SOURCE }).waitFor();
      assert.ok(await page.locator('#toast').isHidden());
      await h.noProblems(page);
    });

    await step('forward: nothing selected, the whole message; the source line can be edited; into a machine whose Bot is away, the toast says it waits', async function () {
      await mock('/__mock/machine', { id: 2, away: true });
      await page.locator('#back-button').click();
      await h.openConv(page, FIRST);
      await h.settled(page);
      await forwardMenu(null);
      await page.locator('#msg-menu-forward').tap();
      await page.locator('#forward-layer').waitFor();
      const value = await page.locator('#forward-text').inputValue();
      assert.ok(value.indexOf(SOURCE + '\n\n## 上传模块的重构方案') === 0, value.slice(0, 60));
      const edited = '（转自那边）' + value.slice(SOURCE.length);
      await page.locator('#forward-text').fill(edited);
      await page.locator('#forward-list .forward-row', { hasText: '菜谱整理' }).tap();
      await page.locator('#forward-send').tap();
      await page.locator('#toast', { hasText: '已转发到「菜谱整理」，已存下，等 Bot 上线' }).waitFor();
      const sent = (await h.mockState()).sent;
      assert.strictEqual(sent[sent.length - 1], edited.replace(/\s+$/, ''));
      assert.strictEqual(await page.locator('#conv-title').textContent(), FIRST);
      await mock('/__mock/machine', { id: 2, away: false });
      await h.noProblems(page);
    });

    await step('forward: too long is said in the sheet before sending and 发送 is off; cut, it goes', async function () {
      await forwardMenu([0, 4]);
      await page.locator('#msg-menu-forward').tap();
      await page.locator('#forward-layer').waitFor();
      await page.locator('#forward-list .forward-row', { hasText: RUNNING }).tap();
      const long = SOURCE + '\n\n' + '长'.repeat(20000);
      await page.locator('#forward-text').fill(long);
      await page.waitForFunction(function () { return !document.getElementById('forward-note').hidden; });
      const over = Array.from(long).length - 20000;
      assert.strictEqual(await page.locator('#forward-note').innerText(),
        '太长了：' + Array.from(long).length + ' 字，最多 20000 字。请删掉 ' + over + ' 字再发。');
      assert.ok(await page.locator('#forward-send').isDisabled());
      const before = (await h.mockState()).sent.length;
      await page.locator('#forward-text').fill(long.slice(0, long.length - over));
      assert.ok(await page.locator('#forward-note').isHidden());
      await page.locator('#forward-send').tap();
      await page.locator('#toast', { hasText: '已转发到「' + RUNNING + '」' }).waitFor();
      const sent = (await h.mockState()).sent;
      assert.strictEqual(sent.length, before + 1);
      assert.strictEqual(Array.from(sent[sent.length - 1]).length, 20000);
      await h.noProblems(page);
    });
    await context.close();





    const FIX_SHOTS = process.env.SHOTFIX_SHOTS || SHOTS;
    fs.mkdirSync(FIX_SHOTS, { recursive: true });
    async function fixShot(page, name) {
      await h.settled(page);
      await page.screenshot({ path: path.join(FIX_SHOTS, name + '.png') });
    }

    function headerLine(page) {
      return page.evaluate(function () {
        const out = {};
        ['conv-cli', 'conv-machine', 'conv-gone', 'conv-dir', 'conv-busy', 'asks-button'].forEach(function (id) {
          const n = document.getElementById(id);
          const r = n.getBoundingClientRect();
          out[id] = { shown: n.getClientRects().length > 0, text: n.innerText.trim(), cut: n.scrollWidth > n.clientWidth,
            left: r.left, right: r.right };
        });
        return out;
      });
    }


    function smallControls(page) {
      return page.evaluate(function () {
        const out = [];
        document.querySelectorAll('button, summary, select').forEach(function (n) {
          if (!n.getClientRects().length || n.matches('.msg-more')) return;
          const r = n.getBoundingClientRect();
          if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) return;
          const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          if (!at || !(n.contains(at) || at.contains(n))) return;
          if (r.width < 39.5 || r.height < 39.5) out.push((n.id || n.className) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
        });
        return out;
      });
    }
    const LONG = '把上传模块拆成解析、校验和存储三部分再合并';
    const HEADER = { zh: { machine: '家里的电脑', busy: '运行中', away: '不在线', removed: '已移除', off: 'Bot 不在线', cli: 'Claude Code' },
      en: { machine: 'Home desktop', busy: 'Running', away: 'offline', removed: 'removed', off: 'Bot offline', cli: 'Claude Code' } };
    for (const lang of ['zh', 'en']) {
      for (const scheme of (lang === 'zh' ? ['light', 'dark'] : ['light'])) {
        await step('shots: header at 360px, ' + lang + ' ' + scheme + ': with a long title, a machine, the button of what waits and "at work", the directory is whole; away and removed are said in the row and in the header', async function () {
          const words = HEADER[lang];
          h.expectStatus(/status of 409/);
          const ctx = await h.phone(browser, { locale: lang === 'en' ? 'en-US' : 'zh-CN', colorScheme: scheme });
          try {
            await mock('/__mock/reset');
            await mock('/__mock/set', { language: lang });
            const page = await h.watchedPage(ctx);
            await page.goto('http://127.0.0.1:' + server.port + '/');
            await page.locator('#conv-list .conv-row').first().waitFor();
            await mock('/__mock/machine', { id: 2, name: words.machine });
            await mock('/__mock/machine', { id: 3, name: '旧笔记本' });
            const id = (await mock('/c/new', { backend: 'claude', cwd: '/home/dev/work/harbor-api', title: LONG, machine: 2 })).conversation.id;
            const old = (await mock('/c/new', { backend: 'codex', cwd: '/home/dev/work/photo-sorter', title: '照片整理', machine: 3 })).conversation.id;
            const ask = await mock('/__mock/asks', { ask: { label: 'Claude Code', items: [['❓ 导出成哪种格式？\n- CSV\n- XLSX', null], ['❓ 定时任务那份放在哪台机器上？', null]] } });
            await mock('/__mock/say', { conversation: id, content: ask.content, kind: 'ask' });
            await mock('/__mock/conversation', { id: id, busy: true });
            await mock('/__mock/conversation', { id: old, busy: true });
            await h.row(page, LONG).click();
            await h.convShown(page, LONG);
            await page.locator('#asks-button').waitFor();
            await page.locator('#conv-busy').waitFor();
            await h.settled(page);
            let line = await headerLine(page);
            assert.ok(line['conv-dir'].shown && !line['conv-dir'].cut, 'the directory is whole: ' + JSON.stringify(line));
            assert.strictEqual(line['conv-dir'].text.replace(/^·\s*/, ''), 'harbor-api');
            assert.ok(!line['conv-cli'].shown, 'the CLI\'s name gave way (its mark says it)');
            assert.ok(await page.locator('#conv-mark').isVisible());
            assert.ok(line['asks-button'].shown && line['conv-busy'].shown, 'the button and "at work" are there');
            assert.ok(line['conv-busy'].right <= line['asks-button'].left + 0.5, 'nothing of the line under the button');
            assert.strictEqual(await page.locator('#asks-button-count').innerText(), '2');
            await h.fitsWidth(page, '.conv-bar, .conv-bar *');
            assert.deepStrictEqual(await smallControls(page), [], 'B12: the card\'s and the header\'s buttons');

            const write = page.locator('#messages .msg-ask.is-open .ask-write');
            assert.strictEqual(await write.count(), 1, 'only the item without options');
            assert.ok(await write.isVisible());
            await fixShot(page, 'b1-header-phone-' + lang + '-' + scheme);

            await mock('/__mock/machine', { id: 2, away: true });
            await page.locator('#conv-gone').waitFor();
            line = await headerLine(page);
            assert.strictEqual(line['conv-gone'].text, words.away);
            assert.ok(!line['conv-busy'].shown, 'the mark says it; nothing turns');
            assert.ok(line['conv-dir'].shown && !line['conv-dir'].cut, 'the directory is whole: ' + JSON.stringify(line));
            await fixShot(page, 'b2-header-away-phone-' + lang + '-' + scheme);
            await write.tap();
            await page.locator('#asks-text').waitFor();
            assert.ok(await page.locator('#asks-text').isVisible(), 'the panel, with the field the answer is written in');
            assert.deepStrictEqual(await smallControls(page), [], 'B12: the panel\'s buttons');
            await page.goBack();
            await page.locator('#asks-text').waitFor({ state: 'hidden' });
            await page.locator('#back-button').click();

            await mock('/__mock/machine', { id: 3, removed: true });
            await page.waitForFunction(function () { return !!document.querySelector('#conv-list .conv-row.is-removed'); });
            const rows = await page.evaluate(function () {
              const out = {};
              Array.prototype.forEach.call(document.querySelectorAll('#conv-list .conv-row'), function (b) {
                const gone = b.querySelector('.conv-gone');
                const where = b.querySelector('.conv-where');
                out[b.querySelector('.conv-name').textContent] = { gone: gone.hidden ? null : gone.innerText, removed: b.classList.contains('is-removed'),
                  busy: !b.querySelector('.flag-busy').hidden, cut: where.scrollWidth > where.clientWidth,
                  name: getComputedStyle(b.querySelector('.conv-name')).color };
              });
              return out;
            });
            assert.deepStrictEqual([rows[LONG].gone, rows[LONG].removed, rows[LONG].busy, rows[LONG].cut], [words.away, false, false, false]);
            assert.deepStrictEqual([rows['照片整理'].gone, rows['照片整理'].removed, rows['照片整理'].busy], [words.removed, true, false]);
            assert.deepStrictEqual([rows[FIRST].gone, rows[FIRST].removed], [null, false]);
            assert.notStrictEqual(rows['照片整理'].name, rows[FIRST].name, 'greyed');
            await fixShot(page, 'b2-list-phone-' + lang + '-' + scheme);

            await h.row(page, '照片整理').click();
            await h.convShown(page, '照片整理');
            line = await headerLine(page);
            assert.strictEqual(line['conv-gone'].text, words.removed);
            assert.ok(!line['conv-busy'].shown);
            await fixShot(page, 'b2-header-removed-phone-' + lang + '-' + scheme);
            await mock('/__mock/machine', { id: 3, removed: false });
            await mock('/__mock/machine', { id: 2, away: false });
            await page.locator('#conv-busy').waitFor();
            assert.strictEqual(await page.locator('#conv-busy').evaluate(function (n) { return n.classList.contains('is-stalled'); }), false, 'back: at work again');

            await page.setViewportSize({ width: 800, height: 780 });
            await page.waitForFunction(function () { return document.getElementById('conv-cli').getClientRects().length > 0; });
            assert.strictEqual((await headerLine(page))['conv-cli'].text, 'Codex');
            await h.noProblems(page);
          } finally {
            await ctx.close();
          }
        });
      }
    }

    for (const scheme of ['light', 'dark']) {
      await step('shots: the Bot away, ' + scheme + ': the three marks of "at work" (the row\'s, the header\'s, a live card\'s) stand still and say so; back, they turn again', async function () {
        const ctx = await h.phone(browser, { colorScheme: scheme });
        try {
          const page = await h.start(ctx);
          await h.openConv(page, RUNNING);
          await page.locator('#messages .msg-card.is-live .card-state').waitFor();
          const marks = function () {
            return page.evaluate(function (title) {
              const row = Array.prototype.filter.call(document.querySelectorAll('#conv-list .conv-row'), function (b) {
                return b.querySelector('.conv-name').textContent === title;
              })[0];
              const still = function (n) { return getComputedStyle(n.querySelector('.spinner')).animationName === 'none'; };
              const card = document.querySelector('#messages .msg-card.is-live .card-state');
              const head = document.getElementById('conv-busy');
              const flag = row.querySelector('.flag-busy');

              const said = function (n) {
                return Array.prototype.filter.call(n.children, function (c) { return getComputedStyle(c).display !== 'none' && !c.classList.contains('spinner'); })
                  .map(function (c) { return c.textContent; }).join('');
              };
              return { head: [head.innerText.trim(), still(head)], card: [card.innerText.trim(), still(card)], row: [said(flag), flag.classList.contains('is-stalled')] };
            }, RUNNING);
          };
          assert.deepStrictEqual(await marks(), { head: ['运行中', false], card: ['进行中', false], row: ['运行中', false] });
          await mock('/__mock/set', { bot_away: true });
          await page.locator('#bot-bar').waitFor();
          assert.deepStrictEqual(await marks(), { head: ['Bot 不在线', true], card: ['Bot 不在线', true], row: ['Bot 不在线', true] });
          const bar = await h.colours(page, '#bot-bar');
          assert.ok(h.contrast(bar.fg, bar.bg) >= 7, 'the thin line is easy to read: ' + JSON.stringify(bar));
          await fixShot(page, 'b4-bot-away-phone-' + scheme);
          await page.locator('#back-button').click();
          await h.row(page, RUNNING).waitFor();
          assert.strictEqual(await h.row(page, RUNNING).locator('.flag-busy').innerText(), 'Bot 不在线');
          assert.strictEqual(await h.row(page, RUNNING).locator('.spinner').evaluate(function (n) { return getComputedStyle(n).animationName; }), 'none');
          await fixShot(page, 'b4-bot-away-list-phone-' + scheme);
          await mock('/__mock/set', { bot_away: false });
          await page.locator('#bot-bar').waitFor({ state: 'hidden' });
          assert.strictEqual(await h.row(page, RUNNING).locator('.flag-busy').innerText(), '运行中');
          await h.openConv(page, RUNNING);
          assert.deepStrictEqual(await marks(), { head: ['运行中', false], card: ['进行中', false], row: ['运行中', false] });
          await h.noProblems(page);
        } finally {
          await ctx.close();
        }
      });
    }

    for (const scheme of ['light', 'dark']) {
      await step('shots: sizes, ' + scheme + ': on a touch screen the small buttons are 40px (the list, the menu, the archive, a conversation, the commands); the toast stands above a grown input; the menu\'s last line is the page\'s build', async function () {
        const ctx = await h.phone(browser, { colorScheme: scheme });
        try {
          const page = await h.start(ctx);
          await mock('/__mock/conversation', { id: 6, archived: true });
          assert.deepStrictEqual(await smallControls(page), [], 'the list');
          await page.locator('#menu-button').tap();
          await page.locator('#menu-close').waitFor();
          assert.deepStrictEqual(await smallControls(page), [], 'the menu');
          await fixShot(page, 'b9-menu-phone-' + scheme);
          assert.strictEqual(await page.locator('#menu-version').innerText(), '页面 0.1.0-mock');
          const gap = await page.evaluate(function () {
            return document.getElementById('menu-version').getBoundingClientRect().top - document.getElementById('sound-steps').getBoundingClientRect().bottom;
          });
          assert.ok(gap >= 10, 'apart from the sound switch: ' + gap);
          await page.locator('#menu-archive').tap();
          await page.locator('#archive-list .archive-item').first().waitFor();
          assert.deepStrictEqual(await smallControls(page), [], 'the archive');
          await fixShot(page, 'b12-archive-phone-' + scheme);
          await page.goBack();
          await page.locator('#archive-list').waitFor({ state: 'hidden' });
          await h.openConv(page, FIRST);
          assert.deepStrictEqual(await smallControls(page), [], 'a conversation');

          await page.locator('#text').fill('第一行\n第二行\n第三行\n第四行\n第五行');
          await page.locator('#messages .msg-bot .msg-more').last().tap();
          await page.locator('#msg-menu-copy').tap();
          await page.locator('#toast').waitFor();
          const boxes = await page.evaluate(function () {
            return { toast: document.getElementById('toast').getBoundingClientRect().bottom, input: document.getElementById('composer-wrap').getBoundingClientRect().top,
              high: document.getElementById('text').getBoundingClientRect().height };
          });
          assert.ok(boxes.high > 100, 'the input grew: ' + JSON.stringify(boxes));
          assert.ok(boxes.toast <= boxes.input, 'the toast is clear of the input: ' + JSON.stringify(boxes));
          await fixShot(page, 'b11-toast-grown-input-phone-' + scheme);
          await page.locator('#text').fill('');
          await page.locator('#more-button').tap();
          await page.locator('#tools-groups .tool').first().waitFor();
          assert.deepStrictEqual(await smallControls(page), [], 'the commands');
          await fixShot(page, 'b12-tools-phone-' + scheme);
          await h.noProblems(page);
        } finally {
          await ctx.close();
        }
      });
    }







    const HEARS = '周报数据核对';
    const HEARS_TOO = 'README 英文版润色';
    const NAME = /^voice-20261222-143\d\d\d\.ogg$/;
    const LINK = /voice-20261222-143\d\d\d\.ogg/;
    const fakeMic = function () {
      window.__micMode = 'ok';
      window.__mic = [];
      navigator.mediaDevices.getUserMedia = function (constraints) {
        window.__micAsked = constraints;
        if (window.__micMode === 'denied') return Promise.reject(new DOMException('refused', 'NotAllowedError'));
        if (window.__micMode === 'none') return Promise.reject(new DOMException('none', 'NotFoundError'));
        const audio = new AudioContext();
        const tone = audio.createOscillator();
        const out = audio.createMediaStreamDestination();
        tone.connect(out);
        tone.start();
        window.__mic.push(out.stream);
        return Promise.resolve(out.stream);
      };
    };
    const voicePage = async function (options) {
      const ctx = await h.phone(browser, options);
      await ctx.addInitScript(fakeMic);
      return h.start(ctx);
    };
    const later = function (view, seconds) { return view.clock.setFixedTime(new Date(h.NOW.getTime() + seconds * 1000)); };
    const right = async function (view) {
      const send = await view.locator('#send-button').isVisible();
      const mic = await view.locator('#voice-button').isVisible();
      return send && mic ? 'both' : send ? 'send' : mic ? 'voice' : 'none';
    };

    const record = async function (view, seconds) {
      await later(view, 0);
      await view.locator('#voice-button').tap();
      await view.locator('#voice-bar').waitFor();
      await view.waitForTimeout(300);
      await later(view, seconds);
      await view.locator('#voice-clock').getByText('0:0' + seconds, { exact: true }).waitFor();
    };
    const micReleased = async function (view) {
      const states = await view.evaluate(function () {
        return window.__mic.map(function (s) { return s.getTracks().map(function (t) { return t.readyState; }).join(); });
      });
      assert.ok(states.length && states.every(function (s) { return s === 'ended'; }), 'the microphone is released: ' + states);
    };
    const arrived = async function () {
      const counters = await h.mockState();

      return { uploads: counters.uploads, sent: counters.sent.map(function (c) { return c.split('\n')[0]; }), files: counters.sent_uploads };
    };
    const openId = async function (view) {
      return Number(await view.evaluate(function () { return sessionStorage.getItem('zcb.console.open'); }));
    };

    await step('voice: the microphone is there for an Antigravity session and not for a Claude or Codex one; with text only 发送, with a file both', async function () {
      const view = await voicePage();
      for (const title of [FIRST, '给导出加上进度条']) {
        const answered = view.waitForResponse(/\/c\/info/);
        await h.openConv(view, title);
        await answered;
        await h.settled(view);
        assert.strictEqual(await right(view), 'send', title);
        await view.locator('#back-button').tap();
      }
      await h.openConv(view, HEARS);
      await view.locator('#voice-button').waitFor();
      assert.strictEqual(await right(view), 'voice');
      assert.strictEqual(await view.locator('#voice-button').getAttribute('aria-label'), '语音');
      await h.settled(view);
      const box = await view.locator('#voice-button').boundingBox();
      assert.ok(box.width >= 40 && box.height >= 40, JSON.stringify(box));
      await h.fitsWidth(view, '#composer *');
      await shot(view, 'x11-voice-button-phone-light');
      await view.locator('#text').fill('你好');
      assert.strictEqual(await right(view), 'send');
      await view.locator('#text').fill('  \n');
      assert.strictEqual(await right(view), 'voice', 'blanks are nothing to send');
      await view.locator('#text').fill('');
      await view.setInputFiles('#file-input', [{ name: '清单.txt', mimeType: 'text/plain', buffer: Buffer.from('一\n') }]);
      await view.locator('#attachments .attachment.is-done').waitFor();
      assert.strictEqual(await right(view), 'both');
      await h.fitsWidth(view, '#composer *');
      await view.locator('#attachments .attachment-remove').tap();
      assert.strictEqual(await right(view), 'voice');
      await view.locator('#back-button').tap();
      await h.openConv(view, FIRST);
      assert.strictEqual(await right(view), 'send', 'and gone again in the next one');
      await h.noProblems(view);
      await view.context().close();
    });

    await step('voice: recorded and sent: the upload voice-<date>-<time>.ogg, the message 「（语音消息）」 with it, in that conversation', async function () {
      const view = await voicePage();
      await h.openConv(view, HEARS);
      await record(view, 3);
      assert.ok(await view.locator('#composer').isHidden(), 'the bar takes the row\'s place');
      assert.deepStrictEqual(await view.locator('#voice-bar button').allInnerTexts(), ['取消', '发送']);
      assert.strictEqual(await view.evaluate(function () { return window.__micAsked.audio.channelCount; }), 1);
      const got = view.waitForRequest(function (r) { return r.url().endsWith('/c/send'); });
      await view.locator('#voice-send').tap();
      const sent = (await got).postDataJSON();
      assert.deepStrictEqual([sent.conversation, sent.content], [await openId(view), '（语音消息）']);
      const mine = view.locator('#messages .msg-me', { hasText: '（语音消息）' });
      await mine.locator('a', { hasText: LINK }).waitFor();
      const state = await arrived();
      assert.strictEqual(state.uploads.length, 1, JSON.stringify(state.uploads));
      assert.match(state.uploads[0].name, NAME);
      assert.ok(state.uploads[0].size > 100);
      assert.deepStrictEqual([state.sent, state.files.length, state.files[0].length], [['（语音消息）'], 1, 1]);
      const head = await view.evaluate(async function (href) {
        const res = await fetch(href, { credentials: 'same-origin' });
        return [res.headers.get('content-type'), Array.from(new Uint8Array(await res.arrayBuffer()))];
      }, await mine.locator('a').first().getAttribute('href'));
      assert.strictEqual(head[0], 'audio/ogg');
      assert.ok(readOgg(Buffer.from(head[1])).packets.length > 0, 'Chromium\'s own WebM, moved into Ogg');
      assert.ok(await view.locator('#voice-bar').isHidden());
      assert.strictEqual(await right(view), 'voice');
      await micReleased(view);
      await shot(view, 'x11-voice-sent-phone-light');
      await h.noProblems(view);
      await view.context().close();
    });

    await step('voice: under a second, 取消, a hidden page and another conversation send nothing; a refused or missing microphone says so', async function () {
      const view = await voicePage();
      await h.openConv(view, HEARS);
      await view.locator('#voice-button').tap();
      await view.locator('#voice-bar').waitFor();
      await view.locator('#voice-send').tap();
      await view.locator('#toast', { hasText: '说话时间太短，没有发。' }).waitFor();
      await record(view, 2);
      await view.locator('#voice-cancel').tap();
      assert.ok(await view.locator('#voice-bar').isHidden() && await view.locator('#composer').isVisible());
      await record(view, 2);
      await view.evaluate(function () {
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: function () { return 'hidden'; } });
        document.dispatchEvent(new Event('visibilitychange'));
        delete document.visibilityState;
      });
      assert.ok(await view.locator('#voice-bar').isHidden());
      await record(view, 2);
      await view.locator('#back-button').tap();
      await h.openConv(view, HEARS_TOO);
      assert.ok(await view.locator('#voice-bar').isHidden() && await view.locator('#composer').isVisible());
      await micReleased(view);
      for (const [mode, said] of [['denied', '没有麦克风权限'], ['none', '这台设备没有麦克风。']]) {
        await view.evaluate(function (m) { window.__micMode = m; }, mode);
        await view.locator('#voice-button').tap();
        await view.locator('#toast', { hasText: said }).waitFor();
        assert.ok(await view.locator('#voice-bar').isHidden());
      }
      await view.waitForTimeout(500);
      const state = await arrived();
      assert.deepStrictEqual([state.uploads, state.sent], [[], []], 'nothing uploaded, nothing sent');
      await h.noProblems(view);
      await view.context().close();
    });

    await step('voice: the microphone taken away while it records: said, the row is back, nothing sent', async function () {
      const view = await voicePage();
      await h.openConv(view, HEARS);
      await record(view, 2);
      await view.evaluate(function () { window.__mic[0].getTracks().forEach(function (t) { t.stop(); }); });
      await view.locator('#toast', { hasText: '录音没有成功，请再试一次。' }).waitFor();
      assert.ok(await view.locator('#voice-bar').isHidden() && await view.locator('#composer').isVisible());
      assert.deepStrictEqual((await arrived()).sent, []);
      await h.noProblems(view);
      await view.context().close();
    });

    await step('voice: at two minutes it is sent by itself', async function () {
      const view = await voicePage();
      await h.openConv(view, HEARS);
      await record(view, 2);
      await later(view, 119);
      await view.locator('#voice-clock').getByText('1:59', { exact: true }).waitFor();
      assert.ok(await view.locator('#voice-bar').isVisible());
      await later(view, 120);
      await view.locator('#voice-bar').waitFor({ state: 'hidden' });
      await view.locator('#messages .msg-me a', { hasText: LINK }).waitFor();
      assert.deepStrictEqual((await arrived()).sent, ['（语音消息）']);
      await micReleased(view);
      await h.noProblems(view);
      await view.context().close();
    });

    await step('voice: with a file chosen before it; the conversation left while it uploads: sent into the one it was said in; what is typed meanwhile stays', async function () {
      const view = await voicePage();
      await h.openConv(view, HEARS);
      const id = await openId(view);
      await view.setInputFiles('#file-input', [{ name: '图.png', mimeType: 'image/png', buffer: Buffer.from('made up') }]);
      await view.locator('#attachments .attachment.is-done').waitFor();
      await mock('/__mock/set', { upload_delay: 1.5 });
      await record(view, 2);
      const got = view.waitForRequest(function (r) { return r.url().endsWith('/c/send'); });
      await view.locator('#voice-send').tap();
      await view.locator('#text').fill('还没写完的一句');
      await view.locator('#back-button').tap();
      await h.openConv(view, FIRST);
      const sent = (await got).postDataJSON();
      assert.deepStrictEqual([sent.conversation, sent.content, sent.uploads.length], [id, '（语音消息）', 2]);
      await view.locator('#back-button').tap();
      await h.openConv(view, HEARS);
      await view.locator('#messages .msg-me a', { hasText: LINK }).waitFor();
      assert.strictEqual(await view.locator('#text').inputValue(), '还没写完的一句');
      assert.ok(await view.locator('#attachments').isHidden());
      await mock('/__mock/set', { upload_delay: 0 });
      await h.noProblems(view);
      await view.context().close();
    });

    await step('voice: a recording that did not upload stays with 重传, and goes when that works', async function () {
      const view = await voicePage();
      await h.openConv(view, HEARS);
      await mock('/__mock/set', { upload_refuse: 507 });
      h.expectStatus(/status of 507/);
      await record(view, 2);
      await view.locator('#voice-send').tap();
      const chip = view.locator('#attachments .attachment.is-failed');
      await chip.waitFor();
      assert.match(await chip.locator('.attachment-name').innerText(), NAME);
      assert.deepStrictEqual((await arrived()).sent, []);
      await mock('/__mock/set', { upload_refuse: 0 });
      await chip.locator('.attachment-retry').tap();
      await view.locator('#messages .msg-me a', { hasText: LINK }).waitFor();
      assert.deepStrictEqual((await arrived()).sent, ['（语音消息）']);
      assert.ok(await view.locator('#attachments').isHidden());
      await h.noProblems(view);
      await view.context().close();
    });

    for (const scheme of ['light', 'dark']) {
      await step('voice: the bar reads at each size of the text, ' + scheme, async function () {
        const view = await voicePage({ colorScheme: scheme });
        await h.openConv(view, HEARS);
        for (const size of ['small', 'standard', 'large', 'xlarge']) {
          await view.evaluate(function (s) { document.querySelector('#text-sizes .size-step[data-size="' + s + '"]').click(); }, size);
          await view.locator('#voice-button').waitFor();
          await h.settled(view);
          const row = await view.locator('#composer').boundingBox();
          await h.fitsWidth(view, '#composer *');
          await record(view, 7);
          await h.settled(view);
          await h.fitsWidth(view, '#voice-bar, #voice-bar *');
          const bar = await view.locator('#voice-bar').boundingBox();
          assert.ok(Math.abs(bar.height - row.height) <= 1, size + ': as high as the row it stands for: ' + bar.height + ' / ' + row.height);
          for (const selector of ['#voice-clock', '#voice-cancel', '#voice-send']) {
            const c = await h.colours(view, selector);
            assert.ok(h.contrast(c.fg, c.bg) >= 4.5, size + ' ' + selector + ' ' + JSON.stringify(c));
            const n = await view.locator(selector).evaluate(function (b) { return { cut: b.scrollWidth > b.clientWidth, high: b.getBoundingClientRect().height }; });
            assert.ok(!n.cut && (selector === '#voice-clock' || n.high >= 40), size + ' ' + selector + ' ' + JSON.stringify(n));
          }
          const dot = await view.evaluate(function () {
            return [getComputedStyle(document.querySelector('.voice-dot')).backgroundColor, getComputedStyle(document.getElementById('composer-wrap')).backgroundColor];
          });
          assert.ok(h.contrast(dot[0], dot[1]) >= 3, size + ' the dot ' + dot.join(' on '));
          await shot(view, 'x11-voice-bar-' + size + '-phone-' + scheme);
          await view.locator('#voice-cancel').tap();
        }
        await h.noProblems(view);
        await view.context().close();
      });
    }

    await step('voice: in English: the button, the bar, the message', async function () {
      const view = await voicePage();
      await mock('/__mock/set', { language: 'en' });
      await view.reload();
      await view.waitForFunction(function () { return document.documentElement.lang === 'en' && document.querySelectorAll('#conv-list .conv-row').length > 0; });
      await h.openConv(view, HEARS);
      await view.locator('#voice-button').waitFor();
      assert.strictEqual(await view.locator('#voice-button').getAttribute('aria-label'), 'Voice message');
      await record(view, 2);
      assert.deepStrictEqual(await view.locator('#voice-bar button').allInnerTexts(), ['Cancel', 'Send']);
      await view.locator('#voice-send').tap();
      await view.locator('#messages .msg-me a', { hasText: LINK }).waitFor();
      assert.deepStrictEqual((await arrived()).sent, ['(voice message)']);
      await h.noProblems(view);
      await view.context().close();
    });




    const shown = function (page) {
      return page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#search-hits > *'), function (hit) {
          const link = hit.querySelector('a');
          return { marks: Array.prototype.map.call(hit.querySelectorAll('mark'), function (m) { return m.textContent; }),
            text: hit.querySelector('.search-hit-text').firstChild.textContent, who: hit.querySelector('.search-hit-who').textContent,
            title: hit.querySelector('.search-hit-title') ? hit.querySelector('.search-hit-title').textContent : null,
            href: link ? link.getAttribute('href') : null, download: link ? link.getAttribute('download') : null };
        });
      });
    };
    const settledHits = async function (page, count) {
      await page.waitForFunction(function (n) {
        return document.querySelectorAll('#search-hits > *').length === n && (n === 0 || document.getElementById('search-note').hidden);
      }, count);
    };
    const ARCHIVED = '给导出加上进度条';
    const files = {};
    context = await h.phone(browser);
    page = await h.start(context);

    for (const [name, size] of [['季度报表 三稿.pdf', 20480], ['草图.png', 2048], ['季度报表 终稿.pdf', 40960]]) {
      files[name] = await mock('/__mock/file', { name: name, size: size });
    }
    const idOf = async function (title) { return Number(await h.row(page, title).getAttribute('data-id')); };
    const one = await idOf(FIRST);
    const old = await idOf(ARCHIVED);
    const link = function (name) { return '[' + name + '](' + files[name].url + ')'; };
    const third = (await mock('/__mock/say', { conversation: one, content: '三稿在这里：' + link('季度报表 三稿.pdf') })).id;
    for (let i = 0; i < 60; i++) await mock('/__mock/say', { conversation: one, content: '后来的第 ' + i + ' 条' });
    await mock('/__mock/say', { conversation: one, content: '画好了 ' + link('草图.png') });
    const last = (await mock('/__mock/say', { conversation: old, content: '终稿：先对账，再按 Harbor 的口径汇总。' + link('季度报表 终稿.pdf') })).id;
    await mock('/__mock/conversation', { id: old, archived: true });

    await step('search, second step: several words in any order, each marked; more than six are refused with what to do', async function () {
      await h.filter(page, 'harbor 上传');
      await page.locator('#search-messages').tap();
      await page.locator('#search-hits .search-hit').first().waitFor();
      assert.ok(await page.locator('#search-here').isHidden(), 'no conversation is open: only all of them');
      const hits = await shown(page);
      assert.ok(hits.every(function (hit) { return hit.marks.length >= 1; }), JSON.stringify(hits));
      h.expectStatus(/status of 400/);
      await page.locator('#search-text').fill('一 二 三 四 五 六 七');
      await page.locator('#search-go').tap();
      await page.locator('#search-note', { hasText: '最多同时找 6 个词' }).waitFor();
      assert.strictEqual((await shown(page)).length, 0);
      await h.fitsWidth(page, '#search-layer *');
      await h.noProblems(page);
    });

    await step('search, second step: 归档的也找 finds the archived one; its hit opens it at the message, and it stays open', async function () {
      await page.locator('#search-text').fill('口径 HARBOR 对账');
      await page.locator('#search-go').tap();
      await page.locator('#search-note', { hasText: '没有找到。' }).waitFor();
      await page.locator('.search-archived').tap();
      await settledHits(page, 1);
      const [hit] = await shown(page);
      assert.deepStrictEqual([hit.title, hit.marks], [ARCHIVED, ['对账', 'Harbor', '口径']]);
      await shot(page, 'x12-search-words-archived-phone-light');
      await page.locator('#search-hits .search-hit').tap();
      await h.convShown(page, ARCHIVED);
      await page.locator('#messages .msg.is-revealed[data-id="' + last + '"]').waitFor();

      await mock('/__mock/conversation', { id: old, unread: true });
      await mock('/__mock/drop');
      await page.waitForTimeout(2500);
      assert.strictEqual(await page.locator('#conv-title').innerText(), ARCHIVED);
      assert.ok(await page.locator('#conv').isVisible());
      await page.locator('#conv-more').tap();
      assert.ok(await page.locator('#conv-menu-archive').isHidden());
      assert.ok(await page.locator('#conv-menu-pin').isHidden());
      await page.locator('#conv-menu-close').tap();
      await page.locator('#back-button').tap();
      assert.strictEqual(await h.row(page, ARCHIVED).count(), 0, 'and it is not in the list');
      await h.noProblems(page);
    });

    await step('search, second step: from the main menu, on the list: no text, the cursor in the box; 文件 lists them all; a step back closes the sheet', async function () {
      await h.filter(page, '');
      await page.locator('#menu-button').tap();
      assert.strictEqual(await page.locator('#menu-search').innerText(), '搜索消息和文件');
      await shot(page, 'x12-search-menu-phone-light');
      await page.locator('#menu-search').tap();
      await page.locator('#search-layer').waitFor();
      assert.ok(await page.locator('#menu').isHidden(), 'one sheet at a time');
      assert.strictEqual(await page.locator('#search-text').inputValue(), '');
      assert.strictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'search-text');
      assert.deepStrictEqual(await chosen(page), ['所有会话', '消息']);
      assert.ok(await page.locator('#search-here').isHidden(), 'no conversation is open');
      assert.strictEqual((await shown(page)).length, 0);
      await page.locator('#search-kind .size-step[data-kind="files"]').tap();
      await settledHits(page, 2);
      assert.deepStrictEqual((await shown(page)).map(function (hit) { return [hit.text, hit.title]; }),
        [['草图.png', FIRST], ['季度报表 三稿.pdf', FIRST]]);
      await page.goBack();
      await page.locator('#search-layer').waitFor({ state: 'hidden' });
      assert.ok(await page.locator('#conv-list').isVisible());
      await h.noProblems(page);
    });

    await step('search, second step: files, all without a text, by the name with one; the link downloads; 在会话里看 opens the conversation at its message', async function () {
      await h.openConv(page, FIRST);
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-search').tap();
      await page.locator('#search-kind .size-step[data-kind="files"]').tap();
      await settledHits(page, 2);
      assert.deepStrictEqual(await chosen(page), ['这个会话', '文件']);
      assert.ok(await page.locator('#search-archived').isDisabled(), 'one conversation is searched wherever it is');
      let hits = await shown(page);
      assert.deepStrictEqual(hits.map(function (hit) { return [hit.text, hit.title, hit.who]; }),
        [['草图.png', null, 'Bot'], ['季度报表 三稿.pdf', null, 'Bot']]);
      await shot(page, 'x12-search-files-here-phone-light');
      await page.locator('#search-where .size-step').first().tap();
      await page.waitForFunction(function () { return document.querySelector('#search-hits .search-hit-title') !== null; });
      await settledHits(page, 2);
      await page.locator('.search-archived').tap();
      await settledHits(page, 3);
      await page.locator('#search-text').fill('报表 季度');
      await page.locator('#search-go').tap();
      await settledHits(page, 2);
      hits = await shown(page);
      assert.deepStrictEqual(hits.map(function (hit) { return [hit.text, hit.title, hit.href, hit.download]; }), [
        ['季度报表 终稿.pdf', ARCHIVED, files['季度报表 终稿.pdf'].url, '季度报表 终稿.pdf'],
        ['季度报表 三稿.pdf', FIRST, files['季度报表 三稿.pdf'].url, '季度报表 三稿.pdf']]);
      assert.strictEqual(await page.locator('#search-hits .file-size').first().innerText(), '40 KB');
      await h.fitsWidth(page, '#search-layer *');
      await shot(page, 'x12-search-files-phone-light');
      const [download] = await Promise.all([page.waitForEvent('download'), page.locator('#search-hits a').nth(1).tap()]);
      assert.strictEqual(download.suggestedFilename(), '季度报表 三稿.pdf');
      await page.locator('#search-hits .search-file-place').nth(1).tap();
      await page.locator('#search-layer').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg.is-revealed[data-id="' + third + '"]').waitFor();

      await mock('/__mock/edit', { id: last, content: '撤下了' });
      await h.noProblems(page);
    });

    await step('search, second step: the words 消息 and 文件 change what is looked for with the text that is there; a file whose message is gone', async function () {
      const extra = await mock('/__mock/file', { name: '季度小结.txt', text: '草稿' });
      const said = (await mock('/__mock/say', { conversation: one, content: '小结 [季度小结.txt](' + extra.url + ')' })).id;
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-search').tap();
      await page.locator('#search-text').fill('季度小结');
      await page.locator('#search-kind .size-step[data-kind="files"]').tap();
      await settledHits(page, 1);
      await page.locator('#search-kind .size-step[data-kind="messages"]').tap();
      await page.locator('#search-hits .search-hit').waitFor();
      await page.locator('#search-kind .size-step[data-kind="files"]').tap();
      await page.locator('#search-hits .search-file').waitFor();
      await mock('/__mock/edit', { id: said, content: '撤下了' });
      await page.locator('#search-hits .search-file-place').tap();
      await page.locator('#toast', { hasText: '那条消息找不到了' }).waitFor();
      assert.strictEqual(await page.locator('#conv-title').innerText(), FIRST);
      await h.noProblems(page);
    });
    await context.close();

    context = await h.phone(browser, { colorScheme: 'dark' });
    page = await h.start(context);
    await step('search, second step, dark: the choices and a file readable, at the largest text too', async function () {
      const file = await mock('/__mock/file', { name: '一个名字特别长的文件：季度报表的第三稿和它的全部附件以及说明.pdf', size: 20480 });
      await mock('/__mock/say', { conversation: one, content: '[文件](' + file.url + ')' });
      await h.openConv(page, FIRST);
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-search').tap();
      await page.locator('#search-kind .size-step[data-kind="files"]').tap();
      await page.locator('#search-hits .search-file').first().waitFor();
      for (const sel of ['#search-here', '#search-here-title', '.search-archived span', '#search-hits .search-hit-text',
        '#search-hits .file-size', '#search-hits .search-hit-head']) {
        const got = await h.colours(page, sel);
        assert.ok(h.contrast(got.fg, got.bg) >= 4.5, sel + ' ' + JSON.stringify(got));
      }
      await shot(page, 'x12-search-files-phone-dark');
      await page.evaluate(function () { document.documentElement.setAttribute('data-text-size', 'xlarge'); });
      await h.fitsWidth(page, '#search-layer *');
      await shot(page, 'x12-search-files-phone-dark-xlarge');
      await h.noProblems(page);
    });
    await context.close();

    context = await h.desktop(browser);
    page = await h.start(context);
    await step('search, second step, desktop: from the list with a conversation open, all is chosen and this one is offered', async function () {
      await h.openConv(page, FIRST);
      await h.filter(page, '边界');
      await page.locator('#search-messages').click();
      await page.locator('#search-hits .search-hit').first().waitFor();
      assert.deepStrictEqual(await chosen(page), ['所有会话', '消息']);
      assert.strictEqual(await page.locator('#search-here-title').innerText(), FIRST);
      await page.locator('#search-here').click();
      await page.waitForFunction(function () {
        return document.querySelector('#search-hits .search-hit') !== null && document.querySelector('#search-hits .search-hit-title') === null;
      });
      await shot(page, 'x12-search-choices-desktop-light');

      await page.locator('#search-close').click();
      await page.locator('#menu-button').click();
      await page.locator('#menu-search').click();
      await page.locator('#search-layer').waitFor();
      assert.deepStrictEqual(await chosen(page), ['所有会话', '消息']);
      assert.strictEqual(await page.locator('#search-here-title').innerText(), FIRST);
      assert.strictEqual(await page.locator('#search-text').inputValue(), '');
      await h.noProblems(page);
    });
    await context.close();




    await mock('/__mock/reset');
    context = await h.desktop(browser);
    page = await h.start(context);
    const noteIs = function (id, text, ms) {
      return page.waitForFunction(function (a) { return document.getElementById(a.id).textContent === a.text; },
        { id: id, text: text }, { timeout: ms || 10000 });
    };
    await step('slow line: usage that is there at the fourth question is shown; until then the sheet says for how long it has been reading', async function () {
      await mock('/__mock/set', { usage_pending: 3 });
      await page.locator('#menu-button').click();
      await page.locator('#menu-usage').click();
      await noteIs('usage-note', '正在读取…');
      await page.clock.setFixedTime(new Date(h.NOW.getTime() + 23000));
      await noteIs('usage-note', '正在读取…已等 23 秒。');
      await shot(page, 'x13-usage-reading-desktop-light');
      assert.ok(await page.locator('#usage-refresh').isDisabled());
      await page.locator('#usage-body table').waitFor({ timeout: 30000 });
      assert.strictEqual((await h.mockState()).usage, 4);
      await noteIs('usage-note', '读取于 14:30');
      assert.ok(await page.locator('#usage-refresh').isEnabled());
      await page.waitForTimeout(6000);
      assert.strictEqual((await h.mockState()).usage, 4, 'it is there: nothing more is asked');
      assert.strictEqual(await page.locator('#usage-note').innerText(), '读取于 14:30');
      await h.noProblems(page);
    });

    await step('slow line: usage that never comes ends after two minutes with a sentence and can be asked for again; a sheet that was closed asks nothing', async function () {

      for (const had of [true, false]) {
        await page.clock.setFixedTime(h.NOW);
        await mock('/__mock/set', { usage_pending: 1000 });
        if (had) {
          await page.locator('#usage-refresh').click();
          await noteIs('usage-note', '正在读取新的，下面是上一次读到的（14:20）。');
        } else {
          await page.route('**/c/usage', function (route) {
            route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ text: '', at: null, pending: true }) });
          });
          await page.locator('#menu-button').click();
          await page.locator('#menu-usage').click();
          await noteIs('usage-note', '正在读取…');
        }
        await page.clock.setFixedTime(new Date(h.NOW.getTime() + 121000));
        await noteIs('usage-note', had ? '等了两分钟，新的还没读完；下面是上一次读到的（14:20）。点「刷新」再读一次。'
          : '等了两分钟还没读完。点「刷新」再读一次。', 15000);
        assert.strictEqual(await page.locator('#usage-body table').count(), had ? 1 : 0);
        await shot(page, 'x13-usage-given-up-' + (had ? 'old' : 'none') + '-desktop-light');
        const asked = (await h.mockState()).usage;
        await page.waitForTimeout(6000);
        assert.strictEqual((await h.mockState()).usage, asked, 'given up: nothing more is asked');
        await page.clock.setFixedTime(h.NOW);
        await page.locator('#usage-refresh').click();
        await noteIs('usage-note', had ? '正在读取新的，下面是上一次读到的（14:20）。' : '正在读取…');
        await page.locator('#usage-close').click();
      }
      await page.unroute('**/c/usage');
      const closed = (await h.mockState()).usage;
      await page.waitForTimeout(6000);
      assert.strictEqual((await h.mockState()).usage, closed, 'a closed sheet asks nothing');
      await mock('/__mock/set', { usage_pending: 0 });
      await h.noProblems(page);
    });

    await step('slow line: every other question says that it is waiting, and after its time that the Bot did not answer in time and how to ask again', async function () {
      const late = 'Bot 没有及时回答，可以再试一次';
      const held = [];
      let hold = true;
      h.expectStatus(/status of 502/);
      const slow = /\/c\/(info|history|commands|sessions|dirs|choices)(\?|$)/;
      await page.route(slow, function (route) {
        if (hold) held.push(route);
        else route.continue();
      });
      async function letGo() {
        await page.waitForTimeout(100);
        for (const route of held.splice(0)) {
          await route.fulfill({ status: 502, contentType: 'application/json', body: JSON.stringify({ error: late, code: 'BOT_TIMEOUT' }) });
        }
      }
      await h.openConv(page, FIRST);
      await page.locator('#text').fill('/');
      await page.locator('#palette').waitFor();
      assert.match(await page.locator('#palette').innerText(), /正在读取命令…/);
      await letGo();
      await page.locator('#palette', { hasText: 'Bot 没有及时回答，命令没读到；把 / 删掉再输一次，会重新读。' }).waitFor();
      await page.locator('#text').fill('');
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-info').click();
      await noteIs('info-note', '正在读取…');
      await letGo();
      await noteIs('info-note', '没读到 Bot 那边的信息：' + late);
      await page.locator('#info-close').click();

      hold = false;
      await page.locator('#text').fill('/');
      await page.locator('#palette .palette-item').first().waitFor();
      await page.locator('#text').fill('');
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-info').click();
      await page.locator('#info-list [data-key="session_id"], #info-list [data-key="model"]').first().waitFor();
      await page.locator('#info-close').click();


      await h.openConv(page, '周报数据核对');
      await page.locator('#history-more').waitFor();
      hold = true;
      await page.locator('#history-more').click();
      await page.waitForFunction(function () { return document.getElementById('history-more').textContent === '正在读取…'; });
      await letGo();
      await noteIs('history-note', '没读到：' + late);
      hold = false;
      await page.locator('#history-more').click();
      await page.locator('#history-turns .past-turn').first().waitFor();


      hold = true;
      await page.locator('#new-button').click();
      await noteIs('new-dirs-note', '正在读取可以选的目录…');
      await letGo();
      await noteIs('new-dirs-note', 'Bot 没有及时回答，没读到可以选的目录和模型；目录可以直接填，关掉再打开会重新读。');
      await page.locator('#new-tab-attach').click();
      await noteIs('attach-note', '正在读取…');
      await letGo();
      await noteIs('attach-note', '没读到：' + late);
      hold = false;
      await page.locator('#attach-more').click();
      await page.locator('#attach-list .attach-row').first().waitFor();
      await page.locator('#new-cancel').click();
      await page.locator('#new-button').click();
      await page.locator('#new-dirs .dir-row').first().waitFor();
      hold = true;
      await page.locator('#new-dirs .dir-row[data-kind="root"]').first().click();
      await noteIs('new-subdirs-note', '正在列出…');
      await letGo();
      await noteIs('new-subdirs-note', late);
      hold = false;
      await page.locator('#new-dirs .dir-row[data-kind="root"]').first().click();
      await page.locator('#new-subdirs .subdir-row').first().waitFor();
      await page.locator('#new-cancel').click();

      hold = true;
      await page.locator('#new-button').click();
      await letGo();
      await noteIs('new-dirs-note', 'Bot 没有及时回答，下面是上次读到的；目录也可以直接填，关掉再打开会重新读。');
      await page.locator('#new-cancel').click();
      hold = false;
      await letGo();
      await page.unroute(slow);
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await h.noProblems(page);
    });
    await context.close();


    const env = Object.assign({}, process.env);
    if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
    const keeping = await h.chromium.launch({ channel: 'chromium', env: env, ignoreDefaultArgs: ['--disable-back-forward-cache'] });
    try {
      await step('after the session ended, one step back from the login page: the kept page loads anew and goes to the login again', async function () {
        const base = 'http://127.0.0.1:' + server.port;
        await mock('/__mock/set', { login_gone: false });
        const kept = await h.desktop(keeping);
        const page = await kept.newPage();


        await page.addInitScript(function () {
          window.addEventListener('pageshow', function (event) { if (event.persisted) sessionStorage.setItem('test-restored', '1'); });
        });
        await page.goto(base + '/');
        await page.locator('#conv-list .conv-row').first().click();
        await page.waitForFunction(function () { return document.querySelectorAll('#messages .msg').length > 0; });
        await mock('/__mock/set', { login_gone: true });
        await mock('/__mock/drop');
        await page.waitForURL(base + '/auth/', { timeout: 20000 });
        await page.goBack({ waitUntil: 'commit', timeout: 8000 }).catch(function () {});
        await page.waitForURL(base + '/auth/', { timeout: 15000 });
        assert.strictEqual(await page.evaluate(function () { return sessionStorage.getItem('test-restored'); }), '1',
          'the browser did show the kept page again');
        assert.strictEqual(await page.locator('#conv-list .conv-row').count(), 0, 'nothing of the list is on screen');
        await mock('/__mock/set', { login_gone: false });
        await kept.close();
      });
    } finally {
      await keeping.close();
    }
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
