<script lang="ts">
  // Video Editor: cut, join, crop, turn and re-balance ordinary video files on a timeline and export one real video. It works on any video in your
  // Library (uploaded here, from your device, or made by any generator) and does not depend on OpenJutsu Studio.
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
  import { Editor } from '$lib/editor/store.svelte';
  import { Upload, precheck } from '$lib/media/upload.svelte';
  import { fetchAsset, fmtDuration, type Asset } from '$lib/media/assets';

  const op = $derived(app.me?.ui?.operations?.editor);
  const ed = new Editor();
  const id = $derived(page.url.searchParams.get('project'));
  const addId = $derived(page.url.searchParams.get('add'));
  let zoom = $state(60), picker = $state(false), exporting = $state(false), uploads = $state<Upload[]>([]), note = $state(''), fileInput: HTMLInputElement | undefined = $state();
  let confirmDel = $state('');
  const maxMb = $derived<number>(app.me?.ui?.composer?.media_upload_max_mb ?? 512);
  const fmtDate = (t: number) => new Date(t * 1000).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });

  // the address names the open project, so a reload or a link comes back to the same place
  $effect(() => {
    const want = id, add = addId;
    untrack(() => {
      if (!op?.enabled) return;
      if (want && ed.project?.id !== want) ed.open(want);
      else if (!want && add) startFrom(add);                      // "Open in the Video Editor" from the Library
      else if (!want) { if (ed.project) ed.close(); ed.list(); }
    });
  });
  onMount(() => {
    const leave = () => ed.flush();
    const hide = () => { if (document.visibilityState === 'hidden') ed.flush(); };
    addEventListener('pagehide', leave); document.addEventListener('visibilitychange', hide);
    return () => { removeEventListener('pagehide', leave); document.removeEventListener('visibilitychange', hide); ed.close(); };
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
    } catch { await goto('/editor', { replaceState: true }); }
  }
  function addFiles(list: File[]) {
    note = '';
    const batch: Promise<Asset | null>[] = [];
    for (const f of list) {
      if (!f.type.startsWith('video/')) { note = `${f.name} is not a video.`; continue; }
      const why = precheck(f, maxMb); if (why) { note = why; continue; }
      const u = new Upload(f, false);
      uploads.push(u);
      batch.push(u.start().then((a) => { if (!a && u.status === 'error') note = `${f.name}: ${u.error}`; uploads = uploads.filter((x) => x !== u); return a; }));
    }
    // the clips go on the timeline in the order the files were chosen, not the order they happened to finish uploading
    Promise.all(batch).then((got) => { const ok = got.filter((a): a is Asset => !!a); if (ok.length) ed.add(ok); });
  }
  function onFiles(files: File[]) { if (ed.project) addFiles(files); else newProject(files); }
  function chosen(e: Event) { const i = e.currentTarget as HTMLInputElement; if (i.files) onFiles([...i.files]); i.value = ''; }

  function inField(e: KeyboardEvent) { const t = e.target as HTMLElement; return !!t.closest('input, textarea, select, [contenteditable], [role="slider"]') || !!document.querySelector('[role="dialog"]'); }
  function keys(e: KeyboardEvent) {
    if (!ed.project || inField(e)) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? ed.redo() : ed.undo(); }
    else if (mod && e.key.toLowerCase() === 'y') { e.preventDefault(); ed.redo(); }
    else if (e.key === ' ') { e.preventDefault(); if (ed.clips.length) ed.playing = !ed.playing; }
    else if (e.key.toLowerCase() === 's' && !mod) { e.preventDefault(); ed.split(); }
    else if ((e.key === 'Delete' || e.key === 'Backspace') && ed.sel) { e.preventDefault(); ed.removeClip(ed.sel); }
    else if (e.key === 'Home') { e.preventDefault(); ed.playing = false; ed.t = 0; }
    else if (e.key === 'End') { e.preventDefault(); ed.playing = false; ed.t = ed.total; }
    else if (e.key === 'ArrowLeft' && !e.altKey) { e.preventDefault(); ed.playing = false; ed.t = Math.max(0, ed.t - (e.shiftKey ? 1 : 1 / 30)); }
    else if (e.key === 'ArrowRight' && !e.altKey) { e.preventDefault(); ed.playing = false; ed.t = Math.min(ed.total, ed.t + (e.shiftKey ? 1 : 1 / 30)); }
  }
  const stateText = $derived({ saved: 'All changes saved', dirty: 'Unsaved changes…', saving: 'Saving…', error: 'Not saved', conflict: 'Not saved' }[ed.saveState]);
  const idx = $derived(ed.sel ? ed.clips.findIndex((c) => c.id === ed.sel) : -1);
