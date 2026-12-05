<script lang="ts">
  // One ChatGPT Work-style collapsible activity group corresponding to real execution events (inspections, web searches,
  // document reads, library lookups, file edits, automated tests, deliverables, or subagent delegation).
  // Renders inline web research favicon chips beneath research rows and expands to inspect raw tool calls, outputs and diffs.
  import Icon from '$lib/components/Icon.svelte';
  import StatusMark from './StatusMark.svelte';
  import ToolRow from './ToolRow.svelte';
  import { safeUrl, site } from '$lib/work2/format';
  import { sourceTitle } from '$lib/work2/sidebar';
  import type { ActivityGroup, ActivitySource } from '$lib/work2/activity';

  let { g, who, onterminal, onsource }: {
    g: ActivityGroup;
    who?: (agentId: string) => string;
    onterminal?: () => void;
    onsource?: (n: number) => void;
  } = $props();

  const INITIAL_CHIPS = 4;
  let open = $state(false);
  let showAll = $state(false);
  let brokenFavs = $state<Record<string, boolean>>({});

  const visibleSources = $derived(showAll ? g.sources : g.sources.slice(0, INITIAL_CHIPS));
  const extraCount = $derived(Math.max(0, g.sources.length - INITIAL_CHIPS));
  const previewMore = $derived(g.sources.slice(INITIAL_CHIPS, INITIAL_CHIPS + 3));

  function hostLabel(s: ActivitySource): string {
    return (s.domain || (s.url ? site(s.url) : '') || sourceTitle(s) || s.url || 'source').replace(/^www\./, '');
  }

  function monogram(s: ActivitySource): string {
    const h = hostLabel(s).replace(/^[^a-zA-Z0-9]+/, '');
    return (h[0] || 'W').toUpperCase();
  }

  function markBroken(id: string) {
    if (!brokenFavs[id]) brokenFavs = { ...brokenFavs, [id]: true };
  }
</script>

