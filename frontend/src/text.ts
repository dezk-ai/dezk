/** "1 step", "2 steps"; give the plural when it is not the word plus s. */
export const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

export const CONTINUE_TEXT = 'Continue from where you stopped. Your earlier steps and their results are above; use them, and do not reload the skill or redo a step that already completed.';

/** A member's message as its bubble shows it: the bubble keeps line breaks, so blank lines before or after the text showed as empty lines (owner 2026-11-22). */
export const messageText = (text: string) => text.replace(/^(?:[ \t]*\r?\n)+/, '').trimEnd();

export const textBytes = (text: string) => new TextEncoder().encode(text).length;

/** Whether a field's text stays within `limit` bytes of UTF-8 with the pasted text in the place of the selection. */
export function pasteFits(field: HTMLTextAreaElement, pasted: string, limit: number): boolean {
  const {value, selectionStart, selectionEnd} = field;
  return textBytes(value.slice(0, selectionStart) + pasted.replace(/\r\n?/g, '\n') + value.slice(selectionEnd)) <= limit;
}

export const PASTE_MARKER_PATTERN = /\[pasted (\d+) lines?(?: #(\d+))?\]/g;
const PASTE_MARKER_SINGLE = /^\[pasted (\d+) lines?(?: #(\d+))?\]$/;

/** Marker label for a pasted text block of `lines` lines and 1-based duplicate index `n` (>= 2 adds ` #n`). */
export function pasteMarker(lines: number, n = 1): string {
  const unit = lines === 1 ? 'line' : 'lines';
  return n > 1 ? `[pasted ${lines} ${unit} #${n}]` : `[pasted ${lines} ${unit}]`;
}

/** Unique host attachment filename matching a paste marker (`[pasted 3 lines]` -> `pasted-3-lines.txt`, `[pasted 3 lines #2]` -> `pasted-3-lines-2.txt`). */
export function pasteFilename(lines: number, n = 1): string {
  return n > 1 ? `pasted-${lines}-lines-${n}.txt` : `pasted-${lines}-lines.txt`;
}

/** Attachment filename matching a paste marker string, or null if `marker` is not a valid paste marker. */
export function pasteFilenameForMarker(marker: string): string | null {
  const match = PASTE_MARKER_SINGLE.exec(marker);
  if (!match) return null;
  const lines = Number(match[1]);
  const n = match[2] ? Number(match[2]) : 1;
  return pasteFilename(lines, n);
}

/** All paste marker ranges `[start, end)` in `text`, in order. */
export function findPasteMarkers(text: string): {marker: string; start: number; end: number}[] {
  const found: {marker: string; start: number; end: number}[] = [];
  PASTE_MARKER_PATTERN.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = PASTE_MARKER_PATTERN.exec(text)) !== null) {
    found.push({marker: match[0], start: match.index, end: match.index + match[0].length});
  }
  return found;
}
