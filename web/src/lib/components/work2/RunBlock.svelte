<script lang="ts">
  // One run inside the conversation. A single activity line says what is happening (from the run's real status, tree and
  // clock) and opens to what the orchestrator thought and said, with its tool calls folded. The agents it starts are not
  // shown here: each one's thoughts and words are in its own chat, opened from the sidebar or the right panel. Approvals that wait for a
  // person are always in view, whichever agent asked; the orchestrator's words stream underneath while it writes, and while
  // it waits for its agents it says that it oversees them. A finished run folds to its line, with the answer below it.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import UserText from '$lib/components/UserText.svelte';
  import { plainLine } from '$lib/mdfix';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import Actions from './Actions.svelte';
  import StepReasoning from './StepReasoning.svelte';
  import LiveTurn from './LiveTurn.svelte';
  import ApprovalCard from './ApprovalCard.svelte';
  import StatusMark from './StatusMark.svelte';
  import { agentName, isDone, joinTools, leadId, pendingApprovals, roleLabel, tokens, type Item, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed, tokensText } from '$lib/work2/format';
  import { stateWord } from '$lib/work2/status';
  import { untrack } from 'svelte';
  import { showTab, panel } from '$lib/work2/panel.svelte';
  import type { ConvView } from '$lib/work2/conv.svelte';
  import type { Message } from '$lib/work2/types';

  let { view, f, now, steering = [], reading = () => false }: { view: ConvView; f: RunFold; now: number; steering?: Message[]; reading?: () => boolean } = $props();
  const rid = $derived(f.run.id);
  const st = $derived(String(f.run.status ?? ''));
  const done = $derived(isDone(f));
  const lead = $derived(leadId(f));
  const leadAgent = $derived(lead ? f.agents[lead] : null);
  const waiting = $derived(pendingApprovals(f));

  let manual = $state<boolean | null>(null);
  const open = $derived(manual ?? !done);
  // A run folds when it finishes, but not while the reader has scrolled up to read it: it then stays open until they fold it.
  // This runs before the page is updated, so what they are reading never moves.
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
    if (manual && done && !f.timeline.length) view.replay(rid);
  }

  const ms = $derived(elapsed(f.run.started_at ?? f.run.created_at, done ? f.run.finished_at ?? null : null, now) ?? f.run.used_wall_ms ?? null);
  const took = $derived(ms != null ? duration(ms) : '');
  const headline = $derived(
    st === 'succeeded' ? `Worked for ${took || 'a moment'}` : st === 'partial_success' ? `Partly done after ${took}` : st === 'failed' ? `Failed${took ? ` after ${took}` : ''}`
      : st === 'cancelled' ? `Stopped${took ? ` after ${took}` : ''}` : `${stateWord(st)}${(st === 'running' || st === 'wrapping_up') && took ? ` ${took}` : ''}`
  );
  const details = $derived.by(() => {
    const out: string[] = [];
    if (!done) return '';
    if (f.sources.length) out.push(`${f.sources.length} source${f.sources.length === 1 ? '' : 's'}`);
    const tk = tokens(f.run); if (tk) out.push(`${tokensText(tk)} tokens`);
    return out.join(', ');
  });

  // the lead's steps and tool calls, decided approvals and notices, merged with what the person sent while it worked
  type Row = { at: number; i: number; it?: Item; m?: Message };
  const rows = $derived.by<Row[]>(() => {
    // (the final step's words are the answer below; its thought stays here)
    const r: Row[] = f.timeline.filter((it) => !(it.k === 'step' && (it.final || !it.text.trim()) && !(panel.thinking && (it.has_reasoning || it.reasoning))) && !(it.k === 'approval' && !f.approvals[it.id]?.decision))
      .map((it, i) => ({ at: ('ts' in it && it.ts) || 0, i, it }));
    let last = 0;
    for (const row of r) { if (row.at) last = row.at; else row.at = last; }
    for (const m of steering) r.push({ at: m.created_at ?? Number.MAX_SAFE_INTEGER, i: 1e9, m });
    return r.sort((a, b) => a.at - b.at || a.i - b.i);
  });
  const whoOf = (aid: string) => (!aid || aid === lead ? 'Orchestrator' : agentName(f.agents[aid]));
  const shown = $derived(joinTools(rows, (r) => (r.it?.k === 'tool' && f.tools[r.it.id] ? r.it.id : null)));
  const tasksTodo = $derived(f.tasks.filter((t) => !['cancelled', 'skipped'].includes(t.status)));
  let planBusy = $state(false);
  async function removeTask(id: string) { planBusy = true; await view.revisePlan(rid, f.tasks.filter((t) => t.id !== id).map(({ status: _s, ...t }) => t)); planBusy = false; }
  async function startPlan() { planBusy = true; await view.approvePlan(rid); planBusy = false; }
