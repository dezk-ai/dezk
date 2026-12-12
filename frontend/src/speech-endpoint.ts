/* Local semantic end-of-utterance heuristic and compact preview formatter (ADR 0305 / ADR 0312).
 *
 * Uses the in-browser Moonshine Tiny transcript while the member is speaking to:
 *  1. Display a compact live preview in the voice status line (never modifying the composer draft
 *     until the authoritative /api/speech/transcribe response returns).
 *  2. Finish hands-free capture after a shorter pause (EARLY_PAUSE_MS) when the local transcript
 *     already ends on a complete thought, while waiting the full pauseSeconds() when the member
 *     paused mid-clause (trailing conjunction, preposition, article, auxiliary, or hesitation). */

export const EARLY_PAUSE_MS = 550;
export const PREVIEW_INTERVAL_MS = 900;

const INCOMPLETE_ENDINGS = new Set([
  'and', 'or', 'but', 'so', 'because', 'that', 'which', 'who', 'whom', 'whose',
  'where', 'when', 'if', 'while', 'then', 'than', 'as', 'to', 'for', 'of', 'in',
  'on', 'at', 'with', 'from', 'by', 'about', 'into', 'onto', 'over', 'under',
  'through', 'between', 'the', 'a', 'an', 'my', 'your', 'our', 'their', 'its',
  'this', 'these', 'those', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
  'can', 'could', 'would', 'should', 'will', 'shall', 'may', 'might', 'must',
  'have', 'has', 'had', 'do', 'does', 'did', 'um', 'uh', 'ah', 'er', 'oh', 'like', 'well',
]);

export function looksCompleteUtterance(text: string): boolean {
  const trimmed = text.trim();
  if (!trimmed) return false;
  if (/(?:\.\.\.|[,;:\u2014\u2013-])$/.test(trimmed)) return false;
  const words = trimmed.split(/\s+/).filter(Boolean);
  if (words.length < 3) return false;
  const hasStop = /[.!?]["')\u201d\u2019]*$/.test(trimmed);
  const last = words[words.length - 1].replace(/^["'(\[]+|["')\].,!?;:\u201d\u2019]+$/g, '').toLowerCase();
  if (!last || INCOMPLETE_ENDINGS.has(last)) return false;
  return hasStop || words.length >= 4;
}

export function formatLivePreview(text: string, maxChars = 64): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (!clean) return '';
  if (clean.length <= maxChars) return clean;
  const tail = clean.slice(-(maxChars - 1));
  const space = tail.indexOf(' ');
  return '…' + (space > 0 && space < tail.length - 8 ? tail.slice(space + 1) : tail.trimStart());
}
