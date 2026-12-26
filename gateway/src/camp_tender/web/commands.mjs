/* Light requests: one tap, one attempt. Nothing here retries, queues or remembers.

   The screen never takes a request for a fact: only telemetry moves the actual value. The
   gateway decides whether anything is sent (ADR-4). The checks here only spare it a request
   that it would refuse, and the user a button that would not work. */

import { reading } from './readings.mjs';

export const CONFIRM_MS = 10000;
const CONFIRMED_SHOWN_MS = 5000;
const NOTE_SHOWN_MS = 60000;
const TICKETS = '/api/v1/command-tickets';
const COMMANDS = '/api/v1/commands';

/** What the control for ``id`` may do now, or null if there is no control at all.
    ``action`` is null when it is blocked, and ``reason`` then says why. */
export function controlFor(feed, id, now) {
  if (!id.startsWith('light.') || !Object.hasOwn(feed.controls, id)) return null;
  const listed = feed.controls[id]?.actions;
  const actions = Array.isArray(listed) ? listed : [];
  if (!actions.includes('turn_on') && !actions.includes('turn_off')) return null;
  const blocked = (reason) => ({ action: null, reason });
  const actual = reading(feed, id, now);
  if (feed.linkState(now) !== 'live') return blocked('No control: the gateway link is not live');
  if (feed.commandsInhibited) return blocked('No control: the gateway has commands turned off');
  if (!feed.commandsAvailable) return blocked('No control: the gateway cannot send commands');
  if (actual.state === 'conflict') return blocked('No control: its sources disagree');
  if (actual.state !== 'valid') return blocked('No control: no fresh reading of this light');
  if (typeof actual.value !== 'boolean') return blocked('No control: its state is not on or off');
  const action = actual.value ? 'turn_off' : 'turn_on';
  if (!actions.includes(action)) {
    return blocked(`No control: it cannot be turned ${actual.value ? 'off' : 'on'} from here`);
  }
  return { action, reason: null };
}

