







'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const h = require('./e2e.cjs');

const mock = h.mock;
const step = h.step;
const SHOTS = process.env.PREVIEW_SHOTS || '';
const CONV = '试试新命令';
const PHONE = { viewport: { width: 360, height: 640 } };
const layer = '#preview-layer';


async function sendFile(page, file, before) {
  const view = await mock('/__mock/file', file);
  await mock('/__mock/say', { conversation: 4, content: (before || '文件在这里：') + '\n\n[' + file.name + '](' + view.url + ')' });
  const link = page.locator('#messages a.file-link[href="' + view.url + '"]');
  await link.waitFor();
  await link.scrollIntoViewIfNeeded();
  return link;
}


async function openFile(page, link) {
  await link.click();
  await page.locator(layer).waitFor();
  await page.waitForFunction(function () { return document.getElementById('preview-loading').hidden; }, null, { timeout: 30000 });
}

async function closeByBack(page) {
  await page.goBack();
  await page.locator(layer).waitFor({ state: 'hidden' });
  assert.ok(await page.locator('#conv').isVisible(), 'the conversation is still there');
  assert.strictEqual(await page.locator('#preview-body').innerText(), '', 'nothing of the file is kept');
}

async function downloads(page, target, name) {
  const downloading = page.waitForEvent('download');
  await page.locator(target).click();
  assert.strictEqual((await downloading).suggestedFilename(), name);
}


