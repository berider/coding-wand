



import { BACKENDS, COMMANDS_STALE_MS, DEFAULT_LIMITS, WIDE_QUERY } from './config.js';
import { T, t, TEXT_SIZE_LABELS, WORKER_STATES, language, setLanguage } from './texts.js';
import { startLanguage, languageOfMe, keepLanguage, htmlLang } from './language.js';
import { TEXT_SIZES, readTextSize, writeTextSize, applyTextSize } from './textsize.js';
import { api, ApiError, uploadFile, discardUpload } from './api.js';
import { openEventStream } from './events.js';
import { formatStamp, now } from './time.js';
import { dirName, isNotices, mergeList, visibleConversations, workerOf, workerPlace, listRows, foldSummary, foldLabel,
  foldWarning, readFolds, writeFolds } from './convs.js';
import { isBoard, boardLast } from './boards.js';
import { normalizeCommands, commandsWanted } from './commands.js';
import { storedAwayId } from './presence.js';
import { machinesOfMe, readMachines, withPresence, knowsMachine, withAway, machineOf, findMachine, several, isAway, isRemoved, goneState, usable } from './machines.js';
import { installMathCopy } from './math.js';
import { copyText } from './render.js';
import { initBack } from './back.js';
import { initFilterBar } from './filterbar.js';
import { initLayers } from './layers.js';
import { initDialogs } from './dialogs.js';
import { initSession } from './session.js';
import { initConvMenu } from './convmenu.js';
import { wireLongPress } from './longpress.js';
import { initTools } from './tools.js';
import { initNewForm } from './newform.js';
import { initAsks } from './askpanel.js';
import { initTellCards } from './tellcard.js';
import { initMessageMenu } from './msgmenu.js';
import { initReader } from './reader.js';
import { initPreview } from './preview.js';
import { initForwardSheet } from './forwardsheet.js';
import { initSearch } from './search.js';
import { initArchive } from './archive.js';
import { searchText } from './searchhits.js';
import { titleFor, unreadCount, shouldSound, readSound, writeSound, initSound } from './notify.js';
import { initThread } from './thread.js';
import { initComposer } from './composer.js';
import { initAttachments } from './attachments.js';
import { initHistory } from './history.js';
import { initUsage } from './usage.js';
import { dropWatch, initRelease, isListAnswer, isMeAnswer, waitedOut, watchKeptNow } from './release.js';
import { initAccount } from './account.js';
import { $, show, make, fillTexts, initToast, svgIcon } from './ui.js';

const OPEN_KEY = 'zcb.console.open';
const BOOT_RETRY_MS = 3000;


function deviceStore() {
  try {
    return window.localStorage;
  } catch (e) {
    return null;
  }
}
let textSize = applyTextSize(document.documentElement, readTextSize(deviceStore()));



function useLanguage(lang) {
  setLanguage(lang);
  document.documentElement.lang = htmlLang(lang);
}
useLanguage(startLanguage(deviceStore(), navigator.language));

const el = {
  app: $('app'),
  boot: $('boot'),
  bootText: $('boot-text'),
  bootRetry: $('boot-retry'),
  connBar: $('conn-bar'),
  botBar: $('bot-bar'),
  shell: $('shell'),
  appName: $('app-name'),
  menuButton: $('menu-button'),
  newButton: $('new-button'),
  searchMessages: $('search-messages'),
  searchMessagesText: $('search-messages-text'),
  convScroll: $('conv-scroll'),
  convList: $('conv-list'),
  listNote: $('list-note'),
  convNone: $('conv-none'),
  conv: $('conv'),
  backButton: $('back-button'),
  convTitle: $('conv-title'),
  convMark: $('conv-mark'),
  convCli: $('conv-cli'),
  convMachine: $('conv-machine'),
  convGone: $('conv-gone'),
  convSub: $('conv-sub'),
  convDir: $('conv-dir'),
  convBusy: $('conv-busy'),
  composerWrap: $('composer-wrap'),
  noticesLine: $('notices-line'),
  boardLine: $('board-line'),
  threadStart: $('thread-start'),
  removedLine: $('removed-line'),
  menu: $('menu'),
  menuUser: $('menu-user'),
  menuPerson: $('menu-person'),
  menuDevice: $('menu-device'),
  menuVersion: $('menu-version'),
  menuVersionHere: $('menu-version-here'),
  menuMachines: $('menu-machines'),
  menuMachineList: $('menu-machine-list'),
  menuClose: $('menu-close'),
  menuUsage: $('menu-usage'),
  menuRelease: $('menu-release'),
  menuSearch: $('menu-search'),
  menuArchive: $('menu-archive'),
  textSizes: $('text-sizes'),
  menuTheme: $('menu-theme'),
  themeSteps: $('theme-steps'),
  soundSteps: $('sound-steps'),
  toast: $('toast'),
};

const state = {
  limits: DEFAULT_LIMITS,
  convs: new Map(),
  listLoaded: false,
  query: '',
  openId: null,
  commands: new Map(),
  stream: null,
  back: null,
  leaving: false,
  listTop: null,


  machines: [{ id: 1, name: '', connected: true, removed: false }],
  archivedOpen: null,
  archiving: null,
  role: '',
  folds: readFolds(deviceStore()),
};

const wide = window.matchMedia(WIDE_QUERY);
const toast = initToast(el.toast);
const layers = initLayers();
const dialogs = initDialogs(layers, {

  verify: function (code) {
    return api.verify(code).then(function (answer) {
      account.codeGiven();
      return answer;
    });
  },
  errorText: errorText,
  handleError: handleError,
});