/** A version 4 UUID. crypto.randomUUID() is missing on plain HTTP; getRandomValues() is not. */
export function uuid4(random = (bytes) => globalThis.crypto.getRandomValues(bytes)) {
  const bytes = random(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}

const WHY = {
  inhibited: 'commands are turned off',
  rate_limited: 'too many requests, wait a moment',
  expired: 'it took too long',
  not_allowlisted: 'this light is not on the allowed list',
  action_not_allowed: 'this action is not allowed',
  class_not_writable: 'this equipment may not be controlled',
  node_missing: 'the light was not found on the coach network',
  node_stale: 'the light has gone quiet on the coach network',
  node_ambiguous: 'two devices claim to be this light',
  identity_mismatch: 'another device is at its address',
  stale_connection_epoch: 'the coach connection just changed',
  stale_inventory_epoch: 'the coach network just changed',
  no_transmitter: 'the gateway cannot send commands',
};
const why = (body) => {
  const reason = typeof body?.reason === 'string' ? body.reason : '';
  return Object.hasOwn(WHY, reason) ? WHY[reason] : reason || 'the gateway refused it';
};

/* The gateway answers these only when nothing was sent. Any other failure may have been. */
const REFUSED = new Set([400, 403, 404, 409, 411, 413, 422, 429, 503]);

const ACTIVE = new Set(['requested', 'sent']);

export class Commands {
  /** ``post(path, body, signal)`` resolves to ``{status, body}``. ``live()`` is false when a
      command must not leave any more. ``unauthorized()`` is called for a 401. */
  constructor({ feed, clock, post, unauthorized = () => {}, changed = () => {}, uuid = uuid4 }) {
    Object.assign(this, { feed, clock, post, unauthorized, changed, uuid });
    this.flights = new Map();
  }

  flight(id) {
    return this.flights.get(id) ?? null;
  }

  /** True while a tap on this light must do nothing. */
  busy(id) {
    const flight = this.flight(id);
    return flight !== null && (ACTIVE.has(flight.phase) || flight.waiting);
  }

  /** Returns at once if the control is blocked or already busy, so a double tap is one request. */
  async request(id, action) {
    const now = this.clock();
    if (this.busy(id) || controlFor(this.feed, id, now)?.action !== action) return;
    const flight = {
      action, target: action === 'turn_on', phase: 'requested', since: now, why: null,
      posted: false, waiting: false, abort: new AbortController(),
    };
    this.flights.set(id, flight);
    // What the user saw when they tapped. If the gateway has moved on since, it refuses.
    const seen = { boot: this.feed.bootId, epochs: { ...this.feed.epochs } };
    this.changed();
    try {
      const ticket = await this.post(TICKETS, null, flight.abort.signal);
      if (flight.phase !== 'requested') return;
      if (ticket.status !== 201 || typeof ticket.body?.ticket !== 'string') {
        this.#refused(flight, ticket);
        return;
      }
      if (this.feed.bootId !== seen.boot || controlFor(this.feed, id, this.clock())?.action !== action) {
        this.#set(flight, 'refused', 'the light or the link changed meanwhile');
        return;
      }
      flight.posted = true;
      const answer = await this.post(COMMANDS, {
        request_id: this.uuid(),
        ticket: ticket.body.ticket,
        boot_nonce: ticket.body.boot_nonce,
        ...seen.epochs,
        logical_device_id: id,
        action,
      }, flight.abort.signal);
      if (flight.phase !== 'requested') return;
      if (answer.status === 202) {
        this.#set(flight, 'sent');
        this.tick();
      } else if (answer.status === 401 || REFUSED.has(answer.status)) this.#refused(flight, answer);
      else this.#unknown(flight);
    } catch {
      if (flight.phase !== 'requested') return;
      if (flight.posted) this.#unknown(flight);
      else this.#set(flight, 'refused', 'the gateway did not answer');
    }
  }

  /** Settles what telemetry or time has settled. Call it after each message and each second. */
  tick() {
    const now = this.clock();
    for (const [id, flight] of this.flights) {
      const age = now - flight.since;
      const sent = flight.phase === 'sent' || (flight.phase === 'unknown' && flight.waiting);
      if (sent) {
        const actual = reading(this.feed, id, now);
        if (actual.state === 'valid' && actual.value === flight.target) this.#set(flight, 'confirmed');
        else if (age >= CONFIRM_MS) {
          flight.waiting = false;
          if (flight.phase === 'sent') this.#set(flight, 'not_confirmed');
        }
      } else if (flight.phase === 'requested' && age >= CONFIRM_MS) {
        if (flight.posted) this.#unknown(flight);
        else this.#set(flight, 'refused', 'the gateway did not answer');
        flight.abort.abort();
      } else if (age >= (flight.phase === 'confirmed' ? CONFIRMED_SHOWN_MS : NOTE_SHOWN_MS)) {
        this.flights.delete(id);
        this.changed();
      }
    }
  }

  /** The link ended or the gateway restarted: nothing in flight survives, and nothing is resent.
      Aborting also makes the gateway take back a command that it has not sent yet. */
  drop() {
    for (const flight of this.flights.values()) {
      if (!ACTIVE.has(flight.phase) && !flight.waiting) continue;
      flight.waiting = false;
      if (flight.posted) this.#set(flight, 'dropped');
      else this.#set(flight, 'refused', 'the gateway link was lost');
      flight.abort.abort();
    }
  }

  #refused(flight, answer) {
    this.#set(flight, 'refused', why(answer.body));
    if (answer.status === 401) this.unauthorized();
  }

  #unknown(flight) {
    flight.waiting = true; // telemetry may still settle it, and until then a tap does nothing
    this.#set(flight, 'unknown');
  }

  #set(flight, phase, reason = null) {
    Object.assign(flight, { phase, why: reason, since: this.clock() });
    if (phase !== 'unknown') flight.waiting = false;
    this.changed();
  }
}

/** The line under a light: what became of the request. It never states the actual value. */
export function flightText(flight) {
  const asked = flight.target ? 'on' : 'off';
  switch (flight.phase) {
    case 'requested': return `Requested: ${asked}`;
    case 'sent': return `Sent: ${asked}. Waiting for the light to report it`;
    case 'confirmed': return `Confirmed: ${asked}`;
    case 'not_confirmed': return `Not confirmed: ${asked} was sent, but the light has not reported it`;
    case 'unknown': return `Outcome unknown: ${asked} may or may not have been sent`;
    case 'dropped': return `Outcome unknown: the link was lost after asking for ${asked}`;
    default: return `Not sent: ${flight.why}`;
  }
}
