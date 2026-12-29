/* Every warning level, in this one place. They are design choices, not facts about the coach. */

const low = (warn, crit, warnWord, critWord, advice) =>
  ({ side: 'low', warn, crit, warnWord, critWord, advice });
const high = (warn, crit) => ({
  side: 'high', warn, crit, warnWord: 'getting full', critWord: 'full', advice: 'Dump soon.',
});

/* The coach's tanks report empty, 1/3, 2/3 or full. Waste warns at 2/3 and
   is critical when full (the owner, 2026-12-27). Fresh water warns at 1/3 and is critical when
   empty (proposed to the owner, who did not object). Fuel follows fresh water. Each level is just
   short of its step, so that 33 or 34 for a third makes no difference. */
export const LIMITS = {
  'tank.fresh': low(40, 5, 'low', 'empty', 'Refill soon.'),
  'tank.fuel': low(40, 5, 'low', 'empty', 'Refuel soon.'),
  'tank.grey_1': high(60, 95),
  'tank.grey_2': high(60, 95),
  'tank.black': high(60, 95),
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
