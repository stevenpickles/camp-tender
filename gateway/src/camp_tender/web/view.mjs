/* Draws the screen from the feed. It decides nothing about quality or safety. */

import { FIELDS, MOTORS, OUTPUT_LEGS, SHORE_LEGS, TANKS, ZONES, describe, sourceName } from './catalog.mjs';
import { controlFor, flightText } from './commands.mjs';
import { h, icon } from './dom.mjs';
import { batteryDirection, fullestWaste, issues, verdict } from './exceptions.mjs';
import { duration, number, tankStep, valueText } from './format.mjs';
import { LIMITS, levelOf, levelWord } from './limits.mjs';
import { reading, shoreTotal, sourceState, total, whyMissing } from './readings.mjs';

const hidden = (text) => h('span.sr', {}, text);
const severityIcon = (severity) =>
  icon({ ok: 'ok', quiet: 'flat', crit: 'crit' }[severity] ?? 'warn');
const missing = (words = 'no reading') =>
  h('span.v.q-unavailable', {}, icon('na'), h('span.na', {}, words));
const later = () => h('span.later', {}, 'not available yet');

function staleTag(r) {
  if (r.lastKnown) return hidden(', last known');
  if (r.vouched) return h('span.tag', {}, 'stale');
  return h('span.tag', {}, r.age === null ? 'age unknown' : `${duration(r.age)} old`);
}

function conflict(r, plain) {
  const tank = r.id.startsWith('tank.');
  const shown = tank ? (value) => valueText(r, value) : plain;
  const [a, b] = r.candidates;
  return h('span.v.q-conflict', {}, icon('conflict'),
    h('span.n', {}, shown(a.value)),
    h('span.ne', {}, h('span', { 'aria-hidden': 'true' }, '\u2260'), hidden(' disagrees with ')),
    h('span.n', {}, shown(b.value)), !tank && h('span.u', {}, r.unit),
    h('span.tag', {}, `${sourceName(a.source)} vs ${sourceName(b.source)}`));
}

/** One reading as a figure. Each quality has its own shape and words, not only a color. */
function figure(feed, r, { tag = true, sign = true, absolute = false } = {}) {
  if (r.state === 'absent') return later();
  if (r.state === 'unavailable') return whyMissing(feed, r.id) === 'later' ? later() : missing();
  const shown = (value) => (typeof value === 'number'
    ? number(absolute ? Math.abs(value) : value, r.digits) : valueText(r, value));
  if (r.state === 'conflict') return conflict(r, shown);
  const step = r.id.startsWith('tank.') ? tankStep(r.value) : null;
  const stale = r.state === 'stale';
  const age = stale && (tag || r.lastKnown) && staleTag(r);
  if (typeof r.value !== 'number') {
    const shape = { true: 'on', false: 'off' }[r.value] ?? 'word';
    return h(`span.st.${shape}.q-${r.state}`, {}, stale ? icon('stale') : h('i.pip'),
      h('span.w', {}, shown(r.value)), age);
  }
  return h(`span.v.q-${r.state}`, {}, stale && sign && icon('stale'), h('span.n', {}, step ?? shown(r.value)),
    !step && h('span.u', {}, r.unit), age);
}

const sum = (watts) =>
  h('span.v.q-valid', {}, h('span.n', {}, number(watts)), h('span.u', {}, 'W'));

function connection(feed, now) {
  const state = feed.linkState(now);
  const silence = duration(feed.silence(now));
  if (state === 'live') return h('span.conn.live', {}, icon('ok'), 'Live');
  if (state === 'disconnected') {
    return h('span.conn.disconnected', {}, icon('crit'), `Disconnected ${silence}`);
  }
  return h('span.conn.stale', {}, icon('stale'), feed.loaded ? `Link stale ${silence}` : 'Connecting');
}

function lead(feed, now) {
  const found = issues(feed, now);
  const top = verdict(feed, now, found);
  const more = found.slice(1);
  return [
    h(`div.verdict.sev-${top.severity}${top.more ? '.has-more' : ''}`, {},
      severityIcon(top.severity), h('h1', {}, top.title), h('p', {}, top.detail),
      top.more > 0 && h('span.more', {}, `and ${top.more} more below`)),
    feed.loaded && more.length > 0 && h('ol.issues', {}, more.map((issue) =>
      h(`li.is.sev-${issue.severity}`, { 'data-key': issue.key }, severityIcon(issue.severity),
        h('h2', {}, issue.title), h('p', {}, issue.detail)))),
  ];
}

/* ---- the six main figures ---- */

