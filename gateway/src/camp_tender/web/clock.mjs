/* A monotonic clock that also counts sleep.

   performance.now() never runs backwards, but on some phones it stands still while the device
   sleeps. An hour-old reading would then look a second old. The wall clock is used only to
   notice such a gap, and can only make things older, never fresher. */

export const GAP_MS = 2000;

export function steadyClock(monotonic, wall) {
  let lastMonotonic = monotonic();
  let lastWall = wall();
  let asleep = 0;
  return () => {
    const m = monotonic();
    const w = wall();
    const gap = w - lastWall - (m - lastMonotonic);
    if (gap > GAP_MS) asleep += gap;
    lastMonotonic = m;
    lastWall = w;
    return m + asleep;
  };
}
