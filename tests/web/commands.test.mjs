/* Light requests: one tap, one attempt, and only telemetry confirms. */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  Commands, controlFor, flightText, uuid4,
} from '../../gateway/src/camp_tender/web/commands.mjs';
import { CONTROLS, delta, heartbeat, liveFeed, record } from './coach.mjs';

const LIGHT = 'light.interior';
const TICKET = {
  status: 201,
  body: { ticket: 't-1', boot_nonce: 'n-1', connection_epoch: 1, inventory_epoch: 7 },
};
const SENT = { status: 202, body: { status: 'transmitted' } };
const settle = () => new Promise((resolve) => { setImmediate(resolve); });

/** A light that is off and may be controlled, and a gateway that gives the listed answers. */
function rig(answers = []) {
  const feed = liveFeed({ [LIGHT]: record(LIGHT, false) }, CONTROLS);
  const calls = [];
  const state = { now: 0, unauthorized: 0 };
  const commands = new Commands({
    feed,
    clock: () => state.now,
    unauthorized: () => { state.unauthorized += 1; },
    post: (path, body, signal) => {
      calls.push({ path, body, signal });
      const answer = answers.shift() ?? new Promise(() => {});
      return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer);
    },
  });
  const report = (value) => {
    feed.receive(delta(feed.revision, [record(LIGHT, value)]), state.now);
    commands.tick();
  };
  const beat = (extra = {}) =>
    feed.receive(heartbeat(feed.revision, { ...CONTROLS, ...extra }), state.now);
  const phase = () => commands.flight(LIGHT)?.phase;
  return { feed, commands, calls, state, report, beat, phase };
}

/* ---- which controls exist, and when they work ---- */

test('a control exists only for a light that the gateway lists', () => {
  assert.equal(controlFor(liveFeed(), LIGHT, 0), null, 'no keys, no control');
  const both = { actions: ['turn_on', 'turn_off'] };
  const pump = liveFeed({ 'water.pump': record('water.pump', true) },
    { ...CONTROLS, controls: { 'water.pump': both } });
  assert.equal(controlFor(pump, 'water.pump', 0), null, 'not a light, whatever the gateway says');
  for (const listed of [null, {}, { actions: 'turn_on' }, { actions: ['set_brightness'] }]) {
    const feed = liveFeed({}, { ...CONTROLS, controls: { [LIGHT]: listed } });
    assert.equal(controlFor(feed, LIGHT, 0), null);
  }
});

test('a control offers the opposite of what the light reports', () => {
  const offered = (value) =>
    controlFor(liveFeed({ [LIGHT]: record(LIGHT, value) }, CONTROLS), LIGHT, 0).action;
  assert.equal(offered(false), 'turn_on');
  assert.equal(offered(true), 'turn_off');
});

test('each reason to block a control blocks it alone', () => {
  const blocked = (light, extra = {}, now = 0) => {
    const control = controlFor(liveFeed({ [LIGHT]: light }, { ...CONTROLS, ...extra }), LIGHT, now);
    assert.equal(control.action, null);
    return control.reason;
  };
  const on = record(LIGHT, true);
  assert.match(blocked(on, { commands_available: false }), /cannot send/);
  assert.match(blocked(on, { commands_available: undefined }), /cannot send/);
  assert.match(blocked(on, { commands_inhibited: true }), /commands turned off/);
  assert.match(blocked(on, {}, 3001), /not live/);
  assert.match(blocked({ ...on, quality: 'stale' }), /no fresh reading/);
  assert.match(blocked(record(LIGHT, null)), /no fresh reading/);
  assert.match(blocked(null), /no fresh reading/);
  const candidates = [{ source: 'ids_can', value: true }, { source: 'ble', value: false }];
  assert.match(blocked({ ...on, quality: 'conflict', candidates }), /disagree/);
  const onlyOn = { controls: { [LIGHT]: { actions: ['turn_on'] } } };
  assert.match(blocked(on, onlyOn), /turned off from here/);
});

/* ---- one request ---- */

test('ticket, then command, with what the user saw', async () => {
  const { commands, calls, phase } = rig([TICKET, SENT]);
  const asked = commands.request(LIGHT, 'turn_on');
  assert.equal(phase(), 'requested');
  await asked;
  assert.equal(phase(), 'sent');
  assert.deepEqual(calls.map((c) => c.path), ['/api/v1/command-tickets', '/api/v1/commands']);
  const { request_id: id, ...rest } = calls[1].body;
  assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.deepEqual(rest, {
    ticket: 't-1', boot_nonce: 'n-1', connection_epoch: 1, inventory_epoch: 7,
    logical_device_id: LIGHT, action: 'turn_on',
  });
});

