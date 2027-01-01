






export const HUB = 1;

function machineId(value) {
  return Number.isInteger(value) && value > 0 ? value : null;
}




export function readMachines(list) {
  if (!Array.isArray(list)) return null;
  const out = [];
  const seen = new Set();
  list.forEach(function (entry) {
    const id = entry && typeof entry === 'object' ? machineId(entry.id) : null;
    if (id === null || seen.has(id)) return;
    seen.add(id);
    out.push({
      id: id,
      name: typeof entry.name === 'string' ? entry.name : '',
      connected: entry.connected !== false,
      removed: entry.removed === true,
    });
  });
  return out;
}



export function machinesOfMe(me) {
  const list = readMachines(me && me.machines);
  if (list) return list;
  const bot = me && typeof me === 'object' && me.bot && typeof me.bot === 'object' ? me.bot : null;
  return [{ id: HUB, name: '', connected: !(bot && bot.connected === false), removed: false }];
}



export function withPresence(machines, data) {
  if (!data || typeof data !== 'object' || typeof data.connected !== 'boolean') return machines;
  const id = data.machine === undefined || data.machine === null ? HUB : machineId(data.machine);
  return machines.map(function (m) { return m.id === id ? Object.assign({}, m, { connected: data.connected }) : m; });
}


export function withAway(machines, id) {
  return withPresence(machines, { machine: id, connected: false });
}

export function machineOf(conversation) {
  return conversation && machineId(conversation.machine) !== null ? conversation.machine : HUB;
}





export function knowsMachine(machines, data) {
  if (!data || typeof data !== 'object') return true;
  const id = data.machine === undefined || data.machine === null ? HUB : machineId(data.machine);
  return id === null || id === HUB || findMachine(machines, id) !== null;
}

export function findMachine(machines, id) {
  return (machines || []).filter(function (m) { return m.id === id; })[0] || null;
}



export function several(machines) {
  return !!machines && machines.length > 1;
}

export function isAway(machines, id) {
  const m = findMachine(machines, id);
  return !!m && !m.connected && !m.removed;
}

export function isRemoved(machines, id) {
  const m = findMachine(machines, id);
  return !!m && m.removed;
}



export function goneState(machines, id) {
  return isRemoved(machines, id) ? 'removed' : isAway(machines, id) ? 'away' : '';
}


export function usable(machines) {
  return (machines || []).filter(function (m) { return !m.removed; });
}


export function firstChoice(machines, last) {
  const list = usable(machines);
  if (!list.length) return null;
  return list.some(function (m) { return m.id === last; }) ? last : list[0].id;
}




export function isDrivePath(path) {
  return typeof path === 'string' && /^[A-Za-z]:([\\/]|$)/.test(path);
}


export function joinDir(base, name) {
  if (isDrivePath(base)) return base.replace(/[\\/]+$/, '') + '\\' + name;
  return (base === '/' ? '' : base) + '/' + name;
}


export function parentDir(path) {
  if (isDrivePath(path)) {
    const text = path.replace(/[\\/]+$/, '');
    const at = Math.max(text.lastIndexOf('\\'), text.lastIndexOf('/'));
    return at > 2 ? text.slice(0, at) : text.slice(0, 2) + '\\';
  }
  const at = path.lastIndexOf('/');
  return at > 0 ? path.slice(0, at) : '/';
}
