


import test from 'node:test';
import assert from 'node:assert/strict';
import { describe, readRelease, releaseLine, isWaiting, waitedOut, isAnswer, isMeAnswer, isListAnswer, dropWatch, follow, afterLost, watchAged, keptWatch, WATCH_SECONDS, shortId } from '../../zcb_console/static/js/release.js';
import { T } from '../../zcb_console/static/js/texts.js';

const A = 'a'.repeat(40);
const B = 'b1c2d3e4f5'.repeat(4);
const C = 'c'.repeat(40);
const commit = (id, subject, when) => ({ id: id, subject: subject, when: when });

test('the seven characters', () => {
  assert.equal(shortId(B), 'b1c2d3e');
  assert.equal(shortId(null), '');
});

test('up to date: said, nothing offered', () => {
  const view = describe({ installed: A, repo: { state: 'ok', branch: 'main', head: A, ahead: 0, commits: [], more: false }, previous: null, release: null });
  assert.equal(view.repo.text, '已是最新');
  assert.equal(view.offer, null);
  assert.equal(view.back, null);
  assert.equal(view.waiting, false);
});

test('new commits: the count, the titles newest first as they came, the agents\' note, 还有更多, the head offered', () => {
  const commits = [commit(B, '<b>修好</b> 上传', 1800000000), commit(C, '第二条', 1799990000)];
  const view = describe({ installed: A, repo: { state: 'ok', head: B, ahead: 31, commits: commits, more: true }, previous: null, release: null });
  assert.equal(view.repo.text, '有 31 个新提交');
  assert.deepEqual(view.repo.commits.map((c) => c.subject), ['<b>修好</b> 上传', '第二条']);
  assert.equal(view.repo.agents, true);
  assert.equal(view.repo.more, true);
  assert.equal(view.offer, B);
});

test('main not continued from the installed version: said with the titles, the head still offered', () => {
  const view = describe({ installed: A, repo: { state: 'ok', head: B, ahead: null, commits: [commit(B, '重写历史', 1)], more: false } });
  assert.equal(view.repo.text, 'main 不是从现在这版接着改的');
  assert.equal(view.repo.commits.length, 1);
  assert.equal(view.offer, B);
});

test('the other states of the repository, and one this page does not know', () => {
  const said = (repo) => describe({ installed: A, repo: repo }).repo.text;
  assert.equal(said({ state: 'bot_away' }), 'Bot 不在');
  assert.equal(said({ state: 'bot_timeout' }), 'Bot 没有及时回答，可以点「刷新」再试');
  assert.equal(said({ state: 'not_set' }), '没有设置代码目录');
  assert.equal(said({ state: 'unreadable' }), '读不出来');
  assert.equal(said({ state: 'error' }), '读不出来');
  assert.equal(said({ state: 'something-new' }), '读不出来');
  assert.equal(said(null), '读不出来');
  for (const state of ['bot_away', 'bot_timeout', 'not_set', 'unreadable', 'error']) assert.equal(describe({ installed: A, repo: { state: state, head: B } }).offer, null, state);
});

test('not an installed version: said, nothing shown of the repository, nothing to tap', () => {
  const view = describe({ installed: null, repo: { state: 'ok', head: B, ahead: null, commits: [commit(B, 'x', 1)] }, previous: C, release: null });
  assert.equal(view.installed, null);
  assert.equal(view.repo, null);
  assert.equal(view.offer, null);
  assert.equal(view.back, null);
});

test('a console without a Bot of its own: how a new version gets there, whatever is known, and nothing to tap', () => {
  for (const installed of [A, null]) {
    const view = describe({ installed: installed, repo: { state: 'none' }, previous: C, release: null });
    assert.equal(view.installed, installed);
    assert.equal(view.repo.text, T.releaseByHand);
    assert.deepEqual([view.offer, view.back, view.waiting], [null, null, false]);
  }

  const running = describe({ installed: A, repo: { state: 'none' }, previous: null, release: { commit: B, state: 'running', asked_at: null } });
  assert.deepEqual([running.waiting, running.repo], [true, null]);
});

test('previous: offered when it is there and not the installed one', () => {
  assert.equal(describe({ installed: A, repo: { state: 'not_set' }, previous: C }).back, C);
  assert.equal(describe({ installed: A, repo: { state: 'not_set' }, previous: A }).back, null);
  assert.equal(describe({ installed: A, repo: { state: 'not_set' }, previous: 'not-an-id' }).back, null);
});

