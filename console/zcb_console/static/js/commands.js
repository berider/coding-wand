





export function paletteQuery(text) {
  const value = String(text || '');
  if (value.charAt(0) !== '/' || /\s/.test(value)) return null;
  return value.slice(1);
}



export function normalizeCommands(list) {
  const seen = {};
  const out = [];
  (Array.isArray(list) ? list : []).forEach(function (item) {
    if (!item || typeof item.name !== 'string') return;
    const name = item.name.replace(/^\/+/, '').trim();
    if (!name || /\s/.test(name) || Object.prototype.hasOwnProperty.call(seen, name)) return;
    seen[name] = true;
    out.push({
      name: name,
      description: typeof item.description === 'string' ? item.description : '',
      hint: typeof item.hint === 'string' ? item.hint : '',
    });
  });
  return out;
}





export function commandsWanted(entry, nowMs, staleMs) {
  if (!entry || entry.state !== 'ready' || !entry.commands || !entry.commands.length) return true;
  return nowMs - entry.at >= staleMs;
}



export function filterCommands(commands, query) {
  const typed = String(query || '').toLowerCase();
  if (!typed) return commands.slice();
  const starts = [];
  const contains = [];
  commands.forEach(function (command) {
    const at = command.name.toLowerCase().indexOf(typed);
    if (at === 0) starts.push(command);
    else if (at > 0) contains.push(command);
  });
  return starts.concat(contains);
}


export function completion(name) {
  return '/' + name + ' ';
}


export function moveIndex(index, step, length) {
  if (!length) return -1;
  return ((index + step) % length + length) % length;
}
