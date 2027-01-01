



export function formatSize(bytes) {
  const n = typeof bytes === 'number' && isFinite(bytes) && bytes > 0 ? bytes : 0;
  const units = ['B', 'KB', 'MB', 'GB'];
  let value = n;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }

  if (unit < units.length - 1 && Math.round(value) >= 1024) {
    value /= 1024;
    unit += 1;
  }
  const text = unit === 0 || value >= 100 ? String(Math.round(value)) : value >= 10 ? String(Math.round(value)) : (Math.round(value * 10) / 10).toString();
  return text + ' ' + units[unit];
}




export function storedContent(content, uploads) {
  const text = String(content || '');
  const lines = text.trim() ? [text.replace(/\s+$/, '')] : [];
  (uploads || []).forEach(function (upload) { lines.push('[' + upload.name + '](' + upload.url + ')'); });
  return lines.join('\n');
}





export function filePicks(paths, cwd, text, most) {
  const words = String(text || '').toLowerCase().split(/\s+/).filter(Boolean);
  const home = String(cwd || '').replace(/[\\/]+$/, '');
  return (paths || []).map(function (path) {
    const windows = /^[A-Za-z]:\\/.test(path);
    const cut = Math.max(path.lastIndexOf('/'), windows ? path.lastIndexOf('\\') : -1);
    let folder = path.slice(0, cut) || '/';
    if (home && folder === home) folder = home.slice(Math.max(home.lastIndexOf('/'), windows ? home.lastIndexOf('\\') : -1) + 1);
    else if (home && folder.slice(0, home.length) === home && /[\\/]/.test(folder[home.length])) folder = folder.slice(home.length + 1);
    return { path: path, name: path.slice(cut + 1), folder: folder };
  }).filter(function (pick) {
    const low = (pick.folder + pick.path.charAt(pick.path.length - pick.name.length - 1) + pick.name).toLowerCase();
    return words.every(function (word) { return low.indexOf(word) >= 0; });
  }).slice(0, most);
}


export function isAbsolute(text) {
  return /^(?:\/|[A-Za-z]:[\\/])/.test(text);
}




export function filesLine(paragraphs, names) {
  for (let i = paragraphs.length - 1; names.length && i >= 0; i--) {
    if (names.every(function (name, at) { return paragraphs[i][at] === name; })) return i;
  }
  return -1;
}

function decoded(path) {
  const plain = String(path || '').split(/[?#]/)[0];
  try {
    return decodeURIComponent(plain);
  } catch (e) {
    return plain;
  }
}



export function uploadOf(path, uploads) {
  const wanted = decoded(path);
  const found = (Array.isArray(uploads) ? uploads : []).filter(function (upload) {
    return upload && typeof upload.url === 'string' && decoded(upload.url) === wanted;
  });
  return found.length ? found[0] : null;
}
