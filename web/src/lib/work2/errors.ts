// Which failures may go away by trying again: no connection, a busy or failing server (408, 429, 5xx). A missing project (404), one
// that is not the person's (403), or a profile this person does not have open are not temporary. Decided by the status, never by
// the text of the message.
export function isTemporary(e: unknown): boolean {
  const status = (e as { status?: unknown } | null)?.status;
  if (typeof status !== 'number') return false;
  return status === 0 || status === 408 || status === 429 || status >= 500;
}
