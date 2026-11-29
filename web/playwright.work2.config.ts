import { defineConfig } from '@playwright/test';

// Browser tests of the Semechka Work screens (0.22.0) against dev/work2-mock: a test double of /api/work/v2 with canned
// records and a scripted run. It fakes the Work backend only; the web app under test is the real build (vite build).
// System Chrome, one worker (the mock keeps one shared state, reset by each test).
export const PORT = Number(process.env.WORK2_MOCK_PORT || 8793);

export default defineConfig({
  testDir: './e2e_work2',
  testMatch: /.*\.spec\.ts/,
  fullyParallel: false,
  workers: 1,
  timeout: 90_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  use: { channel: 'chrome', headless: true, viewport: { width: 1440, height: 900 }, baseURL: `http://127.0.0.1:${PORT}`, trace: 'retain-on-failure', screenshot: 'only-on-failure', acceptDownloads: true, reducedMotion: 'reduce' },
  webServer: { command: `node dev/work2-mock/server.mjs --port ${PORT}`, url: `http://127.0.0.1:${PORT}/api/me`, reuseExistingServer: false, timeout: 20_000, env: { MOCK_SPEED: process.env.MOCK_SPEED || '2' } }
});
