<script lang="ts">
  // Profile settings: one plain form for who the agents work for and how (saved together), then knowledge and memories
  // (each change saved at once), then archiving. Nothing here is a default the server did not report.
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import { plainTitle } from '$lib/mdfix';
  import ModelPicker from '$lib/components/work2/ModelPicker.svelte';
  import KnowledgeList from '$lib/components/work2/KnowledgeList.svelte';
  import MemoryList from '$lib/components/work2/MemoryList.svelte';
  import * as W from '$lib/work2/client';
  import { MODE_HINT, MODE_LABEL, ROLE_LABEL, modeAllowed, modelDisplay, selectProfile, upsertProfile, w2, loadProfiles } from '$lib/work2/store.svelte';
  import { MODES, type ExecPrefs, type Mode, type ModelPrefs, type Profile, type ResearchPrefs } from '$lib/work2/types';
  import { toast } from '$lib/toast.svelte';
  import { ApiError } from '$lib/api';

  const f2Ui = import.meta.glob('/src/lib/components/ui/Select.svelte', { eager: true }) as Record<string, { default: any }>;
  const SelectComp = f2Ui['/src/lib/components/ui/Select.svelte']?.default ?? null;
  const SUBAGENT_ROLES = ['subagent', 'research', 'coding', 'review'] as const;
  const workReadyModels = $derived(w2.models.filter((m) => m.work_ready));
  const roleModelOptions = $derived([
    { value: '', label: 'Same as orchestrator' },
    ...workReadyModels.map((m) => ({ value: m.id, label: modelDisplay(m) }))
  ]);

  const pid = $derived(page.params.id ?? '');
  let p = $state<Profile | null>(null), phase = $state<'loading' | 'ready' | 'missing' | 'error'>('loading'), loadErr = $state('');
  let f = $state({ name: '', description: '', identity: '', instructions: '', background: '' });
  let models = $state<ModelPrefs>({}), research = $state<ResearchPrefs>({}), exec = $state<ExecPrefs>({}), mode = $state<Mode>('ask');
  let base = '';
  // Unset and empty are the same choice: a checkbox or select bound to a setting the server left unset writes false or
  // undefined back on first render, which must not count as an unsaved change. Keys are sorted for the same reason.
  const set = (o: Record<string, unknown>) => Object.fromEntries(Object.entries(o)
    .filter(([, v]) => !(v === undefined || v === null || v === false || v === '' || (Array.isArray(v) && !v.length))).sort(([a], [b]) => (a < b ? -1 : 1)));
  const snap = () => JSON.stringify({ f: set(f), models: set(models), research: set(research), exec: set(exec), mode });
  function fill(x: Profile) {
    p = x;
    f = { name: x.name ?? '', description: x.description ?? '', identity: x.identity ?? '', instructions: x.instructions ?? '', background: x.background ?? '' };
    models = { ...(x.model_prefs ?? {}) }; research = { ...(x.research_prefs ?? {}) }; exec = { ...(x.exec_prefs ?? {}) }; mode = x.permission_mode ?? 'ask';
    base = snap();
  }
  $effect(() => {
    const id = pid; phase = 'loading';
    W.profile(id).then((x) => { if (id === pid) { fill(x); phase = 'ready'; w2.title = x.name; } })
      .catch((e) => { if (id !== pid) return; if (e instanceof ApiError && e.status === 404) phase = 'missing'; else { loadErr = W.errMsg(e); phase = 'error'; } });
  });
  const dirty = $derived(phase === 'ready' && snap() !== base);
  let saving = $state(false), saveErr = $state('');
  async function save(e: SubmitEvent) {
    e.preventDefault(); if (!p) return;
    saving = true; saveErr = '';
    try {
      const n = await W.updateProfile(p.id, { ...f, name: f.name.trim(), model_prefs: models, research_prefs: research, exec_prefs: exec, permission_mode: mode });
      fill({ ...p, ...n }); upsertProfile(p!); toast('Profile saved');
    } catch (x) { saveErr = W.errMsg(x); } finally { saving = false; }
  }

  let confirm = $state<'archive' | 'purge' | null>(null), removing = $state(false);
  async function remove() {
    if (!p || !confirm) return;
    removing = true;
    try {
      await W.deleteProfile(p.id, confirm === 'purge');
      toast(confirm === 'purge' ? `${plainTitle(p.name)} deleted` : `${plainTitle(p.name)} archived`);
      confirm = null; await loadProfiles(); if (w2.profiles[0]) await selectProfile(w2.profiles[0].id); else { w2.profileId = ''; }
      goto('/work');
    } catch (x) { toast(W.errMsg(x), 'bad'); } finally { removing = false; }
  }
  const SECTIONS = [['about', 'About'], ['models', 'Model'], ['research', 'Research'], ['execution', 'Execution'], ['permissions', 'Permissions'], ['knowledge', 'Knowledge'], ['memory', 'Memory'], ['archive', 'Archive']];
