<script lang="ts">
  // The choices in the Work composer, each chip showing the value a run would use now: the model (with its context size), its
  // reasoning (only for a model that has such a choice) and how much it may do without asking. The one model is the one the
  // person picks; the server works out what a run uses (GET /models/auto, read-only) from the conversation's own choice, the
  // project's and the profile's, the same way a run does, so the chips never guess.
  import ChipMenu from './ChipMenu.svelte';
  import ModelPicker from './ModelPicker.svelte';
  import ModeMenu from './ModeMenu.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import ModelIcon from '$lib/components/chat/ModelIcon.svelte';
  import * as W from '$lib/work2/client';
  import type { Resolved } from '$lib/work2/client';
  import * as S from '$lib/work2/setting';
  import { moveRadio } from './radiokeys';
  import { CONTEXT_LABEL, MODE_LABEL, REASONING_HINT, REASONING_LABEL, effectiveMode, modelDisplay, modelIcon, modelOf } from '$lib/work2/store.svelte';
  import { nameOne } from '$lib/work2/modelname';
  import type { Mode, ModelPrefs, Profile, Project } from '$lib/work2/types';

  let { profile, project = null, mode = null, overrides = null, liveModel = '', permission = 'known', workspace, onmode, onmodels }:
    { profile: Profile | null; project?: Project | null; mode?: Mode | null; overrides?: ModelPrefs | null; liveModel?: string; workspace: string;
      /** whether everything that decides the permission has loaded: until then the chip is neutral and says so */ permission?: S.PermissionState;
      onmode: (m: Mode | null) => Promise<boolean | void>; onmodels: (next: ModelPrefs) => Promise<boolean | void> } = $props();

  // What a run would use. Asked again whenever the profile, project or the conversation's own choice changes; until the answer
  // comes, the chips say so (nothing is shown as a guess). A stale answer never overwrites a newer one.
  // Only the newest request may change what the chips show: a late answer for an older choice is dropped.
  const latest = S.latestOnly();
  let res = $state<Resolved | null>(null), resState = $state<'loading' | 'ready' | 'failed'>('loading');
  $effect(() => {
    const pid = profile?.id ?? '', prj = project?.id ?? null, own = overrides?.orchestrator ?? '', ownReasoning = overrides?.reasoning ?? '';
    if (!pid) { res = null; resState = 'failed'; return; }
    resState = 'loading';
    const ticket = latest.next();
    W.resolveModels({ profile_id: pid, project_id: prj, model: own, reasoning: ownReasoning })
      .then((r) => { if (latest.isLatest(ticket)) { res = r; resState = 'ready'; } })
      .catch(() => { if (latest.isLatest(ticket)) { res = null; resState = 'failed'; } });
  });

  const setting = $derived(res?.setting ?? null);
  const inherited = $derived(res?.inherited ?? null);
  // the model's one name (modelname.ts), with its context size; a model the list does not have is named from the server's answer
  const nameOf = (ref: S.ModelRef) => {
    const m = modelOf(ref.id);
    if (!m) return nameOne(ref.label, ref.base || ref.label);
    return modelDisplay(m) + (m.context_profile ? `, ${CONTEXT_LABEL[m.context_profile] ?? m.context_profile}` : '');
  };
  // the full identifier, for the tooltip (the chip itself may cut a long name)
  const fullId = $derived(setting?.model ? setting.model.base || setting.model.id : '');
  const modelText = $derived(S.modelChipText(resState, res, nameOf));
  const shownId = $derived(setting?.model?.id ?? '');
  const shownModel = $derived(modelOf(shownId));
  // the reasoning levels of the model a run uses; none when it has no such choice or no model is known
  const levels = $derived(setting?.model ? setting.reasoning.levels : []);
  const reasoning = $derived(setting?.reasoning.value ?? null);
  const ownReasoning = $derived(overrides?.reasoning ?? null);
  const reasoningInfo = $derived(S.reasoningChip(reasoning, setting?.reasoning.default ?? null, (v) => S.REASONING_WORD[v] ?? v));
  const inheritedReasoningLine = $derived(inherited ? S.inheritedReasoningLine(inherited, (v) => REASONING_LABEL[v] ?? v) : "Model's own setting");
  // the ticked row is what a run uses: also when the choice is the project's or profile's
  const tickedRow = $derived(S.reasoningRow(ownReasoning, reasoning, inherited?.reasoning.from));
  const inheritedModelLine = $derived(inherited ? S.inheritedModelLine(inherited, nameOf) : '');
  const unusable = $derived(setting ? S.unusableNote(setting) : '');

  let saving = $state(false), err = $state('');
  // while a save runs, a second choice is ignored; the rows keep their focus (aria-disabled, not disabled)
  async function setReasoning(next: ModelPrefs, close: () => void) {
    if (saving) return;
    saving = true; err = '';
    try { if ((await onmodels(next)) === false) err = 'Not saved.'; else close(); }
    catch { err = 'Not saved.'; }
    finally { saving = false; }
  }
  /** a level of this conversation, or "default" (the model's own setting) */
  const pickReasoning = (v: string, close: () => void) => setReasoning({ ...(overrides ?? {}), reasoning: v }, close);
  /** gives the choice back to the project or profile: the conversation keeps no reasoning of its own */
  function inheritReasoning(close: () => void) {
    const next: ModelPrefs = { ...(overrides ?? {}) };
    delete next.reasoning;
    return setReasoning(next, close);
  }

  const eff = $derived(effectiveMode({ profile: profile?.permission_mode ?? null, project: project?.permission_mode ?? null, conversation: mode }));
  // where the permission comes from, and what the give-back button says: the same order the server uses (conversation, project, profile)
  const permSource = $derived(S.permissionSource({ conversation: mode, project: project?.permission_mode, profile: profile?.permission_mode }));
  const inheritMode = $derived(effectiveMode({ profile: profile?.permission_mode ?? null, project: project?.permission_mode ?? null, conversation: null }));
  const inheritText = $derived(S.inheritPermissionLine(inheritMode, S.permissionSource({ conversation: null, project: project?.permission_mode, profile: profile?.permission_mode }), (m) => MODE_LABEL[m as Mode]));
  // a permission that is not known yet is never shown as Ask (or anything else)
  const shownMode = $derived<Mode | null>(permission === 'known' ? eff.mode : null);
  const modeLabel = $derived(shownMode ? MODE_LABEL[shownMode] : permission === 'loading' ? 'Checking permissions…' : 'Permissions unknown');
  const modeTitle = $derived(shownMode ? S.permissionTitle(shownMode, permSource, eff.cappedBy, (m) => MODE_LABEL[m as Mode])
    : permission === 'loading' ? 'Permissions: still loading' : 'Permissions: the setting could not be loaded. Choose one here, or reload the page.');
