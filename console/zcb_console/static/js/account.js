



import { T, t } from './texts.js';
import { now } from './time.js';
import { sessionEnds, daysLeft, warnsOfEnd } from './expiry.js';
import { $, show } from './ui.js';

const CODE_KEY = 'zcb.console.codeAt';
const STATE_STALE_MS = 6 * 3600 * 1000;



export function initAccount(deps) {
  const el = { bar: $('session-bar'), notice: $('menu-device-new'), menuButton: $('menu-button') };
  let end = null;
  let askedAt = 0;
  let asking = false;

  function lastCode() {
    try {
      const value = Number(window.localStorage.getItem(CODE_KEY));
      return value > 0 ? value / 1000 : null;
    } catch (e) {
      return null;
    }
  }

  function render() {
    const seconds = now() / 1000;
    const warn = warnsOfEnd(end, seconds);
    if (warn) {
      const days = daysLeft(end.ends, seconds);
      el.bar.textContent = days <= 1 ? T.sessionEndsSoon : t('sessionEnds', { days: days });
    }
    if (el.bar.hidden === warn) {
      show(el.bar, warn);
      deps.changed();
    }
  }

  async function refresh() {
    if (asking) return;
    asking = true;
    try {
      end = sessionEnds(await deps.api.authState(), lastCode());
      askedAt = now();
      render();
    } catch (err) {

    }
    asking = false;
  }

  el.bar.addEventListener('click', async function () {
    if (!(await deps.code())) return;
    deps.toast(T.sessionExtended);
  });

  return {

    look: function () {
      if (now() - askedAt >= STATE_STALE_MS) refresh();
    },

    codeGiven: function () {
      try {
        window.localStorage.setItem(CODE_KEY, String(now()));
      } catch (e) {

      }
      refresh();
    },

    onDevice: function (data) {
      if (!data || data.what !== 'enrolled') return;
      const name = data.device && typeof data.device.name === 'string' ? data.device.name : '';
      const text = t('deviceEnrolled', { name: name || T.deviceUnnamed });
      deps.toast(text);
      el.notice.textContent = text;
      show(el.notice, true);
      el.menuButton.classList.add('has-notice');
    },

    menuOpened: function () { el.menuButton.classList.remove('has-notice'); },
  };
}
