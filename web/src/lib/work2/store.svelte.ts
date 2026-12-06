// Module-level state of Work (the same pattern as lib/chat/store.svelte.ts): whether this server offers it, the model registry,
// the person's profiles, the active profile's projects and conversations, and their background runs. Everything here is what
// the server returned; nothing is simulated or kept beyond this tab, except two per-browser conveniences in localStorage
// (the active profile, which projects are expanded).
import { goto } from '$app/navigation';
import { ApiError } from '../api';
import { app } from '../session.svelte';
import { toast } from '../toast.svelte';
import { gate, loadGate } from './gate.svelte';
import * as W from './client';
import { nameMany, nameOne } from './modelname';
import { MODE_ORDER, type Conversation, type Mode, type ModelLogo, type ModelRec, type Profile, type Project, type RunRec } from './types';

export { gate };

export const w2 = $state({
  models: [] as ModelRec[],
  modelsError: '',
  profiles: [] as Profile[],
  profilesLoaded: false,
  profilesError: '',
  profileId: '',
  projects: [] as Project[],
  conversations: [] as Conversation[],
  treeLoading: false,
  treeError: '',
  active: [] as RunRec[],
  /** the sidebar as a sheet on narrow screens */
  sheet: false,
  /** shown in the app header next to the tabs */
  title: '',
  open: {} as Record<string, boolean>,
  capabilities: null as import('./client').CapabilitiesRec | null,
  suggestions: [] as import('./client').SuggestionRec[],
  suggestionsError: '',
  selectedProjectId: null as string | null
});

const uid = () => app.me?.user?.id ?? 'anon';
function read<T>(k: string, d: T): T { try { const v = localStorage.getItem(k); return v === null ? d : (JSON.parse(v) as T); } catch { return d; } }
function write(k: string, v: unknown) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* storage unavailable: a per-browser convenience only */ } }

export async function loadModels() {
  try { w2.models = await W.models(); w2.modelsError = ''; } catch (e) { w2.modelsError = W.errMsg(e); }
}
/** The identifier of a model (its base ID, without a context size): the one a person can tell models apart by. */
export const idOf = (m: ModelRec) => m.base || m.label;
/** The model an ID names: its own catalogue ID, else its base identifier (the standard preset first). An empty or unknown ID
 * names no model. Names and logos both use this lookup, so a model's logo and name always belong together. */
export function findModel(id: string | null | undefined): ModelRec | null {
  if (!id) return null;
  return w2.models.find((m) => m.id === id) ?? w2.models.find((m) => !m.context_profile && idOf(m) === id)
    ?? w2.models.find((m) => idOf(m) === id) ?? null;
}
export const modelOf = (id: string | null | undefined) => findModel(id);
/** The logo of the model an ID names, or null (no logo, unknown or empty ID). For "Automatic", pass the model a run will really
 * use (the resolved setting's model id): the store does not know the automatic pick by itself. */
export const modelIcon = (id: string | null | undefined): ModelLogo | null => findModel(id)?.icon ?? null;
/** The name a model has everywhere in Work (see modelname.ts): its catalogue name when that names it, with its identifier when
 * it does not. Context sizes of one model share the standard preset's name. Names are checked across the whole catalogue. */
export function modelDisplay(m: ModelRec): string {
  const std = w2.models.filter((x) => !x.context_profile);
  const names = nameMany(std.map((x) => ({ alias: x.label, id: idOf(x) })));
  const own = m.context_profile ? (std.find((x) => baseKey(x) === baseKey(m)) ?? m) : m;
  const k = std.indexOf(own);
  return k >= 0 ? names[k] : nameOne(own.label, idOf(own));
}
export const modelLabel = (id: string | null | undefined, fallback = '') => {
  const m = modelOf(id);
  return m ? modelDisplay(m) : id ? fallback || id : fallback;
};

