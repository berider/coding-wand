
import test from 'node:test';
import assert from 'node:assert/strict';
import { filePicks, filesLine, isAbsolute, formatSize, storedContent, uploadOf } from '../../zcb_console/static/js/files.js';
import { goesWhole } from '../../zcb_console/static/js/api.js';

test('a size reads in three figures at most', () => {
  const cases = [[0, '0 B'], [1, '1 B'], [812, '812 B'], [1023, '1023 B'], [1024, '1 KB'], [3482, '3.4 KB'], [12288, '12 KB'],
    [204800, '200 KB'], [1048575, '1 MB'], [1258291, '1.2 MB'], [52428800, '50 MB'], [2469606195, '2.3 GB'],
    [5e12, '4657 GB']];
  for (const [bytes, text] of cases) assert.equal(formatSize(bytes), text, String(bytes));
  for (const junk of [undefined, null, NaN, -5, '12', Infinity]) assert.equal(formatSize(junk), '0 B');
});

test('a message with attachments is shown as the service stores it: the text, then a link line per upload', () => {
  const uploads = [{ name: 'a b.txt', url: '/user_uploads/2/ab/xyzxyzxyzxyzxyzxyz/a%20b.txt' }, { name: '图.png', url: '/user_uploads/2/cd/qrsqrsqrsqrsqrsqrs/%E5%9B%BE.png' }];
  assert.equal(storedContent('看这两个  \n', uploads),
    '看这两个\n[a b.txt](/user_uploads/2/ab/xyzxyzxyzxyzxyzxyz/a%20b.txt)\n[图.png](/user_uploads/2/cd/qrsqrsqrsqrsqrsqrs/%E5%9B%BE.png)');
  assert.equal(storedContent('', uploads.slice(0, 1)), '[a b.txt](/user_uploads/2/ab/xyzxyzxyzxyzxyzxyz/a%20b.txt)');
  assert.equal(storedContent('  只有字', []), '  只有字');
  assert.equal(storedContent('只有字', undefined), '只有字');
});

test('a link finds its upload among the message\'s, however the name is written', () => {
  const uploads = [{ id: 7, name: '报告 v2.pdf', size: 20480, type: 'application/octet-stream', url: '/user_uploads/2/ab/xyzxyzxyzxyzxyzxyz/%E6%8A%A5%E5%91%8A%20v2.pdf' }];
  assert.equal(uploadOf('/user_uploads/2/ab/xyzxyzxyzxyzxyzxyz/%E6%8A%A5%E5%91%8A%20v2.pdf', uploads).id, 7);
  assert.equal(uploadOf('/user_uploads/2/ab/xyzxyzxyzxyzxyzxyz/报告 v2.pdf?download=1', uploads).id, 7);
  assert.equal(uploadOf('/user_uploads/2/ab/another/x.pdf', uploads), null);
  assert.equal(uploadOf('/user_uploads/2/ab/%E0%A4%A', uploads), null, 'a path that does not decode');
  for (const junk of [undefined, null, 'no list', [null, {}, { url: 5 }]]) assert.equal(uploadOf('/user_uploads/2/ab/x/y', junk), null);
});

test('a file that fits in one part goes whole; the part size is the server\'s, within the module\'s bounds', () => {
  const KB = 1024;
  assert.equal(goesWhole(0, 256 * KB), true, 'an empty file: the resumable route wants a byte');
  assert.equal(goesWhole(256 * KB, 256 * KB), true);
  assert.equal(goesWhole(256 * KB + 1, 256 * KB), false);
  assert.equal(goesWhole(100 * KB, 64 * KB), false);
  assert.equal(goesWhole(40 * KB, 1), true, 'a nonsense part size is the default (256 KB)');
  assert.equal(goesWhole(5000 * KB, 1e9), false, 'the largest part is 4 MB');
});

test('the files to choose from: a name, its folder as seen from the conversation, narrowed by what is typed', () => {
  const cwd = '/srv/work/garden';
  const paths = ['/srv/work/garden/plans/2026/图表_3月.png', '/srv/work/garden/README.md', '/srv/work/gardens/a.md', '/tmp.txt'];
  assert.deepEqual(filePicks(paths, cwd, '', 20), [
    { path: paths[0], name: '图表_3月.png', folder: 'plans/2026' },
    { path: paths[1], name: 'README.md', folder: 'garden' },
    { path: paths[2], name: 'a.md', folder: '/srv/work/gardens' },
    { path: paths[3], name: 'tmp.txt', folder: '/' },
  ]);
  const named = (text, most = 20) => filePicks(paths, cwd, text, most).map((pick) => pick.name);
  assert.deepEqual(named(' 图表 '), ['图表_3月.png']);
  assert.deepEqual(named('readme'), ['README.md'], 'any case');
  assert.deepEqual(named('png 2026'), ['图表_3月.png'], 'every word, in any order, the folder too');
  assert.deepEqual(named('nothing'), []);
  assert.deepEqual(named('work'), ['a.md'], 'only what a row shows: not the directory they all are in');
  assert.deepEqual(named('garden'), ['README.md', 'a.md'], 'that directory\'s own name, where a row shows it');
  assert.deepEqual(named('2026/图表'), ['图表_3月.png'], 'the folder and the name, as one reads them');
  assert.deepEqual(named('', 2), ['图表_3月.png', 'README.md']);
  assert.deepEqual(named('a.md', 1), ['a.md'], 'what is typed looks through all of them, not the first few');
  assert.deepEqual(filePicks(['C:\\code\\site\\out\\a.md', 'C:\\code\\site\\b.md'], 'C:\\code\\site', '', 20)
    .map((pick) => [pick.name, pick.folder]), [['a.md', 'out'], ['b.md', 'site']]);
  assert.deepEqual(filePicks(['/a/b.md'], null, undefined, 20), [{ path: '/a/b.md', name: 'b.md', folder: '/a' }]);
});

test('a whole path is told from a few letters, on either kind of machine', () => {
  for (const text of ['/srv/a.md', '/', 'C:\\a.md', 'd:/a.md']) assert.equal(isAbsolute(text), true, text);
  for (const text of ['', 'a.md', 'docs/a.md', 'C:', '总表', './a', '12:30/x']) assert.equal(isAbsolute(text), false, text);
});

test('the line of new files is the last paragraph whose code words begin with the names, whatever it says', () => {
  assert.equal(filesLine([['a.md'], [], ['a.md', 'b.md'], ['x']], ['a.md', 'b.md']), 2);
  assert.equal(filesLine([['a.md'], ['a.md', 'opus-5']], ['a.md']), 1, 'a note may follow in the same paragraph');
  assert.equal(filesLine([['b.md', 'a.md'], ['a.md']], ['a.md', 'b.md']), -1, 'another order, or not all of them');
  assert.equal(filesLine([['README.md', 'README.md']], ['README.md', 'README.md']), 0, 'two files of one name, in their order');
  assert.equal(filesLine([['a.md'], []], []), -1, 'no names: nothing is marked');
});
