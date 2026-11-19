<script lang="ts">
  // Interactive Multitrack Timeline:
  // Tracks: T1 Text | V2 Overlay | V1 Main (Image + Video + Transition pills) | A1/A2 Audio.
  // Supports drag-and-drop from Project Media, playhead scrubbing, clip reordering, horizontal positioning,
  // trim/resize handles, zoom, and clicking transition pills between adjacent V1 clips.
  import Icon from '$lib/components/Icon.svelte';
  import { thumbUrl, fmtDuration, type Asset } from '$lib/media/assets';
  import { len, TRANSITION_TYPES, type AudioClip, type Clip, type TextOverlay } from '$lib/editor/types';
  import { loadAssetWaveform, sliceWaveformPeaks, type DecodedWaveform } from '$lib/editor/waveform';
  import type { Editor } from '$lib/editor/store.svelte';

  let { ed, zoom = $bindable(64), onaddaudio }: { ed: Editor; zoom: number; onaddaudio?: () => void } = $props();
  let lanesEl: HTMLDivElement | undefined = $state();
  let scrub = false;
  let dropTrack = $state<string | null>(null);
  let waveforms = $state<Record<string, DecodedWaveform>>({});

  // Automatically decode real PCM waveforms for every audio clip on the timeline
  $effect(() => {
    const ids = new Set<string>();
    for (const ac of ed.audioClips) {
      if (ac.asset && !ed.missing[ac.asset]) ids.add(ac.asset);
    }
    for (const aid of ids) {
      if (waveforms[aid]) continue;
      void loadAssetWaveform(aid, 240).then((wf) => {
        if (wf.peaks.length > 0) {
          waveforms = { ...waveforms, [aid]: wf };
        }
      });
    }
  });

  function audioBars(ac: AudioClip): number[] {
    const wf = waveforms[ac.asset];
    if (!wf || !wf.peaks.length) return [];
    const clipW = wOf(len(ac));
    const barCount = Math.max(8, Math.min(180, Math.round(clipW / 4.5)));
    const assetDur = wf.duration || ed.assets[ac.asset]?.duration || ac.end;
    return sliceWaveformPeaks(wf.peaks, assetDur, ac.start, ac.end, barCount, {
      volume: ac.volume,
      mute: ac.mute,
      fadeIn: ac.fade_in,
      fadeOut: ac.fade_out
    });
  }

  type DragState =
    | { kind: 'main-move' | 'main-in' | 'main-out'; id: string; x0: number; dx: number; s0: number; e0: number }
    | { kind: 'ov-move' | 'ov-in' | 'ov-out'; id: string; x0: number; dx: number; at0: number; s0: number; e0: number }
    | { kind: 'txt-move' | 'txt-in' | 'txt-out'; id: string; x0: number; dx: number; s0: number; e0: number }
    | { kind: 'aud-move' | 'aud-in' | 'aud-out'; id: string; x0: number; dx: number; at0: number; s0: number; e0: number };
  let drag = $state<DragState | null>(null);

  const PAD = 12;
  const minDur = $derived(Math.max(12, Math.max(ed.total, ed.extent) + 4));
  const trackWidth = $derived(Math.max(760, Math.round(PAD * 2 + minDur * zoom + 100)));
  const pxOf = (sec: number) => PAD + Math.max(0, sec) * zoom;
  const wOf = (dur: number) => Math.max(26, dur * zoom);
  const secOf = (px: number) => Math.max(0, (px - PAD) / zoom);
  const headX = $derived(pxOf(ed.t));
  const hasOverhang = $derived(ed.slots.length > 0 && ed.extent > ed.total + 0.05);

  const ticks = $derived.by(() => {
    const out: { x: number; label: string }[] = [];
    const every = zoom >= 140 ? 1 : zoom >= 60 ? 2 : zoom >= 28 ? 5 : 10;
    for (let s = 0; s <= minDur; s += every) out.push({ x: pxOf(s), label: fmtDuration(s) });
    return out;
  });

  function seekAt(e: PointerEvent) {
    if (!lanesEl) return;
    const r = lanesEl.getBoundingClientRect();
    ed.playing = false;
    ed.t = Math.min(Math.max(ed.total, 0), secOf(e.clientX - r.left));
  }
  function rulerDown(e: PointerEvent) {
    if ((e.target as HTMLElement).closest('.item, .tr-pill')) return;
    scrub = true;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    seekAt(e);
  }
  function rulerMove(e: PointerEvent) { if (scrub) seekAt(e); }
  function rulerUp() { scrub = false; }

  // ---- Main V1 clip drag/trim -----------------------------------------------------------------------------------------
  function mainDown(e: PointerEvent, c: Clip, kind: 'main-move' | 'main-in' | 'main-out') {
    e.stopPropagation();
    ed.select('clip', c.id);
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag = { kind, id: c.id, x0: e.clientX, dx: 0, s0: c.start, e0: c.end };
  }
  function ovDown(e: PointerEvent, c: Clip, kind: 'ov-move' | 'ov-in' | 'ov-out') {
    e.stopPropagation();
    ed.select('clip', c.id);
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag = { kind, id: c.id, x0: e.clientX, dx: 0, at0: c.at ?? 0, s0: c.start, e0: c.end };
  }
  function txtDown(e: PointerEvent, tx: TextOverlay, kind: 'txt-move' | 'txt-in' | 'txt-out') {
    e.stopPropagation();
    ed.select('text', tx.id);
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag = { kind, id: tx.id, x0: e.clientX, dx: 0, s0: tx.start, e0: tx.end };
  }
  function audDown(e: PointerEvent, ac: AudioClip, kind: 'aud-move' | 'aud-in' | 'aud-out') {
    e.stopPropagation();
    ed.select('audio', ac.id);
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag = { kind, id: ac.id, x0: e.clientX, dx: 0, at0: ac.at, s0: ac.start, e0: ac.end };
  }

  function itemMove(e: PointerEvent) {
    if (!drag) return;
    drag.dx = e.clientX - drag.x0;
    const dt = drag.dx / zoom;
    if (drag.kind === 'main-in') ed.trim(drag.id, drag.s0 + dt, null, 'drag');
    else if (drag.kind === 'main-out') ed.trim(drag.id, null, drag.e0 + dt, 'drag');
    else if (drag.kind === 'ov-move') ed.moveOverlay(drag.id, drag.at0 + dt, 'drag');
    else if (drag.kind === 'ov-in') ed.trimOverlayLeft(drag.id, dt, drag.at0, drag.s0, drag.e0, 'drag');
    else if (drag.kind === 'ov-out') ed.trim(drag.id, null, drag.e0 + dt, 'drag');
    else if (drag.kind === 'txt-move') {
      const dur = drag.e0 - drag.s0;
      const ns = Math.max(0, drag.s0 + dt);
      ed.patchText(drag.id, { start: ns, end: ns + dur }, 'drag');
    } else if (drag.kind === 'txt-in') ed.patchText(drag.id, { start: Math.min(drag.e0 - 0.1, Math.max(0, drag.s0 + dt)) }, 'drag');
    else if (drag.kind === 'txt-out') ed.patchText(drag.id, { end: Math.max(drag.s0 + 0.1, drag.e0 + dt) }, 'drag');
    else if (drag.kind === 'aud-move') ed.moveAudio(drag.id, drag.at0 + dt, undefined, 'drag');
    else if (drag.kind === 'aud-in') ed.trimAudioLeft(drag.id, dt, drag.at0, drag.s0, drag.e0, 'drag');
    else if (drag.kind === 'aud-out') ed.trimAudio(drag.id, null, drag.e0 + dt, 'drag');
  }

  function itemUp(e: PointerEvent) {
    const d = drag;
    drag = null;
    if (!d) return;
    if (d.kind === 'main-move') {
      if (Math.abs(d.dx) < 4) {
        seekAt(e);
        return;
      }
      const slots = ed.slots;
      const i = slots.findIndex((s) => s.clip.id === d.id);
      if (i < 0) return;
      const s = slots[i];
      const centre = pxOf(s.start) + wOf(s.dur) / 2 + d.dx;
      let to = 0;
      slots.forEach((o, j) => {
        if (j !== i && centre > pxOf(o.start) + wOf(o.dur) / 2) to = j + (j < i ? 1 : 0);
      });
      if (centre < pxOf(slots[0].start)) to = 0;
      ed.moveMain(d.id, to);
    }
  }

  // ---- Drag-and-drop from Project Media Panel -------------------------------------------------------------------------
  function onDragOver(e: DragEvent, lane: string) {
    if (!e.dataTransfer?.types.includes('application/x-semechka-asset')) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    dropTrack = lane;
  }
  function onDrop(e: DragEvent, lane: 'v1' | 'v2' | 'a1' | 'a2') {
    e.preventDefault();
    dropTrack = null;
    const raw = e.dataTransfer?.getData('application/x-semechka-asset');
    if (!raw || !lanesEl) return;
    try {
      const { asset, prompt, model } = JSON.parse(raw) as { asset: Asset; prompt?: string; model?: string };
      const r = lanesEl.getBoundingClientRect();
      const at = Math.max(0, secOf(e.clientX - r.left));
      if (asset.kind === 'audio') {
        ed.add([asset], { track: lane === 'a2' ? 1 : 0, at });
      } else {
        ed.add([asset], { track: lane === 'v2' ? 1 : 0, at, prompt, model });
      }
    } catch { /* invalid payload */ }
  }

  // Cycle transition quickly when clicking the transition badge between two V1 clips
  function cycleTransition(clip: Clip) {
    ed.select('clip', clip.id);
    const cur = clip.transition?.type ?? 'none';
    const order = TRANSITION_TYPES.map((t) => t.id);
    const next = order[(order.indexOf(cur) + 1) % order.length];
    ed.setTransition(clip.id, next === 'none' ? null : { type: next, duration: clip.transition?.duration ?? 0.5 });
  }

  const nameOf = (c: Clip) => c.label || ed.assets[c.asset]?.name || (c.kind === 'image' ? 'Image' : 'Video');
  const a1Clips = $derived(ed.audioClips.filter((a) => (a.track ?? 0) === 0));
  const a2Clips = $derived(ed.audioClips.filter((a) => (a.track ?? 0) > 0));
  const isSel = (kind: 'clip' | 'text' | 'audio', id: string) => ed.selection?.kind === kind && ed.selection.id === id;
