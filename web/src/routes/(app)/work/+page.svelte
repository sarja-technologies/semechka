<script lang="ts">
  import { titleFrom } from '$lib/work2/format';
  // A new Work conversation, or, for someone without a profile yet, creating the first one. The conversation is created on
  // the first send (in the chosen project, or on its own) and opened; its first message is sent from there.
  import { goto } from '$app/navigation';
  import { untrack } from 'svelte';
  import { isTemporary } from '$lib/work2/errors';
  import { ApiError } from '$lib/api';
  import { page } from '$app/state';
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { plainTitle } from '$lib/mdfix';
  import ChipMenu from '$lib/components/work2/ChipMenu.svelte';
  import WorkComposer from '$lib/components/work2/WorkComposer.svelte';
  import ComposerControls from '$lib/components/work2/ComposerControls.svelte';
  import * as W from '$lib/work2/client';
  import { leave } from '$lib/work2/handoff';
  import { gate } from '$lib/work2/gate.svelte';
  import { permissionState } from '$lib/work2/setting';
  import { activeProfile, openProject, selectProfile, upsertConversation, upsertProfile, w2 } from '$lib/work2/store.svelte';
  import type { Delivery, Mode, ModelPrefs, Project } from '$lib/work2/types';

  const prof = $derived(activeProfile());
  // The project comes from the address (?project=), so a reload, a direct link and Back/Forward keep it; the menu changes it for
  // this screen only. Its profile and its name come from the server (openProject). Nothing is created until the project is
  // known: a project that cannot be opened is never replaced by "no project" or by another project.
  let projectId = $state<string | null>(null);
  let mode = $state<Mode | null>(null), overrides = $state<ModelPrefs>({});
  // the message box gets focus on a desktop screen, so the first thing typed goes into it (a phone keeps its keyboard shut)
  let composer = $state<{ focus: () => void } | undefined>();
  $effect(() => { if (composer && matchMedia('(min-width: 900px)').matches) composer.focus(); });
  // bumped to load the project again (Try again, or the same project chosen again); the load below reads it
  let retry = $state(0);
  // ?project= preselects (sidebar "New conversation" inside a project); ?new= resets the screen. The same project again (a new
  // chat from its sidebar row) loads it again, since nothing else would change.
  $effect(() => {
    void page.url.searchParams.get('new');
    const next = page.url.searchParams.get('project') || null;
    if (next !== null && next === untrack(() => projectId)) untrack(() => { retry += 1; });
    else projectId = next;
    mode = null; overrides = {}; w2.title = '';
  });

  type ProjectState = { id: string; status: 'loading' } | { id: string; status: 'ready'; project: Project } | { id: string; status: 'missing'; message: string } | { id: string; status: 'error'; message: string; temporary: boolean };
  let ps = $state<ProjectState | null>(null);
  $effect(() => {
    const id = projectId;
    void retry;
    if (!id) { ps = null; return; }
    ps = { id, status: 'loading' };
    if (!w2.profilesLoaded) return;   // the project's profile is checked against this person's profiles: this runs again once they are loaded
    let current = true;
    openProject(id)
      .then((p) => { if (current) ps = { id, status: 'ready', project: p }; })
      .catch((e) => {
        if (!current) return;
        ps = e instanceof ApiError && e.status === 404 ? { id, status: 'missing', message: 'This project does not exist, or it is not yours.' } : { id, status: 'error', message: W.errMsg(e), temporary: isTemporary(e) };
      });
    return () => { current = false; };
  });
  const project = $derived(ps?.status === 'ready' ? ps.project : null);
  const permission = $derived(permissionState({ limit: !!gate.status, conversation: true, own: mode, profile: !!prof, projectId, project: !!project,
    loading: !w2.profilesLoaded || (!!projectId && (!ps || ps.status === 'loading')) }));
  /** Try the project again. The typed text, attachments and choices stay: only the project is loaded again. */
  function retryProject() { err = ''; retry += 1; }
  /** The menu's choice. The same project again loads it again (its error may be gone); the old error is cleared. */
  function pick(id: string | null) { err = ''; if (id !== null && id === projectId) retry += 1; else projectId = id; }
  // the project's name as the message box and this page show it (the same text everywhere on the screen)
  const pname = $derived(project ? plainTitle(project.name) : '');
  const projectLabel = $derived(!projectId ? 'No project' : ps?.status === 'ready' ? pname : ps?.status === 'loading' || !ps ? 'Loading the project…' : 'Project not available');
  const projectProblem = $derived(projectId && ps && ps.status !== 'ready' && ps.status !== 'loading' ? ps.message : '');
  // the server takes new conversations in an archived project (it checks the profile, not the project's status), so the page does too
  const projectNote = $derived(ps?.status === 'ready' && ps.project.status === 'archived' ? 'This project is archived. Its conversations stay in it.' : '');

  async function start(text: string, _kind: Delivery, files: { file: File; to: 'conversation' | 'knowledge' }[]) {
    if (!prof) return false;
    if (projectId && (!project || project.profile_id !== prof.id)) {
      err = !ps || ps.status === 'loading' ? 'The project is still loading. Send again in a moment.' : (projectProblem || 'The project is not available. Choose another project, or No project.');
      return false;
    }
    try {
      const title = titleFrom(text);
      let c = await W.createConversation({ profile_id: prof.id, ...(project ? { project_id: project.id } : {}), title });
      if (mode || Object.keys(overrides).length) c = { ...c, ...(await W.updateConversation(c.id, { ...(mode ? { permission_mode: mode } : {}), ...(Object.keys(overrides).length ? { model_overrides: overrides } : {}) })) };
      upsertConversation(c);
      leave(c.id, { text, kind: 'message', files });
      await goto(`/work/c/${c.id}`);
      return true;
    } catch (e) { err = W.errMsg(e); return false; }
  }
  let err = $state('');

  // ---- first profile ------------------------------------------------------------------------------------------------
  let name = $state(''), desc = $state(''), busy = $state(false), perr = $state('');
  async function createFirst(e: SubmitEvent) {
    e.preventDefault(); perr = ''; busy = true;
    try { const p = await W.createProfile({ name: name.trim(), description: desc.trim() }); upsertProfile(p); await selectProfile(p.id); name = desc = ''; }
    catch (x) { perr = W.errMsg(x); } finally { busy = false; }
  }
