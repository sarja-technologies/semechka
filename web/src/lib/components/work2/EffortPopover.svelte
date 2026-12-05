<script lang="ts">
  // Anchored Effort & Model popover for the Work composer.
  // Displays the active effort label, a clickable model switcher subtitle, a reset button,
  // and a discrete notched slider (or On/Off toggle) matching ONLY what the model genuinely supports.
  import Icon from '$lib/components/Icon.svelte';
  import ModelPicker from './ModelPicker.svelte';
  import * as S from '$lib/work2/setting';
  import { REASONING_HINT, REASONING_LABEL } from '$lib/work2/store.svelte';
  import type { ModelPrefs } from '$lib/work2/types';

  let {
    modelLabel = 'Automatic',
    reasoningMode = 'none',
    levels = [],
    effortLabels = {},
    value = null,
    defaultValue = null,
    ownValue = null,
    inheritedFrom = null,
    inheritedReasoningLine = '',
    saving = false,
    err = '',
    overrides = {},
    shownId = '',
    inheritedId = '',
    inheritedModelLine = '',
    note = '',
    liveModel = '',
    onPickReasoning,
    onInheritReasoning,
    onModels
  }: {
    modelLabel?: string;
    reasoningMode?: string;
    levels?: string[];
    effortLabels?: Record<string, string>;
    value?: string | null;
    defaultValue?: string | null;
    ownValue?: string | null;
    inheritedFrom?: string | null;
    inheritedReasoningLine?: string;
    saving?: boolean;
    err?: string;
    overrides?: ModelPrefs | null;
    shownId?: string;
    inheritedId?: string;
    inheritedModelLine?: string;
    note?: string;
    liveModel?: string;
    onPickReasoning: (v: string) => Promise<boolean | void> | void;
    onInheritReasoning: () => Promise<boolean | void> | void;
    onModels: (next: ModelPrefs) => Promise<boolean | void>;
  } = $props();

  let tab = $state<'effort' | 'model'>('effort');

  const isToggle = $derived(
    reasoningMode === 'toggle' || (levels.length === 2 && levels.includes('off') && levels.includes('on'))
  );
  const isEffort = $derived(!isToggle && levels.length > 0 && reasoningMode !== 'none');

  function labelFor(lv: string | null | undefined): string {
    if (!lv) return "Model's own setting";
    return effortLabels[lv] || S.REASONING_WORD[lv] || REASONING_LABEL[lv] || lv;
  }

  const effectiveVal = $derived(value ?? defaultValue ?? null);
  const activeIdx = $derived.by(() => {
    if (!levels.length) return -1;
    if (effectiveVal) {
      const i = levels.indexOf(effectiveVal);
      if (i >= 0) return i;
    }
    return -1;
  });

  const headingText = $derived.by(() => {
    if (!levels.length || reasoningMode === 'none') return 'Standard';
    if (effectiveVal) return labelFor(effectiveVal);
    return 'Model default';
  });

  const hintText = $derived.by(() => {
    if (!levels.length || reasoningMode === 'none') {
      return 'This model does not expose configurable reasoning effort.';
    }
    if (effectiveVal && REASONING_HINT[effectiveVal]) {
      return REASONING_HINT[effectiveVal];
    }
    return "Uses the model's own default reasoning setting.";
  });

  const canReset = $derived(ownValue !== null && ownValue !== '');

  function handleReset() {
    if (saving || !canReset) return;
    if (inheritedFrom) void onInheritReasoning();
    else void onPickReasoning('default');
  }

  // Track pointer dragging along the discrete slider
  let trackEl: HTMLDivElement | undefined = $state();
  let dragging = $state(false);

  function indexFromClientX(clientX: number): number {
    if (!trackEl || levels.length <= 1) return 0;
    const rect = trackEl.getBoundingClientRect();
    const pad = 16;
    const usable = Math.max(1, rect.width - pad * 2);
    const ratio = Math.max(0, Math.min(1, (clientX - (rect.left + pad)) / usable));
    return Math.round(ratio * (levels.length - 1));
  }

  function onTrackDown(e: PointerEvent) {
    if (saving || !isEffort || !levels.length) return;
    dragging = true;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    const idx = indexFromClientX(e.clientX);
    if (levels[idx] && levels[idx] !== effectiveVal) {
      void onPickReasoning(levels[idx]);
    }
  }

  function onTrackMove(e: PointerEvent) {
    if (!dragging || saving || !isEffort || !levels.length) return;
    const idx = indexFromClientX(e.clientX);
    if (levels[idx] && levels[idx] !== effectiveVal) {
      void onPickReasoning(levels[idx]);
    }
  }

  function onTrackUp(e: PointerEvent) {
    if (!dragging) return;
    dragging = false;
    try { (e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId); } catch { /* ignore */ }
  }

  function sliderKey(e: KeyboardEvent) {
    if (!isEffort || !levels.length || saving) return;
    const cur = activeIdx >= 0 ? activeIdx : 0;
    let next = cur;
    if (e.key === 'ArrowRight' || e.key === 'ArrowUp') next = Math.min(levels.length - 1, cur + 1);
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') next = Math.max(0, cur - 1);
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = levels.length - 1;
    else return;
    e.preventDefault();
    if (levels[next] && levels[next] !== effectiveVal) {
      void onPickReasoning(levels[next]);
    }
  }

  const thumbPercent = $derived.by(() => {
    if (levels.length <= 1 || activeIdx < 0) return 0;
    return (activeIdx / (levels.length - 1)) * 100;
  });

  const orderedToggle = $derived.by(() => {
    const out: string[] = [];
    if (levels.includes('off')) out.push('off');
    if (levels.includes('on')) out.push('on');
    for (const l of levels) if (!out.includes(l)) out.push(l);
    return out;
  });
