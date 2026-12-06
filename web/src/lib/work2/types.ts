// Types of the Semechka Work API (/api/work/v2, docs/work2/PLAN.md section 5.1) as the web client reads them.
// Field names follow the tables in backend/semechka/work/models.py without the `_enc` suffix (the server decrypts).
// Timestamps are epoch seconds (models.now()). Anything the contract leaves open is optional here, and the UI shows only
// what is present: an absent counter is left out, never guessed.
import type { ComponentProps } from 'svelte';
import type ModelIcon from '../components/chat/ModelIcon.svelte';

export type Mode = 'ask' | 'auto' | 'full';
export const MODES: Mode[] = ['ask', 'auto', 'full'];
export const MODE_ORDER: Record<Mode, number> = { ask: 0, auto: 1, full: 2 };
export const ROLES = ['orchestrator', 'subagent', 'research', 'coding', 'review'] as const;
export type Role = (typeof ROLES)[number];

export type Status = {
  enabled: boolean;
  ready: boolean;
  problems: string[];
  exec?: { backend: string; ready: boolean; detail?: string; configured?: boolean; reachable?: boolean; capabilities?: Record<string, unknown>;
    capacity?: Record<string, unknown>; problems?: string[] };
  research?: { search?: boolean; browser?: boolean; fetch?: boolean };
  modes?: { id: Mode; label: string; allowed: boolean; reason?: string }[];
  limits?: { max_parallel_agents?: number; max_depth?: number; [k: string]: unknown };
  models_ready?: number;
  orchestrator?: { running?: boolean; agents_running_here?: number };
  tools_unavailable?: string[];
};

/** The icon a model shows, typed as Chat's ModelIcon takes it (not copied): see routers/catalog.py and modelcaps.icon_of. */
export type ModelLogo = NonNullable<ComponentProps<typeof ModelIcon>['icon']>;

export type ModelRec = {
  id: string;
  label: string;
  family?: string;
  backend?: string;
  state: 'loaded' | 'loading' | 'unloaded' | 'unavailable';
  context?: number;
  tools: 'native' | 'json' | 'none';
  structured?: boolean;
  reasoning?: boolean;
  /** 'none' | 'toggle' | 'effort' */
  reasoning_mode?: 'none' | 'toggle' | 'effort' | string;
  /** the reasoning choices this model really has: on/off, or low/medium/high/xhigh/max; empty when it has none */
  reasoning_levels?: string[];
  reasoning_default?: string | null;
  effort_labels?: Record<string, string>;
  /** the model this is a context size of (its own id when there is only one) */
  base?: string;
  /** the logo Chat shows for this model; null = no logo, the page draws ModelIcon's own fallback */
  icon?: ModelLogo | null;
  /** '' = the standard preset, else fast | long | max | extended-long | extended-max */
  context_profile?: string;
  backend_id?: string;
  vision?: boolean;
  streaming?: boolean;
  parallel?: number;
  memory_gib?: number | null;
  work_ready: boolean;
  limitations?: string[];
  evidence?: Record<string, unknown>;
};

export type ModelPrefs = Partial<Record<Role, string>> & { reasoning?: string; pool?: string[]; max_models_per_run?: number };
export type ResearchPrefs = { depth?: 'quick' | 'standard' | 'deep'; max_sources?: number; academic?: boolean; recency_days?: number | null; languages?: string[] };
export type ExecPrefs = { network?: 'none' | 'egress'; mem_mb?: number; cpus?: number; browser?: boolean };

export type Profile = {
  id: string;
  name: string;
  description?: string;
  identity?: string;
  instructions?: string;
  background?: string;
  model_prefs?: ModelPrefs;
  research_prefs?: ResearchPrefs;
  exec_prefs?: ExecPrefs;
  tool_prefs?: { disabled?: string[] };
  permission_mode?: Mode;
  color?: string;
  archived?: boolean;
  created_at?: number;
  updated_at?: number;
};

export type Project = {
  id: string;
  profile_id: string;
  name: string;
  brief?: string;
  objectives?: string;
  instructions?: string;
  permission_mode?: Mode | null;
  model_prefs?: ModelPrefs | null;
  workspace_id?: string;
  status?: 'active' | 'archived';
  pinned?: boolean;
  pinned_at?: number | null;
  created_at?: number;
  updated_at?: number;
  counts?: { knowledge?: number; decisions?: number; conversations?: number; chat_conversations?: number };
};

