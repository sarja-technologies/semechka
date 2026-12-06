<script lang="ts">
  import { goto } from '$app/navigation';
  import { app } from '$lib/session.svelte';
  import { homeHref } from '$lib/nav';
  import { gate } from '$lib/work2/gate.svelte';

  $effect(() => {
    const ui = app.me?.ui;
    if (!ui) return;
    if (ui.modes?.work && !gate.checked) return;
    goto(homeHref(ui, { work: gate.enabled }), { replaceState: true });
  });
</script>
<p class="muted" style="padding:24px" role="status">Opening…</p>
