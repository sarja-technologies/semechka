// Whole runs through the real web app and the real Work backend (tests/work2_devserver.py --script web): send, the lead's
// reasoning and words as they stream, the agent tree with live researchers, focusing one, approving one action and denying
// another, the answer with citations and its sources; then steering a running lead (send now, queue, interrupt, redirect),
// pause, resume and stop; closing the page mid-run and coming back; a conversation outside any project.
import { decide, expect, openTab, startConversation, test, TOPIC, SHOTS, openAgents } from './support';

const W = '/api/work/v2';

test('Ask mode: streaming and reasoning, the tree, focus, approve one and deny one, answer with citations, sources', async ({ page, person }) => {
  // the administrator's mode is Ask: every run asks before it writes or runs anything
  await person.profile('Market research', { mode: 'ask' });
  await page.goto('/work');
  await expect(page.getByRole('heading', { name: 'New conversation' })).toBeVisible();
  await expect(page.getByTestId('model-chip')).toContainText('qwen3.6-35b-a3b'); // the profile's model
  await startConversation(page, TOPIC);
  await expect(page.locator('.you .bubble').first()).toContainText('heat pump market');

  // the lead's reasoning and its words stream in before its first step is complete (both are on screen for a second or
  // two, so they are waited for in the page, not polled)
  const run = page.locator('section.run').first();
  await run.getByTestId('thinking').waitFor({ state: 'visible' });
  await run.getByTestId('live-text').waitFor({ state: 'visible' });
  // the complete step keeps its thought in view, above what it said
  const step = run.locator('.step', { hasText: 'I will split this into three research questions' });
  await expect(step).toBeVisible();
  await expect(step.getByTestId('thinking')).toBeVisible();
  await expect(step.getByTestId('thinking')).toContainText('three independent parts');

  // the panel stays closed until the person opens the agents: the main agent and three helpers, each named after its task
  const panel = page.getByTestId('right-panel');
  await expect(page.getByRole('button', { name: '4 agents' })).toBeVisible({ timeout: 45_000 });
  await expect(panel).toBeHidden();
  await openAgents(page);
  await expect(panel.getByRole('tree')).toBeVisible();
  await expect(panel.getByRole('treeitem')).toHaveCount(4);
  for (const t of ['Research: market size', 'Research: competitors', 'Research: subsidies']) await expect(panel.getByRole('button', { name: new RegExp(t) })).toBeVisible();

  // focus a researcher: its details, its own steps and tool calls as they happen
  await panel.getByRole('button', { name: /Research: competitors/ }).click();
  const detail = panel.getByTestId('agent-detail');
  await expect(detail).toContainText('Research: competitors');
  await expect(detail.locator('[data-tool="web_search"]')).toBeHidden();   // its calls are folded into one line
  await detail.getByRole('button', { name: /^\d+ actions?/ }).first().click();
  await expect(detail.locator('[data-tool="web_search"]')).toBeVisible();

  // the researcher wants to write its notes: approve; the lead wants to run a command: deny with a note
  await decide(page, 'notes/competitors.md', 'Approve');
  await decide(page, 'python3 chart.py', 'Deny', 'No chart this time');

  // the answer: a table and citations; the run folds to one line that says how long it worked
  await expect(page.locator('.answer table')).toBeVisible({ timeout: 60_000 });
  const activity = page.getByTestId('activity').first();
  await expect(activity).toContainText(/Worked for/);
  // its steps are one click away, with what the lead did after the denial
  await activity.click();
  await expect(run.getByText('Writing the report without the chart, as you asked.')).toBeVisible();
  await expect(run.locator('[data-decision="deny"]')).toContainText('python3 chart.py');
  await expect(run.locator('[data-decision="approve"]')).toContainText('notes/competitors.md');

  // a citation opens Sources at that source
  const cite = page.locator('.answer a.cite').first();
  const n = (await cite.textContent())!.trim();
  await cite.click();
  await expect(panel.getByRole('tab', { name: 'Sources' })).toHaveAttribute('aria-selected', 'true');
  await expect(panel.locator(`li.on[data-n="${n}"]`)).toBeVisible();
  await expect(panel.locator('ol[aria-label="Sources"] > li')).toHaveCount(4);

  // the report was published; the chart was not (its command was denied)
  await openTab(panel, 'Artifacts');
  await expect(panel.getByRole('button', { name: /European heat pumps 2026/ })).toBeVisible();
  await expect(panel.getByRole('button', { name: /Market by segment/ })).toHaveCount(0);
});

