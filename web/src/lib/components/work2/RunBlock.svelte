<script lang="ts">
  // One run inside a Work conversation — unboxed chronological execution flow:
  // - Renders intermediate assistant prose at full conversation width (15px Markdown, NOT muted).
  // - Collapsible muted reasoning indicator ONLY when real provider reasoning arrived (never fabricated).
  // - Combined activity rows (ActivityGroupRow) with inline web research favicon chips & raw tool inspection.
  // - Chronological subagent lifecycle batch rows (SubagentBatchRow) and inline artifact cards (ArtifactInlineCard).
  // - Muted stop note when cancelled ("You stopped after Xs") and live streaming turn at the frontier.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import UserText from '$lib/components/UserText.svelte';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import { plainLine } from '$lib/mdfix';
  import ActivityGroupRow from './ActivityGroupRow.svelte';
  import SubagentBatchRow, { type SubagentBatchItem } from './SubagentBatchRow.svelte';
  import ArtifactInlineCard from './ArtifactInlineCard.svelte';
  import LiveTurn from './LiveTurn.svelte';
  import ApprovalCard from './ApprovalCard.svelte';
  import StatusMark from './StatusMark.svelte';
  import { combineActivityGroups, groupTools, type ActivityGroup } from '$lib/work2/activity';
  import { agentName, isDone, leadId, pendingApprovals, roleLabel, savedArtifacts, tokens, type Item, type RunFold, type ToolView } from '$lib/work2/fold';
  import { duration, elapsed, site, tokensText } from '$lib/work2/format';
  import { openAgent, showTab } from '$lib/work2/panel.svelte';
  import type { ConvView } from '$lib/work2/conv.svelte';
  import type { ArtifactRec, Message } from '$lib/work2/types';
  import type { Cite } from '$lib/markdown';

  let { view, f, now, steering = [], onpreview }: {
    view: ConvView;
    f: RunFold;
    now: number;
    steering?: Message[];
    onpreview?: (artifactId: string) => void;
  } = $props();

  const rid = $derived(f.run.id);
  const st = $derived(String(f.run.status ?? ''));
  const done = $derived(isDone(f));
  const lead = $derived(leadId(f));
  const leadAgent = $derived(lead ? f.agents[lead] : null);
  const waiting = $derived(pendingApprovals(f));

  const ms = $derived(elapsed(f.run.started_at ?? f.run.created_at, done ? f.run.finished_at ?? null : null, now) ?? f.run.used_wall_ms ?? null);
  const took = $derived(ms != null ? duration(ms) : '');
  const cites = $derived<Cite[]>(f.sources.filter((s) => s.n && s.url).map((s) => ({ n: s.n!, url: s.url, title: s.title, site: site(s.url) })));

  const details = $derived.by(() => {
    const out: string[] = [];
    if (!done) return '';
    const tc = f.allToolOrder.length || f.run.used_tool_calls || 0;
    if (tc > 0) out.push(`${tc} action${tc === 1 ? '' : 's'}`);
    if (f.sources.length) out.push(`${f.sources.length} source${f.sources.length === 1 ? '' : 's'}`);
    const arts = savedArtifacts(f);
    if (arts > 0) out.push(`${arts} artifact${arts === 1 ? '' : 's'}`);
    const tk = tokens(f.run);
    if (tk) out.push(`${tokensText(tk)} tokens`);
    return out.join(' · ');
  });

  let expandedThoughts = $state<Record<string, boolean>>({});
  let fetchedReasoning = $state<Record<string, string>>({});
  let loadingReasoning = $state<Record<string, boolean>>({});

  async function toggleThought(key: string, agentId: string, stepN: number | undefined, inlineReasoning?: string) {
    const next = !expandedThoughts[key];
    expandedThoughts = { ...expandedThoughts, [key]: next };
    if (next && !inlineReasoning && !fetchedReasoning[key] && stepN !== undefined) {
      loadingReasoning = { ...loadingReasoning, [key]: true };
      try {
        const text = await view.reasoning(rid, agentId || lead || '', stepN);
        fetchedReasoning = { ...fetchedReasoning, [key]: text || '' };
      } catch {
        fetchedReasoning = { ...fetchedReasoning, [key]: '' };
      } finally {
        loadingReasoning = { ...loadingReasoning, [key]: false };
      }
    }
  }

  type Entry =
    | { k: 'tools'; key: string; at: number; groups: ActivityGroup[] }
    | { k: 'thought'; key: string; at: number; agent_id: string; n?: number; summary?: string; reasoning?: string; seconds?: number }
    | { k: 'step'; key: string; at: number; text: string; tps?: number | null }
    | { k: 'agent_batch'; key: string; at: number; phase: 'started' | 'finished'; agents: SubagentBatchItem[] }
    | { k: 'artifact'; key: string; at: number; artifact: ArtifactRec }
    | { k: 'approval'; key: string; at: number; id: string; agent_id: string }
    | { k: 'notice'; key: string; at: number; text: string; level: string }
    | { k: 'inbox'; key: string; at: number; kind: string }
    | { k: 'steer'; key: string; at: number; m: Message };

  const ORCH_GLUE = new Set(['spawn_agent', 'wait_for', 'get_result']);

  const entries = $derived.by<Entry[]>(() => {
    type Raw = { at: number; seq: number; tool?: ToolView; it?: Item; m?: Message };
    const raw: Raw[] = [];
    let seq = 0, lastAt = 0;
    const seenTools = new Set<string>();
    const hasAgentEvents = f.timeline.some((it) => it.k === 'agent_event');

    for (const it of f.timeline) {
      const at = ('ts' in it && typeof it.ts === 'number' && it.ts > 0) ? it.ts : lastAt;
      if (at > 0) lastAt = at;
      if (it.k === 'tool') {
        const tv = f.tools[it.id];
        if (tv && tv.status !== 'awaiting_approval') {
          seenTools.add(it.id);
          if (!(hasAgentEvents && ORCH_GLUE.has(tv.tool))) raw.push({ at, seq: seq++, tool: tv });
        }
        continue;
      }
      if (it.k === 'step') {
        const hasRealReasoning = !!(it.has_reasoning || it.hasReasoning || it.reasoning || it.reasoningSummary);
        if (hasRealReasoning || (!it.final && it.text.trim())) {
          raw.push({ at, seq: seq++, it });
        }
        continue;
      }
      if (it.k === 'approval') {
        if (!f.approvals[it.id]?.decision) continue;
        raw.push({ at, seq: seq++, it });
        continue;
      }
      if (it.k === 'agent_event' || it.k === 'artifact' || it.k === 'notice' || it.k === 'inbox') {
        raw.push({ at, seq: seq++, it });
      }
    }

    // Include subagent tool executions in chronological position so delegated searches/commands/edits appear in activity groups
    for (const tid of f.allToolOrder) {
      if (seenTools.has(tid)) continue;
      const tv = f.tools[tid];
      if (!tv || tv.status === 'awaiting_approval') continue;
      if (hasAgentEvents && ORCH_GLUE.has(tv.tool)) continue;
      raw.push({ at: tv.ts ?? lastAt, seq: seq++, tool: tv });
    }

    for (const m of steering) raw.push({ at: m.created_at ?? Number.MAX_SAFE_INTEGER, seq: 1e6 + seq++, m });
    raw.sort((a, b) => a.at - b.at || a.seq - b.seq);

    const out: Entry[] = [];
    let toolBuf: ToolView[] = [];
    let toolAt = 0;
    const flushTools = () => {
      if (!toolBuf.length) return;
      const groups = combineActivityGroups(groupTools(toolBuf, f.sources));
      if (groups.length) out.push({ k: 'tools', key: groups[0].key, at: toolAt, groups });
      toolBuf = [];
    };

    let agentBuf: SubagentBatchItem[] = [];
    let agentPhase: 'started' | 'finished' | null = null;
    let agentKey = '';
    let agentAt = 0;
    const flushAgents = () => {
      if (!agentBuf.length || !agentPhase) return;
      out.push({ k: 'agent_batch', key: agentKey, at: agentAt, phase: agentPhase, agents: agentBuf });
      agentBuf = [];
      agentPhase = null;
      agentKey = '';
    };

    for (const r of raw) {
      if (r.tool) {
        flushAgents();
        if (!toolBuf.length) toolAt = r.at;
        toolBuf.push(r.tool);
        continue;
      }
      flushTools();

      if (r.it?.k === 'agent_event') {
        const ae = r.it;
        if (agentPhase && agentPhase !== ae.phase) flushAgents();
        if (!agentPhase) {
          agentPhase = ae.phase;
          agentKey = ae.key;
          agentAt = r.at;
        }
        if (!agentBuf.some((x) => x.agentId === ae.agentId)) {
          agentBuf.push({ agentId: ae.agentId, name: ae.name, role: ae.role, iconKey: ae.iconKey, status: ae.status });
        }
        continue;
      }
      flushAgents();

      if (r.m) {
        out.push({ k: 'steer', key: `st:${r.m.id}`, at: r.at, m: r.m });
      } else if (r.it?.k === 'step') {
        const stItem = r.it;
        const hasRealReasoning = !!(stItem.has_reasoning || stItem.hasReasoning || stItem.reasoning || stItem.reasoningSummary);
        if (hasRealReasoning) {
          out.push({
            k: 'thought',
            key: `th:${stItem.key}`,
            at: r.at,
            agent_id: stItem.agent_id,
            n: stItem.n,
            summary: stItem.reasoningSummary,
            reasoning: stItem.reasoning,
            seconds: stItem.seconds
          });
        }
        if (!stItem.final && stItem.text.trim()) {
          out.push({ k: 'step', key: stItem.key, at: r.at, text: stItem.text, tps: stItem.tps ?? null });
        }
      } else if (r.it?.k === 'artifact') {
        out.push({ k: 'artifact', key: r.it.key, at: r.at, artifact: r.it.artifact });
      } else if (r.it?.k === 'approval') {
        out.push({ k: 'approval', key: r.it.key, at: r.at, id: r.it.id, agent_id: r.it.agent_id });
      } else if (r.it?.k === 'notice') {
        out.push({ k: 'notice', key: r.it.key, at: r.at, text: r.it.text, level: r.it.level });
      } else if (r.it?.k === 'inbox') {
        out.push({ k: 'inbox', key: r.it.key, at: r.at, kind: r.it.kind });
      }
    }
    flushTools();
    flushAgents();
    return out;
  });

  const whoOf = (aid: string) => (!aid || aid === lead ? 'Orchestrator' : agentName(f.agents[aid]));
  const tasksTodo = $derived(f.tasks.filter((t) => !['cancelled', 'skipped'].includes(t.status)));
  const needsReplay = $derived(done && !f.timeline.length && !f.allToolOrder.length && ((f.run.used_tool_calls ?? 0) > 0 || f.order.length > 1));
  let replaying = $state(false);
  function triggerReplay() {
    replaying = true;
    view.replay(rid);
  }
  let planBusy = $state(false);
  async function removeTask(id: string) { planBusy = true; await view.revisePlan(rid, f.tasks.filter((t) => t.id !== id).map(({ status: _s, ...t }) => t)); planBusy = false; }
  async function startPlan() { planBusy = true; await view.approvePlan(rid); planBusy = false; }
