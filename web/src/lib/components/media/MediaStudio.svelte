<script lang="ts">
  // One screen for making a picture or a video: describe it, choose a model, optionally add a reference picture, press Generate.
  // The result is shown large beside the form. Progress is whatever the engine reports (MediaCard follows the job); nothing is invented.
  // `advanced` adds the model's own controls (size, seed, negative prompt, steps, frame rate) for the Experimental versions of both screens.
  import { onMount, tick, untrack } from 'svelte';
  import { get } from '$lib/api';
  import { app } from '$lib/session.svelte';
  import { loadCatalog, catalog } from '$lib/chat/store.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import ModelChooser from '$lib/components/chat/ModelChooser.svelte';
  import MediaCard from '$lib/components/chat/MediaCard.svelte';
  import VideoSettings from '$lib/components/chat/VideoSettings.svelte';
  import VideoQueue from '$lib/components/media/VideoQueue.svelte';
  import FilmProductionCard from '$lib/components/media/FilmProductionCard.svelte';
  import { createFilmProduction, getFilmProduction, listFilmProductions, planFilm, type FilmPlan, type FilmProductionOut } from '$lib/editor/film';
  import DurationControl from '$lib/components/media/DurationControl.svelte';
  import MediaAssetPicker from '$lib/components/media/MediaAssetPicker.svelte';
  import MediaThumb from '$lib/components/media/MediaThumb.svelte';
  import MediaDropzone from '$lib/components/media/MediaDropzone.svelte';
  import AttachMenu from '$lib/components/media/AttachMenu.svelte';
  import ResolutionPicker from '$lib/components/media/ResolutionPicker.svelte';
  import PromptComposer from '$lib/components/media/PromptComposer.svelte';
  import PresetOptions from '$lib/components/chat/PresetOptions.svelte';
  import GenerationHistory from '$lib/components/history/GenerationHistory.svelte';
  import { History } from '$lib/history/store.svelte';
  import type { HistoryRow } from '$lib/history/types';
  import { toast } from '$lib/toast.svelte';
  import { loadDraft, saveDraft } from '$lib/media/drafts';
  import { PRESET_KEY, portraitSizes, presetDefaultModel, tierOf, withPreset, type PresetInfo } from '$lib/media/preset';
  import { defaultRes, nearestAspect, planFor, resParams, type ResState } from '$lib/media/resolution';
  import { Upload, isAudio, isStudioFile, precheck } from '$lib/media/upload.svelte';
  import { planDuration } from '$lib/media/duration';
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
  import { blockReason, mediaParams, referenceRules, sizeChoices, startFromReference, startFromWords, type Kind, type MediaModel } from '$lib/media/studio';

  let { kind, advanced = false, history: hist, reuseRow = null, onreused, onkind }:
    { kind: Kind; advanced?: boolean;
      /** the history shown under the form; the screen makes its own when it is not given one */
      history?: History;
      /** a job from the history whose prompt and settings should be put into the form */
      reuseRow?: HistoryRow | null; onreused?: () => void;
      /** the job to reuse is the other kind of media: the hosting screen switches to it (without it a note says so) */
      onkind?: (k: Kind, r: HistoryRow) => void } = $props();
  // svelte-ignore state_referenced_locally
  const history = hist ?? new History();
  // svelte-ignore state_referenced_locally
  const isVideoQueue = $derived(kind === 'video');
  const videoQueue = new MediaQueue({ kind: 'video' });
  const noun = $derived(kind === 'image' ? 'picture' : 'video');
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
  const vmax = $derived<number | null>(kind === 'video' ? opts?.video_max_seconds ?? null : null);

  // ---- iPhone Photo: one more entry of the picture-model list. It runs the preset on the model of the chosen quality; the server builds the prompt and the 9:16 size ----
  let presetInfo = $state<PresetInfo | null>(null), iphone = $state(false), pScenes = $state<string[]>([]), pSize = $state('');
  onMount(() => { if (kind === 'image') get('/api/imajutsu/capabilities').then((c: any) => { presetInfo = c?.presets?.find((x: any) => x.id === 'iphone_photo') ?? null; }).catch(() => {}); });
  const pickerCat = $derived(kind === 'image' ? withPreset(cat, presetInfo, modelId) : cat);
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

  const rules = $derived(iphone ? { needs: false, accepts: false, known: true } : referenceRules(kind, model));

  // ---- the request -----------------------------------------------------------------------------------------------------
  let prompt = $state(''), size = $state(''), seed = $state(''), negative = $state(''), steps = $state(''), guidance = $state(''), secs = $state(0), fps = $state<number | null>(null);
  let lastModel = '', secsTouched = false;
  $effect(() => {
    const m = model; if (!m || m.id === lastModel) return;
    lastModel = m.id; const d = m.defaults ?? {};
    size = d.width && d.height ? `${d.width}x${d.height}` : '';
    steps = d.steps ? String(d.steps) : '';
    guidance = d.guidance ? String(d.guidance) : '';
    fps = null;
    secs = secsTouched && secs > 0 ? secs : (d.seconds ?? m.duration?.default ?? 0);
  });
  const sizes = $derived(sizeChoices(kind, model));
  // quality + aspect ratio (+ 2K): the same choice on every screen; the Experimental screens keep the model's own raw sizes instead
  let rs = $state<ResState>(defaultRes(null)), rsSet = false;
  $effect(() => { const r = opts?.resolution; if (r && !rsSet) { rsSet = true; rs = defaultRes(r); } });
  // a picture to edit or animate sets the starting shape to its own (until the person chooses another), so nothing is trimmed or extended by surprise
  let aspectTouched = false;
  $effect(() => { const a = !refMode ? nearestAspect(ref?.width ?? (multi ? readyItems[0]?.asset?.width : undefined), ref?.height ?? (multi ? readyItems[0]?.asset?.height : undefined)) : null; if (a && !aspectTouched) rs.aspect = a; else if (refMode && !aspectTouched && opts?.resolution) rs.aspect = defaultRes(opts.resolution).aspect; });
  const useRes = $derived(!advanced && !iphone && !!opts?.resolution && !!model?.resolution);
  const rplan = $derived(useRes ? planFor(model?.resolution, rs) : undefined);
  const dplan = $derived(kind === 'video' && model?.duration ? planDuration(secs, model.duration, { fps, maxSeconds: vmax }) : null);
  const promptMax = $derived<number>(opts?.prompt_max ?? 4000);

  // ---- reference picture ------------------------------------------------------------------------------------------------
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
  let job = $state<any>(null), starting = $state(false), err = $state('');
  let filmPlan = $state<FilmPlan | null>(null);
  let filmProductions = $state<FilmProductionOut[]>([]);
  let filmBusy = $state(false);
  let stage: HTMLElement | undefined = $state();
  const running = $derived(isVideoQueue ? (starting || filmBusy) : (starting || (!!job && (job.status === 'queued' || job.status === 'running'))));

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
    isVideoQueue
      ? (multi && itemsBusy
          ? 'Wait for the pictures to finish uploading.'
          : multi && items.some((i) => i.error)
            ? 'Remove the picture that did not upload.'
            : '') ||
        blockReason({
          kind,
          model,
          prompt,
          hasRef: multi ? (!refMode && items.length > 0) : (!!ref || refBusy),
          refBusy,
          secondsOver: false,
          noDuration: false,
          tooLong: prompt.length > promptMax
        }) ||
        videoSettingsErr
      : (iphoneNoText ? `${model?.alias ?? 'This model'} cannot make a new picture from words. Choose another quality for iPhone Photo.` : (multi && itemsBusy ? 'Wait for the pictures to finish uploading.' : multi && items.some((i) => i.error) ? 'Remove the picture that did not upload.' : '') || blockReason({ kind, model, prompt, hasRef: multi ? (!refMode && items.length > 0) : (!!ref || refBusy), refBusy, secondsOver: !!vmax && !!dplan && dplan.seconds > vmax + 1e-9,
          noDuration: kind === 'video' && !!model?.duration && !dplan, tooLong: prompt.length > promptMax }) || (rplan && !rplan.supported ? rplan.reason ?? 'This model cannot make that shape.' : ''))
  );

  async function generate() {
    if (why || running) return;
    err = ''; starting = true;
    try {
      if (isVideoQueue && requestedFilmSeconds) {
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
      } else if (isVideoQueue) {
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
      } else {
        const media = mediaParams({ kind, size: advanced ? size : '', seed: advanced ? seed : '', negative, steps: advanced ? steps : '', guidance: advanced ? guidance : '',
          seconds: dplan?.seconds ?? null, fps: advanced ? fps : null, model, editParams: !!ui.composer.edit_params });
        if (useRes) Object.assign(media, resParams(rs));
        if (iphone) {
          const [w, h] = pSize.split('x').map(Number);
          job = await startFromWords(kind, modelId, prompt, { ...(seed.trim() !== '' && advanced ? { seed: Number(seed) } : {}), width: w, height: h, preset: 'iphone_photo', scenes: pScenes });
        } else if (multi && refMode) job = await startFromWords(kind, modelId, prompt, { ...media, references: readyItems.slice(0, usable).map((i) => i.asset!.id) });
        else if (multi && readyItems.length === 1) job = await startFromReference(uid, kind, modelId, prompt, readyItems[0].asset!.id, media);
        else job = ref ? await startFromReference(uid, kind, modelId, prompt, ref.id, media) : await startFromWords(kind, modelId, prompt, media);
        history.track(job.id);
        stage?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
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
  /** Show a job from the history in the result area (the full job record, so progress, downloads and "use as reference" all work). */
  async function showJob(r: HistoryRow) {
    try { job = await get(`/api/media/jobs/${r.id}`); stage?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (e) { err = errText(e); }
  }
  function changed(j: any) { job = j; history.track(j.id); }
  function onKey(e: KeyboardEvent) { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); generate(); } }
  // ---- reuse a previous job: its prompt and settings go back into the form --------------------------------------------------------------------------------------
  let reuseNote = $state('');
  async function reuse(r: HistoryRow) {
    reuseNote = '';
    if (r.kind !== kind) { if (onkind) onkind(r.kind, r); else reuseNote = `That was ${r.kind === 'image' ? 'a picture' : 'a video'}. Open ${r.kind === 'image' ? 'Images' : 'Videos'} to reuse it.`; return; }
    if (kind === 'video') {
      await reuseQueueJob({
        id: r.id, kind: 'video', status: r.status as any, display_status: (r.status === 'queued' ? 'pending' : r.status === 'running' ? 'generating' : r.status) as any,
        model_id: r.model_id, model: r.model, prompt: r.prompt ?? '', params: { ...(r.params ?? {}), ...(r.seconds ? { seconds: r.seconds } : {}), ...(r.width && r.height ? { width: r.width, height: r.height } : {}) },
        progress: null, progress_text: '', queue_position: null, queue_order: null, dispatched: true, can_cancel: false, can_retry: false, can_reorder: false,
        elapsed_s: 0, error: null, save: true, created_at: r.created_at, assets: []
      });
      if (r.references?.length) reuseNote = (reuseNote ? reuseNote + ' ' : '') + 'The reference pictures are not re-attached; add them again if you need them.';
      return;
    }
    prompt = r.prompt ?? ''; negative = r.params?.negative_prompt ?? '';
    const have = opts?.models?.some((m: MediaModel) => m.id === r.model_id);
    if (r.preset) { iphone = true; pScenes = [...(r.preset.scenes ?? [])]; }
    else iphone = false;
    if (have) modelId = r.model_id;
    else reuseNote = `${r.model ?? 'The model used before'} is not available now, so the current model is kept.`;
    await tick();   // the model's own defaults are applied when it changes; the saved settings go over them
    const p = r.params ?? {};
    if (iphone && r.width && r.height) pSize = `${r.width}x${r.height}`;
    else if (!advanced && useRes) { const a = nearestAspect(r.width ?? undefined, r.height ?? undefined); if (a) { rs.aspect = a; aspectTouched = true; } }
    if (r.width && r.height && sizes.some((s) => s.v === `${r.width}x${r.height}`)) size = `${r.width}x${r.height}`;
    if (p.seed != null) seed = String(p.seed);
    if (p.steps) steps = String(p.steps);
    if (r.references?.length) reuseNote = (reuseNote ? reuseNote + ' ' : '') + 'The reference pictures are not re-attached; add them again if you need them.';
    promptBox?.focus({ preventScroll: false });
    promptBox?.scrollIntoView({ block: 'center', behavior: 'smooth' });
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
    {
      if (d.prompt && !prompt) prompt = d.prompt;
      if (d.negative && !negative) negative = d.negative;
      if (d.iphone) { iphone = true; pScenes = d.scenes ?? []; if (d.size) pSize = d.size; }
      if (d.model && opts?.models.some((m: MediaModel) => m.id === d.model)) modelId = d.model;
    }
  }
  let draftTimer: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    const snap = { prompt, negative, model: modelId, iphone, scenes: [...pScenes], size: pSize };
    if (!draftReady) return;
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => saveDraft(uid, kind, snap), 400);
    return () => clearTimeout(draftTimer);
  });
  const useAsRef = (a: any) => { if (kind === 'image' && a.kind !== 'video') { up?.cancel(); up = null; ref = a; } };
