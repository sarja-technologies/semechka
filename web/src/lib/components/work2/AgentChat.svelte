<script lang="ts">
  // One agent's chat, in the main column in place of the conversation: its name and state, Stop, its model and totals, its
  // steps with the thought behind each, its tool calls folded, what it does now as it streams, and every approval that the run
  // waits for a person (whichever agent asked). A finished agent's steps come from its transcript (they are not in the live snapshot).
  // Messages still go to the orchestrator: the composer below sends them and returns to the conversation.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import Actions from './Actions.svelte';
  import ApprovalCard from './ApprovalCard.svelte';
  import StatusMark from './StatusMark.svelte';
  import StepReasoning from './StepReasoning.svelte';
  import LiveTurn from './LiveTurn.svelte';
  import { agentActive, agentName, isDone, joinTools, leadId, pendingApprovals, tokens, type AgentView, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed, tokensText } from '$lib/work2/format';
  import { modelLabel } from '$lib/work2/store.svelte';
  import { panel, showTab, backToConversation } from '$lib/work2/panel.svelte';
  import { transcript, errMsg } from '$lib/work2/client';
  import type { ConvView } from '$lib/work2/conv.svelte';

  let { view, f, a, now }: { view: ConvView; f: RunFold; a: AgentView; now: number } = $props();
  const lead = $derived(leadId(f));
  const working = $derived(agentActive(a) && !isDone(f));
  const ms = $derived(a.used_wall_ms ?? elapsed(a.started_at, a.finished_at, now));
  // every approval the run is waiting for, whichever agent asked: a person decides them from any chat of the run
  const waiting = $derived(pendingApprovals(f));
  const whoOf = (id: string) => (!id || id === lead ? 'Orchestrator' : agentName(f.agents[id]));
  // the steps that show: a step that was only a thought leaves nothing to show when thinking is hidden
  const items = $derived(a.items.filter((it) => panel.thinking || it.k !== 'step' || it.final || it.text.trim()));

  // a finished run's agent steps come from its transcript (they are not in the snapshot)
  let tx = $state<{ for: string; steps: any[]; error: string } | null>(null);
  $effect(() => {
    const id = a.id, rid = f.run.id;
    if (a.items.length || !isDone(f) || tx?.for === id) return;
    tx = { for: id, steps: [], error: '' };
    transcript(rid, id).then((r) => { if (tx?.for === id) tx = { for: id, steps: r.steps ?? [], error: '' }; })
      .catch((e) => { if (tx?.for === id) tx = { for: id, steps: [], error: errMsg(e) }; });
  });
  let stopping = $state(false);
  async function stopAgent() { stopping = true; await view.cancelAgent(a.id); stopping = false; }
</script>

