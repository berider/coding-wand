




const TEXT = new Set(('txt text log csv tsv json jsonl ndjson json5 jsonc yaml yml toml ini cfg conf config properties env reg plist ' +
  'xml xsd xsl html htm xhtml css scss sass less js mjs cjs jsx ts mts cts tsx vue svelte ' +
  'py pyi pyw rb php pl pm lua r jl sh bash zsh fish bat cmd ps1 psm1 sql graphql proto ' +
  'c h cc cpp cxx hh hpp hxx m mm cs fs vb java kt kts scala groovy gradle go rs swift dart zig ' +
  'hs ml clj ex exs erl lisp el scm asm s v sv vhd vhdl tf hcl nix cmake mk make dockerfile service desktop ' +
  'diff patch tex bib rst adoc org srt vtt ass lrc po ics vcf gitignore gitattributes editorconfig lock').split(' '));
const KINDS = { md: 'markdown', markdown: 'markdown', pdf: 'pdf', docx: 'word' };



export function previewKind(name) {
  const file = String(name || '').toLowerCase();
  const dot = file.lastIndexOf('.');
  if (dot < 0) return file ? 'text' : '';
  const ending = file.slice(dot + 1);
  return KINDS[ending] || (TEXT.has(ending) ? 'text' : '');
}



export const LARGEST = { text: 1024 * 1024, markdown: 1024 * 1024, word: 10 * 1024 * 1024 };



function decodeAs(encoding, bytes) {
  try {
    new TextDecoder(encoding, { fatal: true }).decode(bytes, { stream: true });
  } catch (e) {
    return null;
  }
  return new TextDecoder(encoding).decode(bytes);
}


function brokenShare(text) {
  let other = 0;
  let marks = 0;
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    if (code > 0x7f) other += 1;
    if (code === 0xfffd) marks += 1;
  }
  return other ? marks / other : 0;
}






export function decodeText(bytes) {
  let text = null;
  if (bytes[0] === 0xff && bytes[1] === 0xfe) text = decodeAs('utf-16le', bytes);
  else if (bytes[0] === 0xfe && bytes[1] === 0xff) text = decodeAs('utf-16be', bytes);
  else if (bytes.indexOf(0) >= 0) return null;
  if (text === null) text = decodeAs('utf-8', bytes);
  if (text === null) {
    text = new TextDecoder('utf-8').decode(bytes);
    if (brokenShare(text) > 1 / 3) text = decodeAs('gb18030', bytes) || text;
  }
  return text.replace(/\r\n?/g, '\n');
}
