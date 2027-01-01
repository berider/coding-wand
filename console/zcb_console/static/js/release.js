







import { T, t } from './texts.js';
import { formatStamp } from './time.js';
import { $, show, make } from './ui.js';

const POLL_MS = 3000;
const SETTLE_MS = 15000;
const UPDATED_KEY = 'zcb.console.updated';
const WATCH_KEY = 'zcb.console.watching';

export const WATCH_SECONDS = 45 * 60;
const HEX40 = /^[0-9a-f]{40}$/;
const WAITING = ['asked', 'running'];
const FINAL = ['done', 'failed', 'refused', 'expired'];




export function shortId(id) {
  return String(id || '').slice(0, 7);
}

function commitId(value) {
  return typeof value === 'string' && HEX40.test(value) ? value : null;
}




export function readRelease(value) {
  if (!value || typeof value !== 'object') return null;
  const state = String(value.state || '');
  if (WAITING.indexOf(state) < 0 && FINAL.indexOf(state) < 0) return null;
  return {
    state: state,
    own: typeof value.asked_at === 'number',
    commit: commitId(value.commit),
    wentBack: value.went_back === true ? true : value.went_back === false ? false : null,
    tail: typeof value.tail === 'string' ? value.tail : '',
  };
}

export function isWaiting(release) {
  return !!release && WAITING.indexOf(release.state) >= 0;
}


export function releaseLine(release) {
  if (!release) return null;
  const id = shortId(release.commit);
  switch (release.state) {
    case 'asked': return { text: T.releaseAsked, tail: false };
    case 'running': return { text: T.releaseRunning, tail: false };
    case 'done': return { text: t('releaseDone', { id: id }), tail: false };
    case 'failed':
      return { text: release.wentBack === true ? T.releaseFailedBack : release.wentBack === false ? T.releaseFailedStuck : T.releaseFailed,
        tail: !!release.tail };
    case 'refused': return { text: T.releaseRefused, tail: !!release.tail };
    case 'expired': return { text: T.releaseExpired, tail: false };
    default: return null;
  }
}





export function describe(answer) {
  const data = answer && typeof answer === 'object' ? answer : {};
  const installed = commitId(data.installed);
  const release = readRelease(data.release);
  const waiting = isWaiting(release);
  const out = { installed: installed, release: release, waiting: waiting, repo: null, offer: null, back: null };
  const repo = data.repo && typeof data.repo === 'object' ? data.repo : {};
  const state = String(repo.state || '');


  if (state === 'none' && !waiting) {
    out.repo = { text: T.releaseByHand, commits: [], more: false, agents: false };
    return out;
  }

  if (!installed || waiting) return out;
  const commits = (Array.isArray(repo.commits) ? repo.commits : []).filter(function (c) {
    return c && typeof c === 'object' && commitId(c.id);
  }).map(function (c) {
    return { id: c.id, subject: typeof c.subject === 'string' ? c.subject : '', when: typeof c.when === 'number' ? c.when : null };
  });
  const head = commitId(repo.head);
  if (state === 'ok') {
    const ahead = typeof repo.ahead === 'number' ? repo.ahead : null;
    if (head === installed || ahead === 0) {
      out.repo = { text: T.releaseLatest, commits: [], more: false, agents: false };
    } else {
      out.repo = { text: ahead === null ? T.releaseDiverged : t('releaseNew', { n: ahead }), commits: commits,
        more: repo.more === true, agents: commits.length > 0 };
      out.offer = head;
    }
  } else if (state === 'bot_away') {
    out.repo = { text: T.releaseBotAway, commits: [], more: false, agents: false };
  } else if (state === 'bot_timeout') {
    out.repo = { text: T.releaseBotTimeout, commits: [], more: false, agents: false };
  } else if (state === 'not_set') {
    out.repo = { text: T.releaseNotSet, commits: [], more: false, agents: false };
  } else if (state !== 'busy') {

    out.repo = { text: T.releaseUnreadable, commits: [], more: false, agents: false };
  }
  const previous = commitId(data.previous);
  if (previous && previous !== installed) out.back = previous;
  return out;
}



