<script lang="ts">
  // The Images screen: describe a picture, choose a model, choose one of the sizes that model really makes, press Generate. The result is the file the model
  // returned, shown as it is. There is no quality tier, no "Enhance to 2K", no length or frame rate and nothing that runs after the model: those belong to the
  // Videos screen (VideoStudio.svelte) and its own pipeline. Making a finished picture larger is the separate Upscale action on the result (ImageUpscale.svelte).
  // Only the settings the chosen model publishes are shown (lib/media/image.ts reads /api/media/options -> models[].image).
  import { onMount, tick, untrack } from 'svelte';
  import { get } from '$lib/api';
  import { app } from '$lib/session.svelte';
  import { loadCatalog, catalog } from '$lib/chat/store.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import ModelChooser from '$lib/components/chat/ModelChooser.svelte';
  import MediaCard from '$lib/components/chat/MediaCard.svelte';
  import MediaAssetPicker from '$lib/components/media/MediaAssetPicker.svelte';
  import MediaThumb from '$lib/components/media/MediaThumb.svelte';
  import PromptComposer from '$lib/components/media/PromptComposer.svelte';
  import PresetOptions from '$lib/components/chat/PresetOptions.svelte';
  import GenerationHistory from '$lib/components/history/GenerationHistory.svelte';
  import { History } from '$lib/history/store.svelte';
  import type { HistoryRow } from '$lib/history/types';
  import { loadDraft, saveDraft } from '$lib/media/drafts';
  import { PRESET_KEY, portraitSizes, presetDefaultModel, tierOf, withPreset, type PresetInfo } from '$lib/media/preset';
  import { Upload, precheck } from '$lib/media/upload.svelte';
  import { handoff } from '$lib/media/handoff.svelte';
  import { type Asset } from '$lib/media/assets';
  import { blockReason, referenceRules, startFromReference, startFromWords, type MediaModel } from '$lib/media/studio';
  import { emptyChoice, hasSettings, imageParams, parseSize, shapesOf, sizeKey, startSize, withoutForeign, type ImageChoice, type ImageOptions } from '$lib/media/image';

  let { advanced = false, history: hist, reuseRow = null, onreused, onkind }:
    { advanced?: boolean;
      /** the history shown under the form; the screen makes its own when it is not given one */
      history?: History;
      /** a job from the history whose prompt and settings should be put into the form */
      reuseRow?: HistoryRow | null; onreused?: () => void;
      /** the job to reuse is a video: the hosting screen switches to it (without it a note says so) */
      onkind?: (k: 'image' | 'video', r: HistoryRow) => void } = $props();
  // svelte-ignore state_referenced_locally
  const history = hist ?? new History();
  const ui = $derived(app.me.ui);
  const op = $derived(ui.operations?.image);
  const uid = $derived<string>(app.me.user.id);
  const editParams = $derived(!!ui.composer.edit_params);

  // ---- model ---------------------------------------------------------------------------------------------------------
  const cat = $derived(catalog('image'));
  let modelId = $state('');
  let opts = $state<any>(null), optsErr = $state('');
  onMount(() => { loadCatalog('image'); get('/api/media/options?kind=image').then((o) => (opts = o)).catch((e) => (optsErr = errText(e))); });
  $effect(() => {
    const c = cat; if (!c || c.error) return;
    if (!modelId || !c.models.some((m: any) => m.id === modelId)) modelId = c.default ?? c.models[0]?.id ?? '';
  });
  const model = $derived<(MediaModel & { image?: ImageOptions }) | undefined>(opts?.models?.find((m: MediaModel) => m.id === modelId));
  const img = $derived<ImageOptions | undefined>(model?.image);

  // ---- iPhone Photo: one more entry of the picture-model list. It runs the preset on the model of the chosen quality; the server builds the prompt and the 9:16 size ----
  let presetInfo = $state<PresetInfo | null>(null), iphone = $state(false), pScenes = $state<string[]>([]), pSize = $state('');
  onMount(() => { get('/api/imajutsu/capabilities').then((c: any) => { presetInfo = c?.presets?.find((x: any) => x.id === 'iphone_photo') ?? null; }).catch(() => {}); });
  const pickerCat = $derived(withPreset(cat, presetInfo, modelId));
  const chooserValue = $derived(iphone ? PRESET_KEY : modelId);
  function choose(v: string | undefined) {
    if (!v) return;
    if (v === PRESET_KEY) {
      const m = presetDefaultModel(presetInfo, cat);
      if (!m) return;
      iphone = true;
      if (!tierOf(presetInfo, modelId)) modelId = m;      // the preset's own quality level decides the model, whatever was chosen before
    } else { iphone = false; modelId = v; }
  }
  const pSizes = $derived(portraitSizes(model?.limits));
  $effect(() => { if (iphone && pSizes.length && !pSizes.some((s) => `${s.w}x${s.h}` === pSize)) pSize = `${pSizes[0].w}x${pSizes[0].h}`; });
  const iphoneNoText = $derived(iphone && !!model?.modes?.length && !model.modes.includes('txt2img'));
  const rules = $derived(iphone ? { needs: false, accepts: false, known: true } : referenceRules('image', model));

  // ---- the request -----------------------------------------------------------------------------------------------------
  let prompt = $state(''), choice = $state<ImageChoice>(emptyChoice());
  let lastModel = '';
  // a new model starts on its own default size and its own default settings; nothing from the previous model's controls is carried over
  $effect(() => {
    const m = model; if (!m || m.id === lastModel) return;
    lastModel = m.id;
    untrack(() => {
      const keepSize = (img?.sizes.sizes ?? []).some((s) => sizeKey(s) === choice.size) ? choice.size : '';
      const d = m.defaults ?? {};
      choice = { ...emptyChoice(), seed: choice.seed, negative: m.negative_prompt ? choice.negative : '', size: keepSize || startSize(img?.sizes),
        steps: d.steps ? String(d.steps) : '', guidance: d.guidance != null && img?.controls.guidance ? String(d.guidance) : '' };
    });
  });
  const shapes = $derived(shapesOf(img?.sizes));
  const shapeOf = $derived(shapes.find((g) => g.sizes.some((s) => sizeKey(s) === choice.size)));
  function pickShape(ratio: string) {
    const g = shapes.find((x) => x.ratio === ratio); if (!g) return;
    const cur = parseSize(choice.size);
    const same = cur ? g.sizes.find((s) => (s.tier === (shapeOf?.sizes.find((z) => sizeKey(z) === choice.size)?.tier ?? 'standard'))) : undefined;
    choice.size = sizeKey(same ?? g.sizes[0]);
  }
  const free = $derived(advanced ? img?.sizes.free ?? null : null);
  let freeW = $state(''), freeH = $state('');
  $effect(() => { const p = parseSize(choice.size); if (p) { freeW = String(p.w); freeH = String(p.h); } });
  function setFree() { const w = Number(freeW), h = Number(freeH); if (w > 0 && h > 0) choice.size = `${w}x${h}`; }
  const promptMax = $derived<number>(opts?.prompt_max ?? 4000);

  // ---- reference picture (editing a picture) ----------------------------------------------------------------------------------
  let ref = $state<Asset | null>(null), up = $state<Upload | null>(null), pickerOpen = $state(false), refNote = $state(''), fileInput: HTMLInputElement | undefined = $state();
  const maxMb = $derived<number>(ui.composer.media_upload_max_mb ?? 512);
  const canUpload = $derived(!!ui.composer.media_library);
  function chooseFile(e: Event) {
    const i = e.currentTarget as HTMLInputElement, f = i.files?.[0]; i.value = '';
    if (!f) return;
    refNote = '';
    if (!f.type.startsWith('image/')) { refNote = `${f.name} is not a picture.`; return; }
    const why = precheck(f, maxMb); if (why) { refNote = why; return; }
    up?.cancel();
    const u = (up = new Upload(f, false));
    ref = null;
    u.start().then((a) => { if (up === u) { if (a) ref = a; else if (u.status === 'error') refNote = u.error; } });
  }
  function clearRef() { up?.cancel(); up = null; ref = null; refNote = ''; }
  onMount(() => { const h = handoff.image; if (h) { ref = h; handoff.image = null; } });
  const refBusy = $derived(!!up && up.active);

  // ---- result ----------------------------------------------------------------------------------------------------------------
  let job = $state<any>(null), starting = $state(false), err = $state(''), reuseNote = $state('');
  let stage: HTMLElement | undefined = $state(), promptBox: HTMLTextAreaElement | undefined = $state();
  const running = $derived(starting || (!!job && (job.status === 'queued' || job.status === 'running')));
  const why = $derived(
    iphoneNoText ? `${model?.alias ?? 'This model'} cannot make a new picture from words. Choose another quality for iPhone Photo.`
      : blockReason({ kind: 'image', model, prompt, hasRef: !!ref || refBusy, refBusy, secondsOver: false, noDuration: false, tooLong: prompt.length > promptMax }));

  async function generate() {
    if (why || running) return;
    err = ''; starting = true;
    try {
      if (iphone) {
        const [w, h] = pSize.split('x').map(Number);
        const seed = choice.seed.trim() !== '' && advanced ? { seed: Number(choice.seed) } : {};
        job = await startFromWords('image', modelId, prompt, { ...seed, width: w, height: h, preset: 'iphone_photo', scenes: pScenes });
      } else {
        const media = withoutForeign(imageParams(choice, img, { editParams, advanced }));
        job = ref ? await startFromReference(uid, 'image', modelId, prompt, ref.id, media) : await startFromWords('image', modelId, prompt, media);
      }
      history.track(job.id);
      stage?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    } catch (e) { err = errText(e); } finally { starting = false; }
  }
  /** Show a job from the history in the result area (the full job record, so progress, downloads and "use as reference" all work). */
  async function showJob(r: HistoryRow) {
    try { job = await get(`/api/media/jobs/${r.id}`); stage?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (e) { err = errText(e); }
  }
  function changed(j: any) { job = j; history.track(j.id); }
  const useAsRef = (a: any) => { if (a.kind !== 'video') { up?.cancel(); up = null; ref = a; } };

  // ---- reuse a previous job: its prompt and settings go back into the form --------------------------------------------------------------------------------------
  async function reuse(r: HistoryRow) {
    reuseNote = '';
    if (r.kind !== 'image') { if (onkind) onkind(r.kind, r); else reuseNote = 'That was a video. Open Videos to reuse it.'; return; }
    prompt = r.prompt ?? '';
    const have = opts?.models?.some((m: MediaModel) => m.id === r.model_id);
    if (r.preset) { iphone = true; pScenes = [...(r.preset.scenes ?? [])]; } else iphone = false;
    if (have) modelId = r.model_id;
    else reuseNote = `${r.model ?? 'The model used before'} is not available now, so the current model is kept.`;
    await tick();   // the model's own defaults are applied when it changes; the saved settings go over them
    const p = r.params ?? {};
    if (iphone && r.width && r.height) pSize = `${r.width}x${r.height}`;
    else if (r.width && r.height && (img?.sizes.sizes ?? []).some((s) => s.w === r.width && s.h === r.height)) choice.size = `${r.width}x${r.height}`;
    else if (r.width && r.height && free) choice.size = `${r.width}x${r.height}`;
    if (typeof p.negative_prompt === 'string' && img?.controls.negative_prompt) choice.negative = p.negative_prompt;
    if (p.seed != null && p.seed >= 0) choice.seed = String(p.seed);
    if (p.steps && img?.controls.steps) choice.steps = String(p.steps);
    if (p.guidance != null && img?.controls.guidance) choice.guidance = String(p.guidance);
    if (r.references?.length) reuseNote = (reuseNote ? reuseNote + ' ' : '') + 'The reference pictures are not re-attached; add them again if you need them.';
    promptBox?.focus({ preventScroll: false });
    promptBox?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
  $effect(() => { const r = reuseRow; if (r && opts) untrack(() => { reuse(r).then(() => onreused?.()); }); });

  // ---- the draft: what is being written survives switching models, leaving the page and a reload ----------------------------------------------------------
  onMount(() => { if (!hist) history.load(); history.start(); return () => { if (!hist) history.stop(); }; });
  let draftReady = $state(false);
  $effect(() => {
    if (draftReady || !opts || !cat || cat.error) return;
    const d = loadDraft(uid, 'image');
    untrack(() => {
      if (d && !reuseRow) {
        if (d.prompt && !prompt) prompt = d.prompt;
        if (d.negative && !choice.negative) choice.negative = d.negative;
        if (d.iphone) { iphone = true; pScenes = d.scenes ?? []; if (d.size) pSize = d.size; }
        if (d.model && opts.models.some((m: MediaModel) => m.id === d.model)) modelId = d.model;
      }
      draftReady = true;
    });
  });
  let draftTimer: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    const snap = { prompt, negative: choice.negative, model: modelId, iphone, scenes: [...pScenes], size: pSize };
    if (!draftReady) return;
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => saveDraft(uid, 'image', snap), 400);
    return () => clearTimeout(draftTimer);
  });
  const showSettings = $derived(!iphone && hasSettings(img, editParams));
