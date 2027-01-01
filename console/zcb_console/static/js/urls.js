

const IMAGE_EXT = /\.(png|jpe?g|gif|webp)$/i;




export function classifyUrl(raw, origin) {
  if (typeof raw !== 'string') return null;
  const text = raw.trim();
  if (!text) return null;
  let url;
  try {
    url = new URL(text, origin + '/');
  } catch (e) {
    return null;
  }
  const absolute = /^https?:\/\//i.test(text);
  const rooted = text.charAt(0) === '/' && text.charAt(1) !== '/' && text.charAt(1) !== '\\';
  if ((rooted || absolute) && url.origin === origin && url.pathname.indexOf('/user_uploads/') === 0) {
    return { kind: 'upload', url: url.pathname };
  }
  if (absolute && (url.protocol === 'http:' || url.protocol === 'https:')) {
    return { kind: 'external', url: url.href };
  }
  return null;
}


export function uploadName(path) {
  const last = String(path).split('/').pop() || '';
  try {
    return decodeURIComponent(last);
  } catch (e) {
    return last;
  }
}


export function isImagePath(path) {
  return IMAGE_EXT.test(String(path).split('?')[0]);
}