export function waitedOut(err) {
  return !!err && (err.status === 0 || err.status === 502 || err.status === 503 || err.status === 504);
}




export function isAnswer(data) {
  return !!data && typeof data === 'object' && !Array.isArray(data) && 'installed' in data && 'release' in data;
}





export function isMeAnswer(data) {
  return !!data && typeof data === 'object' && !!data.user && typeof data.user === 'object' &&
    typeof data.user.role === 'string';
}

export function isListAnswer(data) {
  return !!data && typeof data === 'object' && Array.isArray(data.conversations);
}






























export function follow(watching, release, installed) {
  const atWork = isWaiting(release);
  if (watching && release && release.own && release.commit === watching && !atWork) {
    return { watching: null, asking: false, end: release.state === 'done' ? 'reload' : 'said' };
  }
  if (atWork) return { watching: release.own && release.commit ? release.commit : watching, asking: true, end: null };
  if (watching && ((release && release.own && release.state === 'done') || installed === watching)) {
    return { watching: null, asking: false, end: 'reload' };
  }
  return { watching: null, asking: false, end: null };
}




export function afterLost(commit, before, view) {
  const release = view && view.release;
  if (release && release.own && release.commit === commit && isWaiting(release)) return 'watch';
  if (view && view.installed === commit && before !== commit) return 'reload';
  return 'said';
}



export function watchAged(since, now) {
  const age = now - since;
  return !(age < WATCH_SECONDS * 1000 && age > -WATCH_SECONDS * 1000);
}


export function keptWatch(text, now) {
  let kept = null;
  try {
    kept = JSON.parse(text);
  } catch (e) {
    return null;
  }
  if (!kept || typeof kept !== 'object' || !commitId(kept.commit) || typeof kept.since !== 'number' ||
      !isFinite(kept.since) || watchAged(kept.since, now)) return null;
  return { commit: kept.commit, since: kept.since };
}



export function watchKeptNow() {
  try {
    return keptWatch(sessionStorage.getItem(WATCH_KEY), Date.now()) !== null;
  } catch (e) {
    return false;
  }
}



export function dropWatch() {
  try {
    sessionStorage.removeItem(WATCH_KEY);
  } catch (e) {

  }
}





