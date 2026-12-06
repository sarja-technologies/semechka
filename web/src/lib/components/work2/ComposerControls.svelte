<script lang="ts">
  // Composer controls for Work:
  // 1. Compact Permissions pill (Ask / Auto / Skip permissions)
  // 2. Unified Model + Effort pill opening EffortPopover via shared Popover primitive
  import { tick } from 'svelte';
  import ChipMenu from './ChipMenu.svelte';
  import ModeMenu from './ModeMenu.svelte';
  import EffortPopover from './EffortPopover.svelte';
  import Popover from '$lib/components/ui/Popover.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import ModelIcon from '$lib/components/chat/ModelIcon.svelte';
  import * as W from '$lib/work2/client';
  import type { Resolved } from '$lib/work2/client';
  import * as S from '$lib/work2/setting';
  import {
    CONTEXT_LABEL, MODE_LABEL, REASONING_LABEL,
    effectiveMode, modelDisplay, modelIcon, modelOf
  } from '$lib/work2/store.svelte';
  import { nameOne } from '$lib/work2/modelname';
  import type { Mode, ModelPrefs, Profile, Project } from '$lib/work2/types';

  let {
    profile,
    project = null,
    mode = null,
    overrides = null,
    liveModel = '',
    permission = 'known',
    workspace,
    placement = 'auto',
    onmode,
    onmodels
  }: {
    profile: Profile | null;
    project?: Project | null;
    mode?: Mode | null;
    overrides?: ModelPrefs | null;
    liveModel?: string;
    permission?: S.PermissionState;
    workspace: string;
    placement?: 'auto' | 'up' | 'down';
    onmode: (m: Mode | null) => Promise<boolean | void>;
    onmodels: (next: ModelPrefs) => Promise<boolean | void>;
  } = $props();

  const latest = S.latestOnly();
  let res = $state<Resolved | null>(null);
  let resState = $state<'loading' | 'ready' | 'failed'>('loading');

  $effect(() => {
    const pid = profile?.id ?? '';
    const prj = project?.id ?? null;
    const own = overrides?.orchestrator ?? '';
    const ownReasoning = overrides?.reasoning ?? '';
    if (!pid) { res = null; resState = 'failed'; return; }
    resState = 'loading';
    const ticket = latest.next();
    W.resolveModels({ profile_id: pid, project_id: prj, model: own, reasoning: ownReasoning })
      .then((r) => { if (latest.isLatest(ticket)) { res = r; resState = 'ready'; } })
      .catch(() => { if (latest.isLatest(ticket)) { res = null; resState = 'failed'; } });
  });

  const setting = $derived(res?.setting ?? null);
  const inherited = $derived(res?.inherited ?? null);

  const nameOf = (ref: S.ModelRef) => {
    const m = modelOf(ref.id);
    if (!m) return nameOne(ref.label, ref.base || ref.label);
    return modelDisplay(m) + (m.context_profile ? `, ${CONTEXT_LABEL[m.context_profile] ?? m.context_profile}` : '');
  };

  const fullId = $derived(setting?.model ? setting.model.base || setting.model.id : '');
  const modelText = $derived(S.modelChipText(resState, res, nameOf));
  const shownId = $derived(setting?.model?.id ?? '');
  const shownModel = $derived(modelOf(shownId));
  const shortModelText = $derived(shownModel ? modelDisplay(shownModel) : modelText);

  const levels = $derived(setting?.model ? setting.reasoning.levels : []);
  const reasoningMode = $derived.by(() => {
    if (shownModel?.reasoning_mode) return shownModel.reasoning_mode;
    if (!levels.length) return 'none';
    if (levels.length === 2 && levels.includes('on') && levels.includes('off')) return 'toggle';
    return 'effort';
  });
  const effortLabels = $derived(shownModel?.effort_labels ?? {});
  const reasoning = $derived(setting?.reasoning.value ?? null);
  const reasoningDefault = $derived(setting?.reasoning.default ?? null);
  const ownReasoning = $derived(overrides?.reasoning ?? null);
  const inheritedReasoningLine = $derived(
    inherited ? S.inheritedReasoningLine(inherited, (v) => REASONING_LABEL[v] ?? v) : S.compactInheritLabel(null)
  );
  const inheritedModelLine = $derived(inherited ? S.inheritedModelLine(inherited, nameOf) : '');
  const unusable = $derived(setting ? S.unusableNote(setting) : '');

  const effortWord = $derived(
    S.compactEffortWord(reasoningMode, levels, reasoning ?? reasoningDefault, effortLabels, REASONING_LABEL)
  );

  let saving = $state(false);
  let err = $state('');

  async function saveModels(next: ModelPrefs) {
    if (saving) return false;
    saving = true;
    err = '';
    try {
      const ok = await onmodels(next);
      if (ok === false) { err = 'Not saved.'; return false; }
      return true;
    } catch {
      err = 'Not saved.';
      return false;
    } finally {
      saving = false;
    }
  }

  function pickReasoning(v: string) {
    return saveModels({ ...(overrides ?? {}), reasoning: v });
  }

  function inheritReasoning() {
    const next: ModelPrefs = { ...(overrides ?? {}) };
    delete next.reasoning;
    return saveModels(next);
  }

  // Permissions
  const eff = $derived(effectiveMode({ profile: profile?.permission_mode ?? null, project: project?.permission_mode ?? null, conversation: mode }));
  const permSource = $derived(S.permissionSource({ conversation: mode, project: project?.permission_mode, profile: profile?.permission_mode }));
  const inheritMode = $derived(effectiveMode({ profile: profile?.permission_mode ?? null, project: project?.permission_mode ?? null, conversation: null }));
  const inheritText = $derived(
    S.inheritPermissionLine(
      inheritMode,
      S.permissionSource({ conversation: null, project: project?.permission_mode, profile: profile?.permission_mode }),
      (m) => MODE_LABEL[m as Mode]
    )
  );
  const shownMode = $derived<Mode | null>(permission === 'known' ? eff.mode : null);
  const modeLabel = $derived(shownMode ? MODE_LABEL[shownMode] : permission === 'loading' ? 'Checking permissions…' : 'Permissions unknown');
  const modeTitle = $derived(
    shownMode
      ? S.permissionTitle(shownMode, permSource, eff.cappedBy, (m) => MODE_LABEL[m as Mode])
      : permission === 'loading'
        ? 'Permissions: still loading'
        : 'Permissions: the setting could not be loaded. Choose one here, or reload the page.'
  );

  let epOpen = $state(false);
  let epBtn: HTMLButtonElement | undefined = $state();
  let epBody: HTMLDivElement | undefined = $state();

  async function toggleEffort() {
    if (epOpen) { epOpen = false; return; }
    epOpen = true;
    await tick();
    epBody?.querySelector<HTMLElement>('button:not([disabled]), [tabindex="0"]')?.focus();
  }
