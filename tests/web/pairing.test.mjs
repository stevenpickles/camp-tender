import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  DevicePanel, onlyHere, pairingCode, pairingProblem, suggestedName,
} from '../../gateway/src/camp_tender/web/pairing.mjs';

const PHONE = { id: 'p', name: 'iPhone', connected: false, current: false };
const WALL = { id: 'w', name: 'Wall', connected: true, current: true };
const CODE = { url: 'https://c/#pair=x', qr: ['101'], code_id: 'c1', expires_in_ms: 120000 };

function rig() {
  const it = { now: 0, sent: [], devices: [WALL], code: 'c1', out: 0, answers: new Map() };
  it.panel = new DevicePanel({
    ask: async (method, path, body) => {
      it.sent.push([method, path, body]);
      const set = it.answers.get(`${method} ${path}`);
      if (set) return set();
      if (method === 'GET') return { status: 200, body: { devices: it.devices, code_id: it.code } };
      if (method === 'POST') return { status: 201, body: CODE };
      it.devices = it.devices.filter((d) => !path.endsWith(`/${d.id}`));
      return { status: 204, body: null };
    },
    clock: () => it.now, origin: 'https://c', changed: () => {}, unauthorized: () => { it.out += 1; },
  });
  return it;
}
const settle = () => new Promise((resolve) => { setImmediate(resolve); });

test('only a whole pairing fragment is a code', () => {
  assert.equal(pairingCode('#pair=aZ_-9'), 'aZ_-9');
  for (const bad of ['', '#', '#pair=', '#pair=a b', '#pair=a&x=1', '#xpair=a', 'pair=a']) {
    assert.equal(pairingCode(bad), null, bad);
  }
});

test('an address that other devices cannot reach is recognized', () => {
  for (const host of ['localhost', 'LOCALHOST', '127.0.0.1', '[::1]', 'x.localhost']) {
    assert.ok(onlyHere(host), host);
  }
  for (const host of ['bode.example.net', 'bode.local', '192.168.1.5', '100.64.0.1']) {
    assert.ok(!onlyHere(host), host);
  }
});

test('devices get a sensible first name', () => {
  assert.equal(suggestedName('Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X)', 5), 'iPhone');
  assert.equal(suggestedName('Mozilla/5.0 (Macintosh; Intel Mac OS X)', 5), 'iPad');
  assert.equal(suggestedName('Mozilla/5.0 (Macintosh; Intel Mac OS X)', 0), 'Mac');
  assert.equal(suggestedName('Mozilla/5.0 (Linux; Android 16) Mobile', 5), 'Android phone');
  assert.equal(suggestedName('something', 0), 'Device');
});

test('only a token counts as paired', () => {
  assert.equal(pairingProblem({ status: 201, body: { token: 't' } }), null);
  for (const status of [0, 201, 200, 403, 409, 422, 500]) {
    assert.ok(pairingProblem({ status, body: null }), String(status));
  }
});

test('a new device takes the code off the screen and is named', async () => {
  const it = rig();
  await it.panel.toggle();
  await it.panel.makeCode();
  assert.equal(it.panel.secondsLeft(), 120);
  it.devices = [WALL, PHONE];
  it.code = null;
  it.now = 2000;
  it.panel.tick();
  await settle();
  assert.equal(it.panel.code, null);
  assert.equal(it.panel.note, 'iPhone was added.');
});

test('an expired code leaves the screen', async () => {
  const it = rig();
  await it.panel.toggle();
  await it.panel.makeCode();
  it.now = 119999;
  it.panel.tick();
  assert.ok(it.panel.code);
  it.now = 120000;
  it.panel.tick();
  assert.equal(it.panel.code, null);
  assert.match(it.panel.note, /expired/);
});

