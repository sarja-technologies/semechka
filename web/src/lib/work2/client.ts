// Typed wrappers over /api/work/v2 (PLAN.md 5.1). Every call goes through $lib/api: same-origin cookies, the CSRF header on
// unsafe methods and one ApiError shape ({status, code, message}) for every failure.
import { get, post, patch, del, qs, sendForm, upload, ApiError } from '../api';
import type {
  ArtifactRec, BrowserSession, CancelMode, Conversation, DecisionRec, Delivery, FileEntry, FindingRec, KnowledgeRec, MemoryRec, Message,
  ModelLogo, ModelRec, Profile, Project, ProjectConversationsResponse, ProjectSearchHit, RunRec, SendResult, SourceRec, Status
} from './types';

export const BASE = '/api/work/v2';
const e = encodeURIComponent;
/** A list answer may come bare or wrapped ({items}, {entries}); the client accepts both so the contract can settle either way. */
const items = <T>(r: any, key = 'items'): T[] => (Array.isArray(r) ? r : Array.isArray(r?.[key]) ? r[key] : Array.isArray(r?.items) ? r.items : []);

// ---- status and models --------------------------------------------------------------------------------------------------
export const status = () => get<Status>(`${BASE}/status`);
export const models = async () => items<ModelRec>(await get(`${BASE}/models`), 'models');
/** One resolved choice: what a run would use for the one model and its reasoning (GET /models/auto, read-only). */
export type ResolvedChoice = {
  model: { id: string; label: string; base?: string; icon?: ModelLogo | null } | null;
  from: 'conversation' | 'project' | 'profile' | 'automatic';
  /** a saved choice the run cannot use: the run uses the automatic pick instead */
  unusable: { from: 'conversation' | 'project' | 'profile'; id: string } | null;
  /** value: the level a run sends (null = none); default: the level the model measurably uses when none is sent, else null */
  reasoning: { value: string | null; from: 'conversation' | 'project' | 'profile' | null; levels: string[]; default: string | null };
};
export type Resolved = { id: string | null; label: string | null; setting: ResolvedChoice; inherited: ResolvedChoice };
/** What a new run of this profile / project would use, given the conversation's own (possibly unsaved) choice. Loads nothing. */
export const resolveModels = (q: { profile_id: string; project_id?: string | null; model?: string; reasoning?: string }) =>
  get<Resolved>(`${BASE}/models/auto${qs({ profile_id: q.profile_id, project_id: q.project_id ?? '', model: q.model ?? '', reasoning: q.reasoning ?? '' })}`);

// ---- profiles -------------------------------------------------------------------------------------------------------------
export const profiles = async () => items<Profile>(await get(`${BASE}/profiles`), 'profiles');
export const profile = (pid: string) => get<Profile>(`${BASE}/profiles/${e(pid)}`);
export const createProfile = (b: Partial<Profile> & { name: string }) => post<Profile>(`${BASE}/profiles`, b);
export const updateProfile = (pid: string, b: Partial<Profile>) => patch<Profile>(`${BASE}/profiles/${e(pid)}`, b);
/** Archive (default) or, with purge, delete everything the profile owns. */
export const deleteProfile = (pid: string, purge = false) => del(`${BASE}/profiles/${e(pid)}${qs({ purge: purge ? 1 : '' })}`);

// ---- knowledge (profile or project) --------------------------------------------------------------------------------------
type Owner = { profile: string } | { project: string };
const ownerPath = (o: Owner) => ('profile' in o ? `${BASE}/profiles/${e(o.profile)}` : `${BASE}/projects/${e(o.project)}`);
export const knowledge = async (o: Owner) => items<KnowledgeRec>(await get(`${ownerPath(o)}/knowledge`), 'sources');
export const addKnowledgeFile = (o: Owner, file: File) => upload<KnowledgeRec>(`${ownerPath(o)}/knowledge`, file);
export const addKnowledgeNote = (o: Owner, title: string, text: string) => post<KnowledgeRec>(`${ownerPath(o)}/knowledge`, { title, text });
export const deleteKnowledge = (sid: string) => del(`${BASE}/knowledge/${e(sid)}`);

