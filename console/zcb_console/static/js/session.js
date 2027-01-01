



import { T } from './texts.js';
import { sessionMissing } from './info.js';
import { $, show } from './ui.js';





export function initSession(deps) {
  const el = {
    bar: $('unbound'),
    error: $('unbound-error'),
    retry: $('unbound-retry'),
    remove: $('unbound-delete'),
  };
  const known = new Map();
  let open = null;
  let asking = false;
  let again = false;
  let working = false;
  let retryTimer = null;
  const cannot = new Set();

  function render() {
    const conversation = open === null ? null : deps.conversation(open);
    const missing = sessionMissing(conversation, known.get(open), deps.botReplied());
    if (!missing) error('');
    show(el.bar, missing);
    el.retry.disabled = working;
    el.remove.disabled = working;
    el.retry.textContent = working ? T.retrying : T.retry;
    show(el.retry, !cannot.has(open));
  }

  function error(text) {
    el.error.textContent = text || '';
    show(el.error, !!text);
  }

  function settle() {
    clearTimeout(retryTimer);
    retryTimer = null;
    working = false;
  }


  async function refresh() {
    const id = open;
    const conversation = id === null ? null : deps.conversation(id);
    if (!conversation || conversation.backend === null) return;
    if (asking) {
      again = true;
      return;
    }
    asking = true;
    try {
      const info = await deps.api.info(id);
      known.set(id, info);
      if (id === open) settle();
      deps.changed(id);
    } catch (err) {

      if (err.status === 401) deps.handleError(err);
    }
    asking = false;
    if (again) {
      again = false;
      refresh();
    } else if (id === open) {
      render();
    }
  }

  el.retry.addEventListener('click', async function () {
    const id = open;
    if (id === null || working) return;
    working = true;
    error('');
    render();
    try {
      deps.posted(await deps.api.retry(id));

      retryTimer = setTimeout(function () {
        settle();
        render();
      }, 15000);
    } catch (err) {
      settle();
      if (err.status === 401) return deps.handleError(err);
      if (err.code === 'NO_LINE') cannot.add(id);
      if (id === open) error(deps.errorText(err));

      if (err.code === 'BOUND') refresh();
    }
    render();
  });

  el.remove.addEventListener('click', async function () {
    const id = open;
    if (id === null || working) return;
    if (!(await deps.ask({ text: T.deleteAsk, yes: T.delete, danger: true })) || id !== open) return;
    working = true;
    error('');
    render();
    try {
      await deps.archive(id);
    } catch (err) {
      if (err.status === 401) return deps.handleError(err);
      if (id === open) error(deps.errorText(err));
    }
    working = false;
    render();
  });

  return {

    open: function (id) {
      open = id;
      settle();
      again = false;
      error('');
      render();
      if (id !== null) refresh();
    },
    refresh: refresh,

    render: render,

    botSpoke: function () { refresh(); },

    info: function (id) { return known.get(id); },

    hears: function (id) {
      const info = known.get(id);
      return !!info && info.hears_audio === true;
    },

    learn: function (id, info) {
      known.set(id, info);
      deps.changed(id);
      if (id === open) render();
    },
  };
}
