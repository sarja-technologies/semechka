import { expect, type APIRequestContext, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { deflateSync } from 'node:zlib';
import path from 'node:path';
import { BACKEND, PY } from '../e2e/support/env';
import { PORTS, TMP } from '../playwright.studio3d.config';

export const FIX = path.join(TMP, 'fixtures');
export const SHOTS = path.join(path.dirname(new URL(import.meta.url).pathname), 'screens');
mkdirSync(FIX, { recursive: true });
mkdirSync(SHOTS, { recursive: true });

const crcTable = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
const crc = (b: Buffer) => { let c = 0xffffffff; for (const x of b) c = crcTable[(c ^ x) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
const chunk = (t: string, d: Buffer) => { const l = Buffer.alloc(4); l.writeUInt32BE(d.length); const td = Buffer.concat([Buffer.from(t), d]); const c = Buffer.alloc(4); c.writeUInt32BE(crc(td)); return Buffer.concat([l, td, c]); };
/** A real PNG with a gradient and a stripe pattern, made without any image tool. */
export function png(name: string, w = 512, h = 512, seed = 0): string {
  const out = path.join(FIX, name);
  if (existsSync(out)) return out;
  const raw = Buffer.alloc((w * 3 + 1) * h);
  for (let y = 0; y < h; y++) { raw[y * (w * 3 + 1)] = 0; for (let x = 0; x < w; x++) { const o = y * (w * 3 + 1) + 1 + x * 3; raw[o] = (x * 255 / w + seed * 40) & 255; raw[o + 1] = (y * 255 / h) & 255; raw[o + 2] = ((x >> 4) + (y >> 4)) % 2 ? 200 : 60; } }
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 2;
  writeFileSync(out, Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk('IHDR', ihdr), chunk('IDAT', deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]));
  return out;
}
/** A real textured GLB (a torus with a checker texture) made by the tests' own writer. */
export function torus(): string {
  const out = path.join(FIX, 'torus.glb');
  if (!existsSync(out)) execFileSync(PY, ['-m', 'tests.glbmaker', out], { cwd: BACKEND, env: { ...process.env, PYTHONPATH: BACKEND } });
  return out;
}
export const jpgLike = (name: string, i: number) => png(name, 640, 480, i);

export const s3d = (request: APIRequestContext, p: string, body: unknown = {}) => request.post(`http://127.0.0.1:${PORTS.s3d}${p}`, { data: body });
export const recon = (request: APIRequestContext, p: string, body: unknown = {}) => request.post(`http://127.0.0.1:${PORTS.recon}${p}`, { data: body });
export const shot = async (page: Page, name: string) => { await page.waitForTimeout(400); return page.screenshot({ path: path.join(SHOTS, `3d-${name}.png`) }); };

/** The job ids the service double knows, oldest first. */
export async function stubJobs(request: APIRequestContext): Promise<string[]> {
  const r = await request.get(`http://127.0.0.1:${PORTS.s3d}/api/jobs`, { headers: { authorization: 'Bearer s3d-test-token-7d1f0c9b5a3e44f2' } });
  return (await r.json()).map((j: any) => j.id).reverse();
}
export async function reconJobs(request: APIRequestContext): Promise<string[]> {
  return (await (await request.get(`http://127.0.0.1:${PORTS.recon}/__test/jobs`)).json()).ids;
}
export const rows = (page: Page) => page.getByTestId('history-row');
export async function openStudio(page: Page, tab = '') {
  await page.goto(`/studio3d${tab ? `?tab=${tab}` : ''}`);
  await expect(page.getByRole('heading', { name: '3D Studio', level: 1 })).toBeVisible();
}
/** A pixel hash of the viewer stage: changes when the model is drawn differently or turned. */
export async function stagePixels(page: Page) { const b = await page.locator('.v3 .stage').last().screenshot(); return (await import('node:crypto')).createHash('sha256').update(b).digest('hex'); }
