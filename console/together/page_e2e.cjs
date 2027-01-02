











'use strict';

const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const readline = require('readline');

const PLAYWRIGHT_DIR = process.env.PLAYWRIGHT_DIR;
const BROWSER_LIBS = process.env.BROWSER_LIBS || '';
const PYTHON = process.env.PYTHON || 'python3';
if (!PLAYWRIGHT_DIR) {
  console.error('Set PLAYWRIGHT_DIR to an installed playwright package directory.');
  process.exit(2);
}
const HERE = __dirname;
const STATIC = path.join(HERE, '..', 'zcb_console', 'static');
const SHOTS = process.env.SHOTS || path.join(HERE, 'shots');
const { chromium } = require(PLAYWRIGHT_DIR);


const PATIENCE = 90000;

const results = [];
let base = '';
let stack = null;
let currentStep = '';
let expectedErrors = null;
let expectedDialog = null;
let fatal = false;



function startStack() {
  return new Promise(function (resolve, reject) {
    const child = spawn(PYTHON, [path.join(HERE, 'stack.py')], { stdio: ['pipe', 'pipe', 'inherit'] });
    const waiting = new Map();
    let ready = null;
    let next = 1;
    const exited = new Promise(function (done) { child.on('exit', done); });
    const handle = {
      get ready() { return ready; },

      rpc: function (op, args) {
        return new Promise(function (res, rej) {
          const id = next++;
          waiting.set(id, { resolve: res, reject: rej });
          child.stdin.write(JSON.stringify(Object.assign({}, args || {}, { id: id, op: op })) + '\n');
        });
      },

      end: async function () {
        child.stdin.end();
        const timer = setTimeout(function () { child.kill('SIGTERM'); }, 120000);
        await exited;
        clearTimeout(timer);
      },
    };
    readline.createInterface({ input: child.stdout }).on('line', function (line) {
      let data;
      try {
        data = JSON.parse(line);
      } catch (e) {
        return;
      }
      if (!ready) {
        if (!data.ready) return reject(new Error('the stack did not start: ' + line));
        ready = data;
        return resolve(handle);
      }
      const asker = waiting.get(data.id);
      if (!asker) return;
      waiting.delete(data.id);
      if (data.ok) asker.resolve(data);
      else asker.reject(new Error('stack.py: ' + data.error));
    });
    exited.then(function (code) { if (!ready) reject(new Error('stack.py exited ' + code + ' before it was ready')); });

    setTimeout(function () { if (!ready) reject(new Error('the stack did not start within 240 s')); }, 240000).unref();
  });
}



async function step(name, fn, page) {
  if (fatal) {
    results.push({ name: name, ok: false, error: new Error('not run') });
    console.log('SKIP ' + name);
    return;
  }
  const started = Date.now();
  currentStep = name;
  expectedErrors = null;
  expectedDialog = null;
  if (page) page.problems = [];
  try {
    await fn();
    results.push({ name: name, ok: true });
    console.log('PASS ' + name + ' (' + (Date.now() - started) + ' ms)');
  } catch (err) {
    results.push({ name: name, ok: false, error: err });
    console.log('FAIL ' + name + '\n     ' + String(err && err.stack || err).split('\n').slice(0, 14).join('\n     '));
    await evidence(results.length, page).catch(function (e) { console.log('     (no evidence: ' + e.message + ')'); });
  }
}


async function evidence(n, page) {
  const stem = path.join(SHOTS, 'fail-' + n);
  if (page && !page.isClosed()) {
    await page.screenshot({ path: stem + '.png' });
    const text = await page.evaluate(function () { return location.pathname + '\n' + document.body.innerText; });
    fs.writeFileSync(stem + '.txt', text + '\n\nproblems: ' + JSON.stringify(page.problems || [], null, 1) + '\n');
  }
  const logs = await stack.rpc('logs');
  fs.writeFileSync(stem + '.log', logs.logs + '\n');
  console.log('     evidence: ' + stem + '.{png,txt,log}');
}


async function watchedPage(context) {
  const page = await context.newPage();
  page.problems = [];
  await page.addInitScript(function () {
    window.__csp = [];
    document.addEventListener('securitypolicyviolation', function (e) {
      window.__csp.push(e.violatedDirective + ' ' + e.blockedURI);
    });

    window.__toasts = [];
    new MutationObserver(function (changes) {
      changes.forEach(function (change) {
        if (change.target.id === 'toast' && !change.target.hidden) window.__toasts.push(change.target.textContent);
      });
    }).observe(document, { subtree: true, attributes: true, attributeFilter: ['hidden'] });
  });
  page.on('pageerror', function (err) { page.problems.push('pageerror: ' + err.message); });
  page.on('console', function (msg) {
    if (msg.type() !== 'error') return;
    const text = msg.text();
    if (expectedErrors && expectedErrors.test(text)) return;
    page.problems.push('console [' + currentStep + ']: ' + text.slice(0, 200) + ' @ ' + (msg.location().url || '').replace(base, ''));
  });
  page.on('dialog', function (dialog) {
    if (expectedDialog && expectedDialog.test(dialog.message())) {
      expectedDialog = null;
      dialog.accept();
      return;
    }
    page.problems.push('dialog: ' + dialog.message());
    dialog.dismiss();
  });
  page.on('request', function (req) {
    if (req.url().indexOf(base) !== 0 && !/^(data|blob):/.test(req.url())) page.problems.push('off-site request: ' + req.url());
  });
  return page;
}



async function noProblems(page) {
  const seen = await page.evaluate(function () {
    const toasts = window.__toasts || [];
    window.__toasts = [];
    return { csp: window.__csp || [], toasts: toasts };
  });
  const problems = page.problems;
  page.problems = [];
  assert.deepStrictEqual(seen.csp, [], 'policy violations');
  assert.deepStrictEqual(seen.toasts, [], 'toasts');
  assert.deepStrictEqual(problems, [], 'page problems: ' + problems.join(' | '));
}

function phone(browser) {
  return browser.newContext({
    viewport: { width: 360, height: 780 },
    deviceScaleFactor: 2,
    isMobile: true,
    hasTouch: true,
    userAgent: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36',
    locale: 'zh-CN',
    timezoneId: 'Asia/Tokyo',
    colorScheme: 'light',
  });
}

function desktop(browser) {
  return browser.newContext({
    viewport: { width: 1280, height: 800 },
    locale: 'zh-CN',
    timezoneId: 'Asia/Tokyo',
    colorScheme: 'light',
  });
}


async function settled(page) {
  await page.waitForFunction(function () {
    return document.getAnimations().filter(function (a) {
      return a.playState === 'running' && a.effect && a.effect.getComputedTiming().iterations !== Infinity;
    }).length === 0;
  });
}

async function shot(page, name) {
  await settled(page);
  await page.screenshot({ path: path.join(SHOTS, name + '.png') });
}



function row(page, title) {
  return page.locator('#conv-list .conv-row', { hasText: title });
}

function mine(page, text) {
  return page.locator('#messages .msg-me', { hasText: text });
}

function botSays(page, text) {
  return page.locator('#messages .msg-bot:not(.msg-card)', { hasText: text });
}

function mark(page, text, reaction) {
  return mine(page, text).locator('.state-mark[data-reaction="' + reaction + '"]');
}

async function send(page, text) {
  await page.locator('#text').fill(text);
  await page.locator('#send-button').click();
}

async function convShown(page, title) {
  await page.waitForFunction(function (wanted) {
    return document.getElementById('conv-title').textContent === wanted && !document.getElementById('conv').hidden &&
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
        busy: !b.querySelector('.flag-busy').hidden,
        unread: !b.querySelector('.flag-unread').hidden,
      };
    });
  });
}

function atBottom(page) {
  return page.evaluate(function () {
    const t = document.getElementById('thread');
    return t.scrollHeight - t.scrollTop - t.clientHeight < 2;
  });
}


function threadShape(page) {
  return page.evaluate(function () {
    return Array.prototype.map.call(document.querySelectorAll('#messages .msg'), function (n) {
      const kind = n.classList.contains('msg-action') ? 'action' : n.classList.contains('msg-card') ? 'card'
        : n.classList.contains('msg-me') ? 'me' : 'bot';
      const text = n.querySelector(kind === 'action' ? '.action-text' : '.body').textContent;
      return kind + ':' + text.replace(/\s+/g, ' ').trim().slice(0, 24);
    });
  });
}



async function backToList(page) {
  await page.locator('#back-button').click();
  await listAlone(page);
}

