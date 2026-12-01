<script lang="ts">
  // Smooth, flicker-free streaming Markdown renderer: parses the full in-progress text (with open inline marks safely closed
  // for display) once per animation frame and reconciles top-level DOM nodes in place so finished blocks, selections, wide-table
  // scroll positions and code-copy states never jump or reset across blank lines.
  import { renderMarkdown, linkCitations, onCodeCopyClick, type Cite } from '$lib/markdown';
  import { completeOpenMarks } from '$lib/mdfix';

  let { text, cites = [] }: { text: string; cites?: Cite[] } = $props();
  let box: HTMLDivElement | undefined = $state();
  let raf = 0;
  let lastKey = '';

  function morphChildren(host: HTMLElement, html: string) {
    const tpl = document.createElement('template');
    tpl.innerHTML = html;
    const nextNodes = Array.from(tpl.content.childNodes);
    const curNodes = Array.from(host.childNodes);
    let i = 0;
    const common = Math.min(curNodes.length, nextNodes.length);
    for (; i < common; i++) {
      const a = curNodes[i], b = nextNodes[i];
      if (a.nodeType === b.nodeType) {
        if (a.nodeType === Node.ELEMENT_NODE && (a as Element).outerHTML === (b as Element).outerHTML) continue;
        if (a.nodeType === Node.TEXT_NODE && a.nodeValue === b.nodeValue) continue;
      }
      break;
    }
    while (host.childNodes.length > i) host.lastChild?.remove();
    for (let j = i; j < nextNodes.length; j++) host.appendChild(nextNodes[j]);
  }

  function update() {
    raf = 0;
    if (!box) return;
    const raw = completeOpenMarks(text || '');
    const citeKey = cites.length ? cites.map((c) => `${c.n}:${c.url}`).join('|') : '';
    const key = `${raw}\u0000${citeKey}`;
    if (key === lastKey) return;
    lastKey = key;
    const base = renderMarkdown(raw);
    const html = cites.length ? linkCitations(base, cites) : base;
    morphChildren(box, html);
  }

  $effect(() => {
    void text;
    void cites.length;
    if (!raf) raf = requestAnimationFrame(update);
  });
  $effect(() => () => { if (raf) cancelAnimationFrame(raf); });
</script>
<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="prose" bind:this={box} data-streaming onclick={onCodeCopyClick}></div>
