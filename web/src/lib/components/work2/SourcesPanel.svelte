<script lang="ts">
  // The sources a run read, numbered as the answer cites them ([n]), with favicon/domain, title and when it was retrieved;
  // and the project's findings by status (verified, conflicting, an assumption, still open). A citation in an answer opens this
  // tab at its source.
  import { tick } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { findings as loadFindings, errMsg } from '$lib/work2/client';
  import { day, safeUrl, site } from '$lib/work2/format';
  import { panel } from '$lib/work2/panel.svelte';
  import { plainLine } from '$lib/mdfix';
  import { pageTitle, snippetText } from '$lib/work2/sidebar.ts';
  import type { FindingRec, SourceRec } from '$lib/work2/types';

  let { sources, projectId = null, runIds = [], loading = false }:
    { sources: SourceRec[]; projectId?: string | null; runIds?: string[]; loading?: boolean } = $props();
  const ordered = $derived([...sources].sort((a, b) => (a.n ?? 0) - (b.n ?? 0)));

  let list: HTMLOListElement | undefined = $state();
  $effect(() => {
    const n = panel.source; void ordered.length;
    if (n == null) return;
    tick().then(() => list?.querySelector<HTMLElement>(`[data-n="${n}"]`)?.scrollIntoView({ block: 'nearest' }));
  });

  let brokenIcons = $state<Record<string, boolean>>({});
  let fs = $state<{ for: string; items: FindingRec[]; error: string } | null>(null);
  $effect(() => {
    const p = projectId;
    if (!p || fs?.for === p) return;
    fs = { for: p, items: [], error: '' };
    loadFindings(p).then((l) => { if (fs?.for === p) fs = { for: p, items: l, error: '' }; })
      .catch((e) => { if (fs?.for === p) fs = { for: p, items: [], error: errMsg(e) }; });
  });
  const mine = $derived((fs?.items ?? []).filter((x) => !runIds.length || !x.run_id || runIds.includes(x.run_id)));
  const GROUPS: [string, string][] = [['verified', 'Verified'], ['conflicting', 'Conflicting'], ['assumption', 'Assumptions'], ['open', 'Open questions']];
  const srcN = (id: string) => sources.find((s) => s.id === id)?.n;
  const KIND_TEXT: Record<string, string> = { pdf: 'PDF', academic: 'Paper', file: 'File', browser: 'Browser page', library: 'Library', workspace: 'Workspace' };
</script>

