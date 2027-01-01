







'use strict';

const OUT = process.env.DESIGN_SHOTS;
if (!OUT) {
  console.log('design_shots: set DESIGN_SHOTS=/dir to make the pictures; nothing done.');
  process.exit(0);
}

const fs = require('fs');
const path = require('path');
const h = require('./e2e.cjs');

const mock = h.mock;
const step = h.step;
const MAIN = '重构上传模块，拆成解析和落盘两层';
const RELEASE = '2.4 发布前检查';
const LONG = ['接着做，按下面的顺序来：', '', '1. 先把 views.py 里的三处检查搬到 parse.py，一处一个提交；',
  '2. 每搬一处就跑一遍 tests/test_upload.py，失败了先停下来告诉我；', '3. 上限的数字统一放进 LIMITS，别再写死在函数里；', '',
  '注意 store.write 现在会抛 OSError，views.py 里要接住，给用户一句看得懂的话。', '',
  '全部做完以后，把改动前后的行数再列一张表，和这次的放在一起。'].join('\n');
let base = '';


async function shot(page, name, keep) {
  if (!keep) await page.evaluate(function () { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); });
  await h.settled(page);
  await page.screenshot({ path: path.join(OUT, name + '.png'), animations: 'disabled' });
}

async function start(context) {
  await mock('/__mock/reset');
  await mock('/__mock/set', { seed: 'design', language: 'zh' });
  const page = await h.watchedPage(context);
  await page.goto(base + '/');
  await h.row(page, MAIN).waitFor();
  await page.locator('#conv-list .conv-fold').first().click();
  return page;
}


async function toAnswerEnd(page) {
  await page.evaluate(function () {
    const thread = document.getElementById('thread');
    const last = Array.prototype.filter.call(document.querySelectorAll('#messages .msg-bot:not(.msg-card)'), function (n) {
      return n.querySelector('table');
    }).pop();
    thread.scrollTop += last.getBoundingClientRect().bottom - thread.getBoundingClientRect().bottom + 16;
  });
}

async function phoneShots(browser, scheme) {
  const context = await h.phone(browser, { viewport: { width: 390, height: 844 }, colorScheme: scheme });
  const page = await start(context);
  const name = function (what) { return what + '-' + scheme; };

  await step(scheme + ': list', async function () { await shot(page, name('list')); });
  await step(scheme + ': list-menu', async function () {
    await h.press(page, h.row(page, '把配置迁到 TOML'), 700);
    await page.locator('#conv-menu').waitFor();
    await shot(page, name('list-menu'));
    await page.locator('#conv-menu-close').tap();
  });
  await step(scheme + ': list-search', async function () {
    const open = page.locator('#search-button');
    if (await open.count()) await open.tap();
    await page.locator('#search').fill('harbor');
    await shot(page, name('list-search'), true);
    await page.locator('#search').fill('');
    if (await open.count()) await page.locator('#search-off').tap();
  });
  await step(scheme + ': new', async function () {
    await page.locator('#new-button').tap();
    await page.locator('#new-form').waitFor();
    await page.locator('#new-dirs .dir-row').first().waitFor();
    await shot(page, name('new'));
  });
  await step(scheme + ': attach', async function () {
    await page.locator('#new-tab-attach').tap();
    await page.locator('#attach-list .attach-row').first().waitFor();
    await shot(page, name('attach'));
    await page.locator('#new-cancel').tap();
  });
  await step(scheme + ': menu', async function () {
    await page.locator('#menu-button').tap();
    await page.locator('#menu').waitFor();
    await shot(page, name('menu'));
    await page.locator('#menu-close').tap();
  });
  await step(scheme + ': thread-working', async function () {
    await h.openConv(page, MAIN);
    await h.waitAtBottom(page);
    await shot(page, name('thread-working'));
  });
  await step(scheme + ': thread-top', async function () {
    await page.evaluate(function () { document.getElementById('thread').scrollTop = 0; });
    await shot(page, name('thread-top'));
  });
  await step(scheme + ': thread-answer', async function () {
    await toAnswerEnd(page);
    await shot(page, name('thread-answer'));
  });
  await step(scheme + ': msgmenu', async function () {
    await page.locator('#messages .msg-bot:not(.msg-card)', { hasText: '下一步是把' }).locator('.msg-more').tap();
    await page.locator('#msg-menu').waitFor();
    await shot(page, name('msgmenu'));
    if (await page.locator('#msg-menu-enlarge').count()) {
      await page.locator('#msg-menu-enlarge').tap();
      await page.locator('#reader-layer').waitFor();
      await shot(page, name('reader'));
      await page.keyboard.press('Escape');
      await page.locator('#reader-layer').waitFor({ state: 'hidden' });
    } else {
      await page.locator('#msg-menu-close').tap();
    }
  });
  await step(scheme + ': composer-full', async function () {
    await page.locator('#text').tap();
    await page.locator('#text').fill(LONG);
    if (await page.locator('#composer-grow').count()) {
      await page.locator('#composer-grow').tap();
      await shot(page, name('composer-full'), true);
      await page.locator('#composer-grow').tap();
      await shot(page, name('composer-long'), true);
    }
    await page.locator('#text').fill('');
  });
  await step(scheme + ': asks', async function () {
    await page.goBack();
    await h.row(page, RELEASE).waitFor();
    await h.openConv(page, RELEASE);
    await shot(page, name('ask-card'));
    await page.locator('#asks-button').tap();
    await page.locator('#asks-layer').waitFor();
    await shot(page, name('asks'));
    await h.noProblems(page);
  });
  await context.close();
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const server = await h.startMock();
  base = 'http://127.0.0.1:' + server.port;
  h.setBase(base);
  const env = Object.assign({}, process.env);
  if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
  let browser = null;
  try {
    browser = await h.chromium.launch({ channel: 'chromium', env: env });
    console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);
    for (const scheme of ['dark', 'light']) {
      await phoneShots(browser, scheme);
      await step(scheme + ': wide', async function () {
        const wide = await h.desktop(browser, { colorScheme: scheme });
        const page = await start(wide);
        await h.openConv(page, MAIN);
        await toAnswerEnd(page);
        await shot(page, 'wide-' + scheme);
        await h.noProblems(page);
        await wide.close();
      });
    }
  } finally {
    if (browser) await browser.close();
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
