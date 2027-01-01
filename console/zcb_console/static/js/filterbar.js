




import { $, show } from './ui.js';


export function initFilterBar(deps) {
  const el = { title: $('app-name'), box: $('search-box'), text: $('search'), on: $('search-button'), off: $('search-off'), add: $('new-button') };
  let opened = false;

  function set(value) {
    opened = value;
    show(el.box, opened);
    show(el.off, opened);
    show(el.title, !opened);
    show(el.on, !opened);
    show(el.add, !opened);
    deps.changed();
  }

  function open() {
    if (opened) return;
    set(true);
    el.text.focus();
  }

  function close() {
    if (!opened) return;
    const held = document.activeElement === el.text;
    set(false);
    if (el.text.value) {
      el.text.value = '';
      deps.query('');
    }
    if (held) el.on.focus();
  }

  el.on.addEventListener('click', open);
  el.off.addEventListener('click', close);
  el.text.addEventListener('input', function () { deps.query(el.text.value); });
  el.text.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    close();
  });
  set(false);

  return { open: open, close: close, isOpen: function () { return opened; } };
}