</script>

<section class="run" data-run={rid} data-status={st} aria-label="Work on this request">
  <div class="act">
    <button type="button" class="sum" aria-expanded={open} onclick={toggle} data-testid="activity">
      <span class="chev" class:shut={!open} aria-hidden="true"><Icon name="chevdown" size={13} /></span>
      <!-- (when the words beside the mark already start with its state, a screen reader hears it once) -->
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
      {#if done && !rows.length}<p class="tiny muted pad">{f.lastId ? 'No steps were recorded for this run.' : 'Loading the steps…'}</p>{/if}
      {#each shown as { row, tools } (row.it?.key ?? row.m?.id)}
        {#if row.m}
          <div class="steer"><span class="tiny muted">You, while it worked</span><div class="bubble"><UserText text={row.m.content} /></div><CopyAndSpeed text={row.m.content} label="Copy message" /></div>
        {:else if row.it?.k === 'step'}
          <div class="step">
            {#if row.it.has_reasoning || row.it.reasoning}<StepReasoning {view} {rid} aid={row.it.agent_id} n={row.it.n} text={row.it.reasoning ?? ''} partial={!!row.it.partial} />{/if}
            {#if row.it.text.trim() && !row.it.final}<Markdown text={row.it.text} />
              <div class="acts"><CopyAndSpeed text={row.it.text} tps={row.it.final ? null : (row.it.tps ?? null)} label="Copy reply" /></div>
            {:else if panel.thinking && !row.it.text.trim() && row.it.reasoning && !row.it.partial}
              <div class="acts"><CopyAndSpeed text={row.it.reasoning} tps={row.it.final ? null : (row.it.tps ?? null)} label="Copy thinking" /></div>
            {/if}
          </div>
        {:else if tools.length}
          <Actions tools={tools.map((id) => f.tools[id])} who={(aid) => (!aid || aid === lead ? '' : whoOf(aid))} onterminal={() => showTab('terminal')} />
        {:else if row.it?.k === 'approval' && f.approvals[row.it.id]}
          <ApprovalCard a={f.approvals[row.it.id]} who={whoOf(row.it.agent_id)} ondecide={(id, d, n) => view.decide(id, d, n)} />
        {:else if row.it?.k === 'notice'}
          <div class="note {row.it.level}">{#if row.it.level === 'bad' || row.it.level === 'warn'}<Icon name="warn" size={13} />{:else}<Icon name="info" size={13} />{/if}<div class="note-text"><Markdown text={row.it.text} /></div></div>
        {:else if row.it?.k === 'inbox'}
          <p class="tiny muted pad">{row.it.kind === 'interrupt' ? 'Your message interrupted the current step' : row.it.kind === 'redirect' ? 'Your message redirected the work' : 'Your message was read'}</p>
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

  {#if !done && leadAgent}
    <LiveTurn {f} a={leadAgent} />
  {/if}
  {#if st === 'failed' && f.run.error && !open}<p class="note bad"><Icon name="warn" size={13} />{f.run.error}</p>{/if}
  {#if st === 'partial_success' && f.run.error && !open}<p class="note warn"><Icon name="warn" size={13} />{f.run.error}</p>{/if}
</section>

<style>
  .run { margin: 0 0 14px; }
  .act { display: flex; align-items: center; gap: 4px; min-width: 0; }
  .sum { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px; min-height: 32px; padding: 0 6px; border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; }
  .sum:hover { background: var(--hover); } .sum:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .chev { display: grid; color: var(--fg-muted); transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .mk { display: inline-flex; flex: none; }
  .head { font-weight: 600; color: var(--fg); white-space: nowrap; font-variant-numeric: tabular-nums; }
  .det { color: var(--fg-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .acts { display: inline-flex; gap: 2px; flex: none; }
  .body { margin: 2px 0 8px 12px; padding-left: 12px; border-left: 1px solid var(--border); display: grid; gap: 2px; min-width: 0; }
  .step { margin: 4px 0 8px 6px; font-size: 14px; }
  .step { color: var(--fg); min-width: 0; }
  .step :global(pre) { max-width: 100%; overflow-x: auto; }
  .step { overflow-wrap: anywhere; }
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
  @media (max-width: 560px) { .det { display: none; } .body { margin-left: 6px; padding-left: 8px; } }
</style>