function errorText(err) {
  if (err instanceof ApiError) {

    if (err.code === 'MACHINE_REMOVED') return T.machineRemoved;
    if (err.text) return err.text;
    if (err.code === 'NETWORK') return T.networkError;
  }
  return T.unknownError;
}


function toLogin() {
  if (state.leaving) return;
  state.leaving = true;
  if (state.stream) state.stream.close();
  dropWatch();
  location.assign('/auth/');
}





window.addEventListener('pageshow', function (event) {
  if (event.persisted) location.reload();
});

function handleError(err) {
  if (err instanceof ApiError && err.status === 401) {
    toLogin();
    return;
  }
  toast(errorText(err));
}




async function withCode(action) {
  try {
    return await action();
  } catch (err) {
    if (!(err instanceof ApiError) || err.code !== 'REVERIFY') throw err;
  }
  if (!(await dialogs.code())) throw new ApiError(0, 'CANCELLED', '');
  return action();
}



const rows = new Map();


function markInto(node, backend, board) {
  const known = Object.prototype.hasOwnProperty.call(BACKENDS, backend) ? BACKENDS[backend] : null;
  if (board || backend === null) {
    node.className = 'mark mark-' + (board ? 'board' : 'notices');
    node.textContent = board ? T.boardMark : T.noticesMark;
    node.setAttribute('title', board ? T.boardName : T.noticesName);
    return;
  }
  node.className = 'mark mark-' + (known ? backend : 'none');
  node.textContent = known ? known.mark : '–';
  node.setAttribute('title', known ? known.name : T.noBackend);
}

function buildRow() {
  const item = make('li', 'conv-item');
  const button = make('button', 'conv-row');
  button.type = 'button';
  const main = make('span', 'conv-main');
  const line = make('span', 'conv-line');
  const pin = make('span', 'conv-pin');
  pin.setAttribute('role', 'img');
  pin.setAttribute('aria-label', T.pinned);
  pin.setAttribute('title', T.pinned);
  pin.appendChild(svgIcon('i-pin'));
  pin.hidden = true;
  line.appendChild(pin);
  line.appendChild(make('span', 'conv-name'));
  const worker = make('span', 'conv-worker');
  worker.hidden = true;
  line.appendChild(worker);
  main.appendChild(line);

  const place = make('span', 'conv-place');
  const machine = make('span', 'conv-machine');
  machine.hidden = true;
  place.appendChild(machine);
  const gone = make('span', 'conv-gone');
  gone.hidden = true;
  place.appendChild(gone);
  place.appendChild(make('span', 'conv-where'));
  main.appendChild(place);
  const side = make('span', 'conv-side');
  side.appendChild(make('span', 'conv-time'));
  const flags = make('span', 'conv-flags');
  const busy = make('span', 'flag-busy');
  busy.appendChild(make('span', 'spinner'));
  busy.appendChild(make('span', 'busy-on', T.busy));
  busy.appendChild(make('span', 'busy-off', T.busyAway));
  const unread = make('span', 'flag-unread');
  unread.setAttribute('role', 'img');
  unread.setAttribute('aria-label', T.unread);
  unread.setAttribute('title', T.unread);
  flags.appendChild(busy);
  flags.appendChild(unread);
  side.appendChild(flags);
  button.appendChild(make('span', 'mark'));
  button.appendChild(main);
  button.appendChild(side);
  item.appendChild(button);
  return item;
}


function fillRow(row, conv, under) {
  asks.rowMark(row.item, conv);
  const worker = workerOf(conv);
  const machine = machineLabel(conv);
  const gone = goneOf(conv);
  const parent = worker && worker.of !== conv.id ? state.convs.get(worker.of) : null;
  const place = isBoard(conv) ? (lasts.get(conv.id) || {}).text || T.boardName
    : isNotices(conv) ? T.noticesName
    : dirName(conv.cwd) || (worker ? workerPlace(worker, parent) : T.noDirectory);
  const shown = JSON.stringify([conv.title, conv.backend, conv.cwd, formatStamp(conv.last_ts, false), !!conv.busy,
    !!conv.unread, conv.id === state.openId, !!conv.pinned, worker, !!under, machine, place, gone]);
  if (row.shown === shown) return;
  row.shown = shown;
  const button = row.item.firstChild;
  button.dataset.id = String(conv.id);
  button.classList.toggle('is-open', conv.id === state.openId);
  button.classList.toggle('is-unread', !!conv.unread);
  button.classList.toggle('is-busy', !!conv.busy);
  markInto(button.querySelector('.mark'), conv.backend, isBoard(conv));
  button.querySelector('.conv-name').textContent = conv.title || T.untitled;
  const where = button.querySelector('.conv-where');
  where.textContent = place;
  where.setAttribute('title', conv.cwd || '');
  const machineNode = button.querySelector('.conv-machine');
  machineNode.textContent = machine;
  machineNode.hidden = !machine;


  const goneNode = button.querySelector('.conv-gone');
  goneNode.textContent = machine ? goneText(gone) : '';
  goneNode.dataset.state = gone;
  goneNode.hidden = !machine || !gone;
  button.classList.toggle('is-removed', gone === 'removed');
  button.querySelector('.conv-time').textContent = formatStamp(conv.last_ts, false);
  const busy = button.querySelector('.flag-busy');
  busy.hidden = !conv.busy || !goneNode.hidden;
  busy.classList.toggle('is-stalled', !!gone);
  button.querySelector('.flag-unread').hidden = !conv.unread;
  button.querySelector('.conv-pin').hidden = !conv.pinned;
  button.classList.toggle('is-pinned', !!conv.pinned);

  row.item.classList.toggle('is-worker', !!under);
  const mark = button.querySelector('.conv-worker');
  const said = worker ? workerStateText(worker, conv.title) : '';
  mark.textContent = said;
  mark.hidden = !said;
  if (worker) mark.dataset.state = String(worker.state || '');
}



