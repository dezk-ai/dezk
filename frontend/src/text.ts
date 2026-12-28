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
