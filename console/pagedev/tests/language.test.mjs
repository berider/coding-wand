

import test from 'node:test';
import assert from 'node:assert/strict';

process.env.TZ = 'Asia/Tokyo';
const texts = await import('../../zcb_console/static/js/texts.js');
const en = await import('../../zcb_console/static/js/texts_en.js');
const { formatStamp } = await import('../../zcb_console/static/js/time.js');
const { LANGUAGE_KEY, languageOfMe, languageOfBrowser, startLanguage, keepLanguage, htmlLang } =
  await import('../../zcb_console/static/js/language.js');

function memoryStore(initial) {
  const data = Object.assign({}, initial || {});
  return {
    getItem: (key) => (Object.hasOwn(data, key) ? data[key] : null),
    setItem: (key, value) => { data[key] = String(value); },
    data: data,
  };
}

const tableNames = (module) => Object.keys(module).filter((name) => {
  const value = module[name];
  return value !== null && typeof value === 'object' && !Array.isArray(value);
});

test('GET /c/me: "en" is English; "zh", absent or anything else is Chinese', () => {
  assert.equal(languageOfMe({ app: { name: 'x', language: 'en' } }), 'en');
  assert.equal(languageOfMe({ app: { language: 'zh' } }), 'zh');
  assert.equal(languageOfMe({ app: { name: 'x' } }), 'zh');
  assert.equal(languageOfMe({}), 'zh');
  assert.equal(languageOfMe(null), 'zh');
  assert.equal(languageOfMe({ app: { language: 'fr' } }), 'zh');
});

test('before the answer: the last visit\'s language, else the browser\'s', () => {
  assert.equal(languageOfBrowser('zh-CN'), 'zh');
  assert.equal(languageOfBrowser('zh-Hant-TW'), 'zh');
  assert.equal(languageOfBrowser('ZH'), 'zh');
  assert.equal(languageOfBrowser('en-GB'), 'en');
  assert.equal(languageOfBrowser('de'), 'en');
  assert.equal(languageOfBrowser(''), 'en');
  assert.equal(languageOfBrowser(undefined), 'en');
  assert.equal(startLanguage(null, 'zh-CN'), 'zh', 'no storage: the browser');
  assert.equal(startLanguage(memoryStore(), 'en-US'), 'en');
  assert.equal(startLanguage(memoryStore({ [LANGUAGE_KEY]: 'zh' }), 'en-US'), 'zh', 'the last visit wins');
  assert.equal(startLanguage(memoryStore({ [LANGUAGE_KEY]: 'en' }), 'zh-CN'), 'en');
  assert.equal(startLanguage(memoryStore({ [LANGUAGE_KEY]: 'klingon' }), 'zh-CN'), 'zh', 'an unknown value: the browser');
  const broken = { getItem: () => { throw new Error('denied'); }, setItem: () => { throw new Error('denied'); } };
  assert.equal(startLanguage(broken, 'en'), 'en');
});

test('keeping the language says whether it was kept', () => {
  const store = memoryStore();
  assert.equal(keepLanguage(store, 'en'), true);
  assert.equal(store.data[LANGUAGE_KEY], 'en');
  assert.equal(keepLanguage(null, 'en'), false);
  assert.equal(keepLanguage({ getItem: () => null, setItem: () => {} }, 'en'), false, 'a store that forgets');
  assert.equal(keepLanguage({ getItem: () => null, setItem: () => { throw new Error('full'); } }, 'zh'), false);
  assert.equal(htmlLang('en'), 'en');
  assert.equal(htmlLang('zh'), 'zh-CN');
});

test('setLanguage changes every table in place, and back', () => {
  const names = tableNames(texts);
  assert.ok(names.length >= 8, names.join(', '));
  const chinese = {};
  for (const name of names) chinese[name] = Object.assign({}, texts[name]);
  const T = texts.T;
  try {
    texts.setLanguage('en');
    assert.equal(texts.language(), 'en');
    assert.equal(texts.T, T, 'the same object');
    for (const name of names) assert.deepEqual(texts[name], en[name], name);
    assert.equal(texts.t('retry'), en.T.retry);
    assert.equal(texts.t('menuDevice', { device: 'Phone' }), en.T.menuDevice.replace('{device}', 'Phone'));
    assert.equal(texts.actionLabel('stop'), en.ACTION_LABELS.stop);
    texts.setLanguage('zh');
    assert.equal(texts.language(), 'zh');
    for (const name of names) assert.deepEqual(texts[name], chinese[name], name);
    assert.equal(texts.actionLabel('stop'), chinese.ACTION_LABELS.stop);
  } finally {
    texts.setLanguage('zh');
  }
});

test('the Bot\'s own words are read in both languages whatever the page speaks', () => {
  try {
    texts.setLanguage('en');
    assert.deepEqual(texts.PREVIEW_WORDS, ['预览', 'preview']);
  } finally {
    texts.setLanguage('zh');
  }
});

const at = (iso) => new Date(iso).getTime() / 1000;
const NOW = new Date('2026-12-22T14:30:00+09:00').getTime();

test('dates in English name the month; the hour is the same; Chinese is unchanged', () => {
  try {
    texts.setLanguage('en');
    assert.equal(formatStamp(at('2026-12-22T14:05:00+09:00'), false, NOW), '14:05');
    assert.equal(formatStamp(at('2026-12-21T23:59:00+09:00'), false, NOW), 'Dec 21');
    assert.equal(formatStamp(at('2026-01-03T08:00:00+09:00'), true, NOW), 'Jan 3 08:00');
    assert.equal(formatStamp(at('2025-12-30T08:04:00+09:00'), true, NOW), 'Dec 30, 2025 08:04');
    texts.setLanguage('zh');
    assert.equal(formatStamp(at('2026-12-21T23:59:00+09:00'), false, NOW), '12月21日');
    assert.equal(formatStamp(at('2025-12-30T08:04:00+09:00'), true, NOW), '2025年12月30日 08:04');
  } finally {
    texts.setLanguage('zh');
  }
});
