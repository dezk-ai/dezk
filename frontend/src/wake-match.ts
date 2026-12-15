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
// Strict mid-utterance fallback: recovers "Wait, hey Dezk" or a cough/stray word right before "Hey Dezk"
// without allowing dropped-H ("a desk") or permissive variants ("hey dev") inside ordinary sentences.
const DEFAULT_MID_WAKE_RE = new RegExp(
  `(?<![\\p{L}\\p{N}])(?:hey|hay)[\\s,.:;!?-]+${DEZK_CORE}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*`,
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

function wakePatternsFor(phrase: string): {start: RegExp; mid?: RegExp} {
  const clean = normalizeWakePhrase(phrase);
  if (!clean || clean.toLowerCase() === WAKE_PHRASE.toLowerCase()) {
    return {start: DEFAULT_WAKE_RE, mid: DEFAULT_MID_WAKE_RE};
  }
  const rawWords = clean.split(' ').filter(Boolean);
  if (!rawWords.length) return {start: DEFAULT_WAKE_RE, mid: DEFAULT_MID_WAKE_RE};
  if (rawWords.length > 1 && /^(?:hey|hay)$/i.test(rawWords[0])) {
    const rest = rawWords.slice(1).map(escapeRegex).join('[\\s,.:;!?-]+');
    // Standard "Hey/Hay/Hi/He <rest>" matches at the start; dropped-H "A/Eh/Ay/Aye <rest>" requires
    // end-of-utterance or punctuation after <rest>; mid-utterance fallback requires explicit "Hey/Hay <rest>".
    return {
      start: new RegExp(
        `^${LEADING_FILLER}(?:(?:hey|hay|hi|he)[\\s,.:;!?-]+${rest}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*|${DROPPED_H_ONLY}[\\s,.:;!?-]+${rest}(?:$|[,.:;!?]+[\\s,.:;!?-]*))`,
        'iu',
      ),
      mid: new RegExp(
        `(?<![\\p{L}\\p{N}])(?:hey|hay)[\\s,.:;!?-]+${rest}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*`,
        'iu',
      ),
    };
  }
  if (rawWords.length > 1 && /^yo$/i.test(rawWords[0])) {
    const rest = rawWords.slice(1).map(escapeRegex).join('[\\s,.:;!?-]+');
    // Moonshine often transcribes "Yo <rest>" as "Your <rest>", "You <rest>", or "You're <rest>"; require
    // end-of-utterance or punctuation on those near-homophones so "Your baby is sleeping" never false-wakes.
    return {
      start: new RegExp(
        `^${LEADING_FILLER}(?:yo[\\s,.:;!?-]+${rest}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*|(?:you|your|you['’]re)[\\s,.:;!?-]+${rest}(?:$|[,.:;!?]+[\\s,.:;!?-]*))`,
        'iu',
      ),
      mid: new RegExp(
        `(?<![\\p{L}\\p{N}])yo[\\s,.:;!?-]+${rest}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*`,
        'iu',
      ),
    };
  }
  if (rawWords.length > 1 && /^(?:ok|okay)$/i.test(rawWords[0])) {
    const rest = rawWords.slice(1).map(escapeRegex).join('[\\s,.:;!?-]+');
    return {
      start: new RegExp(`^${LEADING_FILLER}(?:ok|okay)[\\s,.:;!?-]+${rest}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*`, 'iu'),
    };
  }
  const parts = rawWords.map(escapeRegex);
  return {start: new RegExp(`^${LEADING_FILLER}${parts.join('[\\s,.:;!?-]+')}(?![\\p{L}\\p{N}])[\\s,.:;!?-]*`, 'iu')};
}

export function matchWakePhrase(
  transcript: string,
  phrase = WAKE_PHRASE,
  options?: {leadingOnly?: boolean},
): {matched: boolean; remainder: string} {
  const cleaned = transcript.trim().replace(/^[\s"'([{.,!?-]+/, '');
  const {start, mid} = wakePatternsFor(phrase);
  const match = start.exec(cleaned) || (!options?.leadingOnly && mid ? mid.exec(cleaned) : null);
  if (!match) return {matched: false, remainder: ''};
  return {matched: true, remainder: cleaned.slice(match.index + match[0].length).trim()};
}

export type WakeStripMode = 'none' | 'leading' | 'any';

/* Strip a leading wake phrase from a transcribed single-breath command (e.g. "Hey Dezk, check my calendar" ->
 * "check my calendar"), keeping non-wake text untouched. */
export function stripWakePrefix(transcript: string, phrase = WAKE_PHRASE, options?: {leadingOnly?: boolean}): string {
  const result = matchWakePhrase(transcript, phrase, options);
  return result.matched ? result.remainder : transcript.trim();
}

export function stripWakeByMode(transcript: string, mode: boolean | WakeStripMode, phrase = WAKE_PHRASE): string {
  if (mode === 'any' || mode === true) return stripWakePrefix(transcript, phrase);
  if (mode === 'leading') return stripWakePrefix(transcript, phrase, {leadingOnly: true});
  return transcript.trim();
}
