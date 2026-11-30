<script lang="ts">
  // The run's agents when thinking is hidden: one row for each that is not finished, with what it does and for how long.
  // Those that wait for a free place come last. A row opens its agent beside the conversation.
  import StatusMark from './StatusMark.svelte';
  import { agentActive, agentName, doingNow, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed } from '$lib/work2/format';
  import { showTab } from '$lib/work2/panel.svelte';
  let { f, now }: { f: RunFold; now: number } = $props();
  const rows = $derived(f.order.map((id) => f.agents[id]).filter(agentActive)
    .sort((a, b) => Number(a.status === 'queued') - Number(b.status === 'queued')));
  function time(started?: number | null) { const ms = elapsed(started, null, now); return started && ms != null ? duration(ms) : ''; }
</script>

<ul class="dash" aria-label="Running agents" data-testid="agent-dash">
  {#each rows as a (a.id)}
    <li><button type="button" class="row" onclick={() => showTab('agents', { agent: a.id, run: f.run.id })} title="Open this agent">
      <StatusMark status={a.status} bare />
      <span class="name">{agentName(a)}</span>
      <span class="now">{doingNow(f, a, false, false)}</span>
      <span class="time">{time(a.started_at)}</span>
    </button></li>
  {/each}
</ul>

<style>
  .dash { list-style: none; margin: 8px 0 0; padding: 0; }
  .row { all: unset; box-sizing: border-box; display: grid; grid-template-columns: 14px minmax(0, 2fr) minmax(0, 3fr) 76px; align-items: baseline; column-gap: 12px;
    width: 100%; min-height: 36px; padding: 8px 6px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; }
  .row:hover { background: var(--hover); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .name { color: var(--fg); overflow-wrap: anywhere; }
  .now { color: var(--fg-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .time { color: var(--fg-muted); text-align: right; white-space: nowrap; font-size: 13px; font-variant-numeric: tabular-nums; }
  @media (max-width: 560px) {
    .row { grid-template-columns: 14px minmax(0, 1fr) max-content; row-gap: 2px; }
    .now { grid-column: 2 / -1; grid-row: 2; }
  }
</style>
