<script lang="ts">
  // Text a person typed (or sent while agents work), shown as Markdown: formatting they wrote shows, single line breaks stay,
  // and anything Markdown would change (a path, a log line, a name such as __init__, an HTML tag) shows exactly as typed.
  // Copy, edit, search and the saved message always use the original text, which this component never changes.
  import { renderUserCached, onCodeCopyClick } from '$lib/markdown';
  let { text }: { text: string } = $props();
  const html = $derived(renderUserCached(text ?? ''));
</script>
<!-- Code blocks carry a native <button class="copy-code">; one delegated listener handles them all. -->
<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="user-text" onclick={onCodeCopyClick}>{@html html}</div>

<style>
  /* The bubble keeps the line breaks of its text; here they are Markdown's own, so the bubble's pre-wrap is turned off inside. */
  .user-text { white-space: normal; min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
  .user-text :global(p) { margin: 0 0 0.5em; }
  .user-text :global(p:last-child) { margin-bottom: 0; }
  .user-text :global(h1), .user-text :global(h2), .user-text :global(h3),
  .user-text :global(h4), .user-text :global(h5), .user-text :global(h6) {
    font-size: 1em; font-weight: 600; line-height: 1.4; margin: 0.3em 0 0.2em;
  }
  .user-text :global(h1) { font-size: 1.15em; }
  .user-text :global(h2) { font-size: 1.08em; }
  .user-text :global(ul), .user-text :global(ol) { margin: 0.25em 0; padding-left: 1.3em; }
  .user-text :global(blockquote) { margin: 0.3em 0; padding-left: 0.6em; border-left: 3px solid currentColor; opacity: 0.85; }
  .user-text :global(hr) { margin: 0.6em 0; border: 0; border-top: 1px solid currentColor; opacity: 0.3; }
  .user-text :global(pre) { max-width: 100%; overflow-x: auto; white-space: pre; }
  .user-text :global(table) { display: block; max-width: 100%; overflow-x: auto; border-collapse: collapse; }
  .user-text :global(th), .user-text :global(td) { padding: 2px 6px; border: 1px solid var(--border); text-align: left; }
  .user-text :global(code) { overflow-wrap: anywhere; }
  .user-text :global(img) { display: none; }
</style>
