





export const LANGUAGE_KEY = 'zcb.console.language';


export function languageOfMe(me) {
  const app = me && me.app;
  return app && app.language === 'en' ? 'en' : 'zh';
}


export function languageOfBrowser(browserTag) {
  return /^zh/i.test(String(browserTag || '')) ? 'zh' : 'en';
}


export function startLanguage(store, browserTag) {
  let kept = null;
  try {
    kept = store ? store.getItem(LANGUAGE_KEY) : null;
  } catch (e) {
    kept = null;
  }
  return kept === 'zh' || kept === 'en' ? kept : languageOfBrowser(browserTag);
}


export function keepLanguage(store, lang) {
  try {
    store.setItem(LANGUAGE_KEY, lang);
    return store.getItem(LANGUAGE_KEY) === lang;
  } catch (e) {
    return false;
  }
}


export function htmlLang(lang) {
  return lang === 'en' ? 'en' : 'zh-CN';
}
