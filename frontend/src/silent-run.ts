/* ADR 0313 amendment: the text of a routine's run without the marker for nothing to report. While the run streams, also
 * without the start of a marker at its end; after it failed for its silence, also without the forms of the marker that
 * `silent_run` in workspaces/connector_completion.py accepts. Any other answer is shown as written. */
export function withoutSilentMarker(turn: {origin?: string; outcome?: string}, text: string): string {
  if (turn.origin !== 'schedule' || !['incomplete', 'failed'].includes(turn.outcome || '')) return text;
  if (/^[\s*_`"'.]*(?:SILENT|NO_REPLY)[\s*_`"'.!]*$/.test(text)) return '';
  const shown = text.replace(/\[\s*SILENT\s*\]/gi, '');
  return turn.outcome === 'incomplete' ? shown.replace(/\[\s*(?:S(?:I(?:L(?:E(?:NT?)?)?)?)?)?\s*$/i, '') : shown;
}
