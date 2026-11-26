<script lang="ts">
  // The Videos screen: describe a clip, choose a model, add pictures, videos or audio with their roles, choose the settings, add it to the queue.
  // Pictures have their own screen and pipeline (ImageStudio.svelte): nothing about pictures lives here, and nothing here applies to them.
  // Progress is whatever the engine reports (the queue follows each job); nothing is invented.
  // `advanced` opens the model's own controls (resolution, seed, steps, guidance, frame rate) for the Experimental version of the screen.
  import { onMount, tick, untrack } from 'svelte';
  import { get } from '$lib/api';
  import { app } from '$lib/session.svelte';
  import { loadCatalog, catalog } from '$lib/chat/store.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import ModelChooser from '$lib/components/chat/ModelChooser.svelte';
  import VideoSettings from '$lib/components/chat/VideoSettings.svelte';
  import VideoQueue from '$lib/components/media/VideoQueue.svelte';
  import FilmProductionCard from '$lib/components/media/FilmProductionCard.svelte';
  import { createFilmProduction, getFilmProduction, listFilmProductions, planFilm, type FilmPlan, type FilmProductionOut } from '$lib/editor/film';
  import MediaAssetPicker from '$lib/components/media/MediaAssetPicker.svelte';
  import MediaThumb from '$lib/components/media/MediaThumb.svelte';
  import MediaDropzone from '$lib/components/media/MediaDropzone.svelte';
  import AttachMenu from '$lib/components/media/AttachMenu.svelte';
  import PromptComposer from '$lib/components/media/PromptComposer.svelte';
  import GenerationHistory from '$lib/components/history/GenerationHistory.svelte';
  import { History } from '$lib/history/store.svelte';
  import type { HistoryRow } from '$lib/history/types';
  import { toast } from '$lib/toast.svelte';
  import { loadDraft, saveDraft } from '$lib/media/drafts';
  import { Upload, isAudio, isStudioFile, precheck } from '$lib/media/upload.svelte';
  import { handoff } from '$lib/media/handoff.svelte';
  import { type Asset } from '$lib/media/assets';
  import { MediaQueue, type QueueJob } from '$lib/media/queue.svelte';
  import { previewPromptOverrides } from '$lib/media/promptOverride';
  import { classifyVideoRoute, defaultVideoRole, rolesForKind, type MediaKind, type VideoRole } from '$lib/media/videoAttachments';
  import {
    buildVideoParams,
    compactVideoSummary,
    defaultVideoSettings,
    emptyOverrides,
    loadVideoSettings,
    overridesFor,
    reconcileForModel,
    saveVideoSettings,
    validateVideoSettings,
    type VideoModelOpt,
    type VideoSettingsState
  } from '$lib/media/videoSettings';
  import { blockReason, type Kind, type MediaModel } from '$lib/media/studio';

  let { advanced = false, history: hist, reuseRow = null, onreused, onkind }:
    { advanced?: boolean;
      /** the history shown under the form; the screen makes its own when it is not given one */
      history?: History;
      /** a job from the history whose prompt and settings should be put into the form */
      reuseRow?: HistoryRow | null; onreused?: () => void;
      /** the job to reuse is a picture: the hosting screen switches to it (without it a note says so) */
      onkind?: (k: Kind, r: HistoryRow) => void } = $props();
  // svelte-ignore state_referenced_locally
  const history = hist ?? new History();
  const kind: Kind = 'video';
  const isVideoQueue = true;
  const videoQueue = new MediaQueue({ kind: 'video' });
  const noun = 'video';
  const ui = $derived(app.me.ui);
  const op = $derived(ui.operations?.[kind]);
  const uid = $derived<string>(app.me.user.id);

  // ---- model ---------------------------------------------------------------------------------------------------------
  const cat = $derived(catalog(kind));
  let modelId = $state('');
  let opts = $state<any>(null), optsErr = $state('');
  $effect(() => { const k = kind; untrack(() => { loadCatalog(k); get(`/api/media/options?kind=${k}`).then((o) => (opts = o)).catch((e) => (optsErr = errText(e))); }); });
  $effect(() => {
    const c = cat; if (!c || c.error) return;
    if (!modelId || !c.models.some((m: any) => m.id === modelId)) modelId = c.default ?? c.models[0]?.id ?? '';
  });
  const model = $derived<MediaModel | undefined>(opts?.models?.find((m: MediaModel) => m.id === modelId));
  const vmax = $derived<number | null>(opts?.video_max_seconds ?? null);
  const pickerCat = $derived(cat);
  const chooserValue = $derived(modelId);
  function choose(v: string | undefined) { if (v) modelId = v; }

  // ---- the request -----------------------------------------------------------------------------------------------------
  let prompt = $state(''), negative = $state('');
  const promptMax = $derived<number>(opts?.prompt_max ?? 4000);

  // ---- start picture handed over from the Library ------------------------------------------------------------------------------------
  let ref = $state<Asset | null>(null), up = $state<Upload | null>(null), pickerOpen = $state(false);
  const maxMb = $derived<number>(ui.composer.media_upload_max_mb ?? 512);
  const canUpload = $derived(!!ui.composer.media_library);
  onMount(() => { const h = handoff[kind]; if (h) { ref = h; handoff[kind] = null; } });
  $effect(() => { if (multi && ref) untrack(() => { addAssets([ref!]); ref = null; }); });
  const refBusy = $derived(!!up && up.active);

  // ---- unified video attachments (minimal: no permanent boxes; compact chips with role dropdowns) ----
  type Item = { key: string; kind: MediaKind; role: VideoRole | null; asset?: Asset; up?: Upload; error?: string; name: string };
  const refCap = $derived<number>(kind === 'video' && !advanced ? Number(model?.ref_cap) || 0 : 0);
  const isH3Model = $derived(isVideoQueue && (Boolean((model as any)?.attachment_roles?.length) || model?.duration?.duration_alignment === 'h3_17k_plus_5' || refCap >= 2));
  const multi = $derived(isVideoQueue);
  let items = $state<Item[]>([]), picUse = $state<'frame' | 'refs'>('frame'), itemNote = $state('');
  let multiInput: HTMLInputElement | undefined = $state(), promptBox: HTMLTextAreaElement | undefined = $state(), seq = 0;
  let videoSettingsOpen = $state(false);
  const videoRoute = $derived(isVideoQueue ? classifyVideoRoute(items.filter((i) => !i.error).map((i) => ({ kind: i.kind, role: i.role }))) : null);
  const refMode = $derived(isVideoQueue ? videoRoute?.family === 'ref2va' : false);
  const itemsBusy = $derived(items.some((i) => i.up?.active));
  function addFiles(list: FileList | File[]) {
    itemNote = '';
    for (const f of list) {
      if (items.length >= 16) { itemNote = 'At most 16 attachments can be added to one clip.'; break; }
      if (!isStudioFile(f)) { itemNote = `${f.name} is not a supported image, video, or audio file.`; continue; }
      const why = precheck(f, maxMb); if (why) { itemNote = why; continue; }
      const mkind: MediaKind = isAudio(f) ? 'audio' : (f.type || '').startsWith('video/') || /\.(mp4|m4v|mov|webm|mkv|avi)$/i.test(f.name) ? 'video' : 'image';
      const role = defaultVideoRole(mkind, items.map((x) => ({ kind: x.kind, role: x.role })), isH3Model);
      const it: Item = { key: `i${++seq}`, kind: mkind, role, name: f.name, up: new Upload(f, false) };
      items.push(it);
      const live = items[items.length - 1];
      live.up!.start().then((a) => { if (a) { live.asset = a; live.name = a.name ?? live.name; live.up = undefined; } else if (live.up?.status === 'error') live.error = live.up.error; else items = items.filter((x) => x.key !== live.key); });
    }
  }
  function addAssets(list: Asset[]) {
    itemNote = '';
    for (const a of list) {
      if (!['image', 'video', 'audio'].includes(a.kind)) continue;
      if (items.length >= 16) { itemNote = 'At most 16 attachments can be added to one clip.'; break; }
      if (items.some((x) => x.asset?.id === a.id)) continue;
      const mkind = a.kind as MediaKind;
      const role = defaultVideoRole(mkind, items.map((x) => ({ kind: x.kind, role: x.role })), isH3Model);
      items.push({ key: `i${++seq}`, kind: mkind, role, asset: a, name: a.name ?? (mkind === 'audio' ? 'Audio' : mkind === 'video' ? 'Video' : 'Picture') });
    }
  }
  function chosenMany(e: Event) { const i = e.currentTarget as HTMLInputElement; if (i.files) addFiles([...i.files]); i.value = ''; }
  function removeItem(key: string) { const it = items.find((x) => x.key === key); it?.up?.cancel(); items = items.filter((x) => x.key !== key); itemNote = ''; }
  function setItemRole(key: string, role: string) {
    items = items.map((x) => (x.key === key ? { ...x, role: (role || null) as VideoRole | null } : x));
  }
  function moveItem(i: number, d: number) { const j = i + d; if (j < 0 || j >= items.length) return; const a = items.slice(); [a[i], a[j]] = [a[j], a[i]]; items = a; }
  /** Write <Picture N>, <Video N>, or <Audio N> into the description at the caret. */
  function tag(n: number, kindTag: 'Picture' | 'Video' | 'Audio' = 'Picture') {
    const a = promptBox?.selectionStart ?? prompt.length, b = promptBox?.selectionEnd ?? prompt.length, pre = prompt.slice(0, a), post = prompt.slice(b);
    const lead = pre && !/\s$/.test(pre) ? ' ' : '', tail = /^\s/.test(post) ? '' : ' ', t = `<${kindTag} ${n}>`;
    prompt = pre + lead + t + tail + post;
    const at = (pre + lead + t + tail).length;
    requestAnimationFrame(() => { promptBox?.focus(); promptBox?.setSelectionRange(at, at); });
  }
  const readyItems = $derived(items.filter((i) => i.asset && !i.error));
  const usable = $derived(readyItems.length);

  // ---- shared video settings (Phase 1 + Phase 2: identical model-aware settings across Chat, Experiments, and Video Studio) ----
  let videoSettings = $state<VideoSettingsState>(defaultVideoSettings(null));
  let videoSettingsLoaded = $state(false);
  let videoDurRaw = $state<string | null>(null);
  let lastReconciledVideoModel = '';
  $effect(() => {
    if (!isVideoQueue || !opts || !uid || videoSettingsLoaded) return;
    untrack(() => {
      videoSettings = loadVideoSettings(uid, opts.resolution);
      videoSettingsLoaded = true;
    });
  });
  $effect(() => {
    if (!isVideoQueue || !videoSettingsLoaded || !model) return;
    const mid = model.id;
    if (mid === lastReconciledVideoModel) return;
    lastReconciledVideoModel = mid;
    untrack(() => {
      videoSettings = reconcileForModel(videoSettings, model as unknown as VideoModelOpt, opts?.resolution ?? null, vmax);
      videoDurRaw = null;
    });
  });
  $effect(() => {
    if (!isVideoQueue || !videoSettingsLoaded || !uid) return;
    const snap = videoSettings;
    saveVideoSettings(uid, snap);
  });

  // ---- result / queue / long-form films -------------------------------------------------------------------------------------
  let starting = $state(false), err = $state('');
  let filmPlan = $state<FilmPlan | null>(null);
  let filmProductions = $state<FilmProductionOut[]>([]);
  let filmBusy = $state(false);
  const running = $derived(starting || filmBusy);

  async function loadFilms() {
    if (kind !== 'video') return;
    try {
      const res = await listFilmProductions();
      const base = res.productions ?? [];
      // Fetch node details for active/latest film so shot progress & actions stay live
      if (base.length) {
        const detailed = await Promise.all(
          base.slice(0, 4).map((f) => getFilmProduction(f.id).catch(() => f))
        );
        filmProductions = [...detailed, ...base.slice(4)];
      } else {
        filmProductions = [];
      }
    } catch {
      // ignore if library disabled
    }
  }

  onMount(() => {
    if (!hist) history.load();
    history.start();
    let filmTimer: ReturnType<typeof setInterval> | null = null;
    if (kind === 'video') {
      videoQueue.oncomplete = (j) => { history.track(j.id); };
      videoQueue.start();
      void loadFilms();
      filmTimer = setInterval(() => {
        if (filmProductions.some((f) => f.status === 'running' || f.status === 'assembling')) {
          void loadFilms();
        }
      }, 4000);
    }
    return () => {
      if (!hist) history.stop();
      if (kind === 'video') videoQueue.stop();
      if (filmTimer) clearInterval(filmTimer);
    };
  });

  const poLive = $derived(
    isVideoQueue && videoSettings.promptOverride && prompt.trim()
      ? previewPromptOverrides(prompt, {
          minSeconds: model?.duration?.min ?? 4,
          maxSeconds: model?.duration ? Math.min(model.duration.max, vmax ?? model.duration.max) : (vmax ?? 15),
          modelMax: model?.duration?.model_max ?? model?.duration?.max ?? 15,
          modelName: model?.alias ?? 'This model',
          allowFilm: true
        })
      : null
  );
  const clipMaxS = $derived(model?.duration ? Math.min(model.duration.max, vmax ?? model.duration.max) : (vmax ?? 15));
  const requestedFilmSeconds = $derived.by(() => {
    if (!isVideoQueue) return null;
    if (poLive?.mode === 'film' && poLive.overrides.seconds && poLive.overrides.seconds > clipMaxS) {
      return poLive.overrides.seconds;
    }
    if (videoSettings.seconds > clipMaxS && videoSettings.seconds <= 180) {
      return Math.round(videoSettings.seconds);
    }
    return null;
  });
  const videoCompactSummary = $derived(
    isVideoQueue && model ? compactVideoSummary(videoSettings, model as unknown as VideoModelOpt, poLive?.overrides ?? null) : ''
  );

  const videoSettingsErr = $derived(
    isVideoQueue && model
      ? (requestedFilmSeconds
          ? ''
          : validateVideoSettings(videoSettings, model as unknown as VideoModelOpt, opts?.resolution ?? null, {
              maxSeconds: vmax,
              editParams: !!ui.composer.edit_params,
              durationRaw: videoDurRaw
            })) || (poLive?.errors?.[0] ?? '') || (videoRoute?.problem ?? '')
      : ''
  );

  const why = $derived(
    (multi && itemsBusy ? 'Wait for the pictures to finish uploading.' : multi && items.some((i) => i.error) ? 'Remove the picture that did not upload.' : '') ||
      blockReason({ kind, model, prompt, hasRef: !refMode && items.length > 0, refBusy, secondsOver: false, noDuration: false, tooLong: prompt.length > promptMax }) ||
      videoSettingsErr
  );

  async function generate() {
    if (why || running) return;
    err = ''; starting = true;
    try {
      if (requestedFilmSeconds) {
        const effFps = poLive?.overrides.output_fps ?? videoSettings.outputFps ?? 24;
        const effRes = (poLive?.overrides.quality ?? videoSettings.quality ?? '768p') as '768p' | '1080p' | '2K';
        const effAspect = (poLive?.overrides.aspect ?? videoSettings.aspect ?? '16:9') as '16:9' | '9:16' | '1:1' | '4:3';
        const atts = readyItems.filter((i) => i.role).map((i) => ({ id: i.asset!.id, role: i.role! }));
        const planned = await planFilm({
          brief: prompt.trim(),
          target_duration_s: requestedFilmSeconds,
          aspect: effAspect,
          resolution: effRes,
          output_fps: effFps,
          speed_pref: 'fast',
          model_policy: model?.alias ? model.alias : 'auto',
          media_attachments: atts
        });
        filmPlan = planned.plan;
        toast(`Planned ${planned.plan.shots.length}-shot film (${planned.plan.planned_duration_s}s). Review or edit shots, then click Start Film Production.`, 'ok');
      } else {
        const vmedia = buildVideoParams(videoSettings, model as unknown as VideoModelOpt, opts?.resolution ?? null, {
          maxSeconds: vmax,
          editParams: !!ui.composer.edit_params
        });
        const body: Record<string, unknown> = {
          kind: 'video',
          model_id: modelId,
          prompt: prompt.trim(),
          save: true,
          origin: 'experiments',
          ...vmedia
        };
        if (readyItems.length) {
          body.media_attachments = readyItems
            .filter((i) => i.role)
            .map((i) => ({ id: i.asset!.id, role: i.role! }));
        } else if (ref) {
          body.source_id = ref.id;
        }
        const created = await videoQueue.enqueue(body);
        history.track(created.id);
        prompt = '';
        items = [];
        toast(created.queue_position ? `Added to queue (#${created.queue_position}). You can prepare the next video now.` : 'Video queued. You can prepare the next video now.', 'ok');
      }
    } catch (e) { err = errText(e); } finally { starting = false; }
  }
  async function startReviewedFilm(plan: FilmPlan) {
    if (filmBusy) return;
    filmBusy = true;
    err = '';
    try {
      const atts = readyItems.filter((i) => i.role).map((i) => ({ id: i.asset!.id, role: i.role! }));
      const created = await createFilmProduction({
        brief: prompt.trim() || plan.title,
        target_duration_s: plan.target_duration_s,
        aspect: plan.aspect,
        resolution: plan.resolution,
        output_fps: plan.output_fps ?? 24,
        speed_pref: plan.speed_pref || 'fast',
        model_policy: plan.model_policy || 'auto',
        media_attachments: atts,
        plan,
        auto_start: true
      });
      filmPlan = null;
      prompt = '';
      items = [];
      filmProductions = [created, ...filmProductions.filter((f) => f.id !== created.id)];
      toast(`Film "${created.title}" started (${created.shot_progress?.total_shots ?? plan.shots.length} shots).`, 'ok');
    } catch (e) {
      err = errText(e);
    } finally {
      filmBusy = false;
    }
  }

  /** Reuse a video queue item's prompt and settings back into the form so the user can tweak and enqueue another clip. */
  async function reuseQueueJob(q: QueueJob) {
    reuseNote = '';
    prompt = q.prompt ?? '';
    const have = opts?.models?.some((m: MediaModel) => m.id === q.model_id);
    if (have) modelId = q.model_id;
    else reuseNote = `${q.model ?? 'The model used before'} is not available now, so the current model is kept.`;
    await tick();
    const p = q.params ?? {};
    const curOv = { ...emptyOverrides(), ...overridesFor(videoSettings, modelId) };
    const next: VideoSettingsState = { ...videoSettings, byModel: { ...videoSettings.byModel } };
    if (p.res?.quality) next.quality = p.res.quality;
    if (p.res?.aspect) { next.aspect = p.res.aspect; next.aspectTouched = true; }
    next.enhance2k = Boolean(p.res?.enhance_2k ?? p.enhance_2k);
    const sSec = p.seconds ?? (p.frames && p.fps ? p.frames / p.fps : null);
    if (typeof sSec === 'number' && sSec > 0) { next.seconds = sSec; next.secsTouched = true; }
    next.seed = p.seed != null && p.seed >= 0 ? String(p.seed) : '';
    if (p.width && p.height && !p.res) curOv.resolution = `${p.width}x${p.height}`;
    else curOv.resolution = '';
    curOv.steps = p.steps != null ? String(p.steps) : '';
    curOv.speed = p.speed === 'fast' || p.speed === 'quality' ? p.speed : '';
    curOv.guidance = p.guidance != null ? String(p.guidance) : '';
    curOv.negative = typeof p.negative_prompt === 'string' ? p.negative_prompt : '';
    next.byModel[modelId] = curOv;
    videoSettings = reconcileForModel(next, model as unknown as VideoModelOpt, opts?.resolution ?? null, vmax);
    videoDurRaw = null;
    promptBox?.focus({ preventScroll: false });
    promptBox?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
  // ---- reuse a previous job: its prompt and settings go back into the form --------------------------------------------------------------------------------------
  let reuseNote = $state('');
  async function reuse(r: HistoryRow) {
    reuseNote = '';
    if (r.kind !== 'video') { if (onkind) onkind(r.kind, r); else reuseNote = 'That was a picture. Open Images to reuse it.'; return; }
    await reuseQueueJob({
      id: r.id, kind: 'video', status: r.status as any, display_status: (r.status === 'queued' ? 'pending' : r.status === 'running' ? 'generating' : r.status) as any,
      model_id: r.model_id, model: r.model, prompt: r.prompt ?? '', params: { ...(r.params ?? {}), ...(r.seconds ? { seconds: r.seconds } : {}), ...(r.width && r.height ? { width: r.width, height: r.height } : {}) },
      progress: null, progress_text: '', queue_position: null, queue_order: null, dispatched: true, can_cancel: false, can_retry: false, can_reorder: false,
      elapsed_s: 0, error: null, save: true, created_at: r.created_at, assets: []
    });
    if (r.references?.length) reuseNote = (reuseNote ? reuseNote + ' ' : '') + 'The reference pictures are not re-attached; add them again if you need them.';
  }
  $effect(() => { const r = reuseRow; if (r && opts) untrack(() => { reuse(r).then(() => onreused?.()); }); });

  // ---- the draft: what is being written survives switching models, leaving the page and a reload ----------------------------------------------------------
  let draftReady = $state(false);
  $effect(() => {
    if (draftReady || !opts || !cat || cat.error) return;
    const d = loadDraft(uid, kind);
    untrack(() => {
      if (d && !reuseRow) restore(d);
      draftReady = true;      // from here on every change is saved (text typed before the models arrived is kept, not replaced by the old draft)
    });
  });
  function restore(d: NonNullable<ReturnType<typeof loadDraft>>) {
    if (d.prompt && !prompt) prompt = d.prompt;
    if (d.negative && !negative) negative = d.negative;
    if (d.model && opts.models.some((m: MediaModel) => m.id === d.model)) modelId = d.model;
  }
  let draftTimer: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    const snap = { prompt, negative, model: modelId };
    if (!draftReady) return;
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => saveDraft(uid, kind, snap), 400);
    return () => clearTimeout(draftTimer);
  });
