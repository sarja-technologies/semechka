<script lang="ts">
  // An agent is parked until a person decides. Nothing runs before Approve; Deny tells the agent no (it can try another way).
  // Once decided, the card folds to one line that says what happened.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { approvalCommand } from '$lib/work2/approvalText';
  import type { ApprovalView } from '$lib/work2/fold';
  let { a, who, ondecide, disabled = false }: { a: ApprovalView; who: string; ondecide: (id: string, d: 'approve' | 'deny', note?: string) => Promise<boolean>; disabled?: boolean } = $props();

  const VERB: Record<string, string> = {
    write: 'wants to change files in the workspace', exec: 'wants to run a command', install: 'wants to run a command with network access',
    browser_read: 'wants to open a web page', browser_act: 'wants to act on a web page', delete: 'wants to delete workspace files',
    record: 'wants to save this to memory', external: 'wants to do something outside the workspace'
  };
  const verb = $derived(VERB[a.effect ?? ''] ?? `asks to use ${a.tool}`);
  // What it will do. The main argument (the command, the path, the query) is shown exactly as the tool receives it: the
  // title is only a summary (it joins lines and cuts long text), so it is the fallback, not the command. The other arguments follow.
  const shown = $derived(approvalCommand(a.tool, a.args, a.title));
  const done: Record<string, string> = { approve: 'Approved', deny: 'Denied', expired: 'Denied: nobody answered in time', cancelled: 'Cancelled with the run' };
  let busy = $state(false), noting = $state(false), note = $state('');
  async function go(d: 'approve' | 'deny') { busy = true; try { if (await ondecide(a.id, d, note.trim() || undefined)) { noting = false; } } finally { busy = false; } }
</script>

{#if a.decision}
  <p class="done" data-approval={a.id} data-decision={a.decision}>
    <span class="res" class:bad={a.decision !== 'approve'}>{done[a.decision] ?? a.decision}</span>
    <span class="ttl" title={a.title}>{who}: {a.title}</span>
  </p>
{:else}
  <section class="ask" role="alert" aria-labelledby={`ap-${a.id}`} data-approval={a.id}>
    <h3 id={`ap-${a.id}`}>{who} {verb}</h3>
    {#if a.reason}<div class="why"><Markdown text={a.reason} /></div>{/if}
    <!-- the command, path or change itself is never formatted: it is shown exactly as it will run -->
    <pre class="what"><code>{shown.command}{#if shown.detail}{'\n'}{shown.detail}{/if}</code></pre>
    {#if a.risk}<div class="risk"><Icon name="warn" size={13} /><div class="rtext"><Markdown text={a.risk} /></div></div>{/if}
    {#if noting}
      <label class="sr-only" for={`note-${a.id}`}>Note to the agent</label>
      <input id={`note-${a.id}`} class="input note" bind:value={note} maxlength="500" placeholder="Note to the agent (optional)" />
    {/if}
    <div class="acts">
      <button class="btn primary sm" disabled={busy || disabled} onclick={() => go('approve')}>Approve</button>
      <button class="btn sm" disabled={busy || disabled} onclick={() => go('deny')}>Deny</button>
      {#if !noting}<button class="btn ghost sm" disabled={busy || disabled} onclick={() => (noting = true)}>Add a note</button>{/if}
    </div>
  </section>
{/if}

<style>
  .ask { border: 1px solid color-mix(in srgb, var(--warn) 45%, var(--border)); background: var(--warn-soft); border-radius: var(--radius); padding: 10px 12px; margin: 6px 0 12px; display: grid; gap: 8px; }
  h3 { font-size: 14px; font-weight: 600; }
  /* agent text: formatted, but at the card's own size, so a heading in it cannot look like a control or a page title */
  .why, .rtext { min-width: 0; overflow-wrap: anywhere; font-size: 13px; }
  .why { color: var(--fg-2); }
  .why :global(.prose), .rtext :global(.prose) { font-size: inherit; line-height: 1.5; color: inherit; }
  .why :global(p), .rtext :global(p), .why :global(li), .rtext :global(li) { margin: 0; }
  .why :global(h1), .why :global(h2), .why :global(h3), .why :global(h4), .why :global(h5), .why :global(h6),
  .rtext :global(h1), .rtext :global(h2), .rtext :global(h3), .rtext :global(h4), .rtext :global(h5), .rtext :global(h6) { font-size: inherit; font-weight: 600; margin: 0; }
  .what { margin: 0; background: var(--card-bg); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 6px 10px; font: 12.5px/1.5 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 180px; overflow: auto; }
  .risk { margin: 0; font-size: 13px; color: var(--warn); display: flex; gap: 6px; align-items: flex-start; font-weight: 500; }
  .risk > :global(svg) { flex: none; margin-top: 2px; }
  .risk .rtext { font-weight: 500; }
  .acts { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .note { min-height: 30px; font-size: 13px; }
  .done { margin: 0 0 4px; padding: 0 6px; font-size: 13px; color: var(--fg-muted); display: flex; gap: 8px; align-items: baseline; min-width: 0; min-height: 26px; align-items: center; }
  .done .ttl { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .res { font-weight: 600; color: var(--success); white-space: nowrap; } .res.bad { color: var(--fg-2); }   /* red is only for failures: a refusal is neutral */
</style>
