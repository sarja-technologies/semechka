// Whether this server offers Semechka Work to this person (GET /api/work/v2/status). Asked while /api/me loads, so the
// navigation is complete before the shell renders and never shifts under the cursor; only people who hold `mode.work` ask,
// so nobody else learns whether Work is configured. The server checks every request again: hiding the tab is a courtesy.
import { get, ApiError } from '../api';
import type { Status } from './types';

export const gate = $state({
  checked: false,
  enabled: false,
  status: null as Status | null,
  why: null as { kind: 'none' | 'disabled' | 'denied' | 'offline' | 'error'; message: string } | null
});

let askedFor = '';
const holds = (me: any) => !!me?.permissions?.some((p: string) => p === 'mode.work' || p === '*');

export async function loadGate(me: any, force = false) {
  const who = me?.user?.id ?? '';
  if (!force && who && askedFor === who && gate.checked) return;
  askedFor = who;
  if (!me || !holds(me)) { Object.assign(gate, { checked: true, enabled: false, status: null, why: { kind: 'denied', message: 'Your group has no access to Work.' } }); return; }
  try {
    const s = await get<Status>('/api/work/v2/status');
    // while Work is switched off the server answers {enabled: false, message} (the reason) instead of an error
    const off = (s as Status & { message?: string }).message;
    Object.assign(gate, { checked: true, enabled: !!s.enabled, status: s.enabled ? s : null, why: s.enabled ? null : { kind: 'disabled', message: off || 'Semechka Work is not switched on for this server.' } });
  } catch (e) {
    let why: NonNullable<typeof gate.why> = { kind: 'error', message: 'Something unexpected happened. Try again.' };
    if (e instanceof ApiError) {
      if (e.status === 0) why = { kind: 'offline', message: e.message };
      else if (e.status === 404 || e.status === 405) why = { kind: 'none', message: 'Work is not available on this server.' };
      else if (e.status === 403) why = { kind: e.code === 'disabled' ? 'disabled' : 'denied', message: e.message && !/^Request failed/.test(e.message) ? e.message : 'Work is not available to you.' };
      else why = { kind: 'error', message: e.message };
    }
    Object.assign(gate, { checked: true, enabled: false, status: null, why });
  }
}
