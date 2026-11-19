<script lang="ts">
  // Context-aware Video Studio Properties Inspector:
  // Inspects the selected Visual Clip (image or video: duration/trim, transform scale/x/y/opacity, rotate/flip, crop,
  // transition, AI prompt metadata), Text Overlay (font, size, weight, color, backdrop, align, x/y, timing, animation),
  // Audio Clip (track, timeline offset, trim, volume, mute, fade-in/out), plus Project Canvas settings.
  import Icon from '$lib/components/Icon.svelte';
  import { fmtDuration } from '$lib/media/assets';
  import { len, TRANSITION_TYPES, type FontId, type TextAnim, type TransitionType } from '$lib/editor/types';
  import type { Editor } from '$lib/editor/store.svelte';
  import { ASPECTS, rotated } from '$lib/editor/geometry';

  let { ed }: { ed: Editor } = $props();
  const c = $derived(ed.selected);
  const tx = $derived(ed.selectedText);
  const ac = $derived(ed.selectedAudio);
  const a = $derived(c ? ed.assets[c.asset] : null);
  const dim = $derived(c ? ed.dim(c.asset) : null);
  const full = $derived(dim && c ? rotated(dim, c.rotate) : null);

  const mainSlot = $derived(c && (c.track ?? 0) === 0 ? ed.slots.find((s) => s.clip.id === c.id) ?? null : null);
  const canTransition = $derived(Boolean(mainSlot && mainSlot.mainIndex > 0));

  const SHAPES: [string, number | null][] = [['Full', null], ['16:9', 16 / 9], ['9:16', 9 / 16], ['1:1', 1], ['4:3', 4 / 3]];
  const ANIMS: { id: TextAnim; label: string }[] = [
    { id: 'none', label: 'None' },
    { id: 'fade', label: 'Fade' },
    { id: 'slide_up', label: 'Slide up' },
    { id: 'slide_down', label: 'Slide down' }
  ];
  const num = (e: Event) => Number((e.currentTarget as HTMLInputElement).value);

  function setCrop(k: 'x' | 'y' | 'w' | 'h', v: number) {
    if (!c || !full || !Number.isFinite(v)) return;
    const cur = c.crop ?? { x: 0, y: 0, w: full.w, h: full.h };
    const next = { ...cur, [k]: Math.round(v) };
    next.w = Math.max(16, Math.min(next.w, full.w));
    next.h = Math.max(16, Math.min(next.h, full.h));
    next.x = Math.max(0, Math.min(next.x, full.w - next.w));
    next.y = Math.max(0, Math.min(next.y, full.h - next.h));
    ed.patch(c.id, { crop: next.x === 0 && next.y === 0 && next.w >= full.w && next.h >= full.h ? null : next }, 'crop');
  }
</script>

