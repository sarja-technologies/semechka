<script lang="ts">
  // Compact, uncluttered Phase 2 Long-Form AI Film review & live orchestration card inside Video Studio.
  import Icon from '$lib/components/Icon.svelte';
  import {
    assembleFilmProduction,
    cancelFilmProduction,
    getFilmManifest,
    pauseFilmProduction,
    regenerateFilmNode,
    resumeFilmProduction,
    startFilmProduction,
    type FilmPlan,
    type FilmProductionOut
  } from '$lib/editor/film';
  import { errText } from '$lib/chat/thread.svelte';
  import { toast } from '$lib/toast.svelte';

  let {
    draftPlan = $bindable<FilmPlan | null>(null),
    productions = [],
    busy = false,
    onstartplan,
    ondismissplan,
    onupdated
  }: {
    draftPlan: FilmPlan | null;
    productions: FilmProductionOut[];
    busy?: boolean;
    onstartplan: (plan: FilmPlan) => void;
    ondismissplan: () => void;
    onupdated: (film: FilmProductionOut) => void;
  } = $props();

  let actionBusy = $state<Record<string, boolean>>({});
  let expanded = $state<Record<string, boolean>>({});

  async function runAction(fid: string, fn: () => Promise<FilmProductionOut>) {
    actionBusy = { ...actionBusy, [fid]: true };
    try {
      const f = await fn();
      onupdated(f);
    } catch (e) {
      toast(errText(e) || 'Film action failed.', 'bad');
    } finally {
      actionBusy = { ...actionBusy, [fid]: false };
    }
  }

  async function downloadManifest(f: FilmProductionOut) {
    try {
      const m = await getFilmManifest(f.id);
      const blob = new Blob([JSON.stringify(m, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${(f.title || f.id).replace(/[^a-z0-9_-]+/gi, '_').slice(0, 48)}_manifest.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      toast(errText(e) || 'Could not download manifest.', 'bad');
    }
  }

  function updateShotPrompt(idx: number, value: string) {
    if (!draftPlan) return;
    const shots = draftPlan.shots.map((s, i) => (i === idx ? { ...s, prompt: value } : s));
    draftPlan = { ...draftPlan, shots };
  }

  function updateShotDuration(idx: number, raw: string) {
    if (!draftPlan) return;
    const n = Number(raw);
    if (!Number.isFinite(n) || n < 4 || n > 15) return;
    const shots = draftPlan.shots.map((s, i) => (i === idx ? { ...s, duration_s: n } : s));
    const total = Math.round(shots.reduce((acc, s) => acc + s.duration_s, 0) * 10) / 10;
    draftPlan = { ...draftPlan, shots, planned_duration_s: total };
  }
</script>

{#if draftPlan}
  <section class="film-card" data-testid="film-plan-review">
    <header class="fc-head">
      <div>
        <span class="fc-badge">Film Plan · {draftPlan.planned_duration_s}s</span>
        <h3>{draftPlan.title}</h3>
        <p class="tiny muted">
          {draftPlan.shots.length} shots · {draftPlan.output_fps ?? 24} FPS · {draftPlan.resolution} · {draftPlan.aspect}
          {#if draftPlan.planner_model} · Planner: {draftPlan.planner_model}{/if}
        </p>
      </div>
      <div class="fc-acts">
        <button type="button" class="btn ghost sm" onclick={ondismissplan} disabled={busy}>Discard</button>
        <button type="button" class="btn primary sm" onclick={() => onstartplan(draftPlan!)} disabled={busy} data-testid="start-film-btn">
          {busy ? 'Starting…' : 'Start Film Production'}
        </button>
      </div>
    </header>

    <div class="fc-shots">
      {#each draftPlan.shots as sh, idx (sh.id)}
        <div class="fc-shot">
          <div class="fc-shot-top">
            <strong>#{idx + 1} {sh.title}</strong>
            <span class="tiny muted">{sh.mode.toUpperCase()}{sh.chain_from_prev_last_frame ? ' · chained' : ''} · {sh.transition_in}</span>
            <label class="fc-dur">
              <input
                type="number"
                min="4"
                max="15"
                step="1"
                value={sh.duration_s}
                onchange={(e) => updateShotDuration(idx, e.currentTarget.value)}
                aria-label={`Duration for shot ${idx + 1}`}
              />s
            </label>
          </div>
          <textarea
            class="fc-prompt"
            rows="2"
            value={sh.prompt}
            oninput={(e) => updateShotPrompt(idx, e.currentTarget.value)}
            aria-label={`Prompt for shot ${idx + 1}`}
          ></textarea>
        </div>
      {/each}
    </div>
  </section>
{/if}

{#if productions.length}
  <section class="films-list" data-testid="film-productions-list">
    {#each productions.slice(0, 6) as f (f.id)}
      {@const sp = f.shot_progress}
      {@const isBusy = !!actionBusy[f.id]}
      <article class="film-card" data-testid="film-production-item" data-film-id={f.id}>
        <header class="fc-head">
          <div>
            <div class="fc-pills">
              <span class="fc-badge" data-state={f.status}>{f.status}</span>
              {#if f.origin_client && f.origin_client !== 'Semechka UI'}
                <span class="fc-client" data-testid="film-client">{f.origin_client}</span>
              {/if}
              <span class="tiny muted">
                {f.measured_duration_s ?? f.target_duration_s}s · {f.output_fps ?? 24} FPS · {f.resolution} · {f.aspect}
              </span>
            </div>
            <h4>{f.title}</h4>
            {#if sp && sp.total_shots > 0}
              <p class="tiny muted">
                Shots: {sp.completed_shots}/{sp.total_shots}
                {#if sp.current_shot} · Active: Shot {sp.current_shot}{/if}
              </p>
            {/if}
          </div>
          <div class="fc-acts">
            {#if f.status === 'planned'}
              <button type="button" class="btn primary sm" disabled={isBusy} onclick={() => runAction(f.id, () => startFilmProduction(f.id))}>Start</button>
            {:else if f.status === 'running'}
              <button type="button" class="btn sm" disabled={isBusy} onclick={() => runAction(f.id, () => pauseFilmProduction(f.id))}>Pause</button>
              <button type="button" class="btn sm" disabled={isBusy} onclick={() => runAction(f.id, () => cancelFilmProduction(f.id))}>Cancel</button>
            {:else if f.status === 'paused' || f.status === 'failed'}
              <button type="button" class="btn primary sm" disabled={isBusy} onclick={() => runAction(f.id, () => resumeFilmProduction(f.id))}>Resume</button>
              {#if sp && sp.completed_shots > 0}
                <button type="button" class="btn sm" disabled={isBusy} onclick={() => runAction(f.id, () => assembleFilmProduction(f.id, true))}>Assemble partial</button>
              {/if}
            {/if}
            <button type="button" class="btn ghost sm" onclick={() => downloadManifest(f)} title="Download production manifest">Manifest</button>
            {#if f.nodes?.length}
              <button type="button" class="btn ghost sm" onclick={() => (expanded = { ...expanded, [f.id]: !expanded[f.id] })}>
                {expanded[f.id] ? 'Hide shots' : 'Shots'}
              </button>
            {/if}
          </div>
        </header>

        {#if f.error}
          <p class="err tiny" role="alert">{f.error}</p>
        {/if}

        {#if f.output_asset_id}
          <div class="fc-video">
            <video src={`/api/media/assets/${f.output_asset_id}/content`} controls playsinline preload="metadata"><track kind="captions" /></video>
            <div class="fc-vbar">
              <span class="tiny muted">
                {#if f.final_probe?.width}{f.final_probe.width}×{f.final_probe.height} · {f.final_probe.fps} FPS · {f.final_probe.duration}s{/if}
              </span>
              <a class="btn sm" href={`/api/media/assets/${f.output_asset_id}/content?download=true`} download>
                <Icon name="download" size={13} /> Download MP4
              </a>
            </div>
          </div>
        {/if}

        {#if expanded[f.id] && f.nodes?.length}
          <div class="fc-shots">
            {#each f.nodes.filter((n) => n.node_type === 'video_shot') as n (n.id)}
              <div class="fc-shot-row">
                <span class="tiny"><strong>{n.title}</strong> ({n.params?.duration_s ?? '?'}s · {n.status})</span>
                <button type="button" class="btn ghost sm" disabled={isBusy} onclick={() => runAction(f.id, () => regenerateFilmNode(f.id, n.id))}>Regenerate</button>
              </div>
            {/each}
          </div>
        {/if}
      </article>
    {/each}
  </section>
{/if}

<style>
  .films-list { display: grid; gap: 12px; }
  .film-card { display: grid; gap: 10px; padding: 14px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg, var(--bg)); }
  .fc-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 10px; }
  .fc-head h3, .fc-head h4 { margin: 4px 0 2px; font-size: 15px; }
  .fc-pills { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  .fc-badge { font-size: 11px; font-weight: 600; text-transform: capitalize; padding: 2px 8px; border-radius: 999px; background: color-mix(in srgb, var(--accent) 16%, transparent); color: var(--accent, var(--fg)); }
  .fc-client { font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--bg-2); border: 1px solid var(--border-strong); color: var(--fg); }
  .fc-acts { display: flex; flex-wrap: wrap; gap: 6px; }
  .fc-shots { display: grid; gap: 8px; max-height: 320px; overflow-y: auto; }
  .fc-shot { display: grid; gap: 5px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--bg-2); }
  .fc-shot-top { display: flex; align-items: center; gap: 8px; justify-content: space-between; font-size: 12.5px; }
  .fc-dur { display: inline-flex; align-items: center; gap: 3px; font-size: 12px; }
  .fc-dur input { width: 44px; padding: 2px 4px; border: 1px solid var(--border); border-radius: 5px; background: var(--bg); color: var(--fg); font-size: 12px; }
  .fc-prompt { width: 100%; resize: vertical; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); color: var(--fg); font: inherit; font-size: 12px; }
  .fc-shot-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 5px 8px; border: 1px solid var(--border); border-radius: 6px; }
  .fc-video { display: grid; gap: 6px; }
  .fc-video video { width: 100%; max-height: 320px; border-radius: 8px; background: #000; }
  .fc-vbar { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
</style>
