<script lang="ts">
  // One ChatGPT Work-style collapsible activity group corresponding to real execution events (inspections, web searches,
  // document reads, library lookups, file edits, automated tests, deliverables, or subagent delegation).
  // Expands to inspect individual tool calls, arguments, outputs, diffs and discovered sources.
  import Icon from '$lib/components/Icon.svelte';
  import StatusMark from './StatusMark.svelte';
  import ToolRow from './ToolRow.svelte';
  import { site } from '$lib/work2/format';
  import { sourceTitle } from '$lib/work2/sidebar';
  import type { ActivityGroup } from '$lib/work2/activity';

  let { g, who, onterminal, onsource }: {
    g: ActivityGroup;
    who?: (agentId: string) => string;
    onterminal?: () => void;
    onsource?: (n: number) => void;
  } = $props();

  let open = $state(false);
</script>

<div class="ag" class:open data-testid="actions" data-category={g.category}>
  <button type="button" class="hdr" aria-expanded={open} onclick={() => (open = !open)}>
    <span class="chev" class:shut={!open} aria-hidden="true"><Icon name="chevdown" size={12} /></span>
    <span class="ic" class:live={g.running} aria-hidden="true"><Icon name={g.icon} size={14} /></span>
    <span class="lbl">{g.label}</span>
    {#if g.detail}<span class="det" title={g.detail}>{g.detail}</span>{/if}
    {#if g.failed}<span class="fail">{g.failed} failed</span>{/if}
    {#if g.running}<StatusMark status="running" bare />{/if}
  </button>

  <div class="list" hidden={!open}>
    {#if g.sources.length}
      <div class="srcs" aria-label="Sources read">
        {#each g.sources as s (s.id)}
          {#if s.n && onsource}
            <button type="button" class="src" onclick={() => onsource(s.n!)} title={s.url}>
              <span class="sn">{s.n}</span><span class="st">{sourceTitle(s)}</span><span class="sd">{site(s.url)}</span>
            </button>
          {:else}
            <a class="src" href={s.url} target="_blank" rel="noopener noreferrer nofollow" title={s.url}>
              {#if s.n}<span class="sn">{s.n}</span>{/if}<span class="st">{sourceTitle(s)}</span><span class="sd">{site(s.url)}</span>
            </a>
          {/if}
        {/each}
      </div>
    {/if}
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
    display: flex;
    align-items: center;
    gap: 7px;
    width: 100%;
    min-height: 28px;
    padding: 2px 6px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    font-size: 13px;
    color: var(--fg-2);
  }
  .hdr:hover { background: var(--hover); color: var(--fg); }
  .hdr:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .chev { display: grid; color: var(--fg-muted); flex: none; transition: transform var(--fast) var(--ease); }
  .chev.shut { transform: rotate(-90deg); }
  .ic { display: grid; color: var(--fg-muted); flex: none; }
  .ic.live { color: var(--info); }
  .lbl { font-weight: 500; color: var(--fg); white-space: nowrap; flex: none; }
  .det {
    color: var(--fg-muted);
    font-size: 12px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
    flex: 1;
  }
  .fail { color: var(--danger); font-size: 12px; font-weight: 500; white-space: nowrap; flex: none; }
  .list { padding: 2px 0 4px 18px; display: grid; gap: 2px; min-width: 0; }
  .srcs { display: flex; flex-wrap: wrap; gap: 4px; margin: 2px 0 4px 6px; }
  .src {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    max-width: 280px;
    height: 24px;
    padding: 0 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--surface);
    font-size: 12px;
    color: var(--fg-2);
    cursor: pointer;
    text-decoration: none;
  }
  .src:hover { background: var(--hover); color: var(--fg); border-color: var(--border-strong); }
  .src:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .sn { font-weight: 600; color: var(--link); font-variant-numeric: tabular-nums; flex: none; }
  .st { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .sd { color: var(--fg-muted); font-size: 11px; flex: none; }
  @media (max-width: 560px) { .det, .sd { display: none; } .lbl { overflow: hidden; text-overflow: ellipsis; flex: 1; min-width: 0; } }
  @media (pointer: coarse) { .hdr { min-height: 40px; } }
</style>
