

import { T } from './texts.js';

export function $(id) { return document.getElementById(id); }

export function show(node, visible) { node.hidden = !visible; }

export function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}


export function label(node, text) {
  node.setAttribute('aria-label', text);
  node.setAttribute('title', text);
}



export function fillTexts(root) {
  Array.prototype.forEach.call(root.querySelectorAll('[data-t]'), function (node) {
    node.textContent = T[node.getAttribute('data-t')] || '';
  });
  Array.prototype.forEach.call(root.querySelectorAll('[data-t-placeholder]'), function (node) {
    node.setAttribute('placeholder', T[node.getAttribute('data-t-placeholder')] || '');
  });
  Array.prototype.forEach.call(root.querySelectorAll('[data-t-label]'), function (node) {
    label(node, T[node.getAttribute('data-t-label')] || '');
  });
  Array.prototype.forEach.call(root.querySelectorAll('[data-t-aria]'), function (node) {
    node.setAttribute('aria-label', T[node.getAttribute('data-t-aria')] || '');
  });
}





export function initToast(node) {
  let timer = null;
  let tap = null;
  const input = document.getElementById('composer-wrap');
  function place() {
    if (node.hidden) return;
    node.style.bottom = '';
    const box = input && input.getClientRects().length ? input.getBoundingClientRect() : null;
    const within = node.offsetParent ? node.offsetParent.getBoundingClientRect() : null;

    if (!box || !within || box.right <= 0 || box.left >= window.innerWidth) return;
    node.style.bottom = Math.round(within.bottom - box.top + 10) + 'px';
  }
  if (input && window.ResizeObserver) new ResizeObserver(place).observe(input);
  node.addEventListener('click', function () {
    if (!tap) return;
    const action = tap;
    tap = null;
    show(node, false);
    action();
  });
  return function toast(text, onTap) {
    if (!text) return;
    node.textContent = text;
    tap = typeof onTap === 'function' ? onTap : null;
    node.classList.toggle('is-action', !!tap);
    show(node, true);
    place();
    clearTimeout(timer);
    timer = setTimeout(function () { show(node, false); }, 4000);
  };
}



export function svgIcon(id) {
  const icon = document.getElementById('icon-' + id).cloneNode(true);
  icon.removeAttribute('id');
  icon.removeAttribute('hidden');
  return icon;
}
