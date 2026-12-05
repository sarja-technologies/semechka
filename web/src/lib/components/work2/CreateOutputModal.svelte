<script lang="ts">
  // Create a new text/code/CSV/HTML deliverable or upload a deliverable file directly into the conversation.
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import * as W from '$lib/work2/client';
  import { bytes } from '$lib/work2/format';
  import { toast } from '$lib/toast.svelte';
  import type { ArtifactRec } from '$lib/work2/types';

  let {
    open = $bindable(false),
    cid,
    oncreated
  }: {
    open: boolean;
    cid: string;
    oncreated?: (a: ArtifactRec) => void;
  } = $props();

  type FormatKey = 'markdown' | 'code' | 'csv' | 'html' | 'text';
  const FORMATS: { key: FormatKey; label: string; kind: string; mime: string; ext: string; placeholder: string }[] = [
    { key: 'markdown', label: 'Markdown', kind: 'document', mime: 'text/markdown', ext: '.md', placeholder: '# Title\n\nWrite Markdown content...' },
    { key: 'code', label: 'Code', kind: 'code', mime: 'text/plain', ext: '.py', placeholder: '# Source code...' },
    { key: 'csv', label: 'CSV', kind: 'spreadsheet', mime: 'text/csv', ext: '.csv', placeholder: 'column_a,column_b\n1,2\n' },
    { key: 'html', label: 'HTML', kind: 'html', mime: 'text/html', ext: '.html', placeholder: '<!doctype html>\n<html>\n<body>\n  <h1>Report</h1>\n</body>\n</html>' },
    { key: 'text', label: 'Plain Text', kind: 'document', mime: 'text/plain', ext: '.txt', placeholder: 'Plain text notes...' }
  ];

  let mode = $state<'create' | 'upload'>('create');
  let format = $state<FormatKey>('markdown');
  let title = $state('');
  let content = $state('');
  let note = $state('');
  let file = $state<File | null>(null);
  let busy = $state(false);
  let error = $state('');
  let fileInput: HTMLInputElement | undefined = $state();

  const fmt = $derived(FORMATS.find((f) => f.key === format) ?? FORMATS[0]);

  $effect(() => {
    if (open) {
      error = '';
      busy = false;
    }
  });

  function resetForm() {
    title = '';
    content = '';
    note = '';
    file = null;
    error = '';
  }

  function inferMime(name: string, fallback: string): string {
    const ext = (name.split('.').pop() ?? '').toLowerCase();
    const map: Record<string, string> = {
      md: 'text/markdown',
      markdown: 'text/markdown',
      csv: 'text/csv',
      tsv: 'text/tab-separated-values',
      html: 'text/html',
      htm: 'text/html',
      json: 'application/json',
      py: 'text/x-python',
      ts: 'text/typescript',
      js: 'text/javascript',
      sql: 'text/plain',
      txt: 'text/plain'
    };
    return map[ext] ?? fallback;
  }

  function resolvedTitle(): string {
    const raw = title.trim();
    if (!raw) return `untitled${fmt.ext}`;
    if (/\.[A-Za-z0-9]{1,8}$/.test(raw)) return raw;
    return `${raw}${fmt.ext}`;
  }

  async function submitCreate(e: SubmitEvent) {
    e.preventDefault();
    if (!cid || busy) return;
    busy = true;
    error = '';
    try {
      const finalTitle = resolvedTitle();
      const mime = inferMime(finalTitle, fmt.mime);
      const created = await W.createArtifactJson(cid, {
        title: finalTitle,
        kind: fmt.kind,
        content,
        mime,
        note: note.trim() || 'Created'
      });
      toast(`Created ${created.title || finalTitle}`);
      open = false;
      resetForm();
      oncreated?.(created as ArtifactRec);
    } catch (err) {
      error = W.errMsg(err);
    } finally {
      busy = false;
    }
  }

  async function submitUpload(e: SubmitEvent) {
    e.preventDefault();
    if (!cid || !file || busy) return;
    busy = true;
    error = '';
    try {
      const fd = new FormData();
      fd.append('file', file, file.name);
      if (title.trim()) fd.append('title', title.trim());
      if (note.trim()) fd.append('note', note.trim());
      const created = await W.uploadArtifact(cid, fd);
      toast(`Uploaded ${created.title || file.name}`);
      open = false;
      resetForm();
      oncreated?.(created as ArtifactRec);
    } catch (err) {
      error = W.errMsg(err);
    } finally {
      busy = false;
    }
  }

  function onFilePick(e: Event) {
    const inp = e.currentTarget as HTMLInputElement;
    const picked = inp.files?.[0] ?? null;
    if (picked) {
      file = picked;
      if (!title.trim()) title = picked.name;
    }
    inp.value = '';
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    const dropped = e.dataTransfer?.files?.[0] ?? null;
    if (dropped) {
      file = dropped;
      if (!title.trim()) title = dropped.name;
    }
  }
</script>

