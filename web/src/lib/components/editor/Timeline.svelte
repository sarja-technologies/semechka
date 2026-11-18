<script lang="ts">
  // Timeline: the clips in order, each as wide as the time it plays. Click to put the playhead somewhere, drag a clip's edges to trim it, drag a clip
  // sideways to reorder it. Everything here is also reachable from the toolbar buttons and the keyboard.
  import Icon from '$lib/components/Icon.svelte';
  import { thumbUrl, fmtDuration } from '$lib/media/assets';
  import { len, MIN_CLIP } from '$lib/editor/types';
  import type { Editor } from '$lib/editor/store.svelte';

  let { ed, zoom = $bindable(60) }: { ed: Editor; zoom: number } = $props();   // zoom: pixels per second
  let track: HTMLDivElement | undefined = $state();
  let drag = $state<{ id: string; kind: 'move' | 'in' | 'out'; x0: number; dx: number; s0: number; e0: number } | null>(null);
  let scrub = false;
  const PAD = 12;
  const w = (c: { start: number; end: number }) => Math.max(34, len(c) * zoom);
  const offsets = $derived.by(() => { let a = PAD; return ed.clips.map((c) => { const o = a; a += w(c) + 2; return o; }); });
  const width = $derived(PAD * 2 + ed.clips.reduce((a, c) => a + w(c) + 2, 0) + 80);
  // a clip's left edge in pixels, and the playhead's pixel position (inside the clip that holds it)
  const headX = $derived.by(() => {
    const h = ed.at(ed.t);
    if (!h) return PAD;
    const c = ed.clips[h.i];
    return offsets[h.i] + Math.min(w(c), Math.max(0, (h.local - c.start) * zoom));
  });
  const ticks = $derived.by(() => {
    const out: { x: number; label: string }[] = [];
    const every = zoom >= 120 ? 1 : zoom >= 50 ? 2 : zoom >= 24 ? 5 : 10;
    let acc = 0;
    ed.clips.forEach((c, i) => { const d = len(c); for (let s = Math.ceil(acc / every) * every; s < acc + d; s += every) out.push({ x: offsets[i] + (s - acc) * zoom, label: fmtDuration(s) }); acc += d; });
    return out;
  });

  /** pixels along the track -> timeline seconds */
  function toTime(px: number): number {
    for (let i = ed.clips.length - 1; i >= 0; i--) if (px >= offsets[i]) return Math.min(ed.total, ed.offsets[i] + Math.min(len(ed.clips[i]), Math.max(0, (px - offsets[i]) / zoom)));
    return 0;
  }
  function seekAt(e: PointerEvent) { const r = track!.getBoundingClientRect(); ed.playing = false; ed.t = toTime(e.clientX - r.left); }
  function down(e: PointerEvent) {
    if ((e.target as HTMLElement).closest('.clip')) return;
    scrub = true; (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); seekAt(e);
  }
  function move(e: PointerEvent) { if (scrub) seekAt(e); }
  function up() { scrub = false; }

  function clipDown(e: PointerEvent, c: (typeof ed.clips)[number], kind: 'move' | 'in' | 'out') {
    e.stopPropagation();
    ed.sel = c.id;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag = { id: c.id, kind, x0: e.clientX, dx: 0, s0: c.start, e0: c.end };
  }
  function clipMove(e: PointerEvent) {
    if (!drag) return;
    drag.dx = e.clientX - drag.x0;
    if (drag.kind === 'in') ed.trim(drag.id, drag.s0 + drag.dx / zoom, null, 'drag');
    else if (drag.kind === 'out') ed.trim(drag.id, null, drag.e0 + drag.dx / zoom, 'drag');
  }
  function clipUp(e: PointerEvent) {
    const d = drag; drag = null;
    if (!d) return;
    if (d.kind === 'move') {
      if (Math.abs(d.dx) < 4) { const r = track!.getBoundingClientRect(); ed.playing = false; ed.t = toTime(e.clientX - r.left); return; }
      const i = ed.clips.findIndex((c) => c.id === d.id), c = ed.clips[i];
      const centre = offsets[i] + w(c) / 2 + d.dx;
      let to = 0;
      ed.clips.forEach((o, j) => { if (j !== i && centre > offsets[j] + w(o) / 2) to = j + (j < i ? 1 : 0) ; });
      if (centre < offsets[0]) to = 0;
      ed.move(d.id, to);
    }
  }
  function key(e: KeyboardEvent, id: string) {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); ed.sel = id; }
    else if (e.altKey && e.key === 'ArrowLeft') { e.preventDefault(); const i = ed.clips.findIndex((c) => c.id === id); ed.move(id, i - 1); }
    else if (e.altKey && e.key === 'ArrowRight') { e.preventDefault(); const i = ed.clips.findIndex((c) => c.id === id); ed.move(id, i + 1); }
  }
  const name = (c: (typeof ed.clips)[number]) => c.label || ed.assets[c.asset]?.name || 'Clip';
