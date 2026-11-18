<script lang="ts">
  // Generation History: the person's real previous picture and video jobs, newest first, under the generation form. Rows come from the server
  // (/api/history reads the same table every generator writes to), so they are there every time the screen opens, after a reload and after a restart.
  import Icon from '$lib/components/Icon.svelte';
  import MediaThumb from '$lib/components/media/MediaThumb.svelte';
  import { openViewer } from '$lib/media/viewer.svelte';
  import { fmtDuration, type Asset } from '$lib/media/assets';
  import { ACTIVE, type HistoryRow } from '$lib/history/types';
  import type { History, HistoryFilter } from '$lib/history/store.svelte';

  let { history, onreuse, current = null, onselect }: {
    history: History;
    /** put this job's prompt and settings back into the form */
    onreuse: (r: HistoryRow) => void;
    /** the job whose result the screen is showing, if any */
    current?: string | null;
    /** show this job's result on the screen */
    onselect?: (r: HistoryRow) => void;
  } = $props();

  let open = $state<Record<string, boolean>>({});
  let copied = $state('');
  let confirmDel = $state('');
  const FILTERS: [HistoryFilter, string][] = [['all', 'All'], ['image', 'Pictures'], ['video', 'Videos']];
  const STATUS: Record<string, string> = { queued: 'Queued', running: 'Running', completed: 'Done', failed: 'Failed', cancelled: 'Cancelled' };
  const ORIGIN: Record<string, string> = { chat: 'Chat', openjutsu: 'OpenJutsu Studio, replace in a video', imajutsu: 'Picture studio', studio: 'OpenJutsu Studio' };

  const when = (t: number) => new Date(t * 1000).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });
  const size = (r: HistoryRow) => (r.width && r.height ? `${r.width} × ${r.height}` : '');
  const took = (r: HistoryRow) => (!ACTIVE(r) && r.finished_at && r.elapsed_s >= 1 ? (r.elapsed_s >= 90 ? `${Math.round(r.elapsed_s / 60)} min` : `${Math.round(r.elapsed_s)} s`) : '');
  const length = (r: HistoryRow) => (r.kind === 'video' && r.seconds ? `${Math.round(r.seconds * 10) / 10} s` : '');
  const name = (r: HistoryRow) => r.preset?.label ?? r.model ?? 'Unknown model';
  const pct = (r: HistoryRow) => (r.progress != null ? Math.round(Math.min(1, Math.max(0, r.progress)) * 100) : null);
  const asset = (a: HistoryRow['assets'][number]) => a as unknown as Asset;
  const settings = (r: HistoryRow): [string, string][] => {
    const p = r.params, out: [string, string][] = [];
    if (r.preset && r.model) out.push(['Runs on', r.model]);
    if (!r.preset) out.push(['Model', r.model ?? 'Unknown']);
    if (r.preset?.scenes?.length) out.push(['Scene', r.preset.scenes.join(', ')]);
    if (size(r)) out.push(['Size', size(r)]);
    if (length(r)) out.push(['Length', length(r)]);
    if (p.fps) out.push(['Frame rate', `${p.fps} fps`]);
    if (p.seed != null) out.push(['Seed', String(p.seed)]);
    if (p.steps) out.push(['Steps', String(p.steps)]);
    if (p.guidance) out.push(['Guidance', String(p.guidance)]);
    if (p.negative_prompt) out.push(['Leave out', String(p.negative_prompt)]);
    out.push(['Started from', ORIGIN[r.origin] ?? 'Semechka']);
    out.push(['Created', when(r.created_at)]);
    if (took(r)) out.push(['Took', took(r)]);
    return out;
  };

  async function copy(r: HistoryRow) {
    if (!r.prompt) return;
    try { await navigator.clipboard.writeText(r.prompt); copied = r.id; setTimeout(() => (copied = ''), 1500); } catch { /* clipboard not allowed here */ }
  }
  function toggle(id: string) { open[id] = !open[id]; }
  const doneAssets = (r: HistoryRow) => r.assets.filter((a) => a.kind === 'image' || a.kind === 'video');