</script>

{#if !w2.profilesLoaded}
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
  <div class="new">
    <div class="mid">
      <h1>{project ? pname : projectId ? 'New conversation in a project' : 'New conversation'}</h1>
      {#if project?.brief}<div class="muted brief"><Markdown text={project.brief} /></div>{/if}
      <WorkComposer bind:this={composer} onsend={start} draftKey={projectId ? `new:${projectId}` : 'new'} knowledgeLabel={project ? `${pname} knowledge` : 'profile knowledge'} placeholder="What would you like to work on?">
        {#snippet controls()}
          <ComposerControls profile={prof} {project} {mode} {overrides} {permission} workspace={project ? pname : 'this conversation'}
            onmode={async (m) => { mode = m; }} onmodels={async (next) => { overrides = next; }} />
          <ChipMenu label={projectLabel} icon="folder" iconColor={projectId ? 'var(--accent)' : ''} name="Project" title="Where this conversation is kept" testid="project-chip">
            {#snippet children(close)}
              <div class="pj" role="radiogroup" aria-label="Project">
                <button role="radio" aria-checked={!projectId} onclick={() => { pick(null); close(); }}><span class="ck">{#if !projectId}<Icon name="check" size={14} />{/if}</span>No project<small>A conversation on its own, with its own workspace</small></button>
                {#each w2.projects.filter((x) => x.status !== 'archived') as p (p.id)}
                  <button role="radio" aria-checked={projectId === p.id} onclick={() => { pick(p.id); close(); }}><span class="ck">{#if projectId === p.id}<Icon name="check" size={14} />{/if}</span>{plainTitle(p.name)}</button>
                {/each}
              </div>
            {/snippet}
          </ChipMenu>
        {/snippet}
      </WorkComposer>
      {#if err || projectProblem}<p class="err small" role="alert">{err || projectProblem}</p>{/if}
      {#if ps?.status === 'error' && ps.temporary}<button class="btn" type="button" onclick={retryProject}>Try again</button>{/if}
      {#if projectNote}<p class="small muted">{projectNote}</p>{/if}
    </div>
  </div>
{/if}

<style>
  .pad { padding: 24px; }
  .first { margin: auto; width: min(420px, calc(100% - 32px)); display: grid; gap: 12px; padding: 24px 0; }
  .first h1 { font-size: 22px; }
  .first p { margin: 0; }
  .first form { display: grid; gap: 4px; margin-top: 8px; }
  .first .btn { justify-self: start; margin-top: 6px; }
  .new { flex: 1; display: grid; place-items: center; padding: 16px 20px 24px; min-height: 0; }
  .mid { width: min(var(--msg-w), 100%); display: grid; gap: 12px; margin-bottom: 10vh; }
  .mid h1 { font-size: 24px; font-weight: 600; text-align: center; margin-bottom: 8px; }
  .brief { margin: -8px auto 8px; text-align: center; max-width: 60ch; font-size: 14px; display: -webkit-box; -webkit-line-clamp: 2; line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .brief :global(p) { margin: 0; }
  .pj { display: grid; }
  .pj button { all: unset; box-sizing: border-box; display: grid; grid-template-columns: 18px 1fr; column-gap: 6px; padding: 7px 8px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; }
  .pj button small { grid-column: 2; font-size: 12px; color: var(--fg-muted); }
  .pj button:hover, .pj button:focus-visible { background: var(--hover); outline: none; }
  .ck { display: grid; grid-row: span 2; padding-top: 2px; }
  @media (max-width: 899px) { .new { place-items: end center; padding: 10px; } .mid { margin-bottom: 0; } .mid h1 { margin-top: 20vh; } }
</style>