<div class="sp">
  {#if !ordered.length}
    <p class="small muted pad">{loading ? 'Loading the sources…' : 'Pages, papers and files the agents read for this answer appear here, numbered as the answer cites them.'}</p>
  {:else}
    <ol class="src" bind:this={list} aria-label="Sources">
      {#each ordered as s (s.id)}
        {@const dom = s.domain || site(s.final_url || s.url)}
        <li data-n={s.n} class:on={panel.source === s.n}>
          <span class="n">{s.n ?? '·'}</span>
          <div class="b">
            <div class="hd-line">
              {#if s.favicon_url && !brokenIcons[s.id]}
                <img class="fav" src={s.favicon_url} alt="" width="14" height="14" onerror={() => (brokenIcons = { ...brokenIcons, [s.id]: true })} />
              {/if}
              {#if safeUrl(s.url)}
                <a href={s.url} target="_blank" rel="noopener noreferrer nofollow">{pageTitle(s.title) || dom || s.url}</a>
              {:else}
                <span>{pageTitle(s.title) || s.url}</span>
              {/if}
            </div>
            <span class="u" title={s.final_url || s.url}>{dom || s.final_url || s.url}</span>
            <span class="tiny muted">
              {[
                s.kind && s.kind !== 'web' ? (KIND_TEXT[s.kind] ?? s.kind) : '',
                s.retrieved_at ? `retrieved ${day(s.retrieved_at)}` : '',
                s.meta?.published ? `published ${s.meta.published}` : '',
                s.query ? `query: ${s.query}` : ''
              ].filter(Boolean).join(' · ')}
            </span>
            {#if s.snippet}<p class="sn">{snippetText(s.snippet)}</p>{/if}
          </div>
        </li>
      {/each}
    </ol>
  {/if}

  {#if projectId}
    <section class="fd" aria-label="Findings">
      <h3>Findings</h3>
      {#if fs?.error}<p class="small err">{fs.error}</p>
      {:else if !mine.length}<p class="small muted">No findings recorded{fs?.items.length ? ' for this conversation' : ' in this project'} yet.</p>
      {:else}
        {#each GROUPS as [k, label] (k)}
          {@const g = mine.filter((x) => x.status === k)}
          {#if g.length}
            <h4 class="fg {k}">{#if k === 'verified'}<Icon name="check" size={13} />{:else if k === 'conflicting'}<Icon name="warn" size={13} />{:else if k === 'assumption'}<Icon name="info" size={13} />{:else}<Icon name="help" size={13} />{/if}{label}</h4>
            <ul class="fl">{#each g as x (x.id)}<li>{plainLine(x.claim)}{#if x.source_ids?.length}<span class="refs">{#each x.source_ids as sid (sid)}{#if srcN(sid)}<button class="cite" onclick={() => (panel.source = srcN(sid)!)} aria-label={`Source ${srcN(sid)}`}>{srcN(sid)}</button>{/if}{/each}</span>{/if}{#if x.notes}<span class="tiny muted nt">{plainLine(x.notes)}</span>{/if}</li>{/each}</ul>
          {/if}
        {/each}
      {/if}
    </section>
  {/if}
</div>

<style>
  .sp { padding: 6px 0 16px; }
  .pad { margin: 12px; }
  .src { list-style: none; margin: 0; padding: 0 6px; display: grid; gap: 2px; }
  .src li { display: flex; gap: 10px; padding: 8px 8px; border-radius: var(--radius-sm); scroll-margin: 8px; }
  .src li.on { background: var(--selected); }
  .n { flex: none; min-width: 20px; height: 20px; padding: 0 4px; box-sizing: border-box; border-radius: 6px; background: var(--bg-2); color: var(--fg-2); font-size: 12px; font-weight: 600; display: grid; place-items: center; font-variant-numeric: tabular-nums; }
  .b { display: grid; gap: 2px; min-width: 0; font-size: 13.5px; }
  .hd-line { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .fav { flex: none; border-radius: 3px; object-fit: contain; }
  .b a { color: var(--fg); text-decoration: none; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .b a:hover { text-decoration: underline; }
  .u { font-size: 12px; color: var(--accent); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sn { margin: 2px 0 0; font-size: 12.5px; color: var(--fg-2); display: -webkit-box; -webkit-line-clamp: 3; line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
  .fd { margin: 14px 14px 0; padding-top: 12px; border-top: 1px solid var(--border); display: grid; gap: 4px; }
  h3 { font-size: 14px; }
  .fg { display: flex; align-items: center; gap: 6px; font-size: 13px; margin: 8px 0 2px; }
  .fg.verified { color: var(--success); } .fg.conflicting { color: var(--warn); } .fg.assumption, .fg.open { color: var(--fg-2); }
  .fl { margin: 0; padding-left: 20px; display: grid; gap: 4px; font-size: 13.5px; }
  .refs { margin-left: 4px; display: inline-flex; gap: 2px; }
  .cite { all: unset; cursor: pointer; font-size: 11px; min-width: 16px; height: 16px; padding: 0 3px; box-sizing: border-box; border-radius: 4px; background: var(--bg-2); color: var(--fg-2); display: inline-grid; place-items: center; vertical-align: 1px; }
  .cite:hover { background: var(--hover); color: var(--fg); } .cite:focus-visible { outline: 2px solid var(--accent); }
  .nt { display: block; }
</style>
