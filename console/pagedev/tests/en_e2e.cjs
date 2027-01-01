









'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { pathToFileURL } = require('url');
const h = require('./e2e.cjs');

const mock = h.mock;
const step = h.step;
const SHOTS = process.env.EN_SHOTS || h.SHOTS;
const FIRST = '重构上传模块';
const CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/;
const KEY = 'zcb.console.language';
let base = '';

async function shot(page, name) {
  await h.settled(page);
  await page.screenshot({ path: path.join(SHOTS, name + '.png') });
}


async function start(context, language, wait) {
  await mock('/__mock/reset');
  await mock('/__mock/set', { language: language });
  const page = await h.watchedPage(context);
  page.loads = 0;
  page.on('load', function () { page.loads += 1; });
  await page.goto(base + '/');
  if (wait !== false) await page.locator('#conv-list .conv-row').first().waitFor();
  return page;
}

function english(browser, extra) {
  return h.phone(browser, Object.assign({ locale: 'en-US' }, extra || {}));
}


async function markupTexts(page) {
  return page.evaluate(function () {
    const out = [];
    document.querySelectorAll('[data-t]').forEach(function (n) { out.push([n.getAttribute('data-t'), n.textContent]); });
    document.querySelectorAll('[data-t-label]').forEach(function (n) { out.push([n.getAttribute('data-t-label'), n.getAttribute('aria-label')]); });
    document.querySelectorAll('[data-t-placeholder]').forEach(function (n) { out.push([n.getAttribute('data-t-placeholder'), n.getAttribute('placeholder')]); });
    return out;
  });
}