</script>

<section class="hist" aria-labelledby="gh-title" data-testid="history">
  <div class="hd">
    <h2 id="gh-title">Generation history</h2>
    <div class="seg" role="radiogroup" aria-label="Show">
      {#each FILTERS as [v, t] (v)}
        <button type="button" role="radio" aria-checked={history.filter === v} class:on={history.filter === v} onclick={() => history.setFilter(v)}>{t}</button>
      {/each}
    </div>
  </div>

  {#if history.error}
    <div class="notice bad" role="alert"><div>{history.error}</div><button type="button" class="btn sm" onclick={() => history.load()}>Try again</button></div>
  {/if}

  {#if !history.loaded && history.loading}
    <p class="muted small pad" role="status">Loading your previous generations…</p>
  {:else if !history.items.length && history.loaded}
    <p class="muted small pad">{history.filter === 'all' ? 'Nothing generated yet. What you make here is listed in this section and stays after you leave.' : `No ${history.filter === 'image' ? 'pictures' : 'videos'} generated yet.`}</p>
  {:else}
    <ul class="rows">
      {#each history.items as r (r.id)}
        {@const isOpen = !!open[r.id]}
        {@const p = pct(r)}
        <li class="hr" class:cur={current === r.id} data-testid="history-row" data-status={r.status}>
          <div class="line">
            <button type="button" class="thumb" onclick={() => (onselect ? onselect(r) : toggle(r.id))} aria-label={`Show result of ${name(r)}`}>
              {#if r.thumb}<MediaThumb id={r.thumb} kind={r.kind} ratio="1 / 1" duration={r.assets[0]?.duration} />
              {:else}<span class="nothumb"><Icon name={r.kind} size={20} /></span>{/if}
            </button>
            <button type="button" class="main" aria-expanded={isOpen} aria-controls={`gh-${r.id}`} onclick={() => toggle(r.id)}>
              <span class="top"><strong>{name(r)}</strong><span class="kind">{r.kind === 'image' ? 'Picture' : 'Video'}</span></span>
              <span class="pv">{r.prompt ?? (r.prompt_kept ? '' : 'Prompt not kept (a no-save generation)')}</span>
              <span class="meta">{[size(r), length(r), when(r.created_at), took(r)].filter(Boolean).join(' · ')}</span>
            </button>
            <div class="side">
              <span class="st" data-s={r.status}>{STATUS[r.status]}{#if r.status === 'running' && p != null} {p}%{:else if r.status === 'queued' && r.queue_position} · {r.queue_position}{/if}</span>
              <span class="chev" class:up={isOpen}><Icon name="chevdown" size={16} /></span>
            </div>
          </div>
          {#if ACTIVE(r)}
            <div class="bar" role="progressbar" aria-label="Progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow={p ?? undefined} aria-valuetext={r.progress_text || undefined}>
              <span class:ind={p == null} style:width={p != null ? `${p}%` : undefined}></span>
            </div>
            {#if r.progress_text}<p class="ptxt tiny muted">{r.progress_text}</p>{/if}
          {/if}

          {#if isOpen}
            <div class="more" id={`gh-${r.id}`}>
              {#if r.prompt}
                <div class="blk">
                  <div class="bh"><span class="lbl">Prompt</span><button type="button" class="btn ghost sm" onclick={() => copy(r)}><Icon name={copied === r.id ? 'check' : 'copy'} size={13} /> {copied === r.id ? 'Copied' : 'Copy'}</button></div>
                  <p class="full">{r.prompt}</p>
                </div>
              {/if}
              {#if r.sent_prompt}
                <div class="blk"><span class="lbl">Sent to the model</span><p class="full sent">{r.sent_prompt}</p></div>
              {/if}
              {#if r.error}<div class="notice bad" role="alert"><div><strong>{r.status === 'failed' ? 'It failed.' : 'Stopped.'}</strong> {r.error}</div></div>{/if}
              {#if r.status === 'failed' && !r.error}<div class="notice bad"><div>It failed. The server did not record why.</div></div>{/if}
              {#if r.references.length}
                <div class="blk"><span class="lbl">References</span>
                  <ul class="refs">{#each r.references as id (id)}<li><MediaThumb {id} kind="image" ratio="1 / 1" badge={false} /></li>{/each}</ul></div>
              {/if}
              <dl class="kv">{#each settings(r) as [k, v] (k)}<div><dt>{k}</dt><dd>{v}</dd></div>{/each}</dl>
              {#if doneAssets(r).length}
                <div class="blk"><span class="lbl">Results</span>
                  <ul class="outs">
                    {#each doneAssets(r) as a (a.id)}
                      <li>
                        <button type="button" class="out" onclick={() => openViewer(asset(a), { siblings: doneAssets(r).map(asset) })} aria-label="Open result"><MediaThumb id={a.id} kind={a.kind} ratio={a.kind === 'video' ? '16 / 9' : '1 / 1'} duration={a.duration} /></button>
                        <span class="oa">
                          <span class="tiny muted">{[a.width && a.height ? `${a.width} × ${a.height}` : '', a.duration ? fmtDuration(a.duration) : ''].filter(Boolean).join(' · ')}</span>
                          <a class="btn sm" href={`/api/media/assets/${a.id}/content?download=true`} download><Icon name="download" size={13} /> Download</a>
                        </span>
                      </li>
                    {/each}
                  </ul></div>
              {:else if r.outputs_gone}
                <p class="muted small">The result is no longer stored (it was not saved, or it passed its retention period).</p>
              {/if}
              <div class="acts">
                {#if r.prompt}<button type="button" class="btn sm primary" onclick={() => onreuse(r)} data-testid="history-reuse"><Icon name="refresh" size={13} /> Use prompt and settings</button>{/if}
                {#if doneAssets(r).length}<button type="button" class="btn sm" onclick={() => openViewer(asset(doneAssets(r)[0]), { siblings: doneAssets(r).map(asset) })}><Icon name="expand" size={13} /> Open</button>{/if}
                {#if onselect && doneAssets(r).length}<button type="button" class="btn sm" onclick={() => onselect(r)}>Show above</button>{/if}
                {#if ACTIVE(r)}<button type="button" class="btn sm" onclick={() => history.cancel(r.id)}><Icon name="stop" size={13} /> Cancel</button>
                {:else if confirmDel === r.id}
                  <button type="button" class="btn sm danger" onclick={() => { history.remove(r.id); confirmDel = ''; }}>Delete it and its results</button>
                  <button type="button" class="btn sm ghost" onclick={() => (confirmDel = '')}>Keep</button>
                {:else}<button type="button" class="btn sm ghost" onclick={() => (confirmDel = r.id)}><Icon name="trash" size={13} /> Delete</button>{/if}
              </div>
            </div>
          {/if}
        </li>
      {/each}
    </ul>
    {#if history.next}
      <div class="foot"><button type="button" class="btn" disabled={history.loadingMore} onclick={() => history.more()} data-testid="history-more">{history.loadingMore ? 'Loading…' : 'Load older'}</button></div>
    {/if}
  {/if}
</section>

<style>
  .hist { display: grid; gap: 12px; min-width: 0; }
  .hd { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
  .hd h2 { font-size: 16px; margin: 0; }
  .seg { display: inline-flex; padding: 2px; gap: 2px; border-radius: 999px; background: var(--bg-2); }
  .seg button { all: unset; box-sizing: border-box; height: 26px; padding: 0 12px; border-radius: 999px; cursor: pointer; font-size: 12.5px; color: var(--fg-muted); }
  .seg button:hover { color: var(--fg); } .seg button.on { background: var(--surface); color: var(--fg); font-weight: 600; box-shadow: var(--shadow-sm); }
  .seg button:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .pad { padding: 16px 0; margin: 0; }
  .rows { list-style: none; margin: 0; padding: 0; border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); overflow: hidden; }
  .hr + .hr { border-top: 1px solid var(--border); }
  .hr.cur { background: var(--hover); }
  .line { display: grid; grid-template-columns: 64px minmax(0, 1fr) auto; gap: 12px; align-items: center; padding: 10px 12px; }
  .thumb { all: unset; box-sizing: border-box; width: 64px; height: 64px; border-radius: var(--radius-sm); overflow: hidden; border: 1px solid var(--border); cursor: pointer; display: block; }
  .thumb:focus-visible, .main:focus-visible, .out:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .nothumb { display: grid; place-items: center; width: 100%; height: 100%; color: var(--fg-muted); background: var(--m-card); }
  .main { all: unset; box-sizing: border-box; display: grid; gap: 2px; min-width: 0; width: 100%; justify-self: stretch; cursor: pointer; padding: 2px 0; }
  .top { display: flex; align-items: baseline; gap: 8px; min-width: 0; } .top strong { font-weight: 600; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .kind { font-size: 12px; color: var(--fg-muted); }
  .pv { font-size: 13px; color: var(--fg-2); display: -webkit-box; -webkit-line-clamp: 2; line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }
  .meta { font-size: 12px; color: var(--fg-muted); font-variant-numeric: tabular-nums; }
  .side { display: flex; align-items: center; gap: 8px; }
  .st { font-size: 12px; font-weight: 600; padding: 2px 9px; border-radius: 999px; background: var(--bg-2); color: var(--fg-muted); white-space: nowrap; }
  .st[data-s='completed'] { color: var(--success); } .st[data-s='failed'] { color: var(--danger); } .st[data-s='running'], .st[data-s='queued'] { color: var(--fg); }
  .chev { display: grid; color: var(--fg-muted); transition: transform var(--fast) var(--ease); } .chev.up { transform: rotate(180deg); }
  .bar { height: 3px; background: var(--bg-2); margin: 0 12px; border-radius: 2px; overflow: hidden; }
  .bar span { display: block; height: 100%; background: var(--accent); transition: width 0.4s var(--ease); }
  .bar span.ind { width: 30%; animation: slide 1.3s ease-in-out infinite; }
  @keyframes slide { 0% { margin-left: -30%; } 100% { margin-left: 100%; } }
  .ptxt { margin: 2px 12px 8px; }
  .more { padding: 4px 12px 14px 88px; display: grid; gap: 12px; }
  .blk { display: grid; gap: 4px; } .bh { display: flex; align-items: center; justify-content: space-between; }
  .lbl { font-size: 12px; font-weight: 600; color: var(--fg-muted); }
  .full { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 14px; line-height: 1.55; max-height: 320px; overflow: auto; user-select: text; padding: 10px 12px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--bg); }
  .full.sent { color: var(--fg-muted); font-size: 13px; max-height: 160px; }
  .kv { margin: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 8px 16px; }
  .kv div { min-width: 0; } .kv dt { font-size: 12px; color: var(--fg-muted); } .kv dd { margin: 0; font: inherit; font-family: var(--font); font-size: 13px; overflow-wrap: anywhere; }
  .refs, .outs { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 10px; }
  .refs li { width: 64px; height: 64px; border-radius: var(--radius-sm); overflow: hidden; border: 1px solid var(--border); }
  .outs li { display: grid; gap: 6px; width: 168px; } .out { all: unset; display: block; cursor: pointer; border-radius: var(--radius-sm); overflow: hidden; border: 1px solid var(--border); box-sizing: border-box; }
  .oa { display: grid; gap: 4px; justify-items: start; }
  .acts { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .foot { display: flex; justify-content: center; }
  @media (max-width: 640px) {
    .line { grid-template-columns: 48px minmax(0, 1fr); } .thumb { width: 48px; height: 48px; }
    .side { grid-column: 2; justify-content: space-between; }
    .more { padding-left: 12px; }
  }
  @media (prefers-reduced-motion: reduce) { .bar span.ind { animation: none; width: 100%; opacity: 0.4; } .chev, .bar span { transition: none; } }
</style>
