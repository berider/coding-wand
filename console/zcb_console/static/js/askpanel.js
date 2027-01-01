







import { T, t } from './texts.js';
import { renderBody } from './render.js';
import { BESIDE_QUERY, chosenCount, entryHeadIndex, groups, saidInTurn } from './asks.js';
import { initAskCards } from './askcard.js';
import { $, show, make } from './ui.js';




export function initAsks(deps) {
  const el = {
    messages: $('messages'),
    button: $('asks-button'),
    buttonCount: $('asks-button-count'),
    layer: $('asks-layer'),
    panel: $('asks-panel'),
    tabOpen: $('asks-tab-open'),
    tabCount: $('asks-tab-count'),
    tabSaid: $('asks-tab-said'),
    close: $('asks-close'),
    pageOpen: $('asks-page-open'),
    groups: $('asks-groups'),
    none: $('asks-none'),
    pageSaid: $('asks-page-said'),
    said: $('asks-said'),
    saidNone: $('asks-said-none'),
    answer: $('asks-answer'),
    text: $('asks-text'),
    send: $('asks-send'),
  };
  const beside = window.matchMedia(BESIDE_QUERY);
  let shown = false;
  let moving = false;
  let page = 'open';
  let builtFor = null;
  let broughtUp = null;
  const saidNodes = new Map();
  const drafts = new Map();
  let writingIn = null;

  const cards = initAskCards({
    conversation: conversation,
    loaded: function () { return deps.thread().loaded(); },
    asksOpen: deps.asksOpen,
    hasNewer: function () { return deps.thread().hasNewer(); },
    send: function (id, text, refused) { deps.thread().send(id, text, [], refused); },
    openPanel: function () { open('open'); },
  });

  function conversation() {
    return deps.thread().conversation();
  }

  function waiting() {
    const id = conversation();
    return id === null ? 0 : deps.asksOpen(id);
  }



  function whereText(group) {
    if (group.entry !== null) return group.at ? t('askWhereAt', { n: group.entry, at: group.at }) : t('askWhere', { n: group.entry });
    return group.at || '';
  }


  function groupNode(group, ask) {
    const node = make('section', 'asks-group');
    if (group.background) {
      const context = make('div', 'asks-context');
      context.appendChild(make('p', 'asks-context-name', T.askContext));
      const body = make('div', 'body asks-background');
      body.appendChild(renderBody(group.background));
      context.appendChild(body);
      node.appendChild(context);
    }
    group.items.forEach(function (item) { node.appendChild(cards.itemNode(item, ask)); });
    const foot = make('p', 'asks-foot');
    const where = whereText(group);
    if (where) foot.appendChild(make('span', 'asks-where', where));

    foot.appendChild(jumpButton(group.message !== null ? group.message : ask, group.message !== null ? group.entry : null));
    node.appendChild(foot);
    return node;
  }

  function jumpButton(message, entry) {
    const button = make('button', 'asks-jump', T.askJump);
    button.type = 'button';
    button.dataset.message = String(message);
    if (entry !== null) button.dataset.entry = String(entry);
    return button;
  }



  function showFirstItem() {
    const first = el.groups.querySelector('.ask-item');
    if (!first) return;
    const pane = el.pageOpen.getBoundingClientRect();
    const item = first.getBoundingClientRect();
    const below = item.bottom + 12 - pane.bottom;
    if (below > 0) el.pageOpen.scrollTop += Math.min(below, item.top - pane.top - 8);
  }

  function renderAnswer(state) {
    const live = !!state.open;
    show(el.answer, live && page === 'open');
    if (!live) return;
    const options = state.open.items.some(function (item) { return item.options.length > 0; });
    const several = options && state.open.items.length > 1;
    el.text.setAttribute('placeholder', options ? T.askWrite : T.askWriteOnly);
    el.text.setAttribute('aria-label', options ? T.askWrite : T.askWriteOnly);
    el.text.disabled = state.sent;
    el.answer.classList.toggle('is-several', several);
    el.send.textContent = several ? cards.sendLabel() : T.send;
    el.send.disabled = state.sent || !(el.text.value.trim() || (several && chosenCount(state.chosen, state.open.items)));
  }

  function renderOpen() {
    const state = cards.state();
    const key = state.open ? JSON.stringify([state.open.id, state.open.items]) : '';
    const fresh = key !== builtFor;
    if (fresh) {
      builtFor = key;
      el.groups.textContent = '';
      if (state.open) {
        groups(state.open.items).forEach(function (group) { el.groups.appendChild(groupNode(group, state.open.id)); });
      }
      el.groups.classList.toggle('is-single', !!state.open && state.open.items.length === 1);
    }



    const loading = !deps.thread().loaded().length;
    show(el.none, !state.open && !loading);
    if (!state.open) el.none.textContent = waiting() > 0 ? T.askNotLoaded : T.askNone;
    cards.markItems(el.groups);
    renderAnswer(state);


    if (state.open && broughtUp !== state.open.id) {
      broughtUp = state.open.id;
      showFirstItem();
    }
  }



  function saidNode(entry) {
    const node = make('article', 'said-entry');
    const head = make('p', 'said-head');
    head.appendChild(make('span', 'said-n', t('askSaidEntry', { n: entry.n })));
    if (entry.kind === 'status') head.appendChild(make('span', 'said-kind', T.askSaidStatus));
    head.appendChild(jumpButton(entry.message, entry.n));
    node.appendChild(head);
    const body = make('div', 'body said-text');
    body.appendChild(renderBody(entry.text));
    node.appendChild(body);
    return node;
  }



  function renderSaid() {
    const entries = saidInTurn(deps.thread().loaded()).entries;
    const wanted = new Set();
    entries.forEach(function (entry, at) {
      const key = JSON.stringify([entry.n, entry.kind, entry.message, entry.text]);
      wanted.add(key);
      let node = saidNodes.get(key);
      if (!node) {
        node = saidNode(entry);
        saidNodes.set(key, node);
      }
      if (el.said.children[at] !== node) el.said.insertBefore(node, el.said.children[at] || null);
    });
    saidNodes.forEach(function (node, key) {
      if (wanted.has(key)) return;
      if (node.parentNode) node.parentNode.removeChild(node);
      saidNodes.delete(key);
    });
    show(el.saidNone, !entries.length);
    show(el.answer, false);
  }



  function setPage(which) {
    page = which === 'said' ? 'said' : 'open';
    el.tabOpen.setAttribute('aria-selected', page === 'open' ? 'true' : 'false');
    el.tabSaid.setAttribute('aria-selected', page === 'said' ? 'true' : 'false');
    show(el.pageOpen, page === 'open');
    show(el.pageSaid, page === 'said');
  }



  function place() {
    const over = shown && !beside.matches;
    if (over && !deps.layers.isOpen(el.layer)) {
      deps.layers.open(el.layer, function () {
        if (moving) return;
        shown = false;
        renderButton();
      });
    } else if (!over && deps.layers.isOpen(el.layer)) {
      moving = true;
      deps.layers.close(el.layer);
      moving = false;
    }
    show(el.layer, shown);
  }

  function renderButton() {
    const count = waiting();
    show(el.button, count > 0);
    el.buttonCount.textContent = String(count);
    el.button.setAttribute('aria-label', t('askButtonLabel', { n: count }));
    el.button.setAttribute('aria-expanded', shown ? 'true' : 'false');
    el.tabCount.textContent = count > 0 ? String(count) : '';
    show(el.tabCount, count > 0);
  }

  function render() {
    const id = conversation();
    if (id !== writingIn) {
      if (writingIn !== null && el.text.value) drafts.set(writingIn, el.text.value);
      el.text.value = drafts.get(id) || '';
      drafts.delete(id);
      writingIn = id;
    }
    if (shown && id === null) {
      shown = false;
      place();
    }
    renderButton();
    if (!shown) return;
    if (page === 'open') renderOpen();
    else renderSaid();
  }


  function open(which) {
    const arriving = !shown || page !== which;
    setPage(which);
    if (!shown) {
      shown = true;
      builtFor = null;
      broughtUp = null;
      deps.thread().keep(place);
    }
    render();

    if (arriving && page === 'said') el.pageSaid.scrollTop = el.pageSaid.scrollHeight;
  }

  function close() {
    if (!shown) return;
    shown = false;
    deps.thread().keep(place);
    renderButton();
  }


  async function jump(message, entry) {
    if (!beside.matches) close();
    const found = await deps.thread().reveal(message, function (node) {
      if (entry === null) return null;

      const heads = Array.prototype.filter.call(node.querySelectorAll('.body > p > strong'), function (strong) {
        return !strong.previousSibling;
      });
      const at = entryHeadIndex(heads.map(function (strong) { return strong.textContent; }), entry);
      return at >= 0 ? heads[at].parentNode : null;
    });
    if (!found) deps.toast(T.askJumpGone);
  }




  function rowMark(item, conv) {
    const count = conv && conv.asks_open > 0 ? conv.asks_open : 0;
    let flag = item.querySelector('.flag-asks');
    if (!flag) {
      if (!count) return;
      flag = make('span', 'flag-asks');
      flag.setAttribute('role', 'img');
      const flags = item.querySelector('.conv-flags');
      flags.insertBefore(flag, flags.firstChild);
    }
    if (flag.dataset.count === String(count)) return;
    flag.dataset.count = String(count);
    flag.hidden = !count;
    flag.textContent = T.askMark + count;
    flag.setAttribute('aria-label', t('askRowLabel', { n: count }));
    flag.setAttribute('title', t('askRowLabel', { n: count }));
  }



  cards.onChange(render);

  el.messages.addEventListener('click', function (event) { cards.tap(event); });

  el.button.addEventListener('click', function () {
    if (shown) close();
    else open('open');
  });
  el.close.addEventListener('click', close);
  el.tabOpen.addEventListener('click', function () { open('open'); });
  el.tabSaid.addEventListener('click', function () { open('said'); });

  el.panel.addEventListener('click', function (event) {
    const to = event.target.closest && event.target.closest('.asks-jump');
    if (to) {
      jump(Number(to.dataset.message), to.dataset.entry === undefined ? null : Number(to.dataset.entry));
      return;
    }

    if (cards.tap(event) === 'sent' && !beside.matches) close();
  });

  el.answer.addEventListener('submit', function (event) {
    event.preventDefault();
    if (!cards.sendAnswer(el.text.value)) return;
    el.text.value = '';
    if (!beside.matches) close();
  });
  el.text.addEventListener('input', function () { renderAnswer(cards.state()); });


  el.panel.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || event.defaultPrevented || !beside.matches) return;
    event.preventDefault();
    close();
  });

  function onLayout() {
    if (shown) deps.thread().keep(place);
  }
  if (beside.addEventListener) beside.addEventListener('change', onLayout);
  else beside.addListener(onLayout);

  return { cards: cards, refresh: cards.refresh, rowMark: rowMark };
}