async function picture(page, name) {
  if (!SHOTS) return;
  for (const scheme of [['light', '浅色'], ['dark', '深色']]) {
    await page.emulateMedia({ colorScheme: scheme[0] });
    await h.settled(page);
    await page.screenshot({ path: path.join(SHOTS, name + '-' + scheme[1] + '.png') });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}


async function fits(page) {
  await h.fitsWidth(page, layer + ', ' + layer + ' *');
}

async function text(browser) {
  const context = await h.phone(browser, PHONE);
  const page = await h.start(context);
  await h.openConv(page, CONV);

  await step('text: a tap on the file opens it over the page, whole, every line wrapped; the download is there; a step back closes it', async function () {
    const link = await sendFile(page, { name: 'retry_job.py', made: 'source' }, '重试的脚本写好了，停顿每次翻倍，最多 30 秒：');
    assert.strictEqual(await link.getAttribute('data-preview'), 'text');
    await picture(page, '预览-1-消息里的文件');
    await openFile(page, link);
    assert.strictEqual(await page.locator('#preview-name').innerText(), 'retry_job.py');
    assert.match(await page.locator('#preview-size').innerText(), /^\d+ B$/);
    const shown = await page.locator('#preview-body pre').evaluate(function (pre) { return pre.textContent; });
    assert.ok(shown.startsWith('"""Retry a job') && shown.indexOf('次没成：') > 0 && shown.endsWith('time.sleep(wait)\n'), shown);
    await fits(page);
    await picture(page, '预览-3-源代码');
    await downloads(page, '#preview-download', 'retry_job.py');
    assert.ok(await page.locator(layer).isVisible(), 'the download leaves the layer as it is');
    await closeByBack(page);
    await openFile(page, link);
    await page.keyboard.press('Escape');
    await page.locator(layer).waitFor({ state: 'hidden' });
    await openFile(page, link);
    await page.locator('#preview-close').tap();
    await page.locator(layer).waitFor({ state: 'hidden' });
    await h.noProblems(page);
  });

  await step('text: GB18030 reads as Chinese; an .html file is its source and runs nothing', async function () {
    await openFile(page, await sendFile(page, { name: '会议记录.txt', made: 'gb18030' }));
    assert.strictEqual(await page.locator('#preview-body pre').evaluate(function (pre) { return pre.textContent; }),
      '会议记录\n时间：周三下午\n地点：三号会议室\n结论：先做导出，再做预览。\n');
    await closeByBack(page);
    await openFile(page, await sendFile(page, { name: 'page.html', made: 'html' }));
    const body = page.locator('#preview-body');
    assert.ok((await body.innerText()).indexOf('<script>window.__ran = 2;') > 0, 'the source');
    assert.strictEqual(await body.locator('h1, script, img').count(), 0);
    assert.strictEqual(await page.evaluate(function () { return window.__ran; }), undefined);
    await closeByBack(page);
    await h.noProblems(page);
  });

  await step('a file that is not shown says why, and offers the download: too large (never asked for), no text, empty, gone', async function () {
    const asked = [];
    page.on('request', function (request) { if (/\/user_uploads\//.test(request.url())) asked.push(request.url()); });
    await openFile(page, await sendFile(page, { name: 'big.log', size: 1024 * 1024 + 1 }));
    assert.strictEqual(await page.locator('#preview-why').innerText(), '文件太大，不在这里打开。可以下载后再看。');
    assert.deepStrictEqual(asked, [], 'not fetched');
    await fits(page);
    await downloads(page, '#preview-instead', 'big.log');
    await closeByBack(page);
    await openFile(page, await sendFile(page, { name: 'program', made: 'binary' }));
    assert.strictEqual(await page.locator('#preview-why').innerText(), '这个文件在这里打不开。可以下载后再看。');
    await closeByBack(page);
    await openFile(page, await sendFile(page, { name: 'empty.txt', text: '' }));
    assert.strictEqual(await page.locator('#preview-why').innerText(), '这个文件里没有内容。');
    await closeByBack(page);
    h.expectStatus(/404/);
    const link = await sendFile(page, { name: 'gone.txt', text: 'x' });
    await link.evaluate(function (a) { a.setAttribute('href', a.getAttribute('href').replace('mockfile', 'nofile00')); });
    await page.locator('#messages a.file-link', { hasText: 'gone.txt' }).click();
    await page.locator('#preview-failed').waitFor();
    assert.strictEqual(await page.locator('#preview-why').innerText(), '这个文件已经不在了，或者你不能再看它。');
    await closeByBack(page);
    await h.noProblems(page);
  });

  await step('while it loads the layer says so, and leaving it stops the loading', async function () {
    let stopped = 0;
    await page.route('**/slow.txt', function () {  });
    page.on('requestfailed', function (request) { if (/slow\.txt$/.test(request.url())) stopped += 1; });
    const link = await sendFile(page, { name: 'slow.txt', text: 'x' });
    await link.click();
    await page.locator('#preview-loading').waitFor();
    assert.strictEqual(await page.locator('#preview-loading').innerText(), '正在打开…');
    await closeByBack(page);
    await page.waitForFunction(function () { return document.getElementById('preview-failed').hidden; });
    assert.strictEqual(stopped, 1);
    await page.unroute('**/slow.txt');
    await h.noProblems(page);
  });
  await context.close();
}

async function markdown(browser) {
  const context = await h.phone(browser, PHONE);
  const page = await h.start(context);
  await h.openConv(page, CONV);

  await step('Markdown: rendered as a message is, formulas and the copy button included', async function () {
    const link = await sendFile(page, { name: '导出功能说明.md', made: 'markdown' });
    await openFile(page, link);
    const body = page.locator('#preview-body');
    assert.strictEqual(await body.locator('h1').innerText(), '导出功能说明');
    assert.strictEqual(await body.locator('td').first().innerText(), '1,000');
    assert.strictEqual(await body.locator('math').count(), 2, 'both formulas are formulas');
    await fits(page);
    await picture(page, '预览-2-Markdown');
    await body.locator('.copy-button').tap();
    assert.match(await page.evaluate(function () { return navigator.clipboard.readText(); }), /^for batch in batches/);
    await closeByBack(page);
    await h.noProblems(page);
  });

  await step('Markdown: a script, a handler, a javascript: link, a picture from elsewhere, a file beside it: nothing runs, loads or breaks', async function () {
    await openFile(page, await sendFile(page, { name: 'hostile.md', made: 'hostile' }));
    const body = page.locator('#preview-body');
    const found = await body.evaluate(function (node) {
      return { bad: node.querySelectorAll('script, img, iframe, style, [onerror], [onclick]').length,
        links: Array.prototype.map.call(node.querySelectorAll('a'), function (a) { return [a.textContent, a.getAttribute('href'), a.target, a.rel]; }),
        text: node.textContent, ran: window.__ran };
    });
    assert.strictEqual(found.bad, 0);
    assert.strictEqual(found.ran, undefined);

    assert.deepStrictEqual(found.links, [
      ['远处的图', 'https://tracker.example.test/pixel.png', '_blank', 'noopener noreferrer'],
      ['正常的链接', 'https://docs.example.test/guide', '_blank', 'noopener noreferrer'],
    ]);
    assert.ok(found.text.indexOf('旁边的文件') > 0 && found.text.indexOf('旁边的图') > 0 && found.text.indexOf('最后一行。') > 0, found.text);
    await fits(page);
    await closeByBack(page);
    await h.noProblems(page);
  });
  await context.close();
}


function pdfPages(page) {
  return page.evaluate(function () {
    return Array.prototype.map.call(document.querySelectorAll('.preview-page'), function (node) {
      const canvas = node.querySelector('canvas');
      if (!canvas) return null;
      const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;

      const dark = [[0.05, 0.12], [0.13, 0.28], [0.35, 0.56]].map(function (part) {
        let count = 0;
        for (let y = Math.floor(canvas.height * part[0]); y < canvas.height * part[1]; y++) {
          for (let x = 0; x < canvas.width; x += 2) if (data[(y * canvas.width + x) * 4] < 128) count += 1;
        }
        return count;
      });
      return { pixels: canvas.width * canvas.height, dark: dark };
    });
  });
}


function watchWorkers(page) {
  const workers = [];
  page.on('worker', function (worker) {
    workers.push(worker.url());
    worker.evaluate(function () {
      self.addEventListener('securitypolicyviolation', function (e) { console.error('CSP in a worker: ' + e.violatedDirective + ' ' + e.blockedURI); });
    }).catch(function () {  });
  });
  return workers;
}

async function pdf(browser) {
  const context = await h.phone(browser, PHONE);
  const page = await h.start(context);
  const workers = watchWorkers(page);
  const asked = [];
  page.on('request', function (request) { asked.push(new URL(request.url()).pathname); });
  await h.openConv(page, CONV);

  await step('PDF: its pages drawn, Chinese in a face the file does not hold included; no script, no link; pdf.js is loaded only now', async function () {
    assert.deepStrictEqual(asked.filter(function (p) { return /pdf/.test(p); }), [], 'not loaded before a PDF is opened');
    const link = await sendFile(page, { name: '第51周周报.pdf', made: 'pdf' });
    await openFile(page, link);
    await page.waitForFunction(function () { return document.querySelectorAll('.preview-page canvas').length >= 2; }, null, { timeout: 30000 });
    assert.strictEqual(await page.locator('.preview-page').count(), 3);
    assert.strictEqual(await page.locator('.preview-page').first().getAttribute('aria-label'), '第 1 页，共 3 页');
    const first = (await pdfPages(page))[0];
    assert.ok(first.dark.every(function (count) { return count > 500; }), 'heading, Chinese and chart are drawn: ' + JSON.stringify(first));
    assert.ok(asked.indexOf('/static/vendor/cmaps/UniGB-UCS2-H.bcmap') >= 0, 'by the table of Chinese characters');
    assert.deepStrictEqual(workers.map(function (url) { return new URL(url).pathname; }), ['/static/vendor/pdf.worker.min.js']);
    assert.strictEqual(await page.locator('#preview-body a').count(), 0);
    await fits(page);
    await picture(page, '预览-4-PDF');
    await downloads(page, '#preview-download', '第51周周报.pdf');
    await closeByBack(page);
    await page.waitForTimeout(300);
    assert.strictEqual(page.workers().length, 0, 'the worker went with the layer');
    await h.noProblems(page);
  });

  await step('PDF of two hundred pages: only those near the screen are drawn, and let go again', async function () {
    await openFile(page, await sendFile(page, { name: '长报告.pdf', made: 'pdf', pages: 200 }));
    assert.strictEqual(await page.locator('.preview-page').count(), 200);
    const drawn = async function () {
      return (await pdfPages(page)).map(function (p, i) { return p ? i + 1 : 0; }).filter(Boolean);
    };
    await page.waitForFunction(function () { return document.querySelectorAll('.preview-page canvas').length >= 2; }, null, { timeout: 30000 });
    assert.ok((await drawn()).every(function (n) { return n <= 4; }), String(await drawn()));
    for (const to of [60, 120, 180]) {
      await page.locator('.preview-page[data-page="' + to + '"]').evaluate(function (node) { node.scrollIntoView(); });
      await page.locator('.preview-page[data-page="' + to + '"] canvas').waitFor({ timeout: 30000 });
      await page.waitForTimeout(300);
      const now = await drawn();
      assert.ok(now.length <= 6 && now.every(function (n) { return Math.abs(n - to) <= 3; }), to + ': ' + now);
      const pages = await pdfPages(page);
      assert.ok(pages[to - 1].pixels <= 4e6 && pages[to - 1].dark[1] > 500, JSON.stringify(pages[to - 1]));
    }
    await closeByBack(page);
    await h.noProblems(page);
  });

  await step('the two hundred pages opened and closed again and again: no canvas of theirs is left with a size', async function () {
    const link = await sendFile(page, { name: '长报告 二稿.pdf', made: 'pdf', pages: 200 });

    await page.evaluate(function () {
      window.__canvases = new Set();
      new MutationObserver(function (changes) {
        changes.forEach(function (change) {
          change.addedNodes.forEach(function (node) {
            if (node.querySelectorAll) node.querySelectorAll('.preview-page canvas').forEach(function (canvas) { window.__canvases.add(canvas); });
            if (node.nodeName === 'CANVAS') window.__canvases.add(node);
          });
        });
      }).observe(document.getElementById('preview-body'), { childList: true, subtree: true });
    });
    for (let i = 1; i <= 4; i++) {
      await openFile(page, link);
      await page.locator('.preview-page[data-page="' + i * 30 + '"]').evaluate(function (node) { node.scrollIntoView(); });
      await page.locator('.preview-page[data-page="' + i * 30 + '"] canvas').waitFor({ timeout: 30000 });
      await closeByBack(page);
      const left = await page.evaluate(function () {
        const all = Array.from(window.__canvases);
        return [all.length, all.filter(function (canvas) { return canvas.width * canvas.height > 0; }).length];
      });
      assert.ok(left[0] >= i, 'canvases seen: ' + left);
      assert.strictEqual(left[1], 0, 'with a size: ' + left);
    }
    await h.noProblems(page);
  });

  await step('PDF made larger with two fingers: the page keeps its height, and has it back when the layer closes', async function () {
    await openFile(page, await sendFile(page, { name: '第50周周报.pdf', made: 'pdf' }));
    await page.locator('.preview-page canvas').first().waitFor({ timeout: 30000 });

    const cdp = await page.context().newCDPSession(page);
    const fingers = function (apart) { return [{ x: 180, y: 300 - apart, id: 0 }, { x: 180, y: 300 + apart, id: 1 }]; };
    const pinch = async function (from, to) {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: fingers(from) });
      for (let i = 1; i <= 10; i++) {
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: fingers(from + (to - from) * i / 10) });
        await page.waitForTimeout(16);
      }
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      await page.waitForTimeout(200);
    };
    await pinch(40, 120);
    const zoomed = await page.evaluate(function () {
      return { scale: visualViewport.scale, app: document.getElementById('app').offsetHeight };
    });
    assert.ok(zoomed.scale > 1.5, JSON.stringify(zoomed));
    assert.strictEqual(zoomed.app, 640);
    await pinch(160, 20);
    assert.strictEqual(await page.evaluate(function () { return visualViewport.scale; }), 1);
    await closeByBack(page);
    assert.strictEqual(await page.evaluate(function () { return document.getElementById('app').offsetHeight; }), 640);
    await h.noProblems(page);
  });

  await step('PDF of a scan: its fax and its JPEG 2000 picture are drawn without WebAssembly; what the policy refuses in the worker is seen here', async function () {
    asked.length = 0;
    await openFile(page, await sendFile(page, { name: '扫描件.pdf', made: 'pdf_scan' }));
    await page.locator('.preview-page canvas').first().waitFor({ timeout: 30000 });
    const middles = await page.locator('.preview-page canvas').first().evaluate(function (canvas) {
      const ctx = canvas.getContext('2d');
      return [160, 420].map(function (x) {
        return Array.from(ctx.getImageData(Math.round(x / 595 * canvas.width), Math.round((842 - 200) / 842 * canvas.height), 1, 1).data.slice(0, 3));
      });
    });
    assert.deepStrictEqual(middles[0], [0, 0, 0], 'the fax');
    assert.ok(middles[1].every(function (value, i) { return Math.abs(value - [40, 60, 200][i]) <= 4; }), 'the JPEG 2000 picture: ' + middles[1]);
    for (const name of ['jbig2', 'openjpeg']) assert.ok(asked.indexOf('/static/vendor/' + name + '_nowasm_fallback.js') >= 0, asked.join(' '));
    assert.deepStrictEqual(asked.filter(function (p) { return /wasm$/.test(p); }), []);
    await h.noProblems(page);

    await page.workers()[0].evaluate(function () { return WebAssembly.compile(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0])).catch(function () {}); });
    await page.waitForTimeout(200);
    assert.ok(page.problems.length > 0 && page.problems.every(function (p) { return /CSP in a worker|Content Security Policy/.test(p); }), page.problems.join(' | '));
    page.problems.length = 0;
    await closeByBack(page);
  });

  await step('PDF with a password, a broken one, one that is gone: each says what it is', async function () {
    for (const file of [['锁着的.pdf', 'pdf_password', '这个 PDF 有密码，在这里打不开。可以下载后再看。'],
      ['坏的.pdf', 'pdf_broken', '这个文件在这里打不开。可以下载后再看。'],

      ['怪的.pdf', 'pdf_odd', '这个文件在这里打不开。可以下载后再看。']]) {
      await openFile(page, await sendFile(page, { name: file[0], made: file[1] }));
      assert.strictEqual(await page.locator('#preview-why').innerText(), file[2]);
      await closeByBack(page);
    }
    h.expectStatus(/404/);
    const link = await sendFile(page, { name: '没了的.pdf', made: 'pdf' });
    await link.evaluate(function (a) { a.setAttribute('href', a.getAttribute('href').replace('mockfile', 'nofile00')); });
    await page.locator('#messages a.file-link', { hasText: '没了的.pdf' }).click();
    await page.locator('#preview-failed').waitFor();
    assert.strictEqual(await page.locator('#preview-why').innerText(), '这个文件已经不在了，或者你不能再看它。');
    await closeByBack(page);
    await h.noProblems(page);
  });
  await context.close();
}