export async function loadProfiles() {
  try {
    w2.profiles = (await W.profiles()).filter((p) => !p.archived);
    w2.profilesError = '';
    const saved = read<string>(`sem.work2.profile.${uid()}`, '');
    const pick = w2.profiles.find((p) => p.id === w2.profileId) ?? w2.profiles.find((p) => p.id === saved) ?? w2.profiles[0];
    w2.profileId = pick?.id ?? '';
    w2.open = read(`sem.work2.open.${uid()}`, {});
  } catch (e) { w2.profilesError = W.errMsg(e); }
  finally { w2.profilesLoaded = true; }
}

export const activeProfile = () => w2.profiles.find((p) => p.id === w2.profileId) ?? null;

export async function selectProfile(id: string) {
  if (!w2.profiles.some((p) => p.id === id)) return;
  w2.profileId = id; write(`sem.work2.profile.${uid()}`, id);
  w2.projects = []; w2.conversations = [];
  await loadTree();
}

/** Archived projects this session has seen, by id: kept for looking a chat's project up, never listed as a normal project. */
const archivedKnown = new Map<string, Project>();

/** Projects and conversations of the active profile (standalone ones have no project). */
export async function loadTree() {
  const pid = w2.profileId;
  if (!pid) { w2.projects = []; w2.conversations = []; return; }
  w2.treeLoading = true;
  try {
    const [p, c] = await Promise.all([W.projects(pid), W.conversations({ profile_id: pid })]);
    if (pid !== w2.profileId) return;
    // archived projects are not listed; the ones this session has opened stay findable (a chat in one still shows its name)
    w2.projects = [...p.filter((x) => x.status !== 'archived'), ...[...archivedKnown.values()].filter((a) => a.profile_id === pid && !p.some((x) => x.id === a.id))];
    w2.conversations = c.filter((x) => !x.archived).sort((a, b) => (b.last_active_at ?? b.updated_at ?? 0) - (a.last_active_at ?? a.updated_at ?? 0));
    w2.treeError = '';
  } catch (e) { w2.treeError = W.errMsg(e); }
  finally { w2.treeLoading = false; }
}

/** Load what the Work screens need once per account: status, models, profiles, the tree and the background runs. */
let readyFor = '';
export async function ensureWork() {
  await loadGate(app.me);
  if (!gate.enabled) return;
  const who = uid();
  // a failed profile load is loaded again when asked (Try again), not taken as done
  if (readyFor === who && w2.profilesLoaded && !w2.profilesError) return;
  readyFor = who;
  await Promise.all([loadModels(), loadProfiles()]);
  await Promise.all([loadTree(), loadActive()]);
}

export async function loadActive() {
  try { w2.active = await W.activeRuns(); } catch { /* the badge is a convenience; the conversation itself shows the truth */ }
}
export const activeFor = (cid: string) => w2.active.find((r) => r.conversation_id === cid) ?? null;

export function upsertProfile(p: Profile) {
  const i = w2.profiles.findIndex((x) => x.id === p.id);
  if (p.archived) { if (i >= 0) w2.profiles.splice(i, 1); return; }
  if (i >= 0) w2.profiles[i] = { ...w2.profiles[i], ...p }; else w2.profiles.push(p);
}
export function upsertProject(p: Project) {
  if (p.profile_id && p.profile_id !== w2.profileId) return;
  if (p.status === 'archived') archivedKnown.set(p.id, p); else archivedKnown.delete(p.id);
  const i = w2.projects.findIndex((x) => x.id === p.id);
  if (i >= 0) w2.projects[i] = { ...w2.projects[i], ...p }; else w2.projects.push(p);
}
/** A project by its id, however the page got the id (the address, a link, the sidebar). A project belongs to one profile: when it
 * is one of this person's profiles, that profile becomes the active one; otherwise this fails, and no chat is made elsewhere.
 * Throws the server's error (404 for a project that is not the person's). */
