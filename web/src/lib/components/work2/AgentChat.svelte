<script lang="ts">
  // Detailed execution view for an individual subagent: displays geometric AgentIcon, assigned task,
  // model label, tokens/duration, Terminate control, chronological tool/step execution history,
  // approvals, and consolidated outputs—returning smoothly to overview / conversation via Back.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import AgentIcon from './AgentIcon.svelte';
  import ActivityGroupRow from './ActivityGroupRow.svelte';
  import ApprovalCard from './ApprovalCard.svelte';
  import LiveTurn from './LiveTurn.svelte';
  import { groupTools } from '$lib/work2/activity';
  import { findAnswer, resultView, sameWords, type CallLike, type StepLike } from '$lib/work2/agentResult';
  import { agentActive, agentName, isDone, joinTools, leadId, pendingApprovals, stripThink, tokens, type AgentView, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed, plainWords, tokensText } from '$lib/work2/format';
  import { modelLabel } from '$lib/work2/store.svelte';
  import { showTab, backToConversation } from '$lib/work2/panel.svelte';
  import { transcript, errMsg } from '$lib/work2/client';
  import type { ConvView } from '$lib/work2/conv.svelte';

  let { view, f, a, now, embedded = false, onback, onclose }:
    { view: ConvView; f: RunFold; a: AgentView; now: number; embedded?: boolean; onback?: () => void; onclose?: () => void } = $props();
  const lead = $derived(leadId(f));
  const working = $derived(agentActive(a) && !isDone(f));
  const ms = $derived(a.used_wall_ms ?? elapsed(a.started_at, a.finished_at, now));
  const waiting = $derived(pendingApprovals(f));
  const displayName = $derived(a.name?.trim() || agentName(a));

  type ConciseBadge = { word: 'Queued' | 'Working' | 'Done' | 'Failed' | 'Cancelled'; tone: 'idle' | 'run' | 'ok' | 'bad'; icon: string };
  const badge = $derived.by<ConciseBadge>(() => {
    const ui = (a.ui_status ?? '').toLowerCase();
    const st = (a.status ?? '').toLowerCase();
    const key = ui || (
      st === 'queued' || st === 'pending' || st === 'ready' ? 'queued' :
      st === 'succeeded' || st === 'partial_success' ? 'done' :
      st === 'failed' ? 'failed' :
      st === 'cancelled' ? 'cancelled' :
      'working'
    );
    switch (key) {
      case 'queued': return { word: 'Queued', tone: 'idle', icon: 'ring' };
      case 'done': return { word: 'Done', tone: 'ok', icon: 'check' };
      case 'failed': return { word: 'Failed', tone: 'bad', icon: 'x' };
      case 'cancelled': return { word: 'Cancelled', tone: 'idle', icon: 'stop' };
      default: return { word: 'Working', tone: 'run', icon: 'dot' };
    }
  });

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

  let confirmStop = $state(false);
  let stopping = $state(false);
  $effect(() => { void a.id; confirmStop = false; });
  async function stopAgent() {
    stopping = true;
    confirmStop = false;
    try { await view.cancelAgent(a.id); } finally { stopping = false; }
  }
</script>

<section class="ac" class:embedded aria-label={displayName} data-testid="agent-detail" data-agent={a.id}>
  <div class="top" data-testid="agent-top">
    <button type="button" class="btn ghost sm back" onclick={() => (onback ? onback() : backToConversation())} data-testid="back-to-conversation">
      <Icon name="chevleft" size={14} /><span>{embedded ? 'Subagents' : 'Back'}</span>
    </button>
    <AgentIcon agentId={a.id} iconKey={a.icon_key} size={16} />
    <h3>{displayName}</h3>
    <span class="st-badge {badge.tone}" data-status={a.status}>
      {#if badge.icon === 'dot'}<span class="dot" aria-hidden="true"></span>
      {:else if badge.icon === 'ring'}<span class="ring" aria-hidden="true"></span>
      {:else}<Icon name={badge.icon} size={12} />{/if}
      <span>{badge.word}</span>
    </span>
    <span class="grow"></span>
    {#if a.id !== lead && agentActive(a) && !isDone(f)}
      {#if confirmStop}
        <button type="button" class="btn ghost sm" onclick={() => (confirmStop = false)} disabled={stopping}>Keep</button>
        <button type="button" class="btn danger solid sm" disabled={stopping || a.status === 'cancelling'} onclick={stopAgent}>
          {stopping || a.status === 'cancelling' ? 'Stopping…' : 'Confirm stop'}
        </button>
      {:else}
        <button
          type="button"
          class="btn ghost sm term-btn"
          disabled={stopping || a.status === 'cancelling'}
          onclick={() => (confirmStop = true)}
          aria-label="Terminate this subagent"
          title="Terminate this subagent and any child subagents"
        >
          <Icon name="stop" size={13} /> {a.status === 'cancelling' || stopping ? 'Stopping…' : 'Terminate'}
        </button>
      {/if}
    {/if}
    {#if embedded && onclose}
      <button type="button" class="btn ghost icon sm" onclick={onclose} aria-label="Close the panel" title="Close panel">
        <Icon name="x" size={15} />
      </button>
    {/if}
  </div>

  <dl class="kv2">
    {#if a.title}<dt>Task</dt><dd>{plainWords(a.title)}</dd>{/if}
    {#if a.model_id || a.model_label}<dt>Model</dt><dd>{modelLabel(a.model_id, a.model_label)}</dd>{/if}
    {#if tokens(a)}<dt>Tokens</dt><dd>{tokensText(a.used_tokens_in) || '0'} in, {tokensText(a.used_tokens_out) || '0'} out</dd>{/if}
    {#if a.used_tool_calls}<dt>Tool calls</dt><dd>{a.used_tool_calls}</dd>{/if}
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
  .top { position: sticky; top: 0; z-index: 1; display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; padding: 6px 0 8px; background: var(--bg); border-bottom: 1px solid var(--border); }
  .ac.embedded .top { background: var(--card-bg); }
  .back { padding-left: 4px; }
  .grow { flex: 1; }
  h3 { font-size: 16px; min-width: 0; overflow-wrap: anywhere; }
  h4 { font-size: 13px; margin-bottom: 2px; }
  .st-badge {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px;
    font-size: 12px; font-weight: 500; line-height: 1.2; flex: none; background: var(--bg-2); color: var(--fg-muted);
  }
  .st-badge.run { background: var(--info-soft); color: var(--info); }
  .st-badge.ok { background: var(--success-soft); color: var(--success); }
  .st-badge.bad { background: var(--danger-soft); color: var(--danger); }
  .dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; flex: none; }
  .ring { width: 7px; height: 7px; border-radius: 50%; border: 1.5px solid currentColor; flex: none; box-sizing: border-box; }
  @media (prefers-reduced-motion: no-preference) { .st-badge.run .dot { animation: pulse 1.1s ease-in-out infinite; } @keyframes pulse { 50% { opacity: 0.3; } } }
  .term-btn { color: var(--danger); }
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
