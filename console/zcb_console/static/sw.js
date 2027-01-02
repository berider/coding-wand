








const VERSION = 'v20-3609022a';
const CACHE = 'console-shell-' + VERSION;

const SHELL = [
  '/',
  '/manifest.webmanifest',
  '/static/app.css',
  '/static/asks.css',
  '/static/js/main.js',
  '/static/js/account.js',
  '/static/js/api.js',
  '/static/js/archive.js',
  '/static/js/askcard.js',
  '/static/js/askpanel.js',
  '/static/js/asks.js',
  '/static/js/attachments.js',
  '/static/js/back.js',
  '/static/js/buttons.js',
  '/static/js/choices.js',
  '/static/js/commands.js',
  '/static/js/composer.js',
  '/static/js/config.js',
  '/static/js/convmenu.js',
  '/static/js/convs.js',
  '/static/js/dialogs.js',
  '/static/js/drafts.js',
  '/static/js/events.js',
  '/static/js/expiry.js',
  '/static/js/filekinds.js',
  '/static/js/files.js',
  '/static/js/filterbar.js',
  '/static/js/forward.js',
  '/static/js/forwardsheet.js',
  '/static/js/history.js',
  '/static/js/info.js',
  '/static/js/language.js',
  '/static/js/layers.js',
  '/static/js/longpress.js',
  '/static/js/machines.js',
  '/static/js/markdown.js',
  '/static/js/math.js',
  '/static/js/mathsyntax.js',
  '/static/js/morph.js',
  '/static/js/msgmenu.js',
  '/static/js/newform.js',
  '/static/js/notify.js',
  '/static/js/oggopus.js',
  '/static/js/pdfview.js',
  '/static/js/presence.js',
  '/static/js/preview.js',
  '/static/js/quote.js',
  '/static/js/reader.js',
  '/static/js/records.js',
  '/static/js/release.js',
  '/static/js/render.js',
  '/static/js/boards.js',
  '/static/js/sanitize.js',
  '/static/js/search.js',
  '/static/js/searchhits.js',
  '/static/js/session.js',
  '/static/js/tellcard.js',
  '/static/js/texts.js',
  '/static/js/texts_en.js',
  '/static/js/thread.js',
  '/static/js/time.js',
  '/static/js/textsize.js',
  '/static/js/theme.js',
  '/static/js/tools.js',
  '/static/js/ui.js',
  '/static/js/upload.js',
  '/static/js/usage.js',
  '/static/js/urls.js',
  '/static/js/voice.js',
  '/static/js/wordview.js',
  '/static/js/wordworker.js',
  '/static/vendor/markdown-it.esm.min.js',
  '/static/vendor/purify.es.js',
  '/static/vendor/katex.min.js',
  '/static/vendor/noto-sans-math.woff2',
  '/static/icons/icon-32.png',
  '/static/icons/icon-48.png',
  '/static/icons/icon-180.png',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/icon-maskable-512.png',
];

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(CACHE)
      .then(function (cache) {
        return cache.addAll(SHELL.map(function (path) { return new Request(path, { cache: 'no-cache' }); }));
      })
      .then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys()
      .then(function (keys) {
        return Promise.all(keys.filter(function (key) { return key !== CACHE; }).map(function (key) { return caches.delete(key); }));
      })
      .then(function () { return self.clients.claim(); })
  );
});

function shellKey(request) {
  if (request.method !== 'GET') return null;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return null;
  if (request.mode === 'navigate') return url.pathname === '/' ? '/' : null;
  return SHELL.indexOf(url.pathname) >= 0 && url.pathname !== '/' ? url.pathname : null;
}

self.addEventListener('fetch', function (event) {
  const key = shellKey(event.request);
  if (!key) return;
  event.respondWith(
    fetch(key, { cache: 'no-cache', credentials: 'same-origin' })
      .then(function (response) {
        if (response.ok && response.type === 'basic') {
          const copy = response.clone();
          caches.open(CACHE).then(function (cache) { return cache.put(key, copy); });
          return response;
        }



        return caches.match(key).then(function (cached) { return cached || response; });
      })
      .catch(function () {
        return caches.match(key).then(function (cached) { return cached || Response.error(); });
      })
  );
});