<section class="ac" aria-label={agentName(a)} data-testid="agent-detail" data-agent={a.id}>
  <div class="hd">
    <button type="button" class="btn ghost sm back" onclick={backToConversation} data-testid="back-to-conversation">
      <Icon name="chevleft" size={14} /><span>Back to the conversation</span></button>
  </div>
  <div class="hd2">
    <h3>{agentName(a)}</h3>
    <StatusMark status={a.status} />
    <span class="grow"></span>
    {#if a.id !== lead && agentActive(a) && !isDone(f)}
      <button class="btn ghost sm" disabled={stopping || a.status === 'cancelling'} onclick={stopAgent} aria-label="Stop this agent" title="Cancel this agent and the agents it started; the run goes on">
        <Icon name="stop" size={13} /> Stop</button>
    {/if}
  </div>
  <dl class="kv2">
    {#if a.model_id || a.model_label}<dt>Model</dt><dd>{a.model_label || modelLabel(a.model_id)}</dd>{/if}
    {#if !working && tokens(a)}<dt>Tokens</dt><dd>{tokensText(a.used_tokens_in)} in, {tokensText(a.used_tokens_out)} out</dd>{/if}
    {#if !working && a.used_tool_calls}<dt>Tool calls</dt><dd>{a.used_tool_calls}</dd>{/if}
    {#if !working && ms}<dt>Time</dt><dd>{duration(ms)}</dd>{/if}
  </dl>
  {#if a.error}<p class="note bad"><Icon name="warn" size={13} />{a.error}</p>{/if}
  {#if a.result_summary}<div class="res"><h4>Result</h4><Markdown text={a.result_summary} /></div>{/if}

  {#each waiting as x (x.id)}
    <ApprovalCard a={x} who={whoOf(x.agent_id)} ondecide={(id, d, n) => view.decide(id, d, n)} />
  {/each}

  <div class="items">
    {#each joinTools(items, (x) => (x.k === 'tool' && f.tools[x.id] ? x.id : null)) as { row: it, tools } (it.key)}
      {#if it.k === 'step' && it.final}
        <!-- its thinking is never folded: only the answer's words are -->
        <div class="step">{#if it.has_reasoning || it.reasoning}<StepReasoning {view} rid={f.run.id} aid={it.agent_id} n={it.n} text={it.reasoning ?? ''} partial={!!it.partial} />{/if}</div>
        <details class="fin"><summary><span class="chev"><Icon name="chevdown" size={12} /></span>Wrote the answer</summary><div class="step"><Markdown text={it.text} /><div class="acts"><CopyAndSpeed text={it.text} tps={it.tps ?? null} label="Copy answer" /></div></div></details>
      {:else if it.k === 'step'}<div class="step">{#if it.has_reasoning || it.reasoning}<StepReasoning {view} rid={f.run.id} aid={it.agent_id} n={it.n} text={it.reasoning ?? ''} partial={!!it.partial} />{/if}{#if it.text.trim()}<Markdown text={it.text} /><div class="acts"><CopyAndSpeed text={it.text} tps={it.tps ?? null} label="Copy reply" /></div>{:else if panel.thinking && it.reasoning && !it.partial}<div class="acts"><CopyAndSpeed text={it.reasoning} tps={it.tps ?? null} label="Copy thinking" /></div>{/if}</div>
      {:else if tools.length}<Actions tools={tools.map((id) => f.tools[id])} onterminal={() => showTab('terminal')} />
      {:else if it.k === 'notice'}<p class="note {it.level}"><Icon name="info" size={13} />{it.text}</p>
      {/if}
    {/each}
    {#if !a.items.length && tx?.for === a.id}
      {#if tx.error}<p class="small err">{tx.error}</p>
      {:else}{#each tx.steps as s, i (i)}{#if s.kind === 'assistant' && (s.content || (s.reasoning && panel.thinking))}<div class="step">{#if s.reasoning && panel.thinking}<StepReasoning {view} rid={f.run.id} aid={a.id} n={s.n} text={s.reasoning} />{/if}{#if s.content}<Markdown text={s.content} /><div class="acts"><CopyAndSpeed text={s.content} tps={s.tokens_per_s ?? null} label="Copy reply" /></div>{:else if s.reasoning && panel.thinking}<div class="acts"><CopyAndSpeed text={s.reasoning} tps={s.tokens_per_s ?? null} label="Copy thinking" /></div>{/if}</div>{/if}{/each}{/if}
    {/if}
    {#if working}
      <LiveTurn {f} {a} />
    {/if}
  </div>
</section>

<style>
  .ac { display: grid; gap: 8px; min-width: 0; font-size: 14px; padding: 4px 0 8px; }
  .hd { display: flex; align-items: center; min-height: 32px; }
  .back { padding-left: 4px; }
  .hd2 { display: flex; align-items: center; gap: 8px; min-height: 28px; min-width: 0; }
  .grow { flex: 1; }
  h3 { font-size: 16px; min-width: 0; overflow-wrap: anywhere; }
  h4 { font-size: 13px; margin-bottom: 2px; }
  .kv2 { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 0; font-size: 13px; }
  .kv2 dt { color: var(--fg-muted); } .kv2 dd { margin: 0; color: var(--fg-2); font-variant-numeric: tabular-nums; }
  .res { border-left: 2px solid var(--border-strong); padding-left: 10px; }
  .items { display: grid; gap: 2px; min-width: 0; }
  .acts { display: flex; gap: 2px; margin-top: 2px; opacity: 0.85; }
  .step { margin: 4px 0; color: var(--fg); min-width: 0; }
  .fin summary { list-style: none; display: flex; align-items: center; gap: 6px; cursor: pointer; font-size: 13px; color: var(--fg-2); min-height: 28px; }
  .fin summary::-webkit-details-marker { display: none; }
  .fin summary:hover { color: var(--fg); } .fin summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; border-radius: 4px; }
  .fin .chev { display: grid; color: var(--fg-muted); transform: rotate(-90deg); transition: transform var(--fast) var(--ease); } .fin[open] .chev { transform: none; }
  .note { display: flex; gap: 6px; align-items: flex-start; margin: 2px 0; font-size: 13px; }
  .note :global(svg) { flex: none; margin-top: 3px; }
  .note.bad { color: var(--danger); } .note.warn { color: var(--warn); }
  .items :global(.words) { margin-left: 0; }
</style>
