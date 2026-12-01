<script lang="ts">
  // Resizable, collapsible Work sidebar with three switchable primary views:
  // 1. Artifacts (all generated deliverables with direct preview, open and download)
  // 2. Files (genuine workspace file explorer with search, icons, sizes, upload, file/ZIP download, context menus, provenance)
  // 3. Agents (primary orchestrator + subagents with task, model, live activity, duration, status and stop controls)
  // Contextual views (Sources, Terminal, Browser) open from citations or command links with a clean Back button.
  import { onMount, tick, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import FilesPanel from './FilesPanel.svelte';
  import TerminalPanel from './TerminalPanel.svelte';
  import BrowserPanel from './BrowserPanel.svelte';
  import ArtifactsPanel from './ArtifactsPanel.svelte';
  import AgentsPanel from './AgentsPanel.svelte';
  import SourcesPanel from './SourcesPanel.svelte';
  import {
    PANEL_MAX, PANEL_MIN, PRIMARY_TABS, VIEW_TITLE, backOne, clampWidth, closePanel, isPrimaryTab,
    panel, resetView, savePanel, selectPrimaryTab, showTab, type PrimaryTab
  } from '$lib/work2/panel.svelte';
  import { activeAgents, type RunFold } from '$lib/work2/fold';
  import type { ConvView } from '$lib/work2/conv.svelte';
  import type { WsOwner } from '$lib/work2/client';
  import type { ArtifactRec, SourceRec } from '$lib/work2/types';

  let { view, f, runs, owner, ownerLabel, projectId, now, filesKey = 0 }:
    { view: ConvView; f: RunFold | null; runs: RunFold[]; owner: WsOwner; ownerLabel: string; projectId: string | null; now: number; filesKey?: number } = $props();

  const artifacts = $derived.by<ArtifactRec[]>(() => {
    const seen = new Set<string>(), out: ArtifactRec[] = [];
    for (const r of runs) for (const a of r.artifacts) if (!seen.has(a.id)) { seen.add(a.id); out.push(a); }
    return out.reverse();
  });
  const limitRun = $derived(panel.artifactRun && runs.some((r) => r.run.id === panel.artifactRun) ? panel.artifactRun : null);
  const shownArtifacts = $derived.by<ArtifactRec[]>(() => {
    const r = limitRun ? runs.find((x) => x.run.id === limitRun) : undefined;
    return r ? r.artifacts.slice().reverse() : artifacts;
  });
  const chatRun = $derived<RunFold | null>(panel.agent ? ((panel.run ? view.runs[panel.run] : view.current ? view.runs[view.current] : undefined) ?? null) : null);
  const sources = $derived.by<SourceRec[]>(() => {
    if (!f) return [];
    if (f.sources.length) return f.sources;
    const msg = f.final ?? view.messages.find((m) => m.run_id === f.run.id && m.role === 'assistant');
    return (msg?.citations ?? []).filter((c) => c.url).map((c) => ({ id: c.source_id ?? `c${c.n}`, n: c.n, url: c.url!, title: c.title }));
  });

  $effect(() => {
    const run = f;
    if (run && panel.open && !run.lastId && run.run.status) untrack(() => view.replay(run.run.id));
  });

  const defaultTab = (): PrimaryTab => (artifacts.length > 0 ? 'artifacts' : f && f.order.length > 1 ? 'agents' : 'files');
  if (!panel.fromLink) resetView(defaultTab());
  panel.fromLink = false;

  const ownerKey = $derived(JSON.stringify(owner));
  let seenOwner = untrack(() => ownerKey);
  $effect(() => {
    const k = ownerKey;
    if (k !== seenOwner) {
      seenOwner = k;
      memo.clear();
      panel.userPickedTab = false;
      untrack(() => resetView(defaultTab()));
    }
  });

  const activeTab = $derived(panel.tab ?? panel.primary);
  const contextual = $derived(!isPrimaryTab(activeTab));
  const item = $derived(activeTab === 'files' ? panel.file : activeTab === 'artifacts' ? panel.artifact : null);
  const showBack = $derived(contextual || !!item);
  const viewKey = $derived(`${activeTab}|${item ?? ''}`);
  const subTitle = $derived(contextual ? VIEW_TITLE[activeTab] : '');

  const hasBrowser = $derived(runs.some((r) => Object.keys(r.browser).length > 0));
  const agentCount = $derived(f?.order.length ?? 0);
  const runningAgentCount = $derived(f ? activeAgents(f).length : 0);

  let body: HTMLDivElement | undefined = $state();
  const memo = new Map<string, number>();
  function restore(el: HTMLElement, k: string) {
    void tick().then(() => { el.scrollTop = memo.get(k) ?? 0; });
  }
  function focusRow(row: string | null) {
    const el = row ? [...(body?.querySelectorAll<HTMLElement>('[data-row]') ?? [])].find((x) => x.dataset.row === row) : undefined;
    (el ?? body?.querySelector<HTMLElement>('button'))?.focus();
  }
  function back() {
    const row = panel.row;
    backOne();
    void tick().then(() => focusRow(row));
  }

  // ---- resize --------------------------------------------------------------------------------------------------------------
  const maxNow = () => Math.max(PANEL_MIN, Math.min(PANEL_MAX, (typeof innerWidth === 'number' ? innerWidth : 1440) - 520));
  function setW(w: number) { panel.width = Math.min(clampWidth(w), maxNow()); }
  function startResize(e: PointerEvent) {
    const el = e.currentTarget as HTMLElement; el.setPointerCapture(e.pointerId);
    const right = el.parentElement!.getBoundingClientRect().right;
    const move = (ev: PointerEvent) => setW(right - ev.clientX);
    const up = () => { el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); el.removeEventListener('pointercancel', up); savePanel(); };
    el.addEventListener('pointermove', move); el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up);
  }
  function resizeKey(e: KeyboardEvent) {
    const step = e.shiftKey ? 64 : 16;
    if (e.key === 'ArrowLeft') setW(panel.width + step); else if (e.key === 'ArrowRight') setW(panel.width - step);
    else if (e.key === 'Home') setW(PANEL_MAX); else if (e.key === 'End') setW(PANEL_MIN); else return;
    e.preventDefault(); savePanel();
  }

  let aside: HTMLElement | undefined = $state(), toChat: HTMLButtonElement | undefined = $state();
  onMount(() => {
    if (!matchMedia('(max-width: 899px)').matches) return;
    const from = document.activeElement instanceof HTMLElement && document.activeElement !== document.body ? document.activeElement : null;
    if (!from || !aside?.contains(from)) toChat?.focus({ preventScroll: true });
    return () => void tick().then(() => {
      if (document.activeElement && document.activeElement !== document.body) return;
      (from?.isConnected ? from : document.querySelector<HTMLElement>('[data-testid="panel-toggle"]'))?.focus({ preventScroll: true });
    });
  });
  function key(e: KeyboardEvent) { if (e.key === 'Escape' && matchMedia('(max-width: 899px)').matches) { e.stopPropagation(); closePanel(); } }
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<aside class="rp" bind:this={aside} style:--pw="{panel.width}px" aria-label="Work sidebar" data-testid="right-panel" onkeydown={key}>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div class="grip" role="separator" aria-orientation="vertical" aria-label="Resize the panel" aria-valuemin={PANEL_MIN} aria-valuemax={PANEL_MAX} aria-valuenow={panel.width}
    aria-valuetext={`${panel.width} pixels wide`} tabindex="0" onpointerdown={startResize} onkeydown={resizeKey} data-testid="panel-grip"></div>

  <div class="hd">
    <div class="seg" role="tablist" aria-label="Workspace views">
      {#each PRIMARY_TABS as t (t.id)}
        {@const on = (contextual ? panel.primary : activeTab) === t.id && !contextual}
        <button
          type="button"
          role="tab"
          aria-selected={on}
          class="seg-btn"
          class:on
          data-panel-tab={t.id}
          onclick={() => selectPrimaryTab(t.id)}
        >
          <Icon name={t.icon} size={13} />
          <span>{t.label}</span>
          {#if t.id === 'artifacts' && artifacts.length > 0}<span class="cnt">{artifacts.length}</span>{/if}
          {#if t.id === 'agents' && agentCount > 0}
            <span class="cnt" class:live={runningAgentCount > 0}>{agentCount}</span>
          {/if}
        </button>
      {/each}
    </div>
    <span class="gap"></span>
    <button class="btn ghost sm to-chat" bind:this={toChat} onclick={closePanel} data-testid="panel-to-chat">Back to chat</button>
    <button class="btn ghost icon sm close-x" onclick={closePanel} aria-label="Close the panel" title="Collapse sidebar"><Icon name="x" size={16} /></button>
  </div>

  {#if !showBack}
    <div class="ctxbar" aria-label="More views">
      {#if sources.length}<button type="button" class="ctx" data-panel-ctx="sources" onclick={() => showTab('sources')}><Icon name="link" size={12} /> Sources ({sources.length})</button>{/if}
      <button type="button" class="ctx" data-panel-ctx="terminal" onclick={() => showTab('terminal')}><Icon name="terminal" size={12} /> Terminal</button>
      {#if hasBrowser}<button type="button" class="ctx" data-panel-ctx="browser" onclick={() => showTab('browser')}><Icon name="globe" size={12} /> Browser</button>{/if}
    </div>
  {/if}

  {#if showBack}
    <div class="subhd">
      <button class="btn ghost sm back" onclick={back} data-testid="panel-back"><Icon name="chevleft" size={14} /> Back</button>
      {#if subTitle}<h2 class="ttl">{subTitle}</h2>{/if}
    </div>
  {/if}

  {#key viewKey}
    <div class="body" bind:this={body} use:restore={viewKey} onscroll={(e) => memo.set(viewKey, e.currentTarget.scrollTop)} data-testid="panel-body">
      {#if activeTab === 'artifacts'}
        <ArtifactsPanel {artifacts} shown={shownArtifacts} limited={limitRun !== null} />
      {:else if activeTab === 'files'}
        <FilesPanel {owner} label={ownerLabel} refreshKey={filesKey} />
      {:else if activeTab === 'agents'}
        <AgentsPanel {view} {f} {chatRun} {now} />
      {:else if activeTab === 'terminal'}
        <TerminalPanel {owner} {runs} />
      {:else if activeTab === 'browser'}
        <BrowserPanel {f} />
      {:else}
        <SourcesPanel {sources} {projectId} runIds={runs.map((r) => r.run.id)} loading={!!f && !f.lastId && !sources.length && !!f.run.status} />
      {/if}
    </div>
  {/key}
</aside>

<style>
  .rp { position: relative; width: var(--pw); flex: 0 1 auto; display: flex; flex-direction: column; min-height: 0; min-width: 320px; background: var(--bg); border-left: 1px solid var(--border); }
  .grip { position: absolute; left: -3px; top: 0; bottom: 0; width: 6px; cursor: col-resize; z-index: 3; touch-action: none; }
  .grip:hover { background: var(--border-strong); }
  .grip:focus-visible { background: var(--accent); outline: none; }
  .hd { display: flex; align-items: center; gap: 6px; min-height: 44px; padding: 4px 8px; border-bottom: 1px solid var(--border); box-sizing: border-box; flex: none; }
  .seg { display: inline-flex; align-items: center; gap: 2px; padding: 3px; border-radius: var(--radius-sm); background: var(--bg-2); min-width: 0; overflow-x: auto; scrollbar-width: none; }
  .seg::-webkit-scrollbar { display: none; }
  .seg-btn {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 28px;
    padding: 0 9px;
    border-radius: calc(var(--radius-sm) - 2px);
    font-size: 12.5px;
    font-weight: 500;
    color: var(--fg-2);
    cursor: pointer;
    white-space: nowrap;
    transition: background-color var(--fast) var(--ease), color var(--fast) var(--ease);
  }
  .seg-btn:hover { color: var(--fg); }
  .seg-btn.on { background: var(--card-bg); color: var(--fg); font-weight: 600; box-shadow: var(--shadow-sm); }
  .seg-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .cnt {
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    padding: 0 5px;
    line-height: 16px;
    border-radius: 999px;
    background: var(--hover);
    color: var(--fg-muted);
  }
  .seg-btn.on .cnt { background: var(--bg-2); color: var(--fg-2); }
  .cnt.live { background: var(--info-soft); color: var(--info); font-weight: 600; }
  .ctxbar { display: flex; flex-wrap: wrap; gap: 2px 4px; padding: 3px 8px; border-bottom: 1px solid var(--border); flex: none; }
  .ctx { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 4px; height: 24px; padding: 0 7px; border-radius: var(--radius-sm); font-size: 12px; color: var(--fg-muted); cursor: pointer; }
  .ctx:hover { background: var(--hover); color: var(--fg); }
  .ctx:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .subhd { display: flex; align-items: center; gap: 6px; min-height: 36px; padding: 2px 8px; border-bottom: 1px solid var(--border); flex: none; }
  .gap { flex: 1; min-width: 0; }
  .ttl { margin: 0 4px; min-width: 0; font-size: 13px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .to-chat { display: none; }
  .body { position: relative; flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; overscroll-behavior: contain; display: flex; flex-direction: column; }
  .body > :global(*) { flex: none; min-width: 0; }
  @media (max-width: 899px) {
    .rp { position: fixed; inset: 0; z-index: 65; width: auto; border-left: 0; min-width: 0; }
    .grip { display: none; }
    .hd { min-height: 50px; padding-top: env(safe-area-inset-top); gap: 4px; padding-inline: 6px; }
    .seg-btn { padding: 0 7px; gap: 4px; font-size: 12px; }
    .to-chat { display: inline-flex; padding-inline: 8px; }
    .close-x { display: none; }
  }
  @media (pointer: coarse) { .seg-btn { height: 34px; padding: 0 11px; } }
</style>
