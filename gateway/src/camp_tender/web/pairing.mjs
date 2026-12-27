/* Adding and removing devices: what the panel knows and does. devices.mjs draws it. */

const REFRESH_MS = 2000; // while a code is shown
const IDLE_REFRESH_MS = 5000;

/** The code in ``#pair=...``, or null. */
export function pairingCode(hash) {
  return /^#pair=([\w-]{1,100})$/.exec(hash)?.[1] ?? null;
}

/** True for an address that only this very device can open, so a code for it is useless. */
export function onlyHere(hostname) {
  return /^(localhost|.*\.localhost|127(\.\d+){3}|\[::1\])$/i.test(hostname);
}

/** A first suggestion for the device's name. People can change it. */
export function suggestedName(agent, touchPoints = 0) {
  if (/iPhone/.test(agent)) return 'iPhone';
  // An iPad says that it is a Mac, but no Mac has a touch screen.
  if (/iPad/.test(agent) || (/Macintosh/.test(agent) && touchPoints > 1)) return 'iPad';
  if (/Android/.test(agent)) return /Mobile/.test(agent) ? 'Android phone' : 'Android tablet';
  if (/Windows/.test(agent)) return 'Windows PC';
  if (/Macintosh/.test(agent)) return 'Mac';
  return 'Device';
}

/** What to tell somebody whose pairing request got this answer. Null means that it worked. */
export function pairingProblem({ status, body }) {
  if (status === 201 && typeof body?.token === 'string') return null;
  if (status === 403) return 'This code was already used or has expired. Make a new one on the other screen.';
  if (status === 409) return 'There are too many devices. Remove one on the other screen, then make a new code.';
  if (status === 422) return 'Use a name of 1 to 40 ordinary characters.';
  return 'The gateway could not add this device. Make a new code and try again.';
}

export class DevicePanel {
  /** ``ask(method, path, body)`` resolves to ``{status, body}`` and rejects if nothing answered. */
  constructor({ ask, clock, origin, changed, unauthorized }) {
    Object.assign(this, { ask, clock, origin, changed, unauthorized });
    this.open = false;
    this.devices = null; // null until the gateway has listed them
    this.code = null; // {id, rows, expires}
    this.note = ''; // what happened, until something else does
    this.trouble = ''; // why the list may be out of date, until it is not
    this.confirming = null;
    this.busy = false;
    this.stopped = false;
    this.asked = 0;
    this.loading = false;
  }

  toggle() {
    this.open = !this.open;
    this.code = null;
    this.note = '';
    this.confirming = null;
    this.changed();
    return this.open ? this.refresh() : undefined;
  }

  /** Ends with the session. An answer that is still on its way changes nothing. */
  stop() {
    this.stopped = true;
    this.open = false;
    this.code = null;
  }

  secondsLeft() {
    return this.code ? Math.max(0, Math.ceil((this.code.expires - this.clock()) / 1000)) : 0;
  }

  /** Every second. Other screens can add, remove and make codes too, so it keeps looking. */
  tick() {
    if (!this.open) return;
    if (this.code && this.secondsLeft() === 0) {
      this.code = null;
      this.note = 'The code has expired. Make a new one if you still need it.';
      this.changed();
    }
    if (this.clock() - this.asked >= (this.code ? REFRESH_MS : IDLE_REFRESH_MS)) this.refresh();
  }

  async refresh() {
    if (this.loading) return;
    this.loading = true;
    this.asked = this.clock();
    const { devices: before, code } = this;
    const answer = await this.#send('GET', '/api/v1/devices', null);
    this.loading = false;
    // A list from before a removal would bring the removed device back.
    if (!answer || this.devices !== before) return;
    if (answer.status === 200 && Array.isArray(answer.body?.devices)) {
      this.devices = answer.body.devices;
      const added = before && this.devices.find((d) => !before.some((old) => old.id === d.id));
      // Only if the question was asked after this code was made.
      if (code && code === this.code && answer.body.code_id !== code.id) {
        this.code = null;
        this.note = 'The code was used, cancelled or replaced by a newer one.';
      }
      const gone = before?.find((old) => !this.devices.some((d) => d.id === old.id));
      if (gone) this.note = `${gone.name} is no longer on the list.`;
      if (added) this.note = `${added.name} was added.`;
      this.trouble = '';
    } else this.trouble = problem(answer, 'The gateway did not list its devices.');
    this.changed();
  }

  async makeCode() {
    if (this.busy) return;
    this.busy = true;
    this.note = '';
    this.confirming = null;
    const answer = await this.#send('POST', '/api/v1/pairing-codes', { origin: this.origin });
    this.busy = false;
    if (!answer) return;
    const { status, body } = answer;
    if (status === 201 && Array.isArray(body?.qr) && body.code_id) {
      this.code = { id: body.code_id, rows: body.qr, expires: this.clock() + body.expires_in_ms };
    } else this.note = problem(answer, 'The gateway made no code.');
    this.changed();
  }

  cancelCode() {
    this.code = null;
    this.changed();
  }

  /** Two steps, because it cannot be undone from the device that is removed. */
  askToRemove(id) {
    this.confirming = id;
    this.note = '';
    this.changed();
  }

  async remove(id) {
    if (this.busy || this.confirming !== id) return;
    this.busy = true;
    this.confirming = null;
    const name = this.devices?.find((d) => d.id === id)?.name ?? 'The device';
    const answer = await this.#send('DELETE', `/api/v1/devices/${encodeURIComponent(id)}`, null);
    this.busy = false;
    if (!answer) return;
    const unsaved = answer.body?.reason === 'not_saved';
    if (answer.status === 204 || answer.status === 404 || unsaved) {
      this.note = `${name} was removed.${this.code ? ' The code was cancelled with it.' : ''}`;
      this.code = null;
      this.devices = this.devices?.filter((d) => d.id !== id) ?? null;
    }
    if (unsaved) {
      this.note = `${name} is shut out now, but could come back when the gateway restarts: `
        + 'it could not store the change.';
    } else if (answer.status !== 204 && answer.status !== 404) {
      this.note = problem(answer, `${name} was not removed.`);
    }
    this.changed();
    await this.refresh();
  }

  async #send(method, path, body) {
    let answer;
    try {
      answer = await this.ask(method, path, body);
    } catch {
      answer = { status: 0, body: null };
    }
    if (this.stopped) return null;
    if (answer.status === 401) {
      this.unauthorized();
      return null;
    }
    return answer;
  }
}

function problem({ status, body }, otherwise) {
  if (status === 0) return 'The gateway did not answer. Try again.';
  if (body?.reason === 'pairing_off') return 'Adding devices is not set up on this gateway.';
  if (body?.reason === 'too_many_devices') return 'There are too many devices. Remove one first.';
  return otherwise;
}