export async function openProject(id: string): Promise<Project> {
  const p = await W.project(id);
  if (p.profile_id !== w2.profileId) {
    if (!w2.profiles.some((x) => x.id === p.profile_id)) throw new Error('This project belongs to a profile you do not have open here.');
    await selectProfile(p.profile_id);
  }
  upsertProject(p);
  return p;
}
export function upsertConversation(c: Conversation) {
  if (c.profile_id && c.profile_id !== w2.profileId) return;
  const i = w2.conversations.findIndex((x) => x.id === c.id);
  if (c.archived) { if (i >= 0) w2.conversations.splice(i, 1); return; }
  if (i >= 0) w2.conversations[i] = { ...w2.conversations[i], ...c }; else w2.conversations.unshift(c);
}
export function dropConversation(id: string) { const i = w2.conversations.findIndex((x) => x.id === id); if (i >= 0) w2.conversations.splice(i, 1); }
export function dropProject(id: string) {
  archivedKnown.delete(id);
  const i = w2.projects.findIndex((x) => x.id === id); if (i >= 0) w2.projects.splice(i, 1);
  w2.conversations = w2.conversations.filter((c) => c.project_id !== id);
}
export function toggleOpen(id: string, on?: boolean) {
  w2.open = { ...w2.open, [id]: on ?? !w2.open[id] };
  write(`sem.work2.open.${uid()}`, w2.open);
}

// ---- permission modes (the most specific choice wins; only the administrator limits it) -----------------------------------------------------

// The permission names and hints say what policy.py really does, never more than that. "auto" asks for the delete tool, memory
// and the calls its risk rules catch, so a plain `rm` in a command runs without asking. "full" asks only for the "external"
// effect, which no tool has, so it never asks: its hint must not say that anything is still asked about.
export const MODE_LABEL: Record<Mode, string> = { ask: 'Ask', auto: 'Auto, asks when risky', full: 'Skip permissions' };
export const MODE_HINT: Record<Mode, string> = {
  ask: 'Asks before it writes files, runs commands or uses the browser.',
  auto: 'Writes files, runs commands and uses the browser on its own. Its commands can delete files without asking. Asks before using the delete tool, saving memory or doing something Semechka marks as risky.',
  full: 'Never stops to ask, even for risky actions: writes and deletes files, runs commands, installs packages and uses the browser.'
};

/** The most permissive mode the administrator allows this person (status.modes), Ask when nothing is reported. */
export function ceiling(): Mode {
  const allowed = (gate.status?.modes ?? []).filter((m) => m.allowed).map((m) => m.id).filter((m): m is Mode => m in MODE_ORDER);
  return allowed.length ? allowed.reduce((a, b) => (MODE_ORDER[b] > MODE_ORDER[a] ? b : a)) : 'ask';
}
export const modeAllowed = (m: Mode) => MODE_ORDER[m] <= MODE_ORDER[ceiling()];

export type Effective = { mode: Mode; chosen: Mode; cappedBy: 'administrator' | null };
/** The mode a run would use, what the conversation asked for, and which level narrowed it (if any). */
export function effectiveMode(p: { profile?: Mode | null; project?: Mode | null; conversation?: Mode | null }): Effective {
  const chosen: Mode = p.conversation ?? p.project ?? p.profile ?? 'ask';
  const top = ceiling();
  return MODE_ORDER[top] < MODE_ORDER[chosen] ? { mode: top, chosen, cappedBy: 'administrator' } : { mode: chosen, chosen, cappedBy: null };
}

// ---- context sizes and reasoning --------------------------------------------------------------------------------------------

export const CONTEXT_ORDER = ['', 'fast', 'long', 'max', 'extended-long', 'extended-max'];
export const CONTEXT_LABEL: Record<string, string> = { '': 'Standard', fast: 'Fast', long: 'Long', max: 'Max', 'extended-long': 'Extended', 'extended-max': 'Extended max' };
export const REASONING_LABEL: Record<string, string> = {
  on: 'Reasoning on', off: 'Reasoning off', minimal: 'Light', low: 'Light', medium: 'Medium', high: 'High', xhigh: 'Extra High', max: 'Max'
};
export const REASONING_HINT: Record<string, string> = {
  default: 'What the model does on its own.', on: 'Thinks before each step.', off: 'Answers straight away. Faster.',
  minimal: 'Quick light reasoning.', low: 'Thinks briefly. Fastest.', medium: 'Balanced speed and reasoning depth.',
  high: 'Deep reasoning for hard tasks.', xhigh: 'Extra deep reasoning.', max: 'Maximum reasoning effort.'
};
/** The choice in this model's own terms, the way the server applies it (runs.fit_reasoning). null = the model's default. */
export function fitReasoning(choice: string | null | undefined, levels: string[]): string | null {
  if (!choice) return null;
  if (levels.includes(choice)) return choice;
  if (levels.includes('low')) {
    if (choice === 'off') return levels.includes('minimal') ? 'minimal' : 'low';
    if (choice === 'xhigh' || choice === 'max') {
      if (levels.includes('high') && !levels.includes('xhigh')) return 'high';
    }
    if (choice === 'on') return levels.includes('medium') ? 'medium' : 'low';
    return null;
  }
  return levels.includes('on') && ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'].includes(choice) ? 'on' : null;
}

