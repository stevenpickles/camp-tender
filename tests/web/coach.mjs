/* A pretend gateway for the tests: it speaks the same messages as api.py. */

import { Feed } from '../../gateway/src/camp_tender/web/protocol.mjs';

export const BOOT = 'boot-1';
export const WORKING = { connected: true, quality: 'valid' };
export const SILENT = { connected: true, quality: 'unavailable' };

export const record = (id, value, extra = {}) => ({
  logical_device_id: id, value, source: 'ble', quality: value === null ? 'unavailable' : 'valid',
  age_ms: value === null ? null : 0, vouched: false, candidates: [], ...extra,
});

const shore = { source: 'watchdog' };
const gx = { source: 'gx' };
const vouched = { vouched: true, age_ms: null };

/** The readings of a healthy coach. */
export const NORMAL = {
  'shore.l1.voltage': record('shore.l1.voltage', 120.5, shore),
  'shore.l1.current': record('shore.l1.current', 5, shore),
  'shore.l1.power': record('shore.l1.power', 600, shore),
  'shore.l2.voltage': record('shore.l2.voltage', 119.8, shore),
  'shore.l2.current': record('shore.l2.current', 2, shore),
  'shore.l2.power': record('shore.l2.power', 240, shore),
  'shore.energy': record('shore.energy', 1234.5, shore),
  'gx.battery.soc': record('gx.battery.soc', 72, gx),
  'gx.battery.power': record('gx.battery.power', -640, gx),
  'tank.fresh': record('tank.fresh', 80, vouched),
  'tank.grey_1': record('tank.grey_1', 15, vouched),
  'tank.black': record('tank.black', 20, vouched),
  'light.interior': record('light.interior', false, vouched),
};
export const SOURCES = { watchdog: WORKING, gx: WORKING, ble: WORKING };
export const CONTROLS = {
  controls: { 'light.interior': { actions: ['turn_on', 'turn_off'] } },
  commands_available: true, commands_inhibited: false, inhibit_reason: null,
};

export const hello = (extra = {}) => ({
  type: 'hello', boot_id: BOOT, heartbeat_ms: 1000, stale_after_ms: 3000,
  disconnected_after_ms: 10000, commands_inhibited: false, inhibit_reason: null, ...extra,
});
export const snapshot = (records = Object.values(NORMAL), extra = {}) => ({
  type: 'snapshot', boot_id: BOOT, revision: 10, connection_epoch: 1, inventory_epoch: 7, records,
  sources: SOURCES, commands_inhibited: false, inhibit_reason: null, ...extra,
});
export const delta = (prev, records, extra = {}) => ({
  type: 'delta', prev_revision: prev, revision: prev + 1, connection_epoch: 1, inventory_epoch: 7,
  records, ...extra,
});
export const heartbeat = (revision, extra = {}) => ({
  type: 'heartbeat', boot_id: BOOT, revision, sources: SOURCES, commands_inhibited: false,
  inhibit_reason: null, ...extra,
});

/** A feed that is live at time 0 and shows a normal coach, with ``changes`` on top.
    A change to null removes the record altogether, as when its source is switched off. */
export function liveFeed(changes = {}, { sources = {}, seen = [], ...extra } = {}) {
  const feed = new Feed(seen);
  const records = Object.values({ ...NORMAL, ...changes }).filter(Boolean);
  feed.opening(0);
  feed.receive(hello(extra), 0);
  feed.receive(snapshot(records, { ...extra, sources: { ...SOURCES, ...sources } }), 0);
  return feed;
}