async function offline(browser) {
  const context = await h.phone(browser, PHONE);
  const page = await h.start(context);
  await h.openConv(page, CONV);
  const pdfLink = await sendFile(page, { name: '第51周周报.pdf', made: 'pdf' });
  const wordLink = await sendFile(page, { name: '第三季度小结.docx', made: 'docx' });
  const why = function () { return page.locator('#preview-why').innerText(); };

  await step('without a network: a PDF says so, whether pdf.js is there already or not, and opens once the network is back', async function () {
    h.expectStatus(/ERR_INTERNET_DISCONNECTED|ERR_NETWORK_CHANGED/);
    const asked = [];
    page.on('request', function (request) { asked.push(new URL(request.url()).pathname); });
    for (const loaded of [false, true]) {
      await context.setOffline(true);
      asked.length = 0;
      await openFile(page, pdfLink);
      assert.strictEqual(await why(), '网络不通，请稍后再试。', 'pdf.js loaded: ' + loaded);
      assert.strictEqual(asked.indexOf('/static/vendor/pdf.min.js') < 0, loaded, 'pdf.js was there already, or not');
      await closeByBack(page);
      await context.setOffline(false);
      await openFile(page, pdfLink);
      await page.locator('.preview-page canvas').first().waitFor({ timeout: 30000 });
      await closeByBack(page);
    }
    await h.noProblems(page);
  });

  await step('a part of Word\'s worker that cannot be fetched is the network\'s failure too, not the file\'s', async function () {
    h.expectStatus(/ERR_FAILED/);
    for (const part of ['**/vendor/mammoth.browser.min.js', '**/js/wordworker.js']) {
      await context.route(part, function (route) { return route.abort(); });
      await openFile(page, wordLink);
      assert.strictEqual(await why(), '网络不通，请稍后再试。', part);
      await closeByBack(page);
      await context.unroute(part);
    }
    page.problems = page.problems.filter(function (p) { return !/importScripts/.test(p); });
    await openFile(page, wordLink);
    assert.strictEqual(await page.locator('#preview-body h1').innerText(), '第三季度小结');
    await closeByBack(page);
    await h.noProblems(page);
  });
  await context.close();
}