export type ProjectConvItem = {
  id: string;
  title: string;
  kind: 'work' | 'chat';
  mode: string;
  project_id?: string | null;
  profile_id?: string;
  model_id?: string | null;
  pinned?: boolean;
  pinned_at?: number | null;
  archived?: boolean;
  active_run_id?: string | null;
  running?: boolean;
  created_at?: number;
  updated_at?: number;
  last_active_at?: number;
};

export type ProjectConversationsResponse = {
  work: ProjectConvItem[];
  chat: ProjectConvItem[];
  items: ProjectConvItem[];
};

export type ProjectSearchHit = {
  kind: string;
  mode?: string;
  id: string;
  title: string;
  snippet: string;
  score: number;
  href?: string;
  project_id?: string;
  conversation_id?: string;
  artifact_id?: string;
};

export type Conversation = {
  id: string;
  profile_id: string;
  project_id?: string | null;
  title: string;
  permission_mode?: Mode | null;
  model_overrides?: ModelPrefs | null;
  last_run_id?: string | null;
  active_run_id?: string | null;
  pinned?: boolean;
  pinned_at?: number | null;
  archived?: boolean;
  research_prefs?: ResearchPrefs | null;
  created_at?: number;
  updated_at?: number;
  last_active_at?: number;
};

export type Citation = { n: number; source_id?: string; url?: string; title?: string };
export type Attachment = { source_id?: string; artifact_id?: string; workspace_path?: string; title: string };

export type Message = {
  id: string;
  conversation_id?: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  run_id?: string | null;
  attachments?: Attachment[];
  citations?: Citation[];
  client_msg_id?: string | null;
  created_at?: number;
};

export type Delivery = 'message' | 'queue' | 'interrupt' | 'redirect';
export type CancelMode = 'normal' | 'graceful' | 'hard';
export type UncancellableOp = { agent_id?: string | null; kind?: string; detail: string; ts?: number };
export type SendResult = { message_id: string; run_id: string; delivered: 'new_run' | 'inbox' | 'queued' };

export const RUN_ACTIVE = ['planning', 'planned', 'running', 'paused', 'wrapping_up', 'cancelling'] as const;
export const RUN_DONE = ['succeeded', 'partial_success', 'failed', 'cancelled'] as const;
export type RunStatus = (typeof RUN_ACTIVE)[number] | (typeof RUN_DONE)[number];

export type AgentStatus = 'queued' | 'running' | 'waiting_approval' | 'waiting_children' | 'waiting_input' | 'paused' | 'interrupted'
  | 'succeeded' | 'failed' | 'cancelling' | 'cancelled';

export type AgentRec = {
  /** only in GET /runs?active=1: what the agent does now (doing.ts) */
  doing?: import('./doing').Glance;
  id: string;
  run_id?: string;
  task_id?: string | null;
  parent_agent_id?: string | null;
  depth?: number;
  role: string;
  title?: string;           // the objective shown in the tree
  name?: string;
  icon_key?: number;
  ui_status?: 'queued' | 'working' | 'done' | 'failed' | 'cancelled' | string;
  model_id?: string;
  model_label?: string;
  status: AgentStatus | string;
  step_n?: number;
  used_tokens_in?: number;
  used_tokens_out?: number;
  used_tool_calls?: number;
  used_wall_ms?: number;
  waiting_on?: Record<string, unknown> | null;
  result_summary?: string;
  error?: string;
  started_at?: number | null;
  finished_at?: number | null;
};

export type TaskRec = { id: string; key?: string; title: string; role?: string; status: string; depends_on?: string[]; result_summary?: string };

