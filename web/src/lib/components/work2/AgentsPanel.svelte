<script lang="ts">
  // Agents sidebar view: displays the primary orchestrator and all associated subagents with geometric AgentIcon,
  // task, model, live activity, duration, concise status badge (Queued / Working / Done / Failed / Cancelled),
  // completion/failure summary, and subagent termination controls with inline confirmation.
  import Icon from '$lib/components/Icon.svelte';
  import AgentIcon from './AgentIcon.svelte';
  import { agentActivityLabel } from '$lib/work2/activity';
  import { agentActive, agentName, isDone, leadId, roleLabel, tree, type AgentView, type RunFold, type Tree } from '$lib/work2/fold';
  import { duration, elapsed, plainWords } from '$lib/work2/format';
  import { modelLabel } from '$lib/work2/store.svelte';
  import { backToConversation, closePanel, openAgent, panel } from '$lib/work2/panel.svelte';
  import { openedAgent } from '$lib/work2/sidebar.ts';
  import type { ConvView } from '$lib/work2/conv.svelte';

  let { view, f = null, chatRun = null, now = Date.now() / 1000 }:
    { view?: ConvView; f: RunFold | null; chatRun?: RunFold | null; now?: number } = $props();

  const sel = $derived(f ? openedAgent(f.run.id, chatRun, panel.agent) : null);
  const t = $derived(f ? tree(f) : []);
  const lead = $derived(f ? leadId(f) : null);
  let stoppingIds = $state<Record<string, boolean>>({});
  let confirmId = $state<string | null>(null);

  type ConciseBadge = { word: 'Queued' | 'Working' | 'Done' | 'Failed' | 'Cancelled'; tone: 'idle' | 'run' | 'ok' | 'bad'; icon: string };
  function statusBadge(a: AgentView): ConciseBadge {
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
  }

  function pick(a: AgentView) {
    if (!f) return;
    if (!a.parent_agent_id) {
      backToConversation();
    } else {
      openAgent(f.run.id, a.id);
    }
    if (matchMedia('(max-width: 899px)').matches) closePanel();
  }

  async function terminateSubagent(ev: MouseEvent, id: string) {
    ev.stopPropagation();
    if (!view || stoppingIds[id]) return;
    confirmId = null;
    stoppingIds = { ...stoppingIds, [id]: true };
    try { await view.cancelAgent(id); } finally { stoppingIds = { ...stoppingIds, [id]: false }; }
  }

  function displayName(a: AgentView): string {
    return a.name?.trim() || agentName(a);
  }

  function taskOf(a: AgentView): string {
    if (!a.parent_agent_id) return plainWords(f?.run.title || a.title || 'Primary conversation orchestrator');
    return plainWords(a.title || roleLabel(a.role));
  }

  function outcomeOf(a: AgentView): { kind: 'ok' | 'bad' | ''; text: string } {
    if (a.error) return { kind: 'bad', text: plainWords(a.error).slice(0, 140) };
    if (!agentActive(a) && a.result_summary) return { kind: 'ok', text: plainWords(a.result_summary.split('\n')[0]).slice(0, 140) };
    return { kind: '', text: '' };
  }
</script>

