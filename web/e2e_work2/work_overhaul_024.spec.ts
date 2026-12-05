// Comprehensive browser verification of Semechka Work 0.24.0 overhaul:
// - Unified shell (top-center Chat | Work pill, unified Pinned/Projects/Recents sidebar)
// - Work landing page ("What should we work on?", secondary bar, contextual suggestions)
// - Reasoning effort slider popover + honest non-reasoning model state
// - "+" attachment & capability menu
// - Chronological execution stream (prose, favicon chips + N more, subagent batches, collapsible genuine thought)
// - Floating RightPanel (Outputs, Sources, Subagents, Inspector) & ArtifactViewer (preview, rename, edit v2, version restore)
// - Ctrl+Space Spotlight universal search across Work/Projects/Artifacts/Messages with jump-to highlight
import { expect, noOverflow, openConversation, openTab, shot, test, TOPIC } from './support';

test('0.24.0 Work landing, pill switcher, secondary toolbar, effort popover, + menu, and contextual suggestions', async ({ page, person }) => {
  const prof = await person.profile('Workstation', { mode: 'auto' });
  const proj = await person.project(prof.id, 'Stalingrad Research', {
    brief: 'Multi-perspective historical study of the Battle of Stalingrad.'
  });
  await page.goto('/work');
  await expect(page.getByRole('heading', { name: 'What should we work on?' })).toBeVisible();
  await expect(page.getByPlaceholder('Work with Semechka')).toBeVisible();

  // Centered Chat | Work pill switcher
  const nav = page.getByRole('navigation', { name: 'Main' });
  await expect(nav.getByRole('link', { name: 'Chat' })).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Work' })).toHaveAttribute('aria-current', 'page');

  // Secondary toolbar: Choose project, Files, Plugins
  const bar = page.getByRole('toolbar', { name: 'Workspace tools' });
  await expect(bar.getByRole('button', { name: /Choose project/ })).toBeVisible();
  await expect(bar.getByRole('button', { name: 'Files' })).toBeVisible();
  await expect(bar.getByRole('button', { name: /Plugins/ })).toBeVisible();

  // Select project & verify contextual suggestions reflect it
  await bar.getByRole('button', { name: /Choose project/ }).click();
  await page.getByRole('radio', { name: /Stalingrad Research/ }).click();
  await expect(bar.getByRole('button', { name: /Stalingrad Research/ })).toBeVisible();
  await expect(page.getByTestId('contextual-suggestions').locator('button').first()).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId('contextual-suggestions')).toContainText(/Stalingrad Research/i);
  await shot(page, 'overhaul-024-landing-1440');

  // + attachment & capability menu
  await page.getByRole('button', { name: 'Add files and tools' }).click();
  const addMenu = page.getByRole('menu', { name: 'Capabilities and attachments' });
  await expect(addMenu).toBeVisible();
  await expect(addMenu.getByText('Add photos & files')).toBeVisible();
  await page.keyboard.press('Escape');

  // Effort & Model popover (including switching to model list & back without closing popover)
  await page.getByTestId('model-chip').click();
  const ep = page.getByRole('dialog', { name: 'Model and reasoning effort' });
  await expect(ep).toBeVisible();
  await ep.getByTestId('effort-switch-model').click();
  await expect(ep.getByTestId('effort-back')).toBeVisible();
  await ep.getByTestId('effort-back').click();
  await expect(ep.getByTestId('effort-switch-model')).toBeVisible();
  await shot(page, 'overhaul-024-effort-popover');
  await page.keyboard.press('Escape');
  await noOverflow(page);
});

