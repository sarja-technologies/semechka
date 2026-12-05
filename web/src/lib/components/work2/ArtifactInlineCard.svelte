<script lang="ts">
  // Inline deliverable card shown beneath an assistant answer or active run: direct preview in the Artifacts sidebar,
  // inline media rendering for images and videos, and one-click download.
  import Icon from '$lib/components/Icon.svelte';
  import { artifactContentUrl, artifactPreviewUrl } from '$lib/work2/client';
  import { bytes, fileIcon } from '$lib/work2/format';
  import { artifactName, kindLabel } from '$lib/work2/sidebar';
  import type { ArtifactRec } from '$lib/work2/types';

  let { a, onpreview }: { a: ArtifactRec; onpreview: (id: string) => void } = $props();

  const name = $derived(artifactName(a.title, a.workspace_path));
  const mime = $derived((a.mime ?? '').toLowerCase());
  const pathHint = $derived(a.workspace_path ?? a.title ?? '');
  const isImage = $derived(a.kind === 'image' || mime.startsWith('image/'));
  const isVideo = $derived(a.kind === 'video' || mime.startsWith('video/') || /\.(mp4|webm|mov)$/i.test(pathHint));
  const isAudio = $derived(a.kind === 'audio' || mime.startsWith('audio/') || /\.(mp3|wav|ogg|m4a|flac)$/i.test(pathHint));
  const icon = $derived(
    a.kind === 'chart' ? 'usage'
      : a.kind === 'presentation' ? 'presentation'
      : a.kind === 'spreadsheet' ? 'spreadsheet'
      : fileIcon(pathHint, 'file', mime)
  );
  const meta = $derived([kindLabel(a.kind), a.size != null ? bytes(a.size) : ''].filter(Boolean).join(' · '));
</script>

<div class="acard" data-testid="artifact-card" data-artifact={a.id}>
  {#if isImage}
    <button type="button" class="media" onclick={() => onpreview(a.id)} aria-label={`Preview ${name}`}>
      <img src={artifactPreviewUrl(a.id)} alt={name} loading="lazy" />
    </button>
  {:else if isVideo}
    <div class="media video">
      <!-- svelte-ignore a11y_media_has_caption -->
      <video controls preload="metadata" src={artifactPreviewUrl(a.id)}></video>
    </div>
  {:else if isAudio}
    <div class="media audio">
      <!-- svelte-ignore a11y_media_has_caption -->
      <audio controls preload="metadata" src={artifactPreviewUrl(a.id)}></audio>
    </div>
  {/if}
  <div class="bar">
    <button type="button" class="open" onclick={() => onpreview(a.id)} title={`Preview ${name}`}>
      <span class="ico"><Icon name={icon} size={17} /></span>
      <span class="txt">
        <span class="nm">{name}</span>
        <span class="mt">{meta}</span>
      </span>
    </button>
    <div class="btns">
      <button type="button" class="btn ghost sm" onclick={() => onpreview(a.id)}>Preview</button>
      <a class="btn ghost icon sm" href={artifactContentUrl(a.id)} download aria-label={`Download ${name}`} title={`Download ${name}`}>
        <Icon name="download" size={15} />
      </a>
    </div>
  </div>
</div>

<style>
  .acard {
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--card-bg);
    overflow: hidden;
    display: grid;
    min-width: 0;
    transition: border-color var(--fast) var(--ease);
  }
  .acard:hover { border-color: var(--border-strong); }
  .media {
    all: unset;
    box-sizing: border-box;
    display: grid;
    place-items: center;
    background: var(--bg-2);
    border-bottom: 1px solid var(--border);
    max-height: 280px;
    overflow: hidden;
    cursor: pointer;
  }
  .media.video, .media.audio { cursor: default; }
  .media.audio { padding: 10px 12px; }
  .media audio { width: 100%; }
  .media img, .media video { display: block; max-width: 100%; max-height: 280px; object-fit: contain; }
  .bar { display: flex; align-items: center; gap: 8px; padding: 8px 10px; min-width: 0; }
  .open {
    all: unset;
    box-sizing: border-box;
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 10px;
    cursor: pointer;
    border-radius: var(--radius-sm);
  }
  .open:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .ico {
    width: 32px;
    height: 32px;
    border-radius: var(--radius-sm);
    background: var(--bg-2);
    color: var(--fg-2);
    display: grid;
    place-items: center;
    flex: none;
  }
  .txt { display: grid; gap: 1px; min-width: 0; }
  .nm { font-size: 13.5px; font-weight: 500; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .mt { font-size: 12px; color: var(--fg-muted); font-variant-numeric: tabular-nums; }
  .btns { display: inline-flex; align-items: center; gap: 2px; flex: none; }
</style>
