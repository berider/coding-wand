





import { T, t } from './texts.js';
import { quoteText, resendAsks, withoutHidden } from './quote.js';
import { forwardBody } from './forward.js';
import { canEnlarge } from './reader.js';
import { $, show, make } from './ui.js';


export function selectedIn(node) {
  const selection = window.getSelection ? window.getSelection() : null;
  if (!selection || !selection.rangeCount || selection.isCollapsed) return '';
  const range = selection.getRangeAt(0);
  if (!node.contains(range.commonAncestorContainer)) return '';
  return selection.toString();
}


export function wholeText(entry) {
  const node = entry.node;
  if (entry.type === 'me' || entry.type === 'bot') return String(entry.data.content || '');
  if (entry.type === 'tell') {
    return node.querySelector('.tell-title').innerText + ' ' + node.querySelector('.tell-state').innerText + '\n\n' +
      node.querySelector('.tell-text').textContent;
  }
  const main = node.querySelector('.card, .ask-card');
  return main ? main.innerText.trim() : String(entry.data.content || '');
}


export function moreButton() {
  const button = make('button', 'msg-more');
  button.type = 'button';
  button.setAttribute('aria-label', T.messageMenu);
  button.setAttribute('aria-haspopup', 'menu');
  button.appendChild(make('span', 'msg-more-dots', '⋯'));
  return button;
}





export function initMessageMenu(deps) {
  const el = {
    menu: $('msg-menu'),
    copy: $('msg-menu-copy'),
    enlarge: $('msg-menu-enlarge'),
    quote: $('msg-menu-quote'),
    forward: $('msg-menu-forward'),
    resend: $('msg-menu-resend'),
    close: $('msg-menu-close'),
  };
  let current = null;

  function close() {
    deps.layers.close(el.menu);
  }



  el.copy.addEventListener('click', function () {
    const clean = withoutHidden(current ? wholeText(current.entry) : '');
    close();
    deps.copyText(clean.text).then(function () {
      deps.toast(clean.dropped ? t('hiddenDropped', { n: clean.dropped }) : T.copiedWhole);
    }, function () { deps.toast(T.copyFailed); });
  });

  el.enlarge.addEventListener('click', function () {
    const chosen = current;
    close();
    if (chosen) deps.enlarge(chosen.entry);
  });

  el.quote.addEventListener('click', function () {
    const id = deps.conversation();
    const chosen = current;
    close();
    if (!chosen || id === null) return;
    const clean = withoutHidden(chosen.part || wholeText(chosen.entry));
    deps.quote(id, quoteText(clean.text));
    if (clean.dropped) deps.toast(t('hiddenDropped', { n: clean.dropped }));
  });

  el.forward.addEventListener('click', function () {
    const id = deps.conversation();
    const chosen = current;
    close();
    if (!chosen || id === null) return;
    const clean = withoutHidden(forwardBody(chosen.part, wholeText(chosen.entry)));
    deps.forward(id, clean.text);
    if (clean.dropped) deps.toast(t('hiddenDropped', { n: clean.dropped }));
  });

  el.resend.addEventListener('click', async function () {
    const id = deps.conversation();
    const text = current ? String(current.entry.data.content || '') : '';
    close();
    if (id === null || !text) return;
    if (resendAsks(text) && !(await deps.dialogs.ask({ text: T.resendAsk, detail: text, yes: T.send }))) return;
    deps.send(id, text);
  });

  el.close.addEventListener('click', close);

  return {

    open: function (entry, part) {
      current = { entry: entry, part: part || '' };
      show(el.enlarge, canEnlarge(entry));
      show(el.quote, !deps.readOnly());
      show(el.resend, entry.type === 'me' && !!entry.data.content);
      deps.layers.open(el.menu);
    },
  };
}
