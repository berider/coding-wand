


import { T, BUTTON_GROUPS } from './texts.js';

const ARGS = ['none', 'optional', 'required'];

function text(value) {
  return typeof value === 'string' ? value : '';
}






export function normalizeButtons(data) {
  const groups = [];
  const byId = {};
  Object.keys(BUTTON_GROUPS).forEach(function (id) {
    byId[id] = { id: id, label: BUTTON_GROUPS[id], rows: [] };
    groups.push(byId[id]);
  });
  const seen = {};
  (data && Array.isArray(data.builtin) ? data.builtin : []).forEach(function (row) {
    const name = row && text(row.name).trim();
    if (!name || Object.prototype.hasOwnProperty.call(seen, name)) return;
    seen[name] = true;
    const id = text(row.group) || 'other';
    if (!Object.prototype.hasOwnProperty.call(byId, id)) {
      byId[id] = { id: id, label: id === 'other' ? T.buttonsOther : id, rows: [] };
      groups.push(byId[id]);
    }
    const known = {
      name: name,
      label: text(row.label) || name,
      args: ARGS.indexOf(row.args) >= 0 ? row.args : 'optional',
      hint: text(row.hint),
      fresh: row.fresh === true,
      confirm: row.confirm === true,
    };

    if (Array.isArray(row.files)) known.files = row.files.filter(function (path) { return text(path) !== ''; });

    if (Array.isArray(row.boards)) known.boards = row.boards.filter(function (board) { return board && text(board.title) !== ''; });
    byId[id].rows.push(known);
  });
  const custom = [];
  (data && Array.isArray(data.custom) ? data.custom : []).forEach(function (button) {
    const label = button && text(button.label).trim();
    if (!label || !text(button.text)) return;
    custom.push({ label: label, text: button.text, confirm: button.confirm === true });
  });
  return { groups: groups.filter(function (group) { return group.rows.length; }), custom: custom };
}


export function buttonLabel(row) {
  return row.args === 'none' ? row.label : row.label + '…';
}


export function codeDigits(value) {
  const digits = String(value || '').replace(/[\s-]/g, '');
  return /^[0-9]{6}$/.test(digits) ? digits : '';
}



export function labelsOf(data) {
  const out = {};
  normalizeButtons(data).groups.forEach(function (group) {
    group.rows.forEach(function (row) { out[row.name] = row.label; });
  });
  return out;
}
