<script lang="ts">
  // Detailed execution view for an individual subagent when inspected from the Agents sidebar: shows its assigned task,
  // model, status, Stop control, structured tool groups, outputs, approvals, and consolidated result—without raw private thinking.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import ActivityGroupRow from './ActivityGroupRow.svelte';
  import ApprovalCard from './ApprovalCard.svelte';
  import StatusMark from './StatusMark.svelte';
  import LiveTurn from './LiveTurn.svelte';
  import { groupTools } from '$lib/work2/activity';
  import { findAnswer, resultView, sameWords, type CallLike, type StepLike } from '$lib/work2/agentResult';
  import { agentActive, agentName, isDone, joinTools, leadId, pendingApprovals, stripThink, tokens, type AgentView, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed, plainWords, tokensText } from '$lib/work2/format';
  import { modelLabel } from '$lib/work2/store.svelte';
  import { showTab, backToConversation } from '$lib/work2/panel.svelte';
  import { transcript, errMsg } from '$lib/work2/client';
  import type { ConvView } from '$lib/work2/conv.svelte';

  let { view, f, a, now }: { view: ConvView; f: RunFold; a: AgentView; now: number } = $props();
  const lead = $derived(leadId(f));
  const working = $derived(agentActive(a) && !isDone(f));
  const ms = $derived(a.used_wall_ms ?? elapsed(a.started_at, a.finished_at, now));
  const waiting = $derived(pendingApprovals(f));

  let answered = $state<{ key: string; ids: string[] }>({ key: '', ids: [] });
  const viewKey = $derived(`${f.run.id}:${a.id}`);
  const decidedLines = $derived((answered.key === viewKey ? answered.ids : []).flatMap((id) => (f.approvals[id]?.decision ? [f.approvals[id]] : [])));
  function decide(id: string, d: 'approve' | 'deny', note?: string): Promise<boolean> {
    const ids = answered.key === viewKey ? answered.ids : [];
    answered = { key: viewKey, ids: ids.includes(id) ? ids : [...ids, id] };
    return view.decide(id, d, note);
  }
  const whoOf = (id: string) => (!id || id === lead ? 'Orchestrator' : agentName(f.agents[id]));
  const items = $derived(a.items.filter((it) => it.k !== 'step' || it.final || it.text.trim()));

  let tx = $state<{ for: string; steps: any[]; calls: any[]; error: string; loaded: boolean } | null>(null);
  $effect(() => {
    const id = a.id, rid = f.run.id;
    if (!isDone(f) || tx?.for === id) return;
    tx = { for: id, steps: [], calls: [], error: '', loaded: false };
    transcript(rid, id).then((r) => { if (tx?.for === id) tx = { for: id, steps: r.steps ?? [], calls: r.tool_calls ?? [], error: '', loaded: true }; })
      .catch((e) => { if (tx?.for === id) tx = { for: id, steps: [], calls: [], error: errMsg(e), loaded: true }; });
  });

  const finished = $derived(!agentActive(a));
  const steps = $derived<StepLike[]>(a.items.length
    ? a.items.flatMap((it) => (it.k === 'step' ? [{ n: it.n ?? null, text: it.text, tps: it.tps ?? null }] : []))
    : tx?.for === a.id ? tx.steps.filter((x) => x.kind === 'assistant').map((x) => ({ n: x.n ?? null, text: stripThink(x.content ?? ''), tps: x.tokens_per_s ?? null })) : []);
  const calls = $derived<CallLike[]>([...Object.values(f.tools), ...(tx?.for === a.id ? tx.calls : [])]);
  const answer = $derived(finished ? findAnswer(a.id, calls, steps) : null);
  const ready = $derived(a.items.length > 0 || !isDone(f) || (tx?.for === a.id && tx.loaded));
  const res = $derived(resultView(answer, finished ? a.result_summary : null, ready));
  const hideText = (text: string) => !!res.answer && text.trim() !== '' && sameWords(text, res.answer.text);
  const hideActs = (n: number | null | undefined, text: string) => !!res.answer && ((n != null && n === res.answer.n) || hideText(text));
  let stopping = $state(false);
  async function stopAgent() { stopping = true; await view.cancelAgent(a.id); stopping = false; }
</script>

