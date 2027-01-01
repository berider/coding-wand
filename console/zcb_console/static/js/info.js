


import { T, t, KEEPALIVE_LABELS, STATE_LABELS } from './texts.js';




export function sessionMissing(conversation, info, botReplied) {
  if (!conversation || conversation.backend === null || conversation.backend === undefined) return false;
  return !!info && info.bound === false && !!botReplied;
}

function own(table, key) {
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : null;
}


export function formatTokens(n) {
  if (typeof n !== 'number' || !isFinite(n) || n < 0) return '';
  if (n < 1000) return String(Math.round(n));
  if (n < 10000) return (Math.round(n / 100) / 10) + 'k';
  if (n < 1000000) return Math.round(n / 1000) + 'k';
  return (Math.round(n / 100000) / 10) + 'M';
}


export function contextText(context) {
  if (!context || typeof context.used !== 'number') return '';
  const used = formatTokens(context.used);
  if (typeof context.limit !== 'number' || context.limit <= 0) return used;
  return t('infoContextOf', { used: used, limit: formatTokens(context.limit),
    percent: Math.round(context.used / context.limit * 100) });
}

function plain(value) {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' && isFinite(value)) return String(value);
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  return '';
}


const KNOWN = ['bound', 'backend', 'cwd', 'model', 'effort', 'permission', 'context', 'keepalive', 'account', 'state',
  'queued', 'session_id'];




export function infoRows(info, names) {
  const data = info && typeof info === 'object' ? info : {};
  const rows = [];
  function row(key, label, value, mono) {
    if (value) rows.push({ key: key, label: label, value: value, mono: !!mono });
  }
  row('backend', T.infoBackend, own(names || {}, data.backend) || plain(data.backend));
  row('cwd', T.infoCwd, plain(data.cwd), true);
  row('model', T.infoModel, plain(data.model), true);
  row('effort', T.infoEffort, plain(data.effort));
  row('permission', T.infoPermission, plain(data.permission));
  row('context', T.infoContext, contextText(data.context));
  row('keepalive', T.infoKeepalive, own(KEEPALIVE_LABELS, data.keepalive) || plain(data.keepalive));
  row('account', T.infoAccount, plain(data.account));
  row('state', T.infoState, own(STATE_LABELS, data.state) || plain(data.state));
  if (typeof data.queued === 'number' && data.queued > 0) row('queued', T.infoQueued, t('infoQueuedN', { n: data.queued }));
  row('session_id', T.infoSessionId, plain(data.session_id), true);
  Object.keys(data).sort().forEach(function (key) {
    if (KNOWN.indexOf(key) < 0) row(key, key, plain(data[key]));
  });
  return rows;
}