test('while a release is asked or running: the release, no repository, nothing to tap', () => {
  for (const state of ['asked', 'running']) {
    const view = describe({ installed: A, repo: { state: 'busy' }, previous: C, release: { commit: B, state: state, asked_at: 1, finished_at: null, went_back: null, tail: '' } });
    assert.equal(view.waiting, true, state);
    assert.equal(view.repo, null);
    assert.equal(view.offer, null);
    assert.equal(view.back, null);
    assert.equal(releaseLine(view.release).text, state === 'asked' ? '等机器接手…' : '正在安装，页面会断开一会儿…');
  }
});

test('the final states, each with its sentence; output to unfold where root said something', () => {
  const line = (release) => releaseLine(readRelease(Object.assign({ commit: B, tail: 'step 3 failed\n<script>x</script>' }, release)));
  assert.deepEqual(line({ state: 'done', went_back: null, tail: '' }), { text: '已更新到 b1c2d3e', tail: false });
  assert.deepEqual(line({ state: 'failed', went_back: true }), { text: '没装上，已回到原来的版本', tail: true });
  assert.deepEqual(line({ state: 'failed', went_back: false }), { text: '没装上，也没能回到原来的版本：请到终端处理', tail: true });
  assert.deepEqual(line({ state: 'failed', went_back: null }), { text: '没装上', tail: true });
  assert.deepEqual(line({ state: 'failed', went_back: null, tail: '' }), { text: '没装上', tail: false });
  assert.deepEqual(line({ state: 'refused' }), { text: '机器没有接受这次发布', tail: true });
  assert.deepEqual(line({ state: 'expired', tail: '' }), { text: '机器没有接手这次发布（10 分钟内没有动静）', tail: false });
  assert.equal(readRelease({ commit: B, state: 'failed', tail: 'raw <b>' }).tail, 'raw <b>', 'the output as it came');
});

test('a final state stays beside the repository and its offers', () => {
  const view = describe({ installed: A, repo: { state: 'ok', head: B, ahead: 1, commits: [commit(B, 'x', 1)] }, previous: C,
    release: { commit: B, state: 'failed', went_back: true, tail: 'out' } });
  assert.equal(view.waiting, false);
  assert.equal(view.release.state, 'failed');
  assert.equal(view.offer, B);
  assert.equal(view.back, C);
});

test('a release of a shape or state this page does not know is none, never an error', () => {
  for (const junk of [null, undefined, 'x', 5, [], {}, { state: 'paused', commit: B }]) {
    assert.equal(readRelease(junk), null, JSON.stringify(junk));
    assert.equal(isWaiting(readRelease(junk)), false);
  }
  for (const junk of [null, undefined, 'x', 5, [], {}]) assert.doesNotThrow(() => describe(junk));
  assert.equal(describe({}).installed, null);
});

test('failed answers while the machine installs: no answer, 502, 503, 504 are waited out; others are said', () => {
  for (const status of [0, 502, 503, 504]) assert.equal(waitedOut({ status: status, code: 'X' }), true, String(status));
  for (const status of [400, 403, 404, 409, 500]) assert.equal(waitedOut({ status: status, code: 'X' }), false, String(status));
  assert.equal(waitedOut(null), false);
});




const own = (commit, state) => readRelease({ commit: commit, state: state, asked_at: 1797900000, finished_at: null, went_back: null, tail: '' });
const theirs = (commit, state) => readRelease({ commit: commit, state: state, asked_at: null, finished_at: null, went_back: null, tail: '' });

test('own: the release of the service\'s own request, not a terminal\'s run', () => {
  assert.equal(own(B, 'running').own, true);
  assert.equal(theirs(B, 'running').own, false);
  assert.equal(readRelease({ commit: B, state: 'running' }).own, false, 'no asked_at');
  assert.equal(readRelease({ commit: B, state: 'running', asked_at: '1797900000' }).own, false, 'not a number');
});

