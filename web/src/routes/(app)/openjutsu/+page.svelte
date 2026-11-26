<script lang="ts">
  // OpenJutsu Studio: make pictures and videos from words, change things in a video you upload, and see everything you made before, underneath.
  // Three ways of working share one place and one history. Which of them are offered comes from what the server allows this person (never guessed).
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { onMount } from 'svelte';
  import { app } from '$lib/session.svelte';
  import ExpBack from '$lib/components/ExpBack.svelte';
  import ImageStudio from '$lib/components/media/ImageStudio.svelte';
  import VideoStudio from '$lib/components/media/VideoStudio.svelte';
  import ReplaceStudio from '$lib/components/studio/ReplaceStudio.svelte';
  import { History } from '$lib/history/store.svelte';
  import type { HistoryRow } from '$lib/history/types';

  type Mode = 'picture' | 'video' | 'replace';
  const ops = $derived(app.me?.ui?.operations ?? {});
  const modes = $derived<{ id: Mode; label: string; on: boolean; why: string }[]>([
    { id: 'picture', label: 'Pictures', on: !!ops.image?.enabled, why: ops.image?.reason ?? '' },
    { id: 'video', label: 'Videos', on: !!ops.video?.enabled, why: ops.video?.reason ?? '' },
    { id: 'replace', label: 'Replace in a video', on: !!ops.openjutsu?.enabled, why: ops.openjutsu?.reason ?? '' }
  ]);
  const offered = $derived(modes.filter((m) => m.on));

  const history = new History();
  let mode = $state<Mode | null>(null);
  let reuseRow = $state<HistoryRow | null>(null);

  function fromUrl(): Mode | null {
    const u = page.url.searchParams, m = u.get('mode');
    if (u.has('project') || u.has('new') || u.has('job') || u.has('step') || m === 'replace') return 'replace';
    return m === 'picture' || m === 'video' ? m : null;
  }
  onMount(() => { history.load(); history.start(); return () => history.stop(); });
  // the first offered way of working when the address does not name one; a name that is not offered falls back too
  $effect(() => {
    const want = mode ?? fromUrl();
    const ok = offered.find((m) => m.id === want) ?? offered[0];
    if (ok && ok.id !== mode) mode = ok.id;
  });

  function choose(m: Mode) {
    if (m === mode) return;
    mode = m;
    goto(`/openjutsu?mode=${m}`, { replaceState: true });
  }
  /** a history row of the other kind of media: switch to it and hand the row over once its form is on screen */
  function reuseOther(k: 'image' | 'video', r: HistoryRow) { reuseRow = r; choose(k === 'image' ? 'picture' : 'video'); }
</script>

<svelte:head><title>OpenJutsu Studio</title></svelte:head>

<div class="os">
  <header class="top">
    <div class="head"><ExpBack /><h1>OpenJutsu Studio</h1></div>
    {#if offered.length > 1}
      <div class="tabs" role="tablist" aria-label="What to make">
        {#each offered as m (m.id)}
          <button type="button" role="tab" id={`os-tab-${m.id}`} aria-selected={mode === m.id} aria-controls="os-panel" class:on={mode === m.id} onclick={() => choose(m.id)} data-testid={`os-${m.id}`}>{m.label}</button>
        {/each}
      </div>
    {/if}
  </header>

  {#if !offered.length}
    <div class="gate">
      <div class="notice warn" role="status"><div><strong>OpenJutsu Studio is not available to you.</strong> {ops.image?.reason || ops.video?.reason || ops.openjutsu?.reason || 'It is turned off, or your account does not have permission to use it. If you think you should have access, ask your administrator.'}</div></div>
      <a class="btn" href="/chat">Go to chat</a>
    </div>
  {:else}
    <div id="os-panel" role="tabpanel" aria-labelledby={mode ? `os-tab-${mode}` : undefined}>
      {#if mode === 'picture'}
        <ImageStudio {history} {reuseRow} onreused={() => (reuseRow = null)} onkind={reuseOther} />
      {:else if mode === 'video'}
        <VideoStudio {history} {reuseRow} onreused={() => (reuseRow = null)} onkind={reuseOther} />
      {:else if mode === 'replace'}
        <ReplaceStudio />
      {/if}
    </div>
  {/if}
</div>

<style>
  .os { width: 100%; max-width: 1440px; margin: 0 auto; padding: 16px 24px 0; display: grid; gap: 4px; align-content: start; min-width: 0; }
  .top { display: flex; align-items: center; justify-content: space-between; gap: 12px 24px; flex-wrap: wrap; }
  .head { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
  .top h1 { margin: 0; font-size: 20px; }
  .tabs { display: inline-flex; gap: 2px; padding: 2px; border-radius: 999px; background: var(--bg-2); }
  .tabs button { all: unset; box-sizing: border-box; height: 32px; padding: 0 16px; border-radius: 999px; cursor: pointer; font-size: 13.5px; color: var(--fg-muted); display: inline-flex; align-items: center; }
  .tabs button:hover { color: var(--fg); } .tabs button.on { background: var(--surface); color: var(--fg); font-weight: 600; box-shadow: var(--shadow-sm); }
  .tabs button:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .gate { max-width: 560px; margin: 32px auto; display: grid; gap: var(--s3); }
  /* the form screens bring their own side padding: take the shell's away so the two do not add up */
  #os-panel :global(.studio) { padding-inline: 0; }
  #os-panel { min-width: 0; }
  @media (max-width: 899px) { .os { padding: 12px 16px 0; } }
</style>
