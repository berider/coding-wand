



import { T, t } from './texts.js';
import { formatStamp } from './time.js';
import { renderBody } from './render.js';
import { itemsOf, openAsk, toggle, carry, chosenCount, answerText, stacked } from './asks.js';
import { make } from './ui.js';





export function initAskCards(deps) {
  const nodes = new Map();
  let open = null;
  let chosen = {};
  let sent = false;
  const listeners = [];




  function itemNode(item, ask) {
    const node = make('div', 'ask-item');
    node.dataset.n = String(item.n);
    node.dataset.ask = String(ask);
    node.appendChild(make('span', 'ask-num', String(item.n)));
    const main = make('div', 'ask-main');
    const text = make('div', 'body ask-text');
    text.appendChild(renderBody(item.text));
    main.appendChild(text);
    if (item.options.length) {
      const box = make('div', stacked(item.options) ? 'ask-options is-stacked' : 'ask-options');
      box.setAttribute('role', 'group');
      item.options.forEach(function (option) {
        const button = make('button', 'ask-option');
        button.type = 'button';
        button.dataset.option = option;
        button.appendChild(make('span', 'ask-option-text', option));
        box.appendChild(button);
      });
      main.appendChild(box);
    } else {


      const write = make('button', 'ask-write', T.askWriteHere);
      write.type = 'button';
      main.appendChild(write);
    }
    node.appendChild(main);
    return node;
  }



  function markItems(root) {
    Array.prototype.forEach.call(root.querySelectorAll('.ask-item'), function (node) {
      const live = !!open && Number(node.dataset.ask) === open.id;
      const several = live && open.items.length > 1;
      const n = Number(node.dataset.n);
      Array.prototype.forEach.call(node.querySelectorAll('.ask-option'), function (button) {
        const on = several && chosen[n] === button.dataset.option;
        button.disabled = !live || sent;
        button.classList.toggle('is-chosen', on);
        if (several) button.setAttribute('aria-pressed', on ? 'true' : 'false');
        else button.removeAttribute('aria-pressed');
      });
    });
  }


  function sendLabel() {
    const count = open ? chosenCount(chosen, open.items) : 0;
    return count ? t('askSendChosenN', { n: count }) : T.askSendChosen;
  }



  function typeOf(data) {
    if (data.kind === 'ask') return itemsOf(data).length ? 'ask' : '';
    return data.kind === 'ask_old' ? 'askold' : '';
  }

  function build(type) {
    const node = make('div', 'msg msg-bot');
    if (type === 'askold') {

      node.classList.add('msg-ask-old');
      node.appendChild(make('span', 'ask-old-text', T.askOld));
      return node;
    }
    node.classList.add('msg-ask');
    const card = make('div', 'ask-card');
    const head = make('div', 'ask-head');
    head.appendChild(make('span', 'ask-mark', T.askMark));
    head.appendChild(make('span', 'ask-title', T.askTitle));
    head.appendChild(make('span', 'ask-count'));
    const more = make('button', 'ask-more', T.askWithContext);
    more.type = 'button';
    head.appendChild(more);
    card.appendChild(head);
    card.appendChild(make('div', 'ask-items'));
    const bar = make('div', 'ask-send');
    const button = make('button', 'button button-primary ask-send-button', T.askSendChosen);
    button.type = 'button';
    bar.appendChild(button);
    bar.appendChild(make('span', 'ask-hint', T.askChooseHint));
    card.appendChild(bar);
    node.appendChild(card);
    node.appendChild(make('div', 'meta'));
    return node;
  }



  function markCard(node, id) {
    const live = !!open && open.id === id;
    node.classList.toggle('is-open', live);
    node.querySelector('.ask-more').hidden = !live;
    const bar = node.querySelector('.ask-send');
    const several = live && open.items.length > 1 && open.items.some(function (item) { return item.options.length > 0; });
    bar.hidden = !several;
    if (several) {
      const button = bar.querySelector('.ask-send-button');
      button.textContent = sendLabel();
      button.disabled = sent || !chosenCount(chosen, open.items);
    }
    markItems(node);
  }

  function fill(node, data, type) {
    if (type === 'askold') return;
    const items = itemsOf(data);
    nodes.set(data.id, node);
    node.classList.toggle('is-single', items.length === 1);
    node.querySelector('.ask-count').textContent = t('askCount', { n: items.length });
    const list = node.querySelector('.ask-items');
    list.textContent = '';
    items.forEach(function (item) { list.appendChild(itemNode(item, data.id)); });
    const meta = node.querySelector('.meta');
    meta.textContent = '';
    meta.appendChild(make('span', 'time', formatStamp(data.ts, true)));
    markCard(node, data.id);
  }



  function redraw() {
    nodes.forEach(function (node, id) {
      if (node.isConnected) markCard(node, id);
      else nodes.delete(id);
    });
    listeners.forEach(function (fn) { fn(); });
  }



  function refresh() {
    const conversation = deps.conversation();
    const message = conversation === null ? null : openAsk(deps.loaded(), deps.asksOpen(conversation), deps.hasNewer());
    const next = message ? { conversation: conversation, id: message.id, items: itemsOf(message) } : null;
    const same = !!next && !!open && next.conversation === open.conversation;
    chosen = same ? carry(chosen, open.items, next.items) : {};
    if (!same || next.id !== open.id) sent = false;
    open = next;
    redraw();
  }

  function send(text) {
    if (!open || sent || !text) return false;
    const card = open.id;
    sent = true;
    deps.send(open.conversation, text, function () {

      if (open && open.id === card) {
        sent = false;
        redraw();
      }
    });
    redraw();
    return true;
  }



  function tap(event) {
    const target = event.target;
    if (!target.closest) return '';
    if (target.closest('.ask-more, .ask-write')) {
      deps.openPanel();
      return 'panel';
    }
    if (target.closest('.ask-send-button')) return sendAnswer('') ? 'sent' : '';
    const button = target.closest('.ask-option');
    const node = button && button.closest('.ask-item');
    if (!node || button.disabled || !open || sent || Number(node.dataset.ask) !== open.id) return '';
    const n = Number(node.dataset.n);
    const option = button.dataset.option;
    if (open.items.length === 1) {
      const only = {};
      only[n] = option;
      return send(answerText(open.items, only, '')) ? 'sent' : '';
    }
    chosen = toggle(chosen, n, option);
    redraw();
    return 'chosen';
  }


  function sendAnswer(written) {
    return !!open && send(answerText(open.items, chosen, written));
  }

  return {
    typeOf: typeOf,
    build: build,
    fill: fill,
    refresh: refresh,
    tap: tap,
    sendAnswer: sendAnswer,
    itemNode: itemNode,
    markItems: markItems,
    sendLabel: sendLabel,

    state: function () { return { open: open, chosen: chosen, sent: sent }; },

    onChange: function (fn) { listeners.push(fn); },
  };
}
