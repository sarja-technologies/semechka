import { defineConfig } from '@playwright/test';
import { rmSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { BACKEND, PY, WEB } from './e2e/support/env';

// Browser tests of the Semechka Work screens (0.22.0) against the REAL backend: backend/tests/work2_devserver.py runs the
// real app (engine, runner, tools, policy, database) on its own data directory, with a scripted model router and a fake
// execution host as its only doubles (tests/work2_webscript.py says what the scripted agents do), and serves the built web
// app (vite build first). Every test signs in as a person of its own, created through the real admin API, so tests never
// share records. System Chrome, one worker.
//
//   WORK2_E2E_PORT=8963 SEMECHKA_PY=<venv>/bin/python npx playwright test -c playwright.work2-real.config.ts
//
// WORK2_E2E_SPEED scales the scripted model's and the host's latency (default 1); WORK2_SHOTS is where screenshots go.
export const PORT = Number(process.env.WORK2_E2E_PORT || 8793);
export const DATA = process.env.WORK2_E2E_DATA || path.join(WEB, '.e2e-work2-real');
export const CREDS = path.join(DATA, 'devserver-credentials.json');
const SPEED = process.env.WORK2_E2E_SPEED || '1';
process.env.WORK2_E2E_CREDS = CREDS;
if (process.env.TEST_WORKER_INDEX === undefined) {   // only the runner process starts from a fresh data directory
  rmSync(DATA, { recursive: true, force: true });
  mkdirSync(path.join(DATA, 'tmp'), { recursive: true });
}

export default defineConfig({
  testDir: './e2e_work2',
  testMatch: /.*\.spec\.ts/,
  fullyParallel: false,
  workers: 1,
  timeout: 150_000,
  expect: { timeout: 15_000 },
  reporter: [['list'], ['json', { outputFile: 'test-results/work2-real.json' }]],
  use: { channel: 'chrome', headless: true, viewport: { width: 1440, height: 900 }, baseURL: `http://127.0.0.1:${PORT}`, trace: 'retain-on-failure', screenshot: 'only-on-failure', acceptDownloads: true, reducedMotion: 'reduce' },
  webServer: {
    command: `${PY} -m tests.work2_devserver --port ${PORT} --data ${DATA} --web-dir ${path.join(WEB, 'build')} --script web --speed ${SPEED}`,
    cwd: BACKEND,
    url: `http://127.0.0.1:${PORT}/api/health`,
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: 'pipe',
    env: { PYTHONPATH: BACKEND, PYTHONUNBUFFERED: '1', TMPDIR: path.join(DATA, 'tmp') }
  }
});
