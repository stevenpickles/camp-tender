/* Keeps one WebSocket to the gateway open, and starts over whenever anything is off. */

export const UNAUTHORIZED = 4401;
const FIRST_DELAY_MS = 500;
const MAX_DELAY_MS = 15000;

export function backoff(failures, random = Math.random) {
  const delay = Math.min(MAX_DELAY_MS, FIRST_DELAY_MS * 2 ** failures);
  return delay / 2 + (delay / 2) * random(); // spread, so that screens do not return in step
}

export class Link {
  /** ``open(url)`` makes a socket. ``later(fn, ms)`` returns a function that cancels it. */
  constructor({ url, token, feed, clock, open, later, received, lost, unauthorized, random }) {
    Object.assign(this, { url, token, feed, clock, open, later, received, lost, unauthorized, random });
    this.socket = null;
    this.cancel = null;
    this.failures = 0;
    this.heardAt = 0;
  }

  start() {
    this.cancel = null;
    const now = this.clock();
    this.heardAt = now;
    this.feed.opening(now);
    let socket;
    try {
      socket = this.open(this.url);
    } catch {
      this.#again();
      return;
    }
    this.socket = socket;
    // The token travels in the first message, never in the URL.
    socket.onopen = () => {
      if (socket === this.socket) socket.send(JSON.stringify({ type: 'auth', token: this.token }));
    };
    socket.onmessage = (event) => {
      if (socket === this.socket) this.#take(event.data);
    };
    socket.onclose = (event) => {
      if (socket !== this.socket) return;
      if (event.code === UNAUTHORIZED) {
        this.stop();
        this.unauthorized();
      } else this.#again();
    };
  }

  stop() {
    this.cancel?.();
    this.cancel = null;
    this.#leave();
  }

  /** Gives up on a connection that has gone quiet: it may be dead without having closed. */
  check() {
    if (this.socket && this.#tooQuiet()) this.#again();
  }

  /** Tries at once if it is waiting to, for when the page is looked at again. */
  hurry() {
    if (!this.cancel) return;
    this.cancel();
    this.start();
  }

  #tooQuiet() {
    return this.clock() - this.heardAt > this.feed.limits.disconnected;
  }

  #take(data) {
    // After sleep, what arrives first was sent before it. Do not take that for news.
    if (this.#tooQuiet()) {
      this.#again();
      return;
    }
    try {
      const message = JSON.parse(data);
      this.feed.receive(message, this.clock());
      if (message.type === 'heartbeat') this.failures = 0;
    } catch (error) {
      console.warn('camp-tender: starting over:', error.message);
      this.#again();
      return;
    }
    this.heardAt = this.clock();
    this.received();
  }

  #leave() {
    const socket = this.socket;
    this.socket = null;
    if (socket) {
      this.feed.closed();
      this.lost();
      socket.close();
    }
  }

  #again() {
    this.#leave();
    this.feed.closed();
    this.cancel = this.later(() => this.start(), backoff(this.failures, this.random));
    this.failures += 1;
  }
}
