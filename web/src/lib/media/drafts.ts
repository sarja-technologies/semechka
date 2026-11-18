// What a person was writing on a generation screen: kept in this browser (per person and kind), so changing the model, opening another page or reloading
// does not lose it. Storage can be unavailable (private windows, blocked site data), so every read and write is guarded and the screen works without it.
export type Draft = { prompt?: string; negative?: string; model?: string; iphone?: boolean; scenes?: string[]; size?: string; tier?: string; at?: number };

const key = (uid: string, kind: string) => `sem.draft.${uid}.${kind}`;

export function loadDraft(uid: string, kind: string): Draft | null {
  try { const d = JSON.parse(localStorage.getItem(key(uid, kind)) ?? 'null'); return d && typeof d === 'object' ? d : null; } catch { return null; }
}
export function saveDraft(uid: string, kind: string, d: Draft): void {
  try {
    if (!d.prompt?.trim() && !d.negative?.trim() && !d.model && !d.iphone) localStorage.removeItem(key(uid, kind));
    else localStorage.setItem(key(uid, kind), JSON.stringify({ ...d, at: Date.now() }));
  } catch { /* storage unavailable */ }
}
export function clearDraft(uid: string, kind: string): void { try { localStorage.removeItem(key(uid, kind)); } catch { /* storage unavailable */ } }
