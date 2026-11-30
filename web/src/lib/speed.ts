// The "N tok/s" under a reply. The number comes from the server, which measured it (backend/semechka/speed.py): it is shown
// only when it is a real, positive figure. A missing, zero, negative or non-finite value shows nothing, never a made-up 0.

/** "27.5 tok/s", or '' when there is no real speed to show. */
export function speedText(tps: unknown): string {
  if (typeof tps !== 'number' || !Number.isFinite(tps) || tps <= 0) return '';
  const v = Math.round(tps * 10) / 10;
  return v > 0 ? `${v} tok/s` : '';   // too slow to show at one decimal: not a figure worth a 0 tok/s
}

/** The same figure as the screen reader says it: "27.5 tokens per second". '' when there is no real speed. */
export function speedWords(tps: unknown): string {
  const short = speedText(tps);
  return short ? `${short.replace(' tok/s', '')} tokens per second` : '';
}
