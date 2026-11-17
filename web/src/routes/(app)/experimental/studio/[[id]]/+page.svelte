<script lang="ts">
  // The Conversation studio is Chat now: one conversation, one composer. Old links and bookmarks land on the same conversation there.
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { onMount } from 'svelte';
  onMount(() => { goto(`/chat${page.params.id ? `/${page.params.id}` : ''}${page.url.search}`, { replaceState: true }); });
</script>
<svelte:head><title>Opening Chat…</title></svelte:head>
<p class="muted" style="padding:24px" role="status">Opening…</p>