test('what the page follows, row by row: what is watched, what the answer shows, what the page does', () => {
  const on = (watching) => ({ watching: watching, asking: true, end: null });
  const over = { watching: null, asking: false, end: null };
  const rows = [

    [null, null, over, 'no release: nothing to ask about'],
    [null, own(B, 'asked'), on(B), 'an own release asked: watched, asked about every 3 s'],
    [null, own(B, 'running'), on(B), 'an own release running: watched'],
    [null, theirs(B, 'running'), on(null), 'a terminal\'s run: asked about while it is shown, not watched (P-1)'],
    [null, theirs(null, 'running'), on(null), 'one that names no commit, the same'],
    [null, own(B, 'done'), over, 'a page that finds a release already ended does not reload'],
    [null, own(B, 'failed'), over, 'nor says it'],
    [null, own(B, 'expired'), over, 'expired, found'],

    [B, null, over, 'no release: it is over (the service says nothing only then)'],
    [B, own(B, 'asked'), on(B), 'asked: goes on'],
    [B, own(B, 'running'), on(B), 'running: goes on'],
    [B, theirs(C, 'running'), on(B), 'a terminal\'s run: asked about, the watch kept (ours may come after it)'],
    [B, theirs(null, 'running'), on(B), 'one that names no commit, the same'],
    [B, own(C, 'asked'), on(C), 'an own release of another commit asked: the watch moves to it'],
    [B, own(C, 'running'), on(C), 'running: the same'],
    [B, own(B, 'done'), { watching: null, asking: false, end: 'reload' }, 'done: the page loads anew'],
    [B, own(B, 'failed'), { watching: null, asking: false, end: 'said' }, 'failed: shown and said'],
    [B, own(B, 'refused'), { watching: null, asking: false, end: 'said' }, 'refused'],
    [B, own(B, 'expired'), { watching: null, asking: false, end: 'said' }, 'expired'],
    [B, own(C, 'done'), { watching: null, asking: false, end: 'reload' }, 'an own release of another commit, done: the files are old (P-3)'],
    [B, own(C, 'failed'), over, 'an own release of another commit, failed: over, nothing said'],
    [B, readRelease({ commit: B, state: 'paused', asked_at: 1 }), over, 'a state this page does not know: as no release'],
  ];
  for (const [watching, release, wanted, why] of rows) assert.deepEqual(follow(watching, release), wanted, why);
});

test('a watch that ends with nothing at work reloads when the page\'s files are old (P-3 of the sixth review)', () => {
  const over = { watching: null, asking: false, end: null };
  const reload = { watching: null, asking: false, end: 'reload' };
  const rows = [

    [B, own(C, 'done'), C, reload, 'B done while asleep, then an own release of C done: the files are old'],
    [B, own(C, 'done'), A, reload, 'an own release done, whatever VERSION is read as'],
    [B, own(C, 'failed'), B, reload, 'C failed and went back to B: B is installed'],
    [B, own(C, 'expired'), B, reload, 'C never taken up, B installed'],
    [B, null, B, reload, 'B no longer shown, and installed'],
    [B, own(C, 'failed'), A, over, 'C failed back to A, B not installed: over, as before'],
    [B, null, A, over, 'no release, B not installed: over'],
    [B, null, null, over, 'not an installed version: over'],
    [B, own(B, 'failed'), B, { watching: null, asking: false, end: 'said' }, 'the watched commit\'s own end comes first'],
    [B, own(B, 'done'), B, reload, 'done, as before'],
    [B, own(C, 'running'), B, { watching: C, asking: true, end: null }, 'at work: followed, not reloaded'],
    [B, theirs(C, 'running'), B, { watching: B, asking: true, end: null }, 'a terminal\'s run at work, the same'],
    [null, own(C, 'done'), C, over, 'nothing watched: no reload'],
    [null, null, C, over, 'nothing watched, nothing shown'],
  ];
  for (const [watching, release, installed, wanted, why] of rows) assert.deepEqual(follow(watching, release, installed), wanted, why);
});

test('a post whose answer was lost: the first answer read says what became of it', () => {
  const view = (installed, release) => describe({ installed: installed, repo: { state: 'busy' }, previous: null, release: release });
  const at = (commit, state, asked) => ({ commit: commit, state: state, asked_at: asked, finished_at: null, went_back: null, tail: '' });
  const rows = [
    [view(A, at(B, 'asked', 1)), 'watch', 'the commit posted, asked: it was taken'],
    [view(A, at(B, 'running', 1)), 'watch', 'running'],
    [view(B, null), 'reload', 'installed now, and it was not before'],
    [view(B, at(B, 'done', 1)), 'reload', 'done'],
    [view(A, null), 'said', 'nothing: the error is said'],
    [view(A, at(B, 'failed', 1)), 'said', 'failed'],
    [view(A, at(C, 'asked', 1)), 'said', 'another commit at work'],
    [view(A, at(B, 'running', null)), 'said', 'a terminal\'s run of the same commit is not the post'],
  ];
  for (const [shown, wanted, why] of rows) assert.equal(afterLost(B, A, shown), wanted, why);
  assert.equal(afterLost(B, B, view(B, null)), 'said', 'installed before too: says nothing of the post');
});

