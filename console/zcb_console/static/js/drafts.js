



const PREFIX = 'zcb.console.draft.';


export function createDrafts(storage) {
  const memory = new Map();
  const here = new Set();

  function key(conversation) { return PREFIX + conversation; }

  function get(conversation) {
    if (memory.has(conversation)) return memory.get(conversation);
    let stored = null;
    try {
      stored = storage ? storage.getItem(key(conversation)) : null;
    } catch (e) {
      stored = null;
    }
    const text = typeof stored === 'string' ? stored : '';
    memory.set(conversation, text);
    return text;
  }


  function set(conversation, text) {
    const value = String(text || '');
    memory.set(conversation, value);
    try {
      if (!storage) return;
      if (value) storage.setItem(key(conversation), value);
      else storage.removeItem(key(conversation));
    } catch (e) {

    }
  }


  function restore(conversation, text) {
    const now = get(conversation);
    const back = String(text || '');
    const value = !now ? back : !back ? now : back + '\n' + now;
    set(conversation, value);
    return value;
  }


  function sending(conversation) { return JSON.parse(get('sending.' + conversation) || '{}'); }
  function keepSending(conversation, texts) {
    set('sending.' + conversation, Object.keys(texts).length ? JSON.stringify(texts) : '');
  }

  function hold(conversation, id, text) {
    here.add(id);
    keepSending(conversation, Object.assign(sending(conversation), { [id]: text }));
  }


  function settle(conversation, id) {
    const texts = sending(conversation);
    delete texts[id];
    keepSending(conversation, texts);
  }



  function unsent(conversation, stored) {
    const texts = sending(conversation);
    const back = [];
    Object.keys(texts).forEach(function (id) {
      if (here.has(id)) return;
      if (stored.indexOf(id) < 0) back.push(texts[id]);
      delete texts[id];
    });
    keepSending(conversation, texts);
    return back.join('\n');
  }

  return { get: get, set: set, restore: restore, hold: hold, settle: settle, unsent: unsent };
}