const lasts = new Map();

function tookLast(conversation, data) {
  const known = lasts.get(conversation);
  if (known && known.id > data.id) return;
  lasts.set(conversation, { id: data.id, ts: data.ts, text: boardLast(data.content) });
}

function askLast(conv) {
  if (!isBoard(conv) || (lasts.get(conv.id) || { ts: 0 }).ts >= conv.last_ts) return;
  api.messages({ conversation: conv.id, limit: 1 }).then(function (page) {
    const list = Array.isArray(page.messages) ? page.messages : [];
    if (!list.length) return;
    tookLast(conv.id, list[list.length - 1]);
    renderList();
  }).catch(function () {  });
}



function machineLabel(conv) {
  if (!several(state.machines) || isNotices(conv)) return '';
  const machine = findMachine(state.machines, machineOf(conv));
  return machine ? machine.name : '';
}


function goneOf(conv) {
  return !conv || isNotices(conv) ? '' : goneState(state.machines, machineOf(conv));
}

function goneText(gone) {
  return gone === 'removed' ? T.machineRemovedMark : gone === 'away' ? T.machineAwayMark : '';
}


function openRemoved(conv) {
  return !!conv && !isNotices(conv) && isRemoved(state.machines, machineOf(conv));
}


function workerStateText(worker, title) {
  const state = Object.prototype.hasOwnProperty.call(WORKER_STATES, worker.state) ? WORKER_STATES[worker.state] : '';
  const number = t('workerMark', { n: worker.number });
  if (String(title || '').endsWith(number)) return state;
  return number + (state ? ' · ' + state : '');
}



function buildFold() {
  const item = make('li', 'fold-item');
  const button = make('button', 'conv-fold');
  button.type = 'button';
  button.appendChild(make('span', 'fold-chevron'));
  const main = make('span', 'fold-main');

  const label = make('span', 'fold-label');
  label.appendChild(make('span', 'fold-count'));
  label.appendChild(make('span', 'fold-running'));
  main.appendChild(label);
  const warn = make('span', 'fold-warn');
  warn.hidden = true;
  main.appendChild(warn);
  button.appendChild(main);
  const flags = make('span', 'conv-flags');
  const unread = make('span', 'flag-unread');
  unread.setAttribute('role', 'img');
  unread.setAttribute('aria-label', T.unread);
  unread.setAttribute('title', T.unread);
  flags.appendChild(unread);
  button.appendChild(flags);
  item.appendChild(button);
  return item;
}

function fillFold(fold, entry) {
  const summary = foldSummary(entry.workers);

  const held = entry.workers.some(function (conv) { return conv.id === state.openId; });
  asks.rowMark(fold.item, { asks_open: summary.asks });
  const shown = JSON.stringify([summary, entry.open, held]);
  if (fold.shown === shown) return;
  fold.shown = shown;
  const button = fold.item.firstChild;
  button.dataset.of = String(entry.of);
  button.dataset.held = held ? '1' : '';
  button.setAttribute('aria-expanded', entry.open ? 'true' : 'false');
  button.classList.toggle('is-unread', summary.unread);
  const label = foldLabel(summary);
  const count = foldLabel({ count: summary.count, running: 0 });
  button.querySelector('.fold-count').textContent = count;
  button.querySelector('.fold-running').textContent = label.slice(count.length);
  const warning = foldWarning(summary);
  const warn = button.querySelector('.fold-warn');
  warn.textContent = warning;
  warn.hidden = !warning;
  button.querySelector('.flag-unread').hidden = !summary.unread;
}

const folds = new Map();


function toggleFold(button) {
  const of = Number(button.dataset.of);
  if (button.dataset.held) return;
  if (state.folds.has(of)) state.folds.delete(of);
  else state.folds.add(of);
  keepFolds();
  renderList();
}


function keepFolds() {
  state.folds = writeFolds(deviceStore(), state.folds, state.listLoaded ? new Set(state.convs.keys()) : null);
}


function renderList() {
  const list = visibleConversations(Array.from(state.convs.values()), state.query);
  const entries = listRows(list, state.query, state.folds, state.openId);
  const wanted = new Set();
  const wantedFolds = new Set();
  entries.forEach(function (entry) {
    if (entry.fold) wantedFolds.add(entry.of);
    else wanted.add(entry.conv.id);
  });
  rows.forEach(function (row, id) {
    if (wanted.has(id)) return;
    if (row.item.parentNode) row.item.parentNode.removeChild(row.item);
    rows.delete(id);
  });
  folds.forEach(function (fold, id) {
    if (wantedFolds.has(id)) return;
    if (fold.item.parentNode) fold.item.parentNode.removeChild(fold.item);
    folds.delete(id);
  });
  entries.forEach(function (entry, i) {
    let row;
    if (entry.fold) {
      row = folds.get(entry.of);
      if (!row) {
        row = { item: buildFold(), shown: '' };
        folds.set(entry.of, row);
      }
      fillFold(row, entry);
    } else {
      row = rows.get(entry.conv.id);
      if (!row) {
        row = { item: buildRow(), shown: '' };
        rows.set(entry.conv.id, row);
      }
      fillRow(row, entry.conv, entry.under);
    }
    if (el.convList.children[i] !== row.item) el.convList.insertBefore(row.item, el.convList.children[i] || null);
  });
  let note = '';
  if (!state.listLoaded) note = T.listLoading;
  else if (!list.length) {
    note = state.query.trim() ? T.listNoMatch : usable(state.machines).length ? T.listEmpty + T.listEmptyHint : T.noMachine;
  }
  el.listNote.textContent = note;
  show(el.listNote, !!note);

  document.title = titleFor(state.appName || T.appName, unreadCount(state.convs));

  const asked = searchText(state.query);
  el.searchMessagesText.textContent = asked ? t('searchInMessages', { q: asked }) : '';
  show(el.searchMessages, !!asked && state.listLoaded);
}



