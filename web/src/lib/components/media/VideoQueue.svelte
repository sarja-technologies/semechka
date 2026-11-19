<script lang="ts">
  // Structured Video Generation Queue panel: Active (Generating / Enhancing), Up Next (Pending, reorderable),
  // and Completed / Failed / Cancelled with individual video previews and playback.
  import Icon from '$lib/components/Icon.svelte';
  import VideoQueueItem from './VideoQueueItem.svelte';
  import type { MediaQueue, QueueJob } from '$lib/media/queue.svelte';

  let {
    queue,
    onreuse
  }: {
    queue: MediaQueue;
    onreuse?: (job: QueueJob) => void;
  } = $props();

  let draggedId = $state<string | null>(null);

  function handleDragStart(e: DragEvent, id: string) {
    draggedId = id;
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', id);
    }
  }

  function handleDragOver(e: DragEvent, _id: string) {
    if (!draggedId) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
  }

  function handleDrop(e: DragEvent, targetId: string) {
    e.preventDefault();
    const fromId = draggedId ?? e.dataTransfer?.getData('text/plain');
    draggedId = null;
    if (!fromId || fromId === targetId) return;
    const ids = queue.pending.map((j) => j.id);
    const fromIdx = ids.indexOf(fromId);
    const toIdx = ids.indexOf(targetId);
    if (fromIdx < 0 || toIdx < 0) return;
    ids.splice(fromIdx, 1);
    ids.splice(toIdx, 0, fromId);
    queue.reorder(ids);
  }

  const totalCount = $derived(queue.active.length + queue.pending.length + queue.finished.length);
</script>

<section class="vq" aria-label="Video generation queue" data-testid="video-queue">
  <header class="vq-head">
    <div>
      <h2>Generation queue</h2>
      <p class="tiny muted">
        {queue.counts.active} running · {queue.counts.pending} pending · {queue.counts.completed} completed
        {#if queue.concurrency === 1} · 1 GPU slot (sequential to protect unified memory){:else} · up to {queue.concurrency} running at once{/if}
      </p>
    </div>
    <button type="button" class="btn ghost sm" onclick={() => queue.load()} disabled={queue.loading}>Refresh</button>
  </header>

  {#if queue.error}
    <div class="notice bad" role="alert"><div>{queue.error}</div></div>
  {/if}

  {#if !queue.loaded && queue.loading}
    <div class="blank"><p class="small muted" role="status">Loading queue…</p></div>
  {:else if totalCount === 0}
    <div class="blank" data-testid="video-queue-empty">
      <Icon name="video" size={28} />
      <p>Your video queue is empty.</p>
      <p class="small muted">Add one or more prompts on the left. You can keep preparing and queueing new clips while earlier videos generate.</p>
    </div>
  {:else}
    {#if queue.active.length}
      <div class="vq-sec" data-testid="queue-section-active">
        <h3 class="sec-h">Active ({queue.active.length})</h3>
        <div class="vq-list">
          {#each queue.active as job (job.id)}
            <VideoQueueItem
              {job}
              busy={!!queue.busyIds[job.id]}
              oncancel={(id) => queue.cancel(id)}
              onreuse={onreuse}
            />
          {/each}
        </div>
      </div>
    {/if}

    {#if queue.pending.length}
      <div class="vq-sec" data-testid="queue-section-pending">
        <h3 class="sec-h">Up next ({queue.pending.length}) <span class="tiny muted">Drag or use ↑/↓ to reorder</span></h3>
        <div class="vq-list">
          {#each queue.pending as job, i (job.id)}
            <VideoQueueItem
              {job}
              index={i}
              totalPending={queue.pending.length}
              busy={!!queue.busyIds[job.id]}
              oncancel={(id) => queue.cancel(id)}
              onmove={(id, d) => queue.move(id, d)}
              onreuse={onreuse}
              ondragstart={handleDragStart}
              ondragover={handleDragOver}
              ondrop={handleDrop}
            />
          {/each}
        </div>
      </div>
    {/if}

    {#if queue.finished.length}
      <div class="vq-sec" data-testid="queue-section-finished">
        <h3 class="sec-h">Completed &amp; recent ({queue.finished.length})</h3>
        <div class="vq-list">
          {#each queue.finished as job (job.id)}
            <VideoQueueItem
              {job}
              busy={!!queue.busyIds[job.id]}
              onretry={(id) => queue.retry(id)}
              onreuse={onreuse}
              onremove={(id) => queue.remove(id)}
            />
          {/each}
        </div>
      </div>
    {/if}
  {/if}
</section>

<style>
  .vq { display: grid; gap: 16px; min-width: 0; align-content: start; }
  .vq-head { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 8px; }
  .vq-head h2 { margin: 0; font-size: 17px; font-weight: 600; }
  .vq-head p { margin: 2px 0 0; }
  .vq-sec { display: grid; gap: 8px; }
  .sec-h { margin: 0; font-size: 13px; font-weight: 600; color: var(--fg-muted); display: flex; align-items: baseline; gap: 8px; }
  .vq-list { display: grid; gap: 10px; }
  .blank { display: grid; place-content: center; justify-items: center; gap: 4px; text-align: center; min-height: 280px; border: 1px dashed var(--border-strong); border-radius: var(--radius-menu); color: var(--fg-muted); padding: 28px; }
  .blank p { margin: 0; max-width: 48ch; }
  .blank p:first-of-type { color: var(--fg); font-size: 15px; margin-top: 6px; }
</style>
