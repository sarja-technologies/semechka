/**
 * Typed client for the Semechka Video Studio AI Film Orchestrator API (/api/film/*).
 */
import { api, get, post } from '$lib/api';

export interface FilmModelCap {
  id: string;
  model_id: string;
  alias: string;
  kind: 'image' | 'video';
  modes: string[];
  mode_max_refs: Record<string, number>;
  vram_gb: number;
  typical_s: number;
  strengths: string;
  min_duration_s?: number;
  max_duration_s?: number;
  fps?: number;
  native_audio?: boolean;
  enabled: boolean;
  loaded: boolean;
}

export interface FilmCapabilities {
  planner_model: string | null;
  planner_ready: boolean;
  images: FilmModelCap[];
  videos: FilmModelCap[];
}

export interface FilmContinuityBible {
  subjects?: string[];
  locations?: string[];
  visual_style?: string;
  lighting?: string;
}

export interface FilmPlanRef {
  id: string;
  label: string;
  model_id: string;
  model_real_id: string;
  model_alias: string;
  mode: string;
  prompt: string;
  width: number;
  height: number;
  depends_on: string[];
  est_vram_mb: number;
  est_seconds: number;
}

export interface FilmPlanShot {
  id: string;
  title: string;
  duration_s: number;
  model_id: string;
  model_real_id: string;
  model_alias: string;
  mode: string;
  prompt: string;
  negative_prompt?: string;
  camera?: string;
  transition_in: 'cut' | 'crossfade' | 'fadeblack';
  source_ref: string | null;
  reference_ids: string[];
  chain_from_prev_last_frame: boolean;
  width: number;
  height: number;
  fps: number;
  rationale: string;
  est_vram_mb: number;
  est_seconds: number;
}

export interface FilmPlan {
  title: string;
  target_duration_s: number;
  planned_duration_s: number;
  aspect: string;
  resolution: string;
  output_fps?: number;
  speed_pref: string;
  model_policy: string;
  planner_model: string;
  continuity_bible: FilmContinuityBible;
  references: FilmPlanRef[];
  shots: FilmPlanShot[];
  estimates: {
    total_nodes: number;
    reference_count: number;
    shot_count: number;
    est_generation_seconds: number;
    peak_vram_mb: number;
  };
  validation_history?: { attempt: number; valid: boolean; errors: string[] }[];
}

export interface FilmNodeOut {
  id: string;
  node_key: string;
  node_type: 'reference_image' | 'video_shot' | 'extract_last_frame' | 'assemble';
  seq: number;
  title: string;
  status: 'pending' | 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  model_id: string | null;
  model_real_id: string | null;
  model_alias: string | null;
  mode: string | null;
  depends_on: string[];
  params: Record<string, any>;
  resource: { est_vram_mb?: number; est_seconds?: number };
  media_job_id: string | null;
  progress: number | null;
  progress_text: string;
  output_asset_id: string | null;
  qc: { ok?: boolean; width?: number; height?: number; measured_duration_s?: number; flags?: string[] };
  retries: number;
  error: string | null;
  started_at: number | null;
  finished_at: number | null;
}

export interface FilmProductionOut {
  id: string;
  project_id: string;
  title: string;
  brief: string;
  status: 'planning' | 'planned' | 'running' | 'paused' | 'assembling' | 'completed' | 'failed' | 'cancelled';
  stage?: string;
  target_duration_s: number;
  planned_duration_s: number;
  measured_duration_s: number | null;
  aspect: string;
  resolution: string;
  output_fps?: number;
  soundtrack_asset_id?: string | null;
  origin_client?: string;
  batch_id?: string | null;
  speed_pref: string;
  model_policy: string;
  planner_model: string;
  continuity_bible: FilmContinuityBible;
  estimates: Record<string, any>;
  validation_history: { attempt: number; valid: boolean; errors: string[] }[];
  final_probe?: Record<string, any> | null;
  output_asset_id: string | null;
  error: string | null;
  counts: Record<string, number>;
  shot_progress?: { completed_shots: number; total_shots: number; current_shot: number | null };
  nodes?: FilmNodeOut[];
  created_at: number;
  updated_at: number;
  finished_at: number | null;
}

export const getFilmCapabilities = () => get<FilmCapabilities>('/api/film/capabilities');

export const planFilm = (body: {
  brief: string;
  target_duration_s: number;
  aspect: string;
  resolution: string;
  output_fps?: number;
  speed_pref: string;
  model_policy: string;
  reference_asset_ids?: string[];
  media_attachments?: { id: string; role: string }[];
  soundtrack_asset_id?: string | null;
}) => post<{ plan: FilmPlan }>('/api/film/plan', body);

export const createFilmProduction = (body: {
  project_id?: string | null;
  brief: string;
  target_duration_s: number;
  aspect: string;
  resolution: string;
  output_fps?: number;
  speed_pref: string;
  model_policy: string;
  reference_asset_ids?: string[];
  media_attachments?: { id: string; role: string }[];
  soundtrack_asset_id?: string | null;
  plan?: FilmPlan | null;
  auto_start?: boolean;
}) => post<FilmProductionOut>('/api/film/productions', body);

export const listFilmProductions = (projectId?: string) =>
  get<{ productions: FilmProductionOut[] }>(projectId ? `/api/film/productions?project_id=${encodeURIComponent(projectId)}` : '/api/film/productions');

export const getFilmProduction = (fid: string) => get<FilmProductionOut>(`/api/film/productions/${encodeURIComponent(fid)}`);
export const getFilmManifest = (fid: string) => get<Record<string, any>>(`/api/film/productions/${encodeURIComponent(fid)}/manifest`);

export const startFilmProduction = (fid: string) => post<FilmProductionOut>(`/api/film/productions/${encodeURIComponent(fid)}/start`);
export const pauseFilmProduction = (fid: string) => post<FilmProductionOut>(`/api/film/productions/${encodeURIComponent(fid)}/pause`);
export const resumeFilmProduction = (fid: string) => post<FilmProductionOut>(`/api/film/productions/${encodeURIComponent(fid)}/resume`);
export const cancelFilmProduction = (fid: string) => post<FilmProductionOut>(`/api/film/productions/${encodeURIComponent(fid)}/cancel`);
export const assembleFilmProduction = (fid: string, partial = false) =>
  post<FilmProductionOut>(`/api/film/productions/${encodeURIComponent(fid)}/assemble${partial ? '?partial=true' : ''}`);

export const patchFilmNode = (
  fid: string,
  nodeId: string,
  patch: { title?: string; prompt?: string; model_id?: string; mode?: string; duration_s?: number; transition_in?: string }
) => api<FilmProductionOut>('PATCH', `/api/film/productions/${encodeURIComponent(fid)}/nodes/${encodeURIComponent(nodeId)}`, patch);

export const regenerateFilmNode = (fid: string, nodeId: string) =>
  post<FilmProductionOut>(`/api/film/productions/${encodeURIComponent(fid)}/nodes/${encodeURIComponent(nodeId)}/regenerate`);
