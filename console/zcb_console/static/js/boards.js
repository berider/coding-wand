




import { T, t } from './texts.js';

export function isBoard(conversation) {
  return !!conversation && conversation.board === true;
}





const MACHINE = /^\s*(?:\u3010([^\u3011\n]+)\u3011|\[([^\]\n]+)\](?!\())[ \t]*/;
const STAMP = /^\s*\*\*\u300c([^\u300c\u300d\n]+)\u300d\*\* \u00b7 ([^\u300c\u300d\u2192\n]+) \u2192 (all|(?:\u300c[^\u300c\u300d\n]+\u300d)+)[ \t]*\r?(?:\n|$)/;
const SESSION = /^\s*\*\*\u300c(.+)\u300d\*\*[ \t]*\r?(?:\n|$)/;




export function boardMessage(content) {
  const text = String(content || '');
  const machine = MACHINE.exec(text);
  const rest = machine ? text.slice(machine[0].length) : text;
  const stamp = STAMP.exec(rest);
  const session = stamp || SESSION.exec(rest);
  return {
    machine: machine ? machine[1] || machine[2] : '',
    session: session ? session[1] : '',
    cli: stamp ? stamp[2] : '',
    to: stamp ? (stamp[3].match(/[^\u300c\u300d]+(?=\u300d)/g) || []) : null,
    body: session ? rest.slice(session[0].length).replace(/^(?:[ \t]*\r?\n)+/, '') : rest,
  };
}




export function boardPicks(boards, within, text) {
  const words = String(text || '').toLowerCase().split(/\s+/).filter(Boolean);
  return (boards || []).filter(function (board) {
    const low = board.title.toLowerCase();
    return words.every(function (word) { return low.indexOf(word) >= 0; });
  }).map(function (board) {
    const inside = within.indexOf(board.id) >= 0;
    return { path: (inside ? 'leave ' : '') + board.title, name: board.title, folder: inside ? T.boardIn : T.boardOut };
  });
}

const WORDS = 80;



export function boardLast(content) {
  const message = boardMessage(content);
  const words = message.body.replace(/^[ \t]*(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+|```.*$)/gm, '')
    .replace(/\*\*|`/g, '').replace(/\s+/g, ' ').trim();
  const text = Array.from(words).slice(0, WORDS).join('');
  return message.machine ? t('boardLast', { machine: message.machine, text: text }) : text;
}