test('the epochs are those of the view that was tapped, not of the ticket', async () => {
  const moved = { status: 201, body: { ...TICKET.body, inventory_epoch: 8 } };
  const { commands, calls } = rig([moved, SENT]);
  await commands.request(LIGHT, 'turn_on');
  assert.equal(calls[1].body.inventory_epoch, 7, 'so the gateway sees that the bus has changed');
});

test('the epochs are from before the ticket was asked for, even if the view has moved since', async () => {
  const { commands, calls, feed } = rig([]);
  let give;
  const plain = commands.post;
  commands.post = (path, body, signal) => {
    if (calls.length) return plain(path, body, signal);
    plain(path, body, signal);
    return new Promise((resolve) => { give = resolve; });
  };
  commands.request(LIGHT, 'turn_on');
  feed.receive(delta(feed.revision, [], { inventory_epoch: 8 }), 0);
  give(TICKET);
  await settle();
  assert.equal(calls[1].body.inventory_epoch, 7, 'the gateway must see that the bus changed');
});

test('only telemetry confirms', async () => {
  const { commands, report, phase, state, feed } = rig([TICKET, SENT]);
  await commands.request(LIGHT, 'turn_on');
  assert.equal(feed.records.get(LIGHT).value, false, 'asking changes nothing on screen');
  state.now = 1000;
  report(false);
  assert.equal(phase(), 'sent');
  report(true);
  assert.equal(phase(), 'confirmed');
  assert.match(flightText(commands.flight(LIGHT)), /^Confirmed/);
});

test('a requested value in the record is not a confirmation', async () => {
  const { commands, feed, phase } = rig([TICKET, SENT]);
  await commands.request(LIGHT, 'turn_on');
  const pending = record(LIGHT, false, { requested_value: true, pending_command_id: 'x' });
  feed.receive(delta(feed.revision, [pending]), 10);
  commands.tick();
  assert.equal(phase(), 'sent');
});

test('after 10 s without telemetry it is not confirmed, and nothing is sent again', async () => {
  const { commands, calls, beat, phase, state, feed } = rig([TICKET, SENT, TICKET, SENT]);
  await commands.request(LIGHT, 'turn_on');
  state.now = 9999;
  beat();
  commands.tick();
  assert.equal(phase(), 'sent');
  state.now = 10000;
  commands.tick();
  assert.equal(phase(), 'not_confirmed');
  assert.equal(feed.records.get(LIGHT).value, false);
  await settle();
  assert.equal(calls.length, 2);
});

test('a double tap is one request', async () => {
  const { commands, calls } = rig([TICKET, SENT]);
  const first = commands.request(LIGHT, 'turn_on');
  commands.request(LIGHT, 'turn_on');
  commands.request(LIGHT, 'turn_off');
  await first;
  await commands.request(LIGHT, 'turn_on');
  assert.equal(calls.length, 2, 'one ticket and one command');
});

test('a blocked control sends nothing, whatever the page asks', async () => {
  const { commands, calls, beat } = rig([TICKET, SENT]);
  beat({ commands_inhibited: true });
  await commands.request(LIGHT, 'turn_on');
  await commands.request('water.pump', 'turn_on');
  assert.equal(calls.length, 0);
});

/* ---- answers other than yes ---- */

test('a refusal says that nothing was sent, and why', async () => {
  const no = { status: 409, body: { reason: 'node_stale' } };
  const nobody = { status: 503, body: { reason: 'no_transmitter' } };
  for (const answers of [[no], [TICKET, no], [TICKET, nobody]]) {
    const { commands, phase } = rig(answers);
    await commands.request(LIGHT, 'turn_on');
    assert.equal(phase(), 'refused');
    assert.match(flightText(commands.flight(LIGHT)), /^Not sent: (the light|the gateway) /);
    assert.equal(commands.busy(LIGHT), false);
  }
});