function remember(id) {
  try {
    if (id === null) sessionStorage.removeItem(OPEN_KEY);
    else sessionStorage.setItem(OPEN_KEY, String(id));
  } catch (e) {

  }
}

function remembered() {
  try {
    const value = Number(sessionStorage.getItem(OPEN_KEY));
    return value > 0 ? value : null;
  } catch (e) {
    return null;
  }
}




function setView(view) {
  if (el.app.dataset.view === view) return;
  if (view === 'conv') state.listTop = wide.matches ? null : el.convScroll.scrollTop;
  el.app.dataset.view = view;
  if (view === 'list') {
    if (state.listTop !== null && !wide.matches) el.convScroll.scrollTop = state.listTop;
    state.listTop = null;
  }
}







function fitHeader() {
  const bar = el.convSub.closest('.conv-bar');
  el.convCli.hidden = false;
  bar.classList.remove('is-tight');
  el.convSub.classList.remove('is-short', 'is-dir-only');
  const cut = function (node) { return node.getClientRects().length > 0 && node.scrollWidth > node.clientWidth; };
  const squeezed = function () { return cut(el.convMachine) || cut(el.convDir); };
  if (el.convDir.hidden) return;
  if (!cut(el.convCli) && !squeezed()) return;
  el.convCli.hidden = true;
  if (!squeezed()) return;
  bar.classList.add('is-tight');
  if (!squeezed()) return;
  el.convSub.classList.add('is-short');
  if (!cut(el.convDir)) return;
  el.convSub.classList.add('is-dir-only');
}

if (window.ResizeObserver) new ResizeObserver(fitHeader).observe(el.convSub);

function renderHeader() {
  const conv = state.convs.get(state.openId);
  if (!conv) return;
  el.convTitle.textContent = conv.title || T.untitled;
  const notices = isNotices(conv);
  const board = isBoard(conv);
  markInto(el.convMark, conv.backend, board);
  el.convCli.textContent = board ? T.boardName : notices ? T.noticesName
    : Object.prototype.hasOwnProperty.call(BACKENDS, conv.backend) ? BACKENDS[conv.backend].name : T.noBackend;
  el.convDir.textContent = dirName(conv.cwd) || T.noDirectory;
  el.convDir.setAttribute('title', conv.cwd || '');
  show(el.convDir, !notices);
  const machine = machineLabel(conv);
  el.convMachine.textContent = machine;
  show(el.convMachine, !!machine);


  const gone = goneOf(conv);
  el.convGone.textContent = machine ? goneText(gone) : '';
  el.convGone.dataset.state = gone;
  show(el.convGone, !!machine && !!gone);
  show(el.convBusy, !!conv.busy && el.convGone.hidden);
  el.convBusy.classList.toggle('is-stalled', !!gone);
  el.conv.classList.toggle('is-bot-away', !!gone);
  fitHeader();


  const removed = openRemoved(conv);
  show(el.composerWrap, !notices && !removed);
  show(el.noticesLine, notices && !board);
  el.boardLine.textContent = board ? t('boardLine', { name: conv.title }) : '';
  show(el.boardLine, board);
  el.threadStart.textContent = board ? T.boardStart : T.threadStart;
  show(el.removedLine, removed);
}



function markRead(id) {
  const conv = state.convs.get(id);
  if (!conv || !conv.unread || id !== state.openId || !thread.current() || document.visibilityState !== 'visible') return;
  conv.unread = false;
  api.read(id).catch(function (err) {
    if (err.status === 401) handleError(err);
  });
}



function openConversation(id, restored, at) {
  const conv = state.convs.get(id);
  if (!conv) return;
  const changed = state.openId !== id;
  if (changed) {
    convMenu.reset();
    reader.close();
    preview.close();
    tools.close();
    record.open(id);
    state.openId = id;
    state.archivedOpen = conv.archived ? id : null;
    remember(id);
    renderHeader();
    show(el.convNone, false);
    show(el.conv, true);
  }
  setView('conv');
  if (changed) {

    composer.setConversation(id, !isNotices(conv) && !openRemoved(conv));
    thread.setBotAway(openAway());
    renderBars();
    composer.setBusy(!!conv.busy);
    renderList();
    session.open(id);
    (at ? thread.openAt(id, !!conv.busy, at) : thread.open(id, !!conv.busy)).then(function () { session.render(); });
    loadCommands(id, false);
  } else if (at) {
    thread.openAt(id, !!conv.busy, at);
  }
  if (state.back) state.back.sync();

  if (!restored && !isNotices(conv) && !openRemoved(conv) && window.matchMedia('(hover: hover) and (pointer: fine)').matches) composer.focus();
}

function closeConversation() {
  if (state.openId === null) return;
  convMenu.reset();
  reader.close();
  preview.close();
  tools.close();
  composer.setConversation(null);
  record.open(null);
  thread.close();
  session.open(null);
  state.openId = null;
  state.archivedOpen = null;
  remember(null);
  show(el.conv, false);
  show(el.convNone, true);
  setView('list');
  renderList();
  renderBars();
  if (state.back) state.back.sync();
}



let viewCount = 0;
const viewAt = new Map();


function applyConversation(conv) {
  if (!conv || typeof conv.id !== 'number') return;
  viewCount += 1;
  viewAt.set(conv.id, viewCount);
  state.convs.set(conv.id, conv);
  if (!lasts.has(conv.id)) askLast(conv);
  asks.refresh();
  showConversation(conv);
}


