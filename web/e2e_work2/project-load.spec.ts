// A direct link to a project (/work?project=...) must open the project even when the page's profile list arrives after the
// project does. The profile list is held until the project has come back from the server (or, with the fix, until it would
// have been asked for); then the project name shows with no error, the first message can be sent, and the chat is saved in
// the project. Real web app and real Work backend (the dev server of tests/work2_devserver.py --script web).
import { expect, test } from './support';

const W = '/api/work/v2';
const TEXT = 'Size the heat pump market for the board';

test('a project opened by a direct link loads when the profiles arrive late, and a chat sent there is saved in it', async ({ page, person }) => {
  const prof = await person.profile('Project load');
  const pj = await person.project(prof.id, 'Project load brief');

  // hold the profile list until the project's own response has arrived
  const projectDone = page.waitForResponse((r) => r.request().method() === 'GET' && r.url().includes(`${W}/projects/${pj.id}`), { timeout: 8_000 }).catch(() => null);
  let release!: () => void;
  const held = new Promise<void>((res) => { release = res; });
  await page.route((u) => u.pathname === `${W}/profiles`, async (route) => { await held; await route.continue(); });

  await page.goto(`/work?project=${pj.id}`);
  await projectDone;
  release();

  await expect(page.getByRole('heading', { name: 'Project load brief', level: 1 })).toBeVisible();
  await expect(page.getByTestId('project-chip')).toContainText('Project load brief');
  await expect(page.getByText('Project not available')).toHaveCount(0);
  await expect(page.getByRole('alert')).toHaveCount(0);

  await page.getByRole('textbox', { name: 'Message' }).fill(TEXT);
  await page.getByRole('button', { name: 'Send' }).click();
  await page.waitForURL(/\/work\/c\/[^/?#]+/, { timeout: 30_000 });
  const cid = new URL(page.url()).pathname.split('/').pop()!;
  await expect(page.getByText(TEXT).first()).toBeVisible();

  await expect.poll(async () => (await person.api.get(`${W}/conversations/${cid}`)).project_id, { timeout: 15_000 }).toBe(pj.id);
});
