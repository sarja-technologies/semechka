<script lang="ts">
  // The one place a turn starts: write, attach, choose what to make (reply, picture, video) and with which model.
  // Everything offered here is what /api/me says this person may do; the server checks each request again.
  import { tick, untrack } from 'svelte';
  import { app } from '$lib/session.svelte';
  import { get, del, qs, ApiError } from '$lib/api';
  import { loadCatalog, catalog, type Operation } from '$lib/chat/store.svelte';
  import { errText, type Thread, type Turn, type Attachment } from '$lib/chat/thread.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import ContextBar from '$lib/components/ContextBar.svelte';
  import ModelChooser from './ModelChooser.svelte';
  import WebSearchControl from './WebSearchControl.svelte';
  import { webFor } from '$lib/chat/websearch.svelte';
  import ProfileForm from './ProfileForm.svelte';
  import VideoSettings from './VideoSettings.svelte';
  import MediaDropzone from '$lib/components/media/MediaDropzone.svelte';
  import MediaAttachmentTray from '$lib/components/media/MediaAttachmentTray.svelte';
  import MediaAssetPicker from '$lib/components/media/MediaAssetPicker.svelte';
  import AttachMenu from '$lib/components/media/AttachMenu.svelte';
  import PresetOptions from './PresetOptions.svelte';
  import ResolutionPicker from '$lib/components/media/ResolutionPicker.svelte';
  import { defaultRes, nearestAspect, planFor, resParams, type ResState } from '$lib/media/resolution';
  import { buildVideoParams, compactVideoSummary, loadVideoSettings, reconcileForModel, saveVideoSettings, validateVideoSettings, type VideoSettingsState } from '$lib/media/videoSettings';
  import { previewPromptOverrides } from '$lib/media/promptOverride';
  import { classifyVideoRoute, defaultVideoRole, rolesForKind, type VideoRole } from '$lib/media/videoAttachments';
  import { PRESET_KEY, portraitSizes, tierOf, withPreset, type PresetInfo } from '$lib/media/preset';
  import { trayFor, type AddContext } from '$lib/media/tray.svelte';
  import { autoAssign, currentOperation, evaluate, opLabel, plainSlots, profileSlots, type Slot } from '$lib/media/roles';
  import { isLibraryId, type Asset } from '$lib/media/assets';

  let { thread, workspace, assistantId = $bindable(null), collectionIds = $bindable([]), onsend, onstop, onctx, onprotect }:
    { thread: Thread; workspace: 'chat' | 'code'; assistantId: string | null; collectionIds: string[]; onsend: (t: Turn) => void; onstop: () => void;
      onctx: () => void; onprotect: () => void } = $props();

  const ui = $derived(app.me.ui);
  const flags = $derived(ui.ui ?? {});
  type Op = 'text' | 'image' | 'video';
  let op = $state<Op>('text');
  const textOp = $derived<Operation>(workspace === 'code' ? 'code' : 'text');
  const ops = $derived<{ id: Op; label: string; icon: string }[]>([
    { id: 'text' as Op, label: workspace === 'code' ? 'Code' : 'Text', icon: workspace === 'code' ? 'code' : 'chat' },
    ...(workspace === 'chat' && ui.operations?.image?.enabled ? [{ id: 'image' as Op, label: 'Picture', icon: 'image' }] : []),
    ...(workspace === 'chat' && ui.operations?.video?.enabled ? [{ id: 'video' as Op, label: 'Video', icon: 'video' }] : [])
  ]);
  const showOps = $derived(flags.mode_selector !== false && ops.length > 1);
  $effect(() => { if (!ops.some((o) => o.id === op)) op = 'text'; });

  const catOp = $derived<Operation>(op === 'text' ? textOp : op);
  const cat = $derived(catalog(catOp));
  let chosen = $state<Record<string, string>>({});
  const wanted: Record<string, string> = {};
  $effect(() => { const o = catOp; untrack(() => loadCatalog(o)); });
  // fall back to the administrator's default (or the first allowed model) whenever the current choice is not offered
  $effect(() => {
    const c = cat; if (!c || c.error) return;
    const cur = untrack(() => chosen[catOp]);
    const want = wanted[catOp];  // the model of a saved draft wins over the default, once
    if (want && c.models.some((m: any) => m.id === want)) { chosen[catOp] = want; delete wanted[catOp]; return; }
    if (!cur || !c.models.some((m: any) => m.id === cur)) chosen[catOp] = c.default ?? c.models[0]?.id ?? '';
  });
  const modelId = $derived(chosen[catOp] ?? '');
  const model = $derived(cat?.models?.find((m: any) => m.id === modelId));

  /** A deep link may open the composer ready to make a picture or a video. */
  export function setOp(o: string) { if (ops.some((x) => x.id === o)) op = o as Op; }
  /** Called by the page: a conversation remembers its model; a deep link may ask for one. */
  export function prefer(id: string | null | undefined, o: Operation = textOp) {
    if (!id) return;
    loadCatalog(o).then((c) => { if (c?.models?.some((m: any) => m.id === id)) chosen[o] = id; });
  }

  // ---- text ---------------------------------------------------------------------------------------------------
  let text = $state(''), box: HTMLTextAreaElement | undefined = $state();
  export function focus() { box?.focus(); }
  export function setText(t: string) { text = t; autosize(); focus(); }
  function autosize() { tick().then(() => { if (!box) return; box.style.height = 'auto'; box.style.height = Math.min(box.scrollHeight, 240) + 'px'; }); }

  // ---- attachments --------------------------------------------------------------------------------------------
  // The tray (lib/media/tray.svelte.ts) holds what is attached; it outlives this component, so attachments and running uploads survive moving
  // to another page and back. Everything below only decides which part each file plays for the chosen operation.
  const canAttach = $derived(!!ui.composer.attachments);
  const canMedia = $derived(!!ui.composer.media_library);
  const maxMb = $derived<number>(ui.composer.media_upload_max_mb ?? 512);
  const tray = $derived(trayFor(`${workspace}:${thread.id ?? 'new'}`, app.me.user.id));
  const hasImage = $derived(tray.ready.some((i) => i.kind === 'image'));
  let attNote = $state(''), pickerOpen = $state(false), replacing = $state<string | null>(null), fileInput: HTMLInputElement | undefined = $state();
  const cx = $derived<AddContext>({
    maxMb, ephemeral: thread.ephemeral, media: canMedia, legacy: canAttach ? (f: File) => thread.attach(f) : undefined, limit: 12,
    // a no-save conversation reads its pictures from memory the older way
    legacyImages: thread.ephemeral && op === 'text', slots: () => slots,
    // reference-to-video takes a fixed number of pictures: one more is refused when it is added, with the reason, not attached and ignored
    get imageLimit() { return refCap >= 2 ? refCap : undefined; },
    get imageLimitNote() { return `${alias} takes at most ${refCap} reference pictures.`; }
  });

  export function addFiles(list: FileList | File[]) {
    attNote = '';
    if (!canAttach && !canMedia) { attNote = 'Attachments are turned off for you.'; return; }
    const refused = tray.addFiles([...list], cx);
    if (refused.length) attNote = refused[0] + (refused.length > 1 ? ` (+${refused.length - 1} more)` : '');
  }
  /** A picture or video from the Library, or a picture generated earlier, joins the message. */
  export function addAsset(a: Asset) {
    if (op === 'text' && a.kind === 'video' && ops.some((o) => o.id === 'video')) op = 'video';
    tray.addAsset(a, slots);
    focus();
  }
  /** A picture or video generated (or edited) earlier becomes the source for an edit, an animation or an editing operation. */
  export function useSource(a: any) {
    const video = a.kind === 'video' || a.mime?.startsWith('video/');
    const asset = { origin: 'generated', name: video ? 'Generated video' : 'Generated picture', ...a, kind: video ? 'video' : 'image' } as Asset;
    if (!video) for (const it of [...tray.items]) if (it.role === 'source' && it.roleAuto) tray.remove(it.key);
    tray.addAsset(asset, slots);
    if (video && ops.some((o) => o.id === 'video')) op = 'video';
    else if (!video && op === 'text' && ops.some((o) => o.id === 'image')) op = 'image';
    focus();
  }
  function pick(e: Event) {
    const inp = e.currentTarget as HTMLInputElement;
    if (!inp.files?.length) return;
    if (replacing) { const k = replacing; replacing = null; const r = tray.replaceWithFile(k, inp.files[0], cx); if (r.length) attNote = r[0]; }
    else addFiles(inp.files);
    inp.value = '';
  }
  function replace(key: string) { replacing = key; fileInput?.click(); }
  function choose() { replacing = null; fileInput?.click(); }
  /** The add card of one slot: the file picker offers only that kind of file. */
  function chooseFor(sl: Slot) {
    replacing = null;
    if (!fileInput) return;
    const was = fileInput.accept;
    fileInput.accept = `${sl.kind}/*`;
    fileInput.click();
    setTimeout(() => { if (fileInput) fileInput.accept = was; }, 1000);
  }

  // ---- picture and video settings (from the engine's limits for the chosen model) ------------------------------
  const mediaOpts = $state<Record<string, any>>({});
  let mediaErr = $state(''), setOpen = $state(false);
  let mp = $state<{ size: string; seed: string; negative: string; steps: string | number }>({ size: '', seed: '', negative: '', steps: '' });
  $effect(() => {
    if (op === 'text' || mediaOpts[op]) return;
    const k = op;
    get(`/api/media/options${qs({ kind: k })}`).then((o) => (mediaOpts[k] = o)).catch((e) => (mediaErr = errText(e)));
  });
  const mopt = $derived(op !== 'text' ? mediaOpts[op]?.models?.find((m: any) => m.id === modelId) : null);
  // An editing profile (OpenJutsu ...) replaces the ordinary picture/video settings with a form built from the engine's own schema.
  const prof = $derived(op === 'video' && mopt?.profile ? mopt.profile : null);
  let pvals = $state<Record<string, any>>({}), pproblem = $state(''), profOpen = $state(false);
  $effect(() => { void modelId; pvals = {}; pproblem = ''; });
  const operation = $derived(prof ? currentOperation(prof, pvals) : null);
  const opChoices = $derived<string[]>(prof?.inputs_schema?.operation?.values ?? []);
  /** The words typed in the message box go to the profile's main text input for this operation: its prompt when the operation uses one, else the first short text input. */
  const textField = $derived.by<string | null>(() => {
    const sch: Record<string, any> = prof?.inputs_schema ?? {};
    const uses = (x: any) => !operation || !x.operations || x.operations.includes(operation);
    if (sch.prompt && uses(sch.prompt)) return 'prompt';
    return Object.entries(sch).find(([, x]) => x.type === 'string' && uses(x) && (x.max_length ?? 500) <= 1000)?.[0] ?? null;
  });
  const textSpec = $derived<any>(textField ? prof?.inputs_schema?.[textField] : null);
  /** Picture models give a side range and a multiple, so offer common shapes. */
  const sizes = $derived.by<{ v: string; label: string }[]>(() => {
    const lim = mopt?.limits ?? {};
    if (op === 'video') return (lim.resolutions ?? []).map(([w, h]: number[]) => ({ v: `${w}x${h}`, label: `${w} × ${h}` }));
    const mult = lim.multiple || 8, lo = lim.min_side || 256, hi = lim.max_side || 1024, s0 = mopt?.defaults?.width || 512;
    const fit = (n: number) => Math.min(hi, Math.max(lo, Math.round(n / mult) * mult));
    const shapes: [string, number, number][] = [['Square', 1, 1], ['Landscape', 4, 3], ['Portrait', 3, 4], ['Wide', 16, 9], ['Tall', 9, 16]];
    const out: { v: string; label: string }[] = [];
    for (const [name, a, b] of shapes) {
      const long = fit(s0 * Math.sqrt(Math.max(a, b) / Math.min(a, b))), short = fit((long * Math.min(a, b)) / Math.max(a, b));
      const [w, h] = a >= b ? [long, short] : [short, long];
      if (!out.some((o) => o.v === `${w}x${h}`)) out.push({ v: `${w}x${h}`, label: `${name} (${w} × ${h})` });
    }
    return out;
  });
  const rng = (k: string): [number | undefined, number | undefined] => { const r = mopt?.limits?.[k]; return Array.isArray(r) ? [r[0], r[1]] : [undefined, undefined]; };
  let lastImgM = '';
  $effect(() => {
    if (op !== 'image' || !mopt || mopt.id === lastImgM) return;
    lastImgM = mopt.id; const d = mopt.defaults ?? {};
    mp = { size: d.width && d.height ? `${d.width}x${d.height}` : '', seed: '', negative: '', steps: d.steps ? String(d.steps) : '' };
  });
  // quality + aspect ratio (+ 2K) for pictures; iPhone Photo keeps its own 9:16 sizes
  let rs = $state<ResState>(defaultRes(null)), rsSet = false;
  const resSpec = $derived<any>(op !== 'text' ? mediaOpts[op]?.resolution ?? null : null);
  $effect(() => { if (op === 'image' && resSpec && !rsSet) { rsSet = true; rs = defaultRes(resSpec); } });
  const vmax = $derived(mediaOpts.video?.video_max_seconds ?? null);
  // Model-aware video settings persisted across normal navigation (per user, in sessionStorage)
  let vs = $state<VideoSettingsState>(loadVideoSettings(app.me.user.id, null));
  let vsDurRaw = $state<string | null>(null);
  let lastVidKey = '';
  $effect(() => {
    if (op !== 'video' || !mopt || prof) return;
    const k = `${mopt.id}|${resSpec ? 1 : 0}|${vmax ?? ''}`;
    if (k === lastVidKey) return;
    const modelChanged = lastVidKey.split('|')[0] !== mopt.id;
    lastVidKey = k;
    untrack(() => {
      if (modelChanged) vsDurRaw = null;
      vs = reconcileForModel(vs, mopt, resSpec, vmax);
    });
  });
  $effect(() => { saveVideoSettings(app.me.user.id, vs); });
  const vidProblem = $derived(op === 'video' && !prof && mopt ? validateVideoSettings(vs, mopt, resSpec, { maxSeconds: vmax, editParams: !!ui.composer.edit_params, durationRaw: vsDurRaw }) : '');
  function mediaParams(): Record<string, unknown> {
    if (op === 'video') return buildVideoParams(vs, mopt, resSpec, { maxSeconds: vmax, editParams: !!ui.composer.edit_params });
    const out: Record<string, unknown> = {};
    // iPhone Photo is always 9:16: its own size list (the server checks the shape and the model's limits again)
    const size = presetOn ? preset.size : useRes ? '' : mp.size;
    if (useRes) Object.assign(out, resParams(rs));
    if (size) { const [w, h] = size.split('x').map(Number); out.width = w; out.height = h; }
    if (String(mp.seed).trim() !== '' && Number.isInteger(Number(mp.seed))) out.seed = Number(mp.seed);
    if (mp.negative.trim() && mopt?.negative_prompt && !presetOn) out.negative_prompt = mp.negative.trim();
    if (mp.steps && ui.composer.edit_params && !presetOn) out.steps = Number(mp.steps);
    return out;
  }
  // ---- the iPhone Photo option of the picture operation (state first: the slots below depend on it)
  let presetInfo = $state<PresetInfo | null>(null);
  let preset = $state<{ on: boolean; scenes: string[]; size: string; back: string }>({ on: false, scenes: [], size: '', back: '' });
  const presetOn = $derived(preset.on && op === 'image' && !prof && !!presetInfo);
  const useRes = $derived(!!resSpec && !!mopt?.resolution && !presetOn && !prof);
  const rplan = $derived(op === 'image' && useRes ? planFor(mopt?.resolution, rs) : undefined);
  // an attached picture sets the starting shape to its own (until the person chooses another): nothing is trimmed or extended by surprise
  let aspectTouched = false;
  const srcAsset = $derived(tray.ready.find((i) => i.kind === 'image')?.asset);
  // (reference pictures are not the shape of the video: only a first frame, or the picture to change, sets it)
  $effect(() => {
    const a = op !== 'text' && !refMode ? nearestAspect(srcAsset?.width, srcAsset?.height) : null;
    if (op === 'video') {
      if (vs.aspectTouched) return;
      const target = a ?? (refMode && resSpec ? defaultRes(resSpec).aspect : null);
      if (target && target !== untrack(() => vs.aspect)) {
        untrack(() => {
          const cur = mopt && vs.byModel[mopt.id] ? { ...vs.byModel, [mopt.id]: { ...vs.byModel[mopt.id], resolution: '' } } : vs.byModel;
          vs = { ...vs, aspect: target, byModel: cur };
        });
      }
      return;
    }
    if (aspectTouched) return;
    if (a) rs.aspect = a;
    else if (refMode && resSpec) rs.aspect = defaultRes(resSpec).aspect;     // a picture that stopped being the first frame no longer decides the shape
  });
  const needSource = $derived(op !== 'text' && !presetOn && mopt && mopt.modes?.length && !mopt.modes.some((x: string) => (op === 'image' ? x === 'txt2img' : x === 't2v' || x === 'ti2v')));
  const cannotUseSource = $derived(op !== 'text' && !presetOn && hasImage && mopt && mopt.modes?.length && !mopt.modes.some((x: string) => (op === 'image' ? x === 'edit' || x === 'img2img' : x === 'i2v' || x === 'ti2v')));

  // What the chosen model really does with pictures. All of it comes from the engine's own capabilities (modes, number of pictures), never from a model name.
  const alias = $derived<string>(model?.label ?? model?.alias ?? 'This model');
  const sees = $derived(!model || (model.capabilities ?? []).includes('vision'));
  const takes = $derived<number>(Number(mopt?.references) || 0);
  // MiniMax H3 reference-to-video: how many pictures the model takes as references (0 = it has no such mode). One picture is a first frame unless the person says
  // it is a reference; two or more are always references. A first frame and references exclude each other, so there is a single mode at a time.
  const refCap = $derived<number>(op === 'video' && !prof && !presetOn ? Number(mopt?.ref_cap) || 0 : 0);
  let picUse = $state<'frame' | 'refs'>('frame');
  const imgCount = $derived(tray.items.filter((i) => i.kind === 'image' && !i.error).length);
  const refMode = $derived(refCap >= 2 && imgCount >= 1 && (imgCount >= 2 || picUse === 'refs'));
  $effect(() => { if (imgCount === 0 || imgCount >= 2) picUse = 'frame'; });
  // ---- the iPhone Photo option of the picture operation ----------------------------------------------------------
  let presetTried = false, pendingPreset = $state(false);
  $effect(() => {
    if (op !== 'image' || presetInfo || presetTried) return;
    presetTried = true;
    get('/api/imajutsu/capabilities').then((c: any) => { const p = c?.presets?.find((x: any) => x.id === 'iphone_photo'); if (p) presetInfo = p; }).catch(() => {});
  });
  const sizeChoices = $derived(portraitSizes(mopt?.limits));
  $effect(() => { if (presetOn && sizeChoices.length && !sizeChoices.some((s) => `${s.w}x${s.h}` === preset.size)) preset.size = `${sizeChoices[0].w}x${sizeChoices[0].h}`; });
  const presetNoText = $derived(presetOn && !!mopt && !!mopt.modes?.length && !mopt.modes.includes('txt2img'));
  const tier = $derived(tierOf(presetInfo, modelId));
  /** The model of the preset's default quality level, when it is in the list of models this person can use (else null). */
  function presetModel(): string | null {
    if (!presetInfo) return null;
    const pick = presetInfo.tiers.find((x) => x.default && x.status === 'ready') ?? presetInfo.tiers.find((x) => x.status === 'ready');
    const rec = pick?.model_id ?? presetInfo.model_id;
    return rec && catalog('image')?.models?.some((m: any) => m.id === rec) ? rec : null;
  }
  let applyRec = $state(false);
  $effect(() => { if (applyRec && preset.on) { const r = presetModel(); if (r) { applyRec = false; untrack(() => { chosen.image = r; }); } } });
  /** Switch the preset on (choosing the model the routing table recommends for it) or off (the earlier model returns). */
  export function setPreset(on: boolean) {
    if (!presetInfo) { if (on) { pendingPreset = true; op = 'image'; } return; }
    if (on === preset.on) return;
    preset.on = on;
    if (on) {
      op = 'image';
      preset.back = chosen.image ?? '';
      // the model the routing table recommends for the preset (its default quality level); the quality choice in the options picks another
      const rec = presetModel();
      if (rec) chosen.image = rec;
      else applyRec = true;   // the model list has not arrived yet (a link with ?preset=iphone_photo opens before it): choose as soon as it does
    } else {
      if (preset.back && tierOf(presetInfo, chosen.image) && catalog('image')?.models?.some((m: any) => m.id === preset.back)) chosen.image = preset.back;
      preset.back = ''; setOpen = false;
    }
  }
  /** The picture-model list has iPhone Photo as one of its entries: choosing it switches the preset on (on the model of its default quality), choosing a real model switches it off. */
  function pickModel(v: string | undefined) {
    if (!v) return;
    if (v === PRESET_KEY) { setPreset(true); return; }
    if (preset.on) setPreset(false);
    chosen[catOp] = v;
  }
  $effect(() => { if (presetInfo && pendingPreset) { pendingPreset = false; untrack(() => setPreset(true)); } });

  // Unified MiniMax H3 / Video attachment roles: intelligent default per media type, user-editable on each compact chip
  const isH3Video = $derived(op === 'video' && !prof && (Boolean(mopt?.attachment_roles?.length) || mopt?.duration?.duration_alignment === 'h3_17k_plus_5' || refCap >= 2));
  const useVideoRoles = $derived(op === 'video' && !prof && !presetOn);
  const videoMediaItems = $derived(tray.items.filter((i) => i.kind !== 'file' && !i.error));
  const VALID_VROLES = new Set(['first_frame', 'last_frame', 'subject', 'style', 'motion', 'audio']);
  $effect(() => {
    if (!useVideoRoles) return;
    const h3 = isH3Video;
    untrack(() => {
      let changed = false;
      for (const it of tray.items) {
        if (it.kind === 'file') continue;
        const allowed = rolesForKind(it.kind, h3);
        const curValid = it.role && VALID_VROLES.has(it.role) && allowed.some((r) => r.id === it.role);
        if (!curValid) {
          const d = defaultVideoRole(it.kind, tray.items.filter((x) => x.key !== it.key && x.role && VALID_VROLES.has(x.role)), h3);
          it.role = d;
          it.roleAuto = true;
          changed = true;
        }
      }
      if (changed) tray.save();
    });
  });
  const videoRoute = $derived(useVideoRoles ? classifyVideoRoute(videoMediaItems.map((i) => ({ kind: i.kind, role: i.role }))) : null);
  const poLive = $derived(
    op === 'video' && !prof && vs.promptOverride && text.trim()
      ? previewPromptOverrides(text, {
          minSeconds: mopt?.duration?.min ?? 4,
          maxSeconds: mopt?.duration ? Math.min(mopt.duration.max, vmax ?? mopt.duration.max) : (vmax ?? 15),
          modelMax: mopt?.duration?.model_max ?? mopt?.duration?.max ?? 15,
          modelName: alias
        })
      : null
  );
  const videoSummary = $derived(op === 'video' && !prof && mopt ? compactVideoSummary(vs, mopt, poLive?.overrides ?? null) : '');

  const slots = $derived<Slot[]>(prof ? profileSlots(prof, operation) : presetOn ? [] : plainSlots(op, { needSource: !!needSource, canUseSource: !cannotUseSource, vision: true, refs: refMode ? refCap : takes, alias, refMode }));
  const noSlotWhy = $derived<{ image?: string }>(prof ? {} : presetOn ? { image: 'iPhone Photo makes a new picture from words, so it does not use pictures.' }
    : op === 'text' ? {} : op === 'image' ? { image: `${alias} makes pictures from words only; it cannot edit pictures.` } : { image: `${alias} cannot animate a picture.` });
  /** a chat model that cannot see pictures still gets the message with its attachments, but only their names: said on each thumbnail */
  const tags = $derived<Record<string, string>>(op === 'text' && !sees ? Object.fromEntries(tray.items.filter((i) => i.kind === 'image').map((i) => [i.key, 'Names only'])) : {});
  const verdict = $derived(
    useVideoRoles
      ? { state: Object.fromEntries(tray.items.map((i) => [i.key, i.kind === 'file' ? 'unused' : i.role ? 'used' : 'unused'])) as Record<string, 'used' | 'unused' | 'extra' | 'unassigned'>,
          problems: videoRoute?.problem ? [videoRoute.problem] : [],
          notes: [],
          why: {} }
      : evaluate(tray.items, slots, operation, { noSlot: noSlotWhy })
  );
  const slotKey = $derived(JSON.stringify(slots.map((x) => [x.input, x.kind, x.max])));
  // roles follow the operation: files whose role the operation does not use are kept (and shown as unused), never dropped
  $effect(() => { void slotKey; void tray; if (useVideoRoles) return; untrack(() => { autoAssign(tray.items, slots); tray.save(); }); });
  /** The order is the meaning (the first picture is the one to change, the rest are references): after a move, the roles the program chose follow it. */
  function moved() { for (const it of tray.items) if (it.roleAuto) it.role = null; autoAssign(tray.items, slots); tray.save(); }
  /** Places that still want a file, shown as visible add cards (an editing operation's source video and reference pictures). */
  const emptySlots = $derived(slots.filter((sl) => tray.items.filter((i) => i.role === sl.input && verdict.state[i.key] === 'used').length < sl.max));
  const usedItems = $derived(tray.ready.filter((i) => verdict.state[i.key] === 'used'));
  /** pictures attached that the chosen model cannot use at all, and pictures that will really be sent with a picture or video request */
  const usedPics = $derived(tray.ready.filter((i) => i.kind === 'image').length);
  const sentCount = $derived(op === 'text' || prof ? 0 : usedItems.filter((i) => i.kind === 'image' && (i.role === 'source' || (op === 'image' && i.role === 'ref'))).length);
  const attProblem = $derived(tray.busy ? 'Wait for the upload to finish.' : tray.failed ? 'Retry or remove the file that did not upload.' : verdict.problems[0] ?? '');

  // ---- the draft: what is being written survives moving to another page and a reload (per conversation, in this browser tab) -------------
  const dkey = $derived(`sem.composer.${app.me.user.id}.${workspace}:${thread.id ?? 'new'}`);
  let restored = false;
  function restoreDraft() {
    try {
      const d = JSON.parse(sessionStorage.getItem(dkey) ?? 'null');
      if (d) {
        if (d.op && ops.some((o) => o.id === d.op)) op = d.op;
        if (typeof d.text === 'string' && !text) { text = d.text; autosize(); }
        if (d.model) wanted[d.op === 'image' || d.op === 'video' ? d.op : textOp] = d.model;
        if (d.preset && d.op === 'image') { preset.scenes = Array.isArray(d.preset.scenes) ? d.preset.scenes : []; preset.size = d.preset.size ?? ''; preset.on = true; }
      }
    } catch { /* no saved draft */ }
    restored = true;
  }
  restoreDraft();
  let saveT: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    const snapshot = JSON.stringify({ op, model: chosen[catOp] ?? null, text, preset: presetOn ? { scenes: preset.scenes, size: preset.size } : null });
    const key = dkey;
    if (!restored) return;
    clearTimeout(saveT);
    saveT = setTimeout(() => { try { if (op === 'text' && !text && !chosen[catOp] && !preset.on) sessionStorage.removeItem(key); else sessionStorage.setItem(key, snapshot); } catch { /* storage unavailable */ } }, 250);
    return () => clearTimeout(saveT);
  });

  /** Write <Picture N>, <Video N>, or <Audio N> in the prompt at the caret (or in place of the selection). */
  function insertTag(n: number, kind: 'Picture' | 'Video' | 'Audio' = 'Picture') {
    const tag = `<${kind} ${n}>`;
    const a = box?.selectionStart ?? text.length, b = box?.selectionEnd ?? text.length;
    const pre = text.slice(0, a), post = text.slice(b);
    const lead = pre && !/\s$/.test(pre) ? ' ' : '', tail = /^\s/.test(post) ? '' : ' ';
    text = pre + lead + tag + tail + post;
    const at = (pre + lead + tag + tail).length;
    autosize();
    tick().then(() => { box?.focus(); box?.setSelectionRange(at, at); });
  }

  // ---- sending -----------------------------------------------------------------------------------------------
  const busy = $derived(thread.busy);
  const tooLong = $derived(text.length > ui.composer.max_chars);
  const promptRequired = $derived(!!textSpec?.required);
  const textTooLong = $derived(!!textSpec?.max_length && text.length > textSpec.max_length);
  const poError = $derived(poLive?.errors?.[0] ?? '');
  const blocked = $derived(!modelId || tray.busy || tray.failed || tooLong || textTooLong || (op !== 'text' && (prof ? (!!pproblem || !!verdict.problems.length || (promptRequired && !text.trim()))
    : (!text.trim() || (needSource && !hasImage) || presetNoText || (op === 'video' ? (!!vidProblem || !!poError) : (!!rplan && !rplan.supported)) || !!verdict.problems.length))));
  const canSend = $derived(!busy && !blocked && (!!text.trim() || (op === 'text' && usedItems.length > 0) || (!!prof && usedItems.some((i) => i.kind === 'video'))));
  /** What the message carries, in the shape the thread sends. */
  const asAttachment = (i: (typeof tray.items)[number]): Attachment => i.legacy ?? { id: i.asset!.id, name: i.name, kind: i.kind === 'video' ? 'video' : i.kind === 'audio' ? 'audio' : 'image', mime: i.asset!.mime, size: i.asset!.size,
    width: i.asset!.width, height: i.asset!.height, duration: i.asset!.duration, role: i.role ?? undefined, generated: i.asset!.origin === 'generated' } as Attachment;
  function send() {
    if (!canSend) return;
    // only what the chosen operation uses goes with the message; the rest stays where it is until the operation changes back
    // in an ordinary picture request the picture to change comes first and the reference pictures follow in the order shown
    const sent = useVideoRoles
      ? usedItems.filter((i) => i.kind !== 'file' && i.role)
      : usedItems.filter((i) => (op === 'text' ? i.kind !== 'video' && i.kind !== 'audio' : prof ? true : i.role === 'source' || (op === 'image' && i.role === 'ref')))
          .sort((a, b) => (op === 'image' && !prof ? Number(b.role === 'source') - Number(a.role === 'source') : 0));
    const byRole: Record<string, string[]> = {};
    if (prof) for (const i of sent) if (i.asset && i.role) (byRole[i.role] ??= []).push(i.asset.id);
    const mediaAttachments = useVideoRoles
      ? sent.map((i) => ({ id: i.asset?.id ?? i.legacy?.id ?? '', role: i.role! })).filter((x) => !!x.id)
      : undefined;
    const turn: Turn = { content: text.trim(), attachments: sent.map(asAttachment), operation: op, modelId,
      modelLabel: model?.label ?? model?.alias ?? 'Assistant', media: op !== 'text' ? mediaParams() : undefined,
      sourceId: op === 'image' && !prof ? sent.find((i) => i.kind === 'image')?.asset?.id ?? sent.find((i) => i.kind === 'image')?.legacy?.id ?? null : null,
      references: undefined,
      mediaAttachments: mediaAttachments?.length ? mediaAttachments : undefined,
      promptOverride: op === 'video' && !prof && vs.promptOverride ? true : undefined,
      label: prof ? `${operation ? opLabel(operation) : 'Edit'} · ${prof.name ?? model?.alias ?? 'editing'}` : undefined,
      preset: presetOn ? { id: 'iphone_photo', scenes: [...preset.scenes] } : undefined,
      webSearch: op === 'text' ? webFor(model) : undefined,
      profile: prof ? { inputs: { ...pvals, ...(operation ? { operation } : {}) }, assets: byRole, textField: textField ?? undefined } : undefined };
    if (prof) pvals = {};
    if (turn.content) mine = [turn.content, ...mine.filter((x) => x !== turn.content)].slice(0, 50);
    text = ''; tray.clear(); attNote = ''; autosize();
    try { sessionStorage.removeItem(dkey); } catch { /* storage unavailable */ }
    onsend(turn);
  }
  /** What the current choices would send, for regenerate and edit (same operation and model as shown). */
  export function current(): Pick<Turn, 'modelId' | 'modelLabel' | 'operation'> & { media?: Record<string, unknown> } {
    return { modelId, modelLabel: model?.label ?? model?.alias ?? 'Assistant', operation: op, media: op !== 'text' ? mediaParams() : undefined };
  }
  export function modelFor(o: Operation) { return chosen[o] ?? catalog(o)?.default ?? ''; }
  // Typing is never blocked while the model list loads; a send pressed meanwhile goes as soon as a model is known.
  let pending = $state(false);
  // Enter sends by default (Shift+Enter for a new line); with "Enter sends" off, Enter is a new line and Ctrl/Cmd+Enter
  // sends. The arrow keys always move the caret; earlier messages come back only with Alt+Up/Down, and only when on.
  const enterSends = $derived(ui.composer.enter_sends !== false);
  const historyKeys = $derived(!!ui.composer.prompt_history);
  const sendKeys = $derived(enterSends ? 'Enter' : navigator.platform?.startsWith('Mac') ? '⌘ Enter' : 'Ctrl+Enter');
  let hist = -1, draft = '';
  // newest first: what was sent from here (a turn joins the thread's messages only once its reply is saved), then the thread's
  let mine = $state<string[]>([]);
  const sent = $derived([...new Set([...mine, ...thread.messages.filter((m) => m.role === 'user' && m.content?.trim()).map((m) => m.content).reverse()])]);
  function recall(dir: 1 | -1) {
    const next = hist + dir;
    if (next < -1 || next >= sent.length) return;
    if (hist === -1) draft = text;
    hist = next; text = hist === -1 ? draft : sent[hist]; autosize();
    tick().then(() => box?.setSelectionRange(text.length, text.length));
  }
  function key(e: KeyboardEvent) {
    if (e.isComposing) return;
    if (historyKeys && e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) { e.preventDefault(); recall(e.key === 'ArrowUp' ? 1 : -1); return; }
    const mod = e.ctrlKey || e.metaKey;
    if (e.key === 'Enter' && !e.shiftKey && !e.altKey && (enterSends || mod)) {
      e.preventDefault(); hist = -1;
      if (!cat && text.trim()) pending = true; else send();
    }
  }
  $effect(() => { if (pending && cat) untrack(() => { pending = false; send(); }); });
  const canEph = $derived(!!ui.composer.ephemeral);
  const fresh = $derived(!thread.id && !thread.messages.length && !busy);
  const placeholder = $derived(!cat ? 'Message' : cat.error ? cat.error : !cat.models.length ? 'No model is available to you for this'
    : prof ? (textSpec ? (textSpec.label ?? 'Describe what you want').replace(/\s*\([^)]*\)\s*$/, '') : 'Attach a video, then send')
    : presetOn ? 'Describe the photo' : op === 'image' ? (hasImage ? 'Describe the change to the picture' : 'Describe the picture') : op === 'video' ? (hasImage ? 'Describe the motion' : 'Describe the video')
    : workspace === 'code' ? 'Ask about code, or paste some' : 'Message');
  const retention = $derived(ui.retention?.show && ui.retention.place === 'composer' ? (thread.ephemeral ? 'This conversation is not saved.' : ui.retention.text) : '');
