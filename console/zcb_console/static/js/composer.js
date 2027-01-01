


import { T, t } from './texts.js';
import { paletteQuery, filterCommands, completion, moveIndex } from './commands.js';
import { createDrafts } from './drafts.js';
import { withQuote } from './quote.js';
import { initVoice, rightButton } from './voice.js';
import { $, show, make, label } from './ui.js';



function keyboardDevice() {
  return !!(window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches);
}

function sessionStore() {
  try {
    return window.sessionStorage;
  } catch (e) {
    return null;
  }
}








export function initComposer(deps) {
  const el = {
    form: $('composer'),
    text: $('text'),
    send: $('send-button'),
    voice: $('voice-button'),
    stop: $('stop-button'),
    more: $('more-button'),
    palette: $('palette'),
    file: $('file-input'),
    grow: $('composer-grow'),
    conv: $('conv'),
  };
  const drafts = createDrafts(sessionStore());

  const voice = initVoice({
    toast: deps.toast,
    conversation: function () { return conversation; },
    deliver: function (id, file) { deps.attachments.add(id, [file], true); },
  });

  let conversation = null;
  let stopTimer = null;


  let paletteShown = false;
  let paletteItems = [];
  let paletteIndex = -1;
  let dismissed = false;
  let large = false;

  function autoGrow() {

    el.text.style.height = large ? '' : 'auto';
    if (large) return;

    const border = el.text.offsetHeight - el.text.clientHeight;


    const most = parseFloat(getComputedStyle(el.text).maxHeight);
    const wanted = el.text.scrollHeight + border;
    const height = most > 0 ? Math.min(wanted, most) : wanted;
    el.text.style.height = height + 'px';

    el.form.classList.toggle('is-tall', height >= 84);
  }



  function setLarge(value) {
    if (large === value) return;
    large = value;
    el.conv.classList.toggle('is-writing', large);
    label(el.grow, large ? T.composerShrink : T.composerGrow);
    autoGrow();
    deps.resized();
  }

  function setText(value) {
    el.text.value = value;
    refreshSend();
    autoGrow();
  }



  function closePalette() {
    if (!paletteShown) return;
    paletteShown = false;
    paletteItems = [];
    paletteIndex = -1;
    show(el.palette, false);
    el.palette.textContent = '';
    el.text.removeAttribute('aria-activedescendant');
  }

  function highlight() {
    Array.prototype.forEach.call(el.palette.querySelectorAll('.palette-item'), function (row, i) {
      const on = i === paletteIndex;
      row.setAttribute('aria-selected', on ? 'true' : 'false');
      if (on) {
        el.text.setAttribute('aria-activedescendant', row.id);
        if (row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
      }
    });
  }


  function paletteCaption() {
    const caption = make('p', 'palette-caption');
    caption.appendChild(make('span', 'palette-caption-name', T.commandsCaption));
    caption.appendChild(make('span', 'palette-caption-hint', T.commandsCaptionHint));
    return caption;
  }

  function paletteLine(text) {
    paletteItems = [];
    paletteIndex = -1;
    el.palette.textContent = '';
    el.palette.appendChild(paletteCaption());
    el.palette.appendChild(make('p', 'palette-note', text));
    el.text.removeAttribute('aria-activedescendant');
  }

  function renderPalette(query) {
    const info = deps.commands(conversation);

    if (!info.commands.length && (info.loading || info.state === 'loading')) return paletteLine(T.commandsLoading);
    if (info.state === 'away') return paletteLine(T.commandsAway);
    if (info.state === 'late') return paletteLine(T.commandsLate);
    if (info.state === 'failed') return paletteLine(T.commandsFailed);
    if (!info.commands.length) return paletteLine(info.empty === 'none_to_offer' ? T.commandsNoneToOffer : T.commandsNone);
    const items = filterCommands(info.commands, query);
    if (!items.length) return paletteLine(T.commandsNoMatch);

    const keep = paletteIndex >= 0 && paletteItems[paletteIndex] ? paletteItems[paletteIndex].name : null;
    paletteItems = items;
    paletteIndex = Math.max(0, items.findIndex(function (item) { return item.name === keep; }));
    el.palette.textContent = '';
    el.palette.appendChild(paletteCaption());
    items.forEach(function (item, i) {
      const row = make('div', 'palette-item');
      row.id = 'palette-item-' + i;
      row.setAttribute('role', 'option');
      row.dataset.name = item.name;
      const head = make('div', 'palette-head');
      head.appendChild(make('span', 'palette-name', '/' + item.name));
      if (item.hint) head.appendChild(make('span', 'palette-hint', item.hint));
      row.appendChild(head);
      if (item.description) row.appendChild(make('div', 'palette-desc', item.description));
      el.palette.appendChild(row);
    });
    highlight();
  }


  function refreshPalette() {
    const query = conversation === null ? null : paletteQuery(el.text.value);
    if (query === null) {
      dismissed = false;
      closePalette();
      return;
    }
    if (dismissed) return;
    if (!paletteShown) {
      paletteShown = true;
      show(el.palette, true);
      deps.wantCommands(conversation);
    }
    renderPalette(query);
  }

  function choose(item) {
    setText(completion(item.name));
    drafts.set(conversation, el.text.value);
    el.text.focus();
    el.text.setSelectionRange(el.text.value.length, el.text.value.length);
    refreshPalette();
  }





  function refreshSend() {
    el.form.classList.toggle('has-text', !!el.text.value);
    const files = conversation === null ? 0 : deps.attachments.count(conversation);
    el.send.disabled = conversation === null || deps.attachments.uploading(conversation) || (!el.text.value.trim() && !files);
    const which = rightButton(conversation !== null && voice.available && deps.hears(conversation), el.text.value, files);
    show(el.send, which !== 'voice');
    show(el.voice, which !== 'send');
  }

  function submit() {
    if (conversation === null) return;
    if (deps.attachments.uploading(conversation)) {
      deps.toast(T.uploadsGoing);
      return;
    }
    const content = el.text.value.replace(/\s+$/, '');
    const before = deps.attachments.count(conversation);
    const max = deps.maxChars();
    if (Array.from(content).length > max) {
      deps.toast(t('tooLong', { max: max }));
      return;
    }

    const uploads = deps.attachments.take(conversation);
    if (!content.trim() && !uploads.length) return;
    if (uploads.length < before) deps.toast(T.uploadsLeft);
    setLarge(false);
    setText('');
    drafts.set(conversation, '');
    refreshPalette();
    const id = deps.send(conversation, content, uploads);
    if (content.trim()) drafts.hold(conversation, id, content);
  }

  function stopReady() {
    clearTimeout(stopTimer);
    stopTimer = null;
    el.stop.disabled = false;
    label(el.stop, T.stop);
  }

  el.form.addEventListener('submit', function (event) {
    event.preventDefault();
    submit();
  });

  el.text.addEventListener('input', function () {
    refreshSend();
    autoGrow();
    if (conversation !== null) drafts.set(conversation, el.text.value);
    refreshPalette();
  });

  el.text.addEventListener('keydown', function (event) {

    if (event.isComposing || event.keyCode === 229) return;
    if (paletteShown) {
      if (event.key === 'Escape') {
        event.preventDefault();
        dismissed = true;
        closePalette();
        return;
      }
      if (paletteItems.length) {
        const step = event.key === 'ArrowDown' ? 1 : event.key === 'ArrowUp' ? -1 : 0;
        if (step) {
          event.preventDefault();
          paletteIndex = moveIndex(paletteIndex, step, paletteItems.length);
          highlight();
          return;
        }
        if ((event.key === 'Enter' && !event.shiftKey) || event.key === 'Tab') {
          event.preventDefault();
          choose(paletteItems[paletteIndex]);
          return;
        }
      }
    }
    if (event.key !== 'Enter' || event.shiftKey) return;
    if (event.ctrlKey || event.metaKey || keyboardDevice()) {
      event.preventDefault();
      submit();
    }
  });

  el.grow.addEventListener('click', function () { setLarge(!large); });

  el.form.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || !large || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    setLarge(false);
  });


  [el.send, el.voice, el.stop, el.grow, el.palette].forEach(function (node) {
    node.addEventListener('mousedown', function (event) { event.preventDefault(); });
  });

  el.more.addEventListener('click', function () {
    if (conversation !== null) deps.more(conversation);
  });


  el.file.addEventListener('change', function () {
    if (conversation !== null && el.file.files.length) deps.attachments.add(conversation, el.file.files);
    el.file.value = '';
  });
  el.text.addEventListener('paste', function (event) {
    const files = event.clipboardData && event.clipboardData.files;
    if (!files || !files.length || conversation === null) return;
    event.preventDefault();
    deps.attachments.add(conversation, files);
  });

  el.palette.addEventListener('click', function (event) {
    const row = event.target.closest && event.target.closest('.palette-item');
    if (!row) return;
    const item = paletteItems.filter(function (other) { return other.name === row.dataset.name; })[0];
    if (item) choose(item);
  });

  el.stop.addEventListener('click', function () {
    if (conversation === null || el.stop.disabled) return;
    el.stop.disabled = true;
    label(el.stop, T.stopping);

    stopTimer = setTimeout(stopReady, 5000);
    deps.stop(conversation).catch(function () { stopReady(); });
  });

  return {


    setConversation: function (id, writable) {
      voice.cancel();
      setLarge(false);
      if (conversation !== null) drafts.set(conversation, el.text.value);
      conversation = id;
      dismissed = false;
      stopReady();
      setText(id === null ? '' : drafts.get(id));
      deps.attachments.setConversation(id !== null && writable !== false ? id : null);
      refreshSend();
      refreshPalette();
    },

    attachmentsChanged: function (id) {
      if (id === conversation) refreshSend();
    },

    sessionChanged: function (id) {
      if (id === conversation) refreshSend();
    },


    voiceUploaded: function (id) {
      const before = deps.attachments.count(id);
      const uploads = deps.attachments.take(id);
      if (uploads.length < before && !deps.attachments.uploading(id)) deps.toast(T.uploadsLeft);
      deps.send(id, T.voiceText, uploads);
    },

    chooseFiles: function () { el.file.click(); },
    setBusy: function (busy) {
      if (el.stop.hidden === !busy) return;
      show(el.stop, busy);
      stopReady();
      autoGrow();
    },



    giveBack: function (id, text, always, uploads) {

      if (uploads && uploads.length) deps.attachments.putBack(id, uploads);
      if (always) {
        if (id === conversation) drafts.set(id, el.text.value);
        const value = drafts.restore(id, text);
        if (id === conversation) {
          setText(value);
          refreshPalette();
        }
        return;
      }
      if (id === conversation) {
        if (!el.text.value) {
          setText(text);
          drafts.set(id, text);
          refreshPalette();
        }
      } else if (!drafts.get(id)) {
        drafts.set(id, text);
      }
    },

    settled: drafts.settle,

    recover: function (id, stored) {
      const text = drafts.unsent(id, stored);
      if (text) this.giveBack(id, text, true);
    },
    commandsChanged: function (id) {
      if (id === conversation && paletteShown) refreshPalette();
    },
    focus: function () { el.text.focus(); },

    isLarge: function () { return large; },
    shrink: function () { setLarge(false); },

    quote: function (id, quotation) {
      if (id !== conversation) return;
      const next = withQuote(el.text.value, quotation);
      setText(next.value);
      drafts.set(id, next.value);
      el.text.focus();
      el.text.setSelectionRange(next.caret, next.caret);
      el.text.scrollTop = el.text.scrollHeight;
      refreshSend();
      refreshPalette();
    },
    fit: autoGrow,
  };
}
