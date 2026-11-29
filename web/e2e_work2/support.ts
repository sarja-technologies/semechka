// Shared steps of the Work browser tests against the real backend (playwright.work2-real.config.ts). Each test gets a person
// of its own (`person`): created by the dev server's owner through the real admin API, signed in, with nothing yet. Records a
// test needs are made through the same real API the web app uses (profiles, projects, conversations, finished runs).
import { test as base, expect, type APIRequestContext, type Locator, type Page, type PlaywrightWorkerArgs } from '@playwright/test';
import { mkdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const SHOTS = process.env.WORK2_SHOTS || path.resolve(HERE, '../../docs/work2/screenshots/integration');
mkdirSync(SHOTS, { recursive: true });
const W = '/api/work/v2';

type Creds = { url: string; email: string; password: string };
const creds = (): Creds => JSON.parse(readFileSync(process.env.WORK2_E2E_CREDS!, 'utf8'));

/** A signed-in API client: cookies of its own, and the CSRF header on unsafe methods (as the web app sends it). */
export class Api {
  constructor(readonly r: APIRequestContext, private csrf: string) {}
  private async body<T>(res: Awaited<ReturnType<APIRequestContext['get']>>, what: string): Promise<T> {
    if (!res.ok()) throw new Error(`${what}: ${res.status()} ${(await res.text()).slice(0, 300)}`);
    const t = await res.text();
    return (t ? JSON.parse(t) : null) as T;
  }
  get<T = any>(p: string) { return this.r.get(p).then((x) => this.body<T>(x, `GET ${p}`)); }
  post<T = any>(p: string, data?: unknown) { return this.r.post(p, { data: data ?? {}, headers: { 'x-csrf-token': this.csrf } }).then((x) => this.body<T>(x, `POST ${p}`)); }
  patch<T = any>(p: string, data: unknown) { return this.r.patch(p, { data, headers: { 'x-csrf-token': this.csrf } }).then((x) => this.body<T>(x, `PATCH ${p}`)); }
  del<T = any>(p: string) { return this.r.delete(p, { headers: { 'x-csrf-token': this.csrf } }).then((x) => this.body<T>(x, `DELETE ${p}`)); }
}
async function signIn(pw: PlaywrightWorkerArgs['playwright'], url: string, email: string, password: string): Promise<Api> {
  const r = await pw.request.newContext({ baseURL: url });
  const res = await r.post('/api/auth/login', { data: { email, password } });
  if (!res.ok()) throw new Error(`sign-in of ${email}: ${res.status()} ${await res.text()}`);
  const me = await (await r.get('/api/me')).json();
  return new Api(r, me.csrf);
}

export type Run = { cid: string; rid: string; status: string };
/** The person a test acts as, and the records it can make for itself through the real API. */
export class Person {
  constructor(readonly api: Api, readonly email: string) {}
  private models: { id: string; label: string }[] | null = null;
  async modelId(label: string) {
    this.models ??= await this.api.get(`${W}/models`);
    const m = this.models!.find((x) => x.label === label);
    if (!m) throw new Error(`no model ${label}`);
    return m.id;
  }
  /** A profile whose lead model is the dev server's qwen3.6-35b-a3b (the scripted router streams its reasoning). */
  async profile(name: string, o: { mode?: 'ask' | 'auto' | 'full'; [k: string]: unknown } = {}) {
    const { mode = 'auto', ...rest } = o;
    return this.api.post(`${W}/profiles`, { name, permission_mode: mode, model_prefs: { orchestrator: await this.modelId('qwen3.6-35b-a3b') }, ...rest });
  }
  project(pid: string, name: string, extra: Record<string, unknown> = {}) { return this.api.post(`${W}/profiles/${pid}/projects`, { name, ...extra }); }
  conversation(pid: string, title: string, prj: string | null = null, extra: Record<string, unknown> = {}) {
    return this.api.post(`${W}/conversations`, { profile_id: pid, ...(prj ? { project_id: prj } : {}), title, ...extra });
  }
  /** Send a message and wait (approving or denying what the run asks) until the run ends. */
  async finishedRun(o: { pid: string; prj?: string | null; text: string; cid?: string; mode?: 'ask' | 'auto' | 'full'; denyExec?: boolean }): Promise<Run> {
    const cid = o.cid ?? (await this.conversation(o.pid, o.text.slice(0, 80), o.prj ?? null)).id;
    if (o.mode) await this.api.patch(`${W}/conversations/${cid}`, { permission_mode: o.mode });
    const sent = await this.api.post(`${W}/conversations/${cid}/messages`, { text: o.text, client_msg_id: `seed-${Date.now()}-${Math.random()}` });
    const rid: string = sent.run_id, decided = new Set<string>(), t0 = Date.now();
    for (;;) {
      const r = await this.api.get(`${W}/runs/${rid}`);
      for (const a of r.approvals ?? []) {
        if (decided.has(a.id)) continue;
        decided.add(a.id);
        const deny = o.denyExec && a.tool === 'run_command';
        await this.api.post(`${W}/tool_calls/${a.id}/decision`, { decision: deny ? 'deny' : 'approve', ...(deny ? { note: 'No chart this time' } : {}) });
      }
      if (['succeeded', 'partial_success', 'failed', 'cancelled'].includes(r.status)) {
        // the answer is mirrored into the conversation right after the run ends
        await expect.poll(async () => (await this.api.get(`${W}/conversations/${cid}/messages`)).some((m: any) => m.role !== 'user' && m.run_id === rid), { timeout: 10_000 }).toBe(true);
        return { cid, rid, status: r.status };
      }
      if (Date.now() - t0 > 90_000) throw new Error(`run ${rid} still ${r.status} after 90 s`);
      await new Promise((res) => setTimeout(res, 300));
    }
  }
}

export const test = base.extend<{ person: Person }, { owner: Api }>({
  owner: [async ({ playwright }, use) => {
    const c = creds();
    const api = await signIn(playwright, c.url, c.email, c.password);
    await use(api);
    await api.r.dispose();
  }, { scope: 'worker' }],
  person: async ({ owner, playwright, page }, use) => {
    const email = `p${Date.now().toString(36)}${Math.random().toString(36).slice(2, 7)}@work2.test`;
    const password = `pw-${Math.random().toString(36).slice(2)}-${Date.now().toString(36)}`;
    await owner.post('/api/admin/users', { email, display_name: 'Test Person', password, role_id: 'platform_admin' });
    const api = await signIn(playwright, creds().url, email, password);
    await page.context().addCookies((await api.r.storageState()).cookies);
    await use(new Person(api, email));
    await api.r.dispose();
  }
});
export { expect };

export async function shot(page: Page, name: string) {
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
}
/** Open a conversation the test made, and wait for its answer. */
export async function openConversation(page: Page, cid: string) {
  await page.goto(`/work/c/${cid}`);
  await expect(page.locator('.answer').first()).toBeVisible();
}
/** Choose the permission mode in the composer. */
export async function chooseMode(page: Page, label: 'Ask' | 'Automatic' | 'Full Workspace Access') {
  await page.getByTestId('mode-chip').click();
  await page.getByRole('radio', { name: new RegExp(`^${label}`) }).click();
  if (label === 'Full Workspace Access') await page.getByRole('button', { name: 'Allow full access' }).click();
}
/** Type a message into the new-conversation composer and send it; resolves on the conversation's page. */
export async function startConversation(page: Page, text: string) {
  const box = page.getByLabel('Message', { exact: true });
  await box.fill(text);
  await box.press('Enter');
  await page.waitForURL(/\/work\/c\//);
}
export const mobile = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true };
/** Open a tab of the right panel: from the tab row when it is there, else from More (tabs that do not fit move there). */
export async function openTab(panel: Locator, name: string) {
  const tab = panel.getByRole('tab', { name, exact: true });
  if (await tab.count()) await tab.click();
  else {
    await panel.getByRole('button', { name: 'More' }).click();
    await panel.page().getByRole('menuitem', { name, exact: true }).click();
  }
  await expect(panel.getByRole('tab', { name, exact: true })).toHaveAttribute('aria-selected', 'true');
}
export async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
}
/** Approve (or deny) the waiting approval whose card mentions `text`. */
export async function decide(page: Page, text: string, d: 'Approve' | 'Deny', note?: string) {
  const card = page.locator('.ask', { hasText: text }).first();
  await expect(card).toBeVisible({ timeout: 45_000 });
  if (note) { await card.getByRole('button', { name: 'Add a note' }).click(); await card.getByRole('textbox').fill(note); }
  await card.getByRole('button', { name: d }).click();
  await expect(page.locator(`[data-approval][data-decision]`, { hasText: text }).first()).toBeVisible();
}
export const TOPIC = 'Size up the European heat pump market for 2026';
