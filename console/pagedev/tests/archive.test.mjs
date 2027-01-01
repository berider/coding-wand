


import test from 'node:test';
import assert from 'node:assert/strict';

process.env.TZ = 'Asia/Tokyo';

function node(tag) {
  return {
    tag, className: '', textContent: '', hidden: false, dataset: {}, children: [], parentNode: null,
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); return child; },
    addEventListener() {},
  };
}
const byId = new Map();
globalThis.document = {
  getElementById(id) { if (!byId.has(id)) byId.set(id, node(id)); return byId.get(id); },
  createElement: node,
};

const { initArchive } = await import('../../zcb_console/static/js/archive.js');
const { setClock } = await import('../../zcb_console/static/js/time.js');

const NOW = new Date('2026-12-24T10:00:00+09:00').getTime();
const DAY = 86400;
const last = NOW / 1000 - 3 * DAY;


async function rows(conversations) {
  byId.clear();
  const sheet = initArchive({
    api: { archived: async function () { return { conversations: conversations }; } },
    layers: { open() {}, close() {} },
    errorText: String, handleError() {}, toast() {}, takenOut() {},
  });
  sheet.open();
  await new Promise(function (done) { setTimeout(done, 0); });
  return byId.get('archive-list').children.map(function (item) {
    const main = item.children[0];
    return [main.children[0].textContent, main.children[1].textContent];
  });
}

test('an archived worker\'s row says in how many days it is deleted; every other row is as it was', async () => {
  setClock(() => NOW);
  try {
    const found = await rows([
      { id: 1, title: '审查 · w1', cwd: null, last_ts: last, archived: true,
        worker: { of: 3, number: 1, state: 'done', delete_ts: last + 7 * DAY } },
      { id: 2, title: '审查 · w2', cwd: null, last_ts: last - 4 * DAY + 60, archived: true,
        worker: { of: 3, number: 2, state: 'failed', delete_ts: last + 3 * DAY + 60 } },
      { id: 3, title: '审查', cwd: '/srv/projects/harbor-api', last_ts: last - 60, archived: true, worker: null },

      { id: 4, title: '审查 · w4', cwd: null, last_ts: last - 120, archived: true, worker: { of: 3, number: 4, state: 'done' } },
      { id: 5, title: '很早的会话', cwd: '/srv/projects/night-jobs', last_ts: last - 180, archived: true },
    ]);
    assert.deepEqual(found, [
      ['审查 · w1', '12月21日 · 4 天后删除'],
      ['审查', 'harbor-api · 12月21日'],
      ['审查 · w4', '12月21日'],
      ['很早的会话', 'night-jobs · 12月21日'],
      ['审查 · w2', '12月17日 · 1 天内删除'],
    ]);
  } finally {
    setClock(null);
  }
});