function showConversation(conv) {
  if (conv.id !== state.openId) return;
  if (!conv.archived) state.archivedOpen = null;
  if (conv.archived && (state.archivedOpen !== conv.id || state.archiving === conv.id)) {

    const own = state.archiving === conv.id;
    closeConversation();
    if (!own) toast(T.conversationArchived);
    return;
  }
  renderHeader();
  composer.setBusy(!!conv.busy);
  thread.setBusy(!!conv.busy);
  markRead(conv.id);
}


async function loadList(atStart) {
  const asked = viewCount;
  const data = await api.conversations();
  if (atStart && !isListAnswer(data)) throw new ApiError(0, 'NETWORK', '');

  const next = mergeList(data.conversations, state.convs, function (id) { return (viewAt.get(id) || 0) > asked; });

  if (state.archivedOpen !== null && !next.has(state.archivedOpen)) next.set(state.archivedOpen, state.convs.get(state.archivedOpen));
  state.convs = next;
  state.listLoaded = true;
  keepFolds();
  if (state.openId !== null) {
    if (next.has(state.openId)) {
      showConversation(next.get(state.openId));
    } else {

      closeConversation();
      toast(T.conversationGone);
    }
  }
  renderList();
  next.forEach(askLast);
}



function commandInfo(id) {
  return state.commands.get(id) || { state: 'loading', commands: [] };
}



async function loadCommands(id, stale) {
  if (isNotices(state.convs.get(id))) return;
  let entry = state.commands.get(id);
  if (entry && entry.loading) return;
  if (stale && !commandsWanted(entry, now(), COMMANDS_STALE_MS)) return;
  if (!entry) {
    entry = { state: 'loading', commands: [], at: 0, loading: false };
    state.commands.set(id, entry);
  }
  entry.loading = true;
  composer.commandsChanged(id);
  try {
    const data = await api.commands(id);

    entry.commands = data.source === 'none' ? [] : normalizeCommands(data.commands);


    entry.empty = typeof data.empty === 'string' ? data.empty : null;
    entry.state = 'ready';
  } catch (err) {
    if (err.status === 401) handleError(err);
    if (err.code === 'BOT_AWAY') entry.state = 'away';
    else if (!entry.commands.length) entry.state = err.code === 'BOT_TIMEOUT' ? 'late' : 'failed';
  }
  entry.loading = false;
  entry.at = now();
  composer.commandsChanged(id);
}





function barMachine() {
  const conv = state.openId === null ? null : state.convs.get(state.openId);
  if (conv && !isNotices(conv)) return machineOf(conv);
  return several(state.machines) || !state.machines.length ? null : state.machines[0].id;
}

function openAway() {
  const id = barMachine();
  return id !== null && isAway(state.machines, id);
}


function renderBars(streamLost) {
  if (streamLost !== undefined) show(el.connBar, streamLost);
  const id = barMachine();
  const away = id !== null && isAway(state.machines, id);
  el.botBar.textContent = several(state.machines) && away
    ? t('botAwayOn', { name: findMachine(state.machines, id).name }) : T.botAway;
  show(el.botBar, away && el.connBar.hidden);
}


function renderMachines() {
  const list = several(state.machines) ? state.machines : [];
  el.menuMachineList.textContent = '';
  list.forEach(function (machine) {
    const item = make('li', 'menu-machine');
    item.dataset.id = String(machine.id);
    item.appendChild(make('span', 'menu-machine-name', machine.name));
    const mark = machine.removed ? T.machineRemovedMark : machine.connected ? '' : T.machineAwayMark;
    item.classList.toggle('is-away', !machine.removed && !machine.connected);
    item.classList.toggle('is-removed', machine.removed);
    if (mark) item.appendChild(make('span', 'menu-machine-mark', mark));
    el.menuMachineList.appendChild(item);
  });
  show(el.menuMachines, list.length > 0);


  el.menuVersionHere.textContent = list.length ? T.menuVersionHere : '';
  show(el.menuVersionHere, list.length > 0);
}


function setMachines(list) {
  const conv = state.openId === null ? null : state.convs.get(state.openId);
  const wasRemoved = openRemoved(conv);
  state.machines = list;
  thread.setBotAway(openAway());
  renderBars();
  renderMachines();
  renderList();
  if (!conv) return;
  renderHeader();


  if (openRemoved(conv) !== wasRemoved) {
    composer.setConversation(state.openId, !isNotices(conv) && !openRemoved(conv));
    asks.refresh();
    tell.rest();
  }
}



function posted(answer) {
  const id = storedAwayId(answer);
  if (id !== null) {
    thread.storedAway(id);
    const conv = state.convs.get(state.openId);
    setMachines(withAway(state.machines, machineOf(conv)));
  }
  return answer;
}



function resync() {
  thread.resync().then(session.refresh);
  api.me().then(applyMe).catch(handleError);
  loadList().catch(handleError);
}

