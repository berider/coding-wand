












import { T, t } from './texts.js';
import { formatStamp } from './time.js';
import { make } from './ui.js';


export function tellArgs(answer, number, id) {
  return answer + ' ' + number + ' @' + id;
}


export function isTellCard(data) {
  const card = data && data.kind === 'tell' ? data.card : null;
  return !!card && typeof card === 'object' && Number.isInteger(card.number) && typeof card.state === 'string' &&
    typeof card.text === 'string';
}



export function tellState(card) {
  return card.delivered ? 'sent' : card.state;
}



export function tellHead(card, removed) {

  const head = card.machine
    ? t('tellHeadMachine', { n: card.number, to: String(card.to || ''), machine: String(card.machine) })
    : t('tellHead', { n: card.number, to: String(card.to || '') });
  const now = tellState(card);
  let state = now;
  if (now === 'waiting') state = removed ? T.tellRemoved : T.tellWaiting;
  else if (now === 'sent') state = card.at ? t('tellSentAt', { at: String(card.at) }) : T.tellSent;
  else if (now === 'not_sent') state = card.why ? t('tellNotSentWhy', { why: String(card.why) }) : T.tellNotSent;
  return [head, state];
}




export function initTellCards(deps) {
  const pressing = new Set();

  function build() {
    const node = make('div', 'msg msg-bot msg-tell');
    const card = make('div', 'tell-card');
    const head = make('div', 'tell-head');
    head.appendChild(make('span', 'tell-title'));
    head.appendChild(make('span', 'tell-state'));
    card.appendChild(head);
    card.appendChild(make('p', 'tell-caption', T.tellCaption));
    card.appendChild(make('div', 'tell-text'));
    const box = make('div', 'tell-actions');
    box.setAttribute('role', 'group');
    const ok = make('button', 'button button-small button-primary tell-ok', T.tellOk);
    const no = make('button', 'button button-small tell-no', T.tellNo);
    ok.type = no.type = 'button';
    ok.addEventListener('click', function () { press(box, 'ok'); });
    no.addEventListener('click', function () { press(box, 'no'); });
    box.appendChild(ok);
    box.appendChild(no);
    box.hidden = true;
    card.appendChild(box);
    node.appendChild(card);
    node.appendChild(make('div', 'meta'));
    return node;
  }


  function fill(node, data, conversation) {
    const card = data.card;
    node.querySelector('.tell-title').textContent = tellHead(card)[0];
    node.dataset.state = tellState(card);
    node.card = card;

    node.querySelector('.tell-text').textContent = card.text;
    const meta = node.querySelector('.meta');
    meta.textContent = '';
    meta.appendChild(make('span', 'time', formatStamp(data.ts, true)));
    const box = node.querySelector('.tell-actions');
    const waiting = tellState(card) === 'waiting' && deps.isOwner();
    if (!waiting) pressing.delete(data.id);
    box.hidden = !waiting;
    box.dataset.id = String(data.id);
    box.dataset.number = waiting ? String(card.number) : '';
    box.dataset.conversation = String(conversation);
    rest(box);
  }

  function rest(box) {
    const busy = pressing.has(Number(box.dataset.id)) || !!(deps.removed && deps.removed(Number(box.dataset.conversation)));
    Array.prototype.forEach.call(box.querySelectorAll('button'), function (button) { button.disabled = busy; });
    const node = box.closest('.msg-tell');
    const removed = !!(deps.removed && deps.removed(Number(box.dataset.conversation)));
    node.querySelector('.tell-state').textContent = tellHead(node.card, removed)[1];
    node.classList.toggle('is-removed', removed);
  }


  function restAll() {
    Array.prototype.forEach.call(document.querySelectorAll('.tell-actions'), rest);
  }

  async function press(box, answer) {
    const id = Number(box.dataset.id);
    const number = Number(box.dataset.number);
    const conversation = Number(box.dataset.conversation);
    if (box.hidden || pressing.has(id) || !box.dataset.number) return;
    if (deps.removed && deps.removed(conversation)) return;
    pressing.add(id);
    rest(box);
    try {
      deps.posted(await deps.withCode(function () {
        return deps.api.action(conversation, 'tell', tellArgs(answer, number, id));
      }));


    } catch (err) {
      pressing.delete(id);
      rest(box);
      if (err.code !== 'CANCELLED') deps.handleError(err);
    }
  }

  return { build: build, fill: fill, isCard: isTellCard, rest: restAll };
}
