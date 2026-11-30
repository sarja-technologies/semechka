// Profile and project settings on the real backend: plain forms saved together (the profile's one Model choice; the project
// has no permission or model sections since 0.22.1), then knowledge, memory review (a memory the
// run proposed, accept, edit, delete), decisions, findings, history and archiving, each acting at once. Also the sidebar:
// profile switcher, new project, rename and delete a conversation.
import { expect, test, TOPIC } from './support';

const W = '/api/work/v2';

test('profile settings: save the form and its one Model choice, knowledge note, memory accept, edit and delete', async ({ page, person }) => {
  const p = await person.profile('Market research', { mode: 'auto' });
  const j = await person.project(p.id, 'Heat pumps 2026');
  // a finished run: the memory proposer suggests what to remember from it
  await person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC });
  const tables = await person.api.post(`${W}/profiles/${p.id}/memories`, { text: 'Prefers tables for comparisons.', kind: 'preference' });
  await person.api.post(`${W}/profiles/${p.id}/memories`, { text: 'Ground-source pumps are out of scope.', kind: 'context' });
  expect(tables.status).toBe('active');

  await page.goto('/work');
  await page.getByTestId('profile-switcher').click();
  await page.getByRole('menuitem', { name: 'Profile settings' }).click();
  await expect(page.getByRole('heading', { name: 'Market research', level: 1 })).toBeVisible();
  const save = page.getByRole('button', { name: 'Save changes' });
  await expect(save).toHaveCount(0); // the save bar appears only once something changed
  // one Model choice (the orchestrator, which picks every other model itself), and no per-role choices
  const model = page.locator('#models').getByRole('radiogroup', { name: 'Model' });   // one row per model, with its logo
  await expect(page.locator('#models select')).toHaveCount(1);   // the context size (only the one select is left)
  await expect(model.locator('[role="radio"][aria-checked="true"]')).toContainText('qwen3.6-35b-a3b');
  expect((await model.getByRole('radio').allTextContents()).join('|')).not.toContain('notools-12b');
  await expect(page.getByRole('navigation', { name: 'Sections' }).getByRole('link')).toHaveText(['About', 'Model', 'Research', 'Execution', 'Permissions', 'Knowledge', 'Memory', 'Archive']);
  await expect(page.getByRole('radiogroup', { name: 'Permissions' }).getByRole('radio')).toHaveCount(3);
  await page.getByLabel('Instructions').fill('Answer in plain English. Cite every claim with its source.');
  await page.getByLabel('Depth').selectOption('deep');
  await model.getByRole('radio').filter({ hasText: 'olmo-json-7b' }).click();
  await expect(page.locator('#models').getByRole('list', { name: 'What olmo-json-7b can do' })).toBeVisible();
  await expect(save).toBeEnabled();
  await save.click();
  await expect(page.getByText('Profile saved')).toBeVisible();
  const olmo = await person.modelId('olmo-json-7b');
  expect((await person.api.get(`${W}/profiles/${p.id}`)).model_prefs?.orchestrator).toBe(olmo);
  await page.reload();
  await expect(page.getByLabel('Instructions')).toHaveValue('Answer in plain English. Cite every claim with its source.');
  await expect(page.getByLabel('Depth')).toHaveValue('deep');
  await expect(model.getByRole('radio', { checked: true })).toHaveCount(1);
  await expect(model.getByRole('radio', { checked: true }).locator('.tn')).toHaveText('olmo-json-7b');
  await expect(save).toHaveCount(0);
  // and the composer uses it
  await page.goto('/work');
  await expect(page.getByTestId('model-chip')).toContainText('olmo-json-7b');
  await page.goto(`/work/profile/${p.id}`);

  // knowledge: a note, indexed by the server
  await page.getByRole('button', { name: 'Add a note' }).click();
  const dlg = page.getByRole('dialog', { name: 'Add a note' });
  await dlg.getByLabel('Title').fill('Price policy');
  await dlg.getByLabel('Text').fill('List prices include installation.');
  await dlg.getByRole('button', { name: 'Add note' }).click();
  const note = page.locator('#knowledge li', { hasText: 'Price policy' });
  await expect(note).toBeVisible();
  await expect(note).toContainText(/Indexed|Indexing/);

  // memory review: the run's proposal is accepted; another memory is edited, a third deleted
  const memory = page.locator('#memory');
  const proposed = memory.locator('[data-testid="memory"][data-status="proposed"]');
  await expect(proposed).toHaveCount(1);
  await expect(proposed).toContainText('Prefers sources from 2026 or later.');
  await proposed.getByRole('button', { name: 'Accept' }).click();
  await expect(memory.locator('[data-status="active"]', { hasText: 'Prefers sources from 2026 or later.' })).toBeVisible();
  await expect(proposed).toHaveCount(0);
  await memory.locator('[data-testid="memory"]', { hasText: 'Prefers tables' }).getByRole('button', { name: 'Edit this memory' }).click();
  await memory.getByLabel('Memory text').fill('Prefers tables for comparisons of more than two items.');
  await memory.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(memory.getByText('Prefers tables for comparisons of more than two items.')).toBeVisible();
  await memory.locator('[data-testid="memory"]', { hasText: 'Ground-source' }).getByRole('button', { name: 'Delete this memory' }).click();
  await page.getByRole('dialog', { name: 'Delete this memory?' }).getByRole('button', { name: 'Delete memory' }).click();
  await expect(memory.getByText('Ground-source')).toHaveCount(0);
  // what the server now holds
  const mem = await person.api.get(`${W}/profiles/${p.id}/memories`);
  expect(mem.map((m: any) => [m.text, m.status]).sort()).toEqual([['Prefers sources from 2026 or later.', 'active'], ['Prefers tables for comparisons of more than two items.', 'active']]);
});

