<script lang="ts">
  // Execution Inspector (contextual view): shows chronological WkEvent trace, token/tool-call/wall-clock
  // budgets, active run/lease state, and a toggleable diagnostic JSON snapshot without cluttering the chat.
  import Icon from '$lib/components/Icon.svelte';
  import Select from '$lib/components/ui/Select.svelte';
  import StatusMark from './StatusMark.svelte';
  import * as W from '$lib/work2/client';
  import { follow } from '$lib/work2/sse';
  import { agentName, isDone, leadId, tokens, type RunFold } from '$lib/work2/fold';
  import { duration, elapsed, tokensText, when } from '$lib/work2/format';
  import { toast } from '$lib/toast.svelte';
  import type { ConvView } from '$lib/work2/conv.svelte';
  import type { WorkEvent } from '$lib/work2/types';

  let {
    view,
    f = null,
    runs = [],
    now = Date.now() / 1000
  }: {
    view: ConvView;
    f: RunFold | null;
    runs: RunFold[];
    now?: number;
  } = $props();

  let pickedRunId = $state<string | null>(null);
  const target = $derived<RunFold | null>(
    (pickedRunId ? runs.find((r) => r.run.id === pickedRunId) : null) ?? f ?? runs[runs.length - 1] ?? null
  );

  // Raw WkEvent trace collected from SSE replay/stream (or f.events if already attached)
  let trace = $state<{ rid: string; events: WorkEvent[]; loading: boolean; error: string }>({
    rid: '', events: [], loading: false, error: ''
  });

  $effect(() => {
    const run = target;
    if (!run) {
      trace = { rid: '', events: [], loading: false, error: '' };
      return;
    }
    const rid = run.run.id;
    const pre = (run as unknown as { events?: WorkEvent[] }).events;
    if (Array.isArray(pre) && pre.length) {
      trace = { rid, events: pre.filter((e) => e && e.type !== 'delta'), loading: false, error: '' };
      return;
    }
    const seen = new Set<number>();
    const list: WorkEvent[] = [];
    let flushTimer: ReturnType<typeof setTimeout> | null = null;
    const flush = (stillLoading: boolean) => {
      if (flushTimer !== null) { clearTimeout(flushTimer); flushTimer = null; }
      if (trace.rid === rid) trace = { rid, events: list.slice(), loading: stillLoading, error: '' };
    };
    trace = { rid, events: [], loading: true, error: '' };
    const stop = follow(
      W.runEventsUrl(rid),
      (ev) => {
        if (!ev || ev.type === 'delta') return;
        if (typeof ev.id === 'number') {
          if (seen.has(ev.id)) return;
          seen.add(ev.id);
        }
        list.push(ev);
        if (flushTimer === null) flushTimer = setTimeout(() => flush(true), 45);
      },
      {
        since: 0,
        done: () => isDone(run),
        onState: (s) => {
          if (s === 'off' && trace.rid === rid) flush(false);
        },
        onGiveUp: (err) => {
          if (flushTimer !== null) { clearTimeout(flushTimer); flushTimer = null; }
          if (trace.rid === rid) trace = { rid, events: list.slice(), loading: false, error: err.message };
        }
      }
    );
    return () => {
      if (flushTimer !== null) { clearTimeout(flushTimer); flushTimer = null; }
      stop();
    };
  });

  type EvFilter = 'all' | 'step' | 'tool' | 'agent' | 'source' | 'artifact' | 'budget' | 'status';
  let evFilter = $state<EvFilter>('all');
  let evQuery = $state('');
  let expandedEvents = $state<Record<string, boolean>>({});
  let showJson = $state(false);

  const filteredEvents = $derived.by(() => {
    const q = evQuery.trim().toLowerCase();
    return trace.events.filter((ev) => {
      const t = ev.type || '';
      if (evFilter === 'step' && t !== 'step' && t !== 'answer_section' && t !== 'message') return false;
      if (evFilter === 'tool' && !t.startsWith('tool_') && !t.startsWith('approval_') && t !== 'activity') return false;
      if (evFilter === 'agent' && !t.startsWith('agent_')) return false;
      if (evFilter === 'source' && t !== 'source_added') return false;
      if (evFilter === 'artifact' && !t.startsWith('artifact_')) return false;
      if (evFilter === 'budget' && t !== 'budget') return false;
      if (evFilter === 'status' && t !== 'run_status' && t !== 'plan_updated' && t !== 'task_status' && t !== 'notice' && t !== 'error' && t !== 'cancelled') return false;
      if (!q) return true;
      return t.toLowerCase().includes(q) || JSON.stringify(ev).toLowerCase().includes(q);
    });
  });

  function agentLabel(run: RunFold, aid: string | null | undefined): string {
    if (!aid) return 'run';
    const a = run.agents[aid];
    if (!a) return aid.slice(0, 8);
    return a.id === leadId(run) ? 'Orchestrator' : agentName(a);
  }

  function eventSummary(ev: WorkEvent): string {
    if (ev.type === 'run_status') return String(ev.status || '');
    if (ev.type === 'step') return `step ${ev.n ?? '?'}${ev.has_reasoning ? ' · reasoning' : ''}${ev.final ? ' · final' : ''}`;
    if (ev.type === 'tool_call' || ev.type === 'tool_result') return `${ev.tool || ev.call?.tool || 'tool'} (${ev.status || ev.type})`;
    if (ev.type === 'agent_started' || ev.type === 'agent_status' || ev.type === 'agent_finished') return `${ev.title || ev.role || 'agent'} · ${ev.status || ev.ui_status || ''}`;
    if (ev.type === 'source_added') return String(ev.title || ev.domain || ev.url || '');
    if (ev.type === 'artifact_added' || ev.type === 'artifact_updated') return String(ev.title || ev.artifact?.title || ev.id || '');
    if (ev.type === 'budget') {
      const tok = typeof ev.used_tokens === 'number'
        ? ev.used_tokens
        : (Number(ev.used_tokens_in ?? 0) + Number(ev.used_tokens_out ?? 0)) || (typeof ev.run?.tokens === 'number' ? ev.run.tokens : 0);
      return `tokens=${tok} tools=${ev.used_tool_calls ?? ev.run?.tool_calls ?? '—'}`;
    }
    if (ev.type === 'notice') return String(ev.text || ev.message || ev.kind || '');
    return String(ev.title || ev.status || ev.kind || '');
  }

  function pct(used: number | undefined, max: number | undefined): number | null {
    if (used == null || max == null || max <= 0) return null;
    return Math.min(100, Math.round((used / max) * 100));
  }

  const wallMs = $derived(
    target ? ((target.run.used_wall_ms || null) ?? elapsed(target.run.started_at, isDone(target) ? target.run.finished_at : null, now) ?? 0) : 0
  );

  const diagnosticJson = $derived.by(() => {
    if (!target || !showJson) return '';
    return JSON.stringify(
      {
        run: target.run,
        lastId: target.lastId,
        tasks: target.tasks,
        agents: Object.values(target.agents).map(({ live, items, ...rest }) => ({
          ...rest,
          liveOn: live.on,
          itemCount: items.length
        })),
        toolCount: Object.keys(target.tools).length,
        sourceCount: target.sources.length,
        artifactCount: target.artifacts.length,
        uncancellable: target.uncancellable
      },
      null,
      2
    );
  });

  async function copyJson() {
    if (!diagnosticJson) return;
    try {
      await navigator.clipboard.writeText(diagnosticJson);
      toast('Copied diagnostic JSON');
    } catch {
      toast('Could not copy JSON', 'bad');
    }
  }
