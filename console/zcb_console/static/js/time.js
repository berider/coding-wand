


import { T, t, language } from './texts.js';

let clock = function () { return Date.now(); };


export function setClock(fn) {
  clock = fn || function () { return Date.now(); };
}

export function now() {
  return clock();
}

function pad(n) { return (n < 10 ? '0' : '') + n; }



function englishDate(d, thisYear) {
  const options = thisYear ? { month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric', year: 'numeric' };
  return new Intl.DateTimeFormat('en-US', options).format(d);
}




export function formatStamp(ts, withClock, nowMs) {
  if (typeof ts !== 'number' || !isFinite(ts) || ts <= 0) return '';
  const d = new Date(ts * 1000);
  const today = new Date(nowMs === undefined ? now() : nowMs);
  const hm = pad(d.getHours()) + ':' + pad(d.getMinutes());
  if (d.getFullYear() === today.getFullYear() && d.getMonth() === today.getMonth() && d.getDate() === today.getDate()) return hm;
  const thisYear = d.getFullYear() === today.getFullYear();
  const parts = { year: d.getFullYear(), month: d.getMonth() + 1, day: d.getDate() };
  const date = language() === 'en' ? englishDate(d, thisYear)
    : t(thisYear ? 'dateThisYear' : 'dateOtherYear', parts);
  return withClock ? date + ' ' + hm : date;
}





export function deletedIn(ts, nowMs) {
  if (typeof ts !== 'number' || !isFinite(ts) || ts <= 0) return '';
  const days = Math.ceil((ts * 1000 - (nowMs === undefined ? now() : nowMs)) / 86400000);
  return days > 1 ? t('archiveDeleteIn', { days: days }) : T.archiveDeleteSoon;
}
