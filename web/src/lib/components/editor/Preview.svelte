<script lang="ts">
  // Live synchronized multitrack composition preview:
  // Renders V1 Main (images + videos) + live transitions (crossfade/fadeblack/wipe/slide) + V2 Overlays +
  // animated Text overlays + synchronized multitrack Audio playback (trim, volume, mute, fade-in/out).
  import { onMount, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { contentUrl, fmtDuration } from '$lib/media/assets';
  import type { Editor } from '$lib/editor/store.svelte';
  import { canvasRatio, drawTextOverlay, drawTransition, drawVisualLayer } from '$lib/editor/geometry';

  let { ed }: { ed: Editor } = $props();
  let canvas: HTMLCanvasElement | undefined = $state();
  let note = $state('');

  const ratio = $derived(canvasRatio(ed.doc, ed.dim));
  const H = 720;
  const W = $derived(Math.max(2, Math.round(720 * ratio) - (Math.round(720 * ratio) % 2)));

  // Reusable media element pools keyed by clip/audio ID so transitions & overlays play smoothly without thrashing src
  const videoPool = new Map<string, HTMLVideoElement>();
  const imagePool = new Map<string, HTMLImageElement>();
  const audioPool = new Map<string, HTMLAudioElement>();
  let bufA: HTMLCanvasElement | null = null;
  let bufB: HTMLCanvasElement | null = null;
  let raf = 0;

  function mediaUrl(assetId: string): string {
    const a = ed.assets[assetId];
    return a ? contentUrl(a, { preview: a.preview === 'proxy' ? true : undefined }) : '';
  }

  function getImage(assetId: string): HTMLImageElement | null {
    const url = mediaUrl(assetId);
    if (!url) return null;
    let img = imagePool.get(assetId);
    if (!img || img.dataset.src !== url) {
      img = new Image();
      img.crossOrigin = 'anonymous';
      img.dataset.src = url;
      img.onload = () => paint();
      img.src = url;
      imagePool.set(assetId, img);
    }
    return img.complete && img.naturalWidth > 0 ? img : null;
  }

  function getVideo(key: string, assetId: string): HTMLVideoElement | null {
    const url = mediaUrl(assetId);
    if (!url) return null;
    let v = videoPool.get(key);
    if (!v) {
      v = document.createElement('video');
      v.preload = 'auto';
      v.playsInline = true;
      v.crossOrigin = 'anonymous';
      v.addEventListener('loadeddata', () => paint());
      v.addEventListener('seeked', () => paint());
      videoPool.set(key, v);
    }
    if (v.dataset.src !== url) {
      v.dataset.src = url;
      v.src = url;
      v.load();
    }
    return v;
  }

  function getAudio(key: string, assetId: string): HTMLAudioElement | null {
    const url = mediaUrl(assetId);
    if (!url) return null;
    let a = audioPool.get(key);
    if (!a) {
      a = document.createElement('audio');
      a.preload = 'auto';
      a.crossOrigin = 'anonymous';
      audioPool.set(key, a);
    }
    if (a.dataset.src !== url) {
      a.dataset.src = url;
      a.src = url;
      a.load();
    }
    return a;
  }

  function syncVideo(v: HTMLVideoElement, localTime: number, playing: boolean, muted: boolean, vol: number) {
    v.muted = muted;
    v.volume = Math.max(0, Math.min(1, vol));
    if (v.readyState >= 1) {
      const drift = Math.abs(v.currentTime - localTime);
      if ((!playing && drift > 0.03) || (playing && drift > 0.22)) {
        try { v.currentTime = localTime; } catch { /* ignore */ }
      }
    }
    if (playing) {
      if (v.paused && v.readyState >= 2) v.play().catch(() => {});
    } else if (!v.paused) {
      v.pause();
    }
  }

  function syncAudio(a: HTMLAudioElement, localTime: number, playing: boolean, vol: number) {
    a.muted = vol <= 0.001;
    a.volume = Math.max(0, Math.min(1, vol));
    if (a.readyState >= 1) {
      const drift = Math.abs(a.currentTime - localTime);
      if ((!playing && drift > 0.04) || (playing && drift > 0.2)) {
        try { a.currentTime = localTime; } catch { /* ignore */ }
      }
    }
    if (playing && !a.muted) {
      if (a.paused && a.readyState >= 2) a.play().catch(() => {});
    } else if (!a.paused) {
      a.pause();
    }
  }

  function ensureBufs(w: number, h: number) {
    if (!bufA) bufA = document.createElement('canvas');
    if (!bufB) bufB = document.createElement('canvas');
    if (bufA.width !== w || bufA.height !== h) { bufA.width = w; bufA.height = h; }
    if (bufB.width !== w || bufB.height !== h) { bufB.width = w; bufB.height = h; }
  }

  function paint() {
    const ctx = canvas?.getContext('2d');
    if (!ctx || !canvas) return;
    const w = canvas.width, h = canvas.height;
    const bg = ed.doc.canvas.bg || '#000000';
    const fit = ed.doc.canvas.fit;
    const masterVol = ed.doc.volume;
    const st = ed.frameAt(ed.t);

    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);

    const activeVideoKeys = new Set<string>();
    const activeAudioKeys = new Set<string>();
    let missingNote = '';

    // 1. Main V1 visual layer (either single clip or live transition blend)
    if (st.transition) {
      ensureBufs(w, h);
      const tr = st.transition;
      const drawHalf = (target: HTMLCanvasElement, side: { clip: typeof tr.from.clip; local: number }, gainMul: number) => {
        const bctx = target.getContext('2d')!;
        bctx.fillStyle = bg;
        bctx.fillRect(0, 0, w, h);
        const c = side.clip;
        if (ed.missing[c.asset]) { missingNote = 'A clip references a missing asset.'; return; }
        if (c.kind === 'image') {
          const img = getImage(c.asset);
          if (img) drawVisualLayer(bctx, img, c, w, h, fit);
        } else {
          activeVideoKeys.add(c.id);
          const v = getVideo(c.id, c.asset);
          if (v) {
            syncVideo(v, side.local, ed.playing, c.mute, c.volume * masterVol * gainMul);
            if (v.readyState >= 2) drawVisualLayer(bctx, v, c, w, h, fit);
          }
        }
      };
      drawHalf(bufA!, tr.from, 1 - tr.progress);
      drawHalf(bufB!, tr.to, tr.progress);
      drawTransition(ctx, bufA!, bufB!, tr.type, tr.progress, w, h, bg);
    } else if (st.primary) {
      const c = st.primary.clip;
      if (ed.missing[c.asset]) {
        missingNote = 'This clip uses media that is no longer in your Library.';
      } else if (c.kind === 'image') {
        const img = getImage(c.asset);
        if (img) drawVisualLayer(ctx, img, c, w, h, fit);
      } else {
        activeVideoKeys.add(c.id);
        const v = getVideo(c.id, c.asset);
        if (v) {
          syncVideo(v, st.primary.local, ed.playing, c.mute, c.volume * masterVol);
          if (v.readyState >= 2) drawVisualLayer(ctx, v, c, w, h, fit);
        }
      }
    }

    // 2. V2+ Overlays (images or videos positioned/scaled on top — always 'contain' to match FFmpeg force_original_aspect_ratio=decrease)
    for (const ov of st.overlays) {
      const c = ov.clip;
      if (ed.missing[c.asset]) continue;
      if (c.kind === 'image') {
        const img = getImage(c.asset);
        if (img) drawVisualLayer(ctx, img, c, w, h, 'contain');
      } else {
        activeVideoKeys.add(c.id);
        const v = getVideo(c.id, c.asset);
        if (v) {
          syncVideo(v, ov.local, ed.playing, c.mute, c.volume * masterVol);
          if (v.readyState >= 2) drawVisualLayer(ctx, v, c, w, h, 'contain');
        }
      }
    }

    // 2b. Preload upcoming main-track clip within 2.0s ahead so cuts & transitions play seamlessly without seek flashes
    if (st.primary) {
      const nextSlot = st.slots[st.primary.slot.mainIndex + 1];
      if (nextSlot && nextSlot.start - ed.t <= 2.0 && nextSlot.start > ed.t) {
        const nc = nextSlot.clip;
        if (!ed.missing[nc.asset]) {
          if (nc.kind === 'image') getImage(nc.asset);
          else {
            const nv = getVideo(nc.id, nc.asset);
            if (nv && nv.readyState >= 1 && Math.abs(nv.currentTime - nc.start) > 0.08 && nv.paused) {
              try { nv.currentTime = nc.start; } catch { /* ignore */ }
            }
          }
        }
      }
    }

    // 3. Animated Text Overlays
    for (const tx of st.texts) {
      drawTextOverlay(ctx, tx.item, tx.opacity, tx.offsetY, w, h, ed.fonts);
    }

    // 4. Synchronized Audio Tracks (A1/A2)
    for (const au of st.audio) {
      if (ed.missing[au.clip.asset]) continue;
      activeAudioKeys.add(au.clip.id);
      const el = getAudio(au.clip.id, au.clip.asset);
      if (el) syncAudio(el, au.local, ed.playing, au.gain * masterVol);
    }

    // Pause any inactive pooled video/audio elements
    for (const [k, v] of videoPool) {
      if (!activeVideoKeys.has(k) && !v.paused) v.pause();
    }
    for (const [k, a] of audioPool) {
      if (!activeAudioKeys.has(k) && !a.paused) a.pause();
    }

    note = missingNote;
  }

  // Re-paint whenever playhead, document, assets, or dimensions change
  $effect(() => {
    void ed.t;
    void W;
    void H;
    void ed.doc.volume;
    void ed.doc.canvas.aspect;
    void ed.doc.canvas.fit;
    void ed.doc.canvas.bg;
    void JSON.stringify(ed.doc.clips);
    void JSON.stringify(ed.doc.texts);
    void JSON.stringify(ed.doc.audio_clips);
    void Object.keys(ed.assets).length;
    void Object.keys(ed.missing).length;
    untrack(() => paint());
  });

  // Playback clock is anchored to wall time (not summed per-frame deltas), with a 40ms interval fallback alongside rAF
  // so headless/background tabs that throttle requestAnimationFrame still advance at accurate wall-clock speed.
  let playAnchorWall = 0;
  let playAnchorT = 0;
  let playTimer: ReturnType<typeof setInterval> | null = null;

  function advancePlayhead(now = performance.now()) {
    if (!ed.playing) {
      playAnchorWall = 0;
      return;
    }
    if (!playAnchorWall) { playAnchorWall = now; playAnchorT = ed.t; }
    const total = ed.total;
    if (total <= 0) { ed.playing = false; return; }
    const next = playAnchorT + (now - playAnchorWall) / 1000;
    if (next >= total) {
      ed.t = total;
      ed.playing = false;
      paint();
      return;
    }
    ed.t = next;
    paint();
  }

  function tick(now: number) {
    raf = requestAnimationFrame(tick);
    if (ed.playing) advancePlayhead(now);
  }

  $effect(() => {
    if (ed.playing) {
      if (ed.t >= ed.total - 0.02) ed.t = 0;
      playAnchorWall = performance.now();
      playAnchorT = ed.t;
      if (!playTimer) playTimer = setInterval(() => advancePlayhead(performance.now()), 40);
      untrack(() => paint());
    } else {
      if (playTimer) { clearInterval(playTimer); playTimer = null; }
      playAnchorWall = 0;
      for (const v of videoPool.values()) if (!v.paused) v.pause();
      for (const a of audioPool.values()) if (!a.paused) a.pause();
    }
  });

  onMount(() => {
    raf = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(raf);
      if (playTimer) { clearInterval(playTimer); playTimer = null; }
      for (const v of videoPool.values()) { v.pause(); v.src = ''; }
      for (const a of audioPool.values()) { a.pause(); a.src = ''; }
      videoPool.clear();
      audioPool.clear();
      imagePool.clear();
    };
  });

  const step = (d: number) => { ed.playing = false; ed.t = Math.max(0, Math.min(ed.total, ed.t + d)); };
  const toggle = () => {
    if (ed.total <= 0) return;
    if (ed.playing && playAnchorWall) {
      ed.t = Math.min(ed.total, playAnchorT + (performance.now() - playAnchorWall) / 1000);
    }
    ed.playing = !ed.playing;
  };
