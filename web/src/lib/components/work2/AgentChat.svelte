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
  import { findAnswer, resultView, sameWords, type CallLike, type StepLike } from '$lib/work2/agentResult';
  import { agentActive, agentName, isDone, joinTools, leadId, pendingApprovals, tokens, type AgentView, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed, plainWords, tokensText } from '$lib/work2/format';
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
  // The ones answered from this chat stay as one line while it is open (another agent or run starts with none). The line says
  // what the server saved, never just which button was pressed (someone else may have answered first): until the server's
  // decision arrives, the approval still waits.
  let answered = $state<{ key: string; ids: string[] }>({ key: '', ids: [] });
  const viewKey = $derived(`${f.run.id}:${a.id}`);
  const decidedLines = $derived((answered.key === viewKey ? answered.ids : []).flatMap((id) => (f.approvals[id]?.decision ? [f.approvals[id]] : [])));
  function decide(id: string, d: 'approve' | 'deny', note?: string): Promise<boolean> {
    const ids = answered.key === viewKey ? answered.ids : [];
    answered = { key: viewKey, ids: ids.includes(id) ? ids : [...ids, id] };
    return view.decide(id, d, note);
  }
  const whoOf = (id: string) => (!id || id === lead ? 'Orchestrator' : agentName(f.agents[id]));
  // the steps that show: a step that was only a thought leaves nothing to show when thinking is hidden
  const items = $derived(a.items.filter((it) => panel.thinking || it.k !== 'step' || it.final || it.text.trim()));

  // a finished run's agent steps come from its transcript (they are not in the snapshot)
  // a finished agent's transcript: its steps (when the live view has none) and its tool calls (the finish call that holds its answer)
  let tx = $state<{ for: string; steps: any[]; calls: any[]; error: string; loaded: boolean } | null>(null);
  $effect(() => {
    const id = a.id, rid = f.run.id;
    if (!isDone(f) || tx?.for === id) return;
    tx = { for: id, steps: [], calls: [], error: '', loaded: false };
    transcript(rid, id).then((r) => { if (tx?.for === id) tx = { for: id, steps: r.steps ?? [], calls: r.tool_calls ?? [], error: '', loaded: true }; })
      .catch((e) => { if (tx?.for === id) tx = { for: id, steps: [], calls: [], error: errMsg(e), loaded: true }; });
  });
  // The answer is the full text the agent gave (its last successful finish call, else its last words), shown once. Its Result
  // is the server's copy, shown only when it says something the answer does not. Nothing is said about the answer while the
  // agent still works, or before its transcript has loaded.
  const finished = $derived(!agentActive(a));
  const steps = $derived<StepLike[]>(a.items.length
    ? a.items.flatMap((it) => (it.k === 'step' ? [{ n: it.n ?? null, text: it.text, tps: it.tps ?? null }] : []))
    : tx?.for === a.id ? tx.steps.filter((x) => x.kind === 'assistant').map((x) => ({ n: x.n ?? null, text: x.content ?? '', tps: x.tokens_per_s ?? null })) : []);
  const calls = $derived<CallLike[]>([...Object.values(f.tools), ...(tx?.for === a.id ? tx.calls : [])]);
  const answer = $derived(finished ? findAnswer(a.id, calls, steps) : null);
  // (while the run works there is no transcript to wait for: an agent that ended with no steps shows its saved result now)
  const ready = $derived(a.items.length > 0 || !isDone(f) || (tx?.for === a.id && tx.loaded));
  const res = $derived(resultView(answer, finished ? a.result_summary : null, ready));
  // the step that wrote the answer is shown by the answer: its words are not repeated, and its speed and copy are not shown twice
  const hideText = (text: string) => !!res.answer && text.trim() !== '' && sameWords(text, res.answer.text);
  const hideActs = (n: number | null | undefined, text: string) => !!res.answer && ((n != null && n === res.answer.n) || hideText(text));
  let stopping = $state(false);
  async function stopAgent() { stopping = true; await view.cancelAgent(a.id); stopping = false; }
</script>

