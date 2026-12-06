// The words the composer shows for the model, reasoning and permissions a run would use. Pure: the server's answer goes in, the
// text comes out, so the chips, the menus and their unit tests read the same rules.
import type { Resolved, ResolvedChoice } from './client';

export type ResolveState = 'loading' | 'ready' | 'failed';

/** Where a value came from, in words for a menu line ("from the profile"). */
export const FROM_WORD: Record<string, string> = { conversation: 'this conversation', project: 'the project', profile: 'the profile' };

/** The model chip: the model a run uses now. Never a placeholder for an unknown value: while it loads, or when it cannot be
 * known, the text says so. A saved choice that cannot be used shows the automatic pick it falls back to. */
export type ModelRef = { id: string; label: string; base?: string };
export function modelChipText(state: ResolveState, res: Resolved | null, nameOf: (m: ModelRef) => string): string {
  if (state === 'loading') return 'Finding the model…';
  if (state === 'failed' || !res) return 'The model is not known';
  const m = res.setting.model;
  if (!m) return 'No model is available to you';
  return nameOf(m);
}

/** The reasoning of a run with no level chosen: the model's own setting, named with its level when the server measured it. */
export function ownSettingText(def: string | null, levelName: (v: string) => string): string {
  return def ? `Model's own setting: ${levelName(def)}` : "Model's own setting";
}

/** The reasoning chip: the level a run uses. */
export function reasoningChipText(value: string | null, def: string | null, levelName: (v: string) => string): string {
  return value ? levelName(value) : ownSettingText(def, levelName);
}

/** The short word for a reasoning level in the reasoning chip ("Reasoning: High"). */
export const REASONING_WORD: Record<string, string> = {
  on: 'On', off: 'Off', minimal: 'Light', low: 'Light', medium: 'Medium', high: 'High', xhigh: 'Extra High', max: 'Max'
};

/** The chip for a model that has no reasoning choice at all. */
export const REASONING_UNSUPPORTED = 'Reasoning: not supported';

/** The reasoning chip: the level a run uses, in words. Only `on` is coloured as on; `off` and an unknown setting stay neutral. */
export type ReasoningChip = { text: string; state: 'on' | 'off' | 'unknown' };
export function reasoningChip(value: string | null, def: string | null, word: (v: string) => string): ReasoningChip {
  const v = value ?? def;
  if (!v) return { text: "Reasoning: model's own setting", state: 'unknown' };
  const from = value ? '' : " (model's own setting)";
  return { text: `Reasoning: ${word(v)}${from}`, state: v === 'off' ? 'off' : 'on' };
}

/** The row of the reasoning menu that gives the choice back to the project or profile. */
export const INHERIT_ROW = 'inherit';
/** The one ticked row of the reasoning menu, always what a run uses: this conversation's own choice (`used` is the level the server
 * fitted it to; "default" = the model's own setting), else the project's or profile's row when one of them has a choice, else the
 * model's own setting. */
export function reasoningRow(own: string | null, used: string | null, inheritedFrom: string | null | undefined): string {
  if (!own) return inheritedFrom ? INHERIT_ROW : 'default';
  return own === 'default' ? 'default' : used ?? own;
}

/** The colour of a permission: red for Skip permissions, amber for Auto, green for Ask. */
export function permissionTone(mode: string): 'danger' | 'warn' | 'success' {
  return mode === 'full' ? 'danger' : mode === 'auto' ? 'warn' : 'success';
}

/** The menu line that gives the choice back to the profile or project: names its real value and where it comes from. */
export function inheritedModelLine(c: ResolvedChoice, nameOf: (m: ModelRef) => string): string {
  if (!c.model) return 'Automatic: no model is available to you';
  const name = nameOf(c.model);
  return c.from === 'automatic' ? `Automatic: ${name}` : `${name} (from ${FROM_WORD[c.from] ?? 'the profile'})`;
}