</script>

{#if !op?.enabled}
  <div class="studio"><div class="notice warn" role="status"><div><strong>Images are not available to you.</strong> {op?.reason}</div></div></div>
{:else}
  <div class="studio" class:adv={advanced}>
    <form class="form" onsubmit={(e) => { e.preventDefault(); generate(); }} aria-label="Make a picture">
      <PromptComposer id="st" bind:value={prompt} bind:negative={choice.negative} bind:el={promptBox} showNegative={!iphone && !!img?.controls.negative_prompt} max={promptMax} onsubmit={generate}
        label={iphone ? 'Describe the photo' : 'What should the picture show?'}
        placeholder={iphone ? 'My friend laughing at a street market, late afternoon, a little motion blur' : 'A lighthouse on a cliff at dusk, long shadows, calm sea'} />

      <div class="field">
        <span class="label" id="st-model-l">Model</span>
        {#if cat?.error}<p class="err" role="alert">{cat.error}</p>
        {:else if !cat}<p class="muted small" role="status">Loading models…</p>
        {:else if !cat.models.length}<p class="muted small">No picture model is available to you.</p>
        {:else}<ModelChooser catalog={pickerCat} op="image" bind:value={() => chooserValue, choose} placement="down" label="Picture model" />{/if}
        {#if iphone && presetInfo}<span class="hint tiny">Runs on {model?.alias ?? 'the model of the chosen quality'}.</span>
        {:else if model?.description}<span class="hint tiny">{model.description}</span>{/if}
      </div>

      {#if iphone && presetInfo}
        <div class="field"><PresetOptions info={presetInfo} modelId={modelId} sizes={pSizes} bind:size={pSize} bind:scenes={pScenes} onpick={(id) => (modelId = id)} disabled={running} /></div>
      {:else if img?.sizes.follows_source}
        <p class="hint tiny">{model?.alias} works on a picture you give it and keeps that picture's shape.</p>
      {:else if shapes.length}
        <div class="field" data-testid="image-size">
          <span class="label" id="st-shape-l">Shape</span>
          <div class="seg" role="radiogroup" aria-labelledby="st-shape-l">
            {#each shapes as g (g.ratio)}
              <button type="button" role="radio" aria-checked={shapeOf?.ratio === g.ratio} class="s" class:on={shapeOf?.ratio === g.ratio} onclick={() => pickShape(g.ratio)}
                title={g.name ? `${g.name} (${g.ratio})` : g.ratio}>{g.ratio}</button>
            {/each}
          </div>
          {#if shapeOf && shapeOf.sizes.length > 1}
            <label class="sizepick"><span class="tiny muted">Size</span>
              <select class="input" bind:value={choice.size} aria-label="Size">{#each shapeOf.sizes as s (sizeKey(s))}<option value={sizeKey(s)}>{s.w} × {s.h}{s.tier === 'large' ? ' (larger)' : ''}</option>{/each}</select>
            </label>
          {:else if shapeOf}<span class="hint tiny" data-testid="image-size-note">{shapeOf.sizes[0].w} × {shapeOf.sizes[0].h}, the size {model?.alias} makes.</span>{/if}
        </div>
      {/if}

      {#if !iphone}
      <div class="field ref">
        <span class="label" id="st-ref-l">Reference picture {#if rules.needs}<span class="req">required</span>{:else if rules.accepts}<span class="muted">optional</span>{/if}</span>
        {#if rules.accepts || rules.needs || ref || up}
          {#if ref || up}
            <div class="refcard">
              <span class="rt">{#if ref}<MediaThumb id={ref.id} kind="image" name="Reference picture" ratio="1 / 1" />{:else if up?.local}<img src={up.local} alt="" />{/if}</span>
              <span class="rn">
                <strong>{ref?.name ?? up?.file.name}</strong>
                {#if refBusy}<span class="tiny muted" role="status">{up?.status === 'processing' ? 'Processing…' : `Uploading ${Math.round((up?.fraction ?? 0) * 100)}%`}</span>
                {:else if ref}<span class="tiny muted">The model changes or follows this picture.</span>{/if}
              </span>
              <button type="button" class="btn ghost sm" onclick={clearRef} aria-label="Remove the reference picture"><Icon name="x" size={14} /> Remove</button>
            </div>
          {:else}
            <div class="refadd">
              <button type="button" class="btn" disabled={!canUpload} title={canUpload ? '' : 'Uploads are turned off for you.'} onclick={() => fileInput?.click()}><Icon name="upload" size={15} /> Upload a picture</button>
              <button type="button" class="btn" disabled={!canUpload} onclick={() => (pickerOpen = true)}><Icon name="library" size={15} /> From Library</button>
            </div>
          {/if}
        {:else if model}<span class="hint tiny">{model.alias} works from words only.</span>{/if}
        <input bind:this={fileInput} type="file" accept="image/*" class="sr-only" tabindex="-1" aria-labelledby="st-ref-l" onchange={chooseFile} />
        {#if refNote}<p class="err small" role="alert">{refNote}</p>{/if}
      </div>
      {:else}
        <p class="hint tiny">iPhone Photo makes a new picture from words, so it does not use reference pictures. Choose another model to edit or follow a picture.</p>
      {/if}

      {#if showSettings}
        <details class="settings" open={advanced} data-testid="image-settings">
          <summary>Settings</summary>
          {#if free}
            <div class="two">
              <div class="field"><label for="st-w">Width</label><input id="st-w" class="input" inputmode="numeric" bind:value={freeW} onchange={setFree} /></div>
              <div class="field"><label for="st-h">Height</label><input id="st-h" class="input" inputmode="numeric" bind:value={freeH} onchange={setFree} /></div>
            </div>
            <span class="hint tiny">Between {free.lo} and {free.hi} pixels, in steps of {free.multiple}{free.max_pixels ? `, at most ${(free.max_pixels / 1e6).toFixed(1)} megapixels` : ''}.</span>
          {/if}
          <div class="two">
            <div class="field"><label for="st-seed">Seed</label><input id="st-seed" class="input" inputmode="numeric" placeholder="Random" bind:value={choice.seed} /></div>
            {#if img?.controls.speed}
              <div class="field"><label for="st-speed">Speed</label>
                <select id="st-speed" class="input" bind:value={choice.speed}><option value="">Model default</option><option value="fast">Fast</option><option value="quality">Quality</option></select></div>
            {/if}
            {#if img?.controls.steps && editParams && choice.speed !== 'fast'}
              <div class="field"><label for="st-steps">Steps</label><input id="st-steps" class="input" inputmode="numeric" min={img.controls.steps[0]} max={img.controls.steps[1]} bind:value={choice.steps} /></div>
            {/if}
          </div>
          {#if img?.controls.guidance}
            <div class="field"><label for="st-guid">Guidance</label>
              <input id="st-guid" class="input" type="number" step="0.1" min={img.controls.guidance[0]} max={img.controls.guidance[1]} placeholder="Model default" bind:value={choice.guidance} />
              <span class="hint tiny">How strongly the picture follows the words ({img.controls.guidance[0]} to {img.controls.guidance[1]}).</span></div>
          {/if}
          {#if img?.controls.schedulers.length}
            <div class="field"><label for="st-sched">Scheduler</label>
              <select id="st-sched" class="input" bind:value={choice.scheduler}><option value="">Model default</option>{#each img.controls.schedulers as s (s)}<option value={s}>{s}</option>{/each}</select></div>
          {/if}
        </details>
      {/if}

      <div class="go">
        <button type="submit" class="btn primary go-btn" disabled={!!why || running} aria-describedby="st-why" data-testid="generate">
          {#if running}{starting ? 'Sending…' : 'Working…'}{:else}Generate picture{/if}
        </button>
        <p id="st-why" class="tiny muted" role="status">{running ? 'The picture is being made. Cancel it from the result if you need to.' : why}</p>
      </div>
      {#if reuseNote}<div class="notice info" role="status"><div>{reuseNote}</div></div>{/if}
      {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
      {#if optsErr}<div class="notice bad" role="alert"><div>{optsErr}</div></div>{/if}
    </form>

    <section class="stage" bind:this={stage} aria-label="Result" aria-live="polite">
      {#if job}
        {#key job.id}<MediaCard {job} kind="image" large onchange={changed} onuse={useAsRef} />{/key}
      {:else}
        <div class="blank">
          <Icon name="image" size={28} />
          <p>Your picture appears here.</p>
          <p class="small muted">Describe it, pick a model and press Generate. The picture is exactly what the model makes; you can make it larger afterwards if you want.</p>
        </div>
      {/if}
    </section>
    <div class="histwrap"><GenerationHistory {history} onreuse={reuse} current={job?.id ?? null} onselect={showJob} /></div>
  </div>
  <MediaAssetPicker bind:open={pickerOpen} accept="image" title="Choose a reference picture" onpick={(a) => { up?.cancel(); up = null; ref = a[0]; }} />
{/if}

<style>
  .studio { display: grid; grid-template-columns: minmax(300px, 440px) minmax(0, 1fr); gap: 32px; padding: 20px 24px 40px; width: 100%; max-width: 1440px; margin: 0 auto; align-items: start; }
  .form { display: grid; gap: 4px; min-width: 0; }
  .form .field { margin-bottom: 14px; }
  .seg { display: inline-flex; flex-wrap: wrap; gap: 4px; padding: 3px; border: 1px solid var(--border); border-radius: var(--radius); width: fit-content; max-width: 100%; }
  .seg .s { all: unset; box-sizing: border-box; cursor: pointer; padding: 4px 12px; min-height: 28px; display: inline-flex; align-items: center; border-radius: calc(var(--radius) - 3px); font-size: 13px; }
  .seg .s:hover { background: var(--hover); }
  .seg .s.on { background: var(--bg-2); font-weight: 600; box-shadow: inset 0 0 0 1px var(--border-strong); }
  .seg .s:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .sizepick { display: flex; align-items: center; gap: 8px; margin-top: 8px; } .sizepick select { max-width: 220px; }
  .req { color: var(--danger); font-weight: 500; font-size: 12px; margin-left: 4px; } .ref .muted { font-weight: 400; font-size: 12px; margin-left: 4px; }
  .refadd { display: flex; gap: 8px; flex-wrap: wrap; }
  .refcard { display: grid; grid-template-columns: 64px minmax(0, 1fr) auto; gap: 12px; align-items: center; padding: 8px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg); }
  .rt { width: 64px; height: 64px; border-radius: var(--radius-sm); overflow: hidden; display: block; border: 1px solid var(--border); }
  .rt img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .rn { display: grid; gap: 2px; min-width: 0; } .rn strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
  details.settings { border: 1px solid var(--border); border-radius: var(--radius); padding: 8px 14px 0; margin: 0 0 14px; min-width: 0; }
  details.settings > summary { cursor: pointer; font-weight: 600; font-size: 13px; padding: 4px 0 10px; }
  .two { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .go { display: grid; gap: 8px; position: sticky; bottom: 0; background: var(--bg); padding: 8px 0 4px; }
  .go-btn { min-height: 44px; font-size: 15px; width: 100%; }
  .go p { margin: 0; min-height: 1.5em; }
  .stage { display: grid; gap: 20px; min-width: 0; align-content: start; }
  .blank { display: grid; place-content: center; justify-items: center; gap: 4px; text-align: center; min-height: 360px; border: 1px dashed var(--border-strong); border-radius: var(--radius-menu); color: var(--fg-muted); padding: 32px; }
  .blank p { margin: 0; max-width: 46ch; } .blank p:first-of-type { color: var(--fg); font-size: 16px; margin-top: 8px; }
  .histwrap { grid-column: 1 / -1; padding-top: 8px; border-top: 1px solid var(--border); }
  @media (max-width: 899px) {
    .studio { grid-template-columns: minmax(0, 1fr); gap: 20px; padding: 12px 16px 24px; }
    .blank { min-height: 220px; }
  }
  /* phone: every target is 44 px */
  @media (pointer: coarse), (max-width: 560px) {
    .seg .s { min-height: 44px; padding: 4px 14px; } .sizepick select.input, details.settings .input { min-height: 44px; } details.settings > summary { min-height: 44px; display: flex; align-items: center; padding-bottom: 0; }
  }
</style>
