// Copying text for the Copy buttons. navigator.clipboard exists only in secure contexts (https or localhost), so on a plain
// http address (a LAN address, for example) it is missing and the text is copied through a temporary text box with
// document.execCommand('copy') instead. The focus and the text selection the person had are put back afterwards.
// Nothing here reports success unless the browser said it copied.

export type CopyResult = 'copied' | 'failed';

/** What the copy runs against: the real browser by default; tests pass fakes. */
export type CopyEnv = {
  clipboard?: { writeText: (text: string) => Promise<void> } | null;
  doc?: Document | null;
};

const defaultEnv = (): CopyEnv => ({
  clipboard: typeof navigator !== 'undefined' ? (navigator.clipboard ?? null) : null,
  doc: typeof document !== 'undefined' ? document : null,
});

/** Copy `text`. Resolves 'copied' only when the browser accepted it, otherwise 'failed'. Never throws. */
export async function copyText(text: string, env: CopyEnv = defaultEnv()): Promise<CopyResult> {
  if (!text) return 'failed';
  const clip = env.clipboard;
  if (clip && typeof clip.writeText === 'function') {
    try {
      await clip.writeText(text);
      return 'copied';
    } catch {
      // refused (no permission, or the page is not focused): try the text box below
    }
  }
  return copyThroughTextBox(text, env.doc ?? null);
}

/** The fallback. Runs without awaiting anything, so it still counts as the person's click when the browser checks that. */
function copyThroughTextBox(text: string, doc: Document | null): CopyResult {
  if (!doc || !doc.body || typeof doc.execCommand !== 'function') return 'failed';
  const selection = doc.getSelection?.() ?? null;
  const ranges: Range[] = [];
  if (selection) for (let i = 0; i < selection.rangeCount; i++) ranges.push(selection.getRangeAt(i).cloneRange());
  const focused = (doc.activeElement as { focus?: (o?: object) => void } | null) ?? null;
  const box = doc.createElement('textarea');
  box.value = text;
  box.setAttribute('readonly', '');
  box.setAttribute('aria-hidden', 'true');
  // off screen and not scrollable: adding it must not move the page
  box.style.position = 'fixed';
  box.style.top = '0';
  box.style.left = '-9999px';
  box.style.opacity = '0';
  box.style.pointerEvents = 'none';
  doc.body.appendChild(box);
  let ok = false;
  try {
    box.focus();
    box.select();
    box.setSelectionRange(0, text.length);
    ok = doc.execCommand('copy') === true;
  } catch {
    ok = false;
  } finally {
    box.remove();
    try {
      if (selection) {
        selection.removeAllRanges();
        for (const r of ranges) selection.addRange(r);
      }
      focused?.focus?.({ preventScroll: true });
    } catch {
      // the element may have gone away; nothing else to restore
    }
  }
  return ok ? 'copied' : 'failed';
}
