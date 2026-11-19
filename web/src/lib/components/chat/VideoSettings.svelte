<script lang="ts">
  // Model-aware video generation settings inside the Chat composer's sliders/settings panel.
  // Primary controls: direct numeric duration in seconds, Quality, Aspect ratio, and Resolution.
  // Technical controls (Enhance to 2K, Inference steps, Seed, Guidance, Speed, Negative prompt, Frame rate, Scheduler)
  // live inside a collapsed Advanced section, showing only what the chosen model actually supports.
  import { describePlan, fmtSeconds, planDuration } from '$lib/media/duration';
  import { aspectBlock, planFor, type ResSpec } from '$lib/media/resolution';
  import {
    advancedActiveCount,
    allResolutions,
    aspectResolutions,
    defaultStepsOf,
    emptyOverrides,
    fastStepsFor,
    fixedStepsOf,
    hasFpsOverride,
    hasGuidance,
    hasSchedulers,
    hasSpeedSwitch,
    hasSteps,
    isFastLocked,
    needsGuidanceForNegative,
    overridesFor,
    resStateOf,
    resolutionSummary,
    validateVideoSettings,
    type ModelVideoOverrides,
    type SpeedMode,
    type VideoModelOpt,
    type VideoSettingsState
  } from '$lib/media/videoSettings';

  let {
    model,
    resSpec = null,
    value = $bindable(),
    maxSeconds = null,
    editParams = true,
    disabled = false,
    defaultAdvancedOpen = false,
    durationRaw = $bindable<string | null>(null)
  }: {
    model: VideoModelOpt;
    resSpec?: ResSpec | null;
    value: VideoSettingsState;
    maxSeconds?: number | null;
    editParams?: boolean;
    disabled?: boolean;
    defaultAdvancedOpen?: boolean;
    durationRaw?: string | null;
  } = $props();

  let advOpen = $state(false);
  $effect(() => {
    if (defaultAdvancedOpen) advOpen = true;
  });

  const ov = $derived<ModelVideoOverrides>(overridesFor(value, model.id));
  const useRes = $derived(Boolean(resSpec && model.resolution));
  const rplan = $derived(useRes ? planFor(model.resolution, resStateOf(value)) : undefined);
  const resChoices = $derived(useRes ? aspectResolutions(model, value.aspect) : allResolutions(model));
  const summary = $derived(resolutionSummary(value, model, resSpec));
  const twokDims = $derived(resSpec?.twok?.[value.aspect] ?? null);

  // Duration planning & direct numeric editing
  const dspec = $derived(model.duration ?? null);
  const dplan = $derived(dspec ? planDuration(value.seconds, dspec, { fps: ov.fps, maxSeconds }) : null);
  const durMin = $derived(dspec?.min ?? 1);
  const durMax = $derived(dspec ? Math.min(dspec.max, maxSeconds ?? dspec.max) : (maxSeconds ?? 10));
  const shownDur = $derived(durationRaw ?? (dplan ? String(Math.round(dplan.seconds * 100) / 100) : ''));

  const blocked = (a: string) => (useRes ? aspectBlock(model.resolution, value.quality, a) : '');

  function updateOv(patch: Partial<ModelVideoOverrides>) {
    const cur = overridesFor(value, model.id);
    value = { ...value, byModel: { ...value.byModel, [model.id]: { ...emptyOverrides(), ...cur, ...patch } } };
  }

  function onDurationInput(raw: string) {
    durationRaw = raw;
    const n = Number(raw.trim().replace(',', '.'));
    if (dspec && Number.isFinite(n) && n > 0) {
      const p = planDuration(n, dspec, { fps: ov.fps, maxSeconds });
      if (p) value = { ...value, seconds: p.seconds, secsTouched: true };
    }
  }

  function commitDuration() {
    if (durationRaw === null) return;
    const t = durationRaw.trim();
    const n = Number(t.replace(',', '.'));
    if (dspec && t !== '' && Number.isFinite(n) && n > 0) {
      const p = planDuration(n, dspec, { fps: ov.fps, maxSeconds });
      if (p) value = { ...value, seconds: p.seconds, secsTouched: true };
      durationRaw = null;
    }
  }

  function onQualityChange(q: string) {
    const cur = overridesFor(value, model.id);
    value = {
      ...value,
      quality: q,
      byModel: cur.resolution ? { ...value.byModel, [model.id]: { ...cur, resolution: '' } } : value.byModel
    };
  }

  function onAspectChange(a: string) {
    const cur = overridesFor(value, model.id);
    value = {
      ...value,
      aspect: a,
      aspectTouched: true,
      byModel: cur.resolution ? { ...value.byModel, [model.id]: { ...cur, resolution: '' } } : value.byModel
    };
  }

  function onEnhanceChange(checked: boolean) {
    value = { ...value, enhance2k: checked };
  }

  const autoLabel = $derived.by(() => {
    if (!resSpec) return 'Automatic';
    const tgt = resSpec.targets?.[`${value.aspect}|${value.quality}`];
    const tgtStr = tgt ? `${tgt[0]}×${tgt[1]}` : value.quality;
    const natStr = rplan?.native ? ` · model ${rplan.native.w}×${rplan.native.h}` : '';
    return `Auto (${tgtStr}${natStr})`;
  });

  const fastLocked = $derived(isFastLocked(model, ov));
  const showSteps = $derived(editParams && hasSteps(model));
  const fixedSteps = $derived(fixedStepsOf(model));
  const fastStepsN = $derived(fastStepsFor(model));
  const defStepsN = $derived(defaultStepsOf(model));
  const showGuidance = $derived(hasGuidance(model));
  const showSpeed = $derived(hasSpeedSwitch(model));
  const showFps = $derived(hasFpsOverride(model));
  const showSched = $derived(hasSchedulers(model));
  const showNeg = $derived(Boolean(model.negative_prompt));
  const advCount = $derived(advancedActiveCount(value, model, editParams, useRes));
  const problem = $derived(validateVideoSettings(value, model, resSpec, { maxSeconds, editParams, durationRaw }));
  const durInvalid = $derived(durationRaw !== null && (!durationRaw.trim() || !Number.isFinite(Number(durationRaw.trim().replace(',', '.'))) || Number(durationRaw.trim().replace(',', '.')) <= 0));
  const ltxNegHint = $derived(needsGuidanceForNegative(model) && ov.negative.trim() !== '' && (ov.guidance.trim() === '' || Number(ov.guidance) <= 1));
  const stepsInvalid = $derived.by(() => {
    const raw = String(ov.steps ?? '').trim();
    if (!raw || !showSteps || fastLocked) return false;
    const [lo, hi] = model.limits!.steps!;
    const n = Number(raw);
    return !Number.isInteger(n) || n < lo || n > hi;
  });
