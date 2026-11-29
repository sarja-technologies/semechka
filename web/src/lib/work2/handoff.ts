// The first message of a new conversation: the new-conversation screen creates the conversation, leaves the message here and
// opens the conversation, which sends it once it has loaded (so the run is followed from its first event). In memory only.
import type { Delivery } from './types';

export type Handoff = { text: string; kind: Delivery; files: { file: File; to: 'conversation' | 'knowledge' }[] };
const box = new Map<string, Handoff>();
export const leave = (cid: string, h: Handoff) => void box.set(cid, h);
export function take(cid: string): Handoff | null { const h = box.get(cid) ?? null; box.delete(cid); return h; }
