// Pictures the person has added on this screen. Each is shown from the file on their own computer at once and sent to the server in the background; only a picture
// the server accepted (and recorded as theirs) can be used in a job. A refusal keeps its reason next to the picture.
import { errText } from '$lib/chat/thread.svelte';
import { uploadFiles } from './api';

export type TrayItem = { key: string; name: string; preview: string; state: 'uploading' | 'ready' | 'error'; id?: string; width?: number; height?: number; message?: string };
const OK = /\.(png|jpe?g|webp)$/i;
let n = 0;

/** The file name as the server keeps it (the same rule as the server's, so a refusal can be matched to its picture). */
export const safeName = (s: string) => ((s.replace(/\\/g, '/').split('/').pop() || 'file').replace(/[^A-Za-z0-9._ -]/g, '_').replace(/^[ .]+|[ .]+$/g, '').slice(0, 100) || 'file');

export class Tray {
  items = $state<TrayItem[]>([]);
  notes = $state<string[]>([]);

  get ready() { return this.items.filter((i) => i.state === 'ready'); }
  get busy() { return this.items.some((i) => i.state === 'uploading'); }
  byKey(k: string | null | undefined) { return this.items.find((i) => i.key === k) ?? null; }

  remove(key: string) {
    const i = this.items.find((x) => x.key === key);
    if (i) URL.revokeObjectURL(i.preview);
    this.items = this.items.filter((x) => x.key !== key);
  }
  clear() { for (const i of this.items) URL.revokeObjectURL(i.preview); this.items = []; this.notes = []; }

  /** Add pictures; returns the ones that were accepted. `room` is how many more the screen can hold, `maxMb` the size limit the server states. */
  async add(files: File[], room: number, maxMb: number): Promise<TrayItem[]> {
    this.notes = [];
    const made: TrayItem[] = [];
    for (const f of files) {
      if (made.length >= room) { this.notes.push(room > 0 ? `Only ${room} more picture${room === 1 ? '' : 's'} fit here; the rest were left out.` : 'No more pictures fit here.'); break; }
      if (!OK.test(f.name)) { this.notes.push(`${f.name}: only PNG, JPEG and WebP pictures work here.`); continue; }
      if (f.size > maxMb * 1048576) { this.notes.push(`${f.name}: larger than ${maxMb} MB.`); continue; }
      made.push({ key: `t${++n}`, name: safeName(f.name), preview: URL.createObjectURL(f), state: 'uploading' });
    }
    if (!made.length) return [];
    this.items = [...this.items, ...made];
    const sent = files.filter((f) => OK.test(f.name) && f.size <= maxMb * 1048576).slice(0, made.length);
    try {
      const r = await uploadFiles(sent, 'image');
      const used = new Set<number>();
      for (const it of made) {
        const ui = r.uploads.findIndex((u, i) => !used.has(i) && u.name === it.name);
        if (ui >= 0) { used.add(ui); const u = r.uploads[ui]; this.patch(it.key, { state: 'ready', id: u.id, width: u.width, height: u.height }); continue; }
        const e = r.errors.find((x) => x.name === it.name);
        this.patch(it.key, { state: 'error', message: e?.message ?? `${it.name}: the server did not accept this picture.` });
      }
    } catch (e) {
      for (const it of made) this.patch(it.key, { state: 'error', message: errText(e) });
    }
    return made.filter((m) => this.byKey(m.key)?.state === 'ready').map((m) => this.byKey(m.key)!);
  }
  private patch(key: string, p: Partial<TrayItem>) { this.items = this.items.map((i) => (i.key === key ? { ...i, ...p } : i)); }
}