async function listAlone(page) {
  await page.waitForFunction(function () {
    return document.getElementById('app').dataset.view === 'list' && history.state === null;
  });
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


async function codeIfAsked(page, done) {
  const asked = page.locator('#code-dialog[open]');
  const never = function () { return 'never'; };
  const first = await Promise.race([
    asked.waitFor().then(function () { return 'asked'; }, never),
    done.waitFor().then(function () { return 'done'; }, never),
  ]);
  assert.notStrictEqual(first, 'never', 'neither the code dialog nor the result showed');
  if (first !== 'asked') return false;
  await page.locator('#code').fill((await stack.rpc('code')).code);
  await page.locator('#code-confirm').click();
  await done.waitFor();
  return true;
}

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  stack = await startStack();
  base = stack.ready.origin;
  const projects = stack.ready.projects;
  const env = Object.assign({}, process.env);
  if (BROWSER_LIBS) env.LD_LIBRARY_PATH = BROWSER_LIBS;
  const browser = await chromium.launch({ channel: 'chromium', env: env });
  console.log('Chromium ' + browser.version() + ', the stack behind ' + base);

  const FIRST = '重构上传模块';
  const SECOND = '排查夜间任务超时';

  try {



    const phoneContext = await phone(browser);
    phoneContext.setDefaultTimeout(PATIENCE);
    const page = await watchedPage(phoneContext);

    await step('not enrolled: the page hands over to the login module, whose page has nothing to type into', async function () {
      expectedErrors = /status of 401/;
      await page.goto(base + '/');
      await page.waitForURL(base + '/auth/');
      await page.locator('h1', { hasText: '这台设备还没有登记' }).waitFor();
      assert.strictEqual(await page.title(), '我的魔杖');
      assert.strictEqual(await page.locator('input, textarea, form, button').count(), 0, 'no form to guess at');
      await shot(page, 'auth-closed-phone-light');

      await page.goto(base + '/auth/enroll');
      await page.locator('#no-token').waitFor();
      assert.ok(await page.locator('#form').isHidden());
      await noProblems(page);
    }, page);

    await step('enrolment: the one-time link, then the code; a wrong code is refused in the server\'s words; the cookie', async function () {
      expectedErrors = /status of 403/;
      const link = (await stack.rpc('link')).url;
      assert.ok(link.indexOf(base + '/auth/enroll#') === 0, 'the link is for the public origin: ' + link.split('#')[0]);
      await page.goto(link);
      await page.locator('#form').waitFor();

      assert.strictEqual(page.url(), base + '/auth/enroll');
      assert.strictEqual(await page.locator('#device').inputValue(), 'Android Chrome');
      await page.locator('#device').fill('测试手机');
      await shot(page, 'auth-enrol-phone-light');
      await page.locator('#code').fill((await stack.rpc('wrong_code')).code);
      await page.locator('#submit').click();
      await page.locator('#error').waitFor();
      assert.match(await page.locator('#error').innerText(), /^没能登记：链接或验证码不对/);
      assert.strictEqual(page.url(), base + '/auth/enroll');
      assert.deepStrictEqual((await phoneContext.cookies()).map(function (c) { return c.name; }), []);

      await page.locator('#code').fill((await stack.rpc('code')).code);
      await page.locator('#submit').click();
      await page.waitForURL(base + '/');
      await page.locator('#shell').waitFor();


      const cookies = await phoneContext.cookies();
      assert.strictEqual(cookies.length, 1, JSON.stringify(cookies.map(function (c) { return c.name; })));
      const cookie = cookies[0];
      assert.deepStrictEqual([cookie.name, cookie.httpOnly, cookie.sameSite, cookie.secure, cookie.path],
        ['zcba', true, 'Strict', false, '/']);
      const days = (cookie.expires - Date.now() / 1000) / 86400;
      assert.ok(days > 29 && days <= 30, 'thirty days: ' + days);
      assert.strictEqual(await page.evaluate(function () { return document.cookie; }), '');
      await noProblems(page);
    }, page);
    if ((await phoneContext.cookies()).length !== 1) fatal = true;

    await step('the list of somebody who has no conversation yet', async function () {
      assert.strictEqual(await page.title(), '我的魔杖');
      assert.strictEqual(await page.locator('#app-name').innerText(), '我的魔杖');
      assert.strictEqual(await page.locator('#conv-list .conv-row').count(), 0);
      assert.strictEqual(await page.locator('#list-note').innerText(), '还没有会话。点右上角的“＋”新建一个。');
      await shot(page, 'list-empty-phone-light');
      await noProblems(page);
    }, page);

    await step('a new conversation: a directory outside the person\'s is refused in the server\'s words; then the Bot makes the session', async function () {
      expectedErrors = /status of 403/;
      await page.locator('#new-button').click();
      await page.locator('#new-form').waitFor();
      await page.locator('#new-cwd').fill('/etc');
      await page.locator('#new-submit').click();
      await page.locator('#new-error').waitFor();
      assert.strictEqual(await page.locator('#new-error').innerText(), '这个目录不在你可以使用的范围内');
      await page.locator('#new-cwd').fill(projects[0]);
      await page.locator('#new-name').fill(FIRST);
      await shot(page, 'new-form-phone-light');
      await page.locator('#new-submit').click();
      await convShown(page, FIRST);
      assert.ok(await page.locator('#new-layer').isHidden());
      assert.strictEqual(await page.locator('#conv-cli').innerText(), 'Claude Code');
      assert.strictEqual(await page.locator('#conv-dir').innerText(), 'harbor-api');

      assert.strictEqual(await page.locator('#messages .msg').first().locator('.action-text').innerText(), '你点了：新建会话');

      await botSays(page, '已新建 claude 会话').waitFor();
      assert.deepStrictEqual((await threadShape(page)).map(function (s) { return s.split(':')[0]; }), ['action', 'bot']);
      assert.strictEqual(await mine(page, '/bot').count(), 0, 'the /bot line itself is not shown');
      await shot(page, 'conversation-new-phone-light');
      await noProblems(page);
    }, page);

    const TASK = 'sleep 10 tool 看一下上传模块';
    let firstSession = null;
    await step('a message: shown at once; the Bot\'s marks; one progress card that updates in place while the turn runs; the answer', async function () {
      await send(page, TASK);

      await mine(page, TASK).waitFor({ timeout: 2000 });
      assert.strictEqual(await page.locator('#text').inputValue(), '');

      await mark(page, TASK, 'eyes').waitFor();
      await page.locator('#messages .msg-card.is-live').waitFor();
      await page.locator('#stop-button').waitFor();
      assert.ok(await page.locator('#conv-busy').isVisible());
      const cardId = await page.evaluate(function () {
        const card = document.querySelector('#messages .msg-card.is-live');
        card.__kept = true;
        return card.dataset.id;
      });
      assert.strictEqual(await page.locator('#messages .msg-card.is-live .card-state').innerText(), '进行中');
      assert.match(await page.locator('#messages .msg-card.is-live .body').innerText(), /^Claude Code · 本轮进度/);



      const posted = await page.locator('#messages .msg-card.is-live .body').innerText();
      await page.waitForFunction(function (was) {
        const card = document.querySelector('#messages .msg-card.is-live');
        return !!card && card.__kept === true && card.querySelector('.body').innerText !== was &&
          card.textContent.indexOf('模型 ') >= 0 && card.textContent.indexOf('任务仍在运行。') >= 0;
      }, posted);
      assert.strictEqual(await botSays(page, '完成：' + TASK).count(), 0, 'the card changed while the turn still ran');
      assert.strictEqual(await mark(page, TASK, 'check').count(), 0);
      assert.ok(await atBottom(page));
      await shot(page, 'card-live-phone-light');

      await botSays(page, '完成：' + TASK).waitFor();
      await mark(page, TASK, 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      await page.locator('#conv-busy').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 0);
      const card = page.locator('#messages .msg-card[data-id="' + cardId + '"]');
      assert.strictEqual(await card.evaluate(function (n) { return n.__kept === true; }), true, 'the card is the node it was');
      assert.strictEqual(await page.locator('#messages .msg-card').count(), 1);
      assert.match(await card.innerText(), /进度记录已结束/);

      const fold = card.locator('details.spoiler');
      assert.strictEqual(await fold.locator('summary').innerText(), '🔧 工具 ×2（Read 1、Bash 1）');
      assert.strictEqual(await fold.evaluate(function (n) { return n.open; }), false);
      await fold.locator('summary').click();
      assert.match(await fold.locator('.spoiler-body').innerText(), /Read · 正在读取 README\.md/);
      await fold.locator('summary').click();
      assert.deepStrictEqual((await threadShape(page)).map(function (s) { return s.split(':')[0]; }),
        ['action', 'bot', 'me', 'card', 'bot']);
      assert.strictEqual(await mine(page, TASK).count(), 1);
      await page.locator('#thread').evaluate(function (t) { t.scrollTop = t.scrollHeight; });
      await shot(page, 'answer-phone-light');
      const conversations = (await api(page, 'GET', '/c/conversations')).data.conversations;
      firstSession = { id: conversations[0].id };
      firstSession.session = (await api(page, 'GET', '/c/info?conversation=' + firstSession.id)).data.session_id;
      assert.ok(firstSession.session, 'the Bot knows the CLI session');
      await noProblems(page);
    }, page);

    await step('a second message goes into the same CLI session', async function () {
      await send(page, '再来一条');
      await botSays(page, '完成：再来一条').waitFor();
      await mark(page, '再来一条', 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#messages .msg-card').count(), 2);
      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 0);
      const info = (await api(page, 'GET', '/c/info?conversation=' + firstSession.id)).data;
      assert.strictEqual(info.session_id, firstSession.session);
      await noProblems(page);
    }, page);

    await step('a picture a turn made: the Bot\'s link is a picture of this origin, served through the entrance to its owner only', async function () {

      await send(page, 'write image please');
      const picture = page.locator('#messages .msg-bot img[src^="/user_uploads/"]').first();
      await picture.waitFor({ state: 'attached' });
      const src = await picture.getAttribute('src');
      assert.match(src, /^\/user_uploads\/2\/[0-9a-f]{2}\/[^/]+\/plot\.png$/);
      const fetched = await page.request.get(base + src);
      assert.strictEqual(fetched.status(), 200);
      assert.strictEqual(fetched.headers()['content-type'], 'image/png');
      assert.match(fetched.headers()['content-security-policy'], /^sandbox;/);
      await mark(page, 'write image please', 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });

      const stranger = await browser.newContext();
      assert.strictEqual((await stranger.request.get(base + src)).status(), 401);
      await stranger.close();
      await noProblems(page);
    }, page);

    await step('the palette: the commands the CLI reported with its first turn; typing filters; a tap chooses; the CLI answers its own command', async function () {
      await page.locator('#text').click();
      await page.locator('#text').pressSequentially('/');
      await page.locator('#palette').waitFor();

      await page.locator('#palette .palette-item').first().waitFor({ timeout: 15000 }).catch(async function () {
        throw new Error('no command in the palette; it says: ' + await page.locator('#palette').innerText());
      });



      assert.deepStrictEqual(await page.locator('#palette .palette-name').allInnerTexts(), ['/code-review', '/tidy', '/config']);
      assert.strictEqual(await page.locator('#palette .palette-item', { hasText: '/config' }).locator('.palette-desc').innerText(),
        'Open the settings');
      await page.locator('#text').pressSequentially('conf');
      assert.deepStrictEqual(await page.locator('#palette .palette-name').allInnerTexts(), ['/config']);
      await shot(page, 'palette-phone-light');
      await page.locator('#palette .palette-item', { hasText: '/config' }).click();
      assert.strictEqual(await page.locator('#text').inputValue(), '/config ');
      assert.ok(await page.locator('#palette').isHidden());
      await page.locator('#text').pressSequentially('theme=dark');
      await page.locator('#send-button').click();

      await mine(page, '/config theme=dark').waitFor();
      await botSays(page, 'Set theme=dark').waitFor();
      await mark(page, '/config theme=dark', 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      await noProblems(page);
    }, page);

    const SLOW = 'sleep 60 慢慢来';
    await step('stop: offered while a turn runs; pressed, the Bot\'s stop is one small line and the turn ends as stopped', async function () {
      await send(page, SLOW);
      await mark(page, SLOW, 'eyes').waitFor();
      await page.locator('#stop-button').waitFor();
      await page.locator('#messages .msg-card.is-live').waitFor();

      const boxes = await page.evaluate(function () {
        const box = function (id) { const r = document.getElementById(id).getBoundingClientRect(); return [r.left, r.right, r.height]; };
        return { stop: box('stop-button'), send: box('send-button') };
      });
      assert.ok(boxes.stop[1] + 100 < boxes.send[0], JSON.stringify(boxes));
      await page.locator('#stop-button').click();
      await page.locator('#messages .msg-action', { hasText: '你点了：停止' }).waitFor();
      await botSays(page, '已发送中断信号').waitFor();
      await mark(page, SLOW, 'stop_button').waitFor();
      await botSays(page, '任务已中断').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      await page.locator('#conv-busy').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 0);
      assert.strictEqual(await page.locator('#messages .msg-action', { hasText: '停止' }).count(), 1);
      await page.locator('#thread').evaluate(function (t) { t.scrollTop = t.scrollHeight; });
      await shot(page, 'stopped-phone-light');
      await noProblems(page);
    }, page);

    await step('the list: which conversation is working, and which has something new; opening it clears the mark', async function () {

      await backToList(page);
      await row(page, FIRST).waitFor();
      assert.deepStrictEqual(await listRows(page), [{ title: FIRST, mark: 'Cl', dir: 'harbor-api', busy: false, unread: false }]);

      await page.locator('#new-button').click();
      await page.locator('#new-backends .segment', { hasText: 'Codex' }).click();
      await page.locator('#new-cwd').fill(projects[1]);
      await page.locator('#new-name').fill(SECOND);
      await page.locator('#new-submit').click();
      await convShown(page, SECOND);
      assert.strictEqual(await page.locator('#conv-cli').innerText(), 'Codex');
      await botSays(page, '已新建 codex 会话').waitFor();
      await send(page, 'sleep 5 查一下夜间日志');
      await mine(page, 'sleep 5 查一下夜间日志').locator('.state-mark').first().waitFor();

      await page.goBack();
      await row(page, SECOND).locator('.flag-busy').waitFor();
      assert.strictEqual(await page.locator('#app').getAttribute('data-view'), 'list');
      assert.strictEqual(await row(page, SECOND).locator('.flag-busy').innerText(), '运行中');
      assert.deepStrictEqual((await listRows(page)).map(function (r) { return [r.title, r.mark, r.dir]; }),
        [[SECOND, 'Cx', 'night-jobs'], [FIRST, 'Cl', 'harbor-api']]);
      await shot(page, 'list-busy-phone-light');

      await row(page, SECOND).locator('.flag-unread').waitFor();
      await row(page, SECOND).locator('.flag-busy').waitFor({ state: 'hidden' });
      assert.strictEqual(await row(page, SECOND).locator('.conv-name').evaluate(function (n) { return getComputedStyle(n).fontWeight; }), '600');
      assert.deepStrictEqual((await listRows(page)).map(function (r) { return [r.busy, r.unread]; }), [[false, true], [false, false]]);
      await shot(page, 'list-phone-light');
      const before = (await api(page, 'GET', '/c/conversations')).data.conversations;
      assert.deepStrictEqual(before.map(function (c) { return [c.title, c.unread]; }), [[SECOND, true], [FIRST, false]]);

      await openConv(page, SECOND);
      await botSays(page, '完成：sleep 5 查一下夜间日志').waitFor();
      await backToList(page);
      await row(page, SECOND).locator('.flag-unread').waitFor({ state: 'hidden' });
      const after = (await api(page, 'GET', '/c/conversations')).data.conversations;
      assert.deepStrictEqual(after.map(function (c) { return [c.title, c.unread, c.busy]; }), [[SECOND, false, false], [FIRST, false, false]]);

      await page.locator('#search-button').click();
      await page.locator('#search').fill('harbor');
      assert.deepStrictEqual((await listRows(page)).map(function (r) { return r.title; }), [FIRST]);
      await page.locator('#search-off').click();
      await listAlone(page);
      assert.deepStrictEqual((await listRows(page)).map(function (r) { return r.title; }), [SECOND, FIRST]);
      await noProblems(page);
    }, page);

    const ACROSS = 'sleep 6 跨过重启';
    await step('the service restarts under the page: a thin bar, then the stream comes back by itself with what happened meanwhile', async function () {
      expectedErrors = /status of 502|ERR_|Failed to fetch/;
      await openConv(page, FIRST);
      await send(page, ACROSS);
      await mark(page, ACROSS, 'eyes').waitFor();
      await stack.rpc('stop_service');
      await page.locator('#conn-bar').waitFor();
      assert.strictEqual(await page.locator('#conn-bar').innerText(), '连接断了，正在重连…');
      await shot(page, 'reconnecting-phone-light');

      await page.waitForTimeout(7000);
      await stack.rpc('start_service');
      await page.locator('#conn-bar').waitFor({ state: 'hidden' });
      await botSays(page, '完成：' + ACROSS).waitFor();
      await mark(page, ACROSS, 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 0);
      assert.strictEqual(await mine(page, ACROSS).count(), 1);
      assert.strictEqual(await botSays(page, '完成：' + ACROSS).count(), 1);
      assert.strictEqual(page.url(), base + '/', 'still the same page: no reload, no login');

      await send(page, '重启之后');
      await botSays(page, '完成：重启之后').waitFor();
      await mark(page, '重启之后', 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });



      const deadline = Date.now() + PATIENCE;
      while ((await api(page, 'GET', '/c/commands?conversation=' + firstSession.id)).status !== 200) {
        assert.ok(Date.now() < deadline, 'the link did not come back after the restart');
        await page.waitForTimeout(1000);
      }
      await noProblems(page);
    }, page);

    await step('a reload reopens the conversation that was open; the service worker has the whole shell', async function () {
      const before = await threadShape(page);
      await page.reload();
      await convShown(page, FIRST);
      await page.waitForFunction(function (n) { return document.querySelectorAll('#messages .msg').length === n; }, before.length);
      assert.deepStrictEqual(await threadShape(page), before);
      assert.ok(await atBottom(page));
      assert.strictEqual(await page.locator('#messages .msg-card.is-live').count(), 0);
      assert.ok(await page.locator('#stop-button').isHidden());


      const worker = await page.evaluate(async function () {
        const ready = await Promise.race([navigator.serviceWorker.ready.then(function () { return true; }),
          new Promise(function (done) { setTimeout(function () { done(false); }, 30000); })]);
        if (!ready) return { ready: false };
        const keys = await caches.keys();
        const cache = await caches.open(keys[0]);
        return { ready: true, keys: keys, controlled: navigator.serviceWorker.controller !== null,
          paths: (await cache.keys()).map(function (r) { return new URL(r.url).pathname; }) };
      });
      assert.ok(worker.ready, 'the service worker never became active');
      assert.deepStrictEqual(worker.keys, ['console-shell-' + /const VERSION = '([^']+)';/.exec(fs.readFileSync(path.join(STATIC, 'sw.js'), 'utf8'))[1]]);
      assert.ok(worker.controlled, 'the worker controls the reloaded page');
      const shell = /const SHELL = \[([\s\S]*?)\];/.exec(fs.readFileSync(path.join(STATIC, 'sw.js'), 'utf8'))[1]
        .split(',').map(function (s) { return s.trim().replace(/^'|'$/g, ''); }).filter(Boolean);
      assert.deepStrictEqual(worker.paths.slice().sort(), shell.slice().sort());
      const manifest = await page.evaluate(async function () {
        const res = await fetch(document.querySelector('link[rel="manifest"]').href);
        return { type: res.headers.get('content-type'), body: await res.json() };
      });
      assert.match(manifest.type, /^application\/manifest\+json/);
      for (const icon of manifest.body.icons) {
        const res = await page.request.get(base + icon.src);
        assert.strictEqual(res.status(), 200, icon.src);
      }
      await noProblems(page);
    }, page);

    await step('what another device does shows here: a rename, a conversation made with a model, an archive', async function () {


      const RENAMED = '重构上传模块（二）';
      const renamed = await api(page, 'POST', '/c/rename', { conversation: firstSession.id, title: RENAMED });
      assert.strictEqual(renamed.status, 200, JSON.stringify(renamed.data));
      await page.waitForFunction(function (wanted) { return document.getElementById('conv-title').textContent === wanted; }, RENAMED);
      await page.locator('#messages .msg-action', { hasText: '你点了：改名' }).first().waitFor();
      assert.strictEqual((await api(page, 'POST', '/c/rename', { conversation: firstSession.id, title: FIRST })).status, 200);
      await page.waitForFunction(function (wanted) { return document.getElementById('conv-title').textContent === wanted; }, FIRST);
      await backToList(page);

      const WITH_MODEL = '带模型的会话';
      const made = await api(page, 'POST', '/c/new', { backend: 'claude', cwd: projects[1], title: WITH_MODEL, model: 'sonnet' });
      assert.strictEqual(made.status, 200, JSON.stringify(made.data));
      await row(page, WITH_MODEL).waitFor();
      await openConv(page, WITH_MODEL);
      await page.waitForFunction(function () { return document.querySelectorAll('#messages .msg-action').length === 2; });
      assert.deepStrictEqual(await page.locator('#messages .msg-action .action-text').allInnerTexts(),
        ['你点了：新建会话', '你点了：模型']);
      await botSays(page, '已新建 claude 会话').waitFor();
      await backToList(page);

      const archived = await api(page, 'POST', '/c/archive', { conversation: made.data.conversation.id, archived: true });
      assert.strictEqual(archived.status, 200, JSON.stringify(archived.data));
      await row(page, WITH_MODEL).waitFor({ state: 'detached' });
      assert.deepStrictEqual((await listRows(page)).map(function (r) { return r.title; }).sort(), [FIRST, SECOND].sort());
      await openConv(page, FIRST);
      await noProblems(page);
    }, page);

    await step('dark: the conversation and the list follow the system', async function () {
      await page.emulateMedia({ colorScheme: 'dark' });
      await page.locator('#thread').evaluate(function (t) { t.scrollTop = t.scrollHeight; });
      const dark = await page.evaluate(function () { return getComputedStyle(document.body).backgroundColor; });
      await shot(page, 'conversation-phone-dark');
      await backToList(page);
      await row(page, FIRST).waitFor();
      await shot(page, 'list-phone-dark');
      await page.emulateMedia({ colorScheme: 'light' });
      const light = await page.evaluate(function () { return getComputedStyle(document.body).backgroundColor; });
      assert.notStrictEqual(dark, light);
      await noProblems(page);
    }, page);

    let secondLink = '';
    await step('the menu: who is signed in and on which device; its link opens the login module\'s page, which lists the device and makes a link for another', async function () {
      expectedErrors = /status of 403/;
      await page.locator('#menu-button').click();
      await page.locator('#menu').waitFor();
      assert.strictEqual(await page.locator('#menu-user').innerText(), 'ada');
      assert.strictEqual(await page.locator('#menu-person').innerText(), '用户 ID：10');
      assert.strictEqual(await page.locator('#menu-device').innerText(), '设备：测试手机');
      assert.strictEqual(await page.locator('#menu-version').innerText(), '页面 0.1.0');
      assert.strictEqual(await page.locator('#menu-auth').innerText(), '设备与登录');
      await shot(page, 'menu-phone-light');
      await page.locator('#menu-auth').click();
      await page.waitForURL(base + '/auth/');
      await page.locator('#devices li').first().waitFor();
      assert.strictEqual(await page.locator('h1').innerText(), '设备与登录');
      assert.strictEqual(await page.locator('#who').innerText(), 'ada');
      assert.strictEqual(await page.locator('#devices li').count(), 1);
      assert.match(await page.locator('#devices li .device-name').innerText(), /^测试手机\s*本机$/);

      await page.locator('#add').click();
      const asked = await codeIfAsked(page, page.locator('#link-panel:not([hidden])'));
      console.log('     (the devices page ' + (asked ? 'asked for a code first' : 'did not ask for a code: the last one was fresh') + ')');
      secondLink = await page.locator('#link-url').inputValue();
      assert.ok(secondLink.indexOf(base + '/auth/enroll#') === 0, secondLink.split('#')[0]);
      await shot(page, 'auth-devices-phone-light');
      await page.locator('#link-hide').click();

      await page.locator('a.button', { hasText: '返回' }).click();
      await page.waitForURL(base + '/');
      await row(page, FIRST).waitFor();
      await noProblems(page);
    }, page);




    const deskContext = await desktop(browser);
    deskContext.setDefaultTimeout(PATIENCE);
    const desk = await watchedPage(deskContext);
    const TYPED = '桌面上发的一条';

    await step('desktop: enrolled with the link made on the phone; the list stays beside the conversation', async function () {
      assert.ok(secondLink, 'no link from the phone');
      await page.goto(base + '/');
      await row(page, FIRST).waitFor();
      await desk.goto(secondLink);
      await desk.locator('#form').waitFor();
      assert.strictEqual(await desk.locator('#device').inputValue(), 'Linux Chrome');
      await shot(desk, 'auth-enrol-desktop-light');
      await desk.locator('#code').fill((await stack.rpc('code')).code);
      await desk.locator('#submit').click();
      await desk.waitForURL(base + '/');
      await row(desk, FIRST).waitFor();


      await page.waitForFunction(function () {
        return (window.__toasts || []).indexOf('新设备已登记：Linux Chrome') >= 0;
      });
      await page.evaluate(function () { window.__toasts = []; });
      assert.ok(await page.locator('#menu-button').evaluate(function (n) { return n.classList.contains('has-notice'); }));
      await page.locator('#menu-button').click();
      await page.locator('#menu-device-new').waitFor();
      assert.strictEqual(await page.locator('#menu-device-new').innerText(), '新设备已登记：Linux Chrome');
      await shot(page, 'menu-new-device-phone-light');
      await page.locator('#menu-close').click();
      await page.locator('#menu').waitFor({ state: 'hidden' });
      assert.ok(await page.locator('#session-bar').isHidden(), 'enrolled today: nothing about the login\'s end');

      const state = await page.evaluate(async function () {
        const answer = await fetch('/auth/state', { credentials: 'same-origin' });
        return answer.json();
      });
      const left = state.session_ends - Date.now() / 1000;
      assert.ok(typeof state.session_ends === 'number' && left > 89 * 86400 && left <= 90 * 86400 + 60,
        'session_ends ' + state.session_ends + ', days left ' + left / 86400);
      assert.deepStrictEqual((await listRows(desk)).map(function (r) { return r.title; }), [FIRST, SECOND]);
      assert.ok(await desk.locator('#conv-none').isVisible());
      await openConv(desk, FIRST);
      const boxes = await desk.evaluate(function () {
        const box = function (id) { const r = document.getElementById(id).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.width)]; };
        return { list: box('list-pane'), conv: box('conv-pane') };
      });
      assert.deepStrictEqual(boxes, { list: [0, 300], conv: [300, 980] });
      assert.ok(await desk.locator('#back-button').isHidden());
      assert.ok(await row(desk, FIRST).evaluate(function (n) { return n.classList.contains('is-open'); }));
      await noProblems(desk);
    }, desk);

    await step('desktop: Enter sends; the palette by keyboard; the phone sees the same conversation as it happens', async function () {
      await openConv(page, FIRST);
      await desk.locator('#text').click();
      await desk.keyboard.type(TYPED);
      await desk.keyboard.press('Enter');
      await botSays(desk, '完成：' + TYPED).waitFor();
      await mark(desk, TYPED, 'check').waitFor();
      await desk.locator('#stop-button').waitFor({ state: 'hidden' });

      await mine(page, TYPED).waitFor();
      await botSays(page, '完成：' + TYPED).waitFor();
      await mark(page, TYPED, 'check').waitFor();

      await desk.keyboard.type('/co');
      await desk.locator('#palette .palette-item').first().waitFor();
      assert.deepStrictEqual(await desk.locator('#palette .palette-name').allInnerTexts(), ['/code-review', '/config']);

      await desk.keyboard.press('ArrowUp');
      assert.strictEqual(await desk.locator('#palette .palette-item[aria-selected="true"] .palette-name').innerText(), '/config');
      await shot(desk, 'desktop-palette-light');



      const commands = function (wanted) {
        const n = Array.prototype.filter.call(document.querySelectorAll('#messages .msg-me'), function (node) {
          return node.querySelector('.body').textContent.trim() === '/config tab=4';
        }).length;
        return typeof wanted === 'number' ? n === wanted : n;
      };
      const answers = function (wanted) {
        const n = Array.prototype.filter.call(document.querySelectorAll('#messages .msg-bot:not(.msg-card)'), function (node) {
          return node.textContent.indexOf('Set tab=4') >= 0;
        }).length;
        return typeof wanted === 'number' ? n === wanted : n;
      };
      const before = { commands: await page.evaluate(commands), answers: await desk.evaluate(answers) };
      await desk.keyboard.press('Enter');
      assert.strictEqual(await desk.locator('#text').inputValue(), '/config ');
      await desk.keyboard.type('tab=4');
      await desk.keyboard.press('Enter');
      await page.waitForFunction(commands, before.commands + 1);
      await desk.waitForFunction(answers, before.answers + 1);
      await desk.locator('#stop-button').waitFor({ state: 'hidden' });
      await desk.locator('#thread').evaluate(function (t) { t.scrollTop = t.scrollHeight; });
      await shot(desk, 'desktop-light');
      await desk.emulateMedia({ colorScheme: 'dark' });
      await shot(desk, 'desktop-dark');
      await desk.emulateMedia({ colorScheme: 'light' });
      await noProblems(desk);
      await noProblems(page);
    }, desk);

    await step('desktop: a turn at work beside the list', async function () {
      await send(desk, 'sleep 10 tool 桌面上看进度');
      await desk.locator('#messages .msg-card.is-live').waitFor();
      await row(desk, FIRST).locator('.flag-busy').waitFor();
      await desk.waitForFunction(function () {
        const card = document.querySelector('#messages .msg-card.is-live');
        return !!card && card.textContent.indexOf('模型 ') >= 0 && card.textContent.indexOf('任务仍在运行。') >= 0;
      });
      await shot(desk, 'desktop-card-live-light');
      await botSays(desk, '完成：sleep 10 tool 桌面上看进度').waitFor();
      await desk.locator('#stop-button').waitFor({ state: 'hidden' });
      await row(desk, FIRST).locator('.flag-busy').waitFor({ state: 'hidden' });
      await botSays(page, '完成：sleep 10 tool 桌面上看进度').waitFor();
      await noProblems(desk);
    }, desk);





    const root = stack.ready.root;
    const LATER = 'not-yet-there';


    const layersClosed = async function () {
      await page.waitForFunction(function () { return document.querySelectorAll('.layer:not([hidden])').length === 0; });
      await page.waitForTimeout(400);
    };
    const tool = function (label) {
      return page.locator('#tools-groups .tool').filter({ hasText: new RegExp('^' + label + '$') });
    };
    const openTools = async function () {
      await page.locator('#more-button').click();
      await page.locator('#tools-groups .tool').nth(3).waitFor();
    };

    await step('second step, text size: 特大 from the menu grows what is read; 标准 brings it back', async function () {
      const size = function () {
        return page.evaluate(function () {
          return Math.round(parseFloat(getComputedStyle(document.querySelector('#messages .msg-bot > .body')).fontSize));
        });
      };
      assert.strictEqual(await size(), 14);
      for (const stepTo of [['xlarge', 18], ['standard', 14]]) {
        await backToList(page);
        await page.locator('#menu-button').click();
        await page.locator('#text-sizes .size-step[data-size="' + stepTo[0] + '"]').click();
        await page.locator('#menu-close').click();
        await layersClosed();
        await openConv(page, FIRST);
        assert.strictEqual(await size(), stepTo[1]);
        if (stepTo[0] === 'xlarge') await shot(page, 'text-xlarge-phone-light');
      }
      await noProblems(page);
    }, page);

    await step('second step, buttons: a command of the Bot\'s without an argument; an argument the server refuses, then takes; one that needs a fresh code', async function () {
      expectedErrors = /status of 40[03]/;
      await openTools();
      await shot(page, 'tools-phone-light');
      await tool('上下文').click();
      await page.locator('#messages .msg-action', { hasText: '你点了：上下文' }).waitFor();

      await page.waitForFunction(function () {
        const all = document.querySelectorAll('#messages .msg');
        const last = all[all.length - 1];
        return !!last && last.classList.contains('msg-bot') && !last.classList.contains('msg-card');
      });
      await layersClosed();
      await openTools();
      await tool('回顾…').click();
      await page.locator('#prompt-input').fill('9');
      await page.locator('#prompt-ok').click();
      await page.locator('#prompt-error').waitFor();
      assert.strictEqual(await page.locator('#prompt-error').innerText(), '操作的参数无效');
      await page.locator('#prompt-input').fill('1');
      await page.locator('#prompt-ok').click();
      await page.locator('#messages .msg-action', { hasText: '你点了：回顾' }).waitFor();
      await layersClosed();

      await openTools();
      await tool('权限…').click();
      await page.locator('#prompt-ok').click();
      const line = page.locator('#messages .msg-action', { hasText: '你点了：权限' });
      const never = function () { return 'never'; };
      const first = await Promise.race([
        page.locator('#code-layer').waitFor().then(function () { return 'asked'; }, never),
        line.waitFor().then(function () { return 'done'; }, never),
      ]);
      assert.notStrictEqual(first, 'never', 'neither the code sheet nor the line showed');
      if (first === 'asked') {
        await page.locator('#code-input').fill((await stack.rpc('code')).code);
        await page.locator('#code-ok').click();
        await line.waitFor();
      }
      console.log('     (the 权限 button ' + (first === 'asked' ? 'asked for a code first' : 'did not ask for a code: the last one was fresh') + ')');
      await layersClosed();
      await noProblems(page);
    }, page);

    await step('second step, files: one that goes whole and one in parts, sent with a message; the stored message links both; a link downloads through the entrance', async function () {
      const words = '把上传拆成三层。\n';
      await page.setInputFiles('#file-input', [
        { name: '改动说明.txt', mimeType: 'text/plain', buffer: Buffer.from(words) },
        { name: 'trace-0412.log', mimeType: 'text/plain', buffer: Buffer.alloc(300 * 1024, 'x') },
      ]);
      await page.waitForFunction(function () { return document.querySelectorAll('#attachments .attachment.is-done').length === 2; });
      await shot(page, 'files-chips-phone-light');
      await send(page, '看一下这两个文件');
      const sent = mine(page, '看一下这两个文件');
      await sent.locator('a.file-link').nth(1).waitFor();
      assert.ok(await page.locator('#attachments').isHidden());
      const links = await sent.locator('a.file-link').evaluateAll(function (all) {
        return all.map(function (a) { return [a.firstChild.textContent, a.querySelector('.file-size') ? a.querySelector('.file-size').textContent : null]; });
      });
      assert.deepStrictEqual(links, [['改动说明.txt', '25 B'], ['trace-0412.log', '300 KB']]);
      await mark(page, '看一下这两个文件', 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });

      await sent.locator('a.file-link').first().click();
      await page.locator('#preview-body pre').waitFor();
      assert.strictEqual(await page.locator('#preview-body pre').evaluate(function (pre) { return pre.textContent; }), words);
      const downloading = page.waitForEvent('download');
      await page.locator('#preview-download').click();
      const download = await downloading;
      assert.strictEqual(download.suggestedFilename(), '改动说明.txt');
      assert.strictEqual(fs.readFileSync(await download.path(), 'utf8'), words);
      await page.locator('#preview-close').click();
      await noProblems(page);
    }, page);

    await step('second step, a new conversation: the root is one tap and the rest is typed on; its directory is not there, the Bot says so, and once it is there the conversation is tried again', async function () {
      await backToList(page);
      await page.locator('#new-button').click();
      await page.locator('#new-dirs .dir-row').first().waitFor();

      const dirs = await page.locator('#new-dirs .dir-row .dir-path').allInnerTexts();
      assert.ok(dirs.indexOf(root) >= 0 && dirs.indexOf(projects[0]) >= 0, JSON.stringify(dirs));
      await page.locator('#new-dirs .dir-row[data-path="' + root + '"]').click();
      assert.strictEqual(await page.locator('#new-cwd').inputValue(), root);
      await page.keyboard.type('/' + LATER);
      assert.strictEqual(await page.locator('#new-cwd').inputValue(), root + '/' + LATER, 'typing went on at the path\'s end');
      await shot(page, 'new-form-choices-phone-light');
      await page.locator('#new-submit').click();
      await convShown(page, LATER);
      await botSays(page, '目录不存在').waitFor();
      await page.locator('#unbound').waitFor();
      await shot(page, 'unbound-phone-light');
      fs.mkdirSync(path.join(root, LATER));
      await page.locator('#unbound-retry').click();
      await botSays(page, '已新建 claude 会话').waitFor();
      await page.locator('#unbound').waitFor({ state: 'hidden' });
      await noProblems(page);
    }, page);

    await step('second step, the conversation\'s menu: what the Bot knows of the session; a new title', async function () {
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-info').click();
      await page.locator('#info-list > div').first().waitFor();
      const info = await page.evaluate(function () {
        const rows = {};
        Array.prototype.forEach.call(document.querySelectorAll('#info-list > div'), function (line) {
          rows[line.querySelector('dt').textContent] = line.querySelector('dd').textContent;
        });
        return rows;
      });
      assert.strictEqual(info['CLI'], 'Claude Code', JSON.stringify(info));
      assert.strictEqual(info['目录'], root + '/' + LATER, JSON.stringify(info));
      await shot(page, 'info-phone-light');
      await page.locator('#info-close').click();
      await layersClosed();
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-rename').click();
      await page.locator('#prompt-input').fill('补上的会话');
      await page.locator('#prompt-ok').click();
      await page.waitForFunction(function () { return document.getElementById('conv-title').textContent === '补上的会话'; });
      await page.locator('#messages .msg-action', { hasText: '你点了：改名' }).waitFor();
      await layersClosed();
      await noProblems(page);
    }, page);

    await step('second step, attach and older history: a session that was unbound is offered on the owner\'s second tab; attached, the CLI\'s own record of it is offered above the first message', async function () {
      await send(page, '写进记录的一问');
      await botSays(page, '完成：写进记录的一问').waitFor();
      await mark(page, '写进记录的一问', 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });

      await openTools();
      await tool('解除绑定').click();
      await page.locator('#ask-layer').waitFor();
      await page.locator('#ask-yes').click();
      await page.locator('#messages .msg-action', { hasText: '你点了：解除绑定' }).waitFor();

      await botSays(page, '不再连着 CLI 的会话').waitFor();
      await layersClosed();
      await backToList(page);
      await page.locator('#new-button').click();
      await page.locator('#new-tab-attach').click();

      const offered = page.locator('#attach-list .attach-row', { hasText: LATER });
      for (let i = 0; i < 20 && await offered.count() === 0; i++) {
        if (await page.locator('#attach-more').isVisible()) await page.locator('#attach-more').click();
        await page.waitForTimeout(1000);
      }
      assert.ok(await offered.count() >= 1, 'the unbound session is offered: ' + JSON.stringify(await page.locator('#attach-list .attach-row').allInnerTexts()) + ' ' + await page.locator('#attach-note').innerText());
      await shot(page, 'attach-phone-light');
      await offered.first().click();
      await page.locator('#attach-title').fill('接上的会话');
      await page.locator('#new-submit').click();
      await convShown(page, '接上的会话');
      await botSays(page, '已接上').waitFor();
      await page.locator('#history-more').waitFor();
      await page.locator('#history-more').click();
      await page.locator('#history-turns .past-turn').first().waitFor();
      const past = await page.locator('#history-turns').innerText();
      assert.ok(past.indexOf('写进记录的一问') >= 0 && past.indexOf('完成：写进记录的一问') >= 0, past.slice(0, 400));
      await shot(page, 'history-phone-light');
      await noProblems(page);
    }, page);

    await step('second step, the Bot away: a calm bar; a message sent then is stored and says so; the Bot back, it is answered', async function () {
      expectedErrors = /status of 502/;
      await stack.rpc('stop_bot');
      await page.locator('#bot-bar').waitFor();
      assert.strictEqual(await page.locator('#bot-bar').innerText(), 'Bot 不在线，消息会先存着');
      await send(page, '趁 Bot 不在发的');
      await mine(page, '趁 Bot 不在发的').locator('.away-mark').waitFor();
      await shot(page, 'bot-away-phone-light');
      await stack.rpc('start_bot');
      await page.locator('#bot-bar').waitFor({ state: 'hidden' });
      await botSays(page, '完成：趁 Bot 不在发的').waitFor();
      await mark(page, '趁 Bot 不在发的', 'check').waitFor();
      await page.locator('#stop-button').waitFor({ state: 'hidden' });
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await noProblems(page);
    }, page);

    await step('second step, usage: the owner\'s row in the menu; what the Bot reads, or the server\'s words when it cannot', async function () {
      expectedErrors = /status of 502/;
      await backToList(page);
      await page.locator('#menu-button').click();
      await page.locator('#menu-usage').click();
      await page.locator('#usage-layer').waitFor();

      await page.waitForFunction(function () { return !document.getElementById('usage-refresh').disabled; }, null, { timeout: 140000 });
      const said = await page.evaluate(function () {
        return [document.getElementById('usage-note').textContent, document.getElementById('usage-body').textContent.trim().slice(0, 80)];
      });
      console.log('     (usage says: ' + JSON.stringify(said) + ')');
      assert.ok(said[0] || said[1], 'the sheet says something');
      await shot(page, 'usage-phone-light');
      await page.locator('#usage-close').click();
      await layersClosed();
      await noProblems(page);
    }, page);

    await step('second step, the Bot\'s notices: what the Bot says outside any conversation arrives in a conversation of its own, marked, with a line instead of the input', async function () {
      await openConv(page, FIRST);


      await stack.rpc('notice', { topic: '分出去的话题', text: '脚本报的一件事' });
      await row(page, '通知').waitFor({ state: 'attached' });
      await backToList(page);
      assert.strictEqual(await row(page, '通知').locator('.mark').innerText(), '通');
      await row(page, '通知').click();
      await convShown(page, '通知');
      assert.ok(await page.locator('#notices-line').isVisible() && await page.locator('#composer-wrap').isHidden());
      assert.match(await page.locator('#messages .msg-bot .body').first().innerText(), /^分出去的话题/);
      assert.ok(await page.locator('#history').isHidden() && await page.locator('#unbound').isHidden());
      await shot(page, 'notices-phone-light');
      await backToList(page);
      await noProblems(page);
    }, page);




    await step('asks: Codex asks two things in mid-turn, one of them with choices: the card with its buttons, the count in the head and in another device\'s list, the panel with what was said, one answer that clears it', async function () {


      const ASKING = 'askme tellmarked sleep 25 定两件事';
      if (await page.locator('#back-button').isVisible()) await backToList(page);
      await openConv(page, SECOND);
      await send(page, ASKING);

      await page.waitForFunction(function () {
        const count = document.querySelector('#messages .msg-ask.is-open .ask-count');
        return !!count && count.textContent === '2 件';
      });
      const items = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#messages .msg-ask.is-open .ask-item'), function (item) {
          return { text: item.querySelector('.ask-text').innerText.trim(),
            options: Array.prototype.map.call(item.querySelectorAll('.ask-option'), function (b) { return b.dataset.option + (b.disabled ? ' (off)' : ''); }) };
        });
      });
      assert.deepStrictEqual(items.map(function (item) { return item.options; }), [['简洁', '详细'], []], JSON.stringify(items));
      assert.ok(items[0].text.indexOf('用哪种风格？') === 0 && items[1].text === '要不要先提交？', JSON.stringify(items));
      assert.strictEqual(await page.locator('#asks-button-count').innerText(), '2');
      assert.strictEqual(await page.locator('#messages .msg-ask.is-open').count(), 1, 'one card waits: the newest');

      await row(desk, SECOND).locator('.flag-asks').waitFor();
      assert.strictEqual(await row(desk, SECOND).locator('.flag-asks').innerText(), '❓2');
      await shot(page, 'asks-card-phone-light');

      await page.locator('#asks-button').click();
      await page.locator('#asks-layer').waitFor();
      await page.locator('#asks-groups .asks-background', { hasText: '测试跑到一半。' }).waitFor();
      const said = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#asks-groups .asks-group'), function (group) {
          const body = group.querySelector('.asks-background');
          return [body ? body.innerText.trim() : null, group.querySelectorAll('.ask-item').length];
        });
      });
      assert.deepStrictEqual(said, [[null, 1], ['测试跑到一半。', 1]], 'a question of Codex\'s own is not said twice');
      await shot(page, 'asks-panel-phone-light');

      await page.locator('#asks-groups .ask-option', { hasText: '详细' }).click();
      await page.locator('#asks-text').fill('先提交');
      await page.locator('#asks-send').click();
      await page.locator('#asks-layer').waitFor({ state: 'hidden' });
      await mine(page, '先提交').waitFor();
      await page.locator('#asks-button').waitFor({ state: 'hidden' });
      const view = (await api(page, 'GET', '/c/conversations')).data.conversations.filter(function (c) { return c.title === SECOND; })[0];
      assert.strictEqual(view.asks_open, 0);
      const stored = (await api(page, 'GET', '/c/messages?conversation=' + view.id + '&limit=30')).data.messages
        .filter(function (m) { return m.from === 'me' && m.kind === ''; }).pop();
      assert.strictEqual(stored.content, '1. 详细\n先提交');
      await row(desk, SECOND).locator('.flag-asks').waitFor({ state: 'hidden' });
      assert.strictEqual(await page.locator('#messages .msg-ask.is-open').count(), 0, 'the card is at rest');

      await botSays(page, '完成：' + ASKING).waitFor();
      await noProblems(page);
      await noProblems(desk);
    }, page);




    await step('extras: search in messages finds what the fake Claude answered; a hit opens its conversation at the message, marked; the ⋯ quotes it', async function () {
      if (await page.locator('#back-button').isVisible()) await backToList(page);
      await page.locator('#search-button').click();
      await page.locator('#search').fill('写进记录的一问');
      await page.locator('#search-messages').click();
      await page.locator('#search-hits .search-hit').first().waitFor({ timeout: 20000 }).catch(async function () {
        throw new Error('no hit; the sheet says: ' + await page.locator('#search-layer').innerText());
      });
      const hit = await page.locator('#search-hits .search-hit').first().evaluate(function (n) {
        return { message: Number(n.dataset.message), mark: n.querySelector('mark').textContent };
      });
      assert.strictEqual(hit.mark, '写进记录的一问');
      await shot(page, 'extras-search-phone-light');
      await page.locator('#search-hits .search-hit').first().click();
      const node = page.locator('#messages .msg[data-id="' + hit.message + '"]');
      await node.waitFor();
      assert.ok(await node.evaluate(function (n) { return n.classList.contains('is-revealed'); }), 'marked');
      await node.locator('.msg-more').click();
      await page.locator('#msg-menu-quote').click();
      assert.match(await page.locator('#text').inputValue(), /^> /);
      await page.locator('#text').fill('');

      await page.locator('#back-button').click();
      await page.locator('#search-off').click();
      await listAlone(page);
      await row(page, FIRST).waitFor();
      await noProblems(page);
    }, page);

    await step('extras: 置顶 puts a conversation first with its pin, 取消置顶 takes it back; the new form lists the directories the Bot reads under the root', async function () {
      if (await page.locator('#back-button').isVisible()) await backToList(page);
      await openConv(page, SECOND);
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-pin').click();
      await backToList(page);
      await page.waitForFunction(function (t) {
        const first = document.querySelector('#conv-list .conv-row');
        return first && first.querySelector('.conv-name').textContent === t && !first.querySelector('.conv-pin').hidden;
      }, SECOND);
      const view = (await api(page, 'GET', '/c/conversations')).data.conversations.filter(function (c) { return c.title === SECOND; })[0];
      assert.strictEqual(view.pinned, true);
      await shot(page, 'extras-pinned-phone-light');
      await openConv(page, SECOND);
      await page.locator('#conv-more').click();
      assert.strictEqual(await page.locator('#conv-menu-pin').innerText(), '取消置顶');
      await page.locator('#conv-menu-pin').click();
      await backToList(page);
      await page.waitForFunction(function () { return document.querySelectorAll('#conv-list .conv-pin:not([hidden])').length === 0; });

      await page.locator('#new-button').click();
      await page.locator('#new-dirs .dir-row[data-kind="root"]').first().click();
      await page.locator('#new-subdirs .subdir-row').first().waitFor({ timeout: 20000 }).catch(async function () {
        throw new Error('no directory listed; it says: ' + await page.locator('#new-subdirs-box').innerText());
      });
      const names = await page.locator('#new-subdirs .subdir-row').allInnerTexts();
      for (const project of projects) assert.ok(names.indexOf(path.basename(project)) >= 0, names.join('|'));
      await shot(page, 'extras-subdirs-phone-light');
      await page.locator('#new-cancel').click();
      await noProblems(page);
    }, page);

    await step('extras: 分叉 makes a branch of the first conversation and opens it; archived from its menu, it comes back with 取出', async function () {
      if (await page.locator('#back-button').isVisible()) await backToList(page);
      await openConv(page, FIRST);
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-fork').click();
      await page.locator('#prompt-layer').waitFor();
      await page.locator('#prompt-input').fill('分出来的一支');
      await page.locator('#prompt-ok').click();
      await page.waitForFunction(function () {
        return document.getElementById('conv-title').textContent === '分出来的一支' || !document.getElementById('prompt-error').hidden;
      }, null, { timeout: 30000 });
      if (await page.locator('#prompt-error').isVisible()) throw new Error('fork refused: ' + await page.locator('#prompt-error').innerText());
      await convShown(page, '分出来的一支');
      await shot(page, 'extras-fork-phone-light');
      await page.locator('#conv-more').click();
      await page.locator('#conv-menu-archive').click();
      await page.locator('#ask-yes').click();
      await page.waitForFunction(function () { return document.getElementById('app').dataset.view === 'list'; });
      await page.locator('#menu-button').click();
      await page.locator('#menu-archive').click();
      const item = page.locator('#archive-list .archive-item', { hasText: '分出来的一支' });
      await item.waitFor();
      await item.locator('.archive-out').click();
      await page.waitForFunction(function () { return (window.__toasts || []).indexOf('已取出：分出来的一支') >= 0; });
      await page.evaluate(function () { window.__toasts = []; });
      await page.locator('#archive-close').click();
      await row(page, '分出来的一支').waitFor();
      await noProblems(page);
    }, page);




    await step('tell: the fake Claude proposes a text for the other conversation with the Bot\'s own agent-tell; the card has 发送 and 不发; 发送 sends it there, the card says so and loses its buttons', async function () {
      const TOLD = '夜间任务的超时改成 30 分钟了';
      if (await page.locator('#back-button').isVisible()) await backToList(page);
      await openConv(page, FIRST);
      await send(page, '告诉一声 ZCBTELL[' + SECOND + '][' + TOLD + ']');
      const card = page.locator('#messages .msg-tell').last();
      await card.locator('.tell-actions:not([hidden])').waitFor({ timeout: 60000 });
      assert.match(await card.locator('.tell-title').innerText(), new RegExp('^📨 第 \\d+ 条 · 转给「' + SECOND + '」$'));
      assert.strictEqual(await card.locator('.tell-text').textContent(), TOLD);
      assert.deepStrictEqual(await card.locator('.tell-actions button').allInnerTexts(), ['发送', '不发']);
      await shot(page, 'tell-card-phone-light');
      await card.locator('.tell-ok').click();
      await page.locator('#messages .msg-action', { hasText: '你点了：转交的消息' }).waitFor();
      await card.locator('.tell-actions').waitFor({ state: 'hidden', timeout: 60000 });
      assert.match(await card.locator('.tell-state').innerText(), /^已发送 · \d\d:\d\d$/);

      await backToList(page);
      await openConv(page, SECOND);
      await page.locator('#messages .msg', { hasText: TOLD }).first().waitFor({ timeout: 60000 });
      await shot(page, 'tell-delivered-phone-light');
      await noProblems(page);
    }, page);





    const HOME_CONV = '花园网站';
    let other = null;
    function machineOfRows() {
      return page.evaluate(function () {
        const out = {};
        Array.prototype.forEach.call(document.querySelectorAll('#conv-list .conv-row'), function (b) {
          const m = b.querySelector('.conv-machine');
          out[b.querySelector('.conv-name').textContent] = m && !m.hidden ? m.textContent : null;
        });
        return out;
      });
    }

    await step('machines: a second machine; the form offers it and its own directories; a conversation made there is answered by its Bot and by nobody else; its name on the row and in the header', async function () {
      if (await page.locator('#back-button').isVisible()) await backToList(page);
      other = await stack.rpc('machine_add');

      await page.waitForFunction(function () {
        return document.querySelectorAll('#conv-list .conv-machine:not([hidden])').length > 0;
      });

      await page.waitForFunction(function (name) {
        const listed = Array.prototype.map.call(document.querySelectorAll('#menu-machine-list .menu-machine'),
          function (li) { return li.textContent; });
        return listed.length === 2 && listed[1] === name;
      }, other.name);
      await page.locator('#new-button').click();
      await page.locator('#new-machine-field').waitFor();
      const options = await page.evaluate(function () {
        return Array.prototype.map.call(document.querySelectorAll('#new-machine option'), function (o) { return [o.value, o.textContent]; });
      });
      assert.deepStrictEqual(options, [['1', '本机'], [String(other.machine), other.name]]);
      await page.locator('#new-dirs .dir-row[data-kind="root"]').first().waitFor();
      await page.selectOption('#new-machine', String(other.machine));

      const root = page.locator('#new-dirs .dir-row[data-kind="root"]');
      await page.waitForFunction(function (wanted) {
        const rows = document.querySelectorAll('#new-dirs .dir-row[data-kind="root"]');
        return rows.length === 1 && rows[0].dataset.path === wanted;
      }, other.root);
      await root.click();
      assert.strictEqual(await page.inputValue('#new-cwd'), other.root);
      await page.locator('#new-subdirs .subdir-row').first().waitFor({ timeout: 20000 }).catch(async function () {
        throw new Error('no directory listed; it says: ' + await page.locator('#new-subdirs-box').innerText());
      });
      const names = (await page.locator('#new-subdirs .subdir-row').allInnerTexts()).map(function (n) { return n.trim(); }).sort();
      assert.deepStrictEqual(names, other.projects.map(function (p) { return path.basename(p); }).sort());
      await shot(page, 'machines-form-phone-light');
      await page.locator('#new-subdirs .subdir-row', { hasText: 'garden-site' }).click();
      assert.strictEqual(await page.inputValue('#new-cwd'), other.projects[0]);
      await page.locator('#new-name').fill(HOME_CONV);
      await page.locator('#new-submit').click();
      await convShown(page, HOME_CONV);
      assert.strictEqual(await page.locator('#conv-machine').innerText(), other.name);
      await botSays(page, '已新建 claude 会话').waitFor();
      const SAID = '这句只给家里的电脑';
      await send(page, SAID);
      await botSays(page, '完成：' + SAID).waitFor();
      const where = await stack.rpc('reached', { text: SAID });
      assert.deepStrictEqual([where.here, where.there], [false, true], 'only machine 2\'s CLI was given it');
      await shot(page, 'machines-conversation-phone-light');
      await backToList(page);
      const rows = await machineOfRows();
      assert.strictEqual(rows[HOME_CONV], other.name);
      assert.strictEqual(rows[FIRST], '本机');
      assert.strictEqual(rows['通知'], null, 'the notices are of no machine');
      await shot(page, 'machines-list-phone-light');
      await noProblems(page);
    }, page);

    await step('machines: machine 2\'s Bot stopped: "away" is said by its name in its conversation, not in machine 1\'s; the menu marks it; back, the bar goes', async function () {
      expectedErrors = /status of 502/;
      await stack.rpc('machine_stop_bot');
      await openConv(page, HOME_CONV);
      await page.locator('#bot-bar').waitFor();
      assert.strictEqual(await page.locator('#bot-bar').innerText(), '「' + other.name + '」的 Bot 不在线，消息会先存着');
      await shot(page, 'machines-away-phone-light');
      await backToList(page);
      await openConv(page, FIRST);
      assert.ok(await page.locator('#bot-bar').isHidden(), 'machine 1 is there');
      await backToList(page);
      await page.locator('#menu-button').click();
      await page.locator('#menu-machines').waitFor();
      assert.deepStrictEqual(await page.locator('#menu-machine-list .menu-machine').allTextContents(), ['本机', other.name + '不在线']);
      await page.locator('#menu-close').click();
      await stack.rpc('machine_start_bot');
      await openConv(page, HOME_CONV);
      await page.waitForFunction(function () { return document.getElementById('bot-bar').hidden; });
      page.problems = page.problems.filter(function (p) { return !/status of 502/.test(p); });
      await noProblems(page);
    }, page);

    await step('machines: remove-machine: its conversation, open, says so and loses its input; the service says 409 for it; machine 1 goes on', async function () {
      expectedErrors = /status of 409/;
      assert.ok(await page.locator('#composer-wrap').isVisible());
      await stack.rpc('machine_remove');
      await page.locator('#removed-line').waitFor();
      assert.strictEqual(await page.locator('#removed-line').innerText(), '这台机器已经移除：这个会话只能查看，不能再发消息。');
      assert.ok(await page.locator('#composer-wrap').isHidden(), 'no input');
      assert.ok(await page.locator('#bot-bar').isHidden(), 'removed, not away');
      await botSays(page, '完成：这句只给家里的电脑').waitFor();
      const id = (await api(page, 'GET', '/c/conversations')).data.conversations.filter(function (c) { return c.title === HOME_CONV; })[0].id;
      for (const route of ['/c/info', '/c/commands', '/c/history']) {
        const answer = await api(page, 'GET', route + '?conversation=' + id);
        assert.deepStrictEqual([answer.status, answer.data && answer.data.code], [409, 'MACHINE_REMOVED'], route);
      }
      const sent = await api(page, 'POST', '/c/send', { conversation: id, content: '还在吗' });
      assert.deepStrictEqual([sent.status, sent.data && sent.data.code], [409, 'MACHINE_REMOVED']);
      await shot(page, 'machines-removed-phone-light');
      await backToList(page);
      await openConv(page, FIRST);
      assert.ok(await page.locator('#composer-wrap').isVisible(), 'machine 1\'s conversation keeps its input');
      await backToList(page);
      page.problems = page.problems.filter(function (p) { return !/status of 409/.test(p); });
      await noProblems(page);
    }, page);




    await step('a device removed on another one is at the login module\'s page at once', async function () {
      expectedErrors = /status of 40[13]/;
      await desk.goto(base + '/auth/');
      await desk.locator('#devices li').nth(1).waitFor();
      assert.strictEqual(await desk.locator('#devices li').count(), 2);
      await shot(desk, 'auth-devices-desktop-light');
      expectedDialog = /移除这台设备/;
      const phoneRow = desk.locator('#devices li', { hasText: '测试手机' });
      await phoneRow.locator('button', { hasText: '移除' }).click();
      const asked = await codeIfAsked(desk, desk.locator('#devices li:only-child'));
      console.log('     (removing a device ' + (asked ? 'asked for a code first' : 'did not ask for a code: the last one was fresh') + ')');
      assert.strictEqual(await desk.locator('#devices li').count(), 1);

      await page.waitForURL(base + '/auth/');
      await page.locator('h1', { hasText: '这台设备还没有登记' }).waitFor();
      await noProblems(desk);
    }, desk);

    await step('signing out on the login module\'s page; the console then hands over to it again', async function () {
      expectedErrors = /status of 401/;
      expectedDialog = /退出本设备/;
      await desk.locator('#logout').click();
      await desk.locator('h1', { hasText: '这台设备还没有登记' }).waitFor();
      assert.deepStrictEqual((await deskContext.cookies()).map(function (c) { return c.name; }), []);
      await desk.goto(base + '/');
      await desk.waitForURL(base + '/auth/');
      await desk.locator('h1', { hasText: '这台设备还没有登记' }).waitFor();
      await noProblems(desk);
    }, desk);




    await step('nothing was asked of a path that nginx does not proxy', async function () {
      const seen = await stack.rpc('entrance');
      console.log('     (' + seen.passed + ' requests passed the entrance)');
      assert.deepStrictEqual(seen.refused, [], 'refused by the entrance: ' + JSON.stringify(seen.refused));
      assert.ok(seen.passed > 100, 'the browser did go through the entrance: ' + seen.passed);
    });

    await deskContext.close();
    await phoneContext.close();
  } finally {
    await browser.close();
    await stack.end();
  }

  const failed = results.filter(function (r) { return !r.ok; });
  console.log('\n' + (results.length - failed.length) + ' passed, ' + failed.length + ' failed; screenshots in ' + SHOTS);
  process.exitCode = failed.length ? 1 : 0;
}

main().catch(function (err) {
  console.error(err);
  process.exitCode = 1;
  if (stack) stack.end();
});