// ---- memory -----------------------------------------------------------------------------------------------------------------
export const memories = async (pid: string, f: { project_id?: string; status?: string } = {}) => items<MemoryRec>(await get(`${BASE}/profiles/${e(pid)}/memories${qs(f)}`), 'memories');
export const addMemory = (pid: string, b: { text: string; kind: string; scope: 'profile' | 'project'; project_id?: string }) => post<MemoryRec>(`${BASE}/profiles/${e(pid)}/memories`, b);
export const updateMemory = (mid: string, b: { text?: string; status?: string; pinned?: boolean }) => patch<MemoryRec>(`${BASE}/memories/${e(mid)}`, b);
export const deleteMemory = (mid: string) => del(`${BASE}/memories/${e(mid)}`);

// ---- projects ---------------------------------------------------------------------------------------------------------------
export const projects = async (pid: string) => items<Project>(await get(`${BASE}/profiles/${e(pid)}/projects`), 'projects');
export const createProject = (pid: string, b: Partial<Project> & { name: string }) => post<Project>(`${BASE}/profiles/${e(pid)}/projects`, b);
export const project = (prj: string) => get<Project>(`${BASE}/projects/${e(prj)}`);
export const updateProject = (prj: string, b: Partial<Project>) => patch<Project>(`${BASE}/projects/${e(prj)}`, b);
export const deleteProject = (prj: string, purge = false) => del(`${BASE}/projects/${e(prj)}${qs({ purge: purge ? 1 : '' })}`);
export const projectConversations = (prj: string, archived = false) =>
  get<ProjectConversationsResponse>(`${BASE}/projects/${e(prj)}/conversations${qs({ archived: archived ? 1 : '' })}`);
export const searchProject = async (prj: string, q: string) => items<ProjectSearchHit>(await get(`${BASE}/projects/${e(prj)}/search${qs({ q })}`), 'results');
export const decisions = async (prj: string) => items<DecisionRec>(await get(`${BASE}/projects/${e(prj)}/decisions`), 'decisions');
export const addDecision = (prj: string, b: { title: string; decision: string; rationale?: string }) => post<DecisionRec>(`${BASE}/projects/${e(prj)}/decisions`, b);
export const updateDecision = (id: string, b: Partial<DecisionRec>) => patch<DecisionRec>(`${BASE}/decisions/${e(id)}`, b);
export const deleteDecision = (id: string) => del(`${BASE}/decisions/${e(id)}`);
export const findings = async (prj: string) => items<FindingRec>(await get(`${BASE}/projects/${e(prj)}/findings`), 'findings');
export const projectArtifacts = async (prj: string) => items<ArtifactRec>(await get(`${BASE}/projects/${e(prj)}/artifacts`), 'artifacts');
export const projectSources = async (prj: string) => items<SourceRec>(await get(`${BASE}/projects/${e(prj)}/sources`), 'sources');
export const projectRuns = async (prj: string) => items<RunRec>(await get(`${BASE}/projects/${e(prj)}/runs`), 'runs');

// ---- artifacts -----------------------------------------------------------------------------------------------------------
export const artifact = (aid: string) => get<ArtifactRec>(`${BASE}/artifacts/${e(aid)}`);
/** The artifact's bytes. The server always answers it as an attachment (a link to it downloads); fetch() reads it as text. */
export const artifactContentUrl = (aid: string) => `${BASE}/artifacts/${e(aid)}/content`;
/** A page-safe rendering (images, SVG, text and HTML; PDF has none and answers 415), served with a CSP sandbox. */
export const artifactPreviewUrl = (aid: string, interactive = false) => `${BASE}/artifacts/${e(aid)}/preview${interactive ? '?interactive=1' : ''}`;

// ---- conversations and messages -----------------------------------------------------------------------------------------
export const conversations = async (f: { profile_id: string; project_id?: string; standalone?: boolean }) =>
  items<Conversation>(await get(`${BASE}/conversations${qs({ profile_id: f.profile_id, project_id: f.project_id, standalone: f.standalone ? 1 : '' })}`), 'conversations');