test('steer a running lead: send now, queue, pause and resume, then stop (a stopped run does not start what was queued)', async ({ page, person }) => {
  await person.profile('Market research', { mode: 'auto' });
  await page.goto('/work');
  await startConversation(page, '[[slow]] Compare installer capacity in the Nordics');
  const lead = page.getByLabel('Message', { exact: true });
  await expect(lead).toBeVisible();
  await expect(page.getByRole('button', { name: 'Stop the run' })).toBeVisible();

  // a message while it works is read at the next step; the choice appears once there is something to send
  await expect(page.getByTestId('delivery')).toHaveCount(0);
  await lead.fill('Include Denmark as a fourth column');
  await expect(page.getByTestId('delivery')).toHaveText(/Next step/);
  await lead.press('Enter');
  await expect(page.getByText('You, while it worked')).toBeVisible();
  await expect(page.getByText('Your message was read')).toBeVisible({ timeout: 45_000 });

  // queue: starts as a new run when this one ends
  await lead.fill('Then write a short summary in Finnish');
  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Queue/ }).click();
  await expect(page.getByTestId('delivery')).toHaveText(/Queue/);
  await lead.press('Enter');
  await expect(page.getByText('Queued: starts when the current run ends')).toBeVisible();

  // pause (the agents stop at their next step) and resume
  await page.getByRole('button', { name: 'Pause' }).click();
  await expect(page.getByTestId('activity').first()).toContainText('Paused', { timeout: 30_000 });
  await page.getByRole('button', { name: 'Resume' }).click();
  await expect(page.getByTestId('activity').first()).toContainText(/Working/);
  // the engine puts the paused agents back in the queue on its next tick. A stop before that leaves the lead queued and the
  // run stopping for good (an engine race, reproduced by API; reported in docs/work2/ws/integration.md), so a person's
  // stop is clicked once the agents have left Paused, as it would be by hand
  await openAgents(page);
  await expect(page.getByTestId('right-panel').locator('[data-agent]').first()).toBeVisible();
  await expect(page.getByTestId('right-panel').locator('[data-agent] [data-status="paused"]')).toHaveCount(0);

  // stop: the run ends as stopped, and the server drops what was queued behind it (it says so)
  await page.getByRole('button', { name: 'Stop the run' }).click();
  await expect(page.getByTestId('activity').first()).toContainText('Stopped', { timeout: 30_000 });
  await expect(page.getByText('Not started: the run it was queued behind was stopped')).toBeVisible();
  await page.getByTestId('activity').first().click();
  await expect(page.getByText('Queued messages were not started because the run was cancelled.')).toBeVisible();
  await expect(page.getByTestId('activity')).toHaveCount(1);
});

test('interrupt and redirect a running lead; it goes on to its answer, and a queued message starts the next run', async ({ page, person }) => {
  await person.profile('Market research', { mode: 'auto' });
  await page.goto('/work');
  await startConversation(page, '[[slow]] Which heat pump makers lead the Nordic market?');
  const lead = page.getByLabel('Message', { exact: true });
  await openAgents(page);
  await expect(page.getByTestId('right-panel').getByRole('treeitem')).toHaveCount(4, { timeout: 30_000 });

  await lead.fill('Only count makers with a factory in Europe');
  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Interrupt/ }).click();
  await lead.press('Enter');
  await expect(page.getByText('Your message interrupted the current step')).toBeVisible({ timeout: 45_000 });

  await lead.fill('Focus on air-to-water pumps');
  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Redirect/ }).click();
  await lead.press('Enter');
  await expect(page.getByText('Your message redirected the work')).toBeVisible({ timeout: 45_000 });

  await lead.fill('Then list the three largest makers');
  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Queue/ }).click();
  await lead.press('Enter');
  await expect(page.getByText('Queued: starts when the current run ends')).toBeVisible();

  await expect(page.locator('.answer table').first()).toBeVisible({ timeout: 90_000 });
  await expect(page.getByTestId('activity').first()).toContainText(/Worked for|Partly done/);
  // the queued message is the next run's request now, and that run is working
  await expect(page.getByTestId('activity')).toHaveCount(2, { timeout: 30_000 });
  await expect(page.locator('.you .bubble').last()).toContainText('Then list the three largest makers');
  await page.getByRole('button', { name: 'Stop the run' }).click();
  await expect(page.getByTestId('activity').nth(1)).toContainText('Stopped', { timeout: 30_000 });
});

