<script lang="ts">
  import { page } from '$app/state';
  import WorkConversation from '$lib/components/work2/WorkConversation.svelte';
</script>
<WorkConversation cid={page.params.cid ?? ''} />