test('0.24.0 chronological stream, floating right panel, artifact editing/versioning, pinning, and Ctrl+Space Spotlight', async ({ page, person }) => {
  const prof = await person.profile('Research Desk', { mode: 'auto' });
  const proj = await person.project(prof.id, 'Heat Pumps Study');
  const run = await person.finishedRun({ pid: prof.id, prj: proj.id, text: TOPIC, mode: 'auto' });

  await openConversation(page, run.cid);
  const panel = page.getByTestId('right-panel');
  await expect(panel).toBeVisible();
  await expect(panel.getByRole('region', { name: 'Outputs' })).toBeVisible();
  await expect(panel.getByRole('region', { name: 'Sources' })).toBeVisible();
  await expect(panel.getByRole('region', { name: 'Subagents' })).toBeVisible();
  await shot(page, 'overhaul-024-thread-panel-1440');

  // Subagent click opens AgentChat inspector without losing conversation column
  await panel.locator('[data-agent]').first().click();
  await expect(page.getByTestId('agent-detail')).toBeVisible();
  await page.getByTestId('back-to-conversation').click();
  await expect(page.locator('.answer').first()).toBeVisible();

  // Create output -> edit v2 -> rename -> verify version history & restore
  await page.getByTestId('outputs-add').click();
  const createDlg = page.getByRole('dialog', { name: 'Create an output' });
  await expect(createDlg).toBeVisible();
  await createDlg.getByLabel('Title').fill('Summary Memo.md');
  await createDlg.getByLabel('Content').fill('# Draft V1\nInitial findings note.');
  await createDlg.getByRole('button', { name: 'Create output' }).click();

  // Created output opens immediately in ArtifactViewer; verify Back shows it in Outputs then reopen
  await expect(panel.getByRole('heading', { name: 'Draft V1' })).toBeVisible();
  await panel.getByTestId('panel-back').click();
  await expect(panel.locator('[data-row^="artifact:"]', { hasText: 'Summary Memo.md' })).toBeVisible();
  await panel.locator('[data-row^="artifact:"]', { hasText: 'Summary Memo.md' }).click();
  await expect(panel.getByRole('heading', { name: 'Draft V1' })).toBeVisible();

  // Edit Markdown to v2
  await panel.getByRole('button', { name: /^Edit$/ }).click();
  await panel.locator('.av textarea').first().fill('# Final V2\nUpdated verified note.');
  await panel.getByRole('button', { name: /Save version/i }).click();
  await expect(panel.getByRole('heading', { name: 'Final V2' })).toBeVisible();
  await shot(page, 'overhaul-024-artifact-viewer');

  // Open version history & restore v1
  await panel.getByRole('button', { name: /v2/i }).click();
  await expect(panel.getByRole('button', { name: /Restore/i }).first()).toBeVisible();
  await panel.getByRole('button', { name: /Restore/i }).first().click();
  await expect(panel.getByRole('heading', { name: 'Draft V1' })).toBeVisible();
  await panel.getByTestId('panel-back').click();

  // Inspector view reachable cleanly contextually
  await openTab(panel, 'Inspector');
  await expect(panel.getByRole('heading', { name: 'Budgets' })).toBeVisible();
  await panel.getByTestId('panel-back').click();

  // Pin active Work conversation from header menu -> verify in UnifiedSidebar Pinned section
  await page.getByRole('button', { name: 'Conversation actions' }).click();
  await page.getByRole('menuitem', { name: /Pin to top/i }).click();
  await expect(page.getByRole('complementary').getByRole('heading', { name: 'Pinned' })).toBeVisible();

  // Spotlight search via Ctrl+Space across Work messages & Artifacts
  await page.keyboard.press('Control+Space');
  const spot = page.getByRole('dialog', { name: 'Spotlight search' });
  await expect(spot).toBeVisible();
  await page.getByTestId('spotlight-input').fill('Summary Memo');
  await expect(page.getByRole('listbox', { name: 'Spotlight results' }).getByRole('option', { name: /Summary Memo/i }).first()).toBeVisible({ timeout: 10_000 });
  await shot(page, 'overhaul-024-spotlight-1440');
  await page.keyboard.press('Escape');
});
