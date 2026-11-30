// What an approval card shows as the thing being approved. The main argument (the command, the path, the query) is shown
// exactly as the tool receives it. The approval's title is only a summary: it joins lines and cuts long text, so it is the
// fallback, never the command itself. The other arguments follow as "name: value" lines; so does a main argument that is not
// plain text (a list, for example), so nothing that will run is ever left out.
import { MAIN_ARG } from './format.ts';

export function approvalCommand(tool: string, args: Record<string, unknown> | null | undefined, title: string): { command: string; detail: string } {
  const key = MAIN_ARG[tool];
  const main = key && args && typeof args[key] === 'string' ? (args[key] as string) : '';
  const command = main || title;
  const detail = args
    ? Object.entries(args).filter(([k, v]) => v !== '' && v != null && !(main && k === key)).map(([k, v]) => `${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`).join('\n')
    : '';
  return { command, detail };
}