test('a code that no longer works leaves the screen, but an old answer does not remove it', async () => {
  const it = rig();
  await it.panel.toggle();
  it.code = null;
  const early = it.panel.refresh(); // asked before the code was made
  await it.panel.makeCode();
  await early;
  assert.ok(it.panel.code);
  it.code = 'c2'; // another screen made a newer one
  await it.panel.refresh();
  assert.equal(it.panel.code, null);
  assert.match(it.panel.note, /newer/);
});

test('a removal takes the code with it, on the screen too', async () => {
  const it = rig();
  it.devices = [WALL, PHONE];
  await it.panel.toggle();
  await it.panel.makeCode();
  it.panel.askToRemove('p');
  await it.panel.remove('p');
  assert.equal(it.panel.code, null);
  assert.match(it.panel.note, /iPhone was removed. The code was cancelled/);
});

test('an open panel notices what other screens do', async () => {
  const it = rig();
  await it.panel.toggle();
  it.devices = [WALL, PHONE];
  it.now = 5000;
  it.panel.tick();
  await settle();
  assert.equal(it.panel.note, 'iPhone was added.');
  it.devices = [WALL];
  it.now = 10000;
  it.panel.tick();
  await settle();
  assert.equal(it.panel.note, 'iPhone is no longer on the list.');
});

test('a list from before a removal does not bring the device back', async () => {
  const it = rig();
  it.devices = [WALL, PHONE];
  await it.panel.toggle();
  let answer;
  it.answers.set('GET /api/v1/devices', () => new Promise((resolve) => { answer = resolve; }));
  const early = it.panel.refresh();
  it.panel.askToRemove('p');
  await it.panel.remove('p');
  answer({ status: 200, body: { devices: [WALL, PHONE], code_id: null } });
  await early;
  assert.deepEqual(it.panel.devices, [WALL]);
  assert.equal(it.panel.note, 'iPhone was removed.');
});

test('removing takes two steps and names the device', async () => {
  const it = rig();
  it.devices = [WALL, PHONE];
  await it.panel.toggle();
  await it.panel.remove('p');
  assert.ok(!it.sent.some(([method]) => method === 'DELETE'));
  it.panel.askToRemove('p');
  await it.panel.remove('p');
  assert.deepEqual(it.sent.filter(([method]) => method === 'DELETE').map(([, path]) => path),
    ['/api/v1/devices/p']);
  assert.equal(it.panel.note, 'iPhone was removed.');
});

test('a removal that was not stored says so', async () => {
  const it = rig();
  await it.panel.toggle();
  it.answers.set('DELETE /api/v1/devices/w', () => {
    it.devices = [];
    return { status: 500, body: { reason: 'not_saved' } };
  });
  it.panel.askToRemove('w');
  await it.panel.remove('w');
  assert.match(it.panel.note, /could come back/);
});

test('no answer is a message, and never an empty list', async () => {
  const it = rig();
  it.answers.set('GET /api/v1/devices', () => { throw new Error('offline'); });
  await it.panel.toggle();
  assert.equal(it.panel.devices, null);
  assert.match(it.panel.trouble, /did not answer/);
});

test('a missed list is mentioned until the next good one, and hides no other message', async () => {
  const it = rig();
  await it.panel.toggle();
  it.panel.note = 'could come back';
  it.answers.set('GET /api/v1/devices', () => { throw new Error('offline'); });
  await it.panel.refresh();
  assert.match(it.panel.trouble, /did not answer/);
  it.answers.clear();
  await it.panel.refresh();
  assert.equal(it.panel.trouble, '');
  assert.equal(it.panel.note, 'could come back');
});

test('a refused token signs out, and nothing changes after the session has ended', async () => {
  const it = rig();
  it.answers.set('GET /api/v1/devices', () => ({ status: 401, body: null }));
  await it.panel.toggle();
  assert.equal(it.out, 1);
  it.panel.stop();
  await it.panel.makeCode();
  assert.equal(it.panel.code, null);
  await it.panel.refresh();
  assert.equal(it.out, 1);
});
