<script lang="ts">
  // One run inside a Work conversation:
  // - Concise, accurate live headline tied to real execution events (never an indefinite "Thinking" spinner).
  // - Collapsible ChatGPT Work-style activity groups (inspectable tool calls, sources, outputs and diffs).
  // - Short natural-language progress updates from the orchestrator without raw private chain-of-thought.
  // - Progressive section publishing (`publish_section`) while execution continues.
  // - Automatic collapse into a compact execution record once completed.
  import { untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import UserText from '$lib/components/UserText.svelte';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import { plainLine } from '$lib/mdfix';
  import ActivityGroupRow from './ActivityGroupRow.svelte';
  import LiveTurn from './LiveTurn.svelte';
  import ApprovalCard from './ApprovalCard.svelte';
  import StatusMark from './StatusMark.svelte';
  import { groupTools, liveRunHeadline, type ActivityGroup } from '$lib/work2/activity';
  import { agentName, isDone, leadId, pendingApprovals, roleLabel, savedArtifacts, tokens, type Item, type RunFold, type ToolView } from '$lib/work2/fold';
  import { duration, elapsed, site, tokensText } from '$lib/work2/format';
  import { stateWord } from '$lib/work2/status';
  import { showTab, panel } from '$lib/work2/panel.svelte';
  import type { ConvView } from '$lib/work2/conv.svelte';
  import type { Message } from '$lib/work2/types';
  import type { Cite } from '$lib/markdown';

  let { view, f, now, steering = [], reading = () => false }: { view: ConvView; f: RunFold; now: number; steering?: Message[]; reading?: () => boolean } = $props();
  const rid = $derived(f.run.id);
  const st = $derived(String(f.run.status ?? ''));
  const done = $derived(isDone(f));
  const lead = $derived(leadId(f));
  const leadAgent = $derived(lead ? f.agents[lead] : null);
  const waiting = $derived(pendingApprovals(f));

  let manual = $state<boolean | null>(null);
  const open = $derived(manual ?? (Boolean(st) && !done));
  let seen: { rid: string; done: boolean } | null = null;
  $effect.pre(() => {
    const now_ = { rid, done };
    untrack(() => {
      if (now_.done && seen?.rid === now_.rid && !seen.done && manual === null && reading()) manual = true;
      seen = now_;
    });
  });
  function toggle() {
    manual = !open;
    if (manual && done && !f.timeline.length && !f.allToolOrder.length) view.replay(rid);
  }

  const ms = $derived(elapsed(f.run.started_at ?? f.run.created_at, done ? f.run.finished_at ?? null : null, now) ?? f.run.used_wall_ms ?? null);
  const took = $derived(ms != null ? duration(ms) : '');
  const headline = $derived(liveRunHeadline(f, took));
  const cites = $derived<Cite[]>(f.sources.filter((s) => s.n && s.url).map((s) => ({ n: s.n!, url: s.url, title: s.title, site: site(s.url) })));

  const details = $derived.by(() => {
    const out: string[] = [];
    if (!done) return '';
    const tc = f.allToolOrder.length || f.run.used_tool_calls || 0;
    if (tc > 0) out.push(`${tc} action${tc === 1 ? '' : 's'}`);
    if (f.sources.length) out.push(`${f.sources.length} source${f.sources.length === 1 ? '' : 's'}`);
    const arts = savedArtifacts(f);
    if (arts > 0) out.push(`${arts} deliverable${arts === 1 ? '' : 's'}`);
    const tk = tokens(f.run);
    if (tk) out.push(`${tokensText(tk)} tokens`);
    return out.join(' · ');
  });

  // Merge orchestrator progress updates, decided approvals, steering messages, and ALL tool calls (orchestrator + subagents)
  // into chronological blocks so consecutive tool operations form clean collapsible ActivityGroupRows.
  type Entry =
    | { k: 'tools'; key: string; at: number; groups: ActivityGroup[] }
    | { k: 'step'; key: string; at: number; text: string; tps?: number | null }
    | { k: 'approval'; key: string; at: number; id: string; agent_id: string }
    | { k: 'notice'; key: string; at: number; text: string; level: string }
    | { k: 'inbox'; key: string; at: number; kind: string }
    | { k: 'steer'; key: string; at: number; m: Message };

  const entries = $derived.by<Entry[]>(() => {
    type Raw = { at: number; seq: number; tool?: ToolView; it?: Item; m?: Message };
    const raw: Raw[] = [];
    let seq = 0, lastAt = 0;
    const seenTools = new Set<string>();

    for (const it of f.timeline) {
      const at = ('ts' in it && typeof it.ts === 'number' && it.ts > 0) ? it.ts : lastAt;
      if (at > 0) lastAt = at;
      if (it.k === 'tool') {
        const tv = f.tools[it.id];
        if (tv && tv.status !== 'awaiting_approval') {
          seenTools.add(it.id);
          raw.push({ at, seq: seq++, tool: tv });
        }
        continue;
      }
      if (it.k === 'step') {
        if (it.final || !it.text.trim()) continue;
        raw.push({ at, seq: seq++, it });
        continue;
      }
      if (it.k === 'approval') {
        if (!f.approvals[it.id]?.decision) continue;
        raw.push({ at, seq: seq++, it });
        continue;
      }
      if (it.k === 'notice' || it.k === 'inbox') {
        raw.push({ at, seq: seq++, it });
      }
    }

    // Include subagent tool executions in chronological position so delegated searches/reads/edits appear in activity groups
    for (const tid of f.allToolOrder) {
      if (seenTools.has(tid)) continue;
      const tv = f.tools[tid];
      if (!tv || tv.status === 'awaiting_approval') continue;
      raw.push({ at: tv.ts ?? lastAt, seq: seq++, tool: tv });
    }

    for (const m of steering) raw.push({ at: m.created_at ?? Number.MAX_SAFE_INTEGER, seq: 1e6 + seq++, m });
    raw.sort((a, b) => a.at - b.at || a.seq - b.seq);

    const out: Entry[] = [];
    let toolBuf: ToolView[] = [];
    let toolAt = 0;
    const flushTools = () => {
      if (!toolBuf.length) return;
      const groups = groupTools(toolBuf, f.sources);
      if (groups.length) out.push({ k: 'tools', key: groups[0].key, at: toolAt, groups });
      toolBuf = [];
    };

    for (const r of raw) {
      if (r.tool) {
        if (!toolBuf.length) toolAt = r.at;
        toolBuf.push(r.tool);
        continue;
      }
      flushTools();
      if (r.m) {
        out.push({ k: 'steer', key: `st:${r.m.id}`, at: r.at, m: r.m });
      } else if (r.it?.k === 'step') {
        out.push({ k: 'step', key: r.it.key, at: r.at, text: r.it.text, tps: r.it.tps ?? null });
      } else if (r.it?.k === 'approval') {
        out.push({ k: 'approval', key: r.it.key, at: r.at, id: r.it.id, agent_id: r.it.agent_id });
      } else if (r.it?.k === 'notice') {
        out.push({ k: 'notice', key: r.it.key, at: r.at, text: r.it.text, level: r.it.level });
      } else if (r.it?.k === 'inbox') {
        out.push({ k: 'inbox', key: r.it.key, at: r.at, kind: r.it.kind });
      }
    }
    flushTools();
    return out;
  });

  const whoOf = (aid: string) => (!aid || aid === lead ? 'Orchestrator' : agentName(f.agents[aid]));
  const tasksTodo = $derived(f.tasks.filter((t) => !['cancelled', 'skipped'].includes(t.status)));
  let planBusy = $state(false);
  async function removeTask(id: string) { planBusy = true; await view.revisePlan(rid, f.tasks.filter((t) => t.id !== id).map(({ status: _s, ...t }) => t)); planBusy = false; }
  async function startPlan() { planBusy = true; await view.approvePlan(rid); planBusy = false; }
</script>

<section class="run" data-run={rid} data-status={st} aria-label="Work on this request">
  <div class="act">
    <button type="button" class="sum" aria-expanded={open} onclick={toggle} data-testid="activity">
      <span class="chev" class:shut={!open} aria-hidden="true"><Icon name="chevdown" size={13} /></span>
      <span class="mk" aria-hidden={headline.startsWith(stateWord(st || 'queued')) ? 'true' : undefined}><StatusMark status={st || 'queued'} bare /></span>
      <span class="head">{headline}</span>
      {#if details}<span class="det">{details}</span>{/if}
    </button>
    <span class="acts">
      {#if st === 'running' && !done}<button class="btn ghost sm" onclick={() => view.pause()}>Pause</button>{/if}
      {#if st === 'paused'}<button class="btn ghost sm" onclick={() => view.resume()}>Resume</button>{/if}
      {#if f.order.length > 1}<button class="btn ghost sm" aria-pressed={panel.open && panel.tab === 'agents'} onclick={() => showTab('agents', panel.agent ? {} : { run: rid })}><Icon name="network" size={14} /> {f.order.length} agents</button>{/if}
    </span>
  </div>

  {#if open}
    <div class="body">
      {#if done && !entries.length}<p class="tiny muted pad">{f.lastId ? 'Answered directly without tool calls.' : 'Loading execution steps…'}</p>{/if}
      {#each entries as e (e.key)}
        {#if e.k === 'steer'}
          <div class="steer"><span class="tiny muted">You, while it worked</span><div class="bubble"><UserText text={e.m.content} /></div><CopyAndSpeed text={e.m.content} label="Copy message" /></div>
        {:else if e.k === 'tools'}
          {#each e.groups as g (g.key)}
            <ActivityGroupRow {g} who={(aid) => (!aid || aid === lead ? '' : whoOf(aid))} onterminal={() => showTab('terminal')} onsource={(n) => showTab('sources', { source: n, run: rid })} />
          {/each}
        {:else if e.k === 'step'}
          <div class="step" data-testid="progress-note">
            <Markdown text={e.text} {cites} />
          </div>
        {:else if e.k === 'approval' && f.approvals[e.id]}
          <ApprovalCard a={f.approvals[e.id]} who={whoOf(e.agent_id)} ondecide={(id, d, n) => view.decide(id, d, n)} />
        {:else if e.k === 'notice'}
          <div class="note {e.level}">{#if e.level === 'bad' || e.level === 'warn'}<Icon name="warn" size={13} />{:else}<Icon name="info" size={13} />{/if}<div class="note-text"><Markdown text={e.text} /></div></div>
        {:else if e.k === 'inbox'}
          <p class="tiny muted pad">{e.kind === 'interrupt' ? 'Your message interrupted the current step' : e.kind === 'redirect' ? 'Your message redirected the work' : 'Your message was read'}</p>
        {/if}
      {/each}
    </div>
  {/if}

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
  {#if st === 'failed' && f.run.error && !open}<p class="note bad"><Icon name="warn" size={13} />{f.run.error}</p>{/if}
  {#if st === 'partial_success' && f.run.error && !open}<p class="note warn"><Icon name="warn" size={13} />{f.run.error}</p>{/if}
</section>

<style>
  .run { margin: 0 0 12px; }
  .act { display: flex; align-items: center; gap: 4px; min-width: 0; }
  .sum { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px; min-height: 32px; padding: 0 8px; border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; }
  .sum:hover { background: var(--hover); } .sum:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .chev { display: grid; color: var(--fg-muted); flex: none; transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .mk { display: inline-flex; flex: none; }
  .head { font-weight: 500; color: var(--fg-2); white-space: nowrap; font-variant-numeric: tabular-nums; overflow: hidden; text-overflow: ellipsis; max-width: 65%; }
  .run:not([data-status='succeeded']):not([data-status='cancelled']):not([data-status='failed']) .head { color: var(--fg); font-weight: 600; }
  .det { color: var(--fg-muted); font-size: 12.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .acts { display: inline-flex; gap: 2px; flex: none; }
  .body { margin: 3px 0 8px 13px; padding-left: 12px; border-left: 1px solid var(--border); display: grid; gap: 3px; min-width: 0; }
  .step { margin: 3px 0 5px 6px; font-size: 13.5px; color: var(--fg-2); min-width: 0; overflow-wrap: anywhere; }
  .step :global(.prose p:last-child) { margin-bottom: 0; }
  .step :global(pre) { max-width: 100%; overflow-x: auto; }
  .pub-sections { margin: 8px 0 10px; display: grid; gap: 10px; font-size: 15px; min-width: 0; }
  .pub-sec h3 { margin: 0 0 4px; font-size: 16px; }
  .steer { display: grid; justify-items: end; gap: 2px; margin: 6px 0 8px; }
  .bubble { white-space: pre-wrap; overflow-wrap: anywhere; background: var(--user-msg-bg); border-radius: var(--radius); padding: 6px 12px; max-width: min(85%, 60ch); font-size: 14px; }
  .note { display: flex; gap: 6px; align-items: flex-start; margin: 4px 0 6px 6px; font-size: 13px; color: var(--fg-2); }
  .note :global(svg) { flex: none; margin-top: 3px; }
  .note-text { min-width: 0; flex: 1; overflow-wrap: anywhere; }
  .note.bad { color: var(--danger); } .note.warn { color: var(--warn); }
  .pad { margin: 4px 6px; }
  .plan { margin: 6px 0 12px; padding: 10px 12px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg); display: grid; gap: 8px; }
  .plan h3 { font-size: 14px; }
  .plan ol { margin: 0; padding-left: 20px; display: grid; gap: 2px; }
  .plan li { font-size: 14px; } .plan li > * { vertical-align: middle; }
  .plan .pt { margin-right: 8px; }
  @media (max-width: 560px) { .det { display: none; } .head { max-width: 100%; } .body { margin-left: 6px; padding-left: 8px; } }
</style>
