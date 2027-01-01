





import MarkdownIt from '../vendor/markdown-it.esm.min.js';
import { classifyUrl, isImagePath, uploadName } from './urls.js';
import { mathInline, mathBlock } from './mathsyntax.js';
import { T } from './texts.js';

const ORIGIN = location.origin;
const MAX_NESTING = 4;

const md = new MarkdownIt('default', {
  html: false,
  linkify: true,
  breaks: true,
  typographer: false,
});

const escapeHtml = md.utils.escapeHtml;

md.validateLink = function (url) {
  return classifyUrl(url, ORIGIN) !== null;
};


function alignToClass(tokens, idx, options, env, self) {
  const token = tokens[idx];
  const style = token.attrGet('style');
  if (style !== null) {
    token.attrs = token.attrs.filter(function (attr) { return attr[0] !== 'style'; });
    const match = /text-align:\s*(left|center|right)/.exec(style);
    if (match) token.attrJoin('class', 'align-' + match[1]);
  }
  return self.renderToken(tokens, idx, options);
}
md.renderer.rules.th_open = alignToClass;
md.renderer.rules.td_open = alignToClass;
md.renderer.rules.table_open = function () { return '<div class="table-wrap"><table>\n'; };
md.renderer.rules.table_close = function () { return '</table></div>\n'; };



md.renderer.rules.image = function (tokens, idx, options, env, self) {
  const token = tokens[idx];
  const src = token.attrGet('src') || '';
  const alt = self.renderInlineAsText(token.children, options, env);
  const target = classifyUrl(src, ORIGIN);
  if (target && target.kind === 'upload' && isImagePath(target.url)) {
    return '<img src="' + escapeHtml(target.url) + '" alt="' + escapeHtml(alt) + '">';
  }
  if (target) {
    const label = alt || (target.kind === 'upload' ? uploadName(target.url) : target.url);
    return '<a href="' + escapeHtml(target.url) + '">' + escapeHtml(label) + '</a>';
  }
  return escapeHtml(alt);
};





md.renderer.rules.ordered_list_open = function (tokens, idx, options, env, self) {
  const items = [];
  for (let i = idx + 1; i < tokens.length && tokens[i].level > tokens[idx].level; i++) {
    if (tokens[i].type === 'list_item_open' && tokens[i].level === tokens[idx].level + 1) items.push(tokens[i]);
  }
  const numbers = items.map(function (item) { return /^\d{1,9}$/.test(item.info) ? Number(item.info) : NaN; });
  const rising = numbers.every(function (n, at) { return n === n && (at === 0 || n > numbers[at - 1]); });
  const skips = numbers.some(function (n, at) { return at > 0 && n !== numbers[at - 1] + 1; });
  if (rising && skips) items.forEach(function (item, at) { item.attrSet('value', String(numbers[at])); });
  return self.renderToken(tokens, idx, options);
};




const defaultFence = md.renderer.rules.fence;
md.renderer.rules.fence = function (tokens, idx, options, env, self) {
  const token = tokens[idx];
  const info = (token.info || '').trim();
  const depth = (env && env.depth) || 0;
  const spoiler = /^spoiler(?:\s+([\s\S]*))?$/i.exec(info);
  if (spoiler && depth < MAX_NESTING) {
    const title = (spoiler[1] || '').trim();
    const inner = { depth: depth + 1 };
    return '<details class="spoiler"><summary>' +
      (title ? md.renderInline(title, inner) : escapeHtml(T.spoiler)) +
      '</summary><div class="spoiler-body">' + md.render(token.content, inner) + '</div></details>\n';
  }
  if (/^quoted?$/i.test(info) && depth < MAX_NESTING) {
    return '<blockquote>' + md.render(token.content, { depth: depth + 1 }) + '</blockquote>\n';
  }
  if (/^math$/i.test(info) && token.content.trim()) {
    return '<div class="math-display">' + escapeHtml('$$' + token.content.trim() + '$$') + '</div>\n';
  }
  return defaultFence(tokens, idx, options, env, self);
};




function isMetaLine(tokens, idx, env) {
  const open = tokens[idx];
  if (!open || open.type !== 'paragraph_open' || open.level !== 0 || (env && env.depth)) return false;
  const parts = tokens[idx + 1].children;
  if (!parts.length || parts[0].type !== 'em_open') return false;
  const end = parts.findIndex(function (part) { return part.type === 'em_close' && part.level === parts[0].level; });
  return end === parts.length - 1;
}
md.renderer.rules.paragraph_open = function (tokens, idx, options, env, self) {
  if (isMetaLine(tokens, idx, env)) tokens[idx].attrSet('class', 'meta-line');
  return self.renderToken(tokens, idx, options);
};
md.renderer.rules.hr = function (tokens, idx, options, env, self) {
  if (isMetaLine(tokens, idx + 1, env)) tokens[idx].attrSet('class', 'meta-rule');
  return self.renderToken(tokens, idx, options);
};




md.inline.ruler.before('escape', 'math_inline', mathInline);
md.block.ruler.before('blockquote', 'math_block', mathBlock, { alt: ['paragraph', 'reference', 'blockquote', 'list'] });
md.renderer.rules.math_inline = function (tokens, idx) {
  const token = tokens[idx];
  return '<span class="' + (token.meta.display ? 'math-display' : 'math-inline') + '">' + escapeHtml(token.content) + '</span>';
};
md.renderer.rules.math_block = function (tokens, idx) {
  return '<div class="math-display">' + escapeHtml(tokens[idx].content) + '</div>\n';
};

export function renderMarkdown(text) {
  return md.render(String(text || ''), { depth: 0 });
}
