<script lang="ts">
  // Integrated AI Generation panel inside Video Studio:
  // Generate Images AND queue multiple Videos directly inside the editing workspace without leaving the timeline.
  // Shares Semechka's exact image/video models, VideoSettings (including MiniMax H3 Fast/Quality + manual Inference Steps),
  // and Phase 2 persistent server-side MediaQueue scoped to `ed.project.id`.
  import { untrack } from 'svelte';
  import { get } from '$lib/api';
  import { app } from '$lib/session.svelte';
  import { loadCatalog, catalog } from '$lib/chat/store.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import ModelChooser from '$lib/components/chat/ModelChooser.svelte';
  import VideoSettings from '$lib/components/chat/VideoSettings.svelte';
  import ResolutionPicker from '$lib/components/media/ResolutionPicker.svelte';
  import MediaThumb from '$lib/components/media/MediaThumb.svelte';
  import { defaultRes, planFor, resParams, type ResState } from '$lib/media/resolution';
  import {
    buildVideoParams,
    defaultVideoSettings,
    loadVideoSettings,
    reconcileForModel,
    saveVideoSettings,
    validateVideoSettings,
    type VideoModelOpt,
    type VideoSettingsState
  } from '$lib/media/videoSettings';
  import { toast } from '$lib/toast.svelte';
  import type { MediaQueue } from '$lib/media/queue.svelte';
  import type { Editor } from '$lib/editor/store.svelte';
  import type { Asset } from '$lib/media/assets';

  export type PrefillRequest = {
    kind: 'image' | 'video';
    prompt?: string;
    modelId?: string;
    startImage?: Asset | null;
    nonce: number;
  };

  let {
    ed,
    queue,
    prefill = null,
    onqueued
  }: {
    ed: Editor;
    queue: MediaQueue;
    prefill?: PrefillRequest | null;
    onqueued?: (kind: 'image' | 'video') => void;
  } = $props();

  const ui = $derived(app.me?.ui);
  const canImage = $derived(!!ui?.operations?.image?.enabled);
  const canVideo = $derived(!!ui?.operations?.video?.enabled);
  const uid = $derived<string>(app.me?.user?.id ?? '');

  let mode = $state<'image' | 'video'>('image');
  $effect(() => {
    if (mode === 'image' && !canImage && canVideo) mode = 'video';
    else if (mode === 'video' && !canVideo && canImage) mode = 'image';
  });

  // ---- options & catalogs for BOTH image and video --------------------------------------------------------------------
  let imgOpts = $state<any>(null);
  let vidOpts = $state<any>(null);
  let optsErr = $state('');

  const imgCat = $derived(catalog('image'));
  const vidCat = $derived(catalog('video'));

  $effect(() => {
    const ci = canImage, cv = canVideo;
    untrack(() => {
      if (ci) {
        loadCatalog('image');
        if (!imgOpts) get('/api/media/options?kind=image').then((o) => (imgOpts = o)).catch((e) => (optsErr = errText(e)));
      }
      if (cv) {
        loadCatalog('video');
        if (!vidOpts) get('/api/media/options?kind=video').then((o) => (vidOpts = o)).catch((e) => (optsErr = errText(e)));
      }
    });
  });

  // ---- Image generation state -----------------------------------------------------------------------------------------
  let imgModelId = $state<string | undefined>(undefined);
  let imgPrompt = $state('');
  let imgVariants = $state(1);
  let imgRes = $state<ResState>(defaultRes(null));
  let imgResInit = false;
  let imgNativeSize = $state('');
  let imgSeed = $state('');
  let imgSteps = $state('');
  let imgGuidance = $state('');
  let imgNegative = $state('');
  let imgAdvOpen = $state(false);
  let imgSubmitting = $state(false);

  $effect(() => {
    const c = imgCat;
    if (!c || c.error) return;
    if (!imgModelId || !c.models.some((m: any) => m.id === imgModelId)) {
      imgModelId = c.default ?? c.models[0]?.id ?? undefined;
    }
  });
  $effect(() => {
    if (imgOpts?.resolution && !imgResInit) {
      imgResInit = true;
      imgRes = defaultRes(imgOpts.resolution);
    }
  });

  const imgModel = $derived<any>(imgOpts?.models?.find((m: any) => m.id === imgModelId));
  const imgUseRes = $derived(Boolean(imgOpts?.resolution && imgModel?.resolution));
  const imgPlan = $derived(imgUseRes ? planFor(imgModel?.resolution, imgRes) : undefined);
  const imgSizes = $derived.by(() => {
    const list: number[][] = imgModel?.limits?.resolutions ?? [];
    return list.filter((r) => Array.isArray(r) && r.length >= 2).map((r) => ({ v: `${r[0]}x${r[1]}`, label: `${r[0]} × ${r[1]}` }));
  });
  const imgCanSteps = $derived(Array.isArray(imgModel?.limits?.steps) && imgModel.limits.steps.length >= 2);
  const imgCanGuidance = $derived(Array.isArray(imgModel?.limits?.guidance) && imgModel.limits.guidance.length >= 2);
  const imgNeedRef = $derived(Boolean(imgModel?.modes?.length && !imgModel.modes.includes('txt2img')));

  // ---- Video generation state (reusing shared VideoSettings) ----------------------------------------------------------
  let vidModelId = $state<string | undefined>(undefined);
  let vidPrompt = $state('');
  let vidSettings = $state<VideoSettingsState>(defaultVideoSettings(null));
  let vidSettingsLoaded = false;
  let vidDurationRaw = $state<string | null>(null);
  let startImage = $state<Asset | null>(null);
  let showStartPicker = $state(false);
  let vidSubmitting = $state(false);

  $effect(() => {
    const c = vidCat;
    if (!c || c.error) return;
    if (!vidModelId || !c.models.some((m: any) => m.id === vidModelId)) {
      vidModelId = c.default ?? c.models[0]?.id ?? undefined;
    }
  });

  const vidModel = $derived<VideoModelOpt | undefined>(vidOpts?.models?.find((m: any) => m.id === vidModelId));
  const vmax = $derived<number | null>(vidOpts?.video_max_seconds ?? null);
  const vidModes = $derived<string[]>((vidModel as any)?.modes ?? []);
  const vidSupportsI2V = $derived(!vidModes.length || vidModes.some((x) => x === 'i2v' || x === 'ti2v'));
  const vidNeedsI2V = $derived(vidModes.length > 0 && !vidModes.some((x) => x === 't2v' || x === 'ti2v'));

  $effect(() => {
    if (vidOpts?.resolution && uid && !vidSettingsLoaded) {
      vidSettingsLoaded = true;
      vidSettings = loadVideoSettings(uid, vidOpts.resolution);
    }
  });
  $effect(() => {
    const m = vidModel;
    const spec = vidOpts?.resolution;
    if (!m) return;
    untrack(() => {
      vidSettings = reconcileForModel(vidSettings, m, spec, vmax);
      vidDurationRaw = null;
    });
  });
  $effect(() => {
    if (vidSettingsLoaded && uid) saveVideoSettings(uid, vidSettings);
  });

  const vidProblem = $derived(
    vidModel
      ? validateVideoSettings(vidSettings, vidModel, vidOpts?.resolution, { maxSeconds: vmax, editParams: true, durationRaw: vidDurationRaw })
      : ''
  );

  // Project images available as I2V starting frames
  const projectImages = $derived.by(() => {
    const out: Asset[] = [];
    const seen = new Set<string>();
    for (const item of [...ed.projectMedia.generated, ...ed.projectMedia.imported]) {
      if (item.kind !== 'image') continue;
      const a = item.variants?.[0];
      if (a && !seen.has(a.id)) {
        seen.add(a.id);
        out.push(a);
      }
    }
    return out;
  });

  // Apply prefill requests from Media/Queue panel (Regenerate / Animate as I2V)
  let lastNonce = 0;
  $effect(() => {
    if (!prefill || prefill.nonce === lastNonce) return;
    lastNonce = prefill.nonce;
    untrack(() => {
      mode = prefill.kind;
      if (prefill.kind === 'image') {
        if (prefill.prompt !== undefined) imgPrompt = prefill.prompt;
        if (prefill.modelId) imgModelId = prefill.modelId;
      } else {
        if (prefill.prompt !== undefined) vidPrompt = prefill.prompt;
        if (prefill.modelId) vidModelId = prefill.modelId;
        if (prefill.startImage !== undefined) startImage = prefill.startImage;
      }
    });
  });

  let err = $state('');

  // ---- submit handlers (never block editing; push directly into project-scoped MediaQueue) ----------------------------
  async function generateImage() {
    err = '';
    const prompt = imgPrompt.trim();
    if (!prompt) { err = 'Enter an image prompt first.'; return; }
    if (!imgModelId) { err = 'Choose an image model.'; return; }
    if (imgNeedRef) { err = `${imgModel?.display_name ?? imgModel?.alias ?? 'This model'} requires a reference image. Choose a text-to-image model.`; return; }
    if (imgUseRes && imgPlan && !imgPlan.supported) { err = imgPlan.reason ?? 'Unsupported aspect ratio for this model.'; return; }

    const basePayload: Record<string, unknown> = {
      kind: 'image',
      model_id: imgModelId,
      prompt,
      save: true,
      origin: 'studio'
    };
    if (imgUseRes) {
      Object.assign(basePayload, resParams(imgRes));
    } else if (imgNativeSize) {
      const [w, h] = imgNativeSize.split('x').map(Number);
      if (w > 0 && h > 0) { basePayload.width = w; basePayload.height = h; }
    } else if (imgModel?.defaults?.width && imgModel?.defaults?.height) {
      basePayload.width = imgModel.defaults.width;
      basePayload.height = imgModel.defaults.height;
    }
    const stRaw = imgSteps.trim();
    if (stRaw && imgCanSteps && Number.isInteger(Number(stRaw))) basePayload.steps = Number(stRaw);
    const gRaw = imgGuidance.trim();
    if (gRaw && imgCanGuidance && Number.isFinite(Number(gRaw))) basePayload.guidance = Number(gRaw);
    if (imgNegative.trim() && imgModel?.negative_prompt) basePayload.negative_prompt = imgNegative.trim();

    const baseSeedRaw = imgSeed.trim();
    const baseSeed = baseSeedRaw && Number.isInteger(Number(baseSeedRaw)) && Number(baseSeedRaw) >= 0 ? Number(baseSeedRaw) : null;

    imgSubmitting = true;
    try {
      const count = Math.max(1, Math.min(4, imgVariants));
      for (let i = 0; i < count; i++) {
        const body = { ...basePayload };
        if (baseSeed !== null) body.seed = baseSeed + i;
        await queue.enqueue(body);
      }
      toast(count > 1 ? `Queued ${count} image generations.` : 'Image generation queued.');
      onqueued?.('image');
    } catch (e) {
      err = errText(e);
    } finally {
      imgSubmitting = false;
    }
  }

  async function generateVideo() {
    err = '';
    const prompt = vidPrompt.trim();
    if (!prompt) { err = 'Enter a video prompt first.'; return; }
    if (!vidModelId || !vidModel) { err = 'Choose a video model.'; return; }
    if (vidNeedsI2V && !startImage) { err = `${(vidModel as any).display_name ?? vidModel.alias ?? 'This model'} needs a starting image. Generate or pick an image first.`; return; }
    if (vidProblem) { err = vidProblem; return; }

    const params = buildVideoParams(vidSettings, vidModel, vidOpts?.resolution, { maxSeconds: vmax, editParams: true });
    const body: Record<string, unknown> = {
      kind: 'video',
      model_id: vidModelId,
      prompt,
      save: true,
      origin: 'studio',
      ...params
    };
    if (startImage && vidSupportsI2V) {
      body.source_id = startImage.id;
    }

    vidSubmitting = true;
    try {
      await queue.enqueue(body);
      toast('Video generation queued — you can keep queuing or editing.');
      onqueued?.('video');
    } catch (e) {
      err = errText(e);
    } finally {
      vidSubmitting = false;
    }
  }
