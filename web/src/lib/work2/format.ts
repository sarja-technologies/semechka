import { plainLine, plainTitle } from '../mdfix.ts';
import { stateLook, stateWord, type Shape, type Tone } from './status.ts';
// Small formatting helpers for Work screens. Every number shown comes from a server counter; these only make it readable.

export function tokensText(n: number | undefined | null): string {
  if (n == null || !Number.isFinite(n)) return '';
  if (n < 1000) return `${n}`;
  if (n < 100_000) return `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k`;
  if (n < 1_000_000) return `${Math.round(n / 1000)}k`;
  return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`;
}

/** 42 s, 3 min 5 s, 1 h 4 min */
export function duration(ms: number | undefined | null): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return '';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return s % 60 && m < 10 ? `${m} min ${s % 60} s` : `${m} min`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
}

/** Elapsed time of something with epoch-second start/finish; a running one is measured against the clock. */
export function elapsed(start: number | null | undefined, end: number | null | undefined, now = Date.now() / 1000): number | null {
  if (!start) return null;
  return Math.max(0, ((end ?? now) - start) * 1000);
}

export function when(ts: number | undefined | null): string {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}
export function day(ts: number | undefined | null): string {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

export function bytes(n: number | undefined | null): string {
  if (n == null || !Number.isFinite(n)) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10 * 1024 ? 1 : 0)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(1)} GB`;
}

export const site = (url: string) => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return ''; } };
export const safeUrl = (u: string | undefined | null) => !!u && /^https?:\/\//i.test(u);
export const baseName = (p: string) => p.split('/').filter(Boolean).pop() ?? p;

const LANG: Record<string, string> = {
  js: 'javascript', mjs: 'javascript', cjs: 'javascript', jsx: 'javascript', ts: 'typescript', tsx: 'typescript', py: 'python', sh: 'bash', bash: 'bash',
  zsh: 'bash', json: 'json', css: 'css', html: 'xml', htm: 'xml', xml: 'xml', svg: 'xml', sql: 'sql', rs: 'rust', go: 'go', yml: 'yaml', yaml: 'yaml', c: 'c', h: 'c'
};
export const langFor = (path: string) => LANG[(path.split('.').pop() ?? '').toLowerCase()] ?? '';

export type ViewKind = 'text' | 'markdown' | 'image' | 'video' | 'audio' | 'pdf' | 'csv' | 'html' | 'binary';
export function viewKind(path: string, mime = ''): ViewKind {
  const ext = (path.split('.').pop() ?? '').toLowerCase();
  if (mime.startsWith('image/') || ['png', 'jpg', 'jpeg', 'gif', 'webp', 'avif', 'bmp', 'svg'].includes(ext)) return 'image';
  if (mime.startsWith('video/') || ['mp4', 'webm', 'mov', 'm4v'].includes(ext)) return 'video';
  if (mime.startsWith('audio/') || ['mp3', 'wav', 'ogg', 'm4a', 'flac'].includes(ext)) return 'audio';
  if (mime === 'application/pdf' || ext === 'pdf') return 'pdf';
  if (ext === 'md' || ext === 'markdown' || mime === 'text/markdown') return 'markdown';
  if (ext === 'csv' || ext === 'tsv' || mime === 'text/csv') return 'csv';
  if (ext === 'html' || ext === 'htm' || mime === 'text/html') return 'html';
  if (mime.startsWith('text/') || mime === 'application/json' || LANG[ext] || ['txt', 'log', 'toml', 'ini', 'cfg', 'conf', 'env', 'lock', 'gitignore', 'dockerfile', 'r', 'java', 'kt', 'rb', 'php', 'cpp', 'hpp', 'cs', 'swift', 'lua', 'pl', 'tex', 'bib'].includes(ext) || !ext) return 'text';
  return 'binary';
}