</script>

<div class="tl" role="group" aria-label="Multitrack timeline" data-testid="timeline">
  <div class="tl-head">
    <span class="tiny muted">Tracks: Text · V2 Overlay · V1 Main · A1/A2 Audio</span>
    <div class="zoom">
      <Icon name="zoomout" size={13} />
      <input type="range" min="20" max="240" step="4" bind:value={zoom} aria-label="Timeline zoom" />
      <Icon name="zoomin" size={13} />
    </div>
  </div>

  <div class="tl-body">
    <div class="headers" aria-hidden="true">
      <div class="h-ruler">Time</div>
      <div class="h-lane txt">
        <span>T1 Text</span>
        <button type="button" class="mini" onclick={() => ed.addText()} title="Add text overlay" data-testid="lane-add-text">+</button>
      </div>
      <div class="h-lane v2"><span>V2 Overlay</span></div>
      <div class="h-lane v1"><span>V1 Main</span></div>
      <div class="h-lane aud">
        <span>A1 Audio</span>
        {#if onaddaudio}<button type="button" class="mini" onclick={onaddaudio} title="Add audio track" data-testid="lane-add-audio">+</button>{/if}
      </div>
      {#if a2Clips.length}
        <div class="h-lane aud"><span>A2 Audio</span></div>
      {/if}
    </div>

    <div class="scroll">
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        class="lanes"
        bind:this={lanesEl}
        style:width="{trackWidth}px"
        onpointerdown={rulerDown}
        onpointermove={rulerMove}
        onpointerup={rulerUp}
      >
        <!-- Time Ruler -->
        <div class="ruler" aria-hidden="true">
          {#each ticks as tk (tk.x)}
            <span style:left="{tk.x}px">{tk.label}</span>
          {/each}
        </div>

        <!-- T1: Text Overlays -->
        <div class="lane txt" data-testid="track-text">
          {#each ed.texts as tx (tx.id)}
            <div
              class="item titem"
              class:sel={isSel('text', tx.id)}
              style:left="{pxOf(tx.start)}px"
              style:width="{wOf(tx.end - tx.start)}px"
              role="button"
              tabindex="0"
              data-testid="text-clip"
              onpointerdown={(e) => txtDown(e, tx, 'txt-move')}
              onpointermove={itemMove}
              onpointerup={itemUp}
              onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); ed.select('text', tx.id); } }}
            >
              <span class="it-txt">T · {tx.text}</span>
              {#if isSel('text', tx.id)}
                <span class="h in" role="separator" aria-label="Trim text start" onpointerdown={(e) => txtDown(e, tx, 'txt-in')} onpointermove={itemMove} onpointerup={itemUp}></span>
                <span class="h out" role="separator" aria-label="Trim text end" onpointerdown={(e) => txtDown(e, tx, 'txt-out')} onpointermove={itemMove} onpointerup={itemUp}></span>
              {/if}
            </div>
          {/each}
        </div>

        <!-- V2: Overlay Track (PiP / B-Roll images & videos) -->
        <div
          class="lane v2"
          class:drop={dropTrack === 'v2'}
          data-testid="track-v2"
          ondragover={(e) => onDragOver(e, 'v2')}
          ondragleave={() => { if (dropTrack === 'v2') dropTrack = null; }}
          ondrop={(e) => onDrop(e, 'v2')}
        >
          {#each ed.overlayClips as c (c.id)}
            <div
              class="item v2item"
              class:sel={isSel('clip', c.id)}
              style:left="{pxOf(c.at ?? 0)}px"
              style:width="{wOf(len(c))}px"
              style:background-image={ed.missing[c.asset] ? undefined : `url(${thumbUrl({ id: c.asset })})`}
              role="button"
              tabindex="0"
              data-testid="overlay-clip"
              onpointerdown={(e) => ovDown(e, c, 'ov-move')}
              onpointermove={itemMove}
              onpointerup={itemUp}
              onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); ed.select('clip', c.id); } }}
            >
              <span class="lbl"><span>{nameOf(c)}</span><span class="d">{len(c).toFixed(1)}s</span></span>
              {#if isSel('clip', c.id)}
                <span class="h in" role="separator" aria-label="Trim overlay start" onpointerdown={(e) => ovDown(e, c, 'ov-in')} onpointermove={itemMove} onpointerup={itemUp}></span>
                <span class="h out" role="separator" aria-label="Trim overlay end" onpointerdown={(e) => ovDown(e, c, 'ov-out')} onpointermove={itemMove} onpointerup={itemUp}></span>
              {/if}
            </div>
          {/each}
        </div>

        <!-- V1: Main Visual Track (Images + Videos + Transitions) -->
        <div
          class="lane v1"
          class:drop={dropTrack === 'v1'}
          data-testid="track-v1"
          ondragover={(e) => onDragOver(e, 'v1')}
          ondragleave={() => { if (dropTrack === 'v1') dropTrack = null; }}
          ondrop={(e) => onDrop(e, 'v1')}
        >
          {#each ed.slots as slot, si (slot.clip.id)}
            {@const c = slot.clip}
            {@const gone = !!ed.missing[c.asset]}
            {@const dragging = drag?.id === c.id && drag.kind === 'main-move' ? drag.dx : 0}
            <div
              class="item v1item"
              class:img={c.kind === 'image'}
              class:sel={isSel('clip', c.id)}
              class:gone
              class:lift={dragging !== 0}
              style:left="{pxOf(slot.start)}px"
              style:width="{wOf(slot.dur)}px"
              style:transform={dragging ? `translateX(${dragging}px)` : undefined}
              style:background-image={gone ? undefined : `url(${thumbUrl({ id: c.asset })})`}
              role="button"
              tabindex="0"
              aria-pressed={isSel('clip', c.id)}
              data-testid="clip"
              data-kind={c.kind}
              onpointerdown={(e) => mainDown(e, c, 'main-move')}
              onpointermove={itemMove}
              onpointerup={itemUp}
              onkeydown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); ed.select('clip', c.id); }
                else if (e.altKey && e.key === 'ArrowLeft') { e.preventDefault(); ed.moveMain(c.id, si - 1); }
                else if (e.altKey && e.key === 'ArrowRight') { e.preventDefault(); ed.moveMain(c.id, si + 1); }
              }}
            >
              <span class="ktag">{c.kind === 'image' ? 'IMG' : 'VID'}</span>
              <span class="lbl">
                <span>{nameOf(c)}</span>
                <span class="d">{slot.dur.toFixed(1)}s{c.mute && c.kind === 'video' ? ' · muted' : ''}</span>
              </span>
              {#if isSel('clip', c.id)}
                {#if c.kind === 'video'}
                  <span class="h in" role="separator" aria-label="Trim start" onpointerdown={(e) => mainDown(e, c, 'main-in')} onpointermove={itemMove} onpointerup={itemUp}></span>
                {/if}
                <span class="h out" role="separator" aria-label="Trim end" onpointerdown={(e) => mainDown(e, c, 'main-out')} onpointermove={itemMove} onpointerup={itemUp}></span>
              {/if}
            </div>

            {#if si > 0}
              <button
                type="button"
                class="tr-pill"
                class:on={slot.trType !== 'none'}
                style:left="{pxOf(slot.start + slot.trDur / 2)}px"
                title={slot.trType === 'none' ? 'Add transition (click to cycle)' : `Transition: ${slot.trType} (${slot.trDur}s) — click to cycle`}
                onclick={(e) => { e.stopPropagation(); cycleTransition(c); }}
                data-testid="transition-pill"
              >
                {slot.trType === 'none' ? '+' : slot.trType.replace('fadeblack', 'FB').replace('crossfade', 'XF').replace('wipeleft', 'WL').replace('wiperight', 'WR').replace('slideleft', 'SL').replace('slideright', 'SR')}
              </button>
            {/if}
          {/each}
          {#if !ed.slots.length}
            <p class="none">Drop generated images or videos here, or click <strong>Add to Timeline</strong>.</p>
          {/if}
        </div>

        <!-- A1: Audio Track 1 -->
        <div
          class="lane aud"
          class:drop={dropTrack === 'a1'}
          data-testid="track-a1"
          ondragover={(e) => onDragOver(e, 'a1')}
          ondragleave={() => { if (dropTrack === 'a1') dropTrack = null; }}
          ondrop={(e) => onDrop(e, 'a1')}
        >
          {#each a1Clips as ac (ac.id)}
            {@const bars = audioBars(ac)}
            <div
              class="item aitem"
              class:sel={isSel('audio', ac.id)}
              class:muted-clip={ac.mute}
              style:left="{pxOf(ac.at)}px"
              style:width="{wOf(len(ac))}px"
              role="button"
              tabindex="0"
              data-testid="audio-clip"
              onpointerdown={(e) => audDown(e, ac, 'aud-move')}
              onpointermove={itemMove}
              onpointerup={itemUp}
              onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); ed.select('audio', ac.id); } }}
            >
              {#if bars.length}
                <div class="wf" data-testid="audio-waveform" data-bars={bars.length} aria-hidden="true">
                  {#each bars as b, bi (bi)}
                    <span class="wf-bar" style:height="{Math.max(10, Math.round(b * 92))}%"></span>
                  {/each}
                </div>
              {/if}
              <span class="it-txt">♪ {ac.label || 'Audio'} · {len(ac).toFixed(1)}s{ac.mute ? ' (muted)' : ''}</span>
              {#if isSel('audio', ac.id)}
                <span class="h in" role="separator" aria-label="Trim audio start" onpointerdown={(e) => audDown(e, ac, 'aud-in')} onpointermove={itemMove} onpointerup={itemUp}></span>
                <span class="h out" role="separator" aria-label="Trim audio end" onpointerdown={(e) => audDown(e, ac, 'aud-out')} onpointermove={itemMove} onpointerup={itemUp}></span>
              {/if}
            </div>
          {/each}
        </div>

        <!-- A2: Audio Track 2 (shown when used) -->
        {#if a2Clips.length}
          <div
            class="lane aud"
            class:drop={dropTrack === 'a2'}
            data-testid="track-a2"
            ondragover={(e) => onDragOver(e, 'a2')}
            ondragleave={() => { if (dropTrack === 'a2') dropTrack = null; }}
            ondrop={(e) => onDrop(e, 'a2')}
          >
            {#each a2Clips as ac (ac.id)}
              {@const bars = audioBars(ac)}
              <div
                class="item aitem"
                class:sel={isSel('audio', ac.id)}
                class:muted-clip={ac.mute}
                style:left="{pxOf(ac.at)}px"
                style:width="{wOf(len(ac))}px"
                role="button"
                tabindex="0"
                data-testid="audio-clip"
                onpointerdown={(e) => audDown(e, ac, 'aud-move')}
                onpointermove={itemMove}
                onpointerup={itemUp}
              >
                {#if bars.length}
                  <div class="wf" data-testid="audio-waveform" data-bars={bars.length} aria-hidden="true">
                    {#each bars as b, bi (bi)}
                      <span class="wf-bar" style:height="{Math.max(10, Math.round(b * 92))}%"></span>
                    {/each}
                  </div>
                {/if}
                <span class="it-txt">♪ {ac.label || 'Audio'} · {len(ac).toFixed(1)}s{ac.mute ? ' (muted)' : ''}</span>
                {#if isSel('audio', ac.id)}
                  <span class="h in" role="separator" aria-label="Trim audio start" onpointerdown={(e) => audDown(e, ac, 'aud-in')} onpointermove={itemMove} onpointerup={itemUp}></span>
                  <span class="h out" role="separator" aria-label="Trim audio end" onpointerdown={(e) => audDown(e, ac, 'aud-out')} onpointermove={itemMove} onpointerup={itemUp}></span>
                {/if}
              </div>
            {/each}
          </div>
        {/if}

        <!-- Export end boundary marker when overlays/texts/audio overhang V1 Main -->
        {#if hasOverhang}
          <span class="end-mark" style:left="{pxOf(ed.total)}px" title={`Export ends at ${fmtDuration(ed.total, true)} (end of V1 Main)`} aria-hidden="true"></span>
        {/if}

        <!-- Global Playhead -->
        <span class="head" style:left="{headX}px" aria-hidden="true"></span>
      </div>
    </div>
  </div>
</div>

<style>
  .tl { display: grid; gap: 6px; min-width: 0; }
  .tl-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .zoom { display: inline-flex; align-items: center; gap: 6px; color: var(--fg-muted); } .zoom input { width: 120px; }
  .tl-body { display: grid; grid-template-columns: 96px minmax(0, 1fr); border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--bg-2); overflow: hidden; }
  .headers { display: grid; background: var(--card-bg); border-right: 1px solid var(--border); user-select: none; }
  .h-ruler { height: 24px; padding: 0 8px; display: flex; align-items: center; font-size: 11px; color: var(--fg-muted); border-bottom: 1px solid var(--border); }
  .h-lane { display: flex; align-items: center; justify-content: space-between; gap: 4px; padding: 0 8px; font-size: 11.5px; font-weight: 600; color: var(--fg-2); border-bottom: 1px solid var(--border); }
  .h-lane:last-child { border-bottom: none; }
  .h-lane.txt { height: 36px; }
  .h-lane.v2 { height: 42px; }
  .h-lane.v1 { height: 64px; }
  .h-lane.aud { height: 38px; }
  .mini { all: unset; width: 18px; height: 18px; border-radius: 4px; border: 1px solid var(--border); display: grid; place-items: center; font-size: 13px; cursor: pointer; color: var(--fg-muted); }
  .mini:hover { background: var(--hover); color: var(--fg); }

  .scroll { overflow-x: auto; overflow-y: hidden; }
  .lanes { position: relative; min-width: 100%; user-select: none; cursor: text; }
  .ruler { position: relative; height: 24px; border-bottom: 1px solid var(--border); }
  .ruler span { position: absolute; top: 5px; font-size: 10.5px; color: var(--fg-muted); padding-left: 4px; border-left: 1px solid var(--border-strong); line-height: 1; height: 14px; font-variant-numeric: tabular-nums; }

  .lane { position: relative; border-bottom: 1px solid var(--border); }
  .lane:last-of-type { border-bottom: none; }
  .lane.txt { height: 36px; }
  .lane.v2 { height: 42px; }
  .lane.v1 { height: 64px; }
  .lane.aud { height: 38px; }
  .lane.drop { background: color-mix(in srgb, var(--accent) 14%, transparent); }

  .item { position: absolute; top: 4px; bottom: 4px; border-radius: 6px; border: 2px solid var(--border-strong); box-sizing: border-box; overflow: hidden; cursor: grab; display: flex; align-items: center; }
  .item.sel { border-color: var(--accent); z-index: 3; }
  .item.lift { z-index: 4; opacity: 0.85; cursor: grabbing; }
  .item:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .v1item, .v2item { background-color: var(--card-bg); background-size: auto 100%; background-repeat: repeat-x; }
  .v1item.img { border-color: color-mix(in srgb, var(--accent) 50%, var(--border-strong)); }
  .v2item { border-color: #2b93a8; }
  .titem { background: color-mix(in srgb, #6d5ce7 24%, var(--card-bg)); border-color: #7c6df0; padding: 0 10px; }
  .aitem { background: color-mix(in srgb, #146a4a 26%, var(--card-bg)); border-color: #27a875; padding: 0 8px; }
  .aitem.muted-clip { opacity: 0.5; }
  .wf { position: absolute; inset: 2px 4px; display: flex; align-items: center; justify-content: space-between; gap: 1.5px; pointer-events: none; z-index: 0; }
  .wf-bar { flex: 1 1 0; min-width: 1.5px; max-width: 4px; border-radius: 1.5px; background: color-mix(in srgb, #35d494 72%, #1b8c60); opacity: 0.78; }
  .aitem .it-txt { position: relative; z-index: 1; text-shadow: 0 1px 2px rgba(0, 0, 0, 0.75); }
  .item.gone { background-image: repeating-linear-gradient(45deg, var(--bg-2), var(--bg-2) 8px, var(--card-bg) 8px, var(--card-bg) 16px); }

  .ktag { position: absolute; left: 5px; top: 3px; font-size: 9.5px; font-weight: 700; padding: 1px 4px; border-radius: 3px; background: rgba(0, 0, 0, 0.72); color: #f2f2f2; pointer-events: none; }
  .lbl { position: absolute; inset: auto 0 0 0; padding: 10px 10px 2px; color: #fff; font-size: 11.5px; font-weight: 500; line-height: 1.2; background: linear-gradient(to top, rgba(10, 11, 12, 0.85), transparent); display: flex; justify-content: space-between; gap: 6px; pointer-events: none; }
  .lbl span:first-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .lbl .d { font-weight: 400; font-size: 10.5px; opacity: 0.85; font-variant-numeric: tabular-nums; flex: none; }
  .it-txt { font-size: 11.5px; font-weight: 500; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; pointer-events: none; }

  .tr-pill { all: unset; position: absolute; top: 13px; transform: translate(-50%, -50%); z-index: 5; min-width: 18px; height: 16px; padding: 0 5px; display: inline-flex; align-items: center; justify-content: center; font-size: 9px; font-weight: 700; border-radius: 999px; background: var(--surface); color: var(--fg-muted); border: 1px solid var(--border-strong); cursor: pointer; box-shadow: 0 1px 4px rgba(0, 0, 0, 0.35); }
  .tr-pill:hover { color: var(--fg); border-color: var(--accent); }
  .tr-pill.on { background: var(--accent); color: #fff; border-color: transparent; }

  @media (max-height: 850px) {
    .h-lane.txt, .lane.txt { height: 30px; }
    .h-lane.v2, .lane.v2 { height: 34px; }
    .h-lane.v1, .lane.v1 { height: 52px; }
    .h-lane.aud, .lane.aud { height: 30px; }
  }

  .h { position: absolute; top: 0; bottom: 0; width: 9px; background: var(--accent); opacity: 0.92; cursor: ew-resize; touch-action: none; }
  .h.in { left: 0; }
  .h.out { right: 0; }
  .end-mark { position: absolute; top: 24px; bottom: 0; width: 0; border-left: 1.5px dashed var(--fg-muted); opacity: 0.55; pointer-events: none; z-index: 5; }
  .head { position: absolute; top: 0; bottom: 0; width: 2px; margin-left: -1px; background: var(--danger); pointer-events: none; z-index: 6; }
  .none { margin: 0; padding: 20px 12px; color: var(--fg-muted); font-size: 12.5px; }
</style>
