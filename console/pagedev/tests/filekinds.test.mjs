
import test from 'node:test';
import assert from 'node:assert/strict';
import { LARGEST, decodeText, previewKind } from '../../zcb_console/static/js/filekinds.js';

test('the kind of a file is told by its name\'s ending, whatever its case', () => {
  for (const name of ['说明.txt', 'run.LOG', 'data.csv', 'a.b.py', 'x.ts', 'x.json', 'c.yaml', 'c.yml', 'c.toml', 'c.ini', 's.sh', 'm.c', 'm.h',
    'm.cpp', 'M.java', 'm.go', 'm.rs', 'm.rb', 'm.php', 'q.sql', 's.css', 'f.xml', 'page.html', 'fix.patch', 'Makefile', 'README', 'gitignore']) {
    assert.equal(previewKind(name), 'text', name);
  }
  for (const name of ['README.md', '周报.Markdown']) assert.equal(previewKind(name), 'markdown', name);
  assert.equal(previewKind('报告.PDF'), 'pdf');
  assert.equal(previewKind('小结.docx'), 'word');

  for (const name of ['图.png', '图.svg', '话.ogg', 'a.zip', 'a.exe', 'a.apk', 'a.xlsx', 'a.pptx', 'a.ppt', 'a.doc', 'a.', '', undefined, null]) {
    assert.equal(previewKind(name), '', String(name));
  }
});

test('the largest file opened in the page: 1 MB of text, 10 MB of Word', () => {
  assert.equal(LARGEST.text, 1048576);
  assert.equal(LARGEST.markdown, 1048576);
  assert.equal(LARGEST.word, 10485760);
  assert.equal(LARGEST.pdf, undefined, 'a PDF has no limit');
});

test('bytes become text as UTF-8, else as GB18030; a mark at the start decides; what has zero bytes is no text', () => {
  const utf8 = (text) => new TextEncoder().encode(text);
  assert.equal(decodeText(utf8('会议 ok\n二')), '会议 ok\n二');
  assert.equal(decodeText(new Uint8Array([0xef, 0xbb, 0xbf, 0x61])), 'a', 'the mark itself is not shown');
  assert.equal(decodeText(new Uint8Array([0xc4, 0xe3, 0xba, 0xc3, 0x0d, 0x0a, 0x31])), '你好\n1', 'GB18030, Windows\' line ends');
  assert.equal(decodeText(new Uint8Array([0xff, 0xfe, 0x60, 0x4f, 0x7d, 0x59])), '你好', 'UTF-16 as Notepad writes it');
  assert.equal(decodeText(new Uint8Array([0xfe, 0xff, 0x4f, 0x60, 0x59, 0x7d])), '你好');
  assert.equal(decodeText(new Uint8Array([0x7f, 0x45, 0x4c, 0x46, 0, 1])), null, 'a program');

  assert.equal(decodeText(new Uint8Array([...utf8('好'), 0xff, 0x61])), '好\ufffda');
  assert.equal(decodeText(utf8('plain ASCII, 100%\n')), 'plain ASCII, 100%\n');
  assert.equal(decodeText(new Uint8Array()), '');
});


const codes = new Map();
for (let a = 0xa1; a < 0xff; a++) {
  for (let b = 0xa1; b < 0xff; b++) codes.set(new TextDecoder('gb18030').decode(new Uint8Array([a, b])), [a, b]);
}
const gb = (text) => new Uint8Array([...text].flatMap((c) => (c < '\x80' ? [c.charCodeAt(0)] : codes.get(c))));

const LOG = '02:10 同步开始，第一批共三万行。\n02:16 写入完成，校验通过，用时六分钟。\n';

test('UTF-8 cut at any length is the same text up to there, a cut character one mark; so is GB18030', () => {
  const whole = new TextEncoder().encode(LOG);
  for (const source of [LOG, '同步开始，第一批共三万行。']) {
    const bytes = new TextEncoder().encode(source);
    for (let n = 0; n <= bytes.length; n++) {
      const text = decodeText(bytes.slice(0, n));
      const kept = text.replace(/\ufffd$/, '');
      assert.ok(source.startsWith(kept), n + ': ' + text);
      assert.ok(new TextEncoder().encode(kept).length > n - 3, n + ': nothing but the cut character is missing');
    }
  }
  const windows = gb(LOG);
  for (let n = 40; n <= windows.length; n++) {
    assert.ok(LOG.startsWith(decodeText(windows.slice(0, n)).replace(/\ufffd$/, '')), 'GB18030 cut at ' + n);
  }

  for (const n of [7, 8]) assert.equal(decodeText(whole.slice(n)).replace(/^\ufffd+/, ''), LOG.slice(7));
});

test('GB18030 is known with Chinese only, and with a few Chinese words in English; one stray byte does not make UTF-8 into it', () => {
  for (const text of ['会议记录，时间是周三下午，地点在三号会议室。', '错误', 'build failed after 3 tries: 文件不存在 (code 2), see the log for details\n'.repeat(3)]) {
    assert.equal(decodeText(gb(text)), text);
  }
  const whole = new TextEncoder().encode(LOG);
  const at = new TextEncoder().encode('02:10 同步').length;
  for (const stray of [0xff, 0x80, 0xb0, 0xc4, 0xe4]) {
    assert.equal(decodeText(new Uint8Array([...whole.slice(0, at), stray, ...whole.slice(at)])), LOG.replace('同步', '同步\ufffd'), stray.toString(16));
  }
});