test('project settings: brief (no permission or model sections), decisions, findings, history; archive', async ({ page, person }) => {
  const p = await person.profile('Market research', { mode: 'auto' });
  const j = await person.project(p.id, 'Heat pumps 2026');
  await person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC });
  await person.api.post(`${W}/projects/${j.id}/decisions`, { title: 'Currency', decision: 'All amounts in euros.' });
  await person.api.post(`${W}/projects/${j.id}/knowledge`, { title: 'Installer list', text: 'Twelve installers in the Helsinki region.' });

  await page.goto(`/work/p/${j.id}`);
  await expect(page.getByRole('heading', { name: 'Heat pumps 2026', level: 1 })).toBeVisible();
  // the project chooses neither a permission mode nor models: runs get the administrator's mode and the profile's model
  await expect(page.getByRole('navigation', { name: 'Sections' }).getByRole('link')).toHaveText(['Brief', 'Knowledge', 'Files', 'Decisions', 'Findings', 'Artifacts', 'Memory', 'Task history', 'Archive']);
  await expect(page.locator('#permissions, #models')).toHaveCount(0);
  await expect(page.getByRole('radiogroup')).toHaveCount(0);
  await expect(page.getByText(/Permission mode|Full Workspace Access|Same as the profile/)).toHaveCount(0);
  await expect(page.locator('#project-form select')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Save changes' })).toHaveCount(0);
  await page.getByLabel('Objectives').fill('Rank the three markets, with evidence.');
  await page.getByRole('button', { name: 'Save changes' }).click();
  await expect(page.getByText('Project saved')).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Objectives')).toHaveValue('Rank the three markets, with evidence.');
  await expect(page.getByRole('button', { name: 'Save changes' })).toHaveCount(0);
  expect((await person.api.get(`${W}/projects/${j.id}`)).objectives).toBe('Rank the three markets, with evidence.');

  await page.getByRole('button', { name: 'Record a decision' }).click();
  const dlg = page.getByRole('dialog', { name: 'Record a decision' });
  await dlg.getByLabel('Title').fill('Report format');
  await dlg.getByLabel('Decision').fill('One page per country.');
  await dlg.getByRole('button', { name: 'Record decision' }).click();
  await expect(page.locator('#decisions').getByText('Report format', { exact: true })).toBeVisible();
  const status = page.getByLabel('Status of Currency');
  const next = (await status.inputValue()) === 'superseded' ? 'active' : 'superseded';
  await status.selectOption(next);
  await expect.poll(async () => (await person.api.get(`${W}/projects/${j.id}/decisions`)).find((d: any) => d.title === 'Currency')?.status).toBe(next);

  for (const h of ['Verified', 'Conflicting', 'Assumptions', 'Open questions']) await expect(page.locator('#findings').getByRole('heading', { name: h })).toBeVisible();
  await expect(page.locator('#history').getByRole('link', { name: /Size up the European heat pump market/ })).toBeVisible();
  await expect(page.locator('#knowledge li', { hasText: 'Installer list' })).toContainText(/Indexed|Indexing/);
  await expect(page.locator('#artifacts').getByText('European heat pumps 2026')).toBeVisible();

  await page.getByRole('button', { name: 'Archive project…' }).click();
  await page.getByRole('dialog', { name: 'Archive this project?' }).getByRole('button', { name: 'Archive project' }).click();
  await page.waitForURL(/\/work(\?|$)/);
  await expect(page.getByRole('button', { name: 'Heat pumps 2026', exact: true })).toHaveCount(0);
  expect((await person.api.get(`${W}/projects/${j.id}`)).status).toBe('archived');
});

