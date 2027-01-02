






import { make } from './ui.js';
import { T, t } from './texts.js';

const VENDOR = '/static/vendor/';


const FINER = 2;
const MOST_PIXELS = 4e6;
const NEAR = '100% 0px';

function shape(node, size) {
  node.style.aspectRatio = size.width + ' / ' + size.height;
}



export async function showPdf(file, view) {
  const pdfjs = await import('../vendor/pdf.min.js');
  if (view.signal.aborted) return;


  const thread = new Worker('/static/vendor/pdf.worker.min.js', { type: 'module' });
  const worker = new pdfjs.PDFWorker({ port: thread });
  function end() {
    worker.destroy();
    thread.terminate();
  }
  const task = pdfjs.getDocument({
    url: file.path,
    worker: worker,
    cMapUrl: VENDOR + 'cmaps/',
    wasmUrl: VENDOR,
    useWasm: false,
    useWorkerFetch: true,
    disableWorkerRendering: true,
    verbosity: pdfjs.VerbosityLevel.ERRORS,
  });
  const near = new Map();
  let watch = null;

  function drop(node) {
    const entry = near.get(node);
    near.delete(node);
    node.textContent = '';
    if (!entry.drawing) return;
    entry.drawing.cancel();
    entry.canvas.width = entry.canvas.height = 0;
    entry.page.cleanup();
  }

  view.signal.addEventListener('abort', function () {
    if (watch) watch.disconnect();
    Array.from(near.keys()).forEach(drop);
    task.destroy().then(end, end);
  });

  let failed = null;
  const never = new Promise(function (resolve, reject) {
    failed = function () {
      end();
      reject(new Error('worker'));
    };
  });
  thread.addEventListener('error', failed);
  const pdf = await Promise.race([task.promise, never]);
  thread.removeEventListener('error', failed);

  const first = (await pdf.getPage(1)).getViewport({ scale: 1 });

  async function draw(node, entry) {
    const page = await pdf.getPage(Number(node.dataset.page));
    if (near.get(node) !== entry) return;
    const size = page.getViewport({ scale: 1 });
    shape(node, size);
    const wanted = node.clientWidth * (window.devicePixelRatio || 1) * FINER / size.width;
    const viewport = page.getViewport({ scale: Math.min(wanted, Math.sqrt(MOST_PIXELS / (size.width * size.height))) });
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.floor(viewport.width));
    canvas.height = Math.max(1, Math.floor(viewport.height));
    Object.assign(entry, { page: page, canvas: canvas, drawing: page.render({ canvas: canvas, viewport: viewport }) });
    await entry.drawing.promise;
    node.textContent = '';
    node.appendChild(canvas);
  }

  watch = new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      const node = entry.target;
      if (!entry.isIntersecting) {
        if (near.has(node)) drop(node);
      } else if (!near.has(node)) {
        const begun = {};
        near.set(node, begun);
        draw(node, begun).catch(function () {
          if (!view.signal.aborted && near.get(node) === begun) node.textContent = T.previewPageFailed;
        });
      }
    });
  }, { root: view.scroll, rootMargin: NEAR });

  view.body.classList.add('preview-pages');
  for (let n = 1; n <= pdf.numPages; n++) {
    const node = make('div', 'preview-page');
    node.dataset.page = String(n);
    node.setAttribute('role', 'img');
    node.setAttribute('aria-label', t('previewPage', { n: n, total: pdf.numPages }));
    shape(node, first);
    view.body.appendChild(node);
    watch.observe(node);
  }
}
