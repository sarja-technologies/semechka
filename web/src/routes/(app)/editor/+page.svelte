<script lang="ts">
  // AI-Native Video Studio:
  // Prompt -> Generate (Image + Video) -> Queue -> Preview -> Add to Timeline -> Edit (Multitrack, Text, Transitions, Audio) -> Export MP4.
  // Independent of OpenJutsu Studio; shares Semechka's image/video models, Phase 2 persistent queue, and encrypted Library.
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { onMount, untrack } from 'svelte';
  import { app } from '$lib/session.svelte';
  import ExpBack from '$lib/components/ExpBack.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import MediaDropzone from '$lib/components/media/MediaDropzone.svelte';
  import MediaAssetPicker from '$lib/components/media/MediaAssetPicker.svelte';
  import MediaThumb from '$lib/components/media/MediaThumb.svelte';
  import Preview from '$lib/components/editor/Preview.svelte';
  import Timeline from '$lib/components/editor/Timeline.svelte';
  import Inspector from '$lib/components/editor/Inspector.svelte';
  import ExportDialog from '$lib/components/editor/ExportDialog.svelte';
  import StudioGeneratePanel, { type PrefillRequest } from '$lib/components/editor/StudioGeneratePanel.svelte';
  import StudioFilmPanel from '$lib/components/editor/StudioFilmPanel.svelte';
  import StudioMediaPanel from '$lib/components/editor/StudioMediaPanel.svelte';
  import { Editor } from '$lib/editor/store.svelte';
  import { MediaQueue } from '$lib/media/queue.svelte';
  import { Upload, isStudioFile, precheck } from '$lib/media/upload.svelte';
  import { fetchAsset, fmtDuration, type Asset } from '$lib/media/assets';
  import { toast } from '$lib/toast.svelte';

  const op = $derived(app.me?.ui?.operations?.editor);
  const ed = new Editor();
  let queue = $state<MediaQueue | null>(null);

  const id = $derived(page.url.searchParams.get('project'));
  const addId = $derived(page.url.searchParams.get('add'));

  let leftTab = $state<'generate' | 'media' | 'queue'>('generate');
  let genMode = $state<'single' | 'film'>('single');
  let prefill = $state<PrefillRequest | null>(null);
  let zoom = $state(64);
  let picker = $state(false);
  let pickerAccept = $state<'studio' | 'audio'>('studio');
  let exporting = $state(false);
  let uploads = $state<Upload[]>([]);
  let note = $state('');
  let fileInput: HTMLInputElement | undefined = $state();
  let audioInput: HTMLInputElement | undefined = $state();
  let confirmDel = $state('');

  // Resizable panel dimensions (desktop studio layout)
  let leftW = $state(348);
  let rightW = $state(304);
  let resizing = $state<'left' | 'right' | null>(null);
  let resX0 = 0, resW0 = 0;

  const maxMb = $derived<number>(app.me?.ui?.composer?.media_upload_max_mb ?? 512);
  const fmtDate = (t: number) =>
    new Date(t * 1000).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });

  // Open / close project when URL changes
  $effect(() => {
    const want = id, add = addId;
    untrack(() => {
      if (!op?.enabled) return;
      if (want && ed.project?.id !== want) {
        ed.open(want);
      } else if (!want && add) {
        startFrom(add);
      } else if (!want) {
        if (ed.project) ed.close();
        ed.list();
      }
    });
  });

  // Bind project-scoped generation queue whenever ed.project.id changes (covers create(), open(), and startFrom())
  $effect(() => {
    const pid = ed.project?.id ?? null;
    untrack(() => {
      if (queue?.projectId === pid) return;
      queue?.stop();
      if (!pid) {
        queue = null;
        return;
      }
      const q = new MediaQueue({ projectId: pid });
      q.oncomplete = (j) => {
        ed.loadProjectMedia();
        if (j.status === 'completed') toast(`${j.kind === 'image' ? 'Image' : 'Video'} ready in Project Media.`);
      };
      queue = q;
      q.start();
    });
  });

  onMount(() => {
    const leave = () => ed.flush(true);
    const hide = () => { if (document.visibilityState === 'hidden') ed.flush(true); };
    addEventListener('pagehide', leave);
    document.addEventListener('visibilitychange', hide);
    return () => {
      removeEventListener('pagehide', leave);
      document.removeEventListener('visibilitychange', hide);
      queue?.stop();
      ed.close();
    };
  });

  async function newProject(files: File[] = []) {
    const pid = await ed.create('Untitled project');
    if (!pid) return;
    await goto(`/editor?project=${pid}`);
    if (files.length) addFiles(files);
  }

  async function startFrom(assetId: string) {
    try {
      const a = await fetchAsset(assetId);
      const pid = await ed.create(a.name?.replace(/\.[A-Za-z0-9]{1,5}$/, '') || 'Untitled project', [a]);
      await goto(pid ? `/editor?project=${pid}` : '/editor', { replaceState: true });
    } catch {
      await goto('/editor', { replaceState: true });
    }
  }

  function addFiles(list: File[], addToTimeline = true) {
    note = '';
    const batch: Promise<Asset | null>[] = [];
    for (const f of list) {
      if (!isStudioFile(f)) { note = `${f.name} is not a supported image, video, or audio file.`; continue; }
      const why = precheck(f, maxMb);
      if (why) { note = why; continue; }
      const u = new Upload(f, false);
      uploads.push(u);
      batch.push(
        u.start().then((a) => {
          if (!a && u.status === 'error') note = `${f.name}: ${u.error}`;
          uploads = uploads.filter((x) => x !== u);
          return a;
        })
      );
    }
    Promise.all(batch).then((got) => {
      const ok = got.filter((a): a is Asset => !!a);
      if (!ok.length) return;
      if (addToTimeline) ed.add(ok);
      else {
        for (const a of ok) ed.pinMedia(a.id);
        ed.loadProjectMedia();
      }
    });
  }

  function onFiles(files: File[]) { if (ed.project) addFiles(files); else newProject(files); }
  function chosen(e: Event) { const i = e.currentTarget as HTMLInputElement; if (i.files) onFiles([...i.files]); i.value = ''; }

  function startResize(side: 'left' | 'right', e: PointerEvent) {
    resizing = side;
    resX0 = e.clientX;
    resW0 = side === 'left' ? leftW : rightW;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  }
  function moveResize(e: PointerEvent) {
    if (!resizing) return;
    const dx = e.clientX - resX0;
    if (resizing === 'left') leftW = Math.max(260, Math.min(520, resW0 + dx));
    else rightW = Math.max(240, Math.min(460, resW0 - dx));
  }
  function endResize() { resizing = null; }

  function inField(e: KeyboardEvent) {
    const t = e.target as HTMLElement;
    return !!t.closest('input, textarea, select, [contenteditable], [role="slider"]') || !!document.querySelector('[role="dialog"]');
  }
  function keys(e: KeyboardEvent) {
    if (!ed.project || inField(e)) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? ed.redo() : ed.undo(); }
    else if (mod && e.key.toLowerCase() === 'y') { e.preventDefault(); ed.redo(); }
    else if (e.key === ' ') { e.preventDefault(); if (ed.total > 0) ed.playing = !ed.playing; }
    else if (e.key.toLowerCase() === 's' && !mod) { e.preventDefault(); ed.split(); }
    else if ((e.key === 'Delete' || e.key === 'Backspace') && ed.selection) { e.preventDefault(); ed.removeSelected(); }
    else if (e.key === 'Home') { e.preventDefault(); ed.playing = false; ed.t = 0; }
    else if (e.key === 'End') { e.preventDefault(); ed.playing = false; ed.t = ed.total; }
    else if (e.key === 'ArrowLeft' && !e.altKey) { e.preventDefault(); ed.playing = false; ed.t = Math.max(0, ed.t - (e.shiftKey ? 1 : 1 / 30)); }
    else if (e.key === 'ArrowRight' && !e.altKey) { e.preventDefault(); ed.playing = false; ed.t = Math.min(ed.total, ed.t + (e.shiftKey ? 1 : 1 / 30)); }
  }

  const stateText = $derived({ saved: 'Saved', dirty: 'Unsaved…', saving: 'Saving…', error: 'Save error', conflict: 'Conflict' }[ed.saveState]);
  const mainIdx = $derived(ed.selected && (ed.selected.track ?? 0) === 0 ? ed.mainClips.findIndex((c) => c.id === ed.selected!.id) : -1);
  const liveQueueCount = $derived((queue?.counts.active ?? 0) + (queue?.counts.pending ?? 0));
  const mediaCount = $derived(ed.projectMedia.generated.length + ed.projectMedia.imported.length);
