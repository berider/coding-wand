











'use strict';

const OUT = process.env.README_SHOTS;
if (!OUT) {
  console.log('readme_shots: set README_SHOTS=/dir to make the README\'s pictures; nothing done.');
  process.exit(0);
}

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const h = require('./e2e.cjs');

const mock = h.mock;
const step = h.step;
const WORKING = 'Split the upload module';
const RELEASE = 'Release checklist for 2.4';
const CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/;

const KEEP = new Set(['IHDR', 'PLTE', 'IDAT', 'IEND', 'tRNS', 'gAMA', 'cHRM', 'sRGB', 'sBIT', 'bKGD', 'pHYs']);
let base = '';


function onlyNeeded(data) {
  const out = [data.subarray(0, 8)];
  for (let at = 8; at < data.length;) {
    const size = data.readUInt32BE(at);
    const type = data.toString('latin1', at + 4, at + 8);
    if (KEEP.has(type)) out.push(data.subarray(at, at + 12 + size));
    at += 12 + size;
  }
  return Buffer.concat(out);
}

function chunks(data) {
  const types = [];
  for (let at = 8; at < data.length; at += 12 + data.readUInt32BE(at)) types.push(data.toString('latin1', at + 4, at + 8));
  return types;
}

async function shot(page, name) {
  await h.settled(page);

  await page.evaluate(function () { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); });
  const file = path.join(OUT, name + '.png');

  fs.writeFileSync(file, onlyNeeded(await page.screenshot({ animations: 'disabled' })));
  const extra = chunks(fs.readFileSync(file)).filter(function (t) { return !KEEP.has(t); });
  assert.deepStrictEqual(extra, [], name + ': chunks beyond what a picture needs');
}


async function start(context) {
  await mock('/__mock/reset');
  await mock('/__mock/set', { seed: 'readme', language: 'en' });
  const page = await h.watchedPage(context);
  await page.goto(base + '/');
  await h.row(page, WORKING).waitFor();
  return page;
}


