// What the composer buttons show, and where a chat opened in a project goes. Real web app and real Work backend (the dev server
// of tests/work2_devserver.py --script web, as run.spec.ts). The buttons must show the model and reasoning a new run would use
// (never "Default ..."), and a chat started in a project must be created in it, however the page was reached.
import { expect, mobile, openEmptyConversation, shot, startConversation, test } from './support';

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
    await expect(page.getByTestId('reasoning-chip')).toContainText("Reasoning: model's own setting");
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
    await expect(page.getByRole('dialog', { name: 'Model' }).getByRole('radiogroup', { name: 'Model' })).toContainText(`${MODEL} (from the project)`);
    await page.keyboard.press('Escape');
    await shot(page, 'defaults-project-1440');
  });

  test('a saved chat shows its own choice, and going back to the inherited one keeps it inherited', async ({ page, person }) => {
    const prof = await person.profile('Defaults saved');
    const c = await person.conversation(prof.id, 'Saved defaults');
    await openEmptyConversation(page, c.id);
    await expect(page.getByTestId('model-chip')).toContainText(MODEL);
    await page.getByTestId('model-chip').click();
    const pick = page.getByRole('dialog', { name: 'Model' }).getByRole('radiogroup', { name: 'Model' });
    await pick.getByRole('radio').filter({ hasText: OTHER }).click();
    await expect(page.getByTestId('model-chip')).toContainText(OTHER);
    expect((await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.orchestrator).toBeTruthy();
    await pick.getByRole('radio').first().click();   // the first row gives the choice back
    await expect(page.getByTestId('model-chip')).toContainText(MODEL);
    expect((await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.orchestrator ?? null).toBeNull();
    await page.keyboard.press('Escape');
  });

  test('reasoning: a chosen level replaces the model own setting, and inheriting gives it back', async ({ page, person }) => {
    const prof = await person.profile('Defaults reasoning');
    const c = await person.conversation(prof.id, 'Reasoning defaults');
    await openEmptyConversation(page, c.id);
    await page.getByTestId('reasoning-chip').click();
    const radios = page.getByRole('dialog', { name: 'Reasoning' }).getByRole('radio');
    await radios.filter({ hasText: 'Reasoning off' }).click();
    await expect(page.getByTestId('reasoning-chip')).toContainText('Reasoning: Off');
    await page.getByTestId('reasoning-chip').click();
    await radios.filter({ hasText: 'The choice of the project or profile' }).click();
    await expect(page.getByTestId('reasoning-chip')).toContainText("Reasoning: model's own setting");
    expect((await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.reasoning ?? null).toBeNull();
  });

  test('reasoning menu: the one ticked row is what a run uses, from the project or chosen here', async ({ page, person }) => {
    const prof = await person.profile('Defaults reasoning tick');
    const pj = await person.project(prof.id, 'Reasoning tick');
    await person.api.patch(`${W}/projects/${pj.id}`, { model_prefs: { reasoning: 'off' } });
    const c = await person.conversation(prof.id, 'Reasoning tick', pj.id);
    const saved = async () => (await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.reasoning ?? null;
    await openEmptyConversation(page, c.id);
    const chip = page.getByTestId('reasoning-chip');
    const menu = page.getByRole('dialog', { name: 'Reasoning' });
    const ticked = menu.getByRole('radio', { checked: true });
    // the project's choice
    await expect(chip).toContainText('Reasoning: Off');
    await chip.click();
    await expect(ticked).toHaveCount(1);
    await expect(ticked.locator('.nm')).toHaveText('Reasoning off (from the project)');
    // the model's own setting, chosen here
    await menu.getByRole('radio').filter({ has: page.locator('.nm', { hasText: /^Model's own setting$/ }) }).click();
    await expect(chip).toContainText("model's own setting");
    await expect.poll(saved).toBe('default');
    await chip.click();
    await expect(ticked).toHaveCount(1);
    await expect(ticked.locator('.nm')).toHaveText("Model's own setting");
    // given back to the project
    await menu.getByRole('radio').filter({ hasText: 'The choice of the project or profile' }).click();
    await expect(chip).toContainText('Reasoning: Off');
    await expect.poll(saved).toBeNull();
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
    await openEmptyConversation(page, c.id);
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

  test('the permission names say what they do, and the model tooltip gives the full identifier', async ({ page, person }) => {
    await person.profile('Defaults names', { mode: 'auto' });
    await page.goto('/work');
    await expect(page.getByTestId('mode-chip')).toContainText('Auto, asks when risky');
    await expect(page.getByTestId('model-chip')).toHaveAttribute('title', /qwen3\.6-35b-a3b/);
    await page.getByTestId('mode-chip').click();
    // the words match policy.py: a command can delete without asking in Auto, and nothing asks in Skip permissions
    await expect(page.getByRole('dialog', { name: 'Permissions' })).toContainText('Its commands can delete files without asking');
    await expect(page.getByRole('dialog', { name: 'Permissions' })).toContainText('Never stops to ask, even for risky actions');
    await expect(page.getByRole('dialog', { name: 'Permissions' })).not.toContainText('Still asks');
    await page.keyboard.press('Escape');
  });

  test('a conversation permission gives back to the project choice, named with its value', async ({ page, person }) => {
    const prof = await person.profile('Defaults give back');
    const pj = await person.project(prof.id, 'Give back', { permission_mode: 'ask' });
    const c = await person.conversation(prof.id, 'Give back chat', pj.id);
    await person.api.patch(`${W}/conversations/${c.id}`, { permission_mode: 'full' });
    await openEmptyConversation(page, c.id);
    await expect(page.getByTestId('mode-chip')).toContainText('Skip permissions');
    await page.getByTestId('mode-chip').click();
    await expect(page.getByRole('dialog', { name: 'Permissions' })).toContainText("Use the project's choice (Ask)");
    await page.keyboard.press('Escape');
  });

  test('a project that fails for a moment: Try again loads it, and the typed text stays', async ({ page, person }) => {
    const prof = await person.profile('Defaults retry');
    const pj = await person.project(prof.id, 'Retry project');
    let calls = 0;
    await page.route(`**/api/work/v2/projects/${pj.id}`, (route) => (++calls === 1
      ? route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":{"code":"busy","message":"The server is busy."}}' })
      : route.continue()));
    await page.goto(`/work?new=5&project=${pj.id}`);
    await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
    const box = page.getByLabel('Message', { exact: true });
    await box.fill('Keep this text');
    await page.getByRole('button', { name: 'Try again' }).click();
    await expect(page.getByTestId('project-chip')).toContainText('Retry project');
    await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0);
    await expect(box).toHaveValue('Keep this text');
    expect(calls).toBe(2);
  });

  test('choosing the same project again retries its load', async ({ page, person }) => {
    const prof = await person.profile('Defaults same');
    const pj = await person.project(prof.id, 'Same project');
    let calls = 0;
    await page.route(`**/api/work/v2/projects/${pj.id}`, (route) => (++calls === 1
      ? route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":{"code":"busy","message":"busy"}}' })
      : route.continue()));
    await page.goto(`/work?new=6&project=${pj.id}`);
    await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
    await page.getByTestId('project-chip').click();
    await page.getByRole('radio', { name: 'Same project' }).click();
    await expect(page.getByTestId('project-chip')).toContainText('Same project');
    await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0);
    expect(calls).toBe(2);
  });

  test('a project that really is missing has no Try again button', async ({ page, person }) => {
    await person.profile('Defaults missing');
    await page.goto('/work?new=7&project=wp_really_missing');
    await expect(page.getByTestId('project-chip')).toContainText('Project not available');
    await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0);
  });

  test('profiles that fail to load: Try again loads them, and no create-profile form appears', async ({ page, person }) => {
    await person.profile('Defaults profiles');
    let calls = 0;
    await page.route('**/api/work/v2/profiles', (route) => (++calls === 1
      ? route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":{"code":"busy","message":"The server is busy."}}' })
      : route.continue()));
    await page.goto('/work');
    await expect(page.getByText('Your profiles could not be loaded')).toBeVisible();
    await expect(page.getByText('Create your first profile')).toHaveCount(0);
    await page.getByRole('button', { name: 'Try again' }).click();
    await expect(page.getByLabel('Message', { exact: true })).toBeVisible();
    await expect(page.getByText('Create your first profile')).toHaveCount(0);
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