</script>

<div class="tl" role="group" aria-label="Timeline">
  <div class="scroll">
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <div class="track" bind:this={track} style:width="{width}px" onpointerdown={down} onpointermove={move} onpointerup={up} data-testid="timeline">
      <div class="ruler" aria-hidden="true">{#each ticks as t (t.x)}<span style:left="{t.x}px">{t.label}</span>{/each}</div>
      <div class="lane">
        {#each ed.clips as c, i (c.id)}
          {@const gone = !!ed.missing[c.asset]}
          {@const dragging = drag?.id === c.id && drag.kind === 'move' ? drag.dx : 0}
          <div class="clip" class:sel={ed.sel === c.id} class:gone class:lift={dragging !== 0}
            style:left="{offsets[i]}px" style:width="{w(c)}px" style:transform={dragging ? `translateX(${dragging}px)` : undefined}
            style:background-image={gone ? undefined : `url(${thumbUrl({ id: c.asset })})`}
            role="button" tabindex="0" aria-pressed={ed.sel === c.id} aria-label={`${name(c)}, ${len(c).toFixed(1)} seconds${gone ? ', file missing' : ''}`} data-testid="clip"
            onpointerdown={(e) => clipDown(e, c, 'move')} onpointermove={clipMove} onpointerup={clipUp} onkeydown={(e) => key(e, c.id)}>
            <span class="lbl">{name(c)}<span class="d">{len(c).toFixed(1)} s{c.mute ? ' · muted' : ''}</span></span>
            {#if ed.sel === c.id}
              <span class="h in" role="separator" aria-label="Trim the start" onpointerdown={(e) => clipDown(e, c, 'in')} onpointermove={clipMove} onpointerup={clipUp}></span>
              <span class="h out" role="separator" aria-label="Trim the end" onpointerdown={(e) => clipDown(e, c, 'out')} onpointermove={clipMove} onpointerup={clipUp}></span>
            {/if}
          </div>
        {/each}
        {#if !ed.clips.length}<p class="none">Your clips appear here, in order. Add a video to start.</p>{/if}
        {#if ed.clips.length}<span class="head" style:left="{headX}px" aria-hidden="true"></span>{/if}
      </div>
    </div>
  </div>
  <div class="zoom"><Icon name="zoomout" size={14} /><input type="range" min="12" max="240" step="4" bind:value={zoom} aria-label="Timeline zoom" /><Icon name="zoomin" size={14} /></div>
</div>

<style>
  .tl { display: grid; gap: 6px; min-width: 0; }
  .scroll { overflow-x: auto; overflow-y: hidden; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--bg-2); }
  .track { position: relative; min-width: 100%; height: 118px; touch-action: pan-x; user-select: none; cursor: text; }
  .ruler { position: absolute; inset: 0 0 auto 0; height: 22px; border-bottom: 1px solid var(--border); }
  .ruler span { position: absolute; top: 4px; font-size: 11px; color: var(--fg-muted); padding-left: 4px; border-left: 1px solid var(--border-strong); line-height: 1; height: 14px; font-variant-numeric: tabular-nums; }
  .lane { position: absolute; inset: 28px 0 8px 0; }
  .clip { position: absolute; top: 0; bottom: 0; border-radius: 6px; border: 2px solid var(--border-strong); background-color: var(--card-bg); background-size: auto 100%; background-repeat: repeat-x; overflow: hidden; cursor: grab; box-sizing: border-box; }
  .clip.sel { border-color: var(--accent); } .clip.lift { z-index: 3; opacity: 0.85; cursor: grabbing; } .clip:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .clip.gone { background-image: repeating-linear-gradient(45deg, var(--bg-2), var(--bg-2) 8px, var(--card-bg) 8px, var(--card-bg) 16px); }
  .lbl { position: absolute; inset: auto 0 0 0; padding: 14px 14px 3px 14px; color: #fff; font-size: 12px; font-weight: 500; line-height: 1.2; background: linear-gradient(to top, rgba(10, 11, 12, 0.82), transparent); display: grid; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; pointer-events: none; }
  .lbl .d { font-weight: 400; font-size: 11px; opacity: 0.8; font-variant-numeric: tabular-nums; }
  .h { position: absolute; top: 0; bottom: 0; width: 10px; background: var(--accent); opacity: 0.9; cursor: ew-resize; touch-action: none; } .h.in { left: 0; } .h.out { right: 0; }
  .head { position: absolute; top: -28px; bottom: -8px; width: 2px; margin-left: -1px; background: var(--danger); pointer-events: none; z-index: 4; }
  .none { margin: 0; padding: 22px 8px; color: var(--fg-muted); font-size: 13px; }
  .zoom { display: inline-flex; align-items: center; gap: 8px; color: var(--fg-muted); justify-self: end; } .zoom input { width: 140px; }
</style>
