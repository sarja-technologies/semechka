<script lang="ts">
  // Knowledge of a profile or a project: files and notes the agents search before they work. Each item says whether the
  // server has indexed it; delete asks first.
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import * as W from '$lib/work2/client';
  import { bytes, day } from '$lib/work2/format';
  import { toast } from '$lib/toast.svelte';
  import { plainTitle } from '$lib/mdfix';
  import type { KnowledgeRec } from '$lib/work2/types';

  // A note's title is written by a person, so it is shown with its Markdown marks removed. A file (or a link, or research) shows its
  // name or title exactly: a file name such as __init__.py must never be changed. The server gives a file its upload name as `filename`.
  const label = (k: KnowledgeRec | null | undefined): string => (k?.kind === 'note' ? plainTitle(k.title) : (k?.filename || k?.title || ''));

  let { owner, name }: { owner: { profile: string } | { project: string }; name: string } = $props();
  let items = $state<KnowledgeRec[]>([]), phase = $state<'loading' | 'ready' | 'error'>('loading'), error = $state('');
  const key = $derived(JSON.stringify(owner));
  async function load() {
    try { items = await W.knowledge(owner); phase = 'ready'; } catch (e) { error = W.errMsg(e); phase = 'error'; }
  }
  $effect(() => { void key; phase = 'loading'; load(); });
  // keep checking while the server is still indexing something (bounded: stops when nothing is pending)
  $effect(() => { if (!items.some((k) => k.status === 'pending')) return; const t = setTimeout(load, 3000); return () => clearTimeout(t); });

  let picker: HTMLInputElement | undefined = $state(), uploading = $state(0);
  async function upload(e: Event) {
    const inp = e.currentTarget as HTMLInputElement; const files = [...(inp.files ?? [])]; inp.value = '';
    for (const f of files) { uploading++; try { items = [await W.addKnowledgeFile(owner, f), ...items]; } catch (x) { toast(`${f.name}: ${W.errMsg(x)}`, 'bad'); } finally { uploading--; } }
  }
  let note = $state(false), nTitle = $state(''), nText = $state(''), nBusy = $state(false), nErr = $state('');
  async function addNote(e: SubmitEvent) {
    e.preventDefault(); nBusy = true; nErr = '';
    try { items = [await W.addKnowledgeNote(owner, nTitle.trim(), nText.trim()), ...items]; note = false; nTitle = nText = ''; } catch (x) { nErr = W.errMsg(x); } finally { nBusy = false; }
  }
  let confirm = $state<KnowledgeRec | null>(null);
  async function remove() {
    const k = confirm; confirm = null; if (!k) return;
    try { await W.deleteKnowledge(k.id); items = items.filter((x) => x.id !== k.id); toast(`${label(k)} removed`); } catch (x) { toast(W.errMsg(x), 'bad'); }
  }
  const STATUS: Record<string, string> = { pending: 'Indexing', indexed: 'Indexed', failed: 'Not indexed' };
</script>

<div class="kl">
  <div class="tb">
    <button class="btn sm" type="button" onclick={() => picker?.click()} disabled={uploading > 0}><Icon name="upload" size={14} /> {uploading ? 'Uploading…' : 'Add files'}</button>
    <button class="btn ghost sm" type="button" onclick={() => { nErr = ''; note = true; }}><Icon name="edit" size={14} /> Add a note</button>
    <input type="file" multiple hidden bind:this={picker} onchange={upload} aria-label={`Files to add to ${name}`} />
  </div>
  {#if phase === 'loading'}<p class="small muted" role="status">Loading…</p>
  {:else if phase === 'error'}<p class="small err">{error}</p>
  {:else if !items.length}<p class="small muted">Nothing yet. Files and notes added here are searched by the agents in every conversation of {name}.</p>
  {:else}
    <ul class="list">
      {#each items as k (k.id)}
        <li>
          <Icon name={k.kind === 'note' ? 'edit' : k.kind === 'url' ? 'link' : 'file'} size={15} />
          <span class="nm" title={label(k)}>{label(k)}</span>
          <span class="meta tiny muted">{[k.size != null ? bytes(k.size) : '', day(k.created_at)].filter(Boolean).join(', ')}</span>
          <span class="st tiny" class:bad={k.status === 'failed'} title={k.error ?? ''}>{STATUS[k.status] ?? k.status}</span>
          <button class="btn ghost icon sm" type="button" onclick={() => (confirm = k)} aria-label={`Remove ${label(k)}`} title="Remove"><Icon name="trash" size={14} /></button>
        </li>
      {/each}
    </ul>
  {/if}
</div>

<Modal bind:open={note} title="Add a note">
  <form id="kn-form" onsubmit={addNote}>
    <div class="field"><label for="kn-t">Title</label><input id="kn-t" class="input" bind:value={nTitle} maxlength="200" required /></div>
    <div class="field"><label for="kn-x">Text</label><textarea id="kn-x" class="input" rows="8" bind:value={nText} required></textarea></div>
    {#if nErr}<p class="err" role="alert">{nErr}</p>{/if}
  </form>
  {#snippet footer()}<button class="btn" onclick={() => (note = false)}>Cancel</button><button class="btn primary" type="submit" form="kn-form" disabled={!nTitle.trim() || !nText.trim() || nBusy}>Add note</button>{/snippet}
</Modal>
<Modal open={!!confirm} title="Remove from knowledge?">
  <p>“{label(confirm)}” will no longer be searched by the agents, and its stored copy is deleted from the server.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirm = null)}>Cancel</button><button class="btn danger solid" onclick={remove}>Remove</button>{/snippet}
</Modal>

<style>
  .kl { display: grid; gap: 8px; }
  .tb { display: flex; gap: 6px; flex-wrap: wrap; }
  .list { list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--border); }
  .list li { display: flex; align-items: center; gap: 10px; min-height: 36px; border-bottom: 1px solid var(--border); padding: 0 2px; font-size: 14px; }
  .list li > :global(svg) { flex: none; color: var(--fg-muted); }
  .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .meta { flex: none; font-variant-numeric: tabular-nums; }
  .st { flex: none; color: var(--fg-2); } .st.bad { color: var(--danger); }
  @media (max-width: 560px) { .meta { display: none; } }
</style>
