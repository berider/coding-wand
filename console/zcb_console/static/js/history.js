




import { T } from './texts.js';
import { formatStamp } from './time.js';
import { renderBody } from './render.js';
import { normalizeHistory } from './records.js';
import { $, show, make } from './ui.js';

const PAGE = 20;



export function initHistory(deps) {
  const el = {
    box: $('history'),
    more: $('history-more'),
    note: $('history-note'),
    turns: $('history-turns'),
    caption: $('history-caption'),
  };
  let conversation = null;
  let atStart = false;
  let cursor;
  let loading = false;
  let said = '';
  let token = 0;

  function paint() {
    const count = el.turns.children.length;
    const offered = conversation !== null && atStart && (count > 0 || deps.bound(conversation));
    show(el.box, offered);
    show(el.more, cursor !== null);
    el.more.disabled = loading;
    el.more.textContent = loading ? T.historyLoading : count ? T.historyMore : T.historyOpen;
    el.note.textContent = said;
    show(el.note, !!said);
    show(el.caption, count > 0);
  }

  function render() {
    deps.reflow(paint);
  }

  function turnNode(turn) {
    const node = make('div', 'past-turn');
    if (turn.user.trim()) {
      const asked = make('div', 'past-user');
      const body = make('div', 'body');
      body.appendChild(renderBody(turn.user));
      asked.appendChild(body);
      node.appendChild(asked);
    }
    if (turn.answer.trim()) {
      const body = make('div', 'body past-answer');
      body.appendChild(renderBody(turn.answer));
      node.appendChild(body);
    }
    const stamp = formatStamp(turn.ts, true);
    if (stamp || turn.cut) node.appendChild(make('p', 'past-meta', [stamp, turn.cut ? T.historyCut : ''].filter(function (part) { return part; }).join(' · ')));
    return node;
  }

  async function load() {
    if (loading || conversation === null || cursor === null) return;
    const mine = token;
    loading = true;
    said = '';
    render();
    let page = null;
    try {
      page = normalizeHistory(await deps.api.history(conversation, cursor, PAGE));
    } catch (err) {
      if (mine !== token) return;
      loading = false;
      if (err.status === 401) return deps.handleError(err);
      said = T.historyFailed + deps.errorText(err);
      render();
      return;
    }
    if (mine !== token) return;
    loading = false;
    const first = el.turns.children.length === 0;
    cursor = page.before;
    if (cursor === null) said = first && !page.turns.length ? T.historyNone : T.historyStart;
    deps.reflow(function () {

      const top = el.turns.firstChild;
      page.turns.forEach(function (turn) { el.turns.insertBefore(turnNode(turn), top); });
      paint();
    });
  }

  el.more.addEventListener('click', load);

  return {

    open: function (id) {
      token += 1;
      conversation = id;
      atStart = false;
      cursor = undefined;
      loading = false;
      said = '';
      el.turns.textContent = '';
      paint();
    },


    setAtStart: function (value) {
      if (atStart === !!value) return;
      atStart = !!value;
      paint();
    },

    refresh: render,
  };
}
