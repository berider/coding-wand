




import { ApiError } from './api.js';
import { LARGEST, decodeText } from './filekinds.js';
import { formatSize } from './files.js';
import { showPdf } from './pdfview.js';
import { renderBody, wireCopyButtons } from './render.js';
import { T } from './texts.js';
import { $, make, show } from './ui.js';
import { wordDocument } from './wordview.js';


class Refusal extends Error {}

function unreached() {
  return new ApiError(0, 'NETWORK', '');
}


async function answerFor(file, signal, headers) {
  let response;
  try {
    response = await fetch(file.path, { credentials: 'same-origin', cache: 'no-store', signal: signal, headers: headers || {} });
  } catch (err) {
    throw unreached();
  }
  if (!response.ok) throw new ApiError(response.status, 'HTTP_' + response.status, '');
  return response;
}

async function bytesOf(file, signal) {
  const most = LARGEST[file.kind];
  if (file.size > most) throw new Refusal(T.previewTooLarge);
  const response = await answerFor(file, signal);

  if (Number(response.headers.get('Content-Length')) > most) {
    response.body.cancel();
    throw new Refusal(T.previewTooLarge);
  }
  try {
    return new Uint8Array(await response.arrayBuffer());
  } catch (err) {
    throw unreached();
  }
}

async function textOf(file, signal) {
  const text = decodeText(await bytesOf(file, signal));
  if (text === null) throw new Refusal(T.previewUnreadable);
  if (!text.trim()) throw new Refusal(T.previewEmpty);
  return text;
}



const SHOW = {
  text: async function (file, view) {
    const text = await textOf(file, view.signal);
    view.body.appendChild(make('pre', 'preview-text', text));
  },


  markdown: async function (file, view) {
    const text = await textOf(file, view.signal);
    view.body.classList.add('body', 'preview-document');
    view.body.appendChild(renderBody(text, { mine: true }));
  },
  pdf: async function (file, view) {
    try {
      await showPdf(file, view);
    } catch (err) {
      if (err.name === 'PasswordException') throw new Refusal(T.previewPassword);
      if (typeof err.status === 'number') throw err;



      if (err.name !== 'InvalidPDFException') (await answerFor(file, view.signal, { Range: 'bytes=0-0' })).body.cancel();
      throw new Refusal(T.previewUnreadable);
    }
  },
  word: async function (file, view) {
    const bytes = await bytesOf(file, view.signal);
    let content;
    try {
      content = await wordDocument(bytes, view.signal);
    } catch (err) {
      throw err.name === 'NotLoaded' ? unreached() : new Refusal(T.previewUnreadable);
    }
    view.body.classList.add('body', 'preview-document');
    view.body.appendChild(make('p', 'preview-simple', T.previewSimple));
    view.body.appendChild(content);
  },
};



function reason(err) {
  if (err instanceof Refusal) return err.message;
  if (err.status === 404 || err.status === 403) return T.previewGone;
  return err.status === 0 ? T.networkError : T.unknownError;
}


export function initPreview(deps) {
  const el = { layer: $('preview-layer'), name: $('preview-name'), size: $('preview-size'), download: $('preview-download'),
    close: $('preview-close'), scroll: $('preview-scroll'), body: $('preview-body'), loading: $('preview-loading'),
    failed: $('preview-failed'), why: $('preview-why'), instead: $('preview-instead') };
  let open = null;
  let before = null;

  function clear() {
    if (open) open.abort();
    open = null;
    el.body.textContent = '';
    show(el.failed, false);
  }

  function close() {
    deps.layers.close(el.layer);
  }


  function openFile(file) {
    clear();
    const mine = new AbortController();
    open = mine;
    el.name.textContent = file.name;
    el.size.textContent = typeof file.size === 'number' ? formatSize(file.size) : '';
    [el.download, el.instead].forEach(function (link) {
      link.setAttribute('href', file.path);
      link.setAttribute('download', file.name);
    });
    show(el.loading, true);
    if (!deps.layers.isOpen(el.layer)) before = document.activeElement;
    deps.layers.open(el.layer, function () {
      clear();
      deps.closed();

      if (before && before.isConnected) before.focus({ preventScroll: true });
      before = null;
    });
    el.scroll.scrollTop = 0;
    el.scroll.focus();

    const body = make('div', 'preview-content');
    return SHOW[file.kind](file, { body: body, scroll: el.scroll, signal: mine.signal }).then(function () {
      if (open !== mine) return;
      el.body.appendChild(body);
      show(el.loading, false);
    }, function (err) {
      if (open !== mine) return;
      show(el.loading, false);
      if (err.status === 401) deps.handleError(new ApiError(401, 'LOGIN', ''));
      el.why.textContent = reason(err);
      show(el.failed, true);
    });
  }

  el.close.addEventListener('click', close);
  wireCopyButtons(el.body, deps.toast);


  document.addEventListener('click', function (event) {
    const link = event.target.closest && event.target.closest('a.file-link[data-preview]');
    if (!link || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openFile({ path: link.getAttribute('href'), name: link.getAttribute('download'), kind: link.dataset.preview,
      size: link.dataset.size ? Number(link.dataset.size) : undefined });
  });

  return { close: close, isOpen: function () { return deps.layers.isOpen(el.layer); } };
}
