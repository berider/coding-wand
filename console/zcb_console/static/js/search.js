




import { T, t } from './texts.js';
import { formatStamp } from './time.js';
import { formatSize } from './files.js';
import { searchText, searchParams, searchMerged, MAX_QUERY } from './searchhits.js';
import { $, show, make } from './ui.js';




export function initSearch(deps) {
  const el = {
    layer: $('search-layer'),
    form: $('search-form'),
    text: $('search-text'),
    close: $('search-close'),
    where: $('search-where'),
    here: $('search-here'),
    hereTitle: $('search-here-title'),
    kind: $('search-kind'),
    archived: $('search-archived'),
    note: $('search-note'),
    hits: $('search-hits'),
    cut: $('search-cut'),
    goOn: $('search-on'),
    more: $('search-more'),
  };
  let here = null;
  let inHere = false;
  let files = false;
  let asked = null;
  let hits = [];
  let token = 0;
  let busy = false;

  function note(text) {
    el.note.textContent = text || '';
    show(el.note, !!text);
  }


  function hitHead(hit) {
    const head = make('span', 'search-hit-head');
    if (asked.conversation === null) head.appendChild(make('span', 'search-hit-title', String(hit.title || '')));
    head.appendChild(make('span', 'search-hit-who', hit.from === 'me' ? T.searchFromMe : T.searchFromBot));
    head.appendChild(make('span', 'time search-hit-time', formatStamp(hit.ts, true)));
    return head;
  }

  function messageNode(hit) {
    const button = make('button', 'search-hit');
    button.type = 'button';
    button.dataset.conversation = String(hit.conversation);
    button.dataset.message = String(hit.message);
    button.appendChild(hitHead(hit));
    const text = make('span', 'search-hit-text');

    hit.parts.forEach(function (part, i) {
      text.appendChild(i % 2 ? make('mark', 'search-match', part) : document.createTextNode(part));
    });
    button.appendChild(text);
    return button;
  }

  function fileNode(hit) {
    const item = make('div', 'search-file');
    const link = make('a', 'search-file-link');
    link.setAttribute('href', hit.upload.url);
    link.setAttribute('download', hit.upload.name);
    link.appendChild(hitHead(hit));
    const name = make('span', 'search-hit-text', hit.upload.name);
    name.appendChild(make('span', 'file-size', formatSize(hit.upload.size)));
    link.appendChild(name);
    item.appendChild(link);
    const place = make('button', 'button button-small search-file-place', T.searchShow);
    place.type = 'button';
    place.dataset.conversation = String(hit.conversation);
    place.dataset.upload = String(hit.upload.id);
    item.appendChild(place);
    return item;
  }

  function render(state) {
    show(el.more, state.more && !state.cut && !busy);
    show(el.cut, state.cut && !busy);
  }


  function renderChoices() {
    Array.prototype.forEach.call(el.where.children, function (button) {
      button.setAttribute('aria-checked', (button === el.here) === inHere ? 'true' : 'false');
    });
    Array.prototype.forEach.call(el.kind.children, function (button) {
      button.setAttribute('aria-checked', (button.dataset.kind === 'files') === files ? 'true' : 'false');
    });
    el.archived.disabled = inHere;
    el.text.setAttribute('placeholder', files ? T.searchFileHint : T.searchTextHint);
  }


  function clear() {
    token += 1;
    busy = false;
    asked = null;
    hits = [];
    el.hits.textContent = '';
    note('');
    render({ more: false, cut: false });
  }


  function search() {
    clear();
    const text = searchText(el.text.value);
    if (!text && el.text.value.trim()) note(t('searchTooLong', { most: MAX_QUERY }));
    if (!text && (!files || el.text.value.trim())) return;
    asked = { text: text, conversation: inHere ? here : null, archived: el.archived.checked, files: files };
    load();
  }


  async function load() {
    const mine = ++token;
    busy = true;
    note(T.searchRunning);
    render({ more: false, cut: false });
    let answer;
    try {
      answer = await deps.api.search(searchParams(asked, hits));
    } catch (err) {
      if (mine !== token) return;
      busy = false;
      if (err.status === 401) return deps.handleError(err);
      note(deps.errorText(err));
      render({ more: false, cut: false });
      return;
    }
    if (mine !== token) return;
    busy = false;
    const state = searchMerged(hits, answer);
    state.hits.slice(hits.length).forEach(function (hit) { el.hits.appendChild(hit.upload ? fileNode(hit) : messageNode(hit)); });
    hits = state.hits;
    note(hits.length || state.cut ? '' : T.searchNone);
    render(state);
  }


  async function openPlace(button) {
    const mine = token;
    const conversation = Number(button.dataset.conversation);
    button.disabled = true;
    try {
      const answer = await deps.api.searchFile(conversation, Number(button.dataset.upload));
      if (mine !== token || !deps.layers.isOpen(el.layer)) return;
      deps.layers.close(el.layer);
      deps.openAt(conversation, answer.message);
    } catch (err) {
      if (err.status === 401) return deps.handleError(err);
      if (mine === token) note(deps.errorText(err));
    } finally {
      button.disabled = false;
    }
  }

  el.form.addEventListener('submit', function (event) {
    event.preventDefault();
    search();
  });
  el.where.addEventListener('click', function (event) {
    const button = event.target.closest && event.target.closest('.size-step');
    if (!button || (button === el.here) === inHere) return;
    inHere = !inHere;
    renderChoices();
    search();
  });
  el.kind.addEventListener('click', function (event) {
    const button = event.target.closest && event.target.closest('.size-step');
    if (!button || (button.dataset.kind === 'files') === files) return;
    files = !files;
    renderChoices();
    search();
  });
  el.archived.addEventListener('change', search);
  el.more.addEventListener('click', load);
  el.goOn.addEventListener('click', load);
  el.close.addEventListener('click', function () { deps.layers.close(el.layer); });
  el.hits.addEventListener('click', function (event) {
    const place = event.target.closest && event.target.closest('.search-file-place');
    if (place) openPlace(place);
    const hit = event.target.closest && event.target.closest('.search-hit');
    if (!hit) return;
    deps.layers.close(el.layer);
    deps.openAt(Number(hit.dataset.conversation), Number(hit.dataset.message));
  });

  return {

    open: function (text, id) {
      const view = deps.conversation(id !== null ? id : deps.openId());
      here = view ? view.id : null;
      inHere = id !== null && here !== null;
      files = false;
      el.archived.checked = false;
      el.hereTitle.textContent = view ? view.title || T.untitled : '';
      show(el.here, here !== null);
      el.text.value = text || '';
      renderChoices();
      deps.layers.open(el.layer);
      search();
      if (!asked) el.text.focus();
    },
  };
}
