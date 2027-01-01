




import { T, t, learnActionLabels, PREVIEW_WORDS } from './texts.js';
import { normalizeButtons, buttonLabel, labelsOf } from './buttons.js';
import { filePicks } from './files.js';
import { boardPicks } from './boards.js';
import { $, show, make } from './ui.js';

const MAX_PICKS = 20;
const ASKED_MS = 5000;




const ASK_FIRST = { close: 'closeAsk', discard: 'discardAsk' };

function confirmText(row) {
  return Object.prototype.hasOwnProperty.call(ASK_FIRST, row.name) ? T[ASK_FIRST[row.name]] : t('confirmRow', { label: row.label });
}


export function looksOnly(row, value) {
  if (row.name !== 'rewind' && row.name !== 'restore') return false;
  const words = String(value || '').trim().split(/\s+/);
  const last = (words[words.length - 1] || '').toLowerCase();
  return PREVIEW_WORDS.indexOf(last) >= 0;
}






export function initTools(deps) {
  const el = {
    layer: $('tools-layer'),
    note: $('tools-note'),
    groups: $('tools-groups'),
    close: $('tools-close'),
    lock: $('tool-lock'),
  };
  const known = new Map();
  let open = null;
  let asked = 0;

  function note(text) {
    el.note.textContent = text || '';
    show(el.note, !!text);
  }


  function lock() {
    const icon = el.lock.cloneNode(true);
    icon.removeAttribute('id');
    icon.removeAttribute('hidden');
    return icon;
  }

  function group(name, buttons) {
    const box = make('section', 'tools-group');
    box.appendChild(make('h3', 'tools-group-name', name));
    const grid = make('div', 'tools-grid');
    buttons.forEach(function (button) { grid.appendChild(button); });
    box.appendChild(grid);
    return box;
  }

  function render(list) {
    el.groups.textContent = '';

    const file = make('button', 'tool tool-file', T.attachFile);
    file.type = 'button';
    file.addEventListener('click', function () {
      close();
      deps.chooseFiles();
    });
    el.groups.appendChild(file);
    list.groups.forEach(function (entry) {

      const rows = entry.rows.filter(function (row) { return row.name !== 'board' || deps.boardsIn(open) !== null; });
      if (!rows.length) return;
      el.groups.appendChild(group(entry.label, rows.map(function (row) {
        const button = make('button', 'tool', buttonLabel(row));
        button.type = 'button';
        button.dataset.name = row.name;
        if (row.fresh) {
          button.appendChild(lock());
          button.setAttribute('title', T.needsCode);
          button.setAttribute('aria-label', t('needsCodeLabel', { label: buttonLabel(row) }));
        }
        button.addEventListener('click', function () { press(row); });
        return button;
      })));
    });
    if (list.custom.length) {
      el.groups.appendChild(group(T.buttonsCustom, list.custom.map(function (custom) {
        const button = make('button', 'tool tool-custom', custom.label);
        button.type = 'button';
        button.addEventListener('click', function () { pressCustom(custom); });
        return button;
      })));
    }
    if (!list.groups.length && !list.custom.length) note(T.toolsEmpty);
  }

  function close() {
    deps.layers.close(el.layer);
  }


  function act(conversation, row, args) {
    return deps.withCode(function () { return deps.api.action(conversation, row.name, args); }).then(deps.posted);
  }



  function picks(conversation, name, text) {
    const rows = [].concat.apply([], known.get(conversation).groups.map(function (entry) { return entry.rows; }));
    const row = rows.filter(function (one) { return one.name === name; })[0];
    if (name === 'board') return boardPicks(row ? row.boards : [], deps.boardsIn(conversation) || [], text);
    const conv = deps.conversation(conversation);
    return filePicks(row ? row.files : [], conv ? conv.cwd : '', text, MAX_PICKS);
  }



  const asking = new Set();


  async function sendFile(conversation, path) {
    const key = conversation + ' ' + path;
    if (asking.has(key)) return;
    asking.add(key);
    try {
      await act(conversation, { name: 'send' }, path);
    } catch (err) {
      asking.delete(key);
      if (err.code !== 'CANCELLED') deps.handleError(err);
      return;
    }
    deps.toast(T.sendAsked);
    setTimeout(function () { asking.delete(key); }, ASKED_MS);
  }

  async function press(row) {
    const conversation = open;
    if (conversation === null) return;
    close();
    if (row.args !== 'none') {

      deps.dialogs.line({
        title: row.label,
        hint: row.files && row.files.length ? '' : row.hint,
        ok: T.run,
        required: row.args === 'required',
        maxLength: 500,
        picks: row.files || row.boards ? function (text) { return picks(conversation, row.name, text); } : null,
        placeholder: row.files && row.files.length ? T.sendPlaceholder : '',
        noPick: row.boards ? T.boardNoPick : T.sendNoPick,
        errorText: function (err) { return err.code === 'CANCELLED' ? '' : deps.errorText(err); },
        run: async function (value) {


          if (row.confirm && !looksOnly(row, value) &&
              !(await deps.dialogs.ask({ text: confirmText(row, value), detail: value || undefined, yes: row.label, danger: true }))) {
            return;
          }
          try {
            await act(conversation, row, value);
          } catch (err) {
            if (err.status === 401) deps.handleError(err);
            throw err;
          }
        },
      });
      return;
    }
    if (row.confirm || Object.prototype.hasOwnProperty.call(ASK_FIRST, row.name)) {
      if (!(await deps.dialogs.ask({ text: confirmText(row, undefined), yes: row.label, danger: true }))) return;
    }
    try {
      await act(conversation, row, undefined);
    } catch (err) {
      if (err.code !== 'CANCELLED') deps.handleError(err);
    }
  }

  async function pressCustom(custom) {
    const conversation = open;
    if (conversation === null) return;
    close();
    if (custom.confirm && !(await deps.dialogs.ask({ text: T.sendThis, detail: custom.text, yes: T.send }))) return;
    deps.send(conversation, custom.text);
  }

  el.close.addEventListener('click', close);

  return {

    open: async function (id) {
      open = id;
      const mine = ++asked;
      const before = known.get(id);
      note(before ? '' : T.toolsLoading);
      render(before || { groups: [], custom: [] });
      if (!before) note(T.toolsLoading);
      deps.layers.open(el.layer, function () { open = null; });
      try {
        const data = await deps.api.buttons(id);
        learnActionLabels(labelsOf(data));
        const list = normalizeButtons(data);
        known.set(id, list);
        deps.dialogs.repick();
        if (mine !== asked || open !== id) return;
        note('');
        render(list);
      } catch (err) {
        if (err.status === 401) return deps.handleError(err);
        if (mine === asked && open === id) note(t('toolsFailed', { why: deps.errorText(err) }));
      }
    },
    close: close,
    sendFile: sendFile,
  };
}
