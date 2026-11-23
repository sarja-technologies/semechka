<script lang="ts">
  // Model-aware video generation settings (collapsed by default, opened only on settings click).
  // Primary controls: Duration, Output FPS (24/30/48/60), Resolution (768p/1080p/2K), Aspect ratio,
  // and Enable Prompt Override checkbox. No separate "Enable Interpolation" or "Enable Upscaling" toggles.
  import { describePlan, fmtSeconds, planDuration } from '$lib/media/duration';
  import { aspectBlock, planFor, type ResSpec } from '$lib/media/resolution';
  import { formatOverrideSummary, previewPromptOverrides } from '$lib/media/promptOverride';
  import {
    OUTPUT_FPS_OPTIONS,
    advancedActiveCount,
    allResolutions,
    aspectResolutions,
    defaultStepsOf,
    emptyOverrides,
    fastStepsFor,
    fixedStepsOf,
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
    allowFilm = false,
    promptText = '',
    editParams = true,
    disabled = false,
    defaultAdvancedOpen = false,
    durationRaw = $bindable<string | null>(null)
  }: {
    model: VideoModelOpt;
    resSpec?: ResSpec | null;
    value: VideoSettingsState;
    maxSeconds?: number | null;
    allowFilm?: boolean;
    promptText?: string;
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

  // Duration planning & direct numeric editing
  const dspec = $derived(model.duration ?? null);
  const dplan = $derived(dspec ? planDuration(value.seconds, dspec, { fps: ov.fps, maxSeconds }) : null);
  const durMin = $derived(dspec?.min ?? 4);
  const durMax = $derived(dspec ? Math.min(dspec.max, maxSeconds ?? dspec.max) : (maxSeconds ?? 15));
  const effectiveDurMax = $derived(allowFilm ? 180 : durMax);
  const isFilmDur = $derived(allowFilm && value.seconds > durMax);
  const shownDur = $derived(durationRaw ?? (isFilmDur ? String(Math.round(value.seconds)) : (dplan ? String(Math.round(dplan.seconds * 100) / 100) : '')));

  const fpsChoices = $derived<number[]>(
    Array.isArray((model as any).output_fps_options) && (model as any).output_fps_options.length
      ? (model as any).output_fps_options
      : [...OUTPUT_FPS_OPTIONS]
  );

  // Live Prompt Override preview
  const poPreview = $derived(
    value.promptOverride && promptText.trim()
      ? previewPromptOverrides(promptText, {
          minSeconds: durMin,
          maxSeconds: durMax,
          modelMax: dspec?.model_max ?? dspec?.max ?? durMax,
          modelName: model.alias ?? 'This model',
          allowFilm
        })
      : null
  );
  const poAppliedParts = $derived(poPreview ? formatOverrideSummary(poPreview.overrides) : []);

  const blocked = (a: string) => (useRes ? aspectBlock(model.resolution, value.quality, a) : '');

  function updateOv(patch: Partial<ModelVideoOverrides>) {
    const cur = overridesFor(value, model.id);
    value = { ...value, byModel: { ...value.byModel, [model.id]: { ...emptyOverrides(), ...cur, ...patch } } };
  }

  function onDurationInput(raw: string) {
    durationRaw = raw;
    const n = Number(raw.trim().replace(',', '.'));
    if (allowFilm && Number.isFinite(n) && n > durMax && n <= 180) {
      value = { ...value, seconds: Math.round(n), secsTouched: true };
      return;
    }
    if (dspec && Number.isFinite(n) && n > 0) {
      const p = planDuration(n, dspec, { fps: ov.fps, maxSeconds });
      if (p) value = { ...value, seconds: p.seconds, secsTouched: true };
    }
  }

  function commitDuration() {
    if (durationRaw === null) return;
    const t = durationRaw.trim();
    const n = Number(t.replace(',', '.'));
    if (allowFilm && t !== '' && Number.isFinite(n) && n > durMax && n <= 180) {
      value = { ...value, seconds: Math.round(n), secsTouched: true };
      durationRaw = null;
      return;
    }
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
      enhance2k: false,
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

  function onOutputFpsChange(v: string) {
    const n = Number(v);
    if (Number.isInteger(n) && n > 0) value = { ...value, outputFps: n };
  }

  function onPromptOverrideChange(checked: boolean) {
    value = { ...value, promptOverride: checked };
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
  <div class="grid-main">
    {#if dspec}
      <div class="field" data-testid="duration">
        <label for="cmp-vid-dur">Duration</label>
        <div class="numwrap">
          <input
            id="cmp-vid-dur"
            class="input num"
            type="number"
            inputmode="decimal"
            min={durMin}
            max={effectiveDurMax}
            step="1"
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
        <span class="tiny muted" data-testid="duration-limits">
          {#if allowFilm}{fmtSeconds(durMin)}–{fmtSeconds(durMax)} clip · 16–180s film{:else}{fmtSeconds(durMin)}–{fmtSeconds(durMax)}{/if}
        </span>
      </div>
    {/if}

    <div class="field">
      <label for="cmp-vid-ofps">Output FPS</label>
      <select
        id="cmp-vid-ofps"
        class="input"
        value={String(value.outputFps)}
        {disabled}
        onchange={(e) => onOutputFpsChange(e.currentTarget.value)}
        data-testid="output-fps"
      >
        {#each fpsChoices as f (f)}
          <option value={String(f)}>{f} FPS{f === (dspec?.fps ?? 24) ? ' (native)' : ''}</option>
        {/each}
      </select>
      {#if value.outputFps > (dspec?.fps ?? 24)}
        <span class="tiny muted" data-testid="fps-note">Auto RIFE from {dspec?.fps ?? 24} FPS</span>
      {/if}
    </div>

    {#if useRes && resSpec}
      <div class="field">
        <label for="cmp-res-q">Resolution</label>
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
    {:else if resChoices.length}
      <div class="field res-wide">
        <label for="cmp-res-raw">Resolution</label>
        <select id="cmp-res-raw" class="input" value={ov.resolution || (model.defaults?.width && model.defaults?.height ? `${model.defaults.width}x${model.defaults.height}` : resChoices[0].v)} {disabled}
          onchange={(e) => updateOv({ resolution: e.currentTarget.value })} data-testid="video-resolution">
          {#each resChoices as r (r.v)}<option value={r.v}>{r.label}</option>{/each}
        </select>
      </div>
    {/if}
  </div>

  {#if dspec && (!dspec.available || durInvalid || dplan?.adjusted)}
    <p class="tiny" class:warn={!dspec.available || durInvalid || dplan?.adjusted} role="status" data-testid="duration-note">
      {!dspec.available ? (dspec.why ?? 'This model cannot make a clip within your limits.') : durInvalid ? `Enter a duration between ${fmtSeconds(durMin)} and ${fmtSeconds(durMax)}.` : describePlan(dplan, dspec)}
    </p>
  {/if}
  {#if useRes && summary.text}
    <p class="tiny note" class:warn={summary.unsupported} role="status" data-testid="res-note">{summary.text}</p>
  {/if}

  <div class="po-block" data-testid="prompt-override-block">
    <label class="chk">
      <input
        type="checkbox"
        checked={value.promptOverride}
        {disabled}
        onchange={(e) => onPromptOverrideChange(e.currentTarget.checked)}
        data-testid="prompt-override-toggle"
      />
      <span>Enable Prompt Override</span>
      <span class="tiny muted">Parse duration, FPS, resolution &amp; aspect ratio from your prompt</span>
    </label>
    {#if poPreview?.errors?.length}
      <p class="tiny warn" role="alert" data-testid="prompt-override-error">{poPreview.errors[0]}</p>
    {:else if poAppliedParts.length}
      <p class="tiny po-hit" role="status" data-testid="prompt-override-applied">Prompt overrides: <strong>{poAppliedParts.join(' · ')}</strong></p>
    {:else if poPreview?.notes?.length}
      <p class="tiny muted" role="status">{poPreview.notes[0]}</p>
    {/if}
  </div>

  <details class="adv" bind:open={advOpen} data-testid="video-advanced">
    <summary class="adv-sum">
      <span>Advanced</span>
      {#if advCount > 0}<span class="badge" data-testid="video-advanced-count">{advCount} set</span>{/if}
    </summary>
    <div class="adv-body">
      <div class="adv-grid">
        {#if useRes && resChoices.length}
          <div class="field">
            <label for="cmp-res-n">Native resolution</label>
            <select id="cmp-res-n" class="input" value={ov.resolution} {disabled} onchange={(e) => updateOv({ resolution: e.currentTarget.value })} data-testid="video-resolution">
              <option value="">{autoLabel}</option>
              {#each resChoices as r (r.v)}<option value={r.v}>{r.label} (native)</option>{/each}
            </select>
          </div>
        {/if}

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
  .grid-main { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 10px; align-items: start; }
  .res-wide { grid-column: span 2; }
  .numwrap { display: inline-flex; align-items: center; gap: 5px; }
  .num { width: 100%; min-width: 0; font-variant-numeric: tabular-nums; }
  .unit { font-size: 13px; color: var(--fg-muted); flex: none; }
  .field { display: grid; gap: 3px; min-width: 0; margin: 0; }
  .field label, .field-lbl { font-size: 12px; color: var(--fg-muted); font-weight: 500; }
  .fixed-val { min-height: 32px; padding: 4px 8px; font-size: 13px; color: var(--fg-muted); background: var(--bg-2); border: 1px solid var(--border); border-radius: var(--radius-sm); display: flex; align-items: center; }
  .field .input { min-height: 32px; padding: 4px 8px; font-size: 13px; color: var(--fg); width: 100%; box-sizing: border-box; }
  .po-block { display: grid; gap: 4px; padding-top: 2px; }
  .po-hit { margin: 0; color: var(--accent, var(--fg)); }
  .chk { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; font-size: 13px; cursor: pointer; width: fit-content; }
  .chk input { width: 15px; height: 15px; margin: 0; }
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
  @media (max-width: 680px) {
    .grid-main { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  @media (pointer: coarse), (max-width: 560px) {
    .vs select.input, .vs input.input { min-height: 44px; }
    .chk { min-height: 36px; }
    .adv-sum { min-height: 36px; }
  }
  @media (max-width: 420px) {
    .grid-main { grid-template-columns: 1fr; }
    .res-wide { grid-column: auto; }
  }
</style>