export const createConversation = (b: { profile_id: string; project_id?: string | null; title?: string; idempotency_key?: string }) => post<Conversation>(`${BASE}/conversations`, b);
export const conversation = (cid: string) => get<Conversation>(`${BASE}/conversations/${e(cid)}`);
export const updateConversation = (cid: string, b: Partial<Pick<Conversation, 'title' | 'permission_mode' | 'model_overrides' | 'archived' | 'pinned' | 'project_id' | 'research_prefs'>>) => patch<Conversation>(`${BASE}/conversations/${e(cid)}`, b);
export const deleteConversation = (cid: string) => del(`${BASE}/conversations/${e(cid)}`);
export const messages = async (cid: string) => items<Message>(await get(`${BASE}/conversations/${e(cid)}/messages`), 'messages');
export const sendMessage = (cid: string, b: { text: string; attachments?: unknown[]; kind?: Delivery; client_msg_id: string }) =>
  post<SendResult>(`${BASE}/conversations/${e(cid)}/messages`, b);

// ---- runs ------------------------------------------------------------------------------------------------------------------
export const activeRuns = async () => items<RunRec>(await get(`${BASE}/runs?active=1`), 'runs');
export const run = (rid: string) => get<RunRec>(`${BASE}/runs/${e(rid)}`);
export const runEventsUrl = (rid: string) => `${BASE}/runs/${e(rid)}/events`;
export const transcript = (rid: string, aid: string) => get<{ steps: any[]; tool_calls: any[] }>(`${BASE}/runs/${e(rid)}/agents/${e(aid)}/transcript`);
export const cancelRun = (rid: string, mode: CancelMode = 'normal') => post<RunRec>(`${BASE}/runs/${e(rid)}/cancel`, { mode });
export const pauseRun = (rid: string) => post<RunRec>(`${BASE}/runs/${e(rid)}/pause`);
export const resumeRun = (rid: string) => post<RunRec>(`${BASE}/runs/${e(rid)}/resume`);
export const revisePlan = (rid: string, tasks: unknown[]) => post<RunRec>(`${BASE}/runs/${e(rid)}/plan`, { tasks });
export const approvePlan = (rid: string) => post<RunRec>(`${BASE}/runs/${e(rid)}/plan/approve`);
export const cancelAgent = (aid: string, mode?: CancelMode) => post(`${BASE}/agents/${e(aid)}/cancel`, mode ? { mode } : undefined);
export const decide = (tcid: string, decision: 'approve' | 'deny', note?: string) => post(`${BASE}/tool_calls/${e(tcid)}/decision`, { decision, ...(note ? { note } : {}) });
export const toolResult = (tcid: string) => get<{ status?: string; content?: string; output?: string; summary?: string; data?: any; error?: string }>(`${BASE}/tool_calls/${e(tcid)}/result`);
export const browserSessions = async (rid: string) => items<BrowserSession>(await get(`${BASE}/runs/${e(rid)}/browser`), 'sessions');
export const screenshotUrl = (bid: string, v?: number | string) => `${BASE}/browser/${e(bid)}/screenshot${v ? `?v=${e(String(v))}` : ''}`;

// ---- workspace (a project's, or a standalone conversation's `conv:<cid>`) --------------------------------------------------
export type WsOwner = { project: string } | { conversation: string };
export const wsBase = (o: WsOwner) => ('project' in o ? `${BASE}/projects/${e(o.project)}/workspace` : `${BASE}/conversations/${e(o.conversation)}/workspace`);
export const wsTree = async (o: WsOwner, path = '', depth = 1) => items<FileEntry>(await get(`${wsBase(o)}/tree${qs({ path, ...(depth > 1 ? { depth } : {}) })}`), 'entries');
export const wsSearch = async (o: WsOwner, q: string) => items<FileEntry>(await get(`${wsBase(o)}/search${qs({ q })}`), 'entries');
export const wsZipUrl = (o: WsOwner, path = '') => `${wsBase(o)}/zip${qs({ path })}`;
/** A workspace file. The server answers every file as an application/octet-stream attachment: a link to it downloads it,
 *  and a page shows it only from a typed copy (wsBlobUrl). */
