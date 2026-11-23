// Unified MiniMax H3 attachment roles, intelligent defaults, and route classification.
// Mirrors backend/semechka/video_attachments.py so the UI validates roles & combinations identically.

export type VideoRole = 'first_frame' | 'last_frame' | 'subject' | 'style' | 'motion' | 'audio';
export type MediaKind = 'image' | 'video' | 'audio' | 'file';

export type RoleChoice = { id: VideoRole; label: string; short: string; kinds: MediaKind[] };

export const VIDEO_ROLES: RoleChoice[] = [
  { id: 'first_frame', label: 'First frame', short: 'First frame', kinds: ['image'] },
  { id: 'last_frame', label: 'Last frame', short: 'Last frame', kinds: ['image'] },
  { id: 'subject', label: 'Subject ref', short: 'Subject', kinds: ['image'] },
  { id: 'style', label: 'Style ref', short: 'Style', kinds: ['image'] },
  { id: 'motion', label: 'Motion ref', short: 'Motion', kinds: ['video'] },
  { id: 'audio', label: 'Audio ref', short: 'Audio', kinds: ['audio'] }
];

export const MAX_REF_IMAGES = 9;
export const MAX_REF_VIDEOS = 3;
export const MAX_REF_AUDIOS = 3;

export function rolesForKind(kind: MediaKind, isH3 = true): RoleChoice[] {
  if (!isH3) {
    if (kind === 'image') return VIDEO_ROLES.filter((r) => r.id === 'first_frame' || r.id === 'last_frame');
    return [];
  }
  return VIDEO_ROLES.filter((r) => r.kinds.includes(kind));
}

export function roleLabel(role: string | null | undefined): string {
  return VIDEO_ROLES.find((r) => r.id === role)?.label ?? 'Role';
}

export function roleShort(role: string | null | undefined): string {
  return VIDEO_ROLES.find((r) => r.id === role)?.short ?? '';
}

/** Intelligent default role based on media type and existing attachments (never assumes every image is a first frame). */
export function defaultVideoRole(
  kind: MediaKind,
  existing: { kind: MediaKind; role: string | null }[],
  isH3 = true
): VideoRole | null {
  if (kind === 'video') return isH3 ? 'motion' : null;
  if (kind === 'audio') return isH3 ? 'audio' : null;
  if (kind !== 'image') return null;

  const hasFirst = existing.some((x) => x.role === 'first_frame');
  const hasRefVisual = existing.some((x) => x.role === 'subject' || x.role === 'style' || x.role === 'motion');
  if (!isH3) return hasFirst ? 'last_frame' : 'first_frame';
  if (hasRefVisual) return 'subject';
  if (!hasFirst) return 'first_frame';
  return 'subject';
}

export type VideoRouteInfo = {
  mode: string;
  family: 'fl2va' | 'ref2va';
  label: string;
  problem: string;
  pictureCount: number;
  videoCount: number;
  audioCount: number;
};

/** Classify the active H3 route and validate role combinations & limits. */
export function classifyVideoRoute(items: { kind: MediaKind; role: string | null }[]): VideoRouteInfo {
  const active = items.filter((x) => x.role && x.kind !== 'file');
  const first = active.filter((x) => x.role === 'first_frame');
  const last = active.filter((x) => x.role === 'last_frame');
  const refImgs = active.filter((x) => x.role === 'subject' || x.role === 'style');
  const refVids = active.filter((x) => x.role === 'motion');
  const refAuds = active.filter((x) => x.role === 'audio');

  const base = { pictureCount: refImgs.length, videoCount: refVids.length, audioCount: refAuds.length };

  if (first.length > 1) return { ...base, mode: 'invalid', family: 'fl2va', label: 'Invalid roles', problem: 'Only one image can be assigned as First frame.' };
  if (last.length > 1) return { ...base, mode: 'invalid', family: 'fl2va', label: 'Invalid roles', problem: 'Only one image can be assigned as Last frame.' };
  if (refImgs.length > MAX_REF_IMAGES) return { ...base, mode: 'invalid', family: 'ref2va', label: 'Too many images', problem: `At most ${MAX_REF_IMAGES} subject/style reference images are supported.` };
  if (refVids.length > MAX_REF_VIDEOS) return { ...base, mode: 'invalid', family: 'ref2va', label: 'Too many videos', problem: `At most ${MAX_REF_VIDEOS} motion reference videos are supported.` };
  if (refAuds.length > MAX_REF_AUDIOS) return { ...base, mode: 'invalid', family: 'ref2va', label: 'Too many audio clips', problem: `At most ${MAX_REF_AUDIOS} audio references are supported.` };

  const hasFL = first.length > 0 || last.length > 0;
  const hasRefVisual = refImgs.length > 0 || refVids.length > 0;
  if (hasFL && hasRefVisual) {
    return {
      ...base,
      mode: 'invalid',
      family: 'ref2va',
      label: 'Incompatible roles',
      problem: 'First/Last frame cannot be mixed with Subject, Style, or Motion references. Switch all images to Subject/Style for Reference mode, or use First/Last frame.'
    };
  }

  if (!active.length) return { ...base, mode: 't2v', family: 'fl2va', label: 'Text to video', problem: '' };

  if (hasFL) {
    if (first.length && last.length) {
      return { ...base, mode: refAuds.length ? 'fl2va_audio' : 'flf2v', family: 'fl2va', label: refAuds.length ? 'First & last frame + audio' : 'First & last frame', problem: '' };
    }
    if (first.length) {
      return { ...base, mode: refAuds.length ? 'fl2va_audio' : 'i2v_first', family: 'fl2va', label: refAuds.length ? 'First frame + audio' : 'First frame to video', problem: '' };
    }
    return { ...base, mode: refAuds.length ? 'fl2va_audio' : 'i2v_last', family: 'fl2va', label: refAuds.length ? 'Last frame + audio' : 'Last frame to video', problem: '' };
  }

  if (!hasRefVisual && refAuds.length) {
    return { ...base, mode: 'fl2va_audio', family: 'fl2va', label: 'Audio-conditioned', problem: '' };
  }

  const kindsPresent = [refImgs.length > 0, refVids.length > 0, refAuds.length > 0].filter(Boolean).length;
  if (kindsPresent >= 2) return { ...base, mode: 'omni_ref', family: 'ref2va', label: 'Omni-reference', problem: '' };
  if (refVids.length) return { ...base, mode: 'r2v_video', family: 'ref2va', label: 'Motion reference', problem: '' };
  if (refAuds.length) return { ...base, mode: 'r2v_audio', family: 'ref2va', label: 'Audio reference', problem: '' };
  return { ...base, mode: 'r2v_image', family: 'ref2va', label: 'Reference-to-video', problem: '' };
}
