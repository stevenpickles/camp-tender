/* Builds and updates elements. Text goes in as text nodes only, so nothing from the gateway can
   become markup. The Content-Security-Policy refuses the alternatives as well. */

const SVG = 'http://www.w3.org/2000/svg';
const SVG_TAGS = new Set(['svg', 'use', 'rect', 'line', 'path']);

/** ``h('p.note', {role: 'note'}, 'text', child)``. False, null and undefined are left out. */
export function h(spec, attributes = {}, ...children) {
  const [tag, ...classes] = spec.split('.');
  const node = SVG_TAGS.has(tag)
    ? document.createElementNS(SVG, tag) : document.createElement(tag);
  if (classes.length) node.setAttribute('class', classes.join(' '));
  for (const [name, value] of Object.entries(attributes)) {
    if (value === null || value === undefined || value === false) continue;
    node.setAttribute(name, value === true ? '' : String(value));
  }
  add(node, children);
  return node;
}

function add(node, children) {
  for (const child of children) {
    if (Array.isArray(child)) add(node, child);
    else if (child instanceof Node) node.append(child);
    else if (child !== null && child !== undefined && child !== false && child !== '') {
      node.append(document.createTextNode(String(child)));
    }
  }
}

export const icon = (name) => h(`svg.ic.ic-${name}`, { viewBox: '0 0 24 24', 'aria-hidden': 'true' },
  h('use', { href: `#i-${name}` }));

/** Makes ``node`` look like ``wanted`` while keeping what is the same, and with it the focus and
    the scroll position. Elements with different ``data-key`` are never turned into each other,
    so a button cannot become another light's button under a finger. */
function morph(node, wanted) {
  if (node.nodeType !== wanted.nodeType || node.nodeName !== wanted.nodeName
      || node.dataset?.key !== wanted.dataset?.key) {
    node.replaceWith(wanted);
    return;
  }
  if (node.nodeType === Node.TEXT_NODE) {
    if (node.data !== wanted.data) node.data = wanted.data;
    return;
  }
  for (const { name } of [...node.attributes]) {
    if (!wanted.hasAttribute(name)) node.removeAttribute(name);
  }
  for (const { name, value } of [...wanted.attributes]) {
    if (node.getAttribute(name) !== value) node.setAttribute(name, value);
  }
  paint(node, [...wanted.childNodes]);
}

/** Makes ``parent`` contain ``wanted``. */
export function paint(parent, wanted) {
  // Drop what is gone first, so that a row above the focused one can leave without moving it.
  const keys = new Set(wanted.map((child) => child.dataset?.key).filter(Boolean));
  for (const child of [...parent.childNodes]) {
    if (child.dataset?.key && !keys.has(child.dataset.key)) child.remove();
  }
  wanted.forEach((child, i) => {
    const here = parent.childNodes[i];
    const key = child.dataset?.key;
    if (key && here?.dataset?.key !== key) parent.insertBefore(child, here ?? null);
    else if (here) morph(here, child);
    else parent.append(child);
  });
  while (parent.childNodes.length > wanted.length) parent.lastChild.remove();
}
