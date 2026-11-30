// Work's left sidebar and new chat page (agent 8): projects, profiles and chats have their own icons, only one row looks open
// (the open chat, or the open agent under Running agents), an agent's row still opens its chat, symbols in names show as a
// person reads them while renaming starts from the saved title, the new chat names its project as the message box does, and
// the page never scrolls at 390, 900, 1000 or 1440 px. Uses the [[watch]] scripted agents and the shared helpers.
import { expect, noOverflow, startConversation, test } from './support';

const W = '/api/work/v2';
const PNAME = 'Heat #2 *pump* plan';
const PLAIN = 'Heat #2 pump plan';
const TITLE = 'Loose **bold** chat #5';

/** #rrggbb as the rgb() string the browser reports for a computed colour. */
function rgb(hex: string) {
  const n = parseInt(hex.trim().replace('#', ''), 16);
  return `rgb(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255})`;
}

test('projects, profiles and chats each have their own icon, and the project folder is in the accent colour', async ({ page, person }) => {
  const prof = await person.profile('Look eight icons', { mode: 'full' });
  const pj = await person.project(prof.id, PNAME);
  const cid = (await person.conversation(prof.id, 'Chat in a project', pj.id)).id;
  await page.goto('/work');
  const row = page.locator(`[data-project="${pj.id}"]`);
  await expect(row).toBeVisible();
  if ((await row.getAttribute('aria-expanded')) !== 'true') await row.click();

  const accent = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--accent'));
  await expect.poll(() => row.locator('.pic svg').evaluate((el) => getComputedStyle(el).color)).toBe(rgb(accent));
  await expect(page.locator(`[data-id="${cid}"] .cic svg`)).toHaveCount(1);
  // the profile switcher's icon is not the project's folder
  const profileIcon = await page.getByTestId('profile-switcher').locator('svg').first().innerHTML();
  expect(profileIcon).not.toBe(await row.locator('.pic svg').innerHTML());
});

test('only one row looks open: the open chat, or the open agent under Running agents, and picking an agent opens its chat', async ({ page, person }) => {
  await person.profile('Look eight open', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  const side = page.getByTestId('running-agents');
  const sidebar = page.locator('aside.side');
  await expect(side.getByRole('button')).toHaveCount(3, { timeout: 30_000 });

  // the open chat is the only open row
  await expect(sidebar.locator('.it.on')).toHaveCount(1);
  await expect(sidebar.locator('[aria-current="page"]')).toHaveCount(1);

  // picking an agent opens its chat, and then only the agent's row looks open
  await side.getByRole('button', { name: /Write the page/ }).click();
  await expect(page.getByTestId('agent-detail')).toContainText('Write the page');
  await expect(side.getByRole('button', { name: /Write the page/ })).toHaveAttribute('aria-current', 'true');
  await expect(sidebar.locator('.it.on')).toHaveCount(0);
  await expect(sidebar.locator('[aria-current="page"]')).toHaveCount(0);

  // back to the conversation: its row is open again
  await page.getByTestId('back-to-conversation').click();
  await expect(page.getByTestId('agent-detail')).toBeHidden();
  await expect(sidebar.locator('.it.on')).toHaveCount(1);
  await expect(side.getByRole('button', { name: /Write the page/ })).not.toHaveAttribute('aria-current', 'true');
});

test('symbols show as a person reads them, and renaming starts from the saved title', async ({ page, person }) => {
  const prof = await person.profile('Look eight names', { mode: 'full' });
  const cid = (await person.conversation(prof.id, TITLE, null)).id;
  await page.goto('/work');
  const row = page.locator(`[data-id="${cid}"]`);
  await expect(row.locator('.tt')).toHaveText('Loose bold chat #5');
  await expect(row).toHaveAttribute('title', 'Loose bold chat #5');

  await page.getByRole('button', { name: 'Actions for Loose bold chat #5' }).click();
  await page.getByRole('menuitem', { name: 'Rename' }).click();
  await expect(page.getByRole('textbox', { name: 'Conversation name' })).toHaveValue(TITLE);
  await page.keyboard.press('Escape');
  expect((await person.api.get(`${W}/conversations/${cid}`)).title).toBe(TITLE);

  // search finds the chat by what is shown and by what is saved
  await page.getByLabel('Search projects and conversations').fill('bold chat');
  await expect(row).toBeVisible();
  await page.getByLabel('Search projects and conversations').fill('**bold**');
  await expect(row).toBeVisible();
});

test('a new chat names its project as the message box does, and the box has the focus on a desktop screen', async ({ page, person }) => {
  const prof = await person.profile('Look eight new chat', { mode: 'full' });
  const pj = await person.project(prof.id, PNAME, { brief: 'A **plan** for the *board*' });
  await page.goto(`/work?project=${pj.id}`);
  await expect(page.getByRole('heading', { name: PLAIN, level: 1 })).toBeVisible();
  await expect(page.getByTestId('project-chip')).toContainText(PLAIN);
  await expect(page.getByText('*pump*')).toHaveCount(0);
  await expect(page.locator('.brief strong')).toHaveText('plan');
  await expect(page.getByRole('textbox', { name: 'Message' })).toBeFocused();
});

for (const width of [390, 900, 1000, 1440]) {
  test.describe(`at ${width} px`, () => {
    test.use({ viewport: { width, height: 800 } });
    test('the page never scrolls, the sidebar list scrolls in its own box, and the sheet opens and closes', async ({ page, person }) => {
      const prof = await person.profile(`Look eight width ${width}`, { mode: 'full' });
      for (let i = 0; i < 25; i++) await person.conversation(prof.id, `Chat number ${i} with a long title to fill the list`, null);
      await page.goto('/work');
      const sidebar = page.locator('aside.side');
      await expect(page.locator('.lists')).toHaveCSS('overflow-y', 'auto');
      if (width < 900) {
        await expect(sidebar).toHaveCSS('visibility', 'hidden');
        await page.keyboard.press('Control+Shift+S');
        await expect(sidebar).toHaveClass(/sheet/);
        await expect(sidebar).toHaveCSS('visibility', 'visible');
        await noOverflow(page);
        await sidebar.getByRole('button', { name: 'Close' }).click();
        await expect(sidebar).toHaveCSS('visibility', 'hidden');
      }
      await noOverflow(page);
    });
  });
}
