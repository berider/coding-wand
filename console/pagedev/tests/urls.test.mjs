
import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyUrl, isImagePath, uploadName } from '../../zcb_console/static/js/urls.js';

const ORIGIN = 'https://console.example.test';

test('upload paths on this origin, external http(s) links', () => {
  assert.deepEqual(classifyUrl('/user_uploads/2/ab/x/a.png', ORIGIN), { kind: 'upload', url: '/user_uploads/2/ab/x/a.png' });
  assert.deepEqual(classifyUrl('https://console.example.test/user_uploads/2/ab/x/a.pdf', ORIGIN),
    { kind: 'upload', url: '/user_uploads/2/ab/x/a.pdf' });
  assert.equal(classifyUrl('/user_uploads/2/ab/x/a.png?x=1#y', ORIGIN).url, '/user_uploads/2/ab/x/a.png');
  assert.equal(classifyUrl('https://example.test/a', ORIGIN).kind, 'external');
  assert.equal(classifyUrl('HTTP://example.test/a', ORIGIN).kind, 'external');
  assert.equal(classifyUrl('https://other.example.test/user_uploads/2/a.png', ORIGIN).kind, 'external');
});

test('everything else is refused', () => {
  const refused = [
    'javascript:alert(1)', ' JaVaScRiPt:alert(1)', 'java\nscript:alert(1)', 'data:text/html,<b>x</b>',
    'data:image/png;base64,AAAA', 'vbscript:x', 'file:///etc/hosts', 'mailto:someone@example.test',
    '//example.test/x', '/\\example.test/x', '\\\\example.test/x', '/c/stop', '/auth/', 'user_uploads/2/a.png',
    '/user_uploads/../c/stop', '/user_uploads/%2e%2e/c/stop', '#top', '', '   ', null, undefined, 42,
  ];
  for (const value of refused) assert.equal(classifyUrl(value, ORIGIN), null, String(value));
});

test('file names and image paths', () => {
  assert.equal(uploadName('/user_uploads/2/ab/x/%E6%8A%A5%E5%91%8A.pdf'), '报告.pdf');
  assert.equal(uploadName('/user_uploads/2/ab/x/%E6%8A%A5.pdf%'), '%E6%8A%A5.pdf%', 'a broken escape stays as written');
  assert.equal(isImagePath('/user_uploads/2/ab/x/a.PNG'), true);
  assert.equal(isImagePath('/user_uploads/2/ab/x/a.png?x=1'), true);
  assert.equal(isImagePath('/user_uploads/2/ab/x/a.svg'), false);
  assert.equal(isImagePath('/user_uploads/2/ab/x/a.png.html'), false);
});
