






export const TEXT_SIZE_KEY = 'zcb.console.textsize';
export const TEXT_SIZES = ['small', 'standard', 'large', 'xlarge'];
export const DEFAULT_TEXT_SIZE = 'standard';


export function normalizeTextSize(value) {
  return TEXT_SIZES.indexOf(value) >= 0 ? value : DEFAULT_TEXT_SIZE;
}


export function readTextSize(storage) {
  try {
    return normalizeTextSize(storage ? storage.getItem(TEXT_SIZE_KEY) : null);
  } catch (e) {
    return DEFAULT_TEXT_SIZE;
  }
}



export function writeTextSize(storage, value) {
  const size = normalizeTextSize(value);
  try {
    if (storage) {
      if (size === DEFAULT_TEXT_SIZE) storage.removeItem(TEXT_SIZE_KEY);
      else storage.setItem(TEXT_SIZE_KEY, size);
    }
  } catch (e) {

  }
  return size;
}


export function applyTextSize(root, value) {
  const size = normalizeTextSize(value);
  root.setAttribute('data-text-size', size);
  return size;
}
