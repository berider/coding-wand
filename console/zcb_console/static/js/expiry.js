




export const WARN_DAYS = 14;


export const CODE_DAYS = 90;
const DAY = 86400;







export function sessionEnds(state, lastCode) {
  if (!state || typeof state !== 'object') return null;
  if (typeof state.session_ends === 'number' && isFinite(state.session_ends)) return { ends: state.session_ends, exact: true };
  const current = (Array.isArray(state.devices) ? state.devices : []).filter(function (device) {
    return device && device.current === true && typeof device.created === 'number';
  })[0];
  if (!current) return null;
  const from = Math.max(current.created, typeof lastCode === 'number' ? lastCode : 0);
  return { ends: from + CODE_DAYS * DAY, exact: false };
}


export function daysLeft(ends, now) {
  return Math.max(0, Math.ceil((ends - now) / DAY));
}



export function warnsOfEnd(end, now) {
  if (!end) return false;
  const left = end.ends - now;
  return left > 0 && left <= WARN_DAYS * DAY;
}
