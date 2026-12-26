/* What needs attention, most urgent first, and the one sentence that leads the screen. */

import { SOURCES, WASTE, describe, sourceName } from './catalog.mjs';
import { duration, number, valueText } from './format.mjs';
import { LIMITS, levelOf, levelWord } from './limits.mjs';
import { reading, sourceIsDead, sourceState, whyMissing } from './readings.mjs';

const RANK = { crit: 0, warn: 1 };
const worst = (levels) => ['crit', 'warn'].find((level) => levels.includes(level)) ?? 'ok';

export function batteryDirection(feed, now) {
  const power = reading(feed, 'gx.battery.power', now);
  if (power.value === null) return null;
  const word = power.value > 10 ? 'charging' : power.value < -10 ? 'discharging' : 'holding';
  return { word, watts: Math.abs(power.value), lastKnown: power.state !== 'valid' };
}

function linkIssue(feed, now) {
  const state = feed.linkState(now);
  if (state === 'live') return null;
  const silence = feed.silence(now);
  if (state === 'disconnected') {
    return {
      key: 'link:disconnected', severity: 'crit', title: 'Disconnected from the gateway',
      detail: `No message for ${duration(silence)}. Everything shown is the last known reading, not live.`,
    };
  }
  return {
    key: 'link:stale', severity: 'warn', title: 'Gateway link is stale',
    detail: silence > feed.limits.stale
      ? `No message for ${duration(silence)}. Readings may be behind.`
      : 'The connection was interrupted. Reconnecting. Readings may be behind.',
  };
}

function youngest(feed, source, now) {
  const ages = [...feed.records.values()]
    .filter((record) => record.source === source)
    .map((record) => reading(feed, record.logical_device_id, now).age)
    .filter((age) => age !== null);
  return ages.length ? Math.min(...ages) : null;
}

function sourceIssue(feed, source, now) {
  const state = sourceState(feed, source);
  const name = sourceName(source);
  if (state === 'stale') {
    const age = youngest(feed, source, now);
    const last = age === null ? `${name}: nothing new lately.` : `${name}: last reading ${duration(age)} ago.`;
    return {
      key: `source:${source}:stale`, severity: 'warn',
      title: source === 'watchdog' ? 'Shore readings are stale' : `${name}: readings are stale`,
      detail: source === 'watchdog' ? `${last} The total is withheld until both legs are fresh.` : last,
    };
  }
  if (!sourceIsDead(feed, source)) return null;
  const issue = { key: `source:${source}:dead`, severity: 'warn', title: `${name}: no readings` };
  if (source === 'watchdog') {
    const battery = batteryDirection(feed, now);
    const drain = battery?.word === 'discharging' && !battery.lastKnown
      ? ` The battery is discharging at ${number(battery.watts)} W.` : '';
    return {
      ...issue, title: 'Shore power: no reading',
      detail: `The power monitor is not reporting. It runs from shore power, so shore may be off.${drain}`,
    };
  }
  const feeds = {
    gx: 'Battery, solar and inverter readings come from it.',
    ble: 'Tank, light and equipment readings come from it, over Bluetooth.',
    ids_can: 'The gateway cannot hear the coach network.',
  };
  return { ...issue, detail: feeds[source] ?? 'What it provides is unknown.' };
}

