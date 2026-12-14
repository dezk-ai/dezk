/* Local spoken voice control commands and barge-in backchannel detection.
 *
 * Short standalone commands (for example "Turn off voice mode", "Stop reading", or "Stop" while a
 * turn is running) are handled directly in the browser before the transcript reaches the composer
 * or the model. Longer sentences or questions ("How do I turn off voice mode?") never match and
 * continue to the agent as normal spoken messages. */
import {stripWakePrefix} from '../wake-match';

export type VoiceCommand =
  | 'voice-off'
  | 'wake-off'
  | 'stop-reading'
  | 'read-back-off'
  | 'read-back-on'
  | 'replay'
  | 'cancel-turn';

const VOICE_OFF = new Set([
  'turn off voice mode',
  'turn voice mode off',
  'voice mode off',
  'stop voice mode',
  'exit voice mode',
  'disable voice mode',
  'leave voice mode',
  'end voice mode',
  'close voice mode',
  'shut off voice mode',
  'switch off voice mode',
  'switch voice mode off',
  'shut down voice mode',
  'shut voice mode off',
  'get out of voice mode',
  'exit out of voice mode',
  'done with voice mode',
  "i'm done with voice mode",
  'im done with voice mode',
  'go back to text',
  'back to text',
  'switch back to text',
  'switch to text',
]);

const WAKE_OFF = new Set([
  'turn off wake word',
  'turn wake word off',
  'wake word off',
  'disable wake word',
  'stop wake word',
  'stop listening',
  'go to sleep',
  'turn off voice',
  'turn voice off',
  'disable voice',
]);

const STOP_READING = new Set([
  'stop reading',
  'stop talking',
  'stop speaking',
  'stop audio',
  'be quiet',
  'mute voice',
  'mute audio',
]);

const READ_BACK_OFF = new Set([
  'turn off read back',
  'turn read back off',
  'read back off',
  'disable read back',
  'turn off read aloud',
  'turn read aloud off',
  'read aloud off',
  'disable read aloud',
]);

const READ_BACK_ON = new Set([
  'turn on read back',
  'turn read back on',
  'read back on',
  'enable read back',
  'turn on read aloud',
  'turn read aloud on',
  'read aloud on',
  'enable read aloud',
  'unmute voice',
]);

const REPLAY = new Set([
  'repeat that',
  'say that again',
  'replay last reply',
  'read that again',
  'repeat last reply',
]);

const CANCEL_TURN = new Set([
  'stop',
  'cancel',
  'cancel that',
  'stop that',
  'never mind',
  'nevermind',
  'abort',
  'stop working',
  'stop running',
  'cancel turn',
  'stop the turn',
  'cancel the turn',
]);

// Pure non-answer acknowledgments spoken during barge-in (read-aloud or while a turn is running).
// Affirmative answers ("yes", "okay", "sure", "right", "alright", "sounds good") are excluded so
// answering a question mid-read-aloud is never dropped.
const BACKCHANNELS = new Set([
  'uh huh',
  'mm hmm',
  'mhm',
  'hmm',
  'hm',
  'aha',
  'ah',
  'oh',
  'got it',
  'gotcha',
  'interesting',
  'makes sense',
]);

function normalizeSpoken(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[-–—]/g, ' ')
    .replace(/[^a-z0-9'\s]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

const NON_COMMAND_LEAD =
  /^(?:how|why|what|when|where|who|which|do|does|did|is|are|was|were|should|don't|dont|do not|never(?!\s+mind\b)|explain|tell me|show me|help me)\b/;

const LEADING_FILLER = [
  /^(?:ok|okay|alright|all right|hey|hi|well|so|um|uh|now|actually|please)\s+/,
  /^(?:can|could|would|will)\s+you(?:\s+please)?\s+/,
  /^(?:i\s+want\s+you\s+to|i\s+need\s+you\s+to|i(?:'d|d|\s+would)\s+like\s+you\s+to)\s+/,
  /^(?:i\s+want\s+to|i\s+need\s+to|i(?:'d|d|\s+would)\s+like\s+to)\s+/,
  /^(?:let'?s|go\s+ahead\s+and|just)\s+/,
];

const TRAILING_POLITENESS =
  /\s+(?:right\s+now|now|please|for\s+me|thanks|thank\s+you|already)$/;

function stripConversationalWrapper(normalized: string): string {
  let text = normalized;
  for (let pass = 0; pass < 4; pass++) {
    let changed = false;
    for (const pattern of LEADING_FILLER) {
      const next = text.replace(pattern, '').trim();
      if (next !== text) {
        text = next;
        changed = true;
      }
    }
    if (!changed) break;
  }
  for (let pass = 0; pass < 3; pass++) {
    const next = text.replace(TRAILING_POLITENESS, '').trim();
    if (next === text) break;
    text = next;
  }
  return text
    .replace(/\b(?:the|my)\s+(voice mode|wake word|read back|read aloud|voice|audio|turn)\b/g, '$1')
    .trim();
}

export function matchVoiceCommand(
  raw: string,
  options: {turnRunning: boolean; wakePhrase?: string},
): VoiceCommand | null {
  const withoutWake = options.wakePhrase ? stripWakePrefix(raw, options.wakePhrase) : raw;
  const base = normalizeSpoken(withoutWake);
  if (!base || base.split(' ').length > 12 || NON_COMMAND_LEAD.test(base)) return null;
  const candidate = stripConversationalWrapper(base);
  for (const text of candidate && candidate !== base ? [base, candidate] : [base]) {
    if (VOICE_OFF.has(text)) return 'voice-off';
    if (WAKE_OFF.has(text)) return 'wake-off';
    if (READ_BACK_OFF.has(text)) return 'read-back-off';
    if (READ_BACK_ON.has(text)) return 'read-back-on';
    if (STOP_READING.has(text)) return 'stop-reading';
    if (REPLAY.has(text)) return 'replay';
    if (options.turnRunning && CANCEL_TURN.has(text)) return 'cancel-turn';
  }
  return null;
}

export function isVoiceBackchannel(raw: string): boolean {
  const normalized = normalizeSpoken(raw);
  return Boolean(normalized) && BACKCHANNELS.has(normalized);
}