</script>

<div class="ep" data-testid="effort-popover">
  {#if tab === 'effort'}
    <div class="ep-hd">
      <span class="ep-ico" aria-hidden="true"><Icon name="bolt" size={16} /></span>
      <div class="ep-mid">
        <div class="ep-val" class:muted-val={!levels.length || reasoningMode === 'none'}>{headingText}</div>
        <button
          type="button"
          class="ep-model"
          onclick={() => (tab = 'model')}
          title="Switch model"
          data-testid="effort-switch-model"
        >
          <span class="ep-mname">{modelLabel}</span>
          <Icon name="chevron" size={12} />
        </button>
      </div>
      <button
        type="button"
        class="ep-rst"
        onclick={handleReset}
        disabled={saving || !canReset}
        aria-label="Reset effort to default"
        title={canReset ? 'Reset effort to default' : 'Using default effort'}
        data-testid="effort-reset"
      >
        <Icon name="refresh" size={15} />
      </button>
    </div>

    {#if isEffort}
      <div class="track-wrap" data-testid="effort-slider">
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <div
          class="track"
          role="slider"
          tabindex="0"
          aria-label="Reasoning effort"
          aria-valuemin={0}
          aria-valuemax={Math.max(0, levels.length - 1)}
          aria-valuenow={Math.max(0, activeIdx)}
          aria-valuetext={headingText}
          aria-disabled={saving}
          bind:this={trackEl}
          onkeydown={sliderKey}
          onpointerdown={onTrackDown}
          onpointermove={onTrackMove}
          onpointerup={onTrackUp}
          onpointercancel={onTrackUp}
        >
          {#if activeIdx >= 0}
            <span
              class="thumb"
              style:left={`calc(16px + (100% - 32px) * ${thumbPercent / 100})`}
              aria-hidden="true"
            ></span>
          {/if}
          <div class="stops">
            {#each levels as lv, i (lv)}
              {@const on = i === activeIdx}
              <button
                type="button"
                class="stop"
                class:on
                tabindex="-1"
                aria-label={labelFor(lv)}
                title={labelFor(lv)}
                disabled={saving}
                onclick={(e) => { e.stopPropagation(); void onPickReasoning(lv); }}
                data-effort-stop={lv}
              >
                <span class="dot"></span>
              </button>
            {/each}
          </div>
        </div>
        <div class="stop-labels">
          {#each levels as lv, i (lv)}
            <button
              type="button"
              class="slbl"
              class:on={i === activeIdx}
              disabled={saving}
              onclick={() => void onPickReasoning(lv)}
            >
              {labelFor(lv)}
            </button>
          {/each}
        </div>
      </div>
    {:else if isToggle}
      <div class="tog" role="radiogroup" aria-label="Reasoning toggle" data-testid="effort-toggle">
        {#each orderedToggle as lv (lv)}
          {@const on = effectiveVal === lv}
          <button
            type="button"
            role="radio"
            aria-checked={on}
            aria-disabled={saving}
            class="tog-btn"
            class:on
            onclick={() => void onPickReasoning(lv)}
          >
            {lv === 'on' ? 'On' : lv === 'off' ? 'Off' : labelFor(lv)}
          </button>
        {/each}
      </div>
    {/if}

    <p class="ep-hint">{hintText}</p>

    {#if inheritedFrom && ownValue !== null}
      <button type="button" class="ep-inh" disabled={saving} onclick={() => void onInheritReasoning()}>
        Use {inheritedReasoningLine || 'inherited setting'}
      </button>
    {/if}

    {#if note}<p class="small err ep-err">{note}</p>{/if}
    {#if err}<p class="small err ep-err" role="alert">{err}</p>{/if}
  {:else}
    <div class="mp-hd">
      <button type="button" class="mp-back" onclick={() => (tab = 'effort')} data-testid="effort-back">
        <Icon name="chevleft" size={14} />
        <span>Effort</span>
      </button>
      <span class="mp-ttl">Select model</span>
    </div>
    <ModelPicker
      overrides={overrides ?? {}}
      {shownId}
      {inheritedId}
      inheritedLine={inheritedModelLine}
      {note}
      {liveModel}
      onchange={onModels}
    />
  {/if}
</div>

<style>
  .ep { display: grid; gap: 10px; min-width: 272px; }
  .ep-hd { display: grid; grid-template-columns: 28px 1fr 28px; align-items: center; gap: 6px; }
  .ep-ico { display: grid; place-items: center; width: 28px; height: 28px; color: var(--fg-muted); }
  .ep-mid { display: grid; justify-items: center; text-align: center; min-width: 0; gap: 1px; }
  .ep-val { font-size: 14.5px; font-weight: 600; color: var(--info); line-height: 1.25; }
  .ep-val.muted-val { color: var(--fg); }
  .ep-model {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 2px;
    max-width: 100%;
    padding: 2px 6px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    color: var(--fg-muted);
    cursor: pointer;
  }
  .ep-model:hover { color: var(--fg); background: var(--hover); }
  .ep-model:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .ep-mname { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 22ch; }
  .ep-rst {
    all: unset;
    box-sizing: border-box;
    width: 28px;
    height: 28px;
    border-radius: var(--radius-sm);
    display: grid;
    place-items: center;
    color: var(--fg-muted);
    cursor: pointer;
  }
  .ep-rst:hover:not(:disabled) { color: var(--fg); background: var(--hover); }
  .ep-rst:disabled { opacity: 0.35; cursor: default; }
  .ep-rst:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .track-wrap { display: grid; gap: 5px; }
  .track:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .track {
    position: relative;
    height: 36px;
    border-radius: 999px;
    background: var(--bg-2);
    border: 1px solid var(--border);
    padding: 0 14px;
    display: flex;
    align-items: center;
    cursor: pointer;
    touch-action: none;
    user-select: none;
  }
  .thumb {
    position: absolute;
    top: 50%;
    width: 28px;
    height: 28px;
    border-radius: 50%;
    background: var(--btn-primary-bg);
    box-shadow: var(--shadow-sm);
    transform: translate(-50%, -50%);
    transition: left var(--fast) var(--ease);
    pointer-events: none;
    z-index: 2;
  }
  .stops {
    position: relative;
    z-index: 1;
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .stop {
    all: unset;
    box-sizing: border-box;
    width: 24px;
    height: 24px;
    display: grid;
    place-items: center;
    cursor: pointer;
  }
  .dot {
    width: 4px;
    height: 4px;
    border-radius: 50%;
    background: var(--fg-muted);
    opacity: 0.65;
  }
  .stop.on .dot { opacity: 0; }
  .stop-labels {
    display: flex;
    justify-content: space-between;
    gap: 4px;
    padding: 0 4px;
  }
  .slbl {
    all: unset;
    font-size: 11px;
    color: var(--fg-muted);
    cursor: pointer;
    padding: 1px 3px;
    border-radius: 4px;
    white-space: nowrap;
  }
  .slbl:hover { color: var(--fg); }
  .slbl.on { color: var(--fg); font-weight: 600; }

  .tog {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 4px;
    padding: 3px;
    border-radius: var(--radius-sm);
    background: var(--bg-2);
    border: 1px solid var(--border);
  }
  .tog-btn {
    all: unset;
    box-sizing: border-box;
    text-align: center;
    height: 30px;
    border-radius: calc(var(--radius-sm) - 2px);
    font-size: 13px;
    font-weight: 500;
    color: var(--fg-2);
    cursor: pointer;
  }
  .tog-btn:hover { color: var(--fg); }
  .tog-btn.on { background: var(--card-bg); color: var(--fg); font-weight: 600; box-shadow: var(--shadow-sm); }
  .tog-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }

  .ep-hint { margin: 0; font-size: 12px; color: var(--fg-muted); text-align: center; line-height: 1.4; }
  .ep-inh {
    all: unset;
    box-sizing: border-box;
    text-align: center;
    font-size: 12px;
    color: var(--link);
    cursor: pointer;
    padding: 4px 8px;
    border-radius: var(--radius-sm);
  }
  .ep-inh:hover { background: var(--hover); text-decoration: underline; }
  .ep-err { margin: 0; text-align: center; }

  .mp-hd {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-bottom: 6px;
    border-bottom: 1px solid var(--border);
  }
  .mp-back {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 3px 6px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    font-weight: 500;
    color: var(--fg-2);
    cursor: pointer;
  }
  .mp-back:hover { background: var(--hover); color: var(--fg); }
  .mp-back:focus-visible { outline: 2px solid var(--accent); }
  .mp-ttl { font-size: 13px; font-weight: 600; color: var(--fg); }
</style>