async function main() {
  const EN = await import(pathToFileURL(path.join(__dirname, '..', '..', 'zcb_console', 'static', 'js', 'texts_en.js')).href);
  const ZH = await import(pathToFileURL(path.join(__dirname, '..', '..', 'zcb_console', 'static', 'js', 'texts.js')).href);
  fs.mkdirSync(SHOTS, { recursive: true });
  const server = await h.startMock();
  base = 'http://127.0.0.1:' + server.port;
  h.setBase(base);
  const env = Object.assign({}, process.env);
  if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
  const browser = await h.chromium.launch({ channel: 'chromium', env: env });
  console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);
  try {
    const context = await english(browser);
    const page = await start(context, 'en');

    await step('en: the list in English: the markup\'s texts, <html lang>, the dates, no reload', async function () {
      assert.strictEqual(await page.evaluate(function () { return document.documentElement.lang; }), 'en');
      for (const [key, text] of await markupTexts(page)) {
        assert.strictEqual(text, EN.T[key], key);
      }
      const rows = await h.listRows(page);
      assert.ok(rows.length > 3);
      for (const r of rows) {
        assert.match(r.time, /^(\d\d:\d\d|[A-Z][a-z]{2} \d{1,2}(, \d{4})?)?$/, 'time ' + r.time);
      }
      assert.ok(rows.some(function (r) { return /^[A-Z][a-z]{2} \d/.test(r.time); }), 'a date in English: ' + rows.map(function (r) { return r.time; }).join(' | '));
      assert.strictEqual(await page.evaluate(function (key) { return localStorage.getItem(key); }, KEY), 'en');
      assert.strictEqual(page.loads, 1, 'no reload: the page started in the right language');

      const shell = await (await page.request.get(base + '/')).text();
      assert.ok(shell.indexOf('<title>Wand</title>') > 0, 'the tab while the page starts');
      const manifest = await (await page.request.get(base + '/manifest.webmanifest')).json();
      assert.deepStrictEqual([manifest.name, manifest.short_name, manifest.lang], ['Wand', 'Wand', 'en']);
      await shot(page, 'en-list-phone-light');
      await h.noProblems(page);
    });

    await step('en: a conversation with a card: the Bot\'s English card is folded as a card, the page\'s labels and stamps in English', async function () {
      await h.openConv(page, FIRST);
      const cardsBefore = await page.locator('#messages .msg-card').count();
      await page.locator('#text').fill('Please split the upload module.');
      await page.locator('#send-button').tap();
      await page.locator('#messages .msg-bot .body', { hasText: 'This is the mock\'s answer.' }).waitFor({ timeout: 20000 });
      assert.strictEqual(await page.locator('#messages .msg-card').count(), cardsBefore + 1, 'the English card is a card');
      const card = page.locator('#messages .msg-card').last();
      assert.match(await card.innerText(), /progress/);
      const stamps = await page.locator('#messages .time').allInnerTexts();
      for (const s of stamps.filter(Boolean)) assert.doesNotMatch(s, CJK, 'stamp ' + s);
      assert.strictEqual(await page.locator('#send-button').getAttribute('aria-label'), EN.T.send);
      assert.strictEqual(await page.locator('#text').getAttribute('placeholder'), EN.T.inputPlaceholder);

      const room = await page.evaluate(function () {
        const t = document.getElementById('text');
        const stop = document.getElementById('stop-button');
        const was = stop.hidden;
        stop.hidden = false;
        const style = getComputedStyle(t);
        const canvas = document.createElement('canvas').getContext('2d');
        canvas.font = style.fontWeight + ' ' + style.fontSize + ' ' + style.fontFamily;
        const out = { text: canvas.measureText(t.getAttribute('placeholder')).width,
          room: t.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) };
        stop.hidden = was;
        return out;
      });
      assert.ok(room.text <= room.room, 'the placeholder fits: ' + JSON.stringify(room));
      await card.scrollIntoViewIfNeeded();
      await shot(page, 'en-conversation-card-phone-light');
      await h.noProblems(page);
    });

    await step('en: the search sheet: its choices and a file, on a phone\'s width', async function () {
      const id = Number(await page.locator('#conv-list .conv-row', { hasText: FIRST }).getAttribute('data-id'));
      const file = await mock('/__mock/file', { name: 'quarterly report, third draft.pdf', size: 20480 });
      await mock('/__mock/say', { conversation: id, content: '[draft](' + file.url + ')' });
      await page.locator('#conv-more').tap();
      await page.locator('#conv-menu-search').tap();
      await page.locator('#search-kind .size-step[data-kind="files"]').tap();
      await page.locator('#search-hits .search-file').waitFor();
      const said = await page.locator('#search-layer').innerText();
      assert.doesNotMatch(said.replace(FIRST, ''), CJK, 'the search sheet: ' + said);
      await h.fitsWidth(page, '#search-layer *');
      const over = await page.evaluate(function () {
        return Array.prototype.filter.call(document.querySelectorAll('#search-layer button, .search-archived'), function (b) {
          return b.scrollWidth > b.clientWidth;
        }).map(function (b) { return b.textContent; });
      });
      assert.deepStrictEqual(over, [], 'every control holds its words');
      await shot(page, 'en-search-files-phone-light');
      await page.locator('#search-close').tap();
      await h.noProblems(page);
    });

    await step('en: the conversation\'s menu and the new-conversation form', async function () {
      await page.locator('#conv-more').tap();
      const menu = page.locator('[role="menu"]').filter({ visible: true }).first();
      await menu.waitFor();
      const said = await menu.innerText();
      assert.doesNotMatch(said.replace(FIRST, ''), CJK, 'the conversation menu: ' + said);
      await shot(page, 'en-conversation-menu-phone-light');
      await page.keyboard.press('Escape');
      await page.goBack();
      await page.locator('#conv-list').waitFor();
      await page.locator('#new-button').tap();
      await page.locator('#new-form').waitFor();
      const form = await page.locator('#new-form').innerText();
      assert.ok(form.indexOf(EN.T.newBackend) >= 0, form);

      assert.doesNotMatch(form, CJK, 'the form');
      await shot(page, 'en-new-form-phone-light');
      await page.keyboard.press('Escape');
      await h.noProblems(page);
    });

    await step('en: the menu', async function () {
      await page.evaluate(function () { sessionStorage.clear(); });
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      await page.locator('#menu-button').tap();
      await page.locator('#menu').waitFor();
      const sizes = await page.locator('#text-sizes').innerText();
      for (const label of Object.values(EN.TEXT_SIZE_LABELS)) assert.ok(sizes.indexOf(label) >= 0, label + ' in ' + sizes);
      assert.ok((await page.locator('#menu-version').innerText()).indexOf('0.1.0-mock') >= 0);

      const steps = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#text-sizes .size-step'), function (b) {
          const range = document.createRange();
          range.selectNodeContents(b);
          const text = range.getBoundingClientRect();
          const box = b.getBoundingClientRect();
          return { lines: range.getClientRects().length, room: Math.min(text.left - box.left, box.right - text.right) };
        });
      });
      steps.forEach(function (s) { assert.ok(s.lines === 1 && s.room >= 6, 'a size\'s name fits its button: ' + JSON.stringify(steps)); });

      const menu = (await page.locator('#menu').innerText()).replace(await page.locator('#menu-user').innerText(), '')
        .replace(await page.locator('#menu-device').innerText(), '');
      assert.doesNotMatch(menu, CJK, menu);
      await shot(page, 'en-menu-phone-light');
      await page.locator('#menu-close').tap();
      await h.noProblems(page);
    });

    await step('en: an error: the server cannot be reached, said in the language of the last visit', async function () {
      await mock('/__mock/set', { me_cut: 1 });
      await page.reload();
      await page.locator('#boot-retry').waitFor();
      assert.strictEqual(await page.locator('#boot-text').innerText(), EN.T.bootFailed.trim());
      assert.strictEqual(await page.locator('#boot-retry').innerText(), EN.T.retry);
      await shot(page, 'en-cannot-reach-phone-light');
      await page.locator('#boot-retry').tap();
      await page.locator('#conv-list .conv-row').first().waitFor();
    });
    await context.close();

    await step('en: a Chinese browser that never came here, an English instance: Chinese until GET /c/me, then English after one reload', async function () {
      const zh = await h.phone(browser);
      const page = await start(zh, 'en', false);
      await page.locator('#conv-list .conv-row').first().waitFor();
      assert.strictEqual(await page.evaluate(function () { return document.documentElement.lang; }), 'en');
      assert.strictEqual(await page.locator('#new-button').getAttribute('aria-label'), EN.T.newConversation);
      assert.strictEqual(await page.evaluate(function (key) { return localStorage.getItem(key); }, KEY), 'en');
      assert.strictEqual(page.loads, 2, 'one reload for the language');
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      assert.strictEqual(page.loads, 3, 'no second reload: the device kept the language');
      await h.noProblems(page);
      await zh.close();
    });

    await step('en: an English browser, a service that names no language: Chinese (every instance made before the setting)', async function () {
      const en = await english(browser);
      const page = await start(en, null);
      assert.strictEqual(await page.evaluate(function () { return document.documentElement.lang; }), 'zh-CN');
      assert.strictEqual(await page.locator('#new-button').getAttribute('aria-label'), ZH.T.newConversation);
      assert.strictEqual(await page.evaluate(function (key) { return localStorage.getItem(key); }, KEY), 'zh');
      await h.noProblems(page);
      await en.close();
    });

    await step('en: an English browser on its first visit, GET /c/me cut off: the error in English', async function () {
      const en = await english(browser);
      await mock('/__mock/reset');
      await mock('/__mock/set', { me_cut: 1 });
      const page = await h.watchedPage(en);
      await page.goto(base + '/');
      await page.locator('#boot-retry').waitFor();
      assert.strictEqual(await page.locator('#boot-text').innerText(), EN.T.bootFailed.trim());
      await en.close();
    });

    await step('en: a Chinese browser on its first visit, GET /c/me cut off: the error in Chinese', async function () {
      const zh = await h.phone(browser);
      await mock('/__mock/reset');
      await mock('/__mock/set', { me_cut: 1 });
      const page = await h.watchedPage(zh);
      await page.goto(base + '/');
      await page.locator('#boot-retry').waitFor();
      assert.strictEqual(await page.locator('#boot-text').innerText(), ZH.T.bootFailed);
      await zh.close();
    });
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