</script>

{#if !op?.enabled}
  <div class="studio"><div class="notice warn" role="status"><div><strong>Videos are not available to you.</strong> {op?.reason}</div></div></div>
{:else}
  <div class="studio" class:adv={advanced}>
    <form class="form" onsubmit={(e) => { e.preventDefault(); generate(); }} aria-label="Make a video">
        <MediaDropzone onfiles={addFiles} disabled={!canUpload} hint="Drop images, videos, or audio" sub="Assign each file a role (first frame, last frame, subject, style, motion, audio)">
          <div class="vcomp">
            {#if items.length}
              <div class="vchips" data-testid="video-attachment-chips">
                {#each items as it (it.key)}
                  <div class="vchip" class:bad={!!it.error} data-testid="mref">
                    <span class="vct">
                      {#if it.kind === 'audio'}
                        <span class="vcaud"><Icon name="audio" size={16} /></span>
                      {:else if it.asset}
                        <MediaThumb id={it.asset.id} kind={it.kind} name={it.name} ratio="1 / 1" badge={false} />
                      {:else if it.up?.local}
                        <img src={it.up.local} alt="" />
                      {:else}
                        <span class="vcaud"><Icon name={it.kind === 'video' ? 'video' : 'image'} size={16} /></span>
                      {/if}
                      {#if it.up?.active}<span class="mp tiny" role="status">{Math.round((it.up.fraction ?? 0) * 100)}%</span>{/if}
                      {#if it.error}<span class="mp bad tiny" role="alert">{it.error}</span>{/if}
                      <button type="button" class="vcrm" onclick={() => removeItem(it.key)} aria-label={`Remove ${it.name}`} title="Remove"><Icon name="x" size={11} /></button>
                    </span>
                    <select class="vcrole" aria-label={`Role for ${it.name}`} value={it.role ?? ''} onchange={(e) => setItemRole(it.key, e.currentTarget.value)} data-testid="chip-role-select">
                      {#each rolesForKind(it.kind, isH3Model) as r (r.id)}<option value={r.id}>{r.label}</option>{/each}
                    </select>
                  </div>
                {/each}
              </div>
              {#if videoRoute}
                <div class="vroute-row">
                  <span class="route-pill" class:bad={!!videoRoute.problem} data-testid="h3-route-badge">{videoRoute.label}</span>
                  {#if !videoRoute.problem && videoRoute.family === 'ref2va'}
                    <span class="chips" role="group" aria-label="Insert reference tag in prompt">
                      {#each Array.from({ length: videoRoute.pictureCount }, (_, k) => k + 1) as n (`p${n}`)}
                        <button type="button" class="chip" onclick={() => tag(n, 'Picture')}>&lt;Picture {n}&gt;</button>
                      {/each}
                      {#each Array.from({ length: videoRoute.videoCount }, (_, k) => k + 1) as n (`v${n}`)}
                        <button type="button" class="chip" onclick={() => tag(n, 'Video')}>&lt;Video {n}&gt;</button>
                      {/each}
                      {#each Array.from({ length: videoRoute.audioCount }, (_, k) => k + 1) as n (`a${n}`)}
                        <button type="button" class="chip" onclick={() => tag(n, 'Audio')}>&lt;Audio {n}&gt;</button>
                      {/each}
                    </span>
                  {/if}
                </div>
              {/if}
            {/if}

            <PromptComposer id="st" bind:value={prompt} bind:negative bind:el={promptBox} showNegative={false} max={promptMax} onsubmit={generate}
              label="What should happen in the video?"
              placeholder="A paper boat drifts down a rain-soaked street, the camera follows at water level" />

            <div class="vbar">
              <AttachMenu onupload={() => multiInput?.click()} onlibrary={() => (pickerOpen = true)} withLibrary={canUpload} />
              <input bind:this={multiInput} type="file" accept="image/*,video/*,audio/*" multiple class="sr-only" tabindex="-1" aria-label="Upload media attachments" onchange={chosenMany} />
              {#if model}
                <button
                  type="button"
                  class="vsum-btn"
                  class:on={videoSettingsOpen}
                  aria-expanded={videoSettingsOpen}
                  aria-controls="studio-video-settings"
                  data-testid="video-settings-toggle"
                  onclick={() => (videoSettingsOpen = !videoSettingsOpen)}
                >
                  <Icon name="sliders" size={14} />
                  <span data-testid="video-settings-summary">{videoCompactSummary || 'Settings'}</span>
                  {#if videoSettings.promptOverride && poLive && Object.keys(poLive.overrides).length}
                    <span class="po-dot" title="Prompt Override active">PO</span>
                  {/if}
                </button>
              {/if}
              <span class="vbar-sp"></span>
              {#if cat && !cat.error && cat.models.length}
                <ModelChooser catalog={pickerCat} op={kind} bind:value={() => chooserValue, choose} placement="down" label="Video model" />
              {/if}
            </div>
            {#if itemNote}<p class="err small" role="alert">{itemNote}</p>{/if}
            {#if videoRoute?.problem}<p class="err small" role="alert" data-testid="route-error">{videoRoute.problem}</p>{/if}
          </div>
        </MediaDropzone>

        {#if cat?.error}<p class="err" role="alert">{cat.error}</p>
        {:else if !cat}<p class="muted small" role="status">Loading models…</p>
        {:else if !cat.models.length}<p class="muted small">No {noun} model is available to you.</p>{/if}

        {#if videoSettingsOpen && model}
          <div class="field vset-wrap" id="studio-video-settings">
            <VideoSettings
              model={model as unknown as VideoModelOpt}
              resSpec={opts?.resolution ?? null}
              bind:value={videoSettings}
              bind:durationRaw={videoDurRaw}
              maxSeconds={vmax}
              allowFilm={true}
              promptText={prompt}
              editParams={!!ui.composer.edit_params}
              defaultAdvancedOpen={advanced}
            />
          </div>
        {/if}

      <div class="go">
        <button type="submit" class="btn primary go-btn" disabled={!!why || running} aria-describedby="st-why" data-testid="generate">
          {#if starting}{requestedFilmSeconds ? 'Planning film…' : 'Adding to queue…'}{:else if requestedFilmSeconds}Plan {requestedFilmSeconds}s Film{:else if videoQueue.hasLive}Add to queue ({videoQueue.counts.active + videoQueue.counts.pending} in queue){:else}Add to queue{/if}
        </button>
        <p id="st-why" class="tiny muted" role="status">
          {why || (videoQueue.hasLive ? 'You can keep adding videos to the queue while others are running.' : 'Each queued video keeps its own prompt, model, duration, steps, and 2K settings.')}
        </p>
      </div>
      {#if reuseNote}<div class="notice info" role="status"><div>{reuseNote}</div></div>{/if}
      {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
      {#if optsErr}<div class="notice bad" role="alert"><div>{optsErr}</div></div>{/if}
    </form>

    <section class="stage" aria-label="Video queue" aria-live="polite">
      <FilmProductionCard
        bind:draftPlan={filmPlan}
        productions={filmProductions}
        busy={filmBusy}
        onstartplan={startReviewedFilm}
        ondismissplan={() => (filmPlan = null)}
        onupdated={(f) => {
          filmProductions = [f, ...filmProductions.filter((x) => x.id !== f.id)];
        }}
      />
      <VideoQueue queue={videoQueue} onreuse={reuseQueueJob} />
    </section>
    <div class="histwrap"><GenerationHistory {history} onreuse={reuse} /></div>
  </div>
  <MediaAssetPicker bind:open={pickerOpen} accept="studio" title="Attach media from Library" onpick={(a) => addAssets(a)} />
{/if}

<style>
  .studio { display: grid; grid-template-columns: minmax(300px, 440px) minmax(0, 1fr); gap: 32px; padding: 20px 24px 40px; width: 100%; max-width: 1440px; margin: 0 auto; align-items: start; }
  .vcomp { display: grid; gap: 10px; padding: 12px 14px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg, var(--bg)); margin-bottom: 12px; }
  .vchips { display: flex; flex-wrap: wrap; gap: 8px; }
  .vchip { display: grid; gap: 4px; width: 92px; }
  .vct { position: relative; width: 92px; height: 72px; border-radius: 8px; overflow: hidden; border: 1px solid var(--border); background: var(--m-card); display: grid; place-items: center; }
  .vct img { width: 100%; height: 100%; object-fit: cover; }
  .vcaud { color: var(--accent, var(--fg-muted)); }
  .vcrm { all: unset; position: absolute; right: 3px; top: 3px; width: 20px; height: 20px; border-radius: 50%; background: rgba(14,15,16,.75); color: #fff; display: grid; place-items: center; cursor: pointer; }
  .vcrole { width: 100%; height: 24px; padding: 0 4px; font-size: 11px; border-radius: 6px; border: 1px solid var(--border); background: var(--bg-2); color: var(--fg); }
  .vroute-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  .route-pill { font-size: 11.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--bg-2); color: var(--fg); border: 1px solid var(--border); }
  .route-pill.bad { color: var(--danger); border-color: var(--danger); }
  .vbar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding-top: 2px; }
  .vbar-sp { flex: 1 1 auto; }
  .vsum-btn { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 6px; height: 30px; padding: 0 10px; border-radius: 999px; font-size: 12px; font-weight: 500; color: var(--fg-muted); cursor: pointer; border: 1px solid var(--border); background: var(--bg-2); white-space: nowrap; }
  .vsum-btn:hover, .vsum-btn.on { color: var(--fg); background: var(--hover); border-color: var(--border-strong); }
  .po-dot { font-size: 10px; font-weight: 700; padding: 0 5px; border-radius: 999px; background: color-mix(in srgb, var(--accent) 22%, transparent); color: var(--accent, var(--fg)); }
  .form { display: grid; gap: 4px; min-width: 0; }
  .form .field { margin-bottom: 14px; }
  .vset-wrap { padding: 12px 14px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg, var(--bg)); }
  .go { display: grid; gap: 8px; position: sticky; bottom: 0; background: var(--bg); padding: 8px 0 4px; }
  .go-btn { min-height: 44px; font-size: 15px; width: 100%; }
  .go p { margin: 0; min-height: 1.5em; }
  .stage { display: grid; gap: 20px; min-width: 0; align-content: start; }
  .histwrap { grid-column: 1 / -1; padding-top: 8px; border-top: 1px solid var(--border); }
  @media (max-width: 899px) {
    .studio { grid-template-columns: minmax(0, 1fr); gap: 20px; padding: 12px 16px 24px; }
  }
  .mp { position: absolute; inset: auto 0 0 0; padding: 12px 6px 4px; color: #fff; background: linear-gradient(to top, rgba(10,11,12,.8), transparent); } .mp.bad { background: rgba(120,28,28,.85); }
  .chips { display: flex; gap: 5px; flex-wrap: wrap; } .chip { all: unset; box-sizing: border-box; cursor: pointer; padding: 2px 10px; min-height: 26px; display: inline-flex; align-items: center; border-radius: 13px; border: 1px solid var(--border-strong); font-size: 12px; font-weight: 500; }
  .chip:hover { background: var(--hover); border-color: var(--m-ring); } .chip:focus-visible { outline: 2px solid var(--m-ring); outline-offset: 1px; }
</style>
