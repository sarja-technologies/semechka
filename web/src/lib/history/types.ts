// A generation job as GET /api/history describes it. Every field is what the server recorded; a missing one is shown as missing, never guessed.
export type HistoryAsset = { id: string; kind: 'image' | 'video'; mime: string; size?: number; width?: number | null; height?: number | null; duration?: number | null; saved?: boolean; created_at?: number };
export type HistoryRow = {
  id: string; kind: 'image' | 'video'; status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  model_id: string; model: string | null; origin: 'chat' | 'openjutsu' | 'imajutsu' | 'studio';
  preset: { id: string; label: string; scenes: string[] } | null;
  prompt: string | null; sent_prompt: string | null; prompt_kept: boolean;
  params: Record<string, any>; width: number | null; height: number | null; seconds: number | null; references: string[];
  created_at: number; started_at: number | null; finished_at: number | null; elapsed_s: number;
  progress: number | null; progress_text: string; queue_position: number | null; error: string | null;
  assets: HistoryAsset[]; thumb: string | null; outputs_gone: boolean; conversation_id: string | null; save: boolean;
};
export const ACTIVE = (r: Pick<HistoryRow, 'status'>) => r.status === 'queued' || r.status === 'running';
