import { request } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { PORTS, TMP } from '../playwright.studio3d.config';

export const OWNER = { email: 'owner@3d.test', password: 'correct horse battery staple', name: 'Olga Owner' };

export default async function setup() {
  const token = readFileSync(path.join(TMP, 'data', 'setup-token'), 'utf8').trim();
  const ctx = await request.newContext({ baseURL: `http://127.0.0.1:${PORTS.app}`, extraHTTPHeaders: { 'x-setup-token': token } });
  const r = await ctx.post('/api/setup/complete', { data: {
    owner: { email: OWNER.email, password: OWNER.password, display_name: OWNER.name }, preset: 'business',
    settings: { 'modes.image.enabled': true, 'modes.video.enabled': true, 'privacy.chat_retention_days': 30, 'auth.mfa_policy': 'optional' },
    backend: { adapter: 'sarness', base_url: `http://127.0.0.1:${PORTS.engine}`, api_key: 'fake-sarness-token' },
    enable_models: ['local:fake-chat', 'image:fake-turbo', 'video:fake-clip'], smoke_model: 'local:fake-chat' } });
  if (!r.ok()) throw new Error(`setup failed: ${r.status()} ${await r.text()}`);
  await ctx.storageState({ path: path.join(TMP, 'auth', 'owner.json') });
  await ctx.dispose();
}