test('a watch ends by age: 45 minutes, either way of the clock', () => {
  assert.equal(WATCH_SECONDS, 45 * 60);
  const since = 1797900000000;
  assert.equal(watchAged(since, since), false);
  assert.equal(watchAged(since, since + WATCH_SECONDS * 1000 - 1), false);
  assert.equal(watchAged(since, since + WATCH_SECONDS * 1000), true);
  assert.equal(watchAged(since, since - 60000), false, 'a clock set back a little');
  assert.equal(watchAged(since, since - WATCH_SECONDS * 1000), true, 'a clock set back a long way: not kept for good');
});

test('the watch kept for a reload: taken up when it is as written and young', () => {
  const now = 1797900000000;
  const kept = (value) => keptWatch(typeof value === 'string' ? value : JSON.stringify(value), now);
  assert.deepEqual(kept({ commit: B, since: now - 60000 }), { commit: B, since: now - 60000 });
  assert.equal(kept({ commit: B, since: now - WATCH_SECONDS * 1000 }), null, 'too old');
  for (const junk of [null, '', 'x', '[]', '5', { commit: 'main', since: now }, { commit: B }, { commit: B, since: 'now' },
    { commit: B.toUpperCase(), since: now }, { since: now }]) {
    assert.equal(kept(junk), null, JSON.stringify(junk));
  }
  assert.equal(keptWatch(null, now), null, 'nothing kept');
});

test('a reply that is ok but cut off is no answer (waited out while a release is watched)', () => {
  assert.equal(isAnswer({ installed: A, repo: { state: 'busy' }, previous: null, release: null }), true);
  assert.equal(isAnswer({ installed: null, release: null }), true);
  for (const junk of [{}, null, undefined, [], 'x', 5, { installed: A }, { release: null }, { ok: true }]) {
    assert.equal(isAnswer(junk), false, JSON.stringify(junk));
  }
});

test('a run that is not the page\'s, while it runs, is shown as running (commit and asked_at may be null)', () => {
  const theirs = readRelease({ commit: null, state: 'running', asked_at: null, finished_at: null, went_back: null, tail: '' });
  assert.deepEqual([theirs.state, theirs.commit, isWaiting(theirs), releaseLine(theirs).text], ['running', null, true, T.releaseRunning]);
  assert.equal(describe({ installed: A, repo: { state: 'busy' }, previous: null, release: { commit: null, state: 'running' } }).waiting, true);
});

test('the texts are in texts.js', () => {
  for (const key of ['releaseRow', 'releaseAgents', 'releaseBackNote', 'releaseBusy', 'releaseTail']) assert.ok(T[key], key);
  assert.equal(T.releaseAgents, '这些说明是 agent 写的，不是代码审查');
});

test('the start of the page: ok replies of GET /c/me and the list that are not their answers are none (P-2 of the sixth review)', () => {

  assert.equal(isMeAnswer({ user: { id: 1, name: 'x', role: 'owner' }, device: {}, app: {}, limits: {}, bot: {} }), true);
  assert.equal(isMeAnswer({ user: { role: 'member' } }), true);
  assert.equal(isListAnswer({ conversations: [] }), true);
  assert.equal(isListAnswer({ conversations: [{ id: 1 }] }), true);
  for (const junk of [{}, null, undefined, [], 'x', { user: null }, { user: {} }, { user: { role: 1 } }, { conversations: [] }]) {
    assert.equal(isMeAnswer(junk), false, JSON.stringify(junk));
  }
  for (const junk of [{}, null, undefined, [], 'x', { conversations: null }, { conversations: {} }, { user: { role: 'owner' } }]) {
    assert.equal(isListAnswer(junk), false, JSON.stringify(junk));
  }
});

test('leaving for the login page drops the kept watch, and only it (P-4 of the sixth review)', () => {
  const kept = new Map([['zcb.console.watching', '{}'], ['zcb.console.updated', 'x'], ['other', 'y']]);
  const had = globalThis.sessionStorage;
  globalThis.sessionStorage = { removeItem: (key) => { kept.delete(key); } };
  try {
    dropWatch();
  } finally {
    globalThis.sessionStorage = had;
  }
  assert.deepEqual([...kept.keys()], ['zcb.console.updated', 'other']);
  globalThis.sessionStorage = { removeItem: () => { throw new Error('no storage'); } };
  try {
    dropWatch();
  } finally {
    globalThis.sessionStorage = had;
  }
});