</script>

<div class="pv" data-testid="studio-preview-wrap">
  <div class="stage-wrap">
    <div class="screen" style:aspect-ratio={`${W} / ${H}`} style:max-width={`calc(48vh * ${(W / H).toFixed(4)})`}>
      <canvas bind:this={canvas} width={W} height={H} aria-label="Live video composition preview" data-testid="preview"></canvas>
      {#if !ed.hasContent}
        <div class="empty">
          <Icon name="imajutsu" size={28} />
          <p><strong>Generate images or videos</strong> on the left and click <strong>Add to Timeline</strong>.</p>
        </div>
      {/if}
      {#if note}<p class="note" role="status">{note}</p>{/if}
    </div>
  </div>
  <div class="bar">
    <button type="button" class="b" onclick={() => { ed.playing = false; ed.t = 0; }} disabled={!ed.hasContent} aria-label="Jump to start" title="Jump to start (Home)"><Icon name="stepback" size={14} /></button>
    <button type="button" class="b" onclick={() => step(-1 / 30)} disabled={!ed.hasContent} aria-label="Back one frame" title="Back one frame (←)"><Icon name="chevron" size={15} /></button>
    <button type="button" class="b play" onclick={toggle} disabled={!ed.hasContent} aria-label={ed.playing ? 'Pause' : 'Play'} title={ed.playing ? 'Pause (Space)' : 'Play (Space)'} data-testid="play"><Icon name={ed.playing ? 'pause' : 'play'} size={17} /></button>
    <button type="button" class="b" onclick={() => step(1 / 30)} disabled={!ed.hasContent} aria-label="Forward one frame" title="Forward one frame (→)"><Icon name="chevron" size={15} /></button>
    <button type="button" class="b" onclick={() => { ed.playing = false; ed.t = ed.total; }} disabled={!ed.hasContent} aria-label="Jump to end" title="Jump to end (End)"><Icon name="stepfwd" size={14} /></button>
    <span class="time" aria-live="off" data-testid="preview-time">{fmtDuration(ed.t, true)} <span class="muted">/ {fmtDuration(ed.total, true)}</span></span>
    <label class="vol" title="Master volume">
      <Icon name={ed.doc.volume === 0 ? 'volumeoff' : 'volume'} size={15} />
      <input type="range" min="0" max="2" step="0.05" value={ed.doc.volume} oninput={(e) => ed.setVolume(Number(e.currentTarget.value))} aria-label="Master volume" />
      <span class="tiny muted">{Math.round(ed.doc.volume * 100)}%</span>
    </label>
  </div>
</div>

<style>
  .pv { display: grid; gap: 8px; min-width: 0; align-content: center; height: 100%; }
  .stage-wrap { display: grid; place-items: center; min-height: 220px; padding: 6px; border-radius: var(--radius-sm); background: color-mix(in srgb, var(--bg-2) 70%, #000); border: 1px solid var(--border); }
  .screen { position: relative; width: 100%; background: #000; border-radius: 6px; overflow: hidden; box-shadow: 0 6px 24px rgba(0, 0, 0, 0.35); }
  canvas { width: 100%; height: 100%; display: block; object-fit: contain; }
  .empty { position: absolute; inset: 0; display: grid; place-content: center; justify-items: center; gap: 8px; padding: 16px; text-align: center; color: #c8c8c8; }
  .empty p { margin: 0; font-size: 13.5px; max-width: 34ch; line-height: 1.4; }
  .note { position: absolute; inset: auto 8px 8px 8px; margin: 0; padding: 6px 10px; border-radius: 6px; background: rgba(12, 13, 14, 0.82); color: #f2f2f2; font-size: 12px; }
  .bar { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
  .b { all: unset; box-sizing: border-box; display: grid; place-items: center; width: 32px; height: 32px; border-radius: 999px; cursor: pointer; color: var(--fg-2); }
  .b:nth-child(2) :global(svg) { transform: rotate(180deg); }
  .b:hover:not(:disabled) { background: var(--hover); color: var(--fg); }
  .b:disabled { opacity: 0.35; cursor: default; }
  .b:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .b.play { background: var(--fg); color: var(--bg); width: 36px; height: 36px; }
  .b.play:hover:not(:disabled) { background: var(--fg-2); color: var(--bg); }
  .time { font-variant-numeric: tabular-nums; font-size: 12.5px; margin-left: 6px; }
  .vol { margin-left: auto; display: inline-flex; align-items: center; gap: 6px; color: var(--fg-muted); }
  .vol input { width: 92px; }
</style>
