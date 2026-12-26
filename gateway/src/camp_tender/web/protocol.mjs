/* Follows the gateway's WebSocket feed: hello, snapshot, deltas, resync, heartbeat (ADR-5).

   Anything out of order throws. The caller then reconnects, which brings a new snapshot. There
   is no attempt to patch over a gap. */

export const DEFAULT_LIMITS = { stale: 3000, disconnected: 10000 };

export class ProtocolError extends Error {}

const isObject = (x) => typeof x === 'object' && x !== null && !Array.isArray(x);
const isCount = (x) => Number.isInteger(x) && x >= 0;

function must(ok, what) {
  if (!ok) throw new ProtocolError(what);
}

export class Feed {
  /** ``seen``: which source gave each ID its last value in this browser, as [ID, source] pairs. */
  constructor(seen = []) {
    this.seen = new Map(seen);
    this.seenChanges = 0;
    this.phase = 'closed';
    this.limits = { ...DEFAULT_LIMITS };
    this.bootId = null;
    this.revision = -1;
    this.epochs = { connection_epoch: 0, inventory_epoch: 0 };
    this.records = new Map();
    this.sources = {};
    this.sourcesAt = -Infinity;
    this.loaded = false; // true once there has been a snapshot
    this.startedAt = null;
    this.lastMessageAt = null;
    this.setCommandState({});
  }

  /** A new connection attempt. What was shown stays, as last known. */
  opening(now) {
    this.phase = 'hello';
    this.startedAt ??= now;
  }

  closed() {
    this.phase = 'closed';
  }

  /** How long since the gateway last said anything, or since the first attempt to reach it. */
  silence(now) {
    const since = this.lastMessageAt ?? this.startedAt;
    return since === null ? 0 : Math.max(0, now - since);
  }

  /** 'live', 'stale' or 'disconnected'. Live needs an unbroken feed as well as a recent message. */
  linkState(now) {
    const silence = this.silence(now);
    if (silence > this.limits.disconnected) return 'disconnected';
    return this.phase === 'following' && silence <= this.limits.stale ? 'live' : 'stale';
  }

  receive(message, now) {
    must(isObject(message), 'not an object');
    switch (message.type) {
      case 'hello': this.#hello(message); break;
      case 'snapshot': this.#snapshot(message, now); break;
      case 'delta': this.#delta(message, now); break;
      case 'resync': this.#resync(); break;
      case 'heartbeat': this.#heartbeat(message, now); break;
      default: throw new ProtocolError(`unknown message ${String(message.type)}`);
    }
    this.lastMessageAt = now;
  }

  #hello(message) {
    must(this.phase === 'hello', 'hello out of order');
    must(typeof message.boot_id === 'string', 'hello without a boot ID');
    const limit = (value, fallback) => (Number.isFinite(value) && value > 0 ? value : fallback);
    this.limits = {
      stale: limit(message.stale_after_ms, DEFAULT_LIMITS.stale),
      disconnected: limit(message.disconnected_after_ms, DEFAULT_LIMITS.disconnected),
    };
    this.bootId = message.boot_id;
    this.setCommandState(message);
    this.phase = 'snapshot';
  }

  #snapshot(message, now) {
    const resyncing = this.phase === 'resyncing';
    must(this.phase === 'snapshot' || resyncing, 'a snapshot that nothing announced');
    must(message.boot_id === this.bootId, 'a snapshot from another boot');
    must(isCount(message.revision) && Array.isArray(message.records), 'a malformed snapshot');
    must(!resyncing || message.revision >= this.revision, 'a snapshot from the past');
    const before = this.records;
    this.records = new Map();
    this.#take(message, now, before);
    this.#setSources(message, now);
    this.setCommandState(message);
    this.loaded = true;
    this.phase = 'following';
  }

  #delta(message, now) {
    must(this.phase === 'following', 'a delta without a snapshot');
    must(message.prev_revision === this.revision, 'a gap or a repeat');
    must(isCount(message.revision) && message.revision > this.revision, 'a malformed delta');
    must(Array.isArray(message.records), 'a delta without records');
    this.#take(message, now, this.records);
  }

  #resync() {
    must(this.phase === 'following', 'resync out of order');
    this.phase = 'resyncing';
  }

  #heartbeat(message, now) {
    must(this.phase === 'following', 'a heartbeat without a snapshot');
    must(message.boot_id === this.bootId, 'a heartbeat from another boot');
    must(message.revision === this.revision, 'a heartbeat at another revision');
    this.#setSources(message, now);
    this.setCommandState(message);
  }

  #take(message, now, before) {
    must(isCount(message.connection_epoch) && isCount(message.inventory_epoch), 'no epochs');
    for (const record of message.records) {
      const id = isObject(record) ? record.logical_device_id : null;
      must(typeof id === 'string' && typeof record.quality === 'string', 'a malformed record');
      const old = before.get(id);
      const same = old?.quality === record.quality;
      this.records.set(id, { ...record, at: now, qualitySince: same ? old.qualitySince : now });
      const hasValue = record.value !== null && record.value !== undefined;
      if (hasValue && this.seen.get(id) !== record.source) {
        this.seen.set(id, record.source);
        this.seenChanges += 1;
      }
    }
    this.revision = message.revision;
    this.epochs = {
      connection_epoch: message.connection_epoch,
      inventory_epoch: message.inventory_epoch,
    };
  }

  #setSources(message, now) {
    this.sources = isObject(message.sources) ? message.sources : {};
    this.sourcesAt = now;
  }

  /** A missing key means no control. Only an explicit "not inhibited" counts as one. */
  setCommandState(message) {
    this.mock = message.mock === true;
    this.controls = isObject(message.controls) ? message.controls : {};
    this.commandsAvailable = message.commands_available === true;
    this.commandsInhibited = message.commands_inhibited !== false;
    this.inhibitReason =
      typeof message.inhibit_reason === 'string' ? message.inhibit_reason : null;
  }
}
