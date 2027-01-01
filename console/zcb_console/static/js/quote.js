

export const QUOTE_LINES = 12;



export function quoteText(text, max) {
  const limit = max || QUOTE_LINES;
  const lines = String(text || '').replace(/\r\n?/g, '\n').replace(/\s+$/, '').split('\n');
  const kept = lines.length > limit ? lines.slice(0, limit).concat(['…']) : lines;
  return kept.map(function (line) { return line ? '> ' + line : '>'; }).join('\n');
}



export function withQuote(current, quotation) {
  const before = String(current || '').replace(/\s+$/, '');
  const value = (before ? before + '\n\n' : '') + quotation + '\n\n';
  return { value: value, caret: value.length };
}




const HIDDEN = /[\p{Cf}\p{Co}\p{Cn}]/gu;


const TEXTUAL = /[\p{L}\p{N}\p{C}\s]/u;




export function withoutHidden(text) {
  let dropped = 0;
  const kept = String(text || '').replace(HIDDEN, function (ch, offset, whole) {
    if (ch === '\u200d' && offset > 0 && offset + 1 < whole.length) {
      const before = Array.from(whole.slice(Math.max(0, offset - 2), offset)).pop();
      const after = String.fromCodePoint(whole.codePointAt(offset + 1));
      if (!TEXTUAL.test(before) && !TEXTUAL.test(after)) return ch;
    }
    dropped += 1;
    return '';
  });
  return { text: kept, dropped: dropped };
}


export function resendAsks(text) {
  return /^\s*\//.test(String(text || ''));
}
