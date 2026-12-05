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
  put<T = any>(p: string, data: unknown) { return this.r.put(p, { data, headers: { 'x-csrf-token': this.csrf } }).then((x) => this.body<T>(x, `PUT ${p}`)); }
  del<T = any>(p: string) { return this.r.delete(p, { headers: { 'x-csrf-token': this.csrf } }).then((x) => this.body<T>(x, `DELETE ${p}`)); }
}
async function signIn(pw: PlaywrightWorkerArgs['playwright'], url: string, email: string, password: string): Promise<Api> {
  const r = await pw.request.newContext({ baseURL: url });
  const res = await r.post('/api/auth/login', { data: { email, password } });
  if (!res.ok()) throw new Error(`sign-in of ${email}: ${res.status()} ${await res.text()}`);
  const me = await (await r.get('/api/me')).json();
  return new Api(r, me.csrf);
}

export type Mode = 'ask' | 'auto' | 'full';
export type Run = { cid: string; rid: string; status: string };
type Sent = { cid: string; rid: string };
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
  /** What a new conversation starts with is the profile's; useMode changes it for this person's profiles, as the profile page does. */
  async useMode(mode: Mode) {
    for (const p of await this.api.get(`${W}/profiles`)) await this.api.patch(`${W}/profiles/${p.id}`, { permission_mode: mode });
  }
  /** A profile whose model is the dev server's qwen3.6-35b-a3b (the scripted router streams its reasoning), starting in
   *  `mode` (default Automatic). */
  async profile(name: string, o: { mode?: Mode; [k: string]: unknown } = {}) {
    const { mode = 'auto', ...rest } = o;
    return this.api.post(`${W}/profiles`, { name, permission_mode: mode, model_prefs: { orchestrator: await this.modelId('qwen3.6-35b-a3b') }, ...rest });
  }
  project(pid: string, name: string, extra: Record<string, unknown> = {}) { return this.api.post(`${W}/profiles/${pid}/projects`, { name, ...extra }); }
  conversation(pid: string, title: string, prj: string | null = null, extra: Record<string, unknown> = {}) {
    return this.api.post(`${W}/conversations`, { profile_id: pid, ...(prj ? { project_id: prj } : {}), title, ...extra });
  }
  /** Send a message (in `mode`, when given); resolves once its run exists, so the mode can change after it. */
  async send(o: { pid: string; prj?: string | null; text: string; cid?: string; mode?: Mode }): Promise<Sent> {
    const cid = o.cid ?? (await this.conversation(o.pid, o.text.slice(0, 80), o.prj ?? null)).id;
    if (o.mode) await this.api.patch(`${W}/conversations/${cid}`, { permission_mode: o.mode });
    const sent = await this.api.post(`${W}/conversations/${cid}/messages`, { text: o.text, client_msg_id: `seed-${Date.now()}-${Math.random()}` });
    return { cid, rid: sent.run_id };
  }
  /** Wait (approving or denying what the run asks) until the run ends. */
  async finish({ cid, rid }: Sent, o: { denyExec?: boolean } = {}): Promise<Run> {
    const decided = new Set<string>(), t0 = Date.now();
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
  /** Send a message and wait until its run ends. */
  async finishedRun(o: { pid: string; prj?: string | null; text: string; cid?: string; mode?: Mode; denyExec?: boolean }): Promise<Run> {
    return this.finish(await this.send(o), o);
  }
}

/** Stops what this person still has running when their test ends, and waits until it has ended. A run left working keeps agents in
 *  the server's six slots, so the next test's helpers would wait in the queue. A run that Stop does not end fails the test. */
