<script lang="ts">
  // Semechka Work (0.22.0). Whether it is offered, and to whom, is the server's decision (GET /api/work/v2/status); this
  // screen only explains a refusal in words, and opens profiles once Work is available.
  import { app } from '$lib/session.svelte';
  import { gate, loadGate } from '$lib/work2/gate.svelte';
  import { ensureWork, w2 } from '$lib/work2/store.svelte';
  let { children } = $props();
  $effect(() => { if (app.me?.user?.id) void ensureWork(); });
  async function retry() { await loadGate(app.me, true); if (gate.enabled) await ensureWork(); }
</script>

{#if !gate.checked}
  <p class="small muted pad" role="status">Opening Work…</p>
{:else if !gate.enabled}
  <div class="off">
    <h1>{gate.why?.kind === 'offline' ? 'The server cannot be reached' : 'Work is not available'}</h1>
    <p class="muted">{gate.why?.message ?? 'Work is not available to you.'}</p>
    {#if gate.why?.kind === 'offline' || gate.why?.kind === 'error'}<button class="btn" onclick={retry}>Try again</button>
    {:else}<a class="btn" href="/chat">Go to Chat</a>{/if}
  </div>
{:else if w2.profilesError && !w2.profiles.length}
  <div class="off"><h1>Your profiles could not be loaded</h1><p class="muted">{w2.profilesError}</p><button class="btn" onclick={retry}>Try again</button></div>
{:else}
  {@render children()}
{/if}

<style>
  .pad { padding: 24px; }
  .off { margin: auto; max-width: 440px; padding: 24px; display: grid; gap: 10px; justify-items: center; text-align: center; }
  .off h1 { font-size: 20px; }
  .off p { margin: 0; }
</style>