async function english(page, where) {
  const text = await page.evaluate(function (sel) { return document.querySelector(sel).innerText; }, where);
  assert.doesNotMatch(text, CJK, where + ': ' + text);
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const server = await h.startMock();
  base = 'http://127.0.0.1:' + server.port;
  h.setBase(base);
  const env = Object.assign({}, process.env);
  if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
  const browser = await h.chromium.launch({ channel: 'chromium', env: env });
  console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);
  try {
    const context = await h.phone(browser, { locale: 'en-US' });
    const page = await start(context);

    await step('readme: the list (two machines, a worker under its conversation, one busy, one waiting for an answer)', async function () {

      const fold = page.locator('#conv-list .conv-fold');
      assert.match(await fold.innerText(), /Workers: 1/);
      await fold.tap();
      await h.row(page, 'Code review').waitFor();
      const rows = await h.listRows(page);
      const titles = rows.map(function (r) { return r.title; });
      assert.strictEqual(titles.indexOf('Code review'), titles.indexOf(WORKING) + 1, 'the worker under its conversation: ' + titles);
      const where = await page.locator('#conv-list .conv-machine').allInnerTexts();
      assert.ok(where.some(function (w) { return /laptop/.test(w); }), 'the second machine named: ' + where);
      assert.ok((await page.locator('#conv-list').innerText()).indexOf('❓') >= 0, 'a question waits');
      await english(page, '#list-pane');
      await shot(page, 'console-list');
      await h.noProblems(page);
    });

    await step('readme: a conversation at work (the progress card: steps, tools folded, task list, model line)', async function () {
      await h.openConv(page, WORKING);
      const card = page.locator('#messages .msg-card').last();
      assert.match(await card.innerText(), /Task list[\s\S]*model opus-5/);
      await card.evaluate(function (node) { node.scrollIntoView({ block: 'end' }); });
      await english(page, '#conv');
      await shot(page, 'console-working');
      await h.noProblems(page);
    });

    await step('readme: the answer has arrived', async function () {
      await mock('/__mock/set', { readme_answer: true });
      await page.locator('#messages .msg-bot .body', { hasText: 'Shall I go on in this turn?' }).waitFor();
      const answer = page.locator('#messages .msg-bot:not(.msg-card)').last();
      await answer.evaluate(function (node) { node.scrollIntoView({ block: 'end' }); });
      await english(page, '#conv');
      await shot(page, 'console-answer');
      await h.noProblems(page);
    });

    await step('readme: forwarding a piece of the answer into another conversation', async function () {
      const answer = page.locator('#messages .msg-bot:not(.msg-card)').last();
      const part = await answer.evaluate(function (node) {
        const item = node.querySelector('.body li');
        const range = document.createRange();
        range.selectNodeContents(item);
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(range);
        return String(window.getSelection());
      });
      assert.ok(part.length > 10, part);
      await answer.locator('.msg-more').tap();
      await page.locator('#msg-menu-forward').tap();
      await page.locator('#forward-layer').waitFor();
      await page.locator('#forward-list .forward-row', { hasText: RELEASE }).tap();
      assert.ok(await page.locator('#forward-send').isEnabled());
      await english(page, '#forward-layer');
      await shot(page, 'console-forward');
      await page.locator('#forward-close').tap();
      await page.locator('#forward-layer').waitFor({ state: 'hidden' });
      await h.noProblems(page);
    });

    await step('readme: the panel of waiting questions, answers as buttons', async function () {
      await page.goBack();
      await h.row(page, RELEASE).waitFor();
      await h.openConv(page, RELEASE);
      await page.locator('#asks-button').tap();
      await page.locator('#asks-layer').waitFor();
      const options = await page.locator('#asks-groups .ask-option').allInnerTexts();
      assert.ok(options.indexOf('2.4.0') >= 0 && options.indexOf('tonight') >= 0, 'answers as buttons: ' + options);
      await english(page, '#asks-layer');
      await shot(page, 'console-questions');
      await page.keyboard.press('Escape');
      await h.noProblems(page);
    });

    await step('readme: the form for a new conversation (machine, CLI, directory, model)', async function () {
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await page.goBack();
      await h.row(page, WORKING).waitFor();
      await page.locator('#new-button').tap();
      await page.locator('#new-form').waitFor();
      await page.locator('#new-machine-field').waitFor();
      await page.locator('#new-cwd').fill('/srv/projects/harbor-api');
      await page.locator('#new-model-field').waitFor();
      await page.selectOption('#new-model', 'opus-5');
      await page.locator('#new-name').fill('Rate limits for uploads');

      await page.evaluate(function () {
        for (let node = document.getElementById('new-cwd'); node; node = node.parentElement) node.scrollTop = 0;
      });
      await english(page, '#new-form');
      await shot(page, 'console-new');
      await page.locator('#new-cancel').tap();
      await h.noProblems(page);
    });
    await context.close();

    await step('readme: wide, the list beside the open conversation', async function () {
      const wide = await h.desktop(browser, { locale: 'en-US' });
      const page = await start(wide);
      await mock('/__mock/set', { readme_answer: true });
      await h.openConv(page, WORKING);
      await page.locator('#messages .msg-bot .body', { hasText: 'Shall I go on in this turn?' }).waitFor();
      await page.locator('#list-pane').waitFor();
      await shot(page, 'console-wide');
      await h.noProblems(page);
      await wide.close();
    });
  } finally {
    await browser.close();
    server.child.kill('SIGTERM');
  }

  const failed = h.results.filter(function (r) { return !r.ok; });
  console.log('\n' + (h.results.length - failed.length) + ' passed, ' + failed.length + ' failed; pictures in ' + OUT);
  process.exitCode = failed.length ? 1 : 0;
}

main().catch(function (err) {
  console.error(err);
  process.exitCode = 1;
});
