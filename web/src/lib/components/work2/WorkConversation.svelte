<script lang="ts">
  // One Work conversation: the 768 px column (what the person asked, the run that worked on it, the answer with its
  // citations), the composer under it, and the panel beside it. Everything is loaded from and confirmed by the server; a
  // message shows as sending until the server has it.
  import { onDestroy, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import UserText from '$lib/components/UserText.svelte';
  import { plainTitle } from '$lib/mdfix';
  import { artifactName } from '$lib/work2/sidebar.ts';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import RunBlock from './RunBlock.svelte';
  import WorkComposer from './WorkComposer.svelte';
  import ComposerControls from './ComposerControls.svelte';
  import { follow, type Follow } from '$lib/work2/follow';
  import RightPanel from './RightPanel.svelte';
  import AgentChat from './AgentChat.svelte';
  import { ConvView } from '$lib/work2/conv.svelte';
  import { answerSpeed, emptyRun, isDone, leadId, savedArtifacts, type RunFold } from '$lib/work2/fold';
  import { backToConversation, loadPanel, openAgent, panel, resetView, savePanel, showTab, takeAsked } from '$lib/work2/panel.svelte';
  import { take } from '$lib/work2/handoff';
  import { w2 } from '$lib/work2/store.svelte';
  import { gate } from '$lib/work2/gate.svelte';
  import { permissionState } from '$lib/work2/setting';
  import { site } from '$lib/work2/format';
  import { toast } from '$lib/toast.svelte';
  import type { Delivery, Message } from '$lib/work2/types';

  let { cid }: { cid: string } = $props();
  const view = new ConvView();
  onDestroy(() => view.close());

  $effect(() => {
    const id = cid;
    untrack(async () => {
      loadPanel(); panel.run = null; panel.agent = null; panel.file = null; panel.artifact = null; panel.source = null; panel.artifactRun = null;
      fol?.stick();   // a conversation opens at its bottom, and stays there while it loads
      const asked = takeAsked(id);
      await view.open(id);
      if (asked && view.phase === 'ready') openAgent(asked.run, asked.agent);
      const h = take(id);
      if (h && view.phase === 'ready') { const ok = await view.send(h.text, h.kind, h.files); if (!ok) composer?.setText(h.text); }
    });
  });

  const conv = $derived(view.conv);
  const profile = $derived(w2.profiles.find((p) => p.id === conv?.profile_id) ?? null);
  const project = $derived(conv?.project_id ? w2.projects.find((p) => p.id === conv.project_id) ?? null : null);
  const owner = $derived(conv?.project_id ? { project: conv.project_id } : { conversation: cid });
  const permission = $derived(permissionState({ limit: !!gate.status, conversation: !!conv, own: conv?.permission_mode, profile: !!profile, projectId: conv?.project_id, project: !!project,
    loading: !w2.profilesLoaded || w2.treeLoading || view.phase === 'idle' || view.phase === 'loading' }));
  const ownerLabel = $derived(project ? `Project workspace: ${plainTitle(project.name)}` : 'Workspace of this conversation');

  // ---- the column: user message, its run, its answer; messages sent while a run worked go inside that run --------------
  // a queued message stays with the run it was sent to (the server files it there) until the next run starts with it; the
  // run's stream says which messages were queued. If that run was stopped, the queued message never started.
  type Row = { kind: 'user'; m: Message; queued: boolean; dropped?: boolean } | { kind: 'run'; rid: string; steering: Message[] } | { kind: 'answer'; m: Message; rid: string | null };
  const rows = $derived.by<Row[]>(() => {
    const out: Row[] = [], seenRun = new Set<string>(), steering = new Map<string, Message[]>(), answers = new Map<string, Message>(), queuedOf = new Map<string, Message[]>();
    for (const m of view.messages) {
      if (m.role === 'assistant' && m.run_id) answers.set(m.run_id, m);
      else if (m.role === 'user' && m.run_id) {
        if (!seenRun.has(m.run_id)) { seenRun.add(m.run_id); continue; }
        const into = view.runs[m.run_id]?.queued.includes(m.id) ? queuedOf : steering;
        into.set(m.run_id, [...(into.get(m.run_id) ?? []), m]);
      }
    }
    seenRun.clear();
    for (const m of view.messages) {
      if (m.role === 'user') {
        if (m.run_id && seenRun.has(m.run_id)) continue;
        out.push({ kind: 'user', m, queued: !m.run_id });
        if (m.run_id) {
          seenRun.add(m.run_id);
          out.push({ kind: 'run', rid: m.run_id, steering: steering.get(m.run_id) ?? [] });
          const a = answers.get(m.run_id) ?? view.runs[m.run_id]?.final ?? null;
          if (a) out.push({ kind: 'answer', m: a, rid: m.run_id });
          const f = view.runs[m.run_id];
          for (const q of queuedOf.get(m.run_id) ?? []) out.push({ kind: 'user', m: q, queued: true, dropped: !!f && isDone(f) });
        }
      } else if (m.role === 'assistant' && (!m.run_id || !seenRun.has(m.run_id))) {
        if (m.run_id && !seenRun.has(m.run_id)) { seenRun.add(m.run_id); out.push({ kind: 'run', rid: m.run_id, steering: steering.get(m.run_id) ?? [] }); }
        out.push({ kind: 'answer', m, rid: m.run_id ?? null });
      }
    }
    // a run the page follows that no loaded message names yet (it was just started)
    if (view.current && !seenRun.has(view.current)) {
      out.push({ kind: 'run', rid: view.current, steering: [] });
      const fin = view.runs[view.current]?.final;
      if (fin) out.push({ kind: 'answer', m: fin, rid: view.current });
    }
    return out;
  });
  // older runs: their snapshot (status, tree, counters) is loaded when they first appear
  $effect(() => { for (const r of rows) if (r.kind === 'run' && !view.runs[r.rid]) untrack(() => view.loadRun(r.rid)); });
  const runOf = (rid: string): RunFold => view.runs[rid] ?? emptyRun(rid);
  // the saved artifacts a run shows: the count its snapshot carries (one query per list, no replay), or the ones its live events brought
  const artifactsOf = (rid: string | null): number => (rid ? savedArtifacts(view.runs[rid]) : 0);
  // the panel lists that run's artifacts: its snapshot is loaded first if the chat has not loaded it yet (no event stream is opened)
  async function openArtifacts(rid: string | null) {
    if (!rid) return;
    if (!view.runs[rid]) await view.loadRun(rid);
    showTab('artifacts', { run: rid, artifact: null });
  }
  const allRuns = $derived(Object.values(view.runs));
  // ---- an agent's chat in the main column: panel.agent is an agent of the run (the orchestrator stands for the conversation) ----
  const chatRun = $derived<RunFold | null>(panel.agent ? ((panel.run ? view.runs[panel.run] : view.current ? view.runs[view.current] : undefined) ?? null) : null);
  const chatAgent = $derived(chatRun && panel.agent && chatRun.agents[panel.agent]?.parent_agent_id ? chatRun.agents[panel.agent] : null);
  // a run the chat shows that is not loaded yet is loaded; a finished one is replayed so its steps read with the panel closed
  $effect(() => { const rid = panel.run; if (panel.agent && rid && !view.runs[rid]) untrack(() => { void view.loadRun(rid); }); });
  $effect(() => { const r = chatRun; if (chatAgent && r && isDone(r) && !r.lastId) untrack(() => view.replay(r.run.id)); });
  const shownRun = $derived((panel.run && view.runs[panel.run]) || (view.current && view.runs[view.current]) || allRuns[allRuns.length - 1] || null);

  // ---- clock for running timers (only while something runs) ---------------------------------------------------------
  let now = $state(Date.now() / 1000);
  $effect(() => { if (!view.busy) return; now = Date.now() / 1000; const t = setInterval(() => (now = Date.now() / 1000), 1000); return () => clearInterval(t); });

  // ---- scroll: one box for the conversation and an agent's chat, followed by one piece of code (lib/work2/follow.ts): it stays at
  // the bottom while the column grows, and only the reader's own scrolling up stops it. A chat that opens, going back to the
  // conversation, switching conversation and sending a message go to the bottom.
  let scroller: HTMLDivElement | undefined = $state();
  let column: HTMLDivElement | undefined = $state();
  let fol: Follow | null = null;
  $effect(() => {
    if (!scroller || !column) return;
    const f = follow(scroller, column);
    fol = f;
    return () => { f.destroy(); if (fol === f) fol = null; };
  });
  let viewKey = '';
  $effect(() => {
    const key = chatAgent && chatRun ? `${chatRun.run.id}:${chatAgent.id}` : '';
    untrack(() => { if (key !== viewKey) { viewKey = key; fol?.stick(); } });
  });

  // ---- citations: [n] opens the Sources tab at source n (the link still opens the page with a modifier key) -------------------
  function onClick(e: MouseEvent) {
    const a = (e.target as HTMLElement).closest?.('a.cite') as HTMLAnchorElement | null;
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
    const host = a.closest<HTMLElement>('[data-answer-run]');
    const n = Number(a.textContent);
    if (!host || !Number.isFinite(n)) return;
    e.preventDefault();
    showTab('sources', { source: n, run: host.dataset.answerRun || null });
  }
  const cites = (m: Message) => (m.citations ?? []).filter((c) => c.url).map((c) => ({ n: c.n, url: c.url!, title: c.title, site: site(c.url!) }));

  // ---- composer -----------------------------------------------------------------------------------------------------
  let composer: WorkComposer | undefined = $state();
  let stopping = $state(false);
  async function send(text: string, kind: Delivery, files: { file: File; to: 'conversation' | 'knowledge' }[]) {
    fol?.stick();
    backToConversation();   // a message goes to the orchestrator, and the conversation shows again
    const ok = await view.send(text, kind, files);
    if (!ok) { const p = view.pending.find((x) => x.text === text.trim() && x.state === 'failed'); if (p) view.dismiss(p.client_msg_id); toast(p?.error ?? view.actionError ?? 'Not sent', 'bad'); }
    return ok;
  }
  async function stop() { stopping = true; await view.stop(); stopping = false; }
  $effect(() => { if (!view.busy) stopping = false; });
  const liveModel = $derived.by(() => { const f = view.live; const l = f ? leadId(f) : null; return l ? f!.agents[l].model_label ?? '' : ''; });
  const filesKey = $derived(allRuns.reduce((n, r) => n + Object.keys(r.tools).length + r.artifacts.length, 0));
  // opening the panel shows its list, whatever view it was last on
  function togglePanel() { if (!panel.open) resetView(); panel.open = !panel.open; savePanel(); }
</script>

<div class="wk">
  <div class="main">
    <div class="bar">
      {#if project}<a class="proj" href={`/work/p/${project.id}`} title="Project settings"><Icon name="folder" size={14} /><span>{plainTitle(project.name)}</span></a>{/if}
      <span class="grow"></span>
      {#if view.conn === 'retrying'}<span class="tiny muted" role="status">Reconnecting to the run…</span>{/if}
      {#if allRuns.length}<button class="btn ghost sm" onclick={() => { panel.thinking = !panel.thinking; savePanel(); }} title={panel.thinking ? 'Hide the agents\' thinking in the conversation and in their chats' : 'Show the agents\' thinking in the conversation and in their chats'} data-testid="thinking-toggle">{panel.thinking ? 'Hide thinking' : 'Show thinking'}</button>{/if}
      <button class="btn ghost icon sm" aria-pressed={panel.open} onclick={togglePanel} aria-label={panel.open ? 'Close the panel' : 'Open the panel'} title={panel.open ? 'Close the panel' : 'Agents, files, terminal, browser, artifacts and sources'} data-testid="panel-toggle"><Icon name="panel" size={16} /></button>
    </div>
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div class="scroll" class:agent={!!(chatAgent && chatRun)} bind:this={scroller} onclick={onClick}>
      <div class="column" bind:this={column}>
        {#if view.phase === 'loading'}<p class="small muted st" role="status">Opening the conversation…</p>
        {:else if view.phase === 'missing'}<div class="st"><h2>This conversation does not exist</h2><p class="muted">It may have been deleted. <a href="/work">Start a new one</a>.</p></div>
        {:else if view.phase === 'error'}<div class="notice bad st" role="alert"><div>{view.error} <button class="linkish" onclick={() => view.open(cid)}>Try again</button></div></div>
        {:else}
          {#if chatAgent && chatRun}<AgentChat {view} f={chatRun} a={chatAgent} {now} />{:else}
          {#each rows as r (r.kind === 'run' ? `r${r.rid}` : `${r.kind}${r.m.id}`)}
            {#if r.kind === 'user'}
              <div class="you">
                <div class="bubble"><UserText text={r.m.content} /></div>
                <CopyAndSpeed text={r.m.content} label="Copy message" />
                {#if r.m.attachments?.length}<ul class="att">{#each r.m.attachments as a, i (i)}<li><Icon name="file" size={13} />{a.title}</li>{/each}</ul>{/if}
                {#if r.dropped}<span class="tiny muted">Not started: the run it was queued behind was stopped</span>
                {:else if r.queued}<span class="tiny muted">Queued: starts when the current run ends</span>{/if}
              </div>
            {:else if r.kind === 'run'}
              <RunBlock {view} f={runOf(r.rid)} {now} steering={r.steering} reading={() => !!fol && !fol.following} />
            {:else}
              <div class="answer" data-answer-run={r.rid ?? ''}>
                <Markdown text={r.m.content} cites={cites(r.m)} />
                {#if r.m.attachments?.length}<ul class="att">{#each r.m.attachments as a, i (i)}<li><Icon name="file" size={13} />{#if a.artifact_id}<button class="linkish" onclick={() => showTab('artifacts', { artifact: a.artifact_id, run: r.rid })}>{artifactName(a.title, a.workspace_path)}</button>{:else}{artifactName(a.title, a.workspace_path)}{/if}</li>{/each}</ul>{/if}
                <div class="acts">
                  <CopyAndSpeed text={r.m.content} tps={r.rid ? answerSpeed(view.runs[r.rid], r.m) : null} label="Copy answer" />
                  {#if cites(r.m).length}<button class="btn ghost sm" onclick={() => showTab('sources', { run: r.rid, source: null })}><Icon name="link" size={13} /> Sources</button>{/if}
                  {#if artifactsOf(r.rid) > 0}<button class="btn ghost sm" onclick={() => openArtifacts(r.rid)} data-testid="run-artifacts"><Icon name="file" size={13} /> Artifacts</button>{/if}
                </div>
              </div>
            {/if}
          {/each}
          {#each view.pending as p (p.client_msg_id)}
            <div class="you pending">
              <div class="bubble"><UserText text={p.text} /></div>
              <CopyAndSpeed text={p.text} label="Copy message" />
              <span class="tiny muted" role="status">{p.state === 'sending' ? (p.files ? 'Uploading and sending…' : 'Sending…') : p.error}</span>
            </div>
          {/each}
          {#if view.phase === 'ready' && !rows.length && !view.pending.length}<p class="small muted st">Nothing here yet. Describe the work below.</p>{/if}
          {/if}
        {/if}
        {#if view.actionError}<div class="notice bad small" role="alert"><div>{view.actionError}</div><button class="btn ghost icon sm" aria-label="Dismiss" onclick={() => (view.actionError = '')}><Icon name="x" size={14} /></button></div>{/if}
      </div>
    </div>
    <div class="dock">
      <WorkComposer bind:this={composer} busy={view.busy} {stopping} disabled={view.phase !== 'ready'} why={view.phase === 'ready' ? '' : 'Loading the conversation'}
        knowledgeLabel={project ? `${plainTitle(project.name)} knowledge` : 'profile knowledge'} onsend={send} onstop={stop}>
        {#snippet controls()}
          <ComposerControls {profile} {project} mode={conv?.permission_mode ?? null} overrides={conv?.model_overrides ?? null} {liveModel} {permission}
            workspace={project ? plainTitle(project.name) : 'this conversation'} onmode={(m) => view.update({ permission_mode: m })} onmodels={(next) => view.update({ model_overrides: next })} />
        {/snippet}
      </WorkComposer>
    </div>
  </div>
  {#if panel.open && conv}
    <RightPanel {view} f={shownRun} runs={allRuns} {owner} {ownerLabel} projectId={conv.project_id ?? null} {now} {filesKey} />
  {/if}
</div>

<style>
  .wk { flex: 1; min-height: 0; display: flex; min-width: 0; }
  /* Markdown tables in answers, steps and the panel: columns as wide as their longest word, wide tables scroll sideways */
  .wk :global(.prose table) { display: block; max-width: 100%; overflow-x: auto; overscroll-behavior-x: contain; }
  .wk :global(.prose th), .wk :global(.prose td) { overflow-wrap: break-word; }
  .main { flex: 1; min-width: 0; display: flex; flex-direction: column; min-height: 0; }
  @media (min-width: 900px) { .main { min-width: 320px; } }
  .bar { display: flex; align-items: center; gap: 8px; height: 36px; padding: 0 10px; flex: none; }
  .proj { display: inline-flex; align-items: center; gap: 6px; height: 28px; padding: 0 8px; border-radius: var(--radius-sm); color: var(--fg-2); text-decoration: none; font-size: 13px; min-width: 0; }
  .proj span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .proj:hover { background: var(--hover); color: var(--fg); }
  /* position: the sr-only text of the status marks is positioned to this box, so it cannot grow the page; contain: a wheel at either end stops here */
  .scroll { flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; position: relative; overscroll-behavior: contain; }
  /* what the keyboard reaches in an agent's chat is not left under its top bar */
  .scroll.agent { scroll-padding-top: 84px; }
  /* one column exactly as wide as the box: an unbreakable child must wrap or scroll inside itself, not widen the column */
  .column { max-width: var(--msg-w); margin: 0 auto; padding: 8px 20px 24px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; min-width: 0; box-sizing: border-box; width: 100%; }
  .column > * { min-width: 0; }
  .st { margin: 48px 0; text-align: center; }
  .you { display: grid; justify-items: end; gap: 4px; margin: 12px 0 10px; }
  .bubble { white-space: pre-wrap; overflow-wrap: anywhere; background: var(--user-msg-bg); border-radius: calc(var(--radius) * 1.6); padding: 8px 14px; max-width: min(85%, 62ch); font-size: 15px; line-height: 1.5; }
  .pending .bubble { opacity: 0.7; }
  .att { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 13px; color: var(--fg-2); }
  .att li { display: inline-flex; align-items: center; gap: 4px; }
  .answer { margin: 2px 0 12px; font-size: 15px; min-width: 0; overflow-wrap: anywhere; }
  /* long code scrolls inside its own box; text and tables never widen the column */
  .wk :global(.prose pre) { max-width: 100%; overflow-x: auto; }
  .wk :global(.prose code) { overflow-wrap: anywhere; }
  .answer :global(a.cite) { cursor: pointer; }
  .acts { display: flex; gap: 2px; margin-top: 4px; opacity: 0.85; }
  .dock { flex: none; padding: 0 20px 14px; }
  .dock :global(.wc) { max-width: var(--msg-w); margin: 0 auto; }
  @media (max-width: 899px) { .column { padding: 4px 14px 16px; } .dock { padding: 0 10px 10px; } }
</style>
