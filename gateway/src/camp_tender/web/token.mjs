/* Where the API token is kept: for this tab, or on this device if the user asks for that. */

const KEY = 'camp-tender-token';

/** Storage can be missing or refuse (private browsing). The token then lasts until a reload. */
export class TokenStore {
  constructor(session, device) {
    this.stores = [session, device];
    this.held = null;
  }

  load() {
    for (const store of this.stores) {
      try {
        const token = store?.getItem(KEY);
        if (token) this.held = token;
      } catch { /* as if it were empty */ }
    }
    return this.held;
  }

  /** False if it will be gone after a reload. */
  save(token, remember) {
    this.clear();
    this.held = token;
    try {
      const store = this.stores[remember ? 1 : 0];
      store.setItem(KEY, token);
      return store.getItem(KEY) === token;
    } catch {
      return false; // kept in memory only
    }
  }

  clear() {
    this.held = null;
    for (const store of this.stores) {
      try {
        store?.removeItem(KEY);
      } catch { /* nothing was kept there */ }
    }
  }
}
