<script lang="ts">
  // One Work conversation: clean 768 px conversation column, collapsible activity groups, well-formatted Markdown + KaTeX answers,
  // inline deliverable cards, tri-mode Stop controls in the composer, and the three-view Work sidebar beside it.
  import { onDestroy, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import UserText from '$lib/components/UserText.svelte';
  import { plainTitle } from '$lib/mdfix';
  import { artifactName } from '$lib/work2/sidebar.ts';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import RunBlock from './RunBlock.svelte';
  import ArtifactInlineCard from './ArtifactInlineCard.svelte';
  import WorkComposer from './WorkComposer.svelte';
  import ComposerControls from './ComposerControls.svelte';
  import { follow, type Follow } from '$lib/work2/follow';
  import RightPanel from './RightPanel.svelte';
  import { ConvView } from '$lib/work2/conv.svelte';
  import { answerSpeed, emptyRun, isDone, leadId, savedArtifacts, stripThink, type RunFold } from '$lib/work2/fold';
  import { backToConversation, loadPanel, openAgent, panel, resetView, savePanel, selectPrimaryTab, showTab, takeAsked } from '$lib/work2/panel.svelte';
  import { take } from '$lib/work2/handoff';
  import { w2 } from '$lib/work2/store.svelte';
  import { gate } from '$lib/work2/gate.svelte';
  import { permissionState } from '$lib/work2/setting';
  import { site } from '$lib/work2/format';
  import { toast } from '$lib/toast.svelte';
  import type { ArtifactRec, CancelMode, Delivery, Message } from '$lib/work2/types';

  let { cid, highlightMsgId = null }: { cid: string; highlightMsgId?: string | null } = $props();
  const view = new ConvView();
  onDestroy(() => view.close());

  $effect(() => {
    const id = cid;
    untrack(async () => {
      loadPanel(); panel.run = null; panel.agent = null; panel.file = null; panel.artifact = null; panel.source = null; panel.artifactRun = null;
      fol?.stick();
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
    if (view.current && !seenRun.has(view.current)) {
      out.push({ kind: 'run', rid: view.current, steering: [] });
      const fin = view.runs[view.current]?.final;
      if (fin) out.push({ kind: 'answer', m: fin, rid: view.current });
    }
    return out;
  });

  $effect(() => { for (const r of rows) if (r.kind === 'run' && !view.runs[r.rid]) untrack(() => view.loadRun(r.rid)); });
  const runOf = (rid: string): RunFold => view.runs[rid] ?? emptyRun(rid);
  const artifactsOf = (rid: string | null): number => (rid ? savedArtifacts(view.runs[rid]) : 0);
  const runArtifactList = (rid: string | null): ArtifactRec[] => (rid ? (view.runs[rid]?.artifacts ?? []) : []);
  const unrenderedArtifactList = (rid: string | null): ArtifactRec[] => {
    if (!rid) return [];
    const f = view.runs[rid];
    const arts = f?.artifacts ?? [];
    if (!f?.timeline.length) return arts;
    const shown = new Set(f.timeline.filter((it) => it.k === 'artifact').map((it) => it.artifact.id));
    return arts.filter((a) => !shown.has(a.id));
  };

  async function openArtifacts(rid: string | null, artifactId: string | null = null, deep = false) {
    if (rid && !view.runs[rid]) await view.loadRun(rid);
    showTab('artifacts', { run: rid, artifact: artifactId, ...(deep ? { deep: true } : {}) });
  }

  function promptForRun(rid: string | null): Message | null {
    if (!rid) return null;
    return view.messages.find((m) => m.role === 'user' && m.run_id === rid) ?? null;
  }

  async function regenerate(rid: string) {
    if (view.busy || view.cancelling) return;
    const prompt = promptForRun(rid);
    if (!prompt?.content.trim()) return;
    fol?.stick();
    backToConversation();
    await view.send(prompt.content, 'message', []);
  }

  const allRuns = $derived(Object.values(view.runs));
  const totalArtifacts = $derived(allRuns.reduce((n, r) => n + r.artifacts.length, 0));
  const shownRun = $derived((panel.run && view.runs[panel.run]) || (view.current && view.runs[view.current]) || allRuns[allRuns.length - 1] || null);

  let now = $state(Date.now() / 1000);
  $effect(() => {
    if (!view.busy && !view.cancelling) return;
    now = Date.now() / 1000;
    const t = setInterval(() => (now = Date.now() / 1000), 1000);
    return () => clearInterval(t);
  });

  let scroller: HTMLDivElement | undefined = $state();
  let column: HTMLDivElement | undefined = $state();
  let fol: Follow | null = null;
  $effect(() => {
    if (!scroller || !column) return;
    const f = follow(scroller, column);
    fol = f;
    return () => { f.destroy(); if (fol === f) fol = null; };
  });

  let flashMsgId = $state<string | null>(null);
  let lastScrolledMsg = '';
  $effect(() => {
    const targetId = highlightMsgId;
    const ready = view.phase === 'ready';
    const msgCount = rows.length;
    if (!targetId || !ready || !scroller || msgCount === 0) return;
    if (lastScrolledMsg === `${cid}:${targetId}`) return;
    const els = scroller.querySelectorAll<HTMLElement>('[data-msg]');
    let el: HTMLElement | null = null;
    for (const node of els) {
      if (node.getAttribute('data-msg') === targetId) { el = node; break; }
    }
    if (!el) return;
    lastScrolledMsg = `${cid}:${targetId}`;
    const reduced = typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    el.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'center' });
    flashMsgId = targetId;
    const timer = setTimeout(() => { if (flashMsgId === targetId) flashMsgId = null; }, 3200);
    return () => clearTimeout(timer);
  });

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

  let composer: WorkComposer | undefined = $state();
  let stopping = $state(false);
  async function send(text: string, kind: Delivery, files: { file: File; to: 'conversation' | 'knowledge' }[]) {
    fol?.stick();
    backToConversation();
    const ok = await view.send(text, kind, files);
    if (!ok) { const p = view.pending.find((x) => x.state === 'failed'); if (p) view.dismiss(p.client_msg_id); toast(p?.error ?? view.actionError ?? 'Not sent', 'bad'); }
    return ok;
  }
  async function stop(mode: CancelMode = 'normal') {
    stopping = true;
    await view.stop(mode);
    stopping = false;
  }
  $effect(() => { if (!view.busy && !view.cancelling) stopping = false; });
  const liveModel = $derived.by(() => { const f = view.live; const l = f ? leadId(f) : null; return l ? f!.agents[l].model_label ?? '' : ''; });
  const filesKey = $derived(allRuns.reduce((n, r) => n + Object.keys(r.tools).length + r.artifacts.length + r.wsRev, 0));

  function togglePanel() {
    if (!panel.open) resetView(totalArtifacts > 0 ? 'artifacts' : 'files');
    panel.open = !panel.open;
    savePanel();
  }
</script>

<div class="wk">
  <div class="main">
    <div class="bar">
      {#if project}<a class="proj" href={`/work/p/${project.id}`} title="Project settings"><Icon name="folder" size={14} /><span>{plainTitle(project.name)}</span></a>{/if}
      <span class="grow"></span>
      {#if view.conn === 'retrying'}<span class="tiny muted" role="status">Reconnecting to run…</span>{/if}
      <div class="quick-views">
        {#if totalArtifacts > 0}
          <button class="btn ghost sm" aria-pressed={panel.open && panel.tab === 'artifacts'} onclick={() => selectPrimaryTab('artifacts')}>
            <Icon name="file" size={14} /> Artifacts ({totalArtifacts})
          </button>
        {/if}
        <button class="btn ghost sm" aria-pressed={panel.open && panel.tab === 'files'} onclick={() => selectPrimaryTab('files')}>
          <Icon name="folder" size={14} /> Files
        </button>
      </div>
      <button class="btn ghost icon sm" aria-pressed={panel.open} onclick={togglePanel} aria-label={panel.open ? 'Close the panel' : 'Open the panel'} title={panel.open ? 'Collapse Work sidebar' : 'Open Work sidebar (Artifacts, Files, Agents)'} data-testid="panel-toggle">
        <Icon name="panel" size={16} />
      </button>
    </div>

    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div class="scroll" bind:this={scroller} onclick={onClick}>
      <div class="column" bind:this={column}>
        {#if view.phase === 'loading'}<p class="small muted st" role="status">Opening the conversation…</p>
        {:else if view.phase === 'missing'}<div class="st"><h2>This conversation does not exist</h2><p class="muted">It may have been deleted. <a href="/work">Start a new one</a>.</p></div>
        {:else if view.phase === 'error'}<div class="notice bad st" role="alert"><div>{view.error} <button class="linkish" onclick={() => view.open(cid)}>Try again</button></div></div>
        {:else}
            {#each rows as r (r.kind === 'run' ? `r${r.rid}` : `${r.kind}${r.m.id}`)}
              {#if r.kind === 'user'}
                <div class="you" class:highlighted={flashMsgId === r.m.id} data-msg={r.m.id}>
                  <div class="bubble"><UserText text={r.m.content} /></div>
                  <CopyAndSpeed text={r.m.content} label="Copy message" />
                  {#if r.m.attachments?.length}
                    <ul class="att">
                      {#each r.m.attachments as a, i (i)}
                        <li>
                          <Icon name="file" size={13} />
                          {#if a.workspace_path}
                            <button class="linkish" onclick={() => showTab('files', { file: a.workspace_path })}>{a.title}</button>
                          {:else}
                            {a.title}
                          {/if}
                        </li>
                      {/each}
                    </ul>
                  {/if}
                  {#if r.dropped}<span class="tiny muted">Not started: the run it was queued behind was stopped</span>
                  {:else if r.queued}<span class="tiny muted">Queued: starts when the current run ends</span>{/if}
                </div>
              {:else if r.kind === 'run'}
                <RunBlock {view} f={runOf(r.rid)} {now} steering={r.steering} onpreview={(id) => openArtifacts(r.rid, id, true)} />
              {:else}
                {@const cleanText = stripThink(r.m.content)}
                {@const runArts = unrenderedArtifactList(r.rid)}
                {@const allArts = runArtifactList(r.rid)}
                <div class="answer" class:highlighted={flashMsgId === r.m.id} data-msg={r.m.id} data-answer-run={r.rid ?? ''}>
                  <Markdown text={cleanText} cites={cites(r.m)} />
                  {#if runArts.length}
                    <div class="deliverables" aria-label="Generated deliverables">
                      {#each runArts as art (art.id)}
                        <ArtifactInlineCard a={art} onpreview={(id) => openArtifacts(r.rid, id, true)} />
                      {/each}
                    </div>
                  {:else if r.m.attachments?.length && !allArts.length}
                    <ul class="att">
                      {#each r.m.attachments as a, i (i)}
                        <li><Icon name="file" size={13} />{#if a.artifact_id}<button class="linkish" onclick={() => openArtifacts(r.rid, a.artifact_id!, true)}>{artifactName(a.title, a.workspace_path)}</button>{:else}{artifactName(a.title, a.workspace_path)}{/if}</li>
                      {/each}
                    </ul>
                  {/if}
                  <div class="acts">
                    <CopyAndSpeed text={cleanText} tps={r.rid ? answerSpeed(view.runs[r.rid], r.m) : null} label="Copy answer" />
                    {#if r.rid && promptForRun(r.rid) && !view.busy && !view.cancelling}
                      <button type="button" class="btn ghost icon sm" title="Regenerate response" aria-label="Regenerate response" onclick={() => regenerate(r.rid!)}>
                        <Icon name="refresh" size={14} />
                      </button>
                    {/if}
                    {#if cites(r.m).length}<button class="btn ghost sm" onclick={() => showTab('sources', { run: r.rid, source: null })}><Icon name="link" size={13} /> Sources ({cites(r.m).length})</button>{/if}
                    {#if artifactsOf(r.rid) > 0}<button class="btn ghost sm" onclick={() => openArtifacts(r.rid)} data-testid="run-artifacts"><Icon name="file" size={13} /> Artifacts ({artifactsOf(r.rid)})</button>{/if}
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
        {#if view.actionError}<div class="notice bad small" role="alert"><div>{view.actionError}</div><button class="btn ghost icon sm" aria-label="Dismiss" onclick={() => (view.actionError = '')}><Icon name="x" size={14} /></button></div>{/if}
      </div>
    </div>

    <div class="dock">
      <WorkComposer
        bind:this={composer}
        busy={view.busy}
        cancelling={view.cancelling}
        cancelMode={view.cancelMode}
        {stopping}
        disabled={view.phase !== 'ready'}
        why={view.phase === 'ready' ? '' : 'Loading the conversation'}
        draftKey={cid}
        knowledgeLabel={project ? `${plainTitle(project.name)} knowledge` : 'profile knowledge'}
        onsend={send}
        onstop={stop}
      >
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
  .wk :global(.prose table) { display: block; max-width: 100%; overflow-x: auto; overscroll-behavior-x: contain; }
  .wk :global(.prose th), .wk :global(.prose td) { overflow-wrap: break-word; }
  .main { flex: 1; min-width: 0; display: flex; flex-direction: column; min-height: 0; }
  @media (min-width: 900px) { .main { min-width: 320px; } }
  .bar { display: flex; align-items: center; gap: 6px; height: 38px; padding: 0 10px; flex: none; border-bottom: 1px solid color-mix(in srgb, var(--border) 60%, transparent); }
  .quick-views { display: inline-flex; align-items: center; gap: 2px; }
  .proj { display: inline-flex; align-items: center; gap: 6px; height: 28px; padding: 0 8px; border-radius: var(--radius-sm); color: var(--fg-2); text-decoration: none; font-size: 13px; min-width: 0; }
  .proj span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .proj:hover { background: var(--hover); color: var(--fg); }
  .scroll { flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; position: relative; overscroll-behavior: contain; }
  .column { max-width: var(--msg-w); margin: 0 auto; padding: 12px 20px 24px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; min-width: 0; box-sizing: border-box; width: 100%; }
  .column > * { min-width: 0; }
  .st { margin: 48px 0; text-align: center; }
  .you { display: grid; justify-items: end; gap: 4px; margin: 14px 0 10px; }
  .highlighted { outline: 2px solid var(--accent); outline-offset: 6px; border-radius: var(--radius); background: color-mix(in srgb, var(--accent) 8%, transparent); }
  .bubble { white-space: pre-wrap; overflow-wrap: anywhere; background: var(--user-msg-bg); border-radius: calc(var(--radius) * 1.6); padding: 9px 15px; max-width: min(85%, 62ch); font-size: 15px; line-height: 1.5; }
  .pending .bubble { opacity: 0.7; }
  .att { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 13px; color: var(--fg-2); }
  .att li { display: inline-flex; align-items: center; gap: 4px; }
  .answer { margin: 2px 0 16px; font-size: 15px; min-width: 0; overflow-wrap: anywhere; }
  .deliverables { margin: 12px 0 6px; display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 8px; }
  .wk :global(.prose pre) { max-width: 100%; overflow-x: auto; }
  .wk :global(.prose code) { overflow-wrap: anywhere; }
  .answer :global(a.cite) { cursor: pointer; }
  .acts { display: flex; flex-wrap: wrap; gap: 2px; margin-top: 6px; opacity: 0.88; }
  .dock { flex: none; padding: 0 20px 14px; }
  .dock :global(.wc) { max-width: var(--msg-w); margin: 0 auto; }
  @media (max-width: 899px) { .column { padding: 6px 14px 16px; } .dock { padding: 0 10px 10px; } .quick-views { display: none; } }
</style>