function onEvent(type, data) {
  if (!data) return;
  if (type === 'message') {
    thread.onMessage(data);
    if (shouldSound(soundOn, data, state.openId, document.visibilityState === 'visible')) sound.play(data.id);
    if (data.conversation === state.openId) {

      if (data.from === 'bot' && data.kind !== 'progress') session.botSpoke();
      else session.render();
    }

    const conv = state.convs.get(data.conversation);
    if (isBoard(conv)) {
      tookLast(conv.id, data);
      renderList();
    }
    if (conv && typeof data.ts === 'number' && data.ts > (conv.last_ts || 0)) {
      conv.last_ts = data.ts;
      renderList();
    }
  } else if (type === 'update') {
    thread.onUpdate(data);
  } else if (type === 'reactions') {
    thread.onReactions(data);
  } else if (type === 'conversation') {

    applyConversation(typeof data.id === 'number' ? data : data.conversation);
    renderList();
  } else if (type === 'bot') {
    if (knowsMachine(state.machines, data)) {
      setMachines(withPresence(state.machines, data));
    } else {


      api.me().then(function (me) { setMachines(machinesOfMe(me)); }, function () {});
    }
  } else if (type === 'machines') {

    const list = readMachines(Array.isArray(data) ? data : data.machines);
    if (list) setMachines(list);
  } else if (type === 'device') {
    account.onDevice(data);
  }
}

function openStream() {
  if (state.stream) state.stream.close();
  state.stream = openEventStream({
    onOpen: function () {
      renderBars(false);
      resync();
    },
    onEvent: onEvent,

    onDown: function (attempt) { if (attempt >= 2) renderBars(true); },
    onDenied: toLogin,
  });
}



function openMenu() {
  account.menuOpened();
  el.menuButton.setAttribute('aria-expanded', 'true');
  layers.open(el.menu, function () { el.menuButton.setAttribute('aria-expanded', 'false'); });
}

function closeMenu() {
  layers.close(el.menu);
}



function markTextSizes() {
  Array.prototype.forEach.call(el.textSizes.children, function (button) {
    button.setAttribute('aria-checked', button.dataset.size === textSize ? 'true' : 'false');
  });
}

function renderTextSizes() {
  TEXT_SIZES.forEach(function (size) {
    const button = make('button', 'size-step', TEXT_SIZE_LABELS[size]);
    button.type = 'button';
    button.dataset.size = size;
    button.setAttribute('role', 'radio');
    el.textSizes.appendChild(button);
  });
  markTextSizes();
}

function setTextSize(size) {
  thread.reflow(function () {
    textSize = applyTextSize(document.documentElement, writeTextSize(deviceStore(), size));
  });
  composer.fit();
  markTextSizes();
}




async function created(conversation, away) {
  if (away) setMachines(withAway(state.machines, machineOf(conversation)));
  let id = null;
  if (conversation && typeof conversation.id === 'number') {
    id = conversation.id;
    applyConversation(conversation);
    renderList();
  } else if (typeof conversation === 'number') {
    id = conversation;
    await loadList();
  }
  if (id !== null) openConversation(id, false);
  return id;
}




function fitViewport() {
  const vv = window.visualViewport;

  if (preview.isOpen() && vv && vv.scale > 1) return;
  document.documentElement.style.setProperty('--app-h', (vv ? vv.height : window.innerHeight) + 'px');
  document.documentElement.style.setProperty('--app-top', (vv ? vv.offsetTop : 0) + 'px');
}

function applyMe(me) {
  const app = me.app || {};
  const user = me.user || {};
  const device = me.device || {};
  const name = app.name || T.appName;
  state.appName = name;
  document.title = titleFor(name, unreadCount(state.convs));
  el.appName.textContent = name;
  el.menuUser.textContent = user.name || '';

  const personId = me.person && Number.isInteger(me.person.id) ? me.person.id : null;
  el.menuPerson.textContent = personId === null ? '' : t('menuPerson', { id: personId });
  show(el.menuPerson, personId !== null);
  el.menuDevice.textContent = t('menuDevice', { device: device.name || '' });
  el.menuVersion.textContent = t('menuVersion', { version: app.version || '' });
  state.limits = Object.assign({}, DEFAULT_LIMITS, me.limits || {});
  state.role = user.role || '';
  show(el.menuUsage, state.role === 'owner');
  release.setOwner(state.role === 'owner');
  setMachines(machinesOfMe(me));
}



async function archiveConversation(id) {
  state.archiving = id;
  try {
    const answer = await api.archive(id, true);
    applyConversation(answer.conversation);
    renderList();
  } finally {
    state.archiving = null;
  }
}

const session = initSession({
  api: api,
  conversation: function (id) { return state.convs.get(id); },
  botReplied: function () { return thread.hasBotReply(); },
  ask: dialogs.ask,
  errorText: errorText,
  handleError: handleError,
  posted: posted,
  archive: archiveConversation,

  changed: function (id) {
    if (id === state.openId) record.refresh();
    composer.sessionChanged(id);
  },
});


const record = initHistory({
  api: api,
  bound: function (id) {
    const info = session.info(id);
    return !!info && info.bound === true;
  },
  reflow: function (change) { thread.reflow(change); },
  errorText: errorText,
  handleError: handleError,
});

const usage = initUsage({ api: api, layers: layers, errorText: errorText, handleError: handleError,
  machines: function () { return state.machines; } });


const release = initRelease({
  api: api,
  layers: layers,
  dialogs: dialogs,
  errorText: errorText,
  handleError: handleError,
  toast: toast,
  running: function () {
    return Array.from(state.convs.values()).filter(function (conv) { return conv.busy && !conv.archived; }).length;
  },
});

const account = initAccount({
  api: api,
  code: function () { return dialogs.code(); },
  toast: toast,
  handleError: handleError,
  changed: function () { composer.fit(); },
});

const convMenu = initConvMenu({
  api: api,
  layers: layers,
  dialogs: dialogs,
  openId: function () { return state.openId; },
  conversation: function (id) { return state.convs.get(id); },
  errorText: errorText,
  handleError: handleError,
  archive: archiveConversation,
  renamed: function (view) {
    applyConversation(view);
    renderList();
  },
  learned: session.learn,
  removed: openRemoved,
  searchIn: function (id) { search.open('', id); },
  created: function (view) { return created(view); },
});