</script>

<div class="vs" data-testid="video-settings">
  {#if dspec}
    <div class="block" data-testid="duration">
      <div class="dur-row">
        <div class="field dur-field">
          <label for="cmp-vid-dur">Duration (seconds)</label>
          <div class="numwrap">
            <input
              id="cmp-vid-dur"
              class="input num"
              type="number"
              inputmode="decimal"
              min={durMin}
              max={durMax}
              step="any"
              value={shownDur}
              {disabled}
              aria-label="Duration in seconds"
              aria-invalid={durInvalid || !dspec.available}
              data-testid="duration-input"
              oninput={(e) => onDurationInput(e.currentTarget.value)}
              onblur={commitDuration}
              onkeydown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commitDuration(); } }}
            />
            <span class="unit">s</span>
          </div>
        </div>
        <div class="dur-meta">
          {#if !dspec.available}
            <p class="tiny warn" role="status" data-testid="duration-note">{dspec.why ?? 'This model cannot make a clip within your limits.'}</p>
          {:else if durInvalid}
            <p class="tiny warn" role="status" data-testid="duration-note">Enter a duration between {fmtSeconds(durMin)} and {fmtSeconds(durMax)}.</p>
          {:else}
            <p class="tiny note" class:warn={dplan?.adjusted} data-testid="duration-note">{describePlan(dplan, dspec)}</p>
          {/if}
          <p class="tiny muted" data-testid="duration-limits">
            Supported: {fmtSeconds(durMin)} to {fmtSeconds(durMax)}
            {#if maxSeconds && maxSeconds < dspec.max} · organisation cap {maxSeconds} s{/if}
          </p>
        </div>
      </div>
    </div>
  {/if}

  {#if useRes && resSpec}
    <div class="block rp" data-testid="resolution">
      <div class="grid">
        <div class="field">
          <label for="cmp-res-q">Quality</label>
          <select id="cmp-res-q" class="input" value={value.quality} {disabled} onchange={(e) => onQualityChange(e.currentTarget.value)} data-testid="res-quality">
            {#each resSpec.qualities as q (q.id)}<option value={q.id}>{q.label}</option>{/each}
          </select>
        </div>
        <div class="field">
          <label for="cmp-res-a">Aspect ratio</label>
          <select id="cmp-res-a" class="input" value={value.aspect} {disabled} onchange={(e) => onAspectChange(e.currentTarget.value)} data-testid="res-aspect">
            {#each resSpec.aspects as a (a.id)}<option value={a.id} disabled={!!blocked(a.id)} title={blocked(a.id)}>{a.label}</option>{/each}
          </select>
        </div>
        {#if resChoices.length}
          <div class="field res-wide">
            <label for="cmp-res-n">Resolution</label>
            <select id="cmp-res-n" class="input" value={ov.resolution} {disabled} onchange={(e) => updateOv({ resolution: e.currentTarget.value })} data-testid="video-resolution">
              <option value="">{autoLabel}</option>
              {#each resChoices as r (r.v)}<option value={r.v}>{r.label} (native)</option>{/each}
            </select>
          </div>
        {/if}
      </div>
      {#if summary.text}<p class="tiny note" class:warn={summary.unsupported} role="status" data-testid="res-note">{summary.text}</p>{/if}
    </div>
  {:else if resChoices.length}
    <div class="block">
      <div class="field">
        <label for="cmp-res-raw">Resolution</label>
        <select id="cmp-res-raw" class="input" value={ov.resolution || (model.defaults?.width && model.defaults?.height ? `${model.defaults.width}x${model.defaults.height}` : resChoices[0].v)} {disabled}
          onchange={(e) => updateOv({ resolution: e.currentTarget.value })} data-testid="video-resolution">
          {#each resChoices as r (r.v)}<option value={r.v}>{r.label}</option>{/each}
        </select>
      </div>
    </div>
  {/if}

  <details class="adv" bind:open={advOpen} data-testid="video-advanced">
    <summary class="adv-sum">
      <span>Advanced</span>
      {#if advCount > 0}<span class="badge" data-testid="video-advanced-count">{advCount} set</span>{/if}
    </summary>
    <div class="adv-body">
      {#if useRes && resSpec}
        <label class="chk">
          <input type="checkbox" checked={value.enhance2k} {disabled} onchange={(e) => onEnhanceChange(e.currentTarget.checked)} data-testid="res-2k" />
          <span>Enhance to 2K{#if twokDims}{' '}<span class="muted">({twokDims[0]}×{twokDims[1]})</span>{/if}</span>
        </label>
      {/if}
      <div class="adv-grid">
        {#if showSpeed}
          <div class="field">
            <label for="cmp-vid-speed">Speed</label>
            <select id="cmp-vid-speed" class="input" value={ov.speed} {disabled} onchange={(e) => updateOv({ speed: e.currentTarget.value as SpeedMode })} data-testid="video-speed">
              <option value="">Model default (Fast · {fastStepsN} steps)</option>
              <option value="fast">Fast ({fastStepsN} steps · accelerated)</option>
              <option value="quality">Quality{defStepsN ? ` (default ${defStepsN} steps)` : ''}</option>
            </select>
          </div>
        {/if}

        {#if showSteps}
          <div class="field">
            <label for="cmp-vid-steps">Inference Steps</label>
            <input
              id="cmp-vid-steps"
              class="input"
              type="number"
              inputmode="numeric"
              min={model.limits!.steps![0]}
              max={model.limits!.steps![1]}
              step="1"
              placeholder={fastLocked ? `Fixed (${fastStepsN})` : defStepsN ? `Default (${defStepsN})` : `${model.limits!.steps![0]}–${model.limits!.steps![1]}`}
              value={fastLocked ? '' : ov.steps}
              disabled={disabled || fastLocked}
              aria-invalid={stepsInvalid}
              data-testid="video-steps"
              oninput={(e) => updateOv({ steps: e.currentTarget.value })}
            />
            {#if fastLocked}
              <span class="tiny muted" data-testid="video-steps-limits">Fixed at {fastStepsN} steps in Fast mode · switch to Quality for {model.limits!.steps![0]}–{model.limits!.steps![1]}</span>
            {:else}
              <span class="tiny muted" data-testid="video-steps-limits">
                Min {model.limits!.steps![0]} – Max {model.limits!.steps![1]}{defStepsN ? ` · Default ${defStepsN}` : ''}{showSpeed ? ' (Quality mode)' : ''}
              </span>
            {/if}
          </div>
        {:else if fixedSteps !== null}
          <div class="field" data-testid="video-steps-fixed">
            <span class="field-lbl">Inference Steps</span>
            <div class="fixed-val">Fixed at {fixedSteps} steps</div>
            <span class="tiny muted">Distilled workflow · steps cannot be overridden</span>
          </div>
        {/if}

        {#if showGuidance}
          <div class="field">
            <label for="cmp-vid-guid">Guidance</label>
            <input
              id="cmp-vid-guid"
              class="input"
              type="number"
              min={model.limits!.guidance![0]}
              max={model.limits!.guidance![1]}
              step="0.1"
              placeholder={model.defaults?.guidance != null ? `Default (${model.defaults.guidance})` : `${model.limits!.guidance![0]}–${model.limits!.guidance![1]}`}
              value={ov.guidance}
              disabled={disabled || fastLocked}
              data-testid="video-guidance"
              oninput={(e) => updateOv({ guidance: e.currentTarget.value })}
            />
            <span class="tiny muted">{model.limits!.guidance![0]} to {model.limits!.guidance![1]}</span>
          </div>
        {/if}

        <div class="field">
          <label for="cmp-vid-seed">Seed</label>
          <input
            id="cmp-vid-seed"
            class="input"
            type="text"
            inputmode="numeric"
            placeholder="Random"
            value={value.seed}
            {disabled}
            data-testid="video-seed"
            oninput={(e) => (value = { ...value, seed: e.currentTarget.value })}
          />
          <span class="tiny muted">Blank for random</span>
        </div>

        {#if showFps && dspec}
          <div class="field">
            <label for="cmp-vid-fps">Frame rate</label>
            <input
              id="cmp-vid-fps"
              class="input"
              type="number"
              min={dspec.fps_range[0]}
              max={dspec.fps_range[1]}
              step="1"
              placeholder={`Automatic (${dspec.fps})`}
              value={ov.fps ?? ''}
              {disabled}
              data-testid="video-fps"
              oninput={(e) => {
                const raw = e.currentTarget.value.trim();
                const n = Number(raw);
                updateOv({ fps: raw === '' || !Number.isInteger(n) ? null : n });
              }}
            />
          </div>
        {/if}

        {#if showSched}
          <div class="field">
            <label for="cmp-vid-sched">Scheduler</label>
            <select id="cmp-vid-sched" class="input" value={ov.scheduler} {disabled} onchange={(e) => updateOv({ scheduler: e.currentTarget.value })} data-testid="video-scheduler">
              <option value="">Model default</option>
              {#each model.schedulers ?? [] as sc (sc)}<option value={sc}>{sc}</option>{/each}
            </select>
          </div>
        {/if}
      </div>

      {#if showNeg}
        <div class="field full">
          <label for="cmp-vid-neg">Leave out (negative prompt)</label>
          <input
            id="cmp-vid-neg"
            class="input"
            type="text"
            placeholder="Things the video should not contain"
            value={ov.negative}
            disabled={disabled || fastLocked}
            data-testid="video-negative"
            oninput={(e) => updateOv({ negative: e.currentTarget.value })}
          />
        </div>
      {/if}

      {#if model.controls_note}
        <p class="tiny muted note" class:warn={ltxNegHint} data-testid="video-controls-note">{model.controls_note}</p>
      {:else if !showSteps && !showGuidance && !showSpeed}
        <p class="tiny muted note">Inference steps and guidance are fixed by this model.</p>
      {/if}
    </div>
  </details>

  {#if problem}
    <p class="tiny warn" role="alert" data-testid="video-settings-error">{problem}</p>
  {/if}
</div>

<style>
  .vs { display: grid; gap: 10px; width: 100%; min-width: 0; }
  .block { display: grid; gap: 8px; }
  .dur-row { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 8px 14px; }
  .dur-field { width: 140px; flex: none; }
  .dur-meta { flex: 1 1 200px; min-width: 0; display: grid; gap: 2px; padding-bottom: 4px; }
  .numwrap { display: inline-flex; align-items: center; gap: 6px; }
  .num { width: 100%; min-width: 0; font-variant-numeric: tabular-nums; }
  .unit { font-size: 13px; color: var(--fg-muted); flex: none; }
  .grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 12px; }
  .res-wide { grid-column: 1 / -1; }
  .field { display: grid; gap: 3px; min-width: 0; margin: 0; }
  .field label, .field-lbl { font-size: 12px; color: var(--fg-muted); font-weight: 500; }
  .fixed-val { min-height: 32px; padding: 4px 8px; font-size: 13px; color: var(--fg-muted); background: var(--bg-2); border: 1px solid var(--border); border-radius: var(--radius-sm); display: flex; align-items: center; }
  .field .input { min-height: 32px; padding: 4px 8px; font-size: 13px; color: var(--fg); width: 100%; box-sizing: border-box; }
  .chk { display: inline-flex; align-items: center; gap: 8px; font-size: 13.5px; cursor: pointer; width: fit-content; }
  .chk input { width: 16px; height: 16px; margin: 0; }
  .note { margin: 0; color: var(--fg-muted); }
  .warn { margin: 0; color: var(--danger); }
  .muted { color: var(--fg-muted); }
  .adv { border-top: 1px solid var(--border); padding-top: 8px; }
  .adv-sum { cursor: pointer; font-size: 12.5px; font-weight: 600; color: var(--fg-muted); display: flex; align-items: center; gap: 8px; user-select: none; list-style: none; padding: 2px 0; }
  .adv-sum::-webkit-details-marker { display: none; }
  .adv-sum::before { content: '▸'; font-size: 11px; transition: transform var(--fast) var(--ease); display: inline-block; }
  .adv[open] .adv-sum::before { transform: rotate(90deg); }
  .adv-sum:hover { color: var(--fg); }
  .adv-sum:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 4px; }
  .badge { font-size: 11px; font-weight: 500; padding: 1px 7px; border-radius: 999px; background: var(--bg-2); color: var(--fg); }
  .adv-body { display: grid; gap: 8px; padding-top: 8px; }
  .adv-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); gap: 8px 12px; }
  .field.full { width: 100%; }
  @media (pointer: coarse), (max-width: 560px) {
    .vs select.input, .vs input.input { min-height: 44px; }
    .chk { min-height: 44px; }
    .adv-sum { min-height: 36px; }
  }
  @media (max-width: 420px) {
    .grid { grid-template-columns: 1fr; }
    .dur-field { width: 100%; }
  }
</style>
