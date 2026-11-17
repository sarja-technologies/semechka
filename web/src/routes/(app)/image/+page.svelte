<script lang="ts">
  import ExpBack from '$lib/components/ExpBack.svelte';
  import MediaStudio from '$lib/components/media/MediaStudio.svelte';
</script>
<svelte:head><title>Images · Experiments</title></svelte:head>
<div class="head"><ExpBack /><h1>Images</h1></div>
<MediaStudio kind="image" />
<style>.head { display: flex; align-items: center; padding: 16px 24px 0; max-width: 1440px; width: 100%; margin: 0 auto; } @media (max-width: 899px) { .head { display: flex; align-items: center; padding: 12px 16px 0; } }</style>
