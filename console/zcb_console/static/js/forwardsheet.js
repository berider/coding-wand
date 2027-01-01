





import { T, t } from './texts.js';
import { newClientId } from './api.js';
import { dirName } from './convs.js';
import { findMachine, machineOf, several } from './machines.js';
import { storedAwayId } from './presence.js';
import { formatStamp } from './time.js';
import { forwardContent, forwardDraft, forwardTargets, overBy } from './forward.js';
import { $, show, make } from './ui.js';





export function initForwardSheet(deps) {
  const el = {
    layer: $('forward-layer'),
    close: $('forward-close'),
    find: $('forward-find'),
    list: $('forward-list'),
    none: $('forward-none'),
    text: $('forward-text'),
    note: $('forward-note'),
    send: $('forward-send'),
  };
  let chosen = null;
  let from = null;
  let sending = false;
  let attempt = null;

  function targets() {
    return forwardTargets(deps.conversations(), from, deps.machines(), el.find.value);
  }

  function rowFor(conv) {
    const item = make('li', 'forward-item');
    const button = make('button', 'forward-row');
    button.type = 'button';
    button.dataset.id = String(conv.id);
    button.setAttribute('role', 'option');
    button.appendChild(make('span', 'forward-name', conv.title || T.untitled));
    const machines = deps.machines();
    const machine = several(machines) ? findMachine(machines, machineOf(conv)) : null;
    const where = [machine ? machine.name : '', dirName(conv.cwd), formatStamp(conv.last_ts, false)].filter(Boolean);
    button.appendChild(make('span', 'forward-where', where.join(' · ')));
    button.addEventListener('click', function () {
      chosen = conv.id;
      mark();
      check();
    });
    item.appendChild(button);
    return item;
  }

  function mark() {
    Array.prototype.forEach.call(el.list.querySelectorAll('.forward-row'), function (button) {
      const on = Number(button.dataset.id) === chosen;
      button.classList.toggle('is-chosen', on);
      button.setAttribute('aria-selected', on ? 'true' : 'false');
    });
  }

  function renderList() {
    const list = targets();
    el.list.textContent = '';
    list.forEach(function (conv) { el.list.appendChild(rowFor(conv)); });

    mark();
    const none = list.length ? '' : el.find.value.trim() ? T.listNoMatch : T.forwardNone;
    el.none.textContent = none;
    show(el.none, !!none);
  }


  function check() {
    const content = forwardContent(el.text.value);
    const max = deps.maxChars();
    const over = overBy(content, max);
    let note = '';
    if (over) note = t('forwardTooLong', { n: Array.from(content).length, max: max, over: over });
    else if (chosen === null) note = T.forwardPick;
    el.note.textContent = note;
    el.note.classList.toggle('is-error', !!over);
    show(el.note, !!note);
    el.send.disabled = sending || !!over || chosen === null || !content.trim();
  }

  function close() {
    deps.layers.close(el.layer);
  }

  async function send() {
    const content = forwardContent(el.text.value);
    const target = chosen === null ? null : deps.conversations().filter(function (c) { return c.id === chosen; })[0];
    if (!target || sending || overBy(content, deps.maxChars()) || !content.trim()) return;
    sending = true;
    check();
    if (!attempt || attempt.target !== target.id || attempt.content !== content) {
      attempt = { target: target.id, content: content, clientId: newClientId() };
    }
    const clientId = attempt.clientId;
    try {
      const answer = await deps.withCode(function () { return deps.api.send(target.id, content, clientId, []); });
      sending = false;
      close();
      const title = target.title || T.untitled;
      const away = storedAwayId(answer) !== null;
      if (away) deps.away(machineOf(target));
      deps.toast(away ? t('forwardedAway', { title: title, away: T.storedAway }) : t('forwarded', { title: title }),
        function () { deps.open(target.id); });
    } catch (err) {
      sending = false;
      check();
      if (err.code === 'CANCELLED') return;
      if (err.status === 401) return deps.handleError(err);
      el.note.textContent = deps.errorText(err);
      el.note.classList.add('is-error');
      show(el.note, true);
    }
  }

  el.find.addEventListener('input', renderList);
  el.text.addEventListener('input', check);
  el.send.addEventListener('click', send);
  el.close.addEventListener('click', close);

  return {

    open: function (source, body) {
      from = source ? source.id : null;
      chosen = null;
      sending = false;
      attempt = null;
      el.find.value = '';
      el.text.value = forwardDraft(source ? source.title || T.untitled : '', body);
      renderList();
      check();
      deps.layers.open(el.layer);
      el.list.scrollTop = 0;
    },
  };
}
