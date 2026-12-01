// The right panel's list and its helpers: which sections show, how many rows each one shows, what a command's row says, and
// the saved panel values that are still read. No runes or stores here, so `node --test` can load it.
import { look, site } from './format.ts';
import { displayTitle, displaySnippet, plainLine, plainTitle } from '../mdfix.ts';

export type Section = 'agents' | 'artifacts' | 'files' | 'terminal' | 'browser' | 'sources';
export const SECTIONS: Section[] = ['agents', 'artifacts', 'files', 'terminal', 'browser', 'sources'];
/** Sections that are always listed, since a person can use them even when they are empty. */
const ALWAYS = new Set<Section>(['files', 'terminal']);
/** Rows a section shows before its "Show all". */
export const FIRST_ROWS = 5;

export function sectionsFor(has: Record<Section, boolean>): Section[] {
  return SECTIONS.filter((s) => ALWAYS.has(s) || has[s]);
}

export function firstRows<T>(rows: T[], n = FIRST_ROWS): { shown: T[]; more: boolean } {
  return { shown: rows.slice(0, n), more: rows.length > n };
}

export const KIND_LABEL: Record<string, string> = {
  report: 'Report', document: 'Document', presentation: 'Presentation', spreadsheet: 'Spreadsheet',
  chart: 'Chart', code: 'Code', data: 'Data', html: 'Web page', image: 'Image', video: 'Video', audio: 'Audio', pdf: 'PDF', other: 'File'
};
export const kindLabel = (kind: string | undefined | null) => KIND_LABEL[kind ?? ''] ?? KIND_LABEL.other;

/** A page or source title as a person reads it: the paragraph mark (¶) is removed first, then the Markdown marks. A web address
 *  (a title that is one, or no title at all) is returned exactly as it is, so the caller can show the address instead. */
export function pageTitle(title: string | null | undefined): string {
  const t = (title ?? '').trim();
  if (!t || /^(https?:\/\/|www\.)\S+$/i.test(t)) return t;
  return displayTitle(plainTitle(t)) || t;   // the marks first: in "*Setup*¶" the ¶ comes right after a word only without them
}

/** A source's snippet as a person reads it: without its Markdown marks (the shared rule leaves names as they are), then the ¶ rule. */
export const snippetText = (s: string | null | undefined): string => displaySnippet(plainLine(s ?? ''));

/** The name a source is listed under: its title, else its site. */
export const sourceTitle = (s: { title?: string | null; url: string }) => pageTitle(s.title) || site(s.url) || s.url;

/** The tools that run a command. */
export const EXEC = /^(exec|shell|bash|run|run_command|run_python|terminal|command)$/i;
/** The Work status of a command: its own status, as the conversation and the terminal show it (a refused command is Denied and one
 *  that waits for the person is Needs approval, never failed or running). A command that ended with an error code failed. */
export function cmdStatus(state: string, exit?: number | null): string {
  if (state === 'done' || state === 'succeeded') return exit ? 'failed' : 'succeeded';
  return state === 'starting' ? 'running' : state;
}
/** The shared word for a status (the one StatusMark shows). */
export const cmdLabel = (status: string) => look(status).label;
export type CmdRow = { key: string; command: string; status: string; at: number };
type Tool = { id: string; tool: string; title: string; args?: Record<string, unknown> | null; status: string; exit_code?: number | null; ts?: number };
type Exec = { id: string; command: string; state: string; exit_code?: number | null; started: number };

/** The commands the agents ran (their exec tool calls) and the ones the person ran here, latest first. */
export function commandRows(tools: Tool[], execs: Exec[]): CmdRow[] {
  const out: CmdRow[] = [];
  for (const t of tools) {
    if (!EXEC.test(t.tool)) continue;
    out.push({ key: t.id, command: String(t.args?.command ?? t.args?.cmd ?? t.args?.shell ?? t.title), status: cmdStatus(t.status, t.exit_code), at: t.ts ?? 0 });
  }
  for (const x of execs) out.push({ key: x.id, command: x.command, status: cmdStatus(x.state, x.exit_code), at: x.started });
  return out.sort((a, b) => b.at - a.at);
}

/** The saved panel values this version still reads: the width and the open state. An old `tab` (or any other key) is ignored. */
export function readSaved(v: unknown): { width?: number; open?: boolean } {
  if (!v || typeof v !== 'object') return {};
  const o = v as Record<string, unknown>;
  const out: { width?: number; open?: boolean } = {};
  if (typeof o.width === 'number' && Number.isFinite(o.width)) out.width = o.width;
  if (typeof o.open === 'boolean') out.open = o.open;
  return out;
}

/** Kept with the status words so a status look and a command word never disagree on what "done" means. */
export const statusWord = (s: string) => look(s).label;

/** One word that ends like a file name (report.md, src/app/main.ts). A slash alone does not make a title a path ("2025/26"). */
export const isFileName = (s: string): boolean => /^\S+\.[A-Za-z0-9]{1,8}$/.test(s.trim());

/** An artifact's name as a person reads it: the name or path of its own file stays exact (also with spaces in it), and so does a
 *  file name; any other title is cleaned of Markdown marks. */
export function artifactName(title: string, path?: string | null): string {
  if (path && (title === path || title === path.split('/').pop())) return title;
  return isFileName(title) ? title : plainTitle(title);
}

/** The agent whose chat is open in the main column, when it is one of the run in view. Only a nested helper (one with a parent)
 *  counts: the orchestrator's chat is not an agent chat, and an agent missing from the chat's run opens nothing. */
export function openedAgent(shownRun: string | null, chatRun: { run: { id: string }; agents: Record<string, { parent_agent_id?: string | null }> } | null, agent: string | null): string | null {
  if (!shownRun || !agent || !chatRun || chatRun.run.id !== shownRun) return null;
  return chatRun.agents[agent]?.parent_agent_id ? agent : null;
}