</script>

<div class="cwrap">
<MediaDropzone onfiles={addFiles} disabled={!canAttach && !canMedia} hint={prof ? 'Drop videos and reference pictures' : op === 'text' ? 'Drop pictures to attach them' : op === 'image' ? (presetOn ? 'Drop pictures' : takes > 1 ? 'Drop pictures to edit or use as references' : 'Drop a picture to edit') : 'Drop pictures or videos'}
  sub={prof ? 'They are added to the tray above your message' : `Up to ${maxMb} MB each`}>
<div class="composer" data-op={op}>
  <div class="box" data-focus-ring>
    {#if prof && opChoices.length}
      <div class="opsel" role="radiogroup" aria-label={`${prof.inputs_schema.operation.label ?? 'Operation'} (${prof.name ?? 'editing'})`}>
        {#each opChoices as o (o)}
          <button type="button" role="radio" aria-checked={operation === o} class="oc" class:on={operation === o} onclick={() => (pvals = { ...pvals, operation: o })} disabled={busy}>{opLabel(o)}</button>
        {/each}
      </div>
    {/if}
    {#if tray.items.length || (prof && emptySlots.length)}
      <div class="trayrow">
        <MediaAttachmentTray {tray} {slots} {verdict} {operation} onreplace={replace} onadd={prof && canMedia ? () => (pickerOpen = true) : undefined} empty={prof ? emptySlots : []} onslot={chooseFor}
          useLabel={prof ? 'Use as source' : 'Use edited version'} compact={!prof} compactRoleSelect={useVideoRoles} roleChoices={useVideoRoles ? (it) => rolesForKind(it.kind, isH3Video) : undefined} {tags} onmoved={prof || useVideoRoles ? undefined : moved} />
      </div>
    {/if}
    {#if prof && slots.some((x) => x.numbered)}
      {@const nref = tray.items.filter((i) => i.role === slots.find((x) => x.numbered)!.input && verdict.state[i.key] === 'used').length}
      {#if nref}
        <div class="refnote" role="status" data-testid="ref-note">
          <span class="muted">Name the pictures in your prompt where they should appear:</span>
          <span class="refchips" role="group" aria-label="Name a reference picture in your prompt">
            {#each Array.from({ length: nref }, (_, k) => k + 1) as n (n)}
              <button type="button" class="rchip" onclick={() => insertTag(n)} title={`Writes <Picture ${n}> in your prompt`} data-testid={`ref-chip-${n}`}>Image {n}</button>
            {/each}
          </span>
        </div>
      {/if}
    {/if}
    {#if attNote || tray.notes.length || attProblem || verdict.notes.length}
      <div class="tnotes" role="status" aria-live="polite">
        {#if attNote}<span class="bad"><Icon name="warn" size={13} /> {attNote}</span>{/if}
        {#each tray.notes as n}<span class="muted"><Icon name="info" size={13} /> {n}</span>{/each}
        {#if tray.items.length && attProblem && (op !== 'text' || tray.busy || tray.failed)}<span class="warn"><Icon name="info" size={13} /> {attProblem}</span>{/if}
        {#each verdict.notes as n}<span class="muted"><Icon name="info" size={13} /> {n}</span>{/each}
      </div>
    {/if}
  {#if op === 'text' && hasImage && model && !sees}
    <p class="hint capnote" role="status"><Icon name="warn" size={14} /> <span>{alias} cannot read pictures. It receives only the file {usedPics > 1 ? 'names' : 'name'} of the attached {usedPics > 1 ? 'pictures' : 'picture'}. Choose a model that can see pictures.</span></p>
    {:else if presetOn && hasImage}
    <p class="hint capnote" role="status"><Icon name="info" size={14} /> <span>iPhone Photo makes a new picture from words, so attached pictures are not used. Switch it off to edit or reference them.</span></p>
    {:else if presetNoText}
    <p class="hint capnote" role="status"><Icon name="warn" size={14} /> <span>{alias} edits pictures and cannot make a new one from words. Choose another quality or model for iPhone Photo.</span></p>
    {:else if op !== 'text' && !prof && needSource && !hasImage}
    <p class="hint capnote" role="status"><Icon name="info" size={14} /> <span>{alias} {op === 'image' ? 'edits pictures: attach the picture to change.' : 'animates a picture: attach the starting picture.'}
      {#if canAttach || canMedia}<button type="button" class="linkish under" onclick={choose}>Add a picture</button>{/if}</span></p>
    {:else if !prof && cannotUseSource}
    <p class="hint capnote" role="status"><Icon name="warn" size={14} /> <span>{alias} {op === 'image' ? 'makes pictures from words only' : 'cannot animate a picture'}, so the attached {usedPics > 1 ? 'pictures are' : 'picture is'} not used. Choose a model that can {op === 'image' ? 'edit pictures' : 'animate'} or remove {usedPics > 1 ? 'them' : 'it'}.</span></p>
    {:else if useVideoRoles && videoMediaItems.length && videoRoute}
    <div class="refnote" role="status" data-testid="ref-note">
      <span class="route-pill" class:bad={!!videoRoute.problem} data-testid="h3-route-badge">{videoRoute.label}</span>
      {#if !videoRoute.problem && videoRoute.family === 'ref2va'}
        <span class="refchips" role="group" aria-label="Insert reference tag in prompt">
          {#each Array.from({ length: videoRoute.pictureCount }, (_, k) => k + 1) as n (`p${n}`)}
            <button type="button" class="rchip" onclick={() => insertTag(n, 'Picture')} title={`Writes <Picture ${n}> in your prompt`} data-testid={`ref-chip-${n}`}>&lt;Picture {n}&gt;</button>
          {/each}
          {#each Array.from({ length: videoRoute.videoCount }, (_, k) => k + 1) as n (`v${n}`)}
            <button type="button" class="rchip" onclick={() => insertTag(n, 'Video')} title={`Writes <Video ${n}> in your prompt`}>&lt;Video {n}&gt;</button>
          {/each}
          {#each Array.from({ length: videoRoute.audioCount }, (_, k) => k + 1) as n (`a${n}`)}
            <button type="button" class="rchip" onclick={() => insertTag(n, 'Audio')} title={`Writes <Audio ${n}> in your prompt`}>&lt;Audio {n}&gt;</button>
          {/each}
        </span>
      {/if}
    </div>
    {:else if op === 'image' && !prof && hasImage && takes > 1 && sentCount === 1}
    <p class="hint capnote soft" role="status"><Icon name="info" size={14} /> <span>{alias} edits the first picture. You can add up to {takes - 1} more as references and call them image 2, image 3 in your words.</span></p>
    {/if}
    <label class="sr-only" for="msg">Message</label>
    <textarea id="msg" rows="1" bind:this={box} bind:value={text} onkeydown={key} oninput={() => { hist = -1; autosize(); }} {placeholder}
      disabled={!!cat && (!!cat.error || !cat.models?.length)} aria-describedby="composer-help" aria-keyshortcuts={historyKeys ? 'Alt+ArrowUp Alt+ArrowDown' : undefined}></textarea>
    <div class="bar">
      {#if canAttach || canMedia}
        <AttachMenu onupload={choose} onlibrary={() => (pickerOpen = true)} withLibrary={canMedia} />
        <input type="file" multiple class="sr-only" tabindex="-1" aria-hidden="true" bind:this={fileInput} onchange={pick} accept={canMedia ? (op === 'video' ? 'image/*,video/*,audio/*' : 'image/*,video/*,.txt,.md,.csv,.json,.pdf') : undefined} />
      {/if}
      {#if showOps}
        <div class="ops" role="radiogroup" aria-label="What to make">
          {#each ops as o (o.id)}
            <button type="button" role="radio" aria-checked={op === o.id} class="opb" class:on={op === o.id} disabled={busy} onclick={() => (op = o.id)} title={o.label}>
              <Icon name={o.icon} size={15} /><span class="ol">{o.label}</span>
            </button>
          {/each}
        </div>
      {/if}
      {#if op === 'image' && !prof && presetInfo && flags.model_chooser === false}
        <button type="button" class="chipb" class:on={presetOn} aria-pressed={presetOn} disabled={busy} title={presetInfo.description} aria-label={`${presetInfo.label}, 9:16 phone photo look`}
          onclick={() => setPreset(!preset.on)}><Icon name="phone" size={15} /><span class="ol">{presetInfo.label}</span></button>
      {/if}
      {#if prof}
        <button type="button" class="round ghostr" class:on={profOpen} aria-expanded={profOpen} aria-controls="profile-settings" title="Settings for this operation" aria-label="Settings for this operation" onclick={() => (profOpen = !profOpen)}><Icon name="sliders" size={16} /></button>
      {:else if op === 'video' && mopt}
        <button type="button" class="vsum-btn" class:on={setOpen} aria-expanded={setOpen} aria-controls="media-settings" title="Video generation settings" aria-label="Video generation settings" data-testid="video-settings-toggle" onclick={() => (setOpen = !setOpen)}>
          <Icon name="sliders" size={14} />
          <span class="vsum-txt" data-testid="video-settings-summary">{videoSummary || 'Settings'}</span>
          {#if vs.promptOverride && poLive && Object.keys(poLive.overrides).length}<span class="po-dot" title="Prompt Override active">PO</span>{/if}
        </button>
      {:else if op !== 'text' && mopt}
        <button type="button" class="round ghostr" class:on={setOpen} aria-expanded={setOpen} aria-controls="media-settings" title="Picture settings" aria-label="Settings" onclick={() => (setOpen = !setOpen)}><Icon name="sliders" size={16} /></button>
      {/if}
      {#if op === 'text' && model?.web_search}<WebSearchControl disabled={busy} />{/if}
      <span class="spacer"></span>
      {#if flags.model_chooser !== false}
        <ModelChooser catalog={op === 'image' && !prof ? withPreset(cat, presetInfo, modelId) : cat} op={catOp} bind:value={() => (presetOn ? PRESET_KEY : chosen[catOp]), pickModel} disabled={busy} label={op === 'text' ? 'Model' : op === 'image' ? 'Picture model' : 'Video model'} needVision={op === 'text' && hasImage} />
      {/if}
      {#if busy}
        <button class="round send stop" onclick={onstop} aria-label="Stop (Esc)" title="Stop (Esc)"><Icon name="stop" size={14} /></button>
      {:else}
        {@const verb = op === 'text' ? 'Send' : op === 'image' ? (presetOn ? 'Make iPhone Photo' : sentCount ? 'Edit picture' : 'Make picture') : sentCount && !prof ? 'Animate picture' : 'Make video'}
        <button class="round send" class:wide={op !== 'text' && !prof} onclick={send} disabled={!canSend} aria-label={`${verb} (${sendKeys})`} title={`${verb} (${sendKeys})`}>
          <Icon name="arrowup" size={18} />{#if op !== 'text' && !prof}<span class="sl">{presetOn ? 'Make photo' : verb}</span>{/if}
        </button>
      {/if}
    </div>
  </div>

  {#if presetOn && presetInfo}
    <div class="presetline" role="status">
      <span class="sum"><Icon name="phone" size={13} /> <strong>{presetInfo.label}</strong> · 9:16 · {preset.size.replace('x', ' × ')}{tier ? ` · ${tier.label}` : ''} · {alias}</span>
      <span class="acts"><button type="button" class="linkish under" onclick={() => (setOpen = !setOpen)} aria-expanded={setOpen} aria-controls="media-settings">{setOpen ? 'Hide options' : 'Options'}</button>
        <button type="button" class="linkish under" onclick={() => setPreset(false)}>Turn off</button></span>
    </div>
  {/if}
  {#if prof}
    <div id="profile-settings" hidden={!profOpen}><ProfileForm profile={prof} {operation} exclude={textField} bind:values={pvals} bind:problem={pproblem} /></div>
    {#if !profOpen && pproblem && prof.ready}<p class="tiny err" role="status">{pproblem} <button type="button" class="linkish" onclick={() => (profOpen = true)}>Open settings</button></p>{/if}
    {#if !prof.ready}<p class="tiny err" role="status">This can’t run yet: {prof.reason ?? 'the server has not finished setting it up.'}</p>{/if}
  {/if}
  {#if !setOpen && (vidProblem || poError) && op === 'video' && !prof}
    <p class="tiny err" role="status">{poError || vidProblem} <button type="button" class="linkish under" onclick={() => (setOpen = true)}>Open settings</button></p>
  {/if}
  {#if setOpen && op !== 'text' && mopt && !prof}
    <div class="settings" id="media-settings">
      {#if op === 'video'}
        <VideoSettings model={mopt} {resSpec} bind:value={vs} maxSeconds={vmax} promptText={text} editParams={!!ui.composer.edit_params} disabled={busy} bind:durationRaw={vsDurRaw} />
      {:else}
        {#if presetOn && presetInfo}
          <PresetOptions info={presetInfo} modelId={modelId} sizes={sizeChoices} bind:size={preset.size} bind:scenes={preset.scenes} onpick={(id) => (chosen.image = id)} disabled={busy} />
        {:else if useRes && resSpec}
          <div class="fld wide"><ResolutionPicker spec={resSpec} res={mopt.resolution} bind:value={rs} id="cmp-res" disabled={busy} onuser={(w) => { if (w === 'aspect') aspectTouched = true; }} /></div>
        {:else if sizes.length}
          <label class="fld"><span>Size</span><select class="input" bind:value={mp.size}>{#each sizes as s}<option value={s.v}>{s.label}</option>{/each}</select></label>
        {/if}
        {#if ui.composer.edit_params && !presetOn}
          <label class="fld"><span>Steps</span><input class="input" type="number" min={rng('steps')[0] ?? 1} max={rng('steps')[1]} bind:value={mp.steps} /></label>
        {/if}
        <label class="fld"><span>Seed</span><input class="input" inputmode="numeric" placeholder="Random" bind:value={mp.seed} /></label>
        {#if mopt.negative_prompt && !presetOn}<label class="fld wide"><span>Leave out</span><input class="input" placeholder="Things the result should not contain" bind:value={mp.negative} /></label>{/if}
      {/if}
      {#if mediaErr}<span class="err">{mediaErr}</span>{/if}
    </div>
  {/if}

  <div class="foot" id="composer-help">
    {#if op === 'text'}<ContextBar bind:assistantId bind:collectionIds disabled={busy} onchange={onctx} />{/if}
    {#if model?.external}<span class="chip warn">External service</span>{/if}
    {#if canEph && fresh && !tray.items.length}
      <label class="small row eph"><input type="checkbox" checked={thread.ephemeral} onchange={(e) => thread.reset(e.currentTarget.checked)} /> Don't save this conversation</label>
    {:else if thread.ephemeral}<span class="chip">Not saved</span>{/if}
    <span class="spacer"></span>
    {#if retention}<span class="tiny muted">{retention}</span>{/if}
    <button class="linkish tiny" onclick={onprotect}>How is this handled?</button>
    {#if prof && textSpec?.max_length && text.length > textSpec.max_length * 0.7}<span class="tiny" class:err={textTooLong} role="status" data-testid="text-count">{(textSpec.label ?? 'Prompt').replace(/\s*\([^)]*\)\s*$/, '')}: {text.length.toLocaleString()} / {textSpec.max_length.toLocaleString()}{textTooLong ? `. Shorten it by ${(text.length - textSpec.max_length).toLocaleString()}.` : ''}</span>{/if}
    {#if text.length > ui.composer.max_chars * 0.8}<span class="tiny" class:err={tooLong}>{text.length.toLocaleString()} / {ui.composer.max_chars.toLocaleString()}</span>{/if}
  </div>
</div>
</MediaDropzone>

<MediaAssetPicker bind:open={pickerOpen} accept={prof ? 'any' : op === 'video' ? 'studio' : 'image'} onpick={(list) => { for (const a of list) addAsset(a); }} />
</div>

<style>
  .cwrap { width: 100%; min-width: 0; }
  .composer { width: 100%; min-width: 0; display: grid; gap: 6px; }
  .box { min-width: 0; grid-template-columns: minmax(0, 1fr); background: var(--composer-bg); border: 1px solid var(--border); border-radius: var(--radius-composer); padding: 10px 10px 8px 14px; display: grid; gap: 6px;
    box-shadow: var(--shadow-sm); transition: border-color var(--fast) var(--ease); }
  /* the field has no ring of its own; the whole box carries a 2px ring (border plus spread) while it has focus */
  .box:focus-within { border-color: var(--border-strong); box-shadow: var(--shadow-sm), 0 0 0 1px var(--border-strong); }
  textarea { all: unset; box-sizing: border-box; width: 100%; min-height: 44px; max-height: 240px; overflow-y: auto; padding: 4px 0; line-height: 1.5; color: var(--fg); white-space: pre-wrap; overflow-wrap: anywhere; }
  textarea::placeholder { color: var(--fg-muted); }
  .refnote { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; font-size: 12.5px; padding: 0 2px; }
  .refchips { display: inline-flex; flex-wrap: wrap; gap: 5px; }
  .rchip { all: unset; box-sizing: border-box; cursor: pointer; padding: 2px 9px; min-height: 24px; display: inline-flex; align-items: center; border-radius: 12px; border: 1px solid var(--border-strong); color: var(--fg); font-size: 12px; font-weight: 500;
    transition: background var(--fast) var(--ease), border-color var(--fast) var(--ease); }
  .rchip:hover { background: var(--hover); border-color: var(--m-ring); } .rchip:focus-visible { outline: 2px solid var(--m-ring); outline-offset: 1px; }
  @media (pointer: coarse) { .rchip { min-height: 32px; } }
  textarea:disabled { cursor: not-allowed; }
  .bar { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; margin-left: -6px; }
  .round { all: unset; box-sizing: border-box; display: inline-grid; place-items: center; width: 32px; height: 32px; border-radius: 999px; cursor: pointer; flex: none;
    transition: background var(--fast) var(--ease), color var(--fast) var(--ease), opacity var(--fast) var(--ease); }
  .round:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .ghostr { color: var(--fg-muted); } .ghostr:hover, .ghostr.on { background: var(--hover); color: var(--fg); }
  .send { background: var(--btn-primary-bg); color: var(--btn-primary-fg); }
  .send:hover:not(:disabled) { opacity: 0.88; }
  .send:disabled { background: var(--selected); color: var(--fg-muted); cursor: default; }
  .ops { display: inline-flex; border-radius: 999px; padding: 2px; gap: 2px; background: var(--bg-2); }
  .opb { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 10px; border-radius: 999px; font-size: 13px; color: var(--fg-muted); cursor: pointer; }
  .opb:hover:not(:disabled) { color: var(--fg); background: var(--hover); }
  .opb.on { background: var(--composer-bg); color: var(--fg); font-weight: 500; box-shadow: var(--shadow-sm); }
  .opb:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .opb:disabled { cursor: default; }
  .opsel { display: flex; gap: 2px; padding: 2px; margin: 0 0 2px; border-radius: 999px; background: var(--bg-2); width: max-content; max-width: 100%; overflow-x: auto; }
  .oc { all: unset; box-sizing: border-box; height: 26px; padding: 0 11px; border-radius: 999px; cursor: pointer; font-size: 12.5px; color: var(--fg-muted); white-space: nowrap;
    transition: background var(--fast) var(--ease), color var(--fast) var(--ease); }
  .oc:hover:not(:disabled) { color: var(--fg); background: var(--hover); } .oc.on { background: var(--composer-bg); color: var(--fg); font-weight: 600; box-shadow: var(--shadow-sm); }
  .oc:focus-visible { outline: 2px solid var(--m-ring); outline-offset: 1px; } .oc:disabled { cursor: default; }
  .trayrow { min-width: 0; margin: 2px -4px 0 -4px; padding: 0 4px; border-bottom: 1px solid var(--border); padding-bottom: 2px; }
  .tnotes { display: grid; gap: 2px; font-size: 12px; } .tnotes span { display: flex; gap: 6px; align-items: flex-start; } .tnotes .bad { color: var(--danger); } .tnotes .warn { color: var(--warn); } .tnotes .muted { color: var(--fg-muted); }
  .tnotes :global(svg) { flex: none; margin-top: 2px; }
  .capnote { display: flex; gap: 6px; align-items: flex-start; margin: 0; font-size: 12px; color: var(--fg-muted); } .capnote :global(svg) { flex: none; margin-top: 2px; }
  .capnote span { min-width: 0; } .capnote:not(.soft) :global(svg) { color: var(--warn); }
  .under { text-decoration: underline; }
  .presetline { display: flex; align-items: center; justify-content: space-between; gap: 4px 12px; flex-wrap: wrap; margin: 0; padding: 0 4px; font-size: 12.5px; color: var(--fg-muted); }
  .presetline strong { color: var(--fg); font-weight: 600; } .presetline .sum { display: block; min-width: 0; } .presetline .sum :global(svg) { vertical-align: -2px; margin-right: 3px; } .presetline .acts { display: inline-flex; gap: 12px; }
  .chipb { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 10px; border-radius: 999px; font-size: 13px; color: var(--fg-muted); cursor: pointer; border: 1px solid var(--border); flex: none; }
  .chipb:hover:not(:disabled) { color: var(--fg); background: var(--hover); } .chipb.on { color: var(--fg); background: var(--m-ring-soft); border-color: var(--m-ring); }
  .chipb:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; } .chipb:disabled { cursor: default; opacity: 0.6; }
  .vsum-btn { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 6px; height: 28px; padding: 0 10px; border-radius: 999px; font-size: 12px; font-weight: 500; color: var(--fg-muted); cursor: pointer; border: 1px solid var(--border); background: var(--bg-2); white-space: nowrap; flex: none; transition: background var(--fast) var(--ease), color var(--fast) var(--ease), border-color var(--fast) var(--ease); }
  .vsum-btn:hover, .vsum-btn.on { color: var(--fg); background: var(--hover); border-color: var(--border-strong); }
  .vsum-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .po-dot { font-size: 10px; font-weight: 700; padding: 0 5px; border-radius: 999px; background: color-mix(in srgb, var(--accent) 22%, transparent); color: var(--accent, var(--fg)); }
  .route-pill { font-size: 11.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--bg-2); color: var(--fg); border: 1px solid var(--border); }
  .route-pill.bad { color: var(--danger); border-color: var(--danger); }
  .send.wide { width: auto; padding: 0 12px 0 9px; gap: 6px; display: inline-flex; align-items: center; } .sl { font-size: 13px; font-weight: 500; white-space: nowrap; }
  .settings { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 8px 12px; padding: 10px 12px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg); max-height: min(40vh, 340px); overflow-y: auto; }
  .fld { display: grid; gap: 2px; font-size: 12px; color: var(--fg-muted); width: 130px; }
  .fld.wide { width: min(100%, 320px); }
  .fld .input { min-height: 32px; padding: 4px 8px; font-size: 13px; color: var(--fg); }
  .foot { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-height: 24px; padding: 0 4px; }
  .eph { gap: 6px; color: var(--fg-muted); font-size: 13px; }
  .linkish { all: unset; cursor: pointer; color: var(--fg-muted); text-underline-offset: 2px; }
  .linkish:hover { color: var(--fg); text-decoration: underline; } .linkish:focus-visible { outline: 2px solid var(--accent); }
  @media (max-width: 719px) {
    .ol, .sl { display: none; } .opb { padding: 0 7px; } .chipb { padding: 0 7px; } .send.wide { width: 32px; padding: 0; display: inline-grid; }
    .bar { flex-wrap: nowrap; } .bar .spacer { display: none; } .composer .bar :global(.mc) { flex: 1 1 0; min-width: 0; display: flex; justify-content: flex-end; } .composer .bar :global(.mc .trigger) { max-width: 100%; min-width: 0; }
    .opsel { flex-wrap: wrap; border-radius: 16px; }
    .foot :global(.ctx) { width: 100%; }
  }
  @media (pointer: coarse) and (max-width: 719px) { .send.wide { width: 40px; } }
  @media (pointer: coarse) {
    textarea { min-height: 40px; padding: 8px 0; }
    .round { width: 40px; height: 40px; } .opb, .chipb { height: 40px; }
    .linkish { display: inline-flex; align-items: center; min-height: 40px; }
  }
</style>
