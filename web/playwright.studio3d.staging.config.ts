import { defineConfig } from '@playwright/test';
import path from 'node:path';

// 3D Studio against a deployed STAGING instance (never production): the real Studio3D service on the Spark, real Blender jobs (CPU only), real Chrome.
//   STAGING_URL (default http://192.168.20.193:8790)   STAGING_EMAIL, STAGING_PW   a synthetic staging account
export const STG = { url: process.env.STAGING_URL ?? 'http://192.168.20.193:8790', auth: path.join(process.env.STAGING_OUT ?? 'test-results', 'staging-3d-auth.json') };
export default defineConfig({
  testDir: './e2e_3d',
  testMatch: /staging\.spec\.ts/,
  workers: 1,
  timeout: 240_000,
  expect: { timeout: 20_000 },
  reporter: [['list']],
  globalSetup: './e2e_3d/staging-setup.ts',
  use: { actionTimeout: 30_000, channel: 'chrome', headless: true, viewport: { width: 1440, height: 900 }, baseURL: STG.url, trace: 'off', screenshot: 'only-on-failure', acceptDownloads: true,
         launchOptions: { args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] } },
  outputDir: path.join(process.env.STAGING_OUT ?? 'test-results', 'staging-3d')
});
