// One place that decides what the shell offers. The primary navigation is Chat (one conversation, one composer: text, attachments, pictures, videos and
// Work Mode) and Experiments (which houses OpenJutsu Studio, Video Editor, Imajutsu Picture studio, advanced generation pages and experimental tools).
// Everything else (Library, knowledge, assistants, usage, help, account, administration) is secondary and reachable from the account menu and the command palette.
// What is offered always comes from /api/me; the server checks every request again, so hiding an entry is a courtesy, never the guard.
export type NavEntry = { id: string; label: string; available: boolean; reason?: string };
export type PrimaryId = 'chat' | 'work' | 'experimental';
export type PrimaryEntry = { id: PrimaryId; label: string; href: string; icon: string; match: (path: string) => boolean };

const starts = (...p: string[]) => (path: string) => p.some((x) => path === x || path.startsWith(x + '/'));

const ALL: PrimaryEntry[] = [
  { id: 'chat', label: 'Chat', href: '/chat', icon: 'chat', match: starts('/chat') },
  // ---- work2:web ---- Semechka Work (0.22.0): profiles, projects and agent runs, offered when /api/work/v2/status says enabled
  { id: 'work', label: 'Work', href: '/work', icon: 'work', match: starts('/work') },
  // OpenJutsu Studio, Video Editor, the full-screen Images/Videos pages and Imajutsu are reached from Experiments, so they keep its tab lit
  { id: 'experimental', label: 'Experiments', href: '/experimental', icon: 'sliders', match: starts('/experimental', '/image', '/video', '/imajutsu', '/openjutsu', '/editor', '/studio3d') }
];

/** True when the server offers any experimental tool: OpenJutsu Studio, Video Editor, advanced generation, the picture studio, or analysing a video. */
export function experimentalAvailable(ui: any): boolean {
  const o = ui?.operations ?? {};
  return !!(o.image?.enabled || o.video?.enabled || o.imajutsu?.enabled || o.openjutsu?.enabled || o.editor?.enabled || o.studio3d?.enabled || o.extras?.enabled);
}

/** The primary places this person may use. A place the server does not offer is left out entirely (no dead link). */
export function primaryNav(ui: any, extra: { work?: boolean } = {}): PrimaryEntry[] {
  if (!ui) return [];
  const on: Record<PrimaryId, boolean> = {
    chat: !!ui.modes?.chat?.enabled,
    work: !!extra.work, // ---- work2:web ----
    experimental: experimentalAvailable(ui)
  };
  return ALL.filter((e) => on[e.id]);
}

/** The core conversational modes (`Chat | Work`) offered in the top-center pill switcher. */
export function modeNav(ui: any, extra: { work?: boolean } = {}): PrimaryEntry[] {
  if (!ui) return [];
  return ALL.filter((e) => (e.id === 'chat' && !!ui.modes?.chat?.enabled) || (e.id === 'work' && !!extra.work));
}

/** Which primary place a path belongs to (the active tab), or null on account, administration and the secondary pages. */
export const primaryOf = (path: string): PrimaryId | null => ALL.find((e) => e.match(path))?.id ?? null;

// ---- secondary pages (account menu) -------------------------------------------------------------------------------------
const SECONDARY: Record<string, { href: string; icon: string }> = {
  library: { href: '/library', icon: 'library' },
  knowledge: { href: '/knowledge', icon: 'knowledge' },
  agents: { href: '/agents', icon: 'agents' },
  usage: { href: '/usage', icon: 'usage' },
  help: { href: '/help', icon: 'help' }
};

/** Library, knowledge, assistants, usage and help, when the server offers them. Workspaces, Code and the old Work page are not offered. */
export function secondaryNav(ui: any): { id: string; label: string; href: string; icon: string }[] {
  const pages: NavEntry[] = ui?.pages ?? ui?.nav ?? [];
  return pages.filter((p) => p.available && SECONDARY[p.id]).map((p) => ({ id: p.id, label: p.label, ...SECONDARY[p.id] }));
}

/** Where `home` from /api/me lands: the chat unless Work is chosen and enabled, then the first primary place. */
export function homeHref(ui: any, extra: { work?: boolean } = {}): string {
  const h = ui?.home;
  const workOn = extra.work !== undefined ? !!extra.work : !!ui?.modes?.work?.enabled;
  const prim = primaryNav(ui, { work: workOn });
  if (h && SECONDARY[h]) return SECONDARY[h].href;
  if (h === 'work' && prim.some((p) => p.id === 'work')) return '/work';
  if (h === 'chat' && prim.some((p) => p.id === 'chat')) return '/chat';
  return prim.find((p) => p.id === 'chat')?.href ?? prim[0]?.href ?? '/account';
}
