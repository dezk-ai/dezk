/** "1 step", "2 steps"; give the plural when it is not the word plus s. */
export const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

export const CONTINUE_TEXT = 'Continue from where you stopped. Your earlier steps and their results are above; use them, and do not reload the skill or redo a step that already completed.';

/** A member's message as its bubble shows it: the bubble keeps line breaks, so blank lines before or after the text showed as empty lines (owner 2026-11-22). */
export const messageText = (text: string) => text.replace(/^(?:[ \t]*\r?\n)+/, '').trimEnd();