test('close the page mid-run and come back: the run is still going and the page catches up', async ({ page, person, context }) => {
  await person.profile('Market research', { mode: 'auto' });
  await page.goto('/work');
  await startConversation(page, '[[slow]] Size up the heat pump market in Poland');
  const url = page.url();
  await openAgents(page);
  await expect(page.getByTestId('right-panel').getByRole('treeitem')).toHaveCount(4, { timeout: 30_000 });
  await page.close();

  // nobody watches for a while; the agents keep working on the server
  await new Promise((r) => setTimeout(r, 4000));
  const again = await context.newPage();
  await again.goto(url);
  const activity = again.getByTestId('activity').first();
  await expect(activity).toContainText(/Working|Finishing/);
  await expect(again.getByTestId('right-panel').getByRole('treeitem')).toHaveCount(4);
  // everything that happened while the page was closed is there once, then the rest arrives live
  await expect(again.locator('section.run [data-tool="plan_revise"]')).toHaveCount(1);
  await expect(again.locator('.answer table')).toBeVisible({ timeout: 90_000 });
  await expect(activity).toContainText(/Worked for/);
  await expect(again.locator('section.run [data-tool="plan_revise"]')).toHaveCount(0);   // folded once done
  await activity.click();
  await expect(again.locator('section.run [data-tool="plan_revise"]')).toHaveCount(1);
});

test('a conversation outside any project has a workspace of its own', async ({ page, person }) => {
  const p = await person.profile('Market research', { mode: 'auto' });
  await person.project(p.id, 'Heat pumps 2026');
  await page.goto('/work');
  await page.getByTestId('project-chip').click();
  await page.getByRole('radio', { name: /^No project/ }).click();
  await expect(page.getByTestId('project-chip')).toContainText('No project');
  await startConversation(page, 'Write a short note on heat pump noise rules');
  await expect(page.locator('.answer table')).toBeVisible({ timeout: 90_000 });
  // listed under Conversations, not in the project
  await expect(page.getByRole('complementary', { name: 'Work' }).getByRole('link', { name: 'Write a short note on heat pump noise rules' })).toBeVisible();
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await openTab(panel, 'Files');
  await expect(panel.getByText('Workspace of this conversation')).toBeVisible();
  await expect(panel.getByRole('button', { name: /README\.md/ })).toBeVisible();
});

