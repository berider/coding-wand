




import { renderMarkdown } from './markdown.js';
import { sanitizeToFragment } from './sanitize.js';
import { renderPlaceholder } from './math.js';
import { isImagePath, uploadName } from './urls.js';
import { filesLine, formatSize, uploadOf } from './files.js';
import { T } from './texts.js';

function unwrap(el) {
  const parent = el.parentNode;
  while (el.firstChild) parent.insertBefore(el.firstChild, el);
  parent.removeChild(el);
}



function codeBlock(pre) {
  const box = document.createElement('div');
  box.className = 'code-block';
  const bar = document.createElement('div');
  bar.className = 'code-bar';
  const lang = document.createElement('span');
  lang.className = 'code-lang';
  const code = pre.querySelector('code');
  const named = code && /(?:^|\s)language-(\S+)/.exec(code.className || '');
  lang.textContent = named ? named[1] : '';
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'copy-button';
  button.textContent = T.copy;
  bar.appendChild(lang);
  bar.appendChild(button);
  pre.parentNode.insertBefore(box, pre);
  box.appendChild(bar);
  box.appendChild(pre);
}






function fileLink(link, options) {
  const path = link.getAttribute('href');
  const name = uploadName(path);
  const upload = uploadOf(path, options.uploads);


  const picture = upload && typeof upload.image === 'boolean' ? upload.image : isImagePath(path);
  if (options.mine && picture && link.textContent === name) {
    const img = document.createElement('img');
    img.setAttribute('src', path);
    img.setAttribute('alt', name);
    link.parentNode.replaceChild(img, link);
    return;
  }
  link.className = 'file-link';
  link.setAttribute('download', name);
  link.removeAttribute('target');
  if (upload && typeof upload.size === 'number') {
    const size = document.createElement('span');
    size.className = 'file-size';
    size.textContent = formatSize(upload.size);
    link.appendChild(size);
  }
}




function fileNames(root, files) {
  const named = files.filter(function (file) { return typeof file.name === 'string'; });
  const words = Array.prototype.filter.call(root.children, function (node) { return node.nodeName === 'P'; })
    .map(function (line) { return Array.prototype.slice.call(line.querySelectorAll('code')); });
  const at = filesLine(words.map(function (line) { return line.map(function (word) { return word.textContent; }); }),
    named.map(function (file) { return file.name; }));
  if (at < 0) return;
  named.forEach(function (file, i) {
    if (typeof file.path !== 'string') return;
    const word = words[at][i];
    word.className = 'file-name';
    word.dataset.path = file.path;
    word.setAttribute('role', 'button');
    word.setAttribute('tabindex', '0');
    word.setAttribute('title', T.sendFile);
    word.closest('p').classList.add('files-line');
  });
}

function enhance(root, options) {

  if (options.mine) {
    Array.prototype.forEach.call(root.querySelectorAll('.meta-line, .meta-rule'), function (node) { node.removeAttribute('class'); });
  }

  Array.prototype.forEach.call(root.querySelectorAll('a:not([href])'), unwrap);
  Array.prototype.forEach.call(root.querySelectorAll('a[href^="/user_uploads/"]'), function (link) { fileLink(link, options); });

  Array.prototype.forEach.call(root.querySelectorAll('img'), function (img) {
    if (img.hasAttribute('src')) img.setAttribute('loading', 'lazy');
    else img.parentNode.replaceChild(document.createTextNode(img.getAttribute('alt') || ''), img);
  });
  Array.prototype.forEach.call(root.querySelectorAll('pre'), codeBlock);
  Array.prototype.forEach.call(root.querySelectorAll('.math-inline, .math-display'), renderPlaceholder);
  if (options.files) fileNames(root, options.files);
}



export function renderBody(content, options) {
  const fragment = sanitizeToFragment(renderMarkdown(content));
  enhance(fragment, options || {});
  return fragment;
}


export function wireCopyButtons(root, toast) {
  root.addEventListener('click', function (event) {
    const copy = event.target.closest && event.target.closest('.copy-button');
    if (!copy) return;
    const pre = copy.closest('.code-block').querySelector('pre');
    copyText(pre ? pre.textContent : '').then(function () {
      copy.textContent = T.copied;
      setTimeout(function () { copy.textContent = T.copy; }, 1500);
    }, function () { toast(T.copyFailed); });
  });
}



export function wireFileNames(root, act) {
  function pathOf(event) {
    const word = event.target.closest && event.target.closest('.file-name');
    return word ? word.dataset.path : '';
  }
  root.addEventListener('click', function (event) {
    const selection = window.getSelection ? window.getSelection() : null;
    const path = pathOf(event);
    if (path && !(selection && !selection.isCollapsed)) act(path);
  });
  root.addEventListener('keydown', function (event) {
    const path = event.key === 'Enter' || event.key === ' ' ? pathOf(event) : '';
    if (!path) return;
    event.preventDefault();
    act(path);
  });
}

export function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text).catch(function () { return legacyCopy(text); });
  }
  return legacyCopy(text);
}

function legacyCopy(text) {
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.className = 'offscreen';
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch (e) {
    ok = false;
  }
  document.body.removeChild(area);
  return ok ? Promise.resolve() : Promise.reject(new Error('copy failed'));
}
