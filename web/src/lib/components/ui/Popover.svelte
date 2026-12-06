<script lang="ts">
  // Unified viewport-clamped Popover primitive: handles auto up/down and left/right bounds,
  // smooth internal scrolling, outside pointerdown + Escape dismissal, and focus restoration.
  import { tick, type Snippet } from 'svelte';

  let {
    open = $bindable(false),
    anchor = null,
    verticalAnchor = null,
    placement = 'auto',
    align = 'left',
    ariaLabel,
    role = 'dialog',
    width,
    maxHeight = 420,
    restoreFocus = true,
    testid,
    class: extraClass = '',
    onclose,
    onkeydown,
    children
  }: {
    open?: boolean;
    anchor?: HTMLElement | null;
    verticalAnchor?: HTMLElement | null;
    placement?: 'auto' | 'up' | 'down';
    align?: 'left' | 'right';
    ariaLabel?: string;
    role?: string;
    width?: number | string;
    maxHeight?: number;
    restoreFocus?: boolean;
    testid?: string;
    class?: string;
    onclose?: () => void;
    onkeydown?: (e: KeyboardEvent) => void;
    children?: Snippet;
  } = $props();

  let popEl: HTMLDivElement | undefined = $state();
  let coords = $state<{
    top: string;
    bottom: string;
    left: string;
    maxH: string;
    resolvedWidth: string;
  }>({
    top: 'auto',
    bottom: 'auto',
    left: '8px',
    maxH: '420px',
    resolvedWidth: 'auto'
  });

  function widthCss(): string {
    if (typeof width === 'number') return `min(${width}px, calc(100vw - 16px))`;
    if (width) return width;
    return 'auto';
  }

  function updatePosition() {
    if (!open || typeof window === 'undefined') return;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const pad = 8;
    const gap = 6;
    const ref = anchor?.isConnected ? anchor : null;
    const vRef = verticalAnchor?.isConnected ? verticalAnchor : ref;

    if (!ref || !vRef) {
      coords = {
        top: '48px',
        bottom: 'auto',
        left: `${pad}px`,
        maxH: `${Math.max(140, Math.min(maxHeight, vh - 64))}px`,
        resolvedWidth: widthCss()
      };
      return;
    }

    const rect = ref.getBoundingClientRect();
    const vRect = vRef.getBoundingClientRect();
    const spaceBelow = vh - vRect.bottom - gap - pad;
    const spaceAbove = vRect.top - gap - pad;

    const dir: 'up' | 'down' =
      placement === 'down'
        ? 'down'
        : placement === 'up'
          ? 'up'
          : spaceBelow >= Math.min(maxHeight, 220) || spaceBelow >= spaceAbove
            ? 'down'
            : 'up';

    const availH = dir === 'down' ? spaceBelow : spaceAbove;
    const effMaxH = Math.max(120, Math.min(maxHeight, Math.floor(availH)));

    const numericW = typeof width === 'number' ? width : null;
    const measuredW = popEl?.offsetWidth || numericW || 280;
    const popW = Math.min(measuredW, vw - pad * 2);

    let leftPx: number;
    let resolvedW = widthCss();
    if (vw < 520 && verticalAnchor?.isConnected) {
      leftPx = pad;
      resolvedW = `${vw - pad * 2}px`;
    } else {
      const idealLeft = align === 'right' ? rect.right - popW : rect.left;
      leftPx = Math.max(pad, Math.min(vw - pad - popW, idealLeft));
    }

    coords = {
      top: dir === 'down' ? `${Math.max(pad, Math.round(vRect.bottom + gap))}px` : 'auto',
      bottom: dir === 'up' ? `${Math.max(pad, Math.round(vh - vRect.top + gap))}px` : 'auto',
      left: `${Math.round(leftPx)}px`,
      maxH: `${effMaxH}px`,
      resolvedWidth: resolvedW
    };
  }

  export function close(shouldRestore = restoreFocus) {
    if (!open) return;
    open = false;
    onclose?.();
    if (shouldRestore && anchor?.isConnected) {
      void tick().then(() => anchor?.focus());
    }
  }

  export function reposition() {
    updatePosition();
  }

  $effect(() => {
    if (!open) return;
    updatePosition();
    void tick().then(updatePosition);

    const onWin = () => updatePosition();
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target || !target.isConnected) return;
      const path = typeof e.composedPath === 'function' ? e.composedPath() : [];
      if ((popEl && (popEl.contains(target) || path.includes(popEl))) || (anchor && (anchor.contains(target) || path.includes(anchor)))) {
        return;
      }
      close(false);
    };

    window.addEventListener('resize', onWin);
    window.addEventListener('scroll', onWin, true);
    window.addEventListener('pointerdown', onPointerDown, true);
    return () => {
      window.removeEventListener('resize', onWin);
      window.removeEventListener('scroll', onWin, true);
      window.removeEventListener('pointerdown', onPointerDown, true);
    };
  });

  function handleKeyDown(e: KeyboardEvent) {
    onkeydown?.(e);
    if (e.defaultPrevented) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      close(restoreFocus);
    }
  }
</script>

{#if open}
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div
    bind:this={popEl}
    class="ui-pop {extraClass}"
    {role}
    tabindex="-1"
    aria-label={ariaLabel}
    data-testid={testid}
    style:top={coords.top}
    style:bottom={coords.bottom}
    style:left={coords.left}
    style:width={coords.resolvedWidth}
    style:max-height={coords.maxH}
    onkeydown={handleKeyDown}
  >
    {@render children?.()}
  </div>
{/if}

<style>
  .ui-pop {
    position: fixed;
    z-index: 80;
    box-sizing: border-box;
    background: var(--card-bg);
    border: 1px solid var(--border);
    border-radius: var(--radius-menu);
    box-shadow: var(--shadow);
    color: var(--fg);
    overflow-y: auto;
    overscroll-behavior: contain;
    max-width: calc(100vw - 16px);
    animation: ui-pop-in var(--fast, 120ms) var(--ease, cubic-bezier(0.2, 0, 0, 1));
  }
  .ui-pop:focus {
    outline: none;
  }
  @keyframes ui-pop-in {
    from {
      opacity: 0;
      transform: translateY(3px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .ui-pop {
      animation: none;
    }
  }
  :global([data-reduced-motion='on']) .ui-pop {
    animation: none;
  }
</style>
