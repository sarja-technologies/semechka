<script lang="ts">
  // Add pictures by choosing files or dropping them here; every picture added is listed with what the server made of it. Optionally one picture can be picked.
  import Icon from '$lib/components/Icon.svelte';
  import type { Tray } from '$lib/studio3d/tray.svelte';

  let { tray, max = 16, maxMb = 40, label = 'Add pictures', hint = '', picked = null, onpick, onadded, id = 'pd' }: {
    tray: Tray; max?: number; maxMb?: number; label?: string; hint?: string; picked?: string | null; onpick?: (key: string) => void; onadded?: (added: import('$lib/studio3d/tray.svelte').TrayItem[]) => void; id?: string;
  } = $props();
  let over = $state(false);
  let input: HTMLInputElement | undefined = $state();

  async function take(list: FileList | File[] | null) {
    if (!list?.length) return;
    const added = await tray.add([...list], max - tray.items.length, maxMb);
    if (added.length) onadded?.(added);
  }
  function drop(e: DragEvent) { e.preventDefault(); over = false; take(e.dataTransfer?.files ?? null); }
</script>
<div class="pd">
  <button type="button" class="zone" class:over ondragover={(e) => { e.preventDefault(); over = true; }} ondragleave={() => (over = false)} ondrop={drop} onclick={() => input?.click()} disabled={tray.items.length >= max} data-testid={`${id}-zone`}>
    <Icon name="upload" size={18} /><span><strong>{label}</strong>{#if hint}<span class="small muted">{hint}</span>{/if}</span>
  </button>
  <input bind:this={input} type="file" multiple accept="image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp" class="sr-only" tabindex="-1" aria-label={label} data-testid={`${id}-input`} onchange={(e) => { take(e.currentTarget.files); e.currentTarget.value = ''; }} />
  {#each tray.notes as n}<p class="small err" role="alert">{n}</p>{/each}
  {#if tray.items.length}
    <ul class="grid" data-testid={`${id}-items`}>
      {#each tray.items as it (it.key)}
        <li class:err={it.state === 'error'} class:sel={picked === it.key}>
          <button type="button" class="pick" onclick={() => onpick?.(it.key)} aria-pressed={onpick ? picked === it.key : undefined} disabled={!onpick || it.state !== 'ready'} aria-label={`${it.name}${picked === it.key ? ', chosen' : ''}`}>
            <img src={it.preview} alt="" />
            {#if it.state === 'uploading'}<span class="st small" role="status">Sending…</span>{/if}
          </button>
          <div class="nm small" title={it.name}>{it.name}</div>
          {#if it.state === 'error'}<div class="small err">{it.message}</div>{:else if it.width}<div class="small muted">{it.width} × {it.height}</div>{/if}
          <button type="button" class="x" onclick={() => tray.remove(it.key)} aria-label={`Remove ${it.name}`}><Icon name="x" size={12} /></button>
        </li>
      {/each}
    </ul>
  {/if}
</div>
<style>
  .pd { display: grid; gap: 8px; min-width: 0; }
  .zone { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 12px; padding: 14px 16px; border: 1px dashed var(--border-strong); border-radius: var(--radius); cursor: pointer; color: var(--fg-2); }
  .zone > span { display: grid; gap: 1px; } .zone :global(svg) { flex: none; } .zone strong { font-weight: 600; color: var(--fg); }
  .zone:hover, .zone.over { background: var(--hover); border-color: var(--accent); } .zone:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; } .zone:disabled { opacity: 0.5; cursor: not-allowed; }
  .grid { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(104px, 1fr)); gap: 10px; }
  li { position: relative; display: grid; gap: 2px; align-content: start; min-width: 0; }
  .pick { all: unset; box-sizing: border-box; position: relative; display: block; aspect-ratio: 1; border-radius: var(--radius-sm); overflow: hidden; border: 2px solid var(--border); background: var(--bg-2); cursor: pointer; }
  .pick:disabled { cursor: default; } .pick img { width: 100%; height: 100%; object-fit: cover; display: block; }
  li.sel .pick { border-color: var(--accent); } .pick:not(:disabled):hover { border-color: var(--border-strong); } li.sel .pick:hover { border-color: var(--accent); } .pick:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  li.err .pick { border-color: var(--danger); } .st { position: absolute; inset: auto 0 0 0; text-align: center; background: color-mix(in srgb, var(--bg) 82%, transparent); padding: 2px; }
  .nm { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } .small { margin: 0; } .err { color: var(--danger); }
  .x { position: absolute; top: 4px; right: 4px; width: 22px; height: 22px; display: grid; place-items: center; border: 0; border-radius: 50%; background: color-mix(in srgb, var(--bg) 88%, transparent); color: var(--fg); cursor: pointer; }
  .x:hover { background: var(--bg); } .x:focus-visible { outline: 2px solid var(--accent); }
</style>
