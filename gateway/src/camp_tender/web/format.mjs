/* Numbers and ages as text. */

export function number(value, digits = 0) {
  const text = Math.abs(value).toLocaleString('en-US', {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
  const isZero = !/[1-9]/.test(text);
  return (value < 0 && !isZero ? '\u2212' : '') + text;
}

export function duration(ms) {
  const seconds = Math.floor(ms / 1000);
  if (seconds < 120) return `${seconds} s`;
  if (seconds < 7200) return `${Math.floor(seconds / 60)} min`;
  return `${Math.floor(seconds / 3600)} h`;
}

/** A tank's level in the coach's own steps, or null if it is not one of them. A sensor that
    knows only thirds must not look as if it knew percent. */
export function tankStep(value) {
  if (value === 0) return 'Empty';
  if (value === 100) return 'Full';
  if (Math.abs(value - 100 / 3) < 1) return '1/3';
  return Math.abs(value - 200 / 3) < 1 ? '2/3' : null;
}

/** A reading's value as text, with its unit. For sentences, not for the figures on screen. */
export function valueText(field, value) {
  if (typeof value === 'boolean') return (field.words ?? ['yes', 'no'])[value ? 0 : 1];
  if (typeof value === 'number') {
    const step = field.id?.startsWith('tank.') ? tankStep(value) : null;
    if (step) return step;
    return `${number(value, field.digits)}${field.unit ? ` ${field.unit}` : ''}`;
  }
  return String(value);
}
