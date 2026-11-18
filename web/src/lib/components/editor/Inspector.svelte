<script lang="ts">
  // Inspector: the selected clip (its part of the file, volume, turn, mirror, crop) and the project as a whole (shape, fit, frame rate).
  import Icon from '$lib/components/Icon.svelte';
  import { fmtDuration } from '$lib/media/assets';
  import { len } from '$lib/editor/types';
  import type { Editor } from '$lib/editor/store.svelte';
  import { ASPECTS, rotated } from '$lib/editor/geometry';

  let { ed }: { ed: Editor } = $props();
  const c = $derived(ed.selected);
  const a = $derived(c ? ed.assets[c.asset] : null);
  const dim = $derived(c ? ed.dim(c.asset) : null);
  const full = $derived(dim && c ? rotated(dim, c.rotate) : null);
  const SHAPES: [string, number | null][] = [['Full frame', null], ['16:9', 16 / 9], ['9:16', 9 / 16], ['1:1', 1], ['4:3', 4 / 3]];
  const num = (e: Event) => Number((e.currentTarget as HTMLInputElement).value);
  function setCrop(k: 'x' | 'y' | 'w' | 'h', v: number) {
    if (!c || !full || !Number.isFinite(v)) return;
    const cur = c.crop ?? { x: 0, y: 0, w: full.w, h: full.h };
    const next = { ...cur, [k]: Math.round(v) };
    next.w = Math.max(16, Math.min(next.w, full.w)); next.h = Math.max(16, Math.min(next.h, full.h));
    next.x = Math.max(0, Math.min(next.x, full.w - next.w)); next.y = Math.max(0, Math.min(next.y, full.h - next.h));
    ed.patch(c.id, { crop: next.x === 0 && next.y === 0 && next.w >= full.w && next.h >= full.h ? null : next }, 'crop');
  }
  const here = $derived(ed.at(ed.t));
</script>