</script>

<div class="set">
  {#if phase === 'loading'}<p class="small muted" role="status">Loading the profile…</p>
  {:else if phase === 'missing'}<h1>This profile does not exist</h1><p class="muted"><a href="/work">Back to Work</a></p>
  {:else if phase === 'error'}<div class="notice bad" role="alert"><div>{loadErr}</div></div>
  {:else if p}
    <nav class="toc" aria-label="Sections">{#each SECTIONS as [id, l] (id)}<a href={`#${id}`}>{l}</a>{/each}</nav>
    <div class="body">
      <h1>{plainTitle(p.name)}</h1>
      <form onsubmit={save} id="profile-form">
        <section id="about">
          <h2>About</h2>
          <div class="field"><label for="pf-name">Name</label><input id="pf-name" class="input" bind:value={f.name} maxlength="120" required /></div>
          <div class="field"><label for="pf-desc">Description</label><input id="pf-desc" class="input" bind:value={f.description} maxlength="500" /></div>
          <div class="field"><label for="pf-id">Identity</label><textarea id="pf-id" class="input" rows="3" bind:value={f.identity} placeholder="Who the agents work for: the person or organisation, their role, their audience"></textarea></div>
          <div class="field"><label for="pf-ins">Instructions</label><textarea id="pf-ins" class="input" rows="6" bind:value={f.instructions} placeholder="How to work and how to answer: tone, format, what to always or never do"></textarea></div>
          <div class="field"><label for="pf-bg">Background</label><textarea id="pf-bg" class="input" rows="5" bind:value={f.background} placeholder="What the agents should know before starting: context, history, constraints"></textarea></div>
        </section>

        <section id="models">
          <h2>Model</h2>
          <p class="hint">The model that runs your Work. It chooses and loads every other model it needs itself: helpers, pictures and videos.</p>
          <ModelPicker scope="profile" overrides={models} onchange={async (next) => { models = { ...next }; }} />
        </section>

        <details class="adv-roles">
          <summary>Advanced subagent role routing</summary>
          <p class="hint">Optionally pin specific models for specialised subagent roles.</p>
          <div class="role-grid">
            {#each SUBAGENT_ROLES as role (role)}
              <div class="field">
                <label for={`pf-role-${role}`}>{ROLE_LABEL[role] ?? role}</label>
                {#if SelectComp}
                  <SelectComp
                    id={`pf-role-${role}`}
                    value={models[role] ?? ''}
                    options={roleModelOptions}
                    searchable={workReadyModels.length > 6}
                    placeholder="Same as orchestrator"
                    ariaLabel={`${ROLE_LABEL[role] ?? role} model`}
                    onchange={(v: string) => { models = { ...models, [role]: v || undefined }; }}
                  />
                {:else}
                  <select
                    id={`pf-role-${role}`}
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

        <section id="research">
          <h2>Research</h2>
          <div class="field narrow"><label for="pf-depth">Depth</label>
            <select id="pf-depth" class="input" bind:value={research.depth}><option value={undefined}>Decide automatically</option><option value="quick">Quick: a few good sources</option><option value="standard">Standard</option><option value="deep">Deep: many sources, cross-checked</option></select></div>
          <div class="field narrow"><label for="pf-maxs">Most sources per run</label><input id="pf-maxs" class="input" type="number" min="1" max="200" bind:value={research.max_sources} placeholder="No limit" /></div>
          <div class="field narrow"><label for="pf-rec">Only sources from the last … days</label><input id="pf-rec" class="input" type="number" min="1" bind:value={research.recency_days} placeholder="Any date" /></div>
          <div class="field narrow"><label for="pf-lang">Languages</label><input id="pf-lang" class="input" value={(research.languages ?? []).join(', ')} placeholder="For example: en, fi"
            oninput={(e) => (research = { ...research, languages: (e.currentTarget as HTMLInputElement).value.split(',').map((s) => s.trim()).filter(Boolean) })} /></div>
          <label class="ck"><input type="checkbox" bind:checked={research.academic} />Search academic papers too</label>
        </section>

        <section id="execution">
          <h2>Execution</h2>
          <p class="hint">Limits for the sandbox where agents run commands. The administrator's limits apply on top.</p>
          <fieldset class="fs">
            <legend>Network from the sandbox</legend>
            <label class="ck"><input type="radio" name="net" value="none" bind:group={exec.network} />No network</label>
            <label class="ck"><input type="radio" name="net" value="egress" bind:group={exec.network} />Outgoing connections allowed</label>
          </fieldset>
          <div class="two">
            <div class="field"><label for="pf-mem">Memory (MB)</label><input id="pf-mem" class="input" type="number" min="256" step="256" bind:value={exec.mem_mb} placeholder="Server default" /></div>
            <div class="field"><label for="pf-cpu">CPUs</label><input id="pf-cpu" class="input" type="number" min="1" max="64" bind:value={exec.cpus} placeholder="Server default" /></div>
          </div>
          <label class="ck"><input type="checkbox" bind:checked={exec.browser} />Agents may use a browser</label>
        </section>

        <section id="permissions">
          <h2>Permissions</h2>
          <p class="hint">What new conversations start with. You can change it in each conversation.</p>
          <div role="radiogroup" aria-label="Permissions" class="modes">
            {#each MODES as m (m)}
              <label class="ck mode" class:off={!modeAllowed(m)}><input type="radio" name="pmode" value={m} bind:group={mode} disabled={!modeAllowed(m)} />
                <span><strong>{MODE_LABEL[m]}</strong><span class="hint">{modeAllowed(m) ? MODE_HINT[m] : 'Not allowed by your administrator.'}</span></span></label>
            {/each}
          </div>
        </section>
      </form>
      <!-- the bar appears once something changed, and stays while it saves or shows an error -->
      {#if dirty || saving || saveErr}
      <div class="savebar">
        {#if saveErr}<span class="err">{saveErr}</span>{:else if dirty}<span class="small muted">Unsaved changes</span>{/if}
        <button class="btn" type="button" disabled={!dirty || saving} onclick={() => p && fill(p)}>Discard</button>
        <button class="btn primary" type="submit" form="profile-form" disabled={!dirty || saving || !f.name.trim()}>{saving ? 'Saving…' : 'Save changes'}</button>
      </div>
      {/if}

      <section id="knowledge"><h2>Knowledge</h2><KnowledgeList owner={{ profile: p.id }} name="this profile" /></section>
      <section id="memory"><h2>Memory</h2><MemoryList profileId={p.id} /></section>
      <section id="archive">
        <h2>Archive</h2>
        <p class="hint">Archiving hides the profile and its projects and conversations; nothing is deleted. Deleting removes them from the server for good.</p>
        <div class="row"><button class="btn" onclick={() => (confirm = 'archive')}><Icon name="history" size={14} /> Archive profile…</button>
          <button class="btn danger" onclick={() => (confirm = 'purge')}><Icon name="trash" size={14} /> Delete profile…</button></div>
      </section>
    </div>
  {/if}
</div>

<Modal open={!!confirm} title={confirm === 'purge' ? 'Delete this profile for good?' : 'Archive this profile?'}>
  {#if confirm === 'purge'}<p><strong>{plainTitle(p?.name)}</strong>, its projects, conversations, workspaces, knowledge and memories will be deleted from the server. This cannot be undone.</p>
  {:else}<p><strong>{plainTitle(p?.name)}</strong> and everything in it leave Work. Nothing is deleted.</p>{/if}
  {#snippet footer()}<button class="btn" onclick={() => (confirm = null)}>Cancel</button>
    <button class="btn {confirm === 'purge' ? 'danger solid' : 'primary'}" disabled={removing} onclick={remove}>{confirm === 'purge' ? 'Delete profile' : 'Archive profile'}</button>{/snippet}
</Modal>

<style>
  /* relative: keeps the absolutely placed .sr-only texts inside the scrolling page. Without it they stretch the document, and the
     whole app (top bar and tab bar too) scrolls away */
  .set { position: relative; display: flex; gap: 32px; width: min(1040px, 100%); margin: 0 auto; padding: 20px 24px 64px; box-sizing: border-box; }
  .toc { position: sticky; top: 16px; align-self: flex-start; display: grid; gap: 1px; width: 160px; flex: none; }
  .toc a { padding: 5px 10px; border-radius: var(--radius-sm); color: var(--fg-2); text-decoration: none; font-size: 13px; }
  .toc a:hover { background: var(--hover); color: var(--fg); }
  .body { flex: 1; min-width: 0; max-width: 680px; }
  h1 { font-size: 22px; margin-bottom: 8px; }
  section { padding: 20px 0; border-bottom: 1px solid var(--border); scroll-margin-top: 12px; }
  .body > section:last-child { border-bottom: 0; }
  h2 { font-size: 16px; margin-bottom: 10px; }
  .narrow { max-width: 320px; }
  .two { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; max-width: 420px; }
  .fs { border: 0; padding: 0; margin: 0 0 14px; display: grid; gap: 4px; }
  .fs legend { font-weight: 500; font-size: 13px; margin-bottom: 4px; padding: 0; }
  .ck { display: flex; align-items: center; gap: 8px; font-size: 14px; min-height: 28px; cursor: pointer; }
  .ck input { margin: 0; accent-color: var(--accent); }
  .modes { display: grid; gap: 6px; }
  .mode { align-items: flex-start; } .mode input { margin-top: 3px; } .mode > span { display: grid; gap: 1px; }
  .mode .hint { margin: 0; } .mode.off { opacity: 0.55; cursor: not-allowed; }
  .adv-roles { margin: 14px 0 4px; border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 8px 12px; background: var(--surface); }
  .adv-roles summary { cursor: pointer; font-size: 13.5px; font-weight: 500; color: var(--fg); }
  .adv-roles .hint { margin: 6px 0 10px; }
  .role-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 12px; }
  .role-grid .field { margin-bottom: 4px; }
  .savebar { position: sticky; bottom: 0; z-index: 5; display: flex; align-items: center; justify-content: flex-end; gap: 8px; padding: 10px 0; background: var(--bg); border-top: 1px solid var(--border); margin-top: -1px; }
  .savebar span { margin-right: auto; }
  @media (max-width: 1000px) { .toc { display: none; } .set { padding: 16px 16px 64px; } }
  @media (max-width: 520px) { .two, .role-grid { grid-template-columns: 1fr; } }
</style>