</script>

<div class="ip" data-testid="inspector-panel">
  {#if !target}
    <p class="small muted pad">Start a run to inspect its live state, resource budgets, and chronological event trace.</p>
  {:else}
    {#if runs.length > 1}
      <div class="run-pick">
        <label for="ip-run-sel" class="tiny muted">Run</label>
        <Select
          id="ip-run-sel"
          compact
          class="run-sel"
          value={target.run.id}
          options={runs.map((r, idx) => ({
            value: r.run.id,
            label: `#${idx + 1} · ${r.run.status || 'unknown'} (${r.run.id.slice(0, 10)})`
          }))}
          onchange={(v) => (pickedRunId = v)}
          ariaLabel="Run"
        />
      </div>
    {/if}

    <section class="sec" aria-label="Run and lease state">
      <div class="sec-hd">
        <h3>Run state</h3>
        <StatusMark status={String(target.run.status ?? 'unknown')} />
      </div>
      <dl class="kv2">
        <dt>Run ID</dt><dd class="mono">{target.run.id}</dd>
        <dt>Stream</dt><dd>{view.current === target.run.id ? view.conn : isDone(target) ? 'replayed' : 'idle'}</dd>
        {#if target.run.mode}<dt>Mode</dt><dd>{target.run.mode}</dd>{/if}
        <dt>Last event</dt><dd class="mono">#{Math.max(target.lastId, target.run.last_event_id ?? 0)}</dd>
        {#if target.run.started_at}<dt>Started</dt><dd>{when(target.run.started_at)}</dd>{/if}
        {#if target.run.finished_at}<dt>Finished</dt><dd>{when(target.run.finished_at)}</dd>{/if}
        {#if target.run.cancel_mode}<dt>Stop mode</dt><dd>{target.run.cancel_mode}</dd>{/if}
        {#if target.run.answer_speed?.tokens_per_s}
          <dt>Answer speed</dt><dd>{target.run.answer_speed.tokens_per_s.toFixed(1)} tok/s</dd>
        {/if}
      </dl>
      {#if target.run.error}
        <div class="notice bad small mt-s" role="alert"><div>{target.run.error}</div></div>
      {/if}
      {#if target.uncancellable.length}
        <div class="mt-s">
          <span class="tiny muted">Uncancellable operations ({target.uncancellable.length})</span>
          <ul class="mini-list">
            {#each target.uncancellable as op, i (i)}
              <li class="tiny">{op.kind ? `${op.kind}: ` : ''}{op.detail}</li>
            {/each}
          </ul>
        </div>
      {/if}
    </section>

    <section class="sec" aria-label="Budgets and usage">
      <h3>Budgets</h3>
      <div class="budgets">
        {#each [
          {
            label: 'Tokens',
            used: tokens(target.run),
            max: target.run.budget?.tokens ?? target.run.budget?.max_tokens,
            fmt: (v: number) => tokensText(v) || '0'
          },
          {
            label: 'Tool calls',
            used: target.run.used_tool_calls ?? Object.keys(target.tools).length,
            max: target.run.budget?.tool_calls ?? target.run.budget?.max_tool_calls,
            fmt: (v: number) => String(v)
          },
          {
            label: 'Wall clock',
            used: wallMs,
            max: target.run.budget?.wall_ms ?? target.run.budget?.max_wall_ms,
            fmt: (v: number) => duration(v) || '0 s'
          },
          {
            label: 'Agents',
            used: target.run.used_agents ?? target.order.length,
            max: target.run.budget?.agents ?? target.run.budget?.max_agents,
            fmt: (v: number) => String(v)
          }
        ] as b (b.label)}
          {@const p = pct(b.used, b.max)}
          <div class="b-row">
            <div class="b-top">
              <span class="small">{b.label}</span>
              <span class="tiny mono muted">{b.fmt(b.used)}{b.max != null ? ` / ${b.fmt(b.max)}` : ''}</span>
            </div>
            {#if p != null}
              <div class="bar" role="progressbar" aria-valuenow={p} aria-valuemin={0} aria-valuemax={100} aria-label={b.label}>
                <div class="fill" class:warn={p >= 80 && p < 95} class:bad={p >= 95} style:width={`${p}%`}></div>
              </div>
            {/if}
          </div>
        {/each}
      </div>
    </section>

    <section class="sec" aria-label="Chronological WkEvent trace">
      <div class="sec-hd">
        <h3>Event trace <span class="tiny muted">({filteredEvents.length})</span></h3>
      </div>

      <div class="ev-controls">
        <div class="pills" role="group" aria-label="Filter events">
          {#each [
            ['all', 'All'],
            ['status', 'Status'],
            ['step', 'Steps'],
            ['tool', 'Tools'],
            ['agent', 'Agents'],
            ['source', 'Sources'],
            ['artifact', 'Outputs'],
            ['budget', 'Budget']
          ] as [k, lbl] (k)}
            <button
              type="button"
              class="pill"
              class:on={evFilter === k}
              onclick={() => (evFilter = k as EvFilter)}
            >{lbl}</button>
          {/each}
        </div>
        <input
          type="search"
          class="input ev-q"
          bind:value={evQuery}
          placeholder="Search event type or payload…"
          aria-label="Search events"
        />
      </div>

      {#if trace.error}
        <p class="tiny err">{trace.error}</p>
      {:else if trace.loading && !trace.events.length}
        <p class="tiny muted">Loading event trace…</p>
      {:else if !filteredEvents.length}
        <p class="tiny muted">No matching events recorded.</p>
      {:else}
        <ul class="ev-list">
          {#each filteredEvents as ev, i (`${ev.id ?? 'x'}:${i}`)}
            {@const ek = `${ev.id ?? 'x'}:${i}`}
            {@const open = !!expandedEvents[ek]}
            <li class="ev-item">
              <button
                type="button"
                class="ev-row"
                aria-expanded={open}
                onclick={() => (expandedEvents = { ...expandedEvents, [ek]: !open })}
              >
                <span class="ev-id mono">#{ev.id ?? i + 1}</span>
                <span class="ev-type mono">{ev.type}</span>
                <span class="ev-who">{agentLabel(target, ev.agent_id)}</span>
                <span class="ev-sum">{eventSummary(ev)}</span>
                <span class="chev" class:open><Icon name="chevron" size={12} /></span>
              </button>
              {#if open}
                <pre class="ev-json">{JSON.stringify(ev, null, 2)}</pre>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
    </section>

    <section class="sec" aria-label="Diagnostic JSON">
      <div class="sec-hd">
        <button type="button" class="btn sm" onclick={() => (showJson = !showJson)}>
          <Icon name="code" size={13} /> {showJson ? 'Hide diagnostic JSON' : 'Show diagnostic JSON'}
        </button>
        {#if showJson}
          <button type="button" class="btn ghost sm" onclick={copyJson}><Icon name="copy" size={13} /> Copy</button>
        {/if}
      </div>
      {#if showJson}
        <pre class="diag-json">{diagnosticJson}</pre>
      {/if}
    </section>
  {/if}
</div>

<style>
  .ip { padding: 8px 10px 16px; display: grid; gap: 10px; }
  .pad { margin: 8px 4px; }
  .run-pick { display: flex; align-items: center; gap: 8px; }
  :global(.run-sel) { flex: 1; min-width: 0; }

  .sec { border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg); padding: 10px 12px; display: grid; gap: 8px; }
  .sec-hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  h3 { font-size: 13px; font-weight: 600; color: var(--fg); margin: 0; }
  .kv2 { display: grid; grid-template-columns: max-content 1fr; gap: 3px 12px; margin: 0; font-size: 12.5px; }
  .kv2 dt { color: var(--fg-muted); }
  .kv2 dd { margin: 0; color: var(--fg-2); overflow-wrap: anywhere; }
  .mt-s { margin-top: 4px; margin-bottom: 0; }
  .mini-list { margin: 4px 0 0; padding-left: 16px; color: var(--fg-2); }

  .budgets { display: grid; gap: 8px; }
  .b-row { display: grid; gap: 3px; }
  .b-top { display: flex; justify-content: space-between; align-items: baseline; }
  .bar { height: 5px; border-radius: 999px; background: var(--bg-2); overflow: hidden; }
  .fill { height: 100%; background: var(--accent); border-radius: 999px; transition: width var(--fast) var(--ease); }
  .fill.warn { background: var(--warn); }
  .fill.bad { background: var(--danger); }

  .ev-controls { display: grid; gap: 6px; }
  .pills { display: flex; flex-wrap: wrap; gap: 4px; }
  .pill { all: unset; box-sizing: border-box; height: 22px; padding: 0 8px; border-radius: 999px; font-size: 11.5px; color: var(--fg-2); background: var(--bg-2); cursor: pointer; }
  .pill:hover { color: var(--fg); background: var(--hover); }
  .pill.on { background: var(--selected); color: var(--fg); font-weight: 600; }
  .pill:focus-visible { outline: 2px solid var(--accent); }
  .ev-q { min-height: 28px; font-size: 12.5px; padding: 2px 8px; }

  .ev-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; max-height: 360px; overflow-y: auto; overscroll-behavior: contain; }
  .ev-item { flex: none; border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; }
  .ev-row {
    all: unset; box-sizing: border-box; width: 100%; display: flex; align-items: center; gap: 6px; padding: 5px 8px;
    font-size: 12px; cursor: pointer; background: var(--bg-2);
  }
  .ev-row:hover { background: var(--hover); }
  .ev-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .ev-id { color: var(--fg-muted); font-size: 11px; flex: none; }
  .ev-type { font-size: 11.5px; font-weight: 600; color: var(--fg); flex: none; }
  .ev-who { color: var(--fg-muted); flex: none; max-width: 96px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ev-sum { flex: 1; min-width: 0; color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .chev { color: var(--fg-muted); display: inline-flex; transition: transform var(--fast) var(--ease); }
  .chev.open { transform: rotate(90deg); }
  .ev-json, .diag-json {
    margin: 0; padding: 8px 10px; font: 11.5px/1.45 var(--mono); background: var(--bg); color: var(--fg-2);
    overflow: auto; max-height: 260px; border-top: 1px solid var(--border); white-space: pre-wrap; word-break: break-word;
  }
  .diag-json { border: 1px solid var(--border); border-radius: var(--radius-sm); max-height: 320px; }
</style>
