




import { T, t } from './texts.js';
import { formatSize } from './files.js';
import { $, show, make } from './ui.js';





export function initAttachments(deps) {
  const el = { row: $('attachments'), conv: $('conv') };
  const kept = new Map();
  let shown = null;
  let sequence = 0;
  let queue = Promise.resolve();

  function list(conversation) {
    return kept.get(conversation) || [];
  }

  function render() {
    const items = shown === null ? [] : list(shown);
    Array.prototype.slice.call(el.row.children).forEach(function (node) {
      if (!items.some(function (item) { return item.node === node; })) el.row.removeChild(node);
    });
    items.forEach(function (item) {
      if (item.node.parentNode !== el.row) el.row.appendChild(item.node);
    });
    show(el.row, items.length > 0);
  }

  function changed(conversation) {
    if (conversation === shown) render();
    deps.changed(conversation);
  }

  function paint(item) {
    item.node.classList.toggle('is-done', item.state === 'done');
    item.node.classList.toggle('is-failed', item.state === 'failed');
    item.bar.hidden = item.state !== 'uploading';
    item.retry.hidden = item.state !== 'failed';
    item.status.textContent = item.state === 'failed' ? T.uploadFailed : formatSize(item.size);
  }

  function remove(item) {

    if (item.state === 'uploading' && item.abort) item.abort();
    deps.discardUpload(item.ticket);
    item.state = 'removed';
    kept.set(item.conversation, list(item.conversation).filter(function (other) { return other !== item; }));
    changed(item.conversation);
  }

  function run(item) {
    if (item.state !== 'uploading') return Promise.resolve();
    const job = deps.uploadFile(item.file, function (fraction) { item.bar.value = fraction; }, item.ticket);
    item.abort = job.abort;
    return job.promise.then(function (answer) {
      item.state = 'done';
      item.upload = { id: answer.id, url: answer.url, name: answer.name || item.name, size: item.size };
      item.name = item.upload.name;
      item.label.textContent = item.name;
      item.bar.value = 1;
      paint(item);
      changed(item.conversation);
      if (item.voice) deps.voiceUploaded(item.conversation);
    }, function (err) {
      if (err.code === 'ABORTED' || item.state === 'removed') return;
      item.state = 'failed';
      paint(item);
      deps.toast(t('uploadFailedWhy', { name: item.name, why: deps.errorText(err) }));
      changed(item.conversation);
      if (err.status === 401) deps.handleError(err);
    });
  }

  function retry(item) {
    if (item.state !== 'failed') return;
    item.state = 'uploading';
    paint(item);
    changed(item.conversation);
    queue = queue.then(function () { return run(item); });
  }



  function chip(item) {
    const node = make('div', 'attachment');
    item.label = make('span', 'attachment-name', item.name);
    item.status = make('span', 'attachment-size');
    item.bar = make('progress', 'attachment-bar');
    item.bar.max = 1;
    item.bar.value = 0;
    item.retry = make('button', 'button button-small attachment-retry', T.uploadRetry);
    item.retry.type = 'button';
    item.retry.addEventListener('click', function () { retry(item); });
    const off = make('button', 'attachment-remove', '\u2715');
    off.type = 'button';
    off.setAttribute('aria-label', t('uploadRemove', { name: item.name }));
    off.setAttribute('title', T.uploadRemoveTitle);
    off.addEventListener('click', function () { remove(item); });
    node.appendChild(item.label);
    node.appendChild(item.status);
    node.appendChild(item.bar);
    node.appendChild(item.retry);
    node.appendChild(off);
    item.node = node;
    paint(item);
    return item;
  }


  function add(conversation, files, isVoice) {
    if (conversation === null || conversation === undefined) return;
    const max = deps.maxBytes();
    Array.prototype.forEach.call(files || [], function (file) {
      const name = file.name || T.uploadUnnamed;
      if (max && file.size > max) {
        deps.toast(t('uploadTooLarge', { name: name, max: formatSize(max) }));
        return;
      }


      const item = chip({ id: ++sequence, conversation: conversation, file: file, name: name, size: file.size,
        state: 'uploading', upload: null, abort: null, ticket: {}, voice: !!isVoice });
      kept.set(conversation, list(conversation).concat([item]));
      queue = queue.then(function () { return run(item); });
    });
    changed(conversation);
  }



  function carriesFiles(event) {
    const types = event.dataTransfer && event.dataTransfer.types;
    return !!types && Array.prototype.indexOf.call(types, 'Files') >= 0;
  }

  let over = 0;
  function dropMark(on) {
    el.conv.classList.toggle('is-drop', on);
  }
  el.conv.addEventListener('dragenter', function (event) {
    if (!carriesFiles(event) || shown === null) return;
    event.preventDefault();
    over += 1;
    dropMark(true);
  });
  el.conv.addEventListener('dragover', function (event) {
    if (carriesFiles(event) && shown !== null) event.preventDefault();
  });
  el.conv.addEventListener('dragleave', function (event) {
    if (!carriesFiles(event)) return;
    over = Math.max(0, over - 1);
    if (!over) dropMark(false);
  });
  el.conv.addEventListener('drop', function (event) {
    if (!carriesFiles(event)) return;
    event.preventDefault();
    over = 0;
    dropMark(false);
    if (shown !== null) add(shown, event.dataTransfer.files);
  });

  return {

    setConversation: function (id) {
      shown = id;
      over = 0;
      dropMark(false);
      render();
    },
    add: add,

    uploading: function (conversation) {
      return list(conversation).some(function (item) { return item.state === 'uploading'; });
    },
    count: function (conversation) { return list(conversation).length; },


    take: function (conversation) {
      const going = list(conversation).filter(function (item) { return item.state === 'done'; });
      if (!going.length) return [];
      kept.set(conversation, list(conversation).filter(function (item) { return item.state !== 'done'; }));
      changed(conversation);
      return going.map(function (item) { return item.upload; });
    },

    putBack: function (conversation, uploads) {
      const back = (uploads || []).map(function (upload) {
        return chip({ id: ++sequence, conversation: conversation, file: null, name: upload.name, size: upload.size || 0,
          state: 'done', upload: upload, abort: null, ticket: {} });
      });
      if (!back.length) return;
      kept.set(conversation, back.concat(list(conversation)));
      changed(conversation);
    },
  };
}
