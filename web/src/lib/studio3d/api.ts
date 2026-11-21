import { get, post, postForm, del, patch, qs } from '$lib/api';
import type { Job, Status, Upload } from './types';

export const status = () => get<Status>('/api/studio3d/status');
export const listJobs = (o: { scope?: 'mine' | 'all'; limit?: number; before?: number | null } = {}) =>
  get<{ items: Job[]; next: number | null; service_down: boolean }>(`/api/studio3d/jobs${qs({ scope: o.scope, limit: o.limit, before: o.before ?? undefined })}`);
export const getJob = (id: string) => get<Job>(`/api/studio3d/jobs/${id}`);
export const startJob = (body: Record<string, unknown>) => post<Job>('/api/studio3d/jobs', body);
export const cancelJob = (id: string) => post<Job>(`/api/studio3d/jobs/${id}/cancel`);
export const removeJob = (id: string) => del(`/api/studio3d/jobs/${id}`);
export const jobLog = (id: string) => get<{ lines: string[] }>(`/api/studio3d/jobs/${id}/log`);
export const fileUrl = (id: string, rel: string, download = false) => `/api/studio3d/jobs/${id}/files/${rel.split('/').map(encodeURIComponent).join('/')}${download ? '?download=1' : ''}`;

export async function uploadFiles(files: File[], kind: 'image' | 'mesh' = 'image') {
  const fd = new FormData();
  for (const f of files) fd.append('files', f, f.name);
  return postForm<{ uploads: Upload[]; errors: { name: string; message: string }[] }>(`/api/studio3d/uploads?kind=${kind}`, fd);
}

export type ReconProject = { id: string; name: string; created_at?: number; image_count: number | null; has_model?: boolean | null };
export type ReconImage = { id: string; name: string; width: number | null; height: number | null; excluded: boolean; warnings: string[] };
export const reconPresets = () => get<{ presets: { id: string; label: string; summary: string }[] }>('/api/studio3d/recon/presets');
export const reconProjects = () => get<{ items: ReconProject[] }>('/api/studio3d/recon/projects');
export const reconCreate = (name: string) => post<ReconProject>('/api/studio3d/recon/projects', { name });
export const reconGet = (id: string) => get<ReconProject & { images: ReconImage[]; jobs: Job[] }>(`/api/studio3d/recon/projects/${id}`);
export const reconUpload = (id: string, files: File[]) => {
  const fd = new FormData();
  for (const f of files) fd.append('files', f, f.name);
  return postForm<{ added: { id: string; name: string }[]; errors: { name: string; message: string }[] }>(`/api/studio3d/recon/projects/${id}/images`, fd);
};
export const reconThumb = (id: string, iid: string) => `/api/studio3d/recon/projects/${id}/images/${iid}/thumb`;
export const reconExclude = (id: string, iid: string, excluded: boolean) => patch(`/api/studio3d/recon/projects/${id}/images/${iid}`, { excluded });
export const reconStart = (id: string, preset: string) => post<Job>(`/api/studio3d/recon/projects/${id}/jobs`, { preset });