</script>

<svelte:head><title>Video Editor</title></svelte:head>
<svelte:window onkeydown={keys} />

{#if !op?.enabled}
  <div class="gate"><h1>Video Editor</h1>
    <div class="notice warn" role="status"><div><strong>The Video Editor is not available to you.</strong> {op?.reason || 'It is turned off, or your account does not have permission to use it.'}</div></div>
    <a class="btn" href="/chat">Go to chat</a></div>
{:else}
  <MediaDropzone onfiles={onFiles} hint="Drop videos to add them" sub="They are added to the timeline in order.">
    <div class="ve">
      {#if !id}
        <div class="top"><div class="head"><ExpBack /><h1>Video Editor</h1></div><button type="button" class="btn primary" onclick={() => newProject()} data-testid="new-project"><Icon name="plus" size={15} /> New project</button></div>
        {#if ed.error}<div class="notice bad" role="alert"><div>{ed.error}</div></div>{/if}
        {#if ed.loading}<p class="muted" role="status">Loading…</p>
        {:else if !ed.projects.length}
          <div class="start">
            <Icon name="film" size={28} />
            <p class="lead">Cut, join and crop your videos.</p>
            <p class="muted">Start a project, then add video files from your device or your Library. Trim and split clips, put them in order, set volume, turn or crop them, and export one video.</p>
            <div class="row"><button type="button" class="btn primary" onclick={() => newProject()}>New project</button>
              <button type="button" class="btn" onclick={() => fileInput?.click()}><Icon name="upload" size={15} /> Start from a video file</button></div>
          </div>
        {:else}
          <ul class="plist" data-testid="projects">
            {#each ed.projects as p (p.id)}
              <li>
                <a class="po" href={`/editor?project=${p.id}`}>
                  <span class="pt">{#if p.thumb}<MediaThumb id={p.thumb} kind="video" ratio="16 / 9" badge={false} />{:else}<span class="nt"><Icon name="film" size={20} /></span>{/if}</span>
                  <span class="pm"><strong>{p.title}</strong><span class="tiny muted">{p.clips} {p.clips === 1 ? 'clip' : 'clips'} · {fmtDuration(p.duration, true) || '0:00'} · edited {fmtDate(p.updated_at)}</span></span>
                </a>
                {#if confirmDel === p.id}
                  <span class="cf"><button type="button" class="btn sm danger" onclick={() => { ed.remove(p.id); confirmDel = ''; }}>Delete project</button><button type="button" class="btn sm ghost" onclick={() => (confirmDel = '')}>Keep</button></span>
                {:else}<button type="button" class="btn sm ghost" onclick={() => (confirmDel = p.id)} aria-label={`Delete ${p.title}`}><Icon name="trash" size={14} /></button>{/if}
              </li>
            {/each}
          </ul>
          <p class="tiny muted">Deleting a project does not delete the videos in your Library or videos you exported.</p>
        {/if}
      {:else if ed.loading && !ed.project}
        <p class="muted pad" role="status">Opening project…</p>
      {:else if !ed.project}
        <div class="top"><a class="btn" href="/editor">All projects</a></div>
        <div class="notice bad" role="alert"><div>{ed.error || 'That project could not be opened.'}</div></div>
      {:else}
        <header class="top">
          <div class="ttl"><a class="back" href="/editor" aria-label="All projects" title="All projects"><span class="fl"><Icon name="chevron" size={14} /></span> Projects</a>
            <input class="name" value={ed.project.title} maxlength="120" aria-label="Project name" oninput={(e) => ed.rename(e.currentTarget.value)} /></div>
          <div class="acts">
            <span class="save tiny" class:bad={ed.saveState === 'error' || ed.saveState === 'conflict'} role="status" aria-live="polite" data-testid="save-state">{stateText}</span>
            <button type="button" class="btn sm ghost" onclick={() => ed.undo()} disabled={!ed.undoable} aria-label="Undo" title="Undo (Ctrl+Z)"><Icon name="undo" size={15} /></button>
            <button type="button" class="btn sm ghost" onclick={() => ed.redo()} disabled={!ed.redoable} aria-label="Redo" title="Redo (Ctrl+Shift+Z)"><Icon name="redo" size={15} /></button>
            <button type="button" class="btn primary" onclick={() => (exporting = true)} disabled={!ed.clips.length} data-testid="export"><Icon name="download" size={15} /> Export</button>
          </div>
        </header>
        {#if ed.saveState === 'conflict'}
          <div class="notice warn" role="alert"><div><strong>{ed.saveError}</strong> Choose which version to keep.</div>
            <button type="button" class="btn sm" onclick={() => ed.resolve(false)}>Load the other version</button><button type="button" class="btn sm" onclick={() => ed.resolve(true)}>Keep mine</button></div>
        {:else if ed.saveState === 'error'}
          <div class="notice bad" role="alert"><div><strong>Your changes could not be saved.</strong> {ed.saveError}</div><button type="button" class="btn sm" onclick={() => ed.save()}>Try again</button></div>
        {/if}
        {#if ed.error}<div class="notice bad" role="alert"><div>{ed.error}</div></div>{/if}

        <div class="work">
          <div class="stage"><Preview {ed} /></div>
          <aside class="side" aria-label="Inspector"><Inspector {ed} /></aside>
        </div>

        <section class="tlp" aria-label="Edit the timeline">
          <div class="tools">
            <button type="button" class="btn sm" onclick={() => fileInput?.click()} data-testid="add-file"><Icon name="upload" size={14} /> Add video</button>
            <button type="button" class="btn sm" onclick={() => (picker = true)} data-testid="add-library"><Icon name="library" size={14} /> From Library</button>
            <span class="sep" aria-hidden="true"></span>
            <button type="button" class="btn sm" onclick={() => ed.split()} disabled={!ed.clips.length} title="Cut at the playhead (S)" data-testid="split"><Icon name="scissors" size={14} /> Split</button>
            <button type="button" class="btn sm" onclick={() => ed.sel && ed.duplicate(ed.sel)} disabled={!ed.sel}><Icon name="copy" size={14} /> Duplicate</button>
            <button type="button" class="btn sm" onclick={() => ed.sel && ed.move(ed.sel, idx - 1)} disabled={idx <= 0} aria-label="Move earlier" title="Move earlier (Alt+←)"><span class="mv"><Icon name="chevron" size={14} /></span></button>
            <button type="button" class="btn sm" onclick={() => ed.sel && ed.move(ed.sel, idx + 1)} disabled={idx < 0 || idx >= ed.clips.length - 1} aria-label="Move later" title="Move later (Alt+→)"><Icon name="chevron" size={14} /></button>
            <button type="button" class="btn sm" onclick={() => ed.sel && ed.removeClip(ed.sel)} disabled={!ed.sel} title="Remove from the timeline (Delete)" data-testid="remove"><Icon name="trash" size={14} /> Remove</button>
          </div>
          {#each uploads as u (u.key)}
            <div class="up" role="status"><Icon name="upload" size={14} /> <span>{u.file.name}</span><span class="tiny muted">{u.status === 'processing' ? 'Processing…' : u.status === 'queued' ? 'Waiting…' : `Uploading ${Math.round(u.fraction * 100)}%`}</span>
              <button type="button" class="btn sm ghost" onclick={() => u.cancel()} aria-label={`Cancel ${u.file.name}`}><Icon name="x" size={13} /></button></div>
          {/each}
          {#if note}<p class="err small" role="alert">{note}</p>{/if}
          <Timeline {ed} bind:zoom />
        </section>
      {/if}
    </div>
  </MediaDropzone>
  <input bind:this={fileInput} type="file" accept="video/*" multiple class="sr-only" tabindex="-1" aria-label="Choose video files" onchange={chosen} />
  <MediaAssetPicker bind:open={picker} accept="video" title="Add videos from your Library" onpick={(a) => { if (ed.project) ed.add(a); else ed.create('Untitled project', a).then((pid) => { if (pid) goto(`/editor?project=${pid}`); }); }} />
  {#if ed.project}<ExportDialog {ed} bind:open={exporting} />{/if}
{/if}

<style>
  .gate { max-width: 560px; margin: 48px auto; padding: 0 var(--pad); display: grid; gap: var(--s3); }
  .ve { width: 100%; max-width: 1440px; margin: 0 auto; padding: 16px 24px 32px; display: grid; gap: 12px; align-content: start; min-width: 0; }
  .top { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; } .head { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; } .top h1 { margin: 0; font-size: 20px; }
  .ttl { display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1 1 280px; }
  .back { display: inline-flex; align-items: center; gap: 2px; font-size: 13px; color: var(--fg-muted); text-decoration: none; padding: 2px 6px 2px 2px; border-radius: var(--radius-sm); flex: none; } .back:hover { color: var(--fg); background: var(--hover); text-decoration: none; }
  .back:focus-visible { outline: 2px solid var(--accent); } .fl { display: grid; transform: rotate(180deg); }
  .name { all: unset; box-sizing: border-box; font-size: 18px; font-weight: 600; min-width: 0; flex: 1; padding: 4px 8px; border-radius: var(--radius-sm); border: 1px solid transparent; overflow: hidden; text-overflow: ellipsis; }
  .name:hover { border-color: var(--border); } .name:focus-visible { border-color: var(--accent); outline: none; background: var(--card-bg); }
  .acts { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; } .save { color: var(--fg-muted); margin-right: 6px; } .save.bad { color: var(--danger); }
  .work { display: grid; grid-template-columns: minmax(0, 1fr) 320px; gap: 20px; align-items: start; }
  .stage { min-width: 0; } .side { border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); padding: 14px; max-height: 64vh; overflow: auto; }
  .tlp { display: grid; gap: 8px; min-width: 0; } .tools { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; } .sep { width: 1px; height: 20px; background: var(--border); margin: 0 4px; }
  .mv { display: grid; transform: rotate(180deg); }
  .up { display: flex; align-items: center; gap: 8px; font-size: 13px; padding: 6px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--card-bg); } .up span:first-of-type { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; flex: 0 1 auto; }
  .up .btn { margin-left: auto; }
  .start { display: grid; justify-items: start; gap: 8px; padding: 32px 0; max-width: 56ch; color: var(--fg-muted); } .start .lead { color: var(--fg); font-size: 18px; font-weight: 600; margin: 8px 0 0; } .start p { margin: 0; } .row { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
  .plist { list-style: none; margin: 0; padding: 0; border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); overflow: hidden; }
  .plist li { display: flex; align-items: center; gap: 8px; padding-right: 10px; } .plist li + li { border-top: 1px solid var(--border); }
  .po { display: grid; grid-template-columns: 112px minmax(0, 1fr); gap: 14px; align-items: center; padding: 10px 12px; color: var(--fg); text-decoration: none; flex: 1; min-width: 0; } .po:hover { background: var(--hover); text-decoration: none; } .po:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .pt { width: 112px; aspect-ratio: 16 / 9; border-radius: var(--radius-sm); overflow: hidden; border: 1px solid var(--border); display: block; } .nt { display: grid; place-items: center; width: 100%; height: 100%; color: var(--fg-muted); background: var(--m-card); }
  .pm { display: grid; gap: 2px; min-width: 0; } .pm strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; } .cf { display: flex; gap: 6px; }
  .pad { padding: var(--s5); }
  @media (max-width: 1000px) { .work { grid-template-columns: minmax(0, 1fr); } .side { max-height: none; } }
  @media (max-width: 640px) { .ve { padding: 12px 12px 24px; } .po { grid-template-columns: 80px minmax(0, 1fr); } .pt { width: 80px; } }
</style>