{#snippet rows(list: Tree, depth: number)}
  {#each list as { a, kids } (a.id)}
    {@const ms = a.used_wall_ms ?? elapsed(a.started_at, agentActive(a) && f && !isDone(f) ? null : a.finished_at, now)}
    {@const mdl = modelLabel(a.model_id, a.model_label)}
    {@const act = f ? agentActivityLabel(f, a) : ''}
    {@const out = outcomeOf(a)}
    {@const isPrimary = !a.parent_agent_id || a.id === lead}
    {@const badge = statusBadge(a)}
    {@const nm = displayName(a)}
    <li role="treeitem" aria-selected={sel === a.id} aria-expanded={kids.length ? true : undefined}>
      <div class="card" class:on={sel === a.id} class:sub={!isPrimary} style:--d={depth}>
        <button type="button" class="card-main" onclick={() => pick(a)} data-agent={a.id}>
          <div class="top">
            <AgentIcon agentId={a.id} iconKey={a.icon_key} size={15} />
            <span class="name" title={nm}>{nm}</span>
            <span class="role-pill">{isPrimary ? 'Primary' : roleLabel(a.role)}</span>
            <span class="grow"></span>
            {#if ms != null}<span class="dur">{duration(ms)}</span>{/if}
            <span class="st-badge {badge.tone}">
              {#if badge.icon === 'dot'}<span class="dot" aria-hidden="true"></span>
              {:else if badge.icon === 'ring'}<span class="ring" aria-hidden="true"></span>
              {:else}<Icon name={badge.icon} size={12} />{/if}
              <span>{badge.word}</span>
            </span>
          </div>
          {#if taskOf(a).toLowerCase() !== nm.toLowerCase()}
            <div class="task" title={taskOf(a)}>{taskOf(a)}</div>
          {/if}
          <div class="meta">
            {#if mdl}<span class="mdl" title={mdl}><Icon name="cpu" size={11} /> {mdl}</span>{/if}
            {#if act}<span class="act" title={act}>{act}</span>{/if}
          </div>
          {#if out.text}
            <div class="out" class:bad={out.kind === 'bad'}>{out.text}</div>
          {/if}
        </button>
        {#if !isPrimary && view && f && !isDone(f) && agentActive(a)}
          <div class="foot">
            {#if confirmId === a.id}
              <span class="tiny muted mr-a">Stop subagent?</span>
              <button type="button" class="btn ghost sm foot-btn" onclick={(ev) => { ev.stopPropagation(); confirmId = null; }}>Keep</button>
              <button
                type="button"
                class="btn danger solid sm foot-btn"
                disabled={!!stoppingIds[a.id] || a.status === 'cancelling'}
                onclick={(ev) => terminateSubagent(ev, a.id)}
              >
                {a.status === 'cancelling' || stoppingIds[a.id] ? 'Stopping…' : 'Confirm stop'}
              </button>
            {:else}
              <button
                type="button"
                class="btn ghost sm stop-sub"
                disabled={!!stoppingIds[a.id] || a.status === 'cancelling'}
                onclick={(ev) => { ev.stopPropagation(); confirmId = a.id; }}
                aria-label={`Terminate ${nm}`}
              >
                <Icon name="stop" size={12} /> {a.status === 'cancelling' || stoppingIds[a.id] ? 'Stopping…' : 'Terminate'}
              </button>
            {/if}
          </div>
        {/if}
      </div>
      {#if kids.length}<ul role="group">{@render rows(kids, depth + 1)}</ul>{/if}
    </li>
  {/each}
{/snippet}

<section class="ap" data-section="agents" aria-label="Agents">
  {#if !f || !t.length}
    <p class="small muted pad">When an execution runs, the primary orchestrator and any spawned subagents appear here with their live status, model, duration and controls.</p>
  {:else}
    <ul class="tree" role="tree" aria-label="Agents of this run">{@render rows(t, 0)}</ul>
  {/if}
</section>

<style>
  .ap { padding: 8px; display: flex; flex-direction: column; gap: 6px; }
  .pad { margin: 6px 4px; }
  ul { list-style: none; margin: 0; padding: 0; }
  .tree { display: grid; gap: 6px; }
  .tree ul { margin-top: 6px; display: grid; gap: 6px; }
  .card {
    margin-left: calc(var(--d, 0) * 14px);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--card-bg);
    overflow: hidden;
    transition: border-color var(--fast) var(--ease), background-color var(--fast) var(--ease);
  }
  .card:hover { border-color: var(--border-strong); }
  .card.on { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 6%, var(--card-bg)); }
  .card-main {
    all: unset;
    box-sizing: border-box;
    display: grid;
    gap: 4px;
    width: 100%;
    padding: 8px 10px;
    cursor: pointer;
    min-width: 0;
  }
  .card-main:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .top { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .name { font-size: 13.5px; font-weight: 600; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .role-pill { font-size: 11px; color: var(--fg-muted); background: var(--bg-2); padding: 1px 6px; border-radius: 999px; flex: none; }
  .grow { flex: 1; }
  .dur { font-size: 12px; color: var(--fg-muted); font-variant-numeric: tabular-nums; flex: none; }

  .st-badge {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px; border-radius: 999px;
    font-size: 11.5px; font-weight: 500; line-height: 1.2; flex: none; background: var(--bg-2); color: var(--fg-muted);
  }
  .st-badge.run { background: var(--info-soft); color: var(--info); }
  .st-badge.ok { background: var(--success-soft); color: var(--success); }
  .st-badge.bad { background: var(--danger-soft); color: var(--danger); }
  .dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; flex: none; }
  .ring { width: 7px; height: 7px; border-radius: 50%; border: 1.5px solid currentColor; flex: none; box-sizing: border-box; }
  @media (prefers-reduced-motion: no-preference) { .st-badge.run .dot { animation: pulse 1.1s ease-in-out infinite; } @keyframes pulse { 50% { opacity: 0.3; } } }

  .task { font-size: 12.5px; color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; font-size: 12px; color: var(--fg-muted); min-width: 0; }
  .mdl { display: inline-flex; align-items: center; gap: 4px; color: var(--fg-2); font-variant-numeric: tabular-nums; }
  .act { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; flex: 1; }
  .out { font-size: 12px; color: var(--fg-muted); border-top: 1px solid var(--border); padding-top: 4px; margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .out.bad { color: var(--danger); }
  .foot { display: flex; align-items: center; justify-content: flex-end; gap: 6px; padding: 4px 8px; border-top: 1px solid var(--border); background: var(--bg-2); }
  .mr-a { margin-right: auto; }
  .foot-btn { min-height: 24px; padding: 0 8px; font-size: 12px; }
  .stop-sub { min-height: 24px; padding: 0 8px; font-size: 12px; color: var(--danger); }
</style>
