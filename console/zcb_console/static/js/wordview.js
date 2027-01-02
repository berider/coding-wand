


import { renderDocument } from './render.js';

const LONGEST_MS = 30000;



function convert(bytes, signal) {
  return new Promise(function (resolve, reject) {
    const worker = new Worker('/static/js/wordworker.js');
    let timer = null;
    let ready = false;
    function end(act, value) {
      clearTimeout(timer);
      worker.terminate();
      act(value);
    }
    timer = setTimeout(function () { end(reject, new Error('too long')); }, LONGEST_MS);
    signal.addEventListener('abort', function () { end(reject, new Error('closed')); });
    worker.addEventListener('error', function () {
      const err = new Error('worker');
      if (!ready) err.name = 'NotLoaded';
      end(reject, err);
    });
    worker.addEventListener('message', function (event) {
      if (event.data.ready) ready = true;
      else if (event.data.failed) end(reject, new Error('unreadable'));
      else end(resolve, event.data);
    });
    worker.postMessage({ bytes: bytes.buffer }, [bytes.buffer]);
  });
}


export async function wordDocument(bytes, signal) {
  const found = await convert(bytes, signal);
  const urls = found.pictures.map(function (picture) {

    if (!/^image\/(?:png|jpeg|gif|webp|bmp)$/.test(picture.type)) return null;
    return URL.createObjectURL(new Blob([picture.bytes], { type: picture.type }));
  });
  signal.addEventListener('abort', function () { urls.forEach(function (url) { if (url) URL.revokeObjectURL(url); }); });
  return renderDocument(found.html, urls);
}