test('Esc leaves the composer without stopping the run; Shift+Enter makes a new line', async ({ page, person }) => {
  await person.profile('Market research', { mode: 'auto' });
  await page.goto('/work');
  const box = page.getByLabel('Message', { exact: true });
  await box.fill('[[slow]] line one');
  await box.press('Shift+Enter');
  await box.pressSequentially('line two');
  await expect(box).toHaveValue('[[slow]] line one\nline two');
  await box.press('Enter');
  await page.waitForURL(/\/work\/c\//);
  const lead = page.getByLabel('Message', { exact: true });
  await lead.focus();
  await lead.press('Escape');
  await expect(lead).not.toBeFocused();
  await expect(page.getByRole('button', { name: 'Stop the run' })).toBeVisible();
  await page.getByRole('button', { name: 'Stop the run' }).click();
  await expect(page.getByTestId('activity').first()).toContainText('Stopped', { timeout: 30_000 });
});

test('the composer chooses the model, its context size, its reasoning and the permissions, and each is saved', async ({ page, person }) => {
  const p = await person.profile('Market research', { mode: 'ask' });
  const c = await person.conversation(p.id, 'Heat pump noise rules');
  const saved = () => person.api.get(`${W}/conversations/${c.id}`);
  await page.goto(`/work/c/${c.id}`);
  const chip = (id: string) => page.locator('.wc .box').getByTestId(id);
  await expect(chip('model-chip')).toContainText('qwen3.6-35b-a3b');
  await expect(chip('reasoning-chip')).toContainText('Default reasoning');
  await expect(chip('mode-chip')).toContainText('Ask');

  // context size: the same model under its one name, with the window the server reports
  await chip('model-chip').click();
  const pop = page.getByRole('dialog', { name: 'Model' });
  await expect(pop.getByLabel('Context').locator('option')).toHaveText(['Standard, 32K tokens', 'Long, 128K tokens']);
  await pop.getByLabel('Context').selectOption({ label: 'Long, 128K tokens' });
  await expect(chip('model-chip')).toContainText('qwen3.6-35b-a3b, Long');
  const long = (await person.api.get(`${W}/models`)).find((m: any) => m.context_profile === 'long');
  await expect.poll(async () => (await saved()).model_overrides?.orchestrator).toBe(long.id);
  await page.screenshot({ path: `${SHOTS}/controls-model-1440.png` });
  await page.keyboard.press('Escape');

  // reasoning: kept when the context size changes, and only what this model has
  await chip('reasoning-chip').click();
  const rs = page.getByRole('dialog', { name: 'Reasoning' });
  await expect(rs.getByRole('radio')).toHaveCount(3);
  await page.screenshot({ path: `${SHOTS}/controls-reasoning-1440.png` });
  await rs.getByRole('radio', { name: /Reasoning off/ }).click();
  await expect(chip('reasoning-chip')).toContainText('Reasoning off');
  await chip('model-chip').click();
  await pop.getByLabel('Context').selectOption({ label: 'Standard, 32K tokens' });
  await expect.poll(async () => (await saved()).model_overrides?.reasoning).toBe('off');
  await page.keyboard.press('Escape');

  // permissions: more than the profile's Ask, after a confirmation
  await chip('mode-chip').click();
  await page.screenshot({ path: `${SHOTS}/controls-permissions-1440.png` });
  await page.getByRole('radio', { name: /Skip permissions/ }).click();
  const dlg = page.getByRole('dialog', { name: 'Skip permissions?' });
  await page.screenshot({ path: `${SHOTS}/controls-skip-confirm-1440.png` });
  await dlg.getByRole('button', { name: 'Skip permissions' }).click();
  await expect(chip('mode-chip')).toContainText('Skip permissions');
  await expect.poll(async () => (await saved()).permission_mode).toBe('full');

  await page.reload();
  await expect(chip('reasoning-chip')).toContainText('Reasoning off');
  await expect(chip('mode-chip')).toContainText('Skip permissions');
  // a run really starts in that mode, and asks nothing
  await expect(page.getByPlaceholder('Describe the work')).toBeVisible();
  await page.locator('#wk-msg').fill(TOPIC);
  await page.locator('#wk-msg').press('Enter');
  await expect.poll(async () => (await saved()).last_run_id, { timeout: 30_000 }).toBeTruthy();
  const rid = (await saved()).last_run_id;
  await expect.poll(async () => { const r = await person.api.get(`${W}/runs/${rid}`); expect(r.mode).toBe('full'); expect(r.approvals ?? []).toEqual([]); return r.status; }, { timeout: 90_000 }).toBe('succeeded');

  // a phone, and a new conversation
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/work');
  for (const id of ['model-chip', 'reasoning-chip', 'mode-chip']) await expect(chip(id)).toBeVisible();
  await chip('model-chip').click();
  await expect(pop.getByLabel('Context')).toBeVisible();
  await page.screenshot({ path: `${SHOTS}/controls-model-390.png` });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test('the Model picker lists the work-ready models with what the server measured; one that cannot call tools is not offered', async ({ page, person }) => {
  await person.profile('Market research');
  const models: any[] = await person.api.get(`${W}/models`);
  const ready = models.filter((m) => m.work_ready);
  const notools = models.find((m) => m.label === 'notools-12b');
  // what the dev server measured: the JSON-fallback model was probed when it started; notools-12b cannot call tools
  expect(models.find((m) => m.label === 'olmo-json-7b')).toMatchObject({ tools: 'json', work_ready: true });
  expect(notools).toMatchObject({ tools: 'none', work_ready: false });

  await page.goto('/work');
  await page.getByTestId('model-chip').click();
  const pop = page.getByRole('dialog', { name: 'Model' });
  const pick = pop.getByRole('combobox', { name: 'Model' });
  await expect(pick).toBeFocused();   // the popover puts focus on its first control
  // the first choice keeps the profile's model; then every work-ready model, and nothing else
  const opts = await pick.locator('option').allTextContents();
  expect(opts[0]).toBe('qwen3.6-35b-a3b (from the profile)');
  expect(opts.slice(1)).toEqual(ready.filter((m) => !m.context_profile).map((m) => m.label + (m.state === 'unavailable' ? ' (unavailable now)' : '')));   // context sizes are not separate models
  expect(opts.some((o) => o.includes('notools-12b'))).toBe(false);
  await expect(pop.getByText('It chooses and loads the other models it needs: helpers, pictures and videos.')).toBeVisible();

  // what the server reports for the chosen model, and nothing it did not report
  const caps = (m: any) => [...(m.vision ? ['Reads pictures'] : []), ...(m.context && m.label !== 'qwen3.6-35b-a3b' ? [`${Math.round(m.context / 1024)}K context`] : []), ...(m.memory_gib ? [`About ${Math.round(m.memory_gib)} GB of memory`] : []),
    m.state === 'loaded' ? 'Loaded' : m.state === 'loading' ? 'Loading' : m.state === 'unloaded' ? 'Loads on first use' : 'Unavailable now'];
  const qwen = models.find((m) => m.label === 'qwen3.6-35b-a3b');
  expect(qwen).toMatchObject({ reasoning: true, state: 'loaded' });   // so the list below is not empty by accident
  expect(qwen.context).toBeGreaterThan(0);
  await expect(pop.getByRole('list', { name: 'What qwen3.6-35b-a3b can do' }).getByRole('listitem')).toHaveText(caps(qwen));

  // choosing a model updates the chip and what the picker describes
  await pick.selectOption({ label: 'olmo-json-7b' });
  await expect(page.getByTestId('model-chip')).toContainText('olmo-json-7b');
  await expect(page.getByTestId('model-chip')).toHaveAttribute('title', 'Model: olmo-json-7b');
  await expect(pop.getByRole('list', { name: 'What olmo-json-7b can do' }).getByRole('listitem')).toHaveText(caps(models.find((m) => m.label === 'olmo-json-7b')));
  // Escape closes the picker and leaves the choice
  await pick.press('Escape');
  await expect(pop).toHaveCount(0);
  await expect(page.getByTestId('model-chip')).toBeFocused();
  await expect(page.getByTestId('model-chip')).toContainText('olmo-json-7b');
});

test("a conversation's model is saved with it, and the first choice goes back to the profile's", async ({ page, person }) => {
  const p = await person.profile('Market research');
  const c = await person.conversation(p.id, 'Heat pump noise rules');
  const olmo = await person.modelId('olmo-json-7b');
  await page.goto(`/work/c/${c.id}`);
  await page.getByTestId('model-chip').click();
  const pick = page.getByRole('dialog', { name: 'Model' }).getByRole('combobox', { name: 'Model' });
  await pick.selectOption({ label: 'olmo-json-7b' });
  await expect(page.getByTestId('model-chip')).toContainText('olmo-json-7b');
  await expect.poll(async () => (await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.orchestrator).toBe(olmo);
  await page.reload();
  await expect(page.getByTestId('model-chip')).toContainText('olmo-json-7b');

  await page.getByTestId('model-chip').click();
  await expect(pick.locator('option:checked')).toHaveText('olmo-json-7b');
  await pick.selectOption({ index: 0 });   // "qwen3.6-35b-a3b (from the profile)"
  await expect(page.getByTestId('model-chip')).toContainText('qwen3.6-35b-a3b');
  await expect.poll(async () => (await person.api.get(`${W}/conversations/${c.id}`)).model_overrides?.orchestrator ?? null).toBe(null);
});