export const wsFileUrl = (o: WsOwner, path: string) => `${wsBase(o)}/file${qs({ path })}`;
/** A same-page object URL of a workspace file with the type the viewer needs (an image, a PDF); revoke it when done. */
export async function wsBlobUrl(o: WsOwner, path: string, type: string, max = 50_000_000): Promise<string> {
  let r: Response;
  try { r = await fetch(wsFileUrl(o, path), { credentials: 'same-origin' }); }
  catch { throw new ApiError(0, { code: 'offline', message: 'Cannot reach the server. Check your connection.' }); }
  if (!r.ok) { const b = await r.json().catch(() => null); throw new ApiError(r.status, b?.detail && typeof b.detail === 'object' ? b.detail : { message: r.statusText }); }
  const buf = await r.arrayBuffer();
  if (buf.byteLength > max) throw new ApiError(413, { code: 'too_large', message: 'This file is too large to show here. Download it to open it.' });
  return URL.createObjectURL(new Blob([buf], { type }));
}
export function wsUpload(o: WsOwner, path: string, file: File) {
  const fd = new FormData(); fd.append('file', file, file.name);
  return sendForm<FileEntry>('PUT', `${wsBase(o)}/file${qs({ path })}`, fd);
}
export const wsDelete = (o: WsOwner, path: string) => del(`${wsBase(o)}/file${qs({ path })}`);
export const wsExec = (o: WsOwner, command: string, cwd?: string) => post<{ exec_id: string }>(`${wsBase(o)}/exec`, { command, ...(cwd ? { cwd } : {}) });
export const execStreamUrl = (id: string) => `${BASE}/exec/${e(id)}/stream`;
export const cancelExec = (id: string) => post(`${BASE}/exec/${e(id)}/cancel`);

/** Read a workspace file as text, refusing to pull more than `max` bytes into the page (the viewer says it was too large). */
export async function wsText(o: WsOwner, path: string, max = 1_000_000): Promise<{ text: string; truncated: boolean; size: number }> {
  let r: Response;
  try { r = await fetch(wsFileUrl(o, path), { credentials: 'same-origin' }); }
  catch { throw new ApiError(0, { code: 'offline', message: 'Cannot reach the server. Check your connection.' }); }
  if (!r.ok) { const b = await r.json().catch(() => null); throw new ApiError(r.status, b?.detail && typeof b.detail === 'object' ? b.detail : { message: r.statusText }); }
  const size = Number(r.headers.get('content-length') || 0);
  const buf = await r.arrayBuffer();
  const slice = buf.byteLength > max ? buf.slice(0, max) : buf;
  return { text: new TextDecoder().decode(slice), truncated: buf.byteLength > max, size: size || buf.byteLength };
}

/** Plain-language reason Work cannot be used, from a failed status call. */
export function unavailable(err: unknown): { kind: 'none' | 'disabled' | 'denied' | 'offline' | 'error'; message: string } {
  if (err instanceof ApiError) {
    if (err.status === 0) return { kind: 'offline', message: err.message };
    if (err.status === 404 || err.status === 405) return { kind: 'none', message: 'Work is not available on this server.' };
    if (err.status === 403) return { kind: err.code === 'disabled' ? 'disabled' : 'denied', message: err.message && !/^Request failed/.test(err.message) ? err.message : 'Work is not available to you.' };
    return { kind: 'error', message: err.message };
  }
  return { kind: 'error', message: 'Something unexpected happened. Try again.' };
}
export const errMsg = (err: unknown) => (err instanceof ApiError ? err.message : 'Something unexpected happened. Try again.');

// ---- work2:overhaul (0.24.0) extended API helpers ----
export type ArtifactVersionRec = {
  id: string;
  artifact_id: string;
  version_n: number;
  title: string;
  kind: string;
  mime: string;
  size: number;
  sha256?: string;
  workspace_path?: string | null;
  note?: string;
  created_by_user_id?: string | null;
  created_by_agent_id?: string | null;
  created_at: number;
};

