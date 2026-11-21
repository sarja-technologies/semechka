import { defineConfig } from '@playwright/test';
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { BACKEND, PY, WEB } from './e2e/support/env';

// Browser tests of 3D Studio: real Chrome, the real Semechka server, database and disk. Two modes:
//   default                : the Studio3D and photogrammetry services are doubles that speak their real HTTP contracts (backend/tests/fake_studio3d.py), so waiting for memory,
//                            progress, failure and cancel can be driven.
//   STUDIO3D_E2E_REAL=1    : Semechka talks to the REAL Studio3D service on the Spark (STUDIO3D_URL, STUDIO3D_TOKEN_FILE); only CPU jobs (Blender mesh tools) are run.
// The ports and scratch folder can be moved with environment variables.
const P = { engine: Number(process.env.S3D_E2E_ENGINE_PORT || 8971), s3d: Number(process.env.S3D_E2E_S3D_PORT || 8972), recon: Number(process.env.S3D_E2E_RECON_PORT || 8973), app: Number(process.env.S3D_E2E_APP_PORT || 8974) };
export const PORTS = P;
export const REAL = process.env.STUDIO3D_E2E_REAL === '1';
export const TMP = path.join(WEB, process.env.S3D_E2E_TMP || '.e2e-3d-tmp');
export const TOKEN = 's3d-test-token-7d1f0c9b5a3e44f2';
if (process.env.TEST_WORKER_INDEX === undefined) {
  rmSync(TMP, { recursive: true, force: true }); mkdirSync(path.join(TMP, 'data'), { recursive: true }); mkdirSync(path.join(TMP, 'auth'), { recursive: true });
  if (!REAL) writeFileSync(path.join(TMP, 'studio3d.token'), TOKEN + '\n', { mode: 0o600 });
}
const s3dUrl = REAL ? process.env.STUDIO3D_URL! : `http://127.0.0.1:${P.s3d}`;
const reconUrl = REAL ? process.env.RECON3D_URL! : `http://127.0.0.1:${P.recon}`;
const tokenFile = REAL ? process.env.STUDIO3D_TOKEN_FILE! : path.join(TMP, 'studio3d.token');

export default defineConfig({
  testDir: './e2e_3d',
  testMatch: REAL ? /real\.spec\.ts/ : /stub\.spec\.ts/,
  fullyParallel: false,
  workers: 1,
  timeout: 180_000,
  expect: { timeout: 12_000 },
  reporter: [['list']],
  globalSetup: './e2e_3d/setup.ts',
  use: { channel: 'chrome', headless: true, viewport: { width: 1280, height: 800 }, baseURL: `http://127.0.0.1:${P.app}`, trace: 'retain-on-failure', screenshot: 'only-on-failure', acceptDownloads: true, launchOptions: { args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] } },
  webServer: [
    { command: `${PY} -m uvicorn e2e_media.fake_engine:app --app-dir ${WEB} --host 127.0.0.1 --port ${P.engine}`, cwd: BACKEND, url: `http://127.0.0.1:${P.engine}/__state`, reuseExistingServer: false, env: { PYTHONPATH: `${BACKEND}:${WEB}` } },
    ...(REAL ? [] : [
      { command: `${PY} -m uvicorn tests.fake_studio3d:app --host 127.0.0.1 --port ${P.s3d}`, cwd: BACKEND, url: `http://127.0.0.1:${P.s3d}/api/health`, reuseExistingServer: false, env: { PYTHONPATH: BACKEND } },
      { command: `${PY} -m uvicorn tests.fake_studio3d:recon --host 127.0.0.1 --port ${P.recon}`, cwd: BACKEND, url: `http://127.0.0.1:${P.recon}/api/health`, reuseExistingServer: false, env: { PYTHONPATH: BACKEND } }
    ]),
    { command: `${PY} -c "from semechka.cli import main; main()" serve --port ${P.app}`, cwd: BACKEND, url: `http://127.0.0.1:${P.app}/api/health`, reuseExistingServer: false, timeout: 60_000,
      env: { PYTHONPATH: BACKEND, SEMECHKA_DATA_DIR: path.join(TMP, 'data'), SEMECHKA_HOST: '127.0.0.1', SEMECHKA_WEB_DIR: path.join(WEB, 'build'), PYTHONUNBUFFERED: '1',
             SEMECHKA_STUDIO3D_URL: s3dUrl, SEMECHKA_STUDIO3D_TOKEN_FILE: tokenFile, SEMECHKA_RECON3D_URL: reconUrl } }
  ]
});
