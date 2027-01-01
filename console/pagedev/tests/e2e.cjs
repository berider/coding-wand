










'use strict';

const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const PLAYWRIGHT_DIR = process.env.PLAYWRIGHT_DIR;
const BROWSER_LIBS = process.env.BROWSER_LIBS || '';
const PYTHON = process.env.PYTHON || 'python3';
const ONLY = process.env.ONLY || '';
if (!PLAYWRIGHT_DIR) {
  console.error('Set PLAYWRIGHT_DIR to an installed playwright package directory.');
  process.exit(2);
}
const HERE = path.resolve(__dirname, '..');
const SHOTS = path.join(HERE, 'shots');
const { chromium } = require(PLAYWRIGHT_DIR);


const NOW = new Date('2026-12-22T14:30:00+09:00');

const ZONE = 'Asia/Tokyo';
const STEP = 0.35;

const results = [];
let base = '';
let currentStep = '';
let expectedStatus = null;

function startMock() {
  return new Promise(function (resolve, reject) {
    const child = spawn(PYTHON, ['-I', path.join(HERE, 'mock_server.py'), '--step', String(STEP), '--ping', '3',
      '--now', String(NOW.getTime() / 1000)],
      { stdio: ['ignore', 'pipe', 'inherit'], env: Object.assign({}, process.env, { TZ: ZONE }) });
    let out = '';
    child.stdout.on('data', function (chunk) {
      out += chunk;
      const match = /PORT (\d+)/.exec(out);
      if (match) resolve({ child: child, port: Number(match[1]) });
    });
    child.on('exit', function (code) { reject(new Error('mock exited ' + code)); });
    setTimeout(function () { reject(new Error('mock did not start within 15 s; it printed: ' + out)); }, 15000);
  });
}

async function step(name, fn) {
  if (ONLY && name.indexOf(ONLY) < 0) return;
  const started = Date.now();
  currentStep = name;
  expectedStatus = null;
  try {
    await fn();
    results.push({ name: name, ok: true });
    console.log('PASS ' + name + ' (' + (Date.now() - started) + ' ms)');
  } catch (err) {
    results.push({ name: name, ok: false, error: err });
    console.log('FAIL ' + name + '\n     ' + String(err && err.stack || err).split('\n').slice(0, 14).join('\n     '));
  }
}


async function mock(route, body) {
  const res = await fetch(base + route, { method: 'POST', headers: { 'X-ZCB': '1', 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}) });
  const data = await res.json();
  assert.ok(res.ok, route + ' answered ' + res.status + ' ' + JSON.stringify(data));
  return data;
}

async function mockState() {
  return (await fetch(base + '/__mock/state')).json();
}


async function watchedPage(context) {
  const page = await context.newPage();
  page.problems = [];
  await page.clock.setFixedTime(NOW);
  await page.addInitScript(function () {
    window.__csp = [];
    document.addEventListener('securitypolicyviolation', function (e) {
      window.__csp.push(e.violatedDirective + ' ' + e.blockedURI);
    });
  });
  page.on('pageerror', function (err) { page.problems.push('pageerror: ' + err.message); });
  page.on('console', function (msg) {
    if (msg.type() !== 'error') return;
    const text = msg.text();


    if (currentStep.indexOf('the sanitiser alone') === 0 && /purify\.es\.js$/.test(msg.location().url || '')) return;
    if (expectedStatus && expectedStatus.test(text)) return;
    page.problems.push('console [' + currentStep + ']: ' + text.slice(0, 160) + ' @ ' + JSON.stringify(msg.location()));
  });
  page.on('dialog', function (dialog) { page.problems.push('dialog: ' + dialog.message()); dialog.dismiss(); });
  page.on('request', function (req) {
    if (req.url().indexOf(base) !== 0 && !/^(data|blob):/.test(req.url())) page.problems.push('off-site request: ' + req.url());
  });
  return page;
}

async function noProblems(page) {
  const csp = await page.evaluate(function () { return window.__csp; });
  assert.deepStrictEqual(csp, [], 'CSP violations');
  assert.deepStrictEqual(page.problems, [], 'page problems: ' + page.problems.join(' | '));
}

function phone(browser, extra) {
  return browser.newContext(Object.assign({
    viewport: { width: 360, height: 780 },
    deviceScaleFactor: 2,
    isMobile: true,
    hasTouch: true,
    locale: 'zh-CN',
    timezoneId: ZONE,
    colorScheme: 'light',
    permissions: ['clipboard-read', 'clipboard-write'],
  }, extra || {}));
}

function desktop(browser, extra) {
  return browser.newContext(Object.assign({
    viewport: { width: 1280, height: 800 },
    locale: 'zh-CN',
    timezoneId: ZONE,
    colorScheme: 'light',
    permissions: ['clipboard-read', 'clipboard-write'],
  }, extra || {}));
}


async function start(context) {
  await mock('/__mock/reset');
  const page = await watchedPage(context);
  await page.goto(base + '/');
  await page.locator('#conv-list .conv-row').first().waitFor();
  return page;
}

function row(page, title) {
  return page.locator('#conv-list .conv-row', { hasText: title });
}


async function filter(page, text) {
  if (await page.locator('#search').isHidden()) await page.locator('#search-button').click();
  await page.fill('#search', text);
}


async function press(page, target, ms, by) {
  const box = await target.boundingBox();
  const x = Math.round(box.x + box.width / 2);
  const y = Math.round(box.y + box.height / 2);
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: x, y: y }] });
  for (let i = 1; by && i <= 5; i++) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x + by[0] * i / 5, y: y + by[1] * i / 5 }] });
    await page.waitForTimeout(16);
  }
  await page.waitForTimeout(ms);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await cdp.detach();
}


async function convShown(page, title) {
  await page.locator('#conv').waitFor();
  await page.waitForFunction(function (wanted) {
    return document.getElementById('conv-title').textContent === wanted &&
      document.querySelectorAll('#messages .msg').length > 0 && document.getElementById('thread-note').hidden;
  }, title);
}


async function openConv(page, title) {
  await row(page, title).click();
  await convShown(page, title);
}

function listRows(page) {
  return page.evaluate(function () {
    return Array.prototype.map.call(document.querySelectorAll('#conv-list .conv-row'), function (b) {
      return {
        title: b.querySelector('.conv-name').textContent,
        mark: b.querySelector('.mark').textContent,
        dir: b.querySelector('.conv-where').textContent,
        time: b.querySelector('.conv-time').textContent,
        busy: !b.querySelector('.flag-busy').hidden,
        unread: !b.querySelector('.flag-unread').hidden,
      };
    });
  });
}


function anchor(page) {
  return page.evaluate(function () {
    const thread = document.getElementById('thread');
    const top = thread.getBoundingClientRect().top;
    const nodes = document.getElementById('messages').children;
    for (let i = 0; i < nodes.length; i++) {
      const r = nodes[i].getBoundingClientRect();
      if (r.bottom > top) return { id: nodes[i].dataset.id, top: Math.round(r.top * 10) / 10 };
    }
    return null;
  });
}

function atBottom(page) {
  return page.evaluate(function () {
    const t = document.getElementById('thread');
    return t.scrollHeight - t.scrollTop - t.clientHeight < 2;
  });
}

async function waitAtBottom(page) {
  await page.waitForFunction(function () {
    const t = document.getElementById('thread');
    return t.scrollHeight - t.scrollTop - t.clientHeight < 2;
  });
}


async function fitsWidth(page, selector) {
  const report = await page.evaluate(function (sel) {
    const wide = [];
    document.querySelectorAll(sel).forEach(function (n) {

      if (n.closest('pre, .table-wrap, .math-display') && !n.matches('.table-wrap, .math-display, pre')) return;
      const r = n.getBoundingClientRect();
      if (r.width && r.right > window.innerWidth + 0.5) wide.push(n.id || n.className || n.nodeName);
    });
    return { wide: wide, page: [document.documentElement.scrollWidth, window.innerWidth] };
  }, selector);
  assert.deepStrictEqual(report.wide, [], 'fits the screen: ' + report.wide.join(' '));
  assert.ok(report.page[0] <= report.page[1], 'no sideways scroll ' + report.page);
}


function runningAnimations(page) {
  return page.evaluate(function () {
    return document.getAnimations().filter(function (a) { return a.playState === 'running'; })
      .map(function (a) { return a.animationName || 'transition'; });
  });
}



async function settled(page) {
  await page.waitForFunction(function () {
    return document.getAnimations().filter(function (a) {
      return a.playState === 'running' && a.effect && a.effect.getComputedTiming().iterations !== Infinity;
    }).length === 0;
  });
}