</script>

<section class="run" data-run={rid} data-status={st} aria-label="Work on this request">
  {#if st === 'cancelled'}
    <p class="stop-note" data-testid="stop-note">You stopped{took ? ` after ${took}` : ''}</p>
  {:else if st === 'paused'}
    <div class="state-bar" role="status">
      <StatusMark status="paused" />
      <button type="button" class="btn ghost sm" onclick={() => view.resume()}>Resume</button>
    </div>
  {:else if st === 'cancelling'}
    <div class="state-bar" role="status">
      <StatusMark status="cancelling" label={f.run.cancel_mode === 'graceful' || f.run.graceful_stop ? 'Stopping gracefully…' : 'Stopping…'} />
    </div>
  {/if}

  {#if needsReplay}
    <button type="button" class="hist-toggle" onclick={triggerReplay} data-testid="activity">
      <StatusMark status={st || 'succeeded'} bare />
      <span>{replaying ? 'Loading execution steps…' : `Worked${took ? ` for ${took}` : ''}${details ? ` · ${details}` : ''}`}</span>
      <span class="chev shut" aria-hidden="true"><Icon name="chevdown" size={12} /></span>
    </button>
  {/if}

  {#each entries as e (e.key)}
    {#if e.k === 'steer'}
      <div class="steer"><span class="tiny muted">You, while it worked</span><div class="bubble"><UserText text={e.m.content} /></div><CopyAndSpeed text={e.m.content} label="Copy message" /></div>
    {:else if e.k === 'thought'}
      {@const isOpen = !!expandedThoughts[e.key]}
      {@const body = e.reasoning || fetchedReasoning[e.key] || ''}
      {@const secLabel = e.seconds != null && e.seconds >= 1 ? ` for ${duration(e.seconds * 1000)}` : ''}
      <div class="thought" data-testid="thought-row">
        <button type="button" class="thought-btn" aria-expanded={isOpen} onclick={() => toggleThought(e.key, e.agent_id, e.n, e.reasoning)}>
          <span class="thought-lbl">Thought{secLabel}{#if e.summary}{' · '}{e.summary}{/if}</span>
          <span class="chev" class:shut={!isOpen} aria-hidden="true"><Icon name="chevdown" size={12} /></span>
        </button>
        {#if isOpen}
          <div class="thought-body">
            {#if loadingReasoning[e.key]}<span class="tiny muted">Loading reasoning…</span>
            {:else if body}{body}
            {:else}<span class="tiny muted">No additional reasoning text recorded.</span>{/if}
          </div>
        {/if}
      </div>
    {:else if e.k === 'step'}
      <div class="step" data-testid="progress-note">
        <Markdown text={e.text} {cites} />
      </div>
    {:else if e.k === 'tools'}
      <div class="act-group">
        {#each e.groups as g (g.key)}
          <ActivityGroupRow {g} who={(aid) => (!aid || aid === lead ? '' : whoOf(aid))} onterminal={() => showTab('terminal')} onsource={(n) => showTab('sources', { source: n, run: rid })} />
        {/each}
      </div>
    {:else if e.k === 'agent_batch'}
      <SubagentBatchRow phase={e.phase} agents={e.agents} onopen={(aid) => openAgent(rid, aid)} />
    {:else if e.k === 'artifact'}
      <div class="inline-art">
        <ArtifactInlineCard a={e.artifact} onpreview={(id) => (onpreview ? onpreview(id) : showTab('artifacts', { run: rid, artifact: id, deep: true }))} />
      </div>
    {:else if e.k === 'approval' && f.approvals[e.id]}
      <ApprovalCard a={f.approvals[e.id]} who={whoOf(e.agent_id)} ondecide={(id, d, n) => view.decide(id, d, n)} />
    {:else if e.k === 'notice'}
      <div class="note {e.level}">{#if e.level === 'bad' || e.level === 'warn'}<Icon name="warn" size={13} />{:else}<Icon name="info" size={13} />{/if}<div class="note-text"><Markdown text={e.text} /></div></div>
    {:else if e.k === 'inbox'}
      <p class="tiny muted pad">{e.kind === 'interrupt' ? 'Your message interrupted the current step' : e.kind === 'redirect' ? 'Your message redirected the work' : 'Your message was read'}</p>
    {/if}
  {/each}

  {#if st === 'planned' && tasksTodo.length}
    <div class="plan" data-testid="plan">
      <h3>The plan has {tasksTodo.length} task{tasksTodo.length === 1 ? '' : 's'}</h3>
      <ol>{#each tasksTodo as t (t.id)}<li><span class="pt">{plainLine(t.title)}</span>{#if t.role}<span class="tiny muted">{roleLabel(t.role)}</span>{/if}
        {#if tasksTodo.length > 1}<button class="btn ghost icon sm" aria-label={`Remove task ${plainLine(t.title)}`} title="Remove this task" disabled={planBusy} onclick={() => removeTask(t.id)}><Icon name="x" size={14} /></button>{/if}</li>{/each}</ol>
      <div class="row"><button class="btn primary sm" disabled={planBusy} onclick={startPlan}>Start</button><span class="tiny muted">Nothing runs until you start it.</span></div>
    </div>
  {/if}

  {#each waiting as a (a.id)}
    <ApprovalCard {a} who={whoOf(a.agent_id)} ondecide={(id, d, n) => view.decide(id, d, n)} />
  {/each}

  {#if !done && f.sections.length && !f.final}
    <div class="pub-sections" data-testid="published-sections" data-answer-run={rid}>
      {#each f.sections as sec (sec.id)}
        <div class="pub-sec">
          {#if sec.heading}<h3>{sec.heading}</h3>{/if}
          <Markdown text={sec.markdown} {cites} />
        </div>
      {/each}
    </div>
  {/if}

  {#if !done && leadAgent}
    <LiveTurn {f} a={leadAgent} />
  {/if}

  {#if f.uncancellable.length}
    <div class="note warn" role="status" data-testid="uncancellable-ops">
      <Icon name="warn" size={13} />
      <div class="note-text">
        <span>Non-cancellable remote operation{f.uncancellable.length === 1 ? '' : 's'} reported: {f.uncancellable.map((u) => u.kind ? `${u.kind} (${u.detail})` : u.detail).join('; ')}</span>
      </div>
    </div>
  {/if}
  {#if st === 'failed' && f.run.error && !entries.some((e) => e.k === 'notice' && e.level === 'bad')}<p class="note bad"><Icon name="warn" size={13} />{f.run.error}</p>{/if}
  {#if st === 'partial_success' && f.run.error}<p class="note warn"><Icon name="warn" size={13} />{f.run.error}</p>{/if}
</section>

<style>
  .run { display: grid; gap: 4px; margin: 0 0 8px; min-width: 0; }
  .stop-note { margin: 2px 0 4px; font-size: 13px; color: var(--fg-muted); }
  .state-bar { display: flex; align-items: center; gap: 8px; min-height: 28px; }
  .hist-toggle {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 8px;
    justify-self: start;
    min-height: 28px;
    padding: 2px 8px 2px 0;
    border-radius: var(--radius-sm);
    cursor: pointer;
    font-size: 13px;
    color: var(--fg-muted);
    transition: color var(--fast) var(--ease);
  }
  .hist-toggle:hover { color: var(--fg); }
  .hist-toggle:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .chev { display: grid; color: var(--fg-muted); flex: none; transition: transform var(--fast) var(--ease); }
  .chev.shut { transform: rotate(-90deg); }
  .thought { min-width: 0; margin: 2px 0; }
  .thought-btn {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    max-width: 100%;
    min-height: 26px;
    padding: 2px 6px 2px 0;
    border-radius: var(--radius-sm);
    cursor: pointer;
    font-size: 13px;
    color: var(--fg-muted);
    transition: color var(--fast) var(--ease);
  }
  .thought-btn:hover { color: var(--fg); }
  .thought-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .thought-lbl { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .thought-body {
    margin: 2px 0 6px 3px;
    padding: 4px 0 4px 12px;
    border-left: 1.5px solid var(--border);
    font-size: 13px;
    line-height: 1.5;
    color: var(--fg-muted);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    max-height: 260px;
    overflow-y: auto;
  }
  .step { margin: 4px 0 6px; font-size: 15px; line-height: 1.65; color: var(--fg); min-width: 0; overflow-wrap: anywhere; }
  .step :global(.prose p:last-child) { margin-bottom: 0; }
  .step :global(pre) { max-width: 100%; overflow-x: auto; }
  .act-group { display: grid; gap: 2px; min-width: 0; }
  .inline-art { margin: 6px 0; max-width: 480px; min-width: 0; }
  .pub-sections { margin: 8px 0 10px; display: grid; gap: 10px; font-size: 15px; min-width: 0; }
  .pub-sec h3 { margin: 0 0 4px; font-size: 16px; }
  .steer { display: grid; justify-items: end; gap: 2px; margin: 6px 0 8px; }
  .bubble { white-space: pre-wrap; overflow-wrap: anywhere; background: var(--user-msg-bg); border-radius: var(--radius); padding: 6px 12px; max-width: min(85%, 60ch); font-size: 14px; }
  .note { display: flex; gap: 6px; align-items: flex-start; margin: 4px 0 6px; font-size: 13px; color: var(--fg-2); }
  .note :global(svg) { flex: none; margin-top: 3px; }
  .note-text { min-width: 0; flex: 1; overflow-wrap: anywhere; }
  .note.bad { color: var(--danger); } .note.warn { color: var(--warn); }
  .pad { margin: 4px 0; }
  .plan { margin: 6px 0 12px; padding: 10px 12px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg); display: grid; gap: 8px; }
  .plan h3 { font-size: 14px; }
  .plan ol { margin: 0; padding-left: 20px; display: grid; gap: 2px; }
  .plan li { font-size: 14px; } .plan li > * { vertical-align: middle; }
  .plan .pt { margin-right: 8px; }
</style>
