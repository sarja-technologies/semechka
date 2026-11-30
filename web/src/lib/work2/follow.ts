// Keeps a scroll box at its bottom while its content grows, for the conversation and an agent's chat (one box, one follow).
// The bottom is followed when the content's real size changes (a ResizeObserver on the column: words, thinking, actions,
// approvals, pictures, blocks opening or closing, the message box changing size), never on a guess about the data. Scrolling
// is instant. Only the reader's own scrolling stops following: a wheel or touch movement up, an arrow, page or home key, a
// scrollbar drag that moves the box up. Our own scrolls, a clamp when the content shrinks and new content never do.
// Following starts again when the reader is back at the bottom, or when `stick()` is called (opening a chat, sending).
// `pause()` holds the view where it is (while older messages are added above): only the reader's own move down to the
// bottom or `stick()` releases it; the app's scrolls, size changes and new content never do.

/** Within this many pixels of the bottom the box counts as at the bottom. */
const NEAR = 2;
/** A downward scroll counts as the reader's for this long after their wheel, touch or key (ms). */
const DOWN_WINDOW = 400;

export type Follow = {
  /** Follow from now on and go to the bottom (opening a chat or a view, going back, sending a message). */
  stick(): void;
  /** Stop following and hold the position until the reader moves down to the bottom, or `stick()` is called. */
  pause(): void;
  /** Whether the bottom is being followed. */
  readonly following: boolean;
  /** Stop the observers and listeners. */
  destroy(): void;
};

export function follow(box: HTMLElement, content: HTMLElement): Follow {
  let on = true;
  let held = false;   // paused by pause(): only the reader's own move down to the bottom releases it
  let down = -Infinity;   // when the reader last asked to move down (wheel, touch, key), in ms
  let lastTop = box.scrollTop;
  let touchY: number | null = null;
  const gap = () => box.scrollHeight - box.scrollTop - box.clientHeight;
  // our own scroll: instant, and the position it leaves is remembered so that its scroll event is not read as the reader's
  const toBottom = () => {
    if (!on) return;
    box.scrollTop = box.scrollHeight;
    lastTop = box.scrollTop;
  };
  // the reader is at the bottom and asked to move down (or moved down to it just after asking): following resumes
  const release = () => { if (held && gap() <= NEAR) { held = false; on = true; } };
  const askDown = () => { down = performance.now(); release(); };

  const onScroll = () => {
    const t = box.scrollTop;
    if (held) {
      // a scroll is the reader's only when they asked to move down a moment ago; the app's own scrolls never release a hold
      if (performance.now() - down < DOWN_WINDOW) release();
    } else if (on && t < lastTop && gap() > NEAR) {
      // the box moved up while it was not at its bottom: the reader scrolled (a scrollbar drag, a key or a touch that the
      // intent listeners below did not see). A clamp when the content shrinks keeps the gap at 0, so it does not count.
      on = false;
    } else if (!on && gap() <= NEAR) {
      on = true;
    }
    lastTop = t;
  };
  // the reader's intent, before the box has moved: scrolling up stops following at once, even after a small scroll
  const onWheel = (e: WheelEvent) => {
    if (e.deltaY < 0) on = false;
    else if (e.deltaY > 0) askDown();
  };
  const onTouchStart = (e: TouchEvent) => { touchY = e.touches[0]?.clientY ?? null; };
  const onTouchMove = (e: TouchEvent) => {
    const y = e.touches[0]?.clientY;
    if (touchY != null && y != null) {
      if (y > touchY + 4) on = false;   // the finger moves down: the content moves up
      else if (y < touchY - 4) askDown();   // the finger moves up: the content moves down
    }
    if (y != null) touchY = y;
  };
  const UP_KEYS = new Set(['ArrowUp', 'PageUp', 'Home']);
  const DOWN_KEYS = new Set(['ArrowDown', 'PageDown', 'End']);
  const onKey = (e: KeyboardEvent) => {
    if (UP_KEYS.has(e.key) || (e.key === ' ' && e.shiftKey)) on = false;
    else if (DOWN_KEYS.has(e.key) || (e.key === ' ' && !e.shiftKey)) askDown();
  };

  const ro = new ResizeObserver(() => toBottom());
  ro.observe(content);
  ro.observe(box);
  box.addEventListener('scroll', onScroll, { passive: true });
  box.addEventListener('wheel', onWheel, { passive: true });
  box.addEventListener('touchstart', onTouchStart, { passive: true });
  box.addEventListener('touchmove', onTouchMove, { passive: true });
  box.addEventListener('keydown', onKey);
  toBottom();

  return {
    stick() { held = false; on = true; toBottom(); },
    pause() { on = false; held = true; },
    get following() { return on; },
    destroy() {
      ro.disconnect();
      box.removeEventListener('scroll', onScroll);
      box.removeEventListener('wheel', onWheel);
      box.removeEventListener('touchstart', onTouchStart);
      box.removeEventListener('touchmove', onTouchMove);
      box.removeEventListener('keydown', onKey);
    }
  };
}
