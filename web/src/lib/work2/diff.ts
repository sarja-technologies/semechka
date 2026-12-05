export type DiffLineKind = 'add' | 'del' | 'hunk' | 'meta' | 'ctx';
export type DiffLine = { t: DiffLineKind; s: string };

/** A unified diff as lines with what each line is, for drawing (the marker characters stay in the text, so colour is never the only cue). */
export function diffLines(unified: string): DiffLine[] {
  return unified.split('\n').map((s) => ({
    t:
      s.startsWith('+++') || s.startsWith('---') || s.startsWith('diff ') || s.startsWith('index ')
        ? 'meta'
        : s.startsWith('@@')
          ? 'hunk'
          : s.startsWith('+')
            ? 'add'
            : s.startsWith('-')
              ? 'del'
              : 'ctx',
    s,
  }));
}
