<script lang="ts">
  // AI Film Orchestrator panel inside Semechka Video Studio ("Film" mode).
  // One natural-language prompt -> local LLM structured plan -> validated DAG -> dependency-aware GPU execution -> assembled MP4 & timeline sync.
  import { onDestroy } from 'svelte';
  import { plainLine } from '$lib/mdfix';
  import Icon from '$lib/components/Icon.svelte';
  import MediaThumb from '$lib/components/media/MediaThumb.svelte';
  import { contentUrl, fmtDuration } from '$lib/media/assets';
  import {
    assembleFilmProduction,
    cancelFilmProduction,
    createFilmProduction,
    getFilmCapabilities,
    getFilmProduction,
    listFilmProductions,
    patchFilmNode,
    pauseFilmProduction,
    planFilm,
    regenerateFilmNode,
    resumeFilmProduction,
    startFilmProduction,
    type FilmCapabilities,
    type FilmNodeOut,
    type FilmPlan,
    type FilmProductionOut
  } from '$lib/editor/film';
  import { errText } from '$lib/chat/thread.svelte';
  import { toast } from '$lib/toast.svelte';

  let {
    projectId,
    onSyncProject
  }: {
    projectId: string;
    onSyncProject: () => void;
  } = $props();

  let caps = $state<FilmCapabilities | null>(null);
  let brief = $state('');
  let targetDuration = $state(30);
  let aspect = $state<'16:9' | '9:16' | '1:1' | '4:3'>('16:9');
  let resolution = $state<'768p' | '1080p'>('768p');
  let speedPref = $state<'fast' | 'balanced' | 'quality'>('balanced');
  let modelPolicy = $state('auto');
  let showAdv = $state(false);
  let showBible = $state(false);

  let planning = $state(false);
  let busy = $state(false);
  let error = $state('');
  let draftPlan = $state<FilmPlan | null>(null);
  let activeFilm = $state<FilmProductionOut | null>(null);
  let editingNodeId = $state<string | null>(null);
  let editPrompt = $state('');
  let editModelId = $state('');
  let editDuration = $state(5);

  let pollTimer: ReturnType<typeof setInterval> | null = null;
  let lastCompletedCount = -1;
  let lastStatus = '';

  function stopPoll() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPoll(fid: string) {
    stopPoll();
    pollTimer = setInterval(async () => {
      try {
        const f = await getFilmProduction(fid);
        activeFilm = f;
        const doneN = f.counts?.completed ?? 0;
        if (doneN !== lastCompletedCount || f.status !== lastStatus) {
          const prevStatus = lastStatus;
          lastCompletedCount = doneN;
          lastStatus = f.status;
          if (f.status === 'completed' && prevStatus !== 'completed') {
            toast(`Film "${f.title}" completed and synced to timeline!`);
            onSyncProject();
          } else if (doneN > 0) {
            onSyncProject();
          }
        }
        if (f.status === 'completed' || f.status === 'failed' || f.status === 'cancelled' || f.status === 'paused') {
          stopPoll();
        }
      } catch {
        // transient poll error; keep retrying
      }
    }, 2500);
  }

  // Load capabilities + most recent production for this project whenever projectId changes
  $effect(() => {
    const pid = projectId;
    stopPoll();
    draftPlan = null;
    activeFilm = null;
    error = '';
    lastCompletedCount = -1;
    lastStatus = '';
    if (!pid) return;
    void (async () => {
      try {
        caps = await getFilmCapabilities();
      } catch {
        // ignore
      }
      try {
        const { productions } = await listFilmProductions(pid);
        if (productions.length) {
          const latest = await getFilmProduction(productions[0].id);
          activeFilm = latest;
          lastCompletedCount = latest.counts?.completed ?? 0;
          lastStatus = latest.status;
          if (latest.status === 'running' || latest.status === 'assembling') {
            startPoll(latest.id);
          }
        }
      } catch {
        // ignore
      }
    })();
  });

  onDestroy(stopPoll);

  async function doPlan() {
    if (brief.trim().length < 4 || planning) return;
    error = '';
    planning = true;
    try {
      const res = await planFilm({
        brief: brief.trim(),
        target_duration_s: targetDuration,
        aspect,
        resolution,
        speed_pref: speedPref,
        model_policy: modelPolicy
      });
      draftPlan = res.plan;
      activeFilm = null;
    } catch (e) {
      error = errText(e) || 'Could not create film plan.';
    } finally {
      planning = false;
    }
  }

  async function doGenerate(autoStart = true) {
    if (busy) return;
    if (!draftPlan && brief.trim().length < 4) return;
    error = '';
    busy = true;
    try {
      const film = await createFilmProduction({
        project_id: projectId,
        brief: brief.trim() || draftPlan?.title || 'AI Film',
        target_duration_s: draftPlan?.target_duration_s ?? targetDuration,
        aspect,
        resolution,
        speed_pref: speedPref,
        model_policy: modelPolicy,
        plan: draftPlan,
        auto_start: autoStart
      });
      activeFilm = film;
      draftPlan = null;
      lastCompletedCount = film.counts?.completed ?? 0;
      lastStatus = film.status;
      if (autoStart) {
        toast(`AI Film "${film.title}" started (${film.counts?.total ?? 0} DAG steps).`);
        startPoll(film.id);
      }
    } catch (e) {
      error = errText(e) || 'Could not start film production.';
    } finally {
      busy = false;
    }
  }

  async function doAction(action: 'start' | 'pause' | 'resume' | 'cancel' | 'assemble') {
    if (!activeFilm || busy) return;
    busy = true;
    error = '';
    try {
      const fn = {
        start: startFilmProduction,
        pause: pauseFilmProduction,
        resume: resumeFilmProduction,
        cancel: cancelFilmProduction,
        assemble: assembleFilmProduction
      }[action];
      activeFilm = await fn(activeFilm.id);
      lastStatus = activeFilm.status;
      if (activeFilm.status === 'running' || activeFilm.status === 'assembling') {
        startPoll(activeFilm.id);
      } else {
        stopPoll();
      }
    } catch (e) {
      error = errText(e) || `Could not ${action} production.`;
    } finally {
      busy = false;
    }
  }

  function openNodeEdit(n: FilmNodeOut) {
    editingNodeId = n.id;
    editPrompt = String(n.params?.prompt || '');
    editModelId = n.model_id || '';
    editDuration = Number(n.params?.duration_s || 5);
  }

  async function saveNodeEdit(n: FilmNodeOut) {
    if (!activeFilm || busy) return;
    busy = true;
    error = '';
    try {
      activeFilm = await patchFilmNode(activeFilm.id, n.id, {
        prompt: editPrompt,
        model_id: editModelId || undefined,
        duration_s: n.node_type === 'video_shot' ? editDuration : undefined
      });
      editingNodeId = null;
      toast('Shot updated.');
    } catch (e) {
      error = errText(e) || 'Could not update shot.';
    } finally {
      busy = false;
    }
  }

  async function doRegenNode(n: FilmNodeOut) {
    if (!activeFilm || busy) return;
    busy = true;
    error = '';
    try {
      activeFilm = await regenerateFilmNode(activeFilm.id, n.id);
      toast(`Regenerating ${n.title}…`);
      startPoll(activeFilm.id);
    } catch (e) {
      error = errText(e) || 'Could not regenerate shot.';
    } finally {
      busy = false;
    }
  }

  const filmNodes = $derived(activeFilm?.nodes ?? []);
  const pctDone = $derived.by(() => {
    const t = activeFilm?.counts?.total ?? 0;
    const c = activeFilm?.counts?.completed ?? 0;
    return t > 0 ? Math.round((c / t) * 100) : 0;
  });
