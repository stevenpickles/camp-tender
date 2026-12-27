/* Draws the devices panel. It sits in the page, not over it, so it never hides a warning. */

import { h } from './dom.mjs';
import { onlyHere } from './pairing.mjs';

const QUIET = 4; // the empty edge that scanners need, in modules

/** Dark on white in both themes: many scanners cannot read it the other way round. */
function qr(rows) {
  const size = rows.length + 2 * QUIET;
  const path = rows.flatMap((row, y) => [...row.matchAll(/1+/g)].map(
    (run) => `M${run.index + QUIET} ${y + QUIET}h${run[0].length}v1h-${run[0].length}z`)).join('');
  return h('svg.qr', {
    viewBox: `0 0 ${size} ${size}`, role: 'img', 'aria-label': 'QR code that adds a device',
    'shape-rendering': 'crispEdges',
  }, h('rect', { width: size, height: size, fill: '#fff' }), h('path', { d: path, fill: '#000' }));
}

const button = (action, text, attributes = {}) => h('button',
  { type: 'button', 'data-panel': action, 'data-key': `${action}:${attributes['data-id'] ?? ''}`,
    ...attributes }, text);

function row(device, panel) {
  const about = [device.current && 'this device', device.connected && 'connected now']
    .filter(Boolean).join(', ');
  const asking = panel.confirming === device.id;
  const id = { 'data-id': device.id };
  return h('li', { 'data-key': device.id },
    h('span', {}, h('b', {}, device.name), about && h('small', {}, ` ${about}`)),
    asking
      ? h('span.choice', { role: 'group', 'aria-label': `Remove ${device.name}?` }, button('keep', 'Keep', id),
        button('remove', device.current ? 'Remove and sign out' : 'Yes, remove', id))
      : button('ask', 'Remove', { ...id, 'aria-label': `Remove ${device.name}` }));
}

function adding(panel, hostname) {
  if (onlyHere(hostname)) {
    return h('p.hint', { 'data-key': 'here' }, `This page was opened as "${hostname}", which other `
      + 'devices cannot reach. Open it by the address that they will use, then add them from there.');
  }
  if (!panel.code) {
    return h('p', { 'data-key': 'add' },
      button('add', 'Add a device', { 'aria-disabled': panel.busy ? 'true' : null }));
  }
  return h('div.code', { 'data-key': 'code', tabindex: '-1', role: 'group', 'aria-label': 'Pairing code' },
    qr(panel.code.rows),
    h('div', {},
      h('p', {}, 'Scan this with the new device\'s camera and open the link. The device must be '
        + 'able to reach this address:'),
      h('p', {}, h('b', {}, panel.origin)),
      h('p', {}, `It works once, for ${panel.secondsLeft()} s more. The new device can control `
        + 'everything that this one can.'),
      button('cancel', 'Hide the code')));
}

export function devicesPanel(panel, hostname) {
  if (!panel.open) return [];
  const { devices } = panel;
  return [
    h('h2', { tabindex: '-1' }, 'Devices'),
    h('p.said', { role: 'status' }, [panel.note, panel.trouble].filter(Boolean).join(' ')),
    devices && h('ul', { 'data-key': 'list' }, devices.map((device) => row(device, panel))),
    devices?.length === 0 && h('p.hint', { 'data-key': 'none' },
      'No paired devices. This screen uses the API token itself.'),
    devices && adding(panel, hostname),
  ].filter(Boolean);
}
