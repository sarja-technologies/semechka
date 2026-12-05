<script lang="ts">
  // Floating contextual Right Panel for Work conversations:
  // - Default 'overview': compact ChatGPT Work-style surface (Outputs, Sources, Subagents, contextual Workspace Strip)
  // - Expands smoothly via `panel.wide` when viewing/editing an artifact, inspecting execution, or viewing a subagent
  // - Preserves drag-resize, deep-linking, scroll memory, and mobile drawer behavior.
  import { onMount, tick, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import MediaAssetPicker from '$lib/components/media/MediaAssetPicker.svelte';
  import { contentUrl, type Asset } from '$lib/media/assets';
  import AgentChat from './AgentChat.svelte';
  import AgentIcon from './AgentIcon.svelte';
  import ArtifactsPanel from './ArtifactsPanel.svelte';
  import AgentsPanel from './AgentsPanel.svelte';
  import BrowserPanel from './BrowserPanel.svelte';
  import CreateOutputModal from './CreateOutputModal.svelte';
  import FilesPanel from './FilesPanel.svelte';
  import InspectorPanel from './InspectorPanel.svelte';
  import SourcesPanel from './SourcesPanel.svelte';
  import TerminalPanel from './TerminalPanel.svelte';
  import * as W from '$lib/work2/client';
  import {
    PANEL_MAX, PANEL_MIN, VIEW_TITLE, backOne, backToConversation, clampWidth, closePanel, isPrimaryTab,
    openAgent, panel, resetView, savePanel, selectPrimaryTab, showTab, type PrimaryTab
  } from '$lib/work2/panel.svelte';
  import { agentName, isDone, leadId, type AgentView, type RunFold } from '$lib/work2/fold';
  import { bytes, fileIcon, site } from '$lib/work2/format';
  import { artifactName, kindLabel } from '$lib/work2/sidebar.ts';
  import { w2 } from '$lib/work2/store.svelte';
  import { toast } from '$lib/toast.svelte';
  import type { ConvView } from '$lib/work2/conv.svelte';
  import type { ArtifactRec, FileEntry, KnowledgeRec, SourceRec } from '$lib/work2/types';

  let {
    view,
    f,
    runs,
    owner,
    ownerLabel,
    projectId,
    now,
    filesKey = 0
  }: {
    view: ConvView;
    f: RunFold | null;
    runs: RunFold[];
    owner: W.WsOwner;
    ownerLabel: string;
    projectId: string | null;
    now: number;
    filesKey?: number;
  } = $props();

  // ---- conversation & run artifacts merged + kept live across create/rename/edit/delete ----
  let convArtifacts = $state<ArtifactRec[]>([]);
  let artifactOverrides = $state<Record<string, ArtifactRec>>({});
  let deletedIds = $state<Record<string, boolean>>({});
  let localFilesBump = $state(0);

  $effect(() => {
    const cid = view.cid;
    void filesKey;
    void localFilesBump;
    if (!cid) { convArtifacts = []; return; }
    W.conversationArtifacts(cid)
      .then((list) => {
        if (view.cid === cid && Array.isArray(list)) convArtifacts = list as ArtifactRec[];
      })
      .catch(() => { /* fallback to run-folded artifacts */ });
  });

  const artifacts = $derived.by<ArtifactRec[]>(() => {
    const byId = new Map<string, ArtifactRec>();
    for (const r of runs) {
      for (const a of r.artifacts) {
        if (!deletedIds[a.id]) byId.set(a.id, a);
      }
    }
    for (const a of convArtifacts) {
      if (deletedIds[a.id]) continue;
      const prev = byId.get(a.id);
      byId.set(a.id, prev ? { ...prev, ...a } : a);
    }
    for (const [id, ov] of Object.entries(artifactOverrides)) {
      if (deletedIds[id]) continue;
      const prev = byId.get(id);
      byId.set(id, prev ? { ...prev, ...ov } : ov);
    }
    return [...byId.values()].sort((a, b) => (b.updated_at ?? b.created_at ?? 0) - (a.updated_at ?? a.created_at ?? 0));
  });

  const limitRun = $derived(panel.artifactRun && runs.some((r) => r.run.id === panel.artifactRun) ? panel.artifactRun : null);
  const shownArtifacts = $derived.by<ArtifactRec[]>(() => {
    const r = limitRun ? runs.find((x) => x.run.id === limitRun) : undefined;
    if (!r) return artifacts;
    return r.artifacts
      .filter((a) => !deletedIds[a.id])
      .map((a) => ({ ...a, ...(artifactOverrides[a.id] ?? {}) }))
      .reverse();
  });

  const chatRun = $derived<RunFold | null>(
    panel.agent ? ((panel.run ? view.runs[panel.run] : view.current ? view.runs[view.current] : undefined) ?? null) : null
  );
  const chatAgent = $derived(chatRun && panel.agent && chatRun.agents[panel.agent]?.parent_agent_id ? chatRun.agents[panel.agent] : null);
  $effect(() => { const rid = panel.run; if (panel.agent && rid && !view.runs[rid]) untrack(() => { void view.loadRun(rid); }); });
  $effect(() => { const r = chatRun; if (chatAgent && r && isDone(r) && !r.lastId) untrack(() => view.replay(r.run.id)); });

  // ---- sources: web search, attached files, workspace docs & knowledge ----
  const sources = $derived.by<SourceRec[]>(() => {
    const target = f;
    if (!target) return [];
    if (target.sources.length) return target.sources;
    const msg = target.final ?? view.messages.find((m) => m.run_id === target.run.id && m.role === 'assistant');
    return (msg?.citations ?? []).filter((c) => c.url).map((c) => ({
      id: c.source_id ?? `c${c.n}`,
      n: c.n,
      url: c.url!,
      title: c.title,
      domain: site(c.url!),
      kind: 'web'
    }));
  });

  const webSources = $derived(
    sources.filter((s) => !s.kind || s.kind === 'web' || s.kind === 'pdf' || s.kind === 'academic' || s.kind === 'browser')
  );

  type AttachedItem = { key: string; title: string; workspace_path?: string; artifact_id?: string; source_id?: string };
  const attachedFiles = $derived.by<AttachedItem[]>(() => {
    const seen = new Set<string>(), out: AttachedItem[] = [];
    for (const m of view.messages) {
      for (const att of m.attachments ?? []) {
        const key = att.workspace_path || att.artifact_id || att.source_id || att.title;
        if (!key || seen.has(key)) continue;
        seen.add(key);
        out.push({ key, ...att });
      }
    }
    return out;
  });

  let knowledgeItems = $state<KnowledgeRec[]>([]);
  let workspaceDocs = $state<FileEntry[]>([]);
  const knowledgeOwner = $derived<{ project: string } | { profile: string } | null>(
    projectId ? { project: projectId } : view.conv?.profile_id ? { profile: view.conv.profile_id } : null
  );

  $effect(() => {
    const ko = knowledgeOwner;
    const ow = owner;
    void filesKey;
    void localFilesBump;
    if (ko) {
      W.knowledge(ko).then((l) => { knowledgeItems = l; }).catch(() => { knowledgeItems = []; });
    } else {
      knowledgeItems = [];
    }
    W.wsTree(ow).then((entries) => {
      workspaceDocs = entries.filter((e) => e.kind === 'file');
    }).catch(() => { workspaceDocs = []; });
  });

  const workspaceKnowledgeCount = $derived(knowledgeItems.length + workspaceDocs.length);
  const hasAnySources = $derived(webSources.length > 0 || attachedFiles.length > 0 || workspaceKnowledgeCount > 0);

  // ---- subagents of active / latest run ----
  const lead = $derived(f ? leadId(f) : null);
  const subagents = $derived.by<AgentView[]>(() => {
    if (!f) return [];
    return f.order
      .map((id) => f.agents[id])
      .filter((a): a is AgentView => !!a && !!a.parent_agent_id && a.id !== lead);
  });

  function subagentStatusWord(a: AgentView): 'Queued' | 'Working' | 'Done' | 'Failed' | 'Cancelled' {
    const ui = (a.ui_status ?? '').toLowerCase();
    if (ui === 'queued') return 'Queued';
    if (ui === 'working') return 'Working';
    if (ui === 'done') return 'Done';
    if (ui === 'failed') return 'Failed';
    if (ui === 'cancelled') return 'Cancelled';
    const st = (a.status ?? '').toLowerCase();
    if (st === 'queued' || st === 'pending' || st === 'ready') return 'Queued';
    if (st === 'succeeded' || st === 'partial_success') return 'Done';
    if (st === 'failed') return 'Failed';
    if (st === 'cancelled') return 'Cancelled';
    return 'Working';
  }

  $effect(() => {
    const run = f;
    if (run && panel.open && !run.lastId && run.run.status) untrack(() => view.replay(run.run.id));
  });

  const defaultTab = (): PrimaryTab => 'overview';
  if (!panel.fromLink && !panel.artifact && !panel.source && !panel.file && !panel.agent && !panel.userPickedTab) {
    resetView(defaultTab());
  }
  panel.fromLink = false;

  const ownerKey = $derived(JSON.stringify(owner));
  let seenOwner = untrack(() => ownerKey);
  $effect(() => {
    const k = ownerKey;
    if (k !== seenOwner) {
      seenOwner = k;
      memo.clear();
      panel.userPickedTab = false;
      artifactOverrides = {};
      deletedIds = {};
      untrack(() => resetView(defaultTab()));
    }
  });

  const activeTab = $derived(panel.tab ?? panel.primary);
  const contextual = $derived(!isPrimaryTab(activeTab));
  const item = $derived(activeTab === 'files' ? panel.file : activeTab === 'artifacts' ? panel.artifact : null);
  const showBack = $derived(activeTab !== 'overview');
  const viewKey = $derived(`${activeTab}|${item ?? ''}`);
  const subTitle = $derived(VIEW_TITLE[activeTab]);
  const backLabel = $derived(
    activeTab === 'artifacts' && panel.artifact ? 'Outputs' :
    activeTab === 'files' && panel.file ? 'Files' :
    'Context'
  );

  const hasBrowser = $derived(runs.some((r) => Object.keys(r.browser).length > 0));

  // ---- dynamic panel.wide expansion ----
  const shouldBeWide = $derived(
    (activeTab === 'artifacts' && !!panel.artifact) ||
    activeTab === 'inspector' ||
    (activeTab === 'agents' && !!panel.agent)
  );
  $effect(() => {
    panel.wide = shouldBeWide;
  });

  let wideWidth = $state(580);
  let resizing = $state(false);
  const maxNow = () => Math.max(PANEL_MIN, Math.min(PANEL_MAX, (typeof innerWidth === 'number' ? innerWidth : 1440) - 480));
  const effectiveWidth = $derived(
    panel.wide
      ? Math.min(maxNow(), Math.max(540, Math.min(680, wideWidth)))
      : Math.min(maxNow(), clampWidth(panel.width))
  );

  // ---- scroll memo & back navigation ----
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
    if (activeTab === 'agents' && panel.agent) {
      backToConversation();
      void tick().then(() => focusRow(row));
      return;
    }
    if ((activeTab === 'files' && panel.file) || (activeTab === 'artifacts' && panel.artifact)) {
      backOne();
      void tick().then(() => focusRow(row));
      return;
    }
    selectPrimaryTab('overview');
    void tick().then(() => focusRow(row));
  }

  // ---- resize ----
  function setW(w: number) {
    const clamped = Math.min(Math.max(PANEL_MIN, Math.round(w)), maxNow());
    if (panel.wide) {
      wideWidth = Math.max(460, clamped);
    } else {
      panel.width = clampWidth(clamped);
    }
  }
  function startResize(e: PointerEvent) {
    const el = e.currentTarget as HTMLElement;
    el.setPointerCapture(e.pointerId);
    resizing = true;
    const right = el.parentElement!.getBoundingClientRect().right;
    const move = (ev: PointerEvent) => setW(right - ev.clientX);
    const up = () => {
      resizing = false;
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerup', up);
      el.removeEventListener('pointercancel', up);
      if (!panel.wide) savePanel();
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerup', up);
    el.addEventListener('pointercancel', up);
  }
  function resizeKey(e: KeyboardEvent) {
    const step = e.shiftKey ? 64 : 16;
    const cur = effectiveWidth;
    if (e.key === 'ArrowLeft') setW(cur + step);
    else if (e.key === 'ArrowRight') setW(cur - step);
    else if (e.key === 'Home') setW(PANEL_MAX);
    else if (e.key === 'End') setW(PANEL_MIN);
    else return;
    e.preventDefault();
    if (!panel.wide) savePanel();
  }

  // ---- overview inline interactions ----
  let createOpen = $state(false);
  let sourceMenuOpen = $state(false);
  let libraryOpen = $state(false);
  let uploadTarget = $state<'workspace' | 'knowledge'>('workspace');
  let sourceFilePicker: HTMLInputElement | undefined = $state();
  let uploadingSource = $state(false);
  let brokenFavicons = $state<Record<string, boolean>>({});
  let openSrcGroup = $state<{ web: boolean; attached: boolean; docs: boolean }>({ web: false, attached: false, docs: false });

  function openArtifact(a: ArtifactRec) {
    panel.tab = 'artifacts';
    panel.artifact = a.id;
    panel.deep = true;
    panel.wide = true;
    panel.row = `artifact:${a.id}`;
  }

  function handleCreated(a: ArtifactRec) {
    convArtifacts = [a, ...convArtifacts.filter((x) => x.id !== a.id)];
    localFilesBump++;
    openArtifact(a);
  }

  function handleUpdated(a: ArtifactRec) {
    artifactOverrides = { ...artifactOverrides, [a.id]: a };
    convArtifacts = convArtifacts.map((x) => (x.id === a.id ? { ...x, ...a } : x));
  }

  function handleDeleted(id: string) {
    deletedIds = { ...deletedIds, [id]: true };
    convArtifacts = convArtifacts.filter((x) => x.id !== id);
    localFilesBump++;
  }

  function triggerSourceUpload(target: 'workspace' | 'knowledge') {
    uploadTarget = target;
    sourceMenuOpen = false;
    sourceFilePicker?.click();
  }

  async function onSourceFilePicked(e: Event) {
    const inp = e.currentTarget as HTMLInputElement;
    const files = [...(inp.files ?? [])];
    inp.value = '';
    if (!files.length) return;
    uploadingSource = true;
    try {
      for (const file of files) {
        if (uploadTarget === 'knowledge' && knowledgeOwner) {
          const rec = await W.addKnowledgeFile(knowledgeOwner, file);
          knowledgeItems = [rec, ...knowledgeItems];
          toast(`Added ${file.name} to knowledge`);
        } else {
          try {
            await W.wsUpload(owner, `uploads/${file.name}`, file);
            toast(`Uploaded ${file.name} to workspace`);
          } catch (err: any) {
            if (view.cid && (err?.status === 503 || err?.code === 'exec_unavailable' || err?.code === 'refused')) {
              const fd = new FormData();
              fd.append('file', file, file.name);
              fd.append('title', file.name);
              const art = await W.uploadArtifact(view.cid, fd);
              handleCreated(art as ArtifactRec);
            } else {
              throw err;
            }
          }
        }
      }
      localFilesBump++;
    } catch (err) {
      toast(W.errMsg(err), 'bad');
    } finally {
      uploadingSource = false;
    }
  }

  async function onLibraryPicked(assets: Asset[]) {
    if (!assets.length) return;
    uploadingSource = true;
    try {
      for (const asset of assets) {
        const res = await fetch(contentUrl(asset), { credentials: 'same-origin' });
        if (!res.ok) continue;
        const blob = await res.blob();
        const ext = (asset.mime?.split('/')[1] || 'bin').replace(/[^a-z0-9]/gi, '');
        const fname = asset.name || `${asset.id}.${ext}`;
        const file = new File([blob], fname, { type: asset.mime || blob.type });
        await W.wsUpload(owner, `uploads/${fname}`, file);
      }
      toast(assets.length === 1 ? 'Added library item to workspace' : `Added ${assets.length} library items to workspace`);
      localFilesBump++;
    } catch (err) {
      toast(W.errMsg(err), 'bad');
    } finally {
      uploadingSource = false;
    }
  }

  function iconOfArtifact(a: ArtifactRec): string {
    if (a.kind === 'chart') return 'usage';
    if (a.kind === 'presentation') return 'presentation';
    if (a.kind === 'spreadsheet') return 'spreadsheet';
    return fileIcon(a.workspace_path ?? a.title, 'file', a.mime ?? '');
  }

  // ---- mobile focus management ----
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
  function key(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      if (sourceMenuOpen) { sourceMenuOpen = false; e.stopPropagation(); return; }
      if (matchMedia('(max-width: 899px)').matches) { e.stopPropagation(); closePanel(); }
    }
  }
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<aside
  class="rp"
  class:wide={panel.wide}
  class:resizing
  bind:this={aside}
  style:--pw="{effectiveWidth}px"
  aria-label="Work context panel"
  data-testid="right-panel"
  onkeydown={key}
