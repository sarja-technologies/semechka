<script lang="ts">
  // One tool call as a single line (what it did, who did it, how it ended, how long it took) that opens to the arguments,
  // the output and the file diff. Output the stream did not carry is fetched once from /tool_calls/{id}/result on opening.
  import Icon from '$lib/components/Icon.svelte';
  import DiffView from '$lib/components/workmode/DiffView.svelte';
  import StatusMark from './StatusMark.svelte';
  import StepReasoning from './StepReasoning.svelte';
  import { toolResult, errMsg } from '$lib/work2/client';
  import { duration, execOutput, MAIN_ARG } from '$lib/work2/format';
  import type { RunFold, ToolView } from '$lib/work2/fold';
  import type { ConvView } from '$lib/work2/conv.svelte';
  let { t, who = '', onterminal, view, rid, why }:
    { t: ToolView; who?: string; onterminal?: () => void; view?: ConvView; rid?: string; why?: RunFold['why'][string] } = $props();

  let open = $state(false);
  const running = $derived(t.status === 'running' || t.status === 'approved');
  const icon = $derived(iconFor(t));
  function iconFor(x: ToolView) {
    const n = x.tool.toLowerCase();
    if (x.effect === 'exec' || x.effect === 'install' || /exec|shell|command|python|bash|run/.test(n)) return 'terminal';
    if (x.effect?.startsWith('browser') || /browser|goto|click/.test(n)) return 'globe';
    if (/search|fetch|url|web|academic|pdf/.test(n)) return 'search';
    if (x.effect === 'orchestrate' || /spawn|agent|wait|plan|message/.test(n)) return 'network';
    if (x.effect === 'propose' || x.effect === 'record' || /memory|decision|finding/.test(n)) return 'knowledge';
    return 'file';
  }
  const isExec = $derived(icon === 'terminal');
  // the argument the title already shows is not listed again (a command, a path, a URL)
  const args = $derived(t.args && typeof t.args === 'object' ? Object.entries(t.args).filter(([k, v]) => v !== undefined && v !== null && v !== '' && !(k === MAIN_ARG[t.tool] && t.title.length < 120)) : []);
  // a finished call reads as what it did (the server's summary); a running one as what it is doing
  const label = $derived(!running && t.summary ? t.summary : t.title || t.tool);
  const argText = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v, null, 2));

  let full = $state<string | null>(null), loading = $state(false), loadErr = $state('');
  async function toggle() {
    open = !open;
    if (open && !t.output && full === null && !running && !['denied', 'cancelled', 'awaiting_approval'].includes(t.status)) {
      loading = true; loadErr = '';
      try { const r = await toolResult(t.id); const c = r.output ?? r.content ?? ''; full = isExec ? execOutput(c).output : c; } catch (e) { loadErr = errMsg(e); full = ''; } finally { loading = false; }
    }
  }
  const output = $derived(t.output || full || '');
  let pre: HTMLPreElement | undefined = $state();
  $effect(() => { void output; if (pre && running) pre.scrollTop = pre.scrollHeight; });
</script>

<div class="tr" class:open data-tool={t.tool} data-status={t.status} data-call={t.id}>
  <button type="button" class="line" aria-expanded={open} onclick={toggle}>
    <span class="chev" class:shut={!open} aria-hidden="true"><Icon name="chevdown" size={12} /></span>
    <span class="ic" aria-hidden="true"><Icon name={icon} size={14} /></span>
    <span class="ttl" title={label}>{label}</span>
    {#if who}<span class="who">{who}</span>{/if}
    {#if t.seconds != null && !running}<span class="sec">{duration(t.seconds * 1000)}</span>{/if}
    <StatusMark status={t.status} bare={t.status === 'succeeded'} />
  </button>
  {#if open}
    <div class="body">
      {#if t.summary && label !== t.title}<p class="sum">{t.title}</p>{/if}
      {#if why?.has_reasoning && view && rid}<StepReasoning {view} {rid} aid={why.agent_id} n={why.n} text={why.reasoning ?? ''} />{/if}
      {#if args.length}
        <dl class="args">{#each args as [k, v] (k)}<dt>{k}</dt><dd><pre>{argText(v)}</pre></dd>{/each}</dl>
      {/if}
      {#if t.risk}<p class="risk"><Icon name="warn" size={13} /> {t.risk}</p>{/if}
      {#if loading}<p class="tiny muted" role="status">Loading the result…</p>{/if}
      {#if loadErr}<p class="tiny err">{loadErr}</p>{/if}
      {#if output || running}
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre class="term" bind:this={pre} role="region" tabindex="0" aria-label={`Output of ${t.title || t.tool}`}>{output || 'No output yet.'}</pre>
      {/if}
      {#if t.exit_code != null && t.exit_code !== 0}<p class="tiny err">Exit code {t.exit_code}</p>{/if}
      {#if t.error}<p class="small err">{t.error}</p>{/if}
      {#if t.diff?.unified}<DiffView unified={t.diff.unified} path={t.diff.path ?? ''} />{/if}
      {#if isExec && onterminal}<button type="button" class="linkish tiny" onclick={onterminal}>Open in Terminal</button>{/if}
    </div>
  {/if}
</div>

<style>
  .tr { margin: 0 0 2px; }
  .line { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 7px; width: 100%; min-height: 28px; padding: 0 6px; border-radius: var(--radius-sm); cursor: pointer; color: var(--fg-2); font-size: 13px; }
  .line:hover { background: var(--hover); color: var(--fg); } .line:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .chev { display: grid; color: var(--fg-muted); transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .ic { display: grid; color: var(--fg-muted); }
  .ttl { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .who { color: var(--fg-muted); font-size: 12px; white-space: nowrap; }
  .sec { color: var(--fg-muted); font-size: 12px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .body { display: grid; gap: 8px; padding: 4px 6px 10px 39px; min-width: 0; }
  .sum { margin: 0; font-size: 13px; color: var(--fg-2); }
  .args { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 2px 10px; margin: 0; font-size: 12px; }
  .args dt { color: var(--fg-muted); font-family: var(--mono); }
  .args dd { margin: 0; min-width: 0; }
  .args pre { margin: 0; font: 12px/1.5 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 180px; overflow: auto; }
  .term { margin: 0; background: var(--m-stage); color: #e6e6e6; border-radius: var(--radius-sm); padding: 8px 10px; font: 12px/1.55 var(--mono); overflow: auto; max-height: 300px; white-space: pre-wrap; overflow-wrap: anywhere; }
  .term:focus-visible { outline: 2px solid var(--accent); }
  .risk { margin: 0; font-size: 12px; color: var(--warn); display: flex; gap: 6px; align-items: center; }
  .linkish { justify-self: start; }
  @media (pointer: coarse) { .line { min-height: 40px; } }
</style>
