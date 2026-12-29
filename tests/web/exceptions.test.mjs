/* What raises an exception, what must not, and when "All normal" may be said. */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  announcement, fullestWaste, issues, verdict,
} from '../../gateway/src/camp_tender/web/exceptions.mjs';
import { LIMITS, levelOf } from '../../gateway/src/camp_tender/web/limits.mjs';
import { describe } from '../../gateway/src/camp_tender/web/catalog.mjs';
import { tankStep, valueText } from '../../gateway/src/camp_tender/web/format.mjs';
import { Feed } from '../../gateway/src/camp_tender/web/protocol.mjs';
import { NORMAL, SILENT, WORKING, delta, heartbeat, liveFeed, record } from './coach.mjs';

const keys = (feed, now = 0) => issues(feed, now).map((issue) => issue.key);
const each = (prefix, change) => Object.fromEntries(
  Object.values(NORMAL).filter((r) => r.logical_device_id.startsWith(prefix))
    .map((r) => [r.logical_device_id, change(r)]));
const dead = (prefix) => each(prefix, (r) => ({ ...r, value: null, quality: 'unavailable', age_ms: null }));

test('warning levels', () => {
  const at = (id, ...values) => values.map((value) => levelOf(id, value));
  // The steps that the coach's tanks report. A third may arrive as 33, 33.3 or 34.
  for (const id of ['tank.fresh', 'tank.fuel']) {
    assert.deepEqual(at(id, 100, 67, 66, 40, 34, 33, 5, 0),
      ['ok', 'ok', 'ok', 'ok', 'warn', 'warn', 'warn', 'crit']);
  }
  for (const id of ['tank.grey_1', 'tank.grey_2', 'tank.black']) {
    assert.deepEqual(at(id, 0, 33, 34, 60, 66, 67, 95, 100),
      ['ok', 'ok', 'ok', 'ok', 'warn', 'warn', 'warn', 'crit']);
  }
  assert.deepEqual(at('gx.battery.soc', 20, 19.9, 10, 9.9), ['ok', 'warn', 'warn', 'crit']);
  assert.deepEqual(at('solar.power', 0), ['ok']);
  assert.equal(levelOf('tank.fresh', null), 'ok', 'nothing is not a low level');
  assert.equal(Object.keys(LIMITS).length, 6);
});

test('all normal', () => {
  const feed = liveFeed();
  assert.deepEqual(keys(feed), []);
  assert.equal(verdict(feed, 0).title, 'All normal');
  assert.match(verdict(feed, 0).detail, /13 readings are live\./);
});

test('one dead source is one exception, not seven', () => {
  const feed = liveFeed(dead('shore.'), { sources: { watchdog: SILENT } });
  assert.deepEqual(keys(feed), ['source:watchdog:dead']);
  const [issue] = issues(feed, 0);
  assert.equal(issue.title, 'Shore power: no reading');
  assert.match(issue.detail, /discharging at 640 W/);
});

test('readings that vanish before the next heartbeat do not flash up one by one', () => {
  const feed = liveFeed();
  feed.receive(delta(10, Object.values(dead('shore.'))), 100);
  assert.deepEqual(keys(feed, 100), []);
  assert.notEqual(verdict(feed, 100).severity, 'ok', 'but it is no longer all normal');
  feed.receive(heartbeat(11, { sources: { watchdog: SILENT } }), 1000);
  assert.deepEqual(keys(feed, 1000), ['source:watchdog:dead']);
});

test('a dead source is one exception although another could have given the same fields', () => {
  const bus = record('tank.grey_2', 12, { source: 'ids_can' });
  const feed = liveFeed({ 'tank.grey_2': bus }, { sources: { ids_can: WORKING } });
  const gone = Object.values({ ...dead('tank.'), ...dead('light.') });
  feed.receive(delta(10, gone), 100);
  feed.receive(heartbeat(11, { sources: { ids_can: WORKING, ble: SILENT } }), 1000);
  assert.deepEqual(keys(feed, 1000), ['source:ble:dead']);
});

