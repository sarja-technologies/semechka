<script lang="ts">
  // The panel beside a Work conversation. Tabs that have something to show for this conversation are listed; the others stay
  // one click away under "More". Drag its left edge (or use the arrow keys on it) to resize; the width, open state and tab are
  // remembered per person in this browser. Below 900 px it is a full-screen sheet. Closing it only hides it.
  import { untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import AgentsPanel from './AgentsPanel.svelte';
  import FilesPanel from './FilesPanel.svelte';
  import TerminalPanel from './TerminalPanel.svelte';
  import BrowserPanel from './BrowserPanel.svelte';
  import ArtifactsPanel from './ArtifactsPanel.svelte';
  import SourcesPanel from './SourcesPanel.svelte';
  import { PANEL_MAX, PANEL_MIN, TABS, clampWidth, closePanel, panel, savePanel, showTab, type Tab } from '$lib/work2/panel.svelte';
  import { execsFor } from '$lib/work2/term.svelte';
  import type { RunFold } from '$lib/work2/fold';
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
  // the sources of the run in view; a finished run that was not replayed falls back to its answer's citations
  const sources = $derived.by<SourceRec[]>(() => {
    if (!f) return [];
    if (f.sources.length) return f.sources;
    const msg = f.final ?? view.messages.find((m) => m.run_id === f.run.id && m.role === 'assistant');
    return (msg?.citations ?? []).filter((c) => c.url).map((c) => ({ id: c.source_id ?? `c${c.n}`, n: c.n, url: c.url!, title: c.title }));
  });
  const EXEC = /^(exec|shell|bash|run|run_command|run_python|terminal|command)$/i;
  const has: Record<Tab, boolean> = $derived({
    agents: !!f?.order.length,
    files: true,
    terminal: runs.some((r) => Object.values(r.tools).some((t) => EXEC.test(t.tool))) || execsFor(owner).length > 0,
    browser: runs.some((r) => Object.keys(r.browser).length > 0),
    artifacts: artifacts.length > 0,
    sources: sources.length > 0
  });
  // Tabs with something to show, as many as fit the header at their real measured width; the open tab always stays in the
  // row, and everything else (empty tabs, and relevant ones that do not fit) is one click away under More.
  const relevant = $derived(TABS.filter((t) => has[t.id] || t.id === panel.tab));
  const PRIORITY: Tab[] = ['agents', 'sources', 'artifacts', 'files', 'terminal', 'browser'];
  let hdW = $state(0), moreW = $state(0);
  let tabW = $state<Record<string, number>>({});
  const shown = $derived.by(() => {
    if (!hdW) return relevant;
    const w = (id: Tab) => (tabW[id] || 90) + 1;
    const room = hdW - 12 - 32 - 4; // padding, close button, gap
    const all = relevant.reduce((n, t) => n + w(t.id), 0);
    if (all + (relevant.length < TABS.length ? moreW + 10 : 0) <= room) return relevant;
    const keep = new Set<Tab>([panel.tab]);
    let used = w(panel.tab);
    for (const id of PRIORITY) {
      if (keep.has(id) || !relevant.some((t) => t.id === id)) continue;
      if (used + w(id) > room - moreW - 10) break;
      keep.add(id); used += w(id);
    }
    return relevant.filter((t) => keep.has(t.id));
  });
  const more = $derived(TABS.filter((t) => !shown.includes(t)));
  let moreOpen = $state(false);

  // replay a finished run the first time a tab needs its events (steps, sources, artifacts, browser)
  $effect(() => {
    const run = f, t = panel.tab;
    if (run && panel.open && !run.lastId && run.run.status && ['sources', 'artifacts', 'browser', 'terminal', 'agents'].includes(t)) untrack(() => view.replay(run.run.id));
  });

  // ---- resize --------------------------------------------------------------------------------------------------------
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
  function tabKey(e: KeyboardEvent) {
    const i = shown.findIndex((t) => t.id === panel.tab);
    const go = (j: number) => { e.preventDefault(); const t = shown[(j + shown.length) % shown.length]; showTab(t.id); document.getElementById(`wk-tab-${t.id}`)?.focus(); };
    if (e.key === 'ArrowRight') go(i + 1); else if (e.key === 'ArrowLeft') go(i - 1); else if (e.key === 'Home') go(0); else if (e.key === 'End') go(shown.length - 1);
  }
  function key(e: KeyboardEvent) { if (e.key === 'Escape' && matchMedia('(max-width: 899px)').matches) { e.stopPropagation(); closePanel(); } }
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<aside class="rp" style:--pw="{panel.width}px" aria-label="Work details" data-testid="right-panel" onkeydown={key}>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div class="grip" role="separator" aria-orientation="vertical" aria-label="Resize the panel" aria-valuemin={PANEL_MIN} aria-valuemax={PANEL_MAX} aria-valuenow={panel.width}
    aria-valuetext={`${panel.width} pixels wide`} tabindex="0" onpointerdown={startResize} onkeydown={resizeKey} data-testid="panel-grip"></div>
  <div class="measure" aria-hidden="true">
    {#each TABS as t (t.id)}<span class="tabm" bind:clientWidth={tabW[t.id]}><Icon name={t.icon} size={14} /><span>{t.label}</span></span>{/each}
    <span class="tabm" bind:clientWidth={moreW}>More<Icon name="chevdown" size={13} /></span>
  </div>
  <div class="hd" bind:clientWidth={hdW}>
    <div class="tabs" role="tablist" aria-label="Panels" tabindex="-1" onkeydown={tabKey}>
      {#each shown as t (t.id)}
        <button role="tab" id={`wk-tab-${t.id}`} aria-selected={panel.tab === t.id} aria-controls="wk-tabpanel" tabindex={panel.tab === t.id ? 0 : -1} onclick={() => showTab(t.id)}>
          <Icon name={t.icon} size={14} /><span>{t.label}</span></button>
      {/each}
    </div>
    {#if more.length}
      <span class="mw">
        <button class="btn ghost sm" aria-haspopup="menu" aria-expanded={moreOpen} onclick={() => (moreOpen = !moreOpen)}>More<Icon name="chevdown" size={13} /></button>
        {#if moreOpen}
          <div class="mscrim" role="presentation" onclick={() => (moreOpen = false)}></div>
          <div class="menu" role="menu" tabindex="-1" onkeydown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); moreOpen = false; } }}>
            {#each more as t (t.id)}<button role="menuitem" onclick={() => { moreOpen = false; showTab(t.id); }}><Icon name={t.icon} size={14} />{t.label}</button>{/each}
          </div>
        {/if}
      </span>
    {/if}
    <button class="btn ghost icon sm" onclick={closePanel} aria-label="Close the panel" title="Close the panel (the work goes on)"><Icon name="x" size={16} /></button>
  </div>
  <div class="body" id="wk-tabpanel" role="tabpanel" aria-labelledby={`wk-tab-${panel.tab}`}>
    {#if panel.tab === 'agents'}<AgentsPanel {f} />
    {:else if panel.tab === 'files'}<FilesPanel {owner} label={ownerLabel} refreshKey={filesKey} />
    {:else if panel.tab === 'terminal'}<TerminalPanel {owner} {runs} />
    {:else if panel.tab === 'browser'}<BrowserPanel {f} />
    {:else if panel.tab === 'artifacts'}<ArtifactsPanel {artifacts} />
    {:else}<SourcesPanel {sources} {projectId} runIds={runs.map((r) => r.run.id)} loading={!!f && !f.lastId && !sources.length && !!f.run.status} />{/if}
  </div>
</aside>

<style>
  .rp { position: relative; width: var(--pw); flex: 0 1 auto; display: flex; flex-direction: column; min-height: 0; min-width: 320px; background: var(--bg); border-left: 1px solid var(--border); }
  .grip { position: absolute; left: -3px; top: 0; bottom: 0; width: 6px; cursor: col-resize; z-index: 3; touch-action: none; }
  .grip:hover { background: var(--border-strong); }
  .grip:focus-visible { background: var(--accent); outline: none; }
  .hd { display: flex; align-items: center; gap: 2px; height: 40px; padding: 0 6px; border-bottom: 1px solid var(--border); box-sizing: border-box; flex: none; }
  .tabs { display: flex; gap: 1px; flex: 1; min-width: 0; overflow-x: auto; scrollbar-width: none; overscroll-behavior-x: contain; }
  .tabs::-webkit-scrollbar { display: none; }
  .tabs button { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 8px; border-radius: var(--radius-sm); font-size: 13px; color: var(--fg-muted); cursor: pointer; white-space: nowrap; flex: none; }
  .measure { position: absolute; left: 0; top: 0; height: 0; overflow: hidden; visibility: hidden; pointer-events: none; display: flex; }
  .tabm { display: inline-flex; align-items: center; gap: 5px; padding: 0 8px; font-size: 13px; font-weight: 500; white-space: nowrap; flex: none; }
  .tabs button:hover { color: var(--fg); background: var(--hover); }
  .tabs button[aria-selected='true'] { color: var(--fg); background: var(--selected); font-weight: 500; }
  .tabs button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .mw { position: relative; display: inline-flex; flex: none; }
  .mscrim { position: fixed; inset: 0; z-index: 70; }
  .menu { position: absolute; right: 0; top: calc(100% + 4px); z-index: 71; min-width: 180px; padding: 4px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); display: grid; }
  .menu button { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; min-height: 32px; padding: 0 10px; border-radius: var(--radius-sm); font-size: 14px; cursor: pointer; }
  .menu button:hover, .menu button:focus-visible { background: var(--hover); outline: none; }
  .body { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  @media (max-width: 899px) {
    .rp { position: fixed; inset: 0; z-index: 65; width: auto; border-left: 0; min-width: 0; }
    .grip { display: none; }
    .hd { height: 48px; padding-top: env(safe-area-inset-top); }
  }
</style>