>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div
    class="grip"
    role="separator"
    aria-orientation="vertical"
    aria-label="Resize the panel"
    aria-valuemin={PANEL_MIN}
    aria-valuemax={PANEL_MAX}
    aria-valuenow={effectiveWidth}
    aria-valuetext={`${effectiveWidth} pixels wide`}
    tabindex="0"
    onpointerdown={startResize}
    onkeydown={resizeKey}
    data-testid="panel-grip"
  ></div>

  {#if showBack && !(activeTab === 'agents' && chatAgent && chatRun)}
    <div class="subhd">
      <button type="button" class="btn ghost sm back" onclick={back} data-testid="panel-back">
        <Icon name="chevleft" size={14} />
        <span>{backLabel}</span>
      </button>
      {#if subTitle && !(activeTab === 'artifacts' && panel.artifact)}
        <h2 class="ttl">{subTitle}</h2>
      {/if}
      <span class="gap"></span>
      {#if activeTab === 'artifacts' && !panel.artifact && view.cid}
        <button type="button" class="btn ghost icon sm" onclick={() => (createOpen = true)} aria-label="Create output" title="Create output">
          <Icon name="plus" size={15} />
        </button>
      {/if}
      <button type="button" class="btn ghost sm to-chat" bind:this={toChat} onclick={closePanel} data-testid="panel-to-chat">Back to chat</button>
      <button type="button" class="btn ghost icon sm close-x" onclick={closePanel} aria-label="Close the panel" title="Close panel">
        <Icon name="x" size={15} />
      </button>
    </div>
  {:else}
    <div class="mob-bar">
      <span class="tiny muted">Context</span>
      <span class="gap"></span>
      <button type="button" class="btn ghost sm to-chat" bind:this={toChat} onclick={closePanel} data-testid="panel-to-chat">Back to chat</button>
    </div>
  {/if}

  {#key viewKey}
    <div class="body" bind:this={body} use:restore={viewKey} onscroll={(e) => memo.set(viewKey, e.currentTarget.scrollTop)} data-testid="panel-body">
      {#if activeTab === 'overview'}
        <div class="ov">
          <!-- 1. Outputs section -->
          <section class="ov-sec" aria-label="Outputs">
            <div class="ov-hd">
              <h2 class="ov-ttl">Outputs</h2>
              {#if view.cid}
                <button
                  type="button"
                  class="plus-btn"
                  onclick={() => (createOpen = true)}
                  aria-label="Create or upload an output"
                  title="Create or upload an output"
                  data-testid="outputs-add"
                >
                  <Icon name="plus" size={15} />
                </button>
              {/if}
            </div>
            {#if !artifacts.length}
              <button type="button" class="empty-row" onclick={() => view.cid && (createOpen = true)} disabled={!view.cid}>
                Create an output
              </button>
            {:else}
              <ul class="ov-list">
                {#each artifacts.slice(0, 6) as a (a.id)}
                  {@const nm = artifactName(a.title, a.workspace_path)}
                  <li class="ov-item">
                    <button type="button" class="ov-row" data-row={`artifact:${a.id}`} onclick={() => openArtifact(a)}>
                      <span class="ov-ico"><Icon name={iconOfArtifact(a)} size={15} /></span>
                      <span class="ov-tx">
                        <span class="ov-nm">{nm}</span>
                        <span class="ov-sub">
                          {kindLabel(a.kind)}{a.version_n && a.version_n > 1 ? ` · v${a.version_n}` : ''}{a.size != null ? ` · ${bytes(a.size)}` : ''}
                        </span>
                      </span>
                    </button>
                    <a
                      class="ov-dl"
                      href={W.artifactContentUrl(a.id)}
                      download
                      aria-label={`Download ${nm}`}
                      title="Download"
                    >
                      <Icon name="download" size={14} />
                    </a>
                  </li>
                {/each}
              </ul>
              {#if artifacts.length > 6}
                <button type="button" class="more-link" onclick={() => selectPrimaryTab('artifacts')}>
                  Show all {artifacts.length} outputs
                </button>
              {/if}
            {/if}
          </section>

          <hr class="ov-sep" />

          <!-- 2. Sources section -->
          <section class="ov-sec" aria-label="Sources">
            <div class="ov-hd">
              <h2 class="ov-ttl">Sources</h2>
              <div class="src-add-wrap">
                <button
                  type="button"
                  class="plus-btn"
                  onclick={() => (sourceMenuOpen = !sourceMenuOpen)}
                  aria-expanded={sourceMenuOpen}
                  aria-label="Attach files or connect sources"
                  title="Attach files or add sources"
                  data-testid="sources-add"
                >
                  <Icon name="plus" size={15} />
                </button>
                {#if sourceMenuOpen}
                  <div class="src-menu pop-in" role="menu" aria-label="Add source">
                    <button type="button" role="menuitem" onclick={() => triggerSourceUpload('workspace')}>
                      <Icon name="upload" size={14} /> Upload file to workspace
                    </button>
                    {#if knowledgeOwner}
                      <button type="button" role="menuitem" onclick={() => triggerSourceUpload('knowledge')}>
                        <Icon name="knowledge" size={14} /> Add to Knowledge
                      </button>
                    {/if}
                    {#if w2.capabilities?.media_library !== false}
                      <button type="button" role="menuitem" onclick={() => { sourceMenuOpen = false; libraryOpen = true; }}>
                        <Icon name="library" size={14} /> Pick from Library
                      </button>
                    {/if}
                    <button type="button" role="menuitem" onclick={() => { sourceMenuOpen = false; showTab('files'); }}>
                      <Icon name="folder" size={14} /> Browse workspace files
                    </button>
                  </div>
                {/if}
              </div>
              <input type="file" multiple hidden bind:this={sourceFilePicker} onchange={onSourceFilePicked} />
            </div>

            {#if uploadingSource}
              <p class="tiny muted ov-note" role="status">Adding source…</p>
            {/if}

            {#if !hasAnySources}
              <button type="button" class="empty-row" onclick={() => (sourceMenuOpen = !sourceMenuOpen)}>
                Attach files or connect apps
              </button>
            {:else}
              <div class="src-groups">
                {#if webSources.length > 0}
                  <div class="src-grp">
                    <button
                      type="button"
                      class="src-sum"
                      aria-expanded={openSrcGroup.web}
                      onclick={() => (openSrcGroup = { ...openSrcGroup, web: !openSrcGroup.web })}
                    >
                      <span class="src-ico"><Icon name="globe" size={15} /></span>
                      <span class="src-lbl">Web search</span>
                      <span class="src-cnt">{webSources.length}</span>
                      <span class="src-chev" class:open={openSrcGroup.web}><Icon name="chevron" size={13} /></span>
                    </button>
                    {#if openSrcGroup.web}
                      <div class="src-expand">
                        <div class="fav-chips">
                          {#each webSources.slice(0, 8) as s (s.id)}
                            {@const dom = s.domain || site(s.final_url || s.url) || s.title || 'source'}
                            <a
                              class="fav-chip"
                              href={s.url}
                              target="_blank"
                              rel="noopener noreferrer nofollow"
                              title={s.title || s.url}
                            >
                              {#if s.favicon_url && !brokenFavicons[s.id]}
                                <img
                                  src={s.favicon_url}
                                  alt=""
                                  width="12"
                                  height="12"
                                  onerror={() => (brokenFavicons = { ...brokenFavicons, [s.id]: true })}
                                />
                              {:else}
                                <Icon name="globe" size={11} />
                              {/if}
                              <span>{dom}</span>
                            </a>
                          {/each}
                        </div>
                        <button type="button" class="more-link" onclick={() => showTab('sources')}>
                          View all {webSources.length} sources
                        </button>
                      </div>
                    {/if}
                  </div>
                {/if}

                {#if attachedFiles.length > 0}
                  <div class="src-grp">
                    <button
                      type="button"
                      class="src-sum"
                      aria-expanded={openSrcGroup.attached}
                      onclick={() => (openSrcGroup = { ...openSrcGroup, attached: !openSrcGroup.attached })}
                    >
                      <span class="src-ico"><Icon name="attach" size={15} /></span>
                      <span class="src-lbl">Attached files</span>
                      <span class="src-cnt">{attachedFiles.length}</span>
                      <span class="src-chev" class:open={openSrcGroup.attached}><Icon name="chevron" size={13} /></span>
                    </button>
                    {#if openSrcGroup.attached}
                      <ul class="src-sublist">
                        {#each attachedFiles as att (att.key)}
                          <li>
                            {#if att.workspace_path}
                              <button type="button" class="src-subrow" onclick={() => showTab('files', { file: att.workspace_path })}>
                                <Icon name={fileIcon(att.workspace_path, 'file')} size={13} />
                                <span>{att.title}</span>
                              </button>
                            {:else if att.artifact_id}
                              <button type="button" class="src-subrow" onclick={() => showTab('artifacts', { artifact: att.artifact_id })}>
                                <Icon name="file" size={13} />
                                <span>{att.title}</span>
                              </button>
                            {:else}
                              <span class="src-subrow muted">
                                <Icon name="file" size={13} />
                                <span>{att.title}</span>
                              </span>
                            {/if}
                          </li>
                        {/each}
                      </ul>
                    {/if}
                  </div>
                {/if}

                {#if workspaceKnowledgeCount > 0}
                  <div class="src-grp">
                    <button
                      type="button"
                      class="src-sum"
                      aria-expanded={openSrcGroup.docs}
                      onclick={() => (openSrcGroup = { ...openSrcGroup, docs: !openSrcGroup.docs })}
                    >
                      <span class="src-ico"><Icon name="knowledge" size={15} /></span>
                      <span class="src-lbl">Workspace docs & Knowledge</span>
                      <span class="src-cnt">{workspaceKnowledgeCount}</span>
                      <span class="src-chev" class:open={openSrcGroup.docs}><Icon name="chevron" size={13} /></span>
                    </button>
                    {#if openSrcGroup.docs}
                      <ul class="src-sublist">
                        {#each knowledgeItems.slice(0, 5) as k (k.id)}
                          <li>
                            <span class="src-subrow">
                              <Icon name="knowledge" size={13} />
                              <span>{k.filename || k.title}</span>
                            </span>
                          </li>
                        {/each}
                        {#each workspaceDocs.slice(0, 5) as doc (doc.path)}
                          <li>
                            <button type="button" class="src-subrow" onclick={() => showTab('files', { file: doc.path })}>
                              <Icon name={fileIcon(doc.path, 'file', doc.mime ?? '')} size={13} />
                              <span>{doc.path}</span>
                            </button>
                          </li>
                        {/each}
                      </ul>
                      {#if workspaceDocs.length > 0}
                        <button type="button" class="more-link" onclick={() => showTab('files')}>
                          Open Files
                        </button>
                      {/if}
                    {/if}
                  </div>
                {/if}
              </div>
            {/if}
          </section>

          <!-- 3. Subagents section (when run has child subagents) -->
          {#if f && subagents.length > 0}
            <hr class="ov-sep" />
            <section class="ov-sec" aria-label="Subagents">
              <div class="ov-hd">
                <h2 class="ov-ttl">Subagents</h2>
                <button
                  type="button"
                  class="all-btn"
                  onclick={() => selectPrimaryTab('agents')}
                  title="Inspect all agents"
                >
                  All
                </button>
              </div>
              <ul class="sub-list">
                {#each subagents as a (a.id)}
                  {@const nm = a.name?.trim() || agentName(a)}
                  {@const st = subagentStatusWord(a)}
                  <li>
                    <button
                      type="button"
                      class="sub-row"
                      class:on={panel.agent === a.id}
                      onclick={() => openAgent(f.run.id, a.id)}
                      data-agent={a.id}
                    >
                      <AgentIcon agentId={a.id} iconKey={a.icon_key} size={14} />
                      <span class="sub-nm" title={nm}>{nm}</span>
                      <span class="sub-st" class:working={st === 'Working'} class:failed={st === 'Failed'}>{st}</span>
                    </button>
                  </li>
                {/each}
              </ul>
            </section>
          {/if}

          <span class="ov-spacer"></span>

          <!-- 4. Contextual Workspace Strip -->
          <div class="ws-strip" role="navigation" aria-label="Workspace tools">
            <button type="button" class="ws-btn" data-panel-tab="files" onclick={() => showTab('files')}>
              <Icon name="folder" size={13} />
              <span>Files</span>
            </button>
            <button type="button" class="ws-btn" data-panel-ctx="terminal" onclick={() => showTab('terminal')}>
              <Icon name="terminal" size={13} />
              <span>Terminal</span>
            </button>
            {#if hasBrowser}
              <button type="button" class="ws-btn" data-panel-ctx="browser" onclick={() => showTab('browser')}>
                <Icon name="globe" size={13} />
                <span>Browser</span>
              </button>
            {/if}
            <button type="button" class="ws-btn" data-panel-ctx="inspector" onclick={() => showTab('inspector')}>
              <Icon name="inspector" size={13} />
              <span>Inspector</span>
            </button>
          </div>
        </div>
      {:else if activeTab === 'artifacts'}
        <ArtifactsPanel
          {artifacts}
          shown={shownArtifacts}
          limited={limitRun !== null}
          oncreate={view.cid ? () => (createOpen = true) : undefined}
          onupdated={handleUpdated}
          ondeleted={handleDeleted}
        />
      {:else if activeTab === 'files'}
        <FilesPanel {owner} label={ownerLabel} refreshKey={filesKey + localFilesBump} />
      {:else if activeTab === 'agents'}
        {#if chatAgent && chatRun}
          <AgentChat {view} f={chatRun} a={chatAgent} {now} embedded onback={back} onclose={closePanel} />
        {:else}
          <AgentsPanel {view} {f} {chatRun} {now} />
        {/if}
      {:else if activeTab === 'terminal'}
        <TerminalPanel {owner} {runs} />
      {:else if activeTab === 'browser'}
        <BrowserPanel {f} />
      {:else if activeTab === 'inspector'}
        <InspectorPanel {view} {f} {runs} {now} />
      {:else}
        <SourcesPanel {sources} {projectId} runIds={runs.map((r) => r.run.id)} loading={!!f && !f.lastId && !sources.length && !!f.run.status} />
      {/if}
    </div>
  {/key}
</aside>

{#if view.cid}
  <CreateOutputModal bind:open={createOpen} cid={view.cid} oncreated={handleCreated} />
{/if}
<MediaAssetPicker bind:open={libraryOpen} accept="studio" title="Pick from Library" onpick={onLibraryPicked} />

<style>
  .rp {
    position: relative;
    width: var(--pw);
    flex: 0 1 auto;
    display: flex;
    flex-direction: column;
    min-height: 0;
    min-width: 290px;
    margin: 10px 12px 12px 0;
    background: var(--card-bg);
    border: 1px solid var(--border);
    border-radius: 14px;
    overflow: hidden;
    transition: width var(--medium) var(--ease);
  }
  .rp.resizing { transition: none; }

  .grip { position: absolute; left: -3px; top: 10px; bottom: 10px; width: 6px; cursor: col-resize; z-index: 3; touch-action: none; border-radius: 3px; }
  .grip:hover { background: var(--border-strong); }
  .grip:focus-visible { background: var(--accent); outline: none; }

  .subhd { display: flex; align-items: center; gap: 6px; min-height: 40px; padding: 4px 10px; border-bottom: 1px solid var(--border); flex: none; }
  .back { padding-left: 4px; color: var(--fg-2); }
  .ttl { margin: 0 4px; min-width: 0; font-size: 13px; font-weight: 600; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .gap { flex: 1; min-width: 0; }
  .to-chat { display: none; }

  .mob-bar { display: none; }

  .body {
    position: relative;
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    overflow-x: hidden;
    overscroll-behavior: contain;
    display: flex;
    flex-direction: column;
  }
  .body > :global(*) { flex: none; min-width: 0; }

  /* ---- Overview compact layout (matching ChatGPT Work floating panel) ---- */
  .ov { display: flex; flex-direction: column; min-height: 100%; padding: 6px 0 0; }
  .ov-sec { padding: 8px 14px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; min-width: 0; }
  .ov-hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 26px; }
  .ov-ttl { margin: 0; font-size: 13px; font-weight: 500; color: var(--fg); letter-spacing: 0; }
  .plus-btn {
    all: unset; box-sizing: border-box; width: 24px; height: 24px; display: grid; place-items: center;
    border-radius: 6px; color: var(--fg-muted); cursor: pointer;
  }
  .plus-btn:hover { background: var(--hover); color: var(--fg); }
  .plus-btn:focus-visible { outline: 2px solid var(--accent); }
  .all-btn {
    all: unset; font-size: 12px; color: var(--fg-muted); padding: 2px 6px; border-radius: 6px; cursor: pointer;
  }
  .all-btn:hover { background: var(--hover); color: var(--fg); }
  .all-btn:focus-visible { outline: 2px solid var(--accent); }

  .empty-row {
    all: unset; box-sizing: border-box; width: 100%; padding: 6px 2px; border-radius: var(--radius-sm);
    font-size: 13.5px; color: var(--fg-muted); cursor: pointer; text-align: left;
    transition: color var(--fast) var(--ease);
  }
  .empty-row:hover:not(:disabled) { color: var(--fg); }
  .empty-row:disabled { opacity: 0.6; cursor: default; }
  .empty-row:focus-visible { outline: 2px solid var(--accent); }

  .ov-sep { border: 0; border-top: 1px solid var(--border); margin: 4px 14px; }
  .ov-note { margin: 2px 0; }

  .ov-list, .sub-list, .src-sublist { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: minmax(0, 1fr); gap: 2px; min-width: 0; }
  .sub-list > li, .src-sublist > li { min-width: 0; }
  .ov-item { display: flex; align-items: center; gap: 4px; border-radius: var(--radius-sm); min-width: 0; }
  .ov-item:hover { background: var(--hover); }
  .ov-row {
    all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px;
    padding: 5px 4px; cursor: pointer; border-radius: var(--radius-sm);
  }
  .ov-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .ov-ico { width: 24px; height: 24px; border-radius: 6px; background: var(--bg-2); display: grid; place-items: center; flex: none; color: var(--fg-2); }
  .ov-tx { display: grid; min-width: 0; }
  .ov-nm { font-size: 13.5px; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ov-sub { font-size: 11.5px; color: var(--fg-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ov-dl {
    width: 26px; height: 26px; display: grid; place-items: center; border-radius: 6px;
    color: var(--fg-muted); text-decoration: none; opacity: 0; flex: none;
  }
  .ov-item:hover .ov-dl, .ov-dl:focus-visible { opacity: 1; }
  .ov-dl:hover { background: var(--selected); color: var(--fg); }
  .more-link {
    all: unset; font-size: 12px; color: var(--link); cursor: pointer; padding: 4px 2px; justify-self: start;
  }
  .more-link:hover { text-decoration: underline; }
  .more-link:focus-visible { outline: 2px solid var(--accent); border-radius: 4px; }

  /* ---- Sources add menu & expandable groups ---- */
  .src-add-wrap { position: relative; }
  .src-menu {
    position: absolute; right: 0; top: 28px; z-index: 20; min-width: 210px; padding: 4px;
    background: var(--card-bg); border: 1px solid var(--border-strong); border-radius: var(--radius); box-shadow: var(--shadow);
    display: grid; gap: 2px;
  }
  .src-menu button {
    all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; padding: 7px 10px;
    font-size: 13px; color: var(--fg-2); border-radius: var(--radius-sm); cursor: pointer;
  }
  .src-menu button:hover { background: var(--hover); color: var(--fg); }
  .src-menu button:focus-visible { outline: 2px solid var(--accent); }

  .src-groups { display: grid; gap: 2px; }
  .src-sum {
    all: unset; box-sizing: border-box; width: 100%; display: flex; align-items: center; gap: 8px;
    padding: 5px 4px; border-radius: var(--radius-sm); cursor: pointer; font-size: 13.5px; color: var(--fg);
  }
  .src-sum:hover { background: var(--hover); }
  .src-sum:focus-visible { outline: 2px solid var(--accent); }
  .src-ico { color: var(--fg-2); display: inline-flex; flex: none; }
  .src-lbl { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .src-cnt { font-size: 12px; color: var(--fg-muted); font-variant-numeric: tabular-nums; }
  .src-chev { color: var(--fg-muted); display: inline-flex; transition: transform var(--fast) var(--ease); }
  .src-chev.open { transform: rotate(90deg); }

  .src-expand { padding: 4px 0 4px 22px; display: grid; gap: 6px; }
  .fav-chips { display: flex; flex-wrap: wrap; gap: 4px; }
  .fav-chip {
    display: inline-flex; align-items: center; gap: 5px; padding: 2px 7px; border-radius: 999px;
    background: var(--bg-2); border: 1px solid var(--border); font-size: 11.5px; color: var(--fg-2);
    text-decoration: none; max-width: 150px;
  }
  .fav-chip span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .fav-chip:hover { background: var(--hover); color: var(--fg); border-color: var(--border-strong); }
  .src-sublist { padding-left: 20px; }
  .src-subrow {
    all: unset; box-sizing: border-box; width: 100%; display: flex; align-items: center; gap: 6px;
    padding: 3px 6px; border-radius: 6px; font-size: 12.5px; color: var(--fg-2); cursor: pointer;
  }
  button.src-subrow:hover { background: var(--hover); color: var(--fg); }
  .src-subrow span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  /* ---- Subagents list ---- */
  .sub-row {
    all: unset; box-sizing: border-box; width: 100%; display: flex; align-items: center; gap: 8px;
    padding: 5px 4px; border-radius: var(--radius-sm); cursor: pointer; font-size: 13.5px;
  }
  .sub-row:hover { background: var(--hover); }
  .sub-row.on { background: var(--selected); }
  .sub-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .sub-nm { flex: 1; min-width: 0; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sub-st { font-size: 12.5px; color: var(--fg-muted); flex: none; }
  .sub-st.working { color: var(--info); }
  .sub-st.failed { color: var(--danger); }

  .ov-spacer { flex: 1; min-height: 12px; }

  /* ---- Contextual Workspace Strip ---- */
  .ws-strip {
    display: flex; flex-wrap: wrap; align-items: center; gap: 2px 4px;
    padding: 8px 10px; border-top: 1px solid var(--border); background: var(--card-bg);
  }
  .ws-btn {
    all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 5px;
    height: 26px; padding: 0 8px; border-radius: var(--radius-sm); font-size: 12px; color: var(--fg-muted); cursor: pointer;
  }
  .ws-btn:hover { background: var(--hover); color: var(--fg); }
  .ws-btn:focus-visible { outline: 2px solid var(--accent); }

  @media (max-width: 899px) {
    .rp { position: fixed; inset: 0; z-index: 65; width: auto; margin: 0; border: 0; border-radius: 0; min-width: 0; }
    .grip { display: none; }
    .subhd, .mob-bar { min-height: 48px; padding-top: env(safe-area-inset-top); padding-inline: 10px; }
    .mob-bar { display: flex; align-items: center; border-bottom: 1px solid var(--border); flex: none; }
    .to-chat { display: inline-flex; padding-inline: 8px; }
    .close-x { display: none; }
  }
</style>