test('a stale source is one exception with an age', () => {
  const stale = each('shore.', (r) => ({ ...r, quality: 'stale', age_ms: 8000 }));
  const feed = liveFeed(stale, { sources: { watchdog: { connected: true, quality: 'stale' } } });
  assert.deepEqual(keys(feed), ['source:watchdog:stale']);
  assert.match(issues(feed, 1000)[0].detail, /9 s ago/);
});

test('one stale reading from a working source is named', () => {
  const feed = liveFeed(each('gx.battery.soc', (r) => ({ ...r, quality: 'stale', age_ms: 95000 })));
  assert.deepEqual(keys(feed), ['field:gx.battery.soc:stale']);
});

test('a dead tank sensor is an exception, also just after a page reload', () => {
  const feed = liveFeed(dead('tank.fresh')); // a new page: nothing seen before
  assert.deepEqual(keys(feed), ['field:tank.fresh:missing']);
  assert.match(issues(feed, 0)[0].detail, /not an empty tank/);
});

test('what was never available stays calm', () => {
  const never = Object.fromEntries(['light.galley', 'water.pump', 'climate.main.action']
    .map((id) => [id, record(id, null, { source: 'ids_can' })]));
  const feed = liveFeed(never, { sources: { ids_can: { connected: true, quality: null } } });
  assert.deepEqual(keys(feed), []);
  assert.equal(verdict(feed, 0).title, 'All normal');
  assert.match(verdict(feed, 0).detail, /12 readings are live\. 3 not available yet/);
});

test('a source that is switched off has no records, and that is calm too', () => {
  const feed = liveFeed(each('gx.', () => null));
  delete feed.sources.gx;
  assert.deepEqual(keys(feed), []);
  assert.equal(verdict(feed, 0).title, 'All normal');
});

test('a light that worked earlier and stopped is an exception', () => {
  const feed = liveFeed(dead('light.'), { seen: [['light.galley', 'ble']] });
  assert.deepEqual(keys(feed), ['field:light.galley:missing']);
});

test('no readings at all is not all normal', () => {
  const feed = liveFeed(each('', () => null));
  feed.sources = {};
  assert.equal(verdict(feed, 0).title, 'No readings yet');
});

test('a conflict names both readings', () => {
  const candidates = [{ source: 'ids_can', value: 80 }, { source: 'ble', value: 4 }];
  const feed = liveFeed({ 'tank.fresh': record('tank.fresh', 80, { quality: 'conflict', candidates }) });
  const [issue] = issues(feed, 0);
  assert.match(issue.detail, /Coach bus reads 80 %, OneControl reads 4 %/);
  assert.equal(issue.severity, 'crit', 'either of them may be the true one');
});

test('the link comes first, and nothing is all normal without it', () => {
  const feed = liveFeed({ 'tank.fresh': record('tank.fresh', 4) });
  assert.deepEqual(keys(feed, 3001), ['link:stale', 'field:tank.fresh:crit']);
  assert.deepEqual(keys(feed, 10001), ['link:disconnected', 'field:tank.fresh:crit']);
  assert.match(issues(feed, 10001)[1].detail, /^Before the link was lost/);
  assert.equal(verdict(liveFeed(), 3001).title, 'Gateway link is stale');
  assert.equal(verdict(liveFeed(), 10001).title, 'Disconnected from the gateway');
});

test('before the first snapshot it says that it is connecting, then that it cannot', () => {
  const feed = new Feed();
  feed.opening(0);
  assert.equal(verdict(feed, 1000).title, 'Connecting to the gateway');
  assert.equal(verdict(feed, 10001).title, 'Cannot reach the gateway');
});

