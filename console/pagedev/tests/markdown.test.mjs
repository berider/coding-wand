


import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.location = { origin: 'https://console.example.test' };
const { renderMarkdown } = await import('../../zcb_console/static/js/markdown.js');

test('a fence whose info string starts with "spoiler" is a closed disclosure headed by the rest', () => {
  const html = renderMarkdown('```spoiler 测试输出（38 项通过）\n藏起来的 **内容**\n\n- 一\n- 二\n```');
  assert.match(html, /^<details class="spoiler"><summary>测试输出（38 项通过）<\/summary><div class="spoiler-body">/);
  assert.doesNotMatch(html, /<details[^>]*\sopen/, 'closed');
  assert.match(html, /<strong>内容<\/strong>/, 'its content is Markdown again');
  assert.match(html, /<li>一<\/li>/);
});

test('the heading is inline Markdown; none gets the page\'s own word; "spoilers" is not a spoiler', () => {
  assert.match(renderMarkdown('```spoiler 看 **改动** 和 *细节*\nx\n```'), /<summary>看 <strong>改动<\/strong> 和 <em>细节<\/em><\/summary>/);

  assert.doesNotMatch(renderMarkdown('```spoiler 看 `diff`\nx\n```'), /<details/);
  assert.match(renderMarkdown('```spoiler\nx\n```'), /<summary>展开<\/summary>/);
  assert.match(renderMarkdown('```SPOILER Title\nx\n```'), /<summary>Title<\/summary>/);
  const code = renderMarkdown('```spoilers\nx\n```');
  assert.doesNotMatch(code, /<details/);
  assert.match(code, /<pre><code class="language-spoilers">/);
});

test('a diff inside a spoiler, as the Bot writes it (an outer fence with one more backtick)', () => {
  const html = renderMarkdown('````spoiler 改动内容（3 行）\n```diff\n--- a/x.py\n+++ b/x.py\n-old <b>\n+new\n```\n````');
  assert.match(html, /<summary>改动内容（3 行）<\/summary>/);
  assert.match(html, /<pre><code class="language-diff">--- a\/x\.py\n\+\+\+ b\/x\.py\n-old &lt;b&gt;\n\+new\n<\/code><\/pre>/);
});

test('spoilers nest a few levels, then stay code', () => {
  let text = 'inside';
  for (let i = 0; i < 6; i++) text = '`'.repeat(3 + i) + 'spoiler L' + i + '\n' + text + '\n' + '`'.repeat(3 + i);
  const html = renderMarkdown(text);
  assert.equal((html.match(/<details/g) || []).length, 4);
  assert.match(html, /<pre><code class="language-spoiler">/);
});

test('a paragraph that is one emphasis and nothing else is a meta line, and a rule before it its separator', () => {
  assert.equal(renderMarkdown('做完了。\n\n---\n\n*模型 opus-5 · 用时 6 分 · 回合 a41c*'),
    '<p>做完了。</p>\n<hr class="meta-rule">\n<p class="meta-line"><em>模型 opus-5 · 用时 6 分 · 回合 a41c</em></p>\n');
  assert.match(renderMarkdown('*模型 `opus-5` · **回合** a41c*'), /^<p class="meta-line"><em>/, 'code and bold inside it');


  for (const text of ['这是 *重点*。', '*最近：* 读文件', '*甲* 和 *乙*', '**加粗的一行**', '一\n\n---\n\n二 *三*', '> *引用的话*', '- 一\n\n  *二*',
    '```quote\n*话*\n```', '```spoiler 看\n*话*\n```']) assert.doesNotMatch(renderMarkdown(text), /meta-/, text);
});

