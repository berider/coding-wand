

import test from 'node:test';
import assert from 'node:assert/strict';
import { paletteQuery, normalizeCommands, filterCommands, completion, moveIndex, commandsWanted } from '../../zcb_console/static/js/commands.js';

const LIST = normalizeCommands([
  { name: 'compact', description: 'a', hint: '[focus]' },
  { name: 'context', description: 'b', hint: '' },
  { name: 'clear', description: 'c', hint: '' },
  { name: 'recompact-notes', description: 'd', hint: '<file>' },
  { name: 'review', description: 'e', hint: '' },
  { name: 'security-review', description: 'f', hint: '' },
  { name: 'Model', description: 'g', hint: '<name>' },
]);
const names = (items) => items.map((item) => item.name);

test('the palette is open while the text is "/" and a name without white space', () => {
  assert.equal(paletteQuery('/'), '');
  assert.equal(paletteQuery('/com'), 'com');
  assert.equal(paletteQuery('/security-review'), 'security-review');
  assert.equal(paletteQuery('/compact '), null, 'a space ends the name');
  assert.equal(paletteQuery('/compact keep the plan'), null);
  assert.equal(paletteQuery('/a\nb'), null, 'so does a new line');
  assert.equal(paletteQuery(''), null);
  assert.equal(paletteQuery('hello /compact'), null, 'only at the very start');
  assert.equal(paletteQuery(' /compact'), null);
  assert.equal(paletteQuery(null), null);
});

test('filtering: prefix matches first, then substring matches, each in the list\'s own order', () => {
  assert.deepEqual(names(filterCommands(LIST, '')), names(LIST), 'nothing typed: the whole list');
  assert.deepEqual(names(filterCommands(LIST, 'co')), ['compact', 'context', 'recompact-notes']);
  assert.deepEqual(names(filterCommands(LIST, 'compact')), ['compact', 'recompact-notes']);
  assert.deepEqual(names(filterCommands(LIST, 're')), ['recompact-notes', 'review', 'security-review']);
  assert.deepEqual(names(filterCommands(LIST, 'review')), ['review', 'security-review']);
  assert.deepEqual(names(filterCommands(LIST, 'zzz')), []);
});

test('filtering ignores upper and lower case, and matches the name only', () => {
  assert.deepEqual(names(filterCommands(LIST, 'MOD')), ['Model']);
  assert.deepEqual(names(filterCommands(LIST, 'CLE')), ['clear']);
  assert.deepEqual(names(filterCommands(LIST, 'focus')), [], 'not the hint');
  assert.deepEqual(names(filterCommands(LIST, 'a')).includes('context'), false, 'not the description');
});

test('the server\'s list is taken as it comes: a leading slash dropped, broken entries passed over', () => {
  const list = normalizeCommands([
    { name: '/compact', description: 'x', hint: 'y' },
    { name: 'compact', description: 'twice' },
    { name: '', description: 'no name' },
    { name: 'two words' },
    { description: 'nothing' },
    null,
    'text',
    { name: 'plan', description: 42, hint: null, extra: { unknown: true } },
  ]);
  assert.deepEqual(list, [
    { name: 'compact', description: 'x', hint: 'y' },
    { name: 'plan', description: '', hint: '' },
  ]);
  assert.deepEqual(normalizeCommands(undefined), []);
  assert.deepEqual(normalizeCommands({ name: 'x' }), []);
});

test('choosing writes "/name " and the arrows go around the ends', () => {
  assert.equal(completion('compact'), '/compact ');
  assert.equal(paletteQuery(completion('compact')), null, 'which closes the palette');
  assert.equal(moveIndex(0, 1, 3), 1);
  assert.equal(moveIndex(2, 1, 3), 0);
  assert.equal(moveIndex(0, -1, 3), 2);
  assert.equal(moveIndex(-1, 1, 3), 0);
  assert.equal(moveIndex(0, 1, 0), -1);
});

test('the palette asks again at once when it has no list, after a minute when it has one', () => {
  const minute = 60000;
  const at = 1000000;
  const listed = { state: 'ready', commands: LIST, at: at };
  assert.equal(commandsWanted(undefined, at, minute), true, 'never asked');
  assert.equal(commandsWanted(listed, at + 5000, minute), false, 'a list it has is good for a minute');
  assert.equal(commandsWanted(listed, at + minute, minute), true);


  assert.equal(commandsWanted({ state: 'ready', commands: [], at: at }, at + 5000, minute), true);
  assert.equal(commandsWanted({ state: 'away', commands: [], at: at }, at + 5000, minute), true, 'the Bot may be back');
  assert.equal(commandsWanted({ state: 'away', commands: LIST, at: at }, at + 5000, minute), true);
  assert.equal(commandsWanted({ state: 'failed', commands: [], at: at }, at + 5000, minute), true);
});