test('a tank speaks in the steps it knows, and in percent only between them', () => {
  assert.deepEqual([0, 33, 34, 66, 67, 100].map(tankStep), ['Empty', '1/3', '1/3', '2/3', '2/3', 'Full']);
  assert.deepEqual([1, 30, 50, 99].map(tankStep), [null, null, null, null]);
  const says = (id, level) => issues(liveFeed({ [id]: record(id, level) }), 0)
    .map((issue) => `${issue.title}: ${issue.detail}`);
  assert.deepEqual(says('tank.black', 67), ['Black tank getting full: 2/3. Dump soon.']);
  assert.deepEqual(says('tank.black', 100), ['Black tank full: Full. Dump soon.']);
  assert.deepEqual(says('tank.fresh', 33), ['Fresh tank low: 1/3. Refill soon.']);
  assert.deepEqual(says('tank.fresh', 39), ['Fresh tank low: 39 %. Refill soon.']);
  assert.deepEqual(says('tank.fresh', 67), []);
  assert.equal(valueText(describe('gx.battery.soc'), 100), '100 %', 'only a tank has steps');
});

test('critical comes before warning', () => {
  const feed = liveFeed({
    'tank.black': record('tank.black', 96), 'tank.grey_1': record('tank.grey_1', 80),
  });
  assert.deepEqual(keys(feed), ['field:tank.black:crit', 'field:tank.grey_1:warn']);
});

test('a screen reader hears new exceptions, not moving numbers', () => {
  const low = (level) => issues(liveFeed({ 'tank.fresh': record('tank.fresh', level) }), 0);
  const heard = new Set(low(20).map((issue) => issue.key));
  assert.equal(announcement(null, low(20)), 'Fresh tank low.');
  assert.equal(announcement(heard, low(19)), '');
  assert.equal(announcement(heard, low(4)), 'Fresh tank empty.');
  assert.equal(announcement(heard, []), 'All normal again.');
  assert.equal(announcement(null, []), '');
});

test('the fullest waste tank ignores tanks without a level, and counts them', () => {
  const { fullest, unknown } = fullestWaste(liveFeed(dead('tank.black')), 0);
  assert.equal(fullest.id, 'tank.grey_1');
  assert.deepEqual(unknown.map((tank) => tank.id), ['tank.black']);
});

const gone = (id, reported) => ({ [id]: record(id, null, { reported }) });

test('what nothing ever mentioned is an exception too, and says what to check', () => {
  for (const id of ['tank.fresh', 'gx.battery.soc', 'shore.l1.power']) {
    const feed = liveFeed(gone(id, false));
    assert.deepEqual(keys(feed), [`field:${id}:missing`]);
    assert.match(verdict(feed, 0).title, /never reported$/);
    assert.match(verdict(feed, 0).detail, /Check its name/);
  }
  assert.match(verdict(liveFeed(gone('tank.fresh', true)), 0).title, /sensor not reporting$/);
  const seen = liveFeed(gone('tank.fresh', false), { seen: [['tank.fresh', 'ble']] });
  assert.match(verdict(seen, 0).title, /sensor not reporting$/, 'its name was right');
});

test('a source that has not connected yet is an exception from the start', () => {
  const down = { connected: false, quality: null };
  const unreported = each('gx.', (r) => record(r.logical_device_id, null, { source: 'gx', reported: false }));
  assert.deepEqual(keys(liveFeed(unreported, { sources: { gx: down } })), ['source:gx:dead']);
});

test('equipment that exists but has no reading is missed, unless nothing ever mentioned it', () => {
  assert.deepEqual(keys(liveFeed(gone('climate.main.action', true))), ['field:climate.main.action:missing']);
  assert.deepEqual(keys(liveFeed(gone('climate.main.action', false))), []);
});

test('a Watchdog that says nothing is an exception, and one that is not fitted has no records', () => {
  const waiting = { connected: true, quality: null };
  assert.equal(verdict(liveFeed({}, { sources: { watchdog: waiting } }), 0).title, 'Shore power: no reading');
  const without = liveFeed(each('shore.', () => null));
  delete without.sources.watchdog;
  assert.equal(verdict(without, 0).title, 'All normal');
});