async function stopRuns(api: Api) {
  const asked = new Set<string>(), t0 = Date.now();
  for (;;) {
    const got = await api.get(`${W}/runs?active=1`);
    const active: { id: string; status: string }[] = Array.isArray(got) ? got : got.runs;
    if (!active.length) return;
    if (Date.now() - t0 > 30_000) throw new Error(`still running 30 s after Stop: ${active.map((r) => r.status).join(', ')}`);
    for (const r of active.filter((x) => !asked.has(x.id))) {
      asked.add(r.id);
      // (it may end on its own just before this: the next look at the list decides)
      await api.post(`${W}/runs/${r.id}/cancel`, {}).catch(() => undefined);
    }
    await new Promise((done) => setTimeout(done, 250));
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
    await stopRuns(api);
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
/** A saved conversation with no messages yet: there is no answer to wait for, so wait for its empty page and message box. */
export async function openEmptyConversation(page: Page, cid: string) {
  await page.goto(`/work/c/${cid}`);
  await expect(page.getByText('Nothing here yet. Describe the work below.')).toBeVisible();
  await expect(page.getByLabel('Message', { exact: true })).toBeVisible();
}
/** What this person's new conversations start with (their profiles' permission choice). */
export async function useMode(person: Person, mode: Mode) { await person.useMode(mode); }
/** Type a message into the new-conversation composer and send it; resolves on the conversation's page. */
export async function startConversation(page: Page, text: string) {
  const box = page.getByLabel('Message', { exact: true });
  await box.fill(text);
  await box.press('Enter');
  await page.waitForURL(/\/work\/c\//);
}
export const mobile = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true };
/** The run's agents, opening Subagents view in the right panel (or Overview when none open). */
export async function openAgents(page: Page) {
  const batchBtn = page.getByTestId('subagent-batch').locator('button').first();
  if (await batchBtn.count()) {
    await batchBtn.click({ timeout: 30_000 });
    return;
  }
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
}
/** Open a view of the floating contextual Work right panel (Overview by default, or contextual views via Back -> strip). */
export async function openTab(panel: Locator, name: string) {
  const back = panel.getByTestId('panel-back').or(panel.getByTestId('back-to-conversation')).first();
  for (let i = 0; i < 3 && (await back.count()); i++) { await back.click(); await panel.page().waitForTimeout(50); }
  const low = name.toLowerCase();
  if (low === 'overview') return;
  if (low === 'artifacts' || low === 'outputs') {
    const showAll = panel.getByRole('button', { name: /Show all .*outputs/i });
    if (await showAll.count()) { await showAll.click(); return; }
    const firstArt = panel.locator('[data-row^="artifact:"]').first();
    if (await firstArt.count()) { await firstArt.click(); return; }
    await panel.locator('[data-panel-ctx="files"]').click().catch(() => undefined);
    return;
  }
  if (low === 'agents' || low === 'subagents') {
    const allAgents = panel.getByRole('button', { name: 'All', exact: true });
    if (await allAgents.count()) {
      await allAgents.click();
      await expect(panel.getByTestId('panel-back')).toBeVisible();
      return;
    }
    const firstAg = panel.locator('[data-agent]').first();
    if (await firstAg.count()) await firstAg.click();
    return;
  }
  if (low === 'files') {
    const fBtn = panel.locator('[data-panel-tab="files"]');
    if (await fBtn.count()) {
      await fBtn.click();
      await expect(panel.getByTestId('panel-back')).toBeVisible();
      return;
    }
  }
  if (low === 'sources') {
    const webBtn = panel.getByRole('button', { name: /^Web search/ });
    if (await webBtn.count()) {
      const viewAll = panel.getByRole('button', { name: /View all \d+ sources/i });
      if (!(await viewAll.count())) await webBtn.click();
      await panel.getByRole('button', { name: /View all \d+ sources/i }).click();
      await expect(panel.getByTestId('panel-back')).toBeVisible();
      return;
    }
  }
  const ctxBtn = panel.locator(`[data-panel-ctx="${low}"]`);
  if (await ctxBtn.count()) {
    await ctxBtn.click();
    await expect(panel.getByTestId('panel-back')).toBeVisible();
  }
}
/** The document itself never scrolls, sideways or down: the app fills the screen and only its panes scroll. */
export async function noOverflow(page: Page) {
  expect(await page.evaluate(() => { const d = document.documentElement; return [d.scrollWidth - d.clientWidth, d.scrollHeight - d.clientHeight]; })).toEqual([0, 0]);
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
