<script lang="ts">
  // What the agents remember about a profile (or one project of it). Agents only propose; a person accepts, edits or deletes.
  // Proposed memories are listed first, with where they came from; nothing is used until it is accepted.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import * as W from '$lib/work2/client';
  import { day } from '$lib/work2/format';
  import { toast } from '$lib/toast.svelte';
  import type { MemoryRec } from '$lib/work2/types';

  let { profileId, projectId = null }: { profileId: string; projectId?: string | null } = $props();
  let items = $state<MemoryRec[]>([]), phase = $state<'loading' | 'ready' | 'error'>('loading'), error = $state('');
  async function load() {
    try {
      const all = await W.memories(profileId, projectId ? { project_id: projectId } : {});
      items = all.filter((m) => m.status !== 'rejected' && (projectId ? m.project_id === projectId : m.scope === 'profile' || !m.project_id));
      phase = 'ready';
    } catch (e) { error = W.errMsg(e); phase = 'error'; }
  }
  $effect(() => { void profileId; void projectId; phase = 'loading'; load(); });
  const proposed = $derived(items.filter((m) => m.status === 'proposed'));
  const active = $derived(items.filter((m) => m.status === 'active'));
  const KIND: Record<string, string> = { fact: 'Fact', preference: 'Preference', context: 'Context', lesson: 'Lesson' };

  let busy = $state<string | null>(null);
  async function patch(m: MemoryRec, b: Parameters<typeof W.updateMemory>[1], ok: string) {
    busy = m.id;
    try { const n = await W.updateMemory(m.id, b); items = items.map((x) => (x.id === m.id ? { ...x, ...n } : x)); toast(ok); } catch (e) { toast(W.errMsg(e), 'bad'); } finally { busy = null; }
  }
  let editing = $state<{ id: string; text: string } | null>(null);
  async function saveEdit(m: MemoryRec) { const e = editing; if (!e || !e.text.trim()) return; editing = null; await patch(m, { text: e.text.trim() }, 'Memory saved'); }
  let confirm = $state<MemoryRec | null>(null);
  async function remove() {
    const m = confirm; confirm = null; if (!m) return;
    try { await W.deleteMemory(m.id); items = items.filter((x) => x.id !== m.id); toast('Memory deleted'); } catch (e) { toast(W.errMsg(e), 'bad'); }
  }
  let add = $state(false), aText = $state(''), aKind = $state('fact'), aErr = $state('');
  async function create(e: SubmitEvent) {
    e.preventDefault(); aErr = '';
    try { const m = await W.addMemory(profileId, { text: aText.trim(), kind: aKind, scope: projectId ? 'project' : 'profile', ...(projectId ? { project_id: projectId } : {}) }); items = [m, ...items]; add = false; aText = ''; }
    catch (x) { aErr = W.errMsg(x); }
  }
</script>

{#snippet row(m: MemoryRec)}
  <li data-testid="memory" data-status={m.status}>
    {#if editing?.id === m.id}
      <form class="ed" onsubmit={(e) => { e.preventDefault(); saveEdit(m); }}>
        <label class="sr-only" for={`mem-${m.id}`}>Memory text</label>
        <textarea id={`mem-${m.id}`} class="input" rows="3" bind:value={editing.text}></textarea>
        <div class="row"><button class="btn primary sm" type="submit" disabled={!editing.text.trim()}>Save</button><button class="btn sm" type="button" onclick={() => (editing = null)}>Cancel</button></div>
      </form>
    {:else}
      <div class="tx">
        <div class="mtext"><Markdown text={m.text} /></div>
        <span class="tiny muted">{KIND[m.kind] ?? m.kind}{m.provenance?.by === 'agent' ? ', proposed by an agent' : m.provenance?.by === 'user' ? ', added by you' : ''}{m.created_at ? `, ${day(m.created_at)}` : ''}{#if m.provenance?.conversation_id}, <a href={`/work/c/${m.provenance.conversation_id}`}>from this conversation</a>{/if}</span>
      </div>
      <div class="acts">
        {#if m.status === 'proposed'}<button class="btn sm" disabled={busy === m.id} onclick={() => patch(m, { status: 'active' }, 'Memory accepted')}><Icon name="check" size={13} /> Accept</button>{/if}
        <button class="btn ghost icon sm" onclick={() => (editing = { id: m.id, text: m.text })} aria-label="Edit this memory" title="Edit"><Icon name="edit" size={14} /></button>
        <button class="btn ghost icon sm" onclick={() => (confirm = m)} aria-label="Delete this memory" title="Delete"><Icon name="trash" size={14} /></button>
      </div>
    {/if}
  </li>
{/snippet}

<div class="ml">
  {#if phase === 'loading'}<p class="small muted" role="status">Loading…</p>
  {:else if phase === 'error'}<p class="small err">{error}</p>
  {:else}
    {#if proposed.length}
      <h3>Waiting for your review</h3>
      <p class="hint">Agents proposed these. They are not used until you accept them.</p>
      <ul>{#each proposed as m (m.id)}{@render row(m)}{/each}</ul>
    {/if}
    <h3>In use</h3>
    {#if active.length}<ul>{#each active as m (m.id)}{@render row(m)}{/each}</ul>
    {:else}<p class="small muted">Nothing yet. Accepted memories are given to the agents at the start of every run.</p>{/if}
    <button class="btn ghost sm add" onclick={() => { aErr = ''; add = true; }}><Icon name="plus" size={14} /> Add a memory</button>
  {/if}
</div>

<Modal bind:open={add} title="Add a memory">
  <form id="mem-add" onsubmit={create}>
    <div class="field"><label for="mem-kind">Kind</label>
      <select id="mem-kind" class="input" bind:value={aKind}>{#each Object.entries(KIND) as [k, l] (k)}<option value={k}>{l}</option>{/each}</select></div>
    <div class="field"><label for="mem-text">What to remember</label><textarea id="mem-text" class="input" rows="4" bind:value={aText} required></textarea></div>
    {#if aErr}<p class="err" role="alert">{aErr}</p>{/if}
  </form>
  {#snippet footer()}<button class="btn" onclick={() => (add = false)}>Cancel</button><button class="btn primary" type="submit" form="mem-add" disabled={!aText.trim()}>Add memory</button>{/snippet}
</Modal>
<Modal open={!!confirm} title="Delete this memory?">
  <div class="mtext"><Markdown text={confirm?.text ?? ''} /></div><p class="small muted">The agents stop using it. This cannot be undone.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirm = null)}>Cancel</button><button class="btn danger solid" onclick={remove}>Delete memory</button>{/snippet}
</Modal>

<style>
  .ml { display: grid; gap: 6px; }
  h3 { font-size: 14px; margin-top: 6px; }
  .hint { margin: -4px 0 2px; }
  ul { list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--border); }
  li { display: flex; align-items: flex-start; gap: 10px; padding: 8px 2px; border-bottom: 1px solid var(--border); }
  li[data-status='proposed'] { background: color-mix(in srgb, var(--warn) 5%, transparent); }
  .tx { flex: 1; min-width: 0; display: grid; gap: 2px; }
  .tx p { margin: 0; font-size: 14px; overflow-wrap: anywhere; }
  .mtext { position: relative; min-width: 0; overflow-x: auto; overscroll-behavior: contain; }
  .mtext :global(.prose table) { display: table; width: auto; max-width: none; overflow: visible; }
  .acts { display: flex; gap: 2px; flex: none; align-items: center; }
  .ed { flex: 1; display: grid; gap: 6px; }
  .add { justify-self: start; margin-top: 4px; }
</style>