</script>

<div class="gen" data-testid="studio-generate-panel">
  <div class="seg" role="tablist" aria-label="Generation type">
    {#if canImage}
      <button type="button" role="tab" aria-selected={mode === 'image'} class:on={mode === 'image'} onclick={() => { mode = 'image'; err = ''; }} data-testid="gen-tab-image">
        <Icon name="image" size={14} /> Image
      </button>
    {/if}
    {#if canVideo}
      <button type="button" role="tab" aria-selected={mode === 'video'} class:on={mode === 'video'} onclick={() => { mode = 'video'; err = ''; }} data-testid="gen-tab-video">
        <Icon name="video" size={14} /> Video
      </button>
    {/if}
  </div>

  {#if optsErr}
    <div class="notice bad small" role="alert"><div>{optsErr}</div></div>
  {/if}

  {#if mode === 'image' && canImage}
    <div class="form" data-testid="studio-gen-image-form">
      <div class="field">
        <span class="lbl">Image model</span>
        <ModelChooser catalog={imgCat} op="image" bind:value={imgModelId} placement="down" label="Image model" />
      </div>

      <label class="field">
        <span>Prompt</span>
        <textarea
          class="input prompt"
          rows="3"
          bind:value={imgPrompt}
          placeholder="Describe the scene, shot, lighting, style…"
          data-testid="studio-img-prompt"
          onkeydown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); generateImage(); } }}
        ></textarea>
      </label>

      {#if imgUseRes && imgOpts?.resolution}
        <ResolutionPicker spec={imgOpts.resolution} res={imgModel?.resolution} bind:value={imgRes} id="studio-img-res" />
      {:else if imgSizes.length}
        <label class="field">
          <span>Size</span>
          <select class="input" bind:value={imgNativeSize}>
            <option value="">Model default</option>
            {#each imgSizes as s (s.v)}<option value={s.v}>{s.label}</option>{/each}
          </select>
        </label>
      {/if}

      <div class="var-row">
        <span class="lbl">Variants</span>
        <div class="chips" role="radiogroup" aria-label="Number of image variants">
          {#each [1, 2, 3, 4] as n (n)}
            <button type="button" role="radio" aria-checked={imgVariants === n} class="chip" class:on={imgVariants === n} onclick={() => (imgVariants = n)} data-testid={`img-variants-${n}`}>{n}</button>
          {/each}
        </div>
      </div>

      <details class="adv" bind:open={imgAdvOpen} data-testid="studio-img-advanced">
        <summary class="adv-sum">Advanced</summary>
        <div class="adv-body">
          <div class="two">
            {#if imgCanSteps}
              <label class="field">
                <span>Steps</span>
                <input class="input" type="number" min={imgModel.limits.steps[0]} max={imgModel.limits.steps[1]} step="1" bind:value={imgSteps} placeholder={imgModel.defaults?.steps ? `Default (${imgModel.defaults.steps})` : 'Default'} />
              </label>
            {/if}
            {#if imgCanGuidance}
              <label class="field">
                <span>Guidance</span>
                <input class="input" type="number" min={imgModel.limits.guidance[0]} max={imgModel.limits.guidance[1]} step="0.1" bind:value={imgGuidance} placeholder={imgModel.defaults?.guidance ? `Default (${imgModel.defaults.guidance})` : 'Default'} />
              </label>
            {/if}
            <label class="field">
              <span>Seed</span>
              <input class="input" type="text" inputmode="numeric" bind:value={imgSeed} placeholder="Random" />
            </label>
          </div>
          {#if imgModel?.negative_prompt}
            <label class="field">
              <span>Negative prompt</span>
              <input class="input" type="text" bind:value={imgNegative} placeholder="Things to leave out…" />
            </label>
          {/if}
        </div>
      </details>

      {#if err}<p class="err tiny" role="alert">{err}</p>{/if}

      <button type="button" class="btn primary submit" onclick={generateImage} disabled={imgSubmitting || !imgPrompt.trim() || !imgModelId} data-testid="studio-gen-image-btn">
        <Icon name="imajutsu" size={15} />
        {imgSubmitting ? 'Queueing…' : imgVariants > 1 ? `Generate ${imgVariants} Images` : 'Generate Image'}
      </button>
    </div>

  {:else if mode === 'video' && canVideo}
    <div class="form" data-testid="studio-gen-video-form">
      <div class="field">
        <span class="lbl">Video model</span>
        <ModelChooser catalog={vidCat} op="video" bind:value={vidModelId} placement="down" label="Video model" />
      </div>

      <label class="field">
        <span>Prompt</span>
        <textarea
          class="input prompt"
          rows="3"
          bind:value={vidPrompt}
          placeholder="Describe motion, camera movement, lighting, action…"
          data-testid="studio-vid-prompt"
          onkeydown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); generateVideo(); } }}
        ></textarea>
      </label>

      {#if vidSupportsI2V}
        <div class="i2v-box">
          <div class="i2v-head">
            <span class="lbl">Starting frame {vidNeedsI2V ? '(required)' : '(optional I2V)'}</span>
            {#if startImage}
              <button type="button" class="link tiny" onclick={() => (startImage = null)}>Clear</button>
            {:else if projectImages.length}
              <button type="button" class="link tiny" onclick={() => (showStartPicker = !showStartPicker)}>{showStartPicker ? 'Hide' : 'Pick project image'}</button>
            {/if}
          </div>
          {#if startImage}
            <div class="i2v-sel">
              <span class="i2v-th"><MediaThumb id={startImage.id} kind="image" ratio="16 / 9" badge={false} /></span>
              <span class="tiny trunc">{startImage.name || 'Project image'}</span>
            </div>
          {:else if showStartPicker && projectImages.length}
            <div class="i2v-grid">
              {#each projectImages.slice(0, 8) as img (img.id)}
                <button type="button" class="i2v-pick" onclick={() => { startImage = img; showStartPicker = false; }} title={img.name || 'Use as start frame'}>
                  <MediaThumb id={img.id} kind="image" ratio="16 / 9" badge={false} />
                </button>
              {/each}
            </div>
          {/if}
        </div>
      {/if}

      {#if vidModel}
        <VideoSettings
          model={vidModel}
          resSpec={vidOpts?.resolution ?? null}
          bind:value={vidSettings}
          bind:durationRaw={vidDurationRaw}
          maxSeconds={vmax}
          editParams={true}
        />
      {/if}

      {#if err}<p class="err tiny" role="alert">{err}</p>{/if}

      <button type="button" class="btn primary submit" onclick={generateVideo} disabled={vidSubmitting || !vidPrompt.trim() || !vidModelId || !!vidProblem} data-testid="studio-gen-video-btn">
        <Icon name="video" size={15} />
        {vidSubmitting ? 'Queueing…' : 'Queue Video'}
      </button>
      <p class="tiny muted hint">You can queue multiple videos back-to-back and keep editing while they render.</p>
    </div>
  {:else}
    <p class="small muted">Image and video generation are not enabled for your account.</p>
  {/if}
</div>

<style>
  .gen { display: grid; gap: 10px; align-content: start; min-width: 0; }
  .seg { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px; padding: 3px; border-radius: var(--radius-sm); background: var(--bg-2); border: 1px solid var(--border); }
  .seg button { all: unset; box-sizing: border-box; height: 30px; display: inline-flex; align-items: center; justify-content: center; gap: 6px; border-radius: 6px; font-size: 12.5px; font-weight: 500; color: var(--fg-muted); cursor: pointer; }
  .seg button:hover { color: var(--fg); }
  .seg button.on { background: var(--card-bg); color: var(--fg); font-weight: 600; box-shadow: 0 1px 2px rgba(0, 0, 0, 0.14); }
  .seg button:focus-visible { outline: 2px solid var(--accent); outline-offset: -1px; }
  .form { display: grid; gap: 10px; min-width: 0; }
  .field { display: grid; gap: 4px; min-width: 0; }
  .field > span, .lbl { font-size: 12px; font-weight: 500; color: var(--fg-muted); }
  .prompt { resize: vertical; min-height: 68px; font-size: 13px; line-height: 1.4; }
  .two { display: grid; grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)); gap: 8px; }
  .var-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .chips { display: flex; gap: 4px; }
  .chip { all: unset; box-sizing: border-box; min-width: 28px; height: 26px; padding: 0 8px; border-radius: 999px; border: 1px solid var(--border-strong); display: inline-flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 500; cursor: pointer; color: var(--fg-muted); }
  .chip:hover { background: var(--hover); color: var(--fg); }
  .chip.on { background: var(--selected); color: var(--fg); border-color: var(--accent); font-weight: 600; }
  .adv { border-top: 1px solid var(--border); padding-top: 8px; }
  .adv-sum { cursor: pointer; font-size: 12.5px; font-weight: 600; color: var(--fg-muted); user-select: none; list-style: none; display: flex; align-items: center; gap: 6px; }
  .adv-sum::-webkit-details-marker { display: none; }
  .adv-sum::before { content: '▸'; font-size: 11px; transition: transform var(--fast) var(--ease); }
  .adv[open] .adv-sum::before { transform: rotate(90deg); }
  .adv-body { display: grid; gap: 8px; padding-top: 8px; }
  .i2v-box { display: grid; gap: 6px; padding: 8px; border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--bg-2); }
  .i2v-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .link { all: unset; color: var(--accent); cursor: pointer; font-weight: 500; } .link:hover { text-decoration: underline; }
  .i2v-sel { display: grid; grid-template-columns: 56px minmax(0, 1fr); gap: 8px; align-items: center; }
  .i2v-th { display: block; border-radius: 5px; overflow: hidden; border: 1px solid var(--border); }
  .trunc { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .i2v-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px; }
  .i2v-pick { all: unset; cursor: pointer; border-radius: 5px; overflow: hidden; border: 1px solid var(--border); }
  .i2v-pick:hover { border-color: var(--accent); }
  .submit { width: 100%; justify-content: center; gap: 6px; min-height: 36px; }
  .err { color: var(--danger); margin: 0; }
  .hint { margin: 0; line-height: 1.35; }
</style>
