// What the composer buttons show, and where a chat opened in a project goes. Real web app and real Work backend (the dev server
// of tests/work2_devserver.py --script web, as run.spec.ts). The buttons must show the model and reasoning a new run would use
// (never "Default ..."), and a chat started in a project must be created in it, however the page was reached.
import { expect, mobile, openConversation, shot, startConversation, test } from './support';

const W = '/api/work/v2';
const MODEL = 'qwen3.6-35b-a3b';
const OTHER = 'olmo-json-7b';

test.describe('desktop', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('a new chat shows the real model and reasoning, before anything has run', async ({ page, person }) => {
    await person.profile('Defaults plain');
    await page.goto('/work');
    await expect(page.getByTestId('model-chip')).toContainText(MODEL);
    await expect(page.getByTestId('model-chip')).not.toContainText(/default/i);
    await expect(page.getByTestId('reasoning-chip')).toContainText("Model's own setting");
    await expect(page.getByTestId('reasoning-chip')).not.toContainText(/default/i);
    await shot(page, 'defaults-new-1440');
  });

  test('a chat in a project shows the project model and its reasoning, and the menu names the inherited choice', async ({ page, person }) => {
    const prof = await person.profile('Defaults project');
    const pj = await person.project(prof.id, 'Defaults project');
    await person.api.patch(`${W}/projects/${pj.id}`, { model_prefs: { orchestrator: await person.modelId(MODEL), reasoning: 'high' } });
    await page.goto(`/work?new=1&project=${pj.id}`);
    await expect(page.getByTestId('project-chip')).toContainText('Defaults project');
    await expect(page.getByTestId('model-chip')).toContainText(MODEL);
    await page.getByTestId('model-chip').click();
    await expect(page.getByRole('dialog', { name: 'Model' }).locator('select').first()).toContainText(`${MODEL} (from the project)`);
    await page.keyboard.press('Escape');
    await shot(page, 'defaults-project-1440');
  });

  test('a saved chat shows its own choice, and going back to the inherited one keeps it inherited', async ({ page, person }) => {
    const prof = await person.profile('Defaults saved');
    const c = await person.conversation(prof.id, 'Saved defaults');
    await openConversation(page, c.id);
    await expect(page.getByTestId('model-chip')).toContainText(MODEL);
    await page.getByTestId('model-chip').click();
    const pick = page.getByRole('dialog', { name: 'Model' }).locator('select').first();
    await pick.selectOption({ label: OTHER });
    await expect(page.getByTestId('model-chip')).toContainText(OTHER);
    expect((await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.orchestrator).toBeTruthy();
    await pick.selectOption({ index: 0 });
    await expect(page.getByTestId('model-chip')).toContainText(MODEL);
    expect((await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.orchestrator ?? null).toBeNull();
    await page.keyboard.press('Escape');
  });

  test('reasoning: a chosen level replaces the model own setting, and inheriting gives it back', async ({ page, person }) => {
    const prof = await person.profile('Defaults reasoning');
    const c = await person.conversation(prof.id, 'Reasoning defaults');
    await openConversation(page, c.id);
    await page.getByTestId('reasoning-chip').click();
    const radios = page.getByRole('dialog', { name: 'Reasoning' }).getByRole('radio');
    await radios.filter({ hasText: 'Reasoning off' }).click();
    await expect(page.getByTestId('reasoning-chip')).toContainText('Reasoning off');
    await page.getByTestId('reasoning-chip').click();
    await radios.filter({ hasText: 'The choice of the project or profile' }).click();
    await expect(page.getByTestId('reasoning-chip')).toContainText("Model's own setting");
    expect((await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.reasoning ?? null).toBeNull();
  });

  test('a project chat is created in its project, and the project is still there after a reload and Back/Forward', async ({ page, person }) => {
    const prof = await person.profile('Defaults ways in');
    const pj = await person.project(prof.id, 'Ways in');
    await page.goto('/work');
    await page.goto(`/work?new=1&project=${pj.id}`);
    await expect(page.getByTestId('project-chip')).toContainText('Ways in');
    await page.reload();
    await expect(page.getByTestId('project-chip')).toContainText('Ways in');
    await page.goBack();
    await page.goForward();
    await expect(page.getByTestId('project-chip')).toContainText('Ways in');
    await startConversation(page, 'Check the ways in');
    const cid = page.url().split('/work/c/')[1];
    await expect(page.locator('a.proj')).toContainText('Ways in');
    expect((await person.api.get(`${W}/conversations/${cid}`)).project_id).toBe(pj.id);
  });

  test('an existing project chat opened by a direct link shows its own project', async ({ page, person }) => {
    const prof = await person.profile('Defaults link');
    const pj = await person.project(prof.id, 'Linked project');
    const c = await person.conversation(prof.id, 'Linked chat', pj.id);
    await openConversation(page, c.id);
    await expect(page.locator('a.proj')).toContainText('Linked project');
    await shot(page, 'defaults-saved-1440');
  });

  test('"No project" works when chosen, and a missing project never makes a chat somewhere else', async ({ page, person }) => {
    const prof = await person.profile('Defaults none');
    const pj = await person.project(prof.id, 'Chosen away');
    await page.goto(`/work?new=1&project=${pj.id}`);
    await expect(page.getByTestId('project-chip')).toContainText('Chosen away');
    await page.getByTestId('project-chip').click();
    await page.getByRole('radio', { name: /^No project/ }).click();
    await expect(page.getByTestId('project-chip')).toContainText('No project');
    await startConversation(page, 'Plain chat');
    const cid = page.url().split('/work/c/')[1];
    expect((await person.api.get(`${W}/conversations/${cid}`)).project_id ?? null).toBeNull();

    await page.goto('/work?new=2&project=wp_does_not_exist');
    await expect(page.getByTestId('project-chip')).toContainText('Project not available');
    const box = page.getByLabel('Message', { exact: true });
    await box.fill('Should not be created');
    await box.press('Enter');
    await expect(page.locator('.err', { hasText: 'does not exist' }).first()).toBeVisible();
    await expect(page).toHaveURL(/\/work\?new=2/);
  });

  test('switching profile: a project of another profile opens with its own profile', async ({ page, person }) => {
    await person.profile('Defaults A');
    const b = await person.profile('Defaults B');
    const pj = await person.project(b.id, 'Only in B');
    await page.goto(`/work?new=3&project=${pj.id}`);
    await expect(page.getByTestId('project-chip')).toContainText('Only in B');
    await startConversation(page, 'Made in profile B');
    const cid = page.url().split('/work/c/')[1];
    const made = await person.api.get(`${W}/conversations/${cid}`);
    expect(made.profile_id).toBe(b.id);
    expect(made.project_id).toBe(pj.id);
  });
});

test.describe('phone', () => {
  test.use(mobile);

  test('the composer buttons stay on one line and read in full', async ({ page, person }) => {
    const prof = await person.profile('Defaults phone');
    const pj = await person.project(prof.id, 'A long project name for the phone check');
    await page.goto(`/work?new=4&project=${pj.id}`);
    await expect(page.getByTestId('model-chip')).toContainText(MODEL);
    const model = page.getByTestId('model-chip');
    await expect(model).toHaveAttribute('title', new RegExp(MODEL));
    await shot(page, 'defaults-project-390');
  });
});
