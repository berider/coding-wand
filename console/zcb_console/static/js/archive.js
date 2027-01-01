



import { T, t } from './texts.js';
import { dirName } from './convs.js';
import { isBoard } from './boards.js';
import { deletedIn, formatStamp } from './time.js';
import { $, show, make } from './ui.js';



export function initArchive(deps) {
  const el = {
    layer: $('archive-layer'),
    close: $('archive-close'),
    note: $('archive-note'),
    list: $('archive-list'),
  };
  let asked = 0;

  function note(text) {
    el.note.textContent = text || '';
    show(el.note, !!text);
  }

  function row(conv) {
    const item = make('li', 'archive-item');
    item.dataset.id = String(conv.id);
    const main = make('span', 'archive-main');
    main.appendChild(make('span', 'archive-name', conv.title || T.untitled));

    const gone = deletedIn(conv.worker ? conv.worker.delete_ts : null);
    main.appendChild(make('span', 'archive-where', [isBoard(conv) ? T.boardName : dirName(conv.cwd), formatStamp(conv.last_ts, false), gone].filter(Boolean).join(' · ')));
    const error = make('p', 'archive-error');
    error.hidden = true;
    main.appendChild(error);
    item.appendChild(main);
    const out = make('button', 'button button-small archive-out', T.archiveOut);
    out.type = 'button';
    out.addEventListener('click', async function () {
      out.disabled = true;
      error.hidden = true;
      try {
        const answer = await deps.api.archive(conv.id, false);
        item.parentNode.removeChild(item);
        if (!el.list.children.length) note(T.archiveNone);
        deps.takenOut(answer.conversation);
        deps.toast(t('archivedOut', { title: conv.title || T.untitled }));
      } catch (err) {
        out.disabled = false;
        if (err.status === 401) return deps.handleError(err);
        error.textContent = deps.errorText(err);
        error.hidden = false;
      }
    });
    item.appendChild(out);
    return item;
  }

  async function load() {
    const mine = ++asked;
    el.list.textContent = '';
    note(T.archiveLoading);
    try {
      const data = await deps.api.archived();
      if (mine !== asked) return;
      const list = (Array.isArray(data.conversations) ? data.conversations : []).filter(function (c) {
        return c && typeof c.id === 'number' && c.archived;
      }).sort(function (a, b) { return (b.last_ts || 0) - (a.last_ts || 0); });
      list.forEach(function (conv) { el.list.appendChild(row(conv)); });
      note(list.length ? '' : T.archiveNone);
    } catch (err) {
      if (mine !== asked) return;
      if (err.status === 401) return deps.handleError(err);
      note(deps.errorText(err));
    }
  }

  el.close.addEventListener('click', function () { deps.layers.close(el.layer); });

  return {
    open: function () {
      deps.layers.open(el.layer);
      load();
    },
  };
}
