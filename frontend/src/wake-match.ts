/* Wake-phrase matching and prefix stripping for ADR 0312 always-on voice standby.
 *
 * Defaults to "Hey Dezk" (with common ASR phonetic spellings such as "desk", "des", "dex",
 * "disc", "dusk", preceded by "hey" / "hay" / "ok" / "okay") and also supports any custom
 * user-configured wake phrase (matched case-insensitively across punctuation and whitespace). */

export const WAKE_PHRASE = 'Hey Dezk';
export const MIN_WAKE_PHRASE_CHARS = 3;
export const MAX_WAKE_PHRASE_CHARS = 40;

const LEADING_FILLER = '(?:(?:um|uh|ah|oh|er|well|so|yeah|yes|ok|okay|and|hey|hay)[\\s,.:;!?-]+)?';
const DEZK_CORE = "(?:dezk|desk|desks|desk's|dezk's|desck|desc|dez|dezz|dex|desque)";
const DEZK_STRICT = "(?:dezk|desk|desks|desk's|dezk's|desck|desc|dest|dask|das|daz|des|dez|dezz|dex|desque|disc|disk|dusk|dec|deck|decs|debs|deaths|death|debts|debt|dev)";
const DEZK_HEY_EXTRA = '(?:best|test|text|task|tech)';
const DROPPED_H_ONLY = '(?:a|eh|ay|aye)';
const DEFAULT_WAKE_RE = new RegExp(
  `^${LEADING_FILLER}(?:(?:hey|hay)[\\s,.:;!?-]*(?:${DEZK_STRICT}|${DEZK_HEY_EXTRA})(?![\\p{L}\\p{N}])[\\s,.:;!?-]*|(?:he|ok|okay)[\\s,.:;!?-]+${DEZK_STRICT}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*|hi[\\s,.:;!?-]+${DEZK_CORE}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*|${DROPPED_H_ONLY}[\\s,.:;!?-]+${DEZK_CORE}(?:$|[,.:;!?]+[\\s,.:;!?-]*))`,
  'iu',
);

function escapeRegex(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function collapseWakePhrase(raw: string): string {
  return raw.replace(/[^\p{L}\p{N}\s'-]+/gu, ' ').replace(/\s+/g, ' ').trim();
}

export function normalizeWakePhrase(raw: string): string {
  return collapseWakePhrase(raw).slice(0, MAX_WAKE_PHRASE_CHARS).trim();
}

export function isValidWakePhrase(raw: string): boolean {
  const collapsed = collapseWakePhrase(raw);
  if (collapsed.length < MIN_WAKE_PHRASE_CHARS || collapsed.length > MAX_WAKE_PHRASE_CHARS) return false;
  return (collapsed.match(/[\p{L}\p{N}]/gu) || []).length >= MIN_WAKE_PHRASE_CHARS;
}

function wakeRegexFor(phrase: string): RegExp {
  const clean = normalizeWakePhrase(phrase);
  if (!clean || clean.toLowerCase() === WAKE_PHRASE.toLowerCase()) return DEFAULT_WAKE_RE;
  const rawWords = clean.split(' ').filter(Boolean);
  if (!rawWords.length) return DEFAULT_WAKE_RE;
  if (rawWords.length > 1 && /^(?:hey|hay)$/i.test(rawWords[0])) {
    const rest = rawWords.slice(1).map(escapeRegex).join('[\\s,.:;!?-]+');
    // Standard "Hey/Hay/Hi/He <rest>" matches anywhere at the start; dropped-H "A/Eh/Ay/Aye <rest>"
    // requires end-of-utterance or punctuation after <rest> so "A computer crashed" never false-wakes.
    return new RegExp(
      `^${LEADING_FILLER}(?:(?:hey|hay|hi|he)[\\s,.:;!?-]+${rest}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*|${DROPPED_H_ONLY}[\\s,.:;!?-]+${rest}(?:$|[,.:;!?]+[\\s,.:;!?-]*))`,
      'iu',
    );
  }
  const parts = rawWords.map(escapeRegex);
  return new RegExp(`^${LEADING_FILLER}${parts.join('[\\s,.:;!?-]+')}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*`, 'iu');
}

export function matchWakePhrase(transcript: string, phrase = WAKE_PHRASE): {matched: boolean; remainder: string} {
  const cleaned = transcript.trim().replace(/^[\s"'([{.,!?-]+/, '');
  const match = wakeRegexFor(phrase).exec(cleaned);
  if (!match) return {matched: false, remainder: ''};
  return {matched: true, remainder: cleaned.slice(match[0].length).trim()};
}

/* Strip a leading wake phrase from a transcribed single-breath command (e.g. "Hey Dezk, check my calendar" ->
 * "check my calendar"), keeping non-wake text untouched. */
export function stripWakePrefix(transcript: string, phrase = WAKE_PHRASE): string {
  const result = matchWakePhrase(transcript, phrase);
  return result.matched ? result.remainder : transcript.trim();
}
