







export function spoilerKey(heading) {
  const text = String(heading || '').replace(/\s+/g, ' ').trim();
  const digit = text.search(/\d/);
  return digit < 0 ? text : text.slice(0, digit).trim();
}


function spoilerIds(root) {
  const counts = new Map();
  return Array.prototype.map.call(root.querySelectorAll('details'), function (details) {
    const summary = details.querySelector('summary');
    const key = spoilerKey(summary ? summary.textContent : '');
    const n = counts.get(key) || 0;
    counts.set(key, n + 1);
    return { node: details, id: key + '\n' + n };
  });
}




function morphChildren(target, fresh) {
  let old = target.firstChild;
  let next = fresh.firstChild;
  while (old && next) {
    const oldAfter = old.nextSibling;
    const nextAfter = next.nextSibling;
    if (!old.isEqualNode(next)) target.replaceChild(next, old);
    old = oldAfter;
    next = nextAfter;
  }
  while (old) {
    const after = old.nextSibling;
    target.removeChild(old);
    old = after;
  }
  while (next) {
    const after = next.nextSibling;
    target.appendChild(next);
    next = after;
  }
}


export function morphBody(target, fresh) {
  const open = new Set(spoilerIds(target).filter(function (s) { return s.node.open; }).map(function (s) { return s.id; }));
  morphChildren(target, fresh);
  if (!open.size) return;
  spoilerIds(target).forEach(function (s) {
    if (open.has(s.id) && !s.node.open) s.node.open = true;
  });
}
