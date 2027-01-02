/** Bounded line diff for comparing template instructions and skill revisions in the browser. */
export type DiffLine = {kind: 'same' | 'remove' | 'add' | 'skip'; text: string};

const MAX_LCS_CELLS = 200_000;

function splitLines(text: string): string[] {
  const normalized = text.replace(/\r\n?/g, '\n');
  if (!normalized) return [];
  return normalized.endsWith('\n') ? normalized.slice(0, -1).split('\n') : normalized.split('\n');
}

function rawDiff(before: string[], after: string[]): DiffLine[] {
  let start = 0;
  while (start < before.length && start < after.length && before[start] === after[start]) start++;
  let endBefore = before.length;
  let endAfter = after.length;
  while (endBefore > start && endAfter > start && before[endBefore - 1] === after[endAfter - 1]) {
    endBefore--;
    endAfter--;
  }
  const head: DiffLine[] = before.slice(0, start).map(text => ({kind: 'same', text}));
  const tail: DiffLine[] = before.slice(endBefore).map(text => ({kind: 'same', text}));
  const a = before.slice(start, endBefore);
  const b = after.slice(start, endAfter);
  if (!a.length && !b.length) return head;
  if (a.length * b.length > MAX_LCS_CELLS) {
    return [
      ...head,
      ...a.map(text => ({kind: 'remove' as const, text})),
      ...b.map(text => ({kind: 'add' as const, text})),
      ...tail,
    ];
  }
  const cols = b.length + 1;
  const table = new Uint32Array((a.length + 1) * cols);
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      table[i * cols + j] = a[i] === b[j]
        ? table[(i + 1) * cols + j + 1] + 1
        : Math.max(table[(i + 1) * cols + j], table[i * cols + j + 1]);
    }
  }
  const middle: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      middle.push({kind: 'same', text: a[i]});
      i++;
      j++;
    } else if (table[(i + 1) * cols + j] >= table[i * cols + j + 1]) {
      middle.push({kind: 'remove', text: a[i]});
      i++;
    } else {
      middle.push({kind: 'add', text: b[j]});
      j++;
    }
  }
  while (i < a.length) middle.push({kind: 'remove', text: a[i++]});
  while (j < b.length) middle.push({kind: 'add', text: b[j++]});
  return [...head, ...middle, ...tail];
}

/** Return changed lines with surrounding context, collapsing long unchanged runs. */
export function diffLines(before: string, after: string, context = 2): DiffLine[] {
  const all = rawDiff(splitLines(before), splitLines(after));
  const changed = all.map((line, index) => line.kind === 'add' || line.kind === 'remove' ? index : -1)
    .filter(index => index >= 0);
  if (!changed.length) return [];
  const keep = new Uint8Array(all.length);
  for (const index of changed) {
    const low = Math.max(0, index - context);
    const high = Math.min(all.length - 1, index + context);
    for (let pos = low; pos <= high; pos++) keep[pos] = 1;
  }
  const result: DiffLine[] = [];
  let skipped = 0;
  for (let pos = 0; pos < all.length; pos++) {
    if (keep[pos]) {
      if (skipped > 0) {
        result.push({kind: 'skip', text: `… ${skipped} unchanged ${skipped === 1 ? 'line' : 'lines'}`});
        skipped = 0;
      }
      result.push(all[pos]);
    } else {
      skipped++;
    }
  }
  if (skipped > 0) {
    result.push({kind: 'skip', text: `… ${skipped} unchanged ${skipped === 1 ? 'line' : 'lines'}`});
  }
  return result;
}

export const hasDiff = (lines: readonly DiffLine[]) => lines.some(line => line.kind === 'add' || line.kind === 'remove');
