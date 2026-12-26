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

/** A reading's value as text, with its unit. For sentences, not for the figures on screen. */
export function valueText(field, value) {
  if (typeof value === 'boolean') return (field.words ?? ['yes', 'no'])[value ? 0 : 1];
  if (typeof value === 'number') {
    return `${number(value, field.digits)}${field.unit ? ` ${field.unit}` : ''}`;
  }
  return String(value);
}