<div class="insp">
  {#if c}
    <section aria-label="Selected clip">
      <div class="h"><h3>Clip</h3><span class="tiny muted">{fmtDuration(len(c), true)} on the timeline</span></div>
      <label class="f"><span>Name</span><input class="input" value={c.label} maxlength="120" oninput={(e) => ed.patch(c.id, { label: e.currentTarget.value }, 'label')} /></label>
      <div class="two">
        <label class="f"><span>Starts at (s)</span><input class="input" type="number" min="0" step="0.1" max={a?.duration ?? undefined} value={c.start} onchange={(e) => ed.trim(c.id, num(e), null, 'in')} data-testid="in" /></label>
        <label class="f"><span>Ends at (s)</span><input class="input" type="number" min="0" step="0.1" max={a?.duration ?? undefined} value={c.end} onchange={(e) => ed.trim(c.id, null, num(e), 'out')} data-testid="out" /></label>
      </div>
      <div class="row">
        <button type="button" class="btn sm" disabled={!here || here.i !== ed.clips.findIndex((x) => x.id === c.id)} onclick={() => here && ed.trim(c.id, here.local, null, 'in')}>Start at playhead</button>
        <button type="button" class="btn sm" disabled={!here || here.i !== ed.clips.findIndex((x) => x.id === c.id)} onclick={() => here && ed.trim(c.id, null, here.local, 'out')}>End at playhead</button>
      </div>
      {#if a?.duration}<p class="tiny muted">The file is {fmtDuration(a.duration, true)} long.</p>{/if}

      <label class="f"><span>Volume <b>{Math.round(c.volume * 100)}%</b></span><input type="range" min="0" max="2" step="0.05" value={c.volume} oninput={(e) => ed.patch(c.id, { volume: num(e) }, 'vol')} disabled={c.mute} aria-label="Clip volume" /></label>
      <label class="chk"><input type="checkbox" checked={c.mute} onchange={(e) => ed.patch(c.id, { mute: e.currentTarget.checked })} /> Mute this clip</label>
      {#if a && a.media && a.media.audio === false}<p class="tiny muted">This file has no sound; the clip plays silently.</p>{/if}

      <div class="row">
        <button type="button" class="btn sm" onclick={() => ed.rotate(c.id, -90)} aria-label="Turn left"><Icon name="rotate" size={14} /> Turn left</button>
        <button type="button" class="btn sm" onclick={() => ed.rotate(c.id, 90)} aria-label="Turn right"><Icon name="rotate" size={14} /> Turn right</button>
        <button type="button" class="btn sm" class:on={c.flip} aria-pressed={c.flip} onclick={() => ed.patch(c.id, { flip: !c.flip })}><Icon name="flip" size={14} /> Mirror</button>
      </div>

      <fieldset>
        <legend>Crop</legend>
        <div class="chips" role="group" aria-label="Crop to a shape">
          {#each SHAPES as [lbl, r] (lbl)}<button type="button" class="chip" onclick={() => ed.cropTo(c.id, r)}>{lbl}</button>{/each}
        </div>
        {#if full}
          <div class="four">
            {#each [['x', 'Left'], ['y', 'Top'], ['w', 'Width'], ['h', 'Height']] as [k, l] (k)}
              <label class="f"><span>{l}</span><input class="input" type="number" step="2" min="0" value={(c.crop ?? { x: 0, y: 0, w: full.w, h: full.h })[k as 'x']} onchange={(e) => setCrop(k as 'x', num(e))} /></label>
            {/each}
          </div>
          <p class="tiny muted">Picture is {full.w} × {full.h}{c.crop ? `; keeping ${c.crop.w} × ${c.crop.h}` : ''}.</p>
        {/if}
      </fieldset>
    </section>
  {:else}
    <p class="muted small">Select a clip on the timeline to trim it, change its volume, turn or crop it.</p>
  {/if}

  <section aria-label="Project">
    <div class="h"><h3>Project</h3></div>
    <label class="f"><span>Shape of the video</span>
      <select class="input" value={ed.doc.canvas.aspect} onchange={(e) => ed.setCanvas({ aspect: e.currentTarget.value as any })}>
        <option value="source">Same as the first clip</option>
        {#each Object.keys(ASPECTS) as k (k)}<option value={k}>{k}</option>{/each}
      </select></label>
    <label class="f"><span>When a clip has another shape</span>
      <select class="input" value={ed.doc.canvas.fit} onchange={(e) => ed.setCanvas({ fit: e.currentTarget.value as any })}>
        <option value="contain">Fit inside, with black bars</option><option value="cover">Fill the frame, trimming the edges</option><option value="stretch">Stretch to fill</option>
      </select></label>
    <label class="f"><span>Frame rate</span>
      <select class="input" value={ed.doc.canvas.fps ?? 0} onchange={(e) => ed.setCanvas({ fps: Number(e.currentTarget.value) || null })}>
        <option value={0}>Automatic (30)</option>{#each [24, 25, 30, 50, 60] as f (f)}<option value={f}>{f} fps</option>{/each}
      </select></label>
  </section>
</div>

<style>
  .insp { display: grid; gap: 18px; align-content: start; min-width: 0; }
  section { display: grid; gap: 10px; } .h { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; } h3 { margin: 0; font-size: 14px; }
  .f { display: grid; gap: 4px; min-width: 0; } .f > span { font-size: 12.5px; color: var(--fg-muted); } .f b { color: var(--fg); font-weight: 600; margin-left: 4px; }
  .two { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; } .four { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px; }
  .row { display: flex; gap: 6px; flex-wrap: wrap; } .chk { display: flex; align-items: center; gap: 8px; font-size: 13.5px; }
  fieldset { border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 8px 10px 10px; margin: 0; display: grid; gap: 8px; min-width: 0; } legend { font-size: 13px; font-weight: 600; padding: 0 4px; }
  .chips { display: flex; gap: 5px; flex-wrap: wrap; }
  .chip { all: unset; box-sizing: border-box; cursor: pointer; padding: 2px 10px; min-height: 26px; display: inline-flex; align-items: center; border-radius: 13px; border: 1px solid var(--border-strong); font-size: 12px; font-weight: 500; }
  .chip:hover { background: var(--hover); } .chip:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .btn.on { background: var(--hover); border-color: var(--accent); }
  p { margin: 0; }
</style>
