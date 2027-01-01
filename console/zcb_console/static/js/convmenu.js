



import { BACKENDS } from './config.js';
import { T, t } from './texts.js';
import { infoRows } from './info.js';
import { isNotices } from './convs.js';
import { isBoard } from './boards.js';
import { $, show, make } from './ui.js';





export function initConvMenu(deps) {
  const el = {
    more: $('conv-more'),
    menu: $('conv-menu'),
    title: $('conv-menu-title'),
    info: $('conv-menu-info'),
    rename: $('conv-menu-rename'),
    archive: $('conv-menu-archive'),
    search: $('conv-menu-search'),
    pin: $('conv-menu-pin'),
    fork: $('conv-menu-fork'),
    close: $('conv-menu-close'),
    infoLayer: $('info-layer'),
    infoNote: $('info-note'),
    infoList: $('info-list'),
    infoClose: $('info-close'),
  };
  const names = {};
  Object.keys(BACKENDS).forEach(function (id) { names[id] = BACKENDS[id].name; });
  let target = null;
  let asked = 0;

  function current() {
    return target === null ? null : deps.conversation(target) || null;
  }

  function infoNote(text) {
    el.infoNote.textContent = text || '';
    show(el.infoNote, !!text);
  }

  function infoList(rows) {
    el.infoList.textContent = '';
    rows.forEach(function (row) {
      const line = make('div');
      line.dataset.key = row.key;
      line.appendChild(make('dt', '', row.label));
      line.appendChild(make('dd', row.mono ? 'mono' : '', row.value));
      el.infoList.appendChild(line);
    });
  }


  function ownRows(conversation) {
    return infoRows({ backend: conversation.backend, cwd: conversation.cwd }, names);
  }

  async function openInfo() {
    const conversation = current();
    if (!conversation) return;
    const mine = ++asked;
    infoNote(T.infoLoading);
    infoList(ownRows(conversation));
    deps.layers.open(el.infoLayer);
    try {
      const info = await deps.api.info(conversation.id);
      deps.learned(conversation.id, info);
      if (mine !== asked) return;
      if (info.bound === false) {
        infoNote(T.infoUnbound);
        return;
      }
      infoNote('');

      infoList(infoRows(Object.assign({ backend: conversation.backend, cwd: conversation.cwd }, dropNulls(info)), names));
    } catch (err) {
      if (err.status === 401) return deps.handleError(err);
      if (mine === asked) infoNote(t('infoFailed', { why: deps.errorText(err) }));
    }
  }

  function dropNulls(info) {
    const out = {};
    Object.keys(info || {}).forEach(function (key) {
      if (info[key] !== null && info[key] !== undefined) out[key] = info[key];
    });
    return out;
  }

  function rename() {
    const conversation = current();
    if (!conversation) return;
    deps.dialogs.line({
      title: isBoard(conversation) ? T.boardRename : T.renameTitle,
      value: conversation.title,
      ok: T.rename,
      required: true,
      maxLength: 60,
      errorText: deps.errorText,
      run: async function (title) {
        try {
          const answer = await deps.api.rename(conversation.id, title);
          deps.renamed(answer.conversation);
        } catch (err) {
          if (err.status === 401) deps.handleError(err);
          throw err;
        }
      },
    });
  }

  async function archive() {
    const conversation = current();
    if (!conversation) return;
    if (!(await deps.dialogs.ask({ text: isBoard(conversation) ? T.boardArchiveAsk : T.archiveAsk, yes: T.archive }))) return;
    try {
      await deps.archive(conversation.id);
    } catch (err) {
      deps.handleError(err);
    }
  }


  function choose(fn) {
    return function () {
      deps.layers.close(el.menu);
      fn();
    };
  }


  function open(id, fromList) {
    target = id;
    const conversation = current();
    if (!conversation) return;
    el.title.textContent = conversation.title || T.untitled;

    show(el.info, !fromList && !isNotices(conversation));

    show(el.rename, isBoard(conversation) || (!fromList && !isNotices(conversation)));
    show(el.search, !fromList);
    el.pin.textContent = conversation.pinned ? T.unpin : T.pin;
    show(el.pin, !conversation.archived);
    show(el.archive, !conversation.archived);

    show(el.fork, !fromList && !isNotices(conversation) && !(deps.removed && deps.removed(conversation)));
    if (!fromList) el.more.setAttribute('aria-expanded', 'true');
    deps.layers.open(el.menu, function () { el.more.setAttribute('aria-expanded', 'false'); });
  }

  el.more.addEventListener('click', function () { open(deps.openId(), false); });
  el.close.addEventListener('click', function () { deps.layers.close(el.menu); });
  el.info.addEventListener('click', choose(openInfo));
  el.rename.addEventListener('click', choose(rename));
  el.archive.addEventListener('click', choose(archive));
  el.pin.addEventListener('click', choose(async function () {
    const conversation = current();
    if (!conversation) return;
    try {
      deps.renamed((await deps.api.pin(conversation.id, !conversation.pinned)).conversation);
    } catch (err) {
      deps.handleError(err);
    }
  }));

  el.fork.addEventListener('click', choose(function () {
    const conversation = current();
    if (!conversation) return;
    deps.dialogs.line({
      title: T.forkTitle,
      hint: t('forkHint', { title: conversation.title || T.untitled }),
      ok: T.forkOk,
      required: false,
      maxLength: 60,
      errorText: function (err) { return deps.errorText(err); },
      run: async function (value) {
        const body = { conversation: conversation.id };
        if (value && value.trim()) body.title = value.trim();
        try {
          const answer = await deps.api.fork(body);
          await deps.created(answer.conversation);
        } catch (err) {
          if (err.status === 401) deps.handleError(err);
          throw err;
        }
      },
    });
  }));
  el.search.addEventListener('click', choose(function () {
    const conversation = current();
    if (conversation) deps.searchIn(conversation.id);
  }));
  el.infoClose.addEventListener('click', function () { deps.layers.close(el.infoLayer); });

  return {

    openRow: function (id) { open(id, true); },

    reset: function () {
      asked += 1;
      deps.layers.close(el.menu);
      deps.layers.close(el.infoLayer);
    },
  };
}
