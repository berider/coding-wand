







function isSpace(code) { return code === 0x20 || code === 0x09 || code === 0x0A || code === 0x0D || code === 0x3000; }
function isDigit(code) { return code >= 0x30 && code <= 0x39; }


export function findClose(src, close, from, max) {
  for (let i = from; i < max; i++) {
    const ch = src.charCodeAt(i);
    if (ch === 0x5C && close.charCodeAt(0) !== 0x5C) { i++; continue; }
    if (src.startsWith(close, i) && i + close.length <= max) return i;
  }
  return -1;
}

export function mathInline(state, silent) {
  const src = state.src;
  const pos = state.pos;
  const max = state.posMax;
  const ch = src.charCodeAt(pos);
  let open;
  let close;
  let display;
  if (ch === 0x24 ) {
    display = src.charCodeAt(pos + 1) === 0x24;
    open = close = display ? '$$' : '$';
  } else if (ch === 0x5C ) {
    const next = src.charCodeAt(pos + 1);
    if (next === 0x28 ) { open = '\\('; close = '\\)'; display = false; }
    else if (next === 0x5B ) { open = '\\['; close = '\\]'; display = true; }
    else return false;
  } else {
    return false;
  }
  const start = pos + open.length;





  const none = state.mathNoClose || (state.mathNoClose = {});
  const known = none[close];
  const end = known && start >= known.from && max <= known.max ? -1 : findClose(src, close, start, max);
  if (end < 0 && (!known || max > known.max || (max === known.max && start < known.from))) {
    none[close] = { from: start, max: max };
  }
  let ok = end > start && src.slice(start, end).trim() !== '';
  if (ok && open === '$') {
    ok = !isSpace(src.charCodeAt(start)) && !isSpace(src.charCodeAt(end - 1)) && !isDigit(src.charCodeAt(end + 1));
  }
  if (!ok) {
    if (open !== '$$') return false;

    if (!silent) state.pending += '$$';
    state.pos = start;
    return true;
  }
  if (!silent) {
    const token = state.push('math_inline', '', 0);
    token.content = src.slice(pos, end + close.length);
    token.meta = { display: display };
  }
  state.pos = end + close.length;
  return true;
}



export function mathBlock(state, startLine, endLine, silent) {
  if (state.sCount[startLine] - state.blkIndent >= 4) return false;
  const src = state.src;
  const first = src.slice(state.bMarks[startLine] + state.tShift[startLine], state.eMarks[startLine]);
  let close;
  if (first.startsWith('$$')) close = '$$';
  else if (first.startsWith('\\[')) close = '\\]';
  else return false;




  const none = state.mathNoClose || (state.mathNoClose = {});
  const known = none[close];
  if (known && startLine > known.from && startLine < known.to && endLine === known.endLine &&
      state.blkIndent === known.blkIndent) return false;
  const lines = [first];
  let rest = first.slice(2);
  let line = startLine;
  for (;;) {
    const at = findClose(rest, close, 0, rest.length);
    if (at >= 0) {
      if (rest.slice(at + close.length).trim() !== '') return false;
      break;
    }
    line++;
    if (line >= endLine || state.isEmpty(line) || state.sCount[line] < state.blkIndent) {
      none[close] = { from: startLine, to: line, endLine: endLine, blkIndent: state.blkIndent };
      return false;
    }
    rest = src.slice(state.bMarks[line] + state.tShift[line], state.eMarks[line]);
    lines.push(rest);
  }
  if (lines.join('\n').trim().length <= 4) return false;
  if (silent) return true;
  const token = state.push('math_block', '', 0);
  token.block = true;
  token.content = lines.join('\n').trim();
  token.map = [startLine, line + 1];
  state.line = line + 1;
  return true;
}

const DELIMITERS = [
  [/^\$\$([\s\S]*)\$\$$/],
  [/^\\\[([\s\S]*)\\\]$/],
  [/^\$([\s\S]*)\$$/],
  [/^\\\(([\s\S]*)\\\)$/],
];


export function texOf(source) {
  for (let i = 0; i < DELIMITERS.length; i++) {
    const match = DELIMITERS[i][0].exec(source);
    if (match) return match[1];
  }
  return null;
}
