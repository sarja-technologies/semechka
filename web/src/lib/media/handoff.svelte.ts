// A picture chosen somewhere else (the Library, a result) to be used as the source in the Chat composer (or the Video editor) it is about to open.
import type { Asset } from './assets';
export const handoff = $state<{ image: Asset | null; video: Asset | null }>({ image: null, video: null });
