// Whole runs through the real web app and the real Work backend (tests/work2_devserver.py --script web): send, the lead's
// reasoning and words as they stream, the agent tree with live researchers, focusing one, approving one action and denying
// another, the answer with citations and its sources; then steering a running lead (send now, queue, interrupt, redirect),
// pause, resume and stop; closing the page mid-run and coming back; a conversation outside any project.
import { chooseMode, decide, expect, openTab, startConversation, test, TOPIC } from './support';

test('Ask mode: streaming and reasoning, the tree, focus, approve one and deny one, answer with citations, sources', async ({ page, person }) => {
  await person.profile('Market research', { mode: 'auto' });
  await page.goto('/work');
  await expect(page.getByRole('heading', { name: 'New conversation' })).toBeVisible();
  await expect(page.getByTestId('model-chip')).toContainText('qwen3.6-35b-a3b'); // the profile's lead model
  await chooseMode(page, 'Ask');
  await expect(page.getByTestId('mode-chip')).toContainText('Ask');
  await startConversation(page, TOPIC);
  await expect(page.locator('.you .bubble').first()).toContainText('heat pump market');

  // the lead's reasoning and its words stream in before its first step is complete (both are on screen for a second or
  // two, so they are waited for in the page, not polled)
  const run = page.locator('section.run').first();
  await run.getByTestId('thinking').waitFor({ state: 'visible' });
  await run.locator('.live').waitFor({ state: 'visible' });
  // the complete step keeps its reasoning behind a toggle
  const step = run.locator('.step', { hasText: 'I will split this into three research questions' });
  await expect(step).toBeVisible();
  await step.getByTestId('reasoning-toggle').click();
  await expect(step.getByTestId('thinking')).toContainText('three independent parts');

  // the panel opens on the agents once the lead starts helpers: the lead and three researchers, each with its objective
  const panel = page.getByTestId('right-panel');
  await expect(panel.getByRole('tree')).toBeVisible();
  await expect(panel.getByRole('treeitem')).toHaveCount(4);
  for (const t of ['Research: market size', 'Research: competitors', 'Research: subsidies']) await expect(panel.getByRole('button', { name: new RegExp(t) })).toBeVisible();

  // focus a researcher: its details, its own steps and tool calls as they happen
  await panel.getByRole('button', { name: /Research: competitors/ }).click();
  const detail = panel.getByTestId('agent-detail');
  await expect(detail).toContainText('Researcher');
  await expect(detail).toContainText('Research: competitors');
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
  const lead = page.getByLabel('Message to the lead agent');
  await expect(lead).toBeVisible();
  await expect(page.getByRole('button', { name: 'Stop the run' })).toBeVisible();

  // a message to the running lead (Send now is the default delivery)
  await expect(page.getByTestId('delivery')).toHaveText(/Send now/);
  await lead.fill('Include Denmark as a fourth column');
  await lead.press('Enter');
  await expect(page.getByText('You, while it worked')).toBeVisible();
  await expect(page.getByText('The lead read your message')).toBeVisible({ timeout: 45_000 });

  // queue: starts as a new run when this one ends
  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Queue/ }).click();
  await expect(page.getByTestId('delivery')).toHaveText(/Queue/);
  await lead.fill('Then write a short summary in Finnish');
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
  const lead = page.getByLabel('Message to the lead agent');
  await expect(page.getByTestId('right-panel').getByRole('treeitem')).toHaveCount(4, { timeout: 30_000 });

  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Interrupt/ }).click();
  await lead.fill('Only count makers with a factory in Europe');
  await lead.press('Enter');
  await expect(page.getByText('Your message interrupted the lead')).toBeVisible({ timeout: 45_000 });

  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Redirect/ }).click();
  await lead.fill('Focus on air-to-water pumps');
  await lead.press('Enter');
  await expect(page.getByText('Your message redirected the work')).toBeVisible({ timeout: 45_000 });

  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Queue/ }).click();
  await lead.fill('Then list the three largest makers');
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
  const lead = page.getByLabel('Message to the lead agent');
  await lead.focus();
  await lead.press('Escape');
  await expect(lead).not.toBeFocused();
  await expect(page.getByRole('button', { name: 'Stop the run' })).toBeVisible();
  await page.getByRole('button', { name: 'Stop the run' }).click();
  await expect(page.getByTestId('activity').first()).toContainText('Stopped', { timeout: 30_000 });
});

test('Full Workspace Access asks for confirmation and the chip then says what runs really get', async ({ page, person }) => {
  await person.profile('Market research', { mode: 'auto' });
  await page.goto('/work');
  await page.getByTestId('mode-chip').click();
  await page.getByRole('radio', { name: /^Full Workspace Access/ }).click();
  await expect(page.getByRole('dialog', { name: 'Allow full workspace access?' })).toBeVisible();
  await page.getByRole('button', { name: 'Allow full access' }).click();
  // the profile allows Automatic at most: the chip shows the mode runs really get and why
  await expect(page.getByTestId('mode-chip')).toContainText('Automatic');
  await expect(page.getByTestId('mode-chip')).toHaveAttribute('title', /limited by the profile/);
});

test('model chip opens the role picker with what the server measured', async ({ page, person }) => {
  await person.profile('Market research', { mode: 'auto' });
  await page.goto('/work');
  await page.getByTestId('model-chip').click();
  const pop = page.getByRole('dialog', { name: 'Models' });
  await expect(pop.getByLabel('Lead')).toBeVisible();
  await expect(pop.getByText('Calls tools natively')).toBeVisible();
  // the JSON-fallback model was measured by a real probe when the dev server started
  await pop.getByLabel('Lead').selectOption({ label: 'olmo-json-7b' });
  await expect(page.getByTestId('model-chip')).toContainText('olmo-json-7b');
  await expect(pop.getByText('Calls tools through JSON')).toBeVisible();
  // a model that cannot call tools is listed, and cannot be chosen
  await expect(pop.getByLabel('Lead').locator('option', { hasText: 'notools-12b' })).toBeDisabled();
});
