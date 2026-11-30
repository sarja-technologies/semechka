<script lang="ts">
  // The panel beside a Work conversation: one list (Agents, Artifacts, Files, Terminal, Browser, Sources) and one full view at a
  // time, with a single Back. Drag its left edge (or use the arrow keys on it) to resize; the width and open state are remembered
  // per person in this browser. Below 900 px it is a full-screen sheet. Closing it only hides it.
  import { onMount, tick, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import SidebarList from './SidebarList.svelte';
  import FilesPanel from './FilesPanel.svelte';
  import TerminalPanel from './TerminalPanel.svelte';
  import BrowserPanel from './BrowserPanel.svelte';
  import ArtifactsPanel from './ArtifactsPanel.svelte';
  import SourcesPanel from './SourcesPanel.svelte';
  import { PANEL_MAX, PANEL_MIN, VIEW_TITLE, backOne, clampWidth, closePanel, panel, resetView, savePanel } from '$lib/work2/panel.svelte';
  import type { RunFold } from '$lib/work2/fold';
  import type { ConvView } from '$lib/work2/conv.svelte';
  import type { WsOwner } from '$lib/work2/client';
  import type { ArtifactRec, SourceRec } from '$lib/work2/types';

  let { view, f, runs, owner, ownerLabel, projectId, now, filesKey = 0 }:
    { view: ConvView; f: RunFold | null; runs: RunFold[]; owner: WsOwner; ownerLabel: string; projectId: string | null; now: number; filesKey?: number } = $props();

  // every artifact of the chat, newest first: the list and any opened artifact always find it
  const artifacts = $derived.by<ArtifactRec[]>(() => {
    const seen = new Set<string>(), out: ArtifactRec[] = [];
    for (const r of runs) for (const a of r.artifacts) if (!seen.has(a.id)) { seen.add(a.id); out.push(a); }
    return out.reverse();
  });
  // the Artifacts view can be limited to one run (an answer's Files link). A limit counts only while that run is one of this
  // chat's runs: a limit left from another chat is ignored, so it can never hide this chat's artifacts
  const limitRun = $derived(panel.artifactRun && runs.some((r) => r.run.id === panel.artifactRun) ? panel.artifactRun : null);
  const shownArtifacts = $derived.by<ArtifactRec[]>(() => {
    const r = limitRun ? runs.find((x) => x.run.id === limitRun) : undefined;
    return r ? r.artifacts.slice().reverse() : artifacts;
  });
  // the chat's run whose agent chat is open in the main column (the same run and agent WorkConversation shows)
  const chatRun = $derived<RunFold | null>(panel.agent ? ((panel.run ? view.runs[panel.run] : view.current ? view.runs[view.current] : undefined) ?? null) : null);
  // the sources of the run in view; a finished run that was not replayed falls back to its answer's citations
  const sources = $derived.by<SourceRec[]>(() => {
    if (!f) return [];
    if (f.sources.length) return f.sources;
    const msg = f.final ?? view.messages.find((m) => m.run_id === f.run.id && m.role === 'assistant');
    return (msg?.citations ?? []).filter((c) => c.url).map((c) => ({ id: c.source_id ?? `c${c.n}`, n: c.n, url: c.url!, title: c.title }));
  });

  // the list shows what the runs did, so a finished run's events are loaded once, when the panel is open
  $effect(() => {
    const run = f;
    if (run && panel.open && !run.lastId && run.run.status) untrack(() => view.replay(run.run.id));
  });

  // a freshly opened panel shows its list, unless a link (a citation, a file, "N agents") chose a view on purpose
  if (!panel.fromLink) resetView();
  panel.fromLink = false;
  // a chat switch leaves no item of the previous chat open
  const ownerKey = $derived(JSON.stringify(owner));
  let seenOwner = untrack(() => ownerKey);
  $effect(() => {
    const k = ownerKey;
    if (k !== seenOwner) { seenOwner = k; memo.clear(); untrack(resetView); }
  });

  // ---- the one scrolling box, and where each view left it ------------------------------------------------------------------
  const full = $derived(panel.tab && panel.tab !== 'agents' ? panel.tab : null);
  const item = $derived(full === 'files' ? panel.file : full === 'artifacts' ? panel.artifact : null);
  const viewKey = $derived(full ? `${full}|${item ?? ''}` : 'list');
  const title = $derived(full ? VIEW_TITLE[full] : '');
  let body: HTMLDivElement | undefined = $state();
  const memo = new Map<string, number>();
  // a view is restored at the position it was left at; the Agents section is brought into view
  function restore(el: HTMLElement, k: string) {
    void tick().then(() => {
      const agents = k === 'list' && panel.tab === 'agents' ? el.querySelector<HTMLElement>('[data-section="agents"]') : null;
      el.scrollTop = agents ? agents.offsetTop : (memo.get(k) ?? 0);
    });
  }
  $effect(() => {
    if (panel.tab !== 'agents') return;
    untrack(() => { void tick().then(() => { const a = body?.querySelector<HTMLElement>('[data-section="agents"]'); if (body && a) body.scrollTop = a.offsetTop; }); });
  });
  // Back returns the focus to the row the view was opened from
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
  const maxNow = () => Math.max(PANEL_MIN, Math.min(PANEL_MAX, (typeof innerWidth === 'number' ? innerWidth : 1440) - 580));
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
  // below 900 px the panel covers the page: it takes the focus when it opens, so Escape and Tab work in it, and gives it back
  // when it closes (unless something else has the focus by then)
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
<aside class="rp" bind:this={aside} style:--pw="{panel.width}px" aria-label="Work details" data-testid="right-panel" onkeydown={key}>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div class="grip" role="separator" aria-orientation="vertical" aria-label="Resize the panel" aria-valuemin={PANEL_MIN} aria-valuemax={PANEL_MAX} aria-valuenow={panel.width}
    aria-valuetext={`${panel.width} pixels wide`} tabindex="0" onpointerdown={startResize} onkeydown={resizeKey} data-testid="panel-grip"></div>
  <div class="hd">
    {#if full}
      <button class="btn ghost sm back" onclick={back} data-testid="panel-back"><Icon name="chevleft" size={14} /> Back</button>
      <h2 class="ttl">{title}</h2>
    {/if}
    <span class="gap"></span>
    <button class="btn ghost sm to-chat" bind:this={toChat} onclick={closePanel} data-testid="panel-to-chat">Back to chat</button>
    <button class="btn ghost icon sm close-x" onclick={closePanel} aria-label="Close the panel" title="Close the panel (the work goes on)"><Icon name="x" size={16} /></button>
  </div>
  {#key viewKey}
    <div class="body" bind:this={body} use:restore={viewKey} onscroll={(e) => memo.set(viewKey, e.currentTarget.scrollTop)} data-testid="panel-body">
      {#if !full}<SidebarList {f} {runs} {owner} {artifacts} {sources} {filesKey} {chatRun} />
      {:else if full === 'files'}<FilesPanel {owner} label={ownerLabel} refreshKey={filesKey} />
      {:else if full === 'terminal'}<TerminalPanel {owner} {runs} />
      {:else if full === 'browser'}<BrowserPanel {f} />
      {:else if full === 'artifacts'}<ArtifactsPanel {artifacts} shown={shownArtifacts} limited={limitRun !== null} />
      {:else}<SourcesPanel {sources} {projectId} runIds={runs.map((r) => r.run.id)} loading={!!f && !f.lastId && !sources.length && !!f.run.status} />{/if}
    </div>
  {/key}
</aside>

<style>
  .rp { position: relative; width: var(--pw); flex: 0 1 auto; display: flex; flex-direction: column; min-height: 0; min-width: 320px; background: var(--bg); border-left: 1px solid var(--border); }
  .grip { position: absolute; left: -3px; top: 0; bottom: 0; width: 6px; cursor: col-resize; z-index: 3; touch-action: none; }
  .grip:hover { background: var(--border-strong); }
  .grip:focus-visible { background: var(--accent); outline: none; }
  .hd { display: flex; align-items: center; gap: 4px; height: 40px; padding: 0 6px; border-bottom: 1px solid var(--border); box-sizing: border-box; flex: none; }
  .gap { flex: 1; min-width: 0; }
  .ttl { margin: 0 4px; min-width: 0; max-width: 100%; font-size: 13px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .to-chat { display: none; }
  .body { position: relative; flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; overscroll-behavior: contain; display: flex; flex-direction: column; }
  .body > :global(*) { flex: none; min-width: 0; }
  @media (max-width: 899px) {
    .rp { position: fixed; inset: 0; z-index: 65; width: auto; border-left: 0; min-width: 0; }
    .grip { display: none; }
    .hd { height: 48px; padding-top: env(safe-area-inset-top); }
    .to-chat { display: inline-flex; }
    .close-x { display: none; }
  }
</style>