</script>

<svelte:head><title>{ed.project ? `${ed.project.title} — Video Studio` : 'Video Studio'}</title></svelte:head>
<svelte:window onkeydown={keys} />

{#if !op?.enabled}
  <div class="gate">
    <h1>Video Studio</h1>
    <div class="notice warn" role="status"><div><strong>Video Studio is not available to you.</strong> {op?.reason || 'It is turned off, or your account does not have permission to use it.'}</div></div>
    <a class="btn" href="/chat">Go to chat</a>
  </div>
{:else}
  <MediaDropzone onfiles={onFiles} hint="Drop images, videos, or audio" sub="Added directly to your Video Studio project.">
    {#if !id}
      <div class="list-wrap">
        <div class="top">
          <div class="head"><ExpBack /><h1>Video Studio</h1></div>
          <button type="button" class="btn primary" onclick={() => newProject()} data-testid="new-project">
            <Icon name="plus" size={15} /> New project
          </button>
        </div>
        {#if ed.error}<div class="notice bad" role="alert"><div>{ed.error}</div></div>{/if}
        {#if ed.loading}
          <p class="muted" role="status">Loading projects…</p>
        {:else if !ed.projects.length}
          <div class="start">
            <Icon name="imajutsu" size={30} />
            <p class="lead">AI-native video creation and editing workspace.</p>
            <p class="muted">Create a project, generate images and queue multiple videos directly inside the workspace, preview results as they finish, arrange them on a multitrack timeline with animated text, transitions, and audio, and export a finished MP4.</p>
            <div class="row">
              <button type="button" class="btn primary" onclick={() => newProject()} data-testid="empty-new-project"><Icon name="plus" size={15} /> New project</button>
              <button type="button" class="btn" onclick={() => fileInput?.click()}><Icon name="upload" size={15} /> Start from files</button>
            </div>
          </div>
        {:else}
          <ul class="plist" data-testid="projects">
            {#each ed.projects as p (p.id)}
              <li>
                <a class="po" href={`/editor?project=${p.id}`}>
                  <span class="pt">
                    {#if p.thumb}
                      <MediaThumb id={p.thumb} kind={p.thumb_kind ?? 'video'} ratio="16 / 9" badge={false} />
                    {:else}
                      <span class="nt"><Icon name="film" size={20} /></span>
                    {/if}
                  </span>
                  <span class="pm">
                    <strong>{p.title}</strong>
                    <span class="tiny muted">
                      {p.clips} {p.clips === 1 ? 'clip' : 'clips'}
                      {#if p.texts} · {p.texts} text{/if}
                      {#if p.audio_clips} · {p.audio_clips} audio{/if}
                      · {fmtDuration(p.duration, true) || '0:00'} · edited {fmtDate(p.updated_at)}
                    </span>
                  </span>
                </a>
                {#if confirmDel === p.id}
                  <span class="cf">
                    <button type="button" class="btn sm danger" onclick={() => { ed.remove(p.id); confirmDel = ''; }}>Delete</button>
                    <button type="button" class="btn sm ghost" onclick={() => (confirmDel = '')}>Keep</button>
                  </span>
                {:else}
                  <button type="button" class="btn sm ghost" onclick={() => (confirmDel = p.id)} aria-label={`Delete ${p.title}`}><Icon name="trash" size={14} /></button>
                {/if}
              </li>
            {/each}
          </ul>
          <p class="tiny muted">Deleting a project does not delete generated assets or exported videos in your Library.</p>
        {/if}
      </div>

    {:else if ed.loading && !ed.project}
      <p class="muted pad" role="status">Opening Video Studio project…</p>
    {:else if !ed.project}
      <div class="list-wrap">
        <div class="top"><a class="btn" href="/editor">All projects</a></div>
        <div class="notice bad" role="alert"><div>{ed.error || 'That project could not be opened.'}</div></div>
      </div>
    {:else}
      <div class="studio" data-testid="video-studio">
        <header class="topbar">
          <div class="ttl">
            <a class="back" href="/editor" aria-label="All projects"><span class="fl"><Icon name="chevron" size={14} /></span> Projects</a>
            <input class="name" value={ed.project.title} maxlength="120" aria-label="Project name" oninput={(e) => ed.rename(e.currentTarget.value)} data-testid="project-title" />
          </div>
          <div class="acts">
            <span class="save tiny" class:bad={ed.saveState === 'error' || ed.saveState === 'conflict'} role="status" aria-live="polite" data-testid="save-state">{stateText}</span>
            <button type="button" class="btn sm ghost" onclick={() => ed.undo()} disabled={!ed.undoable} aria-label="Undo" title="Undo (Ctrl+Z)"><Icon name="undo" size={15} /></button>
            <button type="button" class="btn sm ghost" onclick={() => ed.redo()} disabled={!ed.redoable} aria-label="Redo" title="Redo (Ctrl+Shift+Z)"><Icon name="redo" size={15} /></button>
            <button type="button" class="btn primary" onclick={() => (exporting = true)} disabled={!ed.mainClips.length} data-testid="export">
              <Icon name="download" size={15} /> Export
            </button>
          </div>
        </header>

        {#if ed.saveState === 'conflict'}
          <div class="notice warn" role="alert">
            <div><strong>{ed.saveError}</strong> Choose which version to keep.</div>
            <button type="button" class="btn sm" onclick={() => ed.resolve(false)}>Load server</button>
            <button type="button" class="btn sm" onclick={() => ed.resolve(true)}>Keep mine</button>
          </div>
        {:else if ed.saveState === 'error'}
          <div class="notice bad" role="alert">
            <div><strong>Could not save.</strong> {ed.saveError}</div>
            <button type="button" class="btn sm" onclick={() => ed.save()}>Retry</button>
          </div>
        {/if}
        {#if ed.error}<div class="notice bad" role="alert"><div>{ed.error}</div></div>{/if}

        <div class="workspace" style:--left-w={`${leftW}px`} style:--right-w={`${rightW}px`}>
          <!-- Left AI Creation + Media + Queue Panel -->
          <aside class="panel left" aria-label="Generate and project media">
            <div class="ptabs" role="tablist" aria-label="Studio workspace tabs">
              <button type="button" role="tab" aria-selected={leftTab === 'generate'} class:on={leftTab === 'generate'} onclick={() => (leftTab = 'generate')} data-testid="tab-generate">
                <Icon name="imajutsu" size={13} /> Generate
              </button>
              <button type="button" role="tab" aria-selected={leftTab === 'media'} class:on={leftTab === 'media'} onclick={() => { leftTab = 'media'; ed.loadProjectMedia(); }} data-testid="tab-media">
                <Icon name="library" size={13} /> Media {#if mediaCount}<span class="cnt">{mediaCount}</span>{/if}
              </button>
              <button type="button" role="tab" aria-selected={leftTab === 'queue'} class:on={leftTab === 'queue'} onclick={() => (leftTab = 'queue')} data-testid="tab-queue">
                <Icon name="list" size={13} /> Queue {#if liveQueueCount}<span class="cnt live">{liveQueueCount}</span>{/if}
              </button>
            </div>

            <div class="pbody">
              {#if queue}
                {#if leftTab === 'generate'}
                  <div class="mode-switch" role="tablist" aria-label="Generation mode">
                    <button type="button" role="tab" aria-selected={genMode === 'single'} class:on={genMode === 'single'} onclick={() => (genMode = 'single')} data-testid="mode-single-clip">Single Clip</button>
                    <button type="button" role="tab" aria-selected={genMode === 'film'} class:on={genMode === 'film'} onclick={() => (genMode = 'film')} data-testid="mode-film">Film</button>
                  </div>
                  {#if genMode === 'single'}
                    <StudioGeneratePanel
                      {ed}
                      {queue}
                      {prefill}
                      onqueued={() => { /* keep Generate open for rapid multi-prompt queueing! */ }}
                    />
                  {:else if ed.project}
                    <StudioFilmPanel
                      projectId={ed.project.id}
                      onSyncProject={() => { if (ed.project) { void ed.open(ed.project.id); void ed.loadProjectMedia(); } }}
                    />
                  {/if}
                {:else}
                  <StudioMediaPanel
                    {ed}
                    {queue}
                    mode={leftTab === 'queue' ? 'queue' : 'media'}
                    onregenerate={(info) => { prefill = { ...info, nonce: Date.now() }; genMode = 'single'; leftTab = 'generate'; }}
                    onuseasstart={(asset) => { prefill = { kind: 'video', startImage: asset, nonce: Date.now() }; genMode = 'single'; leftTab = 'generate'; }}
                    onupload={() => fileInput?.click()}
                    onlibrary={() => { pickerAccept = 'studio'; picker = true; }}
                  />
                {/if}
              {/if}
            </div>
          </aside>

          <!-- Left Resizer -->
          <!-- svelte-ignore a11y_no_static_element_interactions -->
          <div class="resizer" onpointerdown={(e) => startResize('left', e)} onpointermove={moveResize} onpointerup={endResize}></div>

          <!-- Center Live Composition Preview -->
          <main class="stage" aria-label="Preview stage">
            <Preview {ed} />
          </main>

          <!-- Right Resizer -->
          <!-- svelte-ignore a11y_no_static_element_interactions -->
          <div class="resizer" onpointerdown={(e) => startResize('right', e)} onpointermove={moveResize} onpointerup={endResize}></div>

          <!-- Right Context-Aware Properties Inspector -->
          <aside class="panel right" aria-label="Properties inspector">
            <div class="pbody">
              <Inspector {ed} />
            </div>
          </aside>
        </div>

        <!-- Bottom Interactive Multitrack Timeline -->
        <section class="tlp" aria-label="Multitrack timeline">
          <div class="tools">
            <button type="button" class="btn sm" onclick={() => ed.addText()} data-testid="add-text"><Icon name="edit" size={13} /> + Text</button>
            <button type="button" class="btn sm" onclick={() => audioInput?.click()} data-testid="add-audio"><Icon name="audio" size={13} /> + Audio</button>
            <span class="sep" aria-hidden="true"></span>
            <button type="button" class="btn sm" onclick={() => ed.split()} disabled={!ed.hasContent} title="Split at playhead (S)" data-testid="split"><Icon name="scissors" size={13} /> Split</button>
            <button type="button" class="btn sm" onclick={() => ed.selected && ed.duplicateClip(ed.selected.id)} disabled={!ed.selected}><Icon name="copy" size={13} /> Duplicate</button>
            <button type="button" class="btn sm" onclick={() => ed.selected && ed.moveMain(ed.selected.id, mainIdx - 1)} disabled={mainIdx <= 0} aria-label="Move earlier" title="Move earlier (Alt+←)"><span class="mv"><Icon name="chevron" size={13} /></span></button>
            <button type="button" class="btn sm" onclick={() => ed.selected && ed.moveMain(ed.selected.id, mainIdx + 1)} disabled={mainIdx < 0 || mainIdx >= ed.mainClips.length - 1} aria-label="Move later" title="Move later (Alt+→)"><Icon name="chevron" size={13} /></button>
            <button type="button" class="btn sm" onclick={() => ed.removeSelected()} disabled={!ed.selection} title="Delete selected (Delete)" data-testid="remove"><Icon name="trash" size={13} /> Remove</button>
            <span class="spacer"></span>
            <button type="button" class="btn sm ghost" onclick={() => fileInput?.click()} data-testid="add-file"><Icon name="upload" size={13} /> Upload</button>
            <button type="button" class="btn sm ghost" onclick={() => { pickerAccept = 'studio'; picker = true; }} data-testid="add-library"><Icon name="library" size={13} /> Library</button>
          </div>

          {#each uploads as u (u.key)}
            <div class="up" role="status">
              <Icon name="upload" size={14} /> <span>{u.file.name}</span>
              <span class="tiny muted">{u.status === 'processing' ? 'Processing…' : u.status === 'queued' ? 'Waiting…' : `Uploading ${Math.round(u.fraction * 100)}%`}</span>
              <button type="button" class="btn sm ghost" onclick={() => u.cancel()} aria-label={`Cancel ${u.file.name}`}><Icon name="x" size={13} /></button>
            </div>
          {/each}
          {#if note}<p class="err small" role="alert">{note}</p>{/if}

          <Timeline {ed} bind:zoom onaddaudio={() => audioInput?.click()} />
        </section>
      </div>
    {/if}
  </MediaDropzone>

  <input bind:this={fileInput} type="file" accept="video/*,image/*,audio/*" multiple class="sr-only" tabindex="-1" aria-label="Upload media files" onchange={chosen} />
  <input bind:this={audioInput} type="file" accept="audio/*,.mp3,.wav,.m4a,.ogg,.flac" multiple class="sr-only" tabindex="-1" aria-label="Upload audio files" onchange={chosen} data-testid="audio-file-input" />
  <MediaAssetPicker
    bind:open={picker}
    accept={pickerAccept}
    title={pickerAccept === 'audio' ? 'Add audio from Library' : 'Add media from Library'}
    onpick={(a) => {
      if (ed.project) ed.add(a);
      else ed.create('Untitled project', a).then((pid) => { if (pid) goto(`/editor?project=${pid}`); });
    }}
  />
  {#if ed.project}<ExportDialog {ed} bind:open={exporting} />{/if}
{/if}

<style>
  .gate { max-width: 560px; margin: 48px auto; padding: 0 var(--pad); display: grid; gap: var(--s3); }
  .list-wrap { width: 100%; max-width: 1120px; margin: 0 auto; padding: 20px 24px 40px; display: grid; gap: 14px; align-content: start; }
  .top { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
  .head { display: flex; align-items: center; gap: 4px; }
  .top h1 { margin: 0; font-size: 20px; }

  .studio { width: 100%; max-width: 1840px; margin: 0 auto; padding: 10px 16px 18px; display: grid; gap: 10px; align-content: start; min-width: 0; }
  .topbar { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
  .ttl { display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1 1 260px; }
  .back { display: inline-flex; align-items: center; gap: 2px; font-size: 13px; color: var(--fg-muted); text-decoration: none; padding: 2px 6px 2px 2px; border-radius: var(--radius-sm); flex: none; }
  .back:hover { color: var(--fg); background: var(--hover); text-decoration: none; }
  .fl { display: grid; transform: rotate(180deg); }
  .name { all: unset; box-sizing: border-box; font-size: 17px; font-weight: 600; min-width: 0; flex: 1; padding: 4px 8px; border-radius: var(--radius-sm); border: 1px solid transparent; overflow: hidden; text-overflow: ellipsis; }
  .name:hover { border-color: var(--border); }
  .name:focus-visible { border-color: var(--accent); outline: none; background: var(--card-bg); }
  .acts { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .save { color: var(--fg-muted); margin-right: 4px; } .save.bad { color: var(--danger); }

  .workspace {
    display: grid;
    grid-template-columns: var(--left-w, 348px) 6px minmax(0, 1fr) 6px var(--right-w, 304px);
    gap: 0;
    align-items: stretch;
    min-height: 380px;
    max-height: 54vh;
  }
  .panel { border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); display: flex; flex-direction: column; min-width: 0; min-height: 0; overflow: hidden; }
  .ptabs { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); border-bottom: 1px solid var(--border); background: var(--bg-2); flex: none; }
  .ptabs button { all: unset; box-sizing: border-box; height: 36px; display: inline-flex; align-items: center; justify-content: center; gap: 5px; font-size: 12.5px; font-weight: 500; color: var(--fg-muted); cursor: pointer; border-bottom: 2px solid transparent; }
  .ptabs button:hover { color: var(--fg); }
  .ptabs button.on { color: var(--fg); font-weight: 600; background: var(--card-bg); border-bottom-color: var(--accent); }
  .cnt { font-size: 10.5px; padding: 0 5px; border-radius: 999px; background: var(--bg-2); border: 1px solid var(--border); color: var(--fg-muted); }
  .cnt.live { background: var(--accent); border-color: transparent; color: #fff; }
  .pbody { padding: 10px 12px; overflow-y: auto; flex: 1; min-height: 0; }
  .mode-switch { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; padding: 3px; margin-bottom: 10px; border-radius: var(--radius-sm); background: var(--bg-2); border: 1px solid var(--border); }
  .mode-switch button { all: unset; text-align: center; padding: 5px 8px; border-radius: 5px; font-size: 12px; font-weight: 600; color: var(--fg-muted); cursor: pointer; }
  .mode-switch button.on { background: var(--surface); color: var(--fg); box-shadow: 0 1px 2px rgba(0, 0, 0, 0.2); }
  .stage { padding: 0 8px; min-width: 0; display: flex; flex-direction: column; justify-content: center; }

  .resizer { cursor: col-resize; position: relative; }
  .resizer::after { content: ''; position: absolute; inset: 12px 2px; border-radius: 2px; background: transparent; transition: background var(--fast); }
  .resizer:hover::after { background: var(--border-strong); }

  .tlp { display: grid; gap: 8px; min-width: 0; padding: 10px 12px; border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); }
  .tools { display: flex; gap: 5px; flex-wrap: wrap; align-items: center; }
  .sep { width: 1px; height: 18px; background: var(--border); margin: 0 3px; }
  .spacer { flex: 1; }
  .mv { display: grid; transform: rotate(180deg); }
  .up { display: flex; align-items: center; gap: 8px; font-size: 12.5px; padding: 5px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--bg-2); }
  .up .btn { margin-left: auto; }
  .err { color: var(--danger); margin: 0; }

  .start { display: grid; justify-items: start; gap: 8px; padding: 28px 0; max-width: 60ch; color: var(--fg-muted); }
  .start .lead { color: var(--fg); font-size: 18px; font-weight: 600; margin: 8px 0 0; }
  .start p { margin: 0; }
  .row { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
  .plist { list-style: none; margin: 0; padding: 0; border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); overflow: hidden; }
  .plist li { display: flex; align-items: center; gap: 8px; padding-right: 10px; }
  .plist li + li { border-top: 1px solid var(--border); }
  .po { display: grid; grid-template-columns: 112px minmax(0, 1fr); gap: 14px; align-items: center; padding: 10px 12px; color: var(--fg); text-decoration: none; flex: 1; min-width: 0; }
  .po:hover { background: var(--hover); text-decoration: none; }
  .pt { width: 112px; aspect-ratio: 16 / 9; border-radius: var(--radius-sm); overflow: hidden; border: 1px solid var(--border); display: block; }
  .nt { display: grid; place-items: center; width: 100%; height: 100%; color: var(--fg-muted); background: var(--m-card); }
  .pm { display: grid; gap: 2px; min-width: 0; }
  .pm strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
  .cf { display: flex; gap: 6px; }
  .pad { padding: var(--s5); }

  @media (max-width: 1180px) {
    .workspace { grid-template-columns: minmax(0, 1fr); max-height: none; gap: 10px; }
    .resizer { display: none; }
    .panel { max-height: 52vh; }
    .stage { padding: 0; }
  }
</style>
