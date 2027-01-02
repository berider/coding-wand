




import createDOMPurify from '../vendor/purify.es.js';
import { classifyUrl, isImagePath } from './urls.js';

const ORIGIN = location.origin;

const purify = createDOMPurify(window);

const CONFIG = {
  ALLOWED_TAGS: [
    'p', 'br', 'hr', 'strong', 'em', 'del', 's', 'code', 'pre', 'blockquote',
    'ul', 'ol', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'a', 'img', 'div', 'span', 'details', 'summary',
    'table', 'thead', 'tbody', 'tr', 'th', 'td',
  ],
  ALLOWED_ATTR: ['href', 'src', 'alt', 'title', 'class', 'start', 'value'],
  FORBID_ATTR: ['style'],
  ALLOW_DATA_ATTR: false,
  ALLOW_ARIA_ATTR: false,
  ALLOW_UNKNOWN_PROTOCOLS: false,
  ALLOWED_URI_REGEXP: /^(?:https?:\/\/|\/user_uploads\/)/i,
  ADD_URI_SAFE_ATTR: ['start'],
  RETURN_DOM_FRAGMENT: true,
};


const CLASS_OK = /^(?:table-wrap|spoiler|spoiler-body|meta-line|meta-rule|math-inline|math-display|align-(?:left|center|right)|language-[A-Za-z0-9_+#.-]{1,40})$/;

purify.addHook('uponSanitizeAttribute', function (node, data) {
  if (data.attrName === 'class') {
    const kept = String(data.attrValue).split(/\s+/).filter(function (name) { return CLASS_OK.test(name); });
    if (kept.length) data.attrValue = kept.join(' ');
    else data.keepAttr = false;
  }

  if (data.attrName === 'value' && !(node.nodeName === 'LI' && /^\d{1,9}$/.test(String(data.attrValue)))) data.keepAttr = false;

  if (data.attrName === 'start' && !(node.nodeName === 'OL' && /^\d{1,9}$/.test(String(data.attrValue)))) data.keepAttr = false;
});

purify.addHook('afterSanitizeAttributes', function (node) {
  const tag = node.nodeName;
  if (tag === 'A') {
    const target = classifyUrl(node.getAttribute('href') || '', ORIGIN);
    node.removeAttribute('target');
    node.removeAttribute('rel');
    if (!target) {
      node.removeAttribute('href');
    } else {
      node.setAttribute('href', target.url);
      node.setAttribute('target', '_blank');
      node.setAttribute('rel', 'noopener noreferrer');
    }
  } else if (tag === 'IMG') {
    const target = classifyUrl(node.getAttribute('src') || '', ORIGIN);
    if (target && target.kind === 'upload' && isImagePath(target.url)) node.setAttribute('src', target.url);
    else node.removeAttribute('src');
  }
});

export function sanitizeToFragment(html) {
  return purify.sanitize(html, CONFIG);
}



const DOCUMENT_CONFIG = Object.assign({}, CONFIG, {
  ALLOWED_TAGS: CONFIG.ALLOWED_TAGS.concat(['sup', 'sub']),
  ALLOWED_ATTR: CONFIG.ALLOWED_ATTR.concat(['colspan', 'rowspan']),
  ADD_URI_SAFE_ATTR: CONFIG.ADD_URI_SAFE_ATTR.concat(['colspan', 'rowspan']),
});

export function sanitizeDocument(html) {
  return purify.sanitize(html, DOCUMENT_CONFIG);
}







const mathPurify = createDOMPurify(window);

const MATH_CONFIG = {
  ALLOWED_TAGS: [
    'span', 'math', 'semantics', 'mrow', 'mi', 'mn', 'mo', 'ms', 'mtext', 'mspace',
    'msub', 'msup', 'msubsup', 'munder', 'mover', 'munderover', 'mmultiscripts', 'mprescripts', 'none',
    'mfrac', 'msqrt', 'mroot', 'mtable', 'mtr', 'mtd', 'mstyle', 'mpadded', 'mphantom', 'menclose',
  ],
  ALLOWED_ATTR: [
    'class', 'display', 'displaystyle', 'scriptlevel', 'mathvariant', 'stretchy', 'fence', 'separator',
    'lspace', 'rspace', 'minsize', 'maxsize', 'symmetric', 'largeop', 'movablelimits', 'accent', 'accentunder',
    'linethickness', 'columnalign', 'rowalign', 'rowspacing', 'columnspacing', 'rowlines', 'columnlines',
    'frame', 'width', 'height', 'depth', 'voffset', 'notation',
  ],
  FORBID_ATTR: ['style', 'href', 'xlink:href', 'src', 'mathcolor', 'mathbackground'],
  ADD_FORBID_CONTENTS: ['annotation', 'annotation-xml'],
  ALLOW_DATA_ATTR: false,
  ALLOW_ARIA_ATTR: false,
  ALLOW_UNKNOWN_PROTOCOLS: false,
  RETURN_DOM_FRAGMENT: true,
};


const MATH_VALUE_OK = /^[A-Za-z0-9 .,%+#-]{0,400}$/;

mathPurify.addHook('uponSanitizeAttribute', function (node, data) {
  if (data.attrName === 'class') {
    if (!(node.nodeName === 'SPAN' && data.attrValue === 'katex')) data.keepAttr = false;
  } else if (!MATH_VALUE_OK.test(String(data.attrValue))) {
    data.keepAttr = false;
  }
});

export function sanitizeMathML(markup) {
  return mathPurify.sanitize(markup, MATH_CONFIG);
}
