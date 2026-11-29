<script lang="ts">
  // Project settings: the brief, objectives and instructions, the permission mode and model choices (saved together); then
  // what the project holds, each managed in place: knowledge, workspace files, decisions, findings, artifacts, memories and
  // the history of its runs.
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import ModelPicker from '$lib/components/work2/ModelPicker.svelte';
  import KnowledgeList from '$lib/components/work2/KnowledgeList.svelte';
  import MemoryList from '$lib/components/work2/MemoryList.svelte';
  import FilesPanel from '$lib/components/work2/FilesPanel.svelte';
  import StatusMark from '$lib/components/work2/StatusMark.svelte';
  import * as W from '$lib/work2/client';
  import { ApiError } from '$lib/api';
  import { MODE_HINT, MODE_LABEL, dropProject, effectiveMode, modeAllowed, upsertProject, w2 } from '$lib/work2/store.svelte';
  import { MODES, MODE_ORDER, type ArtifactRec, type DecisionRec, type FindingRec, type Mode, type ModelPrefs, type Project, type RunRec } from '$lib/work2/types';
  import { bytes, day, duration, elapsed } from '$lib/work2/format';
  import { toast } from '$lib/toast.svelte';

  const prj = $derived(page.params.pid ?? '');
  let p = $state<Project | null>(null), phase = $state<'loading' | 'ready' | 'missing' | 'error'>('loading'), loadErr = $state('');
  let f = $state({ name: '', brief: '', objectives: '', instructions: '' });
  let mode = $state<Mode | null>(null), models = $state<ModelPrefs>({});
  let base = '';
  const snap = () => JSON.stringify({ f, mode, models });
  function fill(x: Project) {
    p = x; f = { name: x.name ?? '', brief: x.brief ?? '', objectives: x.objectives ?? '', instructions: x.instructions ?? '' };
    mode = x.permission_mode ?? null; models = { ...(x.model_prefs ?? {}) }; base = snap();
  }
  let decisions = $state<DecisionRec[]>([]), findings = $state<FindingRec[]>([]), artifacts = $state<ArtifactRec[]>([]), runs = $state<RunRec[]>([]);
  let listErr = $state<Record<string, string>>({});
  async function loadList<T>(k: string, fn: () => Promise<T[]>, set: (v: T[]) => void) { try { set(await fn()); delete listErr[k]; } catch (e) { listErr[k] = W.errMsg(e); } }
  $effect(() => {
    const id = prj; phase = 'loading';
    W.project(id).then((x) => { if (id !== prj) return; fill(x); phase = 'ready'; w2.title = x.name; })
      .catch((e) => { if (id !== prj) return; if (e instanceof ApiError && e.status === 404) phase = 'missing'; else { loadErr = W.errMsg(e); phase = 'error'; } });
    loadList('decisions', () => W.decisions(id), (v) => (decisions = v));
    loadList('findings', () => W.findings(id), (v) => (findings = v));
    loadList('artifacts', () => W.projectArtifacts(id), (v) => (artifacts = v));
    loadList('runs', () => W.projectRuns(id), (v) => (runs = v));
  });
  const profile = $derived(p ? w2.profiles.find((x) => x.id === p!.profile_id) ?? null : null);
  const dirty = $derived(phase === 'ready' && snap() !== base);
  let saving = $state(false), saveErr = $state('');
  async function save(e: SubmitEvent) {
    e.preventDefault(); if (!p) return;
    saving = true; saveErr = '';
    try { const n = await W.updateProject(p.id, { ...f, name: f.name.trim(), permission_mode: mode, model_prefs: models }); fill({ ...p, ...n }); upsertProject(p!); toast('Project saved'); }
    catch (x) { saveErr = W.errMsg(x); } finally { saving = false; }
  }
  const eff = $derived(effectiveMode({ profile: profile?.permission_mode ?? null, project: mode }));
  const profMode = $derived<Mode>(profile?.permission_mode ?? 'ask');

  // ---- decisions ---------------------------------------------------------------------------------------------------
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
  async function doArchive() {
    if (!p) return;
    try { await W.updateProject(p.id, { status: 'archived' }); dropProject(p.id); toast(`${p.name} archived`); goto('/work'); } catch (x) { toast(W.errMsg(x), 'bad'); }
    archive = false;
  }
  const SECTIONS = [['about', 'Brief'], ['permissions', 'Permissions'], ['models', 'Models'], ['knowledge', 'Knowledge'], ['files', 'Files'], ['decisions', 'Decisions'], ['findings', 'Findings'], ['artifacts', 'Artifacts'], ['memory', 'Memory'], ['history', 'Task history'], ['archive', 'Archive']];
