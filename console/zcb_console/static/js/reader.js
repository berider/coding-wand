



import { renderBody, wireCopyButtons } from './render.js';
import { $ } from './ui.js';

const TAP_MS = 300;
const TAP_PX = 24;



export function canEnlarge(entry) {
  return (entry.type === 'me' || entry.type === 'bot') && !!entry.data.content;
}



export function createDoubleTap() {
  let first = null;
  return {
    tap: function (id, x, y, at) {
      const second = first !== null && id === first.id && at - first.at <= TAP_MS &&
        Math.abs(x - first.x) <= TAP_PX && Math.abs(y - first.y) <= TAP_PX;
      first = second || id === null ? null : { id: id, x: x, y: y, at: at };
      return second;
    },
  };
}





export function wireDoubleTap(root, what, act) {
  const taps = createDoubleTap();
  let selecting = false;
  root.addEventListener('pointerdown', function () {
    const selection = window.getSelection ? window.getSelection() : null;
    selecting = !!selection && !selection.isCollapsed;
  }, true);
  root.addEventListener('click', function (event) {
    const own = !event.target.closest || event.target.closest('a, button, summary, input, [role="button"]');
    const found = own || selecting || !window.matchMedia('(pointer: coarse)').matches ? null : what(event.target);
    if (taps.tap(found ? found.id : null, event.clientX, event.clientY, event.timeStamp)) act(found);
  });
}


export function initReader(deps) {
  const el = { layer: $('reader-layer'), scroll: $('reader-scroll'), body: $('reader-body'), close: $('reader-close') };

  function close() {
    deps.layers.close(el.layer);
  }

  el.close.addEventListener('click', close);
  wireCopyButtons(el.body, deps.toast);
  wireDoubleTap(el.scroll, function () { return { id: 'reader' }; }, close);

  return {

    open: function (entry) {

      if (window.getSelection) window.getSelection().removeAllRanges();
      el.body.textContent = '';
      el.body.appendChild(renderBody(entry.data.content, { mine: entry.type === 'me', uploads: entry.data.uploads }));
      deps.layers.open(el.layer, function () { el.body.textContent = ''; });
      el.scroll.scrollTop = 0;
      el.scroll.focus();
    },
    close: close,
  };
}
