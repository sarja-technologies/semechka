import { request } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { STG } from '../playwright.studio3d.staging.config';

export default async function setup() {
  const ctx = await request.newContext({ baseURL: STG.url });
  const r = await ctx.post('/api/auth/login', { data: { email: process.env.STAGING_EMAIL, password: process.env.STAGING_PW } });
  if (!r.ok()) throw new Error(`staging login failed: ${r.status()}`);
  mkdirSync(path.dirname(STG.auth), { recursive: true });
  await ctx.storageState({ path: STG.auth });
  await ctx.dispose();
}
