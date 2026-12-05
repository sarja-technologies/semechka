<script lang="ts">
  // Semechka Work landing page & ?c= conversation host.
  // - With ?c=<cid>: mounts WorkConversation cleanly with ?m= highlight and ?artifact= deep-linking.
  // - Without ?c=: renders the centered Work landing page (heading, rounded composer, attached secondary bar,
  //   honest plugins/runtime status, and contextual suggestions from /api/work/v2/suggestions).
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { tick, untrack } from 'svelte';
  import { ApiError } from '$lib/api';
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import WorkComposer from '$lib/components/work2/WorkComposer.svelte';
  import ComposerControls from '$lib/components/work2/ComposerControls.svelte';
  import WorkConversation from '$lib/components/work2/WorkConversation.svelte';
  import FilesPanel from '$lib/components/work2/FilesPanel.svelte';
  import { plainTitle } from '$lib/mdfix';
  import { isTemporary } from '$lib/work2/errors';
  import { titleFrom } from '$lib/work2/format';
  import { gate } from '$lib/work2/gate.svelte';
  import { leave } from '$lib/work2/handoff';
  import { panel, showTab } from '$lib/work2/panel.svelte';
  import { permissionState } from '$lib/work2/setting';
  import {
    activeProfile, loadCapabilities, loadSuggestions, openProject,
    selectProfile, toggleOpen, upsertConversation, upsertProfile, upsertProject, w2
  } from '$lib/work2/store.svelte';
  import * as W from '$lib/work2/client';
  import type { Delivery, Mode, ModelPrefs, Project, ResearchPrefs } from '$lib/work2/types';

  // ---- URL query state (?c=, ?m=, ?artifact=, ?project=, ?model=, ?skill=, ?mcp=, ?new=) ----
  const cid = $derived(page.url.searchParams.get('c') || null);
  const highlightMsgId = $derived(page.url.searchParams.get('m') || null);
  const artifactParam = $derived(page.url.searchParams.get('artifact') || null);
  const modelParam = $derived(page.url.searchParams.get('model') || null);
  const skillParam = $derived(page.url.searchParams.get('skill') || null);
  const mcpParam = $derived(page.url.searchParams.get('mcp') || null);

  // Handle ?artifact= inside an active ?c= conversation
  $effect(() => {
    const activeCid = cid;
    const aid = artifactParam;
    if (!activeCid || !aid) return;
    let alive = true;
    const applyArtifact = () => {
      if (!alive) return;
      panel.fromLink = true;
      showTab('artifacts', { artifact: aid, deep: true });
    };
    void tick().then(applyArtifact);
    const t = setTimeout(applyArtifact, 120);
    return () => { alive = false; clearTimeout(t); };
  });

  // Handle standalone ?artifact= without ?c= (resolve to its conversation or project)
  $effect(() => {
    const activeCid = cid;
    const aid = artifactParam;
    if (activeCid || !aid || !w2.profilesLoaded) return;
    let alive = true;
    W.artifact(aid).then((art) => {
      if (!alive) return;
      if (art.conversation_id) {
        void goto(`/work?c=${encodeURIComponent(art.conversation_id)}&artifact=${encodeURIComponent(art.id)}`, { replaceState: true });
      } else if (art.project_id) {
        projectId = art.project_id;
      }
    }).catch(() => { /* ignore missing artifact */ });
    return () => { alive = false; };
  });

  // Handle ?m= message highlight directly via WorkConversation's highlightMsgId prop.
  // ---- Landing page state -----------------------------------------------------------------------------------------
  const prof = $derived(activeProfile());
  let projectId = $state<string | null>(null);
  let mode = $state<Mode | null>(null);
  let overrides = $state<ModelPrefs>({});
  let researchPrefs = $state<ResearchPrefs | null>(null);
  let composer = $state<{ focus: () => void; setText: (t: string) => void; openFiles: (to?: 'conversation' | 'knowledge') => void } | undefined>();
  let retry = $state(0);

  $effect(() => {
    if (!cid && composer && matchMedia('(min-width: 900px)').matches) composer.focus();
  });

  $effect(() => {
    void page.url.searchParams.get('new');
    const next = page.url.searchParams.get('project') || null;
    if (next !== null && next === untrack(() => projectId)) untrack(() => { retry += 1; });
    else projectId = next;
    mode = null;
    overrides = modelParam ? { orchestrator: modelParam } : {};
    researchPrefs = null;
    if (!cid) w2.title = '';
  });

  // Open Plugins popover automatically when linked via ?skill= or ?mcp=
  $effect(() => {
    if (!cid && (skillParam || mcpParam)) {
      untrack(() => { stripPop = 'plugins'; });
    }
  });

  type ProjectState =
    | { id: string; status: 'loading' }
    | { id: string; status: 'ready'; project: Project }
    | { id: string; status: 'missing'; message: string }
    | { id: string; status: 'error'; message: string; temporary: boolean };
  let ps = $state<ProjectState | null>(null);

  $effect(() => {
    const id = projectId;
    void retry;
    w2.selectedProjectId = id;
    if (!id) { ps = null; return; }
    ps = { id, status: 'loading' };
    if (!w2.profilesLoaded) return;
    let current = true;
    openProject(id)
      .then((p) => { if (current) ps = { id, status: 'ready', project: p }; })
      .catch((e) => {
        if (!current) return;
        ps = e instanceof ApiError && e.status === 404
          ? { id, status: 'missing', message: 'This project does not exist, or it is not yours.' }
          : { id, status: 'error', message: W.errMsg(e), temporary: isTemporary(e) };
      });
    return () => { current = false; };
  });

  // Load genuine capabilities & contextual suggestions for the active profile/project
  $effect(() => {
    const pid = prof?.id ?? null;
    const prj = projectId;
    if (cid || !pid) return;
    void loadCapabilities(pid);
    void loadSuggestions(prj, pid);
  });

  const project = $derived(ps?.status === 'ready' ? ps.project : null);
  const permission = $derived(permissionState({
    limit: !!gate.status,
    conversation: true,
    own: mode,
    profile: !!prof,
    projectId,
    project: !!project,
    loading: !w2.profilesLoaded || (!!projectId && (!ps || ps.status === 'loading'))
  }));

  function retryProject() { err = ''; retry += 1; }
  function pick(id: string | null) {
    err = '';
    stripPop = null;
    if (id !== null && id === projectId) retry += 1;
    else projectId = id;
  }

  const pname = $derived(project ? plainTitle(project.name) : '');
  const projectLabel = $derived(
    !projectId ? 'Choose project' : ps?.status === 'ready' ? pname : ps?.status === 'loading' || !ps ? 'Loading project…' : 'Project unavailable'
  );
  const projectProblem = $derived(projectId && ps && ps.status !== 'ready' && ps.status !== 'loading' ? ps.message : '');
  const projectNote = $derived(ps?.status === 'ready' && ps.project.status === 'archived' ? 'This project is archived. Its conversations stay in it.' : '');

  let err = $state('');
  async function start(text: string, _kind: Delivery, files: { file: File; to: 'conversation' | 'knowledge' }[]) {
    if (!prof) return false;
    if (projectId && (!project || project.profile_id !== prof.id)) {
      err = !ps || ps.status === 'loading'
        ? 'The project is still loading. Send again in a moment.'
        : (projectProblem || 'The project is not available. Choose another project, or No project.');
      return false;
    }
    try {
      const title = titleFrom(text);
      let c = await W.createConversation({ profile_id: prof.id, ...(project ? { project_id: project.id } : {}), title });
      const patchBody: Record<string, unknown> = {};
      if (mode) patchBody.permission_mode = mode;
      if (Object.keys(overrides).length) patchBody.model_overrides = overrides;
      if (researchPrefs && (researchPrefs.depth || researchPrefs.academic)) patchBody.research_prefs = researchPrefs;
      if (Object.keys(patchBody).length) {
        c = { ...c, ...(await W.updateConversation(c.id, patchBody as any)) };
      }
      upsertConversation(c);
      leave(c.id, { text, kind: 'message', files });
      await goto(`/work/c/${c.id}`);
      return true;
    } catch (e) {
      err = W.errMsg(e);
      return false;
    }
  }

  // ---- Secondary toolbar popovers & modals -------------------------------------------------------------------------
  let stripPop = $state<'project' | 'plugins' | 'runtime' | null>(null);
  let filesModalOpen = $state(false);
  let newProjOpen = $state(false);
  let njName = $state('');
  let njBrief = $state('');
  let njErr = $state('');
  let njBusy = $state(false);

  async function createProjectSubmit(e: SubmitEvent) {
    e.preventDefault();
    if (!prof || !njName.trim()) return;
    njErr = '';
    njBusy = true;
    try {
      const p = await W.createProject(prof.id, { name: njName.trim(), brief: njBrief.trim() });
      upsertProject(p);
      toggleOpen(p.id, true);
      newProjOpen = false;
      njName = '';
      njBrief = '';
      pick(p.id);
    } catch (x) {
      njErr = W.errMsg(x);
    } finally {
      njBusy = false;
    }
  }

  function handleFilesButton() {
    stripPop = null;
    if (project) {
      filesModalOpen = true;
    } else {
      composer?.openFiles('conversation');
    }
  }

  function outsideStrip(e: MouseEvent) {
    const t = e.target as HTMLElement | null;
    if (stripPop && t && t.isConnected && !t.closest('.strip-pop, .strip-trig')) stripPop = null;
  }

  function stripKey(e: KeyboardEvent) {
    if (e.key === 'Escape' && stripPop) {
      e.preventDefault();
      stripPop = null;
    }
  }

  // Honest execution host status from gate.status.exec
  const execInfo = $derived(gate.status?.exec ?? null);
  const execLabel = $derived.by(() => {
    if (!execInfo) return 'No execution host';
    if (!execInfo.ready) return 'Execution unavailable';
    return execInfo.capabilities?.persistent ? 'Workhost ready' : 'Sandbox ready';
  });
  const execTone = $derived<'ok' | 'warn' | 'off'>(
    !execInfo ? 'off' : execInfo.ready ? 'ok' : 'warn'
  );

  // Genuine plugins/tools count for secondary bar
  const caps = $derived(w2.capabilities);
  const pluginCount = $derived((caps?.mcp_servers?.length ?? 0) + (caps?.skills?.length ?? 0));

  function suggestionIcon(kind: string): string {
    if (kind === 'project') return 'folder';
    if (kind === 'source') return 'file';
    if (kind === 'conversation') return 'chat';
    if (kind === 'research') return 'globe';
    return 'work';
  }

  // ---- First profile onboarding -----------------------------------------------------------------------------------
  let name = $state('');
  let desc = $state('');
  let busy = $state(false);
  let perr = $state('');
  async function createFirst(e: SubmitEvent) {
    e.preventDefault();
    perr = '';
    busy = true;
    try {
      const p = await W.createProfile({ name: name.trim(), description: desc.trim() });
      upsertProfile(p);
      await selectProfile(p.id);
      name = '';
      desc = '';
    } catch (x) {
      perr = W.errMsg(x);
    } finally {
      busy = false;
    }
  }