const tools = initTools({
  api: api,
  layers: layers,
  dialogs: dialogs,
  conversation: function (id) { return state.convs.get(id); },
  errorText: errorText,
  handleError: handleError,
  toast: toast,
  withCode: withCode,
  posted: posted,
  send: function (id, text) { thread.send(id, text); },
  chooseFiles: function () { composer.chooseFiles(); },
  boardsIn: function (id) {
    const info = session.info(id);
    return info && Array.isArray(info.boards) ? info.boards : null;
  },
});

const newForm = initNewForm({
  api: api,
  layers: layers,
  isOwner: function () { return state.role === 'owner'; },
  machines: function () { return state.machines; },
  markInto: markInto,
  errorText: errorText,
  handleError: handleError,
  toast: toast,
  created: created,
  newBoard: newBoard,
});


function newBoard() {
  dialogs.line({
    title: T.newBoard,
    hint: T.newBoardHint,
    ok: T.create,
    required: true,
    maxLength: 60,
    errorText: errorText,
    run: async function (title) {
      try {
        await created((await api.boardNew(title)).conversation);
      } catch (err) {
        if (err.status === 401) handleError(err);
        throw err;
      }
    },
  });
}


const asks = initAsks({
  layers: layers,
  toast: toast,
  thread: function () { return thread; },


  asksOpen: function (id) {
    const conv = state.convs.get(id);
    return conv && conv.asks_open > 0 && !openRemoved(conv) ? conv.asks_open : 0;
  },
});


const tell = initTellCards({
  api: api,
  withCode: withCode,
  posted: posted,
  handleError: handleError,
  isOwner: function () { return state.role === 'owner'; },
  removed: function (id) { return openRemoved(state.convs.get(id)); },
});


const archiveSheet = initArchive({
  api: api,
  layers: layers,
  errorText: errorText,
  handleError: handleError,
  toast: toast,
  takenOut: function (view) {
    applyConversation(view);
    renderList();
  },
});


const search = initSearch({
  api: api,
  layers: layers,
  errorText: errorText,
  handleError: handleError,
  conversation: function (id) { return state.convs.get(id); },
  openId: function () { return state.openId; },
  openAt: async function (id, message) {
    if (!state.convs.has(id)) {
      try {
        const found = ((await api.archived()).conversations || []).find(function (conv) { return conv.id === id; });
        if (!found) return toast(T.conversationGone);
        state.convs.set(id, found);
      } catch (err) {
        return handleError(err);
      }
    }
    openConversation(id, false, message);
    if (message === null) toast(T.searchGone);
  },
});


const forwardSheet = initForwardSheet({
  api: api,
  layers: layers,
  withCode: withCode,
  errorText: errorText,
  handleError: handleError,
  toast: toast,
  conversations: function () { return Array.from(state.convs.values()); },
  machines: function () { return state.machines; },
  maxChars: function () { return state.limits.max_message_chars || DEFAULT_LIMITS.max_message_chars; },
  away: function (machine) { setMachines(withAway(state.machines, machine)); },
  open: function (id) {
    if (state.convs.has(id)) openConversation(id, false);
    else toast(T.conversationGone);
  },
});


const reader = initReader({ layers: layers, toast: toast });


const preview = initPreview({ layers: layers, toast: toast, handleError: handleError, closed: fitViewport });


const messageMenu = initMessageMenu({
  layers: layers,
  dialogs: dialogs,
  copyText: copyText,
  toast: toast,
  quote: function (id, quotation) { composer.quote(id, quotation); },
  send: function (id, text) { thread.send(id, text, []); },
  conversation: function () { return state.openId; },
  readOnly: function () { return el.composerWrap.hidden; },
  enlarge: reader.open,
  forward: function (id, text) { forwardSheet.open(state.convs.get(id) || { id: id, title: '' }, text); },
});

const thread = initThread({
  tell: tell,
  messageMenu: messageMenu,
  enlarge: reader.open,
  sendFile: function (id, path) { tools.sendFile(id, path); },
  api: api,
  asks: asks.cards,
  handleError: handleError,
  toast: toast,
  gone: function (id) {
    if (id !== state.openId) return;
    state.convs.delete(id);
    closeConversation();
    toast(T.conversationGone);
  },
  giveBack: function (id, text, always, uploads) { composer.giveBack(id, text, always, uploads); },
  posted: function (answer) { posted(answer); },
  withCode: withCode,
  atStart: function (value) { record.setAtStart(value); },
  loaded: function (id) {
    markRead(id);
    renderList();

    if (!thread.hasNewer()) composer.recover(id, thread.loaded().map(function (message) { return message.client_id; }));
  },
  settled: function (id, clientId) { composer.settled(id, clientId); },
  emptyText: function () { return isBoard(state.convs.get(state.openId)) ? T.boardEmpty : T.threadEmpty; },
});

const attachments = initAttachments({
  uploadFile: uploadFile,
  discardUpload: discardUpload,
  maxBytes: function () { return state.limits.max_upload_bytes || DEFAULT_LIMITS.max_upload_bytes; },
  toast: toast,
  errorText: errorText,
  handleError: handleError,
  changed: function (id) { composer.attachmentsChanged(id); },
  voiceUploaded: function (id) { composer.voiceUploaded(id); },
});

const composer = initComposer({
  attachments: attachments,
  hears: session.hears,
  send: function (id, text, uploads) { return thread.send(id, text, uploads); },
  stop: function (id) {
    return api.stop(id).then(posted, function (err) {
      handleError(err);
      throw err;
    });
  },
  toast: toast,
  maxChars: function () { return state.limits.max_message_chars || DEFAULT_LIMITS.max_message_chars; },
  commands: commandInfo,
  wantCommands: function (id) { loadCommands(id, true); },
  more: function (id) { tools.open(id); },
  resized: function () { if (state.back) state.back.sync(); },
});

