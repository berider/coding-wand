
import test from 'node:test';
import assert from 'node:assert/strict';
import { dirName, isNotices, mergeList, sortConversations, matchesSearch, visibleConversations, groupWorkers, workerOf, workerPlace } from '../../zcb_console/static/js/convs.js';

const conv = (id, title, cwd, last_ts, extra) => Object.assign({ id, title, cwd, last_ts, archived: false }, extra || {});
const LIST = [
  conv(1, 'Refactor the uploads', '/srv/projects/harbor-api', 300),
  conv(2, 'Night job timeout', '/srv/projects/night-jobs', 500),
  conv(3, 'Weekly numbers', '/srv/projects/weekly-report', 400),
  conv(4, 'Old one', '/srv/projects/harbor-api', 100, { archived: true }),
  conv(5, 'No directory', null, 300),
];
const ids = (list) => list.map((c) => c.id);

test('the directory\'s last part', () => {
  assert.equal(dirName('/srv/projects/harbor-api'), 'harbor-api');
  assert.equal(dirName('/srv/projects/harbor-api/'), 'harbor-api');
  assert.equal(dirName('C:\\work\\demo'), 'demo');
  assert.equal(dirName('/'), '/');
  assert.equal(dirName(''), '');
  assert.equal(dirName(null), '');
  assert.equal(dirName(undefined), '');
});

test('latest activity first; the same moment: the newer conversation first', () => {
  assert.deepEqual(ids(sortConversations(LIST)), [2, 3, 5, 1, 4]);
  assert.deepEqual(ids(LIST), [1, 2, 3, 4, 5], 'the given list is left alone');
});

test('the search matches the title and the directory, every word, any case', () => {
  assert.equal(matchesSearch(LIST[0], ''), true);
  assert.equal(matchesSearch(LIST[0], '   '), true);
  assert.equal(matchesSearch(LIST[0], 'UPLOADS'), true);
  assert.equal(matchesSearch(LIST[0], 'harbor'), true, 'the directory');
  assert.equal(matchesSearch(LIST[0], 'refactor harbor'), true, 'one word in each');
  assert.equal(matchesSearch(LIST[0], 'refactor night'), false, 'every word must be there');
  assert.equal(matchesSearch(LIST[4], 'directory'), true, 'no directory is no error');
  assert.equal(matchesSearch(LIST[4], 'srv'), false);
});

test('what the list shows: not archived, matching, in order', () => {
  assert.deepEqual(ids(visibleConversations(LIST, '')), [2, 3, 5, 1]);
  assert.deepEqual(ids(visibleConversations(LIST, 'harbor')), [1], 'the archived one stays out');
  assert.deepEqual(ids(visibleConversations(LIST, 'projects')), [2, 3, 1]);
  assert.deepEqual(ids(visibleConversations(LIST, 'nothing like it')), []);
});

test('the notices are the one conversation without a backend', () => {
  assert.equal(isNotices({ id: 11, title: '通知', backend: null, cwd: null }), true);
  assert.equal(isNotices({ id: 1, backend: 'claude' }), false);

  assert.equal(isNotices({ id: 2, backend: 'newcli' }), false);
  assert.equal(isNotices({ id: 3 }), false);
  assert.equal(isNotices(undefined), false);
});

test('a list that was asked for before an event came in does not undo the event', () => {
  const current = new Map([[1, conv(1, 'A', '/a', 100, { busy: true })], [2, conv(2, 'B', '/b', 90)], [4, conv(4, 'made meanwhile', '/d', 120)]]);

  const answer = [conv(1, 'A', '/a', 100, { busy: false }), conv(3, 'C', '/c', 80)];
  const merged = mergeList(answer, current, (id) => id === 1 || id === 4);
  assert.deepEqual(Array.from(merged.keys()).sort(), [1, 3, 4]);
  assert.equal(merged.get(1).busy, true, 'the event\'s view, which is newer');
  assert.equal(merged.get(4).title, 'made meanwhile', 'a conversation the list does not know yet');
  assert.equal(merged.has(2), false, 'what the list does not name and no event brought is gone');

  assert.deepEqual(Array.from(mergeList(answer, current, () => false).values()), answer);

  assert.equal(mergeList(null, current, () => false).size, 0);
  assert.equal(mergeList([null, { title: 'no id' }, conv(5, 'E', '/e', 1)], new Map(), () => true).size, 1);
});

test('pinned ones first, in the order they were pinned; then latest activity first', () => {
  const list = [
    { id: 1, last_ts: 100 },
    { id: 2, last_ts: 500, pinned: true, pinned_ts: 30 },
    { id: 3, last_ts: 900 },
    { id: 4, last_ts: 50, pinned: true, pinned_ts: 10 },
    { id: 5, last_ts: 700, pinned: false, pinned_ts: null },
  ];
  assert.deepEqual(sortConversations(list).map((c) => c.id), [4, 2, 3, 5, 1]);

  assert.deepEqual(sortConversations([{ id: 1, last_ts: 1 }, { id: 2, last_ts: 2 }]).map((c) => c.id), [2, 1]);
});

test('a worker stands right under the conversation it is of, by its number; without it in the list, by its own order', () => {
  const w = (id, of, number, ts) => ({ id: id, last_ts: ts, worker: { of: of, number: number, state: 'done' } });
  const list = [
    { id: 1, last_ts: 100 },
    w(5, 1, 2, 900),
    { id: 2, last_ts: 500 },
    w(6, 1, 1, 50),
    w(7, 9, 1, 300),
    w(8, 5, 1, 10),
    { id: 3, last_ts: 200, worker: null },
  ];
  assert.deepEqual(visibleConversations(list, '').map((c) => c.id), [2, 7, 3, 1, 6, 5, 8]);
  assert.equal(workerOf({ worker: { of: 1, number: 'x' } }), null, 'a number that is no number: an ordinary one');
  assert.equal(workerOf({}), null);

  assert.deepEqual(groupWorkers([w(1, 2, 1, 1), w(2, 1, 1, 2)]).map((c) => c.id).sort(), [1, 2]);
});

test('a worker\'s row says whose worker it is and its state where another names its directory', () => {
  const parent = conv(1, '修登录页', '/srv/projects/shop', 300);
  assert.equal(workerPlace({ of: 1, number: 3, state: 'running' }, parent), '「修登录页」的 worker · 在跑');
  assert.equal(workerPlace({ of: 1, number: 3, state: 'full' }, parent), '「修登录页」的 worker · 额度满，等你');
  assert.equal(workerPlace({ of: 1, number: 3, state: '' }, parent), '「修登录页」的 worker', 'a state the page does not know: none');
  assert.equal(workerPlace({ of: 1, number: 3, state: 'done' }, conv(1, '', null, 1)), '「（无标题）」的 worker · 完成');
  assert.equal(workerPlace({ of: null, number: 3, state: 'failed' }, null), 'Bot 派出的 worker · 出错', 'its conversation not in the list');
});
