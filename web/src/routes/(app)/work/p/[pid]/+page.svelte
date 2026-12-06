<script lang="ts">
  // True Project Workspace: header actions (inline rename, pin, New Chat, New Work, quick task prompt, in-project search),
  // structured workspace tabs, unified Chat+Work conversation list, workspace Files + inline Artifact preview,
  // Brief/Objectives/Instructions/Permissions/Model & Subagent Role Routing, Knowledge, Decisions, Findings, Memory, Runs, and Archive/Purge.
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { onMount, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import { plainTitle } from '$lib/mdfix';
  import { artifactName } from '$lib/work2/sidebar.ts';
  import KnowledgeList from '$lib/components/work2/KnowledgeList.svelte';
  import MemoryList from '$lib/components/work2/MemoryList.svelte';
  import FilesPanel from '$lib/components/work2/FilesPanel.svelte';
  import StatusMark from '$lib/components/work2/StatusMark.svelte';
  import * as W from '$lib/work2/client';
  import { ApiError, del, patch } from '$lib/api';
  import { app } from '$lib/session.svelte';
  import { list as chatList, drop as dropChat, setPendingProject, moveChatToProject, upsert as upsertChat } from '$lib/chat/store.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import { leave } from '$lib/work2/handoff';
  import {
    MODE_LABEL, ROLE_LABEL, dropProject, modeAllowed, modelDisplay,
    moveWorkConversation, pinWorkConversation, pinWorkProject, removeWorkConversation,
    renameWorkConversation, upsertConversation, upsertProject, w2
  } from '$lib/work2/store.svelte';
  import { MODES, type ArtifactRec, type DecisionRec, type FindingRec, type Mode, type ModelPrefs, type Project, type ProjectConvItem, type ProjectSearchHit, type RunRec } from '$lib/work2/types';
  import { bytes, day, duration, elapsed, titleFrom } from '$lib/work2/format';
  import { toast } from '$lib/toast.svelte';

  const f2Ui = import.meta.glob('/src/lib/components/ui/Select.svelte', { eager: true }) as Record<string, { default: any }>;
  const SelectComp = f2Ui['/src/lib/components/ui/Select.svelte']?.default ?? null;

  const prj = $derived(page.params.pid ?? '');
  const artifactQuery = $derived(page.url.searchParams.get('artifact') || null);
  const canPin = $derived(app.me?.ui?.ui?.pinning !== false);
  const chatEnabled = $derived(!!app.me?.ui?.modes?.chat?.enabled);

  let p = $state<Project | null>(null);
  let phase = $state<'loading' | 'ready' | 'missing' | 'error'>('loading');
  let loadErr = $state('');
  let f = $state({ name: '', brief: '', objectives: '', instructions: '' });
  let mode = $state<Mode | null>(null);
  let models = $state<ModelPrefs>({});
  let base = '';

  const cleanModels = (m: ModelPrefs): ModelPrefs => {
    const out: ModelPrefs = {};
    for (const k of ['orchestrator', 'subagent', 'research', 'coding', 'review'] as const) {
      if (m[k]) out[k] = m[k];
    }
    if (m.reasoning) out.reasoning = m.reasoning;
    return out;
  };
  const snap = () => JSON.stringify({ f, mode: mode ?? null, models: cleanModels(models) });
  function fill(x: Project) {
    p = x;
    f = { name: x.name ?? '', brief: x.brief ?? '', objectives: x.objectives ?? '', instructions: x.instructions ?? '' };
    mode = x.permission_mode ?? null;
    models = { ...(x.model_prefs ?? {}) };
    base = snap();
  }

  let decisions = $state<DecisionRec[]>([]);
  let findings = $state<FindingRec[]>([]);
  let artifacts = $state<ArtifactRec[]>([]);
  let runs = $state<RunRec[]>([]);
  let projectConvs = $state<ProjectConvItem[]>([]);
  let convsLoading = $state(false);
  let listErr = $state<Record<string, string>>({});

  async function loadList<T>(k: string, fn: () => Promise<T[]>, set: (v: T[]) => void) {
    try { set(await fn()); delete listErr[k]; } catch (e) { listErr[k] = W.errMsg(e); }
  }
  async function loadProjectConvs(id: string) {
    convsLoading = true;
    try {
      const res = await W.projectConversations(id);
      if (id === prj) {
        projectConvs = res.items ?? [...(res.work ?? []), ...(res.chat ?? [])];
        delete listErr.convs;
      }
    } catch (e) {
      if (id === prj) listErr.convs = W.errMsg(e);
    } finally {
      if (id === prj) convsLoading = false;
    }
  }

  $effect(() => {
    const id = prj;
    phase = 'loading';
    previewArt = null;
    searchQ = '';
    searchResults = [];
    W.project(id)
      .then((x) => {
        if (id !== prj) return;
        fill(x);
        phase = 'ready';
        w2.title = x.name;
        w2.selectedProjectId = x.id;
      })
      .catch((e) => {
        if (id !== prj) return;
        if (e instanceof ApiError && e.status === 404) phase = 'missing';
        else { loadErr = W.errMsg(e); phase = 'error'; }
      });
    void loadProjectConvs(id);
    void loadList('decisions', () => W.decisions(id), (v) => (decisions = v));
    void loadList('findings', () => W.findings(id), (v) => (findings = v));
    void loadList('artifacts', () => W.projectArtifacts(id), (v) => (artifacts = v));
    void loadList('runs', () => W.projectRuns(id), (v) => (runs = v));
  });

  onMount(() => {
    const onChanged = (e: Event) => {
      const ids = (e as CustomEvent<{ projectIds?: string[] }>).detail?.projectIds ?? [];
      if (prj && (!ids.length || ids.includes(prj))) {
        void loadProjectConvs(prj);
      }
    };
    window.addEventListener('sem:project-conversations-changed', onChanged);
    return () => window.removeEventListener('sem:project-conversations-changed', onChanged);
  });

  // ---- Workspace tabs & hash navigation ------------------------------------------------------------------------
  type WorkspaceTab = 'all' | 'conversations' | 'files' | 'settings' | 'knowledge' | 'runs';
  let activeTab = $state<WorkspaceTab>('all');
  const showSection = (sec: WorkspaceTab) => activeTab === 'all' || activeTab === sec;

  function jumpHash(id: string) {
    activeTab = 'all';
    requestAnimationFrame(() => {
      document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  }

  // ---- Header inline rename, pin, quick prompt & search -------------------------------------------------------
  let titleEditing = $state(false);
  let titleDraft = $state('');
  async function saveTitleInline() {
    titleEditing = false;
    if (!p) return;
    const next = titleDraft.trim();
    if (!next || next === p.name) return;
    try {
      const updated = await W.updateProject(p.id, { name: next });
      fill({ ...p, ...updated });
      upsertProject(updated);
      w2.title = updated.name;
      toast('Project renamed');
    } catch (e) { toast(W.errMsg(e), 'bad'); }
  }

  async function togglePinProj() {
    if (!p) return;
    try {
      const updated = await pinWorkProject(p.id, !p.pinned);
      p = { ...p, ...updated };
    } catch (e) { toast(W.errMsg(e), 'bad'); }
  }

  function startNewChatInProject() {
    if (!p) return;
    setPendingProject(p.id);
    void goto(`/chat?new=${Date.now()}&project=${encodeURIComponent(p.id)}`);
  }
  function startNewWorkInProject() {
    if (!p) return;
    void goto(`/work?new=${Date.now()}&project=${encodeURIComponent(p.id)}`);
  }

  let quickPrompt = $state('');
  let quickBusy = $state(false);
  async function submitQuickPrompt(e: SubmitEvent) {
    e.preventDefault();
    if (!p || !quickPrompt.trim() || quickBusy) return;
    const text = quickPrompt.trim();
    quickBusy = true;
    try {
      const idempotency_key = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `wpj-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      const c = await W.createConversation({
        profile_id: p.profile_id,
        project_id: p.id,
        title: titleFrom(text),
        idempotency_key
      });
      upsertConversation(c);
      leave(c.id, { text, kind: 'message', files: [] });
      quickPrompt = '';
      await goto(`/work/c/${encodeURIComponent(c.id)}`);
    } catch (err) {
      toast(W.errMsg(err), 'bad');
    } finally {
      quickBusy = false;
    }
  }

  let searchQ = $state('');
  let searchLoading = $state(false);
  let searchResults = $state<ProjectSearchHit[]>([]);
  let searchTimer: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    const q = searchQ.trim();
    const id = prj;
    if (searchTimer) clearTimeout(searchTimer);
    if (!q || !id) {
      searchResults = [];
      searchLoading = false;
      return;
    }
    searchLoading = true;
    searchTimer = setTimeout(async () => {
      try {
        const res = await W.searchProject(id, q);
        if (searchQ.trim() === q && id === prj) searchResults = res;
      } catch {
        if (searchQ.trim() === q) searchResults = [];
      } finally {
        if (searchQ.trim() === q) searchLoading = false;
      }
    }, 180);
    return () => { if (searchTimer) clearTimeout(searchTimer); };
  });

  function openSearchHit(hit: ProjectSearchHit) {
    if (hit.artifact_id) {
      const found = artifacts.find((a) => a.id === hit.artifact_id);
      if (found) { void openArtifactPreview(found); return; }
    }
    if (hit.href && !hit.href.startsWith(`/work/p/${prj}`)) {
      void goto(hit.href);
      return;
    }
    if (hit.kind === 'brief') jumpHash('about');
    else if (hit.kind === 'decision') jumpHash('decisions');
    else if (hit.kind === 'finding') jumpHash('findings');
    else jumpHash('knowledge');
  }

  // ---- Conversations tab actions ------------------------------------------------------------------------------
  let convFilter = $state<'all' | 'work' | 'chat'>('all');
  const shownConvs = $derived(
    projectConvs.filter((c) => (convFilter === 'all' ? true : c.kind === convFilter))
  );
  const otherProjects = $derived(w2.projects.filter((x) => x.status !== 'archived' && x.id !== prj));

  let renConv = $state<{ id: string; kind: 'chat' | 'work'; title: string } | null>(null);
  let moveConvTarget = $state<ProjectConvItem | null>(null);
  let delConvTarget = $state<ProjectConvItem | null>(null);

  async function togglePinConv(c: ProjectConvItem) {
    try {
      if (c.kind === 'work') {
        await pinWorkConversation(c.id, !c.pinned);
      } else {
        const r = await patch(`/api/chat/conversations/${encodeURIComponent(c.id)}`, { pinned: !c.pinned });
        const { ok: _ok, ...row } = r;
        upsertChat(row);
      }
      await loadProjectConvs(prj);
    } catch (e) { toast(c.kind === 'work' ? W.errMsg(e) : errText(e), 'bad'); }
  }

  async function saveConvRename() {
    const r = renConv;
    renConv = null;
    if (!r || !r.title.trim()) return;
    const t = r.title.trim();
    try {
      if (r.kind === 'work') {
        await renameWorkConversation(r.id, t);
      } else {
        const res = await patch(`/api/chat/conversations/${encodeURIComponent(r.id)}`, { title: t });
        const { ok: _ok, ...row } = res;
        upsertChat(row);
      }
      await loadProjectConvs(prj);
    } catch (e) { toast(r.kind === 'work' ? W.errMsg(e) : errText(e), 'bad'); }
  }

  async function moveConv(c: ProjectConvItem, targetPid: string | null) {
    moveConvTarget = null;
    try {
      if (c.kind === 'work') {
        await moveWorkConversation(c.id, targetPid);
      } else {
        await moveChatToProject(c.id, targetPid);
      }
      await loadProjectConvs(prj);
      const dest = targetPid ? w2.projects.find((x) => x.id === targetPid) : null;
      toast(dest ? `Moved to ${plainTitle(dest.name)}` : 'Removed from project');
    } catch (e) {
      if (c.kind === 'chat') toast(errText(e), 'bad');
    }
  }

  async function confirmDeleteConv() {
    const c = delConvTarget;
    delConvTarget = null;
    if (!c) return;
    try {
      if (c.kind === 'work') {
        await removeWorkConversation(c.id);
      } else {
        await del(`/api/chat/conversations/${encodeURIComponent(c.id)}`);
        dropChat(c.id);
      }
      toast('Conversation deleted');
      await loadProjectConvs(prj);
    } catch (e) { toast(c.kind === 'work' ? W.errMsg(e) : errText(e), 'bad'); }
  }

  // ---- Inline Artifact Preview --------------------------------------------------------------------------------
  let previewArt = $state<ArtifactRec | null>(null);
  let previewText = $state('');
  let previewLoading = $state(false);
  let previewErr = $state('');
  let artRename = $state<{ id: string; title: string } | null>(null);
  let artDel = $state<ArtifactRec | null>(null);

  const isImageArt = (a: ArtifactRec) => /^(image\/png|image\/jpeg|image\/gif|image\/webp)/i.test(a.mime ?? '');
  const isTextArt = (a: ArtifactRec) => {
    const m = (a.mime ?? '').toLowerCase().split(';')[0];
    if (m === 'text/html' || m === 'image/svg+xml' || m === 'application/pdf') return false;
    return m.startsWith('text/') || ['application/json', 'application/xml', 'application/javascript', 'application/x-yaml', 'text/csv'].includes(m)
      || ['report', 'document', 'code', 'data'].includes(a.kind);
  };
  const isMarkdownArt = (a: ArtifactRec) => (a.mime ?? '').includes('markdown') || /\.(md|markdown)$/i.test(a.title) || /\.(md|markdown)$/i.test(a.workspace_path ?? '');

  async function openArtifactPreview(a: ArtifactRec) {
    previewArt = a;
    previewText = '';
    previewErr = '';
    if (isTextArt(a)) {
      previewLoading = true;
      try {
        const r = await fetch(W.artifactContentUrl(a.id), { credentials: 'same-origin' });
        if (!r.ok) throw new Error('Could not load artifact');
        previewText = await r.text();
      } catch (e) {
        previewErr = e instanceof Error ? e.message : 'Could not load artifact';
      } finally {
        previewLoading = false;
      }
    }
  }

  $effect(() => {
    const aid = artifactQuery;
    if (!aid || !artifacts.length) return;
    const hit = artifacts.find((a) => a.id === aid);
    if (hit && previewArt?.id !== hit.id) {
      void untrack(() => openArtifactPreview(hit));
    }
  });

  async function saveArtRename() {
    const r = artRename;
    artRename = null;
    if (!r || !r.title.trim()) return;
    try {
      const updated = await W.patchArtifact(r.id, { title: r.title.trim() });
      artifacts = artifacts.map((x) => (x.id === r.id ? { ...x, ...updated } : x));
      if (previewArt?.id === r.id) previewArt = { ...previewArt, ...updated };
      toast('Artifact renamed');
    } catch (e) { toast(W.errMsg(e), 'bad'); }
  }

  async function confirmDeleteArt() {
    const a = artDel;
    artDel = null;
    if (!a) return;
    try {
      await W.deleteArtifact(a.id);
      artifacts = artifacts.filter((x) => x.id !== a.id);
      if (previewArt?.id === a.id) previewArt = null;
      toast('Artifact deleted');
    } catch (e) { toast(W.errMsg(e), 'bad'); }
  }

  // ---- Project Settings save ----------------------------------------------------------------------------------
  const workReadyModels = $derived(w2.models.filter((m) => m.work_ready));
  const modeOptions = $derived([
    { value: '', label: 'Inherit from profile', disabled: false },
    ...MODES.map((m) => ({ value: m, label: MODE_LABEL[m], disabled: !modeAllowed(m) }))
  ]);
  const modelOptions = $derived([
    { value: '', label: 'Inherit from profile' },
    ...workReadyModels.map((m) => ({ value: m.id, label: modelDisplay(m) }))
  ]);
  const roleModelOptions = $derived([
    { value: '', label: 'Same as orchestrator' },
    ...workReadyModels.map((m) => ({ value: m.id, label: modelDisplay(m) }))
  ]);
  const SUBAGENT_ROLES = ['subagent', 'research', 'coding', 'review'] as const;

  const dirty = $derived(phase === 'ready' && snap() !== base);
  let saving = $state(false);
  let saveErr = $state('');
  async function save(e: SubmitEvent) {
    e.preventDefault();
    if (!p) return;
    saving = true;
    saveErr = '';
    try {
      const n = await W.updateProject(p.id, {
        ...f,
        name: f.name.trim(),
        permission_mode: mode,
        model_prefs: cleanModels(models)
      });
      fill({ ...p, ...n });
      upsertProject(p!);
      w2.title = p!.name;
      toast('Project saved');
    } catch (x) { saveErr = W.errMsg(x); } finally { saving = false; }
  }

  // ---- decisions ----------------------------------------------------------------------------------------------
  let dOpen = $state(false), dT = $state(''), dD = $state(''), dR = $state(''), dErr = $state('');
  async function addDecision(e: SubmitEvent) {
    e.preventDefault(); dErr = '';
    try { decisions = [await W.addDecision(prj, { title: dT.trim(), decision: dD.trim(), rationale: dR.trim() || undefined }), ...decisions]; dOpen = false; dT = dD = dR = ''; }
    catch (x) { dErr = W.errMsg(x); }
  }
  async function setDecision(d: DecisionRec, status: string) {
    try { const n = await W.updateDecision(d.id, { status }); decisions = decisions.map((x) => (x.id === d.id ? { ...x, ...n } : x)); } catch (x) { toast(W.errMsg(x), 'bad'); }
  }
  let dDel = $state<DecisionRec | null>(null);
  async function delDecision() { const d = dDel; dDel = null; if (!d) return; try { await W.deleteDecision(d.id); decisions = decisions.filter((x) => x.id !== d.id); } catch (x) { toast(W.errMsg(x), 'bad'); } }
  const DSTATUS: Record<string, string> = { proposed: 'Proposed', active: 'In effect', superseded: 'Superseded', rejected: 'Rejected' };
  const FGROUPS: [string, string][] = [['verified', 'Verified'], ['conflicting', 'Conflicting'], ['assumption', 'Assumptions'], ['open', 'Open questions']];

  let archive = $state(false);
  let purgeConfirm = $state(false);
  async function doArchive() {
    if (!p) return;
    try { await W.updateProject(p.id, { status: 'archived' }); dropProject(p.id); toast(`${plainTitle(p.name)} archived`); goto('/work'); } catch (x) { toast(W.errMsg(x), 'bad'); }
    archive = false;
  }
  async function doUnarchive() {
    if (!p) return;
    try {
      const updated = await W.updateProject(p.id, { status: 'active' });
      fill({ ...p, ...updated });
      upsertProject(updated);
      toast(`${plainTitle(p.name)} restored`);
    } catch (x) { toast(W.errMsg(x), 'bad'); }
  }
  async function doPurge() {
    if (!p) return;
    try {
      await W.deleteProject(p.id, true);
      dropProject(p.id);
      toast(`${plainTitle(p.name)} deleted`);
      purgeConfirm = false;
      goto('/work');
    } catch (x) { toast(W.errMsg(x), 'bad'); }
  }

  const SECTIONS = [
    ['conversations', 'Conversations'],
    ['files', 'Files'],
    ['artifacts', 'Artifacts'],
    ['about', 'Settings & Brief'],
    ['knowledge', 'Knowledge'],
    ['decisions', 'Decisions'],
    ['findings', 'Findings'],
    ['memory', 'Memory'],
    ['history', 'Task history'],
    ['archive', 'Archive']
  ];
</script>

<div class="set">
  {#if phase === 'loading'}
    <p class="small muted" role="status">Loading the project…</p>
  {:else if phase === 'missing'}
    <div class="empty-err"><h1>This project does not exist</h1><p class="muted"><a href="/work">Back to Work</a></p></div>
  {:else if phase === 'error'}
    <div class="notice bad" role="alert"><div>{loadErr}</div></div>
  {:else if p}
    <nav class="toc" aria-label="Sections">
      {#each SECTIONS as [id, l] (id)}
        <a href={`#${id}`} onclick={(e) => { e.preventDefault(); jumpHash(id); }}>{l}</a>
      {/each}
    </nav>

    <div class="body">
      <!-- Top Workspace Header -->
      <header class="ws-head">
        <div class="ws-title-row">
          {#if titleEditing}
            <!-- svelte-ignore a11y_autofocus -->
            <input
              class="input ws-title-in"
              bind:value={titleDraft}
              maxlength="160"
              aria-label="Project name"
              autofocus
              onkeydown={(e) => { if (e.key === 'Enter') saveTitleInline(); else if (e.key === 'Escape') titleEditing = false; }}
              onblur={saveTitleInline}
            />
          {:else}
            <h1 class="ws-h1">{plainTitle(p.name)}</h1>
            <button type="button" class="btn ghost icon sm" onclick={() => { titleDraft = plainTitle(p!.name); titleEditing = true; }} aria-label="Rename project" title="Rename project">
              <Icon name="edit" size={14} />
            </button>
          {/if}
          {#if p.status === 'archived'}
            <span class="chip warn">Archived</span>
          {/if}
        </div>

        <div class="ws-actions">
          {#if canPin}
            <button type="button" class="btn sm" class:pin-on={!!p.pinned} onclick={togglePinProj} aria-pressed={!!p.pinned}>
              <Icon name="pin" size={14} />
              <span>{p.pinned ? 'Pinned' : 'Pin'}</span>
            </button>
          {/if}
          {#if chatEnabled}
            <button type="button" class="btn sm" onclick={startNewChatInProject}>
              <Icon name="edit" size={14} />
              <span>New Chat</span>
            </button>
          {/if}
          <button type="button" class="btn primary sm" onclick={startNewWorkInProject}>
            <Icon name="work" size={14} />
            <span>New Work</span>
          </button>
        </div>
      </header>

      {#if p.brief}
        <div class="ws-brief muted"><Markdown text={p.brief} /></div>
      {/if}

      <!-- Quick Work Prompt + In-Project Search -->
      <div class="ws-bars">
        <form class="quick-work" onsubmit={submitQuickPrompt}>
          <input
            type="text"
            class="input"
            bind:value={quickPrompt}
            placeholder={`Start a Work task in ${plainTitle(p.name)}…`}
            aria-label="Quick Work task prompt"
          />
          <button type="submit" class="btn primary sm" disabled={!quickPrompt.trim() || quickBusy}>
            <Icon name="arrowup" size={14} />
            <span>{quickBusy ? 'Starting…' : 'Start'}</span>
          </button>
        </form>

        <div class="proj-search">
          <div class="ps-in">
            <Icon name="search" size={14} />
            <input
              type="search"
              bind:value={searchQ}
              placeholder="Search conversations, files, artifacts, knowledge…"
              aria-label="Search within project"
            />
          </div>
          {#if searchQ.trim()}
            <div class="ps-results" role="region" aria-label="Project search results">
              {#if searchLoading}
                <p class="tiny muted ps-msg">Searching…</p>
              {:else if !searchResults.length}
                <p class="tiny muted ps-msg">No matches in this project.</p>
              {:else}
                <ul>
                  {#each searchResults as hit (`${hit.kind}:${hit.id}`)}
                    <li>
                      <button type="button" class="ps-hit" onclick={() => openSearchHit(hit)}>
                        <span class="ps-kind">{hit.kind}</span>
                        <span class="ps-main">
                          <strong>{plainTitle(hit.title) || hit.title}</strong>
                          {#if hit.snippet}<span class="tiny muted">{hit.snippet}</span>{/if}
                        </span>
                      </button>
                    </li>
                  {/each}
                </ul>
              {/if}
            </div>
          {/if}
        </div>
      </div>

      <!-- Structured Workspace Tabs -->
      <div class="ws-tabs" role="tablist" aria-label="Workspace views">
        {#each [
          ['all', 'All'],
          ['conversations', `Conversations (${projectConvs.length})`],
          ['files', `Files & Artifacts (${artifacts.length})`],
          ['settings', 'Instructions & Settings'],
          ['knowledge', 'Knowledge & Memory'],
          ['runs', `Runs (${runs.length})`]
        ] as [tid, tlbl] (tid)}
          <button
            type="button"
            role="tab"
            class="ws-tab"
            class:on={activeTab === tid}
            aria-selected={activeTab === tid}
            onclick={() => (activeTab = tid as WorkspaceTab)}
          >
            {tlbl}
          </button>
        {/each}
      </div>

      <!-- Conversations Section (Unified Chat + Work) -->
      {#if showSection('conversations')}
        <section id="conversations">
          <div class="sh">
            <h2>Conversations</h2>
            <div class="seg" role="group" aria-label="Filter conversations">
              {#each [['all', 'All'], ['work', 'Work'], ['chat', 'Chat']] as [k, l] (k)}
                <button type="button" class="seg-btn" class:on={convFilter === k} onclick={() => (convFilter = k as 'all' | 'work' | 'chat')}>{l}</button>
              {/each}
            </div>
          </div>

          {#if listErr.convs}
            <p class="small err">{listErr.convs}</p>
          {:else if convsLoading && !projectConvs.length}
            <p class="small muted">Loading conversations…</p>
          {:else if !shownConvs.length}
            <p class="small muted">No conversations in this project yet. Start a Chat or Work task above, or drag one from Recents.</p>
          {:else}
            <ul class="rows conv-rows">
              {#each shownConvs as c (`${c.kind}:${c.id}`)}
                <li>
                  {#if renConv?.id === c.id && renConv.kind === c.kind}
                    <!-- svelte-ignore a11y_autofocus -->
                    <input
                      class="input ren-in"
                      bind:value={renConv.title}
                      maxlength="200"
                      autofocus
                      onkeydown={(e) => { if (e.key === 'Enter') saveConvRename(); else if (e.key === 'Escape') renConv = null; }}
                      onblur={saveConvRename}
                    />
                  {:else}
                    <Icon name={c.kind === 'work' ? 'work' : 'chat'} size={15} />
                    <a class="nm" href={c.kind === 'work' ? `/work/c/${encodeURIComponent(c.id)}` : `/chat/${encodeURIComponent(c.id)}`}>
                      {plainTitle(c.title) || 'Untitled'}
                    </a>
                    {#if c.running}<span class="chip info">Running</span>{/if}
                    {#if c.pinned}<span class="chip">Pinned</span>{/if}
                    <span class="tiny muted">{day(c.last_active_at ?? c.updated_at ?? c.created_at)}</span>
                    <div class="row-acts">
                      {#if canPin}
                        <button type="button" class="btn ghost icon sm" onclick={() => togglePinConv(c)} aria-label={c.pinned ? 'Unpin' : 'Pin'} title={c.pinned ? 'Unpin' : 'Pin'}>
                          <Icon name="pin" size={14} />
                        </button>
                      {/if}
                      <button type="button" class="btn ghost icon sm" onclick={() => (renConv = { id: c.id, kind: c.kind, title: plainTitle(c.title) })} aria-label="Rename" title="Rename">
                        <Icon name="edit" size={14} />
                      </button>
                      <button type="button" class="btn ghost icon sm" onclick={() => (moveConvTarget = c)} aria-label="Move conversation" title="Move to project / Remove">
                        <Icon name="folder" size={14} />
                      </button>
                      <button type="button" class="btn ghost icon sm" disabled={!!c.running} onclick={() => (delConvTarget = c)} aria-label="Delete" title="Delete">
                        <Icon name="trash" size={14} />
                      </button>
                    </div>
                  {/if}
                </li>
              {/each}
            </ul>
          {/if}
        </section>
      {/if}

      <!-- Files & Inline Artifact Preview -->
      {#if showSection('files')}
        <section id="files">
          <h2>Files</h2>
          <p class="hint">The project's workspace: what the agents write and run in, shared by its conversations.</p>
          <div class="filesbox"><FilesPanel owner={{ project: p.id }} label={`Workspace of ${plainTitle(p.name)}`} back /></div>
        </section>

        <section id="artifacts">
          <h2>Artifacts</h2>
          {#if listErr.artifacts}
            <p class="small err">{listErr.artifacts}</p>
          {:else if !artifacts.length}
            <p class="small muted">Reports, documents and data produced in this project appear here.</p>
          {:else}
            <ul class="rows">
              {#each artifacts as a (a.id)}
                <li class:sel-row={previewArt?.id === a.id}>
                  {#if artRename?.id === a.id}
                    <!-- svelte-ignore a11y_autofocus -->
                    <input
                      class="input ren-in"
                      bind:value={artRename.title}
                      maxlength="300"
                      autofocus
                      onkeydown={(e) => { if (e.key === 'Enter') saveArtRename(); else if (e.key === 'Escape') artRename = null; }}
                      onblur={saveArtRename}
                    />
                  {:else}
                    <Icon name="file" size={15} />
                    <button type="button" class="art-open nm" onclick={() => openArtifactPreview(a)}>
                      {artifactName(a.title, a.workspace_path)}
                    </button>
                    <span class="small muted">{[a.size != null ? bytes(a.size) : '', day(a.created_at)].filter(Boolean).join(', ')}</span>
                    <div class="row-acts">
                      <button type="button" class="btn ghost icon sm" onclick={() => (artRename = { id: a.id, title: a.title })} aria-label="Rename artifact" title="Rename">
                        <Icon name="edit" size={14} />
                      </button>
                      <a class="btn ghost icon sm" href={W.artifactContentUrl(a.id)} download aria-label={`Download ${artifactName(a.title, a.workspace_path)}`} title="Download">
                        <Icon name="download" size={14} />
                      </a>
                      <button type="button" class="btn ghost icon sm" onclick={() => (artDel = a)} aria-label="Delete artifact" title="Delete">
                        <Icon name="trash" size={14} />
                      </button>
                    </div>
                  {/if}
                </li>
              {/each}
            </ul>

            {#if previewArt}
              <div class="art-preview">
                <div class="art-pv-hd">
                  <strong>{artifactName(previewArt.title, previewArt.workspace_path)}</strong>
                  <div class="art-pv-acts">
                    <a class="btn sm" href={W.artifactContentUrl(previewArt.id)} download><Icon name="download" size={13} /> Download</a>
                    <button type="button" class="btn ghost icon sm" onclick={() => (previewArt = null)} aria-label="Close preview"><Icon name="x" size={14} /></button>
                  </div>
                </div>
                <div class="art-pv-body">
                  {#if previewLoading}
                    <p class="small muted">Loading preview…</p>
                  {:else if previewErr}
                    <p class="small err">{previewErr}</p>
                  {:else if isTextArt(previewArt)}
                    {#if isMarkdownArt(previewArt)}
                      <Markdown text={previewText} />
                    {:else}
                      <pre class="art-pre">{previewText}</pre>
                    {/if}
                  {:else if isImageArt(previewArt)}
                    <img class="art-img" src={W.artifactPreviewUrl(previewArt.id)} alt={artifactName(previewArt.title, previewArt.workspace_path)} />
                  {:else}
                    <iframe class="art-frame" sandbox="" src={W.artifactPreviewUrl(previewArt.id)} title={artifactName(previewArt.title, previewArt.workspace_path)}></iframe>
                  {/if}
                </div>
              </div>
            {/if}
          {/if}
        </section>
      {/if}

      <!-- Instructions & Settings -->
      {#if showSection('settings')}
        <form id="project-form" onsubmit={save}>
          <section id="about">
            <h2>Instructions &amp; Settings</h2>
            <div class="field"><label for="pj-name">Name</label><input id="pj-name" class="input" bind:value={f.name} maxlength="160" required /></div>
            <div class="field"><label for="pj-brief">Brief</label><textarea id="pj-brief" class="input" rows="3" bind:value={f.brief} placeholder="What the project is for"></textarea></div>
            <div class="field"><label for="pj-obj">Objectives</label><textarea id="pj-obj" class="input" rows="3" bind:value={f.objectives} placeholder="What done looks like"></textarea></div>
            <div class="field"><label for="pj-ins">Instructions</label><textarea id="pj-ins" class="input" rows="4" bind:value={f.instructions} placeholder="Added to the profile's instructions for every conversation in this project"></textarea></div>

            <div class="two-cols">
              <div class="field">
                <label for="pj-mode">Permission mode</label>
                {#if SelectComp}
                  <SelectComp
                    id="pj-mode"
                    value={mode ?? ''}
                    options={modeOptions}
                    placeholder="Inherit from profile"
                    ariaLabel="Permission mode"
                    onchange={(v: string) => { mode = v ? (v as Mode) : null; }}
                  />
                {:else}
                  <select id="pj-mode" class="input" value={mode ?? ''} onchange={(e) => { const v = (e.currentTarget as HTMLSelectElement).value; mode = v ? (v as Mode) : null; }}>
                    {#each modeOptions as opt (opt.value)}
                      <option value={opt.value} disabled={opt.disabled}>{opt.label}</option>
                    {/each}
                  </select>
                {/if}
              </div>

              <div class="field">
                <label for="pj-orch">Orchestrator model</label>
                {#if SelectComp}
                  <SelectComp
                    id="pj-orch"
                    value={models.orchestrator ?? ''}
                    options={modelOptions}
                    searchable={workReadyModels.length > 6}
                    placeholder="Inherit from profile"
                    ariaLabel="Orchestrator model"
                    onchange={(v: string) => { models = { ...models, orchestrator: v || undefined }; }}
                  />
                {:else}
                  <select id="pj-orch" class="input" value={models.orchestrator ?? ''} onchange={(e) => { const v = (e.currentTarget as HTMLSelectElement).value; models = { ...models, orchestrator: v || undefined }; }}>
                    {#each modelOptions as opt (opt.value)}
                      <option value={opt.value}>{opt.label}</option>
                    {/each}
                  </select>
                {/if}
              </div>
            </div>

            <details class="adv-roles">
              <summary>Advanced subagent role routing</summary>
              <p class="hint">Optionally pin specific models for subagent roles inside this project.</p>
              <div class="role-grid">
                {#each SUBAGENT_ROLES as role (role)}
                  <div class="field">
                    <label for={`pj-role-${role}`}>{ROLE_LABEL[role] ?? role}</label>
                    {#if SelectComp}
                      <SelectComp
                        id={`pj-role-${role}`}
                        value={models[role] ?? ''}
                        options={roleModelOptions}
                        searchable={workReadyModels.length > 6}
                        placeholder="Same as orchestrator"
                        ariaLabel={`${ROLE_LABEL[role] ?? role} model`}
                        onchange={(v: string) => { models = { ...models, [role]: v || undefined }; }}
                      />
                    {:else}
                      <select
                        id={`pj-role-${role}`}
                        class="input"
                        value={models[role] ?? ''}
                        onchange={(e) => { const v = (e.currentTarget as HTMLSelectElement).value; models = { ...models, [role]: v || undefined }; }}
                      >
                        {#each roleModelOptions as opt (opt.value)}
                          <option value={opt.value}>{opt.label}</option>
                        {/each}
                      </select>
                    {/if}
                  </div>
                {/each}
              </div>
            </details>
          </section>
        </form>

        {#if dirty || saving || saveErr}
          <div class="savebar">
            {#if saveErr}<span class="err">{saveErr}</span>{:else if dirty}<span class="small muted">Unsaved changes</span>{/if}
            <button class="btn" type="button" disabled={!dirty || saving} onclick={() => p && fill(p)}>Discard</button>
            <button class="btn primary" type="submit" form="project-form" disabled={!dirty || saving || !f.name.trim()}>{saving ? 'Saving…' : 'Save changes'}</button>
          </div>
        {/if}
      {/if}

      <!-- Knowledge, Decisions, Findings, Memory -->
      {#if showSection('knowledge')}
        <section id="knowledge"><h2>Knowledge</h2><KnowledgeList owner={{ project: p.id }} name="this project" /></section>

        <section id="decisions">
          <div class="sh"><h2>Decisions</h2><button class="btn ghost sm" onclick={() => { dErr = ''; dOpen = true; }}><Icon name="plus" size={14} /> Record a decision</button></div>
          {#if listErr.decisions}<p class="small err">{listErr.decisions}</p>
          {:else if !decisions.length}<p class="small muted">Decisions recorded here are given to the agents in every conversation of the project.</p>
          {:else}
            <ul class="rows">{#each decisions as d (d.id)}
              <li><div class="tx"><strong>{plainTitle(d.title)}</strong><Markdown text={d.decision} />{#if d.rationale}<div class="small muted"><Markdown text={d.rationale} /></div>{/if}</div>
                <label class="sr-only" for={`ds-${d.id}`}>Status of {plainTitle(d.title)}</label>
                <select id={`ds-${d.id}`} class="input st" value={d.status} onchange={(e) => setDecision(d, (e.currentTarget as HTMLSelectElement).value)}>
                  {#each Object.entries(DSTATUS) as [k, l] (k)}<option value={k}>{l}</option>{/each}</select>
                <button class="btn ghost icon sm" onclick={() => (dDel = d)} aria-label={`Delete decision ${plainTitle(d.title)}`} title="Delete"><Icon name="trash" size={14} /></button></li>
            {/each}</ul>
          {/if}
        </section>

        <section id="findings">
          <h2>Findings</h2>
          {#if listErr.findings}<p class="small err">{listErr.findings}</p>
          {:else if !findings.length}<p class="small muted">Claims the agents checked, with their status, appear here.</p>
          {:else}{#each FGROUPS as [k, l] (k)}{@const g = findings.filter((x) => x.status === k)}{#if g.length}<h3>{l}</h3><ul class="plain">{#each g as x (x.id)}<li><Markdown text={x.claim} />{#if x.notes}<div class="small muted"><Markdown text={x.notes} /></div>{/if}</li>{/each}</ul>{/if}{/each}{/if}
        </section>

        <section id="memory"><h2>Memory</h2><MemoryList profileId={p.profile_id} projectId={p.id} /></section>
      {/if}

      <!-- Task history & Archive -->
      {#if showSection('runs')}
        <section id="history">
          <h2>Task history</h2>
          {#if listErr.runs}<p class="small err">{listErr.runs}</p>
          {:else if !runs.length}<p class="small muted">Runs in this project's conversations are listed here.</p>
          {:else}<ul class="rows">{#each runs as r (r.id)}<li><StatusMark status={r.status} bare /><a class="nm" href={`/work/c/${r.conversation_id}`}>{plainTitle(r.title) || 'Untitled run'}</a>
            <span class="small muted">{[day(r.started_at ?? r.created_at), duration(r.used_wall_ms ?? elapsed(r.started_at, r.finished_at) ?? undefined)].filter(Boolean).join(', ')}</span></li>{/each}</ul>{/if}
        </section>
      {/if}

      {#if showSection('settings')}
        <section id="archive">
          <h2>Archive &amp; Delete</h2>
          <p class="hint">Archiving takes the project and its conversations out of the sidebar. Deleting permanently removes all project data.</p>
          <div class="row">
            {#if p.status === 'archived'}
              <button type="button" class="btn" onclick={doUnarchive}><Icon name="refresh" size={14} /> Restore project</button>
            {:else}
              <button type="button" class="btn" onclick={() => (archive = true)}><Icon name="archive" size={14} /> Archive project…</button>
            {/if}
            <button type="button" class="btn danger" onclick={() => (purgeConfirm = true)}><Icon name="trash" size={14} /> Delete project…</button>
          </div>
        </section>
      {/if}
    </div>
  {/if}
</div>

<Modal bind:open={dOpen} title="Record a decision">
  <form id="dec-form" onsubmit={addDecision}>
    <div class="field"><label for="dc-t">Title</label><input id="dc-t" class="input" bind:value={dT} maxlength="200" required /></div>
    <div class="field"><label for="dc-d">Decision</label><textarea id="dc-d" class="input" rows="3" bind:value={dD} required></textarea></div>
    <div class="field"><label for="dc-r">Why <span class="muted">(optional)</span></label><textarea id="dc-r" class="input" rows="3" bind:value={dR}></textarea></div>
    {#if dErr}<p class="err" role="alert">{dErr}</p>{/if}
  </form>
  {#snippet footer()}<button class="btn" onclick={() => (dOpen = false)}>Cancel</button><button class="btn primary" type="submit" form="dec-form" disabled={!dT.trim() || !dD.trim()}>Record decision</button>{/snippet}
</Modal>

<Modal open={!!dDel} title="Delete this decision?">
  <p>“{plainTitle(dDel?.title)}” will no longer be given to the agents. To keep it on record, set it to Superseded instead.</p>
  {#snippet footer()}<button class="btn" onclick={() => (dDel = null)}>Cancel</button><button class="btn danger solid" onclick={delDecision}>Delete decision</button>{/snippet}
</Modal>

<Modal open={!!moveConvTarget} title="Move conversation">
  {#if moveConvTarget}
    <p class="small muted">Choose another project for “{plainTitle(moveConvTarget.title) || 'Untitled'}”, or remove it from this project.</p>
    <div class="move-list">
      {#each otherProjects as op (op.id)}
        <button type="button" class="btn" onclick={() => moveConv(moveConvTarget!, op.id)}>
          <Icon name="folder" size={14} />
          <span>{plainTitle(op.name)}</span>
        </button>
      {/each}
      <button type="button" class="btn" onclick={() => moveConv(moveConvTarget!, null)}>
        <Icon name="x" size={14} />
        <span>Remove from project (standalone)</span>
      </button>
    </div>
  {/if}
  {#snippet footer()}<button class="btn" onclick={() => (moveConvTarget = null)}>Cancel</button>{/snippet}
</Modal>

<Modal open={!!delConvTarget} title="Delete this conversation?">
  <p>“{plainTitle(delConvTarget?.title)}” and all of its messages and attachments will be deleted from this server. This cannot be undone.</p>
  {#snippet footer()}<button class="btn" onclick={() => (delConvTarget = null)}>Cancel</button><button class="btn danger solid" onclick={confirmDeleteConv}>Delete conversation</button>{/snippet}
</Modal>

<Modal open={!!artDel} title="Delete this artifact?">
  <p>“{artDel ? artifactName(artDel.title, artDel.workspace_path) : ''}” will be deleted from this project.</p>
  {#snippet footer()}<button class="btn" onclick={() => (artDel = null)}>Cancel</button><button class="btn danger solid" onclick={confirmDeleteArt}>Delete artifact</button>{/snippet}
</Modal>

<Modal bind:open={archive} title="Archive this project?">
  <p><strong>{plainTitle(p?.name)}</strong> and its conversations leave the sidebar. Its files, knowledge, decisions and findings stay on the server.</p>
  {#snippet footer()}<button class="btn" onclick={() => (archive = false)}>Cancel</button><button class="btn primary" onclick={doArchive}>Archive project</button>{/snippet}
</Modal>

<Modal bind:open={purgeConfirm} title="Delete this project permanently?">
  <p><strong>{plainTitle(p?.name)}</strong>, its workspace, knowledge, decisions, findings and conversations will be deleted from this server. This cannot be undone.</p>
  {#snippet footer()}<button class="btn" onclick={() => (purgeConfirm = false)}>Cancel</button><button class="btn danger solid" onclick={doPurge}>Delete project</button>{/snippet}
</Modal>

<style>
  .set { position: relative; display: flex; gap: 32px; width: min(1100px, 100%); margin: 0 auto; padding: 20px 24px 64px; box-sizing: border-box; }
  .toc { position: sticky; top: 16px; align-self: flex-start; display: grid; gap: 1px; width: 164px; flex: none; }
  .toc a { padding: 5px 10px; border-radius: var(--radius-sm); color: var(--fg-2); text-decoration: none; font-size: 13px; }
  .toc a:hover { background: var(--hover); color: var(--fg); }
  .body { flex: 1; min-width: 0; max-width: 760px; }

  .ws-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 6px; }
  .ws-title-row { display: flex; align-items: center; gap: 6px; min-width: 0; flex: 1; }
  .ws-h1 { font-size: 22px; margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ws-title-in { font-size: 20px; font-weight: 600; max-width: 420px; }
  .ws-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .pin-on { border-color: var(--accent); color: var(--accent); }
  .ws-brief { font-size: 13.5px; margin-bottom: 12px; }
  .ws-brief :global(p) { margin: 0; }

  .ws-bars { display: grid; gap: 8px; margin-bottom: 14px; }
  .quick-work { display: flex; gap: 8px; align-items: center; }
  .quick-work .input { flex: 1; min-width: 0; }

  .proj-search { position: relative; }
  .ps-in { display: flex; align-items: center; gap: 8px; padding: 0 10px; min-height: 34px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); color: var(--fg-muted); }
  .ps-in:focus-within { border-color: var(--accent); }
  .ps-in input { all: unset; flex: 1; min-width: 0; font-size: 13.5px; color: var(--fg); }
  .ps-results { margin-top: 6px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); max-height: 260px; overflow-y: auto; }
  .ps-results ul { list-style: none; margin: 0; padding: 4px; display: grid; gap: 2px; }
  .ps-msg { margin: 0; padding: 10px 12px; }
  .ps-hit { all: unset; box-sizing: border-box; width: 100%; display: flex; align-items: flex-start; gap: 8px; padding: 6px 8px; border-radius: 6px; cursor: pointer; font-size: 13px; }
  .ps-hit:hover { background: var(--hover); }
  .ps-kind { font-size: 11px; text-transform: uppercase; color: var(--fg-muted); background: var(--bg-2); padding: 1px 6px; border-radius: 4px; flex: none; margin-top: 2px; }
  .ps-main { display: grid; gap: 1px; min-width: 0; }

  .ws-tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--border); margin-bottom: 4px; overflow-x: auto; }
  .ws-tab { all: unset; box-sizing: border-box; padding: 8px 12px; font-size: 13px; font-weight: 500; color: var(--fg-muted); cursor: pointer; border-bottom: 2px solid transparent; white-space: nowrap; }
  .ws-tab:hover { color: var(--fg); }
  .ws-tab.on { color: var(--fg); border-bottom-color: var(--accent); }

  section { padding: 20px 0; border-bottom: 1px solid var(--border); scroll-margin-top: 12px; }
  .body > section:last-child { border-bottom: 0; }
  h2 { font-size: 16px; margin-bottom: 10px; }
  h3 { font-size: 14px; margin: 10px 0 4px; }
  .sh { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
  .sh h2 { margin-bottom: 0; }

  .seg { display: inline-flex; gap: 2px; background: var(--bg-2); padding: 2px; border-radius: var(--radius-sm); }
  .seg-btn { all: unset; font-size: 12px; padding: 3px 10px; border-radius: 6px; color: var(--fg-muted); cursor: pointer; }
  .seg-btn.on { background: var(--card-bg); color: var(--fg); font-weight: 500; }

  .filesbox { position: relative; height: 340px; display: flex; flex-direction: column; border: 1px solid var(--border); border-radius: var(--radius); overflow: auto; overscroll-behavior: contain; }
  .rows { list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--border); }
  .rows li { display: flex; align-items: center; gap: 10px; min-height: 38px; padding: 6px 4px; border-bottom: 1px solid var(--border); font-size: 14px; }
  .rows li.sel-row { background: var(--hover); }
  .rows li > :global(svg) { flex: none; color: var(--fg-muted); }
  .rows .tx { flex: 1; min-width: 0; }
  .rows .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--fg); text-decoration: none; }
  .rows a.nm:hover { text-decoration: underline; }
  .art-open { all: unset; cursor: pointer; text-align: left; }
  .art-open:hover { text-decoration: underline; }
  .rows .st { width: auto; min-height: 30px; padding: 2px 6px; font-size: 13px; flex: none; }
  .row-acts { display: flex; align-items: center; gap: 2px; flex: none; }
  .ren-in { flex: 1; min-height: 30px; font-size: 13.5px; }

  .art-preview { margin-top: 12px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--surface); overflow: hidden; }
  .art-pv-hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 12px; border-bottom: 1px solid var(--border); background: var(--bg-2); font-size: 13.5px; }
  .art-pv-acts { display: flex; align-items: center; gap: 4px; }
  .art-pv-body { padding: 14px; max-height: 440px; overflow: auto; }
  .art-pre { margin: 0; font-family: var(--mono); font-size: 12.5px; white-space: pre-wrap; overflow-wrap: anywhere; }
  .art-img { max-width: 100%; height: auto; display: block; border-radius: 6px; }
  .art-frame { width: 100%; height: 380px; border: 0; background: #fff; border-radius: 6px; }

  .two-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .adv-roles { margin-top: 6px; border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 8px 12px; background: var(--surface); }
  .adv-roles summary { cursor: pointer; font-size: 13.5px; font-weight: 500; color: var(--fg); }
  .adv-roles .hint { margin: 6px 0 10px; }
  .role-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 12px; }
  .role-grid .field { margin-bottom: 4px; }

  .move-list { display: grid; gap: 6px; margin-top: 8px; }
  .move-list button { justify-content: flex-start; }

  .plain { margin: 0; padding-left: 20px; display: grid; gap: 4px; font-size: 14px; }
  .savebar { position: sticky; bottom: 0; z-index: 5; display: flex; align-items: center; justify-content: flex-end; gap: 8px; padding: 10px 0; background: var(--bg); border-top: 1px solid var(--border); margin-top: -1px; }
  .savebar span { margin-right: auto; }
  @media (max-width: 1000px) { .toc { display: none; } .set { padding: 16px 16px 64px; } }
  @media (max-width: 640px) { .two-cols, .role-grid { grid-template-columns: 1fr; } }
</style>
