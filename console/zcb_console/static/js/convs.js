


import { T, t, WORKER_STATES } from './texts.js';


export function dirName(cwd) {
  const text = typeof cwd === 'string' ? cwd.trim() : '';
  if (!text) return '';
  const parts = text.split(/[\\/]+/).filter(function (part) { return part; });
  return parts.length ? parts[parts.length - 1] : text;
}



export function isNotices(conversation) {
  return !!conversation && conversation.backend === null;
}




export function sortConversations(list) {
  return list.slice().sort(function (a, b) {
    const pa = a.pinned ? 1 : 0;
    const pb = b.pinned ? 1 : 0;
    if (pa !== pb) return pb - pa;
    if (pa) return (a.pinned_ts || 0) - (b.pinned_ts || 0) || a.id - b.id;
    return (b.last_ts || 0) - (a.last_ts || 0) || b.id - a.id;
  });
}


export function matchesSearch(conversation, query) {
  const words = String(query || '').toLowerCase().split(/\s+/).filter(function (word) { return word; });
  if (!words.length) return true;
  const hay = (String(conversation.title || '') + '\n' + String(conversation.cwd || '')).toLowerCase();
  return words.every(function (word) { return hay.indexOf(word) >= 0; });
}



export function visibleConversations(list, query) {
  return groupWorkers(sortConversations(list.filter(function (conversation) {
    return !conversation.archived && matchesSearch(conversation, query);
  })));
}


export function workerOf(conversation) {
  const worker = conversation && conversation.worker;
  return worker && typeof worker === 'object' && Number.isInteger(worker.number) ? worker : null;
}



export function workerPlace(worker, parent) {
  const whose = parent ? t('workerOf', { title: parent.title || T.untitled }) : T.workerOfNobody;
  const said = Object.prototype.hasOwnProperty.call(WORKER_STATES, worker.state) ? WORKER_STATES[worker.state] : '';
  return said ? whose + ' · ' + said : whose;
}




export function groupWorkers(list) {
  const present = new Set(list.map(function (c) { return c.id; }));
  const under = new Map();
  const rest = [];
  list.forEach(function (conversation) {
    const worker = workerOf(conversation);
    if (worker && worker.of !== conversation.id && present.has(worker.of)) {
      if (!under.has(worker.of)) under.set(worker.of, []);
      under.get(worker.of).push(conversation);
    } else {
      rest.push(conversation);
    }
  });
  const out = [];
  const placed = new Set();
  function place(conversation) {
    if (placed.has(conversation.id)) return;
    placed.add(conversation.id);
    out.push(conversation);
    (under.get(conversation.id) || []).slice().sort(function (a, b) {
      return workerOf(a).number - workerOf(b).number || a.id - b.id;
    }).forEach(place);
  }
  rest.forEach(place);

  list.forEach(place);
  return out;
}






export function mergeList(answer, current, newer) {
  const next = new Map();
  (Array.isArray(answer) ? answer : []).forEach(function (conversation) {
    if (conversation && typeof conversation.id === 'number') next.set(conversation.id, conversation);
  });
  current.forEach(function (conversation, id) {
    if (newer(id)) next.set(id, conversation);
  });
  return next;
}










export function listRows(visible, query, opened, openId) {
  const present = new Set(visible.map(function (c) { return c.id; }));
  function isUnder(conversation) {
    const worker = workerOf(conversation);
    return !!worker && worker.of !== conversation.id && present.has(worker.of);
  }
  const searching = String(query || '').trim() !== '';
  const out = [];
  let group = null;
  function close() {
    if (!group || !group.workers.length) return;
    const open = opened.has(group.of) || group.workers.some(function (c) { return c.id === openId; });
    out.push({ fold: true, of: group.of, workers: group.workers, open: open });
    if (open) group.workers.forEach(function (c) { out.push({ conv: c, under: true }); });
  }
  visible.forEach(function (conversation) {
    const under = isUnder(conversation);
    if (searching) {
      out.push({ conv: conversation, under: under });
      return;
    }
    if (under && group && group.members.has(workerOf(conversation).of)) {
      group.members.add(conversation.id);
      group.workers.push(conversation);
      return;
    }
    close();

    group = { of: conversation.id, members: new Set([conversation.id]), workers: [] };
    out.push({ conv: conversation, under: false });
  });
  if (!searching) close();
  return out;
}



export function foldSummary(workers) {
  const summary = { count: workers.length, running: 0, unread: false, asks: 0, full: false, failed: false };
  workers.forEach(function (conversation) {
    const worker = workerOf(conversation) || {};
    if (conversation.busy || worker.state === 'running') summary.running += 1;
    if (conversation.unread) summary.unread = true;
    if (conversation.asks_open > 0) summary.asks += conversation.asks_open;
    if (worker.state === 'full') summary.full = true;
    if (worker.state === 'failed') summary.failed = true;
  });
  return summary;
}


export function foldLabel(summary) {
  const count = t('foldCount', { n: summary.count });
  return summary.running ? count + ' · ' + t('foldRunning', { n: summary.running }) : count;
}


export function foldWarning(summary) {
  const words = [];
  if (summary.full) words.push(WORKER_STATES.full);
  if (summary.failed) words.push(WORKER_STATES.failed);
  return words.join(' · ');
}



export const FOLDS_KEY = 'zcb.console.folds';
export const FOLDS_MAX = 100;

export function readFolds(storage) {
  try {
    const value = JSON.parse(storage ? storage.getItem(FOLDS_KEY) || '[]' : '[]');
    return new Set(Array.isArray(value) ? value.filter(function (id) { return Number.isInteger(id); }) : []);
  } catch (e) {
    return new Set();
  }
}



export function writeFolds(storage, opened, known) {
  let ids = Array.from(opened).filter(function (id) { return Number.isInteger(id) && (!known || known.has(id)); });
  if (ids.length > FOLDS_MAX) ids = ids.slice(ids.length - FOLDS_MAX);
  try {
    if (storage) {
      if (ids.length) storage.setItem(FOLDS_KEY, JSON.stringify(ids));
      else storage.removeItem(FOLDS_KEY);
    }
  } catch (e) {

  }
  return new Set(ids);
}
