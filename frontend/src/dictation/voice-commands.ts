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
  | 'cancel-turn'
  | 'return-standby';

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
  'exit voice',
  'leave voice',
  'end voice',
]);

const WAKE_OFF = new Set([
  'turn off wake word',
  'turn wake word off',
  'wake word off',
  'disable wake word',
  'stop wake word',
  'stop listening',
  'stop listening to me',
  'quit listening',
  'quit listening to me',
  'stop voice',
  'stop recording',
  'go to sleep',
  'turn off voice',
  'turn voice off',
  'disable voice',
  'turn off microphone',
  'turn microphone off',
  'turn off mic',
  'turn mic off',
  'shut off microphone',
  'shut off mic',
  'disable microphone',
  'disable mic',
  'mute microphone',
  'mute mic',
]);

const STOP_READING = new Set([
  'stop reading',
  'stop talking',
  'stop speaking',
  'stop audio',
  'stop playback',
  'pause reading',
  'shut up',
  'be quiet',
  'mute voice',
  'mute audio',
]);

const READING_ONLY_STOP = new Set([
  'quiet',
  'silence',
  'hush',
  'shh',
  'shhh',
]);

const BARE_STOP = new Set([
  'stop',
  'stop that',
  'cancel',
  'cancel that',
  'abort',
  'enough',
  'never mind',
  'nevermind',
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

// Explicit stop/exit phrases spoken when no turn or reading is active leave active voice mode
// (returning to wake-word standby if enabled, or turning plain voice mode off).
const IDLE_EXIT_PHRASES = new Set([
  'stop',
  'stop that',
  'cancel',
  'cancel that',
  'abort',
  'goodbye',
  'good bye',
  'bye',
  'bye bye',
  'see you later',
]);

// Closing phrases spoken while idle in follow-up voice mode return immediately to wake-word standby
// instead of waiting out the idle timeout. Negative answers ("no thanks", "no thank you") are excluded
// so replying to a question never drops out of voice mode.
const CLOSING_PHRASES = new Set([
  'thanks',
  'thank you',
  'thanks a lot',
  'thank you very much',
  'thanks so much',
  'many thanks',
  "that's all",
  'thats all',
  'that is all',
  "that'll be all",
  'thatll be all',
  "that's it",
  'thats it',
  'all done',
  'all set',
  "i'm good",
  'im good',
  "i'm all set",
  'im all set',
  "i'm done",
  'im done',
  "we're done",
  'were done',
  'nothing else',
  'enough',
  'never mind',
  'nevermind',
  'stand by',
  'standby',
]);

const AMBIENT_NOISE_PHRASES = new Set([
  'thanks for watching',
  'thank you for watching',
  'thanks for watching this video',
  'thank you for watching this video',
  'thanks for listening',
  'thank you for listening',
  'please subscribe',
  'like and subscribe',
  'subscribe to my channel',
  "don't forget to subscribe",
  'dont forget to subscribe',
  'amara org',
]);
const AMBIENT_NOISE_PREFIX = /^(?:subtitles|captions|transcribed)\s+(?:created\s+)?by\b/;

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
  /^(?:ok|okay|alright|all right|hey|hi|dezk|desk|well|so|um|uh|now|actually|please)\s+/,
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
    .replace(/\b(?:the|my)\s+(voice mode|wake word|read back|read aloud|voice|audio|turn|microphone|mic)\b/g, '$1')
    .trim();
}

export function matchVoiceCommand(
  raw: string,
  options: {
    turnRunning: boolean;
    reading?: boolean;
    inVoiceMode?: boolean;
    wakePhrase?: string;
    canReturnStandby?: boolean;
  },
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
    if (options.reading && READING_ONLY_STOP.has(text)) return 'stop-reading';
    if (REPLAY.has(text)) return 'replay';
    if (options.turnRunning && CANCEL_TURN.has(text)) return 'cancel-turn';
    if (!options.turnRunning && options.reading && BARE_STOP.has(text)) {
      return options.canReturnStandby ? 'return-standby' : 'stop-reading';
    }
    if (!options.turnRunning && !options.reading) {
      if (IDLE_EXIT_PHRASES.has(text)) {
        if (options.canReturnStandby || !options.inVoiceMode) return 'return-standby';
        return 'voice-off';
      }
      if (options.canReturnStandby && CLOSING_PHRASES.has(text)) return 'return-standby';
    }
  }
  return null;
}

export function isVoiceBackchannel(raw: string): boolean {
  const normalized = normalizeSpoken(raw);
  return Boolean(normalized) && BACKCHANNELS.has(normalized);
}

/* Non-speech tags ([Music], (applause), ♪) and known stock STT hallucinations on ambient silence. */
export function isAmbientNoiseTranscript(raw: string): boolean {
  const trimmed = raw.trim();
  if (!trimmed) return true;
  const stripped = trimmed
    .replace(/\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|♪[^♪]*♪|♪+/g, ' ')
    .trim();
  const normalized = normalizeSpoken(stripped);
  if (!normalized) return true;
  return AMBIENT_NOISE_PHRASES.has(normalized) || AMBIENT_NOISE_PREFIX.test(normalized);
}