/** Icon name (Icon.svelte) for a workspace entry or deliverable file. */
export function fileIcon(path: string, kind: 'file' | 'dir' = 'file', mime = ''): string {
  if (kind === 'dir') return 'folder';
  const ext = (path.split('.').pop() ?? '').toLowerCase();
  const m = mime.toLowerCase();
  if (m.startsWith('image/') || ['png', 'jpg', 'jpeg', 'gif', 'webp', 'avif', 'bmp', 'svg'].includes(ext)) return 'image';
  if (m.startsWith('video/') || ['mp4', 'webm', 'mov', 'm4v', 'mkv'].includes(ext)) return 'video';
  if (m.startsWith('audio/') || ['mp3', 'wav', 'ogg', 'm4a', 'flac'].includes(ext)) return 'audio';
  if (m === 'application/pdf' || ext === 'pdf') return 'pdf';
  if (['xlsx', 'xls', 'csv', 'tsv', 'ods'].includes(ext) || m.includes('spreadsheet') || m === 'text/csv') return 'spreadsheet';
  if (['pptx', 'ppt', 'odp'].includes(ext) || m.includes('presentation')) return 'presentation';
  if (ext === 'md' || ext === 'markdown' || m === 'text/markdown') return 'markdown';
  if (ext === 'html' || ext === 'htm' || m === 'text/html') return 'html';
  if (['docx', 'doc', 'odt', 'rtf', 'txt'].includes(ext) || m.includes('wordprocessing')) return 'log';
  if (['zip', 'tar', 'gz', 'tgz', 'bz2', 'xz', '7z'].includes(ext)) return 'filezip';
  if (LANG[ext] || ['java', 'kt', 'rb', 'php', 'cpp', 'hpp', 'cs', 'swift', 'dockerfile', 'toml', 'ini'].includes(ext)) return 'code';
  return 'file';
}

/** Icon name (Icon.svelte) for a deliverable / artifact record. */
export function iconOfArtifact(a: { kind?: string; workspace_path?: string | null; title?: string; mime?: string | null }): string {
  if (a.kind === 'chart') return 'chart';
  if (a.kind === 'report') return 'report';
  if (a.kind === 'presentation') return 'presentation';
  if (a.kind === 'spreadsheet') return 'spreadsheet';
  if (a.kind === 'html') return 'html';
  if (a.kind === 'image' || a.kind === 'video' || a.kind === 'audio' || a.kind === 'pdf') return a.kind;
  return fileIcon(a.workspace_path ?? a.title ?? '', 'file', a.mime ?? '');
}