<section class="ac" aria-label={agentName(a)} data-testid="agent-detail" data-agent={a.id}>
  <div class="top" data-testid="agent-top">
    <button type="button" class="btn ghost sm back" onclick={backToConversation} data-testid="back-to-conversation">
      <Icon name="chevleft" size={14} /><span>Back to the conversation</span></button>
    <h3>{agentName(a)}</h3>
    <StatusMark status={a.status} />
    <span class="grow"></span>
    {#if a.id !== lead && agentActive(a) && !isDone(f)}
      <button class="btn ghost sm" disabled={stopping || a.status === 'cancelling'} onclick={stopAgent} aria-label="Stop this agent" title="Cancel this agent and any subagents it started">
        <Icon name="stop" size={13} /> Stop</button>
    {/if}
  </div>
  <dl class="kv2">
    {#if a.title}<dt>Task</dt><dd>{plainWords(a.title)}</dd>{/if}
    {#if a.model_id || a.model_label}<dt>Model</dt><dd>{modelLabel(a.model_id, a.model_label)}</dd>{/if}
    {#if !working && tokens(a)}<dt>Tokens</dt><dd>{tokensText(a.used_tokens_in)} in, {tokensText(a.used_tokens_out)} out</dd>{/if}
    {#if !working && a.used_tool_calls}<dt>Tool calls</dt><dd>{a.used_tool_calls}</dd>{/if}
    {#if ms != null}<dt>Duration</dt><dd>{duration(ms)}</dd>{/if}
  </dl>
  <div class="items">
    {#each joinTools(items, (x) => (x.k === 'tool' && f.tools[x.id] ? x.id : null)) as { row: it, tools } (it.key)}
      {#if it.k === 'step'}
        {#if it.text.trim() && !hideText(it.text)}
          <div class="step">
            <Markdown text={it.text} />
            {#if !hideActs(it.n, it.text)}<div class="acts"><CopyAndSpeed text={it.text} tps={it.tps ?? null} label="Copy reply" /></div>{/if}
          </div>
        {/if}
      {:else if tools.length}
        {#each groupTools(tools.map((id) => f.tools[id]), f.sources) as g (g.key)}
          <ActivityGroupRow {g} onterminal={() => showTab('terminal')} onsource={(n) => showTab('sources', { source: n, run: f.run.id })} />
        {/each}
      {:else if it.k === 'notice'}<p class="note {it.level}"><Icon name="info" size={13} />{plainWords(it.text)}</p>
      {/if}
    {/each}
    {#if !a.items.length && tx?.for === a.id}
      {#if tx.error}<p class="small err">{tx.error}</p>
      {:else}
        {#each tx.steps as s, i (i)}
          {@const clean = stripThink(s.content ?? '')}
          {#if s.kind === 'assistant' && clean.trim() && !hideText(clean)}
            <div class="step">
              <Markdown text={clean} />
              {#if !hideActs(s.n, clean)}<div class="acts"><CopyAndSpeed text={clean} tps={s.tokens_per_s ?? null} label="Copy reply" /></div>{/if}
            </div>
          {/if}
        {/each}
      {/if}
    {/if}
    {#if working}
      <LiveTurn {f} {a} />
    {/if}
    {#if a.error}<p class="note bad"><Icon name="warn" size={13} />{a.error}</p>{/if}
    {#if res.answer}
      <div class="res" data-testid="agent-answer"><h4>Result</h4>
        {#if res.answer.shortened}<p class="tiny muted">Only a shortened version of this answer is available.</p>{/if}
        <Markdown text={stripThink(res.answer.text)} />
        <div class="acts"><CopyAndSpeed text={stripThink(res.answer.text)} tps={res.answer.tps} label="Copy answer" /></div>
      </div>
    {/if}
    {#if res.summary}
      <div class="res" data-testid="agent-saved-result"><h4>{res.answer ? 'Saved result' : 'Result'}</h4>
        {#if res.note === 'only-shortened'}<p class="tiny muted">Only a shortened version of this result is available.</p>{:else if res.note === 'shortened'}<p class="tiny muted">The saved result is shortened by the server.</p>{/if}
        <Markdown text={stripThink(res.summary)} />
      </div>
    {/if}
    {#each decidedLines as x (x.id)}
      <ApprovalCard a={x} who={whoOf(x.agent_id)} ondecide={decide} />
    {/each}
    {#each waiting as x (x.id)}
      <ApprovalCard a={x} who={whoOf(x.agent_id)} ondecide={decide} />
    {/each}
  </div>
</section>

<style>
  .ac { display: flex; flex-direction: column; gap: 8px; min-width: 0; font-size: 14px; padding: 0 0 8px; }
  .ac > * { min-width: 0; }
  .top { position: sticky; top: 0; z-index: 1; display: flex; flex-wrap: wrap; align-items: center; gap: 2px 8px; padding: 4px 0 6px; background: var(--bg); border-bottom: 1px solid var(--border); }
  .back { padding-left: 4px; }
  .grow { flex: 1; }
  h3 { font-size: 16px; min-width: 0; overflow-wrap: anywhere; }
  h4 { font-size: 13px; margin-bottom: 2px; }
  .kv2 { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 0; font-size: 13px; }
  .kv2 dt { color: var(--fg-muted); } .kv2 dd { margin: 0; color: var(--fg-2); font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
  .res { border-left: 2px solid var(--border-strong); padding-left: 10px; min-width: 0; overflow-wrap: anywhere; }
  .items { display: grid; gap: 3px; min-width: 0; }
  .items > .res { margin: 8px 0 4px; }
  .step :global(pre) { max-width: 100%; overflow-x: auto; }
  .step { margin: 4px 0; color: var(--fg); min-width: 0; overflow-wrap: anywhere; }
  .acts { display: flex; gap: 2px; margin-top: 2px; opacity: 0.85; }
  .note { display: flex; gap: 6px; align-items: flex-start; margin: 2px 0; font-size: 13px; color: var(--fg-2); }
  .note :global(svg) { flex: none; margin-top: 3px; }
  .note.bad :global(svg) { color: var(--danger); } .note.warn :global(svg) { color: var(--warn); }
  .items :global(.words) { margin-left: 0; }
</style>