function vital(label, value, note = '', severity = 'ok') {
  return h(`div.vt.sev-${severity}`, {}, h('dt.vl', {}, label),
    h('dd', {}, h('span.vv', {}, value), h('span.vs', {}, note)));
}

function batteryVital(feed, now) {
  const soc = reading(feed, 'gx.battery.soc', now);
  if (soc.state === 'absent') {
    const volts = reading(feed, 'onecontrol.battery.voltage', now);
    if (volts.state !== 'absent') {
      return vital('Battery', figure(feed, volts), 'voltage, from OneControl');
    }
  }
  const direction = batteryDirection(feed, now);
  const arrow = { charging: 'up', discharging: 'down', holding: 'flat' };
  const level = levelOf(soc.id, soc.value);
  const note = [level !== 'ok' && [severityIcon(level), `${levelWord(soc.id, level)},`],
    direction && h('span.dir', {}, icon(arrow[direction.word]),
      ` ${direction.lastKnown ? 'was ' : ''}${direction.word} ${number(direction.watts)} W`)];
  return vital('Battery', figure(feed, soc), note, level);
}

const waits = (feed, r) =>
  r.state === 'absent' || (r.state === 'unavailable' && whyMissing(feed, r.id) === 'later');

function legsVital(label, feed, ids, note, now) {
  const watts = total(feed, ids, now);
  if (watts !== null) return vital(label, sum(watts), note);
  const legs = ids.map((id) => reading(feed, id, now));
  if (legs.every((leg) => waits(feed, leg))) return vital(label, later());
  if (legs.every((leg) => leg.state === 'unavailable')) return vital(label, missing());
  return vital(label, missing('withheld'), 'needs both legs live');
}

function tankNote(r, plain) {
  if (r.state === 'conflict') return 'sources disagree';
  const level = levelOf(r.id, r.value);
  return level === 'ok' ? plain : [severityIcon(level), levelWord(r.id, level)];
}

function vitals(feed, now) {
  const fresh = reading(feed, 'tank.fresh', now);
  const freshLost = fresh.state === 'unavailable' && !waits(feed, fresh);
  const { fullest, unknown } = fullestWaste(feed, now);
  const waste = fullest
    ? vital('Fullest waste tank', figure(feed, fullest),
      [tankNote(fullest, fullest.label.toLowerCase()),
        unknown.length > 0 && h('span', {}, `(${unknown.length} unknown)`)],
      levelOf(fullest.id, fullest.value))
    : vital('Waste tanks', unknown.length ? missing() : later(),
      unknown.length ? 'not empty, unknown' : '');
  return h('dl.vitals', {},
    batteryVital(feed, now),
    legsVital('Shore', feed, SHORE_LEGS, 'L1 and L2 together', now),
    vital('Solar', figure(feed, reading(feed, 'solar.power', now))),
    legsVital('In use', feed, OUTPUT_LEGS, 'inverter output', now),
    vital('Fresh water', figure(feed, fresh),
      freshLost ? 'not empty, unknown' : tankNote(fresh, ''), levelOf(fresh.id, fresh.value)),
    waste);
}

/* ---- every reading ---- */

const row = (label, value, odd = false, key = null) =>
  h(`div.lr${odd ? '.x' : ''}`, { 'data-key': key }, h('dt.ll', {}, label), h('dd.lv', {}, value));

/** Rows for the fields that have something to say. The rest are named in one calm line. */
class Group {
  constructor(feed, now) {
    this.feed = feed;
    this.now = now;
    this.rows = [];
    this.waiting = [];
  }

  read(id) {
    return reading(this.feed, id, this.now);
  }

  add(id, label = describe(id).label, options = {}) {
    const r = this.read(id);
    if (waits(this.feed, r)) this.waiting.push(label);
    else this.rows.push(row(label, figure(this.feed, r, options), r.state !== 'valid', id));
  }

  /** Several readings on one row, such as volts and amps, with one clock and one age if stale. */
  join(label, ids) {
    const shown = ids.map((id) => this.read(id)).filter((r) => !waits(this.feed, r));
    if (!shown.length) {
      this.waiting.push(label);
      return;
    }
    const [first, last] = [shown[0], shown.at(-1)];
    const values = shown.every((r) => r.state === 'unavailable')
      ? missing() : shown.map((r) => figure(this.feed, r, { sign: r === first, tag: r === last }));
    this.rows.push(row(label, values, shown.some((r) => r.state !== 'valid'), ids[0]));
  }