export function initRelease(deps) {
  const el = {
    row: $('menu-release'),
    rowState: $('menu-release-state'),
    layer: $('release-layer'),
    installed: $('release-installed'),
    note: $('release-note'),
    error: $('release-error'),
    body: $('release-body'),
    refresh: $('release-refresh'),
    close: $('release-close'),
  };
  let shown = null;
  let watching = null;
  let since = null;
  let lost = null;
  let said = null;
  let owner = false;
  let posts = 0;
  let inFlight = false;
  let again = false;
  let timer = null;
  let acting = false;
  let tailOpen = false;

  function note(text) {
    el.note.textContent = text || '';
    show(el.note, !!text);
  }

  function error(text) {
    el.error.textContent = text || '';
    show(el.error, !!text);
  }

  function isOpen() {
    return deps.layers.isOpen(el.layer);
  }



  function askOn(commit) {
    if (since === null) since = Date.now();
    watching = commit;
    keep();
    later();
  }



  function stop() {
    clearTimeout(timer);
    watching = null;
    since = null;
    keep();
    lost = null;
    if (shown && shown.waiting) shown = Object.assign({}, shown, { release: null, waiting: false });
  }

  function keep() {
    try {
      if (watching) sessionStorage.setItem(WATCH_KEY, JSON.stringify({ commit: watching, since: since }));
      else sessionStorage.removeItem(WATCH_KEY);
    } catch (e) {

    }
  }

  function renderRow() {
    const line = shown && shown.waiting ? releaseLine(shown.release) : null;
    el.rowState.textContent = line ? line.text : '';
    show(el.rowState, !!line);
  }

  function button(label, className, run) {
    const node = make('button', 'button ' + className, label);
    node.type = 'button';
    node.disabled = acting;
    node.addEventListener('click', run);
    return node;
  }

  function renderSheet() {
    renderRow();
    el.body.textContent = '';
    if (!shown) return;

    el.installed.textContent = shown.installed ? t('releaseInstalled', { id: shortId(shown.installed) })
      : shown.repo ? '' : T.releaseNotInstalled;
    el.installed.setAttribute('title', shown.installed || '');
    const line = releaseLine(shown.release);
    if (line) {
      const box = make('div', 'release-state' + (shown.waiting ? ' is-waiting' : ''));
      box.dataset.state = shown.release.state;
      const said = make('p', 'release-line', line.text);
      if (shown.release.commit) said.setAttribute('title', shown.release.commit);
      box.appendChild(said);
      if (line.tail) {
        const pre = make('pre', 'sheet-detail release-tail', shown.release.tail);
        pre.hidden = !tailOpen;
        const fold = button(tailOpen ? T.releaseTailHide : T.releaseTail, 'button-small release-tail-toggle', function () {
          tailOpen = !tailOpen;
          pre.hidden = !tailOpen;
          fold.textContent = tailOpen ? T.releaseTailHide : T.releaseTail;
          fold.setAttribute('aria-expanded', tailOpen ? 'true' : 'false');
        });
        fold.disabled = false;
        fold.setAttribute('aria-expanded', tailOpen ? 'true' : 'false');
        box.appendChild(fold);
        box.appendChild(pre);
      }
      el.body.appendChild(box);
    }
    if (shown.repo) {
      el.body.appendChild(make('p', 'release-repo', shown.repo.text));
      if (shown.repo.agents) el.body.appendChild(make('p', 'sheet-note release-agents', T.releaseAgents));
      if (shown.repo.commits.length) {
        const list = make('ol', 'release-commits');
        shown.repo.commits.forEach(function (commit) {
          const item = make('li', 'release-commit');
          item.dataset.id = commit.id;
          item.appendChild(make('span', 'release-subject', commit.subject));
          item.appendChild(make('span', 'release-when', [shortId(commit.id), formatStamp(commit.when, true)].filter(Boolean).join(' · ')));
          list.appendChild(item);
        });
        el.body.appendChild(list);
      }
      if (shown.repo.more) el.body.appendChild(make('p', 'sheet-note release-more', T.releaseMore));
    }
    if (shown.offer) {
      const go = shown.offer;
      el.body.appendChild(button(t('releaseGo', { id: shortId(go) }), 'button-primary release-go', function () { ask(go, false); }));
    }
    if (shown.back) {
      const back = shown.back;
      el.body.appendChild(make('p', 'sheet-note release-back-note', T.releaseBackNote));
      el.body.appendChild(button(t('releaseBack', { id: shortId(back) }), 'release-back', function () { ask(back, true); }));
    }
  }

  function later() {
    clearTimeout(timer);
    timer = setTimeout(load, POLL_MS);
  }


  async function load() {
    clearTimeout(timer);
    if (inFlight) {
      again = true;
      return;
    }
    inFlight = true;
    const askedAt = posts;
    let answer = null;
    let failed = null;
    try {
      answer = await deps.api.version();
    } catch (err) {
      failed = err;
    }
    inFlight = false;
    if (askedAt !== posts) {

      again = true;
    } else if (failed && failed.status === 401) {
      return deps.handleError(failed);
    } else {

      const aged = since !== null && watchAged(since, Date.now());
      let sentence = said;
      said = null;
      if (aged) {
        if (lost) sentence = deps.errorText(lost.err);
        stop();
      }
      if (!failed && isAnswer(answer)) {
        if (read(answer, aged, sentence)) return;
      } else if (aged) {
        renderSheet();
        if (sentence) error(sentence);
      } else if ((since !== null || lost) && (!failed || waitedOut(failed))) {


        later();
      } else if (since !== null || lost) {

        if (lost) error(deps.errorText(lost.err));
        stop();
        renderSheet();
        note(T.releaseReadFailed + deps.errorText(failed));
        if (!isOpen()) deps.toast(T.releaseReadFailed + deps.errorText(failed));
      } else {
        note(T.releaseReadFailed + (failed ? deps.errorText(failed) : T.unknownError));
        if (sentence) error(sentence);
      }
    }
    if (again) {
      again = false;
      load();
    }
  }


  function read(answer, aged, sentence) {
    shown = describe(answer);
    note('');
    error(sentence || '');
    if (aged && shown.waiting) shown = Object.assign({}, shown, { release: null, waiting: false });
    if (lost) {
      const post = lost;
      lost = null;
      const what = afterLost(post.commit, post.before, shown);
      if (what === 'reload') {
        stop();
        renderSheet();
        reloadForNew(post.commit);
        return true;
      }
      if (what === 'watch') watching = post.commit;
      else error(deps.errorText(post.err));
    }
    if (aged) {
      renderSheet();
      return false;
    }
    const step = follow(watching, shown.release, shown.installed);
    if (step.end === 'reload') {
      stop();
      renderSheet();

      reloadForNew(shown.release && shown.release.own && shown.release.state === 'done' ? shown.release.commit : shown.installed);
      return true;
    }
    if (step.asking) {
      askOn(step.watching);
    } else {
      stop();
      if (step.end) {
        tailOpen = false;

        if (!isOpen()) deps.toast(releaseLine(shown.release).text);
      }
    }
    renderSheet();
    return false;
  }





  async function reloadForNew(commit) {
    try {
      sessionStorage.removeItem(WATCH_KEY);
      sessionStorage.setItem(UPDATED_KEY, commit || '');
    } catch (e) {

    }
    try {
      const registration = navigator.serviceWorker && await navigator.serviceWorker.getRegistration();
      if (registration) {
        await registration.update();
        await settled(registration.installing || registration.waiting);
      }
    } catch (e) {

    }
    location.reload();
  }

  function settled(worker) {
    if (!worker) return Promise.resolve();
    return new Promise(function (resolve) {
      const give = setTimeout(resolve, SETTLE_MS);
      function look() {
        if (worker.state === 'activated' || worker.state === 'redundant') {
          clearTimeout(give);
          resolve();
        }
      }
      worker.addEventListener('statechange', look);
      look();
    });
  }





  async function ask(commit, back) {
    if (acting) return;
    acting = true;
    error('');
    renderSheet();
    try {
      const running = deps.running();
      if (running > 0 && !(await deps.dialogs.ask({ text: t(back ? 'releaseBackBusy' : 'releaseBusy', { n: running }),
        yes: back ? T.releaseBackYes : T.releaseBusyYes, danger: true }))) return;


      const before = shown && shown.installed;
      await deps.dialogs.code(function (digits) {
        return deps.api.release(commit, digits).then(function (answer) {
          posts += 1;
          lost = null;
          tailOpen = false;
          askOn(commit);
          return answer;
        }, function (err) {


          if (waitedOut(err)) {
            posts += 1;
            lost = { commit: commit, before: before, err: err };
            if (since === null) since = Date.now();
          }
          throw err;
        });
      });
    } catch (err) {
      if (err.status === 401) return deps.handleError(err);
      if (!waitedOut(err)) {

        said = deps.errorText(err);
        error(said);
      }
    } finally {
      acting = false;
      renderSheet();
    }
    load();
  }

  el.refresh.addEventListener('click', function () {
    error('');
    load();
  });
  el.close.addEventListener('click', function () { deps.layers.close(el.layer); });

  return {

    open: function () {
      deps.layers.open(el.layer);
      error('');
      if (!shown) note(T.releaseLoading);
      renderSheet();
      load();
    },

    setOwner: function (isOwner) {
      owner = !!isOwner;
      show(el.row, owner);
    },


    booted: function () {
      let commit = null;
      let kept = null;
      try {
        commit = sessionStorage.getItem(UPDATED_KEY);
        sessionStorage.removeItem(UPDATED_KEY);
        kept = keptWatch(sessionStorage.getItem(WATCH_KEY), Date.now());
        if (!kept || !owner) sessionStorage.removeItem(WATCH_KEY);
      } catch (e) {
        commit = null;
      }
      if (commit !== null) deps.toast(t('releaseDone', { id: shortId(commit) }));
      if (kept && owner) {
        watching = kept.commit;
        since = kept.since;
        load();
      }
    },
  };
}