async function boot() {
  show(el.bootRetry, false);
  el.bootText.textContent = T.boot;
  let me;
  try {
    const answers = await Promise.all([api.me(), loadList(true)]);
    me = answers[0];

    if (!isMeAnswer(me)) throw new ApiError(0, 'NETWORK', '');
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      toLogin();
      return;
    }


    if (err instanceof ApiError && waitedOut(err) && watchKeptNow()) {
      el.bootText.textContent = T.releaseRunning;
      setTimeout(boot, BOOT_RETRY_MS);
      return;
    }
    el.bootText.textContent = T.bootFailed + (err instanceof ApiError && err.text ? err.text : '');
    show(el.bootRetry, true);
    return;
  }



  const wanted = languageOfMe(me);
  const kept = keepLanguage(deviceStore(), wanted);
  if (wanted !== language()) {
    if (kept) {
      window.location.reload();
      return;
    }
    useLanguage(wanted);
    fillTexts(document);
    renderTextSizes();
  }
  applyMe(me);
  show(el.boot, false);
  show(el.shell, true);
  renderList();
  const before = remembered();
  if (before !== null && state.convs.has(before)) openConversation(before, true);
  else remember(null);

  state.back = initBack([
    { isOpen: layers.any, close: layers.closeTop },
    { isOpen: composer.isLarge, close: composer.shrink },
    { isOpen: function () { return state.openId !== null && !wide.matches; }, close: closeConversation },
    { isOpen: filterBar.isOpen, close: filterBar.close },
  ]);
  layers.onChange(state.back.sync);
  account.look();
  release.booted();
  openStream();
}



el.bootRetry.addEventListener('click', boot);

el.convList.addEventListener('click', function (event) {
  const fold = event.target.closest && event.target.closest('.conv-fold');
  if (fold) {
    toggleFold(fold);
    return;
  }
  const row = event.target.closest && event.target.closest('.conv-row');
  if (row) openConversation(Number(row.dataset.id), false);
});


wireLongPress(el.convList, '.conv-row', function (row) { convMenu.openRow(Number(row.dataset.id)); });

el.searchMessages.addEventListener('click', function () {
  search.open(searchText(state.query), null);
});

const filterBar = initFilterBar({
  query: function (text) {
    state.query = text;
    renderList();
  },
  changed: function () { if (state.back) state.back.sync(); },
});

el.backButton.addEventListener('click', closeConversation);

el.menuButton.addEventListener('click', function () {
  if (layers.isOpen(el.menu)) closeMenu();
  else openMenu();
});
el.menuClose.addEventListener('click', closeMenu);
el.menuSearch.addEventListener('click', function () {
  closeMenu();
  search.open('', null);
});
el.menuArchive.addEventListener('click', function () {
  closeMenu();
  archiveSheet.open();
});
el.menuUsage.addEventListener('click', function () {
  closeMenu();
  usage.open();
});
el.menuRelease.addEventListener('click', function () {
  closeMenu();
  release.open();
});


const sound = initSound();
let soundOn = readSound(deviceStore());
function markSound() {
  Array.prototype.forEach.call(el.soundSteps.querySelectorAll('.size-step'), function (button) {
    button.setAttribute('aria-checked', (button.dataset.sound === 'on') === soundOn ? 'true' : 'false');
  });
}
el.soundSteps.addEventListener('click', function (event) {
  const button = event.target.closest && event.target.closest('.size-step');
  if (!button) return;
  soundOn = button.dataset.sound === 'on';
  writeSound(deviceStore(), soundOn);
  if (soundOn) sound.wake();
  markSound();
});
document.addEventListener('pointerdown', function () { if (soundOn) sound.wake(); }, { capture: true, passive: true });
markSound();



const themes = globalThis.zcbTheme || null;
let themeChoice = themes ? themes.normalize(document.documentElement.getAttribute('data-theme')) : 'system';
function markTheme() {
  Array.prototype.forEach.call(el.themeSteps.querySelectorAll('.size-step'), function (button) {
    button.setAttribute('aria-checked', button.dataset.themeChoice === themeChoice ? 'true' : 'false');
  });
}
el.themeSteps.addEventListener('click', function (event) {
  const button = event.target.closest && event.target.closest('.size-step');
  if (!button || !themes) return;
  themeChoice = themes.apply(document, themes.write(deviceStore(), button.dataset.themeChoice));
  markTheme();
});
show(el.menuTheme, !!themes);
markTheme();

el.textSizes.addEventListener('click', function (event) {
  const button = event.target.closest && event.target.closest('.size-step');
  if (button) setTextSize(button.dataset.size);
});

el.newButton.addEventListener('click', function () { newForm.open(); });

document.addEventListener('visibilitychange', function () {
  if (document.visibilityState !== 'visible') return;
  renderList();
  if (state.openId !== null) markRead(state.openId);
  if (!state.leaving && !el.shell.hidden) account.look();
});

function onLayout() {
  if (state.back) state.back.sync();
  composer.fit();
}
if (wide.addEventListener) wide.addEventListener('change', onLayout);
else wide.addListener(onLayout);

if (window.visualViewport) {
  window.visualViewport.addEventListener('resize', fitViewport);
  window.visualViewport.addEventListener('scroll', fitViewport);
}
window.addEventListener('resize', fitViewport);

fillTexts(document);
renderTextSizes();
fitViewport();
installMathCopy();

if ('serviceWorker' in navigator && window.isSecureContext) {
  navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () {  });
}

boot();