export type CapabilitiesRec = {
  attachments: boolean;
  media_library: boolean;
  image_generation: boolean;
  web_search: boolean;
  academic_search: boolean;
  browser: boolean;
  sandbox_shell: boolean;
  persistent_workspace: boolean;
  knowledge: boolean;
  voice_input: boolean;
  mcp_servers: { id: string; label: string; description?: string }[];
  skills: { id: string; name: string; description?: string; scope?: string }[];
};

export type SuggestionRec = {
  id: string;
  title: string;
  prompt: string;
  kind: string;
};

export type UniversalSearchHit = {
  id: string;
  kind: 'chat' | 'chat_message' | 'work' | 'work_message' | 'project' | 'knowledge' | 'artifact' | 'file' | 'library' | 'model' | 'plugin' | 'setting' | string;
  title: string;
  subtitle?: string;
  snippet?: string;
  href: string;
  conversation_id?: string;
  message_id?: string;
  project_id?: string;
  profile_id?: string;
  artifact_id?: string;
  updated_at?: number;
  meta?: Record<string, unknown>;
};

export type UniversalSearchResponse = {
  query: string;
  elapsed_ms: number;
  counts: Record<string, number>;
  results: UniversalSearchHit[];
};

const WORK2_BASE = '/api/work/v2';

export function capabilities(profileId?: string | null): Promise<CapabilitiesRec> {
  return get(`${WORK2_BASE}/capabilities${qs({ profile_id: profileId ?? undefined })}`);
}

export function suggestions(projectId?: string | null, profileId?: string | null): Promise<{ suggestions?: SuggestionRec[]; items?: SuggestionRec[] } | SuggestionRec[]> {
  return get(`${WORK2_BASE}/suggestions${qs({ project_id: projectId ?? undefined, profile_id: profileId ?? undefined })}`);
}

export function conversationArtifacts(cid: string): Promise<any[]> {
  return get(`${WORK2_BASE}/conversations/${encodeURIComponent(cid)}/artifacts`);
}

export function runArtifacts(rid: string): Promise<any[]> {
  return get(`${WORK2_BASE}/runs/${encodeURIComponent(rid)}/artifacts`);
}

export function createArtifactJson(
  cid: string,
  body: { title: string; kind: string; content: string; mime?: string; workspace_path?: string | null; note?: string }
): Promise<any> {
  return post(`${WORK2_BASE}/conversations/${encodeURIComponent(cid)}/artifacts`, body);
}

export async function uploadArtifact(cid: string, form: FormData): Promise<any> {
  const { api } = await import('../api');
  return api('POST', `${WORK2_BASE}/conversations/${encodeURIComponent(cid)}/artifacts`, form);
}

export function patchArtifact(
  aid: string,
  body: { title?: string; content?: string; note?: string }
): Promise<any> {
  return patch(`${WORK2_BASE}/artifacts/${encodeURIComponent(aid)}`, body);
}

export function artifactVersions(aid: string): Promise<ArtifactVersionRec[]> {
  return get(`${WORK2_BASE}/artifacts/${encodeURIComponent(aid)}/versions`);
}

export function restoreArtifactVersion(aid: string, vid: string): Promise<any> {
  return post(`${WORK2_BASE}/artifacts/${encodeURIComponent(aid)}/versions/${encodeURIComponent(vid)}/restore`, {});
}

export function deleteArtifact(aid: string): Promise<{ deleted: boolean }> {
  return del(`${WORK2_BASE}/artifacts/${encodeURIComponent(aid)}`);
}

export function universalSearch(q: string, types?: string[], limit = 40): Promise<UniversalSearchResponse> {
  return get(`/api/search${qs({ q, types: types?.length ? types.join(',') : undefined, limit })}`);
}

export function refreshUniversalSearch(): Promise<{ ok: boolean }> {
  return post('/api/search/refresh', {});
}
