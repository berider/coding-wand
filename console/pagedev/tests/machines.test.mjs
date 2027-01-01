


import test from 'node:test';
import assert from 'node:assert/strict';
import {
  HUB, readMachines, machinesOfMe, withPresence, withAway, knowsMachine, machineOf, findMachine, several, isAway, isRemoved,
  goneState, usable, firstChoice, isDrivePath, joinDir, parentDir,
} from '../../zcb_console/static/js/machines.js';

const THREE = [
  { id: 1, name: '本机', connected: true, removed: false },
  { id: 2, name: '家里的电脑', connected: false, removed: false },
  { id: 3, name: '公司电脑', connected: true, removed: false },
  { id: 4, name: '旧笔记本', connected: false, removed: true },
];

test('the list of GET /c/me and of the machines event, read as the service gives it', () => {
  assert.deepEqual(readMachines(THREE), THREE);

  assert.deepEqual(readMachines([{ id: 2, name: 'a' }, { id: 2, name: 'b' }, { name: 'c' }, null, { id: 0 }, { id: 'x' },
    { id: 5, name: 7, connected: 0, removed: 'yes' }]),
  [{ id: 2, name: 'a', connected: true, removed: false }, { id: 5, name: '', connected: true, removed: false }]);
  assert.equal(readMachines(undefined), null, 'an older service');
  assert.equal(readMachines({}), null);
});

test('a service that names no machines: machine 1 alone, its presence from `bot`', () => {
  assert.deepEqual(machinesOfMe({ bot: { connected: false } }), [{ id: HUB, name: '', connected: false, removed: false }]);
  assert.deepEqual(machinesOfMe({ bot: { connected: true } }), [{ id: 1, name: '', connected: true, removed: false }]);
  assert.deepEqual(machinesOfMe({}), [{ id: 1, name: '', connected: true, removed: false }], 'not said: not away');
  assert.equal(several(machinesOfMe({})), false);

  assert.equal(machinesOfMe({ bot: { connected: true }, machines: THREE }).length, 4);
  assert.equal(several(machinesOfMe({ machines: [THREE[1]] })), false, 'one machine, not machine 1');
});

test('the bot event changes the presence of its machine; without a machine it is machine 1', () => {
  const after = withPresence(THREE, { machine: 2, connected: true });
  assert.equal(isAway(after, 2), false);
  assert.equal(isAway(THREE, 2), true, 'the list given is not changed');
  assert.equal(isAway(withPresence(THREE, { connected: false }), 1), true, 'an older service: machine 1');
  assert.deepEqual(withPresence(THREE, { machine: 9, connected: false }), THREE, 'a machine the list does not have');
  assert.deepEqual(withPresence(THREE, { machine: 1 }), THREE, 'no connected: nothing');
  assert.equal(isAway(withAway(THREE, 3), 3), true);

  assert.equal(isAway(THREE, 4), false);
  assert.equal(isRemoved(THREE, 4), true);
  assert.equal(isRemoved(THREE, 2), false);
  assert.equal(isRemoved(THREE, 9), false);
});

test('how a conversation\'s machine is not there, for the marks in the list and the header', () => {
  assert.equal(goneState(THREE, 1), '');
  assert.equal(goneState(THREE, 2), 'away');
  assert.equal(goneState(THREE, 4), 'removed');
  assert.equal(goneState(THREE, 9), '', 'a machine the list does not have: nothing is claimed');
  assert.equal(goneState(withAway(THREE, 4), 4), 'removed', 'removed wins');
});

test('a bot event for a machine the list does not have is one to ask GET /c/me about', () => {
  assert.equal(knowsMachine(THREE, { machine: 2, connected: true }), true);
  assert.equal(knowsMachine(THREE, { machine: 9, connected: true }), false, 'given since the page asked');
  assert.equal(knowsMachine(THREE, { connected: false }), true, 'an older service: machine 1');
  assert.equal(knowsMachine([THREE[1]], { machine: 1, connected: false }), true, "machine 1's goes to everybody");
  assert.equal(knowsMachine(THREE, { machine: 'x', connected: true }), true, 'nonsense: nothing to ask');
  assert.equal(knowsMachine(THREE, null), true);
});

test('the machine of a conversation; one without a field is machine 1', () => {
  assert.equal(machineOf({ id: 5, machine: 3 }), 3);
  assert.equal(machineOf({ id: 5 }), HUB);
  assert.equal(machineOf({ id: 5, machine: '3' }), HUB);
  assert.equal(machineOf(null), HUB);
  assert.equal(findMachine(THREE, 3).name, '公司电脑');
  assert.equal(findMachine(THREE, 8), null);
});

test('the form offers the machines not removed, the one used last first', () => {
  assert.deepEqual(usable(THREE).map((m) => m.id), [1, 2, 3]);
  assert.equal(firstChoice(THREE, 3), 3);
  assert.equal(firstChoice(THREE, 4), 1, 'removed since');
  assert.equal(firstChoice(THREE, null), 1);
  assert.equal(firstChoice([THREE[3]], 4), null);
  assert.equal(several(THREE), true);
});

test('directories: a windows machine writes drive paths with "\\"; the rest are posix', () => {
  assert.equal(isDrivePath('C:\\Work'), true);
  assert.equal(isDrivePath('d:/work'), true);
  assert.equal(isDrivePath('C:'), true);
  assert.equal(isDrivePath('/srv/projects'), false);
  assert.equal(isDrivePath('relative\\dir'), false);
  assert.equal(joinDir('C:\\Work', 'billing'), 'C:\\Work\\billing');
  assert.equal(joinDir('C:\\', 'Work'), 'C:\\Work');
  assert.equal(joinDir('/srv/projects', 'demo'), '/srv/projects/demo');
  assert.equal(joinDir('/', 'srv'), '/srv');
  assert.equal(parentDir('C:\\Work\\billing'), 'C:\\Work');
  assert.equal(parentDir('C:\\Work'), 'C:\\');
  assert.equal(parentDir('C:\\'), 'C:\\');
  assert.equal(parentDir('/srv/projects/demo'), '/srv/projects');
  assert.equal(parentDir('/srv'), '/');
});
