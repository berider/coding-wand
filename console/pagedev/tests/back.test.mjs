


import test from 'node:test';
import assert from 'node:assert/strict';
import { topLayer, initBack, GUARD } from '../../zcb_console/static/js/back.js';

test('the topmost open layer is the first of the list that is open', () => {
  const open = { form: false, menu: false, conversation: false };
  const layers = ['form', 'menu', 'conversation'].map((name) => ({ name, isOpen: () => open[name], close: () => {} }));
  assert.equal(topLayer(layers), null);
  open.conversation = true;
  assert.equal(topLayer(layers).name, 'conversation');
  open.menu = true;
  assert.equal(topLayer(layers).name, 'menu', 'the menu lies over the conversation');
  open.form = true;
  assert.equal(topLayer(layers).name, 'form');
  assert.equal(GUARD, 'zcbBack');
});



function fakeBrowser(entries) {
  const stack = entries || [null];
  let index = stack.length - 1;
  const waiting = [];
  const listeners = [];
  globalThis.history = {
    get state() { return stack[index]; },
    pushState(state) {
      stack.splice(index + 1);
      stack.push(state);
      index = stack.length - 1;
    },
    back() { waiting.push(-1); },
  };
  globalThis.window = { addEventListener(type, fn) { if (type === 'popstate') listeners.push(fn); } };
  return {
    land() {
      while (waiting.length) {
        index = Math.max(0, index + waiting.shift());
        listeners.forEach((fn) => fn({ state: stack[index] }));
      }
    },
    depth: () => index,
  };
}

function twoLayers() {
  const open = { form: false, conversation: false };
  const layers = ['form', 'conversation'].map((name) => ({ isOpen: () => open[name], close: () => { open[name] = false; } }));
  return { open, layers };
}

test('one entry while something is open; a step back closes the topmost thing; its own button takes the entry back', () => {
  const browser = fakeBrowser();
  const { open, layers } = twoLayers();
  const back = initBack(layers);
  assert.equal(browser.depth(), 0);
  open.conversation = true;
  back.sync();
  open.form = true;
  back.sync();
  assert.equal(browser.depth(), 1, 'one entry for all layers');

  history.back();
  browser.land();
  assert.deepEqual(open, { form: false, conversation: true });
  assert.equal(browser.depth(), 1);

  open.conversation = false;
  back.sync();
  browser.land();
  assert.equal(browser.depth(), 0);
  assert.equal(history.state, null);
});

test('what opens right after something was closed by its own button stays open', () => {


  const browser = fakeBrowser();
  const { open, layers } = twoLayers();
  const back = initBack(layers);
  open.form = true;
  back.sync();
  open.form = false;
  back.sync();
  open.conversation = true;
  back.sync();
  browser.land();
  assert.deepEqual(open, { form: false, conversation: true }, 'the conversation was not closed by our own step back');
  assert.equal(browser.depth(), 1, 'and it has its one entry');
  history.back();
  browser.land();
  assert.deepEqual(open, { form: false, conversation: false });
  assert.equal(browser.depth(), 0);
});

test('after a reload with nothing open the leftover entry is stepped off, and what opens meanwhile stays open', () => {
  const left = {};
  left[GUARD] = 12345;
  const browser = fakeBrowser([null, left]);
  const { open, layers } = twoLayers();
  const back = initBack(layers);
  open.conversation = true;
  back.sync();
  browser.land();
  assert.equal(open.conversation, true);
  assert.equal(browser.depth(), 1);
  assert.notEqual(history.state[GUARD], 12345, 'an entry of its own, not the leftover one');
});

test('after a reload the reopened conversation takes the leftover entry as its guard', () => {
  const left = {};
  left[GUARD] = 12345;
  const browser = fakeBrowser([null, left]);
  const { open, layers } = twoLayers();
  open.conversation = true;
  initBack(layers);
  assert.equal(browser.depth(), 1);
  history.back();
  browser.land();
  assert.equal(open.conversation, false);
  assert.equal(browser.depth(), 0);
});
