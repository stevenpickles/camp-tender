/* The connection: where the token goes, when to start over, and when to stop. */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { Link, backoff } from '../../gateway/src/camp_tender/web/link.mjs';
import { Feed } from '../../gateway/src/camp_tender/web/protocol.mjs';
import { TokenStore } from '../../gateway/src/camp_tender/web/token.mjs';
import { delta, heartbeat, hello, snapshot } from './coach.mjs';

const TOKEN = 'k7Qm2vXz9LrT4wBn8sYc1dFg';

function rig() {
  const sockets = [];
  const timers = [];
  const state = { now: 0, lost: 0, unauthorized: 0 };
  const feed = new Feed();
  const link = new Link({
    url: 'ws://coach/api/v1/ws',
    token: TOKEN,
    feed,
    clock: () => state.now,
    random: () => 1,
    open: (url) => {
      const socket = { url, sent: [], closed: false };
      socket.send = (text) => socket.sent.push(text);
      socket.close = () => { socket.closed = true; };
      sockets.push(socket);
      return socket;
    },
    later: (fn, ms) => {
      const timer = { fn, ms, cancelled: false };
      timers.push(timer);
      return () => { timer.cancelled = true; };
    },
    received: () => {},
    lost: () => { state.lost += 1; },
    unauthorized: () => { state.unauthorized += 1; },
  });
  const say = (message) => {
    const data = typeof message === 'string' ? message : JSON.stringify(message);
    sockets.at(-1).onmessage({ data });
  };
  const greet = () => {
    sockets.at(-1).onopen();
    say(hello());
    say(snapshot());
  };
  const connect = () => {
    link.start();
    greet();
  };
  return { link, feed, sockets, timers, state, say, greet, connect };
}

test('the token goes in the first message and never in the URL', () => {
  const { link, sockets } = rig();
  link.start();
  sockets[0].onopen();
  assert.deepEqual(sockets[0].sent.map((text) => JSON.parse(text)), [{ type: 'auth', token: TOKEN }]);
  assert.ok(!sockets[0].url.includes(TOKEN));
});

test('a gap or nonsense starts over at once, and the old socket is ignored', () => {
  for (const bad of [delta(99, []), 'not json', '[]']) {
    const r = rig();
    r.connect();
    assert.equal(r.feed.linkState(0), 'live');
    const old = r.sockets[0];
    r.say(bad);
    assert.equal(old.closed, true);
    assert.notEqual(r.feed.linkState(0), 'live');
    assert.equal(r.state.lost, 1);
    r.timers[0].fn();
    assert.equal(r.sockets.length, 2);
    old.onmessage({ data: JSON.stringify(hello()) });
    assert.equal(r.feed.phase, 'hello', 'a late message from the old socket changes nothing');
  }
});

test('a silent connection is given up after 10 s', () => {
  const r = rig();
  r.connect();
  r.state.now = 10000;
  r.link.check();
  assert.equal(r.sockets[0].closed, false);
  r.state.now = 10001;
  r.link.check();
  assert.equal(r.sockets[0].closed, true);
  assert.equal(r.timers.length, 1);
});

test('messages from before a sleep are not taken for news', () => {
  const r = rig();
  r.connect();
  r.state.now = 3_600_000;
  r.say(heartbeat(10));
  assert.equal(r.feed.linkState(r.state.now), 'disconnected');
  assert.equal(r.sockets[0].closed, true);
});

test('4401 ends the session instead of trying again', () => {
  const r = rig();
  r.link.start();
  r.sockets[0].onclose({ code: 4401 });
  assert.deepEqual([r.state.unauthorized, r.timers.length], [1, 0]);
});

test('it backs off while failing, and starts afresh after a heartbeat', () => {
  const r = rig();
  r.link.start();
  for (let i = 0; i < 8; i += 1) {
    r.sockets.at(-1).onclose({ code: 1006 });
    r.timers.at(-1).fn();
  }
  assert.deepEqual(r.timers.map((timer) => timer.ms),
    [500, 1000, 2000, 4000, 8000, 15000, 15000, 15000]);
  r.greet();
  r.say(heartbeat(10));
  r.sockets.at(-1).onclose({ code: 1006 });
  assert.equal(r.timers.at(-1).ms, 500);
  assert.equal(backoff(0, () => 0), 250);
});

test('stopping leaves no timer and no socket behind', () => {
  const r = rig();
  r.connect();
  r.sockets[0].onclose({ code: 1006 });
  r.link.stop();
  assert.equal(r.timers[0].cancelled, true);
  r.link.hurry();
  assert.equal(r.sockets.length, 1);
});

/* ---- the token ---- */

const memory = () => {
  const items = new Map();
  return {
    items,
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => items.set(key, value),
    removeItem: (key) => items.delete(key),
  };
};

test('the token stays on the device only if asked, and clearing takes it everywhere', () => {
  const [session, device] = [memory(), memory()];
  const store = new TokenStore(session, device);
  store.save('a', false);
  assert.deepEqual([session.items.size, device.items.size], [1, 0]);
  store.save('b', true);
  assert.deepEqual([session.items.size, device.items.size], [0, 1]);
  assert.equal(new TokenStore(session, device).load(), 'b');
  store.clear();
  assert.deepEqual([session.items.size, device.items.size, store.load()], [0, 0, null]);
});

test('a browser without storage still signs in, until the reload', () => {
  const refuse = () => { throw new Error('no storage'); };
  const broken = { getItem: refuse, setItem: refuse, removeItem: refuse };
  for (const store of [new TokenStore(null, null), new TokenStore(broken, broken)]) {
    store.save('a', true);
    assert.equal(store.load(), 'a');
    store.clear();
    assert.equal(store.load(), null);
  }
});