<div class="ag" class:open data-testid="actions" data-category={g.category}>
  <button type="button" class="hdr" aria-expanded={open} onclick={() => (open = !open)}>
    <span class="ic" class:live={g.running} aria-hidden="true"><Icon name={g.icon} size={14} /></span>
    <span class="lbl">{g.label}</span>
    {#if g.detail && !g.sources.length}<span class="det" title={g.detail}>{g.detail}</span>{/if}
    {#if g.failed}<span class="fail">{g.failed} failed</span>{/if}
    {#if g.running}<StatusMark status="running" bare />{/if}
    <span class="chev" class:shut={!open} aria-hidden="true"><Icon name="chevdown" size={12} /></span>
  </button>

  {#if g.sources.length}
    <div class="src-tray" aria-label="Web research sources">
      {#each visibleSources as s (s.id)}
        {@const host = hostLabel(s)}
        {@const tip = s.title && s.title !== host ? `${s.title} (${host})` : host}
        {#if s.n && onsource}
          <button type="button" class="src-chip" onclick={() => onsource(s.n!)} title={tip}>
            <span class="fav" aria-hidden="true">
              {#if s.favicon_url && !brokenFavs[s.id]}
                <img src={s.favicon_url} alt="" width="14" height="14" loading="lazy" onerror={() => markBroken(s.id)} />
              {:else}
                <span class="mono-fav">{monogram(s)}</span>
              {/if}
            </span>
            <span class="host">{host}</span>
          </button>
        {:else if safeUrl(s.url)}
          <a class="src-chip" href={s.url} target="_blank" rel="noopener noreferrer nofollow" title={tip}>
            <span class="fav" aria-hidden="true">
              {#if s.favicon_url && !brokenFavs[s.id]}
                <img src={s.favicon_url} alt="" width="14" height="14" loading="lazy" onerror={() => markBroken(s.id)} />
              {:else}
                <span class="mono-fav">{monogram(s)}</span>
              {/if}
            </span>
            <span class="host">{host}</span>
          </a>
        {:else}
          <span class="src-chip" title={tip}>
            <span class="fav" aria-hidden="true"><span class="mono-fav">{monogram(s)}</span></span>
            <span class="host">{host}</span>
          </span>
        {/if}
      {/each}
      {#if extraCount > 0 && !showAll}
        <button type="button" class="src-chip more" onclick={() => (showAll = true)} data-testid="sources-more">
          <span class="mini-stack" aria-hidden="true">
            {#each previewMore as ps (ps.id)}
              <span class="mini-fav">
                {#if ps.favicon_url && !brokenFavs[ps.id]}
                  <img src={ps.favicon_url} alt="" width="12" height="12" loading="lazy" onerror={() => markBroken(ps.id)} />
                {:else}
                  <span class="mono-fav">{monogram(ps)}</span>
                {/if}
              </span>
            {/each}
          </span>
          <span>+{extraCount} more</span>
        </button>
      {:else if extraCount > 0 && showAll}
        <button type="button" class="src-chip more" onclick={() => (showAll = false)}>Show less</button>
      {/if}
    </div>
  {/if}

  <div class="list" hidden={!open}>
    {#each g.tools as t (t.id)}
      <ToolRow {t} who={who?.(t.agent_id) ?? ''} {onterminal} />
    {/each}
  </div>
</div>

<style>
  .ag { min-width: 0; }
  .hdr {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 8px;
    max-width: 100%;
    min-height: 28px;
    padding: 3px 6px 3px 0;
    border-radius: var(--radius-sm);
    cursor: pointer;
    font-size: 13px;
    color: var(--fg-muted);
    transition: color var(--fast) var(--ease);
  }
  .hdr:hover { color: var(--fg); }
  .hdr:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .chev { display: grid; color: var(--fg-muted); flex: none; opacity: 0.7; transition: transform var(--fast) var(--ease), opacity var(--fast) var(--ease); }
  .hdr:hover .chev, .ag.open .chev { opacity: 1; }
  .chev.shut { transform: rotate(-90deg); }
  .ic { display: grid; color: var(--fg-muted); flex: none; }
  .ic.live { color: var(--info); }
  .lbl { font-weight: 500; color: inherit; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
  .det {
    color: var(--fg-muted);
    font-size: 12px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
    opacity: 0.85;
  }
  .fail { color: var(--danger); font-size: 12px; font-weight: 500; white-space: nowrap; flex: none; }
  .src-tray {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    margin: 2px 0 8px 7px;
    padding: 2px 0 2px 14px;
    border-left: 1.5px solid var(--border);
  }
  .src-chip {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    max-width: 220px;
    height: 25px;
    padding: 0 9px 0 6px;
    border-radius: var(--radius-chip);
    border: 1px solid var(--border);
    background: var(--bg-2);
    font-size: 12px;
    color: var(--fg-2);
    cursor: pointer;
    text-decoration: none;
    transition: background-color var(--fast) var(--ease), border-color var(--fast) var(--ease), color var(--fast) var(--ease);
  }
  .src-chip:hover { background: var(--hover); color: var(--fg); border-color: var(--border-strong); }
  .src-chip:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .fav {
    width: 14px;
    height: 14px;
    border-radius: 50%;
    overflow: hidden;
    display: grid;
    place-items: center;
    flex: none;
    background: var(--card-bg);
  }
  .fav img { display: block; width: 14px; height: 14px; object-fit: cover; border-radius: 50%; }
  .mono-fav {
    display: grid;
    place-items: center;
    width: 100%;
    height: 100%;
    font-size: 9px;
    font-weight: 600;
    line-height: 1;
    color: var(--fg-2);
    background: var(--selected);
  }
  .host { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .src-chip.more { color: var(--fg-muted); padding: 0 9px; }
  .mini-stack { display: inline-flex; align-items: center; }
  .mini-fav {
    width: 13px;
    height: 13px;
    border-radius: 50%;
    overflow: hidden;
    border: 1px solid var(--bg-2);
    background: var(--card-bg);
    display: grid;
    place-items: center;
  }
  .mini-fav + .mini-fav { margin-left: -4px; }
  .mini-fav img { display: block; width: 100%; height: 100%; object-fit: cover; }
  .list {
    margin: 2px 0 6px 7px;
    padding: 2px 0 2px 14px;
    border-left: 1.5px solid var(--border);
    display: grid;
    gap: 2px;
    min-width: 0;
  }
  @media (max-width: 560px) { .det { display: none; } }
  @media (pointer: coarse) { .hdr { min-height: 38px; } }
</style>
