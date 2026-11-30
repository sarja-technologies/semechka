<script lang="ts">
  // The agents of one run, and the selected one in full: its model (its totals once it ends), its steps with the thought behind each, its tool calls, and what it does
  // now as it streams. The tree stays in view above it. "Stop this agent" cancels it and its children; the run goes on.
  import { tick, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import AgentTree from './AgentTree.svelte';
  import StatusMark from './StatusMark.svelte';
  import Actions from './Actions.svelte';
  import StepReasoning from './StepReasoning.svelte';
  import LiveTurn from './LiveTurn.svelte';
  import { agentActive, agentName, isDone, joinTools, leadId, tokens, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed, tokensText } from '$lib/work2/format';
  import { modelLabel } from '$lib/work2/store.svelte';
  import { panel, showTab } from '$lib/work2/panel.svelte';
  import { transcript, errMsg } from '$lib/work2/client';
  import type { ConvView } from '$lib/work2/conv.svelte';

  let { view, f, now }: { view: ConvView; f: RunFold | null; now: number } = $props();
  const lead = $derived(f ? leadId(f) : null);
  const sel = $derived(f && panel.agent && f.agents[panel.agent] ? f.agents[panel.agent] : f && lead ? f.agents[lead] : null);
  function pick(id: string) { panel.agent = id; }

  // a working agent's column follows its newest line until the reader scrolls away; a finished one is read from the top
  let box: HTMLElement | undefined = $state();
  let pinned = true;
  const working = $derived(!!sel && !!f && agentActive(sel) && !isDone(f));
  function onScroll() { if (box) pinned = box.scrollHeight - box.scrollTop - box.clientHeight < 80; }
  $effect(() => { void sel?.id; untrack(() => { pinned = working; if (!working) tick().then(() => box?.scrollTo({ top: 0 })); }); });
  $effect(() => { void f; void sel; if (working && pinned) tick().then(() => { if (pinned) box?.scrollTo({ top: box.scrollHeight }); }); });
  // a step that was only a thought leaves nothing to show when thinking is hidden
  const items = $derived((sel?.items ?? []).filter((it) => panel.thinking || it.k !== 'step' || it.final || it.text.trim()));
  const ms = $derived(sel ? sel.used_wall_ms ?? elapsed(sel.started_at, sel.finished_at, now) : null);

  // a finished run's agent steps come from its transcript (they are not in the snapshot)
  let tx = $state<{ for: string; steps: any[]; error: string } | null>(null);
  $effect(() => {
    const a = sel, run = f;
    if (!a || !run || a.items.length || !isDone(run) || tx?.for === a.id) return;
    tx = { for: a.id, steps: [], error: '' };
    transcript(run.run.id, a.id).then((r) => { if (tx?.for === a.id) tx = { for: a.id, steps: r.steps ?? [], error: '' }; })
      .catch((e) => { if (tx?.for === a.id) tx = { for: a.id, steps: [], error: errMsg(e) }; });
  });
  let stopping = $state('');
  async function stopAgent(id: string) { stopping = id; await view.cancelAgent(id); stopping = ''; }
</script>

<div class="ap">
  {#if !f || !f.order.length}
    <p class="small muted pad">Agents appear here once the work starts.</p>
  {:else}
    {#if f.order.length > 1}<div class="treebox"><AgentTree {f} {now} selected={sel?.id ?? null} onselect={pick} /></div>{/if}
    {#if sel}
      <section class="sel" bind:this={box} onscroll={onScroll} aria-label={agentName(sel)} data-testid="agent-detail">
        <div class="hd">
          <h3>{agentName(sel)}</h3>
          <StatusMark status={sel.status} />
          <span class="grow"></span>
          {#if sel.id !== lead && agentActive(sel) && !isDone(f)}
            <button class="btn ghost sm" disabled={stopping === sel.id || sel.status === 'cancelling'} onclick={() => stopAgent(sel.id)} aria-label="Stop this agent" title="Cancel this agent and the agents it started; the run goes on">
              <Icon name="stop" size={13} /> Stop</button>
          {/if}
        </div>
        <dl class="kv2">
          {#if sel.model_id || sel.model_label}<dt>Model</dt><dd>{sel.model_label || modelLabel(sel.model_id)}</dd>{/if}
          {#if !working && tokens(sel)}<dt>Tokens</dt><dd>{tokensText(sel.used_tokens_in)} in, {tokensText(sel.used_tokens_out)} out</dd>{/if}
          {#if !working && sel.used_tool_calls}<dt>Tool calls</dt><dd>{sel.used_tool_calls}</dd>{/if}
          {#if !working && ms}<dt>Time</dt><dd>{duration(ms)}</dd>{/if}
        </dl>
        {#if sel.error}<p class="note bad"><Icon name="warn" size={13} />{sel.error}</p>{/if}
        {#if sel.result_summary}<div class="res"><h4>Result</h4><Markdown text={sel.result_summary} /></div>{/if}

        <div class="items">
          {#each joinTools(items, (x) => (x.k === 'tool' && f.tools[x.id] ? x.id : null)) as { row: it, tools } (it.key)}
            {#if it.k === 'step' && it.final}<details class="fin"><summary><span class="chev"><Icon name="chevdown" size={12} /></span>Wrote the answer</summary><div class="step">
              {#if it.has_reasoning || it.reasoning}<StepReasoning {view} rid={f.run.id} aid={it.agent_id} n={it.n} text={it.reasoning ?? ''} partial={!!it.partial} />{/if}<Markdown text={it.text} /></div></details>
            {:else if it.k === 'step'}<div class="step">{#if it.has_reasoning || it.reasoning}<StepReasoning {view} rid={f.run.id} aid={it.agent_id} n={it.n} text={it.reasoning ?? ''} partial={!!it.partial} />{/if}{#if it.text.trim()}<Markdown text={it.text} />{/if}</div>
            {:else if tools.length}<Actions tools={tools.map((id) => f.tools[id])} onterminal={() => showTab('terminal')} />
            {:else if it.k === 'notice'}<p class="note {it.level}"><Icon name="info" size={13} />{it.text}</p>
            {/if}
          {/each}
          {#if !sel.items.length && tx?.for === sel.id}
            {#if tx.error}<p class="small err">{tx.error}</p>
            {:else}{#each tx.steps as s, i (i)}{#if s.kind === 'assistant' && (s.content || (s.reasoning && panel.thinking))}<div class="step">{#if s.reasoning}<StepReasoning {view} rid={f.run.id} aid={sel.id} n={s.n} text={s.reasoning} />{/if}{#if s.content}<Markdown text={s.content} />{/if}</div>{/if}{/each}{/if}
          {/if}
          {#if agentActive(sel) && !isDone(f)}
            <LiveTurn {f} a={sel} />
          {/if}
        </div>
      </section>
    {/if}
  {/if}
</div>

<style>
  .ap { display: flex; flex-direction: column; min-height: 0; flex: 1; }
  .pad { margin: 12px; }
  .treebox { flex: none; max-height: 42%; overflow-y: auto; padding: 6px 6px 8px; border-bottom: 1px solid var(--border); }
  .sel { flex: 1; min-height: 0; overflow: hidden auto; padding: 10px 12px 16px; display: grid; align-content: start; gap: 8px; min-width: 0; }
  .hd { display: flex; align-items: center; gap: 8px; min-height: 28px; }
  h3 { font-size: 14px; min-width: 0; overflow-wrap: anywhere; }
  h4 { font-size: 13px; margin-bottom: 2px; }
  .kv2 { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 0; font-size: 13px; }
  .kv2 dt { color: var(--fg-muted); } .kv2 dd { margin: 0; color: var(--fg-2); font-variant-numeric: tabular-nums; }
  .res { border-left: 2px solid var(--border-strong); padding-left: 10px; font-size: 14px; }
  .items { display: grid; gap: 2px; min-width: 0; }
  .step { font-size: 14px; margin: 4px 0; color: var(--fg); min-width: 0; }
  .fin summary { list-style: none; display: flex; align-items: center; gap: 6px; cursor: pointer; font-size: 13px; color: var(--fg-2); min-height: 28px; }
  .fin summary::-webkit-details-marker { display: none; }
  .fin summary:hover { color: var(--fg); } .fin summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; border-radius: 4px; }
  .fin .chev { display: grid; color: var(--fg-muted); transform: rotate(-90deg); transition: transform var(--fast) var(--ease); } .fin[open] .chev { transform: none; }
  .note { display: flex; gap: 6px; align-items: flex-start; margin: 2px 0; font-size: 13px; }
  .note :global(svg) { flex: none; margin-top: 3px; }
  .note.bad { color: var(--danger); } .note.warn { color: var(--warn); }
  .items :global(.words) { margin-left: 0; }
</style>
