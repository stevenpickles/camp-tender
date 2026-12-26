/* Turns records into what may be shown, and says why something is missing. */

import { SHORE_LEGS, describe, isExpected } from './catalog.mjs';

const isValue = (value, kind) => {
  if (kind === 'number') return typeof value === 'number' && Number.isFinite(value);
  if (kind === 'flag') return typeof value === 'boolean';
  if (kind === 'word') return typeof value === 'string';
  return ['number', 'boolean', 'string'].includes(typeof value);
};

/** One field as the screen may show it.

    ``state`` is 'absent' (the gateway has no such record), 'valid', 'stale', 'unavailable' or
    'conflict'. ``value`` is null unless valid or stale, and is never a stand-in such as 0.
    ``age`` is in ms, or null if nobody knows it. ``lastKnown`` means that the value was good,
    but the link to the gateway is not. */
export function reading(feed, id, now) {
  const field = describe(id);
  const record = feed.records.get(id);
  const none = { ...field, value: null, candidates: [], age: null, vouched: false, lastKnown: false };
  if (!record) return { ...none, state: 'absent' };

  const live = feed.linkState(now) === 'live';
  if (record.quality === 'conflict') {
    const candidates = Array.isArray(record.candidates) ? record.candidates : [];
    const usable = candidates.length === 2 && candidates.every((c) => isValue(c?.value, field.kind));
    return usable
      ? { ...none, state: 'conflict', candidates, lastKnown: !live }
      : { ...none, state: 'unavailable' };
  }
  const known = record.quality === 'valid' || record.quality === 'stale';
  if (!known || !isValue(record.value, field.kind)) return { ...none, state: 'unavailable' };

  const vouched = record.vouched === true;
  const age = !vouched && Number.isFinite(record.age_ms) ? record.age_ms + (now - record.at) : null;
  const fresh = record.quality === 'valid';
  return {
    ...none,
    state: fresh && live ? 'valid' : 'stale',
    value: record.value,
    age,
    vouched,
    lastKnown: fresh && !live,
  };
}

/** L1 + L2, or null unless both legs are valid now. Never half of a total. */
export function total(feed, ids, now) {
  const legs = ids.map((id) => reading(feed, id, now));
  if (legs.some((leg) => leg.state !== 'valid')) return null;
  return legs.reduce((sum, leg) => sum + leg.value, 0);
}
export const shoreTotal = (feed, now) => total(feed, SHORE_LEGS, now);

/** A source as a whole: 'absent' (not set up), 'offline', 'waiting' (connected, nothing sent),
    'silent' (nothing usable), 'stale' or 'working'. */
export function sourceState(feed, id) {
  const status = Object.hasOwn(feed.sources, id) ? feed.sources[id] : null;
  if (!status) return 'absent';
  if (status.connected !== true) return 'offline';
  if (status.quality === null || status.quality === undefined) return 'waiting';
  return { valid: 'working', stale: 'stale' }[status.quality] ?? 'silent';
}

/** True if this source, as a whole, needs attention for sending nothing usable.
    The coach bus may wait forever: its frames are not decoded until M3. */
export function sourceIsDead(feed, id) {
  const state = sourceState(feed, id);
  if (state === 'waiting') return !(id === 'ids_can' || notInstalled(feed, id));
  return state === 'offline' || state === 'silent';
}

/** Home Assistant leaves out what it has no entity for. So if it passes on OneControl's readings
    and nothing at all from the Watchdog, there is no Watchdog in it (it is added at M4). */
function notInstalled(feed, id) {
  const passed = ['working', 'stale'].includes(sourceState(feed, 'ble'));
  return id === 'watchdog' && passed && ![...feed.seen.values()].includes(id);
}

/** Why a field shows no value.

    'later'     it is not available yet, and that is no fault
    'source'    its whole source is dead, which is one exception for all of its fields
    'checking'  source health is older than this change. The next heartbeat settles it
    'failed'    its source works and the field does not

    ``reported`` is false if no source has mentioned the field since the gateway started.
    ``feed.seen`` remembers what this browser saw; isExpected() covers what must never be missed. */
export function whyMissing(feed, id) {
  const record = feed.records.get(id);
  if (!record) return 'later';
  // The source that gave the last value is the one to ask. Without one, any owner might be.
  const giver = feed.seen.get(id);
  const { owners: listed } = describe(id);
  const owners = giver && sourceState(feed, giver) !== 'absent'
    ? [giver] : listed.length ? listed : [record.source];
  const states = owners.map((owner) => sourceState(feed, owner));
  const works = states.some((state) => state === 'working' || state === 'stale');
  const missed = isExpected(id) || feed.seen.has(id);
  if (!works && owners.some((owner) => sourceIsDead(feed, owner))) return 'source';
  if (!missed) return 'later';
  // No source has even mentioned it, and this browser never saw it: it may not exist here.
  if (record.reported === false && !feed.seen.has(id)) return 'later';
  if (!works && !feed.seen.has(id)) return 'later'; // nothing that could provide it has ever sent
  return feed.sourcesAt < record.qualitySince ? 'checking' : 'failed';
}
