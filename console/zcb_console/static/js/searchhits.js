


export const MAX_QUERY = 100;


export function searchText(value) {
  const text = String(value || '').trim();
  if (!text || text.length > MAX_QUERY || /[\u0000-\u001f\u007f]/.test(text)) return '';
  return text;
}


function idOf(hit) {
  return hit.upload ? hit.upload.id : hit.message;
}




export function searchParams(asked, hits) {
  const params = {};
  if (asked.text) params.q = asked.text;
  if (asked.files) params.kind = 'files';
  if (asked.conversation !== null) params.conversation = asked.conversation;
  else if (asked.archived) params.archived = 1;
  if (hits.length) params.before = idOf(hits[hits.length - 1]);
  return params;
}



export function searchMerged(hits, answer) {
  const seen = new Set(hits.map(idOf));
  const added = (answer && Array.isArray(answer.hits) ? answer.hits : []).filter(function (hit) {
    return hit && typeof idOf(hit) === 'number' && !seen.has(idOf(hit));
  });
  return { hits: hits.concat(added), more: !!(answer && answer.has_more), cut: !!(answer && answer.cut) };
}
