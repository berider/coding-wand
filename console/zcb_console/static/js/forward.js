




import { t } from './texts.js';
import { isNotices, matchesSearch } from './convs.js';
import { isRemoved, machineOf } from './machines.js';



export function forwardBody(part, whole) {
  return String(part || '') || String(whole || '');
}


export function sourceLine(title) {
  return t('forwardFrom', { title: String(title || '') });
}


export function forwardDraft(title, body) {
  return sourceLine(title) + '\n\n' + String(body || '');
}


export function forwardContent(text) {
  return String(text || '').replace(/\s+$/, '');
}



export function overBy(content, max) {
  const n = Array.from(String(content || '')).length;
  return max > 0 && n > max ? n - max : 0;
}




export function forwardTargets(convs, openId, machines, query) {
  return (convs || []).filter(function (c) {
    return c && typeof c.id === 'number' && c.id !== openId && !c.archived && !isNotices(c) &&
      !isRemoved(machines, machineOf(c)) && matchesSearch(c, query);
  }).sort(function (a, b) {
    return (b.last_ts || 0) - (a.last_ts || 0) || b.id - a.id;
  });
}