async function word(browser) {
  const context = await h.phone(browser, PHONE);
  const page = await h.start(context);
  const workers = watchWorkers(page);
  await h.openConv(page, CONV);

  await step('Word: headings, a list, a table with its wide cell, a raised figure and the picture, and the line that says this is not the layout', async function () {
    await openFile(page, await sendFile(page, { name: '第三季度小结.docx', made: 'docx' }));
    const body = page.locator('#preview-body');
    await page.waitForFunction(function () { const img = document.querySelector('#preview-body img'); return img && img.complete; });
    const found = await body.evaluate(function (node) {
      const img = node.querySelector('img');
      return { simple: node.querySelector('.preview-simple').textContent, h1: node.querySelector('h1').textContent,
        h2: node.querySelectorAll('h2').length, sup: node.querySelector('sup').textContent, wide: node.querySelector('td[colspan="2"], th[colspan="2"]').textContent,
        rows: node.querySelectorAll('.table-wrap tr').length, list: node.querySelectorAll('ol > li').length,
        img: [img.naturalWidth, img.naturalHeight, img.alt, img.hasAttribute('title'), img.src.slice(0, 5)],
        link: [node.querySelector('a').href, node.querySelector('a').rel] };
    });
    assert.deepStrictEqual(found, { simple: '这里只显示内容，不是原来的版式。要看原样，请下载。', h1: '第三季度小结', h2: 2, sup: '5', wide: '用时（分）', rows: 3,
      list: 3, img: [240, 90, '每周用时的柱状图', false, 'blob:'], link: ['https://docs.example.test/q3', 'noopener noreferrer'] });
    assert.deepStrictEqual(workers.map(function (url) { return new URL(url).pathname; }), ['/static/js/wordworker.js']);
    await page.waitForTimeout(200);
    assert.strictEqual(page.workers().length, 0, 'the worker is done');
    await fits(page);
    await picture(page, '预览-5-Word');
    await closeByBack(page);
    await h.noProblems(page);
  });

  await step('Word: a javascript: link, a picture of another site, one no browser shows, markup in the text, rules of its own: nothing runs or loads', async function () {
    await openFile(page, await sendFile(page, { name: 'hostile.docx', made: 'docx_hostile' }));
    const found = await page.locator('#preview-body').evaluate(function (node) {
      return { bad: node.querySelectorAll('script, iframe, style, [onerror], [onclick], [style]').length, images: node.querySelectorAll('img').length,
        links: Array.prototype.map.call(node.querySelectorAll('a'), function (a) { return a.getAttribute('href'); }), text: node.textContent, ran: window.__ran };
    });
    assert.deepStrictEqual([found.bad, found.images, found.links, found.ran], [0, 1, ['https://docs.example.test/q3'], undefined]);
    for (const words of ['点我', '<script>window.__ran = 1</script>', 'window.__ran = 3', '最后一行。']) assert.ok(found.text.indexOf(words) > 0, words + ' in ' + found.text);
    assert.strictEqual(found.text.split('［有一张图在这里显示不了］').length - 1, 2);
    await closeByBack(page);
    await h.noProblems(page);
  });

  await step('Word: one that is none says so; one over 10 MB is not opened', async function () {
    await openFile(page, await sendFile(page, { name: '坏的.docx', made: 'binary' }));
    assert.strictEqual(await page.locator('#preview-why').innerText(), '这个文件在这里打不开。可以下载后再看。');
    await closeByBack(page);
    await openFile(page, await sendFile(page, { name: '大的.docx', size: 10 * 1024 * 1024 + 1 }));
    assert.strictEqual(await page.locator('#preview-why').innerText(), '文件太大，不在这里打开。可以下载后再看。');
    await closeByBack(page);
    await h.noProblems(page);
  });
  await context.close();
}