/** A small CSV parser for previews (quoted fields, commas or tabs). Caps rows so a large file never freezes the page. */
export function parseCsv(text: string, maxRows = 500): { rows: string[][]; more: boolean } {
  const sep = text.split('\n', 1)[0].includes('\t') && !text.split('\n', 1)[0].includes(',') ? '\t' : ',';
  const rows: string[][] = []; let row: string[] = [], cell = '', q = false, i = 0;
  for (; i < text.length; i++) {
    const ch = text[i];
    if (q) { if (ch === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (ch === '"') q = false; else cell += ch; continue; }
    if (ch === '"') q = true;
    else if (ch === sep) { row.push(cell); cell = ''; }
    else if (ch === '\n' || ch === '\r') { if (ch === '\r' && text[i + 1] === '\n') i++; row.push(cell); cell = ''; rows.push(row); row = []; if (rows.length >= maxRows) break; }
    else cell += ch;
  }
  if (rows.length < maxRows && (cell || row.length)) { row.push(cell); rows.push(row); }
  return { rows, more: i < text.length - 1 };
}

// ---- status vocabulary: a shape and a word for every state, never colour alone (DESIGN.md) ---------------------------------
export type { Tone };
/** A state as a word, a tone and a shape: all from work2/status.ts (one table for the whole app). */
export type StatusLook = { label: string; tone: Tone; icon: Shape };
export const look = (s: string | undefined | null): StatusLook => ({ label: stateWord(s), ...stateLook(s) });

/** A token that names something (a path, a file name, a command, a web address, code, C#, #123, my_name, __init__): these are kept
 *  exactly as they are, so no symbol in them is removed. Only a bare `#` heading mark or emphasis marks are cleaned. */
const NAMES = /[\/\\`@]|\w\.\w|\*\.\w|\w#|#\w|\w_|_\w/;
/** One line of words written by the agents or the model, with Markdown marks removed (plainLine) but never the parts that name
 *  something: "Reading src/__init__.py" keeps the path, "**Done** with *notes*" becomes "Done with notes". Symbols are removed
 *  before any cut, so the caller can shorten the result safely. */
export function plainWords(s: string | null | undefined): string {
  const keep: string[] = [];
  const masked = (s ?? '').replace(/\S+/g, (tok) => (NAMES.test(tok) ? `\u0000${keep.push(tok) - 1}\u0000` : tok));
  return plainLine(masked).replace(/\u0000(\d+)\u0000/g, (_, i) => keep[Number(i)]);
}

/** A new chat's title from the request's words (the message itself is sent unchanged): the first line that has words once its
 *  Markdown marks are removed (plainTitle), else the first line as it was. Then whole words up to `max` characters, with an
 *  ellipsis when cut. Only derived titles come here; a title a person typed is never passed through this. */
export function titleFrom(text: string, max = 80): string {
  const lines = text.trim().split('\n');
  const words = lines.map((l) => plainWords(l.trim()).replace(/\s+/g, ' ').trim()).find((l) => /[\p{L}\p{N}]/u.test(l));
  const line = words ?? lines[0].trim().replace(/\s+/g, ' ');
  if (line.length <= max) return line;
  const cut = line.slice(0, max - 1);
  const sp = cut.lastIndexOf(' ');
  return `${(sp > max * 0.6 ? cut.slice(0, sp) : cut).replace(/[\s,.;:–-]+$/, '')}…`;
}

// ---- tool calls in words ------------------------------------------------------------------------------------------------
// The server names a call by its tool and arguments only (tool_call events carry no title); these say what it does, from
// those same arguments, so a row reads "Read beta-insights.net/reports/…" instead of "fetch_url".
const clipArg = (v: unknown, max = 90) => { const s = typeof v === 'string' ? v.replace(/\s+/g, ' ').trim() : ''; return s.length > max ? `${s.slice(0, max - 1)}…` : s; };
const shortUrl = (u: unknown) => { const s = clipArg(u, 200); try { const x = new URL(s); return clipArg(`${x.hostname.replace(/^www\./, '')}${x.pathname === '/' ? '' : x.pathname}`, 80); } catch { return clipArg(s, 80); } };
/** The argument a tool's title already shows (left out of the argument list beside it). */
export const MAIN_ARG: Record<string, string> = {
  web_search: 'q', academic_search: 'q', search_knowledge: 'q', fetch_url: 'url', read_pdf: 'url', browser_open: 'url', browser_goto: 'url',
  read_file: 'path', write_file: 'path', edit_file: 'path', delete_file: 'path', list_files: 'path', run_command: 'command',
  record_finding: 'claim', remember: 'text', compile_report: 'title', publish_artifact: 'title', spawn_agent: 'title', propose_decision: 'title'
};
// A title or text an agent wrote: its name without Markdown marks, cleaned before it is shortened (a cut could split a pair).
const named = (v: unknown, max = 80) => clipArg(plainTitle(typeof v === 'string' ? v : ''), max);
export function toolTitle(tool: string, args?: Record<string, unknown> | null): string {
  const a = args ?? {}, q = clipArg(a.q ?? a.query), p = clipArg(a.path, 120);
  switch (tool) {
    case 'web_search': return q ? `Search the web for "${q}"` : 'Search the web';
    case 'academic_search': return q ? `Search papers for "${q}"` : 'Search papers';
    case 'search_knowledge': return q ? `Search the knowledge for "${q}"` : 'Search the knowledge';
    case 'fetch_url': case 'read_pdf': return a.url ? `Read ${shortUrl(a.url)}` : 'Read a page';
    case 'browser_open': case 'browser_goto': return a.url ? `Open ${shortUrl(a.url)} in the browser` : 'Open the browser';
    case 'browser_click': { const t = clipArg(a.text ?? a.description ?? a.selector, 60); return t ? `Click "${t}"` : 'Click on the page'; }
    case 'browser_type': return a.selector ? `Type into ${clipArg(a.selector, 60)}` : 'Type on the page';
    case 'browser_press': return a.key ? `Press ${clipArg(a.key, 30)}` : 'Press a key';
    case 'browser_scroll': return 'Scroll the page';
    case 'browser_screenshot': return 'Take a screenshot';
    case 'browser_extract': return 'Read the page in the browser';
    case 'browser_close': return 'Close the browser';
    case 'record_finding': return a.claim ? `Record a finding: ${named(a.claim)}` : 'Record a finding';
    case 'list_sources': return 'List the sources';
    case 'cross_reference': return 'Cross-check the sources';
    case 'compile_report': return a.title ? `Compile the report "${named(a.title)}"` : 'Compile the report';
    case 'list_files': return p ? `List the files in ${p}` : 'List the workspace files';
    case 'search_files': return q ? `Search workspace files for "${q}"` : 'Search workspace files';
    case 'read_file': return p ? `Read ${p}` : 'Read a file';
    case 'write_file': return p ? `Write ${p}` : 'Write a file';
    case 'edit_file': return p ? `Edit ${p}` : 'Edit a file';
    case 'delete_file': return p ? `Delete ${p}` : 'Delete a file';
    case 'run_command': return a.command ? `$ ${clipArg(a.command, 120)}` : 'Run a command';
    case 'run_python': case 'run_code': return 'Run Python code';
    case 'publish_artifact': return a.title ? `Publish "${p && (a.title === a.path || a.title === p.split('/').pop()) ? clipArg(a.title, 80) : named(a.title)}"` : 'Publish an artifact';
    case 'publish_section': return a.heading ? `Publish section "${named(a.heading)}"` : 'Publish answer section';
    case 'create_document': return a.title ? `Create document "${named(a.title)}"` : 'Create Word document';
    case 'create_spreadsheet': return a.title ? `Create spreadsheet "${named(a.title)}"` : 'Create Excel spreadsheet';
    case 'create_presentation': return a.title ? `Create presentation "${named(a.title)}"` : 'Create PowerPoint presentation';
    case 'generate_image': return a.prompt ? `Generate image: ${named(a.prompt, 64)}` : 'Generate image';
    case 'generate_video': return a.prompt ? `Generate video: ${named(a.prompt, 64)}` : 'Generate video';
    case 'list_models': return 'Check available models';
    case 'remember': return a.text ? `Remember: ${named(a.text)}` : 'Save to memory';
    case 'propose_decision': return a.title ? `Propose a decision: ${named(a.title)}` : 'Propose a decision';
    case 'plan_get': return 'Read the plan';
    case 'plan_revise': { const n = Array.isArray(a.tasks) ? a.tasks.length : 0; return n ? `Plan ${n} task${n === 1 ? '' : 's'}` : 'Revise the plan'; }
    case 'spawn_agent': return a.title ? `Start an agent: ${named(a.title)}` : 'Start an agent';
    case 'wait_for': return 'Wait for the agents';
    case 'get_result': return "Read an agent's result";
    case 'message_agent': return 'Message an agent';
    case 'cancel_agent': return 'Stop an agent';
    case 'finish': return 'Finish';
    default: return tool ? tool.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()) : 'Tool call';
  }
}

/** A finished command's saved result ("exit code: N\n--- stdout ---\n…\n--- stderr ---\n…", tools/core.py run_exec) as the
 *  output a terminal shows: stdout, then stderr. Text in any other shape is returned as it is. */
export function execOutput(content: string): { output: string; exit: number | null } {
  const m = /^exit code: (-?\d+)\n--- stdout ---\n([\s\S]*?)\n--- stderr ---\n([\s\S]*)$/.exec(content ?? '');
  if (!m) return { output: content ?? '', exit: null };
  const out = m[2].replace(/\n$/, ''), err = m[3].replace(/\n$/, '');
  return { output: [out, err].filter(Boolean).join(out && !out.endsWith('\n') ? '\n' : ''), exit: Number(m[1]) };
}