/** Only when a saved choice cannot be used: the run uses the automatic pick, and the menu says so. */
export function unusableNote(c: ResolvedChoice): string {
  if (!c.unusable) return '';
  return `The model chosen for ${FROM_WORD[c.unusable.from] ?? 'this profile'} is not available for Work, so runs use the automatic pick.`;
}

/** The reasoning line given back to the profile or project, with its real value. */
export function inheritedReasoningLine(c: ResolvedChoice, levelName: (v: string) => string): string {
  const what = reasoningChipText(c.reasoning.value, c.reasoning.default, levelName);
  return c.reasoning.from ? `${what} (from ${FROM_WORD[c.reasoning.from] ?? 'the profile'})` : what;
}

export type PermissionSource = 'conversation' | 'project' | 'profile' | null;

/** Whether the permission a run uses can be shown. It is never guessed (a guess of Ask would look safer than it is): the
 *  administrator's limit and the conversation must have loaded, then its own choice decides; without one, so must its profile and
 *  its project. `loading`: something is still on its way. `unknown`: nothing is, and it is still not there (it could not load). */
export type PermissionState = 'known' | 'loading' | 'unknown';
export function permissionState(p: { limit: boolean; conversation: boolean; own: unknown; profile: boolean; projectId: string | null | undefined; project: boolean; loading: boolean }): PermissionState {
  const known = p.limit && p.conversation && (!!p.own || (p.profile && (!p.projectId || p.project)));
  return known ? 'known' : p.loading ? 'loading' : 'unknown';
}

/** Where the permission a run uses comes from: the first of conversation, project, profile that is set; none = Ask. */
export function permissionSource(p: { conversation: unknown; project: unknown; profile: unknown }): PermissionSource {
  if (p.conversation) return 'conversation';
  if (p.project) return 'project';
  if (p.profile) return 'profile';
  return null;
}

/** The button that gives the permission back to the project or profile, with the value it really gives. `inherited` is what
 * the run uses without this conversation's choice (already limited by the administrator), `chosenMode` what it would be without
 * the limit. Wording only: nothing is changed by it. */
export function inheritPermissionLine(
  inherited: { mode: string; cappedBy: unknown; chosen: string },
  source: PermissionSource,
  labelOf: (m: string) => string
): string {
  const what = source === 'project' ? "the project's choice" : source === 'profile' ? "the profile's choice" : 'the choice of Ask';
  const limit = inherited.cappedBy ? `, limited to ${labelOf(inherited.mode)} by your administrator` : '';
  if (source === null) return `Use ${labelOf(inherited.mode)} (no project or profile choice)${limit}`;
  return `Use ${what} (${labelOf(inherited.mode)}${limit})`;
}

/** The permission chip's tooltip: the value and where it comes from. */
export function permissionTitle(mode: string, source: PermissionSource, cappedBy: unknown, labelOf: (m: string) => string): string {
  const from = source ? `, from ${FROM_WORD[source] ?? 'the profile'}` : '';
  const limit = cappedBy ? ': your administrator allows no more' : '';
  return `Permissions: ${labelOf(mode)}${from}${limit}`;
}

/** Answers that come late must not replace a newer request. `next()` starts a request; `isLatest(t)` says whether its answer
 * is still wanted. */
export function latestOnly() {
  let n = 0;
  return { next: () => ++n, isLatest: (t: number) => t === n };
}

/** Crisp reset label for inherited reasoning/model overrides in popovers. */
export function compactInheritLabel(from: string | null | undefined): string {
  if (from === 'project') return 'Inherit from project';
  if (from === 'profile') return 'Use profile setting';
  return 'Automatic';
}

/** Concise effort chip label for ComposerControls (e.g. High, Medium, On, Off). */
export function compactEffortWord(
  mode: string,
  levels: string[],
  value: string | null | undefined,
  effortLabels: Record<string, string> = {},
  fallbackLabels: Record<string, string> = {}
): string {
  if (!levels.length || mode === 'none' || !value) return '';
  if (mode === 'toggle') return value === 'on' ? 'On' : 'Off';
  return effortLabels[value] || REASONING_WORD[value] || fallbackLabels[value] || value;
}
