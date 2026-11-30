// Work in the app shell on the real backend: the Work tab is in the navigation when the server offers Work, Chat has no
// Chat | Work switch, a person without a profile is asked to create one, and phones get the sidebar and panel as sheets.
import { expect, mobile, noOverflow, openTab, test, TOPIC } from './support';

test('Work is in the navigation and Chat has no Chat | Work switch', async ({ page, person }) => {
  await person.profile('Market research');
  await page.goto('/chat');
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Work' })).toBeVisible();
  await expect(page.getByTestId('mode-switch')).toHaveCount(0);
  await expect(page.getByRole('radiogroup', { name: 'Mode of this conversation' })).toHaveCount(0);
  await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Work' }).click();
  await expect(page).toHaveURL(/\/work$/);
  await expect(page.getByTestId('profile-switcher')).toContainText('Market research');
  // an old Work Mode link lands on the new screen
  await page.goto('/chat?new=1&mode=work');
  await expect(page).toHaveURL(/\/work/);
});

test('first profile: the empty state is one form around the primary action', async ({ page, person }) => {
  await page.goto('/work');
  await expect(page.getByRole('heading', { name: 'Create your first profile' })).toBeVisible();
  await page.getByLabel('Name').fill('Acme research');
  await page.getByRole('button', { name: 'Create profile' }).click();
  await expect(page.getByTestId('profile-switcher')).toContainText('Acme research');
  await expect(page.getByLabel('Message', { exact: true })).toBeVisible();
  expect((await person.api.get('/api/work/v2/profiles')).map((p: any) => p.name)).toEqual(['Acme research']);
});

test.describe('phone', () => {
  test.use(mobile);
  test('sidebar and panel are sheets on a phone', async ({ page, person }) => {
    const p = await person.profile('Market research', { mode: 'auto' });
    const j = await person.project(p.id, 'Heat pumps 2026');
    await person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC });
    await page.goto('/work');
    await page.getByRole('button', { name: 'Show conversations' }).click();
    const side = page.getByRole('complementary', { name: 'Work' });
    await expect(side).toBeVisible();
    await page.getByRole('button', { name: 'Heat pumps 2026', exact: true }).click();
    await page.getByRole('link', { name: /Size up the European heat pump market/ }).click();
    await expect(side).toBeHidden();
    await expect(page.locator('.answer table')).toBeVisible();
    await page.getByTestId('panel-toggle').click();
    const panel = page.getByTestId('right-panel');
    await expect(panel).toBeVisible();
    const box = (await panel.boundingBox())!;
    expect(Math.round(box.width)).toBe(390);
    expect(Math.round(box.height)).toBeGreaterThan(800);
    await openTab(panel, 'Sources');
    await expect(panel.locator('ol[aria-label="Sources"] > li')).toHaveCount(4);
    await panel.getByRole('button', { name: 'Close the panel' }).click();
    await expect(panel).toBeHidden();
    const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(over).toBe(0);
  });

  test('a composer menu opens above the composer, so the chip that opened it stays in view and closes it', async ({ page, person }) => {
    const p = await person.profile('Market research');
    const c = await person.conversation(p.id, 'Heat pump noise rules');
    for (const [url, chip, name] of [['/work', 'project-chip', 'Project'], ['/work', 'model-chip', 'Model'], [`/work/c/${c.id}`, 'model-chip', 'Model']]) {
      await page.goto(url);
      await expect(page.getByTestId('model-chip')).toContainText('qwen3.6-35b-a3b');
      await page.getByTestId(chip).tap();
      const pop = page.getByRole('dialog', { name, exact: true });
      await expect(pop).toBeVisible();
      const menu = (await pop.boundingBox())!, box = (await page.locator('.wc .box').boundingBox())!;
      expect(menu.y).toBeGreaterThanOrEqual(0);
      expect(menu.y + menu.height).toBeLessThanOrEqual(box.y);
      expect(menu.x).toBeGreaterThanOrEqual(0);
      expect(menu.x + menu.width).toBeLessThanOrEqual(390);
      await page.getByTestId(chip).tap();   // Playwright refuses to tap a covered control
      await expect(pop).toHaveCount(0);
    }
  });
});

test('a conversation that does not exist says so', async ({ page, person }) => {
  await person.profile('Market research');
  await page.goto('/work/c/wcv_missing');
  await expect(page.getByRole('heading', { name: 'This conversation does not exist' })).toBeVisible();
  await page.getByRole('link', { name: 'Start a new one' }).click();
  await expect(page.getByRole('heading', { name: 'New conversation' })).toBeVisible();
});

test('the settings pages scroll inside the app, never the whole document', async ({ page, person }) => {
  const p = await person.profile('Market research');
  const j = await person.project(p.id, 'Heat pumps 2026');
  await person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC });   // a finished task: its status has a hidden "Done"
  for (const size of [{ width: 390, height: 844 }, { width: 1440, height: 900 }]) {
    await page.setViewportSize(size);
    await page.goto(`/work/p/${j.id}`);
    await expect(page.locator('#history').getByRole('link', { name: /Size up the European heat pump market/ })).toBeVisible();
    await noOverflow(page);
    await page.goto(`/work/profile/${p.id}`);
    await expect(page.getByRole('heading', { name: 'Market research', level: 1 })).toBeVisible();
    await noOverflow(page);
  }
});