<div class="insp" data-testid="studio-inspector">
  {#if c}
    <section aria-label="Selected clip" data-testid="inspector-clip">
      <div class="h">
        <h3>{c.kind === 'image' ? 'Image Clip' : 'Video Clip'}</h3>
        <span class="tiny muted">{fmtDuration(len(c), true)}</span>
      </div>

      <label class="f">
        <span>Name</span>
        <input class="input" value={c.label} maxlength="120" oninput={(e) => ed.patch(c.id, { label: e.currentTarget.value }, 'label')} />
      </label>

      <div class="two">
        <label class="f">
          <span>Track</span>
          <select class="input" value={c.track ?? 0} onchange={(e) => ed.setClipTrack(c.id, Number(e.currentTarget.value) as 0 | 1)}>
            <option value={0}>V1 Main</option>
            <option value={1}>V2 Overlay</option>
          </select>
        </label>
        {#if (c.track ?? 0) > 0}
          <label class="f">
            <span>Timeline start (s)</span>
            <input class="input" type="number" min="0" step="0.1" value={c.at ?? 0} onchange={(e) => ed.moveOverlay(c.id, num(e), 'ovat')} />
          </label>
        {:else if c.kind === 'image'}
          <label class="f">
            <span>Duration (s)</span>
            <input class="input" type="number" min="0.1" max="120" step="0.1" value={c.end} onchange={(e) => ed.trim(c.id, 0, num(e), 'dur')} data-testid="clip-duration" />
          </label>
        {/if}
      </div>

      {#if c.kind === 'image' && (c.track ?? 0) > 0}
        <label class="f">
          <span>Duration (s)</span>
          <input class="input" type="number" min="0.1" max="120" step="0.1" value={c.end} onchange={(e) => ed.trim(c.id, 0, num(e), 'dur')} data-testid="clip-duration" />
        </label>
      {/if}

      {#if c.kind === 'video'}
        <div class="two">
          <label class="f"><span>Trim in (s)</span><input class="input" type="number" min="0" step="0.1" max={a?.duration ?? undefined} value={c.start} onchange={(e) => ed.trim(c.id, num(e), null, 'in')} data-testid="in" /></label>
          <label class="f"><span>Trim out (s)</span><input class="input" type="number" min="0" step="0.1" max={a?.duration ?? undefined} value={c.end} onchange={(e) => ed.trim(c.id, null, num(e), 'out')} data-testid="out" /></label>
        </div>
        {#if a?.duration}<p class="tiny muted">Source file: {fmtDuration(a.duration, true)}</p>{/if}
        <label class="f"><span>Volume <b>{Math.round(c.volume * 100)}%</b></span><input type="range" min="0" max="2" step="0.05" value={c.volume} oninput={(e) => ed.patch(c.id, { volume: num(e) }, 'vol')} disabled={c.mute} /></label>
        <label class="chk"><input type="checkbox" checked={c.mute} onchange={(e) => ed.patch(c.id, { mute: e.currentTarget.checked })} /> Mute clip audio</label>
      {/if}

      {#if canTransition}
        <fieldset data-testid="inspector-transition">
          <legend>Transition In</legend>
          <div class="two">
            <label class="f">
              <span>Style</span>
              <select
                class="input"
                value={c.transition?.type ?? 'none'}
                onchange={(e) => {
                  const t = e.currentTarget.value as TransitionType;
                  ed.setTransition(c.id, t === 'none' ? null : { type: t, duration: c.transition?.duration ?? 0.5 });
                }}
                data-testid="transition-type"
              >
                {#each TRANSITION_TYPES as tr (tr.id)}<option value={tr.id}>{tr.label}</option>{/each}
              </select>
            </label>
            {#if c.transition && c.transition.type !== 'none'}
              <label class="f">
                <span>Duration (s)</span>
                <input
                  class="input"
                  type="number"
                  min="0.1"
                  max="2.5"
                  step="0.1"
                  value={c.transition.duration}
                  onchange={(e) => ed.setTransition(c.id, { type: c.transition!.type, duration: num(e) })}
                  data-testid="transition-duration"
                />
              </label>
            {/if}
          </div>
          {#if mainSlot && c.transition && c.transition.type !== 'none' && mainSlot.trDur < c.transition.duration - 0.01}
            <p class="tiny muted">Applied as {mainSlot.trDur.toFixed(2)}s (capped to 45% of the shorter adjacent clip).</p>
          {/if}
        </fieldset>
      {/if}

      <fieldset>
        <legend>Transform</legend>
        <label class="f"><span>Scale <b>{Math.round(c.scale * 100)}%</b></span><input type="range" min="0.15" max="3" step="0.05" value={c.scale} oninput={(e) => ed.patch(c.id, { scale: num(e) }, 'scale')} data-testid="clip-scale" /></label>
        <div class="two">
          <label class="f"><span>Pos X <b>{Math.round(c.x * 100)}%</b></span><input type="range" min="-1" max="1" step="0.02" value={c.x} oninput={(e) => ed.patch(c.id, { x: num(e) }, 'posx')} /></label>
          <label class="f"><span>Pos Y <b>{Math.round(c.y * 100)}%</b></span><input type="range" min="-1" max="1" step="0.02" value={c.y} oninput={(e) => ed.patch(c.id, { y: num(e) }, 'posy')} /></label>
        </div>
        <label class="f"><span>Opacity <b>{Math.round(c.opacity * 100)}%</b></span><input type="range" min="0" max="1" step="0.05" value={c.opacity} oninput={(e) => ed.patch(c.id, { opacity: num(e) }, 'opac')} /></label>
        <div class="row">
          <button type="button" class="btn sm" onclick={() => ed.rotate(c.id, -90)}><Icon name="rotate" size={13} /> Left</button>
          <button type="button" class="btn sm" onclick={() => ed.rotate(c.id, 90)}><Icon name="rotate" size={13} /> Right</button>
          <button type="button" class="btn sm" class:on={c.flip} onclick={() => ed.patch(c.id, { flip: !c.flip })}><Icon name="flip" size={13} /> Flip</button>
          <button type="button" class="btn sm ghost" onclick={() => ed.patch(c.id, { scale: 1, x: 0, y: 0, opacity: 1, rotate: 0, flip: false })}>Reset</button>
        </div>
      </fieldset>

      <fieldset>
        <legend>Crop</legend>
        <div class="chips">
          {#each SHAPES as [lbl, r] (lbl)}<button type="button" class="chip" onclick={() => ed.cropTo(c.id, r)}>{lbl}</button>{/each}
        </div>
        {#if full}
          <div class="four">
            {#each [['x', 'X'], ['y', 'Y'], ['w', 'W'], ['h', 'H']] as [k, l] (k)}
              <label class="f"><span>{l}</span><input class="input" type="number" step="2" min="0" value={(c.crop ?? { x: 0, y: 0, w: full.w, h: full.h })[k as 'x']} onchange={(e) => setCrop(k as 'x', num(e))} /></label>
            {/each}
          </div>
        {/if}
      </fieldset>

      {#if c.prompt || c.model}
        <div class="ai-meta">
          <span class="tiny muted"><strong>AI Metadata</strong>{c.model ? ` · ${c.model}` : ''}</span>
          {#if c.prompt}<p class="tiny">{c.prompt}</p>{/if}
        </div>
      {/if}
    </section>

  {:else if tx}
    <section aria-label="Selected text overlay" data-testid="inspector-text">
      <div class="h">
        <h3>Text Overlay</h3>
        <button type="button" class="btn sm ghost" onclick={() => ed.removeText(tx.id)} aria-label="Delete text"><Icon name="trash" size={13} /></button>
      </div>
      <label class="f">
        <span>Text</span>
        <textarea class="input" rows="2" maxlength="300" value={tx.text} oninput={(e) => ed.patchText(tx.id, { text: e.currentTarget.value }, 'txt')} data-testid="text-content"></textarea>
      </label>

      <div class="two">
        <label class="f">
          <span>Font</span>
          <select class="input" value={tx.font} onchange={(e) => ed.patchText(tx.id, { font: e.currentTarget.value as FontId })} data-testid="text-font">
            {#each ed.fonts as f (f.id)}<option value={f.id}>{f.label}</option>{/each}
          </select>
        </label>
        <label class="f">
          <span>Weight</span>
          <select class="input" value={tx.weight} onchange={(e) => ed.patchText(tx.id, { weight: e.currentTarget.value as 'normal' | 'bold' })}>
            <option value="bold">Bold</option>
            <option value="normal">Regular</option>
          </select>
        </label>
      </div>

      <div class="two">
        <label class="f"><span>Size <b>{tx.size}px</b></span><input type="range" min="16" max="140" step="2" value={tx.size} oninput={(e) => ed.patchText(tx.id, { size: num(e) }, 'tsize')} data-testid="text-size" /></label>
        <label class="f">
          <span>Align</span>
          <select class="input" value={tx.align} onchange={(e) => ed.patchText(tx.id, { align: e.currentTarget.value as any })}>
            <option value="left">Left</option>
            <option value="center">Center</option>
            <option value="right">Right</option>
          </select>
        </label>
      </div>

      <div class="two">
        <label class="f"><span>Color</span><input class="input col" type="color" value={tx.color} oninput={(e) => ed.patchText(tx.id, { color: e.currentTarget.value }, 'tcol')} data-testid="text-color" /></label>
        <label class="f">
          <span>Backdrop</span>
          <div class="bgrow">
            <input type="checkbox" checked={!!tx.bg} onchange={(e) => ed.patchText(tx.id, { bg: e.currentTarget.checked ? '#000000' : null })} />
            {#if tx.bg}<input class="input col" type="color" value={tx.bg} oninput={(e) => ed.patchText(tx.id, { bg: e.currentTarget.value }, 'tbg')} />{/if}
          </div>
        </label>
      </div>

      <div class="two">
        <label class="f"><span>Pos X <b>{Math.round(tx.x * 100)}%</b></span><input type="range" min="0.05" max="0.95" step="0.01" value={tx.x} oninput={(e) => ed.patchText(tx.id, { x: num(e) }, 'tx')} /></label>
        <label class="f"><span>Pos Y <b>{Math.round(tx.y * 100)}%</b></span><input type="range" min="0.05" max="0.95" step="0.01" value={tx.y} oninput={(e) => ed.patchText(tx.id, { y: num(e) }, 'ty')} /></label>
      </div>
      <div class="chips">
        <button type="button" class="chip" onclick={() => ed.patchText(tx.id, { x: 0.5, y: 0.14 })}>Top</button>
        <button type="button" class="chip" onclick={() => ed.patchText(tx.id, { x: 0.5, y: 0.5 })}>Center</button>
        <button type="button" class="chip" onclick={() => ed.patchText(tx.id, { x: 0.5, y: 0.82 })}>Lower third</button>
      </div>

      <div class="two">
        <label class="f"><span>Start (s)</span><input class="input" type="number" min="0" step="0.1" value={tx.start} onchange={(e) => ed.patchText(tx.id, { start: num(e) })} /></label>
        <label class="f"><span>End (s)</span><input class="input" type="number" min="0.1" step="0.1" value={tx.end} onchange={(e) => ed.patchText(tx.id, { end: num(e) })} /></label>
      </div>

      <fieldset>
        <legend>Animation</legend>
        <div class="two">
          <label class="f">
            <span>Entrance</span>
            <select class="input" value={tx.anim_in} onchange={(e) => ed.patchText(tx.id, { anim_in: e.currentTarget.value as TextAnim })} data-testid="text-anim-in">
              {#each ANIMS as an (an.id)}<option value={an.id}>{an.label}</option>{/each}
            </select>
          </label>
          <label class="f">
            <span>Exit</span>
            <select class="input" value={tx.anim_out} onchange={(e) => ed.patchText(tx.id, { anim_out: e.currentTarget.value as TextAnim })}>
              {#each ANIMS as an (an.id)}<option value={an.id}>{an.label}</option>{/each}
            </select>
          </label>
        </div>
        <label class="f"><span>Anim duration <b>{tx.anim_dur.toFixed(2)}s</b></span><input type="range" min="0.1" max="1.5" step="0.05" value={tx.anim_dur} oninput={(e) => ed.patchText(tx.id, { anim_dur: num(e) }, 'adur')} /></label>
      </fieldset>
    </section>

  {:else if ac}
    <section aria-label="Selected audio clip" data-testid="inspector-audio">
      <div class="h">
        <h3>Audio Clip</h3>
        <button type="button" class="btn sm ghost" onclick={() => ed.removeAudio(ac.id)} aria-label="Delete audio"><Icon name="trash" size={13} /></button>
      </div>
      <label class="f"><span>Name</span><input class="input" value={ac.label} maxlength="120" oninput={(e) => ed.patchAudio(ac.id, { label: e.currentTarget.value }, 'albl')} /></label>
      <div class="two">
        <label class="f">
          <span>Track</span>
          <select class="input" value={ac.track} onchange={(e) => ed.moveAudio(ac.id, ac.at, Number(e.currentTarget.value))}>
            <option value={0}>A1 Music</option>
            <option value={1}>A2 Voice / SFX</option>
          </select>
        </label>
        <label class="f"><span>Start on timeline (s)</span><input class="input" type="number" min="0" step="0.1" value={ac.at} onchange={(e) => ed.moveAudio(ac.id, num(e))} data-testid="audio-at" /></label>
      </div>
      <div class="two">
        <label class="f"><span>Trim in (s)</span><input class="input" type="number" min="0" step="0.1" value={ac.start} onchange={(e) => ed.trimAudio(ac.id, num(e), null)} /></label>
        <label class="f"><span>Trim out (s)</span><input class="input" type="number" min="0.1" step="0.1" value={ac.end} onchange={(e) => ed.trimAudio(ac.id, null, num(e))} /></label>
      </div>
      <label class="f"><span>Volume <b>{Math.round(ac.volume * 100)}%</b></span><input type="range" min="0" max="2" step="0.05" value={ac.volume} oninput={(e) => ed.patchAudio(ac.id, { volume: num(e) }, 'avol')} disabled={ac.mute} data-testid="audio-volume" /></label>
      <label class="chk"><input type="checkbox" checked={ac.mute} onchange={(e) => ed.patchAudio(ac.id, { mute: e.currentTarget.checked })} /> Mute audio clip</label>
      <div class="two">
        <label class="f"><span>Fade in <b>{ac.fade_in.toFixed(1)}s</b></span><input type="range" min="0" max="5" step="0.1" value={ac.fade_in} oninput={(e) => ed.patchAudio(ac.id, { fade_in: num(e) }, 'afin')} data-testid="audio-fade-in" /></label>
        <label class="f"><span>Fade out <b>{ac.fade_out.toFixed(1)}s</b></span><input type="range" min="0" max="5" step="0.1" value={ac.fade_out} oninput={(e) => ed.patchAudio(ac.id, { fade_out: num(e) }, 'afout')} data-testid="audio-fade-out" /></label>
      </div>
    </section>

  {:else}
    <p class="muted small">Select any clip, text overlay, or audio track on the timeline to edit its properties.</p>
  {/if}

  <section aria-label="Canvas settings" class="canvas-sec">
    <div class="h"><h3>Canvas</h3></div>
    <div class="two">
      <label class="f">
        <span>Aspect ratio</span>
        <select class="input" value={ed.doc.canvas.aspect} onchange={(e) => ed.setCanvas({ aspect: e.currentTarget.value as any })}>
          <option value="source">Match first clip</option>
          {#each Object.keys(ASPECTS) as k (k)}<option value={k}>{k}</option>{/each}
        </select>
      </label>
      <label class="f">
        <span>Frame rate</span>
        <select class="input" value={ed.doc.canvas.fps ?? 0} onchange={(e) => ed.setCanvas({ fps: Number(e.currentTarget.value) || null })}>
          <option value={0}>Auto (30)</option>
          {#each [24, 25, 30, 50, 60] as f (f)}<option value={f}>{f} fps</option>{/each}
        </select>
      </label>
    </div>
    <div class="two">
      <label class="f">
        <span>Fit mode</span>
        <select class="input" value={ed.doc.canvas.fit} onchange={(e) => ed.setCanvas({ fit: e.currentTarget.value as any })}>
          <option value="contain">Contain</option>
          <option value="cover">Cover (fill)</option>
          <option value="stretch">Stretch</option>
        </select>
      </label>
      <label class="f">
        <span>Background</span>
        <input class="input col" type="color" value={ed.doc.canvas.bg} oninput={(e) => ed.setCanvas({ bg: e.currentTarget.value })} />
      </label>
    </div>
  </section>
</div>

<style>
  .insp { display: grid; gap: 14px; align-content: start; min-width: 0; }
  section { display: grid; gap: 8px; }
  .canvas-sec { border-top: 1px solid var(--border); padding-top: 12px; }
  .h { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  h3 { margin: 0; font-size: 13.5px; }
  .f { display: grid; gap: 3px; min-width: 0; }
  .f > span { font-size: 12px; color: var(--fg-muted); }
  .f b { color: var(--fg); font-weight: 600; margin-left: 3px; }
  .two { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .four { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 5px; }
  .row { display: flex; gap: 5px; flex-wrap: wrap; }
  .chk { display: flex; align-items: center; gap: 7px; font-size: 13px; }
  .col { height: 32px; padding: 2px; cursor: pointer; }
  .bgrow { display: flex; align-items: center; gap: 8px; }
  fieldset { border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 8px; margin: 0; display: grid; gap: 7px; min-width: 0; }
  legend { font-size: 12px; font-weight: 600; color: var(--fg-muted); padding: 0 4px; }
  .chips { display: flex; gap: 4px; flex-wrap: wrap; }
  .chip { all: unset; box-sizing: border-box; cursor: pointer; padding: 2px 9px; min-height: 24px; display: inline-flex; align-items: center; border-radius: 12px; border: 1px solid var(--border-strong); font-size: 11.5px; font-weight: 500; }
  .chip:hover { background: var(--hover); }
  .btn.on { background: var(--hover); border-color: var(--accent); }
  .ai-meta { padding: 8px; border-radius: var(--radius-sm); background: var(--bg-2); border: 1px solid var(--border); display: grid; gap: 4px; }
  .ai-meta p { margin: 0; line-height: 1.35; }
  p { margin: 0; }
</style>
