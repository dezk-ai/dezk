/* ADR 0313 amendment: the text of a routine's run without the marker for nothing to report, or the start of one at its
 * end, while the run streams and after it failed for its silence. Any other answer is shown as written. */
export function withoutSilentMarker(turn: {origin?: string; outcome?: string}, text: string): string {
  if (turn.origin !== 'schedule' || !['incomplete', 'failed'].includes(turn.outcome || '')) return text;
  return text.replace(/\[SILENT\]/gi, '').replace(/\[(?:S(?:I(?:L(?:E(?:NT?)?)?)?)?)?$/i, '');
}
