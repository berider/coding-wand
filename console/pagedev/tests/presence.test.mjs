

import test from 'node:test';
import assert from 'node:assert/strict';
import { botIsAway, storedAwayId } from '../../zcb_console/static/js/presence.js';

test('away only when the service says so', () => {
  assert.equal(botIsAway({ bot: { connected: false } }), true, 'GET /c/me');
  assert.equal(botIsAway({ bot: { connected: true } }), false);
  assert.equal(botIsAway({ connected: false }), true, 'the bot event');
  assert.equal(botIsAway({ connected: true }), false);

  assert.equal(botIsAway({ user: { id: 1 } }), false);
  assert.equal(botIsAway({ bot: null }), false);
  assert.equal(botIsAway({ bot: { connected: 0 } }), false);
  assert.equal(botIsAway(null), false);
  assert.equal(botIsAway(undefined), false);
  assert.equal(botIsAway('no'), false);
});

test('an answer says which message was stored while the Bot was away', () => {
  assert.equal(storedAwayId({ id: 7, bot_away: true }), 7);
  assert.equal(storedAwayId({ id: 7 }), null);
  assert.equal(storedAwayId({ id: 7, bot_away: false }), null);
  assert.equal(storedAwayId({ id: 7, bot_away: 'yes' }), null);
  assert.equal(storedAwayId({ bot_away: true }), null, 'no id');
  assert.equal(storedAwayId(null), null);
});