export type RunRec = {
  id: string;
  conversation_id: string;
  profile_id?: string;
  project_id?: string | null;
  title?: string;
  mode?: Mode;
  status: RunStatus | string;
  plan_version?: number;
  plan?: { tasks?: TaskRec[] } | null;
  tasks?: TaskRec[];
  agents?: AgentRec[];
  used_tokens_in?: number;
  used_tokens_out?: number;
  /** the run's token total (budget events send the total, not in and out) */
  used_tokens?: number;
  used_tool_calls?: number;
  used_agents?: number;
  used_wall_ms?: number;
  /** the real speed of the model reply that wrote the run's final answer (null or absent: none was measured) */
  answer_speed?: { tokens_per_s: number; tps_source?: string } | null;
  budget?: Record<string, number>;
  last_event_id?: number;
  error?: string;
  cancel_mode?: CancelMode | null;
  graceful_stop?: boolean;
  uncancellable_ops?: UncancellableOp[];
  created_at?: number;
  started_at?: number | null;
  finished_at?: number | null;
  pending_approvals?: number;
  /** the tool calls waiting for a person now (call records: id, agent_id, tool, args, effect, risk, approval_reason) */
  approvals?: (Record<string, any> & { id: string; agent_id?: string; tool: string; status?: string })[];
  /** saved artifacts of the run: the count (one query for a list), and the records with the snapshot */
  artifact_count?: number;
  artifacts?: Record<string, any>[];
};

export type SourceRec = {
  id: string;
  n?: number;
  run_id?: string | null;
  agent_id?: string | null;
  url: string;
  final_url?: string;
  title?: string;
  site?: string;
  domain?: string;
  query?: string;
  tool_call_id?: string;
  favicon_url?: string | null;
  kind?: 'web' | 'pdf' | 'academic' | 'file' | 'browser' | 'library' | 'workspace' | string;
  retrieved_at?: number;
  status_code?: number | null;
  content_sha256?: string;
  snippet?: string;
  meta?: { doi?: string; authors?: string[]; published?: string; engine?: string; query?: string };
};

export type FindingStatus = 'verified' | 'conflicting' | 'assumption' | 'open';
export type FindingRec = { id: string; run_id?: string | null; claim: string; status: FindingStatus | string; confidence?: number; source_ids?: string[]; notes?: string; created_at?: number };

export type ArtifactRec = {
  id: string;
  title: string;
  kind: 'report' | 'document' | 'presentation' | 'spreadsheet' | 'chart' | 'code' | 'data' | 'html' | 'image' | 'video' | 'audio' | 'pdf' | 'other' | string;
  mime?: string;
  size?: number;
  sha256?: string;
  run_id?: string | null;
  conversation_id?: string | null;
  project_id?: string | null;
  workspace_path?: string | null;
  agent_id?: string | null;
  tool_call_id?: string | null;
  step_n?: number | null;
  message_id?: string | null;
  version_n?: number;
  interactive?: boolean;
  created_at?: number;
  updated_at?: number;
};

export type MemoryRec = {
  id: string;
  profile_id?: string;
  project_id?: string | null;
  scope: 'profile' | 'project';
  kind: 'fact' | 'preference' | 'context' | 'lesson' | string;
  text: string;
  status: 'proposed' | 'active' | 'rejected';
  provenance?: { run_id?: string; conversation_id?: string; message_id?: string; by?: 'user' | 'agent' };
  pinned?: boolean;
  created_at?: number;
  updated_at?: number;
};

export type DecisionRec = { id: string; title: string; decision: string; rationale?: string; status: 'proposed' | 'active' | 'superseded' | 'rejected' | string; created_at?: number; updated_at?: number };

export type KnowledgeRec = { id: string; kind: 'file' | 'note' | 'url' | 'research' | string; title: string; filename?: string; mime?: string; size?: number;
  status: 'pending' | 'indexed' | 'failed' | string; error?: string; text_chars?: number; created_at?: number };

export type FileEntry = { path: string; kind: 'file' | 'dir'; size?: number; mtime?: number; mime?: string; origin?: 'source' | 'generated' | null };

export type BrowserSession = { id: string; agent_id?: string | null; url: string; title?: string; state?: 'open' | 'closed' | string; updated_at?: number };

export type ToolCallStatus = 'requested' | 'awaiting_approval' | 'approved' | 'running' | 'succeeded' | 'failed' | 'denied' | 'interrupted' | 'cancelled';

/** One frame of the run stream. Durable events carry `id` (wk_events.id); `delta` frames are ephemeral and carry none. */
export type WorkEvent = { id?: number; type: string; run_id?: string; agent_id?: string | null; task_id?: string | null; ts?: number; [k: string]: any };
