/* Every warning level, in this one place. They are design choices, not facts about the coach. */

const low = (warn, crit, warnWord, critWord, advice) =>
  ({ side: 'low', warn, crit, warnWord, critWord, advice });
const high = (warn, crit) => ({
  side: 'high', warn, crit, warnWord: 'getting full', critWord: 'full', advice: 'Dump soon.',
});

/* The coach's tanks report empty, 1/3, 2/3 or full. The owner chose the steps (2026-12-27): waste
   warns at 2/3 and is critical when full, fresh water warns at 1/3 and is critical when empty.
   Each level is set between two steps, so that 33 or 34 for a third makes no difference.
   Fuel follows fresh water. */
export const LIMITS = {
  'tank.fresh': low(50, 15, 'low', 'empty', 'Refill soon.'),
  'tank.fuel': low(50, 15, 'low', 'empty', 'Refuel soon.'),
  'tank.grey_1': high(50, 85),
  'tank.grey_2': high(50, 85),
  'tank.black': high(50, 85),
  'gx.battery.soc': {
    ...low(20, 10, 'low', 'almost empty', 'Reduce loads or restore shore power.'), name: 'Battery',
  },
};

/** 'ok', 'warn' or 'crit'. Exactly at a level is not past it. */
export function levelOf(id, value) {
  const limit = Object.hasOwn(LIMITS, id) ? LIMITS[id] : null;
  if (!limit || typeof value !== 'number') return 'ok';
  const past = (level) => (limit.side === 'low' ? value < level : value > level);
  if (past(limit.crit)) return 'crit';
  return past(limit.warn) ? 'warn' : 'ok';
}

export function levelWord(id, level) {
  if (level === 'ok') return '';
  return level === 'crit' ? LIMITS[id].critWord : LIMITS[id].warnWord;
}
