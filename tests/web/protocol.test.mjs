/* Following the feed: nothing is live without an unbroken, recent one. */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { GAP_MS, steadyClock } from '../../gateway/src/camp_tender/web/clock.mjs';
import { Feed, ProtocolError } from '../../gateway/src/camp_tender/web/protocol.mjs';
import { CONTROLS, delta, heartbeat, hello, liveFeed, record, snapshot } from './coach.mjs';

const tank = (value) => record('tank.fresh', value);

test('a delta changes only what it names', () => {
  const feed = liveFeed();
  feed.receive(delta(10, [tank(42)]), 100);
  assert.equal(feed.records.get('tank.fresh').value, 42);
  assert.equal(feed.records.get('tank.black').value, 20);
  assert.equal(feed.revision, 11);
});

test('a gap, a repeat or a surprise is refused and never patched over', () => {
  const wrong = {
    'a gap': delta(11, []),
    'a repeat': delta(9, []),
    'a delta that goes nowhere': { ...delta(10, []), revision: 10 },
    'a heartbeat that saw more than we did': heartbeat(11),
    'a heartbeat from another boot': heartbeat(10, { boot_id: 'boot-2' }),
    'a snapshot that nothing announced': snapshot([], { revision: 11 }),
    'a second hello': hello(),
    'an unknown message': { type: 'command' },
    'no type': {},
    'not an object': null,
    'a record without a name': delta(10, [{ quality: 'valid', value: 1 }]),
  };
  for (const [what, message] of Object.entries(wrong)) {
    assert.throws(() => liveFeed().receive(message, 1), ProtocolError, what);
  }
});

test('nothing counts before hello and a snapshot of the same boot', () => {
  const feed = new Feed();
  feed.opening(0);
  assert.throws(() => feed.receive(snapshot(), 0), ProtocolError);
  feed.receive(hello(), 0);
  assert.equal(feed.linkState(0), 'stale');
  assert.throws(() => feed.receive(delta(10, []), 0), ProtocolError);
  assert.throws(() => feed.receive(snapshot([], { boot_id: 'boot-2' }), 0), ProtocolError);
  feed.receive(snapshot(), 0);
  assert.equal(feed.linkState(0), 'live');
});

test('after resync only the new snapshot counts', () => {
  const feed = liveFeed();
  feed.receive({ type: 'resync', reason: 'overflow' }, 10);
  assert.notEqual(feed.linkState(10), 'live');
  assert.throws(() => feed.receive(delta(10, []), 10), ProtocolError);
  assert.throws(() => feed.receive(snapshot([], { revision: 9 }), 10), ProtocolError);
  feed.receive(snapshot([tank(5)], { revision: 40 }), 20);
  assert.equal(feed.linkState(20), 'live');
  assert.equal(feed.records.size, 1, 'a record that is gone must not linger');
});

test('the link is live, then stale after 3 s, then disconnected after 10 s', () => {
  const feed = liveFeed();
  assert.equal(feed.linkState(3000), 'live');
  assert.equal(feed.linkState(3001), 'stale');
  assert.equal(feed.linkState(10000), 'stale');
  assert.equal(feed.linkState(10001), 'disconnected');
  feed.receive(heartbeat(10), 12000);
  assert.equal(feed.linkState(12000), 'live');
});

test('the gateway sets the limits, and nonsense falls back to the defaults', () => {
  const feed = liveFeed({}, { stale_after_ms: 500, disconnected_after_ms: 'never' });
  assert.equal(feed.linkState(501), 'stale');
  assert.equal(feed.linkState(10001), 'disconnected');
});

test('a closed connection is not live, however recent its last message', () => {
  const feed = liveFeed();
  feed.closed();
  assert.equal(feed.linkState(1), 'stale');
  feed.opening(2);
  feed.receive(hello({ boot_id: 'boot-2' }), 3);
  assert.equal(feed.linkState(3), 'stale', 'hello alone brings no readings');
});

test('controls come from the last message, and a missing key means none', () => {
  const feed = liveFeed({}, CONTROLS);
  assert.deepEqual(Object.keys(feed.controls), ['light.interior']);
  assert.equal(feed.commandsAvailable, true);
  feed.receive(heartbeat(10), 1);
  assert.deepEqual(feed.controls, {});
  assert.equal(feed.commandsAvailable, false);
  feed.receive({ ...heartbeat(10), commands_inhibited: undefined }, 2);
  assert.equal(feed.commandsInhibited, true, 'not knowing counts as inhibited');
});

test('the clock counts time asleep, and never runs back with the wall clock', () => {
  let mono = 0;
  let wall = 1_000_000;
  const clock = steadyClock(() => mono, () => wall);
  mono += 1000; wall += 1000;
  assert.equal(clock(), 1000);
  mono += 5; wall += 3_600_000; // asleep for an hour
  assert.ok(clock() >= 3_600_000);
  const before = clock();
  mono += 10; wall -= 7_200_000;
  assert.equal(clock(), before + 10);
  mono += 10; wall += GAP_MS; // a small correction is not sleep
  assert.equal(clock(), before + 20);
});

test('only an explicit flag says that the data is pretend, and it follows the gateway', () => {
  assert.equal(liveFeed().mock, false);
  assert.equal(liveFeed({}, { mock: 'no' }).mock, false);
  const feed = liveFeed({}, { mock: true });
  assert.equal(feed.mock, true);
  feed.receive(heartbeat(10, { mock: false }), 0);
  assert.equal(feed.mock, false);
});