</script>

<div class="film-panel" data-testid="film-orchestrator-panel">
  {#if !activeFilm}
    <div class="composer">
      <label class="field">
        <span class="lbl">Describe your film</span>
        <textarea
          rows="4"
          bind:value={brief}
          placeholder="e.g. Create a 60-second cinematic film showing a Pagani Huayra driving through a crowded neon city at night, attracting attention, drifting into a narrow alley, and stopping as police lights approach."
          data-testid="film-brief"
        ></textarea>
      </label>

      <div class="dur-row">
        <span class="lbl">Target duration</span>
        <div class="chips">
          {#each [15, 30, 60, 120] as sec}
            <button type="button" class="chip" class:on={targetDuration === sec} onclick={() => (targetDuration = sec)}>{sec}s</button>
          {/each}
          <input type="number" min="5" max="600" step="5" bind:value={targetDuration} aria-label="Target duration in seconds" class="dur-num" data-testid="film-duration" />
          <span class="tiny muted">s</span>
        </div>
      </div>

      <div class="grid2">
        <label class="field">
          <span class="lbl">Aspect ratio</span>
          <select bind:value={aspect} data-testid="film-aspect">
            <option value="16:9">16:9 · Landscape</option>
            <option value="9:16">9:16 · Vertical</option>
            <option value="1:1">1:1 · Square</option>
            <option value="4:3">4:3 · Classic</option>
          </select>
        </label>
        <label class="field">
          <span class="lbl">Resolution</span>
          <select bind:value={resolution} data-testid="film-resolution">
            <option value="768p">720p / 768p (Fast)</option>
            <option value="1080p">1080p (Full HD)</option>
          </select>
        </label>
      </div>

      <button type="button" class="adv-toggle" onclick={() => (showAdv = !showAdv)}>
        <Icon name="chevron" size={12} /> Advanced orchestration settings
      </button>

      {#if showAdv}
        <div class="adv-box">
          <label class="field">
            <span class="lbl">Speed / Quality preference</span>
            <select bind:value={speedPref} data-testid="film-speed">
              <option value="fast">Fast turnaround</option>
              <option value="balanced">Balanced (Recommended)</option>
              <option value="quality">Maximum quality</option>
            </select>
          </label>
          <label class="field">
            <span class="lbl">Model selection</span>
            <select bind:value={modelPolicy} data-testid="film-model-policy">
              <option value="auto">Auto (Best mix of installed models)</option>
              {#each caps?.videos ?? [] as v (v.model_id)}
                <option value={v.id}>{v.alias} ({v.modes.join('/')} · max {v.max_duration_s?.toFixed(0)}s)</option>
              {/each}
            </select>
          </label>
          {#if caps}
            <p class="tiny muted">
              Planner LLM: <strong>{caps.planner_model || 'Deterministic fallback'}</strong> ·
              {caps.images.length} image + {caps.videos.length} video models ready
            </p>
          {/if}
        </div>
      {/if}

      {#if error}<div class="notice bad tiny" role="alert"><div>{error}</div></div>{/if}

      <div class="actions">
        <button type="button" class="btn" onclick={doPlan} disabled={planning || busy || brief.trim().length < 4} data-testid="film-plan-btn">
          {planning ? 'Planning…' : 'Plan Storyboard'}
        </button>
        <button type="button" class="btn primary" onclick={() => doGenerate(true)} disabled={planning || busy || (!draftPlan && brief.trim().length < 4)} data-testid="film-generate-btn">
          {busy ? 'Starting…' : draftPlan ? 'Approve & Generate Film' : 'Generate Film'}
        </button>
      </div>
    </div>

    {#if draftPlan}
      <div class="storyboard" data-testid="film-draft-plan">
        <div class="sb-head">
          <strong>{draftPlan.title}</strong>
          <span class="tiny muted">{draftPlan.shots.length} shots · {draftPlan.planned_duration_s.toFixed(1)}s · {draftPlan.references.length} refs · {draftPlan.planner_model}</span>
        </div>

        {#if draftPlan.continuity_bible}
          <details class="bible">
            <summary class="tiny">Continuity Bible</summary>
            <div class="bible-body tiny">
              {#if draftPlan.continuity_bible.visual_style}<div><strong>Style:</strong> {draftPlan.continuity_bible.visual_style}</div>{/if}
              {#if draftPlan.continuity_bible.lighting}<div><strong>Lighting:</strong> {draftPlan.continuity_bible.lighting}</div>{/if}
              {#if draftPlan.continuity_bible.subjects?.length}<div><strong>Subjects:</strong> {draftPlan.continuity_bible.subjects.join(' · ')}</div>{/if}
            </div>
          </details>
        {/if}

        {#if draftPlan.references.length}
          <div class="sec-lbl tiny muted">Reference Assets ({draftPlan.references.length})</div>
          {#each draftPlan.references as r (r.id)}
            <div class="card ref-card">
              <div class="card-top">
                <span class="badge ref">REF</span>
                <strong>{r.label}</strong>
                <span class="tiny muted">{r.model_alias}</span>
              </div>
              <p class="tiny">{r.prompt}</p>
            </div>
          {/each}
        {/if}

        <div class="sec-lbl tiny muted">Planned Shots ({draftPlan.shots.length})</div>
        {#each draftPlan.shots as sh, idx (sh.id)}
          <div class="card shot-card" data-testid="draft-shot-card">
            <div class="card-top">
              <span class="badge">{idx + 1}</span>
              <strong>{sh.title}</strong>
              <span class="pill">{sh.mode.toUpperCase()}</span>
              <span class="tiny muted">{sh.duration_s.toFixed(1)}s</span>
            </div>
            <div class="tiny muted meta-line">{sh.model_alias} · {sh.camera || 'Cinematic'}{#if sh.source_ref} · from {sh.source_ref}{/if}{#if sh.chain_from_prev_last_frame} · chained last-frame{/if}</div>
            <p class="tiny">{sh.prompt}</p>
            {#if sh.rationale}<p class="tiny muted why">Why: {plainLine(sh.rationale)}</p>{/if}
          </div>
        {/each}
      </div>
    {/if}
  {:else}
    <!-- Active or Completed Film Production View -->
    <div class="prod-view" data-testid="film-production-view">
      <div class="prod-head">
        <div>
          <strong>{activeFilm.title}</strong>
          <div class="tiny muted">
            <span class="status-pill {activeFilm.status}" data-testid="film-status">{activeFilm.status}</span>
            · {activeFilm.counts?.completed ?? 0}/{activeFilm.counts?.total ?? 0} steps ({pctDone}%)
            · {activeFilm.measured_duration_s ? `${activeFilm.measured_duration_s.toFixed(1)}s final` : `~${activeFilm.planned_duration_s.toFixed(1)}s planned`}
          </div>
        </div>
        <button type="button" class="btn sm ghost" onclick={() => { stopPoll(); activeFilm = null; draftPlan = null; }} title="Start a new film">New</button>
      </div>

      <div class="pbar"><div class="pfill" style:width="{pctDone}%"></div></div>

      {#if activeFilm.error}
        <div class="notice bad tiny" role="alert"><div>{activeFilm.error}</div></div>
      {/if}
      {#if error}
        <div class="notice bad tiny" role="alert"><div>{error}</div></div>
      {/if}

      <div class="ctrl-row">
        {#if activeFilm.status === 'planned'}
          <button type="button" class="btn sm primary" onclick={() => doAction('start')} disabled={busy}>Start Production</button>
        {:else if activeFilm.status === 'running' || activeFilm.status === 'assembling'}
          <button type="button" class="btn sm" onclick={() => doAction('pause')} disabled={busy} data-testid="film-pause-btn">Pause</button>
          <button type="button" class="btn sm ghost" onclick={() => doAction('cancel')} disabled={busy} data-testid="film-cancel-btn">Cancel</button>
        {:else if activeFilm.status === 'paused' || activeFilm.status === 'failed' || activeFilm.status === 'cancelled'}
          <button type="button" class="btn sm primary" onclick={() => doAction('resume')} disabled={busy} data-testid="film-resume-btn">Resume</button>
        {/if}
        {#if activeFilm.status === 'completed' || (activeFilm.counts?.completed ?? 0) > 0}
          <button type="button" class="btn sm" onclick={() => doAction('assemble')} disabled={busy}>Re-assemble</button>
        {/if}
      </div>

      {#if activeFilm.output_asset_id}
        <div class="final-box" data-testid="film-final-output">
          <div class="tiny"><strong>Final Assembled Film</strong> ({fmtDuration(activeFilm.measured_duration_s || activeFilm.planned_duration_s, true)})</div>
          <!-- svelte-ignore a11y_media_has_caption -->
          <video controls preload="metadata" src={contentUrl({ id: activeFilm.output_asset_id })} class="final-vid" data-testid="film-final-video"></video>
          <div class="row">
            <a class="btn sm primary" href={contentUrl({ id: activeFilm.output_asset_id })} download={`${activeFilm.title}.mp4`}>Download MP4</a>
            <button type="button" class="btn sm" onclick={onSyncProject}>Sync to Timeline</button>
          </div>
        </div>
      {/if}

      {#if activeFilm.continuity_bible && (activeFilm.continuity_bible.subjects?.length || activeFilm.continuity_bible.visual_style)}
        <button type="button" class="adv-toggle" onclick={() => (showBible = !showBible)}>
          <Icon name="chevron" size={12} /> Continuity Bible ({activeFilm.planner_model || 'orchestrator'})
        </button>
        {#if showBible}
          <div class="bible-body tiny">
            {#if activeFilm.continuity_bible.visual_style}<div><strong>Style:</strong> {activeFilm.continuity_bible.visual_style}</div>{/if}
            {#if activeFilm.continuity_bible.lighting}<div><strong>Lighting:</strong> {activeFilm.continuity_bible.lighting}</div>{/if}
            {#if activeFilm.continuity_bible.subjects?.length}<div><strong>Subjects:</strong> {activeFilm.continuity_bible.subjects.join(' · ')}</div>{/if}
          </div>
        {/if}
      {/if}

      <div class="dag-list" data-testid="film-dag-nodes">
        {#each filmNodes as n (n.id)}
          <div class="card node-card {n.status}" data-testid="film-node" data-node-type={n.node_type} data-status={n.status}>
            <div class="card-top">
              <span class="badge {n.node_type}">{n.node_type === 'reference_image' ? 'REF' : n.node_type === 'video_shot' ? 'SHOT' : n.node_type === 'extract_last_frame' ? 'FRAME' : 'MP4'}</span>
              <strong class="ntitle">{n.title}</strong>
              <span class="status-pill {n.status}">{n.status}</span>
            </div>

            {#if n.node_type === 'reference_image' || n.node_type === 'video_shot'}
              <div class="tiny muted meta-line">
                {n.model_alias || n.model_real_id} · {(n.mode || '').toUpperCase()}
                {#if n.params?.duration_s} · {Number(n.params.duration_s).toFixed(1)}s{/if}
                {#if n.qc?.measured_duration_s} (actual {Number(n.qc.measured_duration_s).toFixed(1)}s){/if}
              </div>
            {/if}

            {#if n.output_asset_id && n.node_type !== 'assemble'}
              <div class="node-thumb">
                <MediaThumb id={n.output_asset_id} kind={n.node_type === 'video_shot' ? 'video' : 'image'} ratio="16 / 9" badge={false} />
              </div>
            {/if}

            {#if n.status === 'running' && typeof n.progress === 'number'}
              <div class="tiny muted">{n.progress_text || 'Generating…'} ({Math.round(n.progress * 100)}%)</div>
            {:else if n.error}
              <div class="tiny err-txt">{n.error}</div>
            {/if}

            {#if n.qc?.flags?.length}
              <div class="tiny warn-txt">QC flags: {n.qc.flags.join(', ')}</div>
            {/if}

            {#if editingNodeId === n.id}
              <div class="edit-box">
                <textarea rows="3" bind:value={editPrompt}></textarea>
                <div class="grid2">
                  <select bind:value={editModelId}>
                    {#each (n.node_type === 'reference_image' ? caps?.images : caps?.videos) ?? [] as m (m.model_id)}
                      <option value={m.model_id}>{m.alias}</option>
                    {/each}
                  </select>
                  {#if n.node_type === 'video_shot'}
                    <input type="number" min="1" max="10" step="0.5" bind:value={editDuration} />
                  {/if}
                </div>
                <div class="row">
                  <button type="button" class="btn sm primary" onclick={() => saveNodeEdit(n)} disabled={busy}>Save</button>
                  <button type="button" class="btn sm ghost" onclick={() => (editingNodeId = null)}>Cancel</button>
                </div>
              </div>
            {:else if n.node_type === 'reference_image' || n.node_type === 'video_shot'}
              <div class="node-acts">
                <button type="button" class="link-btn tiny" onclick={() => openNodeEdit(n)}>Edit</button>
                <button type="button" class="link-btn tiny" onclick={() => doRegenNode(n)} disabled={busy} data-testid="regen-shot-btn">Regenerate</button>
              </div>
            {/if}
          </div>
        {/each}
      </div>
    </div>
  {/if}
</div>

<style>
  .film-panel { display: grid; gap: 10px; align-content: start; }
  .composer, .prod-view { display: grid; gap: 10px; }
  .field { display: grid; gap: 4px; }
  .lbl { font-size: 11.5px; font-weight: 600; color: var(--fg-2); }
  textarea, select, input[type='number'] {
    width: 100%; box-sizing: border-box; font: inherit; font-size: 12.5px;
    padding: 7px 9px; border-radius: var(--radius-sm); border: 1px solid var(--border-strong);
    background: var(--bg-2); color: var(--fg); resize: vertical;
  }
  .dur-row { display: grid; gap: 5px; }
  .chips { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; }
  .chip {
    all: unset; padding: 4px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 600;
    border: 1px solid var(--border-strong); background: var(--bg-2); color: var(--fg-2); cursor: pointer;
  }
  .chip.on { background: var(--accent); color: #fff; border-color: transparent; }
  .dur-num { width: 64px !important; padding: 4px 6px !important; }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .adv-toggle {
    all: unset; display: inline-flex; align-items: center; gap: 4px; font-size: 11.5px;
    color: var(--fg-muted); cursor: pointer; padding: 2px 0;
  }
  .adv-toggle:hover { color: var(--fg); }
  .adv-box { display: grid; gap: 8px; padding: 8px; border-radius: var(--radius-sm); background: var(--bg-2); border: 1px solid var(--border); }
  .actions { display: grid; grid-template-columns: 1fr 1.2fr; gap: 6px; }
  .storyboard, .dag-list { display: grid; gap: 7px; }
  .sb-head, .prod-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
  .sec-lbl { font-weight: 600; margin-top: 2px; }
  .card {
    display: grid; gap: 4px; padding: 8px; border-radius: var(--radius-sm);
    border: 1px solid var(--border); background: var(--bg-2);
  }
  .card.running { border-color: var(--accent); }
  .card.completed { border-color: color-mix(in srgb, #27a875 55%, var(--border)); }
  .card.failed { border-color: var(--danger); }
  .card-top { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .ntitle { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; font-size: 12px; }
  .badge {
    font-size: 9.5px; font-weight: 700; padding: 1px 5px; border-radius: 4px;
    background: var(--surface); border: 1px solid var(--border-strong); color: var(--fg-2); flex: none;
  }
  .badge.ref, .badge.reference_image { background: color-mix(in srgb, #6d5ce7 22%, var(--card-bg)); color: #b9afff; border-color: #7c6df0; }
  .badge.video_shot { background: color-mix(in srgb, var(--accent) 20%, var(--card-bg)); color: var(--fg); border-color: var(--accent); }
  .pill { font-size: 9.5px; font-weight: 700; padding: 1px 5px; border-radius: 999px; background: var(--card-bg); border: 1px solid var(--border); }
  .status-pill { font-size: 10px; font-weight: 600; padding: 1px 6px; border-radius: 999px; background: var(--surface); text-transform: capitalize; }
  .status-pill.running, .status-pill.assembling { background: color-mix(in srgb, var(--accent) 25%, var(--card-bg)); color: var(--fg); }
  .status-pill.completed { background: color-mix(in srgb, #27a875 25%, var(--card-bg)); color: #5de0a8; }
  .status-pill.failed { background: color-mix(in srgb, var(--danger) 25%, var(--card-bg)); color: var(--danger); }
  .meta-line { line-height: 1.3; }
  .why { font-style: italic; }
  .card p { margin: 0; line-height: 1.35; }
  .pbar { height: 5px; border-radius: 999px; background: var(--bg-2); overflow: hidden; border: 1px solid var(--border); }
  .pfill { height: 100%; background: var(--accent); transition: width 0.3s ease; }
  .ctrl-row, .row, .node-acts { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .link-btn { all: unset; cursor: pointer; color: var(--accent); font-weight: 600; }
  .link-btn:hover { text-decoration: underline; }
  .node-thumb { max-width: 180px; border-radius: 5px; overflow: hidden; }
  .final-box { display: grid; gap: 6px; padding: 8px; border-radius: var(--radius-sm); border: 1px solid #27a875; background: color-mix(in srgb, #27a875 10%, var(--card-bg)); }
  .final-vid { width: 100%; border-radius: 5px; background: #000; max-height: 180px; }
  .bible { border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 6px 8px; background: var(--bg-2); }
  .bible-body { display: grid; gap: 3px; margin-top: 4px; padding: 6px; border-radius: 5px; background: var(--card-bg); }
  .edit-box { display: grid; gap: 6px; margin-top: 4px; }
  .err-txt { color: var(--danger); }
  .warn-txt { color: #e6a23c; }
</style>