test('whatever leaves the outcome open says unknown, and does not try again', async () => {
  const open = [
    { status: 504, body: { reason: 'outcome_unknown' } },
    { status: 504, body: { reason: 'timeout' } },
    { status: 502, body: null },
    { status: 500, body: null },
    { status: 200, body: {} },
    new Error('network'),
  ];
  for (const answer of open) {
    const { commands, calls, phase, report, state } = rig([TICKET, answer, TICKET, SENT]);
    await commands.request(LIGHT, 'turn_on');
    assert.equal(phase(), 'unknown', String(answer.status));
    assert.match(flightText(commands.flight(LIGHT)), /^Outcome unknown/);
    await commands.request(LIGHT, 'turn_on');
    assert.equal(calls.length, 2, 'a tap waits until telemetry has had its chance');
    state.now = 500;
    report(true);
    assert.equal(phase(), 'confirmed');
  }
});

test('an unknown outcome stays unknown when nothing settles it', async () => {
  const { commands, phase, state } = rig([TICKET, new Error('network')]);
  await commands.request(LIGHT, 'turn_on');
  state.now = 10000;
  commands.tick();
  assert.equal(phase(), 'unknown');
  assert.equal(commands.busy(LIGHT), false);
});

test('a gateway that never answers does not hold the button for ever', async () => {
  const before = rig([]);
  before.commands.request(LIGHT, 'turn_on');
  before.state.now = 10000;
  before.commands.tick();
  assert.equal(before.phase(), 'refused', 'only a ticket was asked for');
  const after = rig([TICKET]);
  after.commands.request(LIGHT, 'turn_on');
  await settle();
  after.state.now = 10000;
  after.commands.tick();
  assert.equal(after.phase(), 'unknown');
  assert.equal(after.calls[1].signal.aborted, true);
});

test('a 401 ends the session', async () => {
  const { commands, state } = rig([{ status: 401, body: { reason: 'unauthorized' } }]);
  await commands.request(LIGHT, 'turn_on');
  assert.equal(state.unauthorized, 1);
});

/* ---- nothing in flight survives a break ---- */

/** Asks, lets ``happen`` run while the ticket is on its way, then delivers the ticket. */
async function interrupted(happen) {
  let deliver;
  const r = rig([new Promise((resolve) => { deliver = resolve; }), SENT]);
  const asked = r.commands.request(LIGHT, 'turn_on');
  happen(r);
  deliver(TICKET);
  await asked;
  return r;
}

test('a break between ticket and command sends nothing', async () => {
  const breaks = {
    'the link was lost': (r) => r.commands.drop(),
    'the light was switched at the wall': (r) => r.report(true),
    'the gateway restarted': (r) => { r.feed.bootId = 'boot-2'; },
    'commands were inhibited': (r) => r.beat({ commands_inhibited: true }),
    'the link went quiet': (r) => { r.state.now = 3001; },
  };
  for (const [what, happen] of Object.entries(breaks)) {
    const r = await interrupted(happen);
    assert.equal(r.calls.length, 1, what);
    assert.equal(r.phase(), 'refused', what);
  }
});

test('losing the link after the command leaves it unknown for good', async () => {
  const { commands, calls, phase, report } = rig([TICKET, SENT]);
  await commands.request(LIGHT, 'turn_on');
  commands.drop();
  assert.equal(phase(), 'dropped');
  report(true); // whoever did this, it is not a confirmation any more
  assert.equal(phase(), 'dropped');
  assert.equal(calls.length, 2);
  assert.match(flightText(commands.flight(LIGHT)), /^Outcome unknown/);
});

test('losing the link takes the request back', async () => {
  const { commands, calls } = rig([TICKET]);
  commands.request(LIGHT, 'turn_on');
  await settle();
  assert.equal(calls[1].signal.aborted, false);
  commands.drop();
  assert.equal(calls[1].signal.aborted, true, 'so that the gateway revokes what it has not sent');
});

test('a stale reading confirms nothing', async () => {
  const { commands, feed, phase } = rig([TICKET, SENT]);
  await commands.request(LIGHT, 'turn_on');
  feed.receive(delta(feed.revision, [record(LIGHT, true, { quality: 'stale' })]), 0);
  commands.tick();
  assert.equal(phase(), 'sent');
});

test('version 4 UUIDs need no secure context', () => {
  assert.equal(uuid4((bytes) => bytes.fill(0xff)), 'ffffffff-ffff-4fff-bfff-ffffffffffff');
  assert.equal(uuid4((bytes) => bytes.fill(0)), '00000000-0000-4000-8000-000000000000');
  assert.notEqual(uuid4(), uuid4());
});