  tank(id) {
    const r = this.read(id);
    if (waits(this.feed, r)) {
      this.waiting.push(r.label);
      return;
    }
    const level = levelOf(id, r.value);
    const mark = LIMITS[id].warn;
    // No bar at all without a level: an empty bar would look like an empty tank.
    const bar = r.value !== null && h(`svg.bar.sev-${level}`,
      { viewBox: '0 0 100 10', preserveAspectRatio: 'none', 'aria-hidden': 'true' },
      h('rect', { width: Math.min(100, Math.max(0, r.value)), height: 10 }),
      h('line', { x1: mark, x2: mark, y1: 0, y2: 10 }));
    const sign = level !== 'ok'
      && h(`span.lvl.sev-${level}`, {}, severityIcon(level), hidden(levelWord(id, level)));
    this.rows.push(row(r.label, [sign, bar, figure(this.feed, r)],
      level !== 'ok' || r.state !== 'valid', id));
  }

  /** A light: what it is, and a button only if the gateway offers one. Without a button it is
      plain status, which must not look like a switch that is turned off. */
  light(id, commands) {
    const r = this.read(id);
    const control = controlFor(this.feed, id, this.now);
    const calm = waits(this.feed, r);
    if (!control && calm) {
      this.waiting.push(r.label);
      return;
    }
    const flight = commands.flight(id);
    const busy = commands.busy(id);
    const action = busy ? flight.action : control?.action;
    const verb = { turn_on: 'Turn on', turn_off: 'Turn off' }[action];
    // Still focusable while busy, so that a keyboard user is not thrown out of the list.
    const button = control && verb && h('button.act', {
      type: 'button', 'data-key': `act:${id}`, 'data-light': id, 'data-action': action,
      'aria-disabled': busy ? 'true' : null,
    }, verb, hidden(` ${r.label}`));
    // Its heading says "Lights" already. Speech and the button keep the whole name.
    const name = [r.label.replace(/ light$/, ''), r.label.endsWith(' light') && hidden(' light')];
    this.rows.push(row(name, [figure(this.feed, r), button], r.state !== 'valid' && !calm, id));

    const note = (kind, ...text) => this.rows.push(
      h(`div.note.${kind}`, { 'data-key': `${kind}:${id}` },
        h('dt.sr', {}, `${r.label}, control`), h('dd', {}, text)));
    if (flight) {
      const sign = { confirmed: 'ok', requested: 'stale', sent: 'stale' }[flight.phase] ?? 'warn';
      note(`ph-${flight.phase}`, icon(sign), flightText(flight));
    }
    if (control?.reason) note('blocked', control.reason);
  }

  render(title, note = '') {
    if (!this.rows.length && !this.waiting.length) return null;
    const names = this.waiting.map((name, i) =>
      (i && OWN_WORD.test(name) ? name.charAt(0).toLowerCase() + name.slice(1) : name));
    return h('section.grp', { 'data-key': title }, h('h2', {}, title, h('span', {}, note)),
      this.rows.length > 0 && h('dl', {}, this.rows),
      names.length > 0 && h('p.wait', {}, `${names.join(', ')}: not available yet`));
  }
}

/* What may lose its capital inside a list. "L2" and "OneControl" keep theirs. */
const OWN_WORD = /^(?!OneControl)[A-Z][a-z]/;

const SOURCE_NOTE = {
  working: ['ok', 'reporting'],
  stale: ['stale', 'stale'],
  silent: ['na', 'no readings'],
  offline: ['na', 'offline'],
  waiting: ['flat', 'no readings yet'],
};

function system(feed, now, controls) {
  const live = feed.linkState(now) === 'live';
  const sources = Object.keys(feed.sources).map((id) => {
    const state = sourceState(feed, id);
    const [sign, note] = SOURCE_NOTE[state];
    return row(sourceName(id),
      h('span.st', {}, icon(live ? sign : 'stale'), h('span.w', {}, live ? note : `was: ${note}`)),
      !live || !['working', 'waiting'].includes(state), `source:${id}`);
  });
  let commands = 'none from this screen';
  if (controls && live) {
    if (feed.commandsInhibited) commands = `off: ${feed.inhibitReason ?? 'no reason given'}`;
    else commands = feed.commandsAvailable ? 'lights only' : 'cannot be sent';
  }
  return h('section.grp', { 'data-key': 'System' },
    h('h2', {}, 'System', h('span', {}, `revision ${number(feed.revision)}`)),
    h('dl', {}, row('Gateway link', connection(feed, now), !live), sources,
      row('Commands', h('span.w', {}, commands))));
}