function fieldIssue(feed, id, now) {
  const field = describe(id);
  const r = reading(feed, id, now);
  if (r.state === 'unavailable') {
    if (whyMissing(feed, id) !== 'failed') return null;
    const tank = id.startsWith('tank.');
    if (feed.records.get(id).reported === false && !feed.seen.has(id)) {
      return {
        key: `field:${id}:missing`, severity: 'warn', title: `${field.label}: never reported`,
        detail: 'Nothing has sent it since the gateway started. Check its name in Home Assistant or on the GX. If the camper does not have it, set NOT_FITTED.',
      };
    }
    return {
      key: `field:${id}:missing`, severity: 'warn',
      title: `${field.label}: ${tank ? 'sensor not reporting' : 'no reading'}`,
      detail: tank ? 'Level unknown. This is not an empty tank.' : 'Its source works, but does not send this value.',
    };
  }
  if (r.state === 'conflict') {
    const level = worst(r.candidates.map((c) => levelOf(id, c.value)));
    const says = r.candidates.map((c) => `${sourceName(c.source)} reads ${valueText(field, c.value)}`);
    return {
      key: `field:${id}:conflict`, severity: level === 'crit' ? 'crit' : 'warn',
      title: `${field.label}: sources disagree`,
      detail: `${says.join(', ')}. Neither is shown as the value.`,
    };
  }
  const level = levelOf(id, r.value);
  if (level !== 'ok') {
    const word = levelWord(id, level);
    return {
      key: `field:${id}:${level}`, severity: level, title: `${LIMITS[id].name ?? field.label} ${word}`,
      detail: `${valueText(field, r.value)}${r.state === 'stale' ? ', last known' : ''}. ${LIMITS[id].advice}`,
    };
  }
  const settled = feed.sourcesAt >= (feed.records.get(id)?.qualitySince ?? Infinity);
  if (r.state === 'stale' && !r.lastKnown && settled) {
    const source = feed.records.get(id).source;
    if (sourceState(feed, source) !== 'working') return null; // one exception for the source
    return {
      key: `field:${id}:stale`, severity: 'warn', title: `${field.label}: reading is stale`,
      detail: r.age === null ? 'Its age is not known.' : `Last reading ${duration(r.age)} ago.`,
    };
  }
  return null;
}

/** Everything that needs attention. ``key`` is stable while the numbers in the text change. */
export function issues(feed, now) {
  const link = linkIssue(feed, now);
  if (!feed.loaded) return link ? [link] : [];
  const sources = new Set([...SOURCES.keys(), ...Object.keys(feed.sources)]);
  const found = [
    ...[...sources].map((source) => sourceIssue(feed, source, now)),
    ...[...feed.records.keys()].map((id) => fieldIssue(feed, id, now)),
  ].filter(Boolean);
  if (link) for (const issue of found) issue.detail = `Before the link was lost: ${issue.detail}`;
  found.sort((a, b) => RANK[a.severity] - RANK[b.severity]);
  return link ? [link, ...found] : found;
}

/** The lead sentence. "All normal" needs a live link, a reading and no exception. */
export function verdict(feed, now, found = issues(feed, now)) {
  if (!feed.loaded) {
    return feed.linkState(now) === 'disconnected'
      ? { severity: 'crit', title: 'Cannot reach the gateway', detail: `No answer for ${duration(feed.silence(now))}. Still trying.` }
      : { severity: 'quiet', title: 'Connecting to the gateway', detail: 'Nothing has been received yet.' };
  }
  if (found.length) return { ...found[0], more: found.length - 1 };

  const states = [...feed.records.keys()].map((id) => [id, reading(feed, id, now).state]);
  const live = states.filter(([, state]) => state === 'valid').length;
  const later = states.filter(([id, state]) => state === 'unavailable' && whyMissing(feed, id) === 'later').length;
  if (live + later < states.length) {
    // A change that the next heartbeat will explain, at most a second from now.
    return { severity: 'quiet', title: 'Checking a reading', detail: 'One reading just changed state.' };
  }
  if (!live) {
    return { severity: 'quiet', title: 'No readings yet', detail: 'The gateway is connected, but has nothing to show.' };
  }
  const count = `${live} ${live === 1 ? 'reading is' : 'readings are'} live.`;
  const missing = later ? ` ${later} not available yet.` : '';
  return { severity: 'ok', title: 'All normal', detail: `Nothing needs attention. ${count}${missing}` };
}

/** What a screen reader should hear: exceptions that were not there before, never a number that
    merely moved. ``previous`` is the set of keys from last time, or null at the start. */
export function announcement(previous, found) {
  const fresh = found.filter((issue) => !previous?.has(issue.key));
  if (fresh.length) return fresh.map((issue) => `${issue.title}.`).join(' ');
  return previous?.size && !found.length ? 'All normal again.' : '';
}

/** The fullest waste tank with a level, and how many have none. */
export function fullestWaste(feed, now) {
  const tanks = WASTE.map((id) => reading(feed, id, now));
  const known = tanks.filter((tank) => tank.value !== null).sort((a, b) => b.value - a.value);
  const unknown = tanks.filter(
    (tank) => tank.state === 'conflict' || (tank.state === 'unavailable' && whyMissing(feed, tank.id) !== 'later'),
  );
  return { fullest: known[0] ?? null, unknown };
}