test('formulas become placeholders that keep their source, delimiters included', () => {
  assert.match(renderMarkdown('等待 $t_n = t_0 \\cdot 2^{n}$ 秒'), /<span class="math-inline">\$t_n = t_0 \\cdot 2\^\{n\}\$<\/span>/);
  assert.match(renderMarkdown('行内 $$a^2 + b^2$$ 也行'), /<span class="math-display">\$\$a\^2 \+ b\^2\$\$<\/span>/);
  assert.match(renderMarkdown('上限是：\n\n$$\nT = \\sum_{n=0}^{N-1} t_n\n$$\n\n完。'),
    /<div class="math-display">\$\$\nT = \\sum_\{n=0\}\^\{N-1\} t_n\n\$\$<\/div>/);
  assert.match(renderMarkdown('\\[ x = 1 \\] 和 \\(y\\)'), /<span class="math-display">\\\[ x = 1 \\\]<\/span> 和 <span class="math-inline">\\\(y\\\)<\/span>/);
});

test('a ```math block is a displayed formula', () => {
  assert.equal(renderMarkdown('```math\n\\frac{a}{b}\n```'), '<div class="math-display">$$\\frac{a}{b}$$</div>\n');
  assert.match(renderMarkdown('```math\n```'), /<pre>/, 'an empty one stays what it is');
});

test('amounts of money, code and unclosed dollars are not formulas', () => {
  assert.doesNotMatch(renderMarkdown('这本 $5，那本 $8。'), /math-/);
  assert.doesNotMatch(renderMarkdown('`echo $HOME $x$`'), /math-/);
  assert.doesNotMatch(renderMarkdown('```sh\nprice=$5; echo "$price $x$"\n```'), /math-/);
  assert.doesNotMatch(renderMarkdown('没闭合的：$x + y'), /math-/);
  assert.match(renderMarkdown('<b>$a<b$</b>'), /<span class="math-inline">\$a&lt;b\$<\/span>/, 'the source is escaped');
});

test('a text full of openings without a closing one costs linear time, not quadratic', () => {

  const cases = { inline: '\\( '.repeat(10000), display: '\\[ '.repeat(10000), lines: '\\[x\n'.repeat(7500) };
  Object.keys(cases).forEach(function (name) {
    renderMarkdown(cases[name].slice(0, 300));
    const started = process.hrtime.bigint();
    const html = renderMarkdown(cases[name]);
    const ms = Number(process.hrtime.bigint() - started) / 1e6;
    assert.ok(ms < 200, name + ': ' + ms.toFixed(1) + ' ms');
    assert.doesNotMatch(html, /math-/, name);
  });
});

test('what is remembered of a missing closing one does not hide a formula that is there', () => {

  assert.match(renderMarkdown('[\\(a 不闭合](https://example.test/) 然后 \\(b\\)'), /<span class="math-inline">\\\(a 不闭合\]\(https:\/\/example\.test\/\) 然后 \\\(b\\\)<\/span>/);
  assert.match(renderMarkdown('[看 $a](https://example.test/) 然后 \\(b\\)'), /<a href="https:\/\/example\.test\/">看 \$a<\/a> 然后 <span class="math-inline">\\\(b\\\)<\/span>/);
  assert.match(renderMarkdown('\\( 没闭合，$x$ 和 $$y$$ 照常'), /<span class="math-inline">\$x\$<\/span> 和 <span class="math-display">\$\$y\$\$<\/span>/);

  assert.match(renderMarkdown('\\[a\n\\[b\n\n\\[\nc\n\\]'), /<div class="math-display">\\\[\nc\n\\\]<\/div>/);
  assert.match(renderMarkdown('一\n\\[x\n\\[y\n\\]'), /math-display/, 'the second opening finds the closing one under it');
});

test('tables scroll in a box and carry their alignment as a class; code keeps its language; ```quote is a quote', () => {
  const table = renderMarkdown('| a | b |\n|:--|--:|\n| 1 | 2 |');
  assert.match(table, /^<div class="table-wrap"><table>/);
  assert.match(table, /<th class="align-left">a<\/th>/);
  assert.match(table, /<td class="align-right">2<\/td>/);
  assert.doesNotMatch(table, /style=/);
  assert.match(renderMarkdown('```python\nprint(1)\n```'), /<pre><code class="language-python">print\(1\)\n<\/code><\/pre>/);
  assert.match(renderMarkdown('```quote\n引用的 *话*\n```'), /^<blockquote><p>引用的 <em>话<\/em><\/p>\n<\/blockquote>/);
  assert.match(renderMarkdown('第一行\n第二行'), /第一行<br>\n第二行/, 'a single line break is kept');
});

