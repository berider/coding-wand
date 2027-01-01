


function text(value) {
  return typeof value === 'string' ? value : '';
}





export function normalizeChoices(data, fallback) {
  const backends = [];
  const seen = {};
  (data && Array.isArray(data.backends) ? data.backends : []).forEach(function (backend) {
    const id = backend && text(backend.id);
    if (!id || Object.prototype.hasOwnProperty.call(seen, id)) return;
    seen[id] = true;
    const models = [];
    (Array.isArray(backend.models) ? backend.models : []).forEach(function (model) {
      const name = model && text(model.id);
      if (!name) return;
      models.push({
        id: name,
        label: text(model.label) || name,
        efforts: (Array.isArray(model.efforts) ? model.efforts : []).filter(function (effort) { return text(effort); }),
      });
    });
    backends.push({ id: id, models: models });
  });
  if (!backends.length) (fallback || []).forEach(function (id) { backends.push({ id: id, models: [] }); });
  const dirs = [];
  const listed = {};
  function add(list, kind) {
    (data && Array.isArray(list) ? list : []).forEach(function (path) {
      if (!text(path) || Object.prototype.hasOwnProperty.call(listed, path)) return;
      listed[path] = true;
      dirs.push({ path: path, kind: kind });
    });
  }
  add(data && data.recent_dirs, 'recent');
  add(data && data.workspace_roots, 'root');
  return { backends: backends, dirs: dirs };
}

export function modelsOf(choices, backend) {
  const found = choices.backends.filter(function (entry) { return entry.id === backend; })[0];
  return found ? found.models : [];
}

export function effortsOf(choices, backend, model) {
  const found = modelsOf(choices, backend).filter(function (entry) { return entry.id === model; })[0];
  return found ? found.efforts : [];
}



export function attachTitle(raw) {
  return Array.from(text(raw).split(/\s+/).filter(function (word) { return word; }).join(' ')).slice(0, 60).join('').trim();
}



export function sessionsOffered(data) {
  const out = [];
  (data && Array.isArray(data.sessions) ? data.sessions : []).forEach(function (session) {
    if (!session || session.bound === true || !text(session.session_id) || !text(session.backend)) return;
    out.push({
      backend: session.backend,
      session_id: session.session_id,
      title: text(session.title),
      cwd: text(session.cwd) || null,
      last_ts: typeof session.last_ts === 'number' ? session.last_ts : 0,
    });
  });
  return out;
}


export function sessionsCount(data) {
  return data && Array.isArray(data.sessions) ? data.sessions.length : 0;
}
