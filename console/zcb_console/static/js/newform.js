




import { BACKENDS, BACKEND_ORDER } from './config.js';
import { T, t } from './texts.js';
import { dirName } from './convs.js';
import { formatStamp } from './time.js';
import { normalizeChoices, modelsOf, effortsOf, attachTitle, sessionsOffered, sessionsCount } from './choices.js';
import { HUB, usable, firstChoice, isAway, parentDir, joinDir } from './machines.js';
import { $, show, make } from './ui.js';

const SEARCH_WAIT_MS = 300;
const MACHINE_KEY = 'zcb.console.machine';






export function initNewForm(deps) {
  const el = {
    machineField: $('new-machine-field'),
    machine: $('new-machine'),
    layer: $('new-layer'),
    board: $('new-board'),
    form: $('new-form'),
    tabs: $('new-tabs'),
    tabNew: $('new-tab-new'),
    tabAttach: $('new-tab-attach'),
    paneNew: $('new-pane'),
    paneAttach: $('attach-pane'),
    backends: $('new-backends'),
    cwd: $('new-cwd'),
    dirs: $('new-dirs'),
    subdirsBox: $('new-subdirs-box'),
    subdirsHead: $('new-subdirs-head'),
    subdirs: $('new-subdirs'),
    subdirsNote: $('new-subdirs-note'),
    dirsNote: $('new-dirs-note'),
    modelField: $('new-model-field'),
    model: $('new-model'),
    effortField: $('new-effort-field'),
    effort: $('new-effort'),
    name: $('new-name'),
    search: $('attach-search'),
    filter: $('attach-backend'),
    list: $('attach-list'),
    note: $('attach-note'),
    more: $('attach-more'),
    title: $('attach-title'),
    error: $('new-error'),
    cancel: $('new-cancel'),
    submit: $('new-submit'),
  };

  let choices = normalizeChoices(null, BACKEND_ORDER);
  let known = false;
  let tab = 'new';
  let busy = false;
  let asked = 0;

  let sessions = [];
  let chosen = null;
  let offset = 0;
  let searchTimer = null;
  let searched = 0;
  let machine = HUB;



  function machines() {
    return deps.machines ? deps.machines() : [];
  }



  function machineParam() {
    return machine === HUB ? undefined : machine;
  }



  function nothingThere() {
    const count = usable(machines()).length;
    if (!count) return T.noMachine;
    return count > 1 && isAway(machines(), machine) ? T.newMachineAway : '';
  }

  function lastMachine() {
    try {
      return Number(window.localStorage.getItem(MACHINE_KEY)) || null;
    } catch (e) {
      return null;
    }
  }

  function rememberMachine() {
    try {
      window.localStorage.setItem(MACHINE_KEY, String(machine));
    } catch (e) {

    }
  }

  function renderMachines() {
    const list = usable(machines());
    el.machine.textContent = '';

    if (list.length > 1) list.forEach(function (entry) {
      const option = make('option', '', entry.connected ? entry.name : t('machineAwayOption', { name: entry.name }));
      option.value = String(entry.id);
      el.machine.appendChild(option);
    });
    const first = firstChoice(machines(), lastMachine());
    machine = first === null ? HUB : first;
    el.machine.value = String(machine);
    show(el.machineField, list.length > 1);
  }

  function error(text) {
    el.error.textContent = text || '';
    show(el.error, !!text);
  }

  function backendName(id) {
    return Object.prototype.hasOwnProperty.call(BACKENDS, id) ? BACKENDS[id].name : id;
  }

  function backend() {
    const checked = el.backends.querySelector('input[name="backend"]:checked');
    return checked ? checked.value : null;
  }



  function fillSelect(select, items, value) {
    select.textContent = '';
    const first = make('option', '', T.newDefault);
    first.value = '';
    select.appendChild(first);
    items.forEach(function (item) {
      const option = make('option', '', item.label);
      option.value = item.id;
      select.appendChild(option);
    });
    select.value = items.some(function (item) { return item.id === value; }) ? value : '';
  }


  function renderEfforts() {
    const efforts = effortsOf(choices, backend(), el.model.value);
    fillSelect(el.effort, efforts.map(function (name) { return { id: name, label: name }; }), el.effort.value);
    show(el.effortField, efforts.length > 0);
  }

  function renderModels() {
    const models = modelsOf(choices, backend());
    fillSelect(el.model, models, el.model.value);
    show(el.modelField, models.length > 0);
    renderEfforts();
  }

  function renderBackends() {
    const before = backend();
    Array.prototype.slice.call(el.backends.querySelectorAll('.segment')).forEach(function (node) { node.parentNode.removeChild(node); });
    choices.backends.forEach(function (entry, i) {
      const label = make('label', 'segment');
      const input = make('input');
      input.type = 'radio';
      input.name = 'backend';
      input.value = entry.id;
      input.checked = before ? entry.id === before : i === 0;
      const mark = make('span');
      deps.markInto(mark, entry.id);
      label.appendChild(input);
      label.appendChild(mark);
      label.appendChild(make('span', 'segment-name', backendName(entry.id)));
      el.backends.appendChild(label);
    });
    if (!backend() && el.backends.querySelector('input')) el.backends.querySelector('input').checked = true;
    markSegments();
  }

  function markSegments() {
    Array.prototype.forEach.call(el.backends.querySelectorAll('.segment'), function (node) {
      node.classList.toggle('is-on', node.querySelector('input').checked);
    });
  }

  function markDirs() {
    const value = el.cwd.value.trim();
    Array.prototype.forEach.call(el.dirs.children, function (row) {
      row.setAttribute('aria-pressed', row.dataset.path === value ? 'true' : 'false');
    });
  }

  function renderDirs() {
    el.dirs.textContent = '';
    choices.dirs.forEach(function (dir) {
      const row = make('button', 'dir-row');
      row.type = 'button';
      row.dataset.path = dir.path;
      row.dataset.kind = dir.kind;
      const head = make('span', 'dir-name', dirName(dir.path) || dir.path);
      if (dir.kind === 'root') head.appendChild(make('span', 'dir-tag', T.newDirRoot));
      row.appendChild(head);
      row.appendChild(make('span', 'dir-path', dir.path));
      el.dirs.appendChild(row);
    });
    show(el.dirs, choices.dirs.length > 0);
    markDirs();
  }



  let listing = 0;
  let top = '';

  function subdirsNote(text) {
    el.subdirsNote.textContent = text || '';
    show(el.subdirsNote, !!text);
  }

  function subdirRow(path, label, up) {
    const row = make('button', up ? 'dir-row subdir-row subdir-up' : 'dir-row subdir-row');
    row.type = 'button';
    row.dataset.path = path;
    row.appendChild(make('span', 'dir-name', label));
    return row;
  }

  async function listSubdirs(path) {
    const mine = ++listing;
    el.subdirsHead.textContent = t('newSubdirsOf', { name: dirName(path) || path });
    el.subdirs.textContent = '';
    subdirsNote(T.newSubdirsLoading);
    show(el.subdirsBox, true);
    let data;
    try {
      data = await deps.api.dirs(path, machineParam());
    } catch (err) {
      if (mine !== listing) return;
      if (err.status === 401) return deps.handleError(err);
      subdirsNote(deps.errorText(err));
      return;
    }
    if (mine !== listing) return;
    const names = Array.isArray(data.dirs) ? data.dirs.filter(function (name) { return typeof name === 'string' && name; }) : [];
    const base = typeof data.path === 'string' && data.path ? data.path : path;

    if (base !== top) el.subdirs.appendChild(subdirRow(parentDir(base), T.newSubdirsUp, true));
    names.forEach(function (name) { el.subdirs.appendChild(subdirRow(joinDir(base, name), name, false)); });
    subdirsNote(data.cut ? T.newSubdirsCut : names.length ? '' : T.newSubdirsNone);
  }

  function hideSubdirs() {
    listing += 1;
    show(el.subdirsBox, false);
    el.subdirs.textContent = '';
  }

  function dirsNote(text) {
    el.dirsNote.textContent = text || '';
    show(el.dirsNote, !!text);
  }

  async function loadChoices() {
    const mine = asked;
    if (nothingThere()) {

      dirsNote(nothingThere());
      renderBackends();
      renderModels();
      renderDirs();
      return;
    }
    dirsNote(choices.dirs.length ? '' : T.newChoicesLoading);
    try {
      const data = await deps.api.choices(machineParam());
      if (mine !== asked) return;
      choices = normalizeChoices(data, BACKEND_ORDER);
      known = true;
      dirsNote(choices.dirs.length ? '' : T.newNoDirs);
    } catch (err) {
      if (err.status === 401) return deps.handleError(err);
      if (mine !== asked) return;


      if (err.code === 'BOT_TIMEOUT') dirsNote(known ? T.newChoicesLateStale : T.newChoicesLate);
      else dirsNote(known ? T.newChoicesStale : T.newChoicesFailed);
    }
    renderBackends();
    renderModels();
    renderDirs();
  }



  function note(text) {
    el.note.textContent = text || '';
    show(el.note, !!text);
  }

  function choose(session) {
    chosen = session;
    Array.prototype.forEach.call(el.list.children, function (item) {
      item.firstChild.setAttribute('aria-pressed', item.firstChild.dataset.id === (session ? session.session_id : '') ? 'true' : 'false');
    });

    el.title.value = session ? attachTitle(session.title) : '';
    el.submit.disabled = busy || (tab === 'attach' && !chosen);
  }

  function sessionRow(session) {
    const item = make('li', 'attach-item');
    const row = make('button', 'attach-row');
    row.type = 'button';
    row.dataset.id = session.session_id;
    row.setAttribute('aria-pressed', 'false');
    const mark = make('span');
    deps.markInto(mark, session.backend);
    const main = make('span', 'attach-main');
    main.appendChild(make('span', 'attach-name', session.title || T.untitled));
    const where = make('span', 'attach-where', dirName(session.cwd) || T.noDirectory);
    where.setAttribute('title', session.cwd || '');
    main.appendChild(where);
    row.appendChild(mark);
    row.appendChild(main);
    row.appendChild(make('span', 'attach-time', formatStamp(session.last_ts, false)));
    row.addEventListener('click', function () { choose(session); });
    item.appendChild(row);
    return item;
  }


  async function loadSessions(more) {
    const mine = ++searched;
    const form = asked;
    if (!more) {
      offset = 0;
      sessions = [];
      el.list.textContent = '';
      choose(null);
    }
    show(el.more, false);
    if (nothingThere()) return note(nothingThere());
    note(T.attachLoading);
    let data;
    try {
      data = await deps.api.sessions({ q: el.search.value.trim() || undefined, backend: el.filter.value || undefined,
        offset: offset || undefined, machine: machineParam() });
    } catch (err) {
      if (err.status === 401) return deps.handleError(err);
      if (mine !== searched || form !== asked) return;
      note(T.attachFailed + deps.errorText(err));
      show(el.more, true);
      return;
    }
    if (mine !== searched || form !== asked) return;
    const got = sessionsOffered(data);
    offset += sessionsCount(data);
    got.forEach(function (session) {

      if (sessions.some(function (other) { return other.session_id === session.session_id && other.backend === session.backend; })) return;
      sessions.push(session);
      el.list.appendChild(sessionRow(session));
    });
    const hasMore = data.has_more === true;


    note(sessions.length ? '' : hasMore ? T.attachStillReading : T.attachNone);
    show(el.more, hasMore);
  }



  function setTab(name) {
    tab = name === 'attach' && deps.isOwner() ? 'attach' : 'new';
    const attach = tab === 'attach';
    show(el.paneNew, !attach);
    show(el.paneAttach, attach);
    el.tabNew.setAttribute('aria-selected', attach ? 'false' : 'true');
    el.tabAttach.setAttribute('aria-selected', attach ? 'true' : 'false');
    el.submit.textContent = attach ? T.attach : T.create;
    el.submit.disabled = busy || (attach && !chosen);
    error('');
    if (attach && !sessions.length && !searched) loadSessions(false);
  }

  function close() {
    deps.layers.close(el.layer);
  }

  function working(on, label) {
    busy = on;
    el.submit.disabled = on || (tab === 'attach' && !chosen);
    el.submit.textContent = on ? label : tab === 'attach' ? T.attach : T.create;
  }

  async function create() {
    if (!usable(machines()).length) return error(T.noMachine);
    const cwd = el.cwd.value.trim();
    if (!cwd) {
      error(T.newCwdMissing);
      el.cwd.focus();
      return;
    }
    const body = { backend: backend() || BACKEND_ORDER[0], cwd: cwd };
    if (machineParam() !== undefined) body.machine = machine;
    const title = el.name.value.trim();
    if (title) body.title = title;
    if (el.model.value) body.model = el.model.value;
    const effort = el.modelField.hidden || el.effortField.hidden ? '' : el.effort.value;
    if (effort) body.effort = effort;
    working(true, T.creating);
    try {
      const data = await deps.api.newConversation(body);
      rememberMachine();
      close();
      await deps.created(data.conversation, data.bot_away === true);
    } catch (err) {
      if (err.status === 401) deps.handleError(err);
      else error(deps.errorText(err));
    }
    working(false);
  }

  async function attach() {
    if (!chosen) return;
    const body = { backend: chosen.backend, session_id: chosen.session_id };
    if (machineParam() !== undefined) body.machine = machine;
    const title = el.title.value.trim();
    if (title) body.title = title;
    working(true, T.attaching);
    try {
      const data = await deps.api.attach(body);
      rememberMachine();
      close();
      await deps.created(data.conversation, data.bot_away === true);
    } catch (err) {
      if (err.status === 401) deps.handleError(err);
      else error(deps.errorText(err));
    }
    working(false);
  }

  el.form.addEventListener('submit', function (event) {
    event.preventDefault();
    if (busy) return;
    error('');
    if (tab === 'attach') attach();
    else create();
  });
  el.cancel.addEventListener('click', close);

  el.machine.addEventListener('change', function () {
    machine = Number(el.machine.value) || HUB;
    asked += 1;
    choices = normalizeChoices(null, BACKEND_ORDER);
    known = false;
    el.cwd.value = '';
    hideSubdirs();
    error('');
    renderDirs();
    sessions = [];
    searched = 0;
    if (tab === 'attach') loadSessions(false);
    else choose(null);
    loadChoices();
  });
  el.tabNew.addEventListener('click', function () { setTab('new'); });
  el.tabAttach.addEventListener('click', function () { setTab('attach'); });
  el.backends.addEventListener('change', function () {
    markSegments();
    renderModels();
  });
  el.model.addEventListener('change', renderEfforts);
  el.cwd.addEventListener('input', markDirs);
  el.dirs.addEventListener('click', function (event) {
    const row = event.target.closest && event.target.closest('.dir-row');
    if (!row) return;

    el.cwd.value = row.dataset.path;
    markDirs();
    error('');

    top = row.dataset.path;
    listSubdirs(row.dataset.path);




    if (row.dataset.kind !== 'root') return;
    el.cwd.focus();
    el.cwd.setSelectionRange(el.cwd.value.length, el.cwd.value.length);
    el.cwd.scrollLeft = el.cwd.scrollWidth;
  });
  el.subdirs.addEventListener('click', function (event) {
    const row = event.target.closest && event.target.closest('.subdir-row');
    if (!row) return;
    el.cwd.value = row.dataset.path;
    markDirs();
    error('');
    listSubdirs(row.dataset.path);
  });
  el.search.addEventListener('input', function () {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () { loadSessions(false); }, SEARCH_WAIT_MS);
  });
  el.filter.addEventListener('change', function () {
    clearTimeout(searchTimer);
    loadSessions(false);
  });
  el.more.addEventListener('click', function () { loadSessions(true); });


  BACKEND_ORDER.forEach(function (id) {
    const option = make('option', '', BACKENDS[id].name);
    option.value = id;
    el.filter.appendChild(option);
  });
  renderBackends();
  renderModels();

  el.board.addEventListener('click', function () {
    deps.layers.close(el.layer);
    deps.newBoard();
  });

  return {

    open: function () {
      asked += 1;
      searched = 0;
      sessions = [];
      chosen = null;
      offset = 0;
      clearTimeout(searchTimer);
      el.cwd.value = '';
      hideSubdirs();
      el.name.value = '';
      el.search.value = '';
      el.filter.value = '';
      el.title.value = '';
      el.list.textContent = '';
      el.model.value = '';
      renderMachines();
      working(false);
      show(el.tabs, deps.isOwner());
      show(el.board, deps.isOwner());
      setTab('new');
      renderDirs();
      deps.layers.open(el.layer, function () { asked += 1; });


      if (window.matchMedia('(hover: hover) and (pointer: fine)').matches) el.cwd.focus();
      loadChoices();
    },
    close: close,
  };
}