<section class="ac" aria-label={agentName(a)} data-testid="agent-detail" data-agent={a.id}>
  <!-- stays at the top while the chat scrolls (it opens at its end): the way back and whose chat this is -->
  <div class="top" data-testid="agent-top">
    <button type="button" class="btn ghost sm back" onclick={backToConversation} data-testid="back-to-conversation">
      <Icon name="chevleft" size={14} /><span>Back to the conversation</span></button>
    <h3>{agentName(a)}</h3>
    <StatusMark status={a.status} />
    <span class="grow"></span>
    {#if a.id !== lead && agentActive(a) && !isDone(f)}
      <button class="btn ghost sm" disabled={stopping || a.status === 'cancelling'} onclick={stopAgent} aria-label="Stop this agent" title="Cancel this agent and the agents it started; the run goes on">
        <Icon name="stop" size={13} /> Stop</button>
    {/if}
  </div>
  <dl class="kv2">
    {#if a.model_id || a.model_label}<dt>Model</dt><dd>{modelLabel(a.model_id, a.model_label)}</dd>{/if}
    {#if !working && tokens(a)}<dt>Tokens</dt><dd>{tokensText(a.used_tokens_in)} in, {tokensText(a.used_tokens_out)} out</dd>{/if}
    {#if !working && a.used_tool_calls}<dt>Tool calls</dt><dd>{a.used_tool_calls}</dd>{/if}
    {#if !working && ms}<dt>Time</dt><dd>{duration(ms)}</dd>{/if}
  </dl>
  <div class="items">
    {#each joinTools(items, (x) => (x.k === 'tool' && f.tools[x.id] ? x.id : null)) as { row: it, tools } (it.key)}
      {#if it.k === 'step'}<div class="step">{#if it.has_reasoning || it.reasoning}<StepReasoning {view} rid={f.run.id} aid={it.agent_id} n={it.n} text={it.reasoning ?? ''} partial={!!it.partial} />{/if}{#if it.text.trim() && !hideText(it.text)}<Markdown text={it.text} />{/if}{#if !hideActs(it.n, it.text)}{#if it.text.trim()}<div class="acts"><CopyAndSpeed text={it.text} tps={it.tps ?? null} label="Copy reply" /></div>{:else if panel.thinking && it.reasoning && !it.partial}<div class="acts"><CopyAndSpeed text={it.reasoning} tps={it.tps ?? null} label="Copy thinking" /></div>{/if}{/if}</div>
      {:else if tools.length}<Actions tools={tools.map((id) => f.tools[id])} onterminal={() => showTab('terminal')} />
      {:else if it.k === 'notice'}<p class="note {it.level}"><Icon name="info" size={13} />{plainWords(it.text)}</p>
      {/if}
    {/each}
    {#if !a.items.length && tx?.for === a.id}
      {#if tx.error}<p class="small err">{tx.error}</p>
      {:else}{#each tx.steps as s, i (i)}{#if s.kind === 'assistant' && (s.content || (s.reasoning && panel.thinking))}<div class="step">{#if s.reasoning && panel.thinking}<StepReasoning {view} rid={f.run.id} aid={a.id} n={s.n} text={s.reasoning} />{/if}{#if s.content && !hideText(s.content)}<Markdown text={s.content} />{/if}{#if !hideActs(s.n, s.content ?? '')}{#if s.content}<div class="acts"><CopyAndSpeed text={s.content} tps={s.tokens_per_s ?? null} label="Copy reply" /></div>{:else if s.reasoning && panel.thinking}<div class="acts"><CopyAndSpeed text={s.reasoning} tps={s.tokens_per_s ?? null} label="Copy thinking" /></div>{/if}{/if}</div>{/if}{/each}{/if}
    {/if}
    {#if working}
      <LiveTurn {f} {a} />
    {/if}
    <!-- how it ended: after its work, where the chat opens -->
    {#if a.error}<p class="note bad"><Icon name="warn" size={13} />{a.error}</p>{/if}
    {#if res.answer}
      <div class="res" data-testid="agent-answer"><h4>Result</h4>
        {#if res.answer.shortened}<p class="tiny muted">Only a shortened version of this answer is available.</p>{/if}
        <Markdown text={res.answer.text} />
        <div class="acts"><CopyAndSpeed text={res.answer.text} tps={res.answer.tps} label="Copy answer" /></div>
      </div>
    {/if}
    {#if res.summary}
      <div class="res" data-testid="agent-saved-result"><h4>{res.answer ? 'Saved result' : 'Result'}</h4>
        {#if res.note === 'only-shortened'}<p class="tiny muted">Only a shortened version of this result is available.</p>{:else if res.note === 'shortened'}<p class="tiny muted">The saved result is shortened by the server.</p>{/if}
        <Markdown text={res.summary} />
      </div>
    {/if}
    <!-- this chat's decisions, then the approvals that still wait: those come last, where the chat is read (it follows the bottom) -->
    {#each decidedLines as x (x.id)}
      <ApprovalCard a={x} who={whoOf(x.agent_id)} ondecide={decide} />
    {/each}
    {#each waiting as x (x.id)}
      <ApprovalCard a={x} who={whoOf(x.agent_id)} ondecide={decide} />
    {/each}
  </div>
</section>

<style>
  /* a column, not a grid: a sticky grid item stays only inside its own row */
  .ac { display: flex; flex-direction: column; gap: 8px; min-width: 0; font-size: 14px; padding: 0 0 8px; }
  .ac > * { min-width: 0; }
  .top { position: sticky; top: 0; z-index: 1; display: flex; flex-wrap: wrap; align-items: center; gap: 2px 8px; padding: 4px 0 6px; background: var(--bg); border-bottom: 1px solid var(--border); }
  .back { padding-left: 4px; }
  .grow { flex: 1; }
  h3 { font-size: 16px; min-width: 0; overflow-wrap: anywhere; }
  h4 { font-size: 13px; margin-bottom: 2px; }
  .kv2 { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 0; font-size: 13px; }
  .kv2 dt { color: var(--fg-muted); } .kv2 dd { margin: 0; color: var(--fg-2); font-variant-numeric: tabular-nums; }
  .res { border-left: 2px solid var(--border-strong); padding-left: 10px; min-width: 0; overflow-wrap: anywhere; }
  .items { display: grid; gap: 2px; min-width: 0; }
  .items > .res { margin: 8px 0 4px; }
  .step :global(pre) { max-width: 100%; overflow-x: auto; }
  .step { overflow-wrap: anywhere; }
  .acts { display: flex; gap: 2px; margin-top: 2px; opacity: 0.85; }
  .step { margin: 4px 0; color: var(--fg); min-width: 0; }
  .note { display: flex; gap: 6px; align-items: flex-start; margin: 2px 0; font-size: 13px; }
  .note :global(svg) { flex: none; margin-top: 3px; }
  .note { color: var(--fg-2); }
  .note.bad :global(svg) { color: var(--danger); } .note.warn :global(svg) { color: var(--warn); }
  .items :global(.words) { margin-left: 0; }
</style>