test('sidebar: switch profile, new project, rename and delete a conversation', async ({ page, person }) => {
  const work = await person.profile('Market research', { mode: 'auto' });
  const j = await person.project(work.id, 'Heat pumps 2026');
  await person.conversation(work.id, 'Clean up the installer price list', j.id);
  const home = await person.profile('Personal', { mode: 'ask' });
  await person.conversation(home.id, 'Plan a weekend in Turku');

  await page.goto('/work');
  await expect(page.getByTestId('profile-switcher')).toContainText('Market research');
  await page.getByTestId('profile-switcher').click();
  await page.getByRole('menuitemradio', { name: 'Personal' }).click();
  await expect(page.getByTestId('profile-switcher')).toContainText('Personal');
  await expect(page.getByRole('link', { name: 'Plan a weekend in Turku' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Clean up the installer price list' })).toHaveCount(0);

  await page.getByRole('button', { name: 'New project' }).click();
  const dlg = page.getByRole('dialog', { name: 'New project' });
  await dlg.getByLabel('Name').fill('Summer house');
  await dlg.getByRole('button', { name: 'Create project' }).click();
  await expect(page.getByRole('heading', { name: 'Summer house' })).toBeVisible();
  await expect(page.getByTestId('project-chip')).toContainText('Summer house');
  expect((await person.api.get(`${W}/profiles/${home.id}/projects`)).map((x: any) => x.name)).toContain('Summer house');

  const row = page.getByRole('link', { name: 'Plan a weekend in Turku' });
  await row.hover();
  await page.getByRole('button', { name: 'Actions for Plan a weekend in Turku' }).click();
  await page.getByRole('menuitem', { name: 'Rename' }).click();
  const name = page.getByLabel('Conversation name');
  await name.fill('Weekend in Turku, June');
  await name.press('Enter');
  await expect(page.getByRole('link', { name: 'Weekend in Turku, June' })).toBeVisible();
  await page.getByRole('button', { name: 'Actions for Weekend in Turku, June' }).click();
  await page.getByRole('menuitem', { name: 'Delete…' }).click();
  await page.getByRole('dialog', { name: 'Delete this conversation?' }).getByRole('button', { name: 'Delete conversation' }).click();
  await expect(page.getByRole('link', { name: 'Weekend in Turku, June' })).toHaveCount(0);
  expect((await person.api.get(`${W}/conversations?profile_id=${home.id}`)).length).toBe(0);
});