test('links: http(s) and uploads only; an image from another site is a link, never an image', () => {
  assert.match(renderMarkdown('[笔记](https://example.test/a)'), /<a href="https:\/\/example\.test\/a">笔记<\/a>/);
  assert.match(renderMarkdown('[文件](/user_uploads/2/ab/x/a.txt)'), /<a href="\/user_uploads\/2\/ab\/x\/a\.txt">/);
  assert.match(renderMarkdown('![图](/user_uploads/2/ab/x/a.png)'), /<img src="\/user_uploads\/2\/ab\/x\/a\.png" alt="图">/);
  const foreign = renderMarkdown('![跟踪](https://example.test/t.png)');
  assert.doesNotMatch(foreign, /<img/);
  assert.match(foreign, /<a href="https:\/\/example\.test\/t\.png">跟踪<\/a>/);
});

test('hostile Markdown: raw HTML is text, script-like links are not links', () => {
  const html = renderMarkdown([
    '<img src=x onerror="window.__xss=1">',
    '<script>window.__xss=2</script>',
    '[点我](javascript:window.__xss=3)',
    '<svg onload="window.__xss=4"></svg>',
    '<iframe src="https://example.test/"></iframe>',
    '[数据](data:text/html,<script>window.__xss=5</script>)',
    '<p style="color:red" onclick="window.__xss=6">段落</p>',
    '```spoiler <img src=x onerror="window.__xss=7">标题\n内容 <b onmouseover="window.__xss=8">粗体</b>\n```',
    '[相对](/c/stop) [协议相对](//example.test/x) [登录](/auth/) [vb](vbscript:x)',
    '<a href="https://example.test" target="_self">原始</a>',
    '![x](javascript:alert(1))',
    '[x]( JaVaScRiPt:alert(1) )',
  ].join('\n\n'));

  const tags = new Set([...html.matchAll(/<\/?([a-zA-Z][\w-]*)/g)].map((m) => m[1].toLowerCase()));
  for (const tag of tags) assert.ok(['p', 'br', 'details', 'summary', 'div', 'a', 'code', 'pre'].includes(tag), 'tag ' + tag);

  for (const m of html.matchAll(/<[a-zA-Z][^>]*\s([a-zA-Z-]+)=/g)) assert.ok(['href', 'class'].includes(m[1]), 'attribute ' + m[1]);
  for (const m of html.matchAll(/href="([^"]*)"/g)) assert.match(m[1], /^https:\/\/example\.test/, 'href ' + m[1]);
  assert.doesNotMatch(html, /<a href="https:\/\/example\.test" target/, 'the raw <a> is text');
  assert.match(html, /&lt;script&gt;window\.__xss=2&lt;\/script&gt;/);
});

test('anything that is not a string renders as nothing, not an error', () => {
  for (const value of [null, undefined, '']) assert.equal(renderMarkdown(value), '');
  assert.equal(renderMarkdown(0), '');
});

test('a numbered list begins at the number it was written with, after a paragraph too', () => {
  assert.match(renderMarkdown('3. 三\n4. 四'), /^<ol start="3">\n<li>三<\/li>\n<li>四<\/li>\n<\/ol>/);
  assert.match(renderMarkdown('1. 一\n2. 二\n\n中间一段话。\n\n3. 三\n4. 四'),
    /^<ol>\n<li>一<\/li>\n<li>二<\/li>\n<\/ol>\n<p>中间一段话。<\/p>\n<ol start="3">\n<li>三<\/li>/);
  assert.match(renderMarkdown('0. 零'), /^<ol start="0">/);
  assert.doesNotMatch(renderMarkdown('1. 一'), /start/);
});
