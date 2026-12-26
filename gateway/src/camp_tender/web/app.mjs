/* Wires the page together: sign-in, the feed, light requests and drawing. */

import { describe } from './catalog.mjs';
import { steadyClock } from './clock.mjs';
import { Commands, flightText } from './commands.mjs';
import { paint } from './dom.mjs';
import { announcement, issues, verdict } from './exceptions.mjs';
import { Link } from './link.mjs';
import { Feed } from './protocol.mjs';
import { TokenStore } from './token.mjs';
import { screen } from './view.mjs';

const SEEN = 'camp-tender-seen';
const THEME = 'camp-tender-theme';
const $ = (id) => document.getElementById(id);

/* Browser storage can be missing or refuse. Things are then remembered until a reload. */
function storage(name) {
  try {
    return window[name];
  } catch {
    return null;
  }
}
const device = storage('localStorage');
const memory = new Map();

function keep(key, value) {
  memory.set(key, value);
  try {
    if (value === null) device.removeItem(key);
    else device.setItem(key, value);
  } catch { /* see above */ }
}

function recall(key) {
  if (memory.has(key)) return memory.get(key);
  try {
    return device.getItem(key);
  } catch {
    return null;
  }
}

const clock = steadyClock(() => performance.now(), () => Date.now());
const tokens = new TokenStore(storage('sessionStorage'), device);

let session = null; // everything that belongs to one sign-in
let drawing = false;

/* ---- theme ---- */

const nightWanted = matchMedia('(prefers-color-scheme: dark)');

function applyTheme() {
  const choice = recall(THEME);
  const night = choice === 'dark' || (choice !== 'light' && nightWanted.matches);
  document.documentElement.dataset.theme = night ? 'dark' : 'light';
  for (const button of document.querySelectorAll('[data-theme-choice]')) {
    button.setAttribute('aria-pressed', String(button.dataset.themeChoice === (choice ?? 'auto')));
  }
}

/* ---- sign-in ---- */

function showSignIn(message) {
  document.title = 'Sign in - camp-tender';
  $('screen').replaceChildren();
  $('app').hidden = true;
  $('signin').hidden = false;
  $('signin-error').textContent = message;
  $('token').value = '';
  $('token').focus();
}

function signOut(message = '') {
  const ending = session;
  session = null;
  tokens.clear();
  ending?.link.stop();
  showSignIn(message);
}

const rejected = () => signOut('The gateway did not accept this token. Check it and try again.');

/* ---- one signed-in session ---- */

/* Which readings this browser has seen, and from where. IDs only, no values. */
function readSeen() {
  try {
    const pairs = JSON.parse(recall(SEEN) ?? '[]');
    return pairs.filter((pair) => Array.isArray(pair) && pair.length === 2);
  } catch {
    return [];
  }
}

async function post(token, path, body, signal) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: body === null ? null : JSON.stringify(body),
    signal,
    cache: 'no-store',
    credentials: 'omit',
    redirect: 'error',
  });
  // An answer that is not JSON is judged by its status alone.
  const answer = await response.json().catch(() => null);
  return { status: response.status, body: answer };
}

function signIn(token) {
  $('signin').hidden = true;
  $('app').hidden = false;
  const feed = new Feed(readSeen());
  const commands = new Commands({
    feed, clock, unauthorized: rejected, changed: draw,
    post: (path, body, signal) => post(token, path, body, signal),
  });
  const link = new Link({
    url: `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/v1/ws`,
    token,
    feed,
    clock,
    open: (url) => new WebSocket(url),
    later: (fn, ms) => {
      const timer = setTimeout(fn, ms);
      return () => clearTimeout(timer);
    },
    received: () => {
      commands.tick();
      draw();
    },
    lost: () => {
      commands.drop();
      draw();
    },
    unauthorized: rejected,
  });
  session = { feed, commands, link, spoken: null, phases: new Map(), saved: 0 };
  link.start();
  render();
}

/* ---- drawing ---- */

function announce(found) {
  const { feed, commands, spoken, phases } = session;
  if (feed.loaded) {
    const text = announcement(spoken, found);
    const urgent = found.some((issue) => issue.severity === 'crit' && !spoken?.has(issue.key));
    if (text) $(urgent ? 'say-now' : 'say').textContent = text;
    session.spoken = new Set(found.map((issue) => issue.key));
  }
  for (const [id, flight] of commands.flights) {
    if (phases.get(id) === flight.phase) continue;
    phases.set(id, flight.phase);
    $('say-request').textContent = `${describe(id).label}. ${flightText(flight)}.`;
  }
  for (const id of phases.keys()) if (!commands.flights.has(id)) phases.delete(id);
}

function render() {
  if (!session) return;
  const { feed, commands } = session;
  const now = clock();
  try {
    paint($('screen'), screen(feed, now, commands));
    const found = issues(feed, now);
    document.title = `${verdict(feed, now, found).title} - camp-tender`;
    announce(found);
  } catch (error) {
    // A picture that no longer changes must not look live.
    console.error(error);
    const { link } = session;
    session = null;
    link.stop();
    $('app').hidden = true;
    $('broken').hidden = false;
    return;
  }
  if (feed.seenChanges !== session.saved) {
    session.saved = feed.seenChanges;
    keep(SEEN, JSON.stringify([...feed.seen]));
  }
}

/** Draws once per frame, however many messages arrive. */
function draw() {
  if (drawing) return;
  drawing = true;
  requestAnimationFrame(() => {
    drawing = false;
    render();
  });
}

function everySecond() {
  if (!session) return;
  session.link.check();
  session.commands.tick();
  render();
}

/* ---- the page ---- */

$('signin-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const token = $('token').value.trim();
  if (!/^[\x21-\x7e]+$/.test(token)) {
    $('signin-error').textContent = token
      ? 'The token has a character that no token has. Copy it again.' : 'Enter the API token.';
    return;
  }
  $('token').value = '';
  $('signin-error').textContent = '';
  tokens.save(token, $('remember').checked);
  signIn(token);
});

$('signout').addEventListener('click', () => {
  keep(SEEN, null);
  signOut();
});

$('screen').addEventListener('click', (event) => {
  const button = event.target.closest('button[data-light]');
  if (!button || button.getAttribute('aria-disabled') === 'true') return;
  session?.commands.request(button.dataset.light, button.dataset.action);
  render(); // now, not at the next frame: a tap must be seen at once
});

for (const button of document.querySelectorAll('[data-theme-choice]')) {
  button.addEventListener('click', () => {
    const choice = button.dataset.themeChoice;
    keep(THEME, choice === 'auto' ? null : choice);
    applyTheme();
  });
}
nightWanted.addEventListener('change', applyTheme);

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible' || !session) return;
  session.link.hurry();
  everySecond();
});
window.addEventListener('pageshow', (event) => {
  // Brought back from the browser's memory: start from nothing instead.
  if (event.persisted) location.reload();
});

applyTheme();
setInterval(everySecond, 1000);
const kept = tokens.load();
if (kept) signIn(kept);
else showSignIn('');
