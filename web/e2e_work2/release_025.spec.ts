// Comprehensive Playwright end-to-end verification for Semechka 0.25.0:
// - ChatGPT-reference left sidebar (Pinned, Projects + Show more, collapsible Recents, plain rows, drag & drop + menus)
// - Conversation & Project navigation (opening persisted Chat/Work, full Project Workspace, Chat+Work creation, move without data loss)
// - Comprehensive backend policy-enforced personalisation (live preview, contrast, background upload, landing mode, reset)
// - Universal Ctrl+Space Spotlight Command Centre (fixed plural filter tabs + inline setting controls)
// - Clean Model Chooser, interactive PluginsPopover, and consistent FilesMenu
import { expect, openConversation, shot, test, TOPIC } from './support';

const PNG_1X1 = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  'base64'
);

test('0.25.0 Left Sidebar parity, Project Workspace navigation, Chat+Work creation & Drag/Menu conversation moves', async ({ page, person }) => {
  const prof = await person.profile('Workspace Alpha', { mode: 'auto' });
  const projA = await person.project(prof.id, 'Stalingrad Research', {
    brief: 'Operational history and primary source synthesis.'
  });
  const projB = await person.project(prof.id, 'Archive of History', {
    brief: 'Archival primary documents and maps.'
  });
  for (let i = 1; i <= 5; i++) {
    await person.project(prof.id, `Extra Project ${i}`);
  }
  // Pin Archive of History so Pinned section renders both project & conversations cleanly
  await person.api.patch(`/api/work/v2/projects/${projB.id}`, { pinned: true });

  // Create Chat conversations & a finished Work conversation with sources + artifacts
  const chat1 = await person.api.post('/api/chat/conversations', { title: 'Compare Qwen Models', mode: 'chat' });
  await person.api.patch(`/api/chat/conversations/${chat1.id}`, { title: 'Compare Qwen Models' });
  const chat2 = await person.api.post('/api/chat/conversations', { title: 'Tor privacy explanation', mode: 'chat' });
  await person.api.patch(`/api/chat/conversations/${chat2.id}`, { title: 'Tor privacy explanation', pinned: true });

  const run = await person.finishedRun({ pid: prof.id, prj: null, text: TOPIC, mode: 'auto' });
  await person.api.patch(`/api/work/v2/conversations/${run.cid}`, { title: 'Reproduce ChatGPT Work UI' });

  await openConversation(page, run.cid);

  const side = page.getByRole('complementary', { name: 'Work', exact: true });
  await expect(side).toBeVisible();
  await expect(side.getByRole('button', { name: 'New chat' })).toBeVisible();
  await expect(side.getByRole('button', { name: 'New work' })).toBeVisible();

  // Pinned & Projects + Show more
  await expect(side.getByRole('heading', { name: 'Pinned' })).toBeVisible();
  await expect(side.getByRole('link', { name: 'Tor privacy explanation' })).toBeVisible();
  await expect(side.getByRole('button', { name: /Show more/ })).toBeVisible();
  await shot(page, 'overhaul-025-sidebar-1440');
  const sideBox = await side.boundingBox();
  if (sideBox) {
    await page.screenshot({
      path: `${process.env.WORK2_SHOTS || '../docs/work2/screenshots/integration'}/overhaul-025-sidebar-crop-1440.png`,
      clip: { x: sideBox.x, y: sideBox.y, width: Math.min(sideBox.width, 320), height: Math.min(sideBox.height, 860) }
    });
  }

  // Expand Show more projects & confirm all 7 are reachable
  await side.getByRole('button', { name: /Show more/ }).click();
  await expect(side.getByRole('link', { name: 'Extra Project 5' })).toBeVisible();

  // Recents header collapse + filter
  const recentsToggle = side.locator('.rh-tog');
  await expect(recentsToggle).toContainText('Recents');
  await side.getByRole('button', { name: 'Filter recents' }).click();
  const filterBox = side.getByRole('searchbox', { name: 'Filter recent conversations' });
  await expect(filterBox).toBeVisible();
  await filterBox.fill('Compare Qwen');
  await expect(side.getByRole('link', { name: 'Compare Qwen Models' })).toBeVisible();
  await expect(side.getByRole('link', { name: 'Reproduce ChatGPT Work UI' })).toBeHidden();
  await side.getByRole('button', { name: 'Filter recents' }).click();

  // Move Work conversation (with run + sources + artifacts) into projA via context menu
  await side.getByRole('button', { name: 'Actions for Reproduce ChatGPT Work UI' }).click();
  await page.getByRole('menu').getByRole('menuitem', { name: /Move to project/ }).click();
  await page.getByRole('menu').getByRole('group', { name: 'Projects' }).getByRole('menuitem', { name: 'Stalingrad Research' }).click();
  await expect.poll(async () => (await person.api.get(`/api/work/v2/conversations/${run.cid}`)).project_id).toBe(projA.id);

  // Move Chat conversation into projA via Drag & Drop onto project link!
  const chatRow = side.locator('a.ci', { hasText: 'Compare Qwen Models' }).first();
  const projARow = side.locator('a.ci[data-project]', { hasText: 'Stalingrad Research' }).first();
  await chatRow.dragTo(projARow);
  await expect.poll(async () => (await person.api.get(`/api/chat/conversations/${chat1.id}`)).project_id).toBe(projA.id);

  // Clicking Project in sidebar opens true Project Workspace (/work/p/<pid>)
  await projARow.click();
  await expect(page).toHaveURL(new RegExp(`/work/p/${projA.id}$`));
  await expect(page.getByRole('heading', { name: 'Stalingrad Research', level: 1 })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Reproduce ChatGPT Work UI' }).first()).toBeVisible();
  await expect(page.getByRole('link', { name: 'Compare Qwen Models' }).first()).toBeVisible();
  await shot(page, 'overhaul-025-project-workspace-1440');

  // Search within project finds both Work & Chat
  const projSearch = page.getByLabel('Search within project');
  await projSearch.fill('Compare Qwen');
  const srRegion = page.getByRole('region', { name: 'Project search results' });
  await expect(srRegion).toContainText('Compare Qwen Models', { timeout: 10_000 });

  // Verify Work artifacts & sources survived the project move intact
  await page.getByRole('tab', { name: /Files & Artifacts/i }).click();
  await expect(page.locator('#artifacts')).toBeVisible();
  await expect(page.locator('#artifacts')).toContainText(/heat/i);

  // Reopen the Work conversation from Project Workspace and confirm run + panel intact
  await page.getByRole('tab', { name: /All|Conversations/i }).first().click();
  await page.getByRole('link', { name: 'Reproduce ChatGPT Work UI' }).first().click();
  await expect(page).toHaveURL(new RegExp(`/work/c/${run.cid}`));
  await expect(page.locator('.answer').first()).toBeVisible();
  const panel = page.getByTestId('right-panel');
  await expect(panel.getByRole('region', { name: 'Outputs' })).toBeVisible();
  await expect(panel.getByRole('region', { name: 'Sources' })).toBeVisible();

  // Drag between projects (Stalingrad Research -> Archive of History) then back to Recents (standalone)
  const workRow = side.locator('a.ci', { hasText: 'Reproduce ChatGPT Work UI' }).first();
  const projBRow = side.locator('a.ci[data-project]', { hasText: 'Archive of History' }).first();
  await workRow.dragTo(projBRow);
  await expect.poll(async () => (await person.api.get(`/api/work/v2/conversations/${run.cid}`)).project_id).toBe(projB.id);

  await workRow.dragTo(recentsToggle);
  await expect.poll(async () => (await person.api.get(`/api/work/v2/conversations/${run.cid}`)).project_id).toBeNull();
});

test('0.25.0 Comprehensive Account Personalisation, Backend Policy Enforcement & Reset', async ({ page, person, owner }) => {
  await person.profile('Personal Studio', { mode: 'auto' });
  await page.goto('/account');
  await expect(page.getByRole('heading', { name: 'Account and personalisation' })).toBeVisible();

  // Apply accent, density, reduced motion, landing mode, chat background preset
  await page.getByRole('button', { name: 'Accent Ocean Blue' }).click();
  await page.getByLabel('Density').selectOption('compact');
  await page.getByLabel('Conversation width').selectOption('wide');
  await page.getByLabel('Reduced motion').selectOption('on');
  await page.locator('#appearance').getByRole('button', { name: /Save appearance/i }).click();
  await expect(page.getByText('Appearance saved.')).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-density', 'compact');
  await expect(page.locator('html')).toHaveAttribute('data-reduced-motion', 'on');

  await page.getByLabel('Landing mode after sign-in').selectOption('work');
  await page.locator('#workspace').getByRole('button', { name: /Save workspace defaults/i }).click();
  await expect(page.getByText('Workspace defaults saved.')).toBeVisible();
  await shot(page, 'overhaul-025-account-1440');

  // Verify persistence across reload & landing_mode='work' from '/'
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-density', 'compact');
  await page.goto('/');
  await expect(page).toHaveURL(/\/work/);

  // Backend policy check: admin disables user_accent & caps work2.max_mode='ask'
  await owner.put('/api/admin/settings/theme.user_accent', { value: false });
  await owner.put('/api/admin/settings/work2.max_mode', { value: 'ask' });
  try {
    const blockedRes = await page.request.patch('/api/me', {
      data: { accent_color: '#1D568C' },
      headers: { 'x-csrf-token': (await person.api.get('/api/me')).csrf }
    });
    expect(blockedRes.status()).toBe(403);

    const permBlocked = await page.request.patch('/api/me', {
      data: { default_permission_mode: 'full' },
      headers: { 'x-csrf-token': (await person.api.get('/api/me')).csrf }
    });
    expect(permBlocked.status()).toBe(403);

    await page.goto('/account');
    await expect(page.getByText(/Managed by your organisation/i).first()).toBeVisible();
  } finally {
    await owner.put('/api/admin/settings/theme.user_accent', { value: true });
    await owner.put('/api/admin/settings/work2.max_mode', { value: 'auto' });
  }

  // Test PNG background upload via real API
  const bgUpload = await page.request.post('/api/me/backgrounds', {
    headers: { 'x-csrf-token': (await person.api.get('/api/me')).csrf },
    multipart: {
      file: { name: 'subtle.png', mimeType: 'image/png', buffer: PNG_1X1 }
    }
  });
  expect(bgUpload.status()).toBe(200);
  const uploaded = await bgUpload.json();
  expect(uploaded.url).toMatch(/^\/api\/me\/backgrounds\//);

  // Test Reset all personalisations to defaults
  await page.goto('/account');
  await page.getByRole('button', { name: /Reset all/i }).click();
  await page.getByRole('dialog', { name: /Reset all personalisations/i }).getByRole('button', { name: 'Reset all' }).click();
  await expect.poll(async () => (await person.api.get('/api/me')).user.prefs.reduced_motion ?? null).toBeNull();
});

test('0.25.0 Ctrl+Space Spotlight Command Centre inline settings, Search filters & Clean Model/Plugins/Files', async ({ page, person }) => {
  const prof = await person.profile('Spotlight Studio', { mode: 'auto' });
  const proj = await person.project(prof.id, 'Deep Research Note', { brief: 'Quantum sensors overview' });
  await person.api.post(`/api/work/v2/projects/${proj.id}/knowledge`, {
    title: 'Sensor Calibration Spec',
    text: 'Cryogenic interferometer phase sensitivity notes.'
  });

  await page.goto('/work');
  // Open Plugins popover & verify interactive controls
  await page.getByRole('textbox', { name: 'Message', exact: true }).fill('Existing draft text ');
  await page.getByTestId('landing-plugins-btn').click();
  const pop = page.getByRole('dialog', { name: /Plugins/i });
  await expect(pop).toBeVisible();
  await shot(page, 'overhaul-025-plugins-popover-1440');
  await page.keyboard.press('Escape');

  // Verify FilesMenu consistently opens a menu even with no project selected
  await page.getByTestId('landing-files-btn').click();
  await expect(page.getByRole('menu', { name: 'Files' })).toBeVisible();
  await page.keyboard.press('Escape');

  // Model chooser clean UI check
  await page.getByTestId('model-chip').click();
  const meDlg = page.getByRole('dialog', { name: 'Model and reasoning effort' });
  await expect(meDlg).toBeVisible();
  await meDlg.getByTestId('effort-switch-model').click();
  await expect(meDlg.locator('.mp')).not.toContainText('Acts as the primary agent and orchestrator');
  await shot(page, 'overhaul-025-model-chooser-1440');
  await page.keyboard.press('Escape');

  // Open Spotlight Ctrl+Space
  await page.keyboard.press('Control+Space');
  const sp = page.getByTestId('spotlight-dialog');
  await expect(sp).toBeVisible();

  // Knowledge filter tab exists and returns project knowledge hit
  await sp.getByRole('tab', { name: 'Knowledge' }).click();
  const spInput = sp.getByTestId('spotlight-input');
  await spInput.fill('Calibration');
  await expect(sp.getByRole('option', { name: /Sensor Calibration Spec/ })).toBeVisible({ timeout: 10_000 });

  // Search 'theme' -> inline Theme sub-view -> Dark without leaving /work
  await sp.getByRole('tab', { name: 'All' }).click();
  await spInput.fill('theme');
  await sp.getByRole('option', { name: /Theme/i }).first().click();
  await expect(sp.getByTestId('spotlight-view-theme')).toBeVisible();
  await sp.getByRole('radio', { name: /^Dark/i }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await shot(page, 'overhaul-025-spotlight-1440');

  // Back -> search 'permission mode' -> inline permission sub-view
  await sp.getByTestId('spotlight-back').click();
  await spInput.fill('permission mode');
  await sp.getByRole('option', { name: /permission mode/i }).first().click();
  await expect(sp.getByTestId('spotlight-view-default_permission_mode')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page).toHaveURL(/\/work/); // stayed in Work without full-page settings redirect!
});