</script>

{#if !op?.enabled}
  <div class="studio"><div class="notice warn" role="status"><div><strong>{kind === 'image' ? 'Images are' : 'Videos are'} not available to you.</strong> {op?.reason}</div></div></div>
{:else}
  <div class="studio" class:adv={advanced}>
    <form class="form" onsubmit={(e) => { e.preventDefault(); generate(); }} aria-label={kind === 'image' ? 'Make a picture' : 'Make a video'}>
      {#if isVideoQueue}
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
      {:else}
      <PromptComposer id="st" bind:value={prompt} bind:negative bind:el={promptBox} showNegative={!isVideoQueue && !!model?.negative_prompt && !iphone} max={promptMax} onsubmit={generate}
        label={kind === 'image' ? (iphone ? 'Describe the photo' : 'What should the picture show?') : 'What should happen in the video?'}
        placeholder={iphone ? 'My friend laughing at a street market, late afternoon, a little motion blur' : kind === 'image' ? 'A lighthouse on a cliff at dusk, long shadows, calm sea' : 'A paper boat drifts down a rain-soaked street, the camera follows at water level'} />

      <div class="field">
        <span class="label" id="st-model-l">Model</span>
        {#if cat?.error}<p class="err" role="alert">{cat.error}</p>
        {:else if !cat}<p class="muted small" role="status">Loading models…</p>
        {:else if !cat.models.length}<p class="muted small">No {noun} model is available to you.</p>
        {:else}<ModelChooser catalog={pickerCat} op={kind} bind:value={() => chooserValue, choose} placement="down" label={kind === 'image' ? 'Picture model' : 'Video model'} />{/if}
        {#if iphone && presetInfo}<span class="hint tiny">Runs on {model?.alias ?? 'the model of the chosen quality'}.</span>
        {:else if model?.description}<span class="hint tiny">{model.description}</span>{/if}
      </div>

      {#if iphone && presetInfo}
        <div class="field"><PresetOptions info={presetInfo} modelId={modelId} sizes={pSizes} bind:size={pSize} bind:scenes={pScenes} onpick={(id) => (modelId = id)} disabled={running} /></div>
      {:else if useRes && opts?.resolution}
        <div class="field"><ResolutionPicker spec={opts.resolution} res={model?.resolution} bind:value={rs} id="st-res" onuser={(w) => { if (w === 'aspect') aspectTouched = true; }} /></div>
      {:else if kind === 'image' && sizes.length}
        <div class="field">
          <label for="st-size">Shape</label>
          <select id="st-size" class="input" bind:value={size}>{#each sizes as s (s.v)}<option value={s.v}>{s.label}</option>{/each}</select>
        </div>
      {/if}

      {#if iphone}
        <p class="hint tiny">iPhone Photo makes a new picture from words, so it does not use reference pictures. Choose another model to edit or follow a picture.</p>
      {:else}
      <div class="field ref">
        <span class="label" id="st-ref-l">Reference picture {#if rules.needs}<span class="req">required</span>{:else}<span class="muted">optional</span>{/if}</span>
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
        <input bind:this={fileInput} type="file" accept="image/*" class="sr-only" tabindex="-1" aria-labelledby="st-ref-l" onchange={chooseFile} />
        {#if refNote}<p class="err small" role="alert">{refNote}</p>{/if}
        {#if !ref && !up && !rules.needs && model && !rules.accepts}<span class="hint tiny">{model.alias} works from words only.</span>{/if}
      </div>
      {/if}
      {/if}

      {#if advanced && !isVideoQueue}
        <fieldset class="adv-set">
          <legend>Model controls</legend>
          {#if kind === 'video' && sizes.length}
            <div class="field"><label for="st-res">Resolution</label>
              <select id="st-res" class="input" bind:value={size}>{#each sizes as s (s.v)}<option value={s.v}>{s.label}</option>{/each}</select></div>
          {/if}
          {#if kind === 'image' && !sizes.length}<p class="hint tiny">This model publishes no size range.</p>{/if}
          <div class="two">
            <div class="field"><label for="st-seed">Seed</label><input id="st-seed" class="input" inputmode="numeric" placeholder="Random" bind:value={seed} /></div>
            {#if ui.composer.edit_params}<div class="field"><label for="st-steps">Steps</label><input id="st-steps" class="input" inputmode="numeric" bind:value={steps} /></div>{/if}
          </div>
          {#if model?.limits?.guidance}
            <div class="field"><label for="st-guid">Guidance</label><input id="st-guid" class="input" type="number" step="0.1" min={model.limits.guidance[0]} max={model.limits.guidance[1]} placeholder="Model default" bind:value={guidance} />
              <span class="hint tiny">How strongly the clip follows the words ({model.limits.guidance[0]} to {model.limits.guidance[1]}).</span></div>
          {/if}
          {#if kind === 'video' && model?.duration?.fps_configurable}
            <div class="field"><label for="st-fps">Frame rate</label>
              <input id="st-fps" class="input" type="number" min={model.duration.fps_range[0]} max={model.duration.fps_range[1]} placeholder={`${model.duration.fps} (the model's own)`} value={fps ?? ''}
                oninput={(e) => { const n = Number(e.currentTarget.value); fps = Number.isFinite(n) && n > 0 ? n : null; }} />
              <span class="hint tiny">Changing the frame rate changes which lengths this model can make.</span></div>
          {/if}
        </fieldset>
      {/if}

      <div class="go">
        <button type="submit" class="btn primary go-btn" disabled={!!why || running} aria-describedby="st-why" data-testid="generate">
          {#if isVideoQueue}
            {#if starting}{requestedFilmSeconds ? 'Planning film…' : 'Adding to queue…'}{:else if requestedFilmSeconds}Plan {requestedFilmSeconds}s Film{:else if videoQueue.hasLive}Add to queue ({videoQueue.counts.active + videoQueue.counts.pending} in queue){:else}Add to queue{/if}
          {:else}
            {#if running}{starting ? 'Sending…' : 'Working…'}{:else}Generate {noun}{/if}
          {/if}
        </button>
        <p id="st-why" class="tiny muted" role="status">
          {#if isVideoQueue}
            {why || (videoQueue.hasLive ? 'You can keep adding videos to the queue while others are running.' : 'Each queued video keeps its own prompt, model, duration, steps, and 2K settings.')}
          {:else}
            {running ? `The ${noun} is being made. Cancel it from the result if you need to.` : why}
          {/if}
        </p>
      </div>
      {#if reuseNote}<div class="notice info" role="status"><div>{reuseNote}</div></div>{/if}
      {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
      {#if optsErr}<div class="notice bad" role="alert"><div>{optsErr}</div></div>{/if}
    </form>

    <section class="stage" bind:this={stage} aria-label={isVideoQueue ? 'Video queue' : 'Result'} aria-live="polite">
      {#if isVideoQueue}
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
      {:else if job}
        {#key job.id}<MediaCard {job} {kind} large onchange={changed} onuse={kind === 'image' ? useAsRef : undefined} />{/key}
      {:else}
        <div class="blank">
          <Icon name={kind} size={28} />
          <p>{kind === 'image' ? 'Your picture appears here.' : 'Your video appears here.'}</p>
          <p class="small muted">{kind === 'image' ? 'Describe it, pick a model and press Generate. The engine reports its own progress while it works.' : 'Describe the clip and choose how long it should be. A video can take several minutes; the engine reports its own progress.'}</p>
        </div>
      {/if}

    </section>
    <div class="histwrap"><GenerationHistory {history} onreuse={reuse} current={job?.id ?? null} onselect={showJob} /></div>
  </div>
  <MediaAssetPicker bind:open={pickerOpen} accept={isVideoQueue ? 'studio' : 'image'} title={isVideoQueue ? 'Attach media from Library' : 'Choose a reference picture'} onpick={(a) => { if (isVideoQueue) { addAssets(a); return; } up?.cancel(); up = null; ref = a[0]; }} />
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
  .req { color: var(--danger); font-weight: 500; font-size: 12px; margin-left: 4px; } .ref .muted { font-weight: 400; font-size: 12px; margin-left: 4px; }
  .refadd { display: flex; gap: 8px; flex-wrap: wrap; }
  .refcard { display: grid; grid-template-columns: 64px minmax(0, 1fr) auto; gap: 12px; align-items: center; padding: 8px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg); }
  .rt { width: 64px; height: 64px; border-radius: var(--radius-sm); overflow: hidden; display: block; border: 1px solid var(--border); }
  .rt img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .rn { display: grid; gap: 2px; min-width: 0; } .rn strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
  fieldset.adv-set { border: 1px solid var(--border); border-radius: var(--radius); padding: 12px 14px 0; margin: 0 0 14px; min-width: 0; }
  fieldset.adv-set legend { font-weight: 600; font-size: 13px; padding: 0 6px; }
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
  .mp { position: absolute; inset: auto 0 0 0; padding: 12px 6px 4px; color: #fff; background: linear-gradient(to top, rgba(10,11,12,.8), transparent); } .mp.bad { background: rgba(120,28,28,.85); }
  .chips { display: flex; gap: 5px; flex-wrap: wrap; } .chip { all: unset; box-sizing: border-box; cursor: pointer; padding: 2px 10px; min-height: 26px; display: inline-flex; align-items: center; border-radius: 13px; border: 1px solid var(--border-strong); font-size: 12px; font-weight: 500; }
  .chip:hover { background: var(--hover); border-color: var(--m-ring); } .chip:focus-visible { outline: 2px solid var(--m-ring); outline-offset: 1px; }
</style>
