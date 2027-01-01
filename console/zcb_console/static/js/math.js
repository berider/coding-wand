









import { sanitizeMathML } from './sanitize.js';
import { texOf } from './mathsyntax.js';

const MAX_SOURCE = 4000;

function options(display, onUntrusted) {
  return {
    displayMode: display,
    output: 'mathml',
    throwOnError: true,

    trust: function () { onUntrusted(); return false; },
    strict: 'ignore',
    maxSize: 10,
    maxExpand: 500,
    globalGroup: false,


    macros: { '\\pmb': '\\boldsymbol{#1}' },
  };
}


export function formulaElement(tex, display) {
  const katex = window.katex;
  if (!katex || typeof katex.renderToString !== 'function') return null;
  if (!tex || !tex.trim() || tex.length > MAX_SOURCE) return null;
  let refused = false;
  let markup;
  try {
    markup = katex.renderToString(tex, options(display, function () { refused = true; }));
  } catch (e) {
    return null;
  }
  if (refused) return null;
  const math = sanitizeMathML(markup).querySelector('math');
  return math || null;
}



export function renderPlaceholder(el) {
  const source = el.textContent;
  const display = el.classList.contains('math-display');
  const math = formulaElement(texOf(source), display);
  if (!math) {
    el.classList.add('math-source');
    return;
  }
  el.textContent = '';
  el.appendChild(math);
  el.classList.add('math');
  el.setAttribute('data-tex', source);
}




function closestFormula(node) {
  const el = node && (node.nodeType === 1 ? node : node.parentElement);
  return el && el.closest ? el.closest('.math[data-tex]') : null;
}

function onCopy(event) {
  const selection = window.getSelection();
  if (!selection || !selection.rangeCount || selection.isCollapsed || !event.clipboardData) return;
  const range = selection.getRangeAt(0).cloneRange();
  const first = closestFormula(range.startContainer);
  const last = closestFormula(range.endContainer);
  if (first) range.setStartBefore(first);
  if (last) range.setEndAfter(last);
  const fragment = range.cloneContents();
  const formulas = fragment.querySelectorAll('.math[data-tex]');
  if (!formulas.length) return;
  Array.prototype.forEach.call(formulas, function (el) {
    el.parentNode.replaceChild(document.createTextNode(el.getAttribute('data-tex')), el);
  });
  const box = document.createElement('div');
  box.className = 'offscreen';
  box.appendChild(fragment);
  document.body.appendChild(box);
  const text = box.innerText;
  document.body.removeChild(box);
  event.clipboardData.setData('text/plain', text);
  event.preventDefault();
}

export function installMathCopy() {
  document.addEventListener('copy', onCopy);
}