</script>

<svelte:window onclick={outsideStrip} onkeydown={stripKey} />

{#if cid}
  <div class="conv-host">
    <WorkConversation {cid} {highlightMsgId} />
  </div>
{:else if !w2.profilesLoaded}
  <p class="small muted pad" role="status">Loading your profiles…</p>
{:else if !prof}
  <div class="first">
    <h1>Create your first profile</h1>
    <p class="muted">A profile is who the agents work for: its instructions, knowledge and model. Projects and conversations live inside it.</p>
    <form onsubmit={createFirst}>
      <div class="field"><label for="fp-name">Name</label><input id="fp-name" class="input" bind:value={name} maxlength="120" required placeholder="For example: Acme research" /></div>
      <div class="field"><label for="fp-desc">Description <span class="muted">(optional)</span></label><input id="fp-desc" class="input" bind:value={desc} maxlength="500" /></div>
      {#if perr}<p class="err" role="alert">{perr}</p>{/if}
      <button class="btn primary" type="submit" disabled={!name.trim() || busy}>{busy ? 'Creating…' : 'Create profile'}</button>
    </form>
  </div>
{:else}
  <div class="landing">
    <div class="land-mid">
      <h1>What should we work on?</h1>
      {#if project?.brief}
        <div class="muted brief"><Markdown text={project.brief} /></div>
      {/if}

      <div class="composer-stack">
        <WorkComposer
          bind:this={composer}
          onsend={start}
          draftKey={projectId ? `new:${projectId}` : 'new'}
          knowledgeLabel={project ? `${pname} knowledge` : 'profile knowledge'}
          placeholder="Work with Semechka"
          {researchPrefs}
          placement="down"
          onresearch={(next) => { researchPrefs = next; }}
        >
          {#snippet controls()}
            <ComposerControls
              profile={prof}
              {project}
              {mode}
              {overrides}
              {permission}
              workspace={project ? pname : 'this conversation'}
              placement="down"
              onmode={async (m) => { mode = m; }}
              onmodels={async (next) => { overrides = next; }}
            />
          {/snippet}
        </WorkComposer>

        <!-- Attached secondary toolbar tucked neatly beneath the composer -->
        <div class="sec-strip" role="toolbar" aria-label="Workspace tools">
          <div class="sec-left">
            <span class="pop-anchor">
              <button
                type="button"
                class="strip-btn strip-trig"
                class:active={!!projectId || stripPop === 'project'}
                aria-haspopup="dialog"
                aria-expanded={stripPop === 'project'}
                onclick={() => (stripPop = stripPop === 'project' ? null : 'project')}
                data-testid="project-chip"
              >
                <span class="s-ico" style:color={projectId ? 'var(--accent)' : undefined}><Icon name="folder" size={14} /></span>
                <span class="s-lbl">{projectLabel}</span>
              </button>

              {#if stripPop === 'project'}
                <div class="strip-pop" role="dialog" aria-label="Choose project">
                  <div class="pj-list" role="radiogroup" aria-label="Projects">
                    <button type="button" role="radio" aria-checked={!projectId} onclick={() => pick(null)}>
                      <span class="ck">{#if !projectId}<Icon name="check" size={14} />{/if}</span>
                      <span>No project<small>A conversation on its own, with its own workspace</small></span>
                    </button>
                    {#each w2.projects.filter((x) => x.status !== 'archived') as p (p.id)}
                      <button type="button" role="radio" aria-checked={projectId === p.id} onclick={() => pick(p.id)}>
                        <span class="ck">{#if projectId === p.id}<Icon name="check" size={14} />{/if}</span>
                        <span>{plainTitle(p.name)}</span>
                      </button>
                    {/each}
                  </div>
                  <div class="pj-foot">
                    <button type="button" class="pj-new" onclick={() => { stripPop = null; njErr = ''; newProjOpen = true; }} data-testid="create-project-trigger">
                      <Icon name="plus" size={14} />
                      <span>Create project</span>
                    </button>
                  </div>
                </div>
              {/if}
            </span>

            <button
              type="button"
              class="strip-btn"
              onclick={handleFilesButton}
              title={project ? `Open ${pname} workspace files` : 'Attach files to message'}
              data-testid="landing-files-btn"
            >
              <span class="s-ico"><Icon name="file" size={14} /></span>
              <span>Files</span>
            </button>

            <span class="pop-anchor">
              <button
                type="button"
                class="strip-btn strip-trig"
                class:active={stripPop === 'plugins'}
                aria-haspopup="dialog"
                aria-expanded={stripPop === 'plugins'}
                onclick={() => (stripPop = stripPop === 'plugins' ? null : 'plugins')}
                data-testid="landing-plugins-btn"
              >
                <span class="s-ico"><Icon name="plugin" size={14} /></span>
                <span>Plugins{#if pluginCount > 0} ({pluginCount}){/if}</span>
              </button>

              {#if stripPop === 'plugins'}
                <div class="strip-pop wide" role="dialog" aria-label="Plugins and tools" data-testid="plugins-popover">
                  <div class="pop-hd">Plugins &amp; Tools</div>
                  <div class="cap-grid">
                    <div class="cap-row">
                      <span>Web search</span>
                      <span class="cap-st" class:on={caps?.web_search}>{caps?.web_search ? 'Ready' : 'Off'}</span>
                    </div>
                    <div class="cap-row">
                      <span>Academic search</span>
                      <span class="cap-st" class:on={caps?.academic_search}>{caps?.academic_search ? 'Ready' : 'Off'}</span>
                    </div>
                    <div class="cap-row">
                      <span>Browser</span>
                      <span class="cap-st" class:on={caps?.browser}>{caps?.browser ? 'Ready' : 'Off'}</span>
                    </div>
                    <div class="cap-row">
                      <span>Image generation</span>
                      <span class="cap-st" class:on={caps?.image_generation}>{caps?.image_generation ? 'Ready' : 'Off'}</span>
                    </div>
                  </div>

                  {#if caps?.mcp_servers?.length}
                    <div class="pop-sub">MCP Servers ({caps.mcp_servers.length})</div>
                    <ul class="plug-list">
                      {#each caps.mcp_servers as srv (srv.id)}
                        <li class="plug-item" class:hl={mcpParam === srv.id}>
                          <span class="dot ok" aria-hidden="true"></span>
                          <div>
                            <div class="plug-name">{srv.label}</div>
                            {#if srv.description}<div class="tiny muted">{srv.description}</div>{/if}
                          </div>
                        </li>
                      {/each}
                    </ul>
                  {/if}

                  {#if caps?.skills?.length}
                    <div class="pop-sub">Skills ({caps.skills.length})</div>
                    <ul class="plug-list">
                      {#each caps.skills as sk (sk.id)}
                        <li>
                          <button
                            type="button"
                            class="plug-btn"
                            class:hl={skillParam === sk.id}
                            onclick={() => { stripPop = null; composer?.setText(`Use skill "${sk.name}": `); }}
                          >
                            <Icon name="work" size={13} />
                            <span>{sk.name}</span>
                            {#if sk.scope}<span class="tiny muted">{sk.scope}</span>{/if}
                          </button>
                        </li>
                      {/each}
                    </ul>
                  {/if}

                  {#if !caps?.mcp_servers?.length && !caps?.skills?.length}
                    <p class="tiny muted pop-empty">No external MCP plugins or custom skills configured yet.</p>
                  {/if}
                </div>
              {/if}
            </span>
          </div>

          <span class="pop-anchor">
            <button
              type="button"
              class="runtime-pill strip-trig"
              aria-haspopup="dialog"
              aria-expanded={stripPop === 'runtime'}
              onclick={() => (stripPop = stripPop === 'runtime' ? null : 'runtime')}
              title={execInfo?.detail || execLabel}
              data-testid="runtime-pill"
            >
              <span class="rt-dot {execTone}" aria-hidden="true"></span>
              <span>{execLabel}</span>
            </button>

            {#if stripPop === 'runtime'}
              <div class="strip-pop right wide" role="dialog" aria-label="Execution runtime details">
                <div class="pop-hd">Execution Runtime</div>
                {#if execInfo}
                  <dl class="rt-dl">
                    <dt>Backend</dt><dd>{execInfo.backend}</dd>
                    <dt>Status</dt><dd>{execInfo.ready ? 'Ready' : 'Not ready'}</dd>
                    {#if execInfo.detail}<dt>Detail</dt><dd>{execInfo.detail}</dd>{/if}
                    <dt>Workspace</dt><dd>{execInfo.capabilities?.persistent ? 'Persistent project workspace' : 'Ephemeral sandbox'}</dd>
                  </dl>
                  {#if execInfo.problems?.length}
                    <p class="tiny err" style="margin: 6px 0 0">{execInfo.problems.join(' ')}</p>
                  {/if}
                {:else}
                  <p class="tiny muted" style="margin: 0">No execution host is configured on this server.</p>
                {/if}
              </div>
            {/if}
          </span>
        </div>
      </div>

      {#if err || projectProblem}
        <p class="err small" role="alert" style="text-align:center;margin:0">{err || projectProblem}</p>
      {/if}
      {#if ps?.status === 'error' && ps.temporary}
        <div style="justify-self:center"><button class="btn sm" type="button" onclick={retryProject}>Try again</button></div>
      {/if}
      {#if projectNote}
        <p class="small muted" style="text-align:center;margin:0">{projectNote}</p>
      {/if}

      {#if w2.suggestions.length}
        <ul class="suggestions" aria-label="Suggested tasks" data-testid="contextual-suggestions">
          {#each w2.suggestions.slice(0, 3) as s (s.id)}
            <li>
              <button
                type="button"
                class="sug-row"
                onclick={() => composer?.setText(s.prompt)}
                title={s.prompt}
              >
                <span class="sug-ico"><Icon name={suggestionIcon(s.kind)} size={15} /></span>
                <span class="sug-txt">{s.title}</span>
              </button>
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  </div>
{/if}

<Modal bind:open={newProjOpen} title="New project">
  <form id="new-proj-form" onsubmit={createProjectSubmit}>
    <div class="field">
      <label for="np-name">Name</label>
      <input id="np-name" class="input" bind:value={njName} maxlength="120" required placeholder="For example: Q3 architecture review" />
    </div>
    <div class="field">
      <label for="np-brief">Brief <span class="muted">(optional)</span></label>
      <textarea id="np-brief" class="input" rows="3" bind:value={njBrief} maxlength="2000" placeholder="Goals, scope, or key context for this project"></textarea>
    </div>
    {#if njErr}<p class="err small" role="alert">{njErr}</p>{/if}
  </form>
  {#snippet footer()}
    <button type="button" class="btn" onclick={() => (newProjOpen = false)}>Cancel</button>
    <button type="submit" form="new-proj-form" class="btn primary" disabled={!njName.trim() || njBusy}>
      {njBusy ? 'Creating…' : 'Create project'}
    </button>
  {/snippet}
</Modal>

{#if project}
  <Modal bind:open={filesModalOpen} title={`${pname} workspace files`} wide>
    <div class="files-modal-wrap">
      <FilesPanel owner={{ project: project.id }} label={pname} />
    </div>
    {#snippet footer()}
      <button type="button" class="btn" onclick={() => { filesModalOpen = false; composer?.openFiles('conversation'); }}>
        <Icon name="attach" size={14} /> Attach file to message
      </button>
      <button type="button" class="btn primary" onclick={() => (filesModalOpen = false)}>Done</button>
    {/snippet}
  </Modal>
{/if}

<style>
  .pad { padding: 24px; }
  .conv-host { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  @media (min-width: 900px) {
    .conv-host :global([data-testid="right-panel"]) {
      margin: 10px 12px 12px 0;
      border-radius: 14px;
      border: 1px solid var(--border);
      overflow: hidden;
    }
  }
  :global(.msg-highlight) {
    outline: 2px solid var(--accent);
    outline-offset: 4px;
    border-radius: var(--radius);
  }

  .first { margin: auto; width: min(420px, calc(100% - 32px)); display: grid; gap: 12px; padding: 24px 0; }
  .first h1 { font-size: 22px; }
  .first p { margin: 0; }
  .first form { display: grid; gap: 4px; margin-top: 8px; }
  .first .btn { justify-self: start; margin-top: 6px; }

  .landing {
    flex: 1;
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: center;
    padding: 32px 20px 64px;
    min-height: 0;
  }
  .land-mid {
    width: min(720px, 100%);
    margin: auto;
    display: grid;
    gap: 14px;
  }
  .land-mid h1 {
    font-size: 28px;
    font-weight: 500;
    letter-spacing: -0.02em;
    text-align: center;
    margin: 0 0 8px;
    color: var(--fg);
  }
  .brief {
    margin: -6px auto 4px;
    text-align: center;
    max-width: 60ch;
    font-size: 13.5px;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .brief :global(p) { margin: 0; }

  .composer-stack { position: relative; display: grid; }
  .sec-strip {
    position: relative;
    z-index: 1;
    margin-top: -16px;
    padding: 22px 14px 8px;
    background: var(--bg-2);
    border: 1px solid var(--border);
    border-top: 0;
    border-radius: 0 0 18px 18px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .sec-left { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; min-width: 0; }
  .pop-anchor { position: relative; display: inline-flex; }

  .strip-btn {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 30px;
    padding: 0 10px;
    border-radius: var(--radius-sm);
    font-size: 13px;
    font-weight: 500;
    color: var(--fg-2);
    cursor: pointer;
    white-space: nowrap;
  }
  .strip-btn:hover, .strip-btn.active { background: var(--hover); color: var(--fg); }
  .strip-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .s-ico { display: inline-flex; color: var(--fg-muted); }
  .s-lbl { max-width: 24ch; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .runtime-pill {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 26px;
    padding: 0 9px;
    border-radius: 999px;
    font-size: 12px;
    color: var(--fg-muted);
    cursor: pointer;
    white-space: nowrap;
  }
  .runtime-pill:hover { background: var(--hover); color: var(--fg); }
  .runtime-pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .rt-dot { width: 7px; height: 7px; border-radius: 50%; flex: none; }
  .rt-dot.ok { background: var(--success); }
  .rt-dot.warn { background: var(--warn); }
  .rt-dot.off { background: var(--fg-muted); }

  .strip-pop {
    position: absolute;
    z-index: 44;
    top: calc(100% + 6px);
    left: 0;
    width: 290px;
    max-width: calc(100vw - 24px);
    max-height: min(60vh, 400px);
    overflow-y: auto;
    padding: 8px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-menu);
    box-shadow: var(--shadow);
  }
  .strip-pop.wide { width: 320px; }
  .strip-pop.right { left: auto; right: 0; }

  .pj-list { display: grid; gap: 2px; }
  .pj-list button {
    all: unset;
    box-sizing: border-box;
    display: grid;
    grid-template-columns: 18px 1fr;
    column-gap: 6px;
    padding: 7px 8px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    font-size: 13.5px;
    color: var(--fg);
  }
  .pj-list button:hover, .pj-list button:focus-visible { background: var(--hover); outline: none; }
  .pj-list button small { display: block; font-size: 12px; color: var(--fg-muted); }
  .ck { display: grid; padding-top: 2px; }
  .pj-foot { margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--border); }
  .pj-new {
    all: unset;
    box-sizing: border-box;
    width: 100%;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 7px 8px;
    border-radius: var(--radius-sm);
    font-size: 13.5px;
    font-weight: 500;
    color: var(--accent);
    cursor: pointer;
  }
  .pj-new:hover { background: var(--hover); }

  .pop-hd { font-size: 13px; font-weight: 600; padding: 2px 4px 8px; border-bottom: 1px solid var(--border); margin-bottom: 6px; }
  .pop-sub { font-size: 11.5px; font-weight: 600; color: var(--fg-muted); padding: 8px 4px 4px; text-transform: uppercase; letter-spacing: 0.03em; }
  .pop-empty { margin: 8px 4px 2px; }
  .cap-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 4px; padding: 2px 4px; }
  .cap-row { display: flex; align-items: center; justify-content: space-between; font-size: 12px; color: var(--fg-2); padding: 3px 6px; background: var(--bg-2); border-radius: 6px; }
  .cap-st { font-size: 11px; color: var(--fg-muted); }
  .cap-st.on { color: var(--success); font-weight: 600; }
  .plug-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 2px; }
  .plug-item { display: flex; align-items: flex-start; gap: 8px; padding: 6px; border-radius: var(--radius-sm); font-size: 13px; }
  .plug-item.hl, .plug-btn.hl { background: var(--selected); }
  .dot.ok { width: 6px; height: 6px; border-radius: 50%; background: var(--success); margin-top: 6px; flex: none; }
  .plug-name { font-weight: 500; }
  .plug-btn {
    all: unset;
    box-sizing: border-box;
    width: 100%;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 8px;
    border-radius: var(--radius-sm);
    font-size: 13px;
    cursor: pointer;
  }
  .plug-btn:hover { background: var(--hover); }

  .rt-dl { display: grid; grid-template-columns: auto 1fr; gap: 4px 12px; margin: 0; font-size: 12.5px; }
  .rt-dl dt { color: var(--fg-muted); }
  .rt-dl dd { margin: 0; color: var(--fg); overflow-wrap: anywhere; }

  .suggestions {
    list-style: none;
    margin: 4px 0 0;
    padding: 0;
    display: grid;
    gap: 2px;
  }
  .sug-row {
    all: unset;
    box-sizing: border-box;
    width: 100%;
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    font-size: 13.5px;
    color: var(--fg-2);
    cursor: pointer;
    transition: background-color var(--fast) var(--ease), color var(--fast) var(--ease);
  }
  .sug-row:hover, .sug-row:focus-visible { background: var(--hover); color: var(--fg); outline: none; }
  .sug-ico { flex: none; display: inline-flex; color: var(--fg-muted); }
  .sug-txt { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }

  .files-modal-wrap { max-height: 60vh; overflow: auto; border: 1px solid var(--border); border-radius: var(--radius-sm); }

  @media (max-width: 899px) {
    .landing { justify-content: flex-end; padding: 16px 12px 16px; }
    .land-mid { margin: auto 0 0; }
    .land-mid h1 { font-size: 24px; }
  }
</style>
