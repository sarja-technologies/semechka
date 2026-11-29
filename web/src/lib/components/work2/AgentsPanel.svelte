<script lang="ts">
  // The agents of one run: the tree (role, objective, model, status, tokens and time from the server's counters), and the
  // selected agent in full: what it was asked, its steps and tool calls, and its words as they stream (selecting an agent
  // asks the server for its token deltas: focus=). "Stop this agent" cancels it and its children; the run goes on.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import StreamText from '$lib/components/StreamText.svelte';
  import Thinking from '$lib/components/chat/Thinking.svelte';
  import AgentTree from './AgentTree.svelte';
  import StatusMark from './StatusMark.svelte';
  import ToolRow from './ToolRow.svelte';
  import StepReasoning from './StepReasoning.svelte';
  import { agentActive, isDone, leadId, roleLabel, tokens, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed, tokensText } from '$lib/work2/format';
  import { modelLabel } from '$lib/work2/store.svelte';
  import { panel, showTab } from '$lib/work2/panel.svelte';
  import { transcript, errMsg } from '$lib/work2/client';
  import type { ConvView } from '$lib/work2/conv.svelte';

  let { view, f, now }: { view: ConvView; f: RunFold | null; now: number } = $props();
  const lead = $derived(f ? leadId(f) : null);
  const sel = $derived(f && panel.agent && f.agents[panel.agent] ? f.agents[panel.agent] : f && lead ? f.agents[lead] : null);
  function pick(id: string) { panel.agent = id; view.setFocus(id === lead ? null : id); }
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
    <p class="small muted pad">Agents appear here once a run starts: the lead, and the agents it starts for parts of the work.</p>
  {:else}
    <div class="treebox"><AgentTree {f} {now} selected={sel?.id ?? null} onselect={pick} /></div>
    {#if sel}
      <section class="sel" aria-label={`${roleLabel(sel.role)} details`} data-testid="agent-detail">
        <div class="hd">
          <h3>{sel.id === lead ? 'Lead' : roleLabel(sel.role)}</h3>
          <StatusMark status={sel.status} />
          <span class="grow"></span>
          {#if sel.id !== lead && agentActive(sel) && !isDone(f)}
            <button class="btn ghost sm" disabled={stopping === sel.id || sel.status === 'cancelling'} onclick={() => stopAgent(sel.id)} title="Cancel this agent and the agents it started; the run goes on">
              <Icon name="stop" size={13} /> Stop this agent</button>
          {/if}
        </div>
        {#if sel.title}<p class="obj">{sel.title}</p>{/if}
        <dl class="kv2">
          {#if sel.model_id || sel.model_label}<dt>Model</dt><dd>{sel.model_label || modelLabel(sel.model_id)}</dd>{/if}
          {#if tokens(sel)}<dt>Tokens</dt><dd>{tokensText(sel.used_tokens_in)} in, {tokensText(sel.used_tokens_out)} out</dd>{/if}
          {#if sel.used_tool_calls}<dt>Tool calls</dt><dd>{sel.used_tool_calls}</dd>{/if}
          {#if ms}<dt>Time</dt><dd>{duration(ms)}</dd>{/if}
        </dl>
        {#if sel.error}<p class="note bad"><Icon name="warn" size={13} />{sel.error}</p>{/if}
        {#if sel.result_summary}<div class="res"><h4>Result</h4><Markdown text={sel.result_summary} /></div>{/if}

        <div class="items">
          {#each sel.items as it (it.key)}
            {#if it.k === 'step' && it.final}<details class="fin"><summary><span class="chev"><Icon name="chevdown" size={12} /></span>Wrote the answer</summary><div class="step">
              {#if it.has_reasoning || it.reasoning}<StepReasoning {view} rid={f.run.id} aid={it.agent_id} n={it.n} text={it.reasoning ?? ''} />{/if}<Markdown text={it.text} /></div></details>
            {:else if it.k === 'step'}<div class="step">{#if it.has_reasoning || it.reasoning}<StepReasoning {view} rid={f.run.id} aid={it.agent_id} n={it.n} text={it.reasoning ?? ''} />{/if}<Markdown text={it.text} /></div>
            {:else if it.k === 'tool' && f.tools[it.id]}<ToolRow t={f.tools[it.id]} onterminal={() => showTab('terminal')} {view} rid={f.run.id} why={f.why[it.id]} />
            {:else if it.k === 'notice'}<p class="note {it.level}"><Icon name="info" size={13} />{it.text}</p>
            {/if}
          {/each}
          {#if !sel.items.length && tx?.for === sel.id}
            {#if tx.error}<p class="small err">{tx.error}</p>
            {:else}{#each tx.steps as s, i (i)}{#if s.kind === 'assistant' && (s.content || s.reasoning)}<div class="step">{#if s.reasoning}<StepReasoning {view} rid={f.run.id} aid={sel.id} n={s.n} text={s.reasoning} />{/if}{#if s.content}<Markdown text={s.content} />{/if}</div>{/if}{/each}{/if}
          {/if}
          {#if agentActive(sel) && !isDone(f)}
            {#if sel.live.reasoning}<Thinking text={sel.live.reasoning} live />{/if}
            {#if sel.live.text}<div class="live"><StreamText text={sel.live.text} /></div>
            {:else if !sel.items.length}<p class="small muted">{sel.status === 'queued' ? 'Waiting to start.' : 'Working. Its steps appear here as it completes them.'}</p>{/if}
          {/if}
        </div>
      </section>
    {/if}
  {/if}
</div>

<style>
  .ap { display: flex; flex-direction: column; min-height: 0; overflow: auto; flex: 1; }
  .pad { margin: 12px; }
  .treebox { padding: 6px 6px 8px; border-bottom: 1px solid var(--border); }
  .sel { padding: 10px 12px 16px; display: grid; gap: 8px; min-width: 0; }
  .hd { display: flex; align-items: center; gap: 8px; min-height: 28px; }
  h3 { font-size: 14px; }
  h4 { font-size: 13px; margin-bottom: 2px; }
  .obj { margin: 0; font-size: 14px; color: var(--fg); }
  .kv2 { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 0; font-size: 13px; }
  .kv2 dt { color: var(--fg-muted); } .kv2 dd { margin: 0; color: var(--fg-2); font-variant-numeric: tabular-nums; }
  .res { border-left: 2px solid var(--border-strong); padding-left: 10px; font-size: 14px; }
  .items { display: grid; gap: 2px; min-width: 0; }
  .step { font-size: 13.5px; margin: 4px 0; color: var(--fg-2); }
  .fin summary { list-style: none; display: flex; align-items: center; gap: 6px; cursor: pointer; font-size: 13px; color: var(--fg-2); min-height: 28px; }
  .fin summary::-webkit-details-marker { display: none; }
  .fin summary:hover { color: var(--fg); } .fin summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; border-radius: 4px; }
  .fin .chev { display: grid; color: var(--fg-muted); transform: rotate(-90deg); transition: transform var(--fast) var(--ease); } .fin[open] .chev { transform: none; }
  .note { display: flex; gap: 6px; align-items: flex-start; margin: 2px 0; font-size: 13px; }
  .note :global(svg) { flex: none; margin-top: 3px; }
  .note.bad { color: var(--danger); } .note.warn { color: var(--warn); }
  .live { font-size: 13.5px; }
</style>
