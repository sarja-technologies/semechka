// Pure helpers for Yaob web search (contract yaob-origin/1): the three modes, the status line, and how a reply's
// [n] citation markers are split around the sources that exist. No DOM and no network, so node --test runs them.

export type WebMode = 'auto' | 'on' | 'off';
export const WEB_MODES: { id: WebMode; label: string; note: string }[] = [
  { id: 'auto', label: 'Auto', note: 'Searches when a question needs current or outside information' },
  { id: 'on', label: 'On', note: 'Always ready to search, and searches when you ask' },
  { id: 'off', label: 'Off', note: 'Never searches the web' }
];

export const asMode = (v: unknown): WebMode => (v === 'on' || v === 'off' ? v : 'auto');

/** A status line for what the system reports it is doing before it writes. Unknown states say nothing. */
export function activityText(a: { state: string; query?: string; count?: number } | null | undefined): string {
  if (!a) return '';
  if (a.state === 'searching_web') return 'Searching the web…';
  if (a.state === 'reading_sources') return a.count ? `Reading ${a.count} source${a.count === 1 ? '' : 's'}…` : 'Reading sources…';
  if (a.state === 'verifying') return 'Checking the answer…';
  return '';
}

// Matches [1], [1, 2], [1, 3-5], [2–4] (up to 3-digit source numbers; 4-digit years like [2026] are ignored).
const CITE = /\[(\d{1,3}(?:\s*(?:[,;]|[-–])\s*\d{1,3})*)\]/g;
export const HAS_CITE = /\[\d{1,3}(?:\s*(?:[,;]|[-–])\s*\d{1,3})*\]/;

function expandCiteSpec(spec: string, have: Set<number>): number[] | null {
  const nums: number[] = [];
  for (const part of spec.split(/\s*[,;]\s*/)) {
    const m = /^(\d{1,3})\s*[-–]\s*(\d{1,3})$/.exec(part);
    if (m) {
      const a = Number(m[1]), b = Number(m[2]);
      if (b < a || b - a > 12) return null;
      for (let k = a; k <= b; k++) {
        if (!have.has(k)) return null;
        if (!nums.includes(k)) nums.push(k);
      }
    } else if (/^\d{1,3}$/.test(part)) {
      const n = Number(part);
      if (!have.has(n)) return null;
      if (!nums.includes(n)) nums.push(n);
    } else {
      return null;
    }
  }
  return nums.length ? nums : null;
}

/** Splits text around [n], [a, b] and [a-b] markers whose source numbers exist: strings stay as they are, numbers become links.
 *  Returns null when nothing would change. */
export function citeParts(text: string, have: Set<number>): (string | number)[] | null {
  if (!have.size || !HAS_CITE.test(text)) return null;
  const out: (string | number)[] = [];
  let last = 0;
  for (const m of text.matchAll(CITE)) {
    const nums = expandCiteSpec(m[1], have);
    if (!nums) continue;
    const at = m.index ?? 0;
    if (at > last) out.push(text.slice(last, at));
    for (const n of nums) out.push(n);
    last = at + m[0].length;
  }
  if (last === 0) return null;
  if (last < text.length) out.push(text.slice(last));
  return out;
}
