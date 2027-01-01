








(function (root) {
  'use strict';

  var KEY = 'zcb.console.theme';
  var THEMES = ['system', 'light', 'dark'];

  var COLORS = { light: '#f6f6f4', dark: '#0e0f12' };


  function normalize(value) {
    return value === 'light' || value === 'dark' ? value : 'system';
  }


  function read(storage) {
    try {
      return normalize(storage ? storage.getItem(KEY) : null);
    } catch (e) {
      return 'system';
    }
  }



  function write(storage, value) {
    var choice = normalize(value);
    try {
      if (storage) {
        if (choice === 'system') storage.removeItem(KEY);
        else storage.setItem(KEY, choice);
      }
    } catch (e) {

    }
    return choice;
  }


  function form(choice, systemDark) {
    var chosen = normalize(choice);
    if (chosen === 'system') return systemDark ? 'dark' : 'light';
    return chosen;
  }



  function apply(doc, value) {
    var choice = normalize(value);
    var html = doc.documentElement;
    if (choice === 'system') html.removeAttribute('data-theme');
    else html.setAttribute('data-theme', choice);
    var scheme = doc.querySelector('meta[name="color-scheme"]');
    if (scheme) scheme.setAttribute('content', choice === 'system' ? 'light dark' : choice);
    var bars = doc.querySelectorAll('meta[name="theme-color"]');
    for (var i = 0; i < bars.length; i += 1) {
      var dark = /dark/.test(bars[i].getAttribute('media') || '');
      bars[i].setAttribute('content', COLORS[form(choice, dark)]);
    }
    return choice;
  }

  root.zcbTheme = { KEY: KEY, THEMES: THEMES, COLORS: COLORS, normalize: normalize, read: read, write: write,
    form: form, apply: apply };


  if (root.document && root.document.documentElement) {
    var storage = null;
    try {
      storage = root.localStorage;
    } catch (e) {
      storage = null;
    }
    apply(root.document, read(storage));
  }
})(globalThis);
