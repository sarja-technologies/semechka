// Screenshots of the Work screens against the REAL backend, for visual review, at 1440x900 and 390x844, light and dark: the
// empty state, the Model picker, a live multi-agent run with the agents open, an approval, the finished report with its sources, the
// terminal, files, an artifact preview, the browser, and the profile and project pages. Every picture is also checked for
// overflow (the document must not scroll, sideways or down), and the page must log no errors. They land in docs/work2/screenshots/integration/ (WORK2_SHOTS).
import { expect, noOverflow, openTab, shot, startConversation, test, TOPIC, useMode, openAgents } from './support';

const SIZES = [{ name: '1440', viewport: { width: 1440, height: 900 }, phone: false }, { name: '390', viewport: { width: 390, height: 844 }, phone: true }];
const SCHEMES = ['light', 'dark'] as const;

for (const s of SIZES) for (const scheme of SCHEMES) {
  test.describe(`${s.name} ${scheme}`, () => {
    test.use({ viewport: s.viewport, colorScheme: scheme, hasTouch: s.phone, isMobile: s.phone });
    test(`screens at ${s.name} ${scheme}`, async ({ page, person }) => {
      const tag = `${s.name}-${scheme}`;
      const problems: string[] = [];
      page.on('pageerror', (e) => problems.push(e.message));
      // Chrome logs "Blocked script execution" when this test looks inside a sandboxed preview: the previews carry no script of
      // their own (the chart is plain HTML), and the sandbox refusing the test's probing is the sandbox working.
      page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|^Blocked script execution in '[^']*\/(artifacts\/[^/']+\/preview|workspace)/.test(m.text())) problems.push(m.text()); });
      // a person with nothing yet: the first-profile empty state
      await page.goto('/work');
      await expect(page.getByRole('heading', { name: 'Create your first profile' })).toBeVisible();
      await shot(page, `first-profile-${tag}`); await noOverflow(page);
      const p = await person.profile('Market research', { mode: 'auto', description: 'Market sizing and competitor research for the sales team' });
      const j = await person.project(p.id, 'Heat pumps 2026', { brief: 'Size the European heat pump market for the 2026 plan.', objectives: 'Market size, the largest makers, and what subsidies do next.' });
      // a finished Automatic run to look at afterwards (files, terminal, artifacts, browser), made while the screens below run;
      // the administrator's mode is Automatic when it starts (profile() set it), and the run keeps it
      const sent = await person.send({ pid: p.id, prj: j.id, text: 'Size up the heat pump market in Europe for the board' });
      const seeded = person.finish(sent);
      seeded.catch(() => { /* awaited below, where a failure fails the test */ });
      const panel = page.getByTestId('right-panel');
      const sheetOpen = async () => { if (s.phone && !(await panel.isVisible())) await page.getByTestId('panel-toggle').click(); };
      const sheetClose = async () => { if (s.phone && (await panel.isVisible())) await panel.getByTestId('panel-to-chat').click(); };

      // the empty state of a new conversation in the project: its name and brief above the composer
      await page.goto(`/work?project=${j.id}`);
      await expect(page.getByRole('heading', { name: 'Heat pumps 2026', level: 1 })).toBeVisible();
      await expect(page.getByTestId('project-chip')).toContainText('Heat pumps 2026');
      await shot(page, `empty-${tag}`); await noOverflow(page);

      // the one Model choice, open
      await page.getByTestId('model-chip').click();
      await expect(page.getByRole('dialog', { name: 'Model' }).getByRole('list', { name: 'What qwen3.6-35b-a3b can do' })).toBeVisible();
      await shot(page, `model-picker-${tag}`); await noOverflow(page);
      await page.keyboard.press('Escape');
      await expect(page.getByRole('dialog', { name: 'Model' })).toHaveCount(0);

      // a live run in Ask mode (the administrator's setting): the lead and three researchers working, the agents open beside it
      await useMode(person, 'ask');
      await startConversation(page, TOPIC);
      await openAgents(page);
      await expect(panel.getByRole('treeitem')).toHaveCount(4);
      await expect(panel.locator('[data-agent]').filter({ hasText: 'Research: subsidies' })).toBeVisible();
      await shot(page, `run-agents-${tag}`); await noOverflow(page);
      await sheetClose();

      // an approval: a researcher wants to write its notes
      const write = page.locator('.ask', { hasText: 'notes/competitors.md' }).first();
      await expect(write).toBeVisible({ timeout: 45_000 });
      await write.scrollIntoViewIfNeeded();
      await shot(page, `approval-${tag}`); await noOverflow(page);
      await write.getByRole('button', { name: 'Approve' }).click();
      const exec = page.locator('.ask', { hasText: 'python3 chart.py' }).first();
      await expect(exec).toBeVisible({ timeout: 45_000 });
      await exec.getByRole('button', { name: 'Approve' }).click();

      // the finished report with its sources
      await expect(page.locator('.answer table')).toBeVisible({ timeout: 60_000 });
      await page.locator('.answer a.cite').first().click();
      await expect(panel.getByRole('heading', { name: 'Sources', exact: true, level: 2 })).toBeVisible();
      await shot(page, `report-sources-${tag}`); await noOverflow(page);
      await sheetClose();
      if (s.phone) { await page.locator('.answer').first().scrollIntoViewIfNeeded(); await shot(page, `report-${tag}`); }

      // the finished Automatic run: terminal, files, artifact preview, browser
      const done = await seeded;
      await page.goto(`/work/c/${done.cid}`);
      await expect(page.locator('.answer table')).toBeVisible();
      await sheetOpen();
      if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
      await shot(page, `list-${tag}`); await noOverflow(page);
      await openTab(panel, 'Terminal');
      await expect(panel.getByTestId('exec').first().locator('pre.term')).toContainText('python ran chart.py');
      const cmd = panel.getByLabel('Command to run in the workspace');
      await cmd.fill('wc -w README.md');
      await cmd.press('Enter');
      await expect(panel.getByText('Exit code 0').last()).toBeVisible();
      await shot(page, `terminal-${tag}`); await noOverflow(page);

      await openTab(panel, 'Files');
      await panel.getByRole('button', { name: 'data', exact: true }).click();
      await panel.getByRole('button', { name: /market\.csv/ }).click();
      await expect(panel.getByRole('columnheader', { name: 'segment' })).toBeVisible();
      await shot(page, `files-${tag}`); await noOverflow(page);
      await panel.getByTestId('panel-back').click();
      await expect(panel.getByRole('tree', { name: 'Workspace files' })).toBeVisible();
      await expect(panel.getByRole('button', { name: /market\.csv/ })).toBeVisible();

      await openTab(panel, 'Artifacts');
      await panel.getByRole('button', { name: /Market by segment, 2026/ }).click();
      await expect(page.frameLocator('iframe[title^="Preview of"]').getByRole('heading', { name: /market by segment/ })).toBeVisible();
      await shot(page, `artifact-${tag}`); await noOverflow(page);
      await panel.getByTestId('panel-back').click();
      await expect(panel.locator('ul.list')).toBeVisible();
      await expect(panel.getByRole('button', { name: /Market by segment, 2026/ })).toBeVisible();
      await panel.getByRole('button', { name: /European heat pumps 2026/ }).click();
      await expect(panel.getByTestId('artifact-preview').getByRole('heading', { name: 'Method' })).toBeVisible();
      await shot(page, `artifact-report-${tag}`);

      await openTab(panel, 'Browser');
      const img = panel.locator('.shot img');
      await expect.poll(() => img.evaluate((i: HTMLImageElement) => (i.complete ? i.naturalWidth : 0))).toBeGreaterThan(100);
      await shot(page, `browser-${tag}`); await noOverflow(page);
      await sheetClose();

      // the profile and project pages
      await page.goto(`/work/profile/${p.id}`);
      await expect(page.getByRole('heading', { name: 'Market research', level: 1 })).toBeVisible();
      await shot(page, `profile-${tag}`); await noOverflow(page);
      await page.locator('#models').evaluate((el) => el.scrollIntoView({ block: 'start' }));
      await expect(page.locator('#models').getByRole('list', { name: 'What qwen3.6-35b-a3b can do' })).toBeInViewport();
      await shot(page, `profile-model-${tag}`); await noOverflow(page);
      await page.goto(`/work/p/${j.id}`);
      await expect(page.getByRole('heading', { name: 'Heat pumps 2026', level: 1 })).toBeVisible();
      await expect(page.locator('#findings').getByRole('heading', { name: 'Verified' })).toBeVisible();
      await shot(page, `project-${tag}`); await noOverflow(page);
      if (s.phone) {
        await page.getByRole('button', { name: 'Show conversations' }).click();
        await shot(page, `sidebar-sheet-${tag}`);
      }
      expect(problems, problems.join('\n')).toEqual([]);
    });
  });
}
