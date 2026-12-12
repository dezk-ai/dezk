/* Wake-phrase matching and prefix stripping for ADR 0312 always-on voice standby.
 *
 * Matches "Hey Dezk" (and common ASR phonetic spellings of "Dezk" such as "desk", "des", "dex",
 * "disc", "dusk", preceded by "hey" / "ok" / "okay") at the start of a locally decoded utterance.
 * Casual mentions of "desk" without the wake greeting never match. */

export const WAKE_PHRASE = 'Hey Dezk';

const WAKE_RE = /^(?:hey|hay|ok|okay)[\s,]+(?:dezk|desk|desks|desck|desc|dest|dask|des|dez|dezz|dex|desque|disc|disk|dusk|dec|deck|decs)\b[\s,.:;!?-]*/i;

export function matchWakePhrase(transcript: string): {matched: boolean; remainder: string} {
  const cleaned = transcript.trim().replace(/^[\s"'([{.,!?-]+/, '');
  const match = WAKE_RE.exec(cleaned);
  if (!match) return {matched: false, remainder: ''};
  return {matched: true, remainder: cleaned.slice(match[0].length).trim()};
}

/* Strip a leading wake phrase from a transcribed single-breath command (e.g. "Hey Dezk, check my calendar" ->
 * "check my calendar"), keeping non-wake text untouched. */
export function stripWakePrefix(transcript: string): string {
  const result = matchWakePhrase(transcript);
  return result.matched ? result.remainder : transcript.trim();
}