</script>

{#snippet modelLead()}
  {#if shownId}<ModelIcon icon={modelIcon(shownId)} label={modelText} size={18} />{:else}<Icon name="cpu" size={14} />{/if}
{/snippet}
<ChipMenu label={modelText} lead={modelLead} logoOnly={shownMode === 'full'} name="Model" title={`Model: ${modelText}${fullId && !modelText.includes(fullId) ? ` (${fullId})` : ''}`} testid="model-chip" wide>
  {#snippet children()}
    <ModelPicker overrides={overrides ?? {}} shownId={shownId} inheritedId={inherited?.model?.id ?? ''} inheritedLine={inheritedModelLine} note={unusable} {liveModel} onchange={onmodels} />
  {/snippet}
</ChipMenu>
<ChipMenu label={modeLabel} short={shownMode === 'auto' ? 'Auto' : ''} icon={shownMode === 'full' ? 'warn' : shownMode === 'auto' ? 'play' : 'shield'} tone={shownMode ? S.permissionTone(shownMode) : ''} keep={shownMode === 'full'} disabled={permission === 'loading'} name="Permissions" title={modeTitle} testid="mode-chip">
  {#snippet children(close)}
    <ModeMenu {eff} chosen={mode} inherit={shownMode ? inheritMode.mode : null} inheritText={shownMode ? inheritText : ''} {workspace} onchoose={onmode} {close} />
  {/snippet}
</ChipMenu>
{#if levels.length}
  <ChipMenu label={reasoningInfo.text} icon="sliders" tone={reasoningInfo.state === 'on' ? 'info' : ''} name="Reasoning" title={reasoningInfo.text} testid="reasoning-chip">
    {#snippet children(close)}
      <div class="rs" role="radiogroup" tabindex="-1" aria-label="Reasoning" onkeydown={moveRadio}>
        {#each ['default', ...levels] as v (v)}
          {@const on = tickedRow === v}
          <button type="button" role="radio" aria-checked={on} aria-disabled={saving} onclick={() => (on ? close() : pickReasoning(v, close))}>
            <span class="row"><span class="ck">{#if on}<Icon name="check" size={14} />{/if}</span><span class="ico"><Icon name={v === 'default' ? 'cpu' : 'sliders'} size={14} /></span>
              <span class="tx"><span class="nm">{v === 'default' ? "Model's own setting" : REASONING_LABEL[v]}</span><span class="hn">{v === 'default' ? 'Not set in Work: the model uses its own setting' : REASONING_HINT[v]}</span></span></span>
          </button>
        {/each}
        {#if ownReasoning !== null || inherited?.reasoning.from}
          {@const on = tickedRow === S.INHERIT_ROW}
          <button type="button" role="radio" aria-checked={on} aria-disabled={saving} onclick={() => (on ? close() : inheritReasoning(close))}>
            <span class="row"><span class="ck">{#if on}<Icon name="check" size={14} />{/if}</span><span class="ico"><Icon name="sliders" size={14} /></span>
              <span class="tx"><span class="nm">{inheritedReasoningLine}</span><span class="hn">The choice of the project or profile</span></span></span>
          </button>
        {/if}
      </div>
      {#if err}<p class="small err" role="alert">{err}</p>{/if}
    {/snippet}
  </ChipMenu>
{:else if setting?.model}
  <span class="st" data-testid="reasoning-chip" title={S.REASONING_UNSUPPORTED}><span class="lb">{S.REASONING_UNSUPPORTED}</span></span>
{/if}

<style>
  .rs { display: grid; gap: 2px; }
  .rs button { all: unset; box-sizing: border-box; display: block; width: 100%; padding: 7px 8px; border-radius: var(--radius-sm); cursor: pointer; }
  .rs button:hover:not(:disabled) { background: var(--hover); }
  .rs button[aria-checked='true'] { background: var(--bg-2); }
  .rs button[aria-disabled='true'] { cursor: progress; opacity: 0.7; }
  .rs button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .row { display: flex; gap: 8px; align-items: flex-start; }
  .row :global(svg) { flex: none; color: var(--fg-muted); }
  .ck { width: 14px; flex: none; display: grid; margin-top: 2px; color: var(--fg); }
  .ico { flex: none; display: grid; margin-top: 2px; }
  .tx { display: grid; gap: 1px; min-width: 0; }
  .nm { font-size: 14px; font-weight: 500; }
  .hn { font-size: 12px; color: var(--fg-muted); }
  /* the chip that is not a menu: a model without reasoning */
  .st { box-sizing: border-box; display: inline-flex; align-items: center; gap: 5px; height: 28px; max-width: 100%; min-width: 0; padding: 0 10px; border-radius: 999px; font-size: 13px; background: var(--bg-2); color: var(--fg-2); white-space: nowrap; flex: none; }
  .st .lb { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; max-width: 22ch; }
  .st { color: var(--fg-muted); }
  @container wc (max-width: 560px) { .st .lb { max-width: 18ch; } }
</style>
