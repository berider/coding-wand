







export const BESIDE_QUERY = '(min-width: 1100px)';




const SIDE_BY_SIDE = { 1: 20, 2: 8, 3: 4, 4: 3 };

function own(object, key) {
  return Object.prototype.hasOwnProperty.call(object, key);
}



export function itemsOf(message) {
  const card = message && message.kind === 'ask' && message.card;
  const raw = card && Array.isArray(card.items) ? card.items : [];
  const items = [];
  raw.forEach(function (item) {
    if (!item || typeof item.n !== 'number' || typeof item.text !== 'string') return;
    items.push({
      n: item.n,
      text: item.text,
      options: (Array.isArray(item.options) ? item.options : []).filter(function (option) {
        return typeof option === 'string' && option.trim() !== '';
      }),
      entry: typeof item.entry === 'number' ? item.entry : null,
      at: typeof item.at === 'string' ? item.at : null,
      background: typeof item.background === 'string' && item.background.trim() ? item.background : null,
      message: typeof item.message === 'number' ? item.message : null,
    });
  });
  return items;
}


export function newestAsk(messages) {
  let found = null;
  (messages || []).forEach(function (message) {
    if (!message || typeof message.id !== 'number' || !itemsOf(message).length) return;
    if (!found || message.id > found.id) found = message;
  });
  return found;
}






export function openAsk(messages, asksOpen, newerUnloaded) {
  return asksOpen > 0 && !newerUnloaded ? newestAsk(messages) : null;
}




export function groups(items) {
  const found = [];
  (items || []).forEach(function (item) {
    const last = found[found.length - 1];
    if (last && item.entry !== null && last.entry === item.entry) {
      last.items.push(item);
      if (last.background === null) last.background = item.background;
      if (last.message === null) last.message = item.message;
      return;
    }
    found.push({ entry: item.entry, at: item.at, background: item.background, message: item.message, items: [item] });
  });
  return found;
}



export function toggle(chosen, n, option) {
  const next = Object.assign({}, chosen);
  if (own(next, n) && next[n] === option) delete next[n];
  else next[n] = option;
  return next;
}


export function prune(chosen, items) {
  const next = {};
  (items || []).forEach(function (item) {
    if (own(chosen || {}, item.n) && item.options.indexOf(chosen[item.n]) >= 0) next[item.n] = chosen[item.n];
  });
  return next;
}




export function carry(chosen, before, items) {
  const texts = {};
  (before || []).forEach(function (item) { texts[item.n] = item.text; });
  const next = {};
  (items || []).forEach(function (item) {
    if (own(chosen || {}, item.n) && own(texts, item.n) && texts[item.n] === item.text &&
        item.options.indexOf(chosen[item.n]) >= 0) next[item.n] = chosen[item.n];
  });
  return next;
}

export function chosenCount(chosen, items) {
  return Object.keys(prune(chosen, items)).length;
}







export function answerText(items, chosen, written) {
  const picked = prune(chosen, items);
  const lines = [];
  (items || []).forEach(function (item) {
    if (!own(picked, item.n)) return;
    lines.push(item.n + '. ' + picked[item.n]);
  });
  const text = typeof written === 'string' ? written.trim() : '';
  if (text) lines.push(text);
  return lines.join('\n');
}


export function stacked(options) {
  const room = own(SIDE_BY_SIDE, options.length) ? SIDE_BY_SIDE[options.length] : 0;
  return options.some(function (option) { return option.length > room; });
}




export function saidInTurn(messages) {
  const cards = (messages || []).filter(function (message) {
    return message && message.kind === 'progress' && typeof message.id === 'number' && message.card &&
      Array.isArray(message.card.entries);
  }).sort(function (a, b) { return a.id - b.id; });
  if (!cards.length) return { ref: null, entries: [] };
  const newest = cards[cards.length - 1];
  const ref = typeof newest.card.ref === 'string' && newest.card.ref ? newest.card.ref : null;
  const entries = new Map();
  cards.forEach(function (message) {
    if (ref === null ? message !== newest : message.card.ref !== ref) return;
    message.card.entries.forEach(function (entry) {
      if (!entry || typeof entry.n !== 'number' || typeof entry.text !== 'string') return;
      entries.set(entry.n, { n: entry.n, kind: entry.kind === 'status' ? 'status' : 'progress', text: entry.text,
        message: message.id });
    });
  });
  return { ref: ref, entries: Array.from(entries.values()).sort(function (a, b) { return a.n - b.n; }) };
}



export function entryHeadIndex(heads, n) {
  const start = String(n) + '. ';
  for (let i = 0; i < heads.length; i++) {
    if (typeof heads[i] === 'string' && heads[i].indexOf(start) === 0) return i;
  }
  return -1;
}