<Modal bind:open title="Create an output">
  <div class="tabs" role="tablist" aria-label="Output creation mode">
    <button type="button" role="tab" aria-selected={mode === 'create'} class:on={mode === 'create'} onclick={() => { mode = 'create'; error = ''; }}>
      <Icon name="edit" size={14} /> Write output
    </button>
    <button type="button" role="tab" aria-selected={mode === 'upload'} class:on={mode === 'upload'} onclick={() => { mode = 'upload'; error = ''; }}>
      <Icon name="upload" size={14} /> Upload file
    </button>
  </div>

  {#if mode === 'create'}
    <form id="create-output-form" class="form" onsubmit={submitCreate}>
      <div class="field">
        <span class="label">Format</span>
        <div class="fmts" role="radiogroup" aria-label="Output format">
          {#each FORMATS as f (f.key)}
            <button type="button" role="radio" aria-checked={format === f.key} class="fmt" class:on={format === f.key} onclick={() => (format = f.key)}>
              {f.label}
            </button>
          {/each}
        </div>
      </div>

      <div class="field">
        <label for="co-title">Title</label>
        <input id="co-title" class="input" bind:value={title} maxlength="240" placeholder={`e.g. summary${fmt.ext}`} />
      </div>

      <div class="field">
        <label for="co-content">Content</label>
        <textarea
          id="co-content"
          class="input content-ta"
          class:mono={format !== 'markdown' && format !== 'text'}
          rows="10"
          bind:value={content}
          placeholder={fmt.placeholder}
        ></textarea>
      </div>

      <div class="field last">
        <label for="co-note">Version note (optional)</label>
        <input id="co-note" class="input" bind:value={note} maxlength="240" placeholder="Initial draft" />
      </div>

      {#if error}<p class="err" role="alert">{error}</p>{/if}
    </form>
  {:else}
    <form id="upload-output-form" class="form" onsubmit={submitUpload}>
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        class="drop"
        ondragover={(e) => e.preventDefault()}
        ondrop={onDrop}
      >
        <input type="file" hidden bind:this={fileInput} onchange={onFilePick} />
        {#if file}
          <div class="picked">
            <Icon name="file" size={18} />
            <div class="picked-tx">
              <span class="picked-name">{file.name}</span>
              <span class="tiny muted">{bytes(file.size)}</span>
            </div>
            <button type="button" class="btn ghost sm" onclick={() => fileInput?.click()}>Replace</button>
          </div>
        {:else}
          <Icon name="upload" size={20} />
          <p class="small">Drop a file here, or choose one from your device.</p>
          <button type="button" class="btn sm" onclick={() => fileInput?.click()}>Choose file</button>
        {/if}
      </div>

      <div class="field">
        <label for="uo-title">Display title (optional)</label>
        <input id="uo-title" class="input" bind:value={title} maxlength="240" placeholder={file?.name || 'Defaults to file name'} />
      </div>

      <div class="field last">
        <label for="uo-note">Version note (optional)</label>
        <input id="uo-note" class="input" bind:value={note} maxlength="240" placeholder="Uploaded" />
      </div>

      {#if error}<p class="err" role="alert">{error}</p>{/if}
    </form>
  {/if}

  {#snippet footer()}
    <button type="button" class="btn" onclick={() => (open = false)} disabled={busy}>Cancel</button>
    {#if mode === 'create'}
      <button type="submit" form="create-output-form" class="btn primary" disabled={busy || !content.trim()}>
        {busy ? 'Creating…' : 'Create output'}
      </button>
    {:else}
      <button type="submit" form="upload-output-form" class="btn primary" disabled={busy || !file}>
        {busy ? 'Uploading…' : 'Upload output'}
      </button>
    {/if}
  {/snippet}
</Modal>

<style>
  .tabs { display: flex; gap: 4px; padding: 3px; background: var(--bg-2); border-radius: var(--radius-sm); margin-bottom: 14px; }
  .tabs button {
    all: unset; box-sizing: border-box; flex: 1; height: 30px; display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    border-radius: calc(var(--radius-sm) - 2px); font-size: 13px; font-weight: 500; color: var(--fg-2); cursor: pointer;
  }
  .tabs button:hover { color: var(--fg); }
  .tabs button.on { background: var(--card-bg); color: var(--fg); font-weight: 600; box-shadow: var(--shadow-sm); }
  .tabs button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }

  .form { display: grid; gap: 10px; }
  .field { margin-bottom: 0; }
  .field.last { margin-bottom: 0; }
  .fmts { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 2px; }
  .fmt {
    all: unset; box-sizing: border-box; height: 26px; padding: 0 10px; border-radius: 999px; font-size: 12.5px;
    border: 1px solid var(--border); background: var(--bg-2); color: var(--fg-2); cursor: pointer;
  }
  .fmt:hover { color: var(--fg); background: var(--hover); }
  .fmt.on { background: var(--selected); color: var(--fg); border-color: var(--border-strong); font-weight: 600; }
  .fmt:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .content-ta { min-height: 180px; font-size: 13px; line-height: 1.5; }
  .content-ta.mono { font-family: var(--mono); }

  .drop {
    display: grid; place-items: center; gap: 8px; padding: 20px 14px; text-align: center;
    border: 1px dashed var(--border-strong); border-radius: var(--radius); background: var(--bg-2); color: var(--fg-2);
  }
  .drop p { margin: 0; }
  .picked { display: flex; align-items: center; gap: 10px; width: 100%; text-align: left; }
  .picked-tx { flex: 1; min-width: 0; display: grid; }
  .picked-name { font-size: 13.5px; font-weight: 500; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
