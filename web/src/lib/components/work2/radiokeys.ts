// Keys for a radio group of buttons (role="radio"). Arrow keys, Home and End only move the focus; choosing is Enter, Space or a
// click, so looking through a list never saves anything. Rows that are not allowed (disabled) are skipped.
export function moveRadio(e: KeyboardEvent) {
  const step = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0;
  if (!step && e.key !== 'Home' && e.key !== 'End') return;
  const rows = [...(e.currentTarget as HTMLElement).querySelectorAll<HTMLElement>('[role="radio"]:not(:disabled)')];
  if (!rows.length) return;
  e.preventDefault();
  const i = rows.indexOf(e.target as HTMLElement);
  const next = e.key === 'Home' ? rows[0] : e.key === 'End' ? rows[rows.length - 1] : rows[(i + step + rows.length) % rows.length];
  next.focus();
}
