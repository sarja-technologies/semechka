<script lang="ts">
  import { page } from '$app/state';
  import { tick } from 'svelte';
  import WorkConversation from '$lib/components/work2/WorkConversation.svelte';
  import * as W from '$lib/work2/client';
  import { panel, showTab } from '$lib/work2/panel.svelte';
  import { openProject, selectProfile, w2 } from '$lib/work2/store.svelte';

  const highlightMsgId = $derived(page.url.searchParams.get('m') || null);
  const artifactParam = $derived(page.url.searchParams.get('artifact') || null);

  // A chat keeps its own profile and project, however it was opened (a link, a reload, Back, the sidebar). Its profile becomes
  // the active one when it is one of this person's, and its project is loaded into the list the conversation screen reads.
  // A chat that cannot be read here is left to the conversation screen, which shows its own error.
  $effect(() => {
    const id = page.params.cid ?? '';
    if (!id || !w2.profilesLoaded) return;
    let current = true;
    W.conversation(id).then(async (c) => {
      if (!current) return;
      if (c.profile_id !== w2.profileId && w2.profiles.some((p) => p.id === c.profile_id)) await selectProfile(c.profile_id);
      if (current && c.project_id) await openProject(c.project_id).catch(() => undefined);
    }).catch(() => undefined);
    return () => { current = false; };
  });

  $effect(() => {
    const id = page.params.cid ?? '';
    const aid = artifactParam;
    if (!id || !aid) return;
    let alive = true;
    const apply = () => {
      if (!alive) return;
      panel.fromLink = true;
      showTab('artifacts', { artifact: aid, deep: true });
    };
    void tick().then(apply);
    const t = setTimeout(apply, 140);
    return () => { alive = false; clearTimeout(t); };
  });
</script>
<WorkConversation cid={page.params.cid ?? ''} {highlightMsgId} />
