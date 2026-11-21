<script lang="ts">
  // The person's 3D jobs, newest first: what they asked for, where it stands, and a way to open, cancel or remove each. Read from the server, so it is all still here
  // after a reload or a restart. An administrator can switch to everyone's jobs.
  import Icon from '$lib/components/Icon.svelte';
  import { ACTIVE, type Job } from '$lib/studio3d/types';
  import type { Studio3D } from '$lib/studio3d/store.svelte';
  let { store }: { store: Studio3D } = $props();
  const STATUS: Record<string, string> = { queued: 'Queued', running: 'Running', succeeded: 'Done', failed: 'Failed', cancelled: 'Cancelled' };
  const when = (t: number) => new Date(t * 1000).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
  const detail = (j: Job) => {
    const p: string[] = [j.label];
    if (j.status === 'succeeded' && j.summary?.faces) p.push(`${Math.round(j.summary.faces).toLocaleString()} triangles`);
    if (j.status === 'succeeded' && j.has_analysis) p.push('analysis ready');
    if (j.status === 'queued' && j.wait_reason) p.push('waiting for memory');
    else if (ACTIVE(j) && j.stage) p.push(j.stage);
    return p.join(' · ');
  };
  let confirm = $state('');
</script>
<section class="hist" aria-labelledby="s3h" data-testid="history3d">
  <div class="hd"><h2 id="s3h">History</h2>
    {#if store.status?.can_see_all}
      <div class="seg" role="radiogroup" aria-label="Whose jobs">
        <button type="button" role="radio" aria-checked={store.scope === 'mine'} class:on={store.scope === 'mine'} onclick={() => store.setScope('mine')}>Mine</button>
        <button type="button" role="radio" aria-checked={store.scope === 'all'} class:on={store.scope === 'all'} onclick={() => store.setScope('all')} data-testid="scope-all">Everyone's</button>
      </div>
    {/if}
  </div>
  {#if store.error}<div class="notice bad" role="alert"><div>{store.error}</div><button type="button" class="btn sm" onclick={() => store.loadJobs()}>Try again</button></div>{/if}
  {#if store.serviceDown}<div class="notice warn"><div>The 3D service on the Spark cannot be reached, so unfinished jobs show the last progress that was recorded.</div></div>{/if}
  {#if !store.loaded && store.loading}<p class="muted small" role="status">Loading your jobs…</p>
  {:else if !store.jobs.length}<p class="muted small">{store.scope === 'all' ? 'Nobody has made a 3D model yet.' : 'No 3D jobs yet. What you make here is listed in this section and stays after you leave.'}</p>
  {:else}
    <ul>
      {#each store.jobs as j (j.id)}
        <li class:cur={store.selectedId === j.id} data-testid="history-row">
          <button type="button" class="open" onclick={() => store.select(j.id)} aria-label={`Open ${j.title}`} aria-current={store.selectedId === j.id ? 'true' : undefined}>
            <span class="tt">{j.title || j.label}</span>
            <span class="small muted">{detail(j)} · {when(j.created_at)}{j.person ? ` · ${j.person}` : ''}</span>
          </button>
          <span class="chip" class:ok={j.status === 'succeeded'} class:bad={j.status === 'failed'} class:info={j.status === 'running'} class:warn={j.status === 'queued' && !!j.wait_reason}>{j.status === 'queued' && j.wait_reason ? 'Waiting' : STATUS[j.status]}</span>
          {#if ACTIVE(j)}
            <button type="button" class="btn sm" onclick={() => store.cancel(j.id)} aria-label={`Cancel ${j.title}`}>Cancel</button>
          {:else if confirm === j.id}
            <button type="button" class="btn sm danger" onclick={() => { confirm = ''; store.remove(j.id); }}>Remove</button>
            <button type="button" class="btn sm" onclick={() => (confirm = '')}>Keep</button>
          {:else if !j.person || store.scope === 'mine'}
            <button type="button" class="btn sm ghost icon" onclick={() => (confirm = j.id)} aria-label={`Remove ${j.title} from the history`} title="Remove from the history"><Icon name="trash" size={14} /></button>
          {/if}
        </li>
      {/each}
    </ul>
    {#if store.next != null}<button type="button" class="btn" onclick={() => store.more()}>Show older jobs</button>{/if}
  {/if}
</section>
<style>
  .hist { display: grid; gap: 10px; min-width: 0; } .hd { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; } p { margin: 0; }
  ul { list-style: none; margin: 0; padding: 0; border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); overflow: hidden; }
  li { display: flex; align-items: center; gap: 8px; padding: 6px 10px 6px 4px; } li + li { border-top: 1px solid var(--border); } li.cur { background: var(--selected); }
  .open { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: grid; gap: 1px; padding: 6px 10px; cursor: pointer; border-radius: var(--radius-sm); } .open:hover { background: var(--hover); } .open:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .tt { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } .open .small { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .seg { display: inline-flex; border: 1px solid var(--border-strong); border-radius: var(--radius-sm); padding: 2px; gap: 2px; }
  .seg button { all: unset; padding: 0 10px; height: 26px; display: inline-flex; align-items: center; border-radius: calc(var(--radius-sm) - 2px); cursor: pointer; font-size: 13px; } .seg button.on { background: var(--selected); font-weight: 600; } .seg button:focus-visible { outline: 2px solid var(--accent); }
  .notice { margin: 0; align-items: center; justify-content: space-between; }
</style>
