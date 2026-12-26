/* What may be shown as a value, and why a value is missing. */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { duration, number } from '../../gateway/src/camp_tender/web/format.mjs';
import {
  reading, shoreTotal, whyMissing,
} from '../../gateway/src/camp_tender/web/readings.mjs';
import { SILENT, WORKING, delta, heartbeat, liveFeed, record } from './coach.mjs';

const WAITING = { connected: true, quality: null };

test('age grows from when the message came', () => {
  const l1 = record('shore.l1.power', 600, { source: 'watchdog', age_ms: 700 });
  const feed = liveFeed({ 'shore.l1.power': l1 });
  assert.equal(reading(feed, 'shore.l1.power', 0).age, 700);
  assert.equal(reading(feed, 'shore.l1.power', 2000).age, 2700);
});

test('a vouched reading is good and has no age', () => {
  const r = reading(liveFeed(), 'tank.fresh', 500);
  assert.deepEqual([r.state, r.value, r.age, r.vouched], ['valid', 80, null, true]);
  // Even if an age came along by mistake.
  const odd = liveFeed({ 'tank.fresh': record('tank.fresh', 80, { vouched: true, age_ms: 5 }) });
  assert.equal(reading(odd, 'tank.fresh', 0).age, null);
});

test('missing is never 0', () => {
  const absent = reading(liveFeed({ 'tank.fresh': null }), 'tank.fresh', 0);
  assert.deepEqual([absent.state, absent.value], ['absent', null]);
  for (const bad of [
    record('tank.fresh', null),
    record('tank.fresh', null, { quality: 'valid' }),
    record('tank.fresh', 0, { quality: 'unavailable' }),
    record('tank.fresh', 55, { quality: 'some new quality' }),
    record('tank.fresh', '55'),
    record('tank.fresh', false),
  ]) {
    const r = reading(liveFeed({ 'tank.fresh': bad }), 'tank.fresh', 0);
    assert.deepEqual([r.state, r.value], ['unavailable', null], JSON.stringify(bad));
  }
  const empty = liveFeed({ 'tank.fresh': record('tank.fresh', 0) });
  assert.equal(reading(empty, 'tank.fresh', 0).value, 0, 'a real 0 is a reading');
});

test('a conflict has two readings and no value', () => {
  const candidates = [{ source: 'ids_can', value: 80 }, { source: 'ble', value: 20 }];
  const conflict = record('tank.fresh', 80, { quality: 'conflict', candidates });
  const r = reading(liveFeed({ 'tank.fresh': conflict }), 'tank.fresh', 0);
  assert.deepEqual([r.state, r.value, r.candidates], ['conflict', null, candidates]);
  const half = { ...conflict, candidates: candidates.slice(1) };
  assert.equal(reading(liveFeed({ 'tank.fresh': half }), 'tank.fresh', 0).state, 'unavailable');
});

test('no reading is valid while the link is not live', () => {
  const feed = liveFeed();
  for (const id of feed.records.keys()) assert.equal(reading(feed, id, 0).state, 'valid', id);
  for (const id of feed.records.keys()) {
    const r = reading(feed, id, 3001);
    assert.deepEqual([r.state, r.lastKnown], ['stale', true], id);
  }
  feed.closed();
  for (const id of feed.records.keys()) assert.equal(reading(feed, id, 1).state, 'stale', id);
});

test('the shore total needs both legs valid, now', () => {
  assert.equal(shoreTotal(liveFeed(), 0), 840);
  assert.equal(shoreTotal(liveFeed(), 3001), null);
  const leg = (value, extra) => record('shore.l2.power', value, { source: 'watchdog', ...extra });
  assert.equal(shoreTotal(liveFeed({ 'shore.l2.power': leg(0) }), 0), 600, 'a real 0 counts');
  for (const bad of [null, leg(null), leg(240, { quality: 'stale' }), leg(240, { quality: 'conflict' })]) {
    assert.equal(shoreTotal(liveFeed({ 'shore.l2.power': bad }), 0), null, JSON.stringify(bad));
  }
});

test('why a value is missing', () => {
  const lost = (id, options) =>
    whyMissing(liveFeed({ [id]: record(id, null, { source: 'ids_can' }) }, options), id);
  // Its source works. A tank must report; a light may never have.
  assert.equal(lost('tank.fresh'), 'failed');
  assert.equal(lost('light.interior'), 'later');
  assert.equal(lost('light.interior', { seen: [['light.interior', 'ble']] }), 'failed');
  // Its source does not.
  for (const ble of [SILENT, WAITING, { connected: false, quality: null }]) {
    assert.equal(lost('tank.fresh', { sources: { ble } }), 'source');
  }
  // One working source is enough to say that the tank could have come.
  const half = { ids_can: WORKING, ble: SILENT };
  assert.equal(lost('tank.fresh', { sources: half }), 'failed');
  // Unless the tank is known to come from the other one. Its silence then explains the tank.
  assert.equal(lost('tank.fresh', { sources: half, seen: [['tank.fresh', 'ble']] }), 'source');
  assert.equal(lost('tank.fresh', { sources: half, seen: [['tank.fresh', 'ids_can']] }), 'failed');
  // The coach bus is connected and decodes nothing yet: it provides nothing, and is no fault.
  assert.equal(lost('tank.fresh', { sources: { ids_can: WAITING, ble: SILENT } }), 'source');
  assert.equal(whyMissing(liveFeed({ 'solar.power': null }), 'solar.power'), 'later');
  // Its source is not even listed any more, but this browser saw the reading.
  const absent = liveFeed({ 'gx.battery.soc': record('gx.battery.soc', null, { source: 'gx' }) },
    { seen: [['gx.battery.soc', 'gx']] });
  delete absent.sources.gx;
  assert.equal(whyMissing(absent, 'gx.battery.soc'), 'failed');
});

test('a field that drops out waits for the health of its source, then counts', () => {
  const feed = liveFeed();
  feed.receive(delta(10, [record('light.interior', null)]), 500);
  assert.equal(whyMissing(feed, 'light.interior'), 'checking');
  feed.receive(heartbeat(11), 900);
  assert.equal(whyMissing(feed, 'light.interior'), 'failed');
  feed.receive(delta(11, [record('light.interior', null)]), 1500);
  assert.equal(whyMissing(feed, 'light.interior'), 'failed', 'still nothing is not a new change');
});

test('numbers and ages as text', () => {
  assert.equal(number(1234.56, 1), '1,234.6');
  assert.equal(number(-5), '\u22125');
  assert.equal(number(-0.2), '0');
  assert.deepEqual([999, 119999, 120000, 7200000].map(duration), ['0 s', '119 s', '2 min', '2 h']);
});