export async function loadCapabilities(profileId?: string | null) {
  try {
    w2.capabilities = await W.capabilities(profileId ?? (w2.profileId || undefined));
  } catch { /* fallback to /me flags in UI */ }
}

export async function loadSuggestions(projectId?: string | null, profileId?: string | null) {
  try {
    const r = await W.suggestions(projectId ?? w2.selectedProjectId, profileId ?? (w2.profileId || undefined));
    w2.suggestions = Array.isArray(r) ? r : (r?.suggestions ?? r?.items ?? []);
    w2.suggestionsError = '';
  } catch (e) {
    w2.suggestions = [];
    w2.suggestionsError = W.errMsg(e);
  }
}

export async function pinWorkConversation(cid: string, pinned: boolean) {
  const c = await W.updateConversation(cid, { pinned });
  upsertConversation(c);
  return c;
}

export async function pinWorkProject(prj: string, pinned: boolean) {
  const p = await W.updateProject(prj, { pinned });
  upsertProject(p);
  return p;
}

export async function moveWorkConversation(cid: string, projectId: string | null) {
  const prevPid = w2.conversations.find((c) => c.id === cid)?.project_id ?? null;
  try {
    const c = await W.updateConversation(cid, { project_id: projectId });
    if (c.profile_id && c.profile_id !== w2.profileId) {
      dropConversation(cid);
    } else {
      upsertConversation(c);
    }
    const ids = [...new Set([prevPid, projectId].filter((x): x is string => !!x))];
    if (ids.length) {
      void Promise.all(ids.map((id) => W.project(id).then((p) => upsertProject(p)).catch(() => undefined)));
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('sem:project-conversations-changed', { detail: { projectIds: ids } }));
      }
    }
    return c;
  } catch (e) {
    const msg = e instanceof ApiError && e.status === 409
      ? (e.message || 'Stop the active run before moving this conversation.')
      : W.errMsg(e);
    toast(msg, 'bad');
    throw e;
  }
}

export function openConversation(item: { id: string; kind: 'chat' | 'work' }) {
  return goto(item.kind === 'work' ? `/work/c/${encodeURIComponent(item.id)}` : `/chat/${encodeURIComponent(item.id)}`);
}

export async function renameWorkConversation(cid: string, title: string) {
  const c = await W.updateConversation(cid, { title });
  upsertConversation(c);
  return c;
}

export async function removeWorkConversation(cid: string) {
  await W.deleteConversation(cid);
  dropConversation(cid);
}
/** Context sizes of one model share this key. */
export const baseKey = (m: ModelRec) => `${m.backend_id ?? ''}:${m.base ?? m.id}`;
/** The model's name without its context size: the standard preset's name when this person can see it. */
export const baseLabel = (m: ModelRec) => modelDisplay(m);

export const ROLE_LABEL: Record<string, string> = { orchestrator: 'Orchestrator', subagent: 'Agents it starts', research: 'Research', coding: 'Coding', review: 'Review' };

/** The model a role would use: the conversation's choice, else the project's, else the profile's. null = the server decides. */
export function roleModel(role: string, ...levels: (Record<string, any> | null | undefined)[]): { id: string | null; from: string | null } {
  const names = ['conversation', 'project', 'profile'];
  for (let i = 0; i < levels.length; i++) { const v = levels[i]?.[role]; if (typeof v === 'string' && v) return { id: v, from: names[i] ?? null }; }
  return { id: null, from: null };
}
