



import { show } from './ui.js';


export function initLayers() {
  const stack = [];
  const wired = new WeakSet();
  let changed = function () {};

  function isOpen(node) {
    return stack.some(function (entry) { return entry.node === node; });
  }



  function open(node, onClose) {
    if (isOpen(node)) return;
    if (!wired.has(node)) {
      wired.add(node);

      node.addEventListener('click', function (event) { if (event.target === node) close(node); });
    }
    stack.push({ node: node, onClose: onClose || null });
    show(node, true);
    changed();
  }

  function close(node) {
    const at = stack.findIndex(function (entry) { return entry.node === node; });
    if (at < 0) return;
    const entry = stack.splice(at, 1)[0];
    show(node, false);
    if (entry.onClose) entry.onClose();
    changed();
  }

  function closeTop() {
    if (stack.length) close(stack[stack.length - 1].node);
  }

  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || event.defaultPrevented || !stack.length) return;
    event.preventDefault();
    closeTop();
  });

  return {
    open: open,
    close: close,
    isOpen: isOpen,
    any: function () { return stack.length > 0; },
    closeTop: closeTop,

    onChange: function (fn) { changed = fn; },
  };
}
