<script lang="ts">
  // Preview: plays the timeline clip after clip through one hidden <video>, and draws each frame on a canvas the way the export will compose it
  // (rotation, flip, crop, and the fit on the chosen shape). The playhead in the store is the single source of time.
  import { onMount, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { contentUrl, fmtDuration } from '$lib/media/assets';
  import type { Editor } from '$lib/editor/store.svelte';
  import { canvasRatio, drawClip } from '$lib/editor/geometry';

  let { ed }: { ed: Editor } = $props();
  let video: HTMLVideoElement | undefined = $state(), canvas: HTMLCanvasElement | undefined = $state();
  let loadedAsset = '', loadedIdx = -1, raf = 0, note = $state(''), seeking = false, wasPlaying = false;

  const ratio = $derived(canvasRatio(ed.doc, ed.dim));
  const H = $derived(720), W = $derived(Math.round(720 * ratio));
  const clip = $derived(ed.at(ed.t) ? ed.clips[ed.at(ed.t)!.i] : null);

  function srcOf(assetId: string) { const a = ed.assets[assetId]; return a ? contentUrl(a, { preview: a.preview === 'proxy' ? true : undefined }) : ''; }
  function playable(assetId: string) { const a = ed.assets[assetId]; return !a || a.preview !== 'none' && a.preview !== 'pending'; }

  function paint() {
    const ctx = canvas?.getContext('2d');
    if (!ctx || !canvas || !video) return;
    const c = clip;
    if (!c || ed.missing[c.asset]) { ctx.fillStyle = '#000'; ctx.fillRect(0, 0, canvas.width, canvas.height); return; }
    drawClip(ctx, video, c, canvas.width, canvas.height, ed.doc.canvas.fit);
  }

  /** Make the video element show source time `local` of clip `i`; resolves once a frame is ready. */
  function show(i: number, local: number): Promise<void> {
    const c = ed.clips[i], v = video;
    if (!c || !v) return Promise.resolve();
    if (!ed.assets[c.asset] && !ed.missing[c.asset]) return Promise.resolve();    // what the file is has not arrived yet; this runs again when it has
    note = ed.missing[c.asset] ? 'This clip uses a video that is no longer in your Library.' : !playable(c.asset) ? 'This video is still being converted for preview. Export will still use the original.' : '';
    if (ed.missing[c.asset] || !playable(c.asset)) return Promise.resolve();
    return new Promise((res) => {
      const done = () => { v.removeEventListener('seeked', done); v.removeEventListener('loadeddata', done); seeking = false; paint(); res(); };
      seeking = true;
      if (loadedAsset !== c.asset) {
        loadedAsset = c.asset; v.src = srcOf(c.asset);
        v.addEventListener('loadeddata', () => { v.currentTime = local; v.addEventListener('seeked', done, { once: true }); }, { once: true });
      } else {
        if (Math.abs(v.currentTime - local) < 0.02) { done(); return; }
        v.addEventListener('seeked', done, { once: true }); v.currentTime = local;
      }
      loadedIdx = i;
    });
  }
  function volume() { const c = clip; if (video && c) { video.muted = c.mute; video.volume = Math.max(0, Math.min(1, c.volume * ed.doc.volume)); } }

  // the playhead moved by the person (not by playback): show that moment
  $effect(() => {
    const t = ed.t, n = ed.clips.length, _s = ed.doc.clips.map((c) => `${c.asset}${c.start}${c.end}${c.rotate}${c.flip}${JSON.stringify(c.crop)}`).join('|'), _f = ed.doc.canvas.fit + ed.doc.canvas.aspect;
    void _s; void _f; void Object.keys(ed.assets).length; void Object.keys(ed.missing).length;    // re-run when a file's details arrive (they load after the project)
    untrack(() => {
      if (ed.playing && !seeking) return;
      const h = ed.at(t);
      if (!h) { paint(); return; }
      volume(); show(h.i, h.local);
    });
  });
  $effect(() => { void ed.doc.volume; void clip?.volume; void clip?.mute; untrack(volume); });

  function tick() {
    raf = requestAnimationFrame(tick);
    if (!ed.playing || !video || seeking) return;
    const h = ed.at(ed.t);
    if (!h) { ed.playing = false; return; }
    const c = ed.clips[h.i], off = ed.offsets[h.i];
    if (video.currentTime >= c.end - 0.03 || video.ended) {
      const nx = h.i + 1;
      if (nx >= ed.clips.length) { ed.playing = false; ed.t = ed.total; video.pause(); return; }
      ed.t = ed.offsets[nx]; ed.sel = ed.clips[nx].id;
      const keep = ed.playing;
      video.pause();
      show(nx, ed.clips[nx].start).then(() => { volume(); if (keep && ed.playing) video!.play().catch(() => (ed.playing = false)); });
      return;
    }
    ed.t = Math.min(ed.total, off + Math.max(0, video.currentTime - c.start));
    paint();
  }

  $effect(() => {
    const v = video;
    if (!v) return;
    if (ed.playing) {
      if (ed.t >= ed.total - 0.02) ed.t = 0;
      const h = ed.at(ed.t);
      if (!h) { ed.playing = false; return; }
      untrack(() => { show(h.i, h.local).then(() => { volume(); if (ed.playing) v.play().catch(() => (ed.playing = false)); }); });
    } else if (wasPlaying) v.pause();
    wasPlaying = ed.playing;
  });
  onMount(() => { raf = requestAnimationFrame(tick); return () => { cancelAnimationFrame(raf); video?.pause(); }; });

  const step = (d: number) => { ed.playing = false; ed.t = Math.max(0, Math.min(ed.total, ed.t + d)); };
  const toggle = () => { if (ed.clips.length) ed.playing = !ed.playing; };
</script>

<div class="pv">
  <div class="screen" style:aspect-ratio={`${W} / ${H}`} style:width={`min(100%, ${(52 * ratio).toFixed(2)}vh)`}>
    <canvas bind:this={canvas} width={W} height={H} aria-label="Preview of the timeline" data-testid="preview"></canvas>
    {#if !ed.clips.length}<div class="empty"><Icon name="film" size={28} /><p>Add a video to start.</p></div>{/if}
    {#if note}<p class="note" role="status">{note}</p>{/if}
  </div>
  <!-- svelte-ignore a11y_media_has_caption -->
  <video bind:this={video} preload="auto" playsinline class="hv" aria-hidden="true" tabindex="-1" onerror={() => { loadedAsset = ''; if (video?.src) note = 'This video cannot be played in the browser. Export will still use the original.'; }}></video>
  <div class="bar">
    <button type="button" class="b" onclick={() => step(-1 / 30)} disabled={!ed.clips.length} aria-label="Back one frame" title="Back one frame (←)"><Icon name="stepback" size={16} /></button>
    <button type="button" class="b play" onclick={toggle} disabled={!ed.clips.length} aria-label={ed.playing ? 'Pause' : 'Play'} title={ed.playing ? 'Pause (Space)' : 'Play (Space)'} data-testid="play"><Icon name={ed.playing ? 'pause' : 'play'} size={18} /></button>
    <button type="button" class="b" onclick={() => step(1 / 30)} disabled={!ed.clips.length} aria-label="Forward one frame" title="Forward one frame (→)"><Icon name="stepfwd" size={16} /></button>
    <span class="time" aria-live="off">{fmtDuration(ed.t, true)} <span class="muted">/ {fmtDuration(ed.total, true)}</span></span>
    <label class="vol" title="Project volume"><Icon name={ed.doc.volume === 0 ? 'volumeoff' : 'volume'} size={15} />
      <input type="range" min="0" max="2" step="0.05" value={ed.doc.volume} oninput={(e) => ed.setVolume(Number(e.currentTarget.value))} aria-label="Project volume" />
      <span class="tiny muted">{Math.round(ed.doc.volume * 100)}%</span></label>
  </div>
</div>

<style>
  .pv { display: grid; gap: 8px; min-width: 0; }
  .screen { position: relative; margin: 0 auto; background: #000; border-radius: var(--radius-sm); overflow: hidden; border: 1px solid var(--border); }
  canvas { width: 100%; height: 100%; display: block; object-fit: contain; }
  .hv { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }
  .empty { position: absolute; inset: 0; display: grid; place-content: center; justify-items: center; gap: 6px; color: #c8c8c8; } .empty p { margin: 0; font-size: 14px; }
  .note { position: absolute; inset: auto 8px 8px 8px; margin: 0; padding: 6px 10px; border-radius: 6px; background: rgba(12, 13, 14, 0.82); color: #f2f2f2; font-size: 12.5px; }
  .bar { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .b { all: unset; box-sizing: border-box; display: grid; place-items: center; width: 34px; height: 34px; border-radius: 999px; cursor: pointer; color: var(--fg-2); }
  .b:hover:not(:disabled) { background: var(--hover); color: var(--fg); } .b:disabled { opacity: 0.4; cursor: default; } .b:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .b.play { background: var(--fg); color: var(--bg); width: 38px; height: 38px; } .b.play:hover:not(:disabled) { background: var(--fg-2); color: var(--bg); }
  .time { font-variant-numeric: tabular-nums; font-size: 13px; margin-left: 6px; }
  .vol { margin-left: auto; display: inline-flex; align-items: center; gap: 6px; color: var(--fg-muted); } .vol input { width: 110px; }
</style>