</script>

<div class="set">
  {#if phase === 'loading'}<p class="small muted" role="status">Loading the project…</p>
  {:else if phase === 'missing'}<h1>This project does not exist</h1><p class="muted"><a href="/work">Back to Work</a></p>
  {:else if phase === 'error'}<div class="notice bad" role="alert"><div>{loadErr}</div></div>
  {:else if p}
    <nav class="toc" aria-label="Sections">{#each SECTIONS as [id, l] (id)}<a href={`#${id}`}>{l}</a>{/each}</nav>
    <div class="body">
      <h1>{p.name}</h1>
      <form id="project-form" onsubmit={save}>
        <section id="about">
          <h2>Brief</h2>
          <div class="field"><label for="pj-name">Name</label><input id="pj-name" class="input" bind:value={f.name} maxlength="160" required /></div>
          <div class="field"><label for="pj-brief">Brief</label><textarea id="pj-brief" class="input" rows="4" bind:value={f.brief} placeholder="What the project is for"></textarea></div>
          <div class="field"><label for="pj-obj">Objectives</label><textarea id="pj-obj" class="input" rows="4" bind:value={f.objectives} placeholder="What done looks like"></textarea></div>
          <div class="field"><label for="pj-ins">Instructions</label><textarea id="pj-ins" class="input" rows="5" bind:value={f.instructions} placeholder="Added to the profile's instructions for every conversation in this project"></textarea></div>
        </section>
        <section id="permissions">
          <h2>Permission mode</h2>
          <p class="hint">The profile allows up to {MODE_LABEL[profMode]}; conversations here can only choose this mode or a more careful one.</p>
          <div class="modes" role="radiogroup" aria-label="Permission mode">
            <label class="ck mode"><input type="radio" name="jmode" value={null} bind:group={mode} /><span><strong>Same as the profile</strong><span class="hint">{MODE_LABEL[profMode]}</span></span></label>
            {#each MODES as m (m)}
              {@const ok = MODE_ORDER[m] <= MODE_ORDER[profMode] && modeAllowed(m)}
              <label class="ck mode" class:off={!ok}><input type="radio" name="jmode" value={m} bind:group={mode} disabled={!ok} />
                <span><strong>{MODE_LABEL[m]}</strong><span class="hint">{ok ? MODE_HINT[m] : 'More than the profile allows.'}</span></span></label>
            {/each}
          </div>
          {#if eff.cappedBy}<p class="small cap"><Icon name="lock" size={13} /> Runs use {MODE_LABEL[eff.mode]}: the {eff.cappedBy} allows no more.</p>{/if}
        </section>
        <section id="models">
          <h2>Models</h2>
          <ModelPicker scope="project" overrides={models} profile={profile?.model_prefs ?? null} onchange={async (next) => { models = next; }} />
        </section>
      </form>
      <!-- the bar appears once something changed, and stays while it saves or shows an error -->
      {#if dirty || saving || saveErr}
      <div class="savebar">
        {#if saveErr}<span class="err">{saveErr}</span>{:else if dirty}<span class="small muted">Unsaved changes</span>{/if}
        <button class="btn" type="button" disabled={!dirty || saving} onclick={() => p && fill(p)}>Discard</button>
        <button class="btn primary" type="submit" form="project-form" disabled={!dirty || saving || !f.name.trim()}>{saving ? 'Saving…' : 'Save changes'}</button>
      </div>
      {/if}

      <section id="knowledge"><h2>Knowledge</h2><KnowledgeList owner={{ project: p.id }} name="this project" /></section>
      <section id="files"><h2>Files</h2><p class="hint">The project's workspace: what the agents write and run in, shared by its conversations.</p>
        <div class="filesbox"><FilesPanel owner={{ project: p.id }} label={`Workspace of ${p.name}`} /></div></section>

      <section id="decisions">
        <div class="sh"><h2>Decisions</h2><button class="btn ghost sm" onclick={() => { dErr = ''; dOpen = true; }}><Icon name="plus" size={14} /> Record a decision</button></div>
        {#if listErr.decisions}<p class="small err">{listErr.decisions}</p>
        {:else if !decisions.length}<p class="small muted">Decisions recorded here are given to the agents in every conversation of the project.</p>
        {:else}
          <ul class="rows">{#each decisions as d (d.id)}
            <li><div class="tx"><strong>{d.title}</strong><p>{d.decision}</p>{#if d.rationale}<p class="small muted">{d.rationale}</p>{/if}</div>
              <label class="sr-only" for={`ds-${d.id}`}>Status of {d.title}</label>
              <select id={`ds-${d.id}`} class="input st" value={d.status} onchange={(e) => setDecision(d, (e.currentTarget as HTMLSelectElement).value)}>
                {#each Object.entries(DSTATUS) as [k, l] (k)}<option value={k}>{l}</option>{/each}</select>
              <button class="btn ghost icon sm" onclick={() => (dDel = d)} aria-label={`Delete decision ${d.title}`} title="Delete"><Icon name="trash" size={14} /></button></li>
          {/each}</ul>
        {/if}
      </section>

      <section id="findings">
        <h2>Findings</h2>
        {#if listErr.findings}<p class="small err">{listErr.findings}</p>
        {:else if !findings.length}<p class="small muted">Claims the agents checked, with their status, appear here.</p>
        {:else}{#each FGROUPS as [k, l] (k)}{@const g = findings.filter((x) => x.status === k)}{#if g.length}<h3>{l}</h3><ul class="plain">{#each g as x (x.id)}<li>{x.claim}{#if x.notes}<span class="small muted"> {x.notes}</span>{/if}</li>{/each}</ul>{/if}{/each}{/if}
      </section>

      <section id="artifacts">
        <h2>Artifacts</h2>
        {#if listErr.artifacts}<p class="small err">{listErr.artifacts}</p>
        {:else if !artifacts.length}<p class="small muted">Reports, documents and data produced in this project appear here.</p>
        {:else}<ul class="rows">{#each artifacts as a (a.id)}<li><Icon name="file" size={15} /><span class="nm">{a.title}</span><span class="small muted">{[a.size != null ? bytes(a.size) : '', day(a.created_at)].filter(Boolean).join(', ')}</span>
          <a class="btn ghost icon sm" href={W.artifactContentUrl(a.id, true)} download aria-label={`Download ${a.title}`} title="Download"><Icon name="download" size={14} /></a></li>{/each}</ul>{/if}
      </section>

      <section id="memory"><h2>Memory</h2><MemoryList profileId={p.profile_id} projectId={p.id} /></section>

      <section id="history">
        <h2>Task history</h2>
        {#if listErr.runs}<p class="small err">{listErr.runs}</p>
        {:else if !runs.length}<p class="small muted">Runs in this project's conversations are listed here.</p>
        {:else}<ul class="rows">{#each runs as r (r.id)}<li><StatusMark status={r.status} bare /><a class="nm" href={`/work/c/${r.conversation_id}`}>{r.title || 'Untitled run'}</a>
          <span class="small muted">{[day(r.started_at ?? r.created_at), duration(r.used_wall_ms ?? elapsed(r.started_at, r.finished_at) ?? undefined)].filter(Boolean).join(', ')}</span></li>{/each}</ul>{/if}
      </section>

      <section id="archive">
        <h2>Archive</h2>
        <p class="hint">Archiving takes the project and its conversations out of the sidebar. Nothing is deleted.</p>
        <button class="btn" onclick={() => (archive = true)}><Icon name="history" size={14} /> Archive project…</button>
      </section>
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
  <p>“{dDel?.title}” will no longer be given to the agents. To keep it on record, set it to Superseded instead.</p>
  {#snippet footer()}<button class="btn" onclick={() => (dDel = null)}>Cancel</button><button class="btn danger solid" onclick={delDecision}>Delete decision</button>{/snippet}
</Modal>
<Modal bind:open={archive} title="Archive this project?">
  <p><strong>{p?.name}</strong> and its conversations leave the sidebar. Its files, knowledge, decisions and findings stay on the server.</p>
  {#snippet footer()}<button class="btn" onclick={() => (archive = false)}>Cancel</button><button class="btn primary" onclick={doArchive}>Archive project</button>{/snippet}
</Modal>

<style>
  .set { display: flex; gap: 32px; width: min(1040px, 100%); margin: 0 auto; padding: 20px 24px 64px; box-sizing: border-box; }
  .toc { position: sticky; top: 16px; align-self: flex-start; display: grid; gap: 1px; width: 160px; flex: none; }
  .toc a { padding: 5px 10px; border-radius: var(--radius-sm); color: var(--fg-2); text-decoration: none; font-size: 13px; }
  .toc a:hover { background: var(--hover); color: var(--fg); }
  .body { flex: 1; min-width: 0; max-width: 680px; }
  h1 { font-size: 22px; margin-bottom: 8px; }
  section { padding: 20px 0; border-bottom: 1px solid var(--border); scroll-margin-top: 12px; }
  section:last-child { border-bottom: 0; }
  h2 { font-size: 16px; margin-bottom: 10px; }
  h3 { font-size: 14px; margin: 10px 0 4px; }
  .sh { display: flex; align-items: center; justify-content: space-between; gap: 8px; } .sh h2 { margin-bottom: 6px; }
  .ck { display: flex; align-items: center; gap: 8px; font-size: 14px; min-height: 28px; cursor: pointer; }
  .ck input { margin: 0; accent-color: var(--accent); }
  .modes { display: grid; gap: 6px; }
  .mode { align-items: flex-start; } .mode input { margin-top: 3px; } .mode > span { display: grid; gap: 1px; }
  .mode.off { opacity: 0.55; cursor: not-allowed; }
  .cap { display: flex; gap: 6px; align-items: center; margin-top: 8px; color: var(--fg-2); }
  .filesbox { height: 360px; display: flex; border: 1px solid var(--border); border-radius: var(--radius); overflow: hidden; }
  .rows { list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--border); }
  .rows li { display: flex; align-items: center; gap: 10px; min-height: 36px; padding: 6px 2px; border-bottom: 1px solid var(--border); font-size: 14px; }
  .rows li > :global(svg) { flex: none; color: var(--fg-muted); }
  .rows .tx { flex: 1; min-width: 0; } .rows .tx p { margin: 2px 0 0; }
  .rows .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--fg); }
  .rows .st { width: auto; min-height: 30px; padding: 2px 6px; font-size: 13px; flex: none; }
  .plain { margin: 0; padding-left: 20px; display: grid; gap: 4px; font-size: 14px; }
  .savebar { position: sticky; bottom: 0; z-index: 5; display: flex; align-items: center; justify-content: flex-end; gap: 8px; padding: 10px 0; background: var(--bg); border-top: 1px solid var(--border); margin-top: -1px; }
  .savebar span { margin-right: auto; }
  @media (max-width: 1000px) { .toc { display: none; } .set { padding: 16px 16px 64px; } }
</style>