</script>

<ChipMenu
  label={modeLabel}
  short={shownMode === 'auto' ? 'Auto' : ''}
  icon={shownMode === 'full' ? 'warn' : shownMode === 'auto' ? 'play' : 'shield'}
  tone={shownMode ? S.permissionTone(shownMode) : ''}
  keep={shownMode === 'full'}
  disabled={permission === 'loading'}
  name="Permissions"
  title={modeTitle}
  testid="mode-chip"
  align="right"
>
  {#snippet children(close)}
    <ModeMenu
      {eff}
      chosen={mode}
      inherit={shownMode ? inheritMode.mode : null}
      inheritText={shownMode ? inheritText : ''}
      {workspace}
      onchoose={onmode}
      {close}
    />
  {/snippet}
</ChipMenu>

<span class="ep-wrap">
  <button
    type="button"
    class="me-pill"
    class:open={epOpen}
    class:logo-only={shownMode === 'full'}
    bind:this={epBtn}
    aria-haspopup="dialog"
    aria-expanded={epOpen}
    onclick={toggleEffort}
    title={`Model: ${modelText}${fullId && !modelText.includes(fullId) ? ` (${fullId})` : ''}${effortWord ? ` · Effort: ${effortWord}` : ''}`}
    data-testid="model-chip"
  >
    <span class="me-ico">
      {#if shownId}
        <ModelIcon icon={modelIcon(shownId)} label={modelText} size={16} />
      {:else}
        <Icon name="cpu" size={14} />
      {/if}
    </span>
    <span class="me-name">{shortModelText}</span>
    {#if effortWord}
      <span class="me-eff">{effortWord}</span>
    {/if}
    <Icon name="chevdown" size={12} />
  </button>

  <Popover
    bind:open={epOpen}
    anchor={epBtn}
    verticalAnchor={epBtn?.closest('.box') as HTMLElement | null}
    {placement}
    align="right"
    width={316}
    maxHeight={480}
    ariaLabel="Model and reasoning effort"
    class="ep-pop"
  >
    <div class="ep-body" bind:this={epBody}>
      <EffortPopover
        modelLabel={shortModelText}
        {reasoningMode}
        {levels}
        {effortLabels}
        value={reasoning}
        defaultValue={reasoningDefault}
        ownValue={ownReasoning}
        inheritedFrom={inherited?.reasoning?.from ?? null}
        {inheritedReasoningLine}
        {saving}
        {err}
        overrides={overrides ?? {}}
        {shownId}
        inheritedId={inherited?.model?.id ?? ''}
        {inheritedModelLine}
        note={unusable}
        {liveModel}
        onPickReasoning={pickReasoning}
        onInheritReasoning={inheritReasoning}
        onModels={onmodels}
      />
    </div>
  </Popover>
</span>

<style>
  .ep-wrap { position: relative; display: inline-flex; min-width: 0; }
  .me-pill {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 28px;
    max-width: 100%;
    min-width: 0;
    padding: 0 10px;
    border-radius: 999px;
    font-size: 13px;
    color: var(--fg);
    background: var(--bg-2);
    cursor: pointer;
    white-space: nowrap;
    transition: background-color var(--fast) var(--ease);
  }
  .me-pill:hover, .me-pill.open { background: var(--hover); }
  .me-pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .me-ico { display: inline-flex; align-items: center; flex: none; color: var(--fg-muted); }
  .me-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; max-width: 24ch; font-weight: 500; }
  .me-eff { color: var(--fg-muted); font-size: 12.5px; flex: none; }
  .me-pill :global(svg:last-child) { color: var(--fg-muted); flex: none; }

  .ep-body { padding: 12px 14px; }

  @media (pointer: coarse) { .me-pill { height: 36px; } }
  @container wc (max-width: 560px) {
    .me-name { max-width: 14ch; }
  }
  @container wc (max-width: 420px) {
    .me-pill.logo-only { padding: 0 8px; }
    .me-pill.logo-only .me-name,
    .me-pill.logo-only .me-eff {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip-path: inset(50%);
    }
  }
</style>
