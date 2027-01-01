
import test from 'node:test';
import assert from 'node:assert/strict';
import { quoteText, withQuote, resendAsks, withoutHidden, QUOTE_LINES } from '../../zcb_console/static/js/quote.js';

test('a quotation marks every line; an empty line is a bare ">"', () => {
  assert.equal(quoteText('甲\n\n乙'), '> 甲\n>\n> 乙');
  assert.equal(quoteText('一行\r\n二行\n\n\n'), '> 一行\n> 二行', 'Windows line ends and trailing blank lines');
  assert.equal(quoteText(''), '>');
});

test('a long message is cut to twelve lines and says so', () => {
  const lines = Array.from({ length: 20 }, (_, i) => '第 ' + (i + 1) + ' 行');
  const quoted = quoteText(lines.join('\n')).split('\n');
  assert.equal(QUOTE_LINES, 12);
  assert.equal(quoted.length, 13);
  assert.equal(quoted[11], '> 第 12 行');
  assert.equal(quoted[12], '> …');
  assert.equal(quoteText(lines.slice(0, 12).join('\n')).split('\n').length, 12, 'twelve lines exactly: no mark');
});

test('what was typed stays above; an empty line after the quotation, the caret there', () => {
  assert.deepEqual(withQuote('', '> 甲'), { value: '> 甲\n\n', caret: 5 });
  const next = withQuote('先写的话  \n\n', '> 甲');
  assert.equal(next.value, '先写的话\n\n> 甲\n\n');
  assert.equal(next.caret, next.value.length);
});

test('sending again asks first only for a command', () => {
  assert.equal(resendAsks('/compact'), true);
  assert.equal(resendAsks('  /bot status'), true);
  assert.equal(resendAsks('看一下 /tmp'), false);
  assert.equal(resendAsks(''), false);
});

test('what is copied whole or quoted has no character without a glyph, and says how many were left out', () => {



  const text = 'a\u200bb\u200cc\u202ed\ufeffe\u{E0041}\u{E0067}f\uE000g\u{F0000}h\u0378i';
  assert.deepEqual(withoutHidden(text), { text: 'abcdefghi', dropped: 9 });
  assert.deepEqual(withoutHidden('普通的一句话，带 emoji 👍🏽 和换行\n第二行'), { text: '普通的一句话，带 emoji 👍🏽 和换行\n第二行', dropped: 0 });
  assert.deepEqual(withoutHidden(''), { text: '', dropped: 0 });
  assert.deepEqual(withoutHidden(null), { text: '', dropped: 0 });
});

test('a zero width joiner stays between emoji and goes between letters, digits, or at an end', () => {
  const family = '👨\u200d👩\u200d👧';
  assert.deepEqual(withoutHidden(family), { text: family, dropped: 0 });
  const rainbow = '🏳\ufe0f\u200d🌈';
  assert.deepEqual(withoutHidden('看 ' + rainbow + ' 这个'), { text: '看 ' + rainbow + ' 这个', dropped: 0 });
  assert.deepEqual(withoutHidden('ab\u200dcd'), { text: 'abcd', dropped: 1 });
  assert.deepEqual(withoutHidden('删\u200d除'), { text: '删除', dropped: 1 });
  assert.deepEqual(withoutHidden('1\u200d2'), { text: '12', dropped: 1 });
  assert.deepEqual(withoutHidden('👍\u200da'), { text: '👍a', dropped: 1 });
  assert.deepEqual(withoutHidden('\u200d👍'), { text: '👍', dropped: 1 });
  assert.deepEqual(withoutHidden('👍\u200d'), { text: '👍', dropped: 1 });
  assert.deepEqual(withoutHidden('👍 \u200d 👍'), { text: '👍  👍', dropped: 1 });
  assert.deepEqual(withoutHidden('👍\u200d\u200b👍'), { text: '👍👍', dropped: 2 }, 'beside another hidden one');
});
