<script lang="ts">
  // Read-only preview of one workspace file: highlighted text and code, rendered Markdown (with math), CSV table, picture,
  // video, audio, PDF, or HTML source + sandboxed preview.
  import hljs from 'highlight.js/lib/core';
  import Markdown from '$lib/components/Markdown.svelte';
  import { wsBlobUrl, wsText, errMsg, type WsOwner } from '$lib/work2/client';
  import { fileMarkdown, isMarkdownPath } from '$lib/work2/fileMarkdown';
  import { langFor, parseCsv, viewKind } from '$lib/work2/format';
  let { owner, path, mime = '' }: { owner: WsOwner; path: string; mime?: string } = $props();

  const kind = $derived(isMarkdownPath(path) ? 'markdown' : viewKind(path, mime));
  let text = $state(''), truncated = $state(false), loading = $state(false), error = $state(''), htmlPreview = $state(false), blob = $state('');
  const TYPE: Record<string, string> = {
    png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp', avif: 'image/avif', bmp: 'image/bmp', svg: 'image/svg+xml',
    mp4: 'video/mp4', webm: 'video/webm', mov: 'video/quicktime', mp3: 'audio/mpeg', wav: 'audio/wav', ogg: 'audio/ogg', m4a: 'audio/mp4'
  };
  $effect(() => {
    const p = path, k = kind;
    text = ''; error = ''; truncated = false; htmlPreview = false; blob = '';
    if (k === 'binary') return;
    loading = true;
    if (k === 'image' || k === 'pdf' || k === 'video' || k === 'audio') {
      let url = '', gone = false;
      const ext = (p.split('.').pop() ?? '').toLowerCase();
      const type = k === 'pdf' ? 'application/pdf' : (mime && mime !== 'application/octet-stream' ? mime : TYPE[ext] ?? 'application/octet-stream');
      wsBlobUrl(owner, p, type).then((u) => { url = u; if (gone) URL.revokeObjectURL(u); else blob = u; }).catch((e) => { if (!gone) error = errMsg(e); }).finally(() => { if (!gone) loading = false; });
      return () => { gone = true; if (url) URL.revokeObjectURL(url); };
    }
    wsText(owner, p).then((r) => { if (p === path) { text = r.text; truncated = r.truncated; } }).catch((e) => { if (p === path) error = errMsg(e); }).finally(() => { if (p === path) loading = false; });
  });
  const lang = $derived(langFor(path));
  const code = $derived(kind === 'text' || kind === 'html' ? (lang && hljs.getLanguage(lang) ? hljs.highlight(text, { language: lang, ignoreIllegals: true }).value : esc(text)) : '');
  function esc(s: string) { return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  const csv = $derived(kind === 'csv' && text ? parseCsv(text) : null);
  const lines = $derived(kind === 'text' || kind === 'html' ? text.split('\n').length : 0);
</script>

<div class="fv">
  {#if loading}<p class="small muted pad" role="status">Opening…</p>
  {:else if error}<div class="notice bad small pad" role="alert"><div>{error}</div></div>
  {:else if kind === 'image' && blob}<div class="img"><img src={blob} alt={path} /></div>
  {:else if kind === 'video' && blob}
    <div class="media-stage">
      <!-- svelte-ignore a11y_media_has_caption -->
      <video controls preload="metadata" src={blob}></video>
    </div>
  {:else if kind === 'audio' && blob}
    <div class="media-stage audio"><audio controls preload="metadata" src={blob}></audio></div>
  {:else if kind === 'pdf' && blob}<iframe class="pdf" src={blob} title={`PDF ${path}`}></iframe>
  {:else if kind === 'binary'}<p class="small muted pad">There is no preview for this kind of file. Download it to open it.</p>
  {:else}
    {#if truncated}<p class="tiny muted pad">Showing the first 1 MB. Download the file for the rest.</p>{/if}
    {#if kind === 'markdown'}<div class="md"><Markdown text={fileMarkdown(text)} /></div>
    {:else if csv}
      <div class="tablewrap csv"><table class="t"><caption class="sr-only">{path}</caption>
        {#if csv.rows[0]}<thead><tr>{#each csv.rows[0] as h, i (i)}<th scope="col">{h}</th>{/each}</tr></thead>{/if}
        <tbody>{#each csv.rows.slice(1) as r, i (i)}<tr>{#each r as c, j (j)}<td>{c}</td>{/each}</tr>{/each}</tbody></table></div>
      {#if csv.more}<p class="tiny muted pad">Showing the first {csv.rows.length} rows.</p>{/if}
    {:else}
      {#if kind === 'html'}<div class="seg" role="group" aria-label="Show as"><button class:on={!htmlPreview} aria-pressed={!htmlPreview} onclick={() => (htmlPreview = false)}>Source</button><button class:on={htmlPreview} aria-pressed={htmlPreview} onclick={() => (htmlPreview = true)}>Preview</button></div>{/if}
      {#if kind === 'html' && htmlPreview}
        <iframe class="doc" sandbox="" srcdoc={text} title={`Preview of ${path}`}></iframe>
      {:else}
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre class="code" tabindex="0" role="region" aria-label={`Contents of ${path}`} style:--gw="{String(lines).length + 1}ch"><code class="hljs">{@html code}</code></pre>
      {/if}
    {/if}
  {/if}
</div>

<style>
  .fv { min-height: 0; display: flex; flex-direction: column; flex: 1; }
  .pad { margin: 8px 12px; }
  .img { padding: 12px; display: grid; place-items: center; background: var(--bg-2); flex: 1; overflow: auto; }
  .img img { max-width: 100%; height: auto; display: block; border-radius: var(--radius-sm); }
  .media-stage { padding: 12px; display: grid; place-items: center; background: var(--m-stage); flex: 1; }
  .media-stage.audio { background: var(--bg-2); }
  .media-stage video { max-width: 100%; max-height: 60vh; }
  .media-stage audio { width: min(100%, 360px); }
  .pdf, .doc { flex: 1; width: 100%; min-height: 420px; border: 0; background: #fff; }
  .md { position: relative; padding: 12px 14px; overflow: auto; overscroll-behavior: contain; }
  .code { margin: 0; flex: 1; overflow: auto; padding: 10px 12px; font: 12.5px/1.55 var(--mono); white-space: pre; tab-size: 4; background: var(--card-bg); }
  .code:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .csv { margin: 8px 12px; max-height: 60vh; }
  .seg { display: inline-flex; gap: 2px; padding: 2px; margin: 8px 12px 4px; background: var(--bg-2); border-radius: 999px; align-self: flex-start; }
  .seg button { all: unset; cursor: pointer; padding: 0 10px; min-height: 24px; display: inline-flex; align-items: center; border-radius: 999px; font-size: 12px; color: var(--fg-muted); }
  .seg button.on { background: var(--card-bg); color: var(--fg); box-shadow: var(--shadow-sm); }
  .seg button:focus-visible { outline: 2px solid var(--accent); }
</style>
