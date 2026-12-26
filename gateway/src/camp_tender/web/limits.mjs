/* Every warning level, in this one place. They are design choices, not facts about the coach. */

const low = (warn, crit, warnWord, critWord, advice) =>
  ({ side: 'low', warn, crit, warnWord, critWord, advice });
const high = (warn, crit) => ({
  side: 'high', warn, crit, warnWord: 'getting full', critWord: 'almost full', advice: 'Dump soon.',
});

export const LIMITS = {
  'tank.fresh': low(25, 10, 'low', 'almost empty', 'Refill soon.'),
  'tank.grey_1': high(75, 90),
  'tank.grey_2': high(75, 90),
  'tank.black': high(75, 90),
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
