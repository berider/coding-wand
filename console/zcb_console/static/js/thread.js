



import { BACKENDS, PAGE_SIZE, REACTION_GLYPHS } from './config.js';
import { T, t, actionLabel, REACTION_LABELS } from './texts.js';
import { formatStamp, now } from './time.js';
import { newClientId } from './api.js';
import { renderBody, wireCopyButtons, wireFileNames } from './render.js';
import { canEnlarge, wireDoubleTap } from './reader.js';
import { boardMessage } from './boards.js';
import { morphBody } from './morph.js';
import { storedAwayId } from './presence.js';
import { storedContent } from './files.js';
import { moreButton, selectedIn } from './msgmenu.js';
import { $, show, make } from './ui.js';












export function initThread(deps) {
  const el = {
    thread: $('thread'),
    messages: $('messages'),
    older: $('older'),
    start: $('thread-start'),
    note: $('thread-note'),
    jump: $('jump'),
  };

  let conversation = null;
  let busy = false;
  let liveFloor = 0;
  const messages = new Map();
  let pending = [];
  let hasMore = false;
  let loaded = false;
  let loadingOlder = false;
  let hasNewer = false;
  let loadingNewer = false;
  let arrived = null;
  let current = false;
  let loads = 0;
  let changes = 0;
  const changed = new Map();
  let token = 0;
  let stick = true;
  let botAway = false;
  const storedAway = new Set();



  function nearBottom() {
    return el.thread.scrollHeight - el.thread.scrollTop - el.thread.clientHeight < 80;
  }

  function scrollToBottom() {
    el.thread.scrollTop = el.thread.scrollHeight;
    stick = true;
    show(el.jump, false);
  }

  function firstVisibleMessage() {
    const top = el.thread.getBoundingClientRect().top;
    const nodes = el.messages.children;
    for (let i = 0; i < nodes.length; i++) {
      if (nodes[i].getBoundingClientRect().bottom > top) return nodes[i];
    }
    return null;
  }



  function keepPosition(change) {
    const follow = nearBottom() && !hasNewer;
    const anchor = follow ? null : firstVisibleMessage();
    const before = anchor ? anchor.getBoundingClientRect().top : 0;
    change();
    if (follow) {
      scrollToBottom();
    } else if (anchor && anchor.isConnected) {
      const delta = anchor.getBoundingClientRect().top - before;
      if (delta) el.thread.scrollTop += delta;
    }
  }

  function isBelowView(node) {
    return node.getBoundingClientRect().bottom > el.thread.getBoundingClientRect().bottom;
  }




  function typeOf(data) {
    if (data.kind === 'action') return 'action';
    if (data.kind === 'progress') return 'card';
    if (deps.tell.isCard(data)) return 'tell';
    const ask = deps.asks.typeOf(data);
    if (ask) return ask;
    return data.from === 'me' ? 'me' : 'bot';
  }

  function build(type) {
    if (type === 'tell') return deps.tell.build();
    if (type === 'ask' || type === 'askold') return deps.asks.build(type);
    const node = make('div', 'msg');
    if (type === 'action') {
      node.classList.add('msg-action');
      node.appendChild(make('span', 'action-text'));
      node.appendChild(make('span', 'time'));
      return node;
    }
    const body = make('div', 'body');
    const meta = make('div', 'meta');
    if (type === 'me') {
      node.classList.add('msg-me');
      const bubble = make('div', 'bubble');
      bubble.appendChild(body);
      node.appendChild(bubble);
    } else if (type === 'card') {
      node.classList.add('msg-bot', 'msg-card');
      const card = make('div', 'card');
      const state = make('span', 'card-state');
      state.appendChild(make('span', 'spinner'));
      state.appendChild(make('span', 'busy-on', T.cardLive));
      state.appendChild(make('span', 'busy-off', T.busyAway));
      state.hidden = true;
      card.appendChild(state);
      card.appendChild(body);
      node.appendChild(card);
    } else {
      node.classList.add('msg-bot');
      node.appendChild(body);
    }
    node.appendChild(meta);
    return node;
  }


  function stateNode(reactions) {
    const box = make('span', 'state');
    (Array.isArray(reactions) ? reactions : []).forEach(function (name) {
      const known = Object.prototype.hasOwnProperty.call(REACTION_GLYPHS, name);
      const mark = make('span', known ? 'state-mark' : 'state-mark state-name', known ? REACTION_GLYPHS[name] : String(name));
      mark.dataset.reaction = String(name);
      const label = Object.prototype.hasOwnProperty.call(REACTION_LABELS, name) ? REACTION_LABELS[name] : String(name);
      mark.setAttribute('title', label);
      mark.setAttribute('aria-label', label);
      box.appendChild(mark);
    });
    return box;
  }





  function waitsForBot(data) {
    return botAway && (storedAway.has(data.id) || data.bot_away === true) &&
      !(Array.isArray(data.reactions) && data.reactions.length);
  }



  function fill(entry, body) {
    fillMessage(entry, body);
    const meta = entry.node.querySelector(':scope > .meta');
    if (meta && !meta.querySelector('.msg-more')) meta.appendChild(moreButton());
  }

  function fillMessage(entry, body) {
    const data = entry.data;
    const node = entry.node;
    node.dataset.id = String(data.id);
    if (entry.type === 'ask' || entry.type === 'askold') return deps.asks.fill(node, data, entry.type);

    if (entry.type === 'tell') return deps.tell.fill(node, data, conversation);
    if (entry.type === 'action') {
      node.querySelector('.action-text').textContent = t('youPressed', { label: actionLabel(data.action) });
      node.querySelector('.time').textContent = formatStamp(data.ts, true);
      const mark = node.querySelector('.away-mark');
      if (mark) node.removeChild(mark);
      if (waitsForBot(data)) node.appendChild(make('span', 'away-mark', T.storedAway));
      return;
    }
    if (body) morphBody(node.querySelector('.body'), renderBody(data.kind === 'board' ? boardText(node, data.content) : data.content, { mine: entry.type === 'me', uploads: data.uploads, files: data.files }));
    const meta = node.querySelector('.meta');
    meta.textContent = '';
    meta.appendChild(make('span', 'time', formatStamp(data.ts, true)));
    if (entry.type === 'me') {
      meta.appendChild(stateNode(data.reactions));
      if (waitsForBot(data)) meta.appendChild(make('span', 'away-mark', T.storedAway));
    }
  }



  function boardText(node, content) {
    const message = boardMessage(content);
    const old = node.querySelector('.board-author');
    if (old) node.removeChild(old);
    if (!message.session) return content;
    const author = make('p', 'board-author');
    if (message.machine) author.appendChild(make('span', 'board-machine', message.machine));
    if (message.cli) author.appendChild(cliMark(message.cli));
    author.appendChild(make('span', 'board-session', message.session));
    if (message.to) {
      author.appendChild(make('span', 'board-arrow', '→'));
      (message.to.length ? message.to : [T.boardAll]).forEach(function (name) {
        author.appendChild(make('span', message.to.length ? 'board-to' : 'board-all', name));
      });
    }
    node.insertBefore(author, node.firstChild);
    return message.body;
  }


  function cliMark(name) {
    const id = Object.keys(BACKENDS).filter(function (known) { return BACKENDS[known].name === name; })[0];
    if (!id) return make('span', 'board-cli', name);
    const mark = make('span', 'mark mark-' + id, BACKENDS[id].mark);
    mark.setAttribute('title', name);
    mark.setAttribute('role', 'img');
    mark.setAttribute('aria-label', name);
    return mark;
  }


  function markAway(id) {
    if (id === null || storedAway.has(id)) return;
    storedAway.add(id);
    const entry = messages.get(id);
    if (entry) keepPosition(function () { fill(entry, false); });
  }


  function place(node, id) {
    const children = el.messages.children;
    for (let i = children.length - 1; i >= 0; i--) {
      const other = children[i];
      if (other === node || other.classList.contains('msg-pending')) continue;
      if (Number(other.dataset.id) < id) {
        if (other.nextSibling !== node) el.messages.insertBefore(node, other.nextSibling);
        return;
      }
    }
    if (el.messages.firstChild !== node) el.messages.insertBefore(node, el.messages.firstChild);
  }

  function sameMarks(a, b) {
    return JSON.stringify(a || []) === JSON.stringify(b || []);
  }


  function upsert(data) {
    if (!data || typeof data.id !== 'number') return null;
    const known = messages.get(data.id);
    if (known) {
      const old = known.data;
      const type = typeOf(data);
      if (type !== known.type) {

        const node = build(type);
        el.messages.replaceChild(node, known.node);
        known.node = node;
        known.type = type;
        known.data = data;
        fill(known, true);
        return known;
      }

      const sameBody = old.content === data.content && sameMarks(old.uploads, data.uploads);

      const sameCard = JSON.stringify(old.card || null) === JSON.stringify(data.card || null);
      if (sameBody && sameCard && old.edited === data.edited && sameMarks(old.reactions, data.reactions)) return null;
      known.data = data;
      fill(known, !sameBody);
      return known;
    }

    const mine = data.from === 'me' && data.client_id ? pending.filter(function (item) {
      return item.clientId === data.client_id && !item.done;
    })[0] : null;
    const type = typeOf(data);
    let node;
    if (mine && type === 'me' && mine.node.parentNode === el.messages) {
      node = mine.node;
      node.classList.remove('msg-pending', 'msg-failed');
    } else {
      node = build(type);
    }
    if (mine) forget(mine, node !== mine.node);
    const entry = { data: data, node: node, type: type, touched: data.id };
    messages.set(data.id, entry);
    place(node, data.id);
    fill(entry, true);
    return entry;
  }


  function keepChange(id, kind, apply) {
    changes += 1;
    changed.set(id, Object.assign({}, changed.get(id), { [kind]: { at: changes, apply: apply } }));
  }


  function takePage(page, since) {
    (Array.isArray(page.messages) ? page.messages : []).forEach(function (data) {
      const later = changed.get(data.id) || {};
      ['update', 'reactions'].forEach(function (kind) {
        if (later[kind] && later[kind].at > since) data = later[kind].apply(data);
      });
      upsert(data);
    });
  }


  function updated(old, data) {
    const next = Object.assign({}, old, { content: data.content, edited: data.edited });
    if (typeof data.kind === 'string') next.kind = data.kind;

    if (data.card === undefined) delete next.card;
    else next.card = data.card;
    if (Array.isArray(data.uploads)) next.uploads = data.uploads;
    return next;
  }

  function newestId() {
    let max = 0;
    messages.forEach(function (_entry, id) { if (id > max) max = id; });
    return max;
  }

  function oldestId() {
    let min = 0;
    messages.forEach(function (_entry, id) { if (!min || id < min) min = id; });
    return min;
  }



  function note(text) {
    el.note.textContent = text || '';
    show(el.note, !!text);
  }


  function newestAnswer() {
    let answer = 0;
    messages.forEach(function (entry) {
      if (entry.type === 'bot' && entry.data.id > answer) answer = entry.data.id;
    });
    return answer;
  }






  function markLive() {
    let card = null;
    messages.forEach(function (entry) {
      if (entry.type === 'card' && (!card || entry.data.id > card.data.id)) card = entry;
    });
    const live = busy && card && card.data.id > liveFloor && card.touched > newestAnswer() ? card : null;
    messages.forEach(function (entry) {
      if (entry.type !== 'card') return;
      const on = entry === live;
      if (entry.node.classList.contains('is-live') === on) return;
      entry.node.classList.toggle('is-live', on);
      entry.node.querySelector('.card-state').hidden = !on;
    });
  }


  function chrome() {
    show(el.older, hasMore);
    show(el.start, loaded && !hasMore && messages.size > 0);
    deps.atStart(loaded && !hasMore);
    if (loaded) note(el.messages.children.length ? '' : deps.emptyText());
    markLive();
    deps.asks.refresh();
  }

  function clear() {
    messages.clear();
    changed.clear();
    el.messages.textContent = '';
    hasMore = false;
    loaded = false;
    loadingOlder = false;
    hasNewer = false;
    loadingNewer = false;
    arrived = null;
    current = false;
    token += 1;
    show(el.older, false);
    show(el.start, false);
    show(el.jump, false);
    note('');
  }


  function isCurrent(load) {
    if (load !== loads) return;
    current = true;
    deps.loaded(conversation);
  }

  function showPending() {
    pending.forEach(function (item) {
      if (item.conversation === conversation && !item.node.parentNode) el.messages.appendChild(item.node);
    });
  }


  async function sync() {
    const mine = token;
    const id = conversation;
    if (id === null) return;
    const load = ++loads;
    const since = changes;
    current = false;
    let page;
    try {
      page = await deps.api.messages({ conversation: id, limit: PAGE_SIZE });
    } catch (err) {
      if (mine !== token) return;
      if (!loaded) note('');
      if (err.status === 404) deps.gone(id);
      else deps.handleError(err);
      return;
    }
    if (mine !== token) return;
    const list = Array.isArray(page.messages) ? page.messages : [];

    let restart = false;
    if (messages.size && list.length && page.has_more && list[0].id > newestId()) {
      messages.clear();
      Array.prototype.slice.call(el.messages.children).forEach(function (node) {
        if (!node.classList.contains('msg-pending')) el.messages.removeChild(node);
      });
      restart = true;
    }
    const first = !loaded || restart;
    keepPosition(function () {
      takePage(page, since);
      if (first) hasMore = !!page.has_more;
      hasNewer = false;
      jumpText();
      loaded = true;
      chrome();
    });
    if (first) scrollToBottom();
    isCurrent(load);

    if (first && hasMore && el.thread.scrollHeight <= el.thread.clientHeight) loadOlder();
  }

  async function loadOlder() {
    if (!hasMore || loadingOlder || !loaded || conversation === null) return;
    loadingOlder = true;
    const mine = token;
    const since = changes;
    try {
      const page = await deps.api.messages({ conversation: conversation, limit: PAGE_SIZE, before: oldestId() });
      if (mine !== token) return;
      keepPosition(function () {
        takePage(page, since);
        hasMore = !!page.has_more;
        chrome();
      });
    } catch (err) {
      if (mine === token) deps.handleError(err);
    } finally {
      if (mine === token) loadingOlder = false;
    }
  }



  function jumpText() {
    el.jump.textContent = hasNewer ? T.toNewest : T.newBelow;
  }


  async function loadNewer() {
    if (!hasNewer || loadingNewer || !loaded || conversation === null) return;
    loadingNewer = true;
    const mine = token;
    const since = changes;
    try {
      const page = await deps.api.messages({ conversation: conversation, limit: PAGE_SIZE, after: newestId() });
      if (mine !== token) return;
      keepPosition(function () {
        takePage(page, since);
        hasNewer = !!page.has_newer;
        chrome();
      });
      if (!hasNewer) showPending();
      jumpText();
      show(el.jump, hasNewer || !nearBottom());
    } catch (err) {
      if (mine === token) deps.handleError(err);
    } finally {
      if (mine === token) loadingNewer = false;
    }
  }


  function toNewest() {
    const id = conversation;
    if (id === null) return Promise.resolve();
    clear();
    conversation = id;
    stick = true;
    note(T.threadLoading);
    showPending();
    return sync();
  }



  async function reveal(id, pick) {
    const mine = token;
    for (let tries = 0; !messages.has(id) && hasMore && tries < 8 && mine === token; tries++) {
      if (loadingOlder) await new Promise(function (resolve) { setTimeout(resolve, 150); });
      else await loadOlder();
    }
    const entry = mine === token ? messages.get(id) : null;
    if (!entry) return false;
    const target = (pick && pick(entry.node)) || entry.node;
    stick = false;
    el.thread.scrollTop += target.getBoundingClientRect().top - el.thread.getBoundingClientRect().top - 12;
    target.classList.remove('is-revealed');
    void target.offsetWidth;
    target.classList.add('is-revealed');
    setTimeout(function () { target.classList.remove('is-revealed'); }, 2200);
    return true;
  }


  function live(data) {

    if (arrived && !messages.has(data.id)) {
      arrived.push(data);
      return;
    }

    if (hasNewer && !messages.has(data.id)) {
      show(el.jump, true);
      return;
    }
    const wasAtBottom = nearBottom();
    let entry = null;
    keepPosition(function () {
      entry = upsert(data);
      chrome();
    });
    if (entry && !wasAtBottom && isBelowView(entry.node)) show(el.jump, true);
  }



  function pendingNode(item) {
    const node = build('me');
    node.classList.add('msg-pending');
    node.dataset.client = item.clientId;
    node.querySelector('.body').appendChild(renderBody(item.shown, { mine: true, uploads: item.uploads }));
    const meta = node.querySelector('.meta');
    item.statusNode = make('span', 'pending-status', T.sending);
    item.retryNode = make('button', 'button button-small retry-button', T.retry);
    item.retryNode.type = 'button';
    item.retryNode.hidden = true;
    item.retryNode.addEventListener('click', function () { trySend(item); });
    meta.appendChild(item.statusNode);
    meta.appendChild(item.retryNode);
    return node;
  }



  function forget(item, removeNode) {
    item.done = true;
    deps.settled(item.conversation, item.clientId);
    pending = pending.filter(function (other) { return other !== item; });
    if (removeNode && item.node.parentNode) item.node.parentNode.removeChild(item.node);
  }

  async function trySend(item) {
    item.failed = false;
    item.statusNode.textContent = T.sending;
    item.retryNode.hidden = true;
    item.node.classList.remove('msg-failed');
    try {

      const answer = await deps.withCode(function () {
        return deps.api.send(item.conversation, item.content, item.clientId, item.uploads.map(function (upload) { return upload.id; }));
      });
      if (storedAwayId(answer) !== null) deps.posted(answer);
      if (item.done) return;
      if (item.conversation !== conversation || typeof answer.id !== 'number') {
        forget(item, true);
        return;
      }
      keepPosition(function () {
        upsert({ id: answer.id, conversation: item.conversation, from: 'me', kind: '', content: item.shown,
          ts: now() / 1000, edited: null, client_id: item.clientId, action: null, reactions: [], uploads: item.uploads });
        chrome();
      });
    } catch (err) {
      if (item.done) return;
      if (err.status === 401) {


        forget(item, true);
        deps.giveBack(item.conversation, item.content, true, item.uploads);
        deps.handleError(err);
        return;
      }
      const again = err.code === 'NETWORK' || err.status === 429 || err.status >= 500;
      if (again) {
        item.failed = true;
        item.node.classList.add('msg-failed');
        item.statusNode.textContent = err.text || T.sendFailed;
        item.retryNode.hidden = false;
        return;
      }


      forget(item, true);
      chrome();
      if (item.refused) item.refused();
      deps.giveBack(item.conversation, item.content, false, item.uploads);
      if (err.code !== 'CANCELLED') deps.handleError(err);
    }
  }



  el.thread.addEventListener('scroll', function () {
    stick = nearBottom() && !hasNewer;
    if (stick) show(el.jump, false);
    if (el.thread.scrollTop < 300) loadOlder();
    if (hasNewer && el.thread.scrollHeight - el.thread.scrollTop - el.thread.clientHeight < 300) loadNewer();
  }, { passive: true });

  el.jump.addEventListener('click', function () {
    if (hasNewer) toNewest();
    else scrollToBottom();
  });



  let pressedPart = '';
  el.messages.addEventListener('pointerdown', function (event) {
    const more = event.target.closest && event.target.closest('.msg-more');
    const node = more && more.closest('.msg');
    pressedPart = node ? selectedIn(node) : '';
  }, true);
  el.messages.addEventListener('click', function (event) {
    const more = event.target.closest && event.target.closest('.msg-more');
    const node = more && more.closest('.msg');
    const entry = node ? messages.get(Number(node.dataset.id)) : null;
    if (!entry) return;
    const part = pressedPart || selectedIn(node);
    pressedPart = '';
    deps.messageMenu.open(entry, part);
  });

  wireCopyButtons(el.messages, deps.toast);
  wireFileNames(el.messages, function (path) { deps.sendFile(conversation, path); });


  wireDoubleTap(el.messages, function (target) {
    const body = target.closest('.msg > .body, .msg > .bubble > .body');
    const entry = body ? messages.get(Number(body.closest('.msg').dataset.id)) : null;
    return entry && canEnlarge(entry) ? { id: entry.data.id, entry: entry } : null;
  }, function (found) { deps.enlarge(found.entry); });



  el.messages.addEventListener('click', function (event) {
    if (event.target.closest && event.target.closest('summary')) stick = false;
  }, true);



  if (window.ResizeObserver) {
    const observer = new ResizeObserver(function () {
      if (conversation === null) return;
      if (stick) {
        scrollToBottom();
      } else {
        stick = nearBottom() && !hasNewer;
        if (stick) show(el.jump, false);
      }
    });
    observer.observe(el.thread);
    observer.observe(el.messages);
  }

  return {

    open: function (id, isBusy) {
      clear();
      conversation = id;
      deps.asks.refresh();
      busy = !!isBusy;
      liveFloor = 0;
      stick = true;
      note(T.threadLoading);
      showPending();
      return sync();
    },
    close: function () {
      clear();
      conversation = null;
      deps.asks.refresh();
    },
    resync: sync,
    current: function () { return current; },
    setBusy: function (value) {
      if (value && !busy) liveFloor = newestAnswer();
      busy = !!value;
      markLive();
    },
    onMessage: function (data) {
      if (data.conversation !== conversation) return;
      live(data);
    },


    onUpdate: function (data) {
      if (data.conversation !== conversation) return;
      keepChange(data.id, 'update', function (old) { return updated(old, data); });
      const known = messages.get(data.id);
      if (!known) return;
      const next = updated(known.data, data);

      if (next.content !== known.data.content) known.touched = Math.max(known.touched, newestId() + 0.5);
      live(next);
    },
    onReactions: function (data) {
      if (data.conversation !== conversation) return;
      const reactions = Array.isArray(data.reactions) ? data.reactions : [];
      const marked = function (old) { return Object.assign({}, old, { reactions: reactions }); };
      keepChange(data.id, 'reactions', marked);
      const known = messages.get(data.id);
      if (known) live(marked(known.data));
    },



    send: function (id, content, uploads, refused) {
      const item = { clientId: newClientId(), conversation: id, content: content, uploads: uploads || [], failed: false,
        done: false, refused: refused || null };
      item.shown = storedContent(content, item.uploads);
      item.node = pendingNode(item);
      pending.push(item);
      if (id === conversation && hasNewer) {
        toNewest();
      } else if (id === conversation) {
        el.messages.appendChild(item.node);
        note('');
        scrollToBottom();
      }
      trySend(item);
      return item.clientId;
    },
    scrollToBottom: scrollToBottom,

    reflow: function (change) {
      if (conversation === null) change();
      else keepPosition(change);
    },

    hasBotReply: function () { return newestAnswer() > 0; },

    storedAway: markAway,

    setBotAway: function (value) {
      if (botAway === !!value) return;
      botAway = !!value;
      const ids = Array.from(storedAway);
      messages.forEach(function (entry, id) { if (entry.data.bot_away === true && !storedAway.has(id)) ids.push(id); });
      if (!botAway) storedAway.clear();
      keepPosition(function () {
        ids.forEach(function (id) {
          const entry = messages.get(id);
          if (entry) fill(entry, false);
        });
      });
    },

    conversation: function () { return conversation; },

    loaded: function () {
      return Array.from(messages.values()).map(function (entry) { return entry.data; });
    },


    hasNewer: function () { return hasNewer; },

    keep: keepPosition,
    reveal: reveal,



    openAt: async function (id, isBusy, at) {
      clear();
      conversation = id;
      deps.asks.refresh();
      busy = !!isBusy;
      liveFloor = 0;
      stick = false;
      note(T.threadLoading);
      const mine = token;
      const load = ++loads;
      const since = changes;
      arrived = [];
      let page;
      try {
        page = await deps.api.messages({ conversation: id, limit: PAGE_SIZE, around: at });
      } catch (err) {
        if (mine !== token) return false;
        const late = arrived;
        arrived = null;
        if (err.status === 404 && err.code === 'NOT_FOUND') {

          stick = true;
          await sync();
          return false;
        }
        note('');
        late.forEach(live);
        deps.handleError(err);
        return false;
      }
      if (mine !== token) return false;
      takePage(page, since);
      hasMore = !!page.has_more;
      hasNewer = !!page.has_newer;
      if (!hasNewer) takePage({ messages: arrived }, since);
      arrived = null;
      loaded = true;
      chrome();
      if (!hasNewer) showPending();
      jumpText();
      show(el.jump, hasNewer);
      isCurrent(load);
      return reveal(at);
    },
  };
}
