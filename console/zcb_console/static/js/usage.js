


import { T, t } from './texts.js';
import { formatStamp, now } from './time.js';
import { renderBody } from './render.js';
import { normalizeUsage, usageAsksAgain, USAGE_AGAIN_MS } from './records.js';
import { HUB, usable } from './machines.js';
import { $, show, make } from './ui.js';

const TICK_MS = 5000;



export function initUsage(deps) {
  const el = {
    machineField: $('usage-machine-field'),
    machine: $('usage-machine'),
    layer: $('usage-layer'),
    note: $('usage-note'),
    body: $('usage-body'),
    refresh: $('usage-refresh'),
    close: $('usage-close'),
  };
  let began = 0;
  let shown = null;
  let token = 0;
  let timer = null;
  let ticker = null;


  let only = null;

  function machineParam() {
    const id = only !== null ? only : Number(el.machine.value) || HUB;
    return id === HUB ? undefined : id;
  }

  function renderMachines() {
    const list = usable(deps.machines ? deps.machines() : []);
    const before = el.machine.value;
    only = list.length === 1 ? list[0].id : null;
    el.machine.textContent = '';

    if (list.length > 1) list.forEach(function (entry) {
      const option = make('option', '', entry.connected ? entry.name : t('machineAwayOption', { name: entry.name }));
      option.value = String(entry.id);
      el.machine.appendChild(option);
    });
    if (list.some(function (entry) { return String(entry.id) === before; })) el.machine.value = before;
    show(el.machineField, list.length > 1);
  }

  function note(text) {
    el.note.textContent = text || '';
    show(el.note, !!text);
  }

  function stop() {
    clearTimeout(timer);
    clearInterval(ticker);
  }

  function clear() {
    el.body.textContent = '';
    shown = null;
  }


  function reading() {
    const waited = Math.round((now() - began) / 1000);
    note((shown === null ? T.usageLoading : t('usagePendingOld', { time: shown })) +
      (waited >= TICK_MS / 1000 ? t('usageWaited', { n: waited }) : ''));
  }

  async function load() {
    const mine = token;
    el.refresh.disabled = true;
    let usage;
    try {
      usage = normalizeUsage(await deps.api.usage(machineParam()));
    } catch (err) {
      if (mine !== token) return;
      stop();
      el.refresh.disabled = false;
      if (err.status === 401) return deps.handleError(err);


      const none = err.status === 404 && !usable(deps.machines ? deps.machines() : []).length;
      note(none ? T.noMachine : T.usageFailed + deps.errorText(err));
      return;
    }
    if (mine !== token) return;
    if (usage.text) {
      shown = formatStamp(usage.at, true);
      el.body.textContent = '';
      el.body.appendChild(renderBody(usage.text));
    }
    if (usageAsksAgain(usage, now() - began)) {

      reading();
      timer = setTimeout(load, USAGE_AGAIN_MS);
      return;
    }
    stop();
    el.refresh.disabled = false;
    if (usage.pending) note(shown === null ? T.usageStill : t('usageStillOld', { time: shown }));
    else note(usage.at === null ? '' : t('usageAt', { time: shown }));
  }

  function start() {
    stop();
    token += 1;
    began = now();
    reading();
    ticker = setInterval(reading, TICK_MS);
    load();
  }

  function close() {
    deps.layers.close(el.layer);
  }

  el.refresh.addEventListener('click', start);
  el.machine.addEventListener('change', function () {
    clear();
    start();
  });
  el.close.addEventListener('click', close);

  return {
    open: function () {
      clear();
      renderMachines();
      deps.layers.open(el.layer, function () {
        stop();
        token += 1;
      });
      start();
    },
  };
}
