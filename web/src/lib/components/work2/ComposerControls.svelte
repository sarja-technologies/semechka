<script lang="ts">
  // The choices in the Work composer, each chip showing the value a run would use now: the model (with its context size), its
  // reasoning (only for a model that has such a choice) and how much it may do without asking. The one model is the one the
  // person picks; the server works out what a run uses (GET /models/auto, read-only) from the conversation's own choice, the
  // project's and the profile's, the same way a run does, so the chips never guess.
  import ChipMenu from './ChipMenu.svelte';
  import ModelPicker from './ModelPicker.svelte';
  import ModeMenu from './ModeMenu.svelte';
  import * as W from '$lib/work2/client';
  import type { Resolved } from '$lib/work2/client';
  import * as S from '$lib/work2/setting';
  import { CONTEXT_LABEL, MODE_LABEL, REASONING_HINT, REASONING_LABEL, baseLabel, effectiveMode, modelOf } from '$lib/work2/store.svelte';
  import type { Mode, ModelPrefs, Profile, Project } from '$lib/work2/types';

  let { profile, project = null, mode = null, overrides = null, liveModel = '', workspace, onmode, onmodels }:
    { profile: Profile | null; project?: Project | null; mode?: Mode | null; overrides?: ModelPrefs | null; liveModel?: string; workspace: string;
      onmode: (m: Mode | null) => Promise<boolean | void>; onmodels: (next: ModelPrefs) => Promise<boolean | void> } = $props();

  // What a run would use. Asked again whenever the profile, project or the conversation's own choice changes; until the answer
  // comes, the chips say so (nothing is shown as a guess). A stale answer never overwrites a newer one.
  let res = $state<Resolved | null>(null), resState = $state<'loading' | 'ready' | 'failed'>('loading');
  $effect(() => {
    const pid = profile?.id ?? '', prj = project?.id ?? null, own = overrides?.orchestrator ?? '', ownReasoning = overrides?.reasoning ?? '';
    if (!pid) { res = null; resState = 'failed'; return; }
    resState = 'loading';
    let current = true;
    W.resolveModels({ profile_id: pid, project_id: prj, model: own, reasoning: ownReasoning })
      .then((r) => { if (current) { res = r; resState = 'ready'; } })
      .catch(() => { if (current) { res = null; resState = 'failed'; } });
    return () => { current = false; };
  });

  const setting = $derived(res?.setting ?? null);
  const inherited = $derived(res?.inherited ?? null);
  const nameOf = (id: string, fallback: string) => {
    const m = modelOf(id);
    return m ? baseLabel(m) + (m.context_profile ? `, ${CONTEXT_LABEL[m.context_profile] ?? m.context_profile}` : '') : fallback;
  };
  const modelText = $derived(S.modelChipText(resState, res, nameOf));
  const shownId = $derived(setting?.model?.id ?? '');
  const shownModel = $derived(modelOf(shownId));
  // the reasoning levels of the model a run uses; none when it has no such choice or no model is known
  const levels = $derived(setting?.model ? setting.reasoning.levels : []);
  const reasoning = $derived(setting?.reasoning.value ?? null);
  const ownReasoning = $derived(overrides?.reasoning ?? null);
  const reasoningText = $derived(S.reasoningChipText(reasoning, setting?.reasoning.default ?? null, (v) => REASONING_LABEL[v] ?? v));
  const inheritedReasoningLine = $derived(inherited ? S.inheritedReasoningLine(inherited, (v) => REASONING_LABEL[v] ?? v) : "Model's own setting");
  const inheritedModelLine = $derived(inherited ? S.inheritedModelLine(inherited, nameOf) : '');
  const unusable = $derived(setting ? S.unusableNote(setting) : '');

  let saving = $state(false), err = $state('');
  async function setReasoning(next: ModelPrefs, close: () => void) {
    saving = true; err = '';
    try { if ((await onmodels(next)) === false) err = 'Not saved.'; else close(); } finally { saving = false; }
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
  const modeTitle = $derived(S.permissionTitle(eff.mode, permSource, eff.cappedBy, (m) => MODE_LABEL[m as Mode]));
</script>

<ChipMenu label={modelText} icon="cpu" name="Model" title={`Model: ${modelText}`} testid="model-chip" wide>
  {#snippet children()}
    <ModelPicker overrides={overrides ?? {}} shownId={shownId} inheritedLine={inheritedModelLine} note={unusable} {liveModel} onchange={onmodels} />
  {/snippet}
</ChipMenu>
{#if levels.length}
  <ChipMenu label={reasoningText} name="Reasoning" title={`Reasoning: ${reasoningText}`} testid="reasoning-chip">
    {#snippet children(close)}
      <div class="rs" role="radiogroup" aria-label="Reasoning">
        {#each ['default', ...levels] as v (v)}
          <button type="button" role="radio" aria-checked={ownReasoning !== null && ownReasoning === v} disabled={saving} onclick={() => pickReasoning(v, close)}>
            <span class="nm">{v === 'default' ? "Model's own setting" : REASONING_LABEL[v]}</span><span class="hn">{v === 'default' ? 'Not set in Work: the model uses its own setting' : REASONING_HINT[v]}</span>
          </button>
        {/each}
        {#if ownReasoning !== null}
          <button type="button" role="radio" aria-checked={false} disabled={saving} onclick={() => inheritReasoning(close)}>
            <span class="nm">{inheritedReasoningLine}</span><span class="hn">The choice of the project or profile</span>
          </button>
        {/if}
      </div>
      {#if err}<p class="small err" role="alert">{err}</p>{/if}
    {/snippet}
  </ChipMenu>
{/if}
<ChipMenu label={MODE_LABEL[eff.mode]} icon={eff.mode === 'full' ? 'warn' : eff.mode === 'auto' ? 'play' : 'shield'} name="Permissions" title={modeTitle} testid="mode-chip">
  {#snippet children(close)}
    <ModeMenu {eff} chosen={mode} inherit={inheritMode.mode} {inheritText} {workspace} onchoose={onmode} {close} />
  {/snippet}
</ChipMenu>

<style>
  .rs { display: grid; gap: 2px; }
  .rs button { all: unset; box-sizing: border-box; display: grid; gap: 1px; width: 100%; padding: 7px 8px; border-radius: var(--radius-sm); cursor: pointer; }
  .rs button:hover:not(:disabled) { background: var(--hover); }
  .rs button[aria-checked='true'] { background: var(--bg-2); }
  .rs button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .nm { font-size: 14px; font-weight: 500; }
  .hn { font-size: 12px; color: var(--fg-muted); }
</style>
