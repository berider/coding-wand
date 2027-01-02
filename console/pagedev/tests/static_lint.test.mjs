



import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const STATIC = join(HERE, '..', '..', 'zcb_console', 'static');
const read = (rel) => readFileSync(join(STATIC, rel), 'utf8');
const moduleJs = readdirSync(join(STATIC, 'js')).filter((f) => f.endsWith('.js')).map((f) => 'js/' + f);
const ownJs = moduleJs.concat(['sw.js']);
const vendorFiles = readdirSync(join(STATIC, 'vendor')).filter((f) => f !== 'cmaps');
const cmaps = readdirSync(join(STATIC, 'vendor', 'cmaps'));
const vendored = vendorFiles.filter((f) => !/^LICENSE-|\.md$/.test(f));

const onDemand = ['jbig2_nowasm_fallback.js', 'mammoth.browser.min.js', 'openjpeg_nowasm_fallback.js', 'pdf.min.js', 'pdf.worker.min.js'];
const icons = readdirSync(join(STATIC, 'icons'));


function codeOnly(source) {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:\\])\/\/.*$/gm, '$1')
    .replace(/'(?:\\.|[^'\\\n])*'/g, "''")
    .replace(/"(?:\\.|[^"\\\n])*"/g, '""');
}

test('index.html: no inline script, handlers, styles or other hosts', () => {
  const html = read('index.html');
  const scripts = html.match(/<script\b[^>]*>/gi) || [];
  assert.ok(scripts.length >= 2);
  for (const tag of scripts) assert.match(tag, /\bsrc="\/static\//, tag);
  assert.doesNotMatch(html, /<script\b[^>]*>[^<\s]/i, 'inline script body');
  assert.doesNotMatch(html, /\son[a-z]+\s*=/i, 'inline event handler');
  assert.doesNotMatch(html, /\sstyle\s*=/i, 'style attribute');
  assert.doesNotMatch(html, /<style\b/i, 'style element');
  assert.doesNotMatch(html, /(?:src|href)\s*=\s*"(?:https?:)?\/\//i, 'resource from another host');

  assert.ok(html.indexOf('<script defer src="/static/vendor/katex.min.js">') < html.indexOf('<script type="module"'));
});

test('own JavaScript: no eval, no HTML string sinks, no style attributes', () => {
  for (const file of ownJs) {
    const code = codeOnly(read(file));
    assert.doesNotMatch(code, /\beval\s*\(|new\s+Function\s*\(|setTimeout\s*\(\s*['"]/, file + ': eval-like');
    assert.doesNotMatch(code, /\.(?:innerHTML|outerHTML)\s*=|insertAdjacentHTML|document\.write|createContextualFragment/, file + ': HTML sink');
    assert.doesNotMatch(read(file), /setAttribute\(\s*['"]style['"]/, file + ': style attribute');
    assert.doesNotMatch(read(file), /\bon[a-z]+\s*=\s*['"]/, file + ': handler in a string');

    assert.doesNotMatch(read(file), /\(\?<[=!]/, file + ': a regular expression with a lookbehind');
  }
});

test('untrusted text reaches the DOM through the sanitiser or as text: only sanitize.js builds nodes from a string', () => {
  for (const file of moduleJs) {
    const code = codeOnly(read(file));
    assert.doesNotMatch(code, /DOMParser|\.setHTML\(|\.srcdoc\b/, file);
    if (file !== 'js/sanitize.js') assert.doesNotMatch(code, /purify\b|\.sanitize\(/, file + ' calls the sanitiser directly');
  }

  assert.match(read('js/render.js'), /sanitizeToFragment\(renderMarkdown\(content\)\)/);
  for (const file of moduleJs.filter((f) => f !== 'js/render.js')) {
    const code = codeOnly(read(file));
    if (file !== 'js/markdown.js') assert.doesNotMatch(code, /renderMarkdown\(/, file + ' renders Markdown itself');
    if (file !== 'js/sanitize.js') assert.doesNotMatch(code, /sanitize(?:ToFragment|Document)\(/, file + ' sanitises by itself');
  }
});

test('nothing from another origin: no off-site URL in the page\'s own files', () => {
  const files = ownJs.concat(['index.html', 'app.css', 'manifest.webmanifest']);
  for (const file of files) {
    const source = read(file).replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:\\])\/\/.*$/gm, '$1')

      .replace(/"http:\/\/www\.w3\.org\/2000\/svg"/g, '""');
    assert.doesNotMatch(source, /(?<!\\)\/\/[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}/i, file + ': off-site URL');
  }
  assert.doesNotMatch(read('app.css'), /url\(\s*['"]?(?:https?:)?\/\//, 'CSS resource from another host');
  assert.doesNotMatch(read('app.css'), /@import/, 'CSS import');
});

test('every vendored file is listed in VENDORED.md with its hash, and its licence is there', () => {
  const doc = read('vendor/VENDORED.md');
  assert.deepEqual(vendored.sort(), ['katex.min.js', 'markdown-it.esm.min.js', 'noto-sans-math.woff2', 'purify.es.js', ...onDemand].sort());
  for (const name of vendored) {
    const sum = createHash('sha256').update(readFileSync(join(STATIC, 'vendor', name))).digest('hex');
    const row = doc.split('\n').find((line) => line.indexOf('| `' + name + '`') === 0);
    assert.ok(row, name + ' listed');
    assert.ok(row.indexOf(sum) >= 0, name + ' hash');
    const licence = /\(`(LICENSE-[^`]+)`\)/.exec(row);
    assert.ok(licence && vendorFiles.includes(licence[1]), name + ' licence file');
  }
  assert.ok(cmaps.length > 0);
  for (const name of cmaps) {
    const sum = createHash('sha256').update(readFileSync(join(STATIC, 'vendor', 'cmaps', name))).digest('hex');
    assert.match(name, /\.bcmap$/);
    assert.ok(doc.includes('| `cmaps/' + name + '` | `' + sum + '` |'), 'cmaps/' + name);
  }
  for (const file of vendorFiles.filter((f) => f.startsWith('LICENSE-'))) assert.ok(doc.includes('`' + file + '`'), file + ' named');

  for (const name of ['mdurl', 'linkify-it', 'uc.micro', 'punycode.js', 'entities',

    'base64-js', 'buffer', 'dingbat-to-unicode', 'ieee754', 'immediate', 'isarray', 'jszip', 'lie', 'lop', 'option', 'pako', 'process',
    'set-immediate-shim', 'underscore', 'xmlbuilder', 'xmldom']) {
    assert.ok(vendorFiles.includes('LICENSE-' + name + '.txt'), name + ' licence file');
  }

  const used = new Set();
  for (const file of moduleJs.concat(['index.html', 'app.css'])) {
    for (const m of read(file).matchAll(/vendor\/([\w.-]+\.(?:js|woff2))/g)) used.add(m[1]);
  }

  for (const m of read('vendor/pdf.worker.min.js').matchAll(/"(\w+_nowasm_fallback\.js)"/g)) used.add(m[1]);
  assert.deepEqual([...used].sort(), vendored.slice().sort());
});

test('every module a module imports exists', () => {
  for (const file of moduleJs) {
    for (const m of read(file).matchAll(/from '(\.\.?\/[^']+)'/g)) {
      assert.ok(existsSync(join(STATIC, 'js', m[1])), file + ' imports ' + m[1]);
    }
  }
});

test('the service worker keeps the shell, all of it, and nothing else', () => {
  const sw = read('sw.js');
  const list = sw.slice(sw.indexOf('const SHELL'), sw.indexOf('];', sw.indexOf('const SHELL')));
  const paths = (list.match(/'([^']+)'/g) || []).map((s) => s.slice(1, -1));
  for (const file of onDemand) assert.ok(paths.indexOf('/static/vendor/' + file) < 0, 'not kept: ' + file);

  for (const file of moduleJs) assert.doesNotMatch(read(file), /^import [^;]*(?:pdf\.min|mammoth)/m, file);
  const wanted = moduleJs.concat(vendored.filter((f) => !onDemand.includes(f)).map((f) => 'vendor/' + f), ['app.css'],
    icons.map((f) => 'icons/' + f));
  for (const file of wanted) assert.ok(paths.indexOf('/static/' + file) >= 0, 'shell lists ' + file);
  for (const p of paths) {
    assert.doesNotMatch(p, /^\/(c|auth|user_uploads)(\/|$)/, 'never ' + p);
    if (p.startsWith('/static/')) assert.ok(existsSync(join(STATIC, p.slice('/static/'.length))), p + ' exists');
  }
  assert.equal(new Set(paths).size, paths.length, 'nothing twice');

  assert.match(sw, /if \(request\.mode === 'navigate'\) return url\.pathname === '\/' \? '\/' : null;/);
  assert.match(sw, /return SHELL\.indexOf\(url\.pathname\) >= 0/);
  assert.match(sw, /if \(!key\) return;/);
  assert.match(sw, /const CACHE = 'console-shell-' \+ VERSION;/, 'the cache is named by the version');
  assert.match(sw, /skipWaiting\(\)/);
  assert.match(sw, /clients\.claim\(\)/);
  assert.match(sw, /caches\.delete/);
});






test('the service worker\'s version goes with its list', () => {
  const sw = read('sw.js');
  const version = /const VERSION = '([^']+)';/.exec(sw)[1];
  const list = sw.slice(sw.indexOf('const SHELL'), sw.indexOf('];', sw.indexOf('const SHELL')));
  const paths = (list.match(/'([^']+)'/g) || []).map((s) => s.slice(1, -1)).sort();
  const sum = createHash('sha256').update(paths.join('\n')).digest('hex').slice(0, 8);
  const shape = /^v(\d+)-([0-9a-f]{8})$/.exec(version);
  assert.ok(shape, 'VERSION is v<N>-<8 hex>: ' + version);
  assert.equal(shape[2], sum, 'the shell list changed: set VERSION in sw.js to v' + (Number(shape[1]) + 1) + '-' + sum);
});


function pngSize(src) {
  const png = readFileSync(join(STATIC, src.replace(/^\/static\//, '')));
  assert.equal(png.slice(1, 4).toString(), 'PNG', src);
  return [png.readUInt32BE(16), png.readUInt32BE(20)];
}

test('the manifest, the name and the icons', () => {
  const manifest = JSON.parse(read('manifest.webmanifest'));
  const name = /appName: '([^']+)'/.exec(read('js/texts.js'))[1];
  assert.equal(name, '我的魔杖');
  assert.equal(manifest.name, name);
  assert.match(read('index.html'), new RegExp('<title>' + name + '</title>'));
  assert.equal(manifest.start_url, '/');
  assert.equal(manifest.scope, '/');
  assert.equal(manifest.display, 'standalone');
  const purposes = manifest.icons.map((icon) => icon.purpose);
  assert.ok(purposes.includes('any') && purposes.includes('maskable'));
  for (const icon of manifest.icons) {
    assert.deepEqual(pngSize(icon.src), icon.sizes.split('x').map(Number), icon.src);
  }
  assert.ok(manifest.icons.some((icon) => icon.sizes === '192x192') && manifest.icons.some((icon) => icon.sizes === '512x512'));
  const html = read('index.html');
  const links = html.match(/<link\b[^>]*rel="(?:icon|apple-touch-icon)"[^>]*>/g) || [];
  assert.ok(links.length >= 2, 'favicon and apple-touch-icon');
  assert.ok(links.some((tag) => tag.includes('sizes="32x32"')), 'the tab has its own small picture');
  for (const tag of links) {
    const src = /href="([^"]+)"/.exec(tag)[1];
    assert.ok(existsSync(join(STATIC, src.replace(/^\/static\//, ''))), src);
    const sizes = /sizes="(\d+)x(\d+)"/.exec(tag);
    if (sizes) assert.deepEqual(pngSize(src), [Number(sizes[1]), Number(sizes[2])], src);
  }
});

test('the page\'s texts live in one module', () => {
  const CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/;
  for (const file of ownJs.filter((f) => f !== 'js/texts.js')) {
    const lines = read(file).split('\n');
    const hit = lines.findIndex((line) => CJK.test(line));
    assert.equal(hit, -1, file + ' line ' + (hit + 1) + ' has Chinese text; it belongs in texts.js');
  }
  const html = read('index.html').replace(/<title>[^<]*<\/title>/, '');
  assert.doesNotMatch(html, CJK, 'index.html carries keys (data-t), not texts');
  assert.doesNotMatch(read('app.css'), CJK, 'app.css');
});

test('the wide layout starts at the same width in the stylesheet and in the script', () => {
  const query = /WIDE_QUERY = '\(min-width: (\d+)px\)'/.exec(read('js/config.js'))[1];
  const css = read('app.css');
  assert.ok(css.includes('@media (min-width: ' + query + 'px)'), 'app.css has the same breakpoint');
  assert.ok(css.includes('@media (max-width: ' + (Number(query) - 0.02) + 'px)'), 'and the phone-only rules end just below it');
});

test('colours follow the system\'s light or dark', () => {
  const css = read('app.css');
  assert.match(css, /@media \(prefers-color-scheme: dark\)/);
  assert.match(css, /color-scheme: light dark;/);
  const html = read('index.html');
  assert.match(html, /<meta name="theme-color" content="#[0-9a-f]{6}" media="\(prefers-color-scheme: light\)">/);
  assert.match(html, /<meta name="theme-color" content="#[0-9a-f]{6}" media="\(prefers-color-scheme: dark\)">/);
});

test('the mock serves a strict Content-Security-Policy and the headers the design lists', () => {
  const mock = readFileSync(join(HERE, '..', 'mock_server.py'), 'utf8');
  const csp = /CSP = \(([\s\S]*?)\)\n/.exec(mock)[1].match(/"([^"]*)"/g).map((s) => s.slice(1, -1)).join('');
  assert.match(csp, /default-src 'self'/);
  assert.match(csp, /script-src 'self'(;|$)/);
  assert.match(csp, /style-src 'self'(;|$)/);
  assert.match(csp, /frame-ancestors 'none'/);
  assert.doesNotMatch(csp, /unsafe-inline|unsafe-eval|https?:|\*/);

  const server = readFileSync(join(HERE, '..', '..', 'zcb_console', 'server.py'), 'utf8');
  const real = /PAGE_CSP = \(([\s\S]*?)\)\n/.exec(server)[1].match(/"([^"]*)"/g).map((s) => s.slice(1, -1)).join('');
  assert.equal(csp, real);
  for (const header of ['X-Content-Type-Options', 'Referrer-Policy', 'X-Frame-Options', 'Content-Security-Policy']) {
    assert.ok(mock.includes('self.send_header("' + header + '"'), header);
  }
});



test('every module of the page parses as a module', () => {
  for (const file of moduleJs) {
    const done = spawnSync(process.execPath, ['--input-type=module', '--check'], { input: read(file), encoding: 'utf8' });
    assert.equal(done.status, 0, file + ': ' + (done.stderr || '').split('\n').filter((l) => /Error/.test(l)).join(' '));
  }
});
