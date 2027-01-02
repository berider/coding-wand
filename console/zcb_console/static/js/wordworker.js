







self.importScripts('/static/vendor/mammoth.browser.min.js');
self.postMessage({ ready: true });

self.addEventListener('message', function (event) {
  const mammoth = self.mammoth;
  const pictures = [];
  const options = {
    includeEmbeddedStyleMap: false,
    convertImage: mammoth.images.imgElement(function (image) {
      return image.readAsArrayBuffer().then(function (bytes) {
        pictures.push({ type: String(image.contentType), bytes: bytes });
        return { title: 'picture-' + (pictures.length - 1) };
      }, function () {
        return { title: 'picture-none' };
      });
    }),
  };
  mammoth.convertToHtml({ arrayBuffer: event.data.bytes }, options).then(function (result) {
    self.postMessage({ html: result.value, pictures: pictures });
  }).catch(function () { self.postMessage({ failed: true }); });
});