const lightIds = (feed) => [...new Set([
  ...FIELDS.keys(), ...feed.records.keys(), ...Object.keys(feed.controls),
])].filter((id) => id.startsWith('light.'));

function lights(feed, now, commands) {
  const group = new Group(feed, now);
  const ids = lightIds(feed);
  for (const id of ids) group.light(id, commands);
  // Counted only if every light that is shown is known now. Else the number could be wrong.
  const known = ids.map((id) => group.read(id)).filter((r) => !waits(feed, r));
  const on = known.filter((r) => r.value === true).length;
  return group.render('Lights', known.length > 0 && known.every((r) => r.state === 'valid')
    ? `${on} of ${known.length} on` : '');
}

function ledger(feed, now) {
  const group = (fill) => {
    const made = new Group(feed, now);
    fill(made);
    return made;
  };
  const shore = group((g) => {
    for (const n of [1, 2]) {
      g.join(`L${n}`, ['voltage', 'current', 'power'].map((what) => `shore.l${n}.${what}`));
    }
    const watts = shoreTotal(feed, now);
    if (watts !== null) g.rows.push(row('Total', sum(watts), false, 'shore.total'));
    else if (g.rows.length) {
      g.rows.push(row('Total', missing('withheld, needs L1 and L2'), true, 'shore.total'));
    }
    g.add('shore.energy', 'Energy');
  });
  const battery = group((g) => {
    g.add('gx.battery.soc', 'Charge');
    g.join('Voltage and current', ['gx.battery.voltage', 'gx.battery.current']);
    const word = batteryDirection(feed, now)?.word;
    const label = { charging: 'Charging', discharging: 'Discharging' }[word] ?? 'Power';
    g.add('gx.battery.power', label, { absolute: label !== 'Power' });
    g.add('onecontrol.battery.voltage', 'OneControl voltage');
  });
  const solar = group((g) => {
    g.join('Solar', ['solar.power', 'solar.current']);
    for (const id of OUTPUT_LEGS) g.add(id);
  });
  const water = group((g) => {
    for (const id of TANKS) g.tank(id);
    g.add('water.pump');
    g.add('water.fresh_tank_heater');
    g.add('water.holding_tanks_heater');
  });
  const climate = group((g) => {
    for (const [id, label] of ZONES) g.join(label, [`climate.${id}.temperature`, `climate.${id}.action`]);
  });
  const motion = group((g) => {
    for (const [id] of MOTORS) g.add(`motion.${id}`);
  });
  const equipment = group((g) => {
    g.add('onecontrol.generator.state');
    g.add('position.leveling');
  });
  // Nothing that the gateway sends is hidden, even if this page has no name for it.
  const other = group((g) => {
    for (const id of feed.records.keys()) if (!FIELDS.has(id) && !id.startsWith('light.')) g.add(id);
  });
  const controls = lightIds(feed).some((id) => controlFor(feed, id, now));
  return [
    shore.render('Shore power', 'power monitor'),
    battery.render('Battery'),
    solar.render('Solar and output'),
    water.render('Water', 'mark shows the level to watch'),
    climate.render('Climate', 'status only'),
    motion.render('Slides and awnings', 'movement only'),
    equipment.render('Generator and leveling', 'status only'),
    other.render('Other readings'),
    system(feed, now, controls),
    h('p.ro', {}, icon('eye'), 'Nothing here knows whether a slide or awning is in or out. Look before you travel.'),
    feed.mock && h('p.ro', {}, icon('eye'), 'These readings are pretend. They are not from the camper.'),
    h('p.ro', {}, icon('eye'), controls
      ? 'Only lights can be controlled here. The rest is status.'
      : 'This screen reads the coach. It does not control it.'),
  ];
}

/** The whole signed-in screen, as elements to paint into the page. */
export function screen(feed, now, commands) {
  return [
    h('header.top', {}, h('div.brand', {}, 'camp-tender', h('span', {}, 'Watch list')),
      h('div.topr', {}, feed.mock && h('strong.mock', {}, 'Mock data'), connection(feed, now))),
    h('main.body', {},
      h('section.lead', { 'aria-label': 'What needs attention' },
        lead(feed, now), feed.loaded && vitals(feed, now)),
      // Before the ledger, so that on a phone the controls come first. A wide screen has them
      // below it, but nothing in the ledger takes the focus.
      feed.loaded && h('section.lights', { 'aria-label': 'Lights' }, lights(feed, now, commands)),
      feed.loaded && h('section.ledger', { 'aria-label': 'All readings' }, ledger(feed, now))),
  ];
}