function contrast(a, b) {
  function lum(text) {
    const c = text.match(/\d+(\.\d+)?/g).slice(0, 3).map(function (v) {
      const x = Number(v) / 255;
      return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  }
  const x = lum(a);
  const y = lum(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}


function colours(page, selector) {
  return page.evaluate(function (sel) {
    const node = document.querySelector(sel);
    if (!node) return null;
    let behind = node;
    let bg = 'rgba(0, 0, 0, 0)';
    while (behind && /rgba\(.*, 0\)|transparent/.test(bg)) {
      bg = getComputedStyle(behind).backgroundColor;
      behind = behind.parentElement;
    }
    return { fg: getComputedStyle(node).color, bg: bg };
  }, selector);
}

async function shot(page, name) {
  await settled(page);
  await page.screenshot({ path: path.join(SHOTS, name + '.png') });
}

const HOSTILE_TAGS = 'script, iframe, svg, object, embed, form, input, style, link, meta, base, video, audio';

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  const server = await startMock();
  base = 'http://127.0.0.1:' + server.port;
  const env = Object.assign({}, process.env);
  if (BROWSER_LIBS) env.LD_LIBRARY_PATH = BROWSER_LIBS;
  const browser = await chromium.launch({ channel: 'chromium', env: env });
  console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);

  try {



    let context = await phone(browser);
    let page = await start(context);

    await step('list: every conversation, latest first, with its CLI, directory, time, busy and unread marks', async function () {

      assert.strictEqual(await page.title(), '(' + await page.locator('#conv-list .conv-row.is-unread').count() + ') 我的魔杖');
      assert.strictEqual(await page.locator('#app-name').innerText(), '我的魔杖');
      const rows = await listRows(page);
      assert.strictEqual(rows.length, 12);
      assert.deepStrictEqual(rows.slice(0, 5), [
        { title: '排查夜间任务超时', mark: 'Cx', dir: 'night-jobs', time: '14:28', busy: true, unread: false },
        { title: '重构上传模块', mark: 'Cl', dir: 'harbor-api', time: '14:05', busy: false, unread: false },
        { title: '周报数据核对', mark: 'Ag', dir: 'weekly-report', time: '11:30', busy: false, unread: true },
        { title: '试试新命令', mark: 'Cl', dir: 'sandbox', time: '12月21日', busy: false, unread: false },
        { title: '把配置迁到 TOML', mark: 'Cl', dir: 'harbor-api', time: '12月21日', busy: false, unread: false },
      ]);
      assert.deepStrictEqual(rows.slice(5).map(function (r) { return r.time; }),
        ['12月19日', '12月18日', '12月16日', '12月9日', '11月30日', '11月12日', '2025年12月30日']);

      assert.deepStrictEqual(rows[10], { title: '通知', mark: '通', dir: 'Bot 的通知', time: '11月12日', busy: false, unread: false });
      assert.strictEqual(rows.filter(function (r) { return r.busy; }).length, 1);
      assert.strictEqual(rows.filter(function (r) { return r.unread; }).length, 1);

      assert.strictEqual(await row(page, '排查夜间任务超时').locator('.flag-busy').innerText(), '运行中');
      assert.strictEqual(await row(page, '周报数据核对').locator('.flag-unread').getAttribute('aria-label'), '有新消息');
      const weights = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#conv-list .conv-name'), function (n) { return getComputedStyle(n).fontWeight; });
      });
      assert.strictEqual(weights[2], '600');
      assert.strictEqual(weights[1], '500');
      assert.strictEqual(await row(page, '重构上传模块').locator('.mark').getAttribute('title'), 'Claude Code');

      const sizes = await page.evaluate(function () {
        const box = function (sel) { const r = document.querySelector(sel).getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; };
        return { row: box('.conv-row'), menu: box('#menu-button'), add: box('#new-button'), search: box('#search-button') };
      });

      assert.ok(sizes.row[1] >= 48, 'row ' + sizes.row);
      assert.ok(sizes.menu[0] >= 40 && sizes.menu[1] >= 40 && sizes.add[0] >= 40 && sizes.add[1] >= 40, JSON.stringify(sizes));
      assert.ok(sizes.search[0] >= 40 && sizes.search[1] >= 40, 'the magnifier ' + sizes.search);
      const under = await page.evaluate(function () { return document.querySelector('.conv-row').getBoundingClientRect().top - document.querySelector('#list-pane .bar').getBoundingClientRect().bottom; });
      assert.ok(under <= 10, 'the list starts right under the bar: ' + under);
      assert.ok(await page.locator('#conv-pane').isHidden(), 'a phone shows the list alone');
      await fitsWidth(page, '#list-pane *');
      await settled(page);
      await shot(page, 'list-phone-light');
      await noProblems(page);
    });

    await step('list: the magnifier opens the filter in the bar; it filters by title and directory as one types; its button, Escape or a step back empty it', async function () {
      await filter(page, 'harbor');
      assert.deepStrictEqual((await listRows(page)).map(function (r) { return r.title; }), ['重构上传模块', '把配置迁到 TOML', '数据库迁移脚本 0042']);
      await filter(page, '夜间');
      assert.deepStrictEqual((await listRows(page)).map(function (r) { return r.title; }), ['排查夜间任务超时']);
      await filter(page, 'NIGHT 备份');
      assert.deepStrictEqual((await listRows(page)).map(function (r) { return r.title; }), ['定时备份为什么慢'], 'every word, any case');
      await filter(page, '没有这样的会话');
      assert.strictEqual((await listRows(page)).length, 0);
      assert.strictEqual(await page.locator('#list-note').innerText(), '没有匹配的会话。');
      await filter(page, '');
      assert.strictEqual((await listRows(page)).length, 12);
      assert.ok(await page.locator('#list-note').isHidden());
      const closed = async function () {
        await page.locator('#app-name').waitFor();
        assert.ok(await page.locator('#search').isHidden() && await page.locator('#search-button').isVisible());
        assert.strictEqual((await listRows(page)).length, 12);

        await page.waitForFunction(function () { return history.state === null; }, null, { timeout: 5000 });
      };
      for (const close of [function () { return page.locator('#search-off').tap(); }, function () { return page.keyboard.press('Escape'); },
        function () { return page.goBack(); }]) {
        if (await page.locator('#search').isHidden()) await page.locator('#search-button').tap();
        assert.strictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'search', 'ready to type');
        assert.ok(await page.locator('#app-name').isHidden(), 'the field has the title\'s place');
        await filter(page, 'harbor');
        assert.strictEqual((await listRows(page)).length, 3);
        await close();
        await closed();
      }

      await filter(page, 'harbor');
      await openConv(page, '重构上传模块');
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      assert.strictEqual((await listRows(page)).length, 3);
      await page.goBack();
      await closed();
      await noProblems(page);
    });

    await step('list: kept current by events (busy, a new message, renamed, archived, a new conversation)', async function () {
      const kept = await row(page, '图片压缩质量对比').evaluateHandle(function (n) { return n; });
      await mock('/__mock/conversation', { id: 9, busy: true });
      await row(page, '图片压缩质量对比').locator('.flag-busy').waitFor();
      await mock('/__mock/say', { conversation: 9, content: '对比做完了。' });
      await page.waitForFunction(function () {
        return document.querySelector('#conv-list .conv-row .conv-name').textContent === '图片压缩质量对比';
      });
      let rows = await listRows(page);
      assert.deepStrictEqual(rows[0], { title: '图片压缩质量对比', mark: 'Cl', dir: 'media-lab', time: '14:30', busy: true, unread: true });

      assert.ok(await page.evaluate(function (n) { return n === document.querySelector('#conv-list .conv-row'); }, kept), 'the same row node');
      await mock('/__mock/conversation', { id: 9, busy: false, title: '图片压缩：结论' });
      await row(page, '图片压缩：结论').waitFor();
      assert.ok(await row(page, '图片压缩：结论').locator('.flag-busy').isHidden());
      await mock('/__mock/conversation', { id: 12, archived: true });
      await page.waitForFunction(function () { return document.querySelectorAll('#conv-list .conv-row').length === 11; });
      rows = await listRows(page);
      assert.ok(!rows.some(function (r) { return r.title === '去年的年终整理'; }), 'the archived one is gone');
      await noProblems(page);
    });

    await step('menu: the person and the device, the link to /auth/, the version; a step back closes it', async function () {
      assert.ok(await page.locator('#menu').isHidden());
      await page.click('#menu-button');
      await page.locator('#menu').waitFor();
      assert.strictEqual(await page.locator('#menu-user').innerText(), '阿澄');
      assert.strictEqual(await page.locator('#menu-person').innerText(), '用户 ID：10');
      assert.strictEqual(await page.locator('#menu-device').innerText(), '设备：手机 Chrome');
      assert.strictEqual(await page.locator('#menu-auth').innerText(), '设备与登录');
      assert.strictEqual(await page.locator('#menu-auth').getAttribute('href'), '/auth/');
      assert.strictEqual(await page.locator('#menu-version').innerText(), '页面 0.1.0-mock');
      await shot(page, 'menu-phone-light');
      await page.goBack();
      await page.locator('#menu').waitFor({ state: 'hidden' });
      assert.strictEqual(new URL(page.url()).pathname, '/', 'still on the page');
      await page.click('#menu-button');
      await page.locator('#menu').waitFor();
      await page.click('#menu-close');
      await page.locator('#menu').waitFor({ state: 'hidden' });


      await page.waitForFunction(function () { return history.state === null; }, null, { timeout: 5000 });
      await noProblems(page);
    });
    await context.close();




    context = await phone(browser);
    page = await start(context);

    await step('conversation: the header, the newest page, the long answer with table, code, maths, spoilers and a diff', async function () {
      await openConv(page, '重构上传模块');
      await settled(page);
      assert.ok(await page.locator('#list-pane').isHidden(), 'the conversation is a screen of its own');
      assert.strictEqual(await page.locator('#conv-title').innerText(), '重构上传模块');
      assert.strictEqual(await page.locator('#conv-mark').innerText(), 'Cl');
      assert.strictEqual(await page.locator('#conv-cli').innerText(), 'Claude Code');
      assert.strictEqual(await page.locator('#conv-dir').innerText(), 'harbor-api');
      assert.strictEqual(await page.locator('#conv-dir').getAttribute('title'), '/srv/projects/harbor-api');
      assert.ok(await page.locator('#conv-busy').isHidden());
      assert.ok(await page.locator('#stop-button').isHidden(), 'no Stop while nothing runs');
      assert.strictEqual(await page.locator('#messages .msg').count(), 50, 'one page');
      assert.ok(await atBottom(page), 'opened at the bottom');
      assert.ok(await page.locator('#older').isVisible() && await page.locator('#thread-start').isHidden());

      const answer = page.locator('#messages .msg-bot').last();
      const facts = await answer.evaluate(function (node) {
        const body = node.querySelector('.body');
        const wrap = body.querySelector('.table-wrap');
        const pre = body.querySelector('.code-block pre');
        const link = body.querySelector('a[href^="https://example.test/notes"]');
        return {
          full: Math.round(node.getBoundingClientRect().width) >= document.getElementById('messages').clientWidth - 1,
          h2: body.querySelector('h2').textContent,


          table: [wrap.querySelectorAll('tr').length, getComputedStyle(wrap).overflowX, wrap.clientWidth <= body.clientWidth],
          align: body.querySelector('td.align-right') !== null,
          lang: body.querySelector('.code-lang').textContent,
          copy: body.querySelector('.copy-button').textContent,
          pre: [pre.scrollWidth > pre.clientWidth, getComputedStyle(pre.querySelector('code')).whiteSpace, Math.round(parseFloat(getComputedStyle(pre).fontSize))],
          highlighted: pre.querySelector('code').children.length,
          math: body.querySelectorAll('math').length,
          display: body.querySelectorAll('.math-display math').length,
          source: body.querySelectorAll('.math-source').length,
          spoilers: Array.prototype.map.call(body.querySelectorAll('details.spoiler'), function (d) {
            return [d.querySelector('summary').textContent, d.open];
          }),
          link: [link.getAttribute('target'), link.getAttribute('rel')],
          quote: body.querySelector('blockquote') !== null,
          list: body.querySelectorAll('ol > li').length,
          font: parseFloat(getComputedStyle(body).fontSize),
        };
      });
      assert.deepStrictEqual(facts, {
        full: true,
        h2: '上传模块的重构方案',
        table: [4, 'auto', true],
        align: true,
        lang: 'python',
        copy: '复制',
        pre: [true, 'pre', 13],
        highlighted: 0,
        math: 7,
        display: 1,
        source: 0,
        spoilers: [['测试输出（38 项通过）', false], ['改动内容（14 行）', false]],
        link: ['_blank', 'noopener noreferrer'],
        quote: true,
        list: 3,
        font: 14,
      });
      await fitsWidth(page, '#conv *');
      await shot(page, 'conversation-end-phone-light');
      await noProblems(page);
    });

    await step('conversation: the person\'s messages are compact and theirs, with the Bot\'s mark at the corner; the card is a quiet record', async function () {
      const mine = page.locator('#messages .msg-me').last();
      const facts = await mine.evaluate(function (node) {
        const r = node.getBoundingClientRect();
        const list = document.getElementById('messages').getBoundingClientRect();
        const mark = node.querySelector('.state-mark');
        return {
          right: Math.round(list.right - r.right),
          narrow: r.width < list.width * 0.9,
          tinted: getComputedStyle(node.querySelector('.bubble')).backgroundColor !== getComputedStyle(document.getElementById('conv-pane')).backgroundColor,
          text: node.querySelector('.body').textContent.trim(),
          time: node.querySelector('.time').textContent,
          mark: [mark.textContent, mark.dataset.reaction, mark.getAttribute('title')],
        };
      });
      assert.deepStrictEqual(facts, { right: 0, narrow: true, tinted: true, text: '给我一个重构方案的样例，带上测试和改动。', time: '13:59', mark: ['✅', 'check', '已完成'] });
      const card = page.locator('#messages .msg-card').last();
      assert.strictEqual(await card.evaluate(function (n) { return n.classList.contains('is-live'); }), false);
      assert.ok(await card.locator('.card-state').isHidden());
      assert.match(await card.locator('.body').innerText(), /^Claude Code · 本轮进度/);
      assert.strictEqual(await card.locator('details.spoiler').count(), 3);
      assert.deepStrictEqual(await runningAnimations(page), [], 'nothing moves in a conversation at rest');
    });

    await step('conversation: a spoiler opens on a tap; the diff inside scrolls in its own box; copy copies the code', async function () {
      const answer = page.locator('#messages .msg-bot').last();
      const diff = answer.locator('details.spoiler', { hasText: '改动内容' });
      await diff.scrollIntoViewIfNeeded();
      assert.ok(await diff.locator('pre').isHidden());
      const tap = await diff.locator('summary').evaluate(function (n) { return Math.round(n.getBoundingClientRect().height); });
      assert.ok(tap >= 44, 'the heading is a tap target: ' + tap);
      await diff.locator('summary').tap();
      await diff.locator('pre').waitFor();
      assert.strictEqual(await diff.locator('.code-lang').innerText(), 'diff');
      assert.match(await diff.locator('pre').innerText(), /^--- a\/harbor\/upload\.py\n\+\+\+ b\/harbor\/upload\.py\n@@ -41,9 \+41,10 @@/);
      await fitsWidth(page, '#conv *');
      await shot(page, 'spoiler-diff-phone-light');
      const block = answer.locator('.code-block').first();
      await block.scrollIntoViewIfNeeded();
      await block.locator('.copy-button').tap();
      await page.waitForFunction(function () { return document.querySelector('#messages .msg-bot:last-of-type .copy-button').textContent === '已复制'; });
      const copied = await page.evaluate(function () { return navigator.clipboard.readText(); });
      assert.match(copied, /^def handle_upload\(request: Request, store: Store\) -> UploadResult:\n/);
      assert.match(copied, /owner=request\.identity\.user_id\)\n$/);
      await page.waitForFunction(function () { return document.querySelector('#messages .msg-bot:last-of-type .copy-button').textContent === '复制'; }, null, { timeout: 5000 });
      await answer.locator('h2').scrollIntoViewIfNeeded();
      await page.evaluate(function () {
        const t = document.getElementById('thread');
        const h = document.querySelector('#messages .msg-bot:last-of-type h2');
        t.scrollTop += h.getBoundingClientRect().top - t.getBoundingClientRect().top - 12;
      });
      await shot(page, 'answer-phone-light');
      await noProblems(page);
    });

    await step('conversation: older pages load as one scrolls up, and the view stays where it was', async function () {

      await page.evaluate(function () { const t = document.getElementById('thread'); t.scrollTop = 900; });
      await page.waitForTimeout(100);
      for (const expected of [100, 133]) {
        const before = await anchor(page);

        await page.evaluate(function () { document.getElementById('thread').scrollTop = 200; });
        const near = await anchor(page);
        await page.waitForFunction(function (n) { return document.querySelectorAll('#messages .msg').length === n; }, expected);
        const after = await anchor(page);
        assert.strictEqual(after.id, near.id, 'the same message is at the top of the view (' + before.id + ' before the scroll)');
        assert.ok(Math.abs(after.top - near.top) <= 1, 'it did not move: ' + near.top + ' -> ' + after.top);
      }
      assert.ok(await page.locator('#older').isHidden() && await page.locator('#thread-start').isVisible(), 'the start is reached');
      assert.strictEqual(await page.locator('#thread-start').innerText(), '会话开始');
      const ids = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#messages .msg'), function (n) { return Number(n.dataset.id); });
      });
      assert.deepStrictEqual(ids, ids.slice().sort(function (a, b) { return a - b; }), 'in order');
      assert.strictEqual(new Set(ids).size, 133, 'nothing twice');

      await page.evaluate(function () { document.getElementById('thread').scrollTop = 0; });
      assert.strictEqual(await page.locator('#messages .msg .time').first().innerText(), '10:35');
      await noProblems(page);
    });

    await step('conversation: scrolled up, a new message and an edit leave the view alone; "new below" takes one down', async function () {
      await page.evaluate(function () { const t = document.getElementById('thread'); t.scrollTop = t.scrollHeight / 2; });
      await page.waitForTimeout(100);
      const before = await anchor(page);
      assert.ok(await page.locator('#jump').isHidden());
      const said = await mock('/__mock/say', { conversation: 1, content: '补充一点：别忘了更新文档。' });
      await page.locator('#jump').waitFor();
      assert.strictEqual(await page.locator('#jump').innerText(), '↓ 新消息');
      let after = await anchor(page);
      assert.deepStrictEqual(after, before, 'a new message below moved nothing');
      await mock('/__mock/edit', { id: said.id, content: '补充一点：别忘了更新文档。\n\n还有变更记录，要写清楚为什么改。\n\n- 一\n- 二\n- 三' });
      await page.waitForFunction(function (id) {
        const n = document.querySelector('#messages .msg[data-id="' + id + '"]');
        return n && n.querySelectorAll('li').length === 3;
      }, said.id);
      after = await anchor(page);
      assert.deepStrictEqual(after, before, 'an edit below moved nothing');
      await page.locator('#jump').tap();
      await waitAtBottom(page);
      assert.ok(await page.locator('#jump').isHidden());

      await mock('/__mock/say', { conversation: 1, content: '最后一句。' });
      await page.locator('#messages .msg-bot', { hasText: '最后一句。' }).waitFor();
      await waitAtBottom(page);
      assert.ok(await page.locator('#jump').isHidden());
      await noProblems(page);
    });

    await step('conversation: the back gesture returns to the list, which is where it was; the header\'s arrow does the same', async function () {

      await page.setViewportSize({ width: 360, height: 560 });
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      assert.ok(await page.locator('#conv-pane').isHidden());
      assert.strictEqual(new URL(page.url()).pathname, '/');
      assert.strictEqual(await page.locator('#conv-list .conv-row.is-open').count(), 0);
      const listTop = function () { return page.evaluate(function () { return document.getElementById('conv-scroll').scrollTop; }); };



      await page.evaluate(function () { document.getElementById('conv-scroll').scrollTop = 40; });
      await row(page, '周报数据核对').dispatchEvent('click');
      await convShown(page, '周报数据核对');
      assert.ok(await page.locator('#list-pane').isHidden());
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      assert.strictEqual(await listTop(), 40, 'the list kept its place over the back gesture');
      await page.evaluate(function () { document.getElementById('conv-scroll').scrollTop = 25; });
      await row(page, '周报数据核对').dispatchEvent('click');
      await convShown(page, '周报数据核对');
      const size = await page.locator('#back-button').evaluate(function (n) { const r = n.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; });
      assert.ok(size[0] >= 40 && size[1] >= 40);
      await page.locator('#back-button').tap();
      await page.locator('#list-pane').waitFor();
      assert.strictEqual(await listTop(), 25, 'and over the header\'s arrow');

      await page.waitForFunction(function () { return history.state === null; }, null, { timeout: 5000 });
      await page.setViewportSize({ width: 360, height: 780 });
      await noProblems(page);
    });

    await step('conversation: a reload reopens it; a step back then shows the list', async function () {
      await openConv(page, '试试新命令');
      await page.reload();
      await page.locator('#conv').waitFor();
      await page.waitForFunction(function () { return document.getElementById('conv-title').textContent === '试试新命令' && document.querySelectorAll('#messages .msg').length === 2; });
      assert.ok(await page.locator('#list-pane').isHidden());
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      assert.strictEqual(new URL(page.url()).pathname, '/');
      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      assert.ok(await page.locator('#conv-pane').isHidden(), 'closed stays closed');
      await noProblems(page);
    });

    await step('unread: opening a conversation clears its mark; a message into the open one is seen, into another is marked', async function () {
      assert.ok(await row(page, '周报数据核对').locator('.flag-unread').isHidden(), 'it was opened two steps ago');

      assert.deepStrictEqual((await mockState()).read, [1, 1, 3]);
      await openConv(page, '试试新命令');
      await mock('/__mock/say', { conversation: 4, content: '在看着的会话里来了一条。' });
      await page.locator('#messages .msg-bot', { hasText: '在看着的会话里来了一条。' }).waitFor();
      await mock('/__mock/say', { conversation: 6, content: '别的会话里来了一条。' });
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await row(page, '把配置迁到 TOML').locator('.flag-unread').waitFor();
      assert.ok(await row(page, '试试新命令').locator('.flag-unread').isHidden());
      assert.deepStrictEqual((await mockState()).read, [1, 1, 3, 4], 'the open one was told as seen, the other was not');
      const rows = await listRows(page);
      assert.deepStrictEqual(rows.slice(0, 2).map(function (r) { return r.title; }), ['把配置迁到 TOML', '试试新命令'], 'both moved up');
      await noProblems(page);
    });
    await context.close();




    context = await phone(browser);
    page = await start(context);

    await step('send: shown at once, becomes the stored message in place; the card updates in place; the answer; the done mark', async function () {
      await mock('/__mock/set', { step: 0.8 });
      await openConv(page, '试试新命令');

      await page.route('**/c/send', async function (route) {
        await new Promise(function (resolve) { setTimeout(resolve, 500); });
        await route.continue();
      });
      await page.fill('#text', '给我一个样例');
      assert.strictEqual(await page.locator('#send-button').getAttribute('aria-label'), '发送');
      await page.locator('#send-button').tap();
      const pending = page.locator('#messages .msg-pending');
      await pending.waitFor({ timeout: 400 });
      assert.strictEqual(await pending.locator('.body').innerText(), '给我一个样例');
      assert.strictEqual(await pending.locator('.pending-status').innerText(), '正在发送…');
      assert.strictEqual(await page.inputValue('#text'), '', 'the input is empty again');
      assert.ok(await atBottom(page));
      await page.evaluate(function () { document.querySelector('#messages .msg-pending').__mine = true; });
      const stored = page.locator('#messages .msg-me[data-id]', { hasText: '给我一个样例' });
      await stored.waitFor();
      await page.unroute('**/c/send');
      assert.strictEqual(await page.locator('#messages .msg-pending').count(), 0);
      assert.ok(await stored.evaluate(function (n) { return n.__mine === true; }), 'the same bubble, not a new one');
      assert.match(await stored.locator('.time').innerText(), /^14:3\d$/);
      assert.strictEqual(await page.locator('#messages .msg', { hasText: '给我一个样例' }).count(), 1, 'once');


      await stored.locator('.state-mark[data-reaction="eyes"]').waitFor();
      assert.strictEqual(await stored.locator('.state-mark').getAttribute('title'), '处理中');
      await page.locator('#conv-busy').waitFor();
      await page.locator('#stop-button').waitFor();
      const card = page.locator('#messages .msg-card.is-live');
      await card.waitFor();
      assert.strictEqual(await card.locator('.card-state').innerText(), '进行中');
      await page.evaluate(function () {
        const node = document.querySelector('#messages .msg-card.is-live');
        node.__card = true;
        node.querySelector('.body').firstElementChild.__first = true;
      });

      const fold = card.locator('details.spoiler').first();
      await fold.locator('summary').tap();
      assert.ok(await fold.evaluate(function (d) { return d.open; }));


      await page.evaluate(function () {
        const t = document.getElementById('thread');
        t.scrollTop = t.scrollHeight;
        window.__jumps = [];
        new MutationObserver(function () {
          window.__jumps.push(Math.round(t.scrollHeight - t.scrollTop - t.clientHeight));
        }).observe(document.querySelector('#messages .msg-card.is-live'), { childList: true, subtree: true, characterData: true });
      });
      await card.locator('.body', { hasText: '先看清现有的入口' }).waitFor();
      await card.locator('.body', { hasText: '任务清单' }).waitFor();
      const midway = await card.evaluate(function (node) {
        const folds = node.querySelectorAll('details.spoiler');
        return {
          same: node.__card === true,
          first: node.querySelector('.body').firstElementChild.__first === true,
          heading: folds[0].querySelector('summary').textContent,
          open: Array.prototype.map.call(folds, function (d) { return d.open; }),
          count: document.querySelectorAll('#messages .msg-card').length,
          anims: document.getAnimations().filter(function (a) { return a.playState === 'running'; }).map(function (a) { return a.animationName; }).sort(),
        };
      });
      assert.strictEqual(midway.same && midway.first, true, 'the card and its unchanged blocks are the same nodes');
      assert.strictEqual(midway.heading, '🔧 工具 ×3（Read 2、Grep 1）', 'the heading\'s numbers grew');
      assert.strictEqual(midway.open[0], true, 'and the fold stayed open');
      assert.strictEqual(midway.count, 1, 'one card');
      assert.ok(midway.anims.indexOf('spin') >= 0, 'it looks alive: ' + midway.anims);
      await shot(page, 'card-live-phone-light');

      const answer = page.locator('#messages .msg-bot h2', { hasText: '上传模块的重构方案' });
      await answer.waitFor({ timeout: 15000 });
      await stored.locator('.state-mark[data-reaction="check"]').waitFor();
      await page.locator('#conv-busy').waitFor({ state: 'hidden' });
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      const done = await page.evaluate(function () {
        const node = document.querySelector('#messages .msg-card');
        const folds = node.querySelectorAll('details.spoiler');
        return {
          same: node.__card === true,
          first: node.querySelector('.body').firstElementChild.__first === true,
          live: document.querySelectorAll('#messages .msg-card.is-live').length,
          state: node.querySelector('.card-state').hidden,
          open: Array.prototype.map.call(folds, function (d) { return d.open; }),
          footer: node.querySelector('.body').lastElementChild.textContent,
          jumps: window.__jumps.filter(function (gap) { return gap > 1; }),
          changes: window.__jumps.length,
          order: Array.prototype.map.call(document.querySelectorAll('#messages .msg'), function (n) { return n.className.replace('msg ', ''); }).slice(-3),
        };
      });
      assert.deepStrictEqual(done, {
        same: true,
        first: true,
        live: 0,
        state: true,
        open: [true, false, false],
        footer: '已记录 8 条事件。进度记录已结束，结果见后续消息。 · 回合 a41c',
        jumps: [],
        changes: done.changes,
        order: ['msg-me', 'msg-bot msg-card', 'msg-bot'],
      });
      assert.ok(done.changes >= 3, 'the card changed several times: ' + done.changes);
      assert.ok(await atBottom(page), 'the view followed the bottom');
      assert.deepStrictEqual((await mockState()).sent, ['给我一个样例']);
      await page.waitForFunction(function () { return document.getAnimations().filter(function (a) { return a.playState === 'running'; }).length === 0; });
      await shot(page, 'card-done-phone-light');
      await mock('/__mock/set', { step: STEP });
      await noProblems(page);
    });

    await step('send: the list shows which conversation is working, and that it has something new when one is back', async function () {
      await page.fill('#text', '再来一次');
      await page.locator('#send-button').tap();
      await page.locator('#messages .msg-card.is-live').waitFor();

      assert.strictEqual(await page.locator('#messages .msg-card').count(), 2);
      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 1);
      assert.ok(await page.locator('#messages .msg-card').first().evaluate(function (n) { return !n.classList.contains('is-live'); }));
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      const first = (await listRows(page))[0];
      assert.deepStrictEqual([first.title, first.busy], ['试试新命令', true]);
      await page.waitForFunction(function () {
        const b = document.querySelector('#conv-list .conv-row');
        return b.querySelector('.flag-busy').hidden && !b.querySelector('.flag-unread').hidden;
      }, null, { timeout: 15000 });
      await noProblems(page);
    });

    await step('send: a message sent while the Bot works goes out and is marked as read in; Stop ends the turn', async function () {
      await openConv(page, '排查夜间任务超时');
      await page.locator('#stop-button').waitFor();
      assert.ok(await page.locator('#conv-busy').isVisible());
      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 1, 'opened while it runs: the card is live');
      const said = await mock('/__mock/say', { conversation: 2, content: '一句里的 *强调*。' });
      const slant = function (sel, text) {
        return page.locator(sel, { hasText: text }).first().evaluate(function (n) { return getComputedStyle(n).fontStyle; });
      };
      assert.strictEqual(await slant('#messages .msg-card .body em', '最近：'), 'normal', 'the card\'s own label stands upright');
      assert.strictEqual(await slant('#messages .msg[data-id="' + said.id + '"] .body em', '强调'), 'italic', 'an answer\'s emphasis does not');

      await settled(page);
      const boxes = await page.evaluate(function () {
        const box = function (id) { const r = document.getElementById(id).getBoundingClientRect(); return { l: r.left, r: r.right, w: r.width, h: r.height, t: r.top }; };
        return { stop: box('stop-button'), text: box('text'), send: box('send-button') };
      });
      assert.ok(boxes.stop.r <= boxes.text.l && boxes.text.r <= boxes.send.l, JSON.stringify(boxes));
      assert.ok(boxes.send.l - boxes.stop.r >= 150, 'apart by ' + (boxes.send.l - boxes.stop.r));
      assert.ok(boxes.stop.h >= 40 && boxes.stop.w >= 40 && boxes.send.h >= 40 && boxes.send.w >= 40);
      await shot(page, 'busy-phone-light');
      await page.fill('#text', '顺便看看 03:00 那次。');
      await page.locator('#send-button').tap();
      const extra = page.locator('#messages .msg-me[data-id]', { hasText: '顺便看看 03:00 那次。' });
      await extra.locator('.state-mark[data-reaction="book"]').waitFor();
      assert.strictEqual(await extra.locator('.state-mark').getAttribute('title'), '已读入正在运行的任务');
      assert.ok(await page.locator('#stop-button').isVisible(), 'still at work');
      await page.locator('#stop-button').tap();
      const line = page.locator('#messages .msg-action');
      await line.waitFor();
      assert.strictEqual(await line.locator('.action-text').innerText(), '你点了：停止');
      assert.doesNotMatch(await line.innerText(), /zcb|\/bot/, 'the command behind the button is not shown');
      const centred = await line.evaluate(function (n) {
        const r = n.getBoundingClientRect();
        const list = document.getElementById('messages').getBoundingClientRect();
        return Math.abs((r.left + r.right) / 2 - (list.left + list.right) / 2);
      });
      assert.ok(centred <= 1, 'centred: ' + centred);
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      await page.locator('#conv-busy').waitFor({ state: 'hidden' });
      await page.locator('#messages .msg-me .state-mark[data-reaction="stop_button"]').waitFor();
      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 0);
      await page.locator('#messages .msg-bot', { hasText: '任务已中断，会话上下文保留。' }).waitFor();
      assert.deepStrictEqual((await mockState()).stops, [2]);
      await shot(page, 'stopped-phone-light');
      await noProblems(page);
    });

    await step('marks: a failed turn, a stopped one, and a name the page does not know', async function () {
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await openConv(page, '给导出加上进度条');
      const marks = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#messages .msg-me'), function (n) {
          return Array.prototype.map.call(n.querySelectorAll('.state-mark'), function (m) { return m.textContent + '|' + m.getAttribute('title'); });
        });
      });
      assert.deepStrictEqual(marks, [['⏹️|已停止'], ['❌|失败了', 'thumbs_up|thumbs_up']]);
      assert.strictEqual(await page.locator('#messages .msg-action .action-text').innerText(), '你点了：停止');
      assert.strictEqual(await page.locator('#messages .msg-action .time').innerText(), '12月18日 14:23');
      await noProblems(page);
    });

    await step('send: a send that fails offers a retry, and the retry stores it once', async function () {
      await page.route('**/c/send', function (route) { route.abort('connectionfailed'); });
      expectedStatus = /net::ERR_|Failed to load resource/;
      await page.fill('#text', '这条先发不出去');
      await page.locator('#send-button').tap();
      const failed = page.locator('#messages .msg-failed');
      await failed.waitFor();
      assert.strictEqual(await failed.locator('.pending-status').innerText(), '没发出去');
      const retry = failed.locator('.retry-button');
      assert.strictEqual(await retry.innerText(), '重试');
      assert.ok(await retry.evaluate(function (n) { return n.getBoundingClientRect().height >= 34; }));
      await shot(page, 'send-failed-phone-light');

      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await openConv(page, '周报数据核对');
      assert.strictEqual(await page.locator('#messages .msg-failed').count(), 0);
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await openConv(page, '给导出加上进度条');
      await page.locator('#messages .msg-failed').waitFor();
      await page.unroute('**/c/send');
      await page.locator('#messages .msg-failed .retry-button').tap();
      await page.locator('#messages .msg-me[data-id]', { hasText: '这条先发不出去' }).waitFor();
      assert.strictEqual(await page.locator('#messages .msg-failed, #messages .msg-pending').count(), 0);
      assert.strictEqual(await page.locator('#messages .msg', { hasText: '这条先发不出去' }).count(), 1);
      assert.strictEqual((await mockState()).sent.filter(function (text) { return text === '这条先发不出去'; }).length, 1);
      await page.locator('#messages .msg-me .state-mark[data-reaction="check"]').last().waitFor({ timeout: 15000 });
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      page.problems = page.problems.filter(function (p) { return !/net::ERR_|Failed to load resource/.test(p); });
      await noProblems(page);
    });

    await step('input: grows to a few lines and then scrolls; Enter breaks the line on a touch device; the button sends', async function () {
      const height = function () { return page.locator('#text').evaluate(function (n) { return Math.round(n.getBoundingClientRect().height); }); };
      const one = await height();
      assert.strictEqual(one, 40, 'one line');
      await page.locator('#text').tap();
      await page.keyboard.type('第一行');
      await page.keyboard.press('Enter');
      await page.keyboard.type('第二行');
      assert.strictEqual(await page.inputValue('#text'), '第一行\n第二行', 'Enter made a new line');
      assert.strictEqual((await mockState()).sent.filter(function (text) { return /第一行/.test(text); }).length, 0, 'and sent nothing');
      const two = await height();
      assert.strictEqual(two, one + 24, 'one line more');
      await page.fill('#text', Array.from({ length: 14 }, function (_v, i) { return '第 ' + (i + 1) + ' 行'; }).join('\n'));
      const many = await page.locator('#text').evaluate(function (n) { return [Math.round(n.getBoundingClientRect().height), n.scrollHeight > n.clientHeight]; });
      assert.deepStrictEqual(many, [160, true], 'six lines, then it scrolls inside');
      await fitsWidth(page, '#conv *');
      await page.fill('#text', '第一行\n第二行');
      assert.strictEqual(await height(), two, 'and shrinks again');
      await page.locator('#send-button').tap();
      const sent = page.locator('#messages .msg-me[data-id]', { hasText: '第一行' });
      await sent.waitFor();
      assert.strictEqual(await sent.locator('.body').innerText(), '第一行\n第二行');
      assert.strictEqual(await height(), one);

      assert.strictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'text');
      await page.locator('#messages .msg-me .state-mark[data-reaction="check"]').last().waitFor({ timeout: 15000 });
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      await noProblems(page);
    });

    await step('input: the draft of each conversation is kept when switching, and over a reload', async function () {
      await page.fill('#text', '导出的草稿');
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await openConv(page, '周报数据核对');
      assert.strictEqual(await page.inputValue('#text'), '');
      await page.fill('#text', '周报的草稿\n第二行');
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await openConv(page, '给导出加上进度条');
      assert.strictEqual(await page.inputValue('#text'), '导出的草稿');
      await page.reload();
      await page.locator('#conv').waitFor();
      await page.waitForFunction(function () { return document.getElementById('text').value === '导出的草稿'; });
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await openConv(page, '周报数据核对');
      assert.strictEqual(await page.inputValue('#text'), '周报的草稿\n第二行');
      assert.ok(await page.locator('#text').evaluate(function (n) { return n.getBoundingClientRect().height > 60; }), 'the input fits the draft');

      await page.locator('#send-button').tap();
      await page.locator('#messages .msg-me[data-id]', { hasText: '周报的草稿' }).waitFor();
      assert.strictEqual(await page.evaluate(function () { return sessionStorage.getItem('zcb.console.draft.3'); }), null);
      assert.strictEqual(await page.evaluate(function () { return sessionStorage.getItem('zcb.console.draft.5'); }), '导出的草稿');
      await noProblems(page);
    });
    await context.close();




    context = await phone(browser);
    page = await start(context);

    await step('palette: "/" opens the CLI\'s own commands over the input; typing filters; a tap chooses', async function () {
      await openConv(page, '重构上传模块');
      assert.ok(await page.locator('#palette').isHidden());
      await page.evaluate(function () { return document.fonts.ready.then(function () {}); });
      const before = await anchor(page);
      await page.locator('#text').tap();
      await page.keyboard.type('/');
      await page.locator('#palette .palette-item').first().waitFor();
      assert.strictEqual(await page.locator('#palette .palette-item').count(), 12);
      const first = await page.locator('#palette .palette-item').first().evaluate(function (n) {
        return [n.querySelector('.palette-name').textContent, n.querySelector('.palette-hint').textContent,
          n.querySelector('.palette-desc').textContent, n.getAttribute('aria-selected'), Math.round(n.getBoundingClientRect().height) >= 44];
      });
      assert.deepStrictEqual(first, ['/config', '[键=值]', '打开设置，可以直接给一项赋值', 'true', true]);

      const place = await page.evaluate(function () {
        const p = document.getElementById('palette').getBoundingClientRect();
        const c = document.getElementById('composer').getBoundingClientRect();
        return [p.bottom <= c.top, p.top >= 0, p.left >= 0 && p.right <= window.innerWidth];
      });
      assert.deepStrictEqual(place, [true, true, true]);
      assert.deepStrictEqual(await anchor(page), before, 'the messages did not move');
      await shot(page, 'palette-phone-light');
      await page.keyboard.type('co');
      const names = function () {
        return page.evaluate(function () {
          return Array.prototype.map.call(document.querySelectorAll('#palette .palette-name'), function (n) { return n.textContent; });
        });
      };
      assert.deepStrictEqual(await names(), ['/config', '/cost', '/code-review', '/reconfig-notes'], 'prefix matches first, then the rest');
      await page.keyboard.type('n');
      assert.deepStrictEqual(await names(), ['/config', '/reconfig-notes']);
      await page.keyboard.type('x');
      assert.strictEqual(await page.locator('#palette .palette-item').count(), 0);
      assert.strictEqual(await page.locator('#palette .palette-note').innerText(), '没有匹配的命令。');
      await page.fill('#text', '/re');
      assert.deepStrictEqual(await names(), ['/release-notes', '/reconfig-notes', '/code-review', '/security-review']);
      await page.locator('#palette .palette-item', { hasText: '/security-review' }).tap();
      assert.strictEqual(await page.inputValue('#text'), '/security-review ');
      assert.ok(await page.locator('#palette').isHidden(), 'choosing closes it');
      assert.strictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'text', 'the input keeps the focus');
      assert.deepStrictEqual((await mockState()).sent, [], 'nothing was sent');

      await page.keyboard.type('只看 harbor/');
      assert.ok(await page.locator('#palette').isHidden());
      await page.fill('#text', '');
      await noProblems(page);
    });

    await step('palette: the list is fetched when the conversation opens, and again when the palette opens after a while', async function () {
      assert.strictEqual((await mockState()).commands, 1, 'on opening');
      await page.fill('#text', '/');
      await page.locator('#palette .palette-item').first().waitFor();
      await page.fill('#text', '');
      await page.fill('#text', '/c');
      assert.strictEqual((await mockState()).commands, 1, 'opened again at once: the list it has');
      await page.fill('#text', '');
      await page.clock.setFixedTime(new Date(NOW.getTime() + 61000));
      await page.fill('#text', '/');
      await page.locator('#palette .palette-item').first().waitFor();
      for (let i = 0; i < 40 && (await mockState()).commands < 2; i++) await page.waitForTimeout(50);
      assert.strictEqual((await mockState()).commands, 2, 'a minute later: asked again');
      await page.fill('#text', '');
      await page.clock.setFixedTime(NOW);
    });

    await step('palette: a CLI that reported no commands says so in one line; a Bot that is away likewise', async function () {
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await openConv(page, '试试新命令');
      await page.fill('#text', '/');

      await page.waitForFunction(function () {
        const n = document.querySelector('#palette .palette-note');
        return n && n.textContent === '这个 CLI 还没有报告命令。';
      });
      assert.strictEqual(await page.locator('#palette .palette-item').count(), 0);
      await shot(page, 'palette-none-phone-light');
      await page.fill('#text', '');
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await mock('/__mock/set', { bot_away: true });
      expectedStatus = /status of 502/;
      await openConv(page, '周报数据核对');
      await page.fill('#text', '/');
      await page.waitForFunction(function () {
        const n = document.querySelector('#palette .palette-note');
        return n && n.textContent === 'Bot 没有连接，读不到命令。';
      });
      assert.strictEqual(await page.locator('#palette .palette-item').count(), 0);

      await page.fill('#text', '');
      await mock('/__mock/set', { bot_away: false });
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await noProblems(page);
    });

    await step('phone: a new conversation opens and stays open; a step back then shows the list', async function () {
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await page.locator('#new-button').tap();
      await page.locator('#new-layer').waitFor();
      await page.fill('#new-cwd', '/srv/projects/tide-table');
      await page.fill('#new-name', '手机上新建的');
      await page.locator('#new-submit').tap();
      await convShown(page, '手机上新建的');


      await page.waitForTimeout(500);
      assert.strictEqual(await page.locator('#app').getAttribute('data-view'), 'conv');
      assert.ok(await page.locator('#conv').isVisible(), 'the new conversation is still open');
      assert.ok(await page.evaluate(function () { return history.state !== null; }), 'and has its history entry');
      await page.goBack();
      await page.waitForFunction(function () { return document.getElementById('app').dataset.view === 'list'; });
      assert.strictEqual((await listRows(page))[0].title, '手机上新建的');
      await noProblems(page);
    });

    await step('palette: a new conversation has no commands until its first turn; right after it the palette lists them', async function () {

      await openConv(page, '手机上新建的');
      await page.fill('#text', '/');
      await page.waitForFunction(function () {
        const n = document.querySelector('#palette .palette-note');
        return n && n.textContent === '这个 CLI 还没有报告命令。';
      });
      await page.fill('#text', '第一句');
      await page.locator('#send-button').tap();
      const sent = page.locator('#messages .msg-me[data-id]', { hasText: '第一句' });
      await sent.locator('.state-mark[data-reaction="check"]').waitFor({ timeout: 15000 });

      await page.fill('#text', '/');
      await page.locator('#palette .palette-item').first().waitFor({ timeout: 5000 });
      assert.strictEqual(await page.locator('#palette .palette-item').count(), 12);
      await page.fill('#text', '');
      await noProblems(page);
    });
    await context.close();




    context = await desktop(browser);
    page = await start(context);

    await step('desktop: the list stays as a left column, the conversation fills the rest', async function () {
      const empty = await page.evaluate(function () {
        const list = document.getElementById('list-pane').getBoundingClientRect();
        const conv = document.getElementById('conv-pane').getBoundingClientRect();
        return { list: [Math.round(list.left), Math.round(list.width)], conv: [Math.round(conv.left), Math.round(conv.right)],
          note: document.querySelector('#conv-none .note').textContent, noneShown: !document.getElementById('conv-none').hidden };
      });
      assert.deepStrictEqual(empty, { list: [0, 300], conv: [300, 1280], note: '选一个会话，或新建一个。', noneShown: true });
      const entries = await page.evaluate(function () { return history.length; });
      await openConv(page, '重构上传模块');
      assert.ok(await page.locator('#list-pane').isVisible() && await page.locator('#conv-pane').isVisible());
      assert.ok(await page.locator('#back-button').isHidden(), 'no back arrow beside the list');
      assert.ok(await page.locator('#conv-none').isHidden());
      assert.ok(await row(page, '重构上传模块').evaluate(function (n) { return n.classList.contains('is-open'); }), 'the open one is marked in the list');
      assert.strictEqual(await page.evaluate(function () { return document.activeElement.id; }), 'text', 'ready to type');
      const column = await page.evaluate(function () {
        const m = document.getElementById('messages').getBoundingClientRect();
        return Math.round(m.width);
      });
      assert.ok(column <= 720, 'lines stay readable: ' + column);
      await openConv(page, '周报数据核对');
      assert.strictEqual(await page.evaluate(function () { return history.length; }), entries, 'switching adds no history entries');
      await openConv(page, '重构上传模块');
      await shot(page, 'desktop-light');
      await noProblems(page);
    });

    await step('desktop: Enter sends, Shift+Enter breaks the line, an input method\'s Enter is never a send', async function () {
      await openConv(page, '试试新命令');
      await page.locator('#text').click();
      await page.keyboard.type('一行');
      await page.keyboard.press('Shift+Enter');
      await page.keyboard.type('二行');
      assert.strictEqual(await page.inputValue('#text'), '一行\n二行');

      const prevented = await page.evaluate(function () {
        const text = document.getElementById('text');
        const composing = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, isComposing: true });
        const legacy = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, keyCode: 229 });
        return [text.dispatchEvent(composing), text.dispatchEvent(legacy)];
      });
      assert.deepStrictEqual(prevented, [true, true], 'left to the input method');
      await page.waitForTimeout(150);
      assert.strictEqual(await page.inputValue('#text'), '一行\n二行');
      assert.deepStrictEqual((await mockState()).sent, []);
      await page.keyboard.press('Enter');
      await page.locator('#messages .msg-me[data-id]', { hasText: '一行' }).waitFor();
      assert.strictEqual(await page.inputValue('#text'), '');
      assert.deepStrictEqual((await mockState()).sent, ['一行\n二行']);

      await page.keyboard.press('Enter');
      await page.keyboard.type('   ');
      await page.keyboard.press('Enter');
      await page.waitForTimeout(150);
      assert.strictEqual((await mockState()).sent.length, 1);
      await page.fill('#text', '');
      await page.locator('#messages .msg-me .state-mark[data-reaction="check"]').last().waitFor({ timeout: 15000 });
      await noProblems(page);
    });

    await step('desktop: the palette by keyboard: arrows, Enter chooses, Escape closes', async function () {
      await openConv(page, '重构上传模块');
      const sentBefore = (await mockState()).sent.length;
      await page.locator('#text').click();
      await page.keyboard.type('/re');
      await page.locator('#palette .palette-item').first().waitFor();
      const selected = function () {
        return page.evaluate(function () {
          const on = document.querySelectorAll('#palette .palette-item[aria-selected="true"]');
          return [on.length, on[0] ? on[0].dataset.name : null, document.getElementById('text').getAttribute('aria-activedescendant')];
        });
      };
      assert.deepStrictEqual(await selected(), [1, 'release-notes', 'palette-item-0']);
      await page.keyboard.press('ArrowDown');
      assert.deepStrictEqual(await selected(), [1, 'reconfig-notes', 'palette-item-1']);
      await page.keyboard.press('ArrowUp');
      await page.keyboard.press('ArrowUp');
      assert.deepStrictEqual(await selected(), [1, 'security-review', 'palette-item-3'], 'around the end');
      assert.strictEqual(await page.inputValue('#text'), '/re', 'the arrows did not move the text');
      await shot(page, 'palette-desktop-light');
      await page.keyboard.press('Enter');
      assert.strictEqual(await page.inputValue('#text'), '/security-review ');
      assert.ok(await page.locator('#palette').isHidden());
      assert.strictEqual((await mockState()).sent.length, sentBefore, 'Enter chose, it did not send');

      await page.fill('#text', '');
      await page.keyboard.type('/');
      await page.locator('#palette .palette-item').first().waitFor();
      await page.keyboard.press('Escape');
      assert.ok(await page.locator('#palette').isHidden());
      await page.keyboard.type('co');
      assert.ok(await page.locator('#palette').isHidden(), 'it stays closed while the name goes on');
      assert.strictEqual(await page.inputValue('#text'), '/co');
      await page.fill('#text', '');
      await page.keyboard.type('/mc');
      await page.locator('#palette .palette-item').first().waitFor();
      assert.deepStrictEqual(await selected(), [1, 'mcp', 'palette-item-0']);

      await page.keyboard.press('Enter');
      await page.keyboard.type('list');
      await page.keyboard.press('Enter');
      await page.locator('#messages .msg-me[data-id]', { hasText: '/mcp list' }).waitFor();
      assert.strictEqual((await mockState()).sent[sentBefore], '/mcp list');
      await page.locator('#messages .msg-me .state-mark[data-reaction="check"]').last().waitFor({ timeout: 15000 });
      await noProblems(page);
    });

    await step('desktop: a new conversation: the form, the server\'s refusal in its own words, then the new one opens', async function () {
      await page.click('#new-button');
      await page.locator('#new-layer').waitFor();
      assert.strictEqual(await page.locator('#new-form .sheet-title').innerText(), '新建会话');
      assert.deepStrictEqual(await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#new-backends .segment'), function (n) {
          return [n.querySelector('input').value, n.querySelector('.mark').textContent, n.querySelector('.segment-name').textContent, n.querySelector('input').checked];
        });
      }), [['claude', 'Cl', 'Claude Code', true], ['codex', 'Cx', 'Codex', false], ['antigravity', 'Ag', 'Antigravity', false]]);
      await page.click('#new-submit');
      assert.strictEqual(await page.locator('#new-error').innerText(), '请填工作目录。');
      await page.locator('#new-backends .segment', { hasText: 'Codex' }).click();
      await page.fill('#new-cwd', '/etc');
      expectedStatus = /status of 403/;
      await page.click('#new-submit');
      await page.waitForFunction(function () { return document.getElementById('new-error').textContent === '这个目录不在你可以使用的范围内'; });
      assert.ok(await page.locator('#new-layer').isVisible(), 'the form stays with what was typed');
      await shot(page, 'new-form-desktop-light');
      await page.fill('#new-cwd', '/srv/projects/tide-table');
      await page.fill('#new-name', '潮汐表小工具');
      await page.click('#new-submit');
      await page.locator('#new-layer').waitFor({ state: 'hidden' });
      await page.waitForFunction(function () { return document.getElementById('conv-title').textContent === '潮汐表小工具'; });
      assert.strictEqual(await page.locator('#conv-cli').innerText(), 'Codex');
      assert.strictEqual(await page.locator('#conv-dir').innerText(), 'tide-table');
      await page.locator('#messages .msg-bot', { hasText: '已新建 codex 会话' }).waitFor();

      assert.strictEqual(await page.locator('#messages .msg-action .action-text').innerText(), '你点了：新建会话');

      assert.doesNotMatch(await page.locator('#messages').innerText(), /bot new/);
      const first = (await listRows(page))[0];
      assert.deepStrictEqual([first.title, first.mark, first.dir], ['潮汐表小工具', 'Cx', 'tide-table']);
      await page.waitForFunction(function () { return document.querySelector('#conv-list .conv-row .flag-unread').hidden; });

      await page.click('#new-button');
      await page.locator('#new-layer').waitFor();
      assert.strictEqual(await page.inputValue('#new-cwd'), '', 'a fresh form');
      await page.keyboard.press('Escape');
      await page.locator('#new-layer').waitFor({ state: 'hidden' });
      assert.strictEqual((await listRows(page)).length, 13);
      page.problems = page.problems.filter(function (p) { return !/status of 403/.test(p); });
      await noProblems(page);
    });

    await step('desktop: a conversation that is gone is closed with a line saying so; the list beside it stays where it was', async function () {


      await page.setViewportSize({ width: 1280, height: 560 });
      await openConv(page, '定时备份为什么慢');
      await page.evaluate(function () { document.getElementById('conv-scroll').scrollTop = 30; });

      await mock('/__mock/set', { refuse_stream: true });
      expectedStatus = /status of 503|net::ERR_/;
      await mock('/__mock/conversation', { id: 10, archived: true });
      await mock('/__mock/set', { refuse_stream: false });
      await page.locator('#conv-none').waitFor({ timeout: 30000 });
      assert.ok(await page.locator('#conv').isHidden());
      assert.strictEqual(await page.locator('#toast').innerText(), '这个会话不在了。');
      assert.strictEqual(await row(page, '定时备份为什么慢').count(), 0);

      const top = await page.evaluate(function () { return document.getElementById('conv-scroll').scrollTop; });
      assert.ok(top >= 30, 'the list did not jump back: ' + top);
      assert.strictEqual(await page.evaluate(function () { return sessionStorage.getItem('zcb.console.open'); }), null, 'a reload would not look for it');
      await page.locator('#conn-bar').waitFor({ state: 'hidden' });
      await page.setViewportSize({ width: 1280, height: 800 });
      page.problems = page.problems.filter(function (p) { return !/status of 503|net::ERR_/.test(p); });
      await noProblems(page);
    });
    await context.close();




    context = await phone(browser, { colorScheme: 'dark' });
    page = await start(context);

    await step('states: the stream lost: a thin bar; on reconnect the open conversation and the list are refreshed', async function () {
      await openConv(page, '试试新命令');
      assert.ok(await page.locator('#conn-bar').isHidden());
      const before = await page.locator('#messages .msg').count();
      await mock('/__mock/set', { refuse_stream: true });
      expectedStatus = /status of 503|net::ERR_/;
      await page.locator('#conn-bar').waitFor({ timeout: 15000 });
      assert.strictEqual(await page.locator('#conn-bar').innerText(), '连接断了，正在重连…');
      const bar = await page.locator('#conn-bar').evaluate(function (n) { return Math.round(n.getBoundingClientRect().height); });
      assert.ok(bar <= 30, 'thin: ' + bar);

      await mock('/__mock/say', { conversation: 4, content: '断线期间来的一条。' });
      await mock('/__mock/say', { conversation: 8, content: '另一个会话也有新消息。' });
      await page.waitForTimeout(300);
      assert.strictEqual(await page.locator('#messages .msg').count(), before);

      await shot(page, 'reconnecting-phone-dark');
      await mock('/__mock/set', { refuse_stream: false });
      await page.locator('#conn-bar').waitFor({ state: 'hidden', timeout: 30000 });
      await page.locator('#messages .msg-bot', { hasText: '断线期间来的一条。' }).waitFor();
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      const rows = await listRows(page);
      assert.deepStrictEqual(rows.slice(0, 2).map(function (r) { return [r.title, r.unread]; }), [['数据库迁移脚本 0042', true], ['试试新命令', false]]);
      page.problems = page.problems.filter(function (p) { return !/status of 503|net::ERR_/.test(p); });
      await noProblems(page);
    });

    await step('states: one dropped stream comes back without a word', async function () {
      const dropped = await mock('/__mock/drop');
      assert.ok(dropped.dropped >= 1);
      await page.waitForTimeout(400);
      assert.ok(await page.locator('#conn-bar').isHidden());
      for (let i = 0; i < 100 && (await mockState()).streams < 1; i++) await page.waitForTimeout(50);
      await mock('/__mock/conversation', { id: 10, busy: true });
      await row(page, '定时备份为什么慢').locator('.flag-busy').waitFor({ timeout: 10000 });
      assert.ok(await page.locator('#conn-bar').isHidden());
      await noProblems(page);
    });

    await step('states: a refusal shows the server\'s own text; a refused message goes back to the input (403 REVERIFY asks for a code: e2e2.cjs)', async function () {
      await openConv(page, '试试新命令');
      expectedStatus = /status of (403|500)/;
      await page.route('**/c/send', function (route) {
        route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ error: '只有机主可以这样做', code: 'FORBIDDEN' }) });
      });
      await page.fill('#text', '这条会被拒绝');
      await page.locator('#send-button').tap();
      await page.locator('#toast').waitFor();
      assert.strictEqual(await page.locator('#toast').innerText(), '只有机主可以这样做');
      await page.waitForFunction(function () { return document.getElementById('text').value === '这条会被拒绝'; });
      assert.strictEqual(await page.locator('#messages .msg-pending, #messages .msg-failed').count(), 0, 'no bubble is left to retry with');
      await shot(page, 'toast-phone-dark');
      await page.unroute('**/c/send');
      await page.fill('#text', '');

      await page.route('**/c/send', function (route) {
        route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '服务器内部出错了（测试）。', code: 'INTERNAL' }) });
      });
      await page.fill('#text', '这条遇到服务器错误');
      await page.locator('#send-button').tap();
      await page.locator('#messages .msg-failed').waitFor();
      assert.strictEqual(await page.locator('#messages .msg-failed .pending-status').innerText(), '服务器内部出错了（测试）。');
      await page.unroute('**/c/send');
      await page.locator('#messages .msg-failed .retry-button').tap();
      await page.locator('#messages .msg-me[data-id]', { hasText: '这条遇到服务器错误' }).waitFor();

      await page.locator('#stop-button').waitFor();
      await page.route('**/c/stop', function (route) {
        route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '停止没有送到（测试）。', code: 'INTERNAL' }) });
      });
      await page.locator('#stop-button').tap();
      await page.waitForFunction(function () { return document.getElementById('toast').textContent === '停止没有送到（测试）。'; });
      await page.waitForFunction(function () { const b = document.getElementById('stop-button'); return !b.disabled && b.getAttribute('aria-label') === '停止'; });
      await page.unroute('**/c/stop');
      await page.locator('#stop-button').tap();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      page.problems = page.problems.filter(function (p) { return !/status of (403|500)/.test(p); });
      await noProblems(page);
    });

    await step('states: 401 from anything goes to /auth/', async function () {
      await mock('/__mock/set', { login_gone: true });
      expectedStatus = /status of 401/;
      await page.fill('#text', '登录没了以后发的');
      await page.locator('#send-button').tap();
      await page.waitForURL(base + '/auth/');
      assert.strictEqual(await page.locator('#stub').innerText(), 'login stub');

      await page.goto(base + '/');
      await page.waitForURL(base + '/auth/');
      await mock('/__mock/set', { login_gone: false });
      await page.goto(base + '/');
      await page.locator('#shell').waitFor();
      await page.locator('#messages .msg').first().waitFor();


      assert.strictEqual(await page.inputValue('#text'), '登录没了以后发的');
      await page.fill('#text', '');

      await page.route('**/c/events', function (route) {
        route.fulfill({ status: 401, contentType: 'application/json', body: JSON.stringify({ error: '请重新登录。', code: 'LOGIN' }) });
      });
      await mock('/__mock/drop');
      await page.waitForURL(base + '/auth/', { timeout: 15000 });
      await page.unroute('**/c/events');
    });
    await context.close();

    context = await phone(browser);
    await mock('/__mock/reset');
    page = await watchedPage(context);

    await step('states: no conversation yet; the server unreachable at the start, then a retry', async function () {
      await page.route('**/c/conversations', function (route) {
        route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ conversations: [] }) });
      });
      await page.goto(base + '/');
      await page.locator('#list-note').waitFor();
      assert.strictEqual(await page.locator('#list-note').innerText(), '还没有会话。点右上角的“＋”新建一个。');
      assert.strictEqual(await page.locator('#conv-list .conv-row').count(), 0);
      await shot(page, 'empty-phone-light');
      await page.unroute('**/c/conversations');
      await noProblems(page);
      expectedStatus = /net::ERR_|Failed to load resource/;
      await page.route('**/c/me', function (route) { route.abort('connectionfailed'); });
      await page.goto(base + '/');
      await page.locator('#boot-retry').waitFor();
      assert.strictEqual(await page.locator('#boot-text').innerText(), '连不上服务器。');
      assert.ok(await page.locator('#shell').isHidden());
      await page.unroute('**/c/me');
      await page.locator('#boot-retry').tap();
      await page.locator('#conv-list .conv-row').first().waitFor();
      assert.ok(await page.locator('#boot').isHidden());
      page.problems = page.problems.filter(function (p) { return !/net::ERR_|Failed to load resource/.test(p); });
      await noProblems(page);
    });

    await step('states: a conversation that loads slowly says so; an empty one invites the first line', async function () {
      await page.route('**/c/messages*', async function (route) {
        await new Promise(function (resolve) { setTimeout(resolve, 600); });
        await route.continue();
      });
      await row(page, '重构上传模块').click();
      await page.locator('#thread-note').waitFor();
      assert.strictEqual(await page.locator('#thread-note').innerText(), '正在加载消息…');
      assert.strictEqual(await page.locator('#conv-title').innerText(), '重构上传模块', 'the header is there at once');
      await page.locator('#messages .msg').first().waitFor();
      assert.ok(await page.locator('#thread-note').isHidden());
      await page.unroute('**/c/messages*');
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      await page.route('**/c/messages*', function (route) {
        route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ messages: [], has_more: false }) });
      });
      await row(page, '周报数据核对').click();
      await page.waitForFunction(function () { return document.getElementById('thread-note').textContent === '还没有消息。在下面写第一句。'; });
      await page.unroute('**/c/messages*');
      await noProblems(page);
    });
    await context.close();




    context = await phone(browser);
    page = await start(context);

    await step('hostile Markdown in a message renders inert', async function () {
      await openConv(page, '试试新命令');
      await page.fill('#text', '来一段 xss 测试');
      await page.locator('#send-button').tap();
      const answer = page.locator('#messages .msg-bot', { hasText: '恶意内容测试' });
      await answer.waitFor({ timeout: 15000 });
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      await answer.locator('details.spoiler summary').tap();
      await page.waitForTimeout(200);
      const facts = await answer.evaluate(function (node, hostile) {
        const body = node.querySelector('.body');
        const all = Array.prototype.slice.call(body.querySelectorAll('*'));
        return {
          xss: Object.keys(window).filter(function (k) { return k.indexOf('__xss') === 0; }),
          hostile: body.querySelectorAll(hostile).length,
          images: body.querySelectorAll('img').length,
          handlers: all.filter(function (n) {
            return Array.prototype.some.call(n.attributes, function (a) { return /^on/i.test(a.name) || a.name === 'style' || a.name === 'srcdoc'; });
          }).length,
          links: Array.prototype.map.call(body.querySelectorAll('a'), function (a) { return [a.getAttribute('href'), a.getAttribute('target'), a.getAttribute('rel')]; }),
          text: body.textContent,
          summary: body.querySelector('details.spoiler summary').textContent,
          math: body.querySelectorAll('math').length,
          source: body.querySelectorAll('.math-source').length,
        };
      }, HOSTILE_TAGS);
      assert.deepStrictEqual(facts.xss, [], 'no probe ran');
      assert.strictEqual(facts.hostile, 0);
      assert.strictEqual(facts.images, 0, 'no picture from another site, none with a handler');
      assert.strictEqual(facts.handlers, 0);


      assert.ok(facts.links.length >= 2, JSON.stringify(facts.links));
      for (const link of facts.links) {
        assert.match(link[0], /^https:\/\/example\.test\//, link[0]);
        assert.deepStrictEqual(link.slice(1), ['_blank', 'noopener noreferrer']);
      }
      const hrefs = facts.links.map(function (link) { return link[0]; });
      assert.ok(hrefs.indexOf('https://example.test/tracker.png') >= 0 && hrefs.indexOf('https://example.test/page') >= 0, hrefs.join(' '));

      assert.match(facts.text, /<script>window\.__xss=2<\/script>/);
      assert.match(facts.text, /\[点我\]\(javascript:window\.__xss=3\)/);
      assert.match(facts.text, /\[相对链接\]\(\/c\/stop\) 和 \[协议相对\]\(\/\/example\.test\/x\) 和 \[登录页\]\(\/auth\/\)/);
      assert.strictEqual(facts.summary, '<img src=x onerror="window.__xss=7">标题');
      assert.deepStrictEqual([facts.math, facts.source], [0, 2], 'formulas that need trust stay as their source');
      await fitsWidth(page, '#conv *');
      await shot(page, 'hostile-phone-light');
      await noProblems(page);
    });

    await step('the sanitiser alone refuses raw HTML probes', async function () {
      const out = await page.evaluate(async function () {
        const mod = await import('/static/js/sanitize.js');
        const probes = [
          '<img src=x onerror="window.__xss=11">',
          '<script>window.__xss=12</script>',
          '<a href="javascript:window.__xss=13">j</a>',
          '<svg onload="window.__xss=14"><circle/></svg>',
          '<iframe src="https://example.test/"></iframe>',
          '<a href="data:text/html,x">d</a>',
          '<p style="color:red" onclick="window.__xss=15" class="evil spoiler">s</p>',
          '<img src="https://example.test/t.png" alt="t">',
          '<a href="https://example.test/" target="_self" rel="opener">e</a>',
          '<details class="spoiler" open ontoggle="window.__xss=16"><summary><img src=x onerror="window.__xss=17">t</summary>b</details>',
          '<math><mi xlink:href="javascript:1">m</mi></math>',
          '<form action="https://example.test"><input name=a><button formaction="javascript:1">b</button></form>',
          '<a href="/c/stop">relative</a><a href="/auth/">auth</a><a href="//example.test/x">scheme-relative</a>',
          '<div id="app" data-view="x" aria-hidden="true" hidden>clobber</div>',
          '<style>body{display:none}</style><link rel="stylesheet" href="https://example.test/x.css">',
          '<video src="/user_uploads/2/ab/x/a.webm" autoplay></video><audio src="x" onplay="window.__xss=18"></audio>',
          '<base href="https://example.test/"><meta http-equiv="refresh" content="0;url=https://example.test/">',
        ];
        return probes.map(function (html) {
          const box = document.createElement('div');
          box.appendChild(mod.sanitizeToFragment(html));
          return box.innerHTML;
        });
      });
      const joined = out.join('\n');
      assert.doesNotMatch(joined, /onerror|onload|onclick|ontoggle|onplay|<script|<svg|<iframe|<math|<form|<input|<button|<style|<link|<base|<meta|<video|<audio/, joined);
      assert.doesNotMatch(joined, /style=|javascript:|data:|example\.test\/t\.png|_self|"opener"|evil|formaction|autoplay|\sid=|data-view|aria-hidden|\shidden/, joined);
      assert.doesNotMatch(joined, /href="\/(c|auth)|href="\/\//, joined);
      assert.match(joined, /<a href="https:\/\/example\.test\/" target="_blank" rel="noopener noreferrer">e<\/a>/);
      assert.match(joined, /<p class="spoiler">s<\/p>/, 'a class of the renderer\'s own stays, any other goes');
      assert.strictEqual(await page.evaluate(function () { return Object.keys(window).filter(function (k) { return k.indexOf('__xss') === 0; }).length; }), 0);
      assert.strictEqual(await page.locator('#app').getAttribute('data-view'), 'conv', 'the page itself is untouched');


      const refusals = await page.evaluate(function () { const seen = window.__csp; window.__csp = []; return seen; });
      assert.ok(refusals.length > 0 && refusals.every(function (r) { return /^(script-src-attr|style-src-attr|style-src-elem|base-uri) /.test(r); }), refusals.join(' | '));
      await noProblems(page);
    });
    await context.close();




    for (const scheme of ['light', 'dark']) {
      context = await phone(browser, { colorScheme: scheme });
      page = await start(context);
      await step(scheme + ': the colours follow the system, and what is read has contrast', async function () {
        const dark = await page.evaluate(function () { return window.matchMedia('(prefers-color-scheme: dark)').matches; });
        assert.strictEqual(dark, scheme === 'dark');
        const pageBg = await page.evaluate(function () { return getComputedStyle(document.body).backgroundColor; });
        assert.strictEqual(contrast(pageBg, 'rgb(255, 255, 255)') < contrast(pageBg, 'rgb(0, 0, 0)'), scheme === 'light', 'the page is ' + scheme);
        const checks = [
          ['#conv-list .conv-name', 7], ['#conv-list .conv-where', 4.5], ['#conv-list .conv-time', 4.5],
          ['#conv-list .flag-busy', 4.5], ['#conv-list .mark-claude', 4.5], ['#conv-list .mark-codex', 4.5],
          ['#conv-list .mark-antigravity', 4.5], ['#conv-list .mark-notices', 4.5], ['#search', 7],
        ];
        await page.locator('#search-button').tap();
        for (const [selector, least] of checks) {
          const c = await colours(page, selector);
          assert.ok(c && contrast(c.fg, c.bg) >= least, scheme + ' ' + selector + ' ' + JSON.stringify(c) + ' ' + (c && contrast(c.fg, c.bg).toFixed(2)));
        }
        await page.locator('#search-off').tap();
        if (scheme === 'dark') await shot(page, 'list-phone-dark');
        await openConv(page, '重构上传模块');
        await settled(page);
        const inside = [
          ['#conv-title', 7], ['#conv-cli', 4.5], ['#messages .msg-bot > .body p', 7], ['#messages .msg-me .bubble .body', 7],
          ['#messages .msg-card .card .body p', 4.5], ['#messages .msg-bot pre code', 7], ['#messages .msg-bot th', 7],
          ['#messages .msg-bot a', 4.5], ['#messages .msg-bot summary', 4.5], ['#messages .msg .time', 4.5],
          ['#messages .copy-button', 4.5], ['#send-button', 4.5], ['#text', 7],
        ];
        for (const [selector, least] of inside) {
          const c = await colours(page, selector);
          assert.ok(c && contrast(c.fg, c.bg) >= least, scheme + ' ' + selector + ' ' + JSON.stringify(c) + ' ' + (c && contrast(c.fg, c.bg).toFixed(2)));
        }
        if (scheme === 'dark') {
          await page.evaluate(function () {
            const t = document.getElementById('thread');
            const h = document.querySelector('#messages .msg-bot:last-of-type h3:nth-of-type(2)');
            t.scrollTop += h.getBoundingClientRect().top - t.getBoundingClientRect().top - 12;
          });
          await shot(page, 'answer-phone-dark');
          await page.goBack();
          await page.locator('#list-pane').waitFor();
          await openConv(page, '排查夜间任务超时');
          await settled(page);
          const live = await colours(page, '#messages .msg-card.is-live .card .body p');
          assert.ok(contrast(live.fg, live.bg) >= 7, 'the live card reads as text: ' + JSON.stringify(live));
          await shot(page, 'card-live-phone-dark');
        }
        await noProblems(page);
      });
      await context.close();
    }

    context = await desktop(browser, { colorScheme: 'dark' });
    page = await start(context);
    await step('desktop, dark: a conversation at work beside the list', async function () {
      await openConv(page, '排查夜间任务超时');
      await page.locator('#messages .msg-card.is-live').waitFor();
      await shot(page, 'desktop-dark');
      await openConv(page, '重构上传模块');
      await page.evaluate(function () {
        const t = document.getElementById('thread');
        const h = document.querySelector('#messages .msg-bot:last-of-type h2');
        t.scrollTop += h.getBoundingClientRect().top - t.getBoundingClientRect().top - 16;
      });
      await shot(page, 'answer-desktop-dark');
      await noProblems(page);
    });
    await context.close();

    context = await phone(browser, { reducedMotion: 'reduce' });
    page = await start(context);
    await step('less motion asked for: nothing turns or slides, the marks are still there', async function () {
      await openConv(page, '排查夜间任务超时');
      await page.locator('#messages .msg-card.is-live').waitFor();
      assert.deepStrictEqual(await runningAnimations(page), []);
      assert.ok(await page.locator('#messages .msg-card.is-live .card-state').isVisible());
      assert.ok(await page.locator('#conv-busy').isVisible());
      await noProblems(page);
    });

    await step('installable: the manifest, the icons, and a service worker that keeps the shell and nothing of /c/', async function () {
      await page.goBack();
      await page.locator('#list-pane').waitFor();
      const manifest = await page.evaluate(async function () {
        const link = document.querySelector('link[rel="manifest"]');
        const res = await fetch(link.getAttribute('href'));
        return { type: res.headers.get('content-type'), body: await res.json() };
      });
      assert.match(manifest.type, /^application\/manifest\+json/);
      assert.strictEqual(manifest.body.name, '我的魔杖');
      for (const icon of manifest.body.icons) {
        const res = await page.request.get(base + icon.src);
        assert.strictEqual(res.status(), 200, icon.src);
        assert.strictEqual(res.headers()['content-type'], icon.type, icon.src);
      }
      const cached = await page.evaluate(async function () {
        const registration = await navigator.serviceWorker.ready;

        const keys = await caches.keys();
        const cache = await caches.open(keys[0]);
        const requests = await cache.keys();
        return { scope: new URL(registration.scope).pathname, caches: keys, paths: requests.map(function (r) { return new URL(r.url).pathname; }) };
      });
      assert.strictEqual(cached.scope, '/');
      const shellCache = 'console-shell-' + /const VERSION = '([^']+)';/.exec(fs.readFileSync(path.join(HERE, '..', 'zcb_console', 'static', 'sw.js'), 'utf8'))[1];
      assert.deepStrictEqual(cached.caches, [shellCache]);
      assert.ok(cached.paths.indexOf('/') >= 0 && cached.paths.indexOf('/static/js/main.js') >= 0 && cached.paths.indexOf('/static/app.css') >= 0, cached.paths.join(' '));
      assert.deepStrictEqual(cached.paths.filter(function (p) { return /^\/(c|auth|user_uploads|__mock)(\/|$)/.test(p); }), []);

      await page.reload();
      await page.locator('#conv-list .conv-row').first().waitFor();
      assert.ok(await page.evaluate(function () { return navigator.serviceWorker.controller !== null; }), 'the worker controls the page');
      await mock('/__mock/conversation', { id: 7, title: '经由网络拿到的新标题' });
      await row(page, '经由网络拿到的新标题').waitFor();
      await page.reload();
      await row(page, '经由网络拿到的新标题').waitFor();
      const after = await page.evaluate(async function (name) {
        const cache = await caches.open(name);
        return (await cache.keys()).map(function (r) { return new URL(r.url).pathname; }).filter(function (p) { return /^\/(c|auth)(\/|$)/.test(p); });
      }, shellCache);
      assert.deepStrictEqual(after, []);
      await noProblems(page);
    });
    await context.close();
  } finally {
    await browser.close();
    server.child.kill('SIGTERM');
  }

  const failed = results.filter(function (r) { return !r.ok; });
  console.log('\n' + (results.length - failed.length) + ' passed, ' + failed.length + ' failed; screenshots in ' + SHOTS);
  process.exitCode = failed.length ? 1 : 0;
}

if (require.main === module) {
  main().catch(function (err) {
    console.error(err);
    process.exitCode = 1;
  });
} else {

  module.exports = {
    NOW: NOW, STEP: STEP, SHOTS: SHOTS, chromium: chromium, BROWSER_LIBS: BROWSER_LIBS, results: results,
    setBase: function (value) { base = value; },
    expectStatus: function (pattern) { expectedStatus = pattern; },
    startMock: startMock, step: step, mock: mock, mockState: mockState, watchedPage: watchedPage, noProblems: noProblems,
    phone: phone, desktop: desktop, start: start, row: row, convShown: convShown, openConv: openConv, listRows: listRows, filter: filter, press: press,
    anchor: anchor, atBottom: atBottom, waitAtBottom: waitAtBottom, fitsWidth: fitsWidth, settled: settled, contrast: contrast,
    colours: colours, shot: shot,
  };
}
