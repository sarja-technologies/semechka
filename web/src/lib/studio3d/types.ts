// What /api/studio3d returns. Every field is what the server recorded or the Spark reported; a missing one is shown as missing, never guessed.
export type Mesh = {
  path: string; bytes?: number; vertices?: number; faces?: number; size?: number[]; objects?: number; watertight_objects?: number; degenerate_faces?: number;
  has_uv?: boolean; has_vertex_colors?: boolean; textured_objects?: number; materials?: number; textures?: number; images?: number; channels?: string[];
  problems?: string[]; valid?: boolean; readable?: boolean; error?: string;
};
export type Analysis = { text: string; data: any | null; reasoning: string; seconds: number | null; finish: string | null };
export type Recon = {
  scale: { status: string; unit: string; label: string; validated: boolean }; extent: number[] | null; photos_total: number | null; photos_registered: number | null;
  reprojection_error_px: number | null; sparse_points: number | null; dense_points: number | null; texture_sizes: number[][]; directly_reconstructed: number | null;
  inferred: number | null; boundary_loops: number | null; warnings: string[]; revision: string | null;
};
export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';
export type Job = {
  id: string; kind: 'gen' | 'recon'; type: string; label: string; title: string; status: JobStatus; stage: string; progress: number; wait_reason: string; error: string;
  created_at: number; finished_at: number | null; elapsed_s?: number; provenance: 'ai_estimate' | 'ai_analysis' | 'photos' | 'file';
  inputs: { id?: string; name: string; width?: number; height?: number; slot?: string }[]; settings: Record<string, any>; service_down: boolean;
  summary: { vertices?: number; faces?: number; textured_objects?: number; valid?: boolean } | null; has_analysis: boolean; person?: string;
  result?: { meshes?: Mesh[]; files?: { path: string; bytes?: number }[]; analysis?: Analysis; view_file?: string; recon?: Recon } | null;
  recon?: Recon | null; stages?: { key: string; label: string; status: string; progress: number }[] | null; parent?: string | null; view_file?: string | null;
};
export type ModelInfo = { id: string; title: string; installed: boolean; problem: string; est_gib: number | null; license: string };
export type SystemInfo = { avail_gib: number | null; swap_used_frac: number | null; reserve_gib: number | null; swap_limit: number | null; vlm_loaded: boolean; jobs: Record<string, number> };
export type Status = {
  service: { reachable: boolean; message: string }; models: ModelInfo[]; system: SystemInfo | null; recon: { available: boolean; reachable: boolean };
  limits: { max_active: number; jobs_per_hour: number; max_upload_mb: number; max_references: number; max_photo_mb: number; max_project_photos: number; min_photos: number };
  can_see_all: boolean;
};
export type Upload = { id: string; name: string; kind: 'image' | 'mesh'; width: number; height: number; bytes: number };
export const ACTIVE = (j: Pick<Job, 'status'>) => j.status === 'queued' || j.status === 'running';
export const VIEW_SLOTS = ['front', 'back', 'left', 'right', 'top'] as const;
export type Slot = (typeof VIEW_SLOTS)[number];