async function wide(browser) {
  const context = await h.desktop(browser);
  const page = await h.start(context);
  await h.openConv(page, CONV);
  await step('a wide window: the same with a mouse; the message enlarged opens its file too', async function () {
    await openFile(page, await sendFile(page, { name: 'retry_job.py', made: 'source' }));
    await fits(page);
    await page.locator('#preview-close').click();
    await page.locator(layer).waitFor({ state: 'hidden' });
    await openFile(page, await sendFile(page, { name: '周报.pdf', made: 'pdf' }));
    await page.locator('.preview-page canvas').first().waitFor({ timeout: 30000 });
    await fits(page);
    await page.keyboard.press('Escape');
    await page.locator(layer).waitFor({ state: 'hidden' });
    await sendFile(page, { name: 'retry_job.py', made: 'source' });
    await page.locator('#messages .msg-bot').last().locator('.msg-more').click();
    await page.locator('#msg-menu-enlarge').click();
    await openFile(page, page.locator('#reader-body a.file-link'));
    assert.match(await page.locator('#preview-body').innerText(), /^"""Retry a job/);
    await page.keyboard.press('Escape');
    await page.locator(layer).waitFor({ state: 'hidden' });
    assert.ok(await page.locator('#reader-layer').isVisible(), 'one layer at a time');
    await h.noProblems(page);
  });
  await context.close();
}


function listNumbers(page, selector) {
  return page.locator(selector).evaluateAll(function (all) { return all.map(function (ol) { return [ol.start, ol.children.length]; }); });
}

async function lists(browser) {
  const context = await h.phone(browser, PHONE);
  const page = await h.start(context);
  await h.openConv(page, CONV);
  const source = '3. 三\n4. 四\n\n中间一段话。\n\n5. 五\n6. 六\n7. 七';
  await step('a numbered list begins at its own number, in a message and in a Markdown file; the sanitizer lets through a number, on a list, and no more', async function () {
    await mock('/__mock/say', { conversation: 4, content: source });
    const message = page.locator('#messages .msg-bot', { hasText: '中间一段话' });
    await message.waitFor();
    assert.deepStrictEqual(await listNumbers(page, '#messages .msg-bot:last-child .body ol'), [[3, 2], [5, 3]]);
    await openFile(page, await sendFile(page, { name: '清单.md', text: source }));
    assert.deepStrictEqual(await listNumbers(page, '#preview-body ol'), [[3, 2], [5, 3]]);
    await closeByBack(page);
    const out = await page.evaluate(async function () {
      const mod = await import('/static/js/sanitize.js');
      return ['<ol start="3"><li>a</li></ol>', '<ol start="javascript:1"><li>a</li></ol>', '<ol start="https://example.test/"><li>a</li></ol>',
        '<ol start="-3"><li>a</li></ol>', '<ol start="3 x"><li>a</li></ol>', '<ol start=""><li>a</li></ol>', '<p start="3">a</p>', '<ul start="3"><li>a</li></ul>',
        '<ol type="i" reversed compact><li>a</li></ol>'].map(function (html) {
        return ['sanitizeToFragment', 'sanitizeDocument'].map(function (name) {
          const box = document.createElement('div');
          box.appendChild(mod[name](html));
          return box.innerHTML;
        });
      });
    });
    const bare = '<ol><li>a</li></ol>';
    ['<ol start="3"><li>a</li></ol>', bare, bare, bare, bare, bare, '<p>a</p>', '<ul><li>a</li></ul>', bare].forEach(function (wanted, i) {
      assert.deepStrictEqual(out[i], [wanted, wanted], 'probe ' + i);
    });
    await h.noProblems(page);
  });
  await context.close();
}


async function keyboard(browser) {
  const context = await h.desktop(browser);
  const page = await h.start(context);
  await h.openConv(page, CONV);
  await step('a file opened with the keyboard: the focus is in the layer, and on the link again when it closes', async function () {
    const link = await sendFile(page, { name: 'retry_job.py', made: 'source' });
    const close = [function () { return page.keyboard.press('Escape'); }, function () { return page.locator('#preview-close').click(); },
      function () { return page.goBack(); }];
    for (const act of close) {
      await link.focus();
      await page.keyboard.press('Enter');
      await page.locator('#preview-body pre').waitFor();
      assert.ok(await page.evaluate(function () { return document.getElementById('preview-layer').contains(document.activeElement); }));
      await act();
      await page.locator(layer).waitFor({ state: 'hidden' });
      assert.ok(await link.evaluate(function (a) { return document.activeElement === a; }), 'on the link again');
    }

    await link.focus();
    await page.keyboard.press('Enter');
    await page.locator('#preview-body pre').waitFor();
    await link.evaluate(function (a) { a.remove(); });
    await page.keyboard.press('Escape');
    await page.locator(layer).waitFor({ state: 'hidden' });
    await h.noProblems(page);
  });
  await context.close();
}

async function main() {
  if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
  const server = await h.startMock();
  h.setBase('http://127.0.0.1:' + server.port);
  const env = Object.assign({}, process.env);
  if (h.BROWSER_LIBS) env.LD_LIBRARY_PATH = h.BROWSER_LIBS;
  let browser = null;
  try {
    browser = await h.chromium.launch({ channel: 'chromium', env: env });
    console.log('Chromium ' + browser.version() + ', mock on port ' + server.port);
    await text(browser);
    await markdown(browser);
    await pdf(browser);
    await offline(browser);
    await word(browser);
    await wide(browser);
    await keyboard(browser);
    await lists(browser);
  } finally {
    if (browser) await browser.close();
    server.child.kill('SIGTERM');
  }
  const failed = h.results.filter(function (r) { return !r.ok; });
  console.log('\n' + (h.results.length - failed.length) + ' passed, ' + failed.length + ' failed');
  process.exitCode = failed.length ? 1 : 0;
}

main().catch(function (err) {
  console.error(err);
  process.exitCode = 1;
});
