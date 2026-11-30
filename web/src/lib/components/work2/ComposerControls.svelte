<script lang="ts">
  // The choices in the Work composer, each chip showing its current value: the model (with its context size), its reasoning
  // (only for a model that has such a choice) and how much it may do without asking. The model is the one the person picks;
  // it chooses and loads its helpers and the picture and video models itself.
  import ChipMenu from './ChipMenu.svelte';
  import ModelPicker from './ModelPicker.svelte';
  import ModeMenu from './ModeMenu.svelte';
  import { CONTEXT_LABEL, MODE_LABEL, REASONING_HINT, REASONING_LABEL, baseLabel, effectiveMode, fitReasoning, modelOf, roleModel, w2 } from '$lib/work2/store.svelte';
  import type { Mode, ModelPrefs, Profile, Project } from '$lib/work2/types';

  let { profile, project = null, mode = null, overrides = null, liveModel = '', workspace, onmode, onmodels }:
    { profile: Profile | null; project?: Project | null; mode?: Mode | null; overrides?: ModelPrefs | null; liveModel?: string; workspace: string;
      onmode: (m: Mode | null) => Promise<boolean | void>; onmodels: (next: ModelPrefs) => Promise<boolean | void> } = $props();

  const lead = $derived(roleModel('orchestrator', overrides, project?.model_prefs, profile?.model_prefs));
  const model = $derived(modelOf(lead.id));
  const modelText = $derived(model ? baseLabel(model) + (model.context_profile ? `, ${CONTEXT_LABEL[model.context_profile] ?? model.context_profile}` : '') : lead.id && w2.models.length ? 'Model unavailable' : liveModel || 'Automatic model');

  // no model chosen: on or off, which the server puts in the terms of the model it picks
  const levels = $derived(model ? model.reasoning_levels ?? [] : w2.models.some((m) => m.work_ready && m.reasoning_levels?.length) ? ['on', 'off'] : []);
  const inheritedReasoning = $derived(project?.model_prefs?.reasoning ?? profile?.model_prefs?.reasoning ?? null);
  const picked = $derived(overrides?.reasoning ?? inheritedReasoning);
  const reasoning = $derived(fitReasoning(picked, levels));
  let saving = $state(false), err = $state('');
  async function setReasoning(v: string, close: () => void) {
    saving = true; err = '';
    const next: ModelPrefs = { ...(overrides ?? {}), reasoning: v };
    try { if ((await onmodels(next)) === false) err = 'Not saved.'; else close(); } finally { saving = false; }
  }

  const eff = $derived(effectiveMode({ profile: profile?.permission_mode ?? null, project: project?.permission_mode ?? null, conversation: mode }));
  const inherited = $derived<Mode>(project?.permission_mode ?? profile?.permission_mode ?? 'ask');
  const modeTitle = $derived(eff.cappedBy ? `${MODE_LABEL[eff.mode]}: your administrator allows no more` : `Permissions: ${MODE_LABEL[eff.mode]}`);
</script>

<ChipMenu label={modelText} icon="cpu" name="Model" title={`Model: ${modelText}`} testid="model-chip" wide>
  {#snippet children()}
    <ModelPicker overrides={overrides ?? {}} project={project?.model_prefs ?? null} profile={profile?.model_prefs ?? null} {liveModel} onchange={onmodels} />
  {/snippet}
</ChipMenu>
{#if levels.length}
  <ChipMenu label={reasoning ? REASONING_LABEL[reasoning] : 'Default reasoning'} name="Reasoning" title="How much the model reasons before it answers" testid="reasoning-chip">
    {#snippet children(close)}
      <div class="rs" role="radiogroup" aria-label="Reasoning">
        {#each ['default', ...levels] as v (v)}
          <button type="button" role="radio" aria-checked={(reasoning ?? 'default') === v} disabled={saving} onclick={() => setReasoning(v, close)}>
            <span class="nm">{v === 'default' ? 'Default reasoning' : REASONING_LABEL[v]}</span><span class="hn">{REASONING_HINT[v]}</span>
          </button>
        {/each}
      </div>
      {#if err}<p class="small err" role="alert">{err}</p>{/if}
    {/snippet}
  </ChipMenu>
{/if}
<ChipMenu label={MODE_LABEL[eff.mode]} icon={eff.mode === 'full' ? 'warn' : eff.mode === 'auto' ? 'play' : 'shield'} name="Permissions" title={modeTitle} testid="mode-chip">
  {#snippet children(close)}
    <ModeMenu {eff} chosen={mode} inherit={inherited} {workspace} onchoose={onmode} {close} />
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
