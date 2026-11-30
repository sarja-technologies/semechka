<script lang="ts">
  // The agents' browser: for each session, the address and title it is on, its latest screenshot and what it did there.
  // The person watches; the agents drive (their browser actions follow the permission mode like any other tool).
  import Icon from '$lib/components/Icon.svelte';
  import { browserSessions, screenshotUrl, errMsg } from '$lib/work2/client';
  import { agentName, isDone, leadId, type RunFold, type BrowserView } from '$lib/work2/fold';
  import { safeUrl, when } from '$lib/work2/format';
  import { pageTitle } from '$lib/work2/sidebar.ts';

  let { f }: { f: RunFold | null } = $props();
  // the run's sessions as the server lists them (with their state: open or closed), read when the run is opened here and
  // again when it ends; the stream adds what each session did
  let fetched = $state<{ for: string; list: BrowserView[]; error: string } | null>(null);
  $effect(() => {
    const run = f;
    if (!run) return;
    const key = `${run.run.id}:${isDone(run)}`;
    if (fetched?.for === key) return;
    fetched = { for: key, list: fetched?.for.startsWith(`${run.run.id}:`) ? fetched.list : [], error: '' };
    browserSessions(run.run.id).then((l) => { if (fetched?.for === key) fetched = { for: key, list: l.map((s) => ({ ...s, actions: [] })), error: '' }; })
      .catch((e) => { if (fetched?.for === key) fetched = { ...fetched, error: errMsg(e) }; });
  });
  const sessions = $derived.by<BrowserView[]>(() => {
    const listed = fetched && f && fetched.for.startsWith(`${f.run.id}:`) ? fetched.list : [];
    const live = f ? Object.values(f.browser) : [];
    const byId = new Map(listed.map((s) => [s.id, s]));
    const out: BrowserView[] = live.map((s) => ({ ...s, state: byId.get(s.id)?.state ?? s.state }));
    for (const s of listed) if (!out.some((x) => x.id === s.id)) out.push(s);
    return out;
  });
  let pick = $state<string | null>(null);
  const cur = $derived(sessions.find((s) => s.id === pick) ?? sessions[sessions.length - 1] ?? null);
  const who = (s: BrowserView) => { if (!f || !s.agent_id) return ''; const a = f.agents[s.agent_id]; return !a ? '' : a.id === leadId(f) ? 'Orchestrator' : agentName(a); };
  let shotErr = $state('');
  $effect(() => { void cur?.id; void cur?.shot; shotErr = ''; });
</script>

<div class="bp">
  {#if fetched?.error && !sessions.length}<div class="notice bad small pad" role="alert"><div>{fetched.error}</div></div>
  {:else if !cur}<p class="small muted pad">When an agent opens a web page in its browser, you can follow along here: the page, a screenshot, and every action it took.</p>
  {:else}
    {#if sessions.length > 1}
      <div class="tabs" role="group" aria-label="Browser sessions">
        {#each sessions as s, i (s.id)}<button aria-pressed={s.id === cur.id} onclick={() => (pick = s.id)}>{who(s) || `Session ${i + 1}`}</button>{/each}
      </div>
    {/if}
    <div class="addr">
      <Icon name="globe" size={14} />
      <span class="url" title={cur.url}>{cur.url || 'No page yet'}</span>
      {#if safeUrl(cur.url)}<a class="btn ghost icon sm" href={cur.url} target="_blank" rel="noopener noreferrer nofollow" aria-label="Open this page in a new tab" title="Open in a new tab"><Icon name="external" size={14} /></a>{/if}
    </div>
    {#if cur.title}<p class="ttl">{pageTitle(cur.title)}</p>{/if}
    {#if cur.state === 'closed'}<p class="tiny muted pad0">The agent has closed this browser; this is the last screenshot it took.</p>{/if}
    <div class="shot">
      {#if shotErr}<p class="small muted">{shotErr}</p>
      {:else}<img src={screenshotUrl(cur.id, cur.shot || cur.updated_at)} alt={`Screenshot of ${pageTitle(cur.title) || cur.url}`} onerror={() => (shotErr = cur.state === 'closed' ? 'The agent closed the browser without taking a screenshot.' : 'No screenshot yet.')} />{/if}
    </div>
    {#if cur.updated_at}<p class="tiny muted pad0">Updated {when(cur.updated_at)}</p>{/if}
    <h3 class="lh">What it did</h3>
    {#if cur.actions.length}
      <ol class="log">{#each cur.actions as a, i (i)}<li><span>{a.text}</span>{#if a.ts}<time class="tiny muted">{new Date(a.ts * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</time>{/if}</li>{/each}</ol>
    {:else}<p class="small muted pad0">No actions recorded{f && f.lastId ? '' : ' yet'}.</p>{/if}
  {/if}
</div>

<style>
  .bp { display: flex; flex-direction: column; padding-bottom: 12px; }
  .pad { margin: 12px; } .pad0 { margin: 2px 12px; }
  .tabs { display: flex; gap: 2px; padding: 6px 8px 0; flex-wrap: wrap; }
  .tabs button { all: unset; cursor: pointer; padding: 0 10px; min-height: 28px; display: inline-flex; align-items: center; border-radius: var(--radius-sm); font-size: 13px; color: var(--fg-2); }
  .tabs button[aria-pressed='true'] { background: var(--selected); color: var(--fg); }
  .tabs button:focus-visible { outline: 2px solid var(--accent); }
  .addr { display: flex; align-items: center; gap: 6px; margin: 8px 12px 0; padding: 0 4px 0 10px; min-height: 32px; border: 1px solid var(--border); border-radius: 999px; background: var(--card-bg); color: var(--fg-muted); }
  .url { flex: 1; min-width: 0; font-size: 13px; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ttl { margin: 6px 12px 0; font-size: 13px; font-weight: 500; }
  .shot { margin: 8px 12px 0; border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; background: var(--bg-2); min-height: 120px; display: grid; place-items: center; }
  .shot img { display: block; width: 100%; height: auto; }
  .lh { font-size: 13px; margin: 14px 12px 4px; }
  .log { margin: 0 12px; padding-left: 20px; display: grid; gap: 2px; font-size: 13px; color: var(--fg-2); }
  .log li { display: flex; gap: 8px; justify-content: space-between; } .log li span { min-width: 0; overflow-wrap: anywhere; }
  .log time { flex: none; font-variant-numeric: tabular-nums; }
</style>
